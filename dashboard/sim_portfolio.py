"""AI 模拟仓核心引擎与本地 JSON 持久化（仅使用 Python 标准库）。

支持贴近 A 股规则的模拟建仓、买入、卖出与风控提案：
- 买入须为 100 股整数倍；
- 卖出遵循 T+1（当日买入股数次日方可卖出），全部可卖股数允许一次性清仓；
- 手续费估算：双边佣金万分之 2.5（单笔最低 5 元），卖出加收印花税万分之 5；
- 所有金额与均价计算均使用 Decimal，避免浮点误差；
- 支持复用现有每日选股（breakout/pullback + 23 册书策略图）生成可确认执行的模拟建仓/止损止盈方案。
"""

from __future__ import annotations

import fcntl
import json
import logging
import math
import os
import re
import tempfile
import threading
from uuid import uuid4
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_DOWN, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Iterable

if __package__:
    from . import trade_guard
    try:
        from . import entry_gates
    except ImportError:
        entry_gates = None
    try:
        from . import kronos_forecast
    except ImportError:
        kronos_forecast = None
else:
    import trade_guard
    try:
        import entry_gates
    except ImportError:
        entry_gates = None
    try:
        import kronos_forecast
    except ImportError:
        kronos_forecast = None

SH_TZ = timezone(timedelta(hours=8))
DEFAULT_STORE_DIR = Path(__file__).resolve().parent / ".sim-portfolio"
DEFAULT_ACCOUNT_PATH = DEFAULT_STORE_DIR / "account.json"

DEFAULT_INITIAL_CASH = Decimal("100000.00")
MIN_INITIAL_CASH = Decimal("10000.00")
MAX_INITIAL_CASH = Decimal("100000000.00")

COMMISSION_RATE = Decimal(str(trade_guard.COMMISSION_RATE))
MIN_COMMISSION = Decimal(str(trade_guard.MIN_COMMISSION))
STAMP_TAX_RATE = Decimal(str(trade_guard.STAMP_TAX_RATE_CURRENT))
TRANSFER_FEE_RATE = Decimal(str(trade_guard.TRANSFER_FEE_RATE))
MIN_PROPOSAL_ORDER_AMOUNT = Decimal("2500.00")

# 实时报价新鲜度：盘中超过 5 分钟视为过期；非盘中沿用最近一次报价但不得早于 4 天
QUOTE_MAX_AGE_MS = 5 * 60 * 1000
QUOTE_OFFHOURS_MAX_AGE_MS = 4 * 24 * 3600 * 1000
QUOTE_FUTURE_SKEW_MS = 60 * 1000

_AUDIT_LOG = logging.getLogger("sim_portfolio.audit")

LOT_SIZE = 100
MAX_SIM_BODY_BYTES = 16384
MAX_TRADES_HISTORY = 500

THSCODE_RE = re.compile(r"^[0-9A-Za-z._-]+$")

TWO_PLACES = Decimal("0.01")
THREE_PLACES = Decimal("0.001")

_STORE_LOCK = threading.Lock()


def _now_sh(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(SH_TZ)
    if now.tzinfo is None:
        return now.replace(tzinfo=SH_TZ)
    return now.astimezone(SH_TZ)


def _fmt_iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S %z")


def _fmt_date(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d")


def _reject_json_constant(_value: str) -> Any:
    raise ValueError("JSON 包含非有限数值")


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, val in pairs:
        if key in obj:
            raise ValueError("JSON 包含重复字段")
        obj[key] = val
    return obj


def parse_sim_json_body(raw_body: bytes) -> dict[str, Any]:
    """严格解析模拟仓 POST 请求 JSON 体，拒绝重复字段与非有限数。"""
    if not raw_body:
        raise ValueError("请求体不能为空")
    if len(raw_body) > MAX_SIM_BODY_BYTES:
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
    return payload


def _to_decimal(value: Any, err_msg: str, *, allow_zero: bool = False) -> Decimal:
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
    elif isinstance(value, str):
        cleaned = value.strip()
        if not cleaned:
            raise ValueError(err_msg)
        try:
            dec = Decimal(cleaned)
        except InvalidOperation as exc:
            raise ValueError(err_msg) from exc
        if not dec.is_finite():
            raise ValueError(err_msg)
    else:
        raise ValueError(err_msg)

    if allow_zero:
        if dec < 0:
            raise ValueError(err_msg)
    else:
        if dec <= 0:
            raise ValueError(err_msg)
    return dec


def _to_optional_positive_decimal(value: Any, err_msg: str) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, str) and not value.strip():
        return None
    return _to_decimal(value, err_msg)


def _to_positive_int(value: Any, err_msg: str) -> int:
    if isinstance(value, bool):
        raise ValueError(err_msg)
    if isinstance(value, int):
        if value <= 0:
            raise ValueError(err_msg)
        return value
    if isinstance(value, Decimal):
        if not value.is_finite() or value <= 0 or value != value.to_integral_value():
            raise ValueError(err_msg)
        return int(value)
    raise ValueError(err_msg)


def _validate_thscode(code: Any) -> str:
    if not isinstance(code, str):
        raise ValueError("标的代码非法")
    cleaned = code.strip().upper()
    if not cleaned or len(cleaned) > 32 or not THSCODE_RE.match(cleaned):
        raise ValueError("标的代码非法")
    return cleaned


def _clean_text(value: Any, max_len: int = 160) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError("文本参数类型非法")
    cleaned = re.sub(r"[\x00-\x1f\x7f]+", " ", value).strip()
    return cleaned[:max_len]


def _q2(val: Decimal) -> Decimal:
    return val.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def _q3(val: Decimal) -> Decimal:
    return val.quantize(THREE_PLACES, rounding=ROUND_HALF_UP)


def _d2f(val: Decimal) -> float:
    num = float(val)
    return 0.0 if num == 0.0 else num


def calc_fees_detail(
    side: str,
    gross: Decimal,
    trade_date_ymd: str | None = None,
    code: str = "",
) -> dict[str, Decimal]:
    """委托 trade_guard.calc_ashare_fees 计算模拟成交费用明细（Decimal）。"""
    if side not in ("buy", "sell"):
        raise ValueError("交易方向必须为 buy 或 sell")
    if gross <= 0:
        raise ValueError("成交金额必须为正数")
    detail = trade_guard.calc_ashare_fees(side, gross, trade_date_ymd=trade_date_ymd, code=code)
    return {
        "commission": _q2(Decimal(str(detail["commission"]))),
        "stamp_tax": _q2(Decimal(str(detail["stamp_tax"]))),
        "transfer_fee": _q2(Decimal(str(detail["transfer_fee"]))),
        "total": _q2(Decimal(str(detail["total"]))),
    }


def calc_fees(
    side: str,
    gross: Decimal,
    trade_date_ymd: str | None = None,
    code: str = "",
) -> tuple[Decimal, Decimal, Decimal]:
    """计算模拟成交费用，返回 (commission, stamp_tax, total_fee)。

    注：total_fee 已包含双边过户费（0.001%）与按 2023-08-28 分段的卖出印花税。
    """
    detail = calc_fees_detail(side, gross, trade_date_ymd=trade_date_ymd, code=code)
    return detail["commission"], detail["stamp_tax"], detail["total"]


def _is_lot_sellable(
    buy_date: str,
    today_str: str,
    *,
    trading_calendar: Iterable[Any] | None = None,
    holidays: Iterable[Any] | None = None,
    calendar_path: Path | None = None,
) -> bool:
    """判定某批次是否已满足 A 股 T+1 卖出条件。

    优先级：
    1. 显式传入的 trading_calendar（非空）；
    2. 本地 A 股交易日历缓存（复用 kronos_forecast）；
    3. kronos_forecast 内置 2025–2027 主要法定节假日表 + 跳过周末；
    4. 缺少日历或超出覆盖区间时安全回退自然日字符串比较 buy_date < today_str。
    """
    buy_s = str(buy_date or "").strip()
    today_s = str(today_str or "").strip()
    if not buy_s or not today_s:
        return False

    try:
        buy_day = date.fromisoformat(buy_s[:10])
        today_day = date.fromisoformat(today_s[:10])
    except ValueError:
        return buy_s < today_s

    if today_day <= buy_day:
        return False

    if kronos_forecast is None:
        return buy_day < today_day

    if trading_calendar is not None:
        cal_dates = kronos_forecast._normalize_calendar_dates(list(trading_calendar))
        if not cal_dates:
            return buy_day < today_day
    else:
        cal_dates = kronos_forecast._load_local_trading_calendar(calendar_path)

    min_cal = min(cal_dates) if cal_dates else ""
    max_cal = max(cal_dates) if cal_dates else ""

    if holidays is not None:
        active_holidays = kronos_forecast._normalize_calendar_dates(list(holidays))
        has_custom_holidays = True
    else:
        active_holidays = kronos_forecast.DEFAULT_HOLIDAYS_2025_2027
        has_custom_holidays = False

    # 区间超过 35 天且未显式传入自定义日历时，必定跨越至少 1 个交易日
    span = (today_day - buy_day).days
    if span > 35 and trading_calendar is None and not has_custom_holidays:
        return True

    cur = buy_day + timedelta(days=1)
    while cur <= today_day:
        cur_str = cur.isoformat()
        if cal_dates and min_cal <= cur_str <= max_cal:
            if cur_str in cal_dates:
                return True
        elif has_custom_holidays or 2025 <= cur.year <= 2027:
            if cur.weekday() < 5 and cur_str not in active_holidays:
                return True
        else:
            # 既无日历覆盖也不在内置节假日年份内，安全回退自然日比较
            return True
        cur += timedelta(days=1)
    return False


def available_shares(
    position: dict[str, Any],
    today_str: str,
    *,
    trading_calendar: Iterable[Any] | None = None,
    holidays: Iterable[Any] | None = None,
    calendar_path: Path | None = None,
) -> int:
    """根据 T+1 规则与 A 股交易日历汇总可卖股数（至少跨越 1 个实际交易日）。"""
    lots = position.get("lots")
    if not isinstance(lots, list):
        return 0
    avail = 0
    for lot in lots:
        if not isinstance(lot, dict):
            continue
        buy_date = str(lot.get("buy_date") or "")
        qty = lot.get("shares") or 0
        if (
            isinstance(qty, int)
            and not isinstance(qty, bool)
            and qty > 0
            and _is_lot_sellable(
                buy_date,
                today_str,
                trading_calendar=trading_calendar,
                holidays=holidays,
                calendar_path=calendar_path,
            )
        ):
            avail += qty
    total = int(position.get("shares") or 0)
    return min(avail, max(0, total))


def _new_account(initial_cash: Decimal, now_dt: datetime) -> dict[str, Any]:
    cash_f = _d2f(_q2(initial_cash))
    now_iso = _fmt_iso(now_dt)
    return {
        "version": 1,
        "initial_cash": cash_f,
        "cash": cash_f,
        "created_at": now_iso,
        "updated_at": now_iso,
        "positions": {},
        "trades": [],
    }


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=path.parent, delete=False
    ) as out:
        json.dump(data, out, ensure_ascii=False, allow_nan=False, indent=2)
        tmp_name = out.name
    os.replace(tmp_name, path)


