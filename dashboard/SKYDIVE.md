# Skydive · 只读看盘

这是项目给桌面助手准备的**只读看盘入口**，不是 Skydive SDK、后台服务或自动下单插件。OpenAI 的[官方说明](https://help.openai.com/en/articles/20001745-using-skydive-on-your-mac)将 Skydive 描述为 ChatGPT Mac 客户端功能；项目不调用未公开的接口。

1. 在运行看盘台的 Mac 上打开 <http://127.0.0.1:8787/?review=1>。若看盘台尚未启动，从项目根目录运行 `python3 dashboard/server.py`。
2. 如果 ChatGPT Mac 客户端已提供 Skydive，手动打开它；否则直接用浏览器打开即可。
3. 可以在 Skydive 中说或输入：“只在当前的「只读看盘」页面工作。打开个股与 K 线，搜索 600519，告诉我页面显示的日期、收盘价和涨跌幅；数据没显示就停下。不打开其他应用，不改自选或持仓，不交易。”

只读页面不加载浏览器保存的自选或持仓，保留公开行情、涨停池、连板天梯、热股榜、龙虎榜。它用于缩小误操作面，不是 macOS 级权限隔离；不要为这个工作流给 Skydive 打开券商页面。日常私密持仓复盘继续用项目原有入口。
