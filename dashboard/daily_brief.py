"""每日决策日报与盘中飙升/异动催化雷达（纯标准库，无未来信息）。

借鉴：
- daily_stock_analysis：将大盘风向、热度主线、个股异动与持仓风险浓缩为一页决策日报，支持复制或推飞书；
- PanWatch（盯盘侠）：将盘中飙升榜与公告异动和本人持仓交叉匹配，命中项自动置顶高亮。
"""

from __future__ import annotations

import math
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterable, Mapping

SH_TZ = timezone(timedelta(hours=8))
_SESSION_LABEL = {
    "open": "盘中",
    "break": "午间休市",
    "after": "收盘",
    "preopen": "盘前",
    "closed": "休市",
    "unknown": "交易日待确认",
}


def _now_sh_iso() -> str:
    return datetime.now(SH_TZ).strftime("%Y-%m-%d %H:%M:%S")


def _clean_code(raw: Any) -> str:
    return str(raw or "").strip().upper()


def _to_float(val: Any) -> float | None:
    if isinstance(val, bool) or val is None:
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _fmt_yi(val: Any) -> str:
    num = _to_float(val)
    if num is None:
        return "--"
    if num >= 10000:
        return f"{num / 10000:.2f} 万亿"
    return f"{num:.0f} 亿"


def sanitize_market_radar(radar: Mapping[str, Any] | None) -> dict[str, Any]:
    """剥离市场雷达中的私有持仓标记并按公开顺序重排，供公开演示快照使用。"""
    rd = radar if isinstance(radar, Mapping) else {}
    sky_items: list[dict[str, Any]] = []
    for idx, row in enumerate(rd.get("skyrocket") or [], start=1):
        if not isinstance(row, Mapping):
            continue
        clean = {k: v for k, v in row.items() if k != "is_mine"}
        rank_raw = clean.get("rank")
        if not isinstance(rank_raw, (int, float)) or isinstance(rank_raw, bool):
            clean["rank"] = idx
        sky_items.append(clean)
    sky_items.sort(key=lambda x: x["rank"])

    ano_items: list[dict[str, Any]] = []
    for row in rd.get("anomalies") or []:
        if not isinstance(row, Mapping):
            continue
        ano_items.append({k: v for k, v in row.items() if k != "is_mine"})

    out = {k: v for k, v in rd.items() if k not in ("skyrocket", "anomalies", "mine_hits")}
    out["skyrocket"] = sky_items[:15]
    out["anomalies"] = ano_items[:20]
    out["mine_hits"] = 0
    return out


def fetch_market_radar(
    cli: Callable[..., Any],
    *,
    owned_codes: Iterable[str] | None = None,
    refresh: bool = False,
    public: bool = False,
) -> dict[str, Any]:
    """并发拉取盘中热度飙升榜与公告异动列表，并对持仓标的置顶标记。

    `public=True` 时强制走空持仓上下文，剥离 `is_mine` 字段并严格保持公开排序。
    """
    owned = set() if public else {_clean_code(c) for c in (owned_codes or ()) if _clean_code(c)}

    def _safe_call(args: list[str], ttl: int) -> dict[str, Any]:
        try:
            res = cli(args, ttl=ttl, refresh=refresh)
            return res if isinstance(res, dict) else {}
        except Exception:
            return {}

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_sky = pool.submit(_safe_call, ["special", "skyrocket"], 30)
        f_ano = pool.submit(_safe_call, ["special", "anomaly-list"], 60)
        sky_raw = f_sky.result()
        ano_raw = f_ano.result()

    sky_items: list[dict[str, Any]] = []
    for idx, row in enumerate(sky_raw.get("item") or [], start=1):
        if not isinstance(row, Mapping):
            continue
        code = _clean_code(row.get("thscode"))
        if not code:
            continue
        rank_raw = row.get("rank")
        rank = int(rank_raw) if isinstance(rank_raw, (int, float)) and not isinstance(rank_raw, bool) else idx
        chg_raw = row.get("rank_change")
        rank_change = int(chg_raw) if isinstance(chg_raw, (int, float)) and not isinstance(chg_raw, bool) else 0
        row_out = {
            "thscode": code,
            "name": str(row.get("name") or code).strip(),
            "rank": rank,
            "heat": _to_float(row.get("heat")),
            "rank_change": rank_change,
            "rank_trend": str(row.get("rank_trend") or "flat"),
        }
        if not public:
            row_out["is_mine"] = code in owned
        sky_items.append(row_out)
    if public:
        sky_items.sort(key=lambda x: x["rank"])
    else:
        sky_items.sort(key=lambda x: (0 if x["is_mine"] else 1, x["rank"]))
    sky_items = sky_items[:15]

    ano_items: list[dict[str, Any]] = []
    for row in ano_raw.get("item") or []:
        if not isinstance(row, Mapping):
            continue
        code = _clean_code(row.get("thscode"))
        if not code:
            continue
        summary = " ".join(str(row.get("analysis_content") or "").split())[:160]
        if not summary:
            continue
        row_out = {
            "thscode": code,
            "name": str(row.get("stock_name") or row.get("name") or code).strip(),
            "summary": summary,
        }
        if not public:
            row_out["is_mine"] = code in owned
        ano_items.append(row_out)
    if not public:
        ano_items.sort(key=lambda x: (0 if x["is_mine"] else 1))
    ano_items = ano_items[:20]

    mine_hits = (
        0
        if public
        else sum(1 for x in sky_items if x.get("is_mine")) + sum(1 for x in ano_items if x.get("is_mine"))
    )
    return {
        "skyrocket": sky_items,
        "anomalies": ano_items,
        "mine_hits": mine_hits,
        "fetched_at": _now_sh_iso(),
    }


