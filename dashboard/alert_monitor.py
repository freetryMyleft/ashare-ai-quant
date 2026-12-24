"""仅在主动启用后保存代码和阈值，不保存成本、数量、账户或 Webhook。"""
import json
import math
import re
import threading
import uuid
from datetime import datetime
from pathlib import Path

if __package__:
    from .pick_feed import SH, write_json
else:
    from pick_feed import SH, write_json


def positive(x):
    return type(x) in (int, float) and 0 < x < 1e9 and math.isfinite(x)


def validate(payload):
    if not isinstance(payload, dict) or type(payload.get("enabled")) is not bool:
        raise ValueError("监控开关无效")
    rules = {}
    if payload["enabled"]:
        items = payload.get("items")
        if not isinstance(items, list) or len(items) > 100:
            raise ValueError("最多支持100条防守位")
        for row in items:
            code = row.get("code") if isinstance(row, dict) else None
            if not isinstance(code, str) or not re.fullmatch(r"[0-9]{6}\.(SH|SZ|BJ)", code):
                raise ValueError("监控代码格式错误")
            if code in rules or not positive(row.get("defense")):
                raise ValueError("防守位重复或无效")
            rules[code] = row["defense"]
    return {"enabled":payload["enabled"], "rules":rules}


class Monitor:
    def __init__(self, session, quotes, account, dispatch, path=None):
        self.session, self.quotes, self.account, self.dispatch = session, quotes, account, dispatch
        self.path = path or Path(__file__).parent / ".sim-portfolio" / "monitor.json"
        self.lock = threading.RLock()
        self.wake = threading.Event()
        self.info = {"state":"未启用"}
        self.config = {"enabled":False,"rules":{}}
        if self.path.exists():
            try:
                stored = json.loads(self.path.read_text())
                self.config = validate(stored)
                self.config["version"] = stored.get("version")
                if self.config["enabled"]:
                    self.info = {"state":"等待检查"}
            except (OSError, ValueError):
                self.info = {"state":"配置读取失败，已暂停"}

    def status(self):
        with self.lock:
            return dict(self.info, enabled=self.config["enabled"], count=len(self.config["rules"]))

    def configure(self, payload):
        cfg = validate(payload)
        with self.lock:
            if payload.get("update_only") and (not self.config["enabled"] or
                    not payload.get("version") or payload.get("version") != self.config.get("version")):
                raise ValueError("监控已关闭或规则已更新，请重新确认")
            cfg["version"] = uuid.uuid4().hex if cfg["enabled"] else None
            write_json(self.path, {"enabled":cfg["enabled"], "version":cfg["version"], "items":[
                {"code":k,"defense":v} for k,v in cfg["rules"].items()]})
            self.config = cfg
            self.info = {"state":"等待检查" if cfg["enabled"] else "未启用"}
            self.wake.set()
            return dict(self.status(), version=cfg["version"])

    def tick(self, now=None):
        cfg = self.config
        if not cfg["enabled"]:
            return
        clock = lambda: now or datetime.now(SH)
        state = self.session(clock())
        info = {"state":{"unknown":"日历不可用，已暂停","open":"监控中"}.get(state,"非交易时段"),
                "checked":clock().isoformat(timespec="seconds")}
        events = []
        if state == "open":
            rules = [("positions",k,v,None) for k,v in cfg["rules"].items()]
            for code, pos in self.account().items():
                stop, goal = pos.get("stop_price"), pos.get("target_price")
                if positive(stop) or positive(goal):
                    rules.append(("sim", code, stop, goal))
            codes = sorted({row[1] for row in rules})
            prices = {}
            for i in range(0,len(codes),20):
                try:
                    for q in self.quotes(codes[i:i+20]):
                        prices[q["thscode"]] = q
                except (RuntimeError, ValueError, OSError, KeyError, TypeError):
                    continue
            missing = set()
            for scope, code, stop, goal in rules:
                q = prices.get(code,{})
                price, ts = q.get("last_price"), q.get("quote_ts")
                if (not positive(price) or type(ts) not in (int,float) or
                    not -60000 <= clock().timestamp()*1000-ts <= 120000):
                    missing.add(code)
                    continue
                if positive(stop) and price <= stop:
                    kind, msg = "risk", f"现价 {price} 已触及或跌破防守位 {stop}"
                elif positive(goal) and price >= goal*.99:
                    kind, msg = "profit", f"现价 {price} 已临近或达到止盈位 {goal}"
                else:
                    continue
                events.append(dict(scope=scope, code=code, kind=kind, message=msg))
            info.update(missing=len(missing), watched=len(codes), triggered=len(events))
            if missing:
                info["state"] = f"{len(missing)} 只行情缺失或过期"
            elif not codes:
                info["state"] = "暂无有效预警规则"
        with self.lock:
            if cfg is not self.config:
                return
            self.info = info
            if events and self.session(clock()) == "open":
                for i in range(0,len(events),10):
                    self.dispatch(events[i:i+10])

    def run(self):
        while True:
            self.wake.clear()
            try:
                self.tick()
            except Exception:
                with self.lock:
                    if self.config["enabled"]:
                        self.info = {"state":"检查失败，稍后重试"}
            self.wake.wait(30)
