<div align="center">

# ashare-ai-quant

**A 股 AI 量化看盘与复盘台 · 本地优先 · 零重型依赖 · 集成清华 Kronos K 线大模型**

China A-Share AI Quant Dashboard powered by **Kronos K-Line Foundation Model**, **TradingView Lightweight Charts**, **Qlib Factors**, **HRP Portfolio Optimization**, **QuantStats**, **DuckDB/SQLite**, and **Local Sim Portfolio**

<p>
  <a href="https://freetrymyleft.github.io/ashare-ai-quant/"><img alt="Live Demo" src="https://img.shields.io/badge/%F0%9F%9A%80_Live_Demo-%E5%9C%A8%E7%BA%BF%E4%BD%93%E9%AA%8C-FF5A4E?style=for-the-badge" /></a>
  <a href="https://freetrymyleft.github.io/ashare-ai-quant/media/ashare-ai-quant-walkthrough-2x-sub.mp4"><img alt="Video Demo" src="https://img.shields.io/badge/%F0%9F%8E%AC_2x_Video-%E5%85%A8%E5%8A%9F%E8%83%BD%E6%BC%94%E7%A4%BA-0EA5E9?style=for-the-badge" /></a>
</p>

<p>
  <img alt="Python" src="https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white" />
  <img alt="Frontend" src="https://img.shields.io/badge/Frontend-Vite_%2B_TypeScript-3178C6?logo=typescript&logoColor=white" />
  <img alt="Dependencies" src="https://img.shields.io/badge/Core_Deps-Stdlib_%2B_NumPy-0A9396" />
  <img alt="Kronos" src="https://img.shields.io/badge/Kronos-MPS_%2F_CUDA_%2F_CPU-F59E0B" />
  <img alt="Tests" src="https://img.shields.io/badge/Unit_Tests-428_Passing-22C55E" />
  <img alt="License" src="https://img.shields.io/badge/License-AGPL--3.0_%7C_Open--Core-EF4444" />
  <img alt="Privacy" src="https://img.shields.io/badge/Mode-Local--First_%26_No_Broker-6366F1" />
</p>

<sub>在线体验基于脱敏公开市场快照，零登录直接交互（持仓与模拟仓均为虚构演示数据，不连实盘）。</sub>

<p>
  <a href="#为什么选择-ashare-ai-quant">核心亮点</a> ·
  <a href="#系统全景架构">架构图</a> ·
  <a href="#核心能力">核心能力</a> ·
  <a href="#界面预览">界面预览</a> ·
  <a href="#快速开始">快速开始</a> ·
  <a href="#启用-kronos-本地大模型可选">Kronos 启用</a>
</p>

</div>

---

## 为什么选择 ashare-ai-quant？

市面上很多量化框架要么动辄数 GB 依赖装半天，要么只给代码没有看盘和复盘闭环，或者把你的持仓数据上传云端。本项目主打 **「装完就用、看盘-预演-风控-复盘闭环、持仓数据 100% 留本机」**：

- **零重型框架 10 秒启动**：核心仅需 `Python 3 + 标准库 + NumPy`，前端已预编译为 `dashboard/dist/`（日常启动无需 Node），开发时可在 `dashboard/frontend/` 用 Vite + TypeScript 模块化扩展；可选引擎（`torch`/`Kronos`、`duckdb`、`skfolio`、本地 OpenAI 兼容 LLM）缺失时全部自动优雅回退。
- **清华 Kronos K 线大模型全站融入**：隔离 `uv` 虚拟环境 + 子进程推理，Apple Silicon MPS 下单股/6 大指数仅需 1.6~4.7 秒，优先读取本地权重并给出 **防守位 / 止损位 / 止盈位 / 盈亏比 / 白话操作建议**。
- **真本地、零实盘风险**：不连接任何真实券商交易账户，所有持仓、模拟账本、本地埋点与数仓文件均落在 `.gitignore` 保护的本机目录中，服务端接口带跨站与私人视图校验。
- **盘前-盘中-盘后自动闭环**：交易日 `09:26` 竞价异动、`15:05` 收盘日报、`15:10` 大盘 + 持仓 + 模拟仓 Kronos 预演，可选一键推送飞书。

## 系统全景架构

