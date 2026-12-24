"""轻量 HTTP 极速行情层（支持腾讯 qt.gtimg.cn 与新浪 hq.sinajs.cn 自动容灾，仅依赖标准库）。

用于代替每次刷新拉起 Node CLI 进程查询现价，将单次实时报价耗时从数秒降到百毫秒级；
支持 `auto / tencent / sina / cli` 数据源路由，主源缺失或超时时自动用备用源补齐，
全部失败时返回空映射由调用方平滑回退到 hithink-finance CLI。
"""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Sequence

SH_TZ = timezone(timedelta(hours=8))
TENCENT_URL = "https://qt.gtimg.cn/q="
SINA_URL = "https://hq.sinajs.cn/list="
MAX_BATCH = 60

DEFAULT_SOURCE_CONFIG_PATH = Path(__file__).resolve().parent / ".sim-portfolio" / "quote_source.json"
ALLOWED_SOURCE_MODES: tuple[str, ...] = ("auto", "tencent", "sina", "cli")

_CACHE_LOCK = threading.Lock()
_QUOTE_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}

_STATS_LOCK = threading.Lock()
_SOURCE_STATS: dict[str, dict[str, Any]] = {
    "tencent": {"success": 0, "fail": 0, "last_latency_ms": None, "last_error": None, "last_ok_at": None},
    "sina": {"success": 0, "fail": 0, "last_latency_ms": None, "last_error": None, "last_ok_at": None},
}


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
        quote_ts = _parse_quote_ts(parts[30], 0)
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


def parse_sina_payload(raw_text: str, requested_codes: Sequence[str]) -> dict[str, dict[str, Any]]:
    """解析新浪财经 hq.sinajs.cn 文本响应为与 server.py 兼容的快照字典。"""
    rev_map: dict[str, str] = {}
    for code in requested_codes:
        tk = thscode_to_tencent(code)
        if tk:
            rev_map[tk] = str(code).strip().upper()

    out: dict[str, dict[str, Any]] = {}
    for line in str(raw_text or "").splitlines():
        if "=" not in line or '"' not in line:
            continue
        lhs, rhs = line.split("=", 1)
        tk = lhs.strip().removeprefix("var ").removeprefix("hq_str_").strip().lower()
        code = rev_map.get(tk)
        if not code:
            continue
        payload = rhs.strip().rstrip(";").strip().strip('"')
        if not payload:
            continue
        parts = payload.split(",")
        if len(parts) < 32:
            continue

        last_price = _to_float(parts[3])
        if last_price is None or last_price <= 0:
            continue
        open_price = _to_float(parts[1])
        prev_price = _to_float(parts[2])
        high_price = _to_float(parts[4])
        low_price = _to_float(parts[5])
        vol_shares = _to_float(parts[8])
        amt_yuan = _to_float(parts[9])

        chg_pct = round((last_price - prev_price) / prev_price * 100.0, 2) if (prev_price and prev_price > 0) else None
        price_change = round(last_price - prev_price, 4) if (prev_price and prev_price > 0) else None

        ts_str = f"{parts[30].strip()} {parts[31].strip()}".strip()
        quote_ts = 0
        try:
            dt = datetime.strptime(ts_str, "%Y-%m-%d %H:%M:%S").replace(tzinfo=SH_TZ)
            quote_ts = int(dt.timestamp() * 1000)
        except ValueError:
            pass

        name = str(parts[0] or "").strip()
        item: dict[str, Any] = {
            "thscode": code,
            "name": name or code,
            "last_price": last_price,
            "prev_price": prev_price,
            "open_price": open_price,
            "high_price": high_price,
            "low_price": low_price,
            "volume": round(vol_shares, 2) if vol_shares is not None else None,
            "amount": round(amt_yuan, 2) if amt_yuan is not None else None,
            "turnover": round(amt_yuan, 2) if amt_yuan is not None else None,
            "price_change": price_change,
            "price_change_ratio_pct": chg_pct,
            "quote_ts": quote_ts,
            "source": "sina",
        }
        out[code] = item
    return out


def _record_stat(
    provider: str,
    *,
    ok: bool,
    latency_ms: float | None = None,
    error: str | None = None,
) -> None:
    with _STATS_LOCK:
        st = _SOURCE_STATS.setdefault(
            provider,
            {"success": 0, "fail": 0, "last_latency_ms": None, "last_error": None, "last_ok_at": None},
        )
        if ok:
            st["success"] = int(st.get("success", 0)) + 1
            if latency_ms is not None:
                st["last_latency_ms"] = round(latency_ms, 1)
            st["last_error"] = None
            st["last_ok_at"] = datetime.now(SH_TZ).strftime("%H:%M:%S")
        else:
            st["fail"] = int(st.get("fail", 0)) + 1
            st["last_error"] = str(error or "请求失败")[:120]


