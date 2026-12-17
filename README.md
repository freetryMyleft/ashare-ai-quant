# ashare-ai-quant

A 股 AI 量化看盘与复盘台 | China A-Share AI Quant Dashboard (Qlib Alpha158 Factors, TopK-Dropout Backtest, RQAlpha Execution Guard, vn.py Pre-Trade Risk & Sim Portfolio)

## 核心能力

- **交互式本地看盘台**（[server.py](dashboard/server.py)、[index.html](dashboard/index.html)）：覆盖个股实时行情与 K 线、涨停池、连板天梯、热股榜、龙虎榜与自选股监控。
- **分板块多维选股 + 23 册书 AI 复审**（[pick_sectors.py](dashboard/pick_sectors.py)、[pick_strategy.py](dashboard/pick_strategy.py)、[ai_book_advisor.py](dashboard/ai_book_advisor.py)）：结合行业强弱、量价突破/缩量回踩、估值与资金热度筛选候选股，再由本机 AI 结合投资经典笔记生成结构化入选逻辑与失效反例提示。
- **Qlib 轻量因子实验室**（[qlib_factors.py](dashboard/qlib_factors.py)）：基于标准库 + NumPy 流式评估 1/3/5 年全市场 RankIC、ICIR、五分层收益与 TopK-Dropout 滚动换仓，默认采用平滑 `tanh` 低乖离均值回归（`reversal`）并提供追涨动量（`momentum`）A/B 对照。
- **拟真撮合与事前风控闸门**（[trade_guard.py](dashboard/trade_guard.py)）：借鉴 RQAlpha 与 vn.py 设计，统一主板/创业板/科创板/北交所/ST 一字涨跌停与停牌拦截、单票/单板块集中度限制、单日开仓上限与回撤熔断保护。
- **AI 模拟仓与 4 维综合复盘**（[sim_portfolio.py](dashboard/sim_portfolio.py)、[replay_engine.py](dashboard/replay_engine.py)、[auto_review.py](dashboard/auto_review.py)）：严格遵循 A 股 100 股一手、T+1、佣金与印花税规则，汇总推荐跟踪、模拟执行、历史回测与 Qlib 因子健康度给出 0~100 系统综合复盘分。

## 界面预览

### 1. 每日推荐股（分板块多维观察 + 23 册书 AI 复审）
![每日推荐股](docs/screenshots/01-daily-picks.png)

### 2. 个股行情与 K 线看板
![个股与K线](docs/screenshots/02-stock-kline.png)

### 3. Qlib 因子实验室（低乖离反转 RankIC 体检 + TopK-Dropout）
![Qlib因子实验室](docs/screenshots/03-qlib-factor-lab.png)

### 4. AI 自动复盘（四维系统综合复盘分）
![AI自动复盘](docs/screenshots/04-ai-auto-review.png)

## 架构与路线图

详见 [五大开源量化系统综合集成蓝图（QUANT_INTEGRATION_CONTEXT.md）](dashboard/QUANT_INTEGRATION_CONTEXT.md)，记录了以 QuantConnect / LEAN 五层架构整合 Qlib、RQAlpha、Backtrader、vn.py 思路的设计与 5 年实测基线。

## 技术栈

- **Python 3.14 + 标准库 + NumPy**（无需安装 `pyqlib`、`backtrader`、`rqalpha`、`vnpy` 等重型框架）
- 原生 HTML / CSS / JavaScript（单页无构建打包）
- 行情数据源：同花顺 `hithink-finance` CLI

## 快速启动

```bash
# 启动本地看盘服务（默认监听 http://127.0.0.1:8787）
python3 -B dashboard/server.py

# 可选：启用本机书目检索与 AI 复审通道
RISK_SAG_FAST=1 RISK_NEON_CLI=1 python3 -B dashboard/server.py
```

## 运行测试

```bash
python3 -m unittest discover -s dashboard/tests -v
```

## 免责声明

本项目仅用于量化研究、策略回测与模拟演练，不构成任何实际投资或买卖建议，不连接真实券商交易账户。