```mermaid
flowchart LR
    A["多行情源容灾<br/>新浪 / 腾讯 / 东财 / 同花顺"] --> B["核心服务 server.py<br/>缓存 · 跨站与隐私校验"]
    B --> C1["Kronos K 线大模型<br/>MPS / CPU 隔离推理"]
    B --> C2["Qlib 因子实验室<br/>RankIC · TopK-Dropout"]
    B --> C3["HRP 风险平价配权<br/>skfolio / 纯 NumPy"]
    B --> C4["QuantStats & 风控闸门<br/>T+1 · 涨跌停 · 休市防误报"]
    B --> C5["本地 SQL 数仓<br/>DuckDB / SQLite WAL"]
    B --> C6["本地 LLM 轻量 Harness<br/>只读工具 · SSE 轨迹 · 识图配置"]
    C1 & C2 & C3 & C4 & C5 & C6 --> D["Vite + TypeScript 工作台<br/>TradingView K 线 · 悬浮窗 AI 助手"]
    B --> E["交易日定时调度器<br/>09:26 / 15:05 / 15:10 → 飞书"]
```

## 核心能力

| 模块 | 能力亮点 | 核心文件 |
| --- | --- | --- |
| **悬浮窗 AI 统计与识图助手（轻量 Harness）** | 非遮挡可拖拽/缩放/放大悬浮窗，支持 **全站精确统计问答**、**6 个严格只读工具**（SQL 数仓、个股近 5 日 K 线、热股明暗资金流、热门行业/概念板块、Kronos 误差复盘与纠偏画像、真实交割单战绩周期）、**SSE 实时执行轨迹与可折叠思考过程**、**纯 DOM 安全 Markdown 渲染**、**`localStorage` 多会话与上下文轮数管理**，以及 **截图上传/`Ctrl/Cmd+V` 粘贴识别配置**（持仓/自选/设置/交割单）；未填 Key 或超时自动降级本地统计报告 | [llm_assistant.py](dashboard/llm_assistant.py)、[aiFloatAssistant.ts](dashboard/frontend/src/modules/aiFloatAssistant.ts)、[renderMarkdown.ts](dashboard/frontend/src/utils/renderMarkdown.ts) |
| **交割单导入与持仓区间 AI 复盘** | 兼容同花顺/东财/华泰/招商/中信等 CSV/TSV（自动识别 UTF-8 / GBK / GB18030）、粘贴表格、手动录入与截图识别；**FIFO 自动撮合买卖持仓周期**，精确计算 **最大浮盈 MFE / 最大回撤 MAE / 卖出后 5 日涨跌（卖飞 vs 规避回调）/ 同期上证超额收益 Alpha**，自动对齐 `[买入-3d, 卖出+3d]` 消息面时间线并生成 4 段结构化 AI 复盘 | [delivery_review.py](dashboard/delivery_review.py)、[deliveryReviewPanel.ts](dashboard/frontend/src/modules/deliveryReviewPanel.ts) |
| **授权码公网体验网关（Open-Core）** | 公开网页（GitHub Pages）默认纯离线脱敏快照；作者可通过独立 `8788` 沙盒端口 + Cloudflare Tunnel 临时共享本机 Kronos 与受控 LLM 算力，强制 **高熵授权码（SHA-256 落盘、限期/限次/可吊销）、IP 滑窗限流、并发锁与白名单硬隔离**，绝不触碰私人持仓/模拟仓/数仓；内置 `.private-core/` 私有策略内核覆盖钩子 | [public_gateway.py](dashboard/public_gateway.py)、[private_plugins.py](dashboard/private_plugins.py)、[start_public_demo_server.sh](scripts/start_public_demo_server.sh) |
| **Kronos K 线大模型全站预演 & 在线自动纠偏** | 覆盖 **个股 K 线**、**6 大指数大盘预演**、**本地持仓 / AI 模拟仓 / 每日推荐股 / 自选股** 一键批量预演；内置 **90 日稳健归一化 + 中位数采样聚合 + 首日锚定与 A 股涨跌停物理夹逼**（消除反归一化跳变）；并配套 **误差复盘账本与在线滚动纠偏闭环**（盘中实时对比、收盘后 `15:00` 自动结算，满 3 条样本自动开启 **EWMA 残差平移 + 区间自适应放宽 + 低置信降权**，直观对比原始 vs 纠偏后 MAE） | [kronos_forecast.py](dashboard/kronos_forecast.py)、[kronos_worker.py](dashboard/kronos_worker.py)、[kronos_eval.py](dashboard/kronos_eval.py)、[kronosEvalPanel.ts](dashboard/frontend/src/modules/kronosEvalPanel.ts) |
| **随大盘自动变色主题 & 6 组工作台** | 默认开启「随大盘自动」皮肤：**涨了东方漆金 / 跌了赛博朋克 / 震荡曜石黑金**（可随时手动锁定）；左侧收口为 6 组导航 + `⌘K` 全局命令面板；前端采用 Vite + TypeScript 预编译托管（`/assets/*` 长期强缓存 + 防路径穿越，保留 `index.html` 兜底）；打开默认随机抽持仓看 K 线并支持「随机看持仓」一键切换 | [dashboard/frontend/](dashboard/frontend/)、[server.py](dashboard/server.py)、[fast_quotes.py](dashboard/fast_quotes.py) |
| **大盘热度全景、日报与情报中心** | 顶部 6 大指数、两市成交额、7 档涨跌分布柱状图、涨跌停/炸板率与热门主线；热股榜接入 **明盘主力/暗盘（中单代理）实时资金流** 与共振/明出暗吸信号；支持每日决策日报与飞书推送；情报中心含行业/概念排行穿透、7×24 快讯、竞价抢筹与严重异动红线 | [market_overview.py](dashboard/market_overview.py)、[daily_brief.py](dashboard/daily_brief.py)、[market_intel.py](dashboard/market_intel.py) |
| **TradingView 交互 K 线、个股诊断与排雷** | 集成 TradingView Lightweight Charts v4.2.1（自适应三套主题，离线自动回退 Canvas），同屏叠加成本线/防守线/止损止盈线、模拟仓买卖点标记与 Kronos 预测带；顶部搜索任意个股即自动弹出 **独立「四层入场门控 + 策略推荐分诊断 + Kronos 5/10 日预测计划」卡片**（免加自选，联动 K 线），下方直连核心财报与新闻时间线 | [stockInsightPanel.ts](dashboard/frontend/src/modules/stockInsightPanel.ts)、[entry_gates.py](dashboard/entry_gates.py)、[market_intel.py](dashboard/market_intel.py) |
| **分板块 AI 选股、后验胜率榜与 HRP 配权** | 行业强弱 + 量价突破/缩量回踩（含 **收阳/长下影止跌确认**，过滤阴线接飞刀）+ 估值/热度打分 + 23 册投资经典 AI 复审；内置 **1 / 3 / 5 / 10 日分周期后验胜率榜**（扣费胜率、均值、中位与最差一成 P10，按策略对比）；AI 模拟仓支持 **锁定止损计划**（只许上移、禁止下移/清空/解锁，满 7 日提示复核）、**大盘/情绪红灯禁买**（不拦止损卖出）与 **单笔最低 2500 元防低佣损耗保护**；内置 HRP 层次风险平价配权（优先 `skfolio`，未装自动回退纯 NumPy） | [pickHorizonsPanel.ts](dashboard/frontend/src/modules/pickHorizonsPanel.ts)、[pick_tracking.py](dashboard/pick_tracking.py)、[pick_strategy.py](dashboard/pick_strategy.py)、[sim_portfolio.py](dashboard/sim_portfolio.py)、[portfolio_opt.py](dashboard/portfolio_opt.py) |
| **模拟仓、智能风控与定时调度** | 100 股一手 / T+1 / 佣金印花税 / 涨跌停拦截；**盘中严格 5 分钟防过期，午休/收盘后/周末自动放宽至最近 4 天收盘价不再误报**；QuantStats 绩效与沪深300超额收益；交易日 `09:26` / `15:05` / `15:10` 自动任务与快照回填 | [sim_portfolio.py](dashboard/sim_portfolio.py)、[position_risk.py](dashboard/position_risk.py)、[perf_metrics.py](dashboard/perf_metrics.py)、[brief_scheduler.py](dashboard/brief_scheduler.py) |
| **四维复盘、Qlib 因子与本地数仓** | 整合 Qlib 低乖离反转 RankIC 体检与 Vibe 投研工作台；本地数仓支持只读 SQL 秒查（优先 DuckDB，未装回退 SQLite WAL）；附带纯本地隐私友好功能热度埋点 | [qlib_factors.py](dashboard/qlib_factors.py)、[auto_review.py](dashboard/auto_review.py)、[vibe](dashboard/vibe/README.md)、[local_warehouse.py](dashboard/local_warehouse.py)、[analytics.py](dashboard/analytics.py) |

