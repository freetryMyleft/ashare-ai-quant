#!/usr/bin/env python3
"""本地 A 股交互式看盘服务（代理已登录的 hithink-finance CLI）。"""

from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

try:
    from position_risk import (
        MAX_BODY_BYTES,
        evaluate_positions,
        normalize_quote_ts,
        parse_position_risk_request,
    )
except ImportError:
    from dashboard.position_risk import (
        MAX_BODY_BYTES,
        evaluate_positions,
        normalize_quote_ts,
        parse_position_risk_request,
    )

try:
    from risk_explanation import (
        MAX_EXPLANATION_BODY_BYTES,
        explain as explain_risk_event,
        parse_risk_explanation_request,
    )
except ImportError:
    from dashboard.risk_explanation import (
        MAX_EXPLANATION_BODY_BYTES,
        explain as explain_risk_event,
        parse_risk_explanation_request,
    )

try:
    from pick_strategy import score_stock as score_pick_stock
except ImportError:
    from dashboard.pick_strategy import score_stock as score_pick_stock

try:
    import ai_book_advisor
    import alerts
    import entry_gates
    import fast_quotes
    import pick_tracking
except ImportError:
    from dashboard import ai_book_advisor, alerts, entry_gates, fast_quotes, pick_tracking

try:
    from sim_portfolio import (
        DEFAULT_ACCOUNT_PATH as SIM_ACCOUNT_PATH,
        MAX_SIM_BODY_BYTES,
        build_backfill_risk_check,
        build_portfolio_view as build_sim_portfolio_view,
        build_trade_audit,
        evaluate_sim_trade_risk,
        execute_trade as execute_sim_trade,
        generate_ai_proposals as generate_sim_proposals,
        load_account as load_sim_account,
        parse_order_flags,
        parse_sim_json_body,
        parse_trade_shares,
        reset_account as reset_sim_account,
        update_position_plan as update_sim_plan,
    )
except ImportError:
    from dashboard.sim_portfolio import (
        DEFAULT_ACCOUNT_PATH as SIM_ACCOUNT_PATH,
        MAX_SIM_BODY_BYTES,
        build_backfill_risk_check,
        build_portfolio_view as build_sim_portfolio_view,
        build_trade_audit,
        evaluate_sim_trade_risk,
        execute_trade as execute_sim_trade,
        generate_ai_proposals as generate_sim_proposals,
        load_account as load_sim_account,
        parse_order_flags,
        parse_sim_json_body,
        parse_trade_shares,
        reset_account as reset_sim_account,
        update_position_plan as update_sim_plan,
    )

BASE_DIR = Path(__file__).resolve().parent
INDEX_PATH = BASE_DIR / "index.html"
DIST_DIR = BASE_DIR / "dist"
DIST_INDEX_PATH = DIST_DIR / "index.html"

_ASSET_CONTENT_TYPES = {
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".json": "application/json; charset=utf-8",
    ".woff2": "font/woff2",
    ".map": "application/json; charset=utf-8",
}

HOST = "127.0.0.1"
PORT = int(os.environ.get("DASHBOARD_PORT") or os.environ.get("PORT") or "8787")

THSCODE_RE = re.compile(r"^[0-9A-Za-z._-]+$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
ALLOWED_BOARD_TYPES = {"all", "org", "hot_money"}
SH_TZ = timezone(timedelta(hours=8))

# 简单内存缓存：key -> (expire_monotonic, payload)
_CACHE: dict[str, tuple[float, Any]] = {}
_CACHE_LOCK = threading.Lock()


def now_sh_iso() -> str:
    return datetime.now(SH_TZ).strftime("%Y-%m-%d %H:%M:%S %z")


def validate_thscode(code: str) -> str:
    cleaned = code.strip()
    if not cleaned or len(cleaned) > 32 or not THSCODE_RE.match(cleaned):
        raise ValueError(f"非法的标的代码: {code!r}")
    return cleaned


def _infer_ashare_code(raw: str) -> str | None:
    s = raw.strip().upper()
    if re.match(r"^\d{6}\.(SH|SZ|BJ)$", s):
        return s
    m = re.match(r"^(SH|SZ|BJ)[\s._-]*(\d{6})$", s)
    if m:
        return f"{m.group(2)}.{m.group(1)}"
    m = re.match(r"^(\d{6})$", s)
    if m:
        d = m.group(1)
        if d.startswith(("60", "68", "90", "5")):
            return f"{d}.SH"
        if d.startswith(("00", "20", "30", "15", "16", "18")):
            return f"{d}.SZ"
        if d.startswith(("4", "8", "92")):
            return f"{d}.BJ"
    return None


def resolve_thscode(raw_input: str, refresh: bool = False) -> str:
    """将用户输入的代码（如 600519）或中文股票名称（如 景旺电子）解析为标准 thscode。"""
    cleaned = str(raw_input or "").strip()
    if not cleaned:
        raise ValueError("请输入要评分的股票代码或名称")
    inferred = _infer_ashare_code(cleaned)
    if inferred:
        return inferred
    if THSCODE_RE.match(cleaned):
        return validate_thscode(cleaned).upper()

    res = handle_search({"q": [cleaned]}, refresh)
    items = [item for item in ((res or {}).get("item") or []) if isinstance(item, dict) and item.get("thscode")]
    if not items:
        raise ValueError(f"未找到匹配的股票或代码：{cleaned}")
    exact = next((it for it in items if str(it.get("name") or "").strip().upper() == cleaned.upper()), None)
    pick = exact or next((it for it in items if it.get("asset_type") == "a-share"), None) or items[0]
    return validate_thscode(str(pick["thscode"])).upper()


def validate_int(raw: str | int | None, default: int, min_val: int, max_val: int) -> int:
    if raw is None or isinstance(raw, bool):
        return default
    if isinstance(raw, int):
        val = raw
    else:
        text = str(raw).strip()
        if not text:
            return default
        val = int(text)
    if val < min_val or val > max_val:
        raise ValueError(f"整数参数超出范围 [{min_val}, {max_val}]: {val}")
    return val


AUTH_STATUS_TIMEOUT = 5
_AUTH_METHOD_RE = re.compile(r"^[a-z0-9_-]{1,32}$")
_AUTH_LOGIN_GUIDANCE = {
    "AUTH_REFRESH_UNCERTAIN": (
        "登录状态刷新结果未确认，为避免重复使用旧凭据，"
        "请在终端运行 hithink-finance auth login --method oauth 重新登录后刷新重试"
    ),
    "AUTH_LOGIN_REQUIRED": (
        "同花顺 CLI 登录已失效或尚未登录，"
        "请在终端运行 hithink-finance auth login --method oauth 重新登录后刷新重试"
    ),
}


def _parse_json_object(raw: str) -> dict[str, Any] | None:
    try:
        obj = json.loads(raw)
    except json.JSONDecodeError:
        return None
    return obj if isinstance(obj, dict) else None


def _format_cli_error(payload: dict[str, Any]) -> str:
    err = payload.get("error") if isinstance(payload.get("error"), dict) else {}
    code = str(err.get("code") or "").strip().upper()
    if code in _AUTH_LOGIN_GUIDANCE:
        return _AUTH_LOGIN_GUIDANCE[code]
    return str(err.get("message") or payload.get("message") or "CLI 调用失败")


def run_cli(args: list[str], ttl: int = 0, refresh: bool = False) -> Any:
    """安全执行 hithink-finance CLI 并解析 JSON 输出。"""
    cache_key = json.dumps(args, ensure_ascii=False)
    if ttl > 0 and not refresh:
        with _CACHE_LOCK:
            hit = _CACHE.get(cache_key)
            if hit and hit[0] > time.monotonic():
                return hit[1]

    cmd = ["hithink-finance", *args, "--format", "json"]

    def invoke(*, bypass_worker: bool = False) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            cmd,
            shell=False,
            stdin=subprocess.DEVNULL,  # A background Node process must not inherit a macOS TTY.
            capture_output=True,
            text=True,
            timeout=25,
            check=False,
            env={**os.environ, "HITHINK_FINANCE_NO_WORKER": "1"} if bypass_worker else None,
        )

    def parse_result(proc: subprocess.CompletedProcess[str]) -> dict[str, Any]:
        stdout = (proc.stdout or "").strip()
        stderr = (proc.stderr or "").strip()
        payload = _parse_json_object(stdout) or _parse_json_object(stderr)
        if payload is not None:
            return payload
        if "node::PlatformInit" in stderr and "Assertion failed" in stderr:
            raise RuntimeError("行情工具启动时无法读取终端状态，请刷新重试")
        if stdout:
            raise RuntimeError(f"CLI 返回非 JSON 内容: {stdout[:200]}")
        raise RuntimeError(stderr.splitlines()[0][:200] if stderr else f"CLI 未返回数据 (exit={proc.returncode})")

    try:
        proc = invoke()
        payload = parse_result(proc)
        if (payload.get("error") or {}).get("code") == "WORKER_BUSY":
            # Retry one read-only request without the shared local worker.
            proc = invoke(bypass_worker=True)
            payload = parse_result(proc)
    except FileNotFoundError as exc:
        raise RuntimeError("未找到 hithink-finance 命令，请确认 CLI 已全局安装") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"CLI 调用超时: {' '.join(args[:3])}") from exc

    if proc.returncode != 0 or not payload.get("ok"):
        raise RuntimeError(_format_cli_error(payload))

    data = payload.get("data")
    if args[:2] in (["special", "limit-up-pool"], ["market", "snapshot"]) and isinstance(data, dict):
        meta = payload.get("meta") or {}
        data = {**data, "truncated": bool(data.get("truncated") or meta.get("truncated"))}
        if "total" not in data and meta.get("total") is not None:
            data["total"] = meta["total"]
    if ttl > 0:
        with _CACHE_LOCK:
            _CACHE[cache_key] = (time.monotonic() + ttl, data)
    return data


_RAW_RUN_CLI = run_cli
_RAW_FAST_QUOTES = fast_quotes.fetch_tencent_quotes


def _should_use_fast_quotes() -> bool:
    """生产环境自动启用极速行情；若单测已 mock run_cli 且未 mock fast_quotes，则尊重单测桩。"""
    return (run_cli is _RAW_RUN_CLI) or (fast_quotes.fetch_tencent_quotes is not _RAW_FAST_QUOTES)


def _fetch_fast_quotes(codes: list[str], *, ttl: float = 3.0, refresh: bool = False) -> dict[str, Any]:
    if fast_quotes.fetch_tencent_quotes is not _RAW_FAST_QUOTES:
        return fast_quotes.fetch_tencent_quotes(codes, ttl=ttl, refresh=refresh)
    if _should_use_fast_quotes():
        return fast_quotes.fetch_fast_quotes(codes, ttl=ttl, refresh=refresh)
    return {}


def handle_search(params: dict[str, list[str]], refresh: bool) -> Any:
    q = (params.get("q", [""])[0] or "").strip()
    if not q:
        return {"item": [], "timestamp": None}
    if len(q) > 64:
        raise ValueError("搜索关键词过长")
    return run_cli(["symbol", "search", "--q", q, "--limit", "12"], ttl=60, refresh=refresh)


def is_etf_code(code: str) -> bool:
    """判断是否为上交所/深交所场内 ETF 或 LOF 代码。"""
    if "." not in code:
        return False
    digits, exch = code.split(".", 1)
    if exch == "SH" and digits.startswith("5"):
        return True
    if exch == "SZ" and digits.startswith(("15", "16", "18")):
        return True
    return False


def lookup_symbol_name(code: str, refresh: bool) -> str | None:
    try:
        res = run_cli(["symbol", "search", "--q", code.split(".", 1)[0], "--limit", "5"], ttl=300, refresh=refresh)
        for item in (res or {}).get("item") or []:
            if item.get("thscode") == code and item.get("name"):
                return str(item["name"])
    except Exception:
        return None
    return None


