"""本地轻量分析数仓模块（DuckDB 优先，未安装时自动回退至标准库 SQLite WAL）。

设计目标：
- 默认数据库落盘在已忽略的 dashboard/.sim-portfolio/ 下：
  - 已安装 duckdb：warehouse.duckdb
  - 未安装 duckdb：warehouse.db（启用 WAL 模式）
- 幂等同步本地 JSON/JSONL 数据至 4 张核心表：
  sim_positions、sim_trades、daily_picks、usage_events
- 提供严格只读 SQL 守卫：仅允许单条 SELECT / WITH 查询，
  拒绝多语句分号与任何写/元命令关键字，并强制限制返回行数。
"""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import threading
import time
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Mapping, Sequence

try:
    import duckdb as _duckdb  # type: ignore[import-not-found]
except ImportError:
    _duckdb = None

SH_TZ = timezone(timedelta(hours=8))
BASE_DIR = Path(__file__).resolve().parent
DEFAULT_STORE_DIR = BASE_DIR / ".sim-portfolio"
DEFAULT_SIM_ACCOUNT_PATH = DEFAULT_STORE_DIR / "account.json"
DEFAULT_PICKS_DIR = BASE_DIR / ".daily-picks"
DEFAULT_USAGE_LOG_PATH = DEFAULT_STORE_DIR / "usage_events.jsonl"

TABLE_NAMES = ("sim_positions", "sim_trades", "daily_picks", "usage_events")

MAX_SQL_LENGTH = 8000
DEFAULT_QUERY_LIMIT = 100
MAX_QUERY_LIMIT = 1000

_FORBIDDEN_KEYWORDS = frozenset(
    {
        "INSERT",
        "UPDATE",
        "DELETE",
        "DROP",
        "ALTER",
        "ATTACH",
        "DETACH",
        "COPY",
        "PRAGMA",
        "CREATE",
        "REPLACE",
        "TRUNCATE",
        "MERGE",
        "UPSERT",
        "VACUUM",
        "REINDEX",
        "ANALYZE",
        "EXPORT",
        "IMPORT",
        "LOAD",
        "INSTALL",
        "CALL",
        "EXEC",
        "EXECUTE",
        "BEGIN",
        "COMMIT",
        "ROLLBACK",
        "SAVEPOINT",
        "RELEASE",
        "GRANT",
        "REVOKE",
        "SET",
        "USE",
        "CHECKPOINT",
    }
)

PRESET_QUERIES: tuple[dict[str, str], ...] = (
    {
        "id": "pnl_by_strategy",
        "label": "按策略统计已平仓盈亏",
        "sql": (
            "SELECT COALESCE(NULLIF(strategy, ''), '未分类') AS strategy, "
            "COUNT(*) AS sell_trades, "
            "SUM(CASE WHEN realized_pnl > 0 THEN 1 ELSE 0 END) AS win_trades, "
            "ROUND(SUM(realized_pnl), 2) AS total_pnl, "
            "ROUND(AVG(realized_pnl), 2) AS avg_pnl, "
            "ROUND(SUM(total_fee), 2) AS total_fee "
            "FROM sim_trades "
            "WHERE side = 'sell' AND realized_pnl IS NOT NULL "
            "GROUP BY COALESCE(NULLIF(strategy, ''), '未分类') "
            "ORDER BY total_pnl DESC"
        ),
    },
    {
        "id": "daily_trade_summary",
        "label": "每日成交额与净盈亏汇总",
        "sql": (
            "SELECT date, "
            "COUNT(*) AS trades, "
            "SUM(CASE WHEN side = 'buy' THEN 1 ELSE 0 END) AS buys, "
            "SUM(CASE WHEN side = 'sell' THEN 1 ELSE 0 END) AS sells, "
            "ROUND(SUM(gross), 2) AS gross_amount, "
            "ROUND(SUM(total_fee), 2) AS total_fee, "
            "ROUND(SUM(COALESCE(realized_pnl, 0)), 2) AS realized_pnl "
            "FROM sim_trades "
            "GROUP BY date "
            "ORDER BY date DESC"
        ),
    },
    {
        "id": "top_daily_picks",
        "label": "AI 历史高分选股 Top 20",
        "sql": (
            "SELECT as_of, rank, thscode, name, strategy, "
            "ROUND(score, 2) AS score, "
            "ROUND(price, 2) AS price, "
            "ROUND(entry, 2) AS entry, "
            "ROUND(stop, 2) AS stop, "
            "ROUND(target, 2) AS target "
            "FROM daily_picks "
            "ORDER BY score DESC, as_of DESC "
            "LIMIT 20"
        ),
    },
    {
        "id": "usage_heatmap",
        "label": "功能页面使用热度统计",
        "sql": (
            "SELECT target, "
            "MAX(label) AS label, "
            "SUM(CASE WHEN event = 'tab_view' THEN 1 ELSE 0 END) AS views, "
            "ROUND(SUM(COALESCE(duration_ms, 0)) / 1000.0, 1) AS total_sec "
            "FROM usage_events "
            "GROUP BY target "
            "ORDER BY views DESC, total_sec DESC"
        ),
    },
)