def _load_or_init_account_unlocked(account_path: Path, now_dt: datetime) -> dict[str, Any]:
    if account_path.exists():
        raw = json.loads(account_path.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and raw.get("version") == 1:
            raw.setdefault("positions", {})
            raw.setdefault("trades", [])
            return raw
    account = _new_account(DEFAULT_INITIAL_CASH, now_dt)
    _atomic_write_json(account_path, account)
    return account


def load_account(
    account_path: Path = DEFAULT_ACCOUNT_PATH,
    now: datetime | None = None,
) -> dict[str, Any]:
    """线程安全地读取（或首次初始化）模拟仓账本。"""
    now_dt = _now_sh(now)
    lock_path = account_path.parent / ".account.lock"
    with _STORE_LOCK:
        account_path.parent.mkdir(parents=True, exist_ok=True)
        with lock_path.open("a", encoding="utf-8") as lock_file:
            fcntl.flock(lock_file, fcntl.LOCK_EX)
            try:
                return _load_or_init_account_unlocked(account_path, now_dt)
            finally:
                fcntl.flock(lock_file, fcntl.LOCK_UN)


def _with_locked_account(
    account_path: Path,
    now_dt: datetime,
    mutator: Any,
) -> Any:
    lock_path = account_path.parent / ".account.lock"
    with _STORE_LOCK:
        account_path.parent.mkdir(parents=True, exist_ok=True)
        with lock_path.open("a", encoding="utf-8") as lock_file:
            fcntl.flock(lock_file, fcntl.LOCK_EX)
            try:
                account = _load_or_init_account_unlocked(account_path, now_dt)
                result = mutator(account)
                _atomic_write_json(account_path, account)
                return result
            finally:
                fcntl.flock(lock_file, fcntl.LOCK_UN)


def _trade_event(trade):
    return dict(id="trade-"+trade["id"], time=trade["time"],
                kind="模拟买入" if trade["side"]=="buy" else "模拟卖出",
                code=trade["thscode"], name=trade.get("name",""),
                reason=trade.get("reason") or "当时未填写理由",
                details=dict(trade),ref=trade.get("review_id",""))


def journal(account):
    if "journal" not in account:
        account["journal"] = [_trade_event(t) for t in account.get("trades",[])]
    return account["journal"]


def add_review_note(account_path, ref, reason, record=None):
    now = _now_sh()
    if not isinstance(reason,str) or not 1 <= len(reason.strip()) <= 800:
        raise ValueError("请填写 1 至 800 字心得")
    def write(account):
        events = journal(account)
        source = record or next((e for e in events if e["id"]==ref),None)
        if not source or not ref:
            raise ValueError("找不到要复盘的记录")
        event = dict(id=uuid4().hex,time=_fmt_iso(now),kind="复盘心得",ref=ref,
                     code=source.get("code",""),name=source.get("name",""),
                     reason=reason.strip(),details={"关联依据":source.get("reason","")})
        events.append(event)
        return event
    return _with_locked_account(account_path,now,write)


def execute_trade(
    *,
    side: str,
    thscode: str,
    name: str = "",
    shares: int,
    price: Any,
    stop_price: Any = None,
    target_price: Any = None,
    source: str = "manual",
    strategy: str = "",
    reason: str = "",
    review_id: str = "",
    account_path: Path = DEFAULT_ACCOUNT_PATH,
    now: datetime | None = None,
    audit: dict[str, Any] | None = None,
    trading_calendar: Iterable[Any] | None = None,
    holidays: Iterable[Any] | None = None,
    calendar_path: Path | None = None,
) -> dict[str, Any]:
    """执行模拟买入或卖出（严格遵循 100 股一手、T+1、费用扣减）。

    `audit` 非空时（force_override 放行或历史补录），会把审计信息同时写入成交记录与复盘日志。
    """
    clean_side = str(side or "").strip().lower()
    if clean_side not in ("buy", "sell"):
        raise ValueError("交易方向必须为 buy 或 sell")

    code = _validate_thscode(thscode)
    qty = _to_positive_int(shares, "股数必须为正整数")
    price_dec = _to_decimal(price, "成交价必须为正数")
    stop_dec = _to_optional_positive_decimal(stop_price, "止损位必须为正数或 null")
    target_dec = _to_optional_positive_decimal(target_price, "止盈位必须为正数或 null")

    clean_name = _clean_text(name, 40) or code
    clean_source = "ai" if str(source).strip().lower() == "ai" else "manual"
    clean_strategy = _clean_text(strategy, 32)
    clean_reason = _clean_text(reason, 180)

    now_dt = _now_sh(now)
    today_str = _fmt_date(now_dt)
    now_iso = _fmt_iso(now_dt)

    def _mutate(account: dict[str, Any]) -> dict[str, Any]:
        cash_dec = _to_decimal(account["cash"], "账户现金状态异常", allow_zero=True)
        positions: dict[str, Any] = account.setdefault("positions", {})
        before = dict(positions.get(code) or {})
        events = journal(account)
        gross = _q2(price_dec * Decimal(qty))
        fee_detail = calc_fees_detail(clean_side, gross, trade_date_ymd=today_str, code=code)
        commission = fee_detail["commission"]
        stamp_tax = fee_detail["stamp_tax"]
        transfer_fee = fee_detail["transfer_fee"]
        total_fee = fee_detail["total"]

        if clean_side == "buy":
            if qty % LOT_SIZE != 0:
                raise ValueError(f"A 股模拟买入须为 {LOT_SIZE} 股整数倍")
            total_outlay = _q2(gross + total_fee)
            if total_outlay > cash_dec:
                raise ValueError(
                    f"可用资金不足：需要 {total_outlay:.2f} 元（含佣金 {commission:.2f} 元），当前可用 {cash_dec:.2f} 元"
                )

            existing = positions.get(code)
            if existing:
                old_shares = int(existing["shares"])
                old_cost = _to_decimal(existing["avg_cost"], "持仓成本异常")
                new_shares = old_shares + qty
                new_avg_cost = _q3((old_cost * Decimal(old_shares) + total_outlay) / Decimal(new_shares))
                lots = list(existing.get("lots") or [])
                lots.append({"shares": qty, "buy_date": today_str, "price": _d2f(price_dec), "review_id": review_id})
                pos_entry = {
                    **existing,
                    "thscode": code,
                    "name": clean_name if clean_name != code else (existing.get("name") or code),
                    "shares": new_shares,
                    "avg_cost": _d2f(new_avg_cost),
                    "lots": lots,
                    "updated_at": now_iso,
                }
                if stop_dec is not None:
                    pos_entry["stop_price"] = _d2f(_q3(stop_dec))
                if target_dec is not None:
                    pos_entry["target_price"] = _d2f(_q3(target_dec))
                if clean_strategy:
                    pos_entry["strategy"] = clean_strategy
                if clean_source == "ai":
                    pos_entry["source"] = "ai"
            else:
                new_avg_cost = _q3(total_outlay / Decimal(qty))
                pos_entry = {
                    "thscode": code,
                    "name": clean_name,
                    "shares": qty,
                    "avg_cost": _d2f(new_avg_cost),
                    "stop_price": _d2f(_q3(stop_dec)) if stop_dec is not None else None,
                    "target_price": _d2f(_q3(target_dec)) if target_dec is not None else None,
                    "source": clean_source,
                    "strategy": clean_strategy,
                    "note": clean_reason if clean_reason else "",
                    "lots": [{"shares": qty, "buy_date": today_str, "price": _d2f(price_dec), "review_id": review_id}],
                    "opened_at": now_iso,
                    "updated_at": now_iso,
                }

            positions[code] = pos_entry
            new_cash = _q2(cash_dec - total_outlay)
            account["cash"] = _d2f(new_cash)
            realized_pnl: float | None = None
            net_amount = _d2f(-total_outlay)
            trade_name = pos_entry["name"]

        else:
            existing = positions.get(code)
            if not existing or int(existing.get("shares") or 0) <= 0:
                raise ValueError(f"当前未持有 {code}，无法卖出")

            total_held = int(existing["shares"])
            avail = available_shares(
                existing,
                today_str,
                trading_calendar=trading_calendar,
                holidays=holidays,
                calendar_path=calendar_path,
            )
            if qty > total_held:
                raise ValueError(f"卖出股数超过总持仓（持有 {total_held} 股，请求卖出 {qty} 股）")
            if qty > avail:
                locked = total_held - avail
                raise ValueError(
                    f"受 A 股 T+1 限制，当日买入的 {locked} 股需次日可卖；当前可卖 {avail} 股"
                )
            if qty < avail and qty % LOT_SIZE != 0:
                raise ValueError(f"部分卖出须为 {LOT_SIZE} 股整数倍（全部可卖 {avail} 股可一次性卖出）")

            avg_cost = _to_decimal(existing["avg_cost"], "持仓成本异常")
            net_proceeds = _q2(gross - total_fee)
            realized_dec = _q2(net_proceeds - avg_cost * Decimal(qty))
            realized_pnl = _d2f(realized_dec)
            net_amount = _d2f(net_proceeds)
            trade_name = existing.get("name") or clean_name

            # FIFO 扣减满足 T+1 的批次
            sold_lots = []
            remaining_to_sell = qty
            new_lots: list[dict[str, Any]] = []
            for lot in existing.get("lots") or []:
                lot_shares = int(lot.get("shares") or 0)
                if lot_shares <= 0:
                    continue
                buy_date = str(lot.get("buy_date") or "")
                if remaining_to_sell > 0 and _is_lot_sellable(
                    buy_date,
                    today_str,
                    trading_calendar=trading_calendar,
                    holidays=holidays,
                    calendar_path=calendar_path,
                ):
                    take = min(lot_shares, remaining_to_sell)
                    sold_lots.append({**lot,"shares":take})
                    left = lot_shares - take
                    remaining_to_sell -= take
                    if left > 0:
                        new_lots.append({**lot, "shares": left})
                else:
                    new_lots.append(lot)

            remaining_total = total_held - qty
            if remaining_total <= 0:
                positions.pop(code, None)
            else:
                existing["shares"] = remaining_total
                existing["lots"] = new_lots
                existing["updated_at"] = now_iso

            new_cash = _q2(cash_dec + net_proceeds)
            account["cash"] = _d2f(new_cash)

        trade_id = f"{now_dt.strftime('%Y%m%d%H%M%S')}-{uuid4().hex[:16]}"
        after = positions.get(code) or {}
        def unique_ref(lots):
            refs = {lot.get("review_id","") for lot in lots}
            return refs.pop() if len(refs)==1 else ""
        if after:
            after["review_id"] = unique_ref(after["lots"])
        trade_record = {
            "id": trade_id,
            "time": now_iso,
            "date": today_str,
            "side": clean_side,
            "thscode": code,
            "name": trade_name,
            "shares": qty,
            "price": _d2f(_q3(price_dec)),
            "gross": _d2f(gross),
            "commission": _d2f(commission),
            "stamp_tax": _d2f(stamp_tax),
            "transfer_fee": _d2f(transfer_fee),
            "total_fee": _d2f(total_fee),
            "net_amount": net_amount,
            "realized_pnl": realized_pnl,
            "source": clean_source,
            "strategy": clean_strategy,
            "reason": clean_reason,
            "review_id": review_id if clean_side=="buy" else unique_ref(sold_lots),
            "sold_lots": sold_lots if clean_side=="sell" else [],
            "before": {k:before.get(k) for k in ("shares","avg_cost","stop_price","target_price")},
            "after": {k:after.get(k) for k in ("shares","avg_cost","stop_price","target_price")},
            "cash_after":account["cash"],
        }
        events.append(_trade_event(trade_record))
        if audit:
            audit_info = {k: v for k, v in dict(audit).items()}
            audit_info["trade_id"] = trade_id
            trade_record["audit"] = audit_info
            events.append(
                dict(
                    id="audit-" + trade_id,
                    time=now_iso,
                    kind="风控放行审计",
                    code=code,
                    name=trade_name,
                    reason=str(audit_info.get("summary") or "显式放行/历史补录"),
                    details=audit_info,
                    ref=trade_id,
                )
            )
            _AUDIT_LOG.warning(
                "sim trade audit: trade=%s code=%s side=%s kind=%s overrides=%s",
                trade_id, code, clean_side, audit_info.get("kind"), audit_info.get("overrides"),
            )

        trades = account.setdefault("trades", [])
        trades.append(trade_record)
        if len(trades) > MAX_TRADES_HISTORY:
            account["trades"] = trades[-MAX_TRADES_HISTORY:]
        account["updated_at"] = now_iso
        return {"trade": trade_record, "account": account}

    return _with_locked_account(account_path, now_dt, _mutate)


def update_position_plan(
    *,
    thscode: str,
    stop_price: Any = None,
    target_price: Any = None,
    note: Any = None,
    lock_stop: bool | None = None,
    account_path: Path = DEFAULT_ACCOUNT_PATH,
    now: datetime | None = None,
) -> dict[str, Any]:
    """更新已有模拟持仓的止损位、止盈位与备注（支持锁定止损：仅允许上移，不可下移/清空/解锁）。"""
    if lock_stop is not None and not isinstance(lock_stop, bool):
        raise ValueError("lock_stop 必须为布尔值或 null")

    code = _validate_thscode(thscode)
    stop_dec = _to_optional_positive_decimal(stop_price, "止损位必须为正数或 null")
    target_dec = _to_optional_positive_decimal(target_price, "止盈位必须为正数或 null")
    clean_note = None if note is None else _clean_text(note, 160)

    now_dt = _now_sh(now)
    now_iso = _fmt_iso(now_dt)

    def _mutate(account: dict[str, Any]) -> dict[str, Any]:
        positions = account.get("positions") or {}
        pos = positions.get(code)
        if not pos:
            raise ValueError(f"未持有模拟仓位 {code}")
        old = {k: pos.get(k) for k in ("stop_price", "target_price", "note", "stop_locked", "stop_locked_at")}
        old_stop = pos.get("stop_price")
        was_locked = bool(pos.get("stop_locked"))

        effective_stop_dec = stop_dec
        if lock_stop is True and effective_stop_dec is None and old_stop is not None:
            effective_stop_dec = _to_decimal(old_stop, "原止损位异常")

        if was_locked:
            if lock_stop is False:
                raise ValueError("持仓期间已锁定的止损位不可解锁，仅允许上移或平仓")
            if effective_stop_dec is None:
                raise ValueError("止损已锁定，禁止清除止损位（仅允许上移）")
            if old_stop is not None and _d2f(_q3(effective_stop_dec)) < float(old_stop):
                raise ValueError(f"止损已锁定（原止损 {old_stop}），仅允许上移，禁止下移")
            pos["stop_locked"] = True
            pos["stop_locked_at"] = now_iso
        elif lock_stop is True:
            if effective_stop_dec is None:
                raise ValueError("请先设置止损位后再锁定")
            pos["stop_locked"] = True
            pos["stop_locked_at"] = now_iso

        pos["stop_price"] = _d2f(_q3(effective_stop_dec)) if effective_stop_dec is not None else None
        pos["target_price"] = _d2f(_q3(target_dec)) if target_dec is not None else None
        if clean_note is not None:
            pos["note"] = clean_note
        pos["updated_at"] = now_iso
        journal(account).append(dict(id=uuid4().hex,time=now_iso,kind="调整模拟计划",
            code=code,name=pos.get("name",""),ref=pos.get("review_id",""),
            reason=clean_note or ("锁定止损纪律" if (lock_stop is True and not was_locked) else "未填写调整理由"),
            details={"调整前":old,"调整后":{k:pos.get(k) for k in old}}))
        account["updated_at"] = now_iso
        return account

    return _with_locked_account(account_path, now_dt, _mutate)


def reset_account(
    *,
    initial_cash: Any = 100000.0,
    account_path: Path = DEFAULT_ACCOUNT_PATH,
    now: datetime | None = None,
) -> dict[str, Any]:
    """重置模拟仓账户资金、清空持仓与交易流水。"""
    cash_dec = _to_decimal(initial_cash, "初始资金必须为正数")
    if cash_dec < MIN_INITIAL_CASH or cash_dec > MAX_INITIAL_CASH:
        raise ValueError(f"初始资金需在 {int(MIN_INITIAL_CASH)} 至 {int(MAX_INITIAL_CASH)} 元之间")

    now_dt = _now_sh(now)
    lock_path = account_path.parent / ".account.lock"
    with _STORE_LOCK:
        account_path.parent.mkdir(parents=True, exist_ok=True)
        with lock_path.open("a", encoding="utf-8") as lock_file:
            fcntl.flock(lock_file, fcntl.LOCK_EX)
            try:
                old = _load_or_init_account_unlocked(account_path,now_dt)
                account = _new_account(cash_dec, now_dt)
                account["journal"] = journal(old)
                account["journal"].append(dict(id=uuid4().hex,time=_fmt_iso(now_dt),
                    kind="重置模拟仓",code="",name="",reason="重置模拟账户，保留复盘记录",ref="",
                    details={"原现金":old["cash"],"原持仓":old["positions"],"初始资金":account["cash"]}))
                _atomic_write_json(account_path, account)
                return account
            finally:
                fcntl.flock(lock_file, fcntl.LOCK_UN)


def _quote_price(quote: dict[str, Any] | None) -> Decimal | None:
    if not isinstance(quote, dict):
        return None
    raw = quote.get("price")
    if raw is None:
        return None
    try:
        return _to_decimal(raw, "现价非法")
    except ValueError:
        return None


def _quote_prev_close(quote: dict[str, Any] | None) -> Decimal | None:
    if not isinstance(quote, dict):
        return None
    raw = quote.get("prev_close")
    if raw is None:
        return None
    try:
        return _to_decimal(raw, "昨收非法")
    except ValueError:
        return None


def build_portfolio_view(
    account: dict[str, Any],
    quotes_map: dict[str, dict[str, Any]],
    today_str: str,
    *,
    trading_calendar: Iterable[Any] | None = None,
    holidays: Iterable[Any] | None = None,
    calendar_path: Path | None = None,
) -> dict[str, Any]:
    """组装模拟仓总览、持仓明细（含 T+1 可卖与止损/止盈信号）及历史流水。"""
    initial_cash = _to_decimal(account.get("initial_cash", 100000), "初始资金异常")
    cash = _to_decimal(account.get("cash", 0), "现金异常", allow_zero=True)
    raw_positions = account.get("positions") or {}
    trades = list(account.get("trades") or [])

    total_market_val = Decimal("0.00")
    total_cost_val = Decimal("0.00")
    total_unrealized = Decimal("0.00")
    total_day_pnl = Decimal("0.00")
    pos_rows: list[dict[str, Any]] = []

    for code, pos in raw_positions.items():
        shares = int(pos.get("shares") or 0)
        if shares <= 0:
            continue
        avg_cost = _to_decimal(pos.get("avg_cost"), "均价异常")
        cost_basis = _q2(avg_cost * Decimal(shares))
        total_cost_val += cost_basis

        avail = available_shares(
            pos,
            today_str,
            trading_calendar=trading_calendar,
            holidays=holidays,
            calendar_path=calendar_path,
        )
        locked = shares - avail

        quote = quotes_map.get(code)
        last_price = _quote_price(quote)
        prev_close = _quote_prev_close(quote)
        display_name = (quote or {}).get("name") or pos.get("name") or code

        stop_price = pos.get("stop_price")
        target_price = pos.get("target_price")
        stop_dec = _to_optional_positive_decimal(stop_price, "止损位异常") if stop_price is not None else None
        target_dec = _to_optional_positive_decimal(target_price, "止盈位异常") if target_price is not None else None

        if last_price is not None:
            mv = _q2(last_price * Decimal(shares))
            unrealized = _q2(mv - cost_basis)
            unrealized_pct = _q2((unrealized / cost_basis) * Decimal("100")) if cost_basis > 0 else Decimal("0.00")
            day_pnl = _q2((last_price - prev_close) * Decimal(shares)) if prev_close is not None else None
            total_market_val += mv
            total_unrealized += unrealized
            if day_pnl is not None:
                total_day_pnl += day_pnl

            if stop_dec is not None and last_price <= stop_dec:
                signal_status = "stop_hit"
            elif target_dec is not None and last_price >= target_dec:
                signal_status = "target_hit"
            else:
                signal_status = "holding"
        else:
            # 暂时无实时行情时，按成本估值计入总资产，防止界面骤跌
            mv = cost_basis
            total_market_val += mv
            unrealized = Decimal("0.00")
            unrealized_pct = Decimal("0.00")
            day_pnl = None
            signal_status = "no_quote"

        stop_locked = bool(pos.get("stop_locked"))
        stop_locked_at = pos.get("stop_locked_at") if stop_locked else None
        stop_locked_days: int | None = None
        if stop_locked and isinstance(stop_locked_at, str) and stop_locked_at.strip():
            try:
                lock_day = datetime.strptime(stop_locked_at.strip()[:10], "%Y-%m-%d").date()
                today_day = datetime.strptime(str(today_str)[:10], "%Y-%m-%d").date()
                stop_locked_days = max(0, (today_day - lock_day).days)
            except ValueError:
                stop_locked_days = None
        stop_review_due = bool(stop_locked and stop_locked_days is not None and stop_locked_days >= 7)

        pct_change = (quote or {}).get("pct_change")
        pos_rows.append(
            {
                "thscode": code,
                "name": display_name,
                "shares": shares,
                "available_shares": avail,
                "locked_shares": locked,
                "avg_cost": _d2f(avg_cost),
                "last_price": _d2f(last_price) if last_price is not None else None,
                "pct_change": pct_change,
                "market_value": _d2f(mv),
                "unrealized_pnl": _d2f(unrealized) if last_price is not None else None,
                "unrealized_pct": _d2f(unrealized_pct) if last_price is not None else None,
                "day_pnl": _d2f(day_pnl) if day_pnl is not None else None,
                "stop_price": pos.get("stop_price"),
                "target_price": pos.get("target_price"),
                "stop_locked": stop_locked,
                "stop_locked_at": stop_locked_at,
                "stop_locked_days": stop_locked_days,
                "stop_review_due": stop_review_due,
                "signal_status": signal_status,
                "source": pos.get("source") or "manual",
                "strategy": pos.get("strategy") or "",
                "note": pos.get("note") or "",
                "opened_at": pos.get("opened_at") or "",
                "updated_at": pos.get("updated_at") or "",
            }
        )

    pos_rows.sort(key=lambda r: r["market_value"], reverse=True)

    total_equity = _q2(cash + total_market_val)
    total_pnl = _q2(total_equity - initial_cash)
    total_return_pct = (
        _q2((total_pnl / initial_cash) * Decimal("100")) if initial_cash > 0 else Decimal("0.00")
    )
    position_ratio = (
        _q2((total_market_val / total_equity) * Decimal("100")) if total_equity > 0 else Decimal("0.00")
    )

    realized_total = Decimal("0.00")
    total_fees = Decimal("0.00")
    closed_trades = 0
    win_trades = 0
    for tr in trades:
        total_fees += _to_decimal(tr.get("total_fee", 0), "手续费异常", allow_zero=True)
        if tr.get("side") == "sell" and tr.get("realized_pnl") is not None:
            closed_trades += 1
            rp = _to_decimal(tr["realized_pnl"], "已实现盈亏异常", allow_zero=True) if float(tr["realized_pnl"]) >= 0 else Decimal(str(tr["realized_pnl"]))
            realized_total += rp
            if rp > 0:
                win_trades += 1

    win_rate = (
        _q2((Decimal(win_trades) / Decimal(closed_trades)) * Decimal("100"))
        if closed_trades > 0
        else None
    )

    return {
        "summary": {
            "initial_cash": _d2f(initial_cash),
            "cash": _d2f(cash),
            "market_value": _d2f(_q2(total_market_val)),
            "total_equity": _d2f(total_equity),
            "total_pnl": _d2f(total_pnl),
            "total_return_pct": _d2f(total_return_pct),
            "realized_pnl": _d2f(_q2(realized_total)),
            "unrealized_pnl": _d2f(_q2(total_unrealized)),
            "day_pnl": _d2f(_q2(total_day_pnl)),
            "position_ratio": _d2f(position_ratio),
            "total_fees": _d2f(_q2(total_fees)),
            "trade_count": len(trades),
            "closed_trades": closed_trades,
            "win_trades": win_trades,
            "win_rate": _d2f(win_rate) if win_rate is not None else None,
        },
        "positions": pos_rows,
        "trades": list(reversed(trades)),
        "today": today_str,
        "updated_at": account.get("updated_at") or "",
        "rules": {
            "lot_size": LOT_SIZE,
            "t_plus_1": True,
            "commission_rate": float(COMMISSION_RATE),
            "min_commission": float(MIN_COMMISSION),
            "stamp_tax_rate": float(STAMP_TAX_RATE),
            "transfer_fee_rate": float(TRANSFER_FEE_RATE),
        },
    }


def _compute_suggested_shares(
    *,
    price: Decimal,
    stop: Decimal,
    cash: Decimal,
    total_equity: Decimal,
) -> tuple[int, str]:
    """按单票 2% 风险预算、单票 30% 仓位上限与可用现金计算 100 股整数倍建议仓位。"""
    if price <= 0:
        return 0, "价格无效"

    # 预留佣金，确保买入后不会因最低 5 元或万 2.5 佣金透支
    max_cash_by_balance = cash - max(MIN_COMMISSION, _q2(cash * COMMISSION_RATE))
    if max_cash_by_balance <= 0:
        return 0, "可用资金不足一手"

    max_cash_by_cap = _q2(total_equity * Decimal("0.30"))
    budget_cash = min(max_cash_by_balance, max_cash_by_cap)

    risk_per_share = price - stop
    if stop <= 0 or risk_per_share <= 0:
        return 0, "止损无效或已触及止损位，放弃本次计划"
    risk_budget = _q2(total_equity * Decimal("0.02"))
    shares_by_risk = int((risk_budget / risk_per_share).to_integral_value(rounding=ROUND_DOWN))

    shares_by_cash = int((budget_cash / price).to_integral_value(rounding=ROUND_DOWN))
    raw_shares = min(shares_by_risk, shares_by_cash)
    lots = raw_shares // LOT_SIZE
    suggested = lots * LOT_SIZE

    if suggested < LOT_SIZE:
        min_one_lot_cost = _q2(price * Decimal(LOT_SIZE)) + max(MIN_COMMISSION, _q2(price * Decimal(LOT_SIZE) * COMMISSION_RATE))
        if cash < min_one_lot_cost:
            return 0, f"买入 1 手（{LOT_SIZE} 股）需约 {min_one_lot_cost:.2f} 元，当前可用资金不足"
        return 0, "风险预算或单票仓位上限不足一手"
    return suggested, "按单票 2% 止损风险预算与 30% 仓位上限测算"


def _daily_buy_count(account: dict[str, Any], today_str: str) -> int:
    trades = account.get("trades") or []
    return sum(1 for tr in trades if isinstance(tr, dict) and tr.get("side") == "buy" and tr.get("date") == today_str)


def _estimate_peak_equity(account: dict[str, Any], current_equity: float) -> float:
    peak = max(float(account.get("initial_cash") or 0.0), float(current_equity or 0.0))
    stored_peak = account.get("peak_equity")
    if isinstance(stored_peak, (int, float)) and not isinstance(stored_peak, bool) and stored_peak > peak:
        peak = float(stored_peak)
    return peak


def parse_trade_shares(value: Any) -> int:
    """下单股数严格解析为正整数（拒绝布尔、小数与缺省值，不再静默默认 100 股）。"""
    return _to_positive_int(value, "股数必须为正整数")


def parse_order_flags(payload: dict[str, Any], *, now: datetime | None = None) -> dict[str, Any]:
    """解析模拟下单的显式放行标记 force_override 与历史补录标记 backfill/backfill_date。"""
    force_override = payload.get("force_override", False)
    if force_override is None:
        force_override = False
    if not isinstance(force_override, bool):
        raise ValueError("force_override 必须为布尔值")
    backfill = payload.get("backfill", False)
    if backfill is None:
        backfill = False
    if not isinstance(backfill, bool):
        raise ValueError("backfill 必须为布尔值")
    raw_date = payload.get("backfill_date")
    now_dt = _now_sh(now)
    trade_now: datetime | None = None
    backfill_date = ""
    if backfill:
        if not isinstance(raw_date, str) or not raw_date.strip():
            raise ValueError("历史补录必须同时填写 backfill_date（YYYY-MM-DD）")
        try:
            day = datetime.strptime(raw_date.strip(), "%Y-%m-%d")
        except ValueError as exc:
            raise ValueError("backfill_date 格式必须为 YYYY-MM-DD") from exc
        if day.date() > now_dt.date():
            raise ValueError("补录日期不能晚于今天")
        backfill_date = day.strftime("%Y-%m-%d")
        trade_now = (
            now_dt if day.date() == now_dt.date()
            else datetime(day.year, day.month, day.day, 15, 0, 0, tzinfo=SH_TZ)
        )
    elif raw_date not in (None, ""):
        raise ValueError("backfill_date 仅可与 backfill=true 同时使用")
    return {
        "force_override": force_override,
        "backfill": backfill,
        "backfill_date": backfill_date,
        "trade_now": trade_now,
    }


def build_backfill_risk_check(backfill_date: str) -> dict[str, Any]:
    """历史补录不依赖当前盘口，跳过实时校验但必须留痕。"""
    note = f"历史补录（{backfill_date}）：已跳过实时盘口、涨跌停、大盘红灯与最低开仓额校验"
    return {
        "allowed": True,
        "risk_level": "backfill",
        "scale_factor": 1.0,
        "drawdown_pct": 0.0,
        "projected_position_pct": 0.0,
        "reasons": [],
        "warnings": [note],
        "limit_blocked": False,
        "hard_blocked": False,
        "soft_blocked": False,
        "soft_reasons": [],
        "overridden": [note],
        "backfill": True,
        "quote_ts": None,
        "quote_source": None,
    }


def build_trade_audit(
    *,
    risk_check: dict[str, Any],
    source: str,
    force_override: bool,
    backfill_date: str = "",
) -> dict[str, Any] | None:
    """若本次成交依赖 force_override 或历史补录放行，返回审计字典；否则返回 None。"""
    overrides = [str(x) for x in (risk_check.get("overridden") or [])]
    if not overrides:
        return None
    kind = "backfill" if backfill_date else "force_override"
    return {
        "kind": kind,
        "overrides": overrides,
        "source": "ai" if str(source).strip().lower() == "ai" else "manual",
        "force_override": bool(force_override),
        "backfill_date": backfill_date or None,
        "quote_ts": risk_check.get("quote_ts"),
        "quote_source": risk_check.get("quote_source"),
        "summary": ("历史补录：" if backfill_date else "force_override 放行：") + "；".join(overrides),
    }


def check_quote_freshness(
    quote: dict[str, Any] | None,
    *,
    now_ms: int,
    session_state: str | None,
) -> tuple[bool, str]:
    """校验报价 quote_ts：盘中（open）超过 5 分钟、缺时间戳或时间晚于当前均视为不可用于成交。"""
    q = quote if isinstance(quote, dict) else {}
    ts = q.get("quote_ts")
    if isinstance(ts, bool) or not isinstance(ts, int) or ts <= 0:
        return False, "报价缺少时间戳 quote_ts，无法确认新鲜度，已拒单"
    age = now_ms - ts
    if age < -QUOTE_FUTURE_SKEW_MS:
        return False, "报价时间晚于当前时间，疑似异常，已拒单"
    if session_state == "open":
        if age > QUOTE_MAX_AGE_MS:
            return False, (
                f"盘中报价已过期（{max(0, age) // 1000} 秒前，超过 {QUOTE_MAX_AGE_MS // 1000} 秒），"
                "请刷新行情后再下单"
            )
    elif age > QUOTE_OFFHOURS_MAX_AGE_MS:
        return False, "报价时间过旧（超过 4 天），请刷新行情后再下单"
    return True, ""


def evaluate_market_red_light(
    market_overview: dict[str, Any] | None,
    sim_summary: dict[str, Any] | None = None,
) -> tuple[bool, str]:
    """大盘/短线情绪任一层红灯即返回 (True, 原因)；缺少大盘数据或门控模块时不阻断。"""
    if entry_gates is None or market_overview is None:
        return False, ""
    gate_res = entry_gates.evaluate_entry_gates(market_overview, None, sim_summary=sim_summary)
    red = [
        g
        for g in (gate_res.get("gates") or [])
        if g.get("key") in ("market", "sentiment") and g.get("level") == "red"
    ]
    if not red:
        return False, ""
    return True, "；".join(f"{g['label']}：{g['summary']}" for g in red)


def _is_num(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val))


