"""Compile a dated membership and risk panel from archived exchange data, never from future snapshots."""
import csv
import gzip
import hashlib
import json
import math
import sys
import zipfile
from collections import defaultdict
from datetime import datetime
from xml.etree import ElementTree as ET

if __package__:
    from .pit_fetch import ROOT, exchange_list
    from .pick_feed import SH, write_json
else:
    from pit_fetch import ROOT, exchange_list
    from pick_feed import SH, write_json


# First day in the study is after BSE opening. These three transfers had already
# suspended trading before the start; include membership but never invent quotes.
TRANSFERS = {
    "832317.BJ": ("观典防务","2021-11-15","2022-04-26"),
    "833874.BJ": ("泰祥股份","2021-11-15","2022-07-18"),
    "833994.BJ": ("翰博高新","2021-11-15","2022-07-25"),
}
BEIJING = {
    "920680.BJ": ("广道数字","2021-11-15","2026-01-05"),
    "920305.BJ": ("云创数据","2021-11-15","2026-07-30"),
}


# Disclosure effective dates, mapped to the provider's current ticker.
# Delisting-board trading remains excluded after the risk warning.
BJ_RISK = {
    "920680.BJ": ("2025-05-06","广道数字"),
    "920305.BJ": ("2025-05-06","云创数据"),
    "920090.BJ": ("2026-04-24","同辉信息"),
    "920023.BJ": ("2026-04-30","田野股份"),
    "920575.BJ": ("2026-05-06","康乐卫士"),
}


def bj_rows(folder,code):
    factors = (folder/(code[:6]+".factor")).read_text().split("=",1)[1]
    adjustments = json.JSONDecoder().raw_decode(factors)[0]["data"]
    for row in json.loads((folder/(code[:6]+".sdaily")).read_text()):
        day = row["day"]
        if day < "2021-11-15":
            continue
        factor = float(max((a for a in adjustments if a["d"]<=day),key=lambda a:a["d"])["f"])
        yield dict(date=day,tradestatus="1",volume=row["volume"],
                   **{k:float(row[k])/factor for k in ("open","close","low","high")})


def parse_bars(rows, calendar, start, end):
    bars, flags = [], {}
    first_day = min(calendar)
    for row in rows:
        day = row["date"]
        if day < first_day or row["tradestatus"] != "1":
            continue
        if not start<=day<end or day not in calendar:
            raise ValueError("区间外交易日 "+day)
        volume = float(row["volume"])
        if not volume:
            continue
        prices = {k+"_price":float(row[k]) for k in ("open","high","low","close")}
        if any(not math.isfinite(v) or v<=0 for v in (*prices.values(),volume)):
            raise ValueError("无效退市日线 "+day)
        if bars and bars[-1]["date_ms"] >= calendar[day]:
            raise ValueError("交易日重复或乱序")
        bars.append(dict(date_ms=calendar[day],volume=volume,**prices))
        if row.get("isST") in ("0","1"):
            flags[day] = int(row["isST"])
    if not bars:
        raise ValueError("缺少退市前日线")
    return bars, flags


def changes(folder):
    with zipfile.ZipFile(folder/"sznames.xlsx") as book:
        sheet=ET.fromstring(book.read("xl/worksheets/sheet1.xml"))
    records=defaultdict(list)
    for row in sheet.findall(".//{*}row")[1:]:
        day,num,_,old,new=[v.text for v in row.findall(".//{*}t")]
        if num.startswith(("0","3")):
            records[num+".SZ"].append((day,old,new))
    return records


def membership(source, exits, transfers):
    members = {r["thscode"]:[r["name"],r["list_date"],None] for r in source if r.get("list_date")}
    for c,(name,start,end) in {**exits,**transfers}.items():
        if c in members or end<=start:
            raise ValueError("存在重复或错误上市区间 "+c)
        members[c]=[name,start,end]
    return members