def handle_stock(params: dict[str, list[str]], refresh: bool) -> Any:
    code = validate_thscode(params.get("thscode", ["600519.SH"])[0])
    days = validate_int(params.get("days", [None])[0], default=180, min_val=30, max_val=500)

    # 对齐到 5 分钟边界，让 K 线冷数据能真正命中 ttl=300 缓存（手动 refresh=True 时跳过缓存）
    end_ms = ((int(time.time()) // 300) + 1) * 300 * 1000
    # 日历天约需交易日数量的 1.65 倍，再留 15 天缓冲以覆盖长假
    start_ms = end_ms - int((days * 1.65 + 15) * 86400 * 1000)

    fast_snap = _fetch_fast_quotes([code], ttl=3.0, refresh=refresh).get(code)

    if is_etf_code(code):
        with ThreadPoolExecutor(max_workers=3) as pool:
            f_snap = None if fast_snap else pool.submit(run_cli, ["fund", "snapshot", "--thscode", code], 10, refresh)
            f_name = None if (fast_snap and fast_snap.get("name")) else pool.submit(lookup_symbol_name, code, refresh)
            f_hist = pool.submit(
                run_cli,
                [
                    "fund",
                    "history",
                    "--thscode",
                    code,
                    "--start-ms",
                    str(start_ms),
                    "--end-ms",
                    str(end_ms),
                ],
                300,
                refresh,
            )
            snap_data = f_snap.result() if f_snap else None
            etf_name = fast_snap.get("name") if (fast_snap and fast_snap.get("name")) else (f_name.result() if f_name else None)
            hist_data = f_hist.result()

        snap_items = (snap_data or {}).get("item") or []
        hist_items = (hist_data or {}).get("item") or []
        return {
            "thscode": code,
            "snapshot": fast_snap if fast_snap else (snap_items[0] if snap_items else None),
            "valuation": {"thscode": code, "name": etf_name} if etf_name else None,
            "history": hist_items[-days:] if len(hist_items) > days else hist_items,
            "history_adjust": "forward",
            "snapshot_timestamp": fast_snap.get("quote_ts") if fast_snap else (snap_data or {}).get("timestamp"),
            "history_timestamp": (hist_data or {}).get("timestamp"),
        }

    with ThreadPoolExecutor(max_workers=3) as pool:
        f_snap = None if fast_snap else pool.submit(
            run_cli, ["market", "snapshot", "--thscodes", code], 10, refresh
        )
        f_val = pool.submit(
            run_cli, ["valuation", "snapshot", "--thscodes", code], 300, False
        )
        f_hist = pool.submit(
            run_cli,
            [
                "market",
                "history",
                "--thscode",
                code,
                "--start-ms",
                str(start_ms),
                "--end-ms",
                str(end_ms),
                "--adjust",
                "forward",
            ],
            300,
            refresh,
        )
        snap_data = f_snap.result() if f_snap else None
        try:
            val_data = f_val.result()
        except Exception:
            val_data = {"item": []}
        hist_data = f_hist.result()

    snap_items = (snap_data or {}).get("item") or []
    val_items = (val_data or {}).get("item") or []
    val_item = val_items[0] if val_items else None
    if val_item is None and fast_snap:
        val_item = {
            "thscode": code,
            "name": fast_snap.get("name"),
            "pe_ttm": fast_snap.get("pe_ttm"),
            "pb_mrq": fast_snap.get("pb_mrq"),
        }
    hist_items = (hist_data or {}).get("item") or []

    return {
        "thscode": code,
        "snapshot": fast_snap if fast_snap else (snap_items[0] if snap_items else None),
        "valuation": val_item,
        "history": hist_items[-days:] if len(hist_items) > days else hist_items,
        "history_adjust": "forward",
        "snapshot_timestamp": fast_snap.get("quote_ts") if fast_snap else (snap_data or {}).get("timestamp"),
        "history_timestamp": (hist_data or {}).get("timestamp"),
    }


def handle_watchlist(params: dict[str, list[str]], refresh: bool) -> Any:
    raw = (params.get("thscodes", [""])[0] or "").strip()
    if not raw:
        return {"item": [], "timestamp": None, "names": {}}
    seen: set[str] = set()
    codes: list[str] = []
    for c in raw.split(","):
        if not c.strip():
            continue
        code = validate_thscode(c)
        if code not in seen:
            seen.add(code)
            codes.append(code)
    if not codes:
        return {"item": [], "timestamp": None, "names": {}}
    if len(codes) > 100:
        raise ValueError("单次最多查询 100 只标的")

    fast_map = _fetch_fast_quotes(codes, ttl=3.0, refresh=refresh)
    all_items: list[Any] = []
    all_names: dict[str, str] = {}
    latest_ts: int | None = None
    for c in codes:
        fast_item = fast_map.get(c)
        if fast_item:
            all_items.append(fast_item)
            if fast_item.get("name"):
                all_names[c] = str(fast_item["name"])
            ts = normalize_quote_ts(fast_item.get("quote_ts"))
            if ts is not None and (latest_ts is None or ts > latest_ts):
                latest_ts = ts

    missing_codes = [c for c in codes if c not in fast_map]
    etf_codes = [c for c in missing_codes if is_etf_code(c)]
    stock_codes = [c for c in missing_codes if not is_etf_code(c)]
    chunks = [stock_codes[i : i + 30] for i in range(0, len(stock_codes), 30)]

    def fetch_stock_chunk(chunk: list[str]) -> tuple[list[Any], int | None, dict[str, str]]:
        joined = ",".join(chunk)
        with ThreadPoolExecutor(max_workers=2) as sub_pool:
            f_snap = sub_pool.submit(
                run_cli, ["market", "snapshot", "--thscodes", joined], 20, refresh
            )
            f_val = sub_pool.submit(
                run_cli, ["valuation", "snapshot", "--thscodes", joined], 60, refresh
            )
            snap_data = f_snap.result() or {}
            try:
                val_data = f_val.result() or {}
            except Exception:
                val_data = {"item": []}
        chunk_names = {
            item["thscode"]: item.get("name")
            for item in (val_data.get("item") or [])
            if item.get("thscode") and item.get("name")
        }
        batch_ts = normalize_quote_ts(snap_data.get("timestamp"))
        raw_items = snap_data.get("item") or []
        tagged_items = [
            {**item, "quote_ts": batch_ts} if isinstance(item, dict) else item
            for item in raw_items
        ]
        return (
            tagged_items,
            batch_ts,
            chunk_names,
        )

    def fetch_etf(code: str) -> tuple[list[Any], int | None, dict[str, str]]:
        with ThreadPoolExecutor(max_workers=2) as sub_pool:
            f_snap = sub_pool.submit(
                run_cli, ["fund", "snapshot", "--thscode", code], 20, refresh
            )
            f_name = sub_pool.submit(lookup_symbol_name, code, refresh)
            snap_data = f_snap.result() or {}
            name = f_name.result()
        names_map = {code: name} if name else {}
        batch_ts = normalize_quote_ts(snap_data.get("timestamp"))
        raw_items = snap_data.get("item") or []
        tagged_items = [
            {**item, "quote_ts": batch_ts} if isinstance(item, dict) else item
            for item in raw_items
        ]
        return (tagged_items, batch_ts, names_map)

    if chunks or etf_codes:
        with ThreadPoolExecutor(max_workers=min(4, max(1, len(chunks) + len(etf_codes)))) as pool:
            futures = [pool.submit(fetch_stock_chunk, ch) for ch in chunks] + [
                pool.submit(fetch_etf, ec) for ec in etf_codes
            ]
            for fut in futures:
                items, ts, chunk_names = fut.result()
                all_items.extend(items)
                all_names.update(chunk_names)
                if ts is not None and (latest_ts is None or ts > latest_ts):
                    latest_ts = ts

    # 按传入顺序排序返回
    order = {c: idx for idx, c in enumerate(codes)}
    all_items.sort(key=lambda x: order.get(x.get("thscode", ""), 999999))

    return {
        "item": all_items,
        "timestamp": latest_ts,
        "names": all_names,
    }


def current_session(now):
    return market_session.session(now, lambda: run_cli(["market","calendar"], ttl=1800))


def handle_limit_up(params: dict[str, list[str]], refresh: bool) -> Any:
    size = validate_int(params.get("size", [None])[0], default=100, min_val=1, max_val=200)
    now = datetime.now(SH_TZ)
    state = current_session(now)
    try:
        data = run_cli(["special", "limit-up-pool", "--size", str(size)], ttl=20, refresh=refresh)
    except RuntimeError:
        if state not in ("closed", "preopen"):
            raise
        data = {"item": [], "timestamp": None}
    return market_session.pool(data, size, now, state)


def handle_ladder(_params: dict[str, list[str]], refresh: bool) -> Any:
    return run_cli(["special", "limit-up-ladder"], ttl=60, refresh=refresh)


def handle_hot(params: dict[str, list[str]], refresh: bool) -> Any:
    limit = validate_int(params.get("limit", [None])[0], default=50, min_val=1, max_val=100)
    raw = run_cli(["special", "hot-stock", "--limit", str(limit)], ttl=20, refresh=refresh)
    result = dict(raw or {})
    items = [dict(x) for x in (result.get("item") or []) if isinstance(x, dict)]
    codes = [str(x.get("thscode") or "").strip().upper() for x in items if x.get("thscode")]

    flows: dict[str, dict[str, Any]] = {}
    if codes:
        try:
            flows = market_intel.fetch_fund_flows_batch(codes, refresh=refresh)
        except Exception:
            flows = {}

    main_total = 0.0
    dark_total = 0.0
    matched = 0
    both_in = 0
    dark_absorb = 0
    both_out = 0
    for row in items:
        code = str(row.get("thscode") or "").strip().upper()
        fl = flows.get(code)
        if fl:
            row.update(fl)
            matched += 1
            if fl.get("main_net") is not None:
                main_total += float(fl["main_net"])
            if fl.get("dark_net") is not None:
                dark_total += float(fl["dark_net"])
            sig = fl.get("flow_signal")
            if sig == "明暗共振流入":
                both_in += 1
            elif sig == "明出暗吸":
                dark_absorb += 1
            elif sig == "明暗共振流出":
                both_out += 1
        else:
            row.setdefault("flow_signal", "待刷新")
            row.setdefault("flow_tone", "flat")

    result["item"] = items
    result["flow_summary"] = {
        "matched_count": matched,
        "main_net_total": round(main_total, 2),
        "dark_net_total": round(dark_total, 2),
        "both_in_count": both_in,
        "dark_absorb_count": dark_absorb,
        "both_out_count": both_out,
    }
    result["dark_flow_note"] = market_intel.DARK_FLOW_NOTE
    return result


def handle_dragon_tiger(params: dict[str, list[str]], refresh: bool) -> Any:
    board_type = (params.get("board_type", ["all"])[0] or "all").strip()
    if board_type not in ALLOWED_BOARD_TYPES:
        raise ValueError(f"非法的榜单类别: {board_type!r}")
    date_str = (params.get("date", [""])[0] or "").strip()
    if date_str and not DATE_RE.match(date_str):
        raise ValueError(f"非法日期格式 (需 YYYY-MM-DD): {date_str!r}")

    args = ["special", "dragon-tiger", "--board-type", board_type]
    if date_str:
        args.extend(["--date", date_str])

    data = run_cli(args, ttl=60, refresh=refresh)
    fallback_note = None

    # 盘中未传日期且当日尚未公布龙虎榜时，自动取最近上一交易日
    if not date_str and not (data or {}).get("stock_items"):
        ladder = run_cli(["special", "limit-up-ladder"], ttl=60, refresh=refresh)
        date_list = ((ladder or {}).get("window") or {}).get("date_list") or []
        today_str = datetime.now(SH_TZ).strftime("%Y-%m-%d")
        prev_date = None
        for d in date_list:
            if d != today_str:
                prev_date = d
                break
        if prev_date and DATE_RE.match(prev_date):
            fb_data = run_cli(
                ["special", "dragon-tiger", "--board-type", board_type, "--date", prev_date],
                ttl=60,
                refresh=refresh,
            )
            if (fb_data or {}).get("stock_items"):
                data = fb_data
                fallback_note = f"今日盘中龙虎榜尚未公布，已自动展示上一交易日（{prev_date}）数据。"

    result = dict(data or {})
    if fallback_note:
        result["fallback_note"] = fallback_note
    return result


if __package__:
    from . import analytics, brief_scheduler, daily_brief, delivery_review, kronos_eval, kronos_forecast, llm_assistant, local_warehouse, market_intel, market_overview, perf_metrics, portfolio_opt, public_gateway, vibe_bridge, review_api, review_store, rolling, market_session, alert_monitor
    from .daily_picks import handle as handle_daily_picks
else:
    import analytics, brief_scheduler, daily_brief, delivery_review, kronos_eval, kronos_forecast, llm_assistant, local_warehouse, market_intel, market_overview, perf_metrics, portfolio_opt, public_gateway, vibe_bridge, review_api, review_store, rolling, market_session, alert_monitor
    from daily_picks import handle as handle_daily_picks

MAX_DELIVERY_IMPORT_BYTES = 2 * 1024 * 1024


def _build_delivery_overview() -> dict[str, Any]:
    slips = delivery_review.list_slips()
    episodes = delivery_review.match_holding_episodes(slips)
    summary = delivery_review.summarize_episodes(episodes)
    return {
        "slips": slips,
        "episodes": episodes,
        "summary": summary,
    }


def handle_delivery_slips(_params: dict[str, list[str]], _refresh: bool) -> Any:
    return _build_delivery_overview()


def _sim_today_str() -> str:
    return datetime.now(SH_TZ).strftime("%Y-%m-%d")


def _extract_quote_price(item: dict[str, Any]) -> float | None:
    for key in ("last_price", "latest_price", "close_price", "price", "nav", "unit_nav"):
        val = item.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool) and val > 0:
            return float(val)
    return None


def _extract_quote_num(
    item: dict[str, Any], keys: tuple[str, ...], *, allow_zero: bool = False
) -> float | None:
    for key in keys:
        val = item.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            fval = float(val)
            if fval > 0 or (allow_zero and fval == 0):
                return fval
    return None


def _extract_prev_close(item: dict[str, Any]) -> float | None:
    for key in ("prev_price", "pre_close_price", "prev_close", "pre_close"):
        val = item.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool) and val > 0:
            return float(val)
    return None


def _fetch_sim_quotes(codes: list[str], refresh: bool) -> dict[str, dict[str, Any]]:
    clean_codes: list[str] = []
    seen: set[str] = set()
    for c in codes:
        code = str(c or "").strip().upper()
        if code and code not in seen:
            seen.add(code)
            clean_codes.append(code)
    if not clean_codes:
        return {}

    try:
        res = handle_watchlist({"thscodes": [",".join(clean_codes)]}, refresh)
    except Exception:
        return {}

    names_map = (res or {}).get("names") or {}
    fallback_ts = normalize_quote_ts((res or {}).get("timestamp"))
    quotes: dict[str, dict[str, Any]] = {}
    for item in (res or {}).get("item") or []:
        if not isinstance(item, dict):
            continue
        code = str(item.get("thscode") or "").strip().upper()
        if not code:
            continue
        price = _extract_quote_price(item)
        prev_close = _extract_prev_close(item)
        pct_change = item.get("price_change_ratio_pct")
        if pct_change is None:
            pct_change = item.get("change_ratio")
        if pct_change is None and price is not None and prev_close:
            pct_change = round((price - prev_close) / prev_close * 100, 2)
        quote_ts = normalize_quote_ts(item.get("quote_ts"))
        if quote_ts is None:
            quote_ts = fallback_ts
        raw_source = str(item.get("source") or "").strip().lower()
        source = raw_source or ("cli" if quote_ts is not None else "unknown")
        quotes[code] = {
            "price": price,
            "prev_close": prev_close,
            "open": _extract_quote_num(item, ("open", "open_price")),
            "high": _extract_quote_num(item, ("high", "high_price")),
            "low": _extract_quote_num(item, ("low", "low_price")),
            "volume": _extract_quote_num(item, ("volume", "vol"), allow_zero=True),
            "pct_change": pct_change,
            "name": names_map.get(code) or item.get("name"),
            "quote_ts": quote_ts,
            "source": source,
        }
    return quotes


def _load_latest_picks_report(refresh: bool) -> dict[str, Any]:
    # 模拟页复用当前交易周期的榜单，避免读到历史目录中的过期计划。
    return handle_daily_picks({}, False)


def handle_sim_account(_params: dict[str, list[str]], refresh: bool) -> Any:
    account = load_sim_account(SIM_ACCOUNT_PATH)
    codes = list((account.get("positions") or {}).keys())
    quotes = _fetch_sim_quotes(codes, refresh)
    return build_sim_portfolio_view(account, quotes, _sim_today_str())


def handle_sim_proposals(_params: dict[str, list[str]], refresh: bool) -> Any:
    account = load_sim_account(SIM_ACCOUNT_PATH)
    picks_report = _load_latest_picks_report(refresh)
    codes = list((account.get("positions") or {}).keys())
    for item in (picks_report or {}).get("items") or []:
        if isinstance(item, dict) and item.get("code"):
            codes.append(str(item["code"]))
    quotes = _fetch_sim_quotes(codes, refresh)
    try:
        mkt_ov = handle_market_overview({}, False)
    except Exception:
        mkt_ov = None
    return generate_sim_proposals(
        account,
        picks_report,
        quotes,
        _sim_today_str(),
        market_overview=mkt_ov,
    )


def handle_pick_score(params: dict[str, list[str]], refresh: bool) -> Any:
    raw_code = (params.get("thscode", [""])[0] or "").strip()
    if not raw_code:
        raise ValueError("请输入要评分的股票代码或名称")
    code = resolve_thscode(raw_code, refresh)
    stock_data = handle_stock({"thscode": [code], "days": ["90"]}, refresh)
    val = stock_data.get("valuation") or {}
    name = str(val.get("name") or lookup_symbol_name(code, refresh) or code)
    now = datetime.now(SH_TZ)
    cutoff = now if (now.hour, now.minute) >= (15, 30) else now - timedelta(days=1)
    days = run_cli(["market", "calendar"], ttl=300, refresh=refresh)["item"]
    last = max(x["date_ms"] for x in days if x["date"] <= cutoff.strftime("%Y%m%d"))
    history = [b for b in stock_data.get("history") or [] if b["date_ms"] <= last][-61:]
    if not history or history[-1]["date_ms"] != last:
        raise ValueError("缺少最近完整交易日的行情，暂不评分")
    result = score_pick_stock(code, name, history)
    result["as_of"] = datetime.fromtimestamp(last/1000, SH_TZ).strftime("%Y-%m-%d")
    snap = stock_data.get("snapshot") or {}
    live_price = _extract_quote_price(snap)
    if live_price is not None:
        result["live_price"] = live_price

    # 附加四层入场门控（异常时优雅降级，不影响主评分流程）
    try:
        mkt_ov = handle_market_overview({}, False)
    except Exception:
        mkt_ov = None
    is_pub = public_gateway.is_public_demo_mode()
    sim_sum = None
    if not is_pub:
        try:
            sim_acc = load_sim_account(SIM_ACCOUNT_PATH)
            sim_codes = list((sim_acc.get("positions") or {}).keys())
            sim_quotes = _fetch_sim_quotes(sim_codes, False) if sim_codes else {}
            sim_sum = build_sim_portfolio_view(sim_acc, sim_quotes, _sim_today_str()).get("summary")
        except Exception:
            sim_sum = None
    result["entry_gates"] = entry_gates.evaluate_entry_gates(
        mkt_ov,
        result,
        sim_summary=sim_sum,
        is_public_demo=is_pub,
    )
    try:
        cached_kf = kronos_forecast.find_cached_forecast(code)
        if cached_kf is not None:
            result["cached_kronos"] = cached_kf
    except Exception:
        pass
    return result


def handle_picks_horizons(_params: dict[str, list[str]], refresh: bool) -> Any:
    """AI 选股分周期后验胜率榜（1 / 3 / 5 / 10 个交易日扣费统计）。"""
    cache_key = "picks_horizons"
    if not refresh:
        with _CACHE_LOCK:
            hit = _CACHE.get(cache_key)
            if hit and hit[0] > time.monotonic():
                return hit[1]
    ov = review_api.overview(SIM_ACCOUNT_PATH)
    summary = pick_tracking.summarize_horizons(ov.get("tracking") or [])
    payload = {
        **summary,
        "as_of": ov.get("as_of") or "",
        "warning": ov.get("warning") or "",
    }
    with _CACHE_LOCK:
        _CACHE[cache_key] = (time.monotonic() + 60.0, payload)
    return payload


def handle_pick_ai_analysis(params: dict[str, list[str]], refresh: bool) -> Any:
    score_info = handle_pick_score(params, refresh)
    return ai_book_advisor.analyze_single_stock(score_info, use_cache=not refresh)


def handle_holdings(_params, _refresh):
    path = BASE_DIR.parent / ".agents/skills/a-share-portfolio-advisor/resources/holdings.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return {"positions": data["positions"], "snapshot": data.get("broker_snapshot"),
                "date": data["updated_at"]}
    except (ValueError, KeyError, OSError):
        raise ValueError("本机持仓档案不可用") from None


def handle_quotes_source(_params: dict[str, list[str]], _refresh: bool) -> Any:
    return fast_quotes.get_quote_source_config()


def monitor_quotes(codes):
    data = handle_watchlist({"thscodes":[",".join(codes)]}, False)
    return [dict(q, last_price=_extract_quote_price(q)) for q in data["item"]]


monitor = alert_monitor.Monitor(
    current_session, monitor_quotes,
    lambda: load_sim_account(SIM_ACCOUNT_PATH)["positions"] if SIM_ACCOUNT_PATH.exists() else {},
    alerts.dispatch_alert_events,
)


def handle_alerts_config(_params: dict[str, list[str]], _refresh: bool) -> Any:
    result = alerts.public_alert_config(alerts.load_alert_config())
    status = alerts.delivery_status()
    result["delivery"] = {k:status[k] for k in ("worker_running","pending_count","stats")}
    result["monitor"] = monitor.status()
    return result


