"""持仓风控纯函数与请求校验（无网络依赖）。"""

from __future__ import annotations

import json
import math
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

MAX_ITEMS = 100
MAX_BODY_BYTES = 65536
STALE_PAST_MS = 300_000
OFF_MARKET_STALE_PAST_MS = 4 * 86_400_000
STALE_FUTURE_MS = 60_000

THSCODE_RE = re.compile(r"^[0-9A-Za-z._-]+$")
ALLOWED_TOP_KEYS = frozenset({"items"})
ALLOWED_ITEM_KEYS = frozenset({"thscode", "shares", "last_price", "defense", "quote_ts"})
TWO_PLACES = Decimal("0.01")


def _reject_json_constant(_value: str) -> Any:
    raise ValueError("JSON 包含非有限数值")


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, val in pairs:
        if key in obj:
            raise ValueError("JSON 包含重复字段")
        obj[key] = val
    return obj


def _to_positive_decimal(value: Any, err_msg: str) -> Decimal:
    if isinstance(value, bool):
        raise ValueError(err_msg)
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError(err_msg)
        dec = value
    elif isinstance(value, int):
        dec = Decimal(value)
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(err_msg)
        try:
            dec = Decimal(str(value))
        except InvalidOperation as exc:
            raise ValueError(err_msg) from exc
    else:
        raise ValueError(err_msg)

    if dec <= 0:
        raise ValueError(err_msg)
    return dec


def _validate_item_code(code: Any) -> str:
    if not isinstance(code, str):
        raise ValueError("标的代码非法")
    cleaned = code.strip()
    if not cleaned or len(cleaned) > 32 or not THSCODE_RE.match(cleaned):
        raise ValueError("标的代码非法")
    return cleaned


def _validate_positive_int_ms(value: Any, err_msg: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(err_msg)
    if value <= 0:
        raise ValueError(err_msg)
    return value


def _decimal_to_number(value: Decimal) -> float:
    num = float(value)
    return 0.0 if num == 0.0 else num


def normalize_quote_ts(value: Any) -> int | None:
    """将上游快照时间戳规范为正整数毫秒，未知或非法时返回 None。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int) and value > 0:
        return value
    return None


def parse_position_risk_request(raw_body: bytes) -> list[dict[str, Any]]:
    """严格解析 POST /api/position-risk 请求体并返回 items 列表。"""
    if not raw_body:
        raise ValueError("请求体不能为空")
    if len(raw_body) > MAX_BODY_BYTES:
        raise ValueError("请求体过大")

    try:
        text = raw_body.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("请求体编码非法") from exc

    try:
        payload = json.loads(
            text,
            parse_float=Decimal,
            parse_constant=_reject_json_constant,
            object_pairs_hook=_reject_duplicate_keys,
        )
    except ValueError as exc:
        if str(exc) in ("JSON 包含非有限数值", "JSON 包含重复字段"):
            raise
        raise ValueError("请求体 JSON 格式非法") from exc

    if not isinstance(payload, dict):
        raise ValueError("请求体必须是 JSON 对象")

    if set(payload.keys()) != ALLOWED_TOP_KEYS:
        raise ValueError("请求体字段非法")

    items = payload.get("items")
    if not isinstance(items, list):
        raise ValueError("items 必须是数组")
    if len(items) > MAX_ITEMS:
        raise ValueError(f"单次最多评估 {MAX_ITEMS} 条持仓")

    return items


def evaluate_positions(
    items: Any,
    now_ms: int,
    *,
    session_state: str | None = None,
) -> list[dict[str, Any]]:
    """纯函数：按约定优先级评估持仓防守位状态。

    优先级：unset -> unknown -> stale -> above / touch / below。
    前三种状态 distance 和 amount 均为 None。
    盘中（session_state is None 或 "open"）严格按 5 分钟判定过期；
    休市时段（after / break / preopen / closed 等）放宽至最近 4 天收盘价。
    """
    if not isinstance(items, list):
        raise ValueError("items 必须是数组")
    if len(items) > MAX_ITEMS:
        raise ValueError(f"单次最多评估 {MAX_ITEMS} 条持仓")
    now_int = _validate_positive_int_ms(now_ms, "当前时间参数非法")
    max_past_ms = (
        STALE_PAST_MS
        if (session_state is None or session_state == "open")
        else OFF_MARKET_STALE_PAST_MS
    )

    results: list[dict[str, Any]] = []
    for raw_item in items:
        if not isinstance(raw_item, dict):
            raise ValueError("持仓项必须是对象")

        extra_keys = set(raw_item.keys()) - ALLOWED_ITEM_KEYS
        if extra_keys:
            raise ValueError("持仓项包含未允许的字段")

        if "thscode" not in raw_item or "shares" not in raw_item:
            raise ValueError("持仓项缺少必填字段")

        thscode = _validate_item_code(raw_item["thscode"])
        shares = _to_positive_decimal(raw_item["shares"], "持有份额必须为正数")

        raw_defense = raw_item.get("defense")
        defense = (
            None
            if raw_defense is None
            else _to_positive_decimal(raw_defense, "防守位必须为正数或 null")
        )

        raw_last_price = raw_item.get("last_price")
        last_price = (
            None
            if raw_last_price is None
            else _to_positive_decimal(raw_last_price, "现价必须为正数或 null")
        )

        raw_quote_ts = raw_item.get("quote_ts")
        quote_ts = (
            None
            if raw_quote_ts is None
            else _validate_positive_int_ms(raw_quote_ts, "行情时间必须为正整数毫秒或 null")
        )

        # 按约定优先级判定状态
        if defense is None:
            results.append(
                {"thscode": thscode, "status": "unset", "distance": None, "amount": None}
            )
            continue

        if last_price is None or quote_ts is None:
            results.append(
                {"thscode": thscode, "status": "unknown", "distance": None, "amount": None}
            )
            continue

        age_ms = now_int - quote_ts
        if age_ms > max_past_ms or -age_ms > STALE_FUTURE_MS:
            results.append(
                {"thscode": thscode, "status": "stale", "distance": None, "amount": None}
            )
            continue

        diff = last_price - defense
        if diff > 0:
            status = "above"
        elif diff == 0:
            status = "touch"
        else:
            status = "below"

        amount_dec = (diff * shares).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
        results.append(
            {
                "thscode": thscode,
                "status": status,
                "distance": _decimal_to_number(diff),
                "amount": _decimal_to_number(amount_dec),
            }
        )

    return results