def _fetch_http_quotes(
    codes: Sequence[str],
    *,
    provider: str,
    base_url: str,
    headers: dict[str, str],
    parser: Callable[[str, Sequence[str]], dict[str, dict[str, Any]]],
    timeout: float = 4.0,
    ttl: float = 3.0,
    refresh: bool = False,
) -> dict[str, dict[str, Any]]:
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
        t0 = time.monotonic()
        try:
            req = urllib.request.Request(base_url + query, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw_text = resp.read().decode("gbk", errors="replace")
            parsed = parser(raw_text, chunk)
            latency_ms = (time.monotonic() - t0) * 1000.0
            if parsed:
                _record_stat(provider, ok=True, latency_ms=latency_ms)
                exp = time.monotonic() + max(0.5, ttl)
                with _CACHE_LOCK:
                    for code, snap in parsed.items():
                        _QUOTE_CACHE[code] = (exp, dict(snap))
                        result[code] = dict(snap)
            else:
                _record_stat(provider, ok=False, error="响应无有效行情")
        except Exception as exc:
            _record_stat(provider, ok=False, error=str(exc))
            continue

    return result


def fetch_tencent_quotes(
    codes: Sequence[str],
    *,
    timeout: float = 4.0,
    ttl: float = 3.0,
    refresh: bool = False,
) -> dict[str, dict[str, Any]]:
    """批量拉取腾讯财经实时行情快照（带短内存缓存，失败返回空 dict）。"""
    return _fetch_http_quotes(
        codes,
        provider="tencent",
        base_url=TENCENT_URL,
        headers={"User-Agent": "Mozilla/5.0"},
        parser=parse_tencent_payload,
        timeout=timeout,
        ttl=ttl,
        refresh=refresh,
    )


def fetch_sina_quotes(
    codes: Sequence[str],
    *,
    timeout: float = 4.0,
    ttl: float = 3.0,
    refresh: bool = False,
) -> dict[str, dict[str, Any]]:
    """批量拉取新浪财经实时行情快照（带短内存缓存，失败返回空 dict）。"""
    return _fetch_http_quotes(
        codes,
        provider="sina",
        base_url=SINA_URL,
        headers={"User-Agent": "Mozilla/5.0", "Referer": "https://finance.sina.com.cn"},
        parser=parse_sina_payload,
        timeout=timeout,
        ttl=ttl,
        refresh=refresh,
    )


def _load_source_mode(config_path: Path | None = None) -> str:
    path = config_path or DEFAULT_SOURCE_CONFIG_PATH
    if path.exists():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            mode = str((raw or {}).get("mode") or "auto").strip().lower()
            if mode in ALLOWED_SOURCE_MODES:
                return mode
        except Exception:
            pass
    return "auto"


def get_quote_source_config(config_path: Path | None = None) -> dict[str, Any]:
    with _STATS_LOCK:
        stats_copy = {k: dict(v) for k, v in _SOURCE_STATS.items()}
    return {
        "mode": _load_source_mode(config_path),
        "supported_modes": list(ALLOWED_SOURCE_MODES),
        "stats": stats_copy,
    }


def set_quote_source_config(mode: str, config_path: Path | None = None) -> dict[str, Any]:
    cleaned = str(mode or "").strip().lower()
    if cleaned not in ALLOWED_SOURCE_MODES:
        raise ValueError(f"不支持的行情数据源模式: {mode!r}，仅支持 {', '.join(ALLOWED_SOURCE_MODES)}")
    path = config_path or DEFAULT_SOURCE_CONFIG_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"mode": cleaned}, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    with _CACHE_LOCK:
        _QUOTE_CACHE.clear()
    return get_quote_source_config(path)


def fetch_fast_quotes(
    codes: Sequence[str],
    *,
    timeout: float = 4.0,
    ttl: float = 3.0,
    refresh: bool = False,
    mode: str | None = None,
    config_path: Path | None = None,
) -> dict[str, dict[str, Any]]:
    """按配置路由批量拉取极速行情，主源缺失时自动用备用 HTTP 源补全。"""
    if os.getenv("FAST_QUOTES_DISABLE") == "1":
        return {}

    active_mode = (str(mode).strip().lower() if mode is not None else _load_source_mode(config_path))
    if active_mode == "cli":
        return {}

    if active_mode == "tencent":
        return fetch_tencent_quotes(codes, timeout=timeout, ttl=ttl, refresh=refresh)

    primary = fetch_sina_quotes if active_mode == "sina" else fetch_tencent_quotes
    backup = fetch_tencent_quotes if active_mode == "sina" else fetch_sina_quotes

    result = primary(codes, timeout=timeout, ttl=ttl, refresh=refresh)
    missing = [c for c in codes if str(c or "").strip().upper() not in result]
    if missing:
        fallback = backup(missing, timeout=timeout, ttl=ttl, refresh=refresh)
        if fallback:
            result.update(fallback)
    return result