def handle_auth_status(_params: dict[str, list[str]], _refresh: bool) -> dict[str, Any]:
    """只读检查本机 CLI 登录状态：短超时、不传 token、不自动登录、不记录凭据。"""
    cmd = ["hithink-finance", "auth", "status", "--format", "json"]
    try:
        proc = subprocess.run(
            cmd,
            shell=False,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=AUTH_STATUS_TIMEOUT,
            check=False,
        )
    except FileNotFoundError as exc:
        raise RuntimeError("未找到 hithink-finance 命令，请确认 CLI 已全局安装") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("检查登录状态超时，请稍后重试") from exc

    stdout = (proc.stdout or "").strip()
    stderr = (proc.stderr or "").strip()
    payload = _parse_json_object(stdout) or _parse_json_object(stderr)
    if payload is None:
        raise RuntimeError("无法解析 CLI 登录状态")

    if proc.returncode not in (0, 3) or not payload.get("ok"):
        err = payload.get("error") if isinstance(payload.get("error"), dict) else {}
        code = str(err.get("code") or "").strip().upper()
        if code in _AUTH_LOGIN_GUIDANCE:
            raise RuntimeError(_AUTH_LOGIN_GUIDANCE[code])
        raise RuntimeError("无法读取 CLI 登录状态")

    data = payload.get("data")
    if not isinstance(data, dict):
        raise RuntimeError("无法解析 CLI 登录状态")

    raw_method = data.get("active_method")
    method = raw_method.strip().lower() if isinstance(raw_method, str) else ""
    active_method = method if _AUTH_METHOD_RE.match(method) else None
    return {
        "connected": bool(data.get("connected")),
        "pending": bool(data.get("pending")),
        "active_method": active_method,
    }


def handle_strong_picks(params, refresh=False):
    if __package__:
        from . import strategy_lab, strong_gate
    else:
        import strategy_lab, strong_gate
    empty = dict(as_of="", strategies=[], items=[], watch=[])
    try:
        lab = json.loads(strategy_lab.OUTPUT.read_text())
        rows = lab["strategies"]
        if (lab["version"] != strategy_lab.version() or len(rows) != 2
                or {r["strategy"] for r in rows} != set(strategy_lab.STRATEGIES)):
            raise ValueError("策略版本或结果不完整")
        for row in rows:
            row["passed"], row["reason"] = strategy_lab.verdict(row["oos"], row["stress"])
        cutoff = datetime.strptime(lab["as_of"], "%Y-%m-%d").date()
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return dict(empty, message="缺少当前版本的验证结果，请重跑策略实验")
    now = datetime.now(SH_TZ)
    base = dict(empty, as_of=lab["as_of"], strategies=rows)
    if not any(row["passed"] for row in rows):
        return dict(base, message="突破和回踩均未通过样本外与成本压力检查，展开量化实验室查看成绩。")
    if not 0 < (now.date() - cutoff).days <= 31:
        return dict(base, message="验证日期过期或尚未生效，暂停强推荐")
    report = handle_daily_picks({}, False)
    quotes = {}
    try:
        calendar = run_cli(["market", "calendar"], ttl=300)["item"]
        today = now.strftime("%Y%m%d")
        prior = max(r["date"] for r in calendar if r["date"] < today)
        expected = datetime.strptime(prior, "%Y%m%d").strftime("%Y-%m-%d 收盘")
        active = current_session(now) == "open" and report.get("as_of") == expected
        if active and report.get("status") == "ready":
            codes = [item["code"] for item in report["items"]]
            for q in handle_watchlist({"thscodes": [",".join(codes)]}, False)["item"]:
                ts = normalize_quote_ts(q.get("quote_ts"))
                if ts and 0 <= time.time() * 1000 - ts <= 90000:
                    quotes[q["thscode"]] = dict(open=q.get("open_price"), high=q.get("high_price"),
                                                low=q.get("low_price"), last=_extract_quote_price(q))
    except (KeyError, TypeError, ValueError, RuntimeError, OSError, subprocess.TimeoutExpired):
        return dict(base, message="无法核实交易日历或最新行情，暂停强推荐")
    return {**base, **strong_gate.decide(report, rows, quotes, active)}


def handle_vibe(params, refresh):
    part = params.get("part", [""])[0]
    if part == "books":
        if __package__:
            from .vibe_books import load_books
        else:
            from vibe_books import load_books
        return load_books(BASE_DIR / ".daily-picks" / "book-lab")
    if part == "shadow":
        if __package__:
            from .vibe_shadow import replay
        else:
            from vibe_shadow import replay
        raw_bps = params.get("bps", [""])[0]
        if not re.fullmatch(r"[0-9]{1,3}", raw_bps) or int(raw_bps)>100:
            raise ValueError("附加费用必须为 0 至 100 个基点")
        if not SIM_ACCOUNT_PATH.exists():
            return replay([], int(raw_bps))
        try:
            trades = json.loads(SIM_ACCOUNT_PATH.read_text(encoding="utf-8"))["trades"]
        except (KeyError, TypeError, ValueError, OSError):
            raise ValueError("模拟仓账本读取失败") from None
        return replay(trades, int(raw_bps))
    if "seq" in params:
        seq = params["seq"][0]
        if not re.fullmatch(r"[0-9]{1,24}",seq):
            raise ValueError("公告序号无效")
        data = run_cli(["news","notice-detail","--seq",seq],3600,refresh)
        rows = (data.get("summary") or {}).get("items") or []
        return {"lines":[str(row.get("content"))[:1500] for row in rows[:8] if row.get("content")]}
    raw = params.get("thscode", [""])[0]
    if not raw:
        return vibe_bridge.catalog()
    code = _infer_ashare_code(raw)
    if not code:
        raise ValueError("请填写六位代码")
    return vibe_bridge.research(code, is_etf_code(code), run_cli, handle_stock, refresh)


def handle_market_overview(_params, refresh):
    return market_overview.load(run_cli, current_session, handle_limit_up, refresh)


def _collect_owned_codes() -> set[str]:
    codes: set[str] = set()
    try:
        acc = load_sim_account(SIM_ACCOUNT_PATH)
        for pos in (acc.get("positions") or {}).values() if isinstance(acc.get("positions"), dict) else (acc.get("positions") or []):
            if isinstance(pos, dict) and pos.get("thscode"):
                codes.add(str(pos["thscode"]).strip().upper())
    except Exception:
        pass
    try:
        lh = handle_holdings({}, False)
        for pos in (lh or {}).get("holdings") or []:
            if isinstance(pos, dict) and pos.get("thscode"):
                codes.add(str(pos["thscode"]).strip().upper())
    except Exception:
        pass
    return codes


def _extract_as_of(data: Any) -> str | None:
    """从业务载荷提取真实数据日期（YYYY-MM-DD），缺失时返回 None，绝不回退为 fetched_at。"""
    if not isinstance(data, dict):
        return None
    for key in ("as_of_date", "as_of", "trade_date", "date"):
        val = data.get(key)
        if not isinstance(val, str):
            continue
        text = val.strip()
        if not text:
            continue
        match = re.search(r"(\d{4}-\d{2}-\d{2})", text)
        if match:
            return match.group(1)
        if re.fullmatch(r"\d{8}", text):
            return f"{text[:4]}-{text[4:6]}-{text[6:8]}"
    for key in ("snapshot_timestamp", "index_ts", "timestamp"):
        val = data.get(key)
        if isinstance(val, bool) or not isinstance(val, (int, float)) or val <= 0:
            continue
        ts_sec = float(val) / 1000.0 if val > 1e11 else float(val)
        try:
            return datetime.fromtimestamp(ts_sec, SH_TZ).strftime("%Y-%m-%d")
        except (OverflowError, OSError, ValueError):
            continue
    return None


def handle_market_radar(params, refresh):
    raw_public = (params.get("public", ["0"])[0] or "0").strip().lower() if isinstance(params, dict) else "0"
    is_public = raw_public in ("1", "true", "yes") or public_gateway.is_public_demo_mode()
    owned = None if is_public else _collect_owned_codes()
    return daily_brief.fetch_market_radar(run_cli, owned_codes=owned, refresh=refresh, public=is_public)


def _build_current_brief(refresh: bool = False) -> dict[str, Any]:
    overview = handle_market_overview({}, refresh)
    radar = daily_brief.fetch_market_radar(run_cli, owned_codes=_collect_owned_codes(), refresh=refresh)
    sim_view = None
    try:
        sim_view = handle_sim_account({}, False)
    except Exception:
        sim_view = None
    local_list = None
    try:
        lh = handle_holdings({}, False)
        local_list = (lh or {}).get("holdings") if isinstance(lh, dict) else None
    except Exception:
        local_list = None
    return daily_brief.build_daily_brief(overview, radar, sim_portfolio=sim_view, local_holdings=local_list)


def handle_daily_brief(_params, refresh):
    return _build_current_brief(refresh)


def handle_intel_news(_params, refresh):
    return market_intel.fetch_news_hub(run_cli, refresh=refresh)


def handle_intel_signals(_params, refresh):
    return market_intel.fetch_tactical_signals(run_cli, owned_codes=_collect_owned_codes(), refresh=refresh)


def handle_intel_sectors(params, refresh):
    tag = (params.get("tag", ["industry"])[0] or "industry").strip()
    return market_intel.fetch_sector_board(run_cli, tag=tag, refresh=refresh)


def handle_intel_sector_stocks(params, refresh):
    code = validate_thscode(params.get("thscode", [""])[0])
    return market_intel.fetch_sector_constituents(run_cli, code, refresh=refresh)


def handle_intel_stock(params, refresh):
    code = validate_thscode(params.get("thscode", [""])[0])
    return market_intel.fetch_stock_intel(run_cli, code, refresh=refresh)


def handle_analytics_summary(params, _refresh):
    raw_days = (params.get("days", ["7"])[0] or "7").strip()
    try:
        days = int(raw_days)
    except ValueError:
        days = 7
    return analytics.summarize_usage(days=days)


def handle_sim_performance(_params, refresh):
    sim_view = handle_sim_account({}, refresh)
    return perf_metrics.build_sim_performance(sim_view, cli=run_cli)


def _push_auction_brief() -> dict[str, Any]:
    sig = market_intel.fetch_tactical_signals(run_cli, owned_codes=_collect_owned_codes(), refresh=True)
    cfg = alerts.load_alert_config()
    hook = str(cfg.get("feishu_webhook") or "").strip()
    if not hook:
        return {"feishu_ok": None, "error": "未配置飞书 Webhook"}
    lines = [f"[A股早盘竞价异动] {sig.get('trade_date', _sim_today_str())}"]
    auc = sig.get("auction") or []
    if auc:
        for r in auc[:10]:
            tag = "[持仓]" if r.get("is_mine") else ""
            pct = f"{r['bid_change_pct']:+.2f}%" if r.get("bid_change_pct") is not None else "--"
            amt = f"{r['bid_amount_wan']:.0f}万" if r.get("bid_amount_wan") is not None else "--"
            lines.append(f"- {tag}{r.get('name')}({r.get('thscode')}) {r.get('warn_name')} {pct} / {amt}")
    else:
        lines.append("今日暂无竞价异动命中。")
    ok, err = alerts.send_feishu_text(hook, "\n".join(lines))
    return {"feishu_ok": ok, "error": err, "count": len(auc)}


def _push_close_brief() -> dict[str, Any]:
    brief = _build_current_brief(refresh=True)
    cfg = alerts.load_alert_config()
    hook = str(cfg.get("feishu_webhook") or "").strip()
    if not hook:
        return {"feishu_ok": None, "error": "未配置飞书 Webhook", "title": brief["title"]}
    ok, err = alerts.send_feishu_text(hook, brief["feishu_text"])
    return {"feishu_ok": ok, "error": err, "title": brief["title"]}


def _collect_holding_codes_with_sources() -> dict[str, str]:
    """汇总本地持仓与 AI 模拟仓的全部有效持仓代码（shares > 0），标注来源。"""
    source_sets: dict[str, set[str]] = {}
    try:
        real_data = handle_holdings({}, False)
        for p in (real_data or {}).get("positions") or []:
            code = str(p.get("thscode") or "").strip().upper()
            try:
                shares = float(p.get("shares") or 0)
            except (TypeError, ValueError):
                shares = 0.0
            if code and shares > 0:
                source_sets.setdefault(code, set()).add("本地")
    except Exception:
        pass
    try:
        sim_acc = load_sim_account(SIM_ACCOUNT_PATH)
        for p in (sim_acc or {}).get("positions") or []:
            code = str(p.get("thscode") or "").strip().upper()
            try:
                shares = float(p.get("shares") or 0)
            except (TypeError, ValueError):
                shares = 0.0
            if code and shares > 0:
                source_sets.setdefault(code, set()).add("模拟")
    except Exception:
        pass

    out: dict[str, str] = {}
    for code, tags in source_sets.items():
        if "本地" in tags and "模拟" in tags:
            out[code] = "本地+模拟"
        elif "本地" in tags:
            out[code] = "本地持仓"
        else:
            out[code] = "AI模拟仓"
    return out


def _run_scheduled_kronos_holdings() -> dict[str, Any]:
    """定时任务：先核对已到期 Kronos 预测误差，再对持仓与大盘运行新一轮预演并落盘快照（可选推送飞书）。"""
    eval_reconcile: dict[str, Any] | None = None
    eval_error: str | None = None
    try:
        eval_report = _reconcile_kronos_eval(force=True)
        eval_reconcile = eval_report.get("summary") if isinstance(eval_report, dict) else None
    except Exception as exc:
        eval_error = str(exc)[:180]

    sources = _collect_holding_codes_with_sources()
    codes = list(sources.keys())
    if not codes:
        return {
            "count": 0,
            "skipped": "无持仓",
            "eval_summary": eval_reconcile,
            "eval_error": eval_error,
        }

    bars_by_code: dict[str, list[dict[str, Any]]] = {}
    fetch_errors: dict[str, str] = {}

    def _fetch_one(code: str) -> tuple[str, list[dict[str, Any]] | None, str | None]:
        try:
            res = handle_stock({"thscode": [code], "days": ["250"]}, refresh=False)
            return code, ((res or {}).get("history") or []), None
        except Exception as exc:
            return code, None, str(exc)[:180]

    with ThreadPoolExecutor(max_workers=4) as pool:
        for code, hist, err in pool.map(_fetch_one, codes):
            if err or not hist:
                fetch_errors[code] = err or "无历史日线"
            else:
                bars_by_code[code] = hist

    batch_res = kronos_forecast.forecast_batch(
        bars_by_code=bars_by_code,
        pred_len=5,
        model_key="Kronos-small",
        samples=5,
        refresh=True,
    )
    if fetch_errors:
        merged_err = dict(fetch_errors)
        merged_err.update(batch_res.get("errors") or {})
        batch_res["errors"] = merged_err

    snap = kronos_forecast.save_latest_snapshot(
        batch_res,
        sources=sources,
        ran_at=now_sh_iso(),
        merge=True,
    )

    market_res: dict[str, Any] | None = None
    market_error: str | None = None
    try:
        market_res = handle_kronos_market(
            {"days": ["5"], "model": ["Kronos-small"], "samples": ["5"]},
            refresh=True,
        )
    except Exception as exc:
        market_error = str(exc)[:180]

    feishu_ok = None
    feishu_err = None
    try:
        cfg = alerts.load_alert_config()
        hook = str(cfg.get("feishu_webhook") or "").strip()
        if hook:
            # 飞书只推本次持仓集合的摘要，避免混入旧的非持仓标的
            hold_snap = dict(snap)
            hold_snap["items"] = {c: snap["items"][c] for c in codes if c in snap["items"]}
            feishu_ok, feishu_err = alerts.send_feishu_text(
                hook, kronos_forecast.format_feishu_summary(hold_snap, market_snapshot=market_res)
            )
    except Exception as exc:
        feishu_ok = False
        feishu_err = str(exc)[:160]

    return {
        "count": int(batch_res.get("count") or 0),
        "engine": batch_res.get("engine"),
        "device": batch_res.get("device"),
        "elapsed_ms": batch_res.get("elapsed_ms"),
        "ran_at": snap.get("ran_at"),
        "market_stance": ((market_res or {}).get("market_summary") or {}).get("stance"),
        "market_count": len([x for x in ((market_res or {}).get("indexes") or []) if x.get("forecast")]),
        "market_error": market_error,
        "eval_summary": eval_reconcile,
        "eval_error": eval_error,
        "feishu_ok": feishu_ok,
        "feishu_error": feishu_err,
        "errors": batch_res.get("errors") or {},
    }


_BRIEF_SCHEDULER = brief_scheduler.BriefScheduler(
    session_fn=current_session,
    on_auction=_push_auction_brief,
    on_close_brief=_push_close_brief,
    on_kronos_holdings=_run_scheduled_kronos_holdings,
)


