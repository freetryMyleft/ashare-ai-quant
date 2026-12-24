"""独立测试：验证 dashboard/index.html 中市场情绪与涨停池前端逻辑。

覆盖休市/非交易日、盘前、空数据、过期行情、截断无总数、截断有总数及各交易时段情绪判定，
通过 Node.js 直接执行页面内的真实 JavaScript 函数与渲染逻辑。
"""

from __future__ import annotations

import json
import re
import subprocess
import unittest
from pathlib import Path

INDEX_HTML = Path(__file__).resolve().parent.parent / "index.html"


def _read_index_html() -> str:
    return INDEX_HTML.read_text(encoding="utf-8")


def _extract_sentiment_block(html: str) -> str:
    start_marker = "// [LIMITUP-SENTIMENT-START]"
    end_marker = "// [LIMITUP-SENTIMENT-END]"
    start = html.index(start_marker)
    end = html.index(end_marker) + len(end_marker)
    return html[start:end]


def _extract_function(html: str, fn_name: str) -> str:
    pattern = rf"function {re.escape(fn_name)}\s*\([^)]*\)\s*\{{"
    match = re.search(pattern, html)
    if not match:
        raise AssertionError(f"未在 index.html 中找到函数 {fn_name}")
    start = match.start()
    depth = 0
    in_str: str | None = None
    escaped = False
    i = match.end() - 1
    while i < len(html):
        ch = html[i]
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == in_str:
                in_str = None
        else:
            if ch in ("'", '"', "`"):
                in_str = ch
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return html[start : i + 1]
        i += 1
    raise AssertionError(f"函数 {fn_name} 大括号未闭合")


