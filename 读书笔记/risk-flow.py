from pathlib import Path
import sys

sys.path.insert(0, str(Path.home() / ".codex/skills/draw-diagram/scripts"))
from excalibuilder import Excali, BLUE, GREEN, YELLOW, PINK, GRAY, PURPLE

d = Excali()
d.title(36, 22, "同花顺看盘  /  持仓风险提醒流程", size=29)
d.free_text(36, 74, "实线为一期本地风控，虚线为后续可选解读。仅在打开页面或刷新时检查。", size=17, color="#526375")

def step(x, y, label, color, kind="rectangle", future=False):
    w, h = (222, 108) if kind == "diamond" else (202, 72)
    return d.node(kind, x-w/2, y-h/2, w, h, label, color, stroke="#263950", dashed=future, font=17)

def link(a, b, label=None, side=False, future=False):
    start, end = ("right", "left") if side else ("bottom", "top")
    d.arrow(a[1][start], b[1][end], a[0], b[0], label=label, dashed=future)

d.free_text(36, 127, "01   本地检查", size=19, color="#174d86")
d.free_text(652, 127, "02   知识增强 · 规划中", size=19, color="#6144a4")
x, y, z = 144, 450, 758
price = step(x, 211, "本地匹配行情\n同花顺现价与时间", BLUE)
plan = step(y, 211, "本地持仓\n份额与防守位", BLUE)
valid = step(x, 353, "数据可用？", YELLOW, "diamond")
stop = step(y, 353, "缺项或行情过期\n提示检查数据", PINK)
risk = step(x, 490, "Python 规则计算\n比较价格与防守位", BLUE)
change = step(x, 624, "状态变化？", YELLOW, "diamond")
same = step(y, 624, "保留当前状态\n不重复提醒", GRAY)
alert = step(x, 770, "显示持仓提醒\n触及、跌破或收复", GREEN)
topic = step(y, 770, "仅传事件与周期\n不传账户和仓位", "#ede9fe", future=True)
source = step(z, 211, "DeepTutor\n23 本投资书", PURPLE, future=True)
notes = step(z, 353, "整理策略证据\n书名、章节与反例", "#ede9fe", future=True)
index = step(z, 490, "SAG Wiki\n建立本地索引", "#ede9fe", future=True)
search = step(z, 770, "SAG2 跨书检索\n查找依据与反证", PURPLE, future=True)
explain = step(z, 902, "Neon 解读\n核对来源与数字", PURPLE, future=True)
result = step(x, 902, "看盘网页\n风险金额与规则依据", GREEN)
d.arrow(price[1]["bottom"],valid[1]["top"],price[0],valid[0])
d.arrow(plan[1]["left"],price[1]["right"],plan[0],price[0],label="合并",label_color="#174d86")
link(valid,stop,"否",True)
link(valid,risk,"是")
link(risk,change)
link(change,same,"否",True)
link(change,alert,"是")
link(alert,result)
link(alert,topic,side=True,future=True)
link(topic,search,side=True,future=True)
for a,b in [(source,notes),(notes,index),(index,search),(search,explain)]:
    link(a,b,future=True)
d.arrow(explain[1]["left"],result[1]["right"],explain[0],result[0],label="可选补充 · 观点与出处",label_color="#6144a4",dashed=True)
d.free_text(36, 982, "检索或模型不可用时，网页仍显示本地规则结果。提醒不自动下单。",size=17,color="#526375")
assert d.selfcheck() == [], d.selfcheck()
d.save(str(Path(__file__).with_suffix(".excalidraw")))