## 界面预览

### 🎬 全功能 2 倍速操作演示（2 分 05 秒 · 中文字幕）

- **在线直接播放（GitHub Pages）**：https://freetrymyleft.github.io/ashare-ai-quant/media/ashare-ai-quant-walkthrough-2x-sub.mp4
- **仓库原文件**：[docs/media/ashare-ai-quant-walkthrough-2x-sub.mp4](docs/media/ashare-ai-quant-walkthrough-2x-sub.mp4)（`1440×900` · 2x 加速 · 内嵌中文字幕）
- 覆盖大盘与 Kronos 6 指数预演、个股 K 线与搜索推荐诊断、热点资金流、AI 选股/模拟仓/交割单复盘、悬浮窗 AI 助手等核心流程。

### 1. 今日大盘 + Kronos 6 指数预演（随大盘下跌自动切换赛博朋克主题）
![今日大盘与Kronos 6指数预演](docs/screenshots/05-market-kronos-cyberpunk.png)

### 2. TradingView K 线叠加 Kronos AI 预测区间与止盈/防守/止损三线
![TradingView K线叠加Kronos预测](docs/screenshots/06-kline-kronos-overlay.png)

### 3. 市场情报中心（行业/概念板块排行与成分股穿透）
![市场情报中心板块排行](docs/screenshots/07-market-intel-sectors.png)

