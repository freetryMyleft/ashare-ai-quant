"""交易日定时日报与竞价异动调度器（纯标准库，零额外依赖）。

借鉴 APScheduler 的任务注册与防重触发思路，复用 `market_session` 的上海时间与交易日判定：
- 仅在确认的交易日（preopen / open / break / after）触发定时任务；
- 每个 `(date, job_name)` 每天最多自动触发一次，避免重复推送；
- 所有任务异常安全捕获，内存记录 `last_run` / `last_error`，不拖垮主服务；
- 配置文件持久化于 `dashboard/.sim-portfolio/scheduler_settings.json`（已 gitignore）。
"""

from __future__ import annotations

import json
import re
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Mapping

if __package__:
    from .market_session import SH
    from .pick_feed import write_json
else:
    from market_session import SH
    from pick_feed import write_json

DEFAULT_CONFIG_PATH = (
    Path(__file__).resolve().parent / ".sim-portfolio" / "scheduler_settings.json"
)
DEFAULT_POLL_INTERVAL = 20.0
DEFAULT_MISFIRE_GRACE_MINUTES = 5
JOB_NAMES: tuple[str, ...] = ("auction", "close_brief", "kronos_holdings")
TRADING_SESSION_STATES = frozenset({"preopen", "open", "break", "after"})

_HHMM_RE = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d")
_BOOL_KEYS: tuple[str, ...] = (
    "enabled",
    "auction_enabled",
    "close_brief_enabled",
    "kronos_holdings_enabled",
)
_TIME_KEYS: tuple[str, ...] = (
    "auction_time",
    "close_brief_time",
    "kronos_holdings_time",
)
_CONFIG_LOCK = threading.Lock()
_MAX_ERROR_LEN = 300
_DEDUP_KEEP_DAYS = 7

DEFAULT_CONFIG: dict[str, Any] = {
    "enabled": False,
    "auction_enabled": True,
    "auction_time": "09:26",
    "close_brief_enabled": True,
    "close_brief_time": "15:05",
    "kronos_holdings_enabled": True,
    "kronos_holdings_time": "15:10",
}


def _default_config() -> dict[str, Any]:
    return dict(DEFAULT_CONFIG)


def _resolve_path(path: str | Path | None) -> Path:
    return Path(path) if path is not None else DEFAULT_CONFIG_PATH


def validate_hhmm(value: Any, *, field_name: str = "time") -> str:
    """严格校验 24 小时制 `HH:MM` 时间格式，拒绝缺零、秒数、越界或空白字符。"""
    if not isinstance(value, str) or _HHMM_RE.fullmatch(value) is None:
        raise ValueError(f"{field_name} 必须是严格的 HH:MM 格式（00:00 ~ 23:59）")
    return value


def _hhmm_to_minutes(hhmm: str) -> int:
    hour, minute = hhmm.split(":")
    return int(hour) * 60 + int(minute)


def _normalize_now(now: datetime | None) -> datetime:
    if now is None:
        return datetime.now(SH)
    if now.tzinfo is None:
        return now.replace(tzinfo=SH)
    return now.astimezone(SH)


def _format_error(exc: BaseException) -> str:
    text = f"{type(exc).__name__}: {exc}".strip()
    if len(text) > _MAX_ERROR_LEN:
        return text[: _MAX_ERROR_LEN - 3] + "..."
    return text


def _load_config_unlocked(path: Path) -> dict[str, Any]:
    cfg = _default_config()
    if not path.exists():
        return cfg
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return cfg
    if not isinstance(raw, Mapping):
        return cfg
    for key in _BOOL_KEYS:
        val = raw.get(key)
        if isinstance(val, bool):
            cfg[key] = val
    for key in _TIME_KEYS:
        val = raw.get(key)
        if isinstance(val, str) and _HHMM_RE.fullmatch(val) is not None:
            cfg[key] = val
    return cfg


