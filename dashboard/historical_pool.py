"""按交易日使用当日股票目录。只保存与截止日的差异，避免复制数百万条名称。"""
import json
import hashlib
import re
from bisect import bisect_right
from datetime import datetime, timedelta

if __package__:
    from .pick_feed import SH
else:
    from pick_feed import SH


def sources(folder):
    first = (datetime.strptime(folder.name, "%Y%m%d")-timedelta(days=1960)).strftime("%Y%m%d")
    return sorted(p for p in folder.parent.glob("[0-9]"*8+"/symbols.json")
                  if first <= p.parent.name <= folder.name)


class Pool(dict):
    def __init__(self, folder, calendar):
        current = json.loads((folder/"symbols.json").read_text())
        super().__init__(current)
        self.snapshots = {}
        dates = {datetime.fromtimestamp(d/1000,SH).strftime("%Y%m%d"):d for d in calendar}
        for path in sources(folder):
            day = dates.get(path.parent.name)
            if day is None:
                continue
            rows = json.loads(path.read_text())
            if not isinstance(rows,dict) or not rows or not all(isinstance(n,str) for n in rows.values()):
                raise ValueError("无效历史目录 "+path.parent.name)
            self.snapshots[day] = {k:n for k,n in rows.items() if current.get(k)!=n}
            self.snapshots[day].update(dict.fromkeys(current.keys()-rows.keys()))
            for code in rows.keys()-current.keys():
                self[code] = rows[code]
        self.extra = sorted(self.keys()-current.keys())
        self.current = current
        self.exits = {}
        self.compiled = None
        self.day_keys = {ms:datetime.fromtimestamp(ms/1000,SH).date().isoformat() for ms in calendar}
        file = archive(folder)
        if file.exists():
            self._load_panel(folder, file, calendar)

    def _load_panel(self, folder, file, calendar):
        panel = json.loads(file.read_text())
        if panel["as_of"] != folder.name or not set(self.day_keys.values()) <= panel["counts"].keys():
            raise ValueError("历史股票池日期与日线不匹配")
        self.members = panel["members"]
        self.exit_board = panel.get("exit_board",{})
        self.risk = {k:set(v) for k,v in panel["st"].items()}
        self.changes = {k:([v[0] for v in events], [events[0][1]]+[v[2] for v in events])
                        for k,events in panel["renames"].items() if events}
        self.panel = panel
        self.extra = sorted(panel["exits"])
        self.clear()
        for code,(name,start,end) in self.members.items():
            if code not in panel["transfers"]:
                self[code]=name
            if code in self.extra:
                # 未到正式摘牌日的停牌持仓继续盯市，不能用未来的停牌时长提前核销。
                self.exits[code]=max(ms for ms in calendar if self.day_keys[ms]<end)
        key=panel["bars"]
        if not re.fullmatch("[a-f0-9]{64}",key):
            raise ValueError("历史增量行情索引无效")
        self.compiled=file.parent/(key+".json.gz")
        if hashlib.sha256(self.compiled.read_bytes()).hexdigest()!=key:
            raise ValueError("历史增量行情校验失败")

    def at(self, day, code):
        if self.compiled:
            iso=self.day_keys[day]
            record=self.members.get(code)
            if not record:
                return None
            name,start,end=record
            if iso<start or (end and iso>=end):
                return None
            if code in self.exit_board and iso>=self.exit_board[code]:
                return name if "退" in name else name+"退"
            if code in self.changes:
                times,labels=self.changes[code]
                name=labels[bisect_right(times,iso)]
                if "退" in name:
                    return name
            if code in self.risk:
                # 不用今日简称中的 ST / 退市标识反向剔除早年正常交易日。
                if "ST" in name.upper() or "退" in name:
                    name=code
                if day in self.risk[code]:
                    return "ST "+name
            return name
        if day in self.snapshots:
            return self.snapshots[day].get(code,self.current.get(code))
        return self.current.get(code)

    def can_enter(self, day, code):
        """复核开盘生效的风险警示与退市整理状态，不限制卖出。"""
        name = self.at(day, code)
        return bool(name) and "ST" not in name.upper() and "退" not in name

    def coverage(self, days):
        return sum(d in self.snapshots for d in days)


def archive(folder):
    return folder.parent/"pit"/folder.name/"membership.json"
