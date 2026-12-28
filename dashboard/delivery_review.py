"""券商交割单导入、FIFO 持仓周期撮合与持仓区间消息/走势 AI 复盘引擎。

纯 Python 标准库实现，零新增第三方依赖：
- 兼容同花顺 / 东方财富 / 华泰 / 招商 / 中信等主流券商 CSV / TSV 导出（自动探测 GB18030/GBK/UTF-8 编码与分隔符）。
- 交割单持久化于 `dashboard/.sim-portfolio/delivery_slips.json`（线程锁 + 原子写盘，幂等去重）。
- 按标的与日期执行 FIFO 持仓周期撮合，产出完整已平仓（closed）与持仓中（open）周期及胜率统计。
- 结合持仓区间 K 线、基准指数与个股消息时间窗口，计算 MFE / MAE / 卖出后 5 日涨跌 / Alpha 超额收益。
- 调用本地/内网 OpenAI 兼容 LLM 生成 4 段式结构化复盘报告；无 Key 或异常时优雅降级为确定性 Markdown 报告。
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import re
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

if __package__:
    from . import llm_assistant
    from .pick_feed import write_json
else:
    import llm_assistant
    from pick_feed import write_json

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_SLIPS_PATH = BASE_DIR / ".sim-portfolio" / "delivery_slips.json"
SH_TZ = timezone(timedelta(hours=8))

_SLIPS_LOCK = threading.Lock()
_MAX_NEWS_MATCHED = 15
_MAX_NEWS_FALLBACK = 5
_NEWS_PAD_DAYS = 3
_POST_SELL_BARS = 5
_DECODE_CANDIDATES = ("utf-8-sig", "utf-8", "gb18030", "gbk")

_DATE_YMD_RE = re.compile(r"(?<!\d)(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})")
_DATE_COMPACT_RE = re.compile(r"(?<!\d)(\d{4})(\d{2})(\d{2})(?!\d)")
_NON_TRADE_KEYWORDS = (
    "撤单",
    "银证",
    "转账",
    "红利",
    "股息",
    "派息",
    "利息",
    "配号",
    "中签",
    "冻结",
    "解冻",
    "质押",
    "托管",
    "转入",
    "转出",
    "结息",
    "归本",
    "买入返售",
    "逆回购",
    "回购",
    "分红",
    "送股",
    "转增",
    "除权",
    "扣税",
    "补税",
    "缴款",
    "申购配号",
    "指定交易",
    "撤指定",
    "基金拆分",
    "货币基金",
    "天天利",
    "现金宝",
    "余额理财",
)
_HEADER_ALIASES: dict[str, tuple[str, ...]] = {
    "date": ("成交日期", "发生日期", "交收日期", "委托日期", "交易日期", "日期", "trade_date", "date"),
    "code": ("证券代码", "股票代码", "合约代码", "标的代码", "代码", "thscode", "stock_code", "code", "symbol", "ticker"),
    "name": ("证券名称", "股票名称", "合约名称", "标的名称", "名称", "简称", "stock_name", "name"),
    "side": ("买卖标志", "买卖方向", "委托方向", "操作", "方向", "业务名称", "业务类型", "摘要", "买卖", "side", "action"),
    "price": ("成交价格", "成交均价", "买入均价", "卖出均价", "均价", "价格", "成交价", "price"),
    "shares": ("成交数量", "发生数量", "数量", "股数", "成交股数", "shares", "quantity", "qty", "volume"),
    "note": ("备注", "说明", "摘要", "note", "remark", "memo"),
}
_FEE_EXACT_ALIASES = (
    "手续费",
    "佣金",
    "净佣金",
    "交易佣金",
    "印花税",
    "过户费",
    "其他杂费",
    "其他费用",
    "杂费",
    "规费",
    "经手费",
    "证管费",
    "总费用",
    "费用合计",
    "交易费用",
    "fees",
    "fee",
)
_COMMISSION_NAMES = frozenset({"手续费", "佣金", "净佣金", "交易佣金"})
_TOTAL_FEE_NAMES = frozenset({"总费用", "费用合计", "交易费用"})


def _today_sh() -> str:
    return datetime.now(SH_TZ).strftime("%Y-%m-%d")


def _to_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        num = float(val)
        return num if math.isfinite(num) else None
    s = str(val).strip()
    if not s or s in ("-", "--", "N/A", "null", "None"):
        return None
    s = (
        s.replace(",", "")
        .replace("，", "")
        .replace("¥", "")
        .replace("￥", "")
        .replace("元", "")
        .replace("股", "")
        .replace('"', "")
        .replace("'", "")
        .strip()
    )
    if not s:
        return None
    try:
        num = float(s)
    except ValueError:
        return None
    return num if math.isfinite(num) else None


def _clean_shares(val: float) -> int | float:
    return int(round(val)) if abs(val - round(val)) < 1e-6 else round(val, 4)


def _normalize_date(raw: Any) -> str | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        num = float(raw)
        if not math.isfinite(num) or num <= 0:
            return None
        # 区分 20261225 整数日期与毫秒时间戳
        if 19900101 <= num <= 20991231 and float(int(num)) == num:
            s = str(int(num))
        elif num >= 1e11:
            try:
                return datetime.fromtimestamp(num / 1000.0, SH_TZ).strftime("%Y-%m-%d")
            except (OverflowError, OSError, ValueError):
                return None
        elif num >= 1e8:
            try:
                return datetime.fromtimestamp(num, SH_TZ).strftime("%Y-%m-%d")
            except (OverflowError, OSError, ValueError):
                return None
        else:
            return None
    else:
        s = str(raw).strip()
    if not s:
        return None
    # 尝试 2026-12-25 / 2026/12/25 / 2026.12.25 / 2026年12月25日
    m = _DATE_YMD_RE.search(s)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    else:
        m2 = _DATE_COMPACT_RE.search(s)
        if not m2:
            return None
        y, mo, d = int(m2.group(1)), int(m2.group(2)), int(m2.group(3))
    try:
        dt = datetime(y, mo, d)
    except ValueError:
        return None
    return dt.strftime("%Y-%m-%d")


def _parse_side(raw: Any) -> str | None:
    s = str(raw or "").strip()
    if not s:
        return None
    low = s.lower()
    for kw in _NON_TRADE_KEYWORDS:
        if kw in s:
            return None
    has_buy = ("买" in s) or ("buy" in low) or low == "b"
    has_sell = ("卖" in s) or ("sell" in low) or low == "s"
    if has_buy and not has_sell:
        return "buy"
    if has_sell and not has_buy:
        return "sell"
    return None


def _make_slip_id(date: str, thscode: str, side: str, shares: float, price: float) -> str:
    payload = f"{date}|{thscode}|{side}|{round(float(shares), 4):.4f}|{round(float(price), 4):.4f}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]


def _dedup_key(rec: Mapping[str, Any]) -> tuple[str, str, str, float, float]:
    return (
        str(rec["date"]),
        str(rec["thscode"]),
        str(rec["side"]),
        round(float(rec["shares"]), 4),
        round(float(rec["price"]), 4),
    )


def _decode_bytes(raw: bytes) -> str:
    for enc in _DECODE_CANDIDATES:
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _normalize_header(text: str) -> str:
    s = str(text or "").replace("\ufeff", "").replace("\u3000", " ").strip().lower()
    s = s.replace("=", "").replace('"', "").replace("'", "")
    s = re.sub(r"\s+", "", s)
    # 去掉末尾括号单位说明，例如 "成交价格(元)" -> "成交价格"
    s = re.sub(r"[（(][^）)]*[）)]$", "", s)
    return s.rstrip(":：")


def _strip_excel_literal(cell: str) -> str:
    s = str(cell or "").strip()
    # 华泰/招商导出的 ="600519" 或 "	600519"
    if s.startswith('="') and s.endswith('"') and len(s) >= 3:
        return s[2:-1].strip()
    if s.startswith("'") and len(s) >= 2:
        return s[1:].strip()
    return s.strip()


def _detect_delimiter_and_header(lines: list[str]) -> tuple[str, int] | None:
    best: tuple[int, int, str, int] | None = None
    scan_limit = min(len(lines), 15)
    for idx in range(scan_limit):
        line = lines[idx]
        if not line.strip():
            continue
        for delim in ("\t", ","):
            if delim not in line:
                continue
            try:
                cols = next(csv.reader([line], delimiter=delim))
            except csv.Error:
                continue
            normed = [_normalize_header(c) for c in cols]
            hit_fields: set[str] = set()
            for field, aliases in _HEADER_ALIASES.items():
                if field == "note":
                    continue
                if any(a in normed for a in aliases):
                    hit_fields.add(field)
            score = len(hit_fields)
            has_core = {"date", "code"}.issubset(hit_fields) and ("side" in hit_fields)
            if has_core and score >= 3:
                rank = (score, len(cols), delim, idx)
                if best is None or rank[0] > best[0] or (rank[0] == best[0] and rank[1] > best[1]):
                    best = rank
    if best is None:
        return None
    return best[2], best[3]


def _build_column_map(headers: list[str]) -> tuple[dict[str, int], list[tuple[int, str]]]:
    normed = [_normalize_header(h) for h in headers]
    col_map: dict[str, int] = {}
    for field, aliases in _HEADER_ALIASES.items():
        for alias in aliases:
            for idx, col_name in enumerate(normed):
                if col_name == alias:
                    # 避免 note 误抢 side 列（如“摘要”同时在两者里）
                    if field == "note" and idx in col_map.values():
                        continue
                    col_map[field] = idx
                    break
            if field in col_map:
                break

    fee_cols: list[tuple[int, str]] = []
    seen_fee_idx: set[int] = set()
    for idx, col_name in enumerate(normed):
        if idx in seen_fee_idx:
            continue
        if col_name in _FEE_EXACT_ALIASES:
            fee_cols.append((idx, col_name))
            seen_fee_idx.add(idx)
    return col_map, fee_cols


def _sum_row_fees(row: list[str], fee_cols: list[tuple[int, str]]) -> float:
    if not fee_cols:
        return 0.0
    total_fee_vals: list[float] = []
    commission_vals: dict[str, float] = {}
    other_vals: list[float] = []
    for idx, col_name in fee_cols:
        if idx >= len(row):
            continue
        val = _to_float(_strip_excel_literal(row[idx]))
        if val is None or val == 0:
            continue
        val = abs(val)
        if col_name in _TOTAL_FEE_NAMES:
            total_fee_vals.append(val)
        elif col_name in _COMMISSION_NAMES:
            commission_vals[col_name] = val
        else:
            other_vals.append(val)

    # 若表头直接提供非零总费用列，以总费用最大值避免与分项重复累加
    if total_fee_vals:
        return round(max(total_fee_vals), 4)

    # 佣金与手续费同时出现且数值完全相同时只计一次（常见于部分券商重复导出）
    comm_sum = 0.0
    seen_comm: set[float] = set()
    for val in commission_vals.values():
        key = round(val, 4)
        if key in seen_comm:
            continue
        seen_comm.add(key)
        comm_sum += val

    return round(comm_sum + sum(other_vals), 4)


def _normalize_slip_record(raw: Mapping[str, Any], *, default_source: str = "manual") -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    date = _normalize_date(raw.get("date") or raw.get("trade_date"))
    code = llm_assistant.normalize_a_share_code(raw.get("thscode") or raw.get("code") or raw.get("symbol"))
    side = _parse_side(raw.get("side") or raw.get("action"))
    price = _to_float(raw.get("price"))
    shares_raw = _to_float(raw.get("shares"))
    fees_raw = _to_float(raw.get("fees") if "fees" in raw else raw.get("fee"))
    if not date or not code or side not in ("buy", "sell"):
        return None
    if price is None or price <= 0 or shares_raw is None or abs(shares_raw) <= 0:
        return None
    shares = _clean_shares(abs(shares_raw))
    price_clean = round(price, 4)
    fees_clean = round(max(0.0, fees_raw or 0.0), 4)
    name = str(raw.get("name") or code).strip()[:40] or code
    note = str(raw.get("note") or "").strip()[:120]
    source = str(raw.get("source") or default_source).strip()[:32] or default_source
    slip_id = _make_slip_id(date, code, side, float(shares), price_clean)
    return {
        "slip_id": slip_id,
        "date": date,
        "thscode": code,
        "name": name,
        "side": side,
        "shares": shares,
        "price": price_clean,
        "fees": fees_clean,
        "note": note,
        "source": source,
    }


def parse_delivery_csv(raw: bytes | str) -> list[dict[str, Any]]:
    """解析券商导出的 CSV / TSV 交割单，返回标准化的买卖记录列表。"""
    if isinstance(raw, (bytes, bytearray)):
        text = _decode_bytes(bytes(raw))
    elif isinstance(raw, str):
        text = raw
    else:
        return []
    if not text.strip():
        return []

    lines = [ln for ln in text.replace("\r\n", "\n").replace("\r", "\n").split("\n") if ln.strip()]
    detected = _detect_delimiter_and_header(lines)
    if detected is None:
        return []
    delim, header_idx = detected

    reader = csv.reader(io.StringIO("\n".join(lines[header_idx:])), delimiter=delim)
    rows = list(reader)
    if len(rows) < 2:
        return []

    col_map, fee_cols = _build_column_map(rows[0])
    required = ("date", "code", "side", "price", "shares")
    if not all(k in col_map for k in required):
        return []

    source_tag = "tsv" if delim == "\t" else "csv"
    out: list[dict[str, Any]] = []
    for row in rows[1:]:
        if not row or all(not str(c).strip() for c in row):
            continue

        def _cell(field: str) -> str:
            idx = col_map.get(field)
            if idx is None or idx >= len(row):
                return ""
            return _strip_excel_literal(row[idx])

        raw_side = _cell("side")
        side = _parse_side(raw_side)
        if side is None:
            continue

        rec = _normalize_slip_record(
            {
                "date": _cell("date"),
                "thscode": _cell("code"),
                "name": _cell("name"),
                "side": side,
                "price": _cell("price"),
                "shares": _cell("shares"),
                "fees": _sum_row_fees(row, fee_cols),
                "note": _cell("note"),
                "source": source_tag,
            },
            default_source=source_tag,
        )
        if rec is not None:
            out.append(rec)
    return out


def _resolve_slips_path(path: Path | None) -> Path:
    return Path(path) if path is not None else Path(DEFAULT_SLIPS_PATH)


def _sort_slips(slips: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        slips,
        key=lambda r: (
            str(r.get("date") or ""),
            str(r.get("thscode") or ""),
            0 if r.get("side") == "buy" else 1,
            str(r.get("slip_id") or ""),
        ),
    )


def _load_slips_unlocked(target: Path) -> list[dict[str, Any]]:
    if not target.exists():
        return []
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    items = payload.get("slips") if isinstance(payload, Mapping) else payload
    if not isinstance(items, list):
        return []
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str, float, float]] = set()
    for row in items:
        rec = _normalize_slip_record(row, default_source=str(row.get("source") or "csv") if isinstance(row, Mapping) else "csv")
        if rec is None:
            continue
        key = _dedup_key(rec)
        if key in seen:
            continue
        seen.add(key)
        out.append(rec)
    return _sort_slips(out)


def _save_slips_unlocked(target: Path, slips: list[dict[str, Any]]) -> None:
    write_json(target, {"slips": _sort_slips(slips), "updated_at": datetime.now(SH_TZ).strftime("%Y-%m-%d %H:%M:%S +0800")})


def list_slips(*, path: Path | None = None) -> list[dict[str, Any]]:
    """按日期升序、代码升序返回全部已保存的交割单记录。"""
    target = _resolve_slips_path(path)
    with _SLIPS_LOCK:
        return [dict(r) for r in _load_slips_unlocked(target)]


def import_slips(records: list[Mapping[str, Any]], *, path: Path | None = None) -> dict[str, Any]:
    """校验并幂等去重导入交割单记录，返回 { added, skipped, total, invalid }。"""
    target = _resolve_slips_path(path)
    added = 0
    skipped = 0
    invalid = 0
    with _SLIPS_LOCK:
        existing = _load_slips_unlocked(target)
        seen = {_dedup_key(r) for r in existing}
        for raw in records or []:
            rec = _normalize_slip_record(raw, default_source="manual")
            if rec is None:
                invalid += 1
                continue
            key = _dedup_key(rec)
            if key in seen:
                skipped += 1
                continue
            seen.add(key)
            existing.append(rec)
            added += 1
        if added > 0:
            _save_slips_unlocked(target, existing)
        return {
            "added": added,
            "skipped": skipped,
            "total": len(existing),
            "invalid": invalid,
        }


def delete_slip(slip_id: str, *, path: Path | None = None) -> bool:
    """按 slip_id 删除交割单记录，成功返回 True。"""
    sid = str(slip_id or "").strip()
    if not sid:
        return False
    target = _resolve_slips_path(path)
    with _SLIPS_LOCK:
        existing = _load_slips_unlocked(target)
        filtered = [r for r in existing if r.get("slip_id") != sid]
        if len(filtered) == len(existing):
            return False
        _save_slips_unlocked(target, filtered)
        return True


def _days_between(start_date: str, end_date: str) -> int:
    try:
        d0 = datetime.strptime(start_date, "%Y-%m-%d").date()
        d1 = datetime.strptime(end_date, "%Y-%m-%d").date()
    except ValueError:
        return 0
    return max(0, (d1 - d0).days)


def _make_episode_id(
    thscode: str,
    status: str,
    buy_date: str,
    sell_date: str | None,
    shares: float,
    avg_buy: float,
    avg_sell: float | None,
    seq: int,
) -> str:
    seed = f"{thscode}|{status}|{buy_date}|{sell_date or ''}|{shares:.4f}|{avg_buy:.4f}|{(avg_sell or 0.0):.4f}|{seq}"
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:12]


def match_holding_episodes(slips: list[Mapping[str, Any]], *, today: str = "") -> list[dict[str, Any]]:
    """按标的分组、按日期升序（同日买入排卖出前）执行 FIFO 撮合，产出持仓周期列表。"""
    today_str = _normalize_date(today) or _today_sh()
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for raw in slips or []:
        rec = _normalize_slip_record(raw)
        if rec is not None:
            grouped[rec["thscode"]].append(rec)

    episodes: list[dict[str, Any]] = []
    for code in sorted(grouped):
        rows = _sort_slips(grouped[code])
        lots: deque[dict[str, Any]] = deque()
        stock_name = code
        seq = 0

        for rec in rows:
            if rec["name"] and rec["name"] != code:
                stock_name = rec["name"]
            if rec["side"] == "buy":
                qty = float(rec["shares"])
                lots.append(
                    {
                        "date": rec["date"],
                        "name": rec["name"],
                        "remaining": qty,
                        "orig_shares": qty,
                        "price": float(rec["price"]),
                        "fees_per_share": float(rec["fees"]) / qty if qty > 0 else 0.0,
                        "slip": rec,
                    }
                )
                continue

            # 卖出：按 FIFO 消耗已有买入批次
            sell_qty = float(rec["shares"])
            sell_price = float(rec["price"])
            sell_fee_total = float(rec["fees"])
            sell_remaining = sell_qty
            matched_cost = 0.0
            matched_buy_fees = 0.0
            matched_qty = 0.0
            first_buy_date: str | None = None
            trade_items: list[dict[str, Any]] = []

            while sell_remaining > 1e-6 and lots:
                lot = lots[0]
                take = min(lot["remaining"], sell_remaining)
                if first_buy_date is None:
                    first_buy_date = lot["date"]
                lot_fee = lot["fees_per_share"] * take
                matched_cost += take * lot["price"]
                matched_buy_fees += lot_fee
                matched_qty += take
                lot["remaining"] -= take
                sell_remaining -= take
                trade_items.append(
                    {
                        "slip_id": lot["slip"]["slip_id"],
                        "date": lot["date"],
                        "side": "buy",
                        "shares": _clean_shares(take),
                        "price": round(lot["price"], 4),
                        "fees": round(lot_fee, 4),
                        "note": lot["slip"].get("note", ""),
                    }
                )
                if lot["remaining"] <= 1e-6:
                    lots.popleft()

            if matched_qty <= 1e-6 or first_buy_date is None:
                continue

            # 若卖单超出历史已记录买入量，按实际匹配比例分摊卖出费用
            matched_sell_fees = sell_fee_total * (matched_qty / sell_qty) if sell_qty > 0 else 0.0
            trade_items.append(
                {
                    "slip_id": rec["slip_id"],
                    "date": rec["date"],
                    "side": "sell",
                    "shares": _clean_shares(matched_qty),
                    "price": round(sell_price, 4),
                    "fees": round(matched_sell_fees, 4),
                    "note": rec.get("note", ""),
                }
            )
            total_fees = matched_buy_fees + matched_sell_fees
            proceeds = matched_qty * sell_price
            avg_buy = matched_cost / matched_qty
            realized_pnl = proceeds - matched_cost - total_fees
            cost_basis = matched_cost + matched_buy_fees
            return_pct = (realized_pnl / cost_basis * 100.0) if cost_basis > 0 else 0.0
            seq += 1
            episodes.append(
                {
                    "episode_id": _make_episode_id(code, "closed", first_buy_date, rec["date"], matched_qty, avg_buy, sell_price, seq),
                    "thscode": code,
                    "name": stock_name,
                    "buy_date": first_buy_date,
                    "sell_date": rec["date"],
                    "holding_days": _days_between(first_buy_date, rec["date"]),
                    "shares": _clean_shares(matched_qty),
                    "avg_buy_price": round(avg_buy, 4),
                    "avg_sell_price": round(sell_price, 4),
                    "fees": round(total_fees, 2),
                    "realized_pnl": round(realized_pnl, 2),
                    "return_pct": round(return_pct, 2),
                    "status": "closed",
                    "trades": trade_items,
                }
            )

        # 未卖出的剩余批次合并为一个 open 持仓周期
        if lots:
            open_qty = sum(lot["remaining"] for lot in lots)
            if open_qty > 1e-6:
                open_cost = sum(lot["remaining"] * lot["price"] for lot in lots)
                open_fees = sum(lot["remaining"] * lot["fees_per_share"] for lot in lots)
                first_buy_date = lots[0]["date"]
                avg_buy = open_cost / open_qty
                open_trades = [
                    {
                        "slip_id": lot["slip"]["slip_id"],
                        "date": lot["date"],
                        "side": "buy",
                        "shares": _clean_shares(lot["remaining"]),
                        "price": round(lot["price"], 4),
                        "fees": round(lot["remaining"] * lot["fees_per_share"], 4),
                        "note": lot["slip"].get("note", ""),
                    }
                    for lot in lots
                ]
                seq += 1
                episodes.append(
                    {
                        "episode_id": _make_episode_id(code, "open", first_buy_date, None, open_qty, avg_buy, None, seq),
                        "thscode": code,
                        "name": stock_name,
                        "buy_date": first_buy_date,
                        "sell_date": None,
                        "holding_days": _days_between(first_buy_date, today_str),
                        "shares": _clean_shares(open_qty),
                        "avg_buy_price": round(avg_buy, 4),
                        "avg_sell_price": None,
                        "fees": round(open_fees, 2),
                        "realized_pnl": None,
                        "return_pct": None,
                        "status": "open",
                        "trades": open_trades,
                    }
                )

    episodes.sort(
        key=lambda e: (
            str(e.get("sell_date") or e.get("buy_date") or ""),
            1 if e.get("status") == "open" else 0,
            str(e.get("thscode") or ""),
        ),
        reverse=True,
    )
    return episodes


def summarize_episodes(episodes: list[Mapping[str, Any]]) -> dict[str, Any]:
    """汇总持仓周期胜率、平均收益、平均持股天数与累计已实现盈亏。"""
    closed = [e for e in (episodes or []) if e.get("status") == "closed"]
    opened = [e for e in (episodes or []) if e.get("status") == "open"]
    win_count = sum(1 for e in closed if (float(e.get("realized_pnl") or 0.0)) > 0)
    loss_count = sum(1 for e in closed if (float(e.get("realized_pnl") or 0.0)) < 0)
    total_pnl = round(sum(float(e.get("realized_pnl") or 0.0) for e in closed), 2)

    closed_rets = [_to_float(e.get("return_pct")) for e in closed]
    valid_rets = [x for x in closed_rets if x is not None]
    avg_ret = round(sum(valid_rets) / len(valid_rets), 2) if valid_rets else None

    days_source = closed if closed else list(episodes or [])
    valid_days = [int(e["holding_days"]) for e in days_source if isinstance(e.get("holding_days"), (int, float))]
    avg_days = round(sum(valid_days) / len(valid_days), 1) if valid_days else None

    win_rate = round((win_count / len(closed)) * 100.0, 2) if closed else None
    return {
        "total_episodes": len(episodes or []),
        "closed_count": len(closed),
        "open_count": len(opened),
        "win_count": win_count,
        "loss_count": loss_count,
        "win_rate_pct": win_rate,
        "avg_return_pct": avg_ret,
        "avg_holding_days": avg_days,
        "total_realized_pnl": total_pnl,
    }


def _normalize_bars(bars: list[Mapping[str, Any]] | None) -> list[dict[str, Any]]:
    by_date: dict[str, dict[str, Any]] = {}
    for row in bars or []:
        if not isinstance(row, Mapping):
            continue
        date = _normalize_date(row.get("date"))
        if not date:
            date = _normalize_date(row.get("date_ms"))
        if not date:
            continue
        close = _to_float(row.get("close_price") if row.get("close_price") is not None else row.get("close"))
        if close is None or close <= 0:
            continue
        high = _to_float(row.get("high_price") if row.get("high_price") is not None else row.get("high"))
        low = _to_float(row.get("low_price") if row.get("low_price") is not None else row.get("low"))
        open_px = _to_float(row.get("open_price") if row.get("open_price") is not None else row.get("open"))
        volume = _to_float(row.get("volume"))
        by_date[date] = {
            "date": date,
            "open": open_px if (open_px is not None and open_px > 0) else close,
            "high": high if (high is not None and high > 0) else close,
            "low": low if (low is not None and low > 0) else close,
            "close": close,
            "volume": max(0.0, volume) if volume is not None else None,
        }
    return [by_date[d] for d in sorted(by_date)]


def _normalize_news_item(row: Mapping[str, Any]) -> dict[str, Any] | None:
    if not isinstance(row, Mapping):
        return None
    title = " ".join(str(row.get("title") or "").split())
    summary = " ".join(str(row.get("summary") or row.get("content") or "").split())
    if not title and not summary:
        return None
    raw_dt = (
        row.get("date")
        or row.get("publish_time")
        or row.get("published_at")
        or row.get("time_str")
        or row.get("time")
        or row.get("publish_time_ms")
    )
    date = _normalize_date(raw_dt)
    source = str(row.get("source") or "").strip()[:40]
    url = str(row.get("url") or row.get("jump_url") or "").strip()
    if not url.startswith(("http://", "https://")):
        url = ""
    return {
        "date": date or "",
        "title": title or summary[:60],
        "summary": summary[:180],
        "source": source,
        "url": url,
    }


def _shift_date(date_str: str, delta_days: int) -> str:
    dt = datetime.strptime(date_str, "%Y-%m-%d").date() + timedelta(days=delta_days)
    return dt.strftime("%Y-%m-%d")


def _classify_post_sell(pct: float | None) -> str | None:
    if pct is None:
        return None
    if pct >= 2.0:
        return "卖飞（卖出后继续走强）"
    if pct <= -2.0:
        return "规避回调（偏高位止盈/止损）"
    return "卖点平稳（横盘震荡）"


def build_episode_context(
    episode: Mapping[str, Any],
    history_bars: list[Mapping[str, Any]],
    news_items: list[Mapping[str, Any]] | None = None,
    benchmark_bars: list[Mapping[str, Any]] | None = None,
    *,
    today: str = "",
) -> dict[str, Any]:
    """构建单个持仓周期的区间走势指标、基准超额收益与消息面时间窗口上下文。"""
    buy_date = _normalize_date(episode.get("buy_date")) or ""
    sell_date = _normalize_date(episode.get("sell_date")) if episode.get("sell_date") else None
    is_closed = episode.get("status") == "closed" and sell_date is not None
    avg_buy = _to_float(episode.get("avg_buy_price")) or 0.0
    avg_sell = _to_float(episode.get("avg_sell_price")) if is_closed else None
    bars = _normalize_bars(history_bars)
    bench = _normalize_bars(benchmark_bars)
    today_ref = _normalize_date(today) or (bars[-1]["date"] if bars else _today_sh())
    end_date = sell_date if is_closed and sell_date else (bars[-1]["date"] if bars else today_ref)

    period_bars = [b for b in bars if buy_date <= b["date"] <= end_date] if buy_date else []
    buy_bar = next((b for b in bars if b["date"] == buy_date), None)
    sell_bar = next((b for b in bars if sell_date and b["date"] == sell_date), None)
    buy_day_close = round(buy_bar["close"], 3) if buy_bar else (round(period_bars[0]["close"], 3) if period_bars else None)
    sell_day_close = round(sell_bar["close"], 3) if sell_bar else None
    current_close = round(bars[-1]["close"], 3) if bars else None

    mfe_pct: float | None = None
    mfe_date: str | None = None
    mae_pct: float | None = None
    mae_date: str | None = None
    if period_bars and avg_buy > 0:
        best_bar = max(period_bars, key=lambda b: b["high"])
        worst_bar = min(period_bars, key=lambda b: b["low"])
        mfe_pct = round((best_bar["high"] / avg_buy - 1.0) * 100.0, 2)
        mfe_date = best_bar["date"]
        mae_pct = round((worst_bar["low"] / avg_buy - 1.0) * 100.0, 2)
        mae_date = worst_bar["date"]

    post_sell_5d_pct: float | None = None
    post_sell_ref_date: str | None = None
    post_sell_bars_count = 0
    if is_closed and sell_date and avg_sell and avg_sell > 0 and bars:
        after_bars = [b for b in bars if b["date"] > sell_date][:_POST_SELL_BARS]
        post_sell_bars_count = len(after_bars)
        if after_bars:
            ref_bar = after_bars[-1]
            post_sell_5d_pct = round((ref_bar["close"] / avg_sell - 1.0) * 100.0, 2)
            post_sell_ref_date = ref_bar["date"]

    open_unrealized_pct: float | None = None
    if not is_closed and current_close is not None and avg_buy > 0:
        open_unrealized_pct = round((current_close / avg_buy - 1.0) * 100.0, 2)

    benchmark_return_pct: float | None = None
    alpha_pct: float | None = None
    if bench and buy_date:
        b_period = [b for b in bench if buy_date <= b["date"] <= end_date]
        if len(b_period) >= 2 and b_period[0]["close"] > 0:
            benchmark_return_pct = round((b_period[-1]["close"] / b_period[0]["close"] - 1.0) * 100.0, 2)
        elif len(b_period) == 1:
            benchmark_return_pct = 0.0
        actual_ret = _to_float(episode.get("return_pct")) if is_closed else open_unrealized_pct
        if benchmark_return_pct is not None and actual_ret is not None:
            alpha_pct = round(actual_ret - benchmark_return_pct, 2)

    vols = [b["volume"] for b in period_bars if b.get("volume") is not None]
    period_volume_avg = round(sum(vols) / len(vols), 2) if vols else None

    news_start = _shift_date(buy_date, -_NEWS_PAD_DAYS) if buy_date else ""
    news_end = _shift_date(sell_date or today_ref, _NEWS_PAD_DAYS)
    parsed_news = [item for row in (news_items or []) if (item := _normalize_news_item(row)) is not None]
    matched_news = [
        item for item in parsed_news if item["date"] and news_start <= item["date"] <= news_end
    ]
    matched_news.sort(key=lambda x: x["date"])
    matched_news = matched_news[:_MAX_NEWS_MATCHED]

    fallback_recent_news: list[dict[str, Any]] = []
    news_window_note = "已匹配持仓前后 3 天内相关消息"
    if not matched_news and parsed_news:
        recent_sorted = sorted(parsed_news, key=lambda x: x["date"], reverse=True)[:_MAX_NEWS_FALLBACK]
        fallback_recent_news = [
            {**item, "is_fallback": True, "note": "非持仓期最新消息"} for item in recent_sorted
        ]
        news_window_note = "持仓区间内暂无匹配消息，以下为非持仓期最新消息供背景参考"
    elif not parsed_news:
        news_window_note = "当前暂无该标的消息数据"

    return {
        "episode": {
            "episode_id": episode.get("episode_id"),
            "thscode": episode.get("thscode"),
            "name": episode.get("name"),
            "status": episode.get("status"),
            "buy_date": buy_date,
            "sell_date": sell_date,
            "holding_days": episode.get("holding_days"),
            "shares": episode.get("shares"),
            "avg_buy_price": episode.get("avg_buy_price"),
            "avg_sell_price": episode.get("avg_sell_price"),
            "fees": episode.get("fees"),
            "realized_pnl": episode.get("realized_pnl"),
            "return_pct": episode.get("return_pct"),
        },
        "window": {
            "start_date": buy_date,
            "end_date": end_date,
            "news_start_date": news_start,
            "news_end_date": news_end,
        },
        "buy_day_close": buy_day_close,
        "sell_day_close": sell_day_close,
        "current_close": current_close,
        "open_unrealized_pct": open_unrealized_pct,
        "mfe_pct": mfe_pct,
        "mfe_date": mfe_date,
        "mae_pct": mae_pct,
        "mae_date": mae_date,
        "post_sell_5d_pct": post_sell_5d_pct,
        "post_sell_ref_date": post_sell_ref_date,
        "post_sell_bars_count": post_sell_bars_count,
        "post_sell_label": _classify_post_sell(post_sell_5d_pct),
        "benchmark_return_pct": benchmark_return_pct,
        "alpha_pct": alpha_pct,
        "period_bars_count": len(period_bars),
        "period_volume_avg": period_volume_avg,
        "matched_news": matched_news,
        "fallback_recent_news": fallback_recent_news,
        "news_window_note": news_window_note,
    }


def _fmt_opt(val: Any, digits: int = 2, suffix: str = "", signed: bool = False) -> str:
    num = _to_float(val)
    if num is None:
        return "暂无"
    fmt = f"{{:+,.{digits}f}}" if signed else f"{{:,.{digits}f}}"
    return f"{fmt.format(num)}{suffix}"


def _build_fallback_report(ctx: Mapping[str, Any], reason: str) -> str:
    ep = ctx.get("episode") if isinstance(ctx.get("episode"), Mapping) else {}
    win = ctx.get("window") if isinstance(ctx.get("window"), Mapping) else {}
    matched = list(ctx.get("matched_news") or [])
    fallback_news = list(ctx.get("fallback_recent_news") or [])
    is_closed = ep.get("status") == "closed"

    lines: list[str] = [
        f"（当前使用本地确定性复盘报告，未调用远程模型：{reason}）",
        "",
        "### 一、消息面催化回顾",
    ]
    if matched:
        lines.append(
            f"- 持仓前后 3 天窗口（{win.get('news_start_date') or '--'} 至 {win.get('news_end_date') or '--'}）共匹配到 {len(matched)} 条相关消息："
        )
        for item in matched[:8]:
            src = f"（{item['source']}）" if item.get("source") else ""
            lines.append(f"  - [{item.get('date') or '--'}] {item.get('title')}{src}")
    elif fallback_news:
        lines.append("- 持仓区间内暂无匹配消息，以下为**非持仓期最新消息**供背景参考：")
        for item in fallback_news[:5]:
            src = f"（{item['source']}）" if item.get("source") else ""
            lines.append(f"  - [{item.get('date') or '--'}] {item.get('title')}{src}")
    else:
        lines.append("- 当前暂无该标的的消息面数据，无法还原消息催化。")

    lines += [
        "",
        "### 二、持仓区间量价走势",
        f"- 标的：{ep.get('name') or ep.get('thscode')}（{ep.get('thscode')}），区间 {win.get('start_date') or '--'} 至 {win.get('end_date') or '--'}（持股 {ep.get('holding_days', '--')} 天，有效 K 线 {ctx.get('period_bars_count', 0)} 根）。",
        f"- 价格锚点：买入均价 {_fmt_opt(ep.get('avg_buy_price'), 3)} 元｜买入日收盘 {_fmt_opt(ctx.get('buy_day_close'), 3)} 元｜"
        + (
            f"卖出均价 {_fmt_opt(ep.get('avg_sell_price'), 3)} 元｜卖出日收盘 {_fmt_opt(ctx.get('sell_day_close'), 3)} 元。"
            if is_closed
            else f"最新收盘 {_fmt_opt(ctx.get('current_close'), 3)} 元（当前浮动 {_fmt_opt(ctx.get('open_unrealized_pct'), 2, '%', signed=True)}）。"
        ),
        f"- 波动极值：最大浮盈 MFE {_fmt_opt(ctx.get('mfe_pct'), 2, '%', signed=True)}（{ctx.get('mfe_date') or '暂无日期'}）｜最大浮亏 MAE {_fmt_opt(ctx.get('mae_pct'), 2, '%', signed=True)}（{ctx.get('mae_date') or '暂无日期'}）。",
        f"- 相对基准：同期上证指数 {_fmt_opt(ctx.get('benchmark_return_pct'), 2, '%', signed=True)}｜超额收益 Alpha {_fmt_opt(ctx.get('alpha_pct'), 2, '%', signed=True)}。",
    ]

    lines += [
        "",
        "### 三、买卖点客观复盘",
    ]
    if is_closed:
        ret_pct = _to_float(ep.get("return_pct"))
        pnl_val = _to_float(ep.get("realized_pnl"))
        lines.append(
            f"- 本笔已平仓：股数 {ep.get('shares')}，总费用 {_fmt_opt(ep.get('fees'), 2)} 元，已实现盈亏 {_fmt_opt(pnl_val, 2, ' 元', signed=True)}（收益率 {_fmt_opt(ret_pct, 2, '%', signed=True)}）。"
        )
        mfe = _to_float(ctx.get("mfe_pct"))
        if mfe is not None and ret_pct is not None:
            gap = round(mfe - ret_pct, 2)
            lines.append(f"- 利润留存：区间最高浮盈 {mfe:+.2f}% 与最终落袋 {ret_pct:+.2f}% 相差 {gap:.2f} 个百分点。")
        ps5 = _to_float(ctx.get("post_sell_5d_pct"))
        if ps5 is not None:
            lines.append(
                f"- 卖后追踪（{ctx.get('post_sell_bars_count')} 根交易日后，至 {ctx.get('post_sell_ref_date')}）：相对卖出均价 {ps5:+.2f}%，评估为「{ctx.get('post_sell_label')}」。"
            )
    else:
        lines.append(
            f"- 当前仍处于持仓状态（{ep.get('shares')} 股，累计分摊费用 {_fmt_opt(ep.get('fees'), 2)} 元），当前浮动收益率 {_fmt_opt(ctx.get('open_unrealized_pct'), 2, '%', signed=True)}。"
        )
        lines.append("- 尚未卖出，需结合最大浮盈/回撤幅度重点跟踪防守位与仓位节奏。")

    lines += [
        "",
        "### 四、后续纪律改进建议",
        "- 预先写明防守位与分批止盈线，避免浮盈大幅回撤或情绪化临时决策。",
        "- 复盘时对照同期上证指数 Alpha，区分个股自身强度与大盘贝塔波动。",
        "- 对照卖出后 5 日表现，仅用样本积累来优化离场规则，避免因单笔卖飞或踏空破坏纪律。",
        "",
        "仅供参考，不构成投资建议。",
    ]
    return "\n".join(lines)


def analyze_episode_with_ai(
    episode_ctx: Mapping[str, Any],
    cfg: Mapping[str, Any] | None = None,
    *,
    transport: Callable[[str, str, dict[str, str], dict[str, Any] | None, float], tuple[int, str]] | None = None,
) -> dict[str, Any]:
    """调用本地/内网 LLM 对持仓周期消息与走势做 4 段式结构化复盘，失败自动降级。"""
    t0 = time.monotonic()
    conf = dict(cfg) if cfg is not None else llm_assistant.load_config()
    model = str(conf.get("model") or llm_assistant.DEFAULT_MODEL)
    has_key = bool(str(conf.get("api_key") or "").strip())

    if not has_key and transport is None:
        reason = "尚未配置本地 LLM API Key"
        return {
            "reply": _build_fallback_report(episode_ctx, reason),
            "mode": "fallback",
            "model": "local-deterministic-review",
            "reasoning": "",
            "elapsed_ms": int((time.monotonic() - t0) * 1000),
            "fallback_reason": reason,
        }

    try:
        base_url = llm_assistant.validate_local_base_url(str(conf.get("base_url") or ""))
    except ValueError as exc:
        reason = str(exc)
        return {
            "reply": _build_fallback_report(episode_ctx, reason),
            "mode": "fallback",
            "model": "local-deterministic-review",
            "reasoning": "",
            "elapsed_ms": int((time.monotonic() - t0) * 1000),
            "fallback_reason": reason,
        }

    sys_prompt = (
        "你是本机 A 股量化看盘台的「交易交割单复盘教练」，必须使用简洁直白的简体中文。\n"
        "严格约束：\n"
        "1. 所有价格、日期、盈亏、MFE、MAE、卖出后 5 日涨跌、Alpha 和消息标题必须严格引用下方 JSON 中的精确数据，严禁编造或推测未提供的消息与数字。\n"
        "2. 若 matched_news 为空、只有 fallback_recent_news，必须明确标注“非持仓期最新消息”，不得冒充持仓期间催化。\n"
        "3. 严格按以下 4 个小节标题输出 Markdown：\n"
        "### 一、消息面催化回顾\n"
        "### 二、持仓区间量价走势\n"
        "### 三、买卖点客观复盘\n"
        "### 四、后续纪律改进建议\n"
        "4. 结尾必须附带“仅供参考，不构成投资建议”。\n\n"
        "以下是 Python 实时计算好的持仓周期上下文：\n"
        + json.dumps(episode_ctx, ensure_ascii=False)
    )
    req_body = {
        "model": model,
        "messages": [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": "请基于以上精确数据，对这笔持仓周期的消息面、区间走势、买卖点与纪律改进做客观复盘。"},
        ],
        "temperature": 0.3,
    }
    send = transport or llm_assistant._default_http_transport
    timeout_sec = max(5.0, min(llm_assistant.MAX_TIMEOUT_SEC, float(conf.get("timeout_sec") or llm_assistant.DEFAULT_TIMEOUT_SEC)))

    try:
        status, raw = send(
            "POST",
            f"{base_url}/chat/completions",
            llm_assistant._build_auth_headers(conf),
            req_body,
            timeout_sec,
        )
        if status >= 400:
            raise RuntimeError(f"HTTP {status}: {raw[:160]}")
        payload = json.loads(raw)
        final_model = str(payload.get("model") or model)
        choices = payload.get("choices") or []
        msg = (choices[0] or {}).get("message") or {} if choices else {}
        if not isinstance(msg, Mapping):
            msg = {}
        reasoning, content = llm_assistant._split_reasoning_and_content(msg)
        if not content:
            raise RuntimeError("模型返回空内容")
        if "仅供参考，不构成投资建议" not in content:
            content = content.rstrip() + "\n\n仅供参考，不构成投资建议。"
        return {
            "reply": content,
            "mode": "llm",
            "model": final_model,
            "reasoning": reasoning,
            "elapsed_ms": int((time.monotonic() - t0) * 1000),
            "fallback_reason": None,
        }
    except Exception as exc:
        reason = f"内网模型调用失败（{str(exc)[:120]}）"
        return {
            "reply": _build_fallback_report(episode_ctx, reason),
            "mode": "fallback",
            "model": "local-deterministic-review",
            "reasoning": "",
            "elapsed_ms": int((time.monotonic() - t0) * 1000),
            "fallback_reason": reason,
        }
