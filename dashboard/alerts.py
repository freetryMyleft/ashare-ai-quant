"""持仓止损 / 止盈预警配置、冷却去重、飞书 Webhook 推送与失败自动重试（仅依赖标准库）。"""

from __future__ import annotations

import json
import hashlib
if __package__:
    from .pick_feed import write_json
else:
    from pick_feed import write_json
import os
import re
import threading
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence
from urllib.parse import urlparse

SH_TZ = timezone(timedelta(hours=8))
DEFAULT_ALERT_CONFIG_PATH = Path(__file__).resolve().parent / ".sim-portfolio" / "alert_settings.json"
DEFAULT_RETRY_QUEUE_PATH = Path(__file__).resolve().parent / ".sim-portfolio" / "alert_retry_queue.json"
ALLOWED_FEISHU_HOSTS = ("open.feishu.cn", "open.larksuite.com")
ALLOWED_HOOK_PREFIX = "/open-apis/bot/v2/hook/"

DEFAULT_MAX_RETRIES = 3
DEFAULT_RETRY_BACKOFF_BASE = 5.0
DEFAULT_RETRY_BACKOFF_MAX = 60.0
DEFAULT_MAX_QUEUE_SIZE = 200
DEFAULT_RECENT_FAILURES_LIMIT = 10

_CONFIG_LOCK = threading.Lock()
_DISPATCH_LOCK = threading.Lock()
_QUEUE_LOCK = threading.Lock()
_WORKER_LOCK = threading.Lock()

# 兼容既有接口与测试：记录已成功投递事件的单调时钟时间戳
_LAST_DISPATCH: dict[tuple[str, str, str], float] = {}
# 正在投递中的事件 key，防止并发重复发送
_IN_FLIGHT_KEYS: set[tuple[str, str, str]] = set()
# 正在后台重试执行中的任务 ID，防止单任务被并发重复执行
_IN_FLIGHT_ITEM_IDS: set[str] = set()

# 单例后台重试线程状态
_WORKER_THREAD: threading.Thread | None = None
_WORKER_STOP_EVENT = threading.Event()
_WORKER_WAKE_EVENT = threading.Event()
_WORKER_OPTIONS: dict[str, Any] = {
    "config_path": None,
    "queue_path": None,
    "poll_interval": 1.0,
    "backoff_base": DEFAULT_RETRY_BACKOFF_BASE,
    "backoff_max": DEFAULT_RETRY_BACKOFF_MAX,
    "max_retries": DEFAULT_MAX_RETRIES,
}

_URL_RE = re.compile(r"https?://[^\s\"'<>()\[\]{}]+", re.IGNORECASE)
_HOOK_PATH_RE = re.compile(r"(/open-apis/bot/v2/hook/)[^\s/?#\"'<>]+", re.IGNORECASE)
_SECRET_KV_RE = re.compile(
    r"(?i)\b(token|secret|sign|signature|api[_-]?key|access[_-]?key|password|passwd|authorization)\b(\s*[:=]\s*)([^\s,;\"'&]+)"
)
_BEARER_RE = re.compile(r"(?i)\b(bearer)\s+([A-Za-z0-9._\-+/=]+)")


def _now_sh_iso(ts: float | None = None) -> str:
    dt = datetime.fromtimestamp(ts, SH_TZ) if ts is not None else datetime.now(SH_TZ)
    return dt.isoformat(timespec="seconds")


def _default_config() -> dict[str, Any]:
    return {
        "browser_notify": True,
        "sound_enabled": True,
        "feishu_webhook": "",
        "cooldown_sec": 300,
    }


def _resolve_queue_path(config_path: Path | None = None, queue_path: Path | None = None) -> Path:
    if queue_path is not None:
        return Path(queue_path)
    if config_path is not None:
        return Path(config_path).parent / "alert_retry_queue.json"
    return DEFAULT_RETRY_QUEUE_PATH


def validate_feishu_webhook(raw_url: str | None) -> str:
    """校验飞书 / Lark 自定义机器人 Webhook 地址，防 SSRF 任意外连。"""
    url = str(raw_url or "").strip()
    if not url:
        return ""
    if len(url) > 300:
        raise ValueError("飞书 Webhook 地址过长")
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if (
        parsed.scheme != "https"
        or parsed.port not in (None, 443)
        or host not in ALLOWED_FEISHU_HOSTS
        or not parsed.path.startswith(ALLOWED_HOOK_PREFIX)
        or len(parsed.path) <= len(ALLOWED_HOOK_PREFIX)
    ):
        raise ValueError(
            "仅支持标准飞书/Lark 机器人地址（https://open.feishu.cn/open-apis/bot/v2/hook/...）"
        )
    return url


