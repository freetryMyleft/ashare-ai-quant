"""跨 23 本书策略图构建与本地查询（笔记 → 策略 → 信号 → 风险/反例）。

本机 SAG 能力核实说明：
- 本机安装 sag 0.4.10（CLI / MCP 仅提供 search / folders / match，不具备原生图查询接口）。
- 因此优先通过只读本机 `sag --mode fast --json --path 读书笔记/策略检索` 获取高相关行块，
  与本地 23 册笔记实时扫描结果共同构建分层策略图（note -> strategy -> signal -> risk）并做图遍历；
  若本机 sag 不可用或超时，自动降级为纯本地 23 册笔记策略图遍历，并在 `mode` 中诚实标注来源。
- 零外部网络请求、不修改任何配置、所有行号均对照真实本地文件核验。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

ALLOWED_STRATEGIES = frozenset({"breakout", "pullback"})

DEFAULT_NOTES_DIR = (
    Path(__file__).resolve().parent.parent / "读书笔记" / "策略检索"
)

SAG_FAST_TIMEOUT_SEC = 5.0
SAG_FAST_MAX_RESULTS = 6
MAX_EVIDENCE_ITEMS = 4
MAX_LOCATOR_CHARS = 120
MAX_POINT_CHARS = 120

CACHE_MAX_ENTRIES = 16
CACHE_TTL_SEC = 120.0

MODE_SAG_FAST_AND_LOCAL_GRAPH = (
    "本机 SAG 快速检索（无原生图查询，--mode fast 限定读书笔记/策略检索）+ 本地23册策略图遍历"
)
MODE_LOCAL_GRAPH_ONLY = (
    "本地23册笔记策略图遍历（本机 SAG 快速检索未启用或已降级）"
)

# 23 册策略检索目录白名单（文件名 -> 权威书名）。
BOOK_CATALOG: dict[str, str] = {
    "00 笑傲牛熊.md": "《笑傲牛熊》",
    "01 笑傲股市.md": "《笑傲股市》",
    "02 金融怪杰：华尔街的顶级交易员.md": "《金融怪杰：华尔街的顶级交易员》",
    "03 驾驭交易（原书第2版）.md": "《驾驭交易（原书第2版）》",
    "04 蜡烛图精解：股票和期货交易的永恒技术（原书第3版）.md": "《蜡烛图精解：股票和期货交易的永恒技术（原书第3版）》",
    "05 走进我的交易室.md": "《走进我的交易室》",
    "06 投资心理学（原书第5版）.md": "《投资心理学（原书第5版）》",
    "07 对冲基金奇才.md": "《对冲基金奇才》",
    "08 安东尼·波顿的成功投资.md": "《安东尼·波顿的成功投资》",
    "09 彼得·林奇教你理财.md": "《彼得·林奇教你理财》",
    "10 技术分析（原书第4版）.md": "《技术分析（原书第4版）》",
    "11 技术分析（原书第4版）习题集.md": "《技术分析（原书第4版）习题集》",
    "12 投资思想史（珍藏版）.md": "《投资思想史（珍藏版）》",
    "13 与天为敌：风险探索传奇（修订版）.md": "《与天为敌：风险探索传奇（修订版）》",
    "14 约翰·聂夫的成功投资（珍藏版）.md": "《约翰·聂夫的成功投资（珍藏版）》",
    "15 在股市大崩溃前抛出的人：巴鲁克自传（珍藏版）.md": "《在股市大崩溃前抛出的人：巴鲁克自传（珍藏版）》",
    "16 以交易为生II：卖出的艺术.md": "《以交易为生II：卖出的艺术》",
    "17 日本蜡烛图技术新解.md": "《日本蜡烛图技术新解》",
    "18 专业投机原理（珍藏版）.md": "《专业投机原理（珍藏版）》",
    "19 通向财务自由之路（珍藏版）.md": "《通向财务自由之路（珍藏版）》",
    "20 外汇交易的10堂必修课.md": "《外汇交易的10堂必修课》",
    "21 短线交易秘诀（珍藏版）.md": "《短线交易秘诀（珍藏版）》",
    "22 投资交易心理分析.md": "《投资交易心理分析》",
}

# 脱敏查询词：供本机 sag --mode fast FTS5 索引使用，分信号与风险两组。
STRATEGY_SAG_QUERIES: dict[str, tuple[tuple[str, str], ...]] = {
    "breakout": (
        ("signal", "突破 放量"),
        ("risk", "假突破 失败"),
    ),
    "pullback": (
        ("signal", "回撤 回调"),
        ("risk", "跌破 止损"),
    ),
}

# 策略 -> 信号 -> 风险/反例 的领域图谱骨架定义。
STRATEGY_SCHEMA: dict[str, dict[str, Any]] = {
    "breakout": {
        "label": "趋势突破",
        "signals": (
            ("sig:breakout:volume_confirm", "放量突破阻力/中轴", re.compile(r"突破.{0,12}(?:放量|成交量|两倍|中轴|阻力)|放量.{0,10}突破|新高")),
            ("sig:breakout:stage_trend", "均线与阶段趋势确认", re.compile(r"第二阶段|30周均线|上升趋势|趋势线|相对强度|RS")),
            ("sig:breakout:volatility_expand", "波动收缩后方向选择", re.compile(r"收缩|波幅扩张|底部越宽|带柄茶杯|头肩底|平底")),
        ),
        "risks": (
            ("risk:breakout:false_breakout", "缩量假突破与洗盘反例", re.compile(r"假突破|缩量突破|2B|失败突破|扫损|挨耳光|误报")),
            ("risk:breakout:regime_and_gap", "熊市高失败率与跳空约束", re.compile(r"熊市.{0,10}失败|跳空|涨跌停|T\+1|流动性|反例|局限|失效")),
            ("risk:common:discipline_and_corr", "行为偏差与相关性风控", re.compile(r"处置效应|过度自信|相关性|分散|回撤|摊平|亏损")),
        ),
    },
    "pullback": {
        "label": "回踩/回调低吸",
        "signals": (
            ("sig:pullback:retest_low_vol", "突破后缩量回抽支撑", re.compile(r"回抽|缩量回撤|首次.{0,6}回调|回踩|支撑")),
            ("sig:pullback:value_zone", "均线价值区与均值回归", re.compile(r"价值区|EMA|均值回归|折返|次级修正|ABC")),
            ("sig:pullback:fundamental_guard", "多周期与基本面过滤", re.compile(r"多周期|周线|低估|安全边际|现金流|复苏")),
        ),
        "risks": (
            ("risk:pullback:breakdown_trap", "回调演变为破位与摊薄陷阱", re.compile(r"向下摊薄|摊平|跌破.{0,10}支撑|第四阶段|巴斯克威尔|反例")),
            ("risk:pullback:overfit_and_timing", "参数滞后与抄底过早局限", re.compile(r"抄底|滞后|过度拟合|锯齿|失效|局限|误报")),
            ("risk:common:discipline_and_corr", "行为偏差与相关性风控", re.compile(r"处置效应|翻本效应|过度自信|相关性|分散|回撤|止损")),
        ),
    },
}

_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]+")
_WS_RE = re.compile(r"\s+")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_MD_PREFIX_RE = re.compile(r"^\s*(?:[#>*+-]+|\d+[.)、])\s*")
_MD_INLINE_RE = re.compile(r"[*_`~]+")
_SUBSTANTIVE_RE = re.compile(r"[\u4e00-\u9fffA-Za-z0-9]")
_BOILERPLATE_HEADING_RE = re.compile(r"^(?:推理与核心观点|核心观点|核心结论|原文要点|核心问题)[:：]?$")

_DIRECTIVE_REPLACEMENTS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?:立刻|立即|马上|无条件|果断)(?:全仓|满仓)?(?:买入|买进|建仓|加仓|抄底)"), "按计划评估观察机会"),
    (re.compile(r"(?:立刻|立即|马上|无条件|果断)(?:全部)?(?:卖出|平仓|清仓|砍仓|离场|出局|止损)"), "按预设纪律评估退出与控损"),
    (re.compile(r"(?:必须|务必|应当|应)(?:全仓|重仓)?(?:跟进|买入|卖出|清仓|止损|离场)"), "宜结合原计划复核应对"),
    (re.compile(r"绝不(?:买入|持有|卖空|做多|做空)"), "提示回避该类情形"),
    (re.compile(r"反手(?:做空|做多|买入|卖出)"), "反向观察思路"),
    (re.compile(r"自动下单"), "人工核对计划"),
)

SagRunner = Callable[[list[str], float], subprocess.CompletedProcess[str] | tuple[int, str, str]]


@dataclass(frozen=True)
class GraphNode:
    """策略图节点（note / strategy / signal / risk）。"""

    node_id: str
    kind: str
    label: str
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class GraphEdge:
    """策略图有向边，证据边附带可核对的真实文件行号。"""

    source: str
    target: str
    relation: str
    book: str = ""
    filename: str = ""
    heading: str = ""
    start_line: int = 0
    end_line: int = 0
    point: str = ""
    origin: str = "local"  # "sag_fast" 或 "local"
    score: int = 1


@dataclass
class StrategyGraph:
    """跨 23 本书分层策略图：note -> strategy -> signal -> risk。"""

    nodes: dict[str, GraphNode] = field(default_factory=dict)
    edges: list[GraphEdge] = field(default_factory=list)
    outgoing: dict[str, list[GraphEdge]] = field(default_factory=dict)
    incoming: dict[str, list[GraphEdge]] = field(default_factory=dict)

    def add_node(self, node: GraphNode) -> None:
        self.nodes[node.node_id] = node

    def add_edge(self, edge: GraphEdge) -> None:
        self.edges.append(edge)
        self.outgoing.setdefault(edge.source, []).append(edge)
        self.incoming.setdefault(edge.target, []).append(edge)

    def note_count(self) -> int:
        return sum(1 for n in self.nodes.values() if n.kind == "note")

    def covered_books_for_strategy(self, strategy: str) -> set[str]:
        """沿 strategy -> signal -> risk 遍历，统计实际覆盖的真实书目集合。"""
        strat_id = f"strategy:{strategy}"
        if strat_id not in self.nodes:
            return set()

        signal_ids = [
            e.target for e in self.outgoing.get(strat_id, ()) if e.relation == "HAS_SIGNAL"
        ]
        risk_ids: list[str] = []
        for sig_id in signal_ids:
            for e in self.outgoing.get(sig_id, ()):
                if e.relation == "HAS_RISK" and e.target not in risk_ids:
                    risk_ids.append(e.target)

        books: set[str] = set()
        for target_id in [*signal_ids, *risk_ids]:
            for edge in self.incoming.get(target_id, ()):
                if edge.book:
                    books.add(edge.book)
        return books


# 进程内有界 LRU + TTL 缓存
_CACHE_LOCK = threading.Lock()
_CACHE: OrderedDict[tuple[str, str, bool], tuple[float, dict[str, Any]]] = OrderedDict()


def clear_graph_cache() -> None:
    """清空策略图查询缓存。"""
    with _CACHE_LOCK:
        _CACHE.clear()


def get_graph_cache_stats() -> dict[str, int]:
    """返回当前缓存条目数与容量上限。"""
    with _CACHE_LOCK:
        return {"size": len(_CACHE), "max_entries": CACHE_MAX_ENTRIES}


def _clone_result(payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "mode": payload["mode"],
        "books": payload["books"],
        "evidence": [dict(item) for item in payload["evidence"]],
    }


def _resolve_sag_binary() -> str:
    found = shutil.which("sag")
    if found:
        return found
    local_bin = Path.home() / ".local" / "bin" / "sag"
    if local_bin.is_file() and os.access(local_bin, os.X_OK):
        return str(local_bin)
    return "sag"


def _sanitize_text(value: Any, max_chars: int) -> str:
    if not isinstance(value, str):
        return ""
    cleaned = _CTRL_RE.sub(" ", value)
    cleaned = _WS_RE.sub(" ", cleaned).strip()
    if len(cleaned) > max_chars:
        cleaned = cleaned[: max_chars - 1].rstrip() + "…"
    return cleaned


def _to_short_point(
    raw_text: str,
    tag: str,
    max_chars: int = MAX_POINT_CHARS,
    focus_re: re.Pattern[str] | None = None,
) -> str:
    """将真实笔记行转为带【信号】或【风险/反例】标签的中性短释义。"""
    parts: list[str] = []
    for raw_line in raw_text.splitlines():
        line = _CTRL_RE.sub(" ", raw_line).strip()
        if not line:
            continue
        line = _MD_PREFIX_RE.sub("", line)
        line = _MD_INLINE_RE.sub("", line)
        line = _WS_RE.sub(" ", line).strip()
        if not line or not _SUBSTANTIVE_RE.search(line):
            continue
        if _BOILERPLATE_HEADING_RE.match(line):
            continue
        parts.append(line)

    if not parts:
        return ""

    if focus_re is not None and len(parts) > 1:
        matched = [p for p in parts if focus_re.search(p)]
        if matched:
            others = [p for p in parts if not focus_re.search(p)]
            parts = matched + others

    merged = "；".join(parts)
    merged = re.sub(r"([。！？；;])；+", r"\1", merged)
    merged = re.sub(r"([:：])；+", r"\1", merged)
    for pattern, replacement in _DIRECTIVE_REPLACEMENTS:
        merged = pattern.sub(replacement, merged)
    merged = _WS_RE.sub(" ", merged).strip(" ；;。")
    if not merged or not _SUBSTANTIVE_RE.search(merged):
        return ""

    prefixed = f"【{tag}】{merged}"
    if len(prefixed) > max_chars:
        cut = prefixed[: max_chars - 1]
        for sep in ("。", "；", "，"):
            idx = cut.rfind(sep)
            if idx >= max_chars // 2:
                return cut[: idx + 1]
        return cut.rstrip() + "…"
    return prefixed


def _format_locator(filename: str, heading: str, start_line: int, end_line: int) -> str:
    line_tag = f"L{start_line}" if start_line == end_line else f"L{start_line}-L{end_line}"
    clean_heading = _sanitize_text(heading, MAX_LOCATOR_CHARS - len(filename) - 18)
    if clean_heading:
        raw = f"{filename} / {clean_heading}（{line_tag}）"
    else:
        raw = f"{filename}（{line_tag}）"
    return _sanitize_text(raw, MAX_LOCATOR_CHARS)


def _validate_strategy(strategy: Any) -> str:
    if not isinstance(strategy, str) or strategy not in ALLOWED_STRATEGIES:
        raise ValueError("strategy 必须为 breakout 或 pullback")
    return strategy


def _default_sag_runner(cmd: list[str], timeout_sec: float) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        shell=False,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout_sec,
        check=False,
        env={
            "PATH": os.environ.get("PATH", ""),
            "HOME": os.environ.get("HOME", ""),
            "LANG": os.environ.get("LANG", "C.UTF-8"),
        },
    )


def _run_sag_fast_for_strategy(
    strategy: str,
    notes_dir: Path,
    runner: SagRunner | None = None,
) -> list[dict[str, Any]]:
    """只读调用本机 sag --mode fast --json（限定 notes_dir），返回核验后的行块列表。"""
    resolved_root = notes_dir.resolve(strict=False)
    if not resolved_root.is_dir():
        return []

    binary = _resolve_sag_binary()
    exec_fn = runner or _default_sag_runner
    verified_hits: list[dict[str, Any]] = []

    for role, query in STRATEGY_SAG_QUERIES[strategy]:
        cmd = [
            binary,
            "--mode",
            "fast",
            "--json",
            "--timeout",
            str(max(1, int(round(SAG_FAST_TIMEOUT_SEC)))),
            "--max-results",
            str(SAG_FAST_MAX_RESULTS),
            "--path",
            str(resolved_root),
            "--",
            query,
        ]
        try:
            proc = exec_fn(cmd, SAG_FAST_TIMEOUT_SEC)
            if isinstance(proc, tuple):
                rc, stdout, _stderr = proc
            else:
                rc, stdout = proc.returncode, proc.stdout or ""
            if rc != 0 or not stdout.strip():
                continue
            payload = json.loads(stdout)
            if not isinstance(payload, dict) or payload.get("protocol_version") != 2:
                continue
            rows = payload.get("results")
            if not isinstance(rows, list):
                continue
        except Exception:
            continue

        for row in rows:
            if not isinstance(row, Mapping):
                continue
            raw_path = row.get("absolute_path") or row.get("path")
            if not isinstance(raw_path, str) or not raw_path.strip():
                continue
            candidate = Path(raw_path).expanduser().resolve(strict=False)
            try:
                candidate.relative_to(resolved_root)
            except ValueError:
                continue
            if candidate.name not in BOOK_CATALOG or not candidate.is_file():
                continue

            start_line = row.get("start_line")
            end_line = row.get("end_line")
            content = row.get("content")
            if (
                isinstance(start_line, bool)
                or isinstance(end_line, bool)
                or not isinstance(start_line, int)
                or not isinstance(end_line, int)
                or start_line <= 0
                or start_line > end_line
                or not isinstance(content, str)
            ):
                continue
            if not _SUBSTANTIVE_RE.search(_MD_INLINE_RE.sub("", content)):
                continue

            try:
                file_lines = candidate.read_text(encoding="utf-8").splitlines()
            except OSError:
                continue
            if end_line > len(file_lines):
                continue

            actual_slice = "\n".join(file_lines[start_line - 1 : end_line])
            actual_norm = _WS_RE.sub("", actual_slice)
            claimed_norm = _WS_RE.sub("", content)
            if not actual_norm or not claimed_norm:
                continue
            probe = claimed_norm[: min(12, len(claimed_norm))]
            if probe not in actual_norm and actual_norm[: min(12, len(actual_norm))] not in claimed_norm:
                continue

            verified_hits.append(
                {
                    "role": role,
                    "filename": candidate.name,
                    "book": BOOK_CATALOG[candidate.name],
                    "heading": row.get("heading") if isinstance(row.get("heading"), str) else "",
                    "start_line": start_line,
                    "end_line": end_line,
                    "text": actual_slice,
                }
            )

    return verified_hits


def _extract_sections_with_lines(lines: Sequence[str]) -> list[tuple[int, str, str]]:
    """逐行记录 (1-based line_no, 当前小节标题, 行正文)，跳过纯标题和分割线。"""
    current_heading = ""
    records: list[tuple[int, str, str]] = []
    for idx, raw_line in enumerate(lines, start=1):
        stripped = raw_line.strip()
        if not stripped:
            continue
        m = _HEADING_RE.match(stripped)
        if m:
            current_heading = _MD_INLINE_RE.sub("", m.group(2)).strip()
            continue
        if not _SUBSTANTIVE_RE.search(_MD_INLINE_RE.sub("", stripped)):
            continue
        if _BOILERPLATE_HEADING_RE.match(_MD_PREFIX_RE.sub("", stripped).strip()):
            continue
        records.append((idx, current_heading, stripped))
    return records


def build_strategy_graph(
    notes_dir: Path | str | None = None,
    *,
    sag_hits_by_strategy: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
) -> StrategyGraph:
    """扫描 读书笔记/策略检索 中 23 册笔记并融合可选 SAG 快搜结果，构建四层策略图。"""
    root = Path(notes_dir).expanduser().resolve(strict=False) if notes_dir else DEFAULT_NOTES_DIR.resolve(strict=False)
    graph = StrategyGraph()

    # 1. 注册策略、信号、风险三层领域节点及内部骨架边
    for strat_key, spec in STRATEGY_SCHEMA.items():
        strat_id = f"strategy:{strat_key}"
        graph.add_node(GraphNode(strat_id, "strategy", spec["label"]))
        for sig_id, sig_label, _sig_re in spec["signals"]:
            graph.add_node(GraphNode(sig_id, "signal", sig_label))
            graph.add_edge(GraphEdge(strat_id, sig_id, "HAS_SIGNAL"))
        for risk_id, risk_label, _risk_re in spec["risks"]:
            if risk_id not in graph.nodes:
                graph.add_node(GraphNode(risk_id, "risk", risk_label))
            for sig_id, _sig_label, _sig_re in spec["signals"]:
                graph.add_edge(GraphEdge(sig_id, risk_id, "HAS_RISK"))

    # 2. 扫描本地 23 册真实笔记并建 note 节点与可核对行号证据边
    for filename, book in BOOK_CATALOG.items():
        file_path = root / filename
        if not file_path.is_file():
            continue
        try:
            lines = file_path.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue

        note_id = f"note:{filename}"
        graph.add_node(
            GraphNode(
                note_id,
                "note",
                book,
                meta={"filename": filename, "total_lines": len(lines)},
            )
        )
        records = _extract_sections_with_lines(lines)

        for strat_key, spec in STRATEGY_SCHEMA.items():
            strat_id = f"strategy:{strat_key}"
            matched_strategy = False

            # 匹配该策略下的信号证据行（每个信号节点每本书最多取 1 条最具代表性的真实行）
            for sig_id, _sig_label, sig_re in spec["signals"]:
                for line_no, heading, text in records:
                    if sig_re.search(text):
                        point = _to_short_point(text, "信号")
                        if not point:
                            continue
                        graph.add_edge(
                            GraphEdge(
                                source=note_id,
                                target=sig_id,
                                relation="EVIDENCE_FOR",
                                book=book,
                                filename=filename,
                                heading=heading,
                                start_line=line_no,
                                end_line=line_no,
                                point=point,
                                origin="local",
                                score=2,
                            )
                        )
                        matched_strategy = True
                        break

            # 匹配该策略下的风险/反例证据行
            for risk_id, _risk_label, risk_re in spec["risks"]:
                for line_no, heading, text in records:
                    if risk_re.search(text):
                        point = _to_short_point(text, "风险/反例")
                        if not point:
                            continue
                        graph.add_edge(
                            GraphEdge(
                                source=note_id,
                                target=risk_id,
                                relation="COUNTER_FOR",
                                book=book,
                                filename=filename,
                                heading=heading,
                                start_line=line_no,
                                end_line=line_no,
                                point=point,
                                origin="local",
                                score=3 if ("反例" in text or "假突破" in text or "失效" in text) else 2,
                            )
                        )
                        matched_strategy = True
                        break

            if matched_strategy:
                graph.add_edge(
                    GraphEdge(
                        source=note_id,
                        target=strat_id,
                        relation="SUPPORTS_STRATEGY",
                        book=book,
                        filename=filename,
                    )
                )

    # 3. 融合本机 sag --mode fast 命中的高优先级行块边
    if sag_hits_by_strategy:
        for strat_key, hits in sag_hits_by_strategy.items():
            if strat_key not in STRATEGY_SCHEMA:
                continue
            spec = STRATEGY_SCHEMA[strat_key]
            default_sig_id = spec["signals"][0][0]
            default_risk_id = spec["risks"][0][0]
            for hit in hits:
                filename = str(hit.get("filename", ""))
                book = str(hit.get("book", ""))
                note_id = f"note:{filename}"
                if note_id not in graph.nodes:
                    continue
                role = hit.get("role")
                raw_text = str(hit.get("text", ""))
                heading = str(hit.get("heading", ""))
                start_line = int(hit.get("start_line", 0))
                end_line = int(hit.get("end_line", 0))
                if role == "risk":
                    target_id = default_risk_id
                    matched_re = spec["risks"][0][2]
                    for rid, _rlabel, rre in spec["risks"]:
                        if rre.search(raw_text):
                            target_id = rid
                            matched_re = rre
                            break
                    point = _to_short_point(raw_text, "风险/反例", focus_re=matched_re)
                    if not point:
                        continue
                    graph.add_edge(
                        GraphEdge(
                            source=note_id,
                            target=target_id,
                            relation="COUNTER_FOR",
                            book=book,
                            filename=filename,
                            heading=heading,
                            start_line=start_line,
                            end_line=end_line,
                            point=point,
                            origin="sag_fast",
                            score=10,
                        )
                    )
                else:
                    target_id = default_sig_id
                    matched_re = spec["signals"][0][2]
                    for sid, _slabel, sre in spec["signals"]:
                        if sre.search(raw_text):
                            target_id = sid
                            matched_re = sre
                            break
                    point = _to_short_point(raw_text, "信号", focus_re=matched_re)
                    if not point:
                        continue
                    graph.add_edge(
                        GraphEdge(
                            source=note_id,
                            target=target_id,
                            relation="EVIDENCE_FOR",
                            book=book,
                            filename=filename,
                            heading=heading,
                            start_line=start_line,
                            end_line=end_line,
                            point=point,
                            origin="sag_fast",
                            score=10,
                        )
                    )

    return graph


def _select_diverse_evidence(
    graph: StrategyGraph,
    strategy: str,
    *,
    extra_terms: Sequence[str] = (),
    prefer_exclude_books: Sequence[str] = (),
) -> list[dict[str, str]]:
    """沿 strategy -> signal -> risk 遍历，选出最多 4 个不同书目的证据且必含风险/反例。"""
    strat_id = f"strategy:{strategy}"
    signal_ids = [
        e.target for e in graph.outgoing.get(strat_id, ()) if e.relation == "HAS_SIGNAL"
    ]
    risk_ids: list[str] = []
    for sig_id in signal_ids:
        for e in graph.outgoing.get(sig_id, ()):
            if e.relation == "HAS_RISK" and e.target not in risk_ids:
                risk_ids.append(e.target)

    signal_edges: list[GraphEdge] = []
    for sig_id in signal_ids:
        signal_edges.extend(
            e for e in graph.incoming.get(sig_id, ()) if e.relation == "EVIDENCE_FOR"
        )

    risk_edges: list[GraphEdge] = []
    for risk_id in risk_ids:
        risk_edges.extend(
            e for e in graph.incoming.get(risk_id, ()) if e.relation == "COUNTER_FOR"
        )

    # 优先展示与本次日线量价信号直接相关的段落，再参考个股特征词、跨卡去重与图权重。
    base_terms = (
        ("突破", "放量", "成交量", "阻力", "假突破")
        if strategy == "breakout"
        else ("回踩", "回抽", "回调", "支撑", "缩量", "跌破", "回档")
    )
    clean_extra = tuple(t for t in extra_terms if isinstance(t, str) and t.strip())
    exclude_set = set(b for b in prefer_exclude_books if isinstance(b, str) and b.strip())

    def sort_key(e: GraphEdge) -> tuple[Any, ...]:
        text_hay = f"{e.point} {e.heading}"
        extra_hits = sum(word in text_hay for word in clean_extra)
        base_hits = sum(word in e.point for word in base_terms)
        is_excluded = 1 if e.book in exclude_set else 0
        is_fx = 1 if "外汇" in e.book else 0
        return (
            is_excluded,
            is_fx,
            -(extra_hits * 3 + base_hits),
            e.origin != "sag_fast",
            -e.score,
            e.filename,
            e.start_line,
        )

    signal_edges.sort(key=sort_key)
    risk_edges.sort(key=sort_key)

    selected: list[GraphEdge] = []
    used_books: set[str] = set()

    # 先保底选 2 条不同书目的风险/反例（至少保证结果包含风险），再选最多 2 条不同书目的信号，不足 4 条再补齐
    target_risk = 2
    target_signal = 2

    chosen_risks: list[GraphEdge] = []
    for edge in risk_edges:
        if edge.book in used_books:
            continue
        chosen_risks.append(edge)
        used_books.add(edge.book)
        if len(chosen_risks) >= target_risk:
            break

    chosen_signals: list[GraphEdge] = []
    for edge in signal_edges:
        if edge.book in used_books:
            continue
        chosen_signals.append(edge)
        used_books.add(edge.book)
        if len(chosen_signals) >= target_signal:
            break

    # 若信号不足 2 条或风险不足 2 条，用剩余不同书目补齐至最多 4 条
    selected.extend(chosen_signals)
    selected.extend(chosen_risks)
    if len(selected) < MAX_EVIDENCE_ITEMS:
        for edge in [*signal_edges, *risk_edges]:
            if edge.book in used_books:
                continue
            selected.append(edge)
            used_books.add(edge.book)
            if len(selected) >= MAX_EVIDENCE_ITEMS:
                break

    return [
        {
            "book": edge.book,
            "locator": _format_locator(edge.filename, edge.heading, edge.start_line, edge.end_line),
            "point": edge.point,
        }
        for edge in selected[:MAX_EVIDENCE_ITEMS]
    ]


def query_graph(
    strategy: str,
    *,
    notes_dir: Path | str | None = None,
    runner: SagRunner | None = None,
    use_sag_fast: bool = True,
    use_cache: bool = True,
    extra_terms: Sequence[str] | None = None,
    prefer_exclude_books: Sequence[str] | None = None,
) -> dict[str, Any]:
    """查询跨 23 本书策略图（breakout 或 pullback）。

    返回：
        {
            "mode": str,  # 中文来源说明（诚实标注本机 SAG 快搜 + 本机建图或纯本地降级）
            "books": int, # 策略图实际覆盖的书目册数
            "evidence": [{"book": str, "locator": str, "point": str}], # 最多 4 个不同书目且含风险
        }
    """
    checked_strategy = _validate_strategy(strategy)
    root = Path(notes_dir).expanduser().resolve(strict=False) if notes_dir else DEFAULT_NOTES_DIR.resolve(strict=False)
    extra_tuple = tuple(t.strip() for t in (extra_terms or ()) if isinstance(t, str) and t.strip())
    exclude_tuple = tuple(sorted({b.strip() for b in (prefer_exclude_books or ()) if isinstance(b, str) and b.strip()}))
    cache_key = (checked_strategy, str(root), bool(use_sag_fast), extra_tuple, exclude_tuple)

    # 仅在未注入自定义 runner 且启用缓存时读取有界缓存
    if use_cache and runner is None:
        now = time.monotonic()
        with _CACHE_LOCK:
            hit = _CACHE.get(cache_key)
            if hit is not None:
                expire_at, cached_payload = hit
                if expire_at > now:
                    _CACHE.move_to_end(cache_key)
                    return _clone_result(cached_payload)
                _CACHE.pop(cache_key, None)

    sag_hits: list[dict[str, Any]] = []
    if use_sag_fast:
        sag_hits = _run_sag_fast_for_strategy(checked_strategy, root, runner=runner)

    graph = build_strategy_graph(
        root,
        sag_hits_by_strategy={checked_strategy: sag_hits} if sag_hits else None,
    )
    covered_books = graph.covered_books_for_strategy(checked_strategy)
    evidence = _select_diverse_evidence(
        graph,
        checked_strategy,
        extra_terms=extra_tuple,
        prefer_exclude_books=exclude_tuple,
    )
    mode = MODE_SAG_FAST_AND_LOCAL_GRAPH if sag_hits else MODE_LOCAL_GRAPH_ONLY

    result: dict[str, Any] = {
        "mode": mode,
        "books": len(covered_books),
        "evidence": evidence,
    }

    if use_cache and runner is None:
        with _CACHE_LOCK:
            _CACHE[cache_key] = (time.monotonic() + CACHE_TTL_SEC, _clone_result(result))
            _CACHE.move_to_end(cache_key)
            while len(_CACHE) > CACHE_MAX_ENTRIES:
                _CACHE.popitem(last=False)

    return result
