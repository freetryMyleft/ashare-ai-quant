"""23 册读书笔记驱动的 AI 复审精选与单股深度分析模块。

安全与边界约束：
- 仅传递脱敏量价特征与从 23 册书策略图中提取的真实书名/精简要点，绝不传递持仓账户或任意用户输入。
- AI 绝不允许篡改量化计算出的 price / entry / stop / target。
- 所有输出经禁止买卖指令与书名白名单护栏校验；未开启 RISK_NEON_CLI=1 或超时/异常时安全回落本地规则分析。
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import time
from collections import OrderedDict
from typing import Any, Callable, Sequence

if __package__:
    from . import pick_graph, risk_explanation as neon
else:
    import pick_graph, risk_explanation as neon

ALLOWED_BOOKS = frozenset(pick_graph.BOOK_CATALOG.values())

_EXTRA_FORBIDDEN_RE = re.compile(
    r"保证|必涨|稳赚|稳赢|翻倍|暴涨|全仓买|满仓干|立即买入|立刻卖出|自动下单"
)

_SINGLE_CACHE_LOCK = threading.Lock()
_SINGLE_CACHE: OrderedDict[str, tuple[float, dict[str, Any]]] = OrderedDict()
_SINGLE_CACHE_TTL_SEC = 300.0
_SINGLE_CACHE_MAX = 64

CliRunner = Callable[[list[str], str, float], tuple[int, str, str]]


def _sanitize_text(value: Any, *, max_len: int = 200) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = re.sub(r"[\x00-\x1f\x7f]+", " ", value).strip()
    if len(cleaned) < 6 or len(cleaned) > max_len:
        return None
    # 检查买卖指令前先剔除合法书名（如《以交易为生II：卖出的艺术》），防止误杀书名本身
    for_check = cleaned
    for book_title in ALLOWED_BOOKS:
        if book_title in for_check:
            for_check = for_check.replace(book_title, "《书名》")
    if _EXTRA_FORBIDDEN_RE.search(for_check):
        return None
    for pat in neon._FORBIDDEN_ACTION_PATTERNS:
        if pat.search(for_check):
            return None
    return cleaned


def _filter_books(raw_books: Any, allowed: set[str] | frozenset[str] = ALLOWED_BOOKS) -> list[str]:
    if not isinstance(raw_books, list):
        return []
    out: list[str] = []
    for b in raw_books:
        if isinstance(b, str) and b.strip() in allowed and b.strip() not in out:
            out.append(b.strip())
    return out


def _pe_band(pe_val: Any) -> str:
    if pe_val is None or isinstance(pe_val, bool):
        return "未知"
    try:
        pe = float(pe_val)
    except (TypeError, ValueError):
        return "未知"
    if pe < 0:
        return "亏损"
    if pe <= 25:
        return "低估值(0-25)"
    if pe <= 45:
        return "适中(25-45)"
    return "偏高(>45)"


def _extract_item_profile(idx: int, item: dict[str, Any]) -> dict[str, Any]:
    entry = float(item.get("entry") or 0.0)
    stop = float(item.get("stop") or 0.0)
    target = float(item.get("target") or 0.0)
    risk_pct = round((entry - stop) / entry * 100.0, 2) if entry > 0 and stop > 0 else None
    rr_ratio = (
        round((target - entry) / (entry - stop), 2)
        if entry > stop > 0 and target > entry
        else None
    )
    reason = str(item.get("reason") or "")
    signals = re.findall(r"(?:回撤[0-9.]+%|均量的[0-9.]+倍)", reason)
    evidence = ((item.get("graph") or {}).get("evidence") or [])[:4]
    book_points = []
    for ev in evidence:
        if not isinstance(ev, dict):
            continue
        book = str(ev.get("book") or "").strip()
        if book not in ALLOWED_BOOKS:
            continue
        pt = re.sub(r"\s+", " ", str(ev.get("point") or "")).strip()[:65]
        if pt:
            book_points.append({"book": book, "point": pt})
    return {
        "idx": idx,
        "strategy": "放量突破" if item.get("strategy") == "breakout" else "缩量回踩",
        "sector": str(item.get("sector_name") or "其他行业"),
        "sector_score": item.get("sector_score"),
        "tech_score": item.get("tech_score", item.get("score")),
        "score": item.get("score"),
        "risk_pct": risk_pct,
        "rr_ratio": rr_ratio,
        "pe_band": _pe_band(item.get("pe_ttm")),
        "signals": signals,
        "book_points": book_points,
    }


def _run_neon_prompt(
    prompt: str,
    *,
    timeout_sec: float = 100.0,
    runner: CliRunner | None = None,
) -> dict[str, Any]:
    exec_runner = runner or neon._default_neon_cli_runner
    cmd = neon._build_neon_cli_command(prompt)
    if "--print-timeout" in cmd:
        idx = cmd.index("--print-timeout")
        cmd[idx + 1] = f"{int(timeout_sec)}s"
    with tempfile.TemporaryDirectory() as tmp:
        rc, stdout, _stderr = exec_runner(cmd, tmp, timeout_sec + 5.0)
    if rc != 0:
        raise RuntimeError(f"CLI exited with {rc}")
    return neon._extract_cli_json_payload(stdout)


def _compact_ab_item(item: dict[str, Any], *, rank: int, eliminated_by_ai: bool | None = None) -> dict[str, Any]:
    """提取用于 A/B 对照落盘的轻量候选快照，不改动原始候选结构。"""
    ai_review = item.get("ai_review") if isinstance(item.get("ai_review"), dict) else {}
    snap: dict[str, Any] = {
        "rank": rank,
        "code": str(item.get("code") or "").strip().upper(),
        "name": str(item.get("name") or ""),
        "strategy": str(item.get("strategy") or ""),
        "sector_name": str(item.get("sector_name") or ""),
        "score": item.get("score"),
        "tech_score": item.get("tech_score", item.get("score")),
        "ai_score": ai_review.get("ai_score"),
        "price": item.get("price"),
        "entry": item.get("entry"),
        "stop": item.get("stop"),
        "target": item.get("target"),
    }
    if eliminated_by_ai is not None:
        snap["eliminated_by_ai"] = bool(eliminated_by_ai)
    return snap


def build_ab_control_snapshot(
    pool_items: Sequence[dict[str, Any]],
    selected_items: Sequence[dict[str, Any]],
    *,
    max_items: int = 5,
) -> dict[str, Any]:
    """构造 AI 书本复审精选组 vs 纯量化原始 TopN 对照组快照（旁路落盘，不影响展示结构）。"""
    pool = [dict(x) for x in (pool_items or []) if isinstance(x, dict)]
    selected = [dict(x) for x in (selected_items or []) if isinstance(x, dict)]

    # 按量化综合分降序、代码升序确定纯量化原始 TopN 对照基准
    def _quant_sort_key(row: dict[str, Any]) -> tuple[float, str]:
        raw_score = row.get("score")
        try:
            score_val = float(raw_score) if raw_score is not None and not isinstance(raw_score, bool) else float("-inf")
        except (TypeError, ValueError):
            score_val = float("-inf")
        return (-score_val, str(row.get("code") or "").strip().upper())

    limit = max(1, int(max_items or 5))
    raw_top_n = sorted(pool, key=_quant_sort_key)[:limit]
    selected_codes = [str(x.get("code") or "").strip().upper() for x in selected if x.get("code")]
    selected_code_set = set(selected_codes)
    quant_top_codes = [str(x.get("code") or "").strip().upper() for x in raw_top_n if x.get("code")]

    selected_snap = [_compact_ab_item(row, rank=i + 1) for i, row in enumerate(selected)]
    control_snap = [
        _compact_ab_item(
            row,
            rank=i + 1,
            eliminated_by_ai=(str(row.get("code") or "").strip().upper() not in selected_code_set),
        )
        for i, row in enumerate(raw_top_n)
    ]
    eliminated_snap = [row for row in control_snap if row.get("eliminated_by_ai")]
    eliminated_codes = [row["code"] for row in eliminated_snap if row.get("code")]
    overlap_count = sum(1 for c in quant_top_codes if c in selected_code_set)

    return {
        "pool_size": len(pool),
        "max_items": limit,
        "selected_codes": selected_codes,
        "quant_top5_codes": quant_top_codes,
        "eliminated_codes": eliminated_codes,
        "overlap_count": overlap_count,
        "selected": selected_snap,
        "quant_top5_control": control_snap,
        "eliminated_control": eliminated_snap,
    }


def review_and_select_picks(
    pool_items: Sequence[dict[str, Any]],
    *,
    max_items: int = 5,
    runner: CliRunner | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """结合 23 册书战法要点，由本机 AI 从跨板块候选池中复审精选 Top N。"""
    if not pool_items:
        return [], {
            "mode": "rules",
            "used_model": False,
            "pool_size": 0,
            "eliminated_note": "",
        }

    pool = [dict(x) for x in pool_items]
    fallback_items = pool[:max_items]

    if runner is None and os.getenv("RISK_NEON_CLI") != "1":
        return fallback_items, {
            "mode": "rules",
            "used_model": False,
            "pool_size": len(pool),
            "eliminated_note": "未开启 RISK_NEON_CLI=1，沿用量化多维排序",
        }

    profiles = [_extract_item_profile(i, item) for i, item in enumerate(pool)]
    prompt = (
        "不要使用工具，不要读写文件。你是严格遵循《笑傲牛熊》《笑傲股市》《走进我的交易室》"
        "《以交易为生II》《专业投机原理》等 23 册股票交易笔记的量化复审助手。\n"
        f"下面共有 {len(profiles)} 只脱敏候选股（含策略类型、所属板块及强度、量价与综合分、止损空间、盈亏比、估值区间及各自匹配的书本要点）。\n"
        f"请对照书中的趋势强度、量价配合、风险控制与假突破/缩量陷阱反例，从中复审挑选最稳健的最多 {max_items} 只并按优劣排序。\n"
        "只保留能给出个股具体依据和明确确认条件的候选，允许少选。若全部不合格，返回 selected 为空数组并说明原因。\n"
        "严格约束：1) 不得编造任何新价格或胜率；2) 严禁输出买入、卖出、加减仓、下单指令或收益承诺；"
        "3) books 只能从候选附带的书名中选择；4) 只输出合法 JSON 对象，格式如下：\n"
        '{"selected":[{"idx":0,"ai_score":88,"thesis":"结合书本战法说明入选理由(25-80字)",'
        '"risk":"结合书本反例提示失效风险(20-70字)","confirm":"次日盯盘确认条件(15-60字)",'
        '"books":["《笑傲牛熊》"]}],"eliminated_note":"简述为何淘汰其余候选(20-90字)"}\n'
        "候选列表：" + json.dumps(profiles, ensure_ascii=False)
    )

    try:
        payload = _run_neon_prompt(prompt, timeout_sec=100.0, runner=runner)
        raw_selected = payload.get("selected")
        if not isinstance(raw_selected, list):
            raise ValueError("AI 未返回有效的 selected 数组")

        chosen_indices: list[int] = []
        selected_items: list[dict[str, Any]] = []

        for entry in raw_selected:
            if not isinstance(entry, dict):
                continue
            idx = entry.get("idx")
            if isinstance(idx, bool) or not isinstance(idx, int):
                continue
            if idx < 0 or idx >= len(pool) or idx in chosen_indices:
                continue

            thesis = _sanitize_text(entry.get("thesis"), max_len=160)
            risk = _sanitize_text(entry.get("risk"), max_len=140)
            confirm = _sanitize_text(entry.get("confirm"), max_len=120)
            if not thesis or not risk or not confirm:
                continue

            ai_score_raw = entry.get("ai_score")
            if isinstance(ai_score_raw, (int, float)) and not isinstance(ai_score_raw, bool):
                ai_score = round(max(0.0, min(100.0, float(ai_score_raw))), 1)
            else:
                ai_score = float(pool[idx].get("score") or 0.0)

            books = _filter_books(entry.get("books"))
            if not books:
                books = [
                    ev["book"]
                    for ev in ((pool[idx].get("graph") or {}).get("evidence") or [])
                    if isinstance(ev, dict) and ev.get("book") in ALLOWED_BOOKS
                ][:2]

            item_copy = dict(pool[idx])
            item_copy["ai_review"] = {
                "mode": "neon",
                "ai_score": ai_score,
                "thesis": thesis,
                "risk": risk,
                "confirm": confirm,
                "books": books,
            }
            item_copy["model_note"] = f"{thesis} 风险提示：{risk}"[:160]
            chosen_indices.append(idx)
            selected_items.append(item_copy)
            if len(selected_items) >= max_items:
                break

        if raw_selected and not selected_items:
            raise ValueError("AI 返回候选未通过护栏校验")

        elim_note = _sanitize_text(payload.get("eliminated_note"), max_len=180) or (
            f"已结合 23 册书战法从 {len(pool)} 只跨板块候选中复审精选 {len(selected_items)} 只。"
        )
        return selected_items, {
            "mode": "neon",
            "used_model": True,
            "pool_size": len(pool),
            "selected_count": len(selected_items),
            "eliminated_note": elim_note,
        }
    except Exception:
        return fallback_items, {
            "mode": "rules",
            "used_model": False,
            "pool_size": len(pool),
            "eliminated_note": "AI 复审未通过护栏或暂不可用，已自动回落量化多维排序",
        }


def _build_single_terms(score_info: dict[str, Any]) -> tuple[str, ...]:
    terms: list[str] = []
    if score_info.get("strategy") == "breakout":
        terms.extend(("突破", "放量", "假突破"))
    else:
        terms.extend(("回踩", "缩量", "支撑", "止损"))
    if not score_info.get("qualified"):
        terms.extend(("破位", "纪律", "反例"))
    return tuple(dict.fromkeys(terms))


def _fallback_single_analysis(
    score_info: dict[str, Any],
    evidence: Sequence[dict[str, Any]],
) -> dict[str, Any]:
    qualified = bool(score_info.get("qualified"))
    score = float(score_info.get("score") or 0.0)
    strategy = score_info.get("strategy")
    strat_cn = "放量突破" if strategy == "breakout" else "缩量回踩" if strategy == "pullback" else "未成型的右侧结构"

    cited = [
        ev["book"]
        for ev in evidence
        if isinstance(ev, dict) and ev.get("book") in ALLOWED_BOOKS
    ][:3]

    if qualified:
        verdict = f"当前符合「{strat_cn}」筛选条件（结构分 {score:.1f}），具备右侧观察基础，但仍须等待触发位企稳确认。"
        book_match = f"量价结构贴合{'《笑傲股市》平台放量突破' if strategy == 'breakout' else '《笑傲牛熊》趋势缩量回踩支撑'}等规则要求。"
        risk_warning = "需防范缩量假突破或大盘转弱导致的跌破止损风险，严格以结构止损位作为失效边界。"
        watch_plan = "观察次日是否温和站稳条件买点；若大幅高开或盘中放量破位，应放弃跟踪。"
    else:
        reasons = score_info.get("reasons") or []
        top_reason = str(reasons[0]) if reasons else "量价与趋势未同步满足触发标准"
        verdict = f"当前暂未命中自动选股标准（结构参考分 {score:.1f}），主要受限于：{top_reason}。"
        book_match = "对照《笑傲牛熊》阶段原则与《走进我的交易室》纪律，趋势未明朗或位置不佳时宜保持耐心观察。"
        risk_warning = "在未形成明确支撑企稳前提前介入易陷入左侧接飞刀或反复洗盘风险。"
        watch_plan = "后续重点观察能否放量重返 20 日均线上方并伴随温和缩量回踩确认。"

    return {
        "mode": "rules",
        "verdict": verdict,
        "book_match": book_match,
        "risk_warning": risk_warning,
        "watch_plan": watch_plan,
        "cited_books": cited,
    }


def analyze_single_stock(
    score_info: dict[str, Any],
    *,
    runner: CliRunner | None = None,
    use_cache: bool = True,
) -> dict[str, Any]:
    """结合 23 册读书笔记对任意单股进行规则/AI 深度分析。"""
    code = str(score_info.get("code") or "").strip().upper()
    strat_key = score_info.get("strategy") or "pullback"
    cache_key = f"{code}:{strat_key}:{score_info.get('score')}:{score_info.get('price')}:{os.getenv('RISK_NEON_CLI','')}"

    if use_cache and runner is None:
        now = time.monotonic()
        with _SINGLE_CACHE_LOCK:
            hit = _SINGLE_CACHE.get(cache_key)
            if hit is not None and hit[0] > now:
                _SINGLE_CACHE.move_to_end(cache_key)
                return json.loads(json.dumps(hit[1], ensure_ascii=False))

    try:
        graph = pick_graph.query_graph(
            strat_key,
            extra_terms=_build_single_terms(score_info),
        )
    except Exception:
        graph = {"mode": "策略图暂不可用", "books": 0, "evidence": []}

    evidence = list(graph.get("evidence") or [])
    fallback = _fallback_single_analysis(score_info, evidence)
    analysis = fallback

    if runner is not None or os.getenv("RISK_NEON_CLI") == "1":
        entry = float(score_info.get("entry") or 0.0)
        stop = float(score_info.get("stop") or 0.0)
        target = float(score_info.get("target") or 0.0)
        risk_pct = round((entry - stop) / entry * 100.0, 2) if entry > 0 and stop > 0 else None
        rr_ratio = round((target - entry) / (entry - stop), 2) if entry > stop > 0 and target > entry else None

        ev_snippets = [
            {
                "book": ev.get("book"),
                "point": re.sub(r"\s+", " ", str(ev.get("point") or "")).strip()[:80],
            }
            for ev in evidence
            if isinstance(ev, dict) and ev.get("book") in ALLOWED_BOOKS
        ]
        safe_payload = {
            "qualified": bool(score_info.get("qualified")),
            "strategy": "放量突破" if strat_key == "breakout" else "缩量回踩" if score_info.get("strategy") else "未命中形态",
            "score": score_info.get("score"),
            "risk_pct": risk_pct,
            "rr_ratio": rr_ratio,
            "reasons": score_info.get("reasons") or [],
            "book_evidence": ev_snippets,
        }
        prompt = (
            "不要使用工具，不要读写文件。请以 23 册股票交易笔记的视角，客观分析以下脱敏单股特征与书摘依据。\n"
            "严格要求：不得输出买入/卖出/加减仓/下单指令或必涨承诺；不得编造任何价格或胜率；cited_books 只能从提供的书名中选取；"
            "只返回严格 JSON：\n"
            '{"verdict":"总体评价(25-90字)","book_match":"与书本战法的契合点(25-90字)",'
            '"risk_warning":"最需要注意的书本反例与失效风险(20-80字)","watch_plan":"次日盯盘确认要点(20-70字)",'
            '"cited_books":["《笑傲牛熊》"]}\n'
            "输入特征：" + json.dumps(safe_payload, ensure_ascii=False)
        )
        try:
            payload = _run_neon_prompt(prompt, timeout_sec=60.0, runner=runner)
            verdict = _sanitize_text(payload.get("verdict"), max_len=180)
            book_match = _sanitize_text(payload.get("book_match"), max_len=180)
            risk_warning = _sanitize_text(payload.get("risk_warning"), max_len=160)
            watch_plan = _sanitize_text(payload.get("watch_plan"), max_len=140)
            if verdict and book_match and risk_warning and watch_plan:
                cited = _filter_books(payload.get("cited_books")) or fallback["cited_books"]
                analysis = {
                    "mode": "neon",
                    "verdict": verdict,
                    "book_match": book_match,
                    "risk_warning": risk_warning,
                    "watch_plan": watch_plan,
                    "cited_books": cited,
                }
        except Exception:
            analysis = fallback

    result = {
        "score_info": score_info,
        "evidence": evidence,
        "graph_mode": graph.get("mode") or "",
        "graph_books": int(graph.get("books") or 0),
        "analysis": analysis,
    }

    if use_cache and runner is None and analysis.get("mode") == "neon":
        with _SINGLE_CACHE_LOCK:
            _SINGLE_CACHE[cache_key] = (
                time.monotonic() + _SINGLE_CACHE_TTL_SEC,
                json.loads(json.dumps(result, ensure_ascii=False)),
            )
            _SINGLE_CACHE.move_to_end(cache_key)
            while len(_SINGLE_CACHE) > _SINGLE_CACHE_MAX:
                _SINGLE_CACHE.popitem(last=False)

    return result