def handle_scheduler_config(_params, _refresh):
    return {"config": brief_scheduler.load_config(), "status": _BRIEF_SCHEDULER.status()}


def handle_warehouse_status(_params, _refresh):
    return local_warehouse.get_warehouse_status()


def handle_llm_config(_params, _refresh):
    return llm_assistant.get_public_config()


def _collect_site_stats_for_chat(
    payload: dict[str, Any],
    *,
    on_step: Any = None,
    trace_out: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    local_trace = trace_out if trace_out is not None else []
    public_demo = public_gateway.is_public_demo_mode()

    def emit(step_id: str, label: str, status: str, detail: str = "", elapsed_ms: int = 0) -> None:
        llm_assistant._upsert_step(local_trace, on_step, step_id, label, status, detail, elapsed_ms)

    # 1. 本地持仓与实时行情（沙盒模式仅使用访客传入快照，严禁读取本机真实持仓）
    t1 = time.monotonic()
    emit(
        "stats_holdings",
        "采集访客传入持仓与公开行情" if public_demo else "采集本地持仓与实时行情",
        "running",
        "正在拉取公开行情…" if public_demo else "正在拉取持仓快照…",
    )
    client_positions = payload.get("client_positions")
    if isinstance(client_positions, list) and client_positions:
        positions = client_positions
    elif public_demo:
        positions = []
    else:
        try:
            positions = (handle_holdings({}, False) or {}).get("positions") or []
        except Exception:
            positions = []

    watchlist = payload.get("client_watchlist") if isinstance(payload.get("client_watchlist"), list) else []
    risk_plans = payload.get("risk_plans") if isinstance(payload.get("risk_plans"), dict) else {}

    pos_codes = [str(p.get("thscode") or "").strip().upper() for p in positions if isinstance(p, dict) and p.get("thscode")]
    cur_code = str(payload.get("current_code") or "").strip().upper()
    quote_codes = list(dict.fromkeys([c for c in pos_codes + ([cur_code] if cur_code else []) if c]))
    quote_map: dict[str, dict[str, Any]] = {}
    if quote_codes:
        try:
            quote_map = _fetch_fast_quotes(quote_codes, ttl=5.0, refresh=False) or {}
        except Exception:
            quote_map = {}
    emit(
        "stats_holdings",
        "采集访客传入持仓与公开行情" if public_demo else "采集本地持仓与实时行情",
        "done",
        f"持仓 {len(positions)} 只 · 行情 {len(quote_map)} 条 · 自选 {len(watchlist)} 只",
        int((time.monotonic() - t1) * 1000),
    )

    # 2. AI 模拟仓与 QuantStats 绩效（沙盒模式严禁读取本机模拟仓）
    sim_view = None
    sim_perf = None
    if not public_demo:
        t2 = time.monotonic()
        emit("stats_sim", "采集 AI 模拟仓与 QuantStats 绩效", "running", "计算净值与风险指标…")
        try:
            sim_view = handle_sim_account({}, False)
            sim_perf = perf_metrics.build_sim_performance(sim_view, cli=run_cli)
        except Exception:
            pass
        sim_pos_n = len((sim_view or {}).get("positions") or [])
        emit(
            "stats_sim",
            "采集 AI 模拟仓与 QuantStats 绩效",
            "done",
            f"模拟持仓 {sim_pos_n} 只 · 绩效样本 {(sim_perf or {}).get('points_count', 0)} 点",
            int((time.monotonic() - t2) * 1000),
        )

    # 3. 大盘、热股明暗资金流、板块（沙盒模式严禁读取本机 Kronos 快照与本地数仓）
    t3 = time.monotonic()
    emit(
        "stats_market",
        "采集公开大盘、热股资金流与行业概念板块" if public_demo else "采集大盘、热股资金流与 Kronos/数仓",
        "running",
        "汇总市场情绪与板块…" if public_demo else "汇总市场情绪与预测…",
    )
    mkt_ov = None
    try:
        mkt_ov = handle_market_overview({}, False)
    except Exception:
        pass

    hot_data = None
    try:
        hot_data = handle_hot({"limit": ["50"]}, False)
    except Exception:
        pass

    sectors_data: dict[str, Any] = {}
    for sec_tag in ("industry", "cn_concept"):
        try:
            sec_resp = handle_intel_sectors({"tag": [sec_tag]}, False)
            if isinstance(sec_resp, dict):
                sectors_data[sec_tag] = sec_resp.get("gainers") or []
        except Exception:
            pass

    km = None
    kh = None
    wh = None
    if not public_demo:
        km = kronos_forecast.load_latest_market_snapshot()
        kh = kronos_forecast.load_latest_snapshot()
        try:
            wh = local_warehouse.get_warehouse_status()
        except Exception:
            pass
    hot_n = len((hot_data or {}).get("item") or [])
    ind_n = len(sectors_data.get("industry") or [])
    con_n = len(sectors_data.get("cn_concept") or [])
    if public_demo:
        emit(
            "stats_market",
            "采集公开大盘、热股资金流与行业概念板块",
            "done",
            f"热股 {hot_n} 只 · 行业 {ind_n}/概念 {con_n} 板块",
            int((time.monotonic() - t3) * 1000),
        )
    else:
        wh_tables_n = len((wh or {}).get("tables") or {})
        emit(
            "stats_market",
            "采集大盘、热股资金流与 Kronos/数仓",
            "done",
            f"热股 {hot_n} 只 · 行业 {ind_n}/概念 {con_n} 板块 · Kronos {'已就绪' if km else '未生成'} · 数仓 {wh_tables_n} 表",
            int((time.monotonic() - t3) * 1000),
        )

    current_stock = None
    if cur_code:
        q = quote_map.get(cur_code) or {}
        current_stock = {
            "thscode": cur_code,
            "name": q.get("name") or cur_code,
            "last_price": q.get("last_price"),
            "pct_change": q.get("price_change_ratio_pct"),
        }

    return llm_assistant.build_site_stats_context(
        positions=positions,
        quote_map=quote_map,
        risk_plans=risk_plans,
        watchlist=watchlist,
        sim_view=sim_view,
        sim_perf=sim_perf,
        market_overview=mkt_ov,
        hot_data=hot_data,
        kronos_market=km,
        kronos_holdings=kh,
        warehouse_status=wh,
        current_stock=current_stock,
        sectors_data=sectors_data or None,
    )


def _build_llm_harness_tools() -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """构建轻量本地只读 Agent Harness 工具箱（仅允许查询，禁止写操作与交易）。"""

    def tool_query_warehouse_sql(args: dict[str, Any]) -> dict[str, Any]:
        sql = str(args.get("sql") or "").strip()
        if not sql:
            return {"ok": False, "error": "sql 参数不能为空"}
        return local_warehouse.run_readonly_query(sql, limit=30)

    def tool_get_stock_detail(args: dict[str, Any]) -> dict[str, Any]:
        raw = str(args.get("thscode") or args.get("code") or "").strip()
        code = llm_assistant.normalize_a_share_code(raw)
        if not code:
            return {"ok": False, "error": f"无效股票代码: {raw}"}
        data = handle_stock({"thscode": [code]}, False) or {}
        quote = data.get("quote") or {}
        history = list(data.get("history") or [])[-5:]
        bars = [
            {
                "date": r.get("date") or r.get("date_ms"),
                "close": r.get("close_price") if r.get("close_price") is not None else r.get("close"),
                "pct": r.get("price_change_ratio_pct"),
                "vol": r.get("volume"),
            }
            for r in history
            if isinstance(r, dict)
        ]
        return {
            "thscode": code,
            "name": quote.get("name") or data.get("name") or code,
            "last_price": quote.get("last_price"),
            "pct_change": quote.get("price_change_ratio_pct"),
            "recent_5_bars": bars,
        }

    def tool_get_hot_stocks(args: dict[str, Any]) -> dict[str, Any]:
        raw_limit = args.get("limit", 10)
        try:
            limit = max(1, min(20, int(raw_limit)))
        except (TypeError, ValueError):
            limit = 10
        data = handle_hot({"limit": [str(limit)]}, False) or {}
        items = list(data.get("item") or [])[:limit]
        return {
            "flow_summary": data.get("flow_summary") or {},
            "items": [
                {
                    "rank": x.get("rank"),
                    "thscode": x.get("thscode"),
                    "name": x.get("name"),
                    "heat": x.get("heat"),
                    "pct_change": x.get("pct_change"),
                    "main_net": x.get("main_net"),
                    "dark_net": x.get("dark_net"),
                    "flow_signal": x.get("flow_signal"),
                }
                for x in items
                if isinstance(x, dict)
            ],
        }

    def tool_get_hot_sectors(args: dict[str, Any]) -> dict[str, Any]:
        raw_tag = str(args.get("tag") or "industry").strip().lower()
        tag = "cn_concept" if raw_tag in ("cn_concept", "concept", "概念") else "industry"
        data = handle_intel_sectors({"tag": [tag]}, False) or {}
        gainers = list(data.get("gainers") or [])[:12]
        losers = list(data.get("losers") or [])[:6]
        return {
            "tag": tag,
            "total": data.get("total"),
            "gainers": gainers,
            "losers": losers,
            "fetched_at": data.get("fetched_at"),
        }

    def tool_get_kronos_eval(args: dict[str, Any]) -> dict[str, Any]:
        raw_scope = str(args.get("scope") or "all").strip().lower()
        scope = raw_scope if raw_scope in ("all", "market", "holdings") else "all"
        report = kronos_eval.get_eval_report(scope=scope) or {}
        if not (report.get("summary") or {}).get("total"):
            try:
                kronos_eval.seed_from_latest_snapshots()
                report = kronos_eval.get_eval_report(scope=scope) or {}
            except Exception:
                pass
        records = list(report.get("records") or [])[:12]
        return {
            "scope": scope,
            "summary": report.get("summary") or {},
            "intraday_summary": report.get("intraday_summary") or {},
            "by_scope": report.get("by_scope") or {},
            "calibration": report.get("calibration") or {},
            "records": records,
            "updated_at": report.get("updated_at"),
        }

    def tool_get_delivery_episodes(_args: dict[str, Any]) -> dict[str, Any]:
        slips = delivery_review.list_slips()
        episodes = delivery_review.match_holding_episodes(slips)
        summary = delivery_review.summarize_episodes(episodes)
        return {
            "summary": summary,
            "episodes": [
                {
                    "episode_id": ep.get("episode_id"),
                    "thscode": ep.get("thscode"),
                    "name": ep.get("name"),
                    "buy_date": ep.get("buy_date"),
                    "sell_date": ep.get("sell_date"),
                    "holding_days": ep.get("holding_days"),
                    "shares": ep.get("shares"),
                    "avg_buy_price": ep.get("avg_buy_price"),
                    "avg_sell_price": ep.get("avg_sell_price"),
                    "fees": ep.get("fees"),
                    "realized_pnl": ep.get("realized_pnl"),
                    "return_pct": ep.get("return_pct"),
                    "status": ep.get("status"),
                }
                for ep in episodes[:15]
                if isinstance(ep, dict)
            ],
        }

    tools = {
        "query_warehouse_sql": tool_query_warehouse_sql,
        "get_stock_detail": tool_get_stock_detail,
        "get_hot_stocks": tool_get_hot_stocks,
        "get_hot_sectors": tool_get_hot_sectors,
        "get_kronos_eval": tool_get_kronos_eval,
        "get_delivery_episodes": tool_get_delivery_episodes,
    }
    if public_gateway.is_public_demo_mode():
        public_tool_names = ("get_stock_detail", "get_hot_stocks", "get_hot_sectors")
        tools = {name: tools[name] for name in public_tool_names}
    schemas = [
        {
            "type": "function",
            "function": {
                "name": "query_warehouse_sql",
                "description": "对本地行情/模拟交易 SQLite 数仓执行只读 SELECT/WITH 查询（最多返回 30 行），适合查询成交明细、历史快照与统计。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "sql": {"type": "string", "description": "单条只读 SQL SELECT/WITH 语句"},
                    },
                    "required": ["sql"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "get_stock_detail",
                "description": "查询指定 A 股或场内 ETF 的最新行情与最近 5 个交易日收盘摘要。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "thscode": {"type": "string", "description": "6 位代码或带后缀如 600519.SH / 002685.SZ"},
                    },
                    "required": ["thscode"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "get_hot_stocks",
                "description": "获取实时热股榜 Top N 的热度、涨跌幅、明盘主力与暗盘（中单代理）资金流。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "limit": {"type": "integer", "description": "返回数量 1~20，默认 10"},
                    },
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "get_hot_sectors",
                "description": "获取当日热门行业或概念板块领涨前 12 名与领跌前 6 名（含涨跌幅与成交额亿元）。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "tag": {
                            "type": "string",
                            "enum": ["industry", "cn_concept"],
                            "description": "industry=行业板块，cn_concept=概念板块",
                        },
                    },
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "get_kronos_eval",
                "description": "只读查询 Kronos 预测准度复盘统计（已结算 summary 含 calibrated_mae_return_pct、盘中偏差 intraday_summary、按维度 by_scope 统计、在线纠偏画像 calibration，以及前 12 条误差明细）。用于评估预测方向命中率、区间命中率、MAE、偏差与纠偏效果。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "scope": {
                            "type": "string",
                            "enum": ["all", "market", "holdings"],
                            "description": "all=全部，market=大盘指数，holdings=持仓标的，默认 all",
                        },
                    },
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "get_delivery_episodes",
                "description": "只读查询本机已导入的真实交割单 FIFO 持仓周期战绩汇总（summary 含胜率、平均收益率、持股天数、累计盈亏）与前 15 个持仓周期摘要。仅限本机私有模式使用。",
                "parameters": {
                    "type": "object",
                    "properties": {},
                },
            },
        },
    ]
    if public_gateway.is_public_demo_mode():
        schemas = [
            s for s in schemas if (s.get("function") or {}).get("name") in tools
        ]
    return tools, schemas


def handle_public_ping(_params: dict[str, list[str]], _refresh: bool) -> Any:
    k_status = kronos_forecast.kronos_status() or {}
    if public_gateway.is_public_demo_mode():
        return {
            "mode": "public-demo",
            "requires_code": True,
            "kronos_ready": bool(k_status.get("ready")),
        }
    return {
        "mode": "local",
        "requires_code": False,
        "kronos_ready": bool(k_status.get("ready")),
    }


def handle_public_audit(params: dict[str, list[str]], _refresh: bool) -> Any:
    """本机私有接口：查看公网授权码列表及各授权码操作审计日志。"""
    label = (params.get("label", [""])[0] or "").strip()
    code = (params.get("code", [""])[0] or "").strip()
    kind = (params.get("kind", [""])[0] or "").strip()
    limit = validate_int(params.get("limit", [None])[0], default=100, min_val=1, max_val=500)
    return {
        "codes": public_gateway.list_codes(),
        "audit": public_gateway.get_audit_log(
            label=label,
            code=code,
            kind=kind,
            limit=limit,
        ),
    }


def handle_kronos_status(_params: dict[str, list[str]], _refresh: bool) -> Any:
    return kronos_forecast.kronos_status()


MARKET_KRONOS_INDEXES: list[tuple[str, str]] = [
    ("000001.SH", "上证指数"),
    ("399001.SZ", "深证成指"),
    ("399006.SZ", "创业板指"),
    ("000300.SH", "沪深300"),
    ("000688.SH", "科创50"),
    ("000852.SH", "中证1000"),
]


def handle_kronos_latest(_params: dict[str, list[str]], _refresh: bool) -> Any:
    return kronos_forecast.load_latest_snapshot()


def handle_kronos_market_latest(_params: dict[str, list[str]], _refresh: bool) -> Any:
    return kronos_forecast.load_latest_market_snapshot()


_ALLOWED_KRONOS_EVAL_SCOPES = {"all", "market", "holdings"}
_MARKET_INDEX_NAMES = {code: name for code, name in MARKET_KRONOS_INDEXES}
_MARKET_NAME_TO_CODE = {name: code for code, name in MARKET_KRONOS_INDEXES}


def _bar_date_key(bar: dict[str, Any]) -> str:
    raw_date = bar.get("date")
    if isinstance(raw_date, str) and len(raw_date) >= 10:
        return raw_date[:10]
    ms = bar.get("date_ms")
    if ms is None:
        return ""
    try:
        return datetime.fromtimestamp(float(ms) / 1000.0, tz=SH_TZ).strftime("%Y-%m-%d")
    except (ValueError, TypeError, OSError):
        return ""


def _extract_bar_close(bar: dict[str, Any]) -> float | None:
    for key in ("close_price", "close"):
        val = bar.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool) and val > 0:
            return float(val)
    return None


