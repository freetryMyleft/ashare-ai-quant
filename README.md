# ashare-ai-quant

A 股 AI 量化看盘与复盘台 | China A-Share AI Quant Dashboard (TradingView K-Line, Market Intel & Radar, Qlib Alpha158 Factors, HRP Portfolio Opt, QuantStats Perf, DuckDB/SQLite Warehouse & Sim Portfolio)

## 核心能力

- **精简 6 组工作台与三套主题皮肤**（[server.py](dashboard/server.py)、[index.html](dashboard/index.html)）：左侧导航收口为「持仓与模拟 / AI 选股 / 个股K线 / 市场情绪 / 投研工作台 / 复盘与数仓」6 组 + 顶部二级切页；支持东方漆金 / 曜石黑金 / 赛博朋克 HUD 三套主题、`⌘K` 全局搜索与快捷键、多行情源自动容灾（[fast_quotes.py](dashboard/fast_quotes.py)）。
- **大盘热度全景、每日决策日报与市场情报中心**（[market_overview.py](dashboard/market_overview.py)、[daily_brief.py](dashboard/daily_brief.py)、[market_intel.py](dashboard/market_intel.py)）：顶部展示 6 大指数、两市成交额、7 档涨跌分布柱状图、涨跌停/炸板率与热门主线；支持一键生成每日决策简报并推送飞书；情报中心覆盖行业/概念排行与成分股穿透、7×24 快讯与热门专题、竞价抢筹/资金异动与严重异动红线监控。
- **TradingView 交互 K 线与个股排雷**（[index.html](dashboard/index.html)、[market_intel.py](dashboard/market_intel.py)）：集成 TradingView Lightweight Charts v4.2.1（自动适配三套主题，离线回退 Canvas），叠加成本线/止损线/止盈线与模拟仓买卖点标记，同屏展示个股核心财务指标、盈利趋势与资讯公告时间线。
- **分板块多维 AI 选股与 HRP 风险平价配权**（[pick_sectors.py](dashboard/pick_sectors.py)、[pick_strategy.py](dashboard/pick_strategy.py)、[ai_book_advisor.py](dashboard/ai_book_advisor.py)、[portfolio_opt.py](dashboard/portfolio_opt.py)）：支持按意图/主线共振/评分筛选，23 册投资经典 AI 复审给出入选逻辑与失效反例；内置 HRP（层次风险平价）组合配权引擎（优先调用 `skfolio`，未安装时自动回退内置纯 NumPy 实现）。
- **AI 模拟仓、QuantStats 绩效与交易日定时调度**（[sim_portfolio.py](dashboard/sim_portfolio.py)、[trade_guard.py](dashboard/trade_guard.py)、[perf_metrics.py](dashboard/perf_metrics.py)、[brief_scheduler.py](dashboard/brief_scheduler.py)）：遵循 A 股 100 股一手、T+1、佣金印花税与涨跌停风控闸门；新增夏普/索提诺/卡玛比率、最大回撤与沪深 300 超额收益等量化绩效指标；支持交易日 `09:26` / `15:05` 自动推送盘前/盘后日报与防守位告警。
- **四维复盘、Qlib 因子实验室、Vibe 投研与本地 SQL 数仓**（[qlib_factors.py](dashboard/qlib_factors.py)、[auto_review.py](dashboard/auto_review.py)、[vibe](dashboard/vibe/README.md)、[local_warehouse.py](dashboard/local_warehouse.py)、[analytics.py](dashboard/analytics.py)）：整合 Qlib 低乖离反转因子体检与 Vibe 投研工作台；新增本地数仓同步与只读 SQL 查询（优先 DuckDB，未安装时自动回退标准库 SQLite WAL）；提供纯本地隐私友好的功能热度埋点统计。

## 界面预览

### 1. 每日推荐股（分板块多维观察 + 23 册书 AI 复审）
![每日推荐股](docs/screenshots/01-daily-picks.png)

### 2. 个股行情与 K 线看板
![个股与K线](docs/screenshots/02-stock-kline.png)

### 3. Qlib 因子实验室（低乖离反转 RankIC 体检 + TopK-Dropout）
![Qlib因子实验室](docs/screenshots/03-qlib-factor-lab.png)

### 4. AI 自动复盘（四维系统综合复盘分）
![AI自动复盘](docs/screenshots/04-ai-auto-review.png)

## 架构与文档

- [五大开源量化系统综合集成蓝图（QUANT_INTEGRATION_CONTEXT.md）](dashboard/QUANT_INTEGRATION_CONTEXT.md)：记录以 QuantConnect / LEAN 五层架构整合 Qlib、RQAlpha、Backtrader、vn.py 思路的设计与 5 年实测基线。
- [Vibe 投研工作台说明（dashboard/vibe/README.md）](dashboard/vibe/README.md)：记录 Vibe-Trading 因子库、研究团队模板及许可说明。

## 技术栈

- **Python 3 + 标准库 + NumPy**（核心无需安装重型框架；可选接入 `duckdb` / `skfolio`，缺失时自动回退标准库 SQLite WAL / 纯 NumPy HRP）
- **原生 HTML / CSS / JavaScript + TradingView Lightweight Charts v4.2.1**（单页无构建打包，离线自动回退 Canvas）
- **多行情源**：新浪 / 腾讯 / 东方财富 / 同花顺 `hithink-finance`

## 快速启动

```bash
# 启动本地看盘服务（默认监听 http://127.0.0.1:8787）
python3 -B dashboard/server.py

# 可选：启用本机书目检索与 AI 复审通道
RISK_SAG_FAST=1 RISK_NEON_CLI=1 python3 -B dashboard/server.py
```

## 运行测试

```bash
# 当前共 318 项单元测试全部通过
python3 -m unittest discover -s dashboard/tests -q
```

## 免责声明

本项目仅用于量化研究、策略回测与模拟演练，不构成任何实际投资或买卖建议，不连接真实券商交易账户。
