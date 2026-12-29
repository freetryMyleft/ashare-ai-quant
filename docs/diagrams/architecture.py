"""Run with Python 3 and the draw-diagram skill installed to refresh the README image."""
import os
import sys
from pathlib import Path

skill = Path(os.environ.get("DRAW_DIAGRAM_HOME", "~/.codex/skills/draw-diagram"))
sys.path.insert(0, str(skill.expanduser() / "scripts"))
from excalibuilder import (
    ARCH_BLUE, ARCH_GREEN, ARCH_ORANGE, ARCH_PURPLE,
    BLOCK_BLUE, BLOCK_GREEN, BLOCK_ORANGE, BLOCK_PURPLE, Excali,
)
from render_check import run


def row(diagram, y, title, palette, border, cards):
    band = diagram.band(40, y, 1000, 163, title, *palette, font=23)
    for index, (heading, *lines) in enumerate(cards):
        diagram.block(60 + 325 * index, y + 52, 310, 94, heading, lines,
                      *border, font=19, line_font=16, line_gap=23)
    return band


def branch(diagram, x, title, palette, border, cards):
    band = diagram.band(x, 256, 485, 401, title, *palette, font=23)
    for index, (heading, detail) in enumerate(cards):
        top = 310 + index * 126
        current = diagram.block(x + 20, top, 445, 77, heading, [detail],
                                *border, font=19, line_font=16)
        if index:
            diagram.arrow(previous[1]["bottom"], current[1]["top"], previous[0], current[0])
        previous = current
    return band


def main():
    diagram = Excali()
    inputs = row(diagram, 40, "数据输入与本机状态", ARCH_BLUE, BLOCK_BLUE, [
        ("多源行情", "新浪、腾讯、东方财富、同花顺", "实时报价与市场概览"),
        ("历史数据", "日线、交易日历与历史股票池", "按交易日还原 ST 和退市状态"),
        ("本机记录", "持仓、模拟账本与交割单", "DuckDB / SQLite 本地查询"),
    ])
    diagram.free_text(300, 59, "server.py  负责接口路由、行情缓存与任务调度", size=16, color="#365373")
    research = branch(diagram, 40, "策略研究与预测", ARCH_GREEN, BLOCK_GREEN, [
        ("信号生成", "量价筛选与 AI 复审  /  Kronos 预测或 NumPy 回退"),
        ("历史回放与预测跟踪", "策略按日模拟  /  预测到期后核对实际行情"),
        ("效果评估", "样本外收益与回撤  /  预测误差与基准对照"),
    ])
    trading = branch(diagram, 555, "模拟交易与风险检查", ARCH_ORANGE, BLOCK_ORANGE, [
        ("下单前检查", "核验报价时效、停牌、涨跌停与仓位限制"),
        ("模拟成交", "检查手数、资金与 T+1 可卖数量，计算费用"),
        ("记账与复盘", "更新模拟持仓和现金，记录成交与风险事件"),
    ])
    outputs = row(diagram, 710, "看盘与报告", ARCH_PURPLE, BLOCK_PURPLE, [
        ("看盘工作台", "行情、候选股与持仓风险", "Vite + TypeScript"),
        ("复盘与研究", "昨日信号、模拟交易与预测误差", "回测报告与成本敏感性分析"),
        ("定时摘要", "竞价异动、收盘日报与盘后预演", "可选飞书推送"),
    ])
    diagram.free_text(300, 729, "GitHub Pages 默认展示脱敏快照", size=16, color="#675484")
    for band, edges in (research, trading):
        x = edges["top"][0]
        diagram.arrow((x, inputs[1]["bottom"][1]), edges["top"], inputs[0], band)
        diagram.arrow(edges["bottom"], (x, outputs[1]["top"][1]), band, outputs[0])
    diagram.free_text(304, 219, "历史数据与行情", size=16, color="#465d76")
    diagram.free_text(819, 219, "报价与账户状态", size=16, color="#465d76")
    diagram.free_text(304, 673, "信号与评估结果", size=16, color="#465d76")
    diagram.free_text(819, 673, "持仓与交易记录", size=16, color="#465d76")
    assert diagram.selfcheck() == [], diagram.selfcheck()
    source = Path(__file__).with_suffix(".excalidraw")
    diagram.save(source)
    run(os.path.relpath(source))


if __name__ == "__main__":
    main()
