"""轻量 HTTP 极速行情层（主用腾讯财经 qt.gtimg.cn，仅依赖 Python 标准库）。

用于代替每次刷新拉起 Node CLI 进程查询现价，将单次实时报价耗时从数秒降到百毫秒级；
若网络异常或字段缺失，返回空映射，由调用方平滑回退到 hithink-finance CLI。
"""

from __future__ import annotations

import os
import threading
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any, Sequence

SH_TZ = timezone(timedelta(hours=8))
TENCENT_URL = "https://qt.gtimg.cn/q="
MAX_BATCH = 60

_CACHE_LOCK = threading.Lock()
_QUOTE_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}


def thscode_to_tencent(code: str) -> str | None:
    """将标准 thscode（如 600519.SH / 002685.SZ / 830799.BJ）转为腾讯查询前缀代码。"""
    cleaned = str(code or "").strip().upper()
    if "." not in cleaned:
        return None
    digits, exch = cleaned.split(".", 1)
    if len(digits) != 6 or not digits.isdigit():
        return None
    if exch in ("SH", "SZ", "BJ"):
        return f"{exch.lower()}{digits}"
    return None


def _to_float(raw: str) -> float | None:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        val = float(text)
    except ValueError:
        return None
    return val if (val == val and abs(val) < 1e15) else None


def _parse_quote_ts(raw_ts: str, fallback_ms: int) -> int:
    digits = "".join(ch for ch in str(raw_ts or "") if ch.isdigit())
    if len(digits) >= 14:
        try:
            dt = datetime.strptime(digits[:14], "%Y%m%d%H%M%S").replace(tzinfo=SH_TZ)
            return int(dt.timestamp() * 1000)
        except ValueError:
            pass
    return fallback_ms


def parse_tencent_payload(raw_text: str, requested_codes: Sequence[str]) -> dict[str, dict[str, Any]]:
    """解析 qt.gtimg.cn 文本响应为与 server.py 兼容的快照字典。"""
    rev_map: dict[str, str] = {}
    for code in requested_codes:
        tk = thscode_to_tencent(code)
        if tk:
            rev_map[tk] = str(code).strip().upper()

    now_ms = int(time.time() * 1000)
    out: dict[str, dict[str, Any]] = {}
    for line in str(raw_text or "").splitlines():
        if "=" not in line or "~" not in line:
            continue
        lhs, rhs = line.split("=", 1)
        tk = lhs.strip().removeprefix("v_").lower()
        code = rev_map.get(tk)
        if not code:
            continue
        payload = rhs.strip().rstrip(";").strip().strip('"')
        parts = payload.split("~")
        if len(parts) < 38:
            continue

        last_price = _to_float(parts[3])
        if last_price is None or last_price <= 0:
            continue
        prev_price = _to_float(parts[4])
        open_price = _to_float(parts[5])
        vol_lots = _to_float(parts[6])
        chg_pct = _to_float(parts[32])
        high_price = _to_float(parts[33])
        low_price = _to_float(parts[34])
        amt_wan = _to_float(parts[37])
        pe_ttm = _to_float(parts[39]) if len(parts) > 39 else None
        pb_mrq = _to_float(parts[46]) if len(parts) > 46 else None
        if pb_mrq is not None and pb_mrq <= 0:
            pb_mrq = None
        if chg_pct is None and prev_price and prev_price > 0:
            chg_pct = round((last_price - prev_price) / prev_price * 100.0, 2)

        name = str(parts[1] or "").strip()
        quote_ts = _parse_quote_ts(parts[30], now_ms)
        price_change = round(last_price - prev_price, 4) if (prev_price is not None and prev_price > 0) else None
        turnover_val = round(amt_wan * 10000.0, 2) if amt_wan is not None else None
        item: dict[str, Any] = {
            "thscode": code,
            "name": name or code,
            "last_price": last_price,
            "prev_price": prev_price,
            "open_price": open_price,
            "high_price": high_price,
            "low_price": low_price,
            "volume": round(vol_lots * 100.0, 2) if vol_lots is not None else None,
            "amount": turnover_val,
            "turnover": turnover_val,
            "price_change": price_change,
            "price_change_ratio_pct": chg_pct,
            "quote_ts": quote_ts,
            "source": "tencent",
        }
        if pe_ttm is not None:
            item["pe_ttm"] = pe_ttm
        if pb_mrq is not None:
            item["pb_mrq"] = pb_mrq
        out[code] = item
    return out


def fetch_tencent_quotes(
    codes: Sequence[str],
    *,
    timeout: float = 4.0,
    ttl: float = 3.0,
    refresh: bool = False,
) -> dict[str, dict[str, Any]]:
    """批量拉取腾讯财经实时行情快照（带短内存缓存，失败返回空 dict）。"""
    if os.getenv("FAST_QUOTES_DISABLE") == "1":
        return {}

    clean_codes: list[str] = []
    seen: set[str] = set()
    for raw in codes:
        c = str(raw or "").strip().upper()
        if c and c not in seen and thscode_to_tencent(c):
            seen.add(c)
            clean_codes.append(c)
    if not clean_codes:
        return {}

    now_mono = time.monotonic()
    result: dict[str, dict[str, Any]] = {}
    need_fetch: list[str] = []

    if ttl > 0 and not refresh:
        with _CACHE_LOCK:
            for c in clean_codes:
                hit = _QUOTE_CACHE.get(c)
                if hit and hit[0] > now_mono:
                    result[c] = dict(hit[1])
                else:
                    need_fetch.append(c)
    else:
        need_fetch = clean_codes

    for idx in range(0, len(need_fetch), MAX_BATCH):
        chunk = need_fetch[idx : idx + MAX_BATCH]
        tk_list = [thscode_to_tencent(c) for c in chunk]
        query = ",".join(t for t in tk_list if t)
        if not query:
            continue
        try:
            req = urllib.request.Request(
                TENCENT_URL + query,
                headers={"User-Agent": "Mozilla/5.0"},
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw_text = resp.read().decode("gbk", errors="replace")
            parsed = parse_tencent_payload(raw_text, chunk)
            if parsed:
                exp = time.monotonic() + max(0.5, ttl)
                with _CACHE_LOCK:
                    for code, snap in parsed.items():
                        _QUOTE_CACHE[code] = (exp, dict(snap))
                        result[code] = dict(snap)
        except Exception:
            continue

    return result