def build_daily_brief(
    overview: Mapping[str, Any] | None,
    radar: Mapping[str, Any] | None,
    *,
    sim_portfolio: Mapping[str, Any] | None = None,
    local_holdings: Iterable[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """生成结构化每日决策日报（Markdown 预览 + 精简飞书纯文本）。"""
    ov = overview if isinstance(overview, Mapping) else {}
    rd = radar if isinstance(radar, Mapping) else {}
    date_str = str(ov.get("date") or datetime.now(SH_TZ).strftime("%Y-%m-%d"))
    phase = _SESSION_LABEL.get(str(ov.get("session") or ""), "实时")
    direction = ov.get("direction") or "方向待定"
    heat = ov.get("heat") or "待更新"

    title = f"A股决策日报 · {date_str}（{phase} · 指数{direction} · 情绪{heat}）"
    lines: list[str] = [title, ""]

    # 一、大盘风向与热度
    lines.append("【一、大盘风向与热度】")
    all_indices = [*(ov.get("indices") or []), *(ov.get("extra_indices") or [])]
    if all_indices:
        parts = []
        for idx_row in all_indices:
            pct = _to_float(idx_row.get("pct"))
            pct_s = f"{pct:+.2f}%" if pct is not None else "--"
            parts.append(f"{idx_row.get('name')} {pct_s}")
        lines.append("指数：" + " ｜ ".join(parts))
    else:
        lines.append("指数：当前休市或数据暂缺")

    b = ov.get("breadth") if isinstance(ov.get("breadth"), Mapping) else None
    if b:
        med = _to_float(b.get("median_pct"))
        med_s = f"{med:+.2f}%" if med is not None else "--"
        lines.append(
            f"广度：两市成交 {_fmt_yi(b.get('total_turnover_yi'))} · 上涨 {b.get('up', '--')} / "
            f"下跌 {b.get('down', '--')} / 平盘 {b.get('flat', '--')} · 中位数 {med_s}"
        )

    lu = ov.get("limit_up")
    ld = ov.get("limit_down")
    lb = ov.get("limit_break")
    br = _to_float(ov.get("break_rate_pct"))
    mb = ov.get("max_board")
    br_s = f"（{br:.1f}%）" if br is not None else ""
    mb_s = f"{mb}板" if mb else "--"
    lines.append(
        f"情绪：涨停 {lu if lu is not None else '--'} 家 / 跌停 {ld if ld is not None else '--'} 家 / "
        f"炸板 {lb if lb is not None else '--'} 家{br_s} / 最高连板 {mb_s}"
    )

    themes = ov.get("hot_themes") or []
    if themes:
        t_parts = []
        for t in themes[:5]:
            ldrs = "/".join((t.get("leaders") or [])[:2])
            suffix = f"({ldrs})" if ldrs else ""
            t_parts.append(f"{t.get('theme')} {t.get('count')}家{suffix}")
        lines.append("主线：" + "、".join(t_parts))
    lines.append("")

    # 二、飙升与异动雷达
    lines.append("【二、飙升与异动催化雷达】")
    sky = rd.get("skyrocket") or []
    if sky:
        s_parts = []
        for row in sky[:5]:
            tag = "[持仓]" if row.get("is_mine") else ""
            chg = int(row.get("rank_change") or 0)
            chg_s = f"↑{chg}" if chg > 0 else f"↓{abs(chg)}" if chg < 0 else "持平"
            s_parts.append(f"{tag}{row.get('name')}({row.get('thscode')} {chg_s})")
        lines.append("热度飙升：" + "、".join(s_parts))
    else:
        lines.append("热度飙升：暂无数据")

    anomalies = rd.get("anomalies") or []
    mine_anomalies = [a for a in anomalies if a.get("is_mine")]
    pick_anomalies = mine_anomalies[:5] if mine_anomalies else anomalies[:3]
    if pick_anomalies:
        lines.append("重点异动：" if mine_anomalies else "市场异动摘要：")
        for a in pick_anomalies:
            tag = "[持仓]" if a.get("is_mine") else ""
            lines.append(f"- {tag}{a.get('name')}({a.get('thscode')}): {str(a.get('summary') or '')[:90]}")
    else:
        lines.append("公告异动：暂无命中")
    lines.append("")

    # 三、持仓与风控状态
    lines.append("【三、持仓与风控状态】")
    sim_summary = (sim_portfolio or {}).get("summary") if isinstance(sim_portfolio, Mapping) else None
    sim_positions = (sim_portfolio or {}).get("positions") if isinstance(sim_portfolio, Mapping) else None
    if isinstance(sim_summary, Mapping):
        eq = _to_float(sim_summary.get("total_equity"))
        cash = _to_float(sim_summary.get("cash"))
        pos_pct = _to_float(sim_summary.get("position_pct"))
        pnl = _to_float(sim_summary.get("total_pnl"))
        pnl_pct = _to_float(sim_summary.get("total_pnl_pct"))
        lines.append(
            f"AI模拟仓：总资产 {eq:,.2f} 元 · 现金 {cash:,.2f} 元（仓位 {pos_pct:.1f}%）· "
            f"累计盈亏 {pnl:+,.2f} 元（{pnl_pct:+.2f}%）"
            if (eq is not None and cash is not None and pos_pct is not None and pnl is not None and pnl_pct is not None)
            else "AI模拟仓：数据加载中"
        )
    if isinstance(sim_positions, list) and sim_positions:
        alerts_txt: list[str] = []
        for p in sim_positions:
            if not isinstance(p, Mapping):
                continue
            px = _to_float(p.get("last_price"))
            st = _to_float(p.get("stop_price"))
            tg = _to_float(p.get("target_price"))
            nm = p.get("name") or p.get("thscode")
            if px and st and px <= st:
                alerts_txt.append(f"{nm}(破止损 {st})")
            elif px and tg and px >= tg * 0.99:
                alerts_txt.append(f"{nm}(近止盈 {tg})")
        if alerts_txt:
            lines.append("模拟仓提醒：" + "、".join(alerts_txt))
        else:
            lines.append(f"模拟仓跟踪：{len(sim_positions)} 只持仓，暂未触及止损或止盈位")

    if local_holdings is not None:
        lh_list = list(local_holdings)
        if lh_list:
            lines.append(f"本地实盘仓：正在跟踪 {len(lh_list)} 只持仓（仅供风控观察）")

    lines.append("")
    lines.append("免责声明：以上为公开行情与本地记录自动汇总，仅供参考，不构成投资建议。")

    full_text = "\n".join(lines)
    feishu_text = full_text[:2150] + ("\n...(已截断)" if len(full_text) > 2150 else "")
    return {
        "date": date_str,
        "title": title,
        "markdown": full_text,
        "feishu_text": feishu_text,
        "stats": {
            "skyrocket_count": len(sky),
            "anomaly_count": len(anomalies),
            "mine_hits": int(rd.get("mine_hits") or 0),
        },
        "generated_at": _now_sh_iso(),
    }
