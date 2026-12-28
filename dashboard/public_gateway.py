"""公网授权码体验网关核心（纯 Python 标准库，零外部依赖）。

用于在 `PUBLIC_DEMO_SERVER=1` 时保护本机受限公网演示服务：
- 仅签发瞬间返回明文授权码，账本与接口全程只存/只返回 SHA-256 哈希与脱敏掩码；
- 校验使用 `hmac.compare_digest` 常量时间比对；
- 原子写盘复用 `pick_feed.write_json`，加线程锁防并发竞态；
- 提供内存滑窗限流、Kronos/LLM 并发信号量、严格 Origin 白名单与路由白名单。
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import math
import os
import secrets
import sys
import threading
import time
from collections import deque
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import urlsplit

if __package__:
    from .pick_feed import write_json
else:
    from pick_feed import write_json

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_CODES_PATH = (
    BASE_DIR / ".sim-portfolio" / "demo_access_codes.json"
)
DEFAULT_AUDIT_PATH = (
    BASE_DIR / ".sim-portfolio" / "demo_access_audit.jsonl"
)

SH = timezone(timedelta(hours=8))
_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # 剔除易混淆字符 0/O/1/I
_ENV_DEFAULT_MAX_CALLS = 999
_ENV_LONG_EXPIRY_DAYS = 3650
_MAX_RATE_BUCKETS = 4096
_MAX_AUDIT_DETAIL_CHARS = 160
_MAX_AUDIT_SCAN_LINES = 5000

_LEDGER_LOCK = threading.Lock()
_AUDIT_LOCK = threading.Lock()
_RATE_LOCK = threading.Lock()
_SEM_LOCK = threading.Lock()

_ENV_USAGE: dict[str, dict[str, Any]] = {}
_RATE_BUCKETS: dict[tuple[str, str], deque[float]] = {}
_COMPUTE_SEMAPHORES: dict[str, threading.Semaphore] = {
    "kronos": threading.Semaphore(2),
    "llm": threading.Semaphore(2),
}

_STATIC_ALLOWED_ORIGINS = frozenset(
    {
        "https://freetrymyleft.github.io",
    }
)

_PUBLIC_READ_ROUTES = frozenset(
    {
        "/api/search",
        "/api/stock",
        "/api/quotes",
        "/api/market-overview",
        "/api/hot",
        "/api/limit-up",
        "/api/limitup",
        "/api/ladder",
        "/api/dragon-tiger",
        "/api/dragontiger",
        "/api/daily-picks",
        "/api/strong-picks",
        "/api/pick-score",
        "/api/kronos/status",
    }
)

_KRONOS_GET_ROUTES = frozenset(
    {
        "/api/kronos/forecast",
        "/api/kronos/market",
    }
)

_KRONOS_POST_ROUTES = frozenset(
    {
        "/api/kronos/batch",
    }
)

_LLM_POST_ROUTES = frozenset(
    {
        "/api/llm/chat",
        "/api/llm/chat/stream",
    }
)


def is_public_demo_mode() -> bool:
    """判断当前进程是否运行在公网体验沙盒模式。"""
    return os.environ.get("PUBLIC_DEMO_SERVER") == "1"


def _resolve_path(path: str | Path | None) -> Path:
    return Path(path) if path is not None else DEFAULT_CODES_PATH


def _now_iso(ts: float | None = None) -> str:
    dt = datetime.fromtimestamp(time.time() if ts is None else ts, tz=SH)
    return dt.isoformat(timespec="seconds")


def _normalize_code(raw: Any) -> str:
    if not isinstance(raw, str):
        return ""
    return raw.strip().upper()


def _hash_code(normalized: str) -> str:
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def mask_code(code: str) -> str:
    """将授权码严格脱敏为如 `AQ-7...K9M2` 的短掩码。"""
    norm = _normalize_code(code)
    if not norm:
        return ""
    if len(norm) >= 9:
        return f"{norm[:4]}...{norm[-4:]}"
    if len(norm) >= 6:
        return f"{norm[:2]}...{norm[-2:]}"
    return "*" * len(norm)


def _generate_code() -> str:
    part1 = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(4))
    part2 = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(4))
    return f"AQ-{part1}-{part2}"


def _load_ledger_unlocked(target: Path) -> dict[str, Any]:
    if not target.exists():
        return {"version": 1, "codes": []}
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"version": 1, "codes": []}
    if not isinstance(data, dict):
        return {"version": 1, "codes": []}
    codes = data.get("codes")
    if not isinstance(codes, list):
        return {"version": 1, "codes": []}
    cleaned = [entry for entry in codes if isinstance(entry, dict)]
    return {"version": int(data.get("version", 1) or 1), "codes": cleaned}


def _save_ledger_unlocked(target: Path, ledger: dict[str, Any]) -> None:
    write_json(target, ledger)


def _entry_hash(entry: dict[str, Any]) -> str:
    stored = entry.get("code_hash")
    if isinstance(stored, str) and len(stored) == 64:
        return stored.lower()
    raw_code = _normalize_code(entry.get("code"))
    return _hash_code(raw_code) if raw_code else ""


def _find_entry_unlocked(
    entries: list[dict[str, Any]], candidate_hash: str
) -> dict[str, Any] | None:
    matched: dict[str, Any] | None = None
    # 遍历全部条目且不提前 break，避免通过耗时泄露匹配位置
    for entry in entries:
        h = _entry_hash(entry)
        if h and hmac.compare_digest(h, candidate_hash):
            matched = entry
    return matched


def _load_env_codes() -> list[str]:
    raw = os.environ.get("PUBLIC_DEMO_CODES", "")
    if not raw:
        return []
    result: list[str] = []
    for item in raw.split(","):
        norm = _normalize_code(item)
        if norm:
            result.append(norm)
    return result


def _public_info(
    *,
    label: str,
    max_calls: int,
    used_calls: int,
    expires_at: str,
    allow_kronos: bool,
    allow_llm: bool,
) -> dict[str, Any]:
    return {
        "label": label,
        "remaining_calls": max(0, max_calls - used_calls),
        "max_calls": max_calls,
        "used_calls": used_calls,
        "expires_at": expires_at,
        "allow_kronos": bool(allow_kronos),
        "allow_llm": bool(allow_llm),
    }


def issue_code(
    *,
    label: str = "",
    hours: float = 24,
    max_calls: int = 30,
    allow_kronos: bool = True,
    allow_llm: bool = True,
    code: str | None = None,
    path: str | Path | None = None,
) -> dict[str, Any]:
    """签发一条授权码并原子写入账本，仅在此次返回中包含明文 `code`。"""
    if isinstance(hours, bool) or hours <= 0 or not math.isfinite(float(hours)):
        raise ValueError("hours 必须是大于 0 的有限数值")
    if isinstance(max_calls, bool) or int(max_calls) < 1:
        raise ValueError("max_calls 必须是大于等于 1 的整数")

    target = _resolve_path(path)
    now_ts = time.time()
    expires_ts = now_ts + float(hours) * 3600.0
    created_at = _now_iso(now_ts)
    expires_at = _now_iso(expires_ts)
    clean_label = str(label or "").strip()
    clean_max_calls = int(max_calls)

    with _LEDGER_LOCK:
        ledger = _load_ledger_unlocked(target)
        entries: list[dict[str, Any]] = ledger["codes"]

        if code is not None:
            norm_code = _normalize_code(code)
            if not norm_code:
                raise ValueError("自定义授权码不能为空")
            code_hash = _hash_code(norm_code)
            if _find_entry_unlocked(entries, code_hash) is not None:
                raise ValueError("该授权码已存在")
        else:
            norm_code = ""
            code_hash = ""
            for _ in range(32):
                candidate = _generate_code()
                cand_hash = _hash_code(candidate)
                if _find_entry_unlocked(entries, cand_hash) is None:
                    norm_code = candidate
                    code_hash = cand_hash
                    break
            if not norm_code:
                raise RuntimeError("生成唯一授权码失败")

        masked = mask_code(norm_code)
        entry = {
            "code_hash": code_hash,
            "code_masked": masked,
            "label": clean_label,
            "enabled": True,
            "created_at": created_at,
            "created_ts": now_ts,
            "expires_at": expires_at,
            "expires_ts": expires_ts,
            "max_calls": clean_max_calls,
            "used_calls": 0,
            "allow_kronos": bool(allow_kronos),
            "allow_llm": bool(allow_llm),
            "last_used_at": None,
        }
        entries.append(entry)
        _save_ledger_unlocked(target, ledger)

    return {
        "code": norm_code,
        "code_masked": masked,
        "label": clean_label,
        "enabled": True,
        "created_at": created_at,
        "expires_at": expires_at,
        "max_calls": clean_max_calls,
        "used_calls": 0,
        "remaining_calls": clean_max_calls,
        "allow_kronos": bool(allow_kronos),
        "allow_llm": bool(allow_llm),
    }


def revoke_code(code: str, *, path: str | Path | None = None) -> bool:
    """按规范化授权码禁用条目，返回是否命中并更新。"""
    norm = _normalize_code(code)
    if not norm:
        return False
    target = _resolve_path(path)
    target_hash = _hash_code(norm)

    with _LEDGER_LOCK:
        ledger = _load_ledger_unlocked(target)
        matched = _find_entry_unlocked(ledger["codes"], target_hash)
        if matched is None:
            return False
        matched["enabled"] = False
        matched["revoked_at"] = _now_iso()
        _save_ledger_unlocked(target, ledger)
        return True


def list_codes(*, path: str | Path | None = None) -> list[dict[str, Any]]:
    """返回所有授权码摘要，严格脱敏且绝不返回明文或哈希。"""
    target = _resolve_path(path)
    now_ts = time.time()

    with _LEDGER_LOCK:
        ledger = _load_ledger_unlocked(target)
        items: list[dict[str, Any]] = []
        for entry in ledger["codes"]:
            masked = entry.get("code_masked") or mask_code(
                str(entry.get("code") or "")
            )
            max_calls = int(entry.get("max_calls", 0) or 0)
            used_calls = int(entry.get("used_calls", 0) or 0)
            expires_ts = float(entry.get("expires_ts", 0) or 0)
            items.append(
                {
                    "code_masked": masked,
                    "label": str(entry.get("label") or ""),
                    "enabled": bool(entry.get("enabled", False)),
                    "expired": expires_ts <= now_ts,
                    "created_at": entry.get("created_at"),
                    "expires_at": entry.get("expires_at"),
                    "max_calls": max_calls,
                    "used_calls": used_calls,
                    "remaining_calls": max(0, max_calls - used_calls),
                    "allow_kronos": bool(entry.get("allow_kronos", True)),
                    "allow_llm": bool(entry.get("allow_llm", True)),
                    "last_used_at": entry.get("last_used_at"),
                }
            )
        return items


def verify_code(
    code: str,
    *,
    kind: str = "general",
    consume: bool = False,
    path: str | Path | None = None,
) -> tuple[bool, dict[str, Any] | None, str]:
    """校验授权码有效性，必要时原子扣减 1 次调用额度。

    返回 `(ok, info_dict_or_none, reason)`。成功返回的 info dict 绝不含明文 `code`。
    """
    norm = _normalize_code(code)
    if not norm:
        return False, None, "缺少授权码"

    candidate_hash = _hash_code(norm)
    target = _resolve_path(path)
    now_ts = time.time()

    with _LEDGER_LOCK:
        ledger = _load_ledger_unlocked(target)
        matched = _find_entry_unlocked(ledger["codes"], candidate_hash)
        is_env = False

        if matched is None:
            env_hit = False
            for env_code in _load_env_codes():
                env_hash = _hash_code(env_code)
                if hmac.compare_digest(env_hash, candidate_hash):
                    env_hit = True
            if env_hit:
                is_env = True
                usage = _ENV_USAGE.get(candidate_hash)
                if usage is None:
                    usage = {
                        "used_calls": 0,
                        "last_used_at": None,
                        "expires_ts": now_ts + _ENV_LONG_EXPIRY_DAYS * 86400.0,
                    }
                    usage["expires_at"] = _now_iso(usage["expires_ts"])
                    _ENV_USAGE[candidate_hash] = usage
                matched = {
                    "label": "env",
                    "enabled": True,
                    "expires_ts": usage["expires_ts"],
                    "expires_at": usage["expires_at"],
                    "max_calls": _ENV_DEFAULT_MAX_CALLS,
                    "used_calls": int(usage["used_calls"]),
                    "allow_kronos": True,
                    "allow_llm": True,
                    "last_used_at": usage["last_used_at"],
                }

        if matched is None:
            return False, None, "授权码无效"

        if not bool(matched.get("enabled", False)):
            return False, None, "授权码已被禁用"

        expires_ts = float(matched.get("expires_ts", 0) or 0)
        if expires_ts <= now_ts:
            return False, None, "授权码已过期"

        if kind == "kronos" and not bool(matched.get("allow_kronos", False)):
            return False, None, "该授权码未开启 Kronos 预测权限"
        if kind == "llm" and not bool(matched.get("allow_llm", False)):
            return False, None, "该授权码未开启 AI 助手权限"

        max_calls = int(matched.get("max_calls", 0) or 0)
        used_calls = int(matched.get("used_calls", 0) or 0)
        if used_calls >= max_calls:
            return False, None, "授权码次数已用完 (quota_exceeded)"

        if consume:
            used_calls += 1
            now_iso = _now_iso(now_ts)
            if is_env:
                _ENV_USAGE[candidate_hash]["used_calls"] = used_calls
                _ENV_USAGE[candidate_hash]["last_used_at"] = now_iso
            else:
                matched["used_calls"] = used_calls
                matched["last_used_at"] = now_iso
                _save_ledger_unlocked(target, ledger)

        info = _public_info(
            label=str(matched.get("label") or ""),
            max_calls=max_calls,
            used_calls=used_calls,
            expires_at=str(matched.get("expires_at") or _now_iso(expires_ts)),
            allow_kronos=bool(matched.get("allow_kronos", True)),
            allow_llm=bool(matched.get("allow_llm", True)),
        )
        return True, info, ""


def check_rate_limit(
    client_ip: str,
    *,
    kind: str = "compute",
    window_sec: int = 600,
    max_requests: int = 12,
) -> tuple[bool, int]:
    """线程安全内存滑窗限流，返回 `(allowed, retry_after_sec)`。"""
    window = max(1, int(window_sec))
    limit = max(1, int(max_requests))
    key = (str(client_ip or "unknown").strip() or "unknown", str(kind or "compute"))
    now = time.monotonic()
    cutoff = now - window

    with _RATE_LOCK:
        if len(_RATE_BUCKETS) > _MAX_RATE_BUCKETS:
            stale = [
                k for k, q in _RATE_BUCKETS.items() if not q or q[-1] <= cutoff
            ]
            for k in stale:
                _RATE_BUCKETS.pop(k, None)

        bucket = _RATE_BUCKETS.get(key)
        if bucket is None:
            bucket = deque()
            _RATE_BUCKETS[key] = bucket

        while bucket and bucket[0] <= cutoff:
            bucket.popleft()

        if len(bucket) >= limit:
            retry_after = max(1, int(math.ceil(window - (now - bucket[0]))))
            return False, retry_after

        bucket.append(now)
        return True, 0


def _get_compute_semaphore(kind: str) -> threading.Semaphore:
    key = kind if kind in ("kronos", "llm") else "general"
    with _SEM_LOCK:
        sem = _COMPUTE_SEMAPHORES.get(key)
        if sem is None:
            sem = threading.Semaphore(2)
            _COMPUTE_SEMAPHORES[key] = sem
        return sem


@contextmanager
def acquire_compute_slot(
    kind: str, timeout: float = 0.5
) -> Iterator[bool]:
    """限制高耗算力并发槽位（`kronos` / `llm` 各并发 2），yield 是否成功获取。"""
    sem = _get_compute_semaphore(kind)
    acquired = sem.acquire(timeout=max(0.0, float(timeout)))
    try:
        yield acquired
    finally:
        if acquired:
            sem.release()


def _normalize_origin(raw: str) -> tuple[str, str, int | None] | None:
    if not raw or any(ch.isspace() for ch in raw):
        return None
    try:
        parsed = urlsplit(raw)
        port = parsed.port
    except ValueError:
        return None
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower()
    if scheme not in ("http", "https") or not host:
        return None
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    if parsed.path == "/":
        return None
    return scheme, host, port


def _canonical_origin(scheme: str, host: str, port: int | None) -> str:
    if port is None:
        return f"{scheme}://{host}"
    return f"{scheme}://{host}:{port}"


def _load_extra_allowed_origins() -> set[str]:
    raw = os.environ.get("PUBLIC_DEMO_ALLOWED_ORIGINS", "")
    extras: set[str] = set()
    for item in raw.split(","):
        cleaned = item.strip().rstrip("/")
        parsed = _normalize_origin(cleaned)
        if parsed is not None:
            extras.add(_canonical_origin(*parsed))
    return extras


def is_allowed_origin(origin: str) -> bool:
    """校验 CORS Origin：默认仅放行空串、GitHub Pages 主站、本机回环与显式配置域名。"""
    if origin is None or origin == "":
        return True
    if not isinstance(origin, str):
        return False

    parsed = _normalize_origin(origin)
    if parsed is None:
        return False
    scheme, host, port = parsed
    canonical = _canonical_origin(scheme, host, port)

    if canonical in _STATIC_ALLOWED_ORIGINS:
        return True

    if scheme == "http" and host in ("localhost", "127.0.0.1"):
        return True

    return canonical in _load_extra_allowed_origins()


def is_public_route_allowed(method: str, path: str) -> tuple[bool, str]:
    """判定公网沙盒路由白名单，返回 `(allowed, kind)`。"""
    verb = (method or "").upper().strip()
    clean_path = urlsplit(path or "").path

    if not clean_path.startswith("/api/"):
        return False, "blocked"
    if ".." in clean_path or "\\" in clean_path:
        return False, "blocked"

    if verb == "OPTIONS":
        return True, "preflight"

    if verb == "GET":
        if clean_path == "/api/public/ping":
            return True, "public"
        if clean_path in _PUBLIC_READ_ROUTES:
            return True, "read"
        if clean_path.startswith("/api/intel/") and len(clean_path) > len(
            "/api/intel/"
        ):
            return True, "read"
        if clean_path in _KRONOS_GET_ROUTES:
            return True, "kronos"
        return False, "blocked"

    if verb == "POST":
        if clean_path == "/api/public/verify":
            return True, "verify"
        if clean_path in _KRONOS_POST_ROUTES:
            return True, "kronos"
        if clean_path in _LLM_POST_ROUTES:
            return True, "llm"
        return False, "blocked"

    return False, "blocked"


def _resolve_audit_path(path: str | Path | None) -> Path:
    return Path(path) if path is not None else DEFAULT_AUDIT_PATH


def record_audit_event(
    *,
    code: str = "",
    code_masked: str = "",
    label: str = "",
    method: str = "",
    path: str = "",
    kind: str = "",
    status: int = 200,
    client_ip: str = "",
    detail: str = "",
    elapsed_ms: int = 0,
    audit_path: str | Path | None = None,
) -> dict[str, Any]:
    """追加一条公网授权码操作审计事件到 JSONL（绝不记录明文授权码）。"""
    norm_code = _normalize_code(code)
    masked = (code_masked or "").strip() or (mask_code(norm_code) if norm_code else "")
    clean_detail = str(detail or "").replace("\r", " ").replace("\n", " ").strip()
    if norm_code and norm_code in clean_detail.upper():
        clean_detail = clean_detail.replace(norm_code, masked).replace(norm_code.lower(), masked)
    if len(clean_detail) > _MAX_AUDIT_DETAIL_CHARS:
        clean_detail = clean_detail[:_MAX_AUDIT_DETAIL_CHARS] + "…"

    event = {
        "ts": _now_iso(),
        "code_masked": masked,
        "label": str(label or "").strip()[:60],
        "method": str(method or "").upper().strip(),
        "path": str(path or "").strip()[:120],
        "kind": str(kind or "").strip()[:24],
        "status": int(status),
        "client_ip": str(client_ip or "").strip()[:64],
        "detail": clean_detail,
        "elapsed_ms": max(0, int(elapsed_ms)),
    }
    target = _resolve_audit_path(audit_path)
    line = json.dumps(event, ensure_ascii=False) + "\n"
    with _AUDIT_LOCK:
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("a", encoding="utf-8") as fh:
                fh.write(line)
        except OSError:
            pass
    return event


def get_audit_log(
    *,
    label: str = "",
    code: str = "",
    kind: str = "",
    limit: int = 100,
    audit_path: str | Path | None = None,
) -> dict[str, Any]:
    """读取并按授权码聚合公网体验操作审计日志（时间倒序）。"""
    target = _resolve_audit_path(audit_path)
    clean_label = str(label or "").strip().lower()
    raw_code = str(code or "").strip()
    code_filter_masked = mask_code(raw_code).lower() if raw_code else ""
    code_filter_raw = raw_code.lower()
    clean_kind = str(kind or "").strip().lower()
    safe_limit = max(1, min(500, int(limit or 100)))

    raw_events: list[dict[str, Any]] = []
    with _AUDIT_LOCK:
        if target.exists():
            try:
                lines = target.read_text(encoding="utf-8").splitlines()
            except OSError:
                lines = []
            for line in lines[-_MAX_AUDIT_SCAN_LINES:]:
                if not line.strip():
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if isinstance(obj, dict):
                    raw_events.append(obj)

    filtered: list[dict[str, Any]] = []
    grouped: dict[tuple[str, str], dict[str, Any]] = {}
    for ev in reversed(raw_events):
        ev_label = str(ev.get("label") or "")
        ev_masked = str(ev.get("code_masked") or "")
        ev_kind = str(ev.get("kind") or "")
        if clean_label and clean_label not in ev_label.lower():
            continue
        if code_filter_raw:
            if (
                code_filter_raw not in ev_masked.lower()
                and code_filter_masked != ev_masked.lower()
            ):
                continue
        if clean_kind and ev_kind.lower() != clean_kind:
            continue

        filtered.append(ev)
        gkey = (ev_masked or "-", ev_label or "未标记")
        bucket = grouped.get(gkey)
        if bucket is None:
            bucket = {
                "code_masked": gkey[0],
                "label": gkey[1],
                "total_ops": 0,
                "kronos_ops": 0,
                "llm_ops": 0,
                "read_ops": 0,
                "verify_ops": 0,
                "blocked_ops": 0,
                "last_seen": ev.get("ts"),
                "last_action": f"{ev.get('method', '')} {ev.get('path', '')}".strip(),
                "last_detail": ev.get("detail") or "",
            }
            grouped[gkey] = bucket
        bucket["total_ops"] += 1
        st = int(ev.get("status") or 0)
        if ev_kind == "kronos" and st < 400:
            bucket["kronos_ops"] += 1
        elif ev_kind == "llm" and st < 400:
            bucket["llm_ops"] += 1
        elif ev_kind == "read" and st < 400:
            bucket["read_ops"] += 1
        elif ev_kind == "verify":
            bucket["verify_ops"] += 1
        if ev_kind == "blocked" or st in (401, 403, 429):
            bucket["blocked_ops"] += 1

    by_code = sorted(grouped.values(), key=lambda x: str(x.get("last_seen") or ""), reverse=True)
    return {
        "total_matched": len(filtered),
        "by_code": by_code,
        "events": filtered[:safe_limit],
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="公网体验网关授权码管理工具"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_issue = sub.add_parser("issue", help="签发新的授权码（仅此次显示明文）")
    p_issue.add_argument("--label", default="", help="授权码备注标签")
    p_issue.add_argument(
        "--hours", type=float, default=24, help="有效小时数（默认 24）"
    )
    p_issue.add_argument(
        "--max-calls", type=int, default=30, help="算力调用上限（默认 30）"
    )
    p_issue.add_argument(
        "--no-kronos", action="store_true", help="禁止 Kronos 预测权限"
    )
    p_issue.add_argument(
        "--no-llm", action="store_true", help="禁止 AI 助手对话权限"
    )
    p_issue.add_argument("--code", default=None, help="自定义授权码（可选）")
    p_issue.add_argument("--path", default=None, help="自定义账本路径（可选）")

    p_list = sub.add_parser("list", help="列出授权码脱敏摘要")
    p_list.add_argument("--path", default=None, help="自定义账本路径（可选）")

    p_revoke = sub.add_parser("revoke", help="禁用指定授权码")
    p_revoke.add_argument("--code", required=True, help="要禁用的授权码")
    p_revoke.add_argument("--path", default=None, help="自定义账本路径（可选）")

    p_logs = sub.add_parser("logs", help="查看不同授权码的操作审计记录")
    p_logs.add_argument("--label", default="", help="按备注标签筛选（可选）")
    p_logs.add_argument("--code", default="", help="按授权码或掩码筛选（可选）")
    p_logs.add_argument("--kind", default="", help="按类型筛选：read/kronos/llm/verify/blocked")
    p_logs.add_argument("--limit", type=int, default=30, help="返回最近条数（默认 30）")
    p_logs.add_argument("--audit-path", default=None, help="自定义审计日志路径（可选）")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command == "issue":
        result = issue_code(
            label=args.label,
            hours=args.hours,
            max_calls=args.max_calls,
            allow_kronos=not args.no_kronos,
            allow_llm=not args.no_llm,
            code=args.code,
            path=args.path,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    if args.command == "list":
        print(json.dumps(list_codes(path=args.path), ensure_ascii=False, indent=2))
        return 0

    if args.command == "revoke":
        revoked = revoke_code(args.code, path=args.path)
        print(
            json.dumps(
                {"ok": revoked, "code_masked": mask_code(args.code)},
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0 if revoked else 1

    if args.command == "logs":
        report = get_audit_log(
            label=args.label,
            code=args.code,
            kind=args.kind,
            limit=args.limit,
            audit_path=args.audit_path,
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    return 2


if __name__ == "__main__":
    sys.exit(main())