<details>
<summary>查看更多页面预览（每日推荐股 / Qlib 因子实验室 / AI 自动复盘）</summary>

#### 每日推荐股（分板块多维观察 + 23 册书 AI 复审）
![每日推荐股](docs/screenshots/01-daily-picks.png)

#### 个股行情与 K 线看板（历史版本）
![个股与K线](docs/screenshots/02-stock-kline.png)

#### Qlib 因子实验室（低乖离反转 RankIC 体检 + TopK-Dropout）
![Qlib因子实验室](docs/screenshots/03-qlib-factor-lab.png)

#### AI 自动复盘（四维系统综合复盘分）
![AI自动复盘](docs/screenshots/04-ai-auto-review.png)

</details>

## 快速开始

### 1. 基础启动（零重型依赖，10 秒跑起）

```bash
# 克隆仓库
git clone https://github.com/freetryMyleft/ashare-ai-quant.git
cd ashare-ai-quant

# 启动本地看盘服务（默认监听 http://127.0.0.1:8787）
python3 -B dashboard/server.py

# 可选：启用本机书目检索与 AI 复审通道
RISK_SAG_FAST=1 RISK_NEON_CLI=1 python3 -B dashboard/server.py
```

### 2. 启用 Kronos 本地大模型（可选）

不安装也可正常使用全部功能（预测接口会自动回退内置 NumPy 统计基线）。如需开启真实 Kronos 推理（支持 Apple Silicon MPS / CUDA / CPU）：

```bash
# 1) 稀疏拉取 Kronos model/ 源码（已加入 .gitignore）
git clone --depth 1 --filter=blob:none --sparse https://github.com/shiyu-coder/Kronos.git dashboard/.kronos-repo
git -C dashboard/.kronos-repo sparse-checkout set model

# 2) 用 uv 创建独立 Python 3.12 虚拟环境，避免污染主服务
uv venv --python 3.12 dashboard/.kronos-env
uv pip install --python dashboard/.kronos-env/bin/python torch numpy pandas einops huggingface_hub safetensors tqdm

# 3) 国内网络可预走 hf-mirror.com 下载权重（完成后永久优先读本地缓存）
HF_ENDPOINT=https://hf-mirror.com dashboard/.kronos-env/bin/python -c \
  "from huggingface_hub import snapshot_download; [snapshot_download(r, allow_patterns=['*.json','*.safetensors']) for r in ['NeoQuasar/Kronos-small','NeoQuasar/Kronos-Tokenizer-base']]"
```

### 3. 前端 TypeScript 开发与构建（可选）

日常运行直接用已预编译好的 `dashboard/dist/`，无需 Node；仅在修改 `dashboard/frontend/` 源码时需要：

