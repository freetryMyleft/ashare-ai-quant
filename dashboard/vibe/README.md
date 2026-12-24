# 本机 A 股投研工作台

入口为 [投研工作台](http://127.0.0.1:8787/?tab=vibe)。仅供本机私人页面使用。服务没有新增实盘下单、券商授权、自动发送消息或写入账本的能力。

## 上游与改动

[HKUDS/Vibe-Trading 固定版本](https://github.com/HKUDS/Vibe-Trading/tree/1164e30fa30e6cf906d87314fb8aad6e0dfcf464) 的 agent/src 中选取了以下组件。根目录 LICENSE 与 NOTICE 保留上游授权说明，因子库中的分项授权文件也随源文件保留。上游 NOTICE 提到的字体等其他资产并未引入。

- desk/roles 和 desk/templates 保留原 YAML。bench.py 将 30 个专用模板编译为 teams.json，省略通用 research 模板。工作台调用项目已有的 Neon 入口，按角色顺序一次生成多方观点。没有启动上游工作流服务，模型看不到持仓、公告正文或用户输入的原始代码。模型停用或失败时仅保留本地指标。
- factors/base.py 和 factors/zoo 保留原计算逻辑。_backend.py 仅保留 NumPy 后端，移除上游应用配置依赖。
- quantlib/options.py 提供欧式期权定价及希腊字母。估值使用 valuation/dcf.py 的年末贴现和净债务桥接，contracts.py 去掉未用的货币转换导入。用户直接提供未来五年企业自由现金流，永续终值由 calc.py 计算。所有金额同币种，未接自动财务预测。
- 五年策略读取本项目已有 book-lab 双排序账户。影子回放固定模拟成交并逐笔加费，不能推断改用其他买卖时间的效果。

## 复现

在项目根目录使用 Python 3.14。服务使用标准库适配层，因子与估值另用独立环境。

```sh
python3 -m venv dashboard/.vt-env
dashboard/.vt-env/bin/python -m pip install -r dashboard/vibe/requirements.txt
dashboard/.vt-env/bin/python dashboard/vibe/bench.py
python3 -B -m unittest discover -s dashboard/tests -q
```

bench.py 依赖本机已有的 20261218 逐日成分与历史行情，使用该日结束的 510 个交易日，从窗口第一天允许入场的股票中按代码排序后以固定随机种子 42 抽 80 只。最近 120 个有未来收益的信号日逐日计算横截面秩相关。标签为次日开盘至第 5 日收盘的价格变动。每日至少 30 个有效样本，至少 60 个有效交易日才显示均值。缺收盘、停牌或退出导致的缺测会影响结果。成交额沿用源字段，未把未复权成交均价混入前复权行情。

结果写入本机 .daily-picks/vibe.json，未随代码分发。因子复测不自动刷新，不等于选股回测，不控制多重比较或重叠收益期，不自动改强推荐。若要验证候选因子，应重新冻结信号、调仓日和成本，使用独立留出期，保留失败试验。