def _run_node(js_code: str) -> dict:
    proc = subprocess.run(
        ["node", "-e", js_code],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise AssertionError(
            f"Node 执行失败:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
    return json.loads(proc.stdout)


def _eval_mood(payload, now_iso: str = "2026-12-19T10:30:00+08:00") -> dict:
    html = _read_index_html()
    block = _extract_sentiment_block(html)
    js = f"""
{block}
const payload = {json.dumps(payload, ensure_ascii=False)};
const nowMs = Date.parse({json.dumps(now_iso)});
const res = analyzeMarketMood(payload, nowMs);
console.log(JSON.stringify(res));
"""
    return _run_node(js)


def _make_items(n: int, max_board: int = 3) -> list[dict]:
    items = []
    for idx in range(n):
        board = max_board if idx == 0 else (2 if idx % 3 == 0 else 1)
        items.append(
            {
                "thscode": f"000{idx:03d}.SZ",
                "name": f"测试股{idx}",
                "last_price": 10.0,
                "price_change_ratio_pct": 10.0,
                "continue_day_cnt": board,
                "seal_money": 1_000_000 * (idx + 1),
                "open_times": 0,
                "limit_up_reason": "AI概念",
            }
        )
    return items


class TestLimitUpSentimentUI(unittest.TestCase):
    def test_limit_up_requests_use_size_200(self):
        """所有 /api/limit-up 请求都应使用 size=200，不得残留 size=100。"""
        html = _read_index_html()
        matches = re.findall(r"/api/limit-up\?size=\d+", html)
        self.assertGreaterEqual(len(matches), 3)
        self.assertTrue(
            all(m == "/api/limit-up?size=200" for m in matches),
            f"发现非 200 请求: {matches}",
        )

    def test_index_html_inline_script_syntax_valid(self):
        """dashboard/index.html 中的主脚本应通过 node --check 语法校验。"""
        html = _read_index_html()
        scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, flags=re.S)
        self.assertTrue(scripts, "未找到内联 script")
        main_script = max(scripts, key=len)
        proc = subprocess.run(
            ["node", "--check"],
            input=main_script,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"主脚本语法错误:\n{proc.stderr}")

    def test_missing_and_empty_data_never_show_freezing_point(self):
        """空指针、错误对象、空列表无总数时绝不显示“冰点”。"""
        for payload in (
            None,
            {"_error": "timeout"},
            {
                "item": [],
                "pool_total": None,
                "pool_truncated": False,
                "session_state": "open",
                "trade_date": "2026-12-19",
                "timestamp": 1797647400000,
            },
            {
                "item": [],
                "pool_total": None,
                "pool_truncated": True,
                "session_state": "open",
                "trade_date": "2026-12-19",
                "timestamp": 1797647400000,
            },
        ):
            res = _eval_mood(payload)
            self.assertIsNone(res["phase"])
            self.assertNotIn("冰点", res["pillText"])
            self.assertNotIn("至少0家", res["pillText"])
            self.assertFalse(res["isLiveValid"])

    def test_closed_non_trading_day_behavior(self):
        """休市/非交易日：无数据时不显示冰点；有上日数据时标明休市与交易日。"""
        closed_empty = _eval_mood(
            {
                "item": [],
                "pool_total": None,
                "pool_truncated": False,
                "session_state": "closed",
                "trade_date": None,
                "timestamp": None,
            }
        )
        self.assertEqual(closed_empty["status"], "closed")
        self.assertIn("休市", closed_empty["pillText"])
        self.assertNotIn("冰点", closed_empty["pillText"])
        self.assertFalse(closed_empty["hasCount"])

        closed_ref = _eval_mood(
            {
                "item": _make_items(12, max_board=4),
                "pool_total": 12,
                "pool_truncated": False,
                "session_state": "closed",
                "trade_date": "2026-12-18",
                "timestamp": 1797577200000,
            }
        )
        self.assertEqual(closed_ref["status"], "closed")
        self.assertIn("休市", closed_ref["pillText"])
        self.assertIn("12-18", closed_ref["pillText"])
        self.assertIn("12家", closed_ref["pillText"])
        self.assertNotIn("冰点", closed_ref["pillText"])
        self.assertFalse(closed_ref["highlight"])

    def test_preopen_behavior(self):
        """盘前阶段：无数据或带昨日数据均不判定今日情绪，绝不显示冰点。"""
        pre_empty = _eval_mood(
            {
                "item": [],
                "pool_total": None,
                "pool_truncated": False,
                "session_state": "preopen",
                "trade_date": None,
                "timestamp": 1797642000000,
            },
            now_iso="2026-12-19T09:15:00+08:00",
        )
        self.assertEqual(pre_empty["status"], "preopen")
        self.assertIn("盘前", pre_empty["pillText"])
        self.assertNotIn("冰点", pre_empty["pillText"])

        pre_prev = _eval_mood(
            {
                "item": _make_items(10, max_board=3),
                "pool_total": 10,
                "pool_truncated": False,
                "session_state": "preopen",
                "trade_date": "2026-12-18",
                "timestamp": 1797577200000,
            },
            now_iso="2026-12-19T09:15:00+08:00",
        )
        self.assertEqual(pre_prev["status"], "preopen")
        self.assertIn("盘前", pre_prev["pillText"])
        self.assertIn("10家", pre_prev["pillText"])
        self.assertNotIn("冰点", pre_prev["pillText"])

    def test_stale_quotes_cross_day_and_timeout(self):
        """跨日旧数据或盘中超时数据应判为过期，不显示冰点。"""
        cross_day = _eval_mood(
            {
                "item": _make_items(8, max_board=2),
                "pool_total": 8,
                "pool_truncated": False,
                "session_state": "open",
                "trade_date": "2026-12-18",
                "timestamp": 1797647400000,
            },
            now_iso="2026-12-19T10:30:00+08:00",
        )
        self.assertEqual(cross_day["status"], "stale")
        self.assertTrue(cross_day["isStale"])
        self.assertIn("过期", cross_day["pillText"])
        self.assertNotIn("冰点", cross_day["pillText"])

        now_iso = "2026-12-19T10:30:00+08:00"
        stale_ts_ms = 1797647400000 - 20 * 60 * 1000
        timeout_data = _eval_mood(
            {
                "item": _make_items(10, max_board=3),
                "pool_total": 10,
                "pool_truncated": False,
                "session_state": "open",
                "trade_date": "2026-12-19",
                "timestamp": stale_ts_ms,
            },
            now_iso=now_iso,
        )
        self.assertEqual(timeout_data["status"], "stale")
        self.assertTrue(timeout_data["isStale"])
        self.assertIn("过期", timeout_data["pillText"])
        self.assertNotIn("冰点", timeout_data["pillText"])

    def test_truncated_without_total_shows_at_least_n_and_never_uses_list_len_as_exact(self):
        """截断且无 pool_total 时必须显示“至少N家”，且样本少时绝不误判为冰点。"""
        trunc_200 = _eval_mood(
            {
                "item": _make_items(200, max_board=6),
                "pool_total": None,
                "pool_truncated": True,
                "session_state": "open",
                "trade_date": "2026-12-19",
                "timestamp": 1797647400000,
            }
        )
        self.assertEqual(trunc_200["status"], "live")
        self.assertTrue(trunc_200["isTruncated"])
        self.assertEqual(trunc_200["countText"], "至少200家")
        self.assertEqual(trunc_200["countNumText"], "至少 200")
        self.assertIn("至少200家", trunc_200["pillText"])
        self.assertEqual(trunc_200["phase"], "高潮")

        trunc_small = _eval_mood(
            {
                "item": _make_items(12, max_board=2),
                "pool_total": None,
                "pool_truncated": True,
                "session_state": "open",
                "trade_date": "2026-12-19",
                "timestamp": 1797647400000,
            }
        )
        self.assertEqual(trunc_small["status"], "live")
        self.assertEqual(trunc_small["countText"], "至少12家")
        self.assertIsNone(trunc_small["phase"])
        self.assertNotIn("冰点", trunc_small["pillText"])

    def test_truncated_with_pool_total_uses_true_total_not_list_length(self):
        """截断但有 pool_total 时必须用真实总数，不能把列表长度当全市场。"""
        res = _eval_mood(
            {
                "item": _make_items(200, max_board=8),
                "pool_total": 245,
                "pool_truncated": True,
                "session_state": "open",
                "trade_date": "2026-12-19",
                "timestamp": 1797647400000,
            }
        )
        self.assertEqual(res["status"], "live")
        self.assertTrue(res["isTruncated"])
        self.assertEqual(res["poolTotal"], 245)
        self.assertEqual(res["countText"], "245家")
        self.assertIn("245家", res["pillText"])
        self.assertNotIn("200家", res["pillText"])
        self.assertIn("前 200 只", res["noticeText"])

    def test_live_sessions_open_break_after_phases(self):
        """正常交易时段（盘中/午休/盘后）的情绪分档与文案。"""
        base_ts = 1797647400000
        low = _eval_mood(
            {
                "item": _make_items(18, max_board=3),
                "pool_total": 18,
                "pool_truncated": False,
                "session_state": "open",
                "trade_date": "2026-12-19",
                "timestamp": base_ts,
            }
        )
        self.assertEqual(low["phase"], "冰点")
        self.assertEqual(low["pillText"], "情绪:冰点 18家 · 3板")

        brk = _eval_mood(
            {
                "item": _make_items(66, max_board=5),
                "pool_total": 66,
                "pool_truncated": False,
                "session_state": "break",
                "trade_date": "2026-12-19",
                "timestamp": base_ts,
            }
        )
        self.assertEqual(brk["phase"], "发酵")
        self.assertEqual(brk["pillText"], "午休·发酵 66家 · 5板")
        self.assertTrue(brk["highlight"])

        after = _eval_mood(
            {
                "item": _make_items(108, max_board=7),
                "pool_total": 108,
                "pool_truncated": False,
                "session_state": "after",
                "trade_date": "2026-12-19",
                "timestamp": base_ts,
            }
        )
        self.assertEqual(after["phase"], "高潮")
        self.assertEqual(after["pillText"], "收盘·高潮 108家 · 7板")

    def test_render_limit_up_dom_for_truncated_and_closed(self):
        """验证 renderLimitUp 对截断无总数与休市空数据的实际 DOM 输出。"""
        html = _read_index_html()
        sentiment_block = _extract_sentiment_block(html)
        render_fn = _extract_function(html, "renderLimitUp")

        js = f"""
{sentiment_block}
const esc = (s) => String(s ?? "");
const fmtNum = (n) => String(n ?? "--");
const fmtMoney = (n) => `${{Number(n || 0)}}元`;
const state = {{ limitupItems: [], limitupMeta: null }};
const elements = {{
  limitupFilter: {{ value: "" }},
  limitupNotice: {{ innerHTML: "" }},
  limitupSummary: {{ innerHTML: "" }},
  limitupBody: {{ innerHTML: "", querySelectorAll: () => [] }},
}};
const document = {{ getElementById: (id) => elements[id] || null }};
{render_fn}

// 场景1：截断无总数（200 条）
const items200 = {json.dumps(_make_items(200, max_board=5), ensure_ascii=False)};
state.limitupItems = items200;
state.limitupMeta = {{
  item: items200,
  pool_total: null,
  pool_truncated: true,
  session_state: "open",
  trade_date: getShanghaiDateStr(Date.now()),
  timestamp: Date.now(),
}};
renderLimitUp();
const outTrunc = {{
  notice: elements.limitupNotice.innerHTML,
  summary: elements.limitupSummary.innerHTML,
}};

// 场景2：休市空数据
state.limitupItems = [];
state.limitupMeta = {{
  item: [],
  pool_total: null,
  pool_truncated: false,
  session_state: "closed",
  trade_date: null,
  timestamp: null,
}};
renderLimitUp();
const outClosed = {{
  notice: elements.limitupNotice.innerHTML,
  summary: elements.limitupSummary.innerHTML,
  body: elements.limitupBody.innerHTML,
}};

console.log(JSON.stringify({{ outTrunc, outClosed }}));
"""
        res = _run_node(js)
        self.assertIn("至少 200", res["outTrunc"]["summary"])
        self.assertIn("首板数量（样本内）", res["outTrunc"]["summary"])
        self.assertIn("连板数量（样本内）", res["outTrunc"]["summary"])
        self.assertIn("列表已截断", res["outTrunc"]["notice"])

        self.assertIn("--", res["outClosed"]["summary"])
        self.assertIn("休市/非交易日", res["outClosed"]["body"])
        self.assertNotIn("冰点", res["outClosed"]["summary"])


if __name__ == "__main__":
    unittest.main()