def _risk_blocked(
    reasons: list[str],
    *,
    limit: bool = False,
    kind: str = "hard",
    quote: dict[str, Any] | None = None,
) -> dict[str, Any]:
    q = quote if isinstance(quote, dict) else {}
    return {
        "allowed": False,
        "risk_level": "blocked",
        "scale_factor": 1.0,
        "drawdown_pct": 0.0,
        "projected_position_pct": 0.0,
        "reasons": list(reasons),
        "warnings": [],
        "limit_blocked": limit,
        "hard_blocked": True,
        "soft_blocked": False,
        "soft_reasons": [],
        "overridden": [],
        "block_kind": kind,
        "quote_ts": q.get("quote_ts"),
        "quote_source": q.get("source"),
    }


def evaluate_sim_trade_risk(
    account: dict[str, Any],
    *,
    side: str,
    thscode: str,
    shares: int,
    price: Any,
    quote: dict[str, Any] | None = None,
    today_str: str = "",
    total_equity: float | None = None,
    sector: str = "",
    held_sectors: list[str] | tuple[str, ...] = (),
    strict_quote: bool = False,
    now_ms: int | None = None,
    session_state: str | None = None,
    market_overview: dict[str, Any] | None = None,
    force_override: bool = False,
) -> dict[str, Any]:
    """整合 RQAlpha 一字涨跌停拦截与 vn.py 事前风控闸门，用于模拟下单前校验。

    硬护栏（涨跌停/停牌/盘口缺失或过期/单票上限/回撤熔断/单日笔数，ai 与 manual 均强制拦截，不可被 force_override 绕过）；
    软护栏（大盘红灯禁买、新开仓低于最低开仓额）仅当 force_override=True 时放行，并在 `overridden` 中列出供审计。
    `strict_quote=True` 为 HTTP 下单模式：必须带齐盘口 OHLC/昨收/成交量，且 quote_ts 须满足新鲜度要求。
    """
    clean_side = str(side or "").strip().lower()
    code = _validate_thscode(thscode)
    q = quote if isinstance(quote, dict) else {}
    stock_name = str(q.get("name") or (account.get("positions") or {}).get(code, {}).get("name") or "")

    if strict_quote:
        if not q:
            return _risk_blocked(
                ["未取得实时盘口，无法校验涨跌停与停牌，已拒单（请稍后重试）"], kind="no_quote", quote=q
            )
        ok_fresh, why = check_quote_freshness(
            q,
            now_ms=int(now_ms if now_ms is not None else datetime.now(SH_TZ).timestamp() * 1000),
            session_state=session_state,
        )
        if not ok_fresh:
            return _risk_blocked([why], kind="stale_quote", quote=q)
        missing = []
        if not (_is_num(q.get("prev_close")) and float(q["prev_close"]) > 0):
            missing.append("昨收")
        for key, label in (("open", "开盘价"), ("high", "最高价"), ("low", "最低价"), ("volume", "成交量")):
            if not (_is_num(q.get(key)) and float(q[key]) >= 0):
                missing.append(label)
        if missing:
            return _risk_blocked(
                [f"盘口数据不完整（缺少{'、'.join(missing)}），无法校验涨跌停与停牌，已拒单"],
                kind="incomplete_quote",
                quote=q,
            )

    # 1. RQAlpha 一字涨跌停 / 停牌检查
    op = q.get("open")
    hp = q.get("high")
    lp = q.get("low")
    pc = q.get("prev_close")
    vol = q.get("volume")
    has_ohlc = all(_is_num(x) and float(x) > 0 for x in (op, pc, hp, lp))
    if strict_quote or has_ohlc:
        if not (_is_num(vol) and float(vol) >= 0):
            # 不再把缺失成交量默认为 1.0，避免无量停牌股被放行
            return _risk_blocked(
                ["RQAlpha 撮合边界拦截：盘口缺少成交量，无法确认是否停牌"], limit=True, kind="no_volume", quote=q
            )
        ok_exec, exec_reason = trade_guard.check_bar_execution(
            side=clean_side,
            open_price=float(op),
            high_price=float(hp),
            low_price=float(lp),
            volume=float(vol),
            prev_close=float(pc) if _is_num(pc) else None,
            code=code,
            name=stock_name,
        )
        if not ok_exec:
            return _risk_blocked(
                [f"RQAlpha 撮合边界拦截：{exec_reason}"], limit=True, kind="limit_or_suspended", quote=q
            )

    if clean_side != "buy":
        return {
            "allowed": True,
            "risk_level": "normal",
            "scale_factor": 1.0,
            "drawdown_pct": 0.0,
            "projected_position_pct": 0.0,
            "reasons": [],
            "warnings": [],
            "limit_blocked": False,
            "hard_blocked": False,
            "soft_blocked": False,
            "soft_reasons": [],
            "overridden": [],
            "quote_ts": q.get("quote_ts"),
            "quote_source": q.get("source"),
        }

    # 2. vn.py 事前风控闸门（单票上限、单日笔数上限、板块上限、账户回撤缩容/熔断）
    price_f = float(_to_decimal(price, "成交价必须为正数"))
    planned_amt = float(shares) * price_f
    if total_equity is None:
        cash_f = float(account.get("cash") or 0.0)
        pos_mv = sum(
            int(p.get("shares") or 0) * float(p.get("avg_cost") or 0.0)
            for p in (account.get("positions") or {}).values()
            if isinstance(p, dict)
        )
        total_equity = cash_f + pos_mv
    peak_eq = _estimate_peak_equity(account, total_equity)
    existing_pos = (account.get("positions") or {}).get(code) or {}
    existing_val = float(existing_pos.get("shares") or 0) * float(
        q.get("price") or existing_pos.get("avg_cost") or price_f
    )
    gate = trade_guard.evaluate_pre_trade_risk(
        code=code,
        planned_amount=planned_amt,
        total_equity=total_equity,
        peak_equity=peak_eq,
        existing_position_value=existing_val,
        daily_buy_count=_daily_buy_count(account, today_str) if today_str else 0,
        sector=sector,
        held_sectors=held_sectors,
    )
    gate["limit_blocked"] = False
    gate["hard_blocked"] = not gate["allowed"]
    gate["soft_blocked"] = False
    gate["soft_reasons"] = []
    gate["overridden"] = []
    gate["quote_ts"] = q.get("quote_ts")
    gate["quote_source"] = q.get("source")

    # 3. 软护栏：大盘红灯禁买 / 新开仓最低金额（仅 force_override=True 可放行并留痕）
    soft: list[str] = []
    red_blocked, red_reason = evaluate_market_red_light(market_overview)
    if red_blocked:
        soft.append(f"大盘门控红灯禁买：{red_reason}")
    if strict_quote and not existing_pos and Decimal(str(round(planned_amt, 2))) < MIN_PROPOSAL_ORDER_AMOUNT:
        soft.append(
            f"新开仓金额 {planned_amt:.2f} 元低于最低开仓额 {MIN_PROPOSAL_ORDER_AMOUNT:.0f} 元（防 5 元最低佣金高摩擦）"
        )
    if soft:
        gate["soft_reasons"] = soft
        if gate["allowed"] and force_override:
            gate["overridden"] = soft
            gate["warnings"] = list(gate.get("warnings") or []) + [f"已显式 force_override 放行：{s}" for s in soft]
        elif gate["allowed"]:
            gate["allowed"] = False
            gate["soft_blocked"] = True
            gate["risk_level"] = "blocked"
            gate["reasons"] = list(gate.get("reasons") or []) + soft
    return gate


