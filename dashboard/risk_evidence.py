"""跨书风控证据检索与本机 SAG 快速检索适配（无外部服务依赖、失败自动回退静态）。

接口约定：
- get_evidence(event, period="snapshot", ...) -> {"source": "static"|"sag2", "evidence": [...], "warning": "..."}
- 仅接受脱敏后的 event（touch / below / recovered）与 period（snapshot），严禁传入标的、价格、数量或持仓。
- 当未传显式 config 且环境变量 RISK_SAG_FAST=1 时，自动启用限定 读书笔记/策略检索 目录的本机 SAG fast 检索。
- 本机已核实协议：sag --mode fast --json 返回 protocol_version=2，results 含 absolute_path、heading、start_line、end_line、content。
- 严格校验路径白名单、23 册笔记文件名白名单及真实文件行号，并转为短释义避免输出直接交易指令；任何异常均安全回退静态依据。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

ALLOWED_EVENTS = frozenset({"touch", "below", "recovered"})
ALLOWED_PERIODS = frozenset({"snapshot"})

ENV_RISK_SAG_FAST = "RISK_SAG_FAST"
DEFAULT_STRATEGY_NOTES_DIR = (
    Path(__file__).resolve().parent.parent / "读书笔记" / "策略检索"
)

MIN_TIMEOUT_SEC = 0.2
MAX_TIMEOUT_SEC = 15.0
DEFAULT_TIMEOUT_SEC = 8.0
MIN_MAX_RESULTS = 1
MAX_MAX_RESULTS = 20
DEFAULT_MAX_RESULTS = 5
MAX_LOCATOR_CHARS = 120
MAX_POINT_CHARS = 120

FAST_MODE_NOTICE = "当前为本机 SAG 快速检索（非深度模式），仅作跨书定位参考，不构成交易指令。"

# 23 本已精读笔记白名单（文件名 -> 权威书名），用于本地溯源与 SAG 来源校验。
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

# 脱敏查询词：仅由事件与周期决定，适配 FTS5 本地快速索引，绝不含标的、价格、数量或持仓。
EVENT_QUERIES: dict[tuple[str, str], str] = {
    ("touch", "snapshot"): "止损 支撑",
    ("below", "snapshot"): "跌破 止损",
    ("recovered", "snapshot"): "假突破 收回",
}

# 基于 读书笔记/*.md 一手核对的本地可溯源证据库（每类事件均包含支持依据与反例/边界）。
STATIC_EVIDENCE: dict[str, tuple[dict[str, str], ...]] = {
    "touch": (
        {
            "book": "《笑傲牛熊》",
            "locator": "第6章 231-233页（笔记 00 笑傲牛熊.md）",
            "point": "【依据/反例】初始止损宜设在前期支撑低点下方并避开整数或0.5元关口以防被密集买盘区的正常震荡扫出；反例为1986年USX公司，机械固定10%-15%百分比止损易在正常洗盘中提前离场。",
        },
        {
            "book": "《以交易为生II：卖出的艺术》",
            "locator": "第5章 单元0066-0071（笔记 16 以交易为生II：卖出的艺术.md）",
            "point": "【依据】入场前须写明保护性止损位，止损是单行道（做多只可上移、不可下调）；不要把止损紧贴前低下方1个最小价位，避免盘中长下影“钓鱼线”集中扫损。",
        },
        {
            "book": "《专业投机原理（珍藏版）》",
            "locator": "第1章 单元0006、第2章 单元0007（笔记 18 专业投机原理（珍藏版）.md）",
            "point": "【依据】下单前须先界定“哪个价位证明判断错误”；触及预设边界时应按原计划核查并避免临时找借口或摊平，鳄鱼原则警示犯错后越挣扎损失越易扩大。",
        },
        {
            "book": "《对冲基金奇才》",
            "locator": "第12章 单元0022（笔记 07 对冲基金奇才.md）",
            "point": "【反例/替代】乔·维迪奇认为机械挂死止损单易在最低点被扫，改用心理评估位先减仓20%以打破“怕认错不敢卖”的僵局；但该做法依赖实时盯盘与高度自律，不适合新手。",
        },
        {
            "book": "《通向财务自由之路（珍藏版）》",
            "locator": "第10章 单元0018（笔记 19 通向财务自由之路（珍藏版）.md）",
            "point": "【边界】预设止损用于界定单笔最大风险1R并与常规噪音隔离；A股存在T+1与隔夜跳空限制，快照触及防守位仅提示核查原计划，不保证按该价位成交。",
        },
    ),
    "below": (
        {
            "book": "《笑傲牛熊》",
            "locator": "第2章 53页、第6章 217-229页（笔记 00 笑傲牛熊.md）",
            "point": "【依据】向下跌破支撑下限不以放量为前提，缩量破位同样危险；跌入第四阶段后不应以低市盈率、高股息或账面浮亏为由死守，更不可向下摊薄。",
        },
        {
            "book": "《以交易为生II：卖出的艺术》",
            "locator": "第5章 单元0066-0068（笔记 16 以交易为生II：卖出的艺术.md）",
            "point": "【依据/边界】保护性退出用于原买入假设被证伪时果断控损，且卖出重成交而非限价；边界在于A股遇连续跌停或大幅跳空低开时，实际成交价可能远低于原防守位。",
        },
        {
            "book": "《笑傲股市》",
            "locator": "第10章 单元0015（笔记 01 笑傲股市.md）",
            "point": "【依据/反例】作者以买入价下方7%-8%设硬性止损上限，用“若手持现金现在是否会买”破除成本偏见，并举2000年思科下跌途中补仓为反例；该比例源自美股，A股需本地验证。",
        },
        {
            "book": "《投资心理学（原书第5版）》",
            "locator": "第3章 单元0028-0035、第4章 单元0041-0046（笔记 06 投资心理学（原书第5版）.md）",
            "point": "【依据】处置效应与翻本效应会诱使人在跌破防守位后拖延止损或冒险加码，把短线失败悄悄拖成长线持有；应保留原计划与放宽记录，避免事后改写理由。",
        },
        {
            "book": "《对冲基金奇才》",
            "locator": "第2章 单元0012、第5章 单元0015、心得25 单元0050（笔记 07 对冲基金奇才.md）",
            "point": "【反例/边界】桥水戴利奥靠15个以上低相关资产分散控回撤而非单笔价格止损，长线价值策略在基本面未证伪时套用机械短期止损可能被洗在底部；但前提是组合充分分散且投资理由仍成立。",
        },
    ),
    "recovered": (
        {
            "book": "《笑傲牛熊》",
            "locator": "第6章 240-241页（笔记 00 笑傲牛熊.md）",
            "point": "【依据】跌破止损后若重新站回关键位，可将此前止损视为“保险费”并按新条件重新评估（如1986年底沃尔玛触及21.875元止损后站回25元买回），但应保留首次越线记录。",
        },
        {
            "book": "《专业投机原理（珍藏版）》",
            "locator": "第7章 单元0012（笔记 18 专业投机原理（珍藏版）.md）",
            "point": "【依据/反例】价格短暂击穿前低后迅速折返可能是场内“清除止损”引发的2B假破位；反例在于流动性差或突发政策消息冲击下，2B反转易反复“挨耳光”，不可仅凭单次快照认定反转成立。",
        },
        {
            "book": "《技术分析（原书第4版）》",
            "locator": "第1章 单元0020-0021、第5章 单元0047（笔记 10 技术分析（原书第4版）.md）",
            "point": "【边界】有效突破或收复须结合标的波动率、成交量与时间持续性（至少观察收盘与多日维持），单次盘中快照收复不能替代收盘确认，也不自动证明下跌风险解除。",
        },
        {
            "book": "《以交易为生II：卖出的艺术》",
            "locator": "第9章 单元0193-0196、第10章 单元0197-0200（笔记 16 以交易为生II：卖出的艺术.md）",
            "point": "【反例】向下假破位迅速收回虽可能是洗盘信号，但若随后再次跌破前低（“巴斯克威尔猎犬”信号），说明基本面或供需发生严重恶化，切忌把短暂收复当成安全保证。",
        },
        {
            "book": "《投资交易心理分析》",
            "locator": "第1章 单元0010-0019、第10章 单元0094-0102（笔记 22 投资交易心理分析.md）",
            "point": "【依据】价格收复后易出现侥幸心理与执行一致性缺失（如顺势放宽原防守位或冲动加仓），应按原书面计划复核并维持既有风控纪律。",
        },
    ),
}

_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]+")
_WS_RE = re.compile(r"\s+")
_MD_PREFIX_RE = re.compile(r"^\s*(?:[#>*+-]+|\d+[.)、])\s*")
_MD_INLINE_RE = re.compile(r"[*_`~]+")
_SUBSTANTIVE_RE = re.compile(r"[\u4e00-\u9fffA-Za-z0-9]")

# 将原书或笔记中的强烈命令式措辞中性化，避免界面直接展示“下单/买卖指令”。
_DIRECTIVE_REPLACEMENTS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?:立刻|立即|马上|无条件|果断)(?:全仓|满仓)?(?:买入|买进|建仓|加仓|抄底)"), "按计划评估观察机会"),
    (re.compile(r"(?:立刻|立即|马上|无条件|果断)(?:全部)?(?:卖出|平仓|清仓|砍仓|离场|出局|止损)"), "按预设纪律评估退出与控损"),
    (re.compile(r"(?:必须|务必|应当|应)(?:全仓|重仓)?(?:跟进|买入|卖出|清仓|止损|离场)"), "宜结合原计划复核应对"),
    (re.compile(r"绝不(?:买入|持有|卖空|做多|做空)"), "提示回避该类情形"),
    (re.compile(r"反手(?:做空|做多|买入|卖出)"), "反向观察思路"),
    (re.compile(r"自动下单"), "人工核对计划"),
)

_BOILERPLATE_HEADING_RE = re.compile(r"^(?:推理与核心观点|核心观点|核心结论|原文要点|核心问题)[:：]?$")


@dataclass(frozen=True)
class SAG2Config:
    """只读 SAG2 适配配置（不启用外部服务，仅支持纯本地 fast 索引模式）。"""

    enabled: bool = False
    allowed_paths: tuple[str, ...] = ()
    binary: str = "sag"
    timeout_sec: float = DEFAULT_TIMEOUT_SEC
    max_results: int = DEFAULT_MAX_RESULTS
    mode: str = "fast"


Sag2Retriever = Callable[[str, str, SAG2Config], Sequence[Mapping[str, Any]]]
Sag2Runner = Callable[[list[str], float], subprocess.CompletedProcess[str] | tuple[int, str, str]]
Sag2Parser = Callable[[str], Sequence[Mapping[str, Any]]]


def _resolve_sag_binary() -> str:
    found = shutil.which("sag")
    if found:
        return found
    local_bin = Path.home() / ".local" / "bin" / "sag"
    if local_bin.is_file() and os.access(local_bin, os.X_OK):
        return str(local_bin)
    return "sag"


def resolve_default_sag2_config() -> SAG2Config | None:
    """当环境 RISK_SAG_FAST=1 时，返回限定 读书笔记/策略检索 的本地快速检索配置。"""
    if os.environ.get(ENV_RISK_SAG_FAST, "").strip() != "1":
        return None
    return SAG2Config(
        enabled=True,
        allowed_paths=(str(DEFAULT_STRATEGY_NOTES_DIR),),
        binary=_resolve_sag_binary(),
        timeout_sec=DEFAULT_TIMEOUT_SEC,
        max_results=DEFAULT_MAX_RESULTS,
        mode="fast",
    )


def validate_event_period(event: Any, period: Any) -> tuple[str, str]:
    """严格校验 event 与 period，拒绝任何非预期类型或取值。"""
    if not isinstance(event, str) or event not in ALLOWED_EVENTS:
        raise ValueError("event 必须为 touch、below 或 recovered")
    if not isinstance(period, str) or period not in ALLOWED_PERIODS:
        raise ValueError("period 必须为 snapshot")
    return event, period


def _sanitize_text(value: Any, max_chars: int) -> str:
    """清洗来自外部或笔记的不可信文本，剥离控制字符并截断长度。"""
    if not isinstance(value, str):
        return ""
    cleaned = _CTRL_RE.sub(" ", value)
    cleaned = _WS_RE.sub(" ", cleaned).strip()
    if len(cleaned) > max_chars:
        cleaned = cleaned[: max_chars - 1].rstrip() + "…"
    return cleaned


def _to_neutral_short_point(raw_text: Any, max_chars: int = MAX_POINT_CHARS) -> str:
    """将命中的笔记正文转为简短中性书摘释义，过滤分割线并避免直接交易指令。"""
    if not isinstance(raw_text, str):
        return ""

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

    merged = "；".join(parts)
    merged = re.sub(r"([。！？；;])；+", r"\1", merged)
    for pattern, replacement in _DIRECTIVE_REPLACEMENTS:
        merged = pattern.sub(replacement, merged)
    merged = _WS_RE.sub(" ", merged).strip(" ；;。")
    if not merged or not _SUBSTANTIVE_RE.search(merged):
        return ""

    prefixed = f"书摘参考：{merged}"
    if len(prefixed) > max_chars:
        # 优先在句号/分号处优雅截断
        cut = prefixed[: max_chars - 1]
        for sep in ("。", "；", "，"):
            idx = cut.rfind(sep)
            if idx >= max_chars // 2:
                return cut[: idx + 1]
        return cut.rstrip() + "…"
    return prefixed


def _normalize_allowed_roots(allowed_paths: Sequence[str]) -> list[Path]:
    roots: list[Path] = []
    for raw in allowed_paths:
        if not isinstance(raw, str) or not raw.strip():
            continue
        roots.append(Path(raw).expanduser().resolve(strict=False))
    return roots


def _is_within_roots(candidate: Path, roots: Sequence[Path]) -> bool:
    for root in roots:
        try:
            candidate.relative_to(root)
            return True
        except ValueError:
            continue
    return False


def _validate_positive_line_number(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return None
    return value


def _read_file_lines_slice(
    file_path: Path,
    start_line: int,
    end_line: int,
) -> list[str] | None:
    """核实文件真实存在且 start_line..end_line 落在真实行数范围内，返回对应行切片。"""
    if start_line > end_line or not file_path.is_file():
        return None
    try:
        lines = file_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    if end_line > len(lines):
        return None
    return lines[start_line - 1 : end_line]


def _has_line_overlap(claimed_content: str, actual_lines: Sequence[str]) -> bool:
    """核实返回片段与真实文件对应行内容具有实质匹配，防止伪造行号。"""
    actual_norm = _WS_RE.sub("", "".join(actual_lines))
    claimed_norm = _WS_RE.sub("", claimed_content)
    if not actual_norm or not claimed_norm:
        return False
    probe = claimed_norm[: min(12, len(claimed_norm))]
    return probe in actual_norm or actual_norm[: min(12, len(actual_norm))] in claimed_norm


def parse_sag_v2_json(stdout: str) -> list[dict[str, Any]]:
    """解析本机 sag --mode fast --json（protocol_version=2）输出。"""
    try:
        payload = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise ValueError("SAG 返回非合法 JSON") from exc

    if not isinstance(payload, dict):
        raise ValueError("SAG 返回根节点必须为对象")
    if payload.get("protocol_version") != 2:
        raise ValueError(f"不支持的 SAG 协议版本: {payload.get('protocol_version')!r}")

    results = payload.get("results")
    if not isinstance(results, list):
        raise ValueError("SAG 返回缺少 results 数组")

    parsed: list[dict[str, Any]] = []
    for row in results:
        if not isinstance(row, Mapping):
            continue
        parsed.append(
            {
                "absolute_path": row.get("absolute_path"),
                "path": row.get("path"),
                "heading": row.get("heading"),
                "start_line": row.get("start_line"),
                "end_line": row.get("end_line"),
                "content": row.get("content"),
            }
        )
    return parsed


def _verify_and_normalize_item(
    raw_item: Any,
    allowed_roots: Sequence[Path],
) -> tuple[dict[str, str] | None, str]:
    """校验单条 SAG 返回记录的路径白名单、23本书白名单、实际行号与中性短释义。

    返回 (normalized_item_or_None, reason)，其中 reason 为:
    - "ok": 合法可溯源条目
    - "noise": 仅分割线或空白块（正常清洗跳过，不记异常）
    - "rejected": 越界、非白名单、行号不匹配或字段缺失
    """
    if not isinstance(raw_item, Mapping):
        return None, "rejected"

    raw_path = (
        raw_item.get("absolute_path")
        or raw_item.get("source_path")
        or raw_item.get("path")
        or raw_item.get("file")
    )
    if not isinstance(raw_path, str) or not raw_path.strip():
        return None, "rejected"

    candidate = Path(raw_path).expanduser().resolve(strict=False)
    if not _is_within_roots(candidate, allowed_roots):
        return None, "rejected"

    canonical_book = BOOK_CATALOG.get(candidate.name)
    if canonical_book is None:
        return None, "rejected"

    # 分支 A：SAG v2 协议结构（含 start_line / end_line / content）
    has_line_fields = "start_line" in raw_item or "end_line" in raw_item or "content" in raw_item
    if has_line_fields:
        raw_content = raw_item.get("content")
        if not isinstance(raw_content, str):
            return None, "rejected"
        # 先过滤纯分割线/空白块（如 "---"），视为正常清洗而非越界异常
        if not _SUBSTANTIVE_RE.search(_MD_INLINE_RE.sub("", raw_content)):
            return None, "noise"

        start_line = _validate_positive_line_number(raw_item.get("start_line"))
        end_line = _validate_positive_line_number(raw_item.get("end_line"))
        if start_line is None or end_line is None:
            return None, "rejected"

        actual_lines = _read_file_lines_slice(candidate, start_line, end_line)
        if actual_lines is None:
            return None, "rejected"
        if not _has_line_overlap(raw_content, actual_lines):
            return None, "rejected"

        # 以真实文件对应行生成短释义，避免依赖未核实文本
        point = _to_neutral_short_point("\n".join(actual_lines), MAX_POINT_CHARS)
        if not point:
            return None, "noise"

        heading = _sanitize_text(raw_item.get("heading"), MAX_LOCATOR_CHARS - 20)
        line_tag = f"L{start_line}" if start_line == end_line else f"L{start_line}-L{end_line}"
        locator = f"{heading}（{line_tag}）" if heading else f"{candidate.name}（{line_tag}）"
        locator = _sanitize_text(locator, MAX_LOCATOR_CHARS)
        return {"book": canonical_book, "locator": locator, "point": point}, "ok"

    # 分支 B：兼容高层自定义 retriever 返回的 {source_path, locator, point}
    locator = _sanitize_text(raw_item.get("locator"), MAX_LOCATOR_CHARS)
    point = _to_neutral_short_point(raw_item.get("point"), MAX_POINT_CHARS)
    if not locator or not point:
        return None, "rejected"

    return {"book": canonical_book, "locator": locator, "point": point}, "ok"


def _validate_sag2_config(config: SAG2Config) -> tuple[list[Path], float, int]:
    if config.mode != "fast":
        raise ValueError("SAG2 只读适配仅允许 mode='fast'（纯本地索引模式，不启用外部服务）")

    if isinstance(config.timeout_sec, bool) or not isinstance(config.timeout_sec, (int, float)):
        raise ValueError("SAG2 timeout_sec 非法")
    timeout = float(config.timeout_sec)
    if timeout < MIN_TIMEOUT_SEC or timeout > MAX_TIMEOUT_SEC:
        raise ValueError(f"SAG2 timeout_sec 必须在 {MIN_TIMEOUT_SEC} 至 {MAX_TIMEOUT_SEC} 秒之间")

    if isinstance(config.max_results, bool) or not isinstance(config.max_results, int):
        raise ValueError("SAG2 max_results 非法")
    if config.max_results < MIN_MAX_RESULTS or config.max_results > MAX_MAX_RESULTS:
        raise ValueError(f"SAG2 max_results 必须在 {MIN_MAX_RESULTS} 至 {MAX_MAX_RESULTS} 之间")

    roots = _normalize_allowed_roots(config.allowed_paths)
    if not roots:
        raise ValueError("SAG2 未限定允许检索的知识源目录（allowed_paths 为空）")

    return roots, timeout, config.max_results


def build_sag2_command(event: str, period: str, config: SAG2Config) -> list[str]:
    """根据本机 sag 0.4.10 已确认参数构造只读本地快速检索命令。"""
    checked_event, checked_period = validate_event_period(event, period)
    roots, timeout, max_results = _validate_sag2_config(config)

    binary = config.binary.strip() if isinstance(config.binary, str) else ""
    if not binary or any(ch in binary for ch in ("\x00", "\n", "\r")):
        raise ValueError("SAG2 CLI 路径非法")

    query = EVENT_QUERIES[(checked_event, checked_period)]
    cmd = [
        binary,
        "--mode",
        "fast",
        "--json",
        "--timeout",
        str(max(1, int(round(timeout)))),
        "--max-results",
        str(max_results),
    ]
    for root in roots:
        cmd.extend(["--path", str(root)])
    cmd.extend(["--", query])
    return cmd


def _default_cli_runner(cmd: list[str], timeout_sec: float) -> subprocess.CompletedProcess[str]:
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


def _static_payload(event: str, warning: str = "") -> dict[str, Any]:
    return {
        "source": "static",
        "evidence": [dict(item) for item in STATIC_EVIDENCE[event]],
        "warning": warning,
    }


def get_evidence(
    event: str,
    period: str = "snapshot",
    *,
    config: SAG2Config | None = None,
    retriever: Sag2Retriever | None = None,
    runner: Sag2Runner | None = None,
    parser: Sag2Parser | None = None,
) -> dict[str, Any]:
    """按事件与周期检索跨书风控证据。

    参数：
        event: 仅支持 "touch"、"below"、"recovered"。
        period: 仅支持 "snapshot"。
        config: 可选 SAG2Config；未传时若环境 RISK_SAG_FAST=1 则自动启用限定
            读书笔记/策略检索 的本地快速检索，否则直接返回本地静态证据。
        retriever: 可选高层只读检索注入点（协议无关）。
        runner: 可选 CLI 执行注入点（默认调用本机 sag --mode fast --json）。
        parser: 可选 JSON 输出解析器（默认使用已核实的 parse_sag_v2_json）。

    返回：
        {"source": "static" | "sag2", "evidence": [{"book", "locator", "point"}], "warning": str}
    """
    checked_event, checked_period = validate_event_period(event, period)

    effective_config = config if config is not None else resolve_default_sag2_config()
    if effective_config is None or not effective_config.enabled:
        return _static_payload(checked_event, warning="")

    try:
        allowed_roots, timeout, max_results = _validate_sag2_config(effective_config)
    except ValueError as exc:
        return _static_payload(
            checked_event,
            warning=f"SAG2 检索异常并已回退静态依据：{exc}",
        )

    try:
        if retriever is not None:
            raw_items = retriever(checked_event, checked_period, effective_config)
        else:
            cmd = build_sag2_command(checked_event, checked_period, effective_config)
            exec_fn = runner or _default_cli_runner
            proc = exec_fn(cmd, timeout)
            if isinstance(proc, tuple):
                returncode, stdout, stderr = proc
            else:
                returncode, stdout, stderr = proc.returncode, proc.stdout or "", proc.stderr or ""
            if returncode != 0:
                detail = _sanitize_text(stderr or stdout, 120) or f"exit={returncode}"
                raise RuntimeError(f"只读命令返回异常（{detail}）")
            parse_fn = parser or parse_sag_v2_json
            raw_items = parse_fn(stdout)
    except (subprocess.TimeoutExpired, TimeoutError):
        return _static_payload(checked_event, warning="SAG2 检索异常并已回退静态依据：检索超时")
    except FileNotFoundError:
        return _static_payload(checked_event, warning="SAG2 检索异常并已回退静态依据：未找到本地 sag 命令")
    except Exception as exc:
        detail = _sanitize_text(str(exc), 120) or type(exc).__name__
        return _static_payload(checked_event, warning=f"SAG2 检索异常并已回退静态依据：{detail}")

    if not isinstance(raw_items, Sequence) or isinstance(raw_items, (str, bytes)):
        return _static_payload(checked_event, warning="SAG2 检索异常并已回退静态依据：返回格式非法")

    verified: list[dict[str, str]] = []
    rejected = 0
    seen: set[tuple[str, str, str]] = set()
    for item in raw_items:
        norm, reason = _verify_and_normalize_item(item, allowed_roots)
        if reason == "noise":
            continue
        if norm is None:
            rejected += 1
            continue
        key = (norm["book"], norm["locator"], norm["point"])
        if key in seen:
            continue
        seen.add(key)
        verified.append(norm)
        if len(verified) >= max_results:
            break

    if not verified:
        return _static_payload(
            checked_event,
            warning="SAG2 检索异常并已回退静态依据：未命中可验证的23册笔记有效行号",
        )

    # 正常命中时使用明确的模式说明，与上方“回退静态依据”异常提示严格区分。
    warning = FAST_MODE_NOTICE
    if rejected > 0:
        warning = f"{FAST_MODE_NOTICE}（已忽略 {rejected} 条未通过白名单或行号核验的条目）"

    return {
        "source": "sag2",
        "evidence": verified,
        "warning": warning,
    }
