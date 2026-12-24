"""本地隐私安全的使用热度埋点模块（仅依赖 Python 标准库）。

特点：
- 仅记录页面/功能枚举与停留时长，绝不记录股票持仓、金额、搜索关键词或个人输入；
- 数据落盘到 dashboard/.sim-portfolio/usage_events.jsonl（已加入 .gitignore，不进 Git）；
- 自动限制文件行数，避免长期运行无限膨胀。
"""

from __future__ import annotations

import json
import re
import threading
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

SH_TZ = timezone(timedelta(hours=8))
DEFAULT_LOG_PATH = Path(__file__).resolve().parent / ".sim-portfolio" / "usage_events.jsonl"
ALLOWED_EVENTS = frozenset(("tab_view", "tab_leave", "action", "subtab"))
TARGET_RE = re.compile(r"^[a-zA-Z0-9:_.-]{1,64}$")
MAX_BATCH = 30
MAX_LINES = 15000
TRIM_TO_LINES = 10000
MAX_DURATION_MS = 3_600_000

_LOCK = threading.Lock()


def _sanitize_label(raw: Any) -> str:
    text = " ".join(str(raw or "").split())
    return text[:40]


def _trim_if_needed(path: Path) -> None:
    try:
        lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return
    if len(lines) <= MAX_LINES:
        return
    kept = lines[-TRIM_TO_LINES:]
    tmp = path.with_suffix(".tmp")
    tmp.write_text("\n".join(kept) + "\n", encoding="utf-8")
    tmp.replace(path)


def record_events(
    events: Sequence[Mapping[str, Any]],
    *,
    log_path: Path | None = None,
    now_ts: int | None = None,
) -> dict[str, int]:
    """校验并追加一批埋点事件到本地 JSONL。"""
    if not isinstance(events, Sequence) or isinstance(events, (str, bytes)):
        raise ValueError("events 必须为列表")

    path = log_path or DEFAULT_LOG_PATH
    ts = int(now_ts if now_ts is not None else time.time())
    day_str = datetime.fromtimestamp(ts, SH_TZ).strftime("%Y-%m-%d")

    records: list[str] = []
    for raw in events[:MAX_BATCH]:
        if not isinstance(raw, Mapping):
            continue
        ev = str(raw.get("event") or "").strip()
        target = str(raw.get("target") or "").strip()
        if ev not in ALLOWED_EVENTS or not TARGET_RE.match(target):
            continue
        label = _sanitize_label(raw.get("label") or target)
        dur_raw = raw.get("duration_ms")
        duration_ms: int | None = None
        if isinstance(dur_raw, (int, float)) and not isinstance(dur_raw, bool):
            val = int(dur_raw)
            if val >= 0:
                duration_ms = min(MAX_DURATION_MS, val)
        entry: dict[str, Any] = {
            "ts": ts,
            "day": day_str,
            "event": ev,
            "target": target,
            "label": label,
        }
        if duration_ms is not None:
            entry["duration_ms"] = duration_ms
        records.append(json.dumps(entry, ensure_ascii=False))

    if not records:
        return {"accepted": 0}

    with _LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            for line in records:
                fh.write(line + "\n")
        _trim_if_needed(path)

    return {"accepted": len(records)}


def summarize_usage(
    *,
    days: int = 7,
    log_path: Path | None = None,
    now_ts: int | None = None,
) -> dict[str, Any]:
    """按时间范围聚合页面访问次数、停留时长与高频功能排行。"""
    try:
        req_days = int(days)
    except (TypeError, ValueError):
        req_days = 7
    if req_days not in (0, 1, 7, 30):
        req_days = 7

    path = log_path or DEFAULT_LOG_PATH
    now_dt = datetime.fromtimestamp(int(now_ts if now_ts is not None else time.time()), SH_TZ)
    cutoff_day: str | None = None
    if req_days > 0:
        cutoff_day = (now_dt.date() - timedelta(days=req_days - 1)).isoformat()

    tab_views: Counter[str] = Counter()
    tab_dur_ms: defaultdict[str, int] = defaultdict(int)
    action_counts: Counter[str] = Counter()
    labels: dict[str, str] = {}
    daily_counts: Counter[str] = Counter()
    active_days_set: set[str] = set()
    total_events = 0

    with _LOCK:
        if path.exists():
            try:
                raw_lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
            except OSError:
                raw_lines = []
        else:
            raw_lines = []

    for line in raw_lines:
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, Mapping):
            continue
        day = str(row.get("day") or "")
        if cutoff_day and day < cutoff_day:
            continue
        ev = str(row.get("event") or "")
        target = str(row.get("target") or "")
        if not ev or not target:
            continue
        lbl = _sanitize_label(row.get("label") or target)
        if lbl:
            labels[target] = lbl
        total_events += 1
        if day:
            active_days_set.add(day)
            daily_counts[day] += 1

        if ev == "tab_view":
            tab_views[target] += 1
        elif ev == "tab_leave":
            dur = row.get("duration_ms")
            if isinstance(dur, (int, float)) and not isinstance(dur, bool) and dur > 0:
                tab_dur_ms[target] += int(min(MAX_DURATION_MS, dur))
        elif ev in ("action", "subtab"):
            action_counts[target] += 1

    all_tabs = set(tab_views.keys()) | set(tab_dur_ms.keys())
    total_views = max(1, sum(tab_views.values()))
    top_tabs = []
    for t in all_tabs:
        v = tab_views.get(t, 0)
        sec = round(tab_dur_ms.get(t, 0) / 1000.0, 1)
        top_tabs.append(
            {
                "target": t,
                "label": labels.get(t, t),
                "views": v,
                "duration_sec": sec,
                "pct": round(100.0 * v / total_views, 1),
            }
        )
    top_tabs.sort(key=lambda x: (-x["views"], -x["duration_sec"], x["target"]))

    total_actions = max(1, sum(action_counts.values()))
    top_actions = []
    for target, cnt in action_counts.most_common(15):
        top_actions.append(
            {
                "target": target,
                "label": labels.get(target, target),
                "count": cnt,
                "pct": round(100.0 * cnt / total_actions, 1),
            }
        )

    daily_trend = []
    if req_days > 0:
        for i in range(req_days - 1, -1, -1):
            d_str = (now_dt.date() - timedelta(days=i)).isoformat()
            daily_trend.append({"day": d_str, "events": daily_counts.get(d_str, 0)})
    else:
        for d_str in sorted(daily_counts.keys())[-30:]:
            daily_trend.append({"day": d_str, "events": daily_counts[d_str]})

    return {
        "days": req_days,
        "total_events": total_events,
        "active_days": len(active_days_set),
        "top_tabs": top_tabs,
        "top_actions": top_actions,
        "daily_trend": daily_trend,
        "generated_at": now_dt.strftime("%Y-%m-%d %H:%M:%S"),
    }


def clear_usage(*, log_path: Path | None = None) -> dict[str, bool]:
    """清空本地埋点日志。"""
    path = log_path or DEFAULT_LOG_PATH
    with _LOCK:
        if path.exists():
            try:
                path.unlink()
            except OSError:
                path.write_text("", encoding="utf-8")
    return {"cleared": True}
