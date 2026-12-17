# 风险解读后端与可选 Neon 适配说明

本文档说明第二期风险解读接口 `POST /api/risk-explanation` 的输入边界、证据延迟接入逻辑、可选 `RISK_NEON_CLI=1` 受限本机通道、可选 HTTP 适配与离线测试方式。

## 1. 接口契约（`POST /api/risk-explanation`）

- 仅接受同源 JSON POST 请求，跨站请求（非法 `Origin`、`Sec-Fetch-Site: cross-site` 或跨站 `Referer`）直接返回 `403`。
- 必须携带 `Content-Type: application/json`，请求体上限为 `1024` 字节（超限返回 `413`）。
- 请求 JSON 仅允许 `event` 和 `period` 两个字段，严禁传入标的、价格、份额、成本、持仓、账号、自定义提示词或命令参数：
  ```json
  {"event": "below", "period": "snapshot"}
  ```
  - `event` 白名单：`touch`、`below`、`recovered`
  - `period` 白名单：`snapshot`
- 响应沿用看盘后端统一结构 `ok` / `data` / `error` / `fetched_at`，成功时 `data` 为：
  ```json
  {
    "source": "static",
    "mode": "rules",
    "summary": "...",
    "evidence": [
      {"book": "笑傲牛熊", "locator": "第231至232页", "point": "..."}
    ],
    "warning": ""
  }
  ```
  - `source`：`static` 或 `sag2`
  - `mode`：`rules`（默认本地规则）或 `neon`（显式启用且通过护栏校验）

## 2. 模块协作与降级规则

- `dashboard/risk_explanation.py` 导出 `explain(event, period)` 返回完整 `data`。
- 在调用时延迟导入 `dashboard/risk_evidence.py` 并调用其 `get_evidence(event, period)`：
  - 若 `risk_evidence.py` 尚未就绪、调用抛异常或返回字段不合规，自动安全降级为内置静态依据（`source: "static"`），并在 `warning` 中提示。
  - 检索或解读均不参与本地金额计算、触发判定或去重，也不阻塞本地提醒。

## 3. 可选本机受限通道：`RISK_NEON_CLI=1`（默认关闭）

本通道仅在用户主动点击解读触发 `POST /api/risk-explanation` 时执行，且默认关闭（保持 `mode: "rules"`）。

### 启用方式（由本机用户手动实测时开启）

```bash
RISK_NEON_CLI=1 python3 dashboard/server.py
```

可选环境变量：

| 环境变量 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `RISK_NEON_CLI` | 是 | 关闭 | 设为 `1` 或 `true` 开启受限本机 `agy` CLI 通道 |
| `RISK_NEON_CLI_TIMEOUT_SEC` | 否 | `40.0` | 子进程总超时秒数（范围 `0 < t <= 60`，超时立即 `kill`） |
| `RISK_NEON_CLI_CACHE_TTL_SEC` | 否 | `300.0` | 单事件成功结果缓存秒数（`0` 关闭缓存，上限 `3600`） |

### 安全与隔离约束

1. **固定可执行路径与锁定参数**：仅调用固定绝对路径 `~/.local/bin/agy`（不做 `PATH` 搜索、不可通过环境变量覆盖路径），参数锁定为：
   `--model "Gemini 4 Neon (Medium)" --mode plan --sandbox --disable-slash-commands --print-timeout 35s --print <受控提示词>`。
   严禁添加任何自动批准权限参数，不调用其他工具，绝不为浏览器提供任意命令或任意提示词接口。
2. **进程隔离与防并发**：每次在独立临时空目录（`tempfile.TemporaryDirectory`）中以 `shell=False`、`stdin=DEVNULL` 执行，退出后清理目录；进程级互斥锁保证同一时刻最多运行 1 个 CLI 子进程，并发请求不排队阻塞，立即安全回落 `mode: "rules"`；超时立即强杀子进程并回落。
3. **严格受限传参**：只按白名单 `event`/`period`、23 册固定书名与规范化末尾行号（如从 `17 日本蜡烛图技术新解（精读笔记） / 一、标题（L11-L13）` 提取并规范化为 `L11-L13`，丢弃所有标题与自由文本）传参，并按命中关键词（假突破、支撑窗口、风险预算、止损）映射不同固定简短释义，无匹配则标明「通用规则」。**绝不转发上游原文、标题、用户输入、本地文件内容或账户信息**；若无合格证据定位则直接回落 `mode: "rules"`，不把未命中的书冒充检索引用。
4. **单事件缓存**：仅缓存通过护栏校验的 `neon` 成功结果；失败、超时、并发拒绝或校验未通过均不缓存并自动回落 `mode: "rules"`。

## 4. 可选 HTTP Neon 适配（默认关闭）

当 `RISK_NEON_CLI` 未开启时，仍兼容上一轮显式配置的 HTTP 适配（默认关闭，不猜测地址或凭据）：

| 环境变量 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `RISK_EXPLANATION_NEON_ENABLED` | 是 | 关闭 | 设为 `1` 或 `true` 才启用 HTTP 适配 |
| `RISK_EXPLANATION_NEON_ENDPOINT` | 启用时必填 | 无（不猜测） | 完整 `https://...` 或本机 `http://127.0.0.1:...` 接口地址 |
| `RISK_EXPLANATION_NEON_API_KEY` | 启用时必填 | 无（不读取文件） | 接口鉴权密钥，绝不写入日志或错误响应 |
| `RISK_EXPLANATION_NEON_MODEL` | 否 | `gemini-4-neon` | 模型标识 |
| `RISK_EXPLANATION_NEON_THINKING_LEVEL` | 否 | `LOW` | 思考档位（仅允许 `LOW`/`MEDIUM`/`HIGH`/`XHIGH`） |
| `RISK_EXPLANATION_NEON_PROTOCOL` | 否 | `gemini_generate_content` | 支持 `gemini_generate_content` 或 `interactions` |
| `RISK_EXPLANATION_NEON_AUTH_HEADER` | 否 | `x-goog-api-key` | 支持 `x-goog-api-key` 或 `Authorization` |
| `RISK_EXPLANATION_NEON_TIMEOUT_SEC` | 否 | `5.0` | 请求超时秒数（上限 `15.0`） |

## 5. 输出后置护栏（CLI 与 HTTP 共用）

1. 模型必须按固定 JSON 返回 `{"summary": "...", "citations": [{"book": "...", "locator": "..."}]}`。
2. `citations` 中每条 `(book, locator)` 必须精确命中本次核对证据，且 `summary` 必须显式提及已核对书名。
3. 禁止引入证据之外的任何新数字。
4. 禁止输出任何买入、卖出、加减仓、清仓或下单指令。
5. 任一校验失败均安全回落本地规则（`mode: "rules"`），不透出违规原文。

## 6. 离线验证命令

在项目根目录运行全量风控与解读模拟测试（不实调 `agy`，不发外部请求）：

```bash
python3 -m unittest discover -s dashboard/tests -v
```

> 说明：离线模拟测试仅验证接口契约、受限命令构造、隔离与防并发、护栏与回落逻辑，真实 `RISK_NEON_CLI=1` 联调由用户在本机环境实测确认。