def generate_ai_proposals(
    account: dict[str, Any],
    picks_report: dict[str, Any] | None,
    quotes_map: dict[str, dict[str, Any]],
    today_str: str,
    *,
    market_overview: dict[str, Any] | None = None,
    min_order_amount: Decimal | float | int = MIN_PROPOSAL_ORDER_AMOUNT,
) -> dict[str, Any]:
    """基于现有策略选股（breakout/pullback + 23 册书策略图）和当前持仓生成 AI 模拟买卖提案。"""
    view = build_portfolio_view(account, quotes_map, today_str)
    cash = Decimal(str(view["summary"]["cash"]))
    total_equity = Decimal(str(view["summary"]["total_equity"]))
    total_eq_f = float(total_equity)
    peak_eq_f = _estimate_peak_equity(account, total_eq_f)
    daily_buys = _daily_buy_count(account, today_str)
    dd_pct = round(((peak_eq_f - total_eq_f) / peak_eq_f * 100.0), 2) if peak_eq_f > 0 else 0.0
    held_sectors = [
        str(p.get("sector") or "")
        for p in (account.get("positions") or {}).values()
        if isinstance(p, dict) and str(p.get("sector") or "").strip()
    ]

    try:
        min_order_dec = Decimal(str(min_order_amount))
        if not min_order_dec.is_finite() or min_order_dec < 0:
            min_order_dec = MIN_PROPOSAL_ORDER_AMOUNT
    except (InvalidOperation, ValueError, TypeError):
        min_order_dec = MIN_PROPOSAL_ORDER_AMOUNT

    # 仅检查大盘与短线情绪两层：任一层红灯即冻结新开仓提案（绝不拦截卖出）
    market_blocked, market_block_reason = evaluate_market_red_light(
        market_overview, view["summary"]
    )

    sell_proposals: list[dict[str, Any]] = []
    held_codes = set()
    for pos in view["positions"]:
        code = pos["thscode"]
        held_codes.add(code)
        last_price = pos["last_price"]
        if last_price is None:
            continue
        stop_price = pos["stop_price"]
        target_price = pos["target_price"]
        avail = pos["available_shares"]
        locked = pos["locked_shares"]

        trigger = ""
        title = ""
        reason = ""
        if stop_price is not None and last_price <= stop_price:
            trigger = "stop_loss"
            title = "触及止损防守位 · 建议执行模拟止损"
            reason = (
                f"现价 {last_price:.2f} 已跌破或触及预设止损位 {stop_price:.2f}，"
                "按《笑傲牛熊》《以交易为生II》纪律建议先截断亏损。"
            )
        elif target_price is not None and last_price >= target_price:
            trigger = "take_profit"
            title = "达到目标止盈位 · 建议分批或清仓兑现"
            reason = (
                f"现价 {last_price:.2f} 已达到预设止盈位 {target_price:.2f}，"
                "可按计划锁定模拟收益。"
            )

        if trigger:
            t1_locked = avail <= 0 and locked > 0
            sell_qty = avail if avail > 0 else 0
            est_gross = _q2(Decimal(str(last_price)) * Decimal(sell_qty)) if sell_qty > 0 else Decimal("0.00")
            _, _, est_fee = calc_fees("sell", est_gross, trade_date_ymd=today_str, code=code) if sell_qty > 0 else (Decimal("0.00"), Decimal("0.00"), Decimal("0.00"))
            pos_pct = round(float(Decimal(str(pos["market_value"])) / total_equity * Decimal("100")), 1) if total_equity > 0 else 0.0
            half_sell_shares = (avail // 2 // LOT_SIZE) * LOT_SIZE if avail >= LOT_SIZE * 2 else avail
            sell_ratio_pct = 50 if (trigger == "take_profit" and half_sell_shares >= LOT_SIZE and half_sell_shares < avail) else 100
            if t1_locked:
                reason += f"（受 T+1 限制，今日买入的 {locked} 股需次日方可卖出）"
                sell_sizing_note = f"当前持有 {pos['shares']} 股（占总资产 {pos_pct:.1f}%），今日买入受 T+1 限制明日可卖"
            elif trigger == "stop_loss":
                sell_sizing_note = f"建议清仓卖出 {avail} 股（占该票 100%，占总资产 {pos_pct:.1f}%）严格止损"
            elif half_sell_shares >= LOT_SIZE and half_sell_shares < avail:
                sell_sizing_note = f"建议先止盈减半 {half_sell_shares} 股（50%）锁定利润，或清仓 {avail} 股（占总资产 {pos_pct:.1f}%）"
            else:
                sell_sizing_note = f"建议清仓兑现 {avail} 股（100%，占总资产 {pos_pct:.1f}%）"
            sell_proposals.append(
                {
                    "thscode": code,
                    "name": pos["name"],
                    "trigger": trigger,
                    "title": title,
                    "price": last_price,
                    "stop_price": stop_price,
                    "target_price": target_price,
                    "held_shares": pos["shares"],
                    "available_shares": avail,
                    "locked_shares": locked,
                    "suggested_shares": sell_qty,
                    "half_sell_shares": half_sell_shares,
                    "sell_ratio_pct": sell_ratio_pct,
                    "position_pct": pos_pct,
                    "sizing_note": sell_sizing_note,
                    "estimated_gross": _d2f(est_gross),
                    "estimated_fee": _d2f(est_fee),
                    "t1_locked": t1_locked,
                    "reason": reason,
                }
            )

    report = picks_report if isinstance(picks_report, dict) else {}
    picks_status = str(report.get("status") or "unavailable")
    picks_message = str(report.get("message") or "")
    as_of = str(report.get("as_of") or "")

    buy_proposals: list[dict[str, Any]] = []
    for item in report.get("items") or []:
        if not isinstance(item, dict):
            continue
        code = str(item.get("code") or "").strip().upper()
        if not code or code in held_codes:
            continue

        quote = quotes_map.get(code)
        live_price = _quote_price(quote)
        ref_price = _to_decimal(item.get("price"), "参考价异常")
        use_price = live_price if live_price is not None else ref_price
        stop_val = _to_decimal(item.get("stop"), "止损价异常")

        entry = _to_decimal(item.get("entry"), "触发价异常")
        target_val = _q2(_to_decimal(item.get("target") or entry + (entry-stop_val)*2, "目标价异常"))

        suggested_shares, sizing_note = _compute_suggested_shares(
            price=use_price,
            stop=stop_val,
            cash=cash,
            total_equity=total_equity,
        )
        if live_price is None:
            suggested_shares, sizing_note = 0, "缺少有效现价，等待更新"
        elif not 0 < stop_val < entry < target_val or live_price <= stop_val:
            suggested_shares, sizing_note = 0, "止损已触及或计划价格无效"
        elif live_price < entry:
            suggested_shares, sizing_note = 0, "尚未触发条件买点"
        elif live_price >= target_val:
            suggested_shares, sizing_note = 0, "已达到参考目标，放弃追价"

        risk_check = evaluate_sim_trade_risk(
            account,
            side="buy",
            thscode=code,
            shares=max(LOT_SIZE, suggested_shares),
            price=use_price,
            quote=quote,
            today_str=today_str,
            total_equity=total_eq_f,
            sector=str(item.get("sector") or ""),
            held_sectors=held_sectors,
        )
        if suggested_shares >= LOT_SIZE:
            if not risk_check["allowed"]:
                suggested_shares = 0
                sizing_note = "；".join(risk_check["reasons"])
            elif risk_check["scale_factor"] < 1.0:
                scaled_lots = int((Decimal(suggested_shares) * Decimal(str(risk_check["scale_factor"])) // LOT_SIZE))
                suggested_shares = scaled_lots * LOT_SIZE
                if suggested_shares < LOT_SIZE:
                    sizing_note = "回撤降仓缩容后不足一手，建议观望"
                else:
                    sizing_note = f"{sizing_note}（{risk_check['warnings'][0]}）"

        if picks_status != "ready" and suggested_shares >= LOT_SIZE:
            suggested_shares = 0
            sizing_note = "选股数据不完整，等待完整报告后再测算"

        pre_gate_gross = _q2(use_price * Decimal(suggested_shares)) if suggested_shares >= LOT_SIZE else Decimal("0.00")
        if market_blocked:
            if suggested_shares >= LOT_SIZE:
                suggested_shares = 0
                sizing_note = f"大盘门控红灯禁买：{market_block_reason}"
            elif (
                picks_status == "ready"
                and live_price is not None
                and 0 < stop_val < entry < target_val
                and entry <= live_price < target_val
                and risk_check["allowed"]
            ):
                sizing_note = f"大盘门控红灯禁买：{market_block_reason}"
            elif sizing_note:
                sizing_note = f"{sizing_note}；大盘门控红灯禁买：{market_block_reason}"
            else:
                sizing_note = f"大盘门控红灯禁买：{market_block_reason}"
        elif suggested_shares >= LOT_SIZE and min_order_dec > 0 and pre_gate_gross < min_order_dec:
            suggested_shares = 0
            sizing_note = (
                f"建议金额 {pre_gate_gross:.2f} 元低于最低开仓额 {min_order_dec:.0f} 元"
                "（防 5 元最低佣金高摩擦），暂不开仓"
            )

        affordable = suggested_shares >= LOT_SIZE
        est_gross = _q2(use_price * Decimal(suggested_shares)) if affordable else Decimal("0.00")
        _, _, est_comm = calc_fees("buy", est_gross, trade_date_ymd=today_str, code=code) if affordable else (Decimal("0.00"), Decimal("0.00"), Decimal("0.00"))
        est_total = _q2(est_gross + est_comm) if affordable else Decimal("0.00")
        buy_pos_pct = round(float(est_gross / total_equity * Decimal("100")), 1) if affordable and total_equity > 0 else 0.0

        strategy_code = str(item.get("strategy") or "")
        strategy_label = "放量突破" if strategy_code == "breakout" else "缩量回踩"

        buy_proposals.append(
            {
                "thscode": code,
                "name": (quote or {}).get("name") or item.get("name") or code,
                "strategy": strategy_code,
                "strategy_label": strategy_label,
                "score": item.get("score"),
                "price": _d2f(_q3(use_price)),
                "price_source": "live" if live_price is not None else "close",
                "entry_trigger": item.get("entry"),
                "review_id": item.get("review_id",""),
                "stop_price": _d2f(_q3(stop_val)),
                "target_price": _d2f(target_val),
                "suggested_shares": suggested_shares,
                "position_pct": buy_pos_pct,
                "affordable": affordable,
                "estimated_gross": _d2f(est_gross),
                "estimated_fee": _d2f(est_comm),
                "estimated_total": _d2f(est_total),
                "sizing_note": sizing_note,
                "reason": item.get("reason") or "",
                "timing": item.get("timing") or "",
                "invalidation": item.get("invalidation") or "",
                "model_note": item.get("model_note") or "",
                "risk_check": risk_check,
                "graph": item.get("graph") or {"mode": "", "books": 0, "evidence": []},
            }
        )

    account_gate = trade_guard.evaluate_pre_trade_risk(
        code="ACCOUNT",
        planned_amount=0.0,
        total_equity=total_eq_f,
        peak_equity=peak_eq_f,
        daily_buy_count=daily_buys,
    )
    warnings = list(account_gate.get("warnings") or [])
    risk_level = account_gate["risk_level"]
    if market_blocked:
        risk_level = "blocked"
        warnings.append(
            f"大盘红灯保护已触发：暂停新开仓（仅允许止损/止盈卖出）——{market_block_reason}"
        )
    return {
        "as_of": as_of,
        "picks_status": picks_status,
        "picks_message": picks_message,
        "risk_guard": {
            "risk_level": risk_level,
            "drawdown_pct": dd_pct,
            "daily_buys": daily_buys,
            "max_daily_buys": 3,
            "scale_factor": account_gate["scale_factor"],
            "reasons": list(account_gate.get("reasons") or []),
            "warnings": warnings,
            "market_blocked": market_blocked,
            "market_block_reason": market_block_reason,
            "min_order_amount": float(min_order_dec),
        },
        "sell_proposals": sell_proposals,
        "buy_proposals": buy_proposals,
        "rotate_proposals": [],  # 保留旧接口字段。候选排名不触发卖出。
        "disclaimer": "AI 模拟仓建议基于历史量价策略与 23 册读书笔记策略图生成，仅用于模拟演练，不构成真实投资建议，不连接实盘账户。",
    }