def compile_panel(folder):
    if folder.name!="20261218":
        raise ValueError("请先校验新截止日交易所数据")
    calendar = json.loads((ROOT.parent/"history"/folder.name/"calendar.json").read_text())
    days = {datetime.fromtimestamp(ms/1000,SH).date().isoformat():ms for ms in calendar}
    source=json.loads((folder/"catalog.json").read_text())
    current=json.loads((ROOT.parent/folder.name/"symbols.json").read_text())
    if not source["ok"] or source["meta"].get("truncated") or {r["thscode"] for r in source["data"]["item"]}!=set(current):
        raise ValueError("股票目录与行情批次不一致")
    exits = {**exchange_list(folder),**BEIJING}
    members=membership(source["data"]["item"],exits,TRANSFERS)
    extra={}
    exit_board={}
    st={}
    for code,(_,start,end) in exits.items():
        if code in BEIJING:
            extra[code],_=parse_bars(bj_rows(folder,code),days,start,end)
        else:
            with (folder/"bars"/(code+".csv")).open() as f:
                extra[code],flags=parse_bars(csv.DictReader(f),days,start,end)
            st[code]=[days[d] for d,v in flags.items() if v]
            if code.endswith(".SH") and "退" in exits[code][0]:
                # Approximation for this archive. Do not backdate a terminal name before ST ends.
                trading = sorted(flags)
                last_st = max(i for i,d in enumerate(trading) if flags[d])
                tail = trading[last_st+1:]
                if len(tail) not in (14,15):
                    raise ValueError("请核实退市整理起始日期 "+code)
                exit_board[code] = tail[0]
    for code in current:
        if code not in members or not code.endswith(".SH"):
            continue
        risk=json.loads((folder/"risk"/(code+".json")).read_text())
        if not risk:
            raise ValueError("风险警示记录为空 "+code)
        st[code]=[days[d] for d,v in risk.items() if v and d in days]
    for code,(since,name) in BJ_RISK.items():
        members[code][0]=name
        st[code]=[ms for day,ms in days.items() if since<=day and
                  (not members[code][2] or day<members[code][2])]
    exit_board.update({"920680.BJ":"2025-12-11", "920305.BJ":"2026-07-09"})
    history=changes(folder)
    renames={c:sorted(hist) for c,hist in history.items() if c in members}
    counts={}
    for day in days:
        counts[day]=sum(start<=day and (end is None or day<end) for _,start,end in members.values())
    for file,day in [("20211220.csv","2021-12-20"),("1218.csv","2026-12-18")]:
        with (folder/file).open() as f:
            observed={code[3:]+"."+code[:2].upper() for code,*_ in csv.reader(f)
                      if code.startswith(("sh.6","sz.0","sz.30"))}
        # 300114 changed ticker to 302132 without a new listing.
        if "300114.SZ" in observed:
            observed.remove("300114.SZ")
            observed.add("302132.SZ")
        expected={c for c,(_,start,end) in members.items() if not c.endswith(".BJ")
                  and start<=day and (not end or day<end)}
        if observed!=expected:
            raise ValueError(f"{day} 沪深名单差异 {sorted(observed^expected)[:10]}")
    raw=gzip.compress(json.dumps(extra,allow_nan=False,separators=(",",":")).encode(),mtime=0)
    key=hashlib.sha256(raw).hexdigest()
    file=folder/(key+".json.gz")
    tmp=file.with_suffix(".tmp")
    tmp.write_bytes(raw)
    tmp.replace(file)
    panel=dict(as_of=folder.name,exit_board=exit_board,members=members,counts=counts,st=st,renames=renames,
               transfers=list(TRANSFERS),exits=sorted(exits),bars=key)
    write_json(folder/"membership.json",panel)
    print(len(exits),sum(map(len,extra.values())),len(st),len(renames),counts["2021-12-20"],counts["2026-12-18"])


if __name__=="__main__":
    compile_panel(ROOT/sys.argv[1])
