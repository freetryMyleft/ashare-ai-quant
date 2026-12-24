"""dashboard/local_warehouse.py 单元测试。"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

DASHBOARD_DIR = Path(__file__).resolve().parent.parent
if str(DASHBOARD_DIR) not in sys.path:
    sys.path.insert(0, str(DASHBOARD_DIR))

import local_warehouse as lw  # noqa: E402


def _seed_sources(root: Path) -> tuple[Path, Path, Path]:
    account_path = root / "account.json"
    account_path.write_text(
        json.dumps(
            {
                "version": 1,
                "initial_cash": 20000.0,
                "cash": 5000.0,
                "positions": {
                    "600754.SH": {
                        "thscode": "600754.SH",
                        "name": "锦江酒店",
                        "shares": 200,
                        "avg_cost": 22.5,
                        "stop_price": 21.5,
                        "target_price": 25.0,
                        "source": "ai",
                        "strategy": "pullback",
                        "note": "回踩确认",
                        "opened_at": "2026-12-22 09:35:00 +0800",
                        "updated_at": "2026-12-22 09:35:00 +0800",
                        "review_id": "rev-1",
                    }
                },
                "trades": [
                    {
                        "id": "t-1",
                        "time": "2026-12-22 09:35:00 +0800",
                        "date": "2026-12-22",
                        "side": "buy",
                        "thscode": "600754.SH",
                        "name": "锦江酒店",
                        "shares": 200,
                        "price": 22.5,
                        "gross": 4500.0,
                        "commission": 5.0,
                        "stamp_tax": 0.0,
                        "total_fee": 5.0,
                        "net_amount": -4505.0,
                        "realized_pnl": None,
                        "source": "ai",
                        "strategy": "pullback",
                        "reason": "建仓",
                    },
                    {
                        "id": "t-2",
                        "time": "2026-12-23 10:15:00 +0800",
                        "date": "2026-12-23",
                        "side": "sell",
                        "thscode": "601727.SH",
                        "name": "上海电气",
                        "shares": 500,
                        "price": 6.4,
                        "gross": 3200.0,
                        "commission": 5.0,
                        "stamp_tax": 1.6,
                        "total_fee": 6.6,
                        "net_amount": 3193.4,
                        "realized_pnl": 180.5,
                        "source": "manual",
                        "strategy": "breakout",
                        "reason": "止盈",
                    },
                    {
                        "id": "t-3",
                        "time": "2026-12-24 11:00:00 +0800",
                        "date": "2026-12-24",
                        "side": "sell",
                        "thscode": "600930.SH",
                        "name": "华电新能",
                        "shares": 1000,
                        "price": 4.0,
                        "gross": 4000.0,
                        "commission": 5.0,
                        "stamp_tax": 2.0,
                        "total_fee": 7.0,
                        "net_amount": 3993.0,
                        "realized_pnl": -55.2,
                        "source": "ai",
                        "strategy": "pullback",
                        "reason": "止损",
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    picks_dir = root / "daily-picks"
    archive_dir = picks_dir / "archive"
    archive_dir.mkdir(parents=True)
    # 干扰文件（非选股）应当被忽略
    (picks_dir / "vibe.json").write_text(
        json.dumps({"items": [{"id": "factor_1", "name": "低波"}]}),
        encoding="utf-8",
    )
    (archive_dir / "batch1.json").write_text(
        json.dumps(
            [
                {
                    "id": "p-1",
                    "as_of": "2026-12-22",
                    "created_at": "2026-12-23T14:59:34+08:00",
                    "rank": 1,
                    "item": {
                        "code": "600754.SH",
                        "name": "锦江酒店",
                        "strategy": "pullback",
                        "price": 22.56,
                        "entry": 22.8,
                        "stop": 21.8,
                        "target": 24.8,
                        "score": 99.6,
                        "tech_score": 93.4,
                        "reason": "缩量回踩均线支撑",
                    },
                },
                {
                    "id": "p-2",
                    "as_of": "2026-12-22",
                    "created_at": "2026-12-23T14:59:34+08:00",
                    "rank": 2,
                    "item": {
                        "code": "301656.SZ",
                        "name": "联合动力",
                        "strategy": "breakout",
                        "price": 14.32,
                        "entry": 14.57,
                        "stop": 13.95,
                        "target": 15.81,
                        "score": 88.2,
                        "tech_score": 85.0,
                        "reason": "放量突破",
                    },
                },
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    usage_path = root / "usage_events.jsonl"
    usage_lines = [
        {"ts": 1798091526, "day": "2026-12-24", "event": "tab_view", "target": "sim", "label": "AI 模拟仓"},
        {"ts": 1798091531, "day": "2026-12-24", "event": "tab_leave", "target": "sim", "label": "AI 模拟仓", "duration_ms": 5000},
        {"ts": 1798091540, "day": "2026-12-24", "event": "tab_view", "target": "sim", "label": "AI 模拟仓"},
        {"ts": 1798091550, "day": "2026-12-24", "event": "tab_view", "target": "vibe", "label": "投研工作台"},
    ]
    usage_path.write_text(
        "\n".join(json.dumps(x, ensure_ascii=False) for x in usage_lines) + "\n{bad-json\n",
        encoding="utf-8",
    )
    return account_path, picks_dir, usage_path


class TestLocalWarehouse(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.account_path, self.picks_dir, self.usage_path = _seed_sources(self.root)
        self.db_path = self.root / "warehouse.db"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_sync_is_idempotent_and_tracks_removals(self) -> None:
        res1 = lw.sync_warehouse(
            sim_account_path=self.account_path,
            picks_dir=self.picks_dir,
            usage_log_path=self.usage_path,
            db_path=self.db_path,
        )
        self.assertIn(res1["engine"], ("duckdb", "sqlite3"))
        self.assertEqual(res1["db_path"], str(self.db_path.resolve()))
        self.assertGreater(res1["size_kb"], 0.0)
        self.assertTrue(res1["synced_at"])
        self.assertEqual(
            res1["tables"],
            {"sim_positions": 1, "sim_trades": 3, "daily_picks": 2, "usage_events": 4},
        )

        # 重复同步结果完全一致，不翻倍
        res2 = lw.sync_warehouse(
            sim_account_path=self.account_path,
            picks_dir=self.picks_dir,
            usage_log_path=self.usage_path,
            db_path=self.db_path,
        )
        self.assertEqual(res2["tables"], res1["tables"])

        # 平仓清空持仓后再次同步，旧持仓记录应被清理
        data = json.loads(self.account_path.read_text(encoding="utf-8"))
        data["positions"] = {}
        self.account_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        res3 = lw.sync_warehouse(
            sim_account_path=self.account_path,
            picks_dir=self.picks_dir,
            usage_log_path=self.usage_path,
            db_path=self.db_path,
        )
        self.assertEqual(res3["tables"]["sim_positions"], 0)
        self.assertEqual(res3["tables"]["sim_trades"], 3)

    def test_status_before_and_after_sync(self) -> None:
        empty_status = lw.get_warehouse_status(db_path=self.db_path)
        self.assertIn(empty_status["engine"], ("duckdb", "sqlite3"))
        self.assertFalse(empty_status["exists"])
        self.assertEqual(empty_status["size_kb"], 0.0)
        self.assertEqual(len(empty_status["presets"]), 4)
        for preset in empty_status["presets"]:
            self.assertTrue(preset["id"])
            self.assertTrue(preset["label"])
            self.assertTrue(preset["sql"])

        with self.assertRaises(FileNotFoundError):
            lw.run_readonly_query("SELECT 1", db_path=self.db_path)

        lw.sync_warehouse(
            sim_account_path=self.account_path,
            picks_dir=self.picks_dir,
            usage_log_path=self.usage_path,
            db_path=self.db_path,
        )
        status = lw.get_warehouse_status(db_path=self.db_path)
        self.assertTrue(status["exists"])
        self.assertGreater(status["size_kb"], 0.0)
        self.assertEqual(status["tables"]["sim_trades"], 3)
        self.assertEqual(status["tables"]["daily_picks"], 2)

    def test_all_preset_queries_execute(self) -> None:
        lw.sync_warehouse(
            sim_account_path=self.account_path,
            picks_dir=self.picks_dir,
            usage_log_path=self.usage_path,
            db_path=self.db_path,
        )
        status = lw.get_warehouse_status(db_path=self.db_path)
        for preset in status["presets"]:
            result = lw.run_readonly_query(preset["sql"], db_path=self.db_path)
            self.assertEqual(result["engine"], status["engine"])
            self.assertGreaterEqual(result["row_count"], 1)
            self.assertEqual(len(result["rows"]), result["row_count"])
            self.assertGreaterEqual(result["elapsed_ms"], 0.0)
            self.assertGreater(len(result["columns"]), 0)

    def test_with_cte_and_row_limit(self) -> None:
        lw.sync_warehouse(
            sim_account_path=self.account_path,
            picks_dir=self.picks_dir,
            usage_log_path=self.usage_path,
            db_path=self.db_path,
        )
        cte_sql = """
        WITH sells AS (
            SELECT thscode, realized_pnl FROM sim_trades WHERE side = 'sell'
        )
        SELECT thscode, realized_pnl FROM sells ORDER BY realized_pnl DESC;
        """
        full = lw.run_readonly_query(cte_sql, limit=10, db_path=self.db_path)
        self.assertEqual(full["columns"], ["thscode", "realized_pnl"])
        self.assertEqual(full["row_count"], 2)
        self.assertEqual(full["rows"][0][0], "601727.SH")

        capped = lw.run_readonly_query(cte_sql, limit=1, db_path=self.db_path)
        self.assertEqual(capped["row_count"], 1)

        # 字符串字面量内含关键字或分号不应误杀
        lit_res = lw.run_readonly_query(
            "SELECT 'delete;drop' AS tag, COUNT(*) AS cnt FROM sim_trades",
            db_path=self.db_path,
        )
        self.assertEqual(lit_res["rows"], [["delete;drop", 3]])

        # 末尾分号后跟含分号的注释也应正确剥离
        comment_res = lw.run_readonly_query(
            "SELECT COUNT(*) AS cnt FROM sim_trades; -- trailing;comment",
            db_path=self.db_path,
        )
        self.assertEqual(comment_res["rows"], [[3]])

    def test_readonly_sql_guard_rejects_unsafe_queries(self) -> None:
        lw.sync_warehouse(
            sim_account_path=self.account_path,
            picks_dir=self.picks_dir,
            usage_log_path=self.usage_path,
            db_path=self.db_path,
        )
        blocked_cases = [
            "",
            "   -- only comment",
            "SELECT 1; SELECT 2",
            "SELECT * FROM sim_trades; DROP TABLE sim_trades",
            "SELECT 1 /* unclosed",
            "SELECT 'unclosed",
            "INSERT INTO sim_trades (id) VALUES ('x')",
            "UPDATE sim_trades SET price = 1",
            "DELETE FROM sim_trades",
            "DROP TABLE sim_trades",
            "ALTER TABLE sim_trades ADD COLUMN foo TEXT",
            "ATTACH DATABASE '/tmp/evil.db' AS evil",
            "COPY sim_trades TO '/tmp/out.csv'",
            "PRAGMA table_info(sim_trades)",
            "CREATE TABLE evil (id INT)",
            "REPLACE INTO sim_trades (id) VALUES ('x')",
            "WITH x AS (SELECT 1) DELETE FROM sim_trades",
            "SELECT /* bypass */ 1; PRAGMA user_version",
            "SELECT REPLACE('abc', 'a', 'b')",
        ]
        for sql in blocked_cases:
            with self.subTest(sql=sql):
                with self.assertRaises(ValueError):
                    lw.run_readonly_query(sql, db_path=self.db_path)

        # 确认被拒绝后数据未被篡改
        check = lw.run_readonly_query("SELECT COUNT(*) FROM sim_trades", db_path=self.db_path)
        self.assertEqual(check["rows"], [[3]])

    def test_sync_missing_sources_and_real_data_smoke(self) -> None:
        empty_res = lw.sync_warehouse(
            sim_account_path=self.root / "missing.json",
            picks_dir=self.root / "missing_picks",
            usage_log_path=self.root / "missing.jsonl",
            db_path=self.db_path,
        )
        self.assertEqual(
            empty_res["tables"],
            {"sim_positions": 0, "sim_trades": 0, "daily_picks": 0, "usage_events": 0},
        )


if __name__ == "__main__":
    unittest.main()