def load_config(path: str | Path | None = None) -> dict[str, Any]:
    """读取调度器配置；文件缺失或损坏时安全回退到默认值。"""
    target = _resolve_path(path)
    with _CONFIG_LOCK:
        return _load_config_unlocked(target)


def save_config(
    patch: Mapping[str, Any], path: str | Path | None = None
) -> dict[str, Any]:
    """校验并原子写入调度器配置补丁，仅更新允许的字段。"""
    if not isinstance(patch, Mapping):
        raise ValueError("调度器配置必须为 JSON 对象")
    target = _resolve_path(path)
    with _CONFIG_LOCK:
        curr = _load_config_unlocked(target)
        for key in _BOOL_KEYS:
            if key in patch:
                val = patch[key]
                if not isinstance(val, bool):
                    raise ValueError(f"{key} 必须是布尔值")
                curr[key] = val
        for key in _TIME_KEYS:
            if key in patch:
                curr[key] = validate_hhmm(patch[key], field_name=key)
        write_json(target, curr)
        return dict(curr)


class BriefScheduler:
    """轻量级交易日定时任务调度器（后台守护线程每 20 秒轮询一次）。"""

    def __init__(
        self,
        config_path: str | Path | None = None,
        session_fn: Callable[[datetime], str] | None = None,
        on_auction: Callable[[], Any] | None = None,
        on_close_brief: Callable[[], Any] | None = None,
        on_kronos_holdings: Callable[[], Any] | None = None,
        *,
        poll_interval: float = DEFAULT_POLL_INTERVAL,
        misfire_grace_minutes: int = DEFAULT_MISFIRE_GRACE_MINUTES,
    ) -> None:
        if isinstance(poll_interval, bool) or poll_interval <= 0:
            raise ValueError("poll_interval 必须大于 0")
        if (
            isinstance(misfire_grace_minutes, bool)
            or not isinstance(misfire_grace_minutes, int)
            or misfire_grace_minutes < 0
        ):
            raise ValueError("misfire_grace_minutes 必须是非负整数")

        self.config_path = _resolve_path(config_path)
        self._session_fn = session_fn
        self._callbacks: dict[str, Callable[[], Any] | None] = {
            "auction": on_auction,
            "close_brief": on_close_brief,
            "kronos_holdings": on_kronos_holdings,
        }
        self._poll_interval = float(poll_interval)
        self._misfire_grace_minutes = misfire_grace_minutes

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

        self._fired_keys: set[tuple[str, str]] = set()
        self._last_tick_at: str | None = None
        self._last_session: str | None = None
        self._last_run: dict[str, str | None] = {name: None for name in JOB_NAMES}
        self._last_error: dict[str, str | None] = {name: None for name in JOB_NAMES}

    def start(self) -> None:
        """启动后台守护轮询线程（幂等）。"""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            thread = threading.Thread(
                target=self._run_loop,
                name="brief-scheduler",
                daemon=True,
            )
            self._thread = thread
            thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        """停止后台轮询线程并等待退出（幂等）。"""
        with self._lock:
            thread = self._thread
            self._stop_event.set()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=timeout)
        with self._lock:
            if self._thread is thread and (thread is None or not thread.is_alive()):
                self._thread = None

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.tick_once()
            except Exception:
                # 防止单轮异常导致后台线程意外终止
                pass
            self._stop_event.wait(self._poll_interval)

    def _safe_session(self, now_sh: datetime) -> str:
        if self._session_fn is None:
            return "unknown"
        try:
            state = self._session_fn(now_sh)
            return str(state) if state else "unknown"
        except Exception:
            return "unknown"

    def _prune_fired_keys_unlocked(self, now_sh: datetime) -> None:
        cutoff = (now_sh.date() - timedelta(days=_DEDUP_KEEP_DAYS)).isoformat()
        stale = [key for key in self._fired_keys if key[0] < cutoff]
        for key in stale:
            self._fired_keys.discard(key)

    def _execute_job(
        self, job_name: str, ran_at: str, *, manual: bool
    ) -> dict[str, Any]:
        callback = self._callbacks.get(job_name)
        if callback is None:
            err = f"未配置任务回调: {job_name}"
            with self._lock:
                self._last_run[job_name] = ran_at
                self._last_error[job_name] = err
            return {
                "ok": False,
                "job": job_name,
                "ran_at": ran_at,
                "result": None,
                "error": err,
                "manual": manual,
            }

        try:
            result = callback()
            with self._lock:
                self._last_run[job_name] = ran_at
                self._last_error[job_name] = None
            return {
                "ok": True,
                "job": job_name,
                "ran_at": ran_at,
                "result": result,
                "error": None,
                "manual": manual,
            }
        except Exception as exc:
            err = _format_error(exc)
            with self._lock:
                self._last_run[job_name] = ran_at
                self._last_error[job_name] = err
            return {
                "ok": False,
                "job": job_name,
                "ran_at": ran_at,
                "result": None,
                "error": err,
                "manual": manual,
            }

    def tick_once(self, now: datetime | None = None) -> dict[str, Any]:
        """执行单轮调度检查，支持传入确定性时间 `now` 以便单元测试。"""
        now_sh = _normalize_now(now)
        date_str = now_sh.date().isoformat()
        ran_at = now_sh.isoformat(timespec="seconds")
        config = load_config(self.config_path)

        with self._lock:
            self._last_tick_at = ran_at
            self._prune_fired_keys_unlocked(now_sh)

        if not config["enabled"]:
            return {
                "now": ran_at,
                "date": date_str,
                "enabled": False,
                "session": None,
                "ran": [],
                "skipped_reason": "disabled",
            }

        session_state = self._safe_session(now_sh)
        with self._lock:
            self._last_session = session_state

        if session_state not in TRADING_SESSION_STATES:
            return {
                "now": ran_at,
                "date": date_str,
                "enabled": True,
                "session": session_state,
                "ran": [],
                "skipped_reason": f"non_trading_session:{session_state}",
            }

        now_minutes = now_sh.hour * 60 + now_sh.minute
        due_jobs: list[str] = []
        for job_name in JOB_NAMES:
            if not config[f"{job_name}_enabled"]:
                continue
            target_minutes = _hhmm_to_minutes(config[f"{job_name}_time"])
            delta = now_minutes - target_minutes
            if not (0 <= delta <= self._misfire_grace_minutes):
                continue
            dedup_key = (date_str, job_name)
            with self._lock:
                if dedup_key in self._fired_keys:
                    continue
                self._fired_keys.add(dedup_key)
            due_jobs.append(job_name)

        ran_results = [
            self._execute_job(job_name, ran_at, manual=False) for job_name in due_jobs
        ]
        return {
            "now": ran_at,
            "date": date_str,
            "enabled": True,
            "session": session_state,
            "ran": ran_results,
            "skipped_reason": None,
        }

    def trigger_job(self, job_name: str) -> dict[str, Any]:
        """手动立即触发指定任务；不占自动调度的每日去重额度。"""
        if job_name not in JOB_NAMES:
            raise ValueError(f"未知任务名: {job_name!r}，可选值为 {JOB_NAMES}")
        ran_at = datetime.now(SH).isoformat(timespec="seconds")
        return self._execute_job(job_name, ran_at, manual=True)

    def status(self) -> dict[str, Any]:
        """返回调度器当前运行状态、配置与各任务最近执行记录。"""
        today = datetime.now(SH).date().isoformat()
        with self._lock:
            running = self._thread is not None and self._thread.is_alive()
            fired_today = sorted(
                job for day, job in self._fired_keys if day == today
            )
            snapshot = {
                "running": running,
                "poll_interval": self._poll_interval,
                "misfire_grace_minutes": self._misfire_grace_minutes,
                "config_path": str(self.config_path),
                "last_tick_at": self._last_tick_at,
                "last_session": self._last_session,
                "last_run": dict(self._last_run),
                "last_error": dict(self._last_error),
                "fired_today": fired_today,
            }
        snapshot["config"] = load_config(self.config_path)
        return snapshot
