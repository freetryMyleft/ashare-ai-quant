"""dashboard/pick_graph.py 单元测试（验证跨 23 册策略图、行号真实性、SAG 快搜融合与有界缓存）。"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

DASHBOARD_DIR = Path(__file__).resolve().parent.parent
PROJECT_ROOT = DASHBOARD_DIR.parent
STRATEGY_NOTES_DIR = PROJECT_ROOT / "读书笔记" / "策略检索"

if str(DASHBOARD_DIR) not in sys.path:
    sys.path.insert(0, str(DASHBOARD_DIR))

import pick_graph  # noqa: E402
from pick_graph import (  # noqa: E402
    BOOK_CATALOG,
    CACHE_MAX_ENTRIES,
    MODE_LOCAL_GRAPH_ONLY,
    MODE_SAG_FAST_AND_LOCAL_GRAPH,
    build_strategy_graph,
    clear_graph_cache,
    get_graph_cache_stats,
    query_graph,
)

LINE_TAG_RE = re.compile(r"L(\d+)(?:-L(\d+))?")


def _read_slice(note_name: str, start_line: int, end_line: int) -> tuple[str, str]:
    path = (STRATEGY_NOTES_DIR / note_name).resolve()
    lines = path.read_text(encoding="utf-8").splitlines()
    return str(path), "\n".join(lines[start_line - 1 : end_line])


class StrategyGraphStructureTests(unittest.TestCase):
    def test_graph_covers_23_notes_with_four_layers_and_real_line_numbers(self) -> None:
        graph = build_strategy_graph(STRATEGY_NOTES_DIR)
        self.assertEqual(graph.note_count(), 23)

        kinds = {node.kind for node in graph.nodes.values()}
        self.assertEqual(kinds, {"note", "strategy", "signal", "risk"})

        relations = {edge.relation for edge in graph.edges}
        self.assertTrue(
            {"SUPPORTS_STRATEGY", "HAS_SIGNAL", "HAS_RISK", "EVIDENCE_FOR", "COUNTER_FOR"}.issubset(
                relations
            )
        )

        # 核对每一条证据边的真实文件与行号范围
        line_count_cache: dict[str, int] = {}
        evidence_edges = [e for e in graph.edges if e.relation in ("EVIDENCE_FOR", "COUNTER_FOR")]
        self.assertGreater(len(evidence_edges), 40)
        for edge in evidence_edges:
            self.assertIn(edge.filename, BOOK_CATALOG)
            self.assertEqual(edge.book, BOOK_CATALOG[edge.filename])
            if edge.filename not in line_count_cache:
                total = len((STRATEGY_NOTES_DIR / edge.filename).read_text(encoding="utf-8").splitlines())
                line_count_cache[edge.filename] = total
            self.assertGreaterEqual(edge.start_line, 1)
            self.assertLessEqual(edge.start_line, edge.end_line)
            self.assertLessEqual(edge.end_line, line_count_cache[edge.filename])
            self.assertTrue(edge.point.strip())


class QueryGraphContractTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_graph_cache()

    def tearDown(self) -> None:
        clear_graph_cache()

    def test_invalid_strategy_rejected(self) -> None:
        for bad in ("touch", "below", "recovered", "", "BREAKOUT", None, 123, True):
            with self.assertRaises(ValueError):
                query_graph(bad)  # type: ignore[arg-type]

    def test_local_fallback_returns_distinct_books_with_risk_and_verifiable_lines(self) -> None:
        for strat in ("breakout", "pullback"):
            res = query_graph(strat, notes_dir=STRATEGY_NOTES_DIR, use_sag_fast=False, use_cache=False)
            self.assertEqual(set(res.keys()), {"mode", "books", "evidence"})
            self.assertEqual(res["mode"], MODE_LOCAL_GRAPH_ONLY)
            self.assertIsInstance(res["books"], int)
            self.assertGreaterEqual(res["books"], 18)
            self.assertLessEqual(res["books"], 23)

            items = res["evidence"]
            self.assertGreaterEqual(len(items), 2)
            self.assertLessEqual(len(items), 4)

            books = [row["book"] for row in items]
            self.assertEqual(len(books), len(set(books)), "返回书目必须去重")

            has_risk = any("风险/反例" in row["point"] for row in items)
            self.assertTrue(has_risk, f"策略 {strat} 返回证据必须包含风险/反例")

            for row in items:
                self.assertEqual(set(row.keys()), {"book", "locator", "point"})
                self.assertIn(row["book"], BOOK_CATALOG.values())
                m = LINE_TAG_RE.search(row["locator"])
                self.assertIsNotNone(m, f"locator 缺少可核对行号: {row['locator']}")
                assert m is not None
                s_line = int(m.group(1))
                e_line = int(m.group(2) or m.group(1))
                self.assertGreaterEqual(s_line, 1)
                self.assertLessEqual(s_line, e_line)

    def test_sag_fast_integration_merges_verified_hits_and_filters_invalid_ones(self) -> None:
        sig_path, sig_text = _read_slice("01 笑傲股市.md", 58, 64)
        risk_path, risk_text = _read_slice("00 笑傲牛熊.md", 232, 234)
        outside_path = str((PROJECT_ROOT / "读书笔记" / "dashboard-guide.md").resolve())
        recorded_cmds: list[list[str]] = []

        def mock_runner(cmd: list[str], _timeout: float) -> subprocess.CompletedProcess[str]:
            recorded_cmds.append(cmd)
            query = cmd[-1]
            if "假突破" in query:
                payload = {
                    "protocol_version": 2,
                    "results": [
                        {
                            "heading": "00 笑傲牛熊 / 看盘提醒",
                            "absolute_path": risk_path,
                            "start_line": 232,
                            "end_line": 234,
                            "content": risk_text,
                        },
                        # 非法越界与假行号应被忽略
                        {
                            "heading": "越界文件",
                            "absolute_path": outside_path,
                            "start_line": 1,
                            "end_line": 2,
                            "content": "# 23 本投资书",
                        },
                        {
                            "heading": "伪造行号",
                            "absolute_path": risk_path,
                            "start_line": 1,
                            "end_line": 2,
                            "content": "立即全仓买入伪造文本",
                        },
                    ],
                }
            else:
                payload = {
                    "protocol_version": 2,
                    "results": [
                        {
                            "heading": "01 笑傲股市 / 核心判断",
                            "absolute_path": sig_path,
                            "start_line": 58,
                            "end_line": 64,
                            "content": sig_text,
                        },
                        {
                            "heading": "分割线",
                            "absolute_path": sig_path,
                            "start_line": 66,
                            "end_line": 66,
                            "content": "---",
                        },
                    ],
                }
            return subprocess.CompletedProcess(
                args=cmd,
                returncode=0,
                stdout=json.dumps(payload, ensure_ascii=False),
                stderr="",
            )

        res = query_graph("breakout", notes_dir=STRATEGY_NOTES_DIR, runner=mock_runner, use_cache=False)
        self.assertEqual(len(recorded_cmds), 2)
        for cmd in recorded_cmds:
            self.assertEqual(cmd[cmd.index("--mode") + 1], "fast")
            self.assertIn("--json", cmd)
            self.assertEqual(cmd[cmd.index("--path") + 1], str(STRATEGY_NOTES_DIR.resolve()))
            self.assertNotIn("deep", cmd)

        self.assertEqual(res["mode"], MODE_SAG_FAST_AND_LOCAL_GRAPH)
        self.assertIn("无原生图查询", res["mode"])
        self.assertLessEqual(len(res["evidence"]), 4)
        books = [row["book"] for row in res["evidence"]]
        self.assertEqual(len(books), len(set(books)))
        self.assertIn("《笑傲股市》", books)
        self.assertIn("《笑傲牛熊》", books)
        self.assertTrue(any("风险/反例" in row["point"] for row in res["evidence"]))

    def test_sag_fast_failure_falls_back_cleanly(self) -> None:
        def failing_runner(cmd: list[str], timeout: float) -> tuple[int, str, str]:
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=timeout)

        res = query_graph("pullback", notes_dir=STRATEGY_NOTES_DIR, runner=failing_runner, use_cache=False)
        self.assertEqual(res["mode"], MODE_LOCAL_GRAPH_ONLY)
        self.assertLessEqual(len(res["evidence"]), 4)
        self.assertTrue(any("风险/反例" in row["point"] for row in res["evidence"]))

    def test_bounded_cache_hits_isolates_mutations_and_evicts(self) -> None:
        with mock.patch.object(
            pick_graph,
            "build_strategy_graph",
            wraps=pick_graph.build_strategy_graph,
        ) as spy_build:
            first = query_graph("breakout", notes_dir=STRATEGY_NOTES_DIR, use_sag_fast=False, use_cache=True)
            first["evidence"][0]["point"] = "被外部修改"
            second = query_graph("breakout", notes_dir=STRATEGY_NOTES_DIR, use_sag_fast=False, use_cache=True)
            self.assertEqual(spy_build.call_count, 1)
            self.assertNotEqual(second["evidence"][0]["point"], "被外部修改")
            self.assertEqual(get_graph_cache_stats()["size"], 1)

        # 验证缓存有界，不会超过 CACHE_MAX_ENTRIES
        for idx in range(CACHE_MAX_ENTRIES + 5):
            fake_dir = STRATEGY_NOTES_DIR / f"nonexistent_{idx}"
            query_graph("pullback", notes_dir=fake_dir, use_sag_fast=False, use_cache=True)
        self.assertLessEqual(get_graph_cache_stats()["size"], CACHE_MAX_ENTRIES)

    def test_prefer_exclude_books_and_extra_terms_diversify_cards(self) -> None:
        first = query_graph(
            "pullback",
            notes_dir=STRATEGY_NOTES_DIR,
            use_sag_fast=False,
            use_cache=False,
            extra_terms=("缩量", "支撑"),
        )
        first_books = [row["book"] for row in first["evidence"]]
        self.assertTrue(first_books)
        self.assertNotEqual(first_books[0], "《外汇交易的10堂必修课》")

        second = query_graph(
            "pullback",
            notes_dir=STRATEGY_NOTES_DIR,
            use_sag_fast=False,
            use_cache=False,
            extra_terms=("仓位", "风险", "ATR"),
            prefer_exclude_books=first_books,
        )
        second_books = [row["book"] for row in second["evidence"]]
        self.assertTrue(second_books)
        self.assertNotEqual(set(first_books), set(second_books))


if __name__ == "__main__":
    unittest.main()
