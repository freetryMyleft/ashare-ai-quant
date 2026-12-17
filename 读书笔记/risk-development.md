# 第一期持仓风控开发约定

## 后续开发交接

首轮后端和测试已有文件，首轮前端启动失败。以下是重新派发的前端和第二期检索、解读任务。三组已收到任务并进入 working，交付情况以文件和验证结果为准。工作区沿用下方 ID，模型指定 `gemini-4-neon`，思考强度 `medium`。

- A 本地证据与可选 SAG2 检索 `structured-agent-session-cc7a8cef-2063-4346-a57e-839ab9d1c85f`
- B 首期持仓网页及查看依据面板 `structured-agent-session-b3126fcf-1e3b-4735-ab1d-3f62cb9ebd2c`
- C 解读后端与可选 Neon 适配 `structured-agent-session-497bfc5f-8c34-4fb7-995f-a1c9420c3e9b`

共同接口 POST /api/risk-explanation 请求 JSON 仅有 event（touch、below 或 recovered）、period（snapshot），禁止传标的、价格、数量和持仓。沿用原 ok/data/error/fetched_at，data 为 {source:static或sag2,mode:rules或neon,summary:字符串,evidence:[{book:字符串,locator:字符串,point:字符串}],warning:字符串}。

接口约定 dashboard/risk_evidence.py 的 get_evidence(event, period) 返回字典 source、evidence、warning，dashboard/risk_explanation.py 的 explain(event,period) 返回完整 data。仅在用户主动查看时请求。检索失败回落静态依据，模型关闭或失败回落规则解释。两者都不得阻塞本地提醒。模拟测试不能当作外部服务已接通的证明。

## Orca Chat 任务交接

工作区 `92d3c5c0-6fdf-4dc5-93e6-235dca5193bc::/Users/zuofengchun/PycharmProjects/炒股养家`。三组均指定 `gemini-4-neon` 和 `medium`，启动回执为 `journaled`，仅表示任务已投递。

- A 后端 `structured-agent-session-b29d58de-02e4-42d0-9ce5-705a948f5900`
- B 前端 `structured-agent-session-4acf4bb4-42e1-47a9-8aee-a9a110d4c797`
- C 测试 `structured-agent-session-ff982308-c6fe-4ea0-ad28-18886a94db11`

## 工作范围

范围为现有同花顺网页「本地持仓」的开页检查及手动刷新。参考读书笔记/dashboard-guide.md。三组在同一目录并行，彼此只读。不要改仓库外的内容、配置、账户和真实持仓，不读凭据，不安装依赖，不接外部模型，不自动下单，不提交 Git。现有代码和用户修改保留。仅用模拟数据测试。

## 三组共用接口

浏览器沿用 GET /api/watchlist，后端为返回的每条 item 追加 quote_ts（该批快照原始时间，毫秒整数，未知时为 null，不用其他批次或服务器当前时间代替）。保留原字段。浏览器以同源 JSON 请求 POST /api/position-risk。请求体为 {"items":[{"thscode":"600519.SH","shares":1000,"last_price":10,"defense":9.6,"quote_ts":1797410000000}]}。价格和数量使用数字，未设防守位、无现价或无时间允许 null。不得传成本、备注或账号。

沿用服务原有 ok/data/error/fetched_at 结构，成功时 data 为 {"items":[{"thscode":"600519.SH","status":"above","distance":0.4,"amount":400}]}。顺序与请求一致。status 可取 unset（无防守位）、unknown（缺现价或时间）、stale（时间超过 300 秒或未来超过 60 秒）、above（高于）、touch（等于）、below（跌破）。按上述先后判断，前 3 种的两个数值为 null。distance 为现价减防守位的有符号差额，amount 为 distance 乘持有份额，以元计，保留两位小数。示例时间需替换为新鲜时间。时间判断用于开页快照的新鲜度，不代表交易状态。过期只显示数据状态，不能发风险或恢复通知。

## 分工

A 后端只改 dashboard/server.py，可增 dashboard/position_risk.py。新增纯函数 evaluate_positions(items, now_ms) 在 server.py 可导入，无网络依赖。实现上述 GET 扩展和 POST，最多 100 条，限制正文长度、严格 JSON 和类型，剔除布尔、非法代码、非正价格或份额、非有限数，非法请求返回 400 且不输出原请求。使用十进制避免等价价格误报，不保存或外发数据。确保现有启动命令正常，并独立做模拟测试。

B 前端只改 dashboard/index.html。在原持仓编辑与表格内增加可选防守位、状态、距防守位金额和可展开的依据。防守位另存按代码索引的 localStorage，兼容老持仓，删除后清除对应计划。展示跌破超额绝对值，不能显示成零风险。原有盈亏正常，失败可重试，防止旧请求覆盖新状态。相同计划、同一状态只提醒一次，首次触及与跌破、收复时分别记录，未知或过期不重置已知状态。避免重复弹窗、遮挡或窄屏溢出。查看依据明确区分手填防守位和书中观点，显示《笑傲牛熊》第231至232页与《以交易为生II》单元66至74的简短释义，展示实际时间与比较值。预留证据列表结构，未连接 SAG2 时不假装已接入。不要改自选、复盘隐私模式或默认持仓。用假数据验证，记录结果。

C 独立测试只新增 dashboard/tests/test_position_risk.py 和 dashboard/tests/risk-acceptance.md。使用标准库 unittest、模拟 CLI 和临时本地端口，不接实盘。按共同接口先写测试，覆盖算法、空值、越线、等价、过期和未来、不同批次时间、非法输入、原接口兼容。写前端验收步骤，检查重复刷新、旧数据、保留原持仓和小屏。等待 A/B 提交到共享目录后运行并反馈，不越权修业务实现。后端文件可从 dashboard 目录直接导入 server。报告真实执行结果和未测范围。

## 证据检索的后续设计

SAG2 适合作为可选的跨书证据检索层。候选查询仅使用事件类别、周期、主题和适用市场，不包含代码、数量、成本等私人数据。按趋势、风控等主题分别查支持条件与反例。检索返回必须回查笔记与原文定位。区分笔记摘要和原书，无法定位就不展示。首期不安装、不索引、不上传、不改 SAG Wiki 设置。检索层不参与金额计算、触发、撤销或去重。