```bash
npm --prefix dashboard/frontend install
npm --prefix dashboard/frontend run dev        # 本地热更新调试（代理 /api 到 8787）
npm --prefix dashboard/frontend run typecheck  # 严格 TypeScript 类型检查
npm --prefix dashboard/frontend run build      # 重新产出 dashboard/dist/
```

### 4. 授权码公网体验沙盒（可选，向受邀朋友共享本机算力）

GitHub Pages 默认纯离线脱敏演示；如需临时开放本机 Kronos 与受控 LLM 给受邀测试者：

```bash
# 1) 签发临时授权码（仅存 SHA-256 哈希，限期 24 小时、限 30 次算力调用）
python3 dashboard/public_gateway.py issue --label 体验者 --hours 24 --max-calls 30
# 查看 / 审计操作日志 / 吊销
python3 dashboard/public_gateway.py list
python3 dashboard/public_gateway.py logs --limit 50        # 支持 --label 体验者 / --kind llm 过滤
python3 dashboard/public_gateway.py revoke --code AQ-XXXX-XXXX

# 2) 一键启动隔离沙盒端口（8788）+ Cloudflare 临时隧道并自动打印完整直达链接（需 brew install cloudflared）
bash scripts/start_public_demo_server.sh --tunnel --code AQ-XXXX-XXXX

# 也可以分开启动（只启本地 8788，再另开终端跑 cloudflared tunnel --url http://127.0.0.1:8788）
./scripts/start_public_demo_server.sh
```

之后访客可在在线 Demo 顶栏点击 **「🔑 输入授权码连真机模型」** 填入地址与授权码，或直接打开 `https://freetrymyleft.github.io/ashare-ai-quant/?api=<隧道地址>&code=<授权码>`（前端读取后自动擦除 URL 中的授权码）。

### 5. 运行单元测试

```bash
# 当前共 428 项单元测试全部通过
python3 -m unittest discover -s dashboard/tests -q
```

## 开源协议（Open-Core）

本项目采用 **Open-Core（开源外壳 + 私留策略内核）** 模式，公开代码遵循 **[GNU AGPL-3.0](LICENSE)**：
- 欢迎个人学习、研究、复盘与开源共建；任何修改并对外提供网络服务的衍生版本必须按 AGPL-3.0 开源。
- 闭源商业化部署或套壳服务需取得作者书面商业授权。
- 高价值私有选股权重、因子组合与风控参数可放在已 `.gitignore` 的 `dashboard/.private-core/strategy_overrides.json` 中，通过 [private_plugins.py](dashboard/private_plugins.py) 动态覆盖公开默认参数。

## 架构文档与致谢

- [五大开源量化系统综合集成蓝图（QUANT_INTEGRATION_CONTEXT.md）](dashboard/QUANT_INTEGRATION_CONTEXT.md)：以 QuantConnect / LEAN 五层架构整合 Qlib、RQAlpha、Backtrader、vn.py 思路的设计与 5 年实测基线。
- [Vibe 投研工作台说明（dashboard/vibe/README.md）](dashboard/vibe/README.md)：Vibe-Trading 因子库、研究团队模板及许可说明。
- 感谢开源项目 [Kronos](https://github.com/shiyu-coder/Kronos)（MIT）、[TradingView Lightweight Charts](https://github.com/tradingview/lightweight-charts)、[Qlib](https://github.com/microsoft/qlib)、[QuantStats](https://github.com/ranaroussi/quantstats)、[skfolio](https://github.com/skfolio/skfolio)、[DuckDB](https://github.com/duckdb/duckdb)。

## 技术栈

- **后端**：Python 3 + 标准库 + NumPy（可选：`torch`+Kronos、`duckdb`、`skfolio`、本地 OpenAI 兼容 LLM；缺失自动回退）
- **前端**：Vite + TypeScript（`dashboard/frontend/` → 预编译 `dashboard/dist/`，保留 `dashboard/index.html` 兜底）+ TradingView Lightweight Charts v4.2.1（离线回退 Canvas）
- **数据源**：新浪 / 腾讯 / 东方财富 / 同花顺 `hithink-finance`

## 免责声明

本项目仅用于量化研究、策略回测与模拟演练，不构成任何实际投资或买卖建议，不连接真实券商交易账户。Kronos 预测仅基于历史量价序列，不包含公告、突发消息与政策面变化。
