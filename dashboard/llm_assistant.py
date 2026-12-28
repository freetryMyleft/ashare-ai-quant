"""本地/内网 OpenAI 兼容 LLM 助手：全站数据统计分析对话 + 截图结构化识别配置。

零新增第三方依赖（纯 Python 标准库）：
- 默认指向内网 `http://172.18.8.12:51120/v1`（仅允许本机/私网地址，防止 SSRF）。
- 配置持久化于 `dashboard/.sim-portfolio/llm_settings.json`（已 gitignore）；
  对外返回配置一律脱敏，绝不回传明文 `api_key`。
- `build_site_stats_context(...)` 在 Python 侧确定性计算全站精确统计，避免 LLM 心算误差。
- 未配置 `api_key` 或内网模型不可达时，对话接口自动优雅降级为确定性中文统计报告。
"""

from __future__ import annotations

import ipaddress
import json
import math
import os
import re
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.parse import urlparse

if __package__:
    from .pick_feed import write_json
else:
    from pick_feed import write_json

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG_PATH = BASE_DIR / ".sim-portfolio" / "llm_settings.json"
SH_TZ = timezone(timedelta(hours=8))

DEFAULT_BASE_URL = "http://172.18.8.12:51120/v1"
DEFAULT_MODEL = "Qwen4-35B-A3B"
DEFAULT_TIMEOUT_SEC = 120.0
MAX_TIMEOUT_SEC = 300.0
MAX_RESPONSE_BYTES = 524_288
MAX_IMAGE_DATA_URL_BYTES = 8 * 1024 * 1024
MAX_CHAT_HISTORY = 16
MAX_HARNESS_ROUNDS = 3
MAX_TOOL_RESULT_CHARS = 4000
MAX_REASONING_CHARS = 6000

StepCallback = Callable[[dict[str, Any]], None]
HarnessToolFn = Callable[[dict[str, Any]], Any]

_CONFIG_LOCK = threading.Lock()
_ALLOWED_IMG_PREFIX_RE = re.compile(r"^data:image/(png|jpeg|jpg|webp);base64,[A-Za-z0-9+/=\s]+$", re.IGNORECASE)
_THINK_BLOCK_RE = re.compile(r"<think>(.*?)</think>", re.DOTALL | re.IGNORECASE)
_FENCED_JSON_RE = re.compile(r"```(?:json)?\s*\n?(.*?)\n?```", re.DOTALL | re.IGNORECASE)
_FULL_THSCODE_RE = re.compile(r"^(\d{6})\.(SH|SZ|BJ)$", re.IGNORECASE)
_SIX_DIGITS_RE = re.compile(r"(?<!\d)(\d{6})(?!\d)")
_ALLOWED_THEMES = frozenset({"auto", "lacquer", "obsidian", "cyberpunk"})

HttpTransport = Callable[[str, str, dict[str, str], dict[str, Any] | None, float], tuple[int, str]]


def _now_sh_iso() -> str:
    return datetime.now(SH_TZ).strftime("%Y-%m-%d %H:%M:%S +0800")


def _mask_key(key: str) -> str:
    s = (key or "").strip()
    if not s:
        return ""
    if len(s) <= 8:
        return "*" * len(s)
    return f"{s[:4]}...{s[-4:]}"


def validate_local_base_url(raw: str) -> str:
    """校验 LLM Base URL：仅允许本机或 RFC1918 内网私网 http/https 地址，防止 SSRF。"""
    url = str(raw or "").strip().rstrip("/")
    if not url:
        raise ValueError("Base URL 不能为空")
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("Base URL 仅支持 http:// 或 https://")
    if parsed.username or parsed.password:
        raise ValueError("Base URL 不允许内嵌用户名或密码")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ValueError("Base URL 缺少主机名")

    if host != "localhost":
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            raise ValueError(f"出于安全限制，仅允许 localhost 或内网 IP 地址（当前: {host}）")
        if not (ip.is_private or ip.is_loopback or ip.is_link_local):
            raise ValueError(f"出于安全限制，不允许访问公网地址: {host}")

    port = parsed.port
    if port is not None and not (1 <= port <= 65535):
        raise ValueError(f"端口号超出合法范围 (1~65535): {port}")
    return url


def normalize_a_share_code(raw: Any) -> str | None:
    """将 600519 / SH600519 / 600519.SH 等统一标准化为 XXXXXX.SH/.SZ/.BJ。"""
    s = str(raw or "").strip().upper()
    if not s:
        return None
    m_full = _FULL_THSCODE_RE.match(s)
    if m_full:
        return f"{m_full.group(1)}.{m_full.group(2).upper()}"
    m_prefix = re.match(r"^(SH|SZ|BJ)(\d{6})$", s)
    if m_prefix:
        return f"{m_prefix.group(2)}.{m_prefix.group(1)}"
    m_digits = _SIX_DIGITS_RE.search(s)
    if not m_digits:
        return None
    sym = m_digits.group(1)
    if sym.startswith(("5", "6", "9")):
        if sym.startswith("92"):
            return f"{sym}.BJ"
        return f"{sym}.SH"
    if sym.startswith(("4", "8")):
        return f"{sym}.BJ"
    return f"{sym}.SZ"


def _default_config() -> dict[str, Any]:
    return {
        "base_url": os.environ.get("AUTO_REVIEW_LOCAL_LLM_BASE_URL", DEFAULT_BASE_URL).strip() or DEFAULT_BASE_URL,
        "model": os.environ.get("AUTO_REVIEW_LOCAL_LLM_MODEL", DEFAULT_MODEL).strip() or DEFAULT_MODEL,
        "vision_model": os.environ.get("LOCAL_LLM_VISION_MODEL", "").strip(),
        "api_key": os.environ.get("AUTO_REVIEW_LOCAL_LLM_API_KEY", "").strip(),
        "timeout_sec": DEFAULT_TIMEOUT_SEC,
    }


def _resolve_path(path: str | Path | None) -> Path:
    return Path(path) if path is not None else DEFAULT_CONFIG_PATH