def mask_webhook(url: str) -> str:
    cleaned = str(url or "").strip()
    if not cleaned:
        return ""
    idx = cleaned.find(ALLOWED_HOOK_PREFIX)
    if idx < 0:
        return "****"
    prefix = cleaned[: idx + len(ALLOWED_HOOK_PREFIX)]
    suffix = cleaned[idx + len(ALLOWED_HOOK_PREFIX) :]
    if len(suffix) <= 6:
        return prefix + "****"
    return f"{prefix}{suffix[:4]}****{suffix[-4:]}"


def sanitize_error(err: Any, *, max_len: int = 200) -> str | None:
    """对错误信息去敏，避免暴露 Webhook Token、查询参数、密钥或本地敏感信息。"""
    if err is None:
        return None
    text = str(err).strip()
    if not text:
        return None

    def _redact_url(match: re.Match[str]) -> str:
        raw = match.group(0)
        parsed = urlparse(raw)
        host = (parsed.hostname or "").lower()
        if host in ALLOWED_FEISHU_HOSTS and parsed.path.startswith(ALLOWED_HOOK_PREFIX):
            return f"https://{host}{ALLOWED_HOOK_PREFIX}****"
        if parsed.scheme and host:
            return f"{parsed.scheme}://{host}/<redacted>"
        return "<redacted-url>"

    text = _URL_RE.sub(_redact_url, text)
    text = _HOOK_PATH_RE.sub(r"\1****", text)
    text = _BEARER_RE.sub(r"\1 ****", text)
    text = _SECRET_KV_RE.sub(r"\1\2****", text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > max_len:
        text = text[: max_len - 3] + "..."
    return text or None


def load_alert_config(config_path: Path | None = None) -> dict[str, Any]:
    path = config_path or DEFAULT_ALERT_CONFIG_PATH
    base = _default_config()
    with _CONFIG_LOCK:
        if path.exists():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(raw, Mapping):
                    base["browser_notify"] = bool(raw.get("browser_notify", True))
                    base["sound_enabled"] = bool(raw.get("sound_enabled", True))
                    hook = str(raw.get("feishu_webhook") or "").strip()
                    try:
                        base["feishu_webhook"] = validate_feishu_webhook(hook)
                    except ValueError:
                        base["feishu_webhook"] = ""
                    try:
                        cd = int(raw.get("cooldown_sec", 300))
                        base["cooldown_sec"] = max(30, min(86400, cd))
                    except (TypeError, ValueError):
                        base["cooldown_sec"] = 300
            except Exception:
                pass
    return base


def public_alert_config(config: Mapping[str, Any]) -> dict[str, Any]:
    hook = str(config.get("feishu_webhook") or "")
    return {
        "browser_notify": bool(config.get("browser_notify", True)),
        "sound_enabled": bool(config.get("sound_enabled", True)),
        "cooldown_sec": int(config.get("cooldown_sec", 300)),
        "has_feishu_webhook": bool(hook),
        "feishu_webhook_masked": mask_webhook(hook),
    }


def save_alert_config(patch: Mapping[str, Any], config_path: Path | None = None) -> dict[str, Any]:
    if not isinstance(patch, Mapping):
        raise ValueError("预警设置必须为 JSON 对象")
    path = config_path or DEFAULT_ALERT_CONFIG_PATH
    curr = load_alert_config(path)

    if "browser_notify" in patch:
        curr["browser_notify"] = bool(patch.get("browser_notify"))
    if "sound_enabled" in patch:
        curr["sound_enabled"] = bool(patch.get("sound_enabled"))
    if "cooldown_sec" in patch:
        raw_cd = patch.get("cooldown_sec")
        if isinstance(raw_cd, bool):
            raise ValueError("冷却秒数必须是整数")
        try:
            cd = int(raw_cd)
        except (TypeError, ValueError) as exc:
            raise ValueError("冷却秒数必须是整数") from exc
        if cd < 30 or cd > 86400:
            raise ValueError("冷却时间需在 30 ~ 86400 秒之间")
        curr["cooldown_sec"] = cd
    if "feishu_webhook" in patch:
        curr["feishu_webhook"] = validate_feishu_webhook(patch.get("feishu_webhook"))

    with _CONFIG_LOCK:
        write_json(path, curr)
    return curr


def send_feishu_text(webhook_url: str, text: str, *, timeout: float = 4.0) -> tuple[bool, str | None]:
    """向合法飞书机器人发送纯文本提醒，失败原因自动去敏。"""
    url = validate_feishu_webhook(webhook_url)
    if not url:
        return False, "未配置飞书 Webhook"
    body = json.dumps({"msg_type": "text", "content": {"text": text}}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json; charset=utf-8", "User-Agent": "ashare-ai-quant/1.0"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            status = getattr(resp, "status", 200)
        if status >= 400:
            return False, f"HTTP {status}"
        try:
            parsed = json.loads(raw) if raw else {}
            code = parsed.get("code", parsed.get("StatusCode", 0))
            if code not in (0, None):
                msg = parsed.get("msg") or parsed.get("StatusMessage") or f"飞书返回码 {code}"
                return False, sanitize_error(msg)
        except ValueError:
            pass
        return True, None
    except urllib.error.HTTPError as exc:
        return False, sanitize_error(f"HTTP {exc.code}: {exc.reason}")
    except Exception as exc:
        return False, sanitize_error(exc)


def _format_alert_lines(events: Sequence[Mapping[str, Any]]) -> str:
    now_str = datetime.now(SH_TZ).strftime("%Y-%m-%d %H:%M:%S")
    lines = [f"[A股看盘台 · 持仓预警] {now_str}"]
    for ev in events[:10]:
        scope_label = "模拟仓" if ev.get("scope") == "sim" else "实盘仓"
        kind_label = "临近止盈" if ev.get("kind") == "profit" else "触发防守/预警"
        name = str(ev.get("name") or ev.get("code") or "--")
        code = str(ev.get("code") or "")
        msg = str(ev.get("message") or "").strip()
        lines.append(f"- [{scope_label}·{kind_label}] {name}({code}) {msg}")
    return "\n".join(lines)


def _empty_queue_state() -> dict[str, Any]:
    return {
        "version": 1,
        "updated_at": _now_sh_iso(),
        "items": [],
        "stats": {
            "total_enqueued": 0,
            "total_retried": 0,
            "total_succeeded": 0,
            "total_dropped": 0,
        },
        "last_delivery": {
            "ok": None,
            "at": None,
            "error": None,
            "attempts": 0,
        },
        "recent_failures": [],
    }


def _normalize_key_tuple(raw_key: Any) -> tuple[str, str, str] | None:
    if isinstance(raw_key, (list, tuple)) and len(raw_key) == 3:
        scope = str(raw_key[0] or "positions").strip()[:16]
        code = str(raw_key[1] or "").strip().upper()[:20]
        kind = str(raw_key[2] or "risk").strip()[:16]
        if code:
            return (scope, code, kind)
    return None


def _key_to_label(key: tuple[str, str, str]) -> str:
    return f"{key[0]}:{key[1]}:{key[2]}"


def _load_queue_state_unlocked(queue_path: Path) -> dict[str, Any]:
    state = _empty_queue_state()
    if not queue_path.exists():
        return state
    try:
        raw = json.loads(queue_path.read_text(encoding="utf-8"))
        if not isinstance(raw, Mapping):
            return state
    except Exception:
        return state

    raw_items = raw.get("items")
    cleaned_items: list[dict[str, Any]] = []
    if isinstance(raw_items, list):
        for entry in raw_items[:DEFAULT_MAX_QUEUE_SIZE]:
            if not isinstance(entry, Mapping):
                continue
            item_id = str(entry.get("id") or "").strip()
            text = str(entry.get("text") or "").strip()
            if not item_id or not text:
                continue
            raw_keys = entry.get("keys")
            keys: list[list[str]] = []
            if isinstance(raw_keys, list):
                for rk in raw_keys:
                    kt = _normalize_key_tuple(rk)
                    if kt is not None:
                        keys.append(list(kt))
            try:
                attempts = max(0, int(entry.get("attempts", 0)))
            except (TypeError, ValueError):
                attempts = 0
            try:
                max_retries = max(1, min(20, int(entry.get("max_retries", DEFAULT_MAX_RETRIES))))
            except (TypeError, ValueError):
                max_retries = DEFAULT_MAX_RETRIES
            try:
                next_retry_at = float(entry.get("next_retry_at", 0.0))
            except (TypeError, ValueError):
                next_retry_at = 0.0
            cleaned_items.append(
                {
                    "id": item_id[:64],
                    "destination": str(entry.get("destination") or ""),
                    "keys": keys,
                    "text": text[:4000],
                    "attempts": attempts,
                    "max_retries": max_retries,
                    "next_retry_at": next_retry_at,
                    "created_at": str(entry.get("created_at") or _now_sh_iso()),
                    "updated_at": str(entry.get("updated_at") or _now_sh_iso()),
                    "last_error": sanitize_error(entry.get("last_error")),
                }
            )
    state["items"] = cleaned_items

    raw_stats = raw.get("stats")
    if isinstance(raw_stats, Mapping):
        for field in ("total_enqueued", "total_retried", "total_succeeded", "total_dropped"):
            try:
                state["stats"][field] = max(0, int(raw_stats.get(field, 0)))
            except (TypeError, ValueError):
                state["stats"][field] = 0

    raw_last = raw.get("last_delivery")
    if isinstance(raw_last, Mapping):
        ok_val = raw_last.get("ok")
        state["last_delivery"] = {
            "ok": ok_val if isinstance(ok_val, bool) else None,
            "at": str(raw_last.get("at")) if raw_last.get("at") else None,
            "error": sanitize_error(raw_last.get("error")),
            "attempts": max(0, int(raw_last.get("attempts", 0))) if isinstance(raw_last.get("attempts", 0), int) else 0,
        }

    raw_failures = raw.get("recent_failures")
    if isinstance(raw_failures, list):
        cleaned_failures: list[dict[str, Any]] = []
        for fail in raw_failures[-DEFAULT_RECENT_FAILURES_LIMIT:]:
            if not isinstance(fail, Mapping):
                continue
            cleaned_failures.append(
                {
                    "id": str(fail.get("id") or "")[:64],
                    "keys": [str(k)[:64] for k in (fail.get("keys") or []) if isinstance(k, str)][:20],
                    "attempts": max(0, int(fail.get("attempts", 0))) if isinstance(fail.get("attempts", 0), int) else 0,
                    "dropped_at": str(fail.get("dropped_at") or _now_sh_iso()),
                    "error": sanitize_error(fail.get("error")),
                }
            )
        state["recent_failures"] = cleaned_failures

    state["updated_at"] = str(raw.get("updated_at") or _now_sh_iso())
    return state


def _save_queue_state_unlocked(queue_path: Path, state: dict[str, Any]) -> None:
    state["updated_at"] = _now_sh_iso()
    write_json(queue_path, state)


def _queued_keys_unlocked(state: Mapping[str, Any]) -> set[tuple[str, str, str]]:
    keys: set[tuple[str, str, str]] = set()
    for item in state.get("items") or []:
        if not isinstance(item, Mapping):
            continue
        for rk in item.get("keys") or []:
            kt = _normalize_key_tuple(rk)
            if kt is not None:
                keys.add(kt)
    return keys


def _compute_backoff(retry_index: int, backoff_base: float, backoff_max: float) -> float:
    base = max(0.05, float(backoff_base))
    cap = max(base, float(backoff_max))
    delay = base * (2 ** max(0, retry_index - 1))
    return min(cap, delay)


def _record_delivery_success(
    queue_path: Path,
    keys: Sequence[tuple[str, str, str]],
    *,
    attempts: int,
    remove_item_id: str | None = None,
) -> None:
    now_iso = _now_sh_iso()
    with _QUEUE_LOCK:
        state = _load_queue_state_unlocked(queue_path)
        if remove_item_id is not None:
            state["items"] = [it for it in state["items"] if it.get("id") != remove_item_id]
        elif keys:
            # 手动强制发送成功时，顺带清除已被本次覆盖的同 key 排队项，避免重复补发
            key_set = set(keys)
            kept: list[dict[str, Any]] = []
            for it in state["items"]:
                it_keys = {_normalize_key_tuple(rk) for rk in (it.get("keys") or [])}
                it_keys.discard(None)
                if it_keys and it_keys.issubset(key_set):
                    continue
                kept.append(it)
            state["items"] = kept
        state["stats"]["total_succeeded"] = int(state["stats"].get("total_succeeded", 0)) + 1
        state["last_delivery"] = {
            "ok": True,
            "at": now_iso,
            "error": None,
            "attempts": max(1, int(attempts)),
        }
        _save_queue_state_unlocked(queue_path, state)


def _enqueue_retry_item(
    destination: str,
    queue_path: Path,
    keys: Sequence[tuple[str, str, str]],
    text: str,
    error: str | None,
    *,
    max_retries: int,
    backoff_base: float,
    backoff_max: float,
) -> str | None:
    now_ts = time.time()
    now_iso = _now_sh_iso(now_ts)
    clean_err = sanitize_error(error)
    key_list = [list(k) for k in keys]
    key_set = set(keys)

    with _QUEUE_LOCK:
        state = _load_queue_state_unlocked(queue_path)
        existing_keys = _queued_keys_unlocked(state)
        if key_set and key_set.issubset(existing_keys):
            state["last_delivery"] = {
                "ok": False,
                "at": now_iso,
                "error": clean_err,
                "attempts": 1,
            }
            _save_queue_state_unlocked(queue_path, state)
            return None

        item_id = uuid.uuid4().hex[:12]
        delay = _compute_backoff(1, backoff_base, backoff_max)
        item = {
            "id": item_id,
            "keys": key_list,
            "destination": destination,
            "text": text[:4000],
            "attempts": 1,
            "max_retries": max(1, int(max_retries)),
            "next_retry_at": now_ts + delay,
            "created_at": now_iso,
            "updated_at": now_iso,
            "last_error": clean_err,
        }
        items = state["items"]
        if len(items) >= DEFAULT_MAX_QUEUE_SIZE:
            dropped = items.pop(0)
            state["stats"]["total_dropped"] = int(state["stats"].get("total_dropped", 0)) + 1
            dropped_keys = [
                _key_to_label(kt)
                for rk in (dropped.get("keys") or [])
                if (kt := _normalize_key_tuple(rk)) is not None
            ]
            state["recent_failures"].append(
                {
                    "id": str(dropped.get("id") or "")[:64],
                    "keys": dropped_keys,
                    "attempts": int(dropped.get("attempts", 0)),
                    "dropped_at": now_iso,
                    "error": sanitize_error(dropped.get("last_error") or "队列已满被淘汰"),
                }
            )
            state["recent_failures"] = state["recent_failures"][-DEFAULT_RECENT_FAILURES_LIMIT:]

        items.append(item)
        state["stats"]["total_enqueued"] = int(state["stats"].get("total_enqueued", 0)) + 1
        state["last_delivery"] = {
            "ok": False,
            "at": now_iso,
            "error": clean_err,
            "attempts": 1,
        }
        _save_queue_state_unlocked(queue_path, state)

    _WORKER_WAKE_EVENT.set()
    return item_id


def _process_due_retries_once(
    *,
    config_path: Path | None = None,
    queue_path: Path | None = None,
    backoff_base: float = DEFAULT_RETRY_BACKOFF_BASE,
    backoff_max: float = DEFAULT_RETRY_BACKOFF_MAX,
) -> int:
    """扫描并处理当前已到期的持久化重试任务，返回本次处理的任务数。"""
    q_path = _resolve_queue_path(config_path, queue_path)
    now_ts = time.time()

    due_items: list[dict[str, Any]] = []
    with _QUEUE_LOCK:
        state = _load_queue_state_unlocked(q_path)
        for item in state["items"]:
            item_id = str(item.get("id") or "")
            if not item_id or item_id in _IN_FLIGHT_ITEM_IDS:
                continue
            if float(item.get("next_retry_at", 0.0)) <= now_ts:
                due_items.append(dict(item))

    if not due_items:
        return 0

    processed = 0
    for item in due_items:
        item_id = str(item["id"])
        with _QUEUE_LOCK:
            if item_id in _IN_FLIGHT_ITEM_IDS:
                continue
            current = _load_queue_state_unlocked(q_path)["items"]
            if not any(i["id"] == item_id and i["next_retry_at"] <= now_ts for i in current):
                continue
            _IN_FLIGHT_ITEM_IDS.add(item_id)
        keys = [
            kt
            for rk in (item.get("keys") or [])
            if (kt := _normalize_key_tuple(rk)) is not None
        ]
        try:
            with _DISPATCH_LOCK:
                for k in keys:
                    _IN_FLIGHT_KEYS.add(k)

            cfg = load_alert_config(config_path)
            hook = str(cfg.get("feishu_webhook") or "")
            attempts_before = max(1, int(item.get("attempts", 1)))
            max_retries = max(1, int(item.get("max_retries", DEFAULT_MAX_RETRIES)))
            attempt_no = attempts_before + 1

            if not hook or item.get("destination") != hashlib.sha256(hook.encode()).hexdigest():
                ok, err = False, "飞书接收地址缺失或已修改，停止重试"
                exhausted = True
            else:
                try:
                    ok, err = send_feishu_text(hook, str(item.get("text") or ""))
                except Exception as exc:
                    ok, err = False, sanitize_error(exc)
                # 首次投递失败记 attempts=1；最多再自动重试 max_retries 次（总尝试 1 + max_retries 次）
                exhausted = (attempt_no - 1) >= max_retries

            processed += 1
            if ok:
                # 只有在真正投递成功后才写入冷却
                with _DISPATCH_LOCK:
                    now_mono = time.monotonic()
                    for k in keys:
                        _LAST_DISPATCH[k] = now_mono
                with _QUEUE_LOCK:
                    state = _load_queue_state_unlocked(q_path)
                    state["items"] = [it for it in state["items"] if it.get("id") != item_id]
                    state["stats"]["total_retried"] = int(state["stats"].get("total_retried", 0)) + 1
                    state["stats"]["total_succeeded"] = int(state["stats"].get("total_succeeded", 0)) + 1
                    state["last_delivery"] = {
                        "ok": True,
                        "at": _now_sh_iso(),
                        "error": None,
                        "attempts": attempt_no,
                    }
                    _save_queue_state_unlocked(q_path, state)
            else:
                clean_err = sanitize_error(err)
                now_after = time.time()
                now_iso = _now_sh_iso(now_after)
                with _QUEUE_LOCK:
                    state = _load_queue_state_unlocked(q_path)
                    state["stats"]["total_retried"] = int(state["stats"].get("total_retried", 0)) + 1
                    state["last_delivery"] = {
                        "ok": False,
                        "at": now_iso,
                        "error": clean_err,
                        "attempts": attempt_no,
                    }
                    if exhausted:
                        state["items"] = [it for it in state["items"] if it.get("id") != item_id]
                        state["stats"]["total_dropped"] = int(state["stats"].get("total_dropped", 0)) + 1
                        state["recent_failures"].append(
                            {
                                "id": item_id,
                                "keys": [_key_to_label(k) for k in keys],
                                "attempts": attempt_no,
                                "dropped_at": now_iso,
                                "error": clean_err,
                            }
                        )
                        state["recent_failures"] = state["recent_failures"][-DEFAULT_RECENT_FAILURES_LIMIT:]
                    else:
                        delay = _compute_backoff(attempt_no, backoff_base, backoff_max)
                        for it in state["items"]:
                            if it.get("id") == item_id:
                                it["attempts"] = attempt_no
                                it["next_retry_at"] = now_after + delay
                                it["updated_at"] = now_iso
                                it["last_error"] = clean_err
                                break
                    _save_queue_state_unlocked(q_path, state)
        finally:
            with _DISPATCH_LOCK:
                for k in keys:
                    _IN_FLIGHT_KEYS.discard(k)
            with _QUEUE_LOCK:
                _IN_FLIGHT_ITEM_IDS.discard(item_id)

    return processed


def _next_wait_seconds(queue_path: Path, poll_interval: float) -> float:
    base_wait = max(0.05, float(poll_interval))
    with _QUEUE_LOCK:
        state = _load_queue_state_unlocked(queue_path)
        items = state.get("items") or []
        if not items:
            return base_wait
        soonest = min(float(it.get("next_retry_at", 0.0)) for it in items)
    delta = soonest - time.time()
    if delta <= 0:
        return 0.0
    return min(base_wait, delta)


def _retry_worker_loop() -> None:
    while not _WORKER_STOP_EVENT.is_set():
        opts = dict(_WORKER_OPTIONS)
        cfg_path = opts.get("config_path")
        q_path = _resolve_queue_path(cfg_path, opts.get("queue_path"))
        try:
            _process_due_retries_once(
                config_path=cfg_path,
                queue_path=q_path,
                backoff_base=float(opts.get("backoff_base", DEFAULT_RETRY_BACKOFF_BASE)),
                backoff_max=float(opts.get("backoff_max", DEFAULT_RETRY_BACKOFF_MAX)),
            )
            wait_sec = max(.1, _next_wait_seconds(q_path, float(opts.get("poll_interval", 1.0))))
        except Exception:
            wait_sec = 2.0
        if wait_sec > 0:
            _WORKER_WAKE_EVENT.wait(timeout=wait_sec)
        _WORKER_WAKE_EVENT.clear()


def start_retry_worker(
    *,
    config_path: Path | None = None,
    queue_path: Path | None = None,
    poll_interval: float = 1.0,
    backoff_base: float = DEFAULT_RETRY_BACKOFF_BASE,
    backoff_max: float = DEFAULT_RETRY_BACKOFF_MAX,
    max_retries: int = DEFAULT_MAX_RETRIES,
) -> threading.Thread:
    """启动单例后台飞书重试线程，并自动从持久化队列恢复未完成任务。"""
    global _WORKER_THREAD
    resolved_q = _resolve_queue_path(config_path, queue_path)

    with _WORKER_LOCK:
        _WORKER_OPTIONS["config_path"] = config_path
        _WORKER_OPTIONS["queue_path"] = resolved_q
        _WORKER_OPTIONS["poll_interval"] = max(0.05, float(poll_interval))
        _WORKER_OPTIONS["backoff_base"] = max(0.05, float(backoff_base))
        _WORKER_OPTIONS["backoff_max"] = max(_WORKER_OPTIONS["backoff_base"], float(backoff_max))
        _WORKER_OPTIONS["max_retries"] = max(1, int(max_retries))

        # 预加载持久化队列以完成重启恢复检查
        with _QUEUE_LOCK:
            _load_queue_state_unlocked(resolved_q)

        if _WORKER_THREAD is not None and _WORKER_THREAD.is_alive():
            _WORKER_WAKE_EVENT.set()
            return _WORKER_THREAD

        _WORKER_STOP_EVENT.clear()
        _WORKER_WAKE_EVENT.set()
        worker = threading.Thread(
            target=_retry_worker_loop,
            name="feishu-alert-retry-worker",
            daemon=True,
        )
        worker.start()
        _WORKER_THREAD = worker
        return worker


def stop_retry_worker(timeout: float = 2.0) -> None:
    """停止单例后台重试线程（主要用于优雅退出或单元测试清理）。"""
    global _WORKER_THREAD
    with _WORKER_LOCK:
        worker = _WORKER_THREAD
        _WORKER_STOP_EVENT.set()
        _WORKER_WAKE_EVENT.set()
    if worker is not None and worker.is_alive():
        worker.join(timeout=timeout)
    with _WORKER_LOCK:
        if _WORKER_THREAD is worker and (worker is None or not worker.is_alive()):
            _WORKER_THREAD = None


def delivery_status(
    *,
    config_path: Path | None = None,
    queue_path: Path | None = None,
) -> dict[str, Any]:
    """返回去敏后的飞书投递与后台重试队列状态，适合直接暴露给监控或状态接口。"""
    q_path = _resolve_queue_path(config_path, queue_path)
    with _WORKER_LOCK:
        worker_running = bool(_WORKER_THREAD is not None and _WORKER_THREAD.is_alive())
        max_retries = int(_WORKER_OPTIONS.get("max_retries", DEFAULT_MAX_RETRIES))

    with _QUEUE_LOCK:
        state = _load_queue_state_unlocked(q_path)
        in_flight_items = len(_IN_FLIGHT_ITEM_IDS)

    with _DISPATCH_LOCK:
        in_flight_keys = len(_IN_FLIGHT_KEYS)

    items = state.get("items") or []
    next_ts: float | None = None
    pending_items: list[dict[str, Any]] = []
    for it in items:
        retry_ts = float(it.get("next_retry_at", 0.0))
        if next_ts is None or retry_ts < next_ts:
            next_ts = retry_ts
        labels = [
            _key_to_label(kt)
            for rk in (it.get("keys") or [])
            if (kt := _normalize_key_tuple(rk)) is not None
        ]
        pending_items.append(
            {
                "id": str(it.get("id") or ""),
                "keys": labels,
                "attempts": int(it.get("attempts", 0)),
                "max_retries": int(it.get("max_retries", max_retries)),
                "next_retry_at": _now_sh_iso(retry_ts) if retry_ts > 0 else _now_sh_iso(),
                "last_error": sanitize_error(it.get("last_error")),
            }
        )

    last_delivery = state.get("last_delivery") or {}
    recent_failures = [
        {
            "id": str(f.get("id") or ""),
            "keys": list(f.get("keys") or []),
            "attempts": int(f.get("attempts", 0)),
            "dropped_at": str(f.get("dropped_at") or ""),
            "error": sanitize_error(f.get("error")),
        }
        for f in (state.get("recent_failures") or [])
    ]

    return {
        "worker_running": worker_running,
        "pending_count": len(pending_items),
        "in_flight_count": max(in_flight_items, in_flight_keys),
        "max_retries": max_retries,
        "next_retry_at": _now_sh_iso(next_ts) if next_ts is not None else None,
        "stats": {
            "total_enqueued": int(state["stats"].get("total_enqueued", 0)),
            "total_retried": int(state["stats"].get("total_retried", 0)),
            "total_succeeded": int(state["stats"].get("total_succeeded", 0)),
            "total_dropped": int(state["stats"].get("total_dropped", 0)),
        },
        "last_delivery": {
            "ok": last_delivery.get("ok") if isinstance(last_delivery.get("ok"), bool) else None,
            "at": last_delivery.get("at"),
            "error": sanitize_error(last_delivery.get("error")),
            "attempts": int(last_delivery.get("attempts", 0)),
        },
        "pending_items": pending_items,
        "recent_failures": recent_failures,
    }


def dispatch_alert_events(
    events: Sequence[Mapping[str, Any]],
    *,
    force: bool = False,
    config_path: Path | None = None,
    queue_path: Path | None = None,
    max_retries: int | None = None,
    backoff_base: float | None = None,
    backoff_max: float | None = None,
) -> dict[str, Any]:
    """按股票与事件类型去重冷却后推送飞书提醒；失败自动入队重试，成功后才冷却。"""
    if not isinstance(events, Sequence) or isinstance(events, (str, bytes)):
        raise ValueError("events 必须为列表")

    cfg = load_alert_config(config_path)
    q_path = _resolve_queue_path(config_path, queue_path)
    cooldown = int(cfg.get("cooldown_sec", 300))
    now_mono = time.monotonic()

    to_send: list[dict[str, Any]] = []
    claimed_keys: list[tuple[str, str, str]] = []
    seen_in_batch: set[tuple[str, str, str]] = set()
    skipped = 0

    with _QUEUE_LOCK, _DISPATCH_LOCK:
        queued_keys = _queued_keys_unlocked(_load_queue_state_unlocked(q_path))
        for raw in events[:20]:
            if not isinstance(raw, Mapping):
                continue
            scope = str(raw.get("scope") or "positions").strip()[:16]
            code = str(raw.get("code") or "").strip().upper()[:20]
            kind = str(raw.get("kind") or "risk").strip()[:16]
            if not code:
                continue
            key = (scope, code, kind)
            if key in seen_in_batch:
                skipped += 1
                continue
            if key in _IN_FLIGHT_KEYS:
                skipped += 1
                continue
            last_ts = _LAST_DISPATCH.get(key)
            if not force and last_ts is not None and (now_mono - last_ts) < cooldown:
                skipped += 1
                continue
            if not force and key in queued_keys:
                skipped += 1
                continue

            seen_in_batch.add(key)
            _IN_FLIGHT_KEYS.add(key)
            claimed_keys.append(key)
            to_send.append(
                {
                    "scope": scope,
                    "code": code,
                    "kind": kind,
                    "name": str(raw.get("name") or code)[:32],
                    "message": str(raw.get("message") or "")[:200],
                }
            )

    if not to_send:
        return {"sent": 0, "skipped": skipped, "feishu_ok": None, "error": None, "queued": False}

    hook = str(cfg.get("feishu_webhook") or "")
    if not hook:
        with _DISPATCH_LOCK:
            done_mono = time.monotonic()
            for k in claimed_keys:
                _LAST_DISPATCH[k] = done_mono
                _IN_FLIGHT_KEYS.discard(k)
        return {"sent": len(to_send), "skipped": skipped, "feishu_ok": None, "error": None, "queued": False}

    text = _format_alert_lines(to_send)
    eff_max_retries = int(
        max_retries if max_retries is not None else _WORKER_OPTIONS.get("max_retries", DEFAULT_MAX_RETRIES)
    )
    eff_backoff_base = float(
        backoff_base if backoff_base is not None else _WORKER_OPTIONS.get("backoff_base", DEFAULT_RETRY_BACKOFF_BASE)
    )
    eff_backoff_max = float(
        backoff_max if backoff_max is not None else _WORKER_OPTIONS.get("backoff_max", DEFAULT_RETRY_BACKOFF_MAX)
    )

    try:
        ok, err = send_feishu_text(hook, text)
    except Exception as exc:
        ok, err = False, sanitize_error(exc)

    clean_err = sanitize_error(err)
    queued = False
    retry_id: str | None = None

    if ok:
        with _DISPATCH_LOCK:
            done_mono = time.monotonic()
            for k in claimed_keys:
                _LAST_DISPATCH[k] = done_mono
                _IN_FLIGHT_KEYS.discard(k)
        _record_delivery_success(q_path, claimed_keys, attempts=1)
        return {
            "sent": len(to_send),
            "skipped": skipped,
            "feishu_ok": True,
            "error": None,
            "queued": False,
        }

    # 投递失败：不写入冷却；先落盘入队再释放 in-flight，避免并发空窗期重复入队
    try:
        retry_id = _enqueue_retry_item(
            hashlib.sha256(hook.encode()).hexdigest(),
            q_path,
            claimed_keys,
            text,
            clean_err,
            max_retries=eff_max_retries,
            backoff_base=eff_backoff_base,
            backoff_max=eff_backoff_max,
        )
        queued = retry_id is not None
    finally:
        with _DISPATCH_LOCK:
            for k in claimed_keys:
                _IN_FLIGHT_KEYS.discard(k)

    return {
        "sent": len(to_send),
        "skipped": skipped,
        "feishu_ok": False,
        "error": clean_err,
        "queued": queued,
        "retry_id": retry_id,
    }
