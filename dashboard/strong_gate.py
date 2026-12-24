"""按策略验证结果、逐项复审和实时行情筛选强推荐。"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

VALID_STRATEGIES = ("breakout", "pullback")
MAX_ITEMS = 2
MAX_CHASE_RATIO = Decimal("1.01")


def _to_positive_decimal(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        dec = value
    elif isinstance(value, (int, float)):
        try:
            dec = Decimal(str(value))
        except InvalidOperation:
            return None
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            dec = Decimal(text)
        except InvalidOperation:
            return None
    else:
        return None
    if not dec.is_finite() or dec <= 0:
        return None
    return dec


def _format_price(value: Decimal) -> str:
    return f"{float(value):.2f}"


def _watch_all(raw_items: list[Any], reason: str) -> list[dict[str, str]]:
    watch: list[dict[str, str]] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        code = str(item.get("code") or "").strip()
        name = str(item.get("name") or "").strip()
        watch.append({"code": code, "name": name, "reason": reason})
    return watch


def _validate_report_integrity(report: dict[str, Any]) -> str | None:
    status = report.get("status")
    if status != "ready":
        return "当期扫描尚未完成或数据不全，暂不推荐"

    if "missing" in report:
        missing = report.get("missing")
        if isinstance(missing, bool) or not isinstance(missing, int) or missing != 0:
            return "报告存在缺损标的（missing 非 0），保守不放行"

    if "coverage" in report and report.get("coverage") is not None:
        coverage = report.get("coverage")
        if not isinstance(coverage, dict):
            return "报告覆盖率字段格式无效，保守不放行"
        if "mapped" in coverage and "expected" in coverage:
            mapped = coverage.get("mapped")
            expected = coverage.get("expected")
            if (
                isinstance(mapped, bool)
                or isinstance(expected, bool)
                or not isinstance(mapped, int)
                or not isinstance(expected, int)
                or mapped <= 0
                or expected <= 0
                or mapped != expected
            ):
                return "报告板块映射覆盖不完整，保守不放行"
        if "valuations" in coverage and "qualified" in report:
            valuations = coverage.get("valuations")
            qualified = report.get("qualified")
            if (
                isinstance(valuations, bool)
                or isinstance(qualified, bool)
                or not isinstance(valuations, int)
                or not isinstance(qualified, int)
                or valuations < qualified
            ):
                return "报告估值快照覆盖不完整，保守不放行"

    return None


def _parse_strategies(strategies: Any) -> dict[str, dict[str, Any]] | None:
    if not isinstance(strategies, (list, tuple)) or not strategies:
        return None
    parsed: dict[str, dict[str, Any]] = {}
    for entry in strategies:
        if not isinstance(entry, dict):
            continue
        name = entry.get("strategy")
        if name not in VALID_STRATEGIES:
            continue
        passed = entry.get("passed") is True
        reason = str(entry.get("reason") or "").strip()
        if name not in parsed:
            parsed[name] = {"passed": passed, "reason": reason}
        else:
            # 同名策略出现多条记录时保守处理：任一未通过即视为未通过
            if not passed:
                parsed[name]["passed"] = False
                if reason:
                    parsed[name]["reason"] = reason
    return parsed if parsed else None


def decide(
    report: Any,
    strategies: Any,
    quotes: Any,
    session: Any,
) -> dict[str, Any]:
    """根据每日选股报告、策略门禁、盘中报价与交易时段标志，返回放行与观察清单。"""
    if not isinstance(report, dict):
        return {
            "items": [],
            "watch": [],
            "message": "报告数据缺失或格式无效，保守不放行",
        }

    raw_items = report.get("items")
    if not isinstance(raw_items, list):
        return {
            "items": [],
            "watch": [],
            "message": "报告候选列表缺失或格式无效，保守不放行",
        }

    if session is not True:
        reason = "非当日最新交易时段，暂不放行"
        return {
            "items": [],
            "watch": _watch_all(raw_items, reason),
            "message": reason,
        }

    integrity_error = _validate_report_integrity(report)
    if integrity_error:
        return {
            "items": [],
            "watch": _watch_all(raw_items, integrity_error),
            "message": integrity_error,
        }

    ai_selection = report.get("ai_selection")
    if (
        not isinstance(ai_selection, dict)
        or ai_selection.get("mode") != "neon"
        or ai_selection.get("used_model", True) is not True
    ):
        reason = "报告未通过 AI neon 复审，保守不放行"
        return {
            "items": [],
            "watch": _watch_all(raw_items, reason),
            "message": reason,
        }

    strategy_map = _parse_strategies(strategies)
    if strategy_map is None:
        reason = "策略评估结果缺失或格式无效，保守不放行"
        return {
            "items": [],
            "watch": _watch_all(raw_items, reason),
            "message": reason,
        }

    if not isinstance(quotes, dict):
        reason = "盘中行情报价缺失或格式无效，保守不放行"
        return {
            "items": [],
            "watch": _watch_all(raw_items, reason),
            "message": reason,
        }

    if not raw_items:
        return {
            "items": [],
            "watch": [],
            "message": "报告无候选标的",
        }

    items: list[dict[str, Any]] = []
    watch: list[dict[str, str]] = []
    seen_codes: set[str] = set()

    for raw in raw_items:
        if not isinstance(raw, dict):
            continue

        code = str(raw.get("code") or "").strip()
        name = str(raw.get("name") or "").strip()

        def add_watch(reason: str) -> None:
            watch.append({"code": code, "name": name, "reason": reason})

        if not code or not name:
            add_watch("标的代码或名称缺失")
            continue

        if code in seen_codes:
            add_watch("重复候选代码，已跳过")
            continue
        seen_codes.add(code)

        strategy = raw.get("strategy")
        if strategy not in VALID_STRATEGIES:
            add_watch(f"策略类型无效（{strategy or '缺失'}）")
            continue

        strat_info = strategy_map.get(strategy)
        if not strat_info:
            add_watch(f"缺少 {strategy} 策略评估结果")
            continue
        if not strat_info["passed"]:
            detail = strat_info["reason"]
            add_watch(f"策略 {strategy} 未通过：{detail}" if detail else f"策略 {strategy} 未通过")
            continue

        ai_review = raw.get("ai_review")
        rank = raw.get("strategy_rank")
        if type(rank) is not int or not 1 <= rank <= 5:
            add_watch("未确认进入同策略量价前五")
            continue
        if not isinstance(ai_review, dict) or ai_review.get("mode") != "neon":
            add_watch("缺少逐项 AI neon 复审")
            continue

        thesis = ai_review.get("thesis")
        risk = ai_review.get("risk")
        thesis_text = thesis.strip() if isinstance(thesis, str) else ""
        risk_text = risk.strip() if isinstance(risk, str) else ""
        if not thesis_text or not risk_text:
            add_watch("AI 复审缺少具体论点或风险说明")
            continue

        entry = _to_positive_decimal(raw.get("entry"))
        stop = _to_positive_decimal(raw.get("stop"))
        target = _to_positive_decimal(raw.get("target"))
        if entry is None or stop is None or target is None or not (stop < entry < target):
            add_watch("触发价/止损价/目标价缺失或无效")
            continue

        quote = quotes.get(code)
        if not isinstance(quote, dict):
            add_watch("缺少盘中完整报价")
            continue

        q_open = _to_positive_decimal(quote.get("open"))
        q_high = _to_positive_decimal(quote.get("high"))
        q_low = _to_positive_decimal(quote.get("low"))
        q_last = _to_positive_decimal(quote.get("last"))
        if q_open is None or q_high is None or q_low is None or q_last is None:
            add_watch("盘中报价字段不完整")
            continue
        if not (q_low <= q_open <= q_high and q_low <= q_last <= q_high):
            add_watch("盘中报价高低区间异常")
            continue

        if q_open > entry:
            add_watch(f"开盘价 {_format_price(q_open)} 高于触发价 {_format_price(entry)}")
            continue

        if q_low <= stop:
            add_watch(f"最低价 {_format_price(q_low)} 未严格高于止损价 {_format_price(stop)}")
            continue

        if q_last < entry:
            add_watch(f"现价 {_format_price(q_last)} 低于触发价 {_format_price(entry)}，尚未触发")
            continue

        max_entry = entry * MAX_CHASE_RATIO
        if q_last > max_entry:
            add_watch(f"现价 {_format_price(q_last)} 高于触发价 {_format_price(entry)} 超过1%")
            continue

        if q_high >= target or q_last >= target:
            add_watch(f"最高价 {_format_price(q_high)} 已触及目标价 {_format_price(target)}")
            continue

        if len(items) >= MAX_ITEMS:
            add_watch(f"已达最多 {MAX_ITEMS} 只放行上限，转入观察")
            continue

        items.append(
            {
                "code": code,
                "name": name,
                "strategy": strategy,
                "entry": float(entry),
                "stop": float(stop),
                "target": float(target),
                "reason": f"{thesis_text} 风险提示 · {risk_text}",
            }
        )

    if items:
        message = f"通过筛选 {len(items)} 只，另有 {len(watch)} 只观察"
    else:
        message = f"当前没有候选满足全部条件，{len(watch)} 只待观察"

    return {
        "items": items,
        "watch": watch,
        "message": message,
    }