def load_config(path: str | Path | None = None) -> dict[str, Any]:
    """读取完整本地 LLM 配置（仅限后端内部使用，勿直接回传前端）。"""
    target = _resolve_path(path)
    cfg = _default_config()
    with _CONFIG_LOCK:
        if target.exists():
            try:
                raw = json.loads(target.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                raw = None
            if isinstance(raw, Mapping):
                if isinstance(raw.get("base_url"), str) and raw["base_url"].strip():
                    cfg["base_url"] = raw["base_url"].strip().rstrip("/")
                if isinstance(raw.get("model"), str) and raw["model"].strip():
                    cfg["model"] = raw["model"].strip()
                if isinstance(raw.get("vision_model"), str):
                    cfg["vision_model"] = raw["vision_model"].strip()
                if isinstance(raw.get("api_key"), str) and raw["api_key"].strip():
                    cfg["api_key"] = raw["api_key"].strip()
                raw_to = raw.get("timeout_sec")
                if isinstance(raw_to, (int, float)) and not isinstance(raw_to, bool):
                    cfg["timeout_sec"] = max(5.0, min(MAX_TIMEOUT_SEC, float(raw_to)))
    return cfg


def get_public_config(path: str | Path | None = None) -> dict[str, Any]:
    """返回脱敏后的本地 LLM 配置（绝不暴露明文 api_key）。"""
    cfg = load_config(path)
    key = str(cfg.get("api_key") or "")
    return {
        "base_url": cfg["base_url"],
        "model": cfg["model"],
        "vision_model": cfg["vision_model"],
        "timeout_sec": cfg["timeout_sec"],
        "has_api_key": bool(key),
        "api_key_masked": _mask_key(key),
    }


def save_config(patch: Mapping[str, Any], path: str | Path | None = None) -> dict[str, Any]:
    """校验并原子写入本地 LLM 配置；留空 api_key 保持原值不覆盖。"""
    if not isinstance(patch, Mapping):
        raise ValueError("LLM 配置必须为 JSON 对象")
    target = _resolve_path(path)
    curr = load_config(target)

    if "base_url" in patch and patch["base_url"] is not None:
        curr["base_url"] = validate_local_base_url(str(patch["base_url"]))
    if "model" in patch and patch["model"] is not None:
        m = str(patch["model"]).strip()
        if not m or len(m) > 120:
            raise ValueError("对话模型名称不能为空且不超过 120 字符")
        curr["model"] = m
    if "vision_model" in patch and patch["vision_model"] is not None:
        vm = str(patch["vision_model"]).strip()
        if len(vm) > 120:
            raise ValueError("识图模型名称不超过 120 字符")
        curr["vision_model"] = vm
    if "api_key" in patch and patch["api_key"] is not None:
        k = str(patch["api_key"]).strip()
        if k:
            if len(k) > 512:
                raise ValueError("API Key 长度过长")
            curr["api_key"] = k
    if patch.get("clear_api_key") is True:
        curr["api_key"] = ""
    if "timeout_sec" in patch and patch["timeout_sec"] is not None:
        try:
            to_val = float(patch["timeout_sec"])
        except (TypeError, ValueError):
            raise ValueError("超时秒数必须为数字")
        if not math.isfinite(to_val):
            raise ValueError("超时秒数必须为有限数字")
        curr["timeout_sec"] = max(5.0, min(MAX_TIMEOUT_SEC, to_val))

    with _CONFIG_LOCK:
        write_json(target, curr)
    return get_public_config(target)


def _default_http_transport(
    method: str,
    url: str,
    headers: dict[str, str],
    body: dict[str, Any] | None,
    timeout_sec: float,
) -> tuple[int, str]:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            raw = resp.read(MAX_RESPONSE_BYTES).decode("utf-8", errors="replace")
            return int(resp.status), raw
    except urllib.error.HTTPError as exc:
        err_body = ""
        try:
            err_body = exc.read(8192).decode("utf-8", errors="replace")
        except Exception:
            pass
        return int(exc.code), err_body


def _build_auth_headers(cfg: Mapping[str, Any]) -> dict[str, str]:
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    key = str(cfg.get("api_key") or "").strip()
    if key:
        headers["Authorization"] = f"Bearer {key}"
    return headers


def test_connection(
    cfg: Mapping[str, Any] | None = None,
    *,
    transport: HttpTransport | None = None,
) -> dict[str, Any]:
    """测试本地/内网 LLM `/models` 连通性与认证，返回可用模型列表。"""
    conf = dict(cfg) if cfg is not None else load_config()
    try:
        base_url = validate_local_base_url(str(conf.get("base_url") or ""))
    except ValueError as exc:
        return {"ok": False, "models": [], "latency_ms": 0, "error": str(exc)}

    url = f"{base_url}/models"
    send = transport or _default_http_transport
    t0 = time.monotonic()
    try:
        status, raw = send("GET", url, _build_auth_headers(conf), None, min(15.0, float(conf.get("timeout_sec") or 15.0)))
    except Exception as exc:
        return {"ok": False, "models": [], "latency_ms": int((time.monotonic() - t0) * 1000), "error": f"连接失败: {exc}"}
    latency_ms = int((time.monotonic() - t0) * 1000)

    if status == 401:
        return {"ok": False, "models": [], "latency_ms": latency_ms, "error": "认证失败（HTTP 401）：请检查或填写正确的 API Key"}
    if status >= 400:
        return {"ok": False, "models": [], "latency_ms": latency_ms, "error": f"服务返回 HTTP {status}: {raw[:160]}"}

    try:
        payload = json.loads(raw)
        models = [str(m.get("id")) for m in (payload.get("data") or []) if isinstance(m, Mapping) and m.get("id")]
    except (ValueError, TypeError):
        return {"ok": False, "models": [], "latency_ms": latency_ms, "error": "模型列表响应不是合法 JSON"}

    return {"ok": True, "models": models, "latency_ms": latency_ms, "error": None}


def _to_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool) or val == "":
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def build_site_stats_context(
    *,
    positions: list[dict[str, Any]] | None = None,
    quote_map: Mapping[str, Mapping[str, Any]] | None = None,
    risk_plans: Mapping[str, Any] | None = None,
    watchlist: list[str] | None = None,
    sim_view: Mapping[str, Any] | None = None,
    sim_perf: Mapping[str, Any] | None = None,
    market_overview: Mapping[str, Any] | None = None,
    hot_data: Mapping[str, Any] | None = None,
    kronos_market: Mapping[str, Any] | None = None,
    kronos_holdings: Mapping[str, Any] | None = None,
    warehouse_status: Mapping[str, Any] | None = None,
    current_stock: Mapping[str, Any] | None = None,
    sectors_data: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """在 Python 侧确定性计算全站精确统计指标，避免 LLM 心算幻觉。"""
    qmap = quote_map or {}
    plans = risk_plans or {}

    pos_rows: list[dict[str, Any]] = []
    total_cost = 0.0
    total_mv = 0.0
    total_day_pnl = 0.0
    priced_cnt = 0
    defense_set_cnt = 0
    defense_below_cnt = 0
    win_cnt = 0
    loss_cnt = 0

    for p in positions or []:
        if not isinstance(p, Mapping):
            continue
        code = normalize_a_share_code(p.get("thscode") or p.get("code"))
        shares = _to_float(p.get("shares")) or 0.0
        cost = _to_float(p.get("cost")) or 0.0
        if not code or shares <= 0 or cost <= 0:
            continue
        q = qmap.get(code) or {}
        last_px = _to_float(q.get("last_price"))
        prev_px = _to_float(q.get("prev_price"))
        pct_chg = _to_float(q.get("price_change_ratio_pct"))
        name = str(q.get("name") or p.get("name") or code)
        cost_val = shares * cost
        total_cost += cost_val

        defense = None
        plan_entry = plans.get(code)
        if isinstance(plan_entry, Mapping):
            defense = _to_float(plan_entry.get("defense"))
        elif plan_entry is not None:
            defense = _to_float(plan_entry)
        if defense is not None and defense > 0:
            defense_set_cnt += 1

        mv = None
        pnl = None
        pnl_pct = None
        day_pnl = None
        if last_px is not None and last_px > 0:
            priced_cnt += 1
            mv = shares * last_px
            total_mv += mv
            pnl = mv - cost_val
            pnl_pct = (pnl / cost_val) * 100.0 if cost_val > 0 else 0.0
            if pnl > 0:
                win_cnt += 1
            elif pnl < 0:
                loss_cnt += 1
            if prev_px is not None and prev_px > 0:
                day_pnl = shares * (last_px - prev_px)
                total_day_pnl += day_pnl
            if defense is not None and defense > 0 and last_px < defense:
                defense_below_cnt += 1

        pos_rows.append(
            {
                "thscode": code,
                "name": name,
                "shares": int(shares) if shares.is_integer() else round(shares, 2),
                "cost": round(cost, 3),
                "last_price": round(last_px, 3) if last_px is not None else None,
                "pct_change": round(pct_chg, 2) if pct_chg is not None else None,
                "market_value": round(mv, 2) if mv is not None else None,
                "pnl": round(pnl, 2) if pnl is not None else None,
                "pnl_pct": round(pnl_pct, 2) if pnl_pct is not None else None,
                "day_pnl": round(day_pnl, 2) if day_pnl is not None else None,
                "defense": round(defense, 3) if (defense and defense > 0) else None,
            }
        )

    pos_rows_sorted = sorted(pos_rows, key=lambda r: float(r.get("market_value") or 0.0), reverse=True)
    top3_mv = sum(float(r.get("market_value") or 0.0) for r in pos_rows_sorted[:3])
    top3_pct = round((top3_mv / total_mv) * 100.0, 1) if total_mv > 0 else 0.0
    for r in pos_rows_sorted:
        mv_val = float(r.get("market_value") or 0.0)
        r["weight_pct"] = round((mv_val / total_mv) * 100.0, 1) if total_mv > 0 else 0.0

    total_pnl = round(total_mv - total_cost, 2) if priced_cnt == len(pos_rows) and pos_rows else None
    total_pnl_pct = round((total_pnl / total_cost) * 100.0, 2) if (total_pnl is not None and total_cost > 0) else None

    positions_stat = {
        "count": len(pos_rows),
        "priced_count": priced_cnt,
        "total_cost": round(total_cost, 2),
        "total_market_value": round(total_mv, 2),
        "total_pnl": total_pnl,
        "total_pnl_pct": total_pnl_pct,
        "day_pnl": round(total_day_pnl, 2),
        "win_count": win_cnt,
        "loss_count": loss_cnt,
        "defense_set_count": defense_set_cnt,
        "defense_unset_count": max(0, len(pos_rows) - defense_set_cnt),
        "defense_below_count": defense_below_cnt,
        "top3_concentration_pct": top3_pct,
        "items": pos_rows_sorted[:15],
    }

    sim_sum = (sim_view or {}).get("summary") or {}
    sim_pos = (sim_view or {}).get("positions") or []
    sim_stat = {
        "initial_cash": _to_float(sim_sum.get("initial_cash")),
        "cash": _to_float(sim_sum.get("cash")),
        "market_value": _to_float(sim_sum.get("market_value")),
        "total_equity": _to_float(sim_sum.get("total_equity")),
        "position_ratio": _to_float(sim_sum.get("position_ratio")),
        "total_pnl": _to_float(sim_sum.get("total_pnl")),
        "total_return_pct": _to_float(sim_sum.get("total_return_pct")),
        "day_pnl": _to_float(sim_sum.get("day_pnl")),
        "realized_pnl": _to_float(sim_sum.get("realized_pnl")),
        "win_rate": _to_float(sim_sum.get("win_rate")),
        "closed_trades": sim_sum.get("closed_trades"),
        "positions_count": len(sim_pos),
        "positions": [
            {
                "thscode": p.get("thscode"),
                "name": p.get("name"),
                "shares": p.get("shares"),
                "avg_cost": p.get("avg_cost"),
                "last_price": p.get("last_price"),
                "unrealized_pct": p.get("unrealized_pct"),
                "stop_price": p.get("stop_price"),
                "target_price": p.get("target_price"),
                "signal_status": p.get("signal_status"),
            }
            for p in sim_pos[:12]
        ],
    }
    perf_stat = None
    if isinstance(sim_perf, Mapping):
        perf_stat = {
            "points_count": sim_perf.get("points_count"),
            "total_return_pct": _to_float(sim_perf.get("total_return_pct")),
            "benchmark_return_pct": _to_float(sim_perf.get("benchmark_return_pct")),
            "excess_return_pct": _to_float(sim_perf.get("excess_return_pct")),
            "sharpe": _to_float(sim_perf.get("sharpe")),
            "sortino": _to_float(sim_perf.get("sortino")),
            "max_drawdown_pct": _to_float(sim_perf.get("max_drawdown_pct")),
            "win_rate_pct": _to_float(sim_perf.get("win_rate_pct")),
        }

    mo = market_overview or {}
    br = mo.get("breadth") or {}
    idx_list = [
        {"name": r.get("name"), "price": _to_float(r.get("price")), "pct": _to_float(r.get("pct"))}
        for r in list(mo.get("indices") or []) + list(mo.get("extra_indices") or [])
        if isinstance(r, Mapping)
    ]
    market_stat = {
        "date": mo.get("date"),
        "session": mo.get("session"),
        "direction": mo.get("direction"),
        "heat": mo.get("heat"),
        "indices": idx_list,
        "up": br.get("up"),
        "down": br.get("down"),
        "flat": br.get("flat"),
        "median_pct": _to_float(br.get("median_pct")),
        "total_turnover_yi": _to_float(br.get("total_turnover_yi")),
        "limit_up": mo.get("limit_up"),
        "limit_down": mo.get("limit_down"),
        "limit_break": mo.get("limit_break"),
        "break_rate_pct": _to_float(mo.get("break_rate_pct")),
    }

    hot_items = list((hot_data or {}).get("item") or [])
    hot_stat = {
        "flow_summary": (hot_data or {}).get("flow_summary") or {},
        "top5": [
            {
                "rank": x.get("rank"),
                "name": x.get("name"),
                "thscode": x.get("thscode"),
                "heat": x.get("heat"),
                "pct_change": _to_float(x.get("pct_change")),
                "main_net": _to_float(x.get("main_net")),
                "dark_net": _to_float(x.get("dark_net")),
                "flow_signal": x.get("flow_signal"),
            }
            for x in hot_items[:5]
        ],
    }

    km = kronos_market or {}
    kh = kronos_holdings or {}
    kh_items = kh.get("items") if isinstance(kh.get("items"), Mapping) else {}
    kronos_stat = {
        "market": {
            "ran_at": km.get("ran_at"),
            "model": km.get("model"),
            "summary": km.get("market_summary"),
        }
        if km
        else None,
        "holdings": {
            "ran_at": kh.get("ran_at"),
            "model": kh.get("model"),
            "count": len(kh_items),
            "items": [
                {
                    "thscode": c,
                    "ret_5d_pct": _to_float(((v or {}).get("summary") or {}).get("expected_return_pct")),
                    "direction": ((v or {}).get("summary") or {}).get("direction"),
                    "action": ((v or {}).get("plan") or {}).get("action_label"),
                    "defense": _to_float(((v or {}).get("plan") or {}).get("defense_price")),
                    "stop": _to_float(((v or {}).get("plan") or {}).get("stop_loss_price")),
                    "target": _to_float(((v or {}).get("plan") or {}).get("take_profit_price")),
                }
                for c, v in list(kh_items.items())[:10]
            ],
        }
        if kh
        else None,
    }

    hot_sectors: dict[str, Any] | None = None
    if isinstance(sectors_data, Mapping):
        def _clean_sector_list(rows: Any) -> list[dict[str, Any]]:
            out: list[dict[str, Any]] = []
            for s in list(rows or [])[:8]:
                if not isinstance(s, Mapping):
                    continue
                out.append(
                    {
                        "thscode": s.get("thscode"),
                        "name": s.get("name"),
                        "pct": _to_float(s.get("pct")),
                        "turnover_yi": _to_float(s.get("turnover_yi")),
                    }
                )
            return out

        hot_sectors = {
            "industry": _clean_sector_list(sectors_data.get("industry")),
            "cn_concept": _clean_sector_list(sectors_data.get("cn_concept")),
        }

    return {
        "generated_at": _now_sh_iso(),
        "watchlist_count": len(watchlist or []),
        "watchlist_sample": [str(c) for c in (watchlist or [])[:15]],
        "positions": positions_stat,
        "sim_portfolio": sim_stat,
        "sim_performance": perf_stat,
        "market": market_stat,
        "hot_stocks": hot_stat,
        "hot_sectors": hot_sectors,
        "kronos": kronos_stat,
        "warehouse": warehouse_status or None,
        "current_stock": current_stock or None,
    }


def _fmt_num(val: Any, digits: int = 2, suffix: str = "") -> str:
    n = _to_float(val)
    if n is None:
        return "--"
    return f"{n:,.{digits}f}{suffix}"


def _build_deterministic_reply(
    stats_ctx: Mapping[str, Any],
    user_question: str,
    reason: str,
    *,
    has_api_key: bool = False,
) -> str:
    pos = stats_ctx.get("positions") or {}
    sim = stats_ctx.get("sim_portfolio") or {}
    perf = stats_ctx.get("sim_performance") or {}
    mkt = stats_ctx.get("market") or {}
    hot = (stats_ctx.get("hot_stocks") or {}).get("flow_summary") or {}
    sectors = stats_ctx.get("hot_sectors") or {}
    km = ((stats_ctx.get("kronos") or {}).get("market") or {}).get("summary") or {}
    wh = stats_ctx.get("warehouse") or {}

    lines = [
        f"（当前使用本地确定性统计报告，未调用远程模型：{reason}）",
        "",
        f"针对你的问题「{user_question.strip()[:60] or '全站数据统计'}」，实时汇总如下：",
        "",
        f"1. 本地持仓（{pos.get('count', 0)} 只）",
        f"   - 总成本 {_fmt_num(pos.get('total_cost'))} 元｜总市值 {_fmt_num(pos.get('total_market_value'))} 元｜累计浮盈 {_fmt_num(pos.get('total_pnl'))} 元（{_fmt_num(pos.get('total_pnl_pct'), 2, '%')}）",
        f"   - 盈亏分布：盈利 {pos.get('win_count', 0)} 只 / 亏损 {pos.get('loss_count', 0)} 只｜前三大集中度 {_fmt_num(pos.get('top3_concentration_pct'), 1, '%')}",
        f"   - 防守位覆盖：已设 {pos.get('defense_set_count', 0)} 只 / 未设 {pos.get('defense_unset_count', 0)} 只（跌破防守位 {pos.get('defense_below_count', 0)} 只）",
    ]
    if sim.get("total_equity") is not None:
        lines += [
            "",
            f"2. AI 模拟仓（{sim.get('positions_count', 0)} 只持仓）",
            f"   - 总资产 {_fmt_num(sim.get('total_equity'))} 元｜可用现金 {_fmt_num(sim.get('cash'))} 元｜仓位 {_fmt_num(sim.get('position_ratio'), 1, '%')}",
            f"   - 累计收益 {_fmt_num(sim.get('total_pnl'))} 元（{_fmt_num(sim.get('total_return_pct'), 2, '%')}）｜胜率 {_fmt_num(sim.get('win_rate'), 1, '%')}",
        ]
        if perf:
            lines.append(
                f"   - QuantStats：夏普 {_fmt_num(perf.get('sharpe'))}｜最大回撤 {_fmt_num(perf.get('max_drawdown_pct'), 2, '%')}｜超额收益 {_fmt_num(perf.get('excess_return_pct'), 2, '%')}"
            )
    if mkt.get("date"):
        lines += [
            "",
            f"3. 今日大盘与热点资金（{mkt.get('date')} · {mkt.get('session') or '--'}）",
            f"   - 方向：{mkt.get('direction') or '--'}｜涨 {mkt.get('up', '--')} / 跌 {mkt.get('down', '--')}｜中位 {_fmt_num(mkt.get('median_pct'), 2, '%')}｜成交 {_fmt_num(mkt.get('total_turnover_yi'), 0, '亿')}",
            f"   - 涨停 {mkt.get('limit_up', '--')} / 跌停 {mkt.get('limit_down', '--')} / 炸板 {mkt.get('limit_break', '--')}",
        ]
        if hot.get("matched_count"):
            m_tot = (_to_float(hot.get("main_net_total")) or 0.0) / 1e8
            d_tot = (_to_float(hot.get("dark_net_total")) or 0.0) / 1e8
            lines.append(
                f"   - 热股资金：明盘主力 {m_tot:+.2f}亿 / 暗盘(中单) {d_tot:+.2f}亿｜明暗共振流入 {hot.get('both_in_count', 0)} 家 / 明出暗吸 {hot.get('dark_absorb_count', 0)} 家"
            )
    ind_top = list(sectors.get("industry") or [])[:3]
    con_top = list(sectors.get("cn_concept") or [])[:3]
    if ind_top or con_top:
        lines.append("")
        lines.append("   热门板块（领涨前 3）：")
        if ind_top:
            lines.append(
                "   - 行业："
                + "、".join(f"{x.get('name')} {_fmt_num(x.get('pct'), 2, '%')}" for x in ind_top)
            )
        if con_top:
            lines.append(
                "   - 概念："
                + "、".join(f"{x.get('name')} {_fmt_num(x.get('pct'), 2, '%')}" for x in con_top)
            )
    if km.get("stance"):
        lines += [
            "",
            f"4. Kronos 大盘预演：{km.get('stance')}（5日均值 {_fmt_num(km.get('avg_return_pct'), 2, '%')}）",
            f"   - {km.get('position_suggestion') or ''}",
        ]
    if wh and wh.get("tables"):
        lines += [
            "",
            f"5. 本地数仓：{wh.get('engine') or 'sqlite'} · 表统计 {wh.get('tables')}",
        ]
    lines.append("")
    if has_api_key:
        lines.append("提示：内网模型响应超时或暂不可用，可稍后重试，或切换「仅本次」减少上下文。以上仅为统计分析，不构成投资建议。")
    else:
        lines.append("提示：如需开启自然语言深度追问和截图识别，请在右上角「🔔 预警/源 → 本地 LLM 设置」中填入 API Key 并测试连通。以上仅为统计分析，不构成投资建议。")
    return "\n".join(lines)


def _split_reasoning_and_content(message: Mapping[str, Any]) -> tuple[str, str]:
    """提取 OpenAI 兼容响应中的 reasoning_content / reasoning 与 <think>...</think> 思考过程，返回 (reasoning, content)。"""
    parts: list[str] = []
    for key in ("reasoning_content", "reasoning"):
        raw_rc = message.get(key)
        if isinstance(raw_rc, str) and raw_rc.strip():
            rc_text = raw_rc.strip()
            if rc_text not in parts:
                parts.append(rc_text)

    raw_content = message.get("content")
    content_str = raw_content if isinstance(raw_content, str) else ""
    think_blocks = [b.strip() for b in _THINK_BLOCK_RE.findall(content_str) if b and b.strip()]
    for block in think_blocks:
        if block not in parts:
            parts.append(block)
    cleaned_content = _THINK_BLOCK_RE.sub("", content_str).strip()
    reasoning = "\n\n".join(parts)
    if len(reasoning) > MAX_REASONING_CHARS:
        reasoning = reasoning[:MAX_REASONING_CHARS] + "\n…（思考过程过长已截断）"
    return reasoning, cleaned_content


def _upsert_step(
    trace: list[dict[str, Any]],
    on_step: StepCallback | None,
    step_id: str,
    label: str,
    status: str,
    detail: str = "",
    elapsed_ms: int = 0,
) -> dict[str, Any]:
    step = {
        "id": step_id,
        "label": label,
        "status": status,
        "detail": detail[:240],
        "elapsed_ms": max(0, int(elapsed_ms)),
    }
    for idx, existing in enumerate(trace):
        if existing.get("id") == step_id:
            trace[idx] = step
            break
    else:
        trace.append(step)
    if on_step is not None:
        try:
            on_step(dict(step))
        except Exception:
            pass
    return step


def _summarize_tool_args(args: Mapping[str, Any]) -> str:
    if not args:
        return ""
    parts: list[str] = []
    for k, v in list(args.items())[:3]:
        s = str(v).replace("\n", " ").strip()
        if len(s) > 48:
            s = s[:48] + "…"
        parts.append(f"{k}={s}")
    return ", ".join(parts)


def _strip_think_and_extract_json(text: str) -> dict[str, Any]:
    cleaned = _THINK_BLOCK_RE.sub("", str(text or "")).strip()
    m = _FENCED_JSON_RE.search(cleaned)
    candidate = m.group(1).strip() if m else cleaned
    try:
        parsed = json.loads(candidate)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass
    # 尝试截取最外层花括号
    l_idx = candidate.find("{")
    r_idx = candidate.rfind("}")
    if l_idx >= 0 and r_idx > l_idx:
        parsed = json.loads(candidate[l_idx : r_idx + 1])
        if isinstance(parsed, dict):
            return parsed
    raise ValueError("模型返回内容无法解析为 JSON 对象")


def chat_with_stats(
    messages: list[dict[str, Any]],
    stats_ctx: Mapping[str, Any],
    cfg: Mapping[str, Any] | None = None,
    *,
    transport: HttpTransport | None = None,
    on_step: StepCallback | None = None,
    tools: Mapping[str, HarnessToolFn] | None = None,
    tool_schemas: list[dict[str, Any]] | None = None,
    initial_trace: list[dict[str, Any]] | None = None,
    should_abort: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """带全站精确统计上下文与轻量只读 Harness 工具循环的多轮对话分析（失败优雅降级为确定性报告）。"""
    t0 = time.monotonic()
    conf = dict(cfg) if cfg is not None else load_config()
    model = str(conf.get("model") or DEFAULT_MODEL)
    trace: list[dict[str, Any]] = [dict(s) for s in (initial_trace or []) if isinstance(s, Mapping)]

    cleaned_msgs: list[dict[str, str]] = []
    for m in (messages or [])[-MAX_CHAT_HISTORY:]:
        if not isinstance(m, Mapping):
            continue
        role = str(m.get("role") or "").strip().lower()
        content = str(m.get("content") or "").strip()
        if role in ("user", "assistant") and content:
            cleaned_msgs.append({"role": role, "content": content[:4000]})
    last_user_q = next((m["content"] for m in reversed(cleaned_msgs) if m["role"] == "user"), "请做全站数据统计分析")
    if not cleaned_msgs:
        cleaned_msgs = [{"role": "user", "content": last_user_q}]

    has_key = bool(str(conf.get("api_key") or "").strip())
    if not has_key and transport is None:
        reason = "尚未配置本地 LLM API Key"
        _upsert_step(trace, on_step, "fallback", "生成本地确定性统计报告", "done", reason, int((time.monotonic() - t0) * 1000))
        return {
            "reply": _build_deterministic_reply(stats_ctx, last_user_q, reason, has_api_key=has_key),
            "mode": "fallback",
            "model": "local-deterministic-stats",
            "elapsed_ms": int((time.monotonic() - t0) * 1000),
            "fallback_reason": reason,
            "reasoning": "",
            "trace": trace,
            "stats_snapshot": stats_ctx,
        }

    try:
        base_url = validate_local_base_url(str(conf.get("base_url") or ""))
    except ValueError as exc:
        reason = str(exc)
        _upsert_step(trace, on_step, "fallback", "校验模型地址失败，切换本地统计报告", "error", reason, int((time.monotonic() - t0) * 1000))
        return {
            "reply": _build_deterministic_reply(stats_ctx, last_user_q, reason, has_api_key=has_key),
            "mode": "fallback",
            "model": "local-deterministic-stats",
            "elapsed_ms": int((time.monotonic() - t0) * 1000),
            "fallback_reason": reason,
            "reasoning": "",
            "trace": trace,
            "stats_snapshot": stats_ctx,
        }

    has_tools = bool(tools and tool_schemas)
    tool_guide = (
        "\n4. 如果需要下钻查本地数仓明细、某只股票最近 K 线、热股榜或行业/概念热门板块，可调用提供的只读工具；已足够回答则直接输出结论。"
        if has_tools
        else ""
    )
    sys_prompt = (
        "你是本机 A 股量化看盘台的「全站数据统计分析助手」，回答必须使用简洁直白的简体中文。\n"
        "严格约束：\n"
        "1. 所有数字、盈亏、比例、排名、防守位和资金流必须严格引用下方 JSON 或只读工具返回的精确值，严禁编造或篡改数字。\n"
        "2. 数据缺失时直说“当前暂无该项数据”，不要猜测。\n"
        "3. 可以做风险敞口、盈亏分布、集中度、胜率、资金流对照等客观分析，但不要替用户直接下达买卖指令，结尾简短附“仅供参考，不构成投资建议”。"
        + tool_guide
        + "\n\n以下是 Python 实时计算好的全站精确统计快照：\n"
        + json.dumps(stats_ctx, ensure_ascii=False)
    )
    conversation: list[dict[str, Any]] = [{"role": "system", "content": sys_prompt}, *cleaned_msgs]
    send = transport or _default_http_transport
    timeout_sec = max(5.0, min(MAX_TIMEOUT_SEC, float(conf.get("timeout_sec") or DEFAULT_TIMEOUT_SEC)))
    active_tools = dict(tools) if has_tools else {}
    active_schemas = list(tool_schemas) if has_tools else []
    use_tools = has_tools
    tools_downgraded = False
    reasoning_parts: list[str] = []
    final_content = ""
    final_model = model

    def _is_aborted() -> bool:
        if should_abort is None:
            return False
        try:
            return bool(should_abort())
        except Exception:
            return False

    def _abort_result() -> dict[str, Any]:
        reason = "客户端已断开连接，中止后续分析"
        _upsert_step(trace, on_step, "aborted", "客户端已断开，中止执行", "error", reason, int((time.monotonic() - t0) * 1000))
        return {
            "reply": "",
            "mode": "aborted",
            "model": final_model,
            "elapsed_ms": int((time.monotonic() - t0) * 1000),
            "fallback_reason": reason,
            "reasoning": "\n\n".join(reasoning_parts)[:MAX_REASONING_CHARS],
            "trace": trace,
            "stats_snapshot": stats_ctx,
        }

    try:
        for round_idx in range(1, MAX_HARNESS_ROUNDS + 2):
            if _is_aborted():
                return _abort_result()
            step_id = f"llm_r{round_idx}"
            allow_tool_call = use_tools and round_idx <= MAX_HARNESS_ROUNDS
            step_label = (
                f"调用模型 {model}"
                if round_idx == 1
                else f"模型综合分析（第 {round_idx} 轮）"
            )
            _upsert_step(trace, on_step, step_id, step_label, "running", "正在等待模型响应…")
            req_body: dict[str, Any] = {
                "model": model,
                "messages": conversation,
                "temperature": 0.3,
            }
            if allow_tool_call:
                req_body["tools"] = active_schemas
                req_body["tool_choice"] = "auto"

            r_t0 = time.monotonic()
            status, raw = send(
                "POST",
                f"{base_url}/chat/completions",
                _build_auth_headers(conf),
                req_body,
                timeout_sec,
            )
            r_ms = int((time.monotonic() - r_t0) * 1000)

            # 若模型服务不支持 function calling，自动降级为纯文本对话重试一次
            if status in (400, 422) and allow_tool_call and not tools_downgraded:
                tools_downgraded = True
                use_tools = False
                allow_tool_call = False
                _upsert_step(
                    trace,
                    on_step,
                    step_id,
                    "模型不支持工具调用，自动切换直答模式",
                    "done",
                    f"HTTP {status}，去掉 tools 重试",
                    r_ms,
                )
                req_body.pop("tools", None)
                req_body.pop("tool_choice", None)
                retry_id = f"llm_r{round_idx}_retry"
                _upsert_step(trace, on_step, retry_id, f"调用模型 {model}（直答模式）", "running", "正在等待模型响应…")
                r_t0 = time.monotonic()
                status, raw = send(
                    "POST",
                    f"{base_url}/chat/completions",
                    _build_auth_headers(conf),
                    req_body,
                    timeout_sec,
                )
                r_ms = int((time.monotonic() - r_t0) * 1000)
                step_id = retry_id

            if status >= 400:
                _upsert_step(trace, on_step, step_id, step_label, "error", f"HTTP {status}: {raw[:120]}", r_ms)
                raise RuntimeError(f"HTTP {status}: {raw[:160]}")

            payload = json.loads(raw)
            final_model = str(payload.get("model") or model)
            choices = payload.get("choices") or []
            msg = (choices[0] or {}).get("message") or {} if choices else {}
            if not isinstance(msg, Mapping):
                msg = {}
            round_reasoning, round_content = _split_reasoning_and_content(msg)
            if round_reasoning and round_reasoning not in reasoning_parts:
                reasoning_parts.append(round_reasoning)

            raw_tool_calls = msg.get("tool_calls") if allow_tool_call else None
            tool_calls = raw_tool_calls if isinstance(raw_tool_calls, list) and raw_tool_calls else []

            if tool_calls:
                detail_names = [
                    str(((tc or {}).get("function") or {}).get("name") or "unknown")
                    for tc in tool_calls
                    if isinstance(tc, Mapping)
                ]
                _upsert_step(
                    trace,
                    on_step,
                    step_id,
                    f"模型规划调用工具（{len(detail_names)} 项）",
                    "done",
                    ", ".join(detail_names),
                    r_ms,
                )
                conversation.append(
                    {
                        "role": "assistant",
                        "content": round_content or "",
                        "tool_calls": tool_calls,
                    }
                )
                for tc_idx, tc in enumerate(tool_calls, start=1):
                    if _is_aborted():
                        return _abort_result()
                    if not isinstance(tc, Mapping):
                        continue
                    call_id = str(tc.get("id") or f"call_{round_idx}_{tc_idx}")
                    fn_info = tc.get("function") if isinstance(tc.get("function"), Mapping) else {}
                    tool_name = str(fn_info.get("name") or "").strip()
                    raw_args = fn_info.get("arguments")
                    parsed_args: dict[str, Any] = {}
                    if isinstance(raw_args, Mapping):
                        parsed_args = dict(raw_args)
                    elif isinstance(raw_args, str) and raw_args.strip():
                        try:
                            maybe_obj = json.loads(raw_args)
                            if isinstance(maybe_obj, Mapping):
                                parsed_args = dict(maybe_obj)
                        except json.JSONDecodeError:
                            parsed_args = {}

                    t_step_id = f"tool_r{round_idx}_{tc_idx}"
                    arg_summary = _summarize_tool_args(parsed_args)
                    tool_label = f"只读工具：{tool_name or '未知'}"
                    _upsert_step(trace, on_step, t_step_id, tool_label, "running", arg_summary or "执行中…")
                    t_t0 = time.monotonic()
                    fn = active_tools.get(tool_name)
                    if fn is None:
                        tool_result_text = json.dumps({"ok": False, "error": f"未知或禁止的工具: {tool_name}"}, ensure_ascii=False)
                        _upsert_step(trace, on_step, t_step_id, tool_label, "error", f"不在白名单中: {tool_name}", int((time.monotonic() - t_t0) * 1000))
                    else:
                        try:
                            out = fn(parsed_args)
                            tool_result_text = json.dumps(out, ensure_ascii=False, default=str)
                            if len(tool_result_text) > MAX_TOOL_RESULT_CHARS:
                                tool_result_text = tool_result_text[:MAX_TOOL_RESULT_CHARS] + "…（结果已截断）"
                            t_ms = int((time.monotonic() - t_t0) * 1000)
                            preview = f"{arg_summary} → 返回 {len(tool_result_text)} 字符" if arg_summary else f"返回 {len(tool_result_text)} 字符"
                            _upsert_step(trace, on_step, t_step_id, tool_label, "done", preview, t_ms)
                        except Exception as tool_exc:
                            t_ms = int((time.monotonic() - t_t0) * 1000)
                            err_msg = str(tool_exc)[:160]
                            tool_result_text = json.dumps({"ok": False, "error": err_msg}, ensure_ascii=False)
                            _upsert_step(trace, on_step, t_step_id, tool_label, "error", err_msg, t_ms)

                    conversation.append(
                        {
                            "role": "tool",
                            "tool_call_id": call_id,
                            "content": tool_result_text,
                        }
                    )
                continue

            if not round_content:
                _upsert_step(trace, on_step, step_id, step_label, "error", "模型返回空内容", r_ms)
                raise RuntimeError("模型返回空内容")

            final_content = round_content
            summary = f"输出 {len(final_content)} 字" + (" · 含思考过程" if round_reasoning else "")
            _upsert_step(trace, on_step, step_id, "模型生成分析结论", "done", summary, r_ms)
            break

        if not final_content:
            raise RuntimeError("达到最大工具调用轮次仍未产出最终回答")

        reasoning_text = "\n\n".join(reasoning_parts)
        if len(reasoning_text) > MAX_REASONING_CHARS:
            reasoning_text = reasoning_text[:MAX_REASONING_CHARS] + "\n…（思考过程过长已截断）"
        return {
            "reply": final_content,
            "mode": "llm",
            "model": final_model,
            "elapsed_ms": int((time.monotonic() - t0) * 1000),
            "reasoning": reasoning_text,
            "trace": trace,
            "stats_snapshot": stats_ctx,
        }
    except Exception as exc:
        reason = f"内网模型调用失败（{str(exc)[:120]}）"
        _upsert_step(trace, on_step, "fallback", "切换本地确定性统计报告", "done", reason, int((time.monotonic() - t0) * 1000))
        return {
            "reply": _build_deterministic_reply(stats_ctx, last_user_q, reason, has_api_key=has_key),
            "mode": "fallback",
            "model": "local-deterministic-stats",
            "elapsed_ms": int((time.monotonic() - t0) * 1000),
            "fallback_reason": reason,
            "reasoning": "\n\n".join(reasoning_parts)[:MAX_REASONING_CHARS],
            "trace": trace,
            "stats_snapshot": stats_ctx,
        }


def _normalize_slip_date(raw: Any) -> str | None:
    s = str(raw or "").strip()
    if not s:
        return None
    m_sep = re.match(r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})", s)
    if m_sep:
        candidate = f"{m_sep.group(1)}-{int(m_sep.group(2)):02d}-{int(m_sep.group(3)):02d}"
    else:
        m_compact = re.match(r"^(\d{4})(\d{2})(\d{2})(?!\d)", s)
        if not m_compact:
            return None
        candidate = f"{m_compact.group(1)}-{m_compact.group(2)}-{m_compact.group(3)}"
    try:
        datetime.strptime(candidate, "%Y-%m-%d")
    except ValueError:
        return None
    return candidate


def _normalize_slip_side(raw: Any) -> str | None:
    s = str(raw or "").strip().lower()
    if not s:
        return None
    is_buy = ("买" in s) or bool(re.search(r"\bbuy\b", s))
    is_sell = ("卖" in s) or bool(re.search(r"\bsell\b", s))
    if is_buy and not is_sell:
        return "buy"
    if is_sell and not is_buy:
        return "sell"
    return None


def _pick_first_present(row: Mapping[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in row and row[key] is not None and row[key] != "":
            return row[key]
    return None


def sanitize_parsed_config(raw: Mapping[str, Any]) -> dict[str, Any]:
    """对多模态模型识别的截图配置做严格白名单清洗与 6 位代码自动补全。"""
    detected = str(raw.get("detected_type") or "mixed").strip().lower()
    if detected not in ("positions", "watchlist", "settings", "delivery", "mixed"):
        detected = "mixed"

    positions_out: list[dict[str, Any]] = []
    seen_pos: set[str] = set()
    for row in raw.get("positions") or []:
        if not isinstance(row, Mapping):
            continue
        code = normalize_a_share_code(row.get("thscode") or row.get("code") or row.get("ticker"))
        shares = _to_float(row.get("shares"))
        cost = _to_float(row.get("cost"))
        if not code or shares is None or shares <= 0 or cost is None or cost <= 0:
            continue
        if code in seen_pos:
            continue
        seen_pos.add(code)
        defense = _to_float(row.get("defense"))
        positions_out.append(
            {
                "thscode": code,
                "name": str(row.get("name") or code).strip()[:40],
                "shares": int(shares) if float(shares).is_integer() else round(shares, 2),
                "cost": round(cost, 3),
                "defense": round(defense, 3) if (defense is not None and defense > 0) else None,
                "note": str(row.get("note") or "截图导入").strip()[:80],
            }
        )

    slips_out: list[dict[str, Any]] = []
    seen_slips: set[tuple[str, str, str, float, float]] = set()
    for row in raw.get("delivery_slips") or []:
        if not isinstance(row, Mapping):
            continue
        date_str = _normalize_slip_date(row.get("date") or row.get("trade_date"))
        code = normalize_a_share_code(row.get("thscode") or row.get("code") or row.get("ticker"))
        side = _normalize_slip_side(row.get("side") or row.get("direction") or row.get("action"))
        raw_shares = _pick_first_present(row, "shares", "qty", "volume")
        raw_price = _pick_first_present(row, "price")
        raw_fees = _pick_first_present(row, "fees", "fee")
        shares = _to_float(raw_shares)
        price = _to_float(raw_price)
        fees = _to_float(raw_fees) if raw_fees is not None else 0.0
        if (
            not date_str
            or not code
            or side not in ("buy", "sell")
            or shares is None
            or shares <= 0
            or price is None
            or price <= 0
            or fees is None
            or fees < 0
        ):
            continue
        clean_shares: int | float = int(shares) if float(shares).is_integer() else round(shares, 2)
        clean_price = round(price, 4)
        dedupe_key = (date_str, code, side, float(clean_shares), clean_price)
        if dedupe_key in seen_slips:
            continue
        seen_slips.add(dedupe_key)
        slips_out.append(
            {
                "date": date_str,
                "thscode": code,
                "name": str(row.get("name") or code).strip()[:40],
                "side": side,
                "shares": clean_shares,
                "price": clean_price,
                "fees": round(fees, 2),
                "note": str(row.get("note") or "截图导入").strip()[:80],
            }
        )

    watch_out: list[str] = []
    seen_wl: set[str] = set()
    for item in raw.get("watchlist") or []:
        raw_code = item.get("thscode") or item.get("code") or item.get("name") if isinstance(item, Mapping) else item
        code = normalize_a_share_code(raw_code)
        if code and code not in seen_wl:
            seen_wl.add(code)
            watch_out.append(code)

    raw_settings = raw.get("settings") if isinstance(raw.get("settings"), Mapping) else {}
    init_cash = _to_float(raw_settings.get("initial_cash"))
    auto_refresh = _to_float(raw_settings.get("auto_refresh_sec"))
    theme = str(raw_settings.get("theme") or "").strip().lower()
    defense_plans_clean: dict[str, float] = {}
    raw_dp = raw_settings.get("defense_plans")
    if isinstance(raw_dp, Mapping):
        for k, v in raw_dp.items():
            ck = normalize_a_share_code(k)
            dv = _to_float(v)
            if ck and dv is not None and dv > 0:
                defense_plans_clean[ck] = round(dv, 3)

    settings_out = {
        "initial_cash": round(init_cash, 2) if (init_cash is not None and init_cash >= 1000) else None,
        "auto_refresh_sec": int(auto_refresh) if (auto_refresh in (0, 5, 10, 15, 30)) else None,
        "theme": theme if theme in _ALLOWED_THEMES else None,
        "defense_plans": defense_plans_clean,
    }

    return {
        "detected_type": detected,
        "positions": positions_out[:100],
        "watchlist": watch_out[:100],
        "settings": settings_out,
        "delivery_slips": slips_out[:100],
        "notes": str(raw.get("notes") or "").strip()[:400],
    }


def parse_screenshot_config(
    image_data_url: str,
    target: str = "auto",
    cfg: Mapping[str, Any] | None = None,
    *,
    transport: HttpTransport | None = None,
) -> dict[str, Any]:
    """调用本地/内网多模态 LLM 从截图中识别持仓、自选股、交割单和设置参数。"""
    t0 = time.monotonic()
    img = str(image_data_url or "").strip()
    if not img or len(img) > MAX_IMAGE_DATA_URL_BYTES:
        raise ValueError("截图为空或超出 8 MB 上限")
    if _ALLOWED_IMG_PREFIX_RE.match(img) is None:
        raise ValueError("仅支持 PNG / JPEG / WEBP 格式的 Base64 截图")

    conf = dict(cfg) if cfg is not None else load_config()
    has_key = bool(str(conf.get("api_key") or "").strip())
    if not has_key and transport is None:
        raise ValueError("尚未配置本地 LLM API Key，请先在「🔔 预警/源 → 本地 LLM 设置」中填写并测试连通")
    base_url = validate_local_base_url(str(conf.get("base_url") or ""))
    vision_model = str(conf.get("vision_model") or conf.get("model") or DEFAULT_MODEL).strip()
    target_key = (target or "auto").strip().lower()
    target_hint = {
        "positions": "重点提取图中的持仓明细（代码、名称、持仓股数、成本价、防守/止损位、备注）。",
        "watchlist": "重点提取图中的所有自选股代码（统一为 6 位数字或带 .SH/.SZ/.BJ 后缀）。",
        "settings": "重点提取图中的账户资金、自动刷新秒数、主题或各股票防守位参数。",
        "delivery": "重点提取图中的券商交割单成交明细（日期、代码、名称、买卖方向 buy/sell、股数、成交价格、手续费与税费合计、备注），跳过撤单、银证转账、红利、利息等非买卖记录。",
    }.get(target_key, "自动判断截图类型，并尽量提取其中可见的持仓、自选股、交割单或设置参数。")

    prompt = (
        "你是 A 股券商截图识别助手。请仔细读取图片中的所有文字与数字，"
        f"{target_hint}\n"
        "严格只输出一个 JSON 对象，不要包含 Markdown 解释文字，格式如下：\n"
        '{"detected_type":"positions|watchlist|settings|delivery|mixed",'
        '"positions":[{"thscode":"600519.SH","name":"贵州茅台","shares":100,"cost":1500.0,"defense":null,"note":""}],'
        '"watchlist":["600519.SH"],'
        '"delivery_slips":[{"date":"2026-12-25","thscode":"600519.SH","name":"贵州茅台","side":"buy","shares":100,"price":1500.0,"fees":5.0,"note":""}],'
        '"settings":{"initial_cash":null,"auto_refresh_sec":null,"theme":null,"defense_plans":{}},'
        '"notes":"如某些数字模糊或缺失，请在此说明"}\n'
        "要求：看不清的字段填 null，绝不要编造股数、价格或费用。"
    )
    req_body = {
        "model": vision_model,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": img}},
                ],
            }
        ],
        "temperature": 0.1,
    }
    send = transport or _default_http_transport
    status, raw = send(
        "POST",
        f"{base_url}/chat/completions",
        _build_auth_headers(conf),
        req_body,
        max(5.0, min(MAX_TIMEOUT_SEC, float(conf.get("timeout_sec") or DEFAULT_TIMEOUT_SEC))),
    )
    if status == 401:
        raise ValueError("内网模型认证失败（HTTP 401），请检查 API Key")
    if status >= 400:
        raise RuntimeError(f"多模态识图请求失败（HTTP {status}）：{raw[:200]}")

    payload = json.loads(raw)
    choices = payload.get("choices") or []
    content = str((((choices[0] or {}).get("message") or {}).get("content")) or "") if choices else ""
    parsed_raw = _strip_think_and_extract_json(content)
    cleaned = sanitize_parsed_config(parsed_raw)
    cleaned["model"] = str(payload.get("model") or vision_model)
    cleaned["elapsed_ms"] = int((time.monotonic() - t0) * 1000)
    return cleaned