def _reconcile_kronos_eval(
    force: bool = False,
    scope: str = "all",
    target_date: str = "",
) -> dict[str, Any]:
    clean_scope = (scope or "all").strip().lower()
    if clean_scope not in _ALLOWED_KRONOS_EVAL_SCOPES:
        raise ValueError(f"非法的 scope 参数: {scope!r}（可选: all, market, holdings）")
    clean_date = (target_date or "").strip()
    if clean_date and not DATE_RE.match(clean_date):
        raise ValueError(f"非法日期格式 (需 YYYY-MM-DD): {target_date!r}")

    kronos_eval.seed_from_latest_snapshots()

    def quote_fetcher(codes: list[str]) -> dict[str, dict[str, Any]]:
        clean_codes: list[str] = []
        seen: set[str] = set()
        for raw in codes or []:
            c = str(raw or "").strip().upper()
            if c and c not in seen:
                seen.add(c)
                clean_codes.append(c)
        if not clean_codes:
            return {}

        quotes: dict[str, dict[str, Any]] = {}
        try:
            fast = _fetch_fast_quotes(clean_codes, ttl=10.0, refresh=force) or {}
            if isinstance(fast, dict):
                for k, v in fast.items():
                    if isinstance(v, dict):
                        quotes[str(k).strip().upper()] = dict(v)
        except Exception:
            pass

        missing_idx = [
            c
            for c in clean_codes
            if c in _MARKET_INDEX_NAMES and _extract_quote_price(quotes.get(c) or {}) is None
        ]
        if missing_idx:
            try:
                idx_data = run_cli(
                    ["index", "snapshot", "--thscodes", ",".join(missing_idx)],
                    ttl=20,
                    refresh=force,
                )
                for row in (idx_data or {}).get("item") or []:
                    if not isinstance(row, dict):
                        continue
                    code = str(row.get("thscode") or "").strip().upper()
                    price = _extract_quote_price(row)
                    if code in missing_idx and price is not None:
                        quotes[code] = {
                            **row,
                            "thscode": code,
                            "name": row.get("name") or _MARKET_INDEX_NAMES.get(code, code),
                            "last_price": price,
                            "source": "index_snapshot",
                        }
            except Exception:
                pass

        still_missing_idx = [
            c for c in missing_idx if _extract_quote_price(quotes.get(c) or {}) is None
        ]
        if still_missing_idx:
            try:
                ov = handle_market_overview({}, False) or {}
                for row in list(ov.get("indices") or []) + list(ov.get("extra_indices") or []):
                    if not isinstance(row, dict):
                        continue
                    code = _MARKET_NAME_TO_CODE.get(str(row.get("name") or "").strip())
                    price = row.get("price")
                    if (
                        code in still_missing_idx
                        and isinstance(price, (int, float))
                        and not isinstance(price, bool)
                        and price > 0
                    ):
                        quotes[code] = {
                            "thscode": code,
                            "name": row.get("name") or code,
                            "last_price": float(price),
                            "price_change_ratio_pct": row.get("pct"),
                            "source": "market_overview",
                        }
            except Exception:
                pass

        still_missing_idx = [
            c for c in still_missing_idx if _extract_quote_price(quotes.get(c) or {}) is None
        ]
        for code in still_missing_idx:
            try:
                stk = handle_stock({"thscode": [code]}, False) or {}
                snap = stk.get("snapshot") or {}
                price = _extract_quote_price(snap) if isinstance(snap, dict) else None
                if price is not None:
                    quotes[code] = {
                        **snap,
                        "thscode": code,
                        "name": snap.get("name") or _MARKET_INDEX_NAMES.get(code, code),
                        "last_price": price,
                        "source": "handle_stock",
                    }
                    continue
                hist = list(stk.get("history") or [])
                if hist and isinstance(hist[-1], dict):
                    close = _extract_bar_close(hist[-1])
                    if close is not None:
                        quotes[code] = {
                            "thscode": code,
                            "name": _MARKET_INDEX_NAMES.get(code, code),
                            "last_price": close,
                            "source": "handle_stock_history",
                        }
            except Exception:
                continue

        return quotes

    hist_cache: dict[str, list[dict[str, Any]]] = {}

    def history_fetcher(code: str, date_str: str) -> float | None:
        norm_code = str(code or "").strip().upper()
        norm_date = str(date_str or "").strip()[:10]
        if not norm_code or not norm_date:
            return None

        bars = hist_cache.get(norm_code)
        if bars is None:
            fetched: list[dict[str, Any]] = []
            if norm_code in _MARKET_INDEX_NAMES:
                try:
                    end_ms = ((int(time.time()) // 300) + 1) * 300 * 1000
                    start_ms = end_ms - int((250 * 1.65 + 20) * 86400 * 1000)
                    data = run_cli(
                        [
                            "index",
                            "history",
                            "--thscode",
                            norm_code,
                            "--start-ms",
                            str(start_ms),
                            "--end-ms",
                            str(end_ms),
                        ],
                        300,
                        False,
                    )
                    fetched = [b for b in ((data or {}).get("item") or []) if isinstance(b, dict)]
                except Exception:
                    fetched = []
            if not fetched:
                try:
                    stk = handle_stock({"thscode": [norm_code]}, False) or {}
                    fetched = [b for b in (stk.get("history") or []) if isinstance(b, dict)]
                except Exception:
                    fetched = []
            bars = fetched
            hist_cache[norm_code] = bars

        for bar in reversed(bars):
            if _bar_date_key(bar) == norm_date:
                return _extract_bar_close(bar)
        return None

    kronos_eval.reconcile_predictions(quote_fetcher, history_fetcher, force=force)
    return kronos_eval.get_eval_report(scope=clean_scope, target_date=clean_date)


def handle_kronos_eval(params: dict[str, list[str]], refresh: bool) -> Any:
    scope = (params.get("scope", ["all"])[0] or "all").strip().lower()
    target_date = (params.get("date", [""])[0] or "").strip()
    return _reconcile_kronos_eval(force=refresh, scope=scope, target_date=target_date)


def handle_kronos_market(params: dict[str, list[str]], refresh: bool) -> Any:
    pred_len = validate_int(params.get("days", [None])[0], default=5, min_val=3, max_val=20)
    samples = validate_int(params.get("samples", [None])[0], default=5, min_val=1, max_val=10)
    model_key = kronos_forecast.validate_model_key(params.get("model", [None])[0])

    # 对齐到 5 分钟边界以复用 run_cli 缓存
    end_ms = ((int(time.time()) // 300) + 1) * 300 * 1000
    start_ms = end_ms - int((250 * 1.65 + 20) * 86400 * 1000)

    bars_by_code: dict[str, list[dict[str, Any]]] = {}
    fetch_errors: dict[str, str] = {}

    def _fetch_idx(item: tuple[str, str]) -> tuple[str, list[dict[str, Any]] | None, str | None]:
        code, _name = item
        try:
            data = run_cli(
                [
                    "index",
                    "history",
                    "--thscode",
                    code,
                    "--start-ms",
                    str(start_ms),
                    "--end-ms",
                    str(end_ms),
                ],
                300,
                False,
            )
            hist = (data or {}).get("item") or []
            return code, (hist[-250:] if len(hist) > 250 else hist), None
        except Exception as exc:
            return code, None, str(exc)[:180]

    with ThreadPoolExecutor(max_workers=6) as pool:
        for code, hist, err in pool.map(_fetch_idx, MARKET_KRONOS_INDEXES):
            if err or not hist:
                fetch_errors[code] = err or "无历史日线"
            else:
                bars_by_code[code] = hist

    batch_res = kronos_forecast.forecast_batch(
        bars_by_code=bars_by_code,
        pred_len=pred_len,
        model_key=model_key,
        samples=samples,
        refresh=refresh,
        eval_scope="market",
    )
    items_map = batch_res.get("items") or {}
    merged_err = dict(fetch_errors)
    merged_err.update(batch_res.get("errors") or {})

    indexes_out: list[dict[str, Any]] = []
    rets: list[float] = []
    bull = 0
    flat = 0
    bear = 0
    for code, name in MARKET_KRONOS_INDEXES:
        pred = items_map.get(code)
        if pred:
            sm = pred.get("summary") or {}
            rets.append(float(sm.get("expected_return_pct") or 0.0))
            direction = str(sm.get("direction") or "震荡")
            if direction == "偏多":
                bull += 1
            elif direction == "偏空":
                bear += 1
            else:
                flat += 1
        indexes_out.append(
            {
                "code": code,
                "name": name,
                "forecast": pred,
                "error": merged_err.get(code),
            }
        )

    avg_ret = round(sum(rets) / len(rets), 2) if rets else 0.0
    if bull >= 3 or (bull >= 2 and bear == 0 and avg_ret >= 0.8):
        stance = "大盘整体偏多"
        tone = "bull"
        pos_suggestion = "可维持 6~8 成仓位，优先关注主线强势标的，回调守住支撑位持有。"
    elif bear >= 3 or (bear >= 2 and bull == 0 and avg_ret <= -0.8):
        stance = "大盘短期承压"
        tone = "bear"
        pos_suggestion = "建议将总仓位收缩至 3~5 成以下，严守防守位，少追高、多等企稳信号。"
    else:
        stance = "大盘震荡分化"
        tone = "neutral"
        pos_suggestion = "建议控制总仓位在 5~6 成左右，围绕结构性主线高抛低吸，忌重仓赌方向。"

    result: dict[str, Any] = {
        "engine": batch_res.get("engine"),
        "model": batch_res.get("model"),
        "device": batch_res.get("device"),
        "pred_len": pred_len,
        "samples": samples,
        "elapsed_ms": batch_res.get("elapsed_ms"),
        "errors": merged_err,
        "market_summary": {
            "stance": stance,
            "tone": tone,
            "avg_return_pct": avg_ret,
            "bull_count": bull,
            "flat_count": flat,
            "bear_count": bear,
            "position_suggestion": pos_suggestion,
            "disclaimer": kronos_forecast.DISCLAIMER,
        },
        "indexes": indexes_out,
    }
    if any(idx.get("forecast") for idx in indexes_out) and not public_gateway.is_public_demo_mode():
        saved = kronos_forecast.save_latest_market_snapshot(result, ran_at=now_sh_iso())
        result["ran_at"] = saved.get("ran_at")
    return result


def handle_kronos_forecast(params: dict[str, list[str]], refresh: bool) -> Any:
    code = validate_thscode(params.get("thscode", ["600519.SH"])[0])
    pred_len = validate_int(params.get("days", [None])[0], default=5, min_val=3, max_val=20)
    samples = validate_int(params.get("samples", [None])[0], default=5, min_val=1, max_val=10)
    model_key = kronos_forecast.validate_model_key(params.get("model", [None])[0])
    stock_res = handle_stock({"thscode": [code], "days": ["250"]}, refresh=False)
    bars = (stock_res or {}).get("history") or []
    return kronos_forecast.forecast_stock(
        thscode=code,
        bars=bars,
        pred_len=pred_len,
        model_key=model_key,
        samples=samples,
        refresh=refresh,
    )


API_ROUTES = {
    "/api/public/ping": handle_public_ping,
    "/api/public/audit": handle_public_audit,
    "/api/market-overview": handle_market_overview,
    "/api/market-radar": handle_market_radar,
    "/api/daily-brief": handle_daily_brief,
    "/api/analytics/summary": handle_analytics_summary,
    "/api/sim/performance": handle_sim_performance,
    "/api/scheduler/config": handle_scheduler_config,
    "/api/warehouse/status": handle_warehouse_status,
    "/api/llm/config": handle_llm_config,
    "/api/delivery/slips": handle_delivery_slips,
    "/api/kronos/status": handle_kronos_status,
    "/api/kronos/latest": handle_kronos_latest,
    "/api/kronos/eval": handle_kronos_eval,
    "/api/kronos/market": handle_kronos_market,
    "/api/kronos/market/latest": handle_kronos_market_latest,
    "/api/kronos/forecast": handle_kronos_forecast,
    "/api/intel/news": handle_intel_news,
    "/api/intel/signals": handle_intel_signals,
    "/api/intel/sectors": handle_intel_sectors,
    "/api/intel/sector-stocks": handle_intel_sector_stocks,
    "/api/intel/stock": handle_intel_stock,
    "/api/review/vibe": handle_vibe,
    "/api/strong-picks": handle_strong_picks,
    "/api/quotes/source": handle_quotes_source,
    "/api/alerts/config": handle_alerts_config,
    "/api/review/auth-status": handle_auth_status,
    "/api/review/rolling": rolling.handle,
    "/api/review": lambda params, refresh: review_api.overview(SIM_ACCOUNT_PATH),
    "/api/review/backtest": lambda params, refresh: review_api.replay(
        params.get("years",["0"])[0],params.get("strategy",["all"])[0]),
    "/api/review/qlib": lambda params, refresh: review_api.qlib_lab(
        params.get("topk", ["5"])[0], params.get("n_drop", ["1"])[0], params.get("years", ["0"])[0], params.get("mode", ["reversal"])[0]),
    "/api/review/ai": lambda params, refresh: review_api.ai(SIM_ACCOUNT_PATH,refresh),
    "/api/local-holdings": handle_holdings,
    "/api/daily-picks": handle_daily_picks,
    "/api/picks/horizons": handle_picks_horizons,
    "/api/pick-score": handle_pick_score,
    "/api/pick-ai-analysis": handle_pick_ai_analysis,
    "/api/sim/account": handle_sim_account,
    "/api/sim/proposals": handle_sim_proposals,
    "/api/search": handle_search,
    "/api/stock": handle_stock,
    "/api/watchlist": handle_watchlist,
    "/api/limit-up": handle_limit_up,
    "/api/ladder": handle_ladder,
    "/api/hot": handle_hot,
    "/api/dragon-tiger": handle_dragon_tiger,
}


class DashboardHandler(BaseHTTPRequestHandler):
    server_version = "HithinkDashboard/1.0"

    def log_message(self, format: str, *args: Any) -> None:
        # 仅保留精简请求日志，绝不输出任何凭据内容
        pass

    def _get_client_ip(self) -> str:
        cf_ip = (self.headers.get("CF-Connecting-IP") or "").strip()
        if cf_ip:
            return cf_ip
        xff = (self.headers.get("X-Forwarded-For") or "").strip()
        if xff:
            return xff.split(",", 1)[0].strip() or self.client_address[0]
        return self.client_address[0] if self.client_address else "unknown"

    def _write_cors_headers(self) -> None:
        if not public_gateway.is_public_demo_mode():
            return
        origin = (self.headers.get("Origin") or "").strip()
        if origin and public_gateway.is_allowed_origin(origin):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")

    def _verify_demo_code_error_status(self, reason: str) -> int:
        lower = (reason or "").lower()
        return 429 if ("次数" in reason or "quota" in lower) else 401

    def _extract_audit_query_detail(self) -> str:
        raw_q = urlparse(self.path).query
        if not raw_q:
            return ""
        qs = parse_qs(raw_q)
        parts: list[str] = []
        for k in ("thscode", "thscodes", "codes", "q", "code", "date", "days", "tag", "scope"):
            vals = qs.get(k)
            if vals and vals[0]:
                parts.append(f"{k}={vals[0]}")
        return ", ".join(parts)[:160]

    def _set_audit_detail(self, detail: str) -> None:
        meta = getattr(self, "_public_audit_meta", None)
        if isinstance(meta, dict) and detail:
            meta["detail"] = str(detail)[:160]

    def _run_with_public_guard(self, method: str, path: str, action: Any) -> None:
        """在 PUBLIC_DEMO_SERVER=1 时统一执行路由白名单、Origin、限流、并发槽位、审计日志与授权码守卫。"""
        if not public_gateway.is_public_demo_mode():
            action()
            return

        t0 = time.monotonic()
        code = (self.headers.get("X-Demo-Code") or "").strip()
        audit_meta: dict[str, Any] = {
            "code": code,
            "label": "",
            "kind": "",
            "status": 0,
            "detail": self._extract_audit_query_detail(),
            "client_ip": self._get_client_ip(),
        }
        self._public_audit_meta = audit_meta
        should_audit = path.startswith("/api/") and path != "/api/public/ping"

        try:
            origin = (self.headers.get("Origin") or "").strip()
            if origin and not public_gateway.is_allowed_origin(origin):
                audit_meta["kind"] = "blocked"
                audit_meta["detail"] = f"origin={origin}"[:160]
                self.send_json(403, {"ok": False, "error": "不允许的 Origin"})
                return

            allowed, kind = public_gateway.is_public_route_allowed(method, path)
            audit_meta["kind"] = kind
            if not allowed:
                self.send_json(403, {"ok": False, "error": "公网沙盒模式已禁绝此私人或写接口"})
                return

            if kind in ("public", "verify"):
                action()
                return

            if kind == "read":
                ok, info, reason = public_gateway.verify_code(code, kind="read", consume=False)
                if info:
                    audit_meta["label"] = str(info.get("label") or "")
                if not ok:
                    status = self._verify_demo_code_error_status(reason)
                    audit_meta["detail"] = reason or "授权码无效"
                    self.send_json(status, {"ok": False, "error": reason or "授权码无效"})
                    return
                action()
                return

            if kind in ("kronos", "llm"):
                rl_ok, retry_after = public_gateway.check_rate_limit(audit_meta["client_ip"], kind=kind)
                if not rl_ok:
                    audit_meta["detail"] = f"rate_limit retry_after={retry_after}s"
                    self.send_json(
                        429,
                        {"ok": False, "error": f"请求过于频繁，请在 {retry_after} 秒后再试"},
                    )
                    return
                with public_gateway.acquire_compute_slot(kind) as acquired:
                    if not acquired:
                        audit_meta["detail"] = "compute_slot_full"
                        self.send_json(429, {"ok": False, "error": "当前算力并发已满，请稍后再试"})
                        return
                    ok, info, reason = public_gateway.verify_code(code, kind=kind, consume=True)
                    if info:
                        audit_meta["label"] = str(info.get("label") or "")
                    if not ok:
                        status = self._verify_demo_code_error_status(reason)
                        audit_meta["detail"] = reason or "授权码无效"
                        self.send_json(status, {"ok": False, "error": reason or "授权码无效"})
                        return
                    action()
                return

            self.send_json(403, {"ok": False, "error": "公网沙盒模式已禁绝此私人或写接口"})
        finally:
            if should_audit:
                elapsed_ms = int((time.monotonic() - t0) * 1000)
                public_gateway.record_audit_event(
                    code=str(audit_meta.get("code") or ""),
                    label=str(audit_meta.get("label") or ""),
                    method=method,
                    path=path,
                    kind=str(audit_meta.get("kind") or ""),
                    status=int(audit_meta.get("status") or 0),
                    client_ip=str(audit_meta.get("client_ip") or ""),
                    detail=str(audit_meta.get("detail") or ""),
                    elapsed_ms=elapsed_ms,
                )
            self._public_audit_meta = None

    def do_OPTIONS(self) -> None:
        if not public_gateway.is_public_demo_mode():
            self.send_json(403, {"ok": False, "error": "仅限本机看盘页"})
            return
        origin = (self.headers.get("Origin") or "").strip()
        if not public_gateway.is_allowed_origin(origin):
            self.send_json(403, {"ok": False, "error": "不允许的 Origin"})
            return
        self.send_response(204)
        if origin:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Demo-Code, X-Dashboard-View")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def send_json(self, status: int, body: dict[str, Any]) -> None:
        meta = getattr(self, "_public_audit_meta", None)
        if isinstance(meta, dict):
            meta["status"] = int(status)
            if status >= 400 and not meta.get("detail") and isinstance(body, dict) and body.get("error"):
                meta["detail"] = str(body.get("error"))[:160]
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self._write_cors_headers()
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def send_html(self) -> None:
        target = DIST_INDEX_PATH if DIST_INDEX_PATH.is_file() else INDEX_PATH
        if not target.is_file():
            self.send_json(404, {"ok": False, "error": "index.html 不存在"})
            return
        raw = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def send_asset(self, path: str) -> None:
        decoded_path = unquote(path)
        if "\x00" in decoded_path or not decoded_path.startswith("/assets/"):
            self.send_json(403, {"ok": False, "error": "非法的静态资源路径"})
            return
        rel = decoded_path[len("/assets/"):]
        assets_root = (DIST_DIR / "assets").resolve()
        try:
            resolved = (assets_root / rel).resolve()
        except (ValueError, OSError):
            self.send_json(403, {"ok": False, "error": "非法的静态资源路径"})
            return
        if not resolved.is_relative_to(assets_root):
            self.send_json(403, {"ok": False, "error": "禁止访问目录外资源"})
            return
        if not resolved.is_file():
            self.send_json(404, {"ok": False, "error": "静态资源不存在"})
            return
        raw = resolved.read_bytes()
        content_type = _ASSET_CONTENT_TYPES.get(resolved.suffix.lower(), "application/octet-stream")
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "public, max-age=31536000, immutable")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        self._run_with_public_guard("GET", path, lambda: self._handle_get_inner(parsed, path))

    def _handle_get_inner(self, parsed: Any, path: str) -> None:
        public_demo = public_gateway.is_public_demo_mode()
        if path in ("/", "/index.html"):
            self.send_html()
            return
        if path.startswith("/assets/"):
            self.send_asset(path)
            return

        handler = API_ROUTES.get(path)
        if not handler:
            self.send_json(
                404,
                {"ok": False, "data": None, "error": "未知接口", "fetched_at": now_sh_iso()},
            )
            return

        if not public_demo:
            if (path in ("/api/local-holdings", "/api/daily-brief", "/api/analytics/summary", "/api/scheduler/config", "/api/warehouse/status", "/api/kronos/latest", "/api/kronos/eval", "/api/llm/config", "/api/public/audit") or path.startswith("/api/review") or path.startswith("/api/delivery/")) and not self._private_view():
                self.send_json(403, {"ok": False, "error": "仅限本机私人看盘页"})
                return
            if (path in ("/api/daily-picks", "/api/strong-picks", "/api/pick-score", "/api/pick-ai-analysis", "/api/market-radar") or path.startswith("/api/sim/") or path.startswith("/api/alerts/") or path.startswith("/api/intel/") or path.startswith("/api/kronos/") or path == "/api/quotes/source") and self._is_cross_site_request():
                self.send_json(403, {"ok": False, "error": "仅限本机看盘页"})
                return
        params = parse_qs(parsed.query)
        refresh = (params.get("refresh", ["0"])[0] or "0").strip() == "1"
        try:
            data = handler(params, refresh)
            self.send_json(
                200,
                {
                    "ok": True,
                    "data": data,
                    "error": None,
                    "as_of": _extract_as_of(data),
                    "fetched_at": now_sh_iso(),
                },
            )
        except ValueError as exc:
            self.send_json(
                400,
                {"ok": False, "data": None, "error": str(exc), "fetched_at": now_sh_iso()},
            )
        except Exception as exc:
            self.send_json(
                502,
                {"ok": False, "data": None, "error": str(exc), "fetched_at": now_sh_iso()},
            )

    def _private_view(self):
        port = self.server.server_port
        return (self.headers.get("X-Dashboard-View") == "private"
                and self.headers.get("Host","").lower() in {f"127.0.0.1:{port}", f"localhost:{port}"}
                and not self._is_cross_site_request())

    def _is_cross_site_request(self) -> bool:
        """检查 Origin / Sec-Fetch-Site / Referer，拦截跨站请求。"""
        host_header = (self.headers.get("Host") or "").strip().lower()

        sec_fetch_site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        if sec_fetch_site and sec_fetch_site not in ("same-origin", "same-site", "none"):
            return True

        origin = (self.headers.get("Origin") or "").strip()
        if origin:
            origin_parsed = urlparse(origin)
            if (
                origin_parsed.scheme not in ("http", "https")
                or not origin_parsed.netloc
                or origin_parsed.netloc.lower() != host_header
            ):
                return True

        referer = (self.headers.get("Referer") or "").strip()
        if referer:
            referer_parsed = urlparse(referer)
            if (
                referer_parsed.scheme not in ("http", "https")
                or not referer_parsed.netloc
                or referer_parsed.netloc.lower() != host_header
            ):
                return True

        return False

    def _read_json_body(
        self,
        *,
        max_bytes: int,
        require_content_type: bool,
        oversize_status: int,
    ) -> bytes | None:
        content_type = (self.headers.get("Content-Type") or "").strip()
        if require_content_type and not content_type:
            self.send_json(
                400,
                {
                    "ok": False,
                    "data": None,
                    "error": "Content-Type 必须为 application/json",
                    "fetched_at": now_sh_iso(),
                },
            )
            return None
        if content_type:
            media_type = content_type.split(";", 1)[0].strip().lower()
            if media_type != "application/json":
                self.send_json(
                    400,
                    {
                        "ok": False,
                        "data": None,
                        "error": "Content-Type 必须为 application/json",
                        "fetched_at": now_sh_iso(),
                    },
                )
                return None

        raw_len = (self.headers.get("Content-Length") or "").strip()
        if not raw_len.isdigit():
            self.send_json(
                400,
                {
                    "ok": False,
                    "data": None,
                    "error": "缺少或非法的 Content-Length",
                    "fetched_at": now_sh_iso(),
                },
            )
            return None

        content_length = int(raw_len)
        if content_length == 0:
            self.send_json(
                400,
                {"ok": False, "data": None, "error": "请求体不能为空", "fetched_at": now_sh_iso()},
            )
            return None
        if content_length > max_bytes:
            self.send_json(
                oversize_status,
                {"ok": False, "data": None, "error": "请求体过大", "fetched_at": now_sh_iso()},
            )
            return None

        raw_body = self.rfile.read(content_length)
        if len(raw_body) != content_length:
            self.send_json(
                400,
                {"ok": False, "data": None, "error": "请求体不完整", "fetched_at": now_sh_iso()},
            )
            return None
        return raw_body

    def _handle_post_position_risk(self) -> None:
        origin = (self.headers.get("Origin") or "").strip()
        if origin:
            origin_parsed = urlparse(origin)
            host_header = (self.headers.get("Host") or "").strip().lower()
            if (
                origin_parsed.scheme not in ("http", "https")
                or not origin_parsed.netloc
                or origin_parsed.netloc.lower() != host_header
            ):
                self.send_json(
                    400,
                    {"ok": False, "data": None, "error": "不允许跨源请求", "fetched_at": now_sh_iso()},
                )
                return

        raw_body = self._read_json_body(
            max_bytes=MAX_BODY_BYTES,
            require_content_type=False,
            oversize_status=400,
        )
        if raw_body is None:
            return

        try:
            items = parse_position_risk_request(raw_body)
            try:
                sess = current_session(datetime.now(SH_TZ))
            except Exception:
                sess = None
            evaluated = evaluate_positions(
                items, int(time.time() * 1000), session_state=sess
            )
            self.send_json(
                200,
                {
                    "ok": True,
                    "data": {"items": evaluated},
                    "error": None,
                    "fetched_at": now_sh_iso(),
                },
            )
        except ValueError as exc:
            self.send_json(
                400,
                {"ok": False, "data": None, "error": str(exc), "fetched_at": now_sh_iso()},
            )
        except Exception:
            self.send_json(
                500,
                {"ok": False, "data": None, "error": "风控评估失败", "fetched_at": now_sh_iso()},
            )

    def _handle_post_risk_explanation(self) -> None:
        if self._is_cross_site_request():
            self.send_json(
                403,
                {"ok": False, "data": None, "error": "不允许跨站请求", "fetched_at": now_sh_iso()},
            )
            return

        raw_body = self._read_json_body(
            max_bytes=MAX_EXPLANATION_BODY_BYTES,
            require_content_type=True,
            oversize_status=413,
        )
        if raw_body is None:
            return

        try:
            event, period = parse_risk_explanation_request(raw_body)
            data = explain_risk_event(event, period)
            self.send_json(
                200,
                {
                    "ok": True,
                    "data": data,
                    "error": None,
                    "fetched_at": now_sh_iso(),
                },
            )
        except ValueError as exc:
            self.send_json(
                400,
                {"ok": False, "data": None, "error": str(exc), "fetched_at": now_sh_iso()},
            )
        except Exception:
            self.send_json(
                500,
                {"ok": False, "data": None, "error": "风险解读生成失败", "fetched_at": now_sh_iso()},
            )

    def _handle_post_sim_trade(self) -> None:
        if self._is_cross_site_request():
            self.send_json(
                403,
                {"ok": False, "data": None, "error": "不允许跨站请求", "fetched_at": now_sh_iso()},
            )
            return

        raw_body = self._read_json_body(
            max_bytes=MAX_SIM_BODY_BYTES,
            require_content_type=True,
            oversize_status=413,
        )
        if raw_body is None:
            return

        try:
            payload = parse_sim_json_body(raw_body)
            flags = parse_order_flags(payload)
            side = payload.get("side")
            thscode = validate_thscode(str(payload.get("thscode") or "")).upper()
            shares = parse_trade_shares(payload.get("shares"))
            price = payload.get("price")
            name = payload.get("name") or ""
            source = str(payload.get("source") or "manual").strip().lower()
            today_str = _sim_today_str()
            account_before = load_sim_account(SIM_ACCOUNT_PATH)

            q_info: dict[str, Any] = {}
            if flags["backfill"]:
                if price is None:
                    raise ValueError("历史补录必须填写成交价")
                if not str(name).strip():
                    name = lookup_symbol_name(thscode, False) or thscode
                risk_check = build_backfill_risk_check(flags["backfill_date"])
            else:
                # 无论客户端是否手填 price 与 name，实时模拟下单都强制拉取最新盘口
                quotes_cache = _fetch_sim_quotes([thscode], True)
                q_info = quotes_cache.get(thscode) or {}
                if price is None:
                    price = q_info.get("price")
                    if price is None:
                        raise ValueError(f"未能获取 {thscode} 最新现价，无法下单")
                if not str(name).strip():
                    name = q_info.get("name") or lookup_symbol_name(thscode, False) or thscode

                mkt_ov = None
                if str(side or "").strip().lower() == "buy":
                    try:
                        mkt_ov = handle_market_overview({}, False)
                    except Exception:
                        mkt_ov = None
                try:
                    sess_state = current_session(datetime.now(SH_TZ))
                except Exception:
                    sess_state = "unknown"

                risk_check = evaluate_sim_trade_risk(
                    account_before,
                    side=str(side or ""),
                    thscode=thscode,
                    shares=shares,
                    price=price,
                    quote=q_info,
                    today_str=today_str,
                    strict_quote=True,
                    now_ms=int(time.time() * 1000),
                    session_state=sess_state,
                    market_overview=mkt_ov,
                    force_override=flags["force_override"],
                )
                if not risk_check["allowed"]:
                    msg = "；".join(risk_check["reasons"])
                    if risk_check.get("soft_blocked"):
                        raise ValueError(f"事前风控拦截：{msg}（如需显式放行请传 force_override=true）")
                    raise ValueError(msg if risk_check.get("limit_blocked") else f"风控拦截：{msg}")

            audit = build_trade_audit(
                risk_check=risk_check,
                source=source,
                force_override=flags["force_override"],
                backfill_date=flags["backfill_date"],
            )
            res = execute_sim_trade(
                side=side,
                thscode=thscode,
                name=name,
                shares=shares,
                price=price,
                stop_price=payload.get("stop_price"),
                target_price=payload.get("target_price"),
                source=source,
                strategy=payload.get("strategy") or "",
                reason=payload.get("reason") or "",
                review_id=review_store.validate_ref(payload.get("review_id"),thscode),
                account_path=SIM_ACCOUNT_PATH,
                now=flags["trade_now"],
                audit=audit,
            )
            account = res["account"]
            held_codes = list((account.get("positions") or {}).keys())
            all_quotes = _fetch_sim_quotes(held_codes, False) if held_codes else {}
            if thscode in q_info:
                all_quotes.setdefault(thscode, q_info)
            portfolio = build_sim_portfolio_view(account, all_quotes, today_str)
            self.send_json(
                200,
                {
                    "ok": True,
                    "data": {"trade": res["trade"], "portfolio": portfolio, "risk_check": risk_check},
                    "error": None,
                    "fetched_at": now_sh_iso(),
                },
            )
        except ValueError as exc:
            self.send_json(
                400,
                {"ok": False, "data": None, "error": str(exc), "fetched_at": now_sh_iso()},
            )
        except Exception:
            self.send_json(
                500,
                {"ok": False, "data": None, "error": "模拟下单失败", "fetched_at": now_sh_iso()},
            )

    def _handle_post_sim_plan(self) -> None:
        if self._is_cross_site_request():
            self.send_json(
                403,
                {"ok": False, "data": None, "error": "不允许跨站请求", "fetched_at": now_sh_iso()},
            )
            return

        raw_body = self._read_json_body(
            max_bytes=MAX_SIM_BODY_BYTES,
            require_content_type=True,
            oversize_status=413,
        )
        if raw_body is None:
            return

        try:
            payload = parse_sim_json_body(raw_body)
            account = update_sim_plan(
                thscode=payload.get("thscode") or "",
                stop_price=payload.get("stop_price"),
                target_price=payload.get("target_price"),
                note=payload.get("note"),
                lock_stop=payload.get("lock_stop"),
                account_path=SIM_ACCOUNT_PATH,
            )
            codes = list((account.get("positions") or {}).keys())
            quotes = _fetch_sim_quotes(codes, False)
            portfolio = build_sim_portfolio_view(account, quotes, _sim_today_str())
            self.send_json(
                200,
                {
                    "ok": True,
                    "data": {"portfolio": portfolio},
                    "error": None,
                    "fetched_at": now_sh_iso(),
                },
            )
        except ValueError as exc:
            self.send_json(
                400,
                {"ok": False, "data": None, "error": str(exc), "fetched_at": now_sh_iso()},
            )
        except Exception:
            self.send_json(
                500,
                {"ok": False, "data": None, "error": "更新止损止盈计划失败", "fetched_at": now_sh_iso()},
            )

    def _handle_post_sim_reset(self) -> None:
        if self._is_cross_site_request():
            self.send_json(
                403,
                {"ok": False, "data": None, "error": "不允许跨站请求", "fetched_at": now_sh_iso()},
            )
            return

        raw_body = self._read_json_body(
            max_bytes=MAX_SIM_BODY_BYTES,
            require_content_type=True,
            oversize_status=413,
        )
        if raw_body is None:
            return

        try:
            payload = parse_sim_json_body(raw_body)
            initial_cash = payload.get("initial_cash", 100000)
            account = reset_sim_account(initial_cash=initial_cash, account_path=SIM_ACCOUNT_PATH)
            portfolio = build_sim_portfolio_view(account, {}, _sim_today_str())
            self.send_json(
                200,
                {
                    "ok": True,
                    "data": {"portfolio": portfolio},
                    "error": None,
                    "fetched_at": now_sh_iso(),
                },
            )
        except ValueError as exc:
            self.send_json(
                400,
                {"ok": False, "data": None, "error": str(exc), "fetched_at": now_sh_iso()},
            )
        except Exception:
            self.send_json(
                500,
                {"ok": False, "data": None, "error": "重置模拟仓失败", "fetched_at": now_sh_iso()},
            )

    def _parse_local_post_json(self, max_bytes: int) -> Any | None:
        if not public_gateway.is_public_demo_mode() and self._is_cross_site_request():
            self.send_json(403, {"ok": False, "data": None, "error": "仅限本机看盘页", "fetched_at": now_sh_iso()})
            return None
        raw = self._read_json_body(max_bytes=max_bytes, require_content_type=True, oversize_status=413)
        if raw is None:
            return None
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            self.send_json(400, {"ok": False, "data": None, "error": f"JSON 解析失败: {exc}", "fetched_at": now_sh_iso()})
            return None

    def _handle_post_quote_source(self) -> None:
        payload = self._parse_local_post_json(2048)
        if payload is None:
            return
        try:
            data = fast_quotes.set_quote_source_config((payload or {}).get("mode", "") if isinstance(payload, dict) else "")
            self.send_json(200, {"ok": True, "data": data, "error": None, "fetched_at": now_sh_iso()})
        except ValueError as exc:
            self.send_json(400, {"ok": False, "data": None, "error": str(exc), "fetched_at": now_sh_iso()})

    def _handle_post_alerts_config(self) -> None:
        payload = self._parse_local_post_json(4096)
        if payload is None:
            return
        try:
            saved = alerts.save_alert_config(payload)
            self.send_json(200, {"ok": True, "data": alerts.public_alert_config(saved), "error": None, "fetched_at": now_sh_iso()})
        except ValueError as exc:
            self.send_json(400, {"ok": False, "data": None, "error": str(exc), "fetched_at": now_sh_iso()})

    def _handle_post_alerts_notify(self) -> None:
        payload = self._parse_local_post_json(16384)
        if payload is None:
            return
        try:
            events = payload.get("events") if isinstance(payload, dict) else []
            res = alerts.dispatch_alert_events(events or [])
            self.send_json(200, {"ok": True, "data": res, "error": None, "fetched_at": now_sh_iso()})
        except ValueError as exc:
            self.send_json(400, {"ok": False, "data": None, "error": str(exc), "fetched_at": now_sh_iso()})

    def _handle_post_alerts_test(self) -> None:
        if self._is_cross_site_request():
            self.send_json(403, {"ok": False, "data": None, "error": "仅限本机看盘页", "fetched_at": now_sh_iso()})
            return
        test_event = [{
            "scope": "positions",
            "code": "TEST",
            "name": "测试标的",
            "kind": "profit",
            "message": "这是一条测试预警（确认弹窗、提示音与飞书通道畅通）",
        }]
        res = alerts.dispatch_alert_events(test_event, force=True)
        self.send_json(200, {"ok": True, "data": res, "error": None, "fetched_at": now_sh_iso()})

    def _handle_public_verify(self) -> None:
        code = (self.headers.get("X-Demo-Code") or "").strip()
        if not code:
            raw_len = (self.headers.get("Content-Length") or "").strip()
            if raw_len.isdigit():
                content_length = int(raw_len)
                if 0 < content_length <= 4096:
                    raw = self.rfile.read(content_length)
                    try:
                        payload = json.loads(raw.decode("utf-8"))
                    except (UnicodeDecodeError, ValueError):
                        payload = None
                    if isinstance(payload, dict):
                        code = str(payload.get("code") or "").strip()
        ok, info, reason = public_gateway.verify_code(code, consume=False)
        meta = getattr(self, "_public_audit_meta", None)
        if isinstance(meta, dict):
            meta["code"] = code
            if info:
                meta["label"] = str(info.get("label") or "")
            meta["detail"] = "verify_ok" if ok else (reason or "授权码无效")
        if not ok:
            status = self._verify_demo_code_error_status(reason)
            self.send_json(
                status,
                {"ok": False, "data": None, "error": reason or "授权码无效", "fetched_at": now_sh_iso()},
            )
            return
        safe_info = {k: v for k, v in (info or {}).items() if k != "code"}
        self.send_json(
            200,
            {"ok": True, "data": {"valid": True, **safe_info}, "error": None, "fetched_at": now_sh_iso()},
        )

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        self._run_with_public_guard("POST", parsed.path, lambda: self._handle_post_inner(parsed))

    def _handle_post_inner(self, parsed: Any) -> None:
        public_demo = public_gateway.is_public_demo_mode()
        if parsed.path == "/api/public/verify":
            self._handle_public_verify()
            return
        if parsed.path == "/api/review/vibe":
            if not self._private_view():
                self.send_json(403, {"ok":False,"error":"仅限本机私人看盘页"})
                return
            payload = self._parse_local_post_json(4096)
            if payload is None:
                return
            try:
                value = vibe_bridge.action(payload, handle_stock, ai_book_advisor, _infer_ashare_code, is_etf_code,
                                           market_overview.recent_context)
                self.send_json(200, {"ok": True,"data":value})
            except ValueError as exc:
                self.send_json(400, {"ok":False,"error":str(exc)[:120]})
            except vibe_bridge.ReviewUnavailable as exc:
                self.send_json(502, {"ok":False,"error":str(exc)})
            except Exception:
                self.send_json(502, {"ok":False,"error":"研究服务暂不可用，保留原始行情"})
            return
        if parsed.path == "/api/analytics/track":
            if self._is_cross_site_request():
                self.send_json(403, {"ok": False, "data": None, "error": "仅限本机看盘页", "fetched_at": now_sh_iso()})
                return
            payload = self._parse_local_post_json(8192)
            if payload is None:
                return
            try:
                events = payload.get("events") if isinstance(payload, dict) else []
                res = analytics.record_events(events or [])
                self.send_json(200, {"ok": True, "data": res, "error": None, "fetched_at": now_sh_iso()})
            except ValueError as exc:
                self.send_json(400, {"ok": False, "data": None, "error": str(exc), "fetched_at": now_sh_iso()})
            return
        if parsed.path == "/api/analytics/clear":
            if not self._private_view():
                self.send_json(403, {"ok": False, "data": None, "error": "仅限本机私人看盘页", "fetched_at": now_sh_iso()})
                return
            res = analytics.clear_usage()
            self.send_json(200, {"ok": True, "data": res, "error": None, "fetched_at": now_sh_iso()})
            return
        if parsed.path == "/api/llm/config":
            if not self._private_view():
                self.send_json(403, {"ok": False, "data": None, "error": "仅限本机私人看盘页", "fetched_at": now_sh_iso()})
                return
            payload = self._parse_local_post_json(8192)
            if payload is None:
                return
            try:
                cfg = llm_assistant.save_config(payload)
                self.send_json(200, {"ok": True, "data": cfg, "error": None, "fetched_at": now_sh_iso()})
            except ValueError as exc:
                self.send_json(400, {"ok": False, "data": None, "error": str(exc), "fetched_at": now_sh_iso()})
            return
        if parsed.path == "/api/llm/test":
            if not self._private_view():
                self.send_json(403, {"ok": False, "data": None, "error": "仅限本机私人看盘页", "fetched_at": now_sh_iso()})
                return
            payload = self._parse_local_post_json(4096)
            if payload is None:
                return
            cfg = llm_assistant.load_config()
            if isinstance(payload, dict):
                if payload.get("base_url"):
                    cfg["base_url"] = str(payload["base_url"]).strip()
                if payload.get("api_key"):
                    cfg["api_key"] = str(payload["api_key"]).strip()
            res = llm_assistant.test_connection(cfg)
            self.send_json(200, {"ok": True, "data": res, "error": None, "fetched_at": now_sh_iso()})
            return
        if parsed.path == "/api/llm/chat":
            if not public_demo and not self._private_view():
                self.send_json(403, {"ok": False, "data": None, "error": "仅限本机私人看盘页", "fetched_at": now_sh_iso()})
                return
            payload = self._parse_local_post_json(131072)
            if payload is None:
                return
            if not isinstance(payload, dict):
                self.send_json(400, {"ok": False, "data": None, "error": "请求体必须为 JSON 对象", "fetched_at": now_sh_iso()})
                return
            messages = payload.get("messages") if isinstance(payload.get("messages"), list) else []
            initial_trace: list[dict[str, Any]] = []
            try:
                stats_ctx = _collect_site_stats_for_chat(payload, trace_out=initial_trace)
            except TypeError:
                stats_ctx = _collect_site_stats_for_chat(payload)
            tools, tool_schemas = _build_llm_harness_tools()
            try:
                res = llm_assistant.chat_with_stats(
                    messages,
                    stats_ctx,
                    tools=tools,
                    tool_schemas=tool_schemas,
                    initial_trace=initial_trace,
                )
            except TypeError:
                res = llm_assistant.chat_with_stats(messages, stats_ctx)
            self.send_json(200, {"ok": True, "data": res, "error": None, "fetched_at": now_sh_iso()})
            return
        if parsed.path == "/api/llm/chat/stream":
            if not public_demo and not self._private_view():
                self.send_json(403, {"ok": False, "data": None, "error": "仅限本机私人看盘页", "fetched_at": now_sh_iso()})
                return
            payload = self._parse_local_post_json(131072)
            if payload is None:
                return
            if not isinstance(payload, dict):
                self.send_json(400, {"ok": False, "data": None, "error": "请求体必须为 JSON 对象", "fetched_at": now_sh_iso()})
                return
            messages = payload.get("messages") if isinstance(payload.get("messages"), list) else []
            last_q = next(
                (str(m.get("content") or "").strip() for m in reversed(messages) if isinstance(m, dict) and m.get("role") == "user"),
                "",
            )
            if last_q:
                self._set_audit_detail(f"q={last_q[:80]}")
            meta = getattr(self, "_public_audit_meta", None)
            if isinstance(meta, dict):
                meta["status"] = 200
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.send_header("X-Accel-Buffering", "no")
            self._write_cors_headers()
            self.end_headers()
            self.close_connection = True

            stream_open = True
            stream_lock = threading.Lock()
            heartbeat_stop = threading.Event()

            def write_raw_sse(raw: bytes) -> None:
                nonlocal stream_open
                with stream_lock:
                    if not stream_open:
                        return
                    try:
                        self.wfile.write(raw)
                        self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        stream_open = False

            def send_sse(event: str, data: dict[str, Any]) -> None:
                frame = f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, default=str)}\n\n".encode("utf-8")
                write_raw_sse(frame)

            def _heartbeat_loop() -> None:
                while not heartbeat_stop.wait(8.0):
                    if not stream_open:
                        break
                    write_raw_sse(b": keepalive\n\n")

            hb_thread = threading.Thread(target=_heartbeat_loop, name="sse-keepalive", daemon=True)
            hb_thread.start()

            initial_trace: list[dict[str, Any]] = []
            try:
                try:
                    stats_ctx = _collect_site_stats_for_chat(
                        payload,
                        on_step=lambda step: send_sse("step", step),
                        trace_out=initial_trace,
                    )
                except TypeError:
                    stats_ctx = _collect_site_stats_for_chat(payload)
                tools, tool_schemas = _build_llm_harness_tools()
                res = llm_assistant.chat_with_stats(
                    messages,
                    stats_ctx,
                    on_step=lambda step: send_sse("step", step),
                    tools=tools,
                    tool_schemas=tool_schemas,
                    initial_trace=initial_trace,
                    should_abort=lambda: not stream_open,
                )
                send_sse("done", {"ok": True, "data": res, "error": None, "fetched_at": now_sh_iso()})
            except Exception as exc:
                send_sse("error", {"ok": False, "data": None, "error": str(exc)[:240], "fetched_at": now_sh_iso()})
            finally:
                heartbeat_stop.set()
                hb_thread.join(timeout=1.0)
            return
        if parsed.path == "/api/delivery/import":
            if public_demo or not self._private_view():
                self.send_json(403, {"ok": False, "data": None, "error": "仅限本机私人看盘页", "fetched_at": now_sh_iso()})
                return
            payload = self._parse_local_post_json(MAX_DELIVERY_IMPORT_BYTES)
            if payload is None:
                return
            if not isinstance(payload, dict):
                self.send_json(400, {"ok": False, "data": None, "error": "请求体必须为 JSON 对象", "fetched_at": now_sh_iso()})
                return
            try:
                if "csv_base64" in payload and payload.get("csv_base64") is not None:
                    raw_b64 = payload.get("csv_base64")
                    if not isinstance(raw_b64, str) or not raw_b64.strip():
                        raise ValueError("csv_base64 不能为空")
                    b64_str = raw_b64.strip()
                    if b64_str.startswith("data:") and ";base64," in b64_str:
                        b64_str = b64_str.split(";base64,", 1)[1]
                    try:
                        raw_bytes = base64.b64decode(b64_str, validate=True)
                    except (ValueError, base64.binascii.Error) as exc:
                        raise ValueError(f"csv_base64 解码失败: {exc}") from exc
                    parsed_records = delivery_review.parse_delivery_csv(raw_bytes)
                elif "csv_text" in payload and payload.get("csv_text") is not None:
                    csv_text = payload.get("csv_text")
                    if not isinstance(csv_text, str) or not csv_text.strip():
                        raise ValueError("csv_text 不能为空")
                    parsed_records = delivery_review.parse_delivery_csv(csv_text)
                elif "records" in payload and payload.get("records") is not None:
                    records = payload.get("records")
                    if not isinstance(records, list):
                        raise ValueError("records 必须为数组")
                    parsed_records = records
                else:
                    raise ValueError("请提供 csv_text、csv_base64 或 records 字段")
                import_result = delivery_review.import_slips(parsed_records)
                self.send_json(
                    200,
                    {
                        "ok": True,
                        "data": {"import_result": import_result, **_build_delivery_overview()},
                        "error": None,
                        "fetched_at": now_sh_iso(),
                    },
                )
            except ValueError as exc:
                self.send_json(400, {"ok": False, "data": None, "error": str(exc), "fetched_at": now_sh_iso()})
            except Exception as exc:
                self.send_json(500, {"ok": False, "data": None, "error": f"导入交割单失败: {exc}", "fetched_at": now_sh_iso()})
            return
        if parsed.path == "/api/delivery/delete":
            if public_demo or not self._private_view():
                self.send_json(403, {"ok": False, "data": None, "error": "仅限本机私人看盘页", "fetched_at": now_sh_iso()})
                return
            payload = self._parse_local_post_json(4096)
            if payload is None:
                return
            if not isinstance(payload, dict):
                self.send_json(400, {"ok": False, "data": None, "error": "请求体必须为 JSON 对象", "fetched_at": now_sh_iso()})
                return
            slip_id = str(payload.get("slip_id") or "").strip()
            if not slip_id:
                self.send_json(400, {"ok": False, "data": None, "error": "slip_id 不能为空", "fetched_at": now_sh_iso()})
                return
            try:
                deleted = bool(delivery_review.delete_slip(slip_id))
                self.send_json(
                    200,
                    {
                        "ok": True,
                        "data": {"deleted": deleted, **_build_delivery_overview()},
                        "error": None,
                        "fetched_at": now_sh_iso(),
                    },
                )
            except ValueError as exc:
                self.send_json(400, {"ok": False, "data": None, "error": str(exc), "fetched_at": now_sh_iso()})
            except Exception as exc:
                self.send_json(500, {"ok": False, "data": None, "error": f"删除交割单失败: {exc}", "fetched_at": now_sh_iso()})
            return
        if parsed.path == "/api/delivery/analyze":
            if public_demo or not self._private_view():
                self.send_json(403, {"ok": False, "data": None, "error": "仅限本机私人看盘页", "fetched_at": now_sh_iso()})
                return
            payload = self._parse_local_post_json(4096)
            if payload is None:
                return
            if not isinstance(payload, dict):
                self.send_json(400, {"ok": False, "data": None, "error": "请求体必须为 JSON 对象", "fetched_at": now_sh_iso()})
                return
            episode_id = str(payload.get("episode_id") or "").strip()
            if not episode_id:
                self.send_json(400, {"ok": False, "data": None, "error": "episode_id 不能为空", "fetched_at": now_sh_iso()})
                return
            try:
                slips = delivery_review.list_slips()
                episodes = delivery_review.match_holding_episodes(slips)
                episode = next(
                    (ep for ep in episodes if isinstance(ep, dict) and str(ep.get("episode_id") or "") == episode_id),
                    None,
                )
                if episode is None:
                    self.send_json(404, {"ok": False, "data": None, "error": "未找到对应的持仓周期", "fetched_at": now_sh_iso()})
                    return
                code = validate_thscode(str(episode.get("thscode") or "")).upper()

                history_bars: list[dict[str, Any]] = []
                try:
                    stock_res = handle_stock({"thscode": [code]}, False)
                    history_bars = list((stock_res or {}).get("history") or [])
                except Exception:
                    history_bars = []

                news_items: list[dict[str, Any]] = []
                try:
                    intel = market_intel.fetch_stock_intel(run_cli, code)
                    if isinstance(intel, dict):
                        news_items = list(intel.get("timeline") or [])
                except Exception:
                    news_items = []

                benchmark_bars: list[dict[str, Any]] = []
                try:
                    end_ms = ((int(time.time()) // 300) + 1) * 300 * 1000
                    start_ms = end_ms - int((250 * 1.65 + 20) * 86400 * 1000)
                    buy_date_str = str(episode.get("buy_date") or "").strip()
                    if buy_date_str:
                        try:
                            buy_dt = datetime.strptime(buy_date_str, "%Y-%m-%d").replace(tzinfo=SH_TZ)
                            buy_start_ms = int((buy_dt - timedelta(days=15)).timestamp() * 1000)
                            if buy_start_ms < start_ms:
                                start_ms = buy_start_ms
                        except ValueError:
                            pass
                    bench_res = run_cli(
                        [
                            "index",
                            "history",
                            "--thscode",
                            "000001.SH",
                            "--start-ms",
                            str(start_ms),
                            "--end-ms",
                            str(end_ms),
                        ],
                        300,
                        False,
                    )
                    benchmark_bars = [b for b in ((bench_res or {}).get("item") or []) if isinstance(b, dict)]
                except Exception:
                    benchmark_bars = []

                context = delivery_review.build_episode_context(
                    episode,
                    history_bars,
                    news_items=news_items,
                    benchmark_bars=benchmark_bars,
                )
                analysis = delivery_review.analyze_episode_with_ai(context)
                self.send_json(
                    200,
                    {
                        "ok": True,
                        "data": {
                            "episode": episode,
                            "context": context,
                            "analysis": analysis,
                        },
                        "error": None,
                        "fetched_at": now_sh_iso(),
                    },
                )
            except ValueError as exc:
                self.send_json(400, {"ok": False, "data": None, "error": str(exc), "fetched_at": now_sh_iso()})
            except Exception as exc:
                self.send_json(502, {"ok": False, "data": None, "error": f"交割单 AI 复盘失败: {exc}", "fetched_at": now_sh_iso()})
            return
        if parsed.path == "/api/llm/parse-screenshot":
            if not self._private_view():
                self.send_json(403, {"ok": False, "data": None, "error": "仅限本机私人看盘页", "fetched_at": now_sh_iso()})
                return
            payload = self._parse_local_post_json(10 * 1024 * 1024)
            if payload is None:
                return
            if not isinstance(payload, dict):
                self.send_json(400, {"ok": False, "data": None, "error": "请求体必须为 JSON 对象", "fetched_at": now_sh_iso()})
                return
            img = str(payload.get("image") or "")
            target = str(payload.get("target") or "auto")
            try:
                res = llm_assistant.parse_screenshot_config(img, target=target)
                self.send_json(200, {"ok": True, "data": res, "error": None, "fetched_at": now_sh_iso()})
            except ValueError as exc:
                self.send_json(400, {"ok": False, "data": None, "error": str(exc), "fetched_at": now_sh_iso()})
            except Exception as exc:
                self.send_json(502, {"ok": False, "data": None, "error": f"截图识别失败: {exc}", "fetched_at": now_sh_iso()})
            return
        if parsed.path == "/api/kronos/eval/reconcile":
            if not self._private_view():
                self.send_json(403, {"ok": False, "error": "仅限本机私人看盘页"})
                return
            scope = "all"
            target_date = ""
            raw_len = (self.headers.get("Content-Length") or "").strip()
            if raw_len and raw_len != "0":
                payload = self._parse_local_post_json(4096)
                if payload is None:
                    return
                if isinstance(payload, dict):
                    scope = str(payload.get("scope") or "all").strip().lower()
                    target_date = str(payload.get("date") or payload.get("target_date") or "").strip()
            try:
                report = _reconcile_kronos_eval(force=True, scope=scope, target_date=target_date)
                self.send_json(200, {"ok": True, "data": report, "error": None, "fetched_at": now_sh_iso()})
            except ValueError as exc:
                self.send_json(400, {"ok": False, "data": None, "error": str(exc), "fetched_at": now_sh_iso()})
            except Exception as exc:
                self.send_json(502, {"ok": False, "data": None, "error": f"Kronos 预测核对失败: {exc}", "fetched_at": now_sh_iso()})
            return
        if parsed.path == "/api/kronos/batch":
            if not public_demo and not self._private_view():
                self.send_json(403, {"ok": False, "data": None, "error": "仅限本机私人看盘页", "fetched_at": now_sh_iso()})
                return
            payload = self._parse_local_post_json(16384)
            if payload is None:
                return
            if not isinstance(payload, dict):
                self.send_json(400, {"ok": False, "data": None, "error": "请求体必须为 JSON 对象", "fetched_at": now_sh_iso()})
                return
            raw_codes = payload.get("codes")
            if not isinstance(raw_codes, list) or not raw_codes:
                self.send_json(400, {"ok": False, "data": None, "error": "codes 必须为非空数组", "fetched_at": now_sh_iso()})
                return
            codes: list[str] = []
            seen: set[str] = set()
            for item in raw_codes:
                try:
                    c = validate_thscode(str(item))
                except ValueError:
                    continue
                if c not in seen:
                    seen.add(c)
                    codes.append(c)
                if len(codes) >= kronos_forecast.MAX_BATCH_CODES:
                    break
            if not codes:
                self.send_json(400, {"ok": False, "data": None, "error": "没有有效的股票代码", "fetched_at": now_sh_iso()})
                return
            try:
                raw_days = payload.get("days")
                raw_samples = payload.get("samples")
                pred_len = validate_int(None if raw_days is None else str(raw_days), default=5, min_val=3, max_val=20)
                samples = validate_int(None if raw_samples is None else str(raw_samples), default=5, min_val=1, max_val=10)
                model_key = kronos_forecast.validate_model_key(payload.get("model"))
            except ValueError as exc:
                self.send_json(400, {"ok": False, "data": None, "error": str(exc), "fetched_at": now_sh_iso()})
                return
            refresh = bool(payload.get("refresh", False))
            bars_by_code: dict[str, list[dict[str, Any]]] = {}
            fetch_errors: dict[str, str] = {}

            def _fetch_one(code: str) -> tuple[str, list[dict[str, Any]] | None, str | None]:
                try:
                    res = handle_stock({"thscode": [code], "days": ["250"]}, refresh=False)
                    return code, ((res or {}).get("history") or []), None
                except Exception as exc:
                    return code, None, str(exc)[:180]

            with ThreadPoolExecutor(max_workers=4) as pool:
                for code, hist, err in pool.map(_fetch_one, codes):
                    if err or not hist:
                        fetch_errors[code] = err or "无历史日线"
                    else:
                        bars_by_code[code] = hist

            try:
                batch_res = kronos_forecast.forecast_batch(
                    bars_by_code=bars_by_code,
                    pred_len=pred_len,
                    model_key=model_key,
                    samples=samples,
                    refresh=refresh,
                )
                if fetch_errors:
                    merged_err = dict(fetch_errors)
                    merged_err.update(batch_res.get("errors") or {})
                    batch_res["errors"] = merged_err
                if batch_res.get("items") and not public_demo:
                    kronos_forecast.save_latest_snapshot(batch_res, ran_at=now_sh_iso(), merge=True)
                self.send_json(200, {"ok": True, "data": batch_res, "error": None, "fetched_at": now_sh_iso()})
            except ValueError as exc:
                self.send_json(400, {"ok": False, "data": None, "error": str(exc), "fetched_at": now_sh_iso()})
            except Exception as exc:
                self.send_json(502, {"ok": False, "data": None, "error": f"Kronos 批量预测失败: {exc}", "fetched_at": now_sh_iso()})
            return
        if parsed.path == "/api/warehouse/sync":
            if not self._private_view():
                self.send_json(403, {"ok": False, "data": None, "error": "仅限本机私人看盘页", "fetched_at": now_sh_iso()})
                return
            try:
                res = local_warehouse.sync_warehouse()
                self.send_json(200, {"ok": True, "data": res, "error": None, "fetched_at": now_sh_iso()})
            except Exception as exc:
                self.send_json(500, {"ok": False, "data": None, "error": f"同步数仓失败: {exc}", "fetched_at": now_sh_iso()})
            return
        if parsed.path == "/api/warehouse/query":
            if not self._private_view():
                self.send_json(403, {"ok": False, "data": None, "error": "仅限本机私人看盘页", "fetched_at": now_sh_iso()})
                return
            payload = self._parse_local_post_json(8192)
            if payload is None:
                return
            sql = str((payload or {}).get("sql") or "") if isinstance(payload, dict) else ""
            raw_lim = (payload or {}).get("limit", 100) if isinstance(payload, dict) else 100
            try:
                limit = int(raw_lim)
            except (TypeError, ValueError):
                limit = 100
            try:
                res = local_warehouse.run_readonly_query(sql, limit=limit)
                self.send_json(200, {"ok": True, "data": res, "error": None, "fetched_at": now_sh_iso()})
            except ValueError as exc:
                self.send_json(400, {"ok": False, "data": None, "error": str(exc), "fetched_at": now_sh_iso()})
            except Exception as exc:
                self.send_json(500, {"ok": False, "data": None, "error": f"查询失败: {exc}", "fetched_at": now_sh_iso()})
            return
        if parsed.path == "/api/portfolio/optimize":
            if not self._private_view():
                self.send_json(403, {"ok": False, "data": None, "error": "仅限本机私人看盘页", "fetched_at": now_sh_iso()})
                return
            payload = self._parse_local_post_json(16384)
            if payload is None:
                return
            if not isinstance(payload, dict):
                self.send_json(400, {"ok": False, "data": None, "error": "请求体必须为 JSON 对象", "fetched_at": now_sh_iso()})
                return
            codes = [str(c).strip().upper() for c in (payload.get("codes") or []) if str(c).strip()]
            names = payload.get("names") if isinstance(payload.get("names"), dict) else None
            prices = payload.get("prices") if isinstance(payload.get("prices"), dict) else None
            try:
                budget = float(payload.get("total_budget", 20000.0))
                max_w = float(payload.get("max_weight", 0.25))
            except (TypeError, ValueError):
                self.send_json(400, {"ok": False, "data": None, "error": "预算或权重上限格式非法", "fetched_at": now_sh_iso()})
                return
            try:
                res = portfolio_opt.optimize_codes_with_cli(
                    codes,
                    cli=run_cli,
                    names=names,
                    prices=prices,
                    total_budget=budget,
                    max_weight=max_w,
                )
                self.send_json(200, {"ok": True, "data": res, "error": None, "fetched_at": now_sh_iso()})
            except ValueError as exc:
                self.send_json(400, {"ok": False, "data": None, "error": str(exc), "fetched_at": now_sh_iso()})
            except Exception as exc:
                self.send_json(502, {"ok": False, "data": None, "error": f"HRP 配权计算失败: {exc}", "fetched_at": now_sh_iso()})
            return
        if parsed.path == "/api/scheduler/config":
            if not self._private_view():
                self.send_json(403, {"ok": False, "data": None, "error": "仅限本机私人看盘页", "fetched_at": now_sh_iso()})
                return
            payload = self._parse_local_post_json(4096)
            if payload is None:
                return
            try:
                cfg = brief_scheduler.save_config(payload)
                self.send_json(200, {"ok": True, "data": {"config": cfg, "status": _BRIEF_SCHEDULER.status()}, "error": None, "fetched_at": now_sh_iso()})
            except ValueError as exc:
                self.send_json(400, {"ok": False, "data": None, "error": str(exc), "fetched_at": now_sh_iso()})
            return
        if parsed.path == "/api/scheduler/trigger":
            if not self._private_view():
                self.send_json(403, {"ok": False, "data": None, "error": "仅限本机私人看盘页", "fetched_at": now_sh_iso()})
                return
            payload = self._parse_local_post_json(1024)
            if payload is None:
                return
            job = str((payload or {}).get("job") or "").strip() if isinstance(payload, dict) else ""
            try:
                res = _BRIEF_SCHEDULER.trigger_job(job)
                self.send_json(200, {"ok": True, "data": {"result": res, "status": _BRIEF_SCHEDULER.status()}, "error": None, "fetched_at": now_sh_iso()})
            except ValueError as exc:
                self.send_json(400, {"ok": False, "data": None, "error": str(exc), "fetched_at": now_sh_iso()})
            return
        if parsed.path == "/api/daily-brief/push":
            if not self._private_view():
                self.send_json(403, {"ok": False, "data": None, "error": "仅限本机私人看盘页", "fetched_at": now_sh_iso()})
                return
            brief = _build_current_brief(False)
            cfg = alerts.load_alert_config()
            hook = str(cfg.get("feishu_webhook") or "").strip()
            if not hook:
                self.send_json(200, {
                    "ok": True,
                    "data": {"feishu_ok": None, "error": "未配置飞书 Webhook，请先在右上角「🔔 预警/源」中填写", "title": brief["title"]},
                    "fetched_at": now_sh_iso(),
                })
                return
            ok, err = alerts.send_feishu_text(hook, brief["feishu_text"])
            self.send_json(200, {
                "ok": True,
                "data": {"feishu_ok": ok, "error": err, "title": brief["title"]},
                "fetched_at": now_sh_iso(),
            })
            return
        if parsed.path == "/api/alerts/monitor":
            if not self._private_view():
                self.send_json(403, {"ok":False,"error":"仅限本机私人看盘页"})
                return
            payload = self._parse_local_post_json(16384)
            if payload is None:
                return
            try:
                result = monitor.configure(payload)
            except (ValueError, OSError) as exc:
                self.send_json(400, {"ok":False,"error":str(exc) if isinstance(exc,ValueError) else "监控设置写入失败"})
                return
            self.send_json(200, {"ok":True,"data":result,"fetched_at":now_sh_iso()})
            return
        if parsed.path == "/api/quotes/source":
            self._handle_post_quote_source()
            return
        if parsed.path == "/api/alerts/config":
            self._handle_post_alerts_config()
            return
        if parsed.path == "/api/alerts/notify":
            self._handle_post_alerts_notify()
            return
        if parsed.path == "/api/alerts/test":
            self._handle_post_alerts_test()
            return
        if parsed.path == "/api/review/note":
            if not self._private_view():
                self.send_json(403, {"ok": False, "error": "仅限本机私人看盘页"})
                return
            raw = self._read_json_body(max_bytes=8192,require_content_type=True,oversize_status=413)
            if raw is None:
                return
            try:
                event = review_api.note(SIM_ACCOUNT_PATH,json.loads(raw))
                self.send_json(200, {"ok": True, "data": event})
            except ValueError as exc:
                self.send_json(400, {"ok": False, "error": str(exc)})
            except Exception:
                self.send_json(500, {"ok": False, "error": "心得保存失败"})
            return
        if parsed.path == "/api/position-risk":
            self._handle_post_position_risk()
            return
        if parsed.path == "/api/risk-explanation":
            self._handle_post_risk_explanation()
            return
        if parsed.path == "/api/sim/trade":
            self._handle_post_sim_trade()
            return
        if parsed.path == "/api/sim/plan":
            self._handle_post_sim_plan()
            return
        if parsed.path == "/api/sim/reset":
            self._handle_post_sim_reset()
            return
        self.send_json(
            404,
            {"ok": False, "data": None, "error": "未知接口", "fetched_at": now_sh_iso()},
        )


def main() -> None:
    server = ThreadingHTTPServer((HOST, PORT), DashboardHandler)
    if public_gateway.is_public_demo_mode():
        print(f"公网授权码沙盒网关已启动: http://{HOST}:{PORT}", flush=True)
    else:
        alerts.start_retry_worker()
        _BRIEF_SCHEDULER.start()
        threading.Thread(target=monitor.run, name="position-monitor", daemon=True).start()
        print(f"看盘网页已启动: http://{HOST}:{PORT}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if not public_gateway.is_public_demo_mode():
            _BRIEF_SCHEDULER.stop()
        server.server_close()


if __name__ == "__main__":
    main()