_SCHEMA_SQL: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS sim_positions (
        thscode TEXT PRIMARY KEY,
        name TEXT,
        shares INTEGER,
        avg_cost DOUBLE,
        market_value_cost DOUBLE,
        stop_price DOUBLE,
        target_price DOUBLE,
        source TEXT,
        strategy TEXT,
        note TEXT,
        opened_at TEXT,
        updated_at TEXT,
        review_id TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS sim_trades (
        id TEXT PRIMARY KEY,
        time TEXT,
        date TEXT,
        side TEXT,
        thscode TEXT,
        name TEXT,
        shares INTEGER,
        price DOUBLE,
        gross DOUBLE,
        commission DOUBLE,
        stamp_tax DOUBLE,
        total_fee DOUBLE,
        net_amount DOUBLE,
        realized_pnl DOUBLE,
        source TEXT,
        strategy TEXT,
        reason TEXT,
        review_id TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS daily_picks (
        id TEXT PRIMARY KEY,
        as_of TEXT,
        created_at TEXT,
        rank INTEGER,
        thscode TEXT,
        name TEXT,
        strategy TEXT,
        price DOUBLE,
        entry DOUBLE,
        stop DOUBLE,
        target DOUBLE,
        score DOUBLE,
        tech_score DOUBLE,
        reason TEXT,
        source_file TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS usage_events (
        event_key TEXT PRIMARY KEY,
        ts INTEGER,
        day TEXT,
        event TEXT,
        target TEXT,
        label TEXT,
        duration_ms INTEGER
    )
    """,
)

_SQLITE_SCHEMA_SQL: tuple[str, ...] = tuple(
    stmt.replace(" DOUBLE", " REAL") for stmt in _SCHEMA_SQL
)

_LOCK = threading.RLock()


def _now_sh_iso() -> str:
    return datetime.now(SH_TZ).isoformat(timespec="seconds")


def _has_duckdb() -> bool:
    return _duckdb is not None


def _resolve_db_and_engine(db_path: Path | str | None = None) -> tuple[Path, str]:
    """根据 duckdb 可用性与路径后缀解析数据库文件路径与引擎名称。"""
    if db_path is None:
        if _has_duckdb():
            return DEFAULT_STORE_DIR / "warehouse.duckdb", "duckdb"
        return DEFAULT_STORE_DIR / "warehouse.db", "sqlite3"

    path = Path(db_path).expanduser().resolve()
    suffix = path.suffix.lower()
    if _has_duckdb() and suffix not in (".db", ".sqlite", ".sqlite3"):
        return path, "duckdb"
    return path, "sqlite3"


def _db_size_kb(path: Path) -> float:
    total = 0
    for candidate in (path, Path(f"{path}-wal")):
        try:
            if candidate.exists():
                total += candidate.stat().st_size
        except OSError:
            continue
    return round(total / 1024.0, 2)


def _to_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _to_int(val: Any) -> int | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        if isinstance(val, float) and not math.isfinite(val):
            return None
        return int(val)
    except (TypeError, ValueError):
        return None


def _to_text(val: Any) -> str:
    if val is None:
        return ""
    return str(val)


def _to_json_value(val: Any) -> Any:
    if val is None or isinstance(val, (bool, int, str)):
        return val
    if isinstance(val, float):
        return val if math.isfinite(val) else None
    if isinstance(val, Decimal):
        num = float(val)
        return num if math.isfinite(num) else None
    if isinstance(val, (datetime, date)):
        return val.isoformat()
    if isinstance(val, bytes):
        return val.decode("utf-8", errors="replace")
    return str(val)


def _load_json_safe(path: Path) -> Any:
    if not path.exists() or not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _extract_sim_rows(
    account_path: Path,
) -> tuple[list[tuple[Any, ...]], list[tuple[Any, ...]]]:
    payload = _load_json_safe(account_path)
    if not isinstance(payload, Mapping):
        return [], []

    positions_raw = payload.get("positions")
    pos_map: dict[str, tuple[Any, ...]] = {}
    if isinstance(positions_raw, Mapping):
        items = positions_raw.items()
    elif isinstance(positions_raw, list):
        items = ((p.get("thscode"), p) for p in positions_raw if isinstance(p, Mapping))
    else:
        items = ()

    for key_code, entry in items:
        if not isinstance(entry, Mapping):
            continue
        code = _to_text(entry.get("thscode") or key_code).strip()
        if not code:
            continue
        shares = _to_int(entry.get("shares")) or 0
        avg_cost = _to_float(entry.get("avg_cost"))
        mv_cost = round(shares * avg_cost, 2) if avg_cost is not None else None
        pos_map[code] = (
            code,
            _to_text(entry.get("name")),
            shares,
            avg_cost,
            mv_cost,
            _to_float(entry.get("stop_price")),
            _to_float(entry.get("target_price")),
            _to_text(entry.get("source")),
            _to_text(entry.get("strategy")),
            _to_text(entry.get("note")),
            _to_text(entry.get("opened_at")),
            _to_text(entry.get("updated_at")),
            _to_text(entry.get("review_id")),
        )

    trades_raw = payload.get("trades")
    trade_map: dict[str, tuple[Any, ...]] = {}
    if isinstance(trades_raw, list):
        for idx, t in enumerate(trades_raw):
            if not isinstance(t, Mapping):
                continue
            tid = _to_text(t.get("id")).strip()
            if not tid:
                raw_key = f"{t.get('time')}|{t.get('thscode')}|{t.get('side')}|{idx}"
                tid = hashlib.sha1(raw_key.encode("utf-8")).hexdigest()[:16]
            trade_map[tid] = (
                tid,
                _to_text(t.get("time")),
                _to_text(t.get("date")),
                _to_text(t.get("side")).lower(),
                _to_text(t.get("thscode")),
                _to_text(t.get("name")),
                _to_int(t.get("shares")) or 0,
                _to_float(t.get("price")),
                _to_float(t.get("gross")),
                _to_float(t.get("commission")),
                _to_float(t.get("stamp_tax")),
                _to_float(t.get("total_fee")),
                _to_float(t.get("net_amount")),
                _to_float(t.get("realized_pnl")),
                _to_text(t.get("source")),
                _to_text(t.get("strategy")),
                _to_text(t.get("reason")),
                _to_text(t.get("review_id")),
            )

    return list(pos_map.values()), list(trade_map.values())


def _iter_pick_files(picks_dir: Path) -> list[Path]:
    if not picks_dir.exists() or not picks_dir.is_dir():
        return []
    files: list[Path] = []
    archive_dir = picks_dir / "archive"
    if archive_dir.is_dir():
        files.extend(sorted(archive_dir.glob("*.json")))
    for f in sorted(picks_dir.glob("*.json")):
        if f.name in ("vibe.json", "scan.lock"):
            continue
        files.append(f)
    return files


def _extract_pick_rows(picks_dir: Path) -> list[tuple[Any, ...]]:
    pick_map: dict[str, tuple[Any, ...]] = {}
    for file_path in _iter_pick_files(picks_dir):
        data = _load_json_safe(file_path)
        if data is None:
            continue

        file_as_of = ""
        records: Sequence[Any]
        if isinstance(data, list):
            records = data
        elif isinstance(data, Mapping):
            file_as_of = _to_text(data.get("as_of") or data.get("date"))
            nested = data.get("items") or data.get("picks")
            records = nested if isinstance(nested, list) else []
        else:
            continue

        rel_name = file_path.name
        for idx, entry in enumerate(records, start=1):
            if not isinstance(entry, Mapping):
                continue
            item = entry.get("item") if isinstance(entry.get("item"), Mapping) else entry
            code = _to_text(item.get("code") or item.get("thscode")).strip()
            if not code:
                continue
            as_of = _to_text(entry.get("as_of") or item.get("as_of") or file_as_of)
            created_at = _to_text(entry.get("created_at") or item.get("created_at"))
            rank = _to_int(entry.get("rank") or item.get("rank")) or idx
            strategy = _to_text(item.get("strategy") or entry.get("strategy"))
            pid = _to_text(entry.get("id")).strip()
            if not pid:
                raw_key = f"{rel_name}|{as_of}|{rank}|{code}|{strategy}"
                pid = hashlib.sha1(raw_key.encode("utf-8")).hexdigest()[:20]

            pick_map[pid] = (
                pid,
                as_of,
                created_at,
                rank,
                code,
                _to_text(item.get("name")),
                strategy,
                _to_float(item.get("price")),
                _to_float(item.get("entry")),
                _to_float(item.get("stop")),
                _to_float(item.get("target")),
                _to_float(item.get("score")),
                _to_float(item.get("tech_score")),
                _to_text(item.get("reason")),
                rel_name,
            )

    return list(pick_map.values())


def _extract_usage_rows(usage_log_path: Path) -> list[tuple[Any, ...]]:
    if not usage_log_path.exists() or not usage_log_path.is_file():
        return []
    try:
        lines = usage_log_path.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return []

    seen_counts: dict[str, int] = {}
    rows: list[tuple[Any, ...]] = []
    for line in lines:
        text = line.strip()
        if not text:
            continue
        try:
            ev = json.loads(text)
        except ValueError:
            continue
        if not isinstance(ev, Mapping):
            continue
        ts = _to_int(ev.get("ts"))
        day = _to_text(ev.get("day"))
        event = _to_text(ev.get("event"))
        target = _to_text(ev.get("target"))
        label = _to_text(ev.get("label"))
        duration_ms = _to_int(ev.get("duration_ms"))

        base_sig = f"{ts}|{day}|{event}|{target}|{label}|{duration_ms}"
        occ = seen_counts.get(base_sig, 0)
        seen_counts[base_sig] = occ + 1
        event_key = hashlib.sha1(f"{base_sig}|{occ}".encode("utf-8")).hexdigest()[:24]
        rows.append((event_key, ts, day, event, target, label, duration_ms))

    return rows


def _open_sqlite(path: Path, *, readonly: bool = False) -> sqlite3.Connection:
    if readonly:
        uri = f"file:{path.as_posix()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=10.0)
        conn.execute("PRAGMA query_only = ON")
        return conn
    conn = sqlite3.connect(str(path), timeout=10.0)
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    return conn


def _sync_sqlite(
    path: Path,
    pos_rows: list[tuple[Any, ...]],
    trade_rows: list[tuple[Any, ...]],
    pick_rows: list[tuple[Any, ...]],
    usage_rows: list[tuple[Any, ...]],
) -> dict[str, int]:
    conn = _open_sqlite(path, readonly=False)
    try:
        for ddl in _SQLITE_SCHEMA_SQL:
            conn.execute(ddl)
        with conn:
            conn.execute("DELETE FROM sim_positions")
            if pos_rows:
                conn.executemany(
                    "INSERT INTO sim_positions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    pos_rows,
                )
            conn.execute("DELETE FROM sim_trades")
            if trade_rows:
                conn.executemany(
                    "INSERT INTO sim_trades VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    trade_rows,
                )
            conn.execute("DELETE FROM daily_picks")
            if pick_rows:
                conn.executemany(
                    "INSERT INTO daily_picks VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    pick_rows,
                )
            conn.execute("DELETE FROM usage_events")
            if usage_rows:
                conn.executemany(
                    "INSERT INTO usage_events VALUES (?,?,?,?,?,?,?)",
                    usage_rows,
                )
        try:
            conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
        except sqlite3.Error:
            pass
        return {
            table: int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            for table in TABLE_NAMES
        }
    finally:
        conn.close()


def _sync_duckdb(
    path: Path,
    pos_rows: list[tuple[Any, ...]],
    trade_rows: list[tuple[Any, ...]],
    pick_rows: list[tuple[Any, ...]],
    usage_rows: list[tuple[Any, ...]],
) -> dict[str, int]:
    assert _duckdb is not None
    conn = _duckdb.connect(str(path))
    try:
        for ddl in _SCHEMA_SQL:
            conn.execute(ddl)
        conn.execute("BEGIN TRANSACTION")
        try:
            conn.execute("DELETE FROM sim_positions")
            if pos_rows:
                conn.executemany(
                    "INSERT INTO sim_positions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    pos_rows,
                )
            conn.execute("DELETE FROM sim_trades")
            if trade_rows:
                conn.executemany(
                    "INSERT INTO sim_trades VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    trade_rows,
                )
            conn.execute("DELETE FROM daily_picks")
            if pick_rows:
                conn.executemany(
                    "INSERT INTO daily_picks VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    pick_rows,
                )
            conn.execute("DELETE FROM usage_events")
            if usage_rows:
                conn.executemany(
                    "INSERT INTO usage_events VALUES (?,?,?,?,?,?,?)",
                    usage_rows,
                )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        return {
            table: int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            for table in TABLE_NAMES
        }
    finally:
        conn.close()


def sync_warehouse(
    *,
    sim_account_path: Path | str | None = None,
    picks_dir: Path | str | None = None,
    usage_log_path: Path | str | None = None,
    db_path: Path | str | None = None,
) -> dict[str, Any]:
    """幂等同步本地 JSON/JSONL 数据至数仓。

    返回：{engine, db_path, size_kb, tables: {name: row_count}, synced_at}
    """
    account_p = Path(sim_account_path) if sim_account_path is not None else DEFAULT_SIM_ACCOUNT_PATH
    picks_p = Path(picks_dir) if picks_dir is not None else DEFAULT_PICKS_DIR
    usage_p = Path(usage_log_path) if usage_log_path is not None else DEFAULT_USAGE_LOG_PATH
    target_db, engine = _resolve_db_and_engine(db_path)

    pos_rows, trade_rows = _extract_sim_rows(account_p)
    pick_rows = _extract_pick_rows(picks_p)
    usage_rows = _extract_usage_rows(usage_p)

    with _LOCK:
        target_db.parent.mkdir(parents=True, exist_ok=True)
        if engine == "duckdb":
            tables = _sync_duckdb(target_db, pos_rows, trade_rows, pick_rows, usage_rows)
        else:
            tables = _sync_sqlite(target_db, pos_rows, trade_rows, pick_rows, usage_rows)

    return {
        "engine": engine,
        "db_path": str(target_db),
        "size_kb": _db_size_kb(target_db),
        "tables": tables,
        "synced_at": _now_sh_iso(),
    }


def _read_table_counts(path: Path, engine: str) -> dict[str, int]:
    counts = {name: 0 for name in TABLE_NAMES}
    if not path.exists():
        return counts
    if engine == "duckdb":
        assert _duckdb is not None
        conn = _duckdb.connect(str(path), read_only=True)
        try:
            existing = {
                row[0]
                for row in conn.execute(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema = 'main'"
                ).fetchall()
            }
            for name in TABLE_NAMES:
                if name in existing:
                    counts[name] = int(conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0])
        finally:
            conn.close()
        return counts

    conn = _open_sqlite(path, readonly=True)
    try:
        existing = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        for name in TABLE_NAMES:
            if name in existing:
                counts[name] = int(conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0])
    finally:
        conn.close()
    return counts


def get_warehouse_status(*, db_path: Path | str | None = None) -> dict[str, Any]:
    """返回当前数仓引擎、文件大小、各表行数及 4 条预设分析查询。"""
    target_db, engine = _resolve_db_and_engine(db_path)
    with _LOCK:
        tables = _read_table_counts(target_db, engine)
        size_kb = _db_size_kb(target_db)
    return {
        "engine": engine,
        "db_path": str(target_db),
        "exists": target_db.exists(),
        "size_kb": size_kb,
        "tables": tables,
        "presets": [dict(p) for p in PRESET_QUERIES],
    }


def _strip_comments_and_literals(sql: str) -> tuple[str, int, int]:
    """词法扫描 SQL：移除注释，并将引号字符串内容替换为占位符以便安全校验。

    返回 (stripped_sql, semicolon_count, last_semi_pos_in_raw)。
    """
    out: list[str] = []
    semi_count = 0
    last_semi_pos = -1
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        # 行注释 -- ...
        if ch == "-" and i + 1 < n and sql[i + 1] == "-":
            i += 2
            while i < n and sql[i] != "\n":
                i += 1
            out.append(" ")
            continue
        # 块注释 /* ... */
        if ch == "/" and i + 1 < n and sql[i + 1] == "*":
            end = sql.find("*/", i + 2)
            if end == -1:
                raise ValueError("SQL 包含未闭合的块注释")
            i = end + 2
            out.append(" ")
            continue
        # 单引号字符串字面量
        if ch == "'":
            i += 1
            closed = False
            while i < n:
                if sql[i] == "'":
                    if i + 1 < n and sql[i + 1] == "'":
                        i += 2
                        continue
                    closed = True
                    i += 1
                    break
                i += 1
            if not closed:
                raise ValueError("SQL 包含未闭合的单引号字符串")
            out.append("''")
            continue
        # 双引号标识符
        if ch == '"':
            i += 1
            closed = False
            while i < n:
                if sql[i] == '"':
                    if i + 1 < n and sql[i + 1] == '"':
                        i += 2
                        continue
                    closed = True
                    i += 1
                    break
                i += 1
            if not closed:
                raise ValueError("SQL 包含未闭合的双引号标识符")
            out.append('"id"')
            continue
        if ch == ";":
            semi_count += 1
            last_semi_pos = i
        out.append(ch)
        i += 1

    stripped = "".join(out).strip()
    return stripped, semi_count, last_semi_pos


def validate_readonly_sql(sql: str) -> str:
    """严格校验单条只读 SELECT / WITH 查询，返回去除末尾单个分号后的 SQL。"""
    if not isinstance(sql, str):
        raise ValueError("SQL 必须为字符串")
    if len(sql) > MAX_SQL_LENGTH:
        raise ValueError(f"SQL 长度超出限制（最多 {MAX_SQL_LENGTH} 字符）")

    raw = sql.strip()
    if not raw:
        raise ValueError("SQL 不能为空")

    # 剥离注释与字符串字面量后做关键字与分号校验
    stripped, semi_count, last_semi_pos = _strip_comments_and_literals(raw)
    if not stripped:
        raise ValueError("SQL 不能为空")

    if semi_count > 1:
        raise ValueError("禁止多语句执行（检测到多个分号）")
    if semi_count == 1:
        if not stripped.endswith(";"):
            raise ValueError("禁止多语句执行（分号后不允许存在其他语句）")
        stripped = stripped[:-1].strip()
        if not stripped:
            raise ValueError("SQL 不能为空")

    tokens: list[str] = []
    cur: list[str] = []
    for ch in stripped:
        if ch.isalnum() or ch == "_":
            cur.append(ch.upper())
        else:
            if cur:
                tokens.append("".join(cur))
                cur.clear()
    if cur:
        tokens.append("".join(cur))

    if not tokens or tokens[0] not in ("SELECT", "WITH"):
        raise ValueError("仅允许执行以 SELECT 或 WITH 开头的只读查询")

    for tok in tokens:
        if tok in _FORBIDDEN_KEYWORDS:
            raise ValueError(f"只读查询禁止包含关键字：{tok}")

    # 精确定位并去除单个末尾分号（含分号后仅跟注释的情况）
    cleaned = raw[:last_semi_pos].strip() if semi_count == 1 else raw
    return cleaned


def run_readonly_query(
    sql: str,
    *,
    limit: int = DEFAULT_QUERY_LIMIT,
    db_path: Path | str | None = None,
) -> dict[str, Any]:
    """执行受只读守卫保护的单条 SQL 查询。

    返回：{engine, columns, rows, row_count, elapsed_ms}
    """
    cleaned_sql = validate_readonly_sql(sql)
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise ValueError("limit 必须为整数")
    safe_limit = max(1, min(MAX_QUERY_LIMIT, limit))

    target_db, engine = _resolve_db_and_engine(db_path)
    if not target_db.exists():
        raise FileNotFoundError("本地数仓尚未初始化，请先同步数据")

    wrapped_sql = f"SELECT * FROM ({cleaned_sql}) AS _q LIMIT {safe_limit}"
    start = time.perf_counter()

    with _LOCK:
        if engine == "duckdb":
            assert _duckdb is not None
            conn = _duckdb.connect(str(target_db), read_only=True)
            try:
                cur = conn.execute(wrapped_sql)
                columns = [desc[0] for desc in (cur.description or [])]
                raw_rows = cur.fetchmany(safe_limit)
            finally:
                conn.close()
        else:
            conn = _open_sqlite(target_db, readonly=True)
            try:
                cur = conn.execute(wrapped_sql)
                columns = [desc[0] for desc in (cur.description or [])]
                raw_rows = cur.fetchmany(safe_limit)
            finally:
                conn.close()

    elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)
    rows = [[_to_json_value(cell) for cell in row] for row in raw_rows]
    return {
        "engine": engine,
        "columns": columns,
        "rows": rows,
        "row_count": len(rows),
        "elapsed_ms": elapsed_ms,
    }


__all__ = [
    "DEFAULT_PICKS_DIR",
    "DEFAULT_QUERY_LIMIT",
    "DEFAULT_SIM_ACCOUNT_PATH",
    "DEFAULT_STORE_DIR",
    "DEFAULT_USAGE_LOG_PATH",
    "MAX_QUERY_LIMIT",
    "PRESET_QUERIES",
    "TABLE_NAMES",
    "get_warehouse_status",
    "run_readonly_query",
    "sync_warehouse",
    "validate_readonly_sql",
]
