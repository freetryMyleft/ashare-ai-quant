"""Download exchange delisting windows and optional BaoStock daily data, outside the web process."""
import csv
import json
import socket
import sys
import zipfile
from datetime import date, timedelta
from pathlib import Path
from xml.etree import ElementTree as ET

ROOT = Path(__file__).parent / ".daily-picks" / "pit"


def exchange_list(folder):
    universe = {}
    def add(code, name, start, end):
        if not end or not start:
            raise ValueError(f"上市区间缺失 {code}")
        start, end = date.fromisoformat(start), date.fromisoformat(end)
        if end <= date.fromisoformat(folder.name) - timedelta(days=5*365+2) or end > date.fromisoformat(folder.name):
            return
        if start >= end or code in universe:
            raise ValueError(f"上市区间冲突 {code}")
        universe[code] = [name,str(start),str(end)]

    sh = json.loads((folder/"sh.json").read_text())
    if len(sh["result"]) != sh["pageHelp"]["total"]:
        raise ValueError("沪市名单不完整")
    for row in sh["result"]:
        code = row["A_STOCK_CODE"]
        if code.startswith("6") and row["STOCK_TYPE"] != "2":
            add(code+".SH",row["COMPANY_ABBR"],row["LIST_DATE"],row["DELIST_DATE"])
    with zipfile.ZipFile(folder/"sz.xlsx") as book:
        sheet = ET.fromstring(book.read("xl/worksheets/sheet1.xml"))
    rows = sheet.findall(".//{*}row")[1:]
    if len(rows) != int(json.loads((folder/"sz.json").read_text())[1]["metadata"]["recordcount"]):
        raise ValueError("深市名单不完整")
    for row in rows:
        code,name,start,end = [x.text for x in row.findall(".//{*}t")]
        if code.startswith(("0","3")):
            add(code+".SZ",name,start,end)
    bj = folder/"bj.json"
    if bj.exists():
        for code,record in json.loads(bj.read_text()).items():
            add(code,*record[:3])
    return universe


def fetch(folder, worker=0, workers=1):
    import baostock as bs
    socket.setdefaulttimeout(25)
    codes = exchange_list(folder)
    out = folder/"bars"
    out.mkdir(exist_ok=True)
    if bs.login().error_code != "0":
        raise RuntimeError("BaoStock 登录失败")
    try:
        for i,(code,(_,start,end)) in enumerate(sorted(codes.items())):
            file = out/(code+".csv")
            if file.exists() or i%workers!=worker:
                continue
            num,ex = code.split(".")
            rs = bs.query_history_k_data_plus(ex.lower()+"."+num,
                "date,open,high,low,close,volume,tradestatus,isST",
                start_date=max(start,"2021-08-01"),end_date=end,frequency="d",adjustflag="2")
            rows = []
            while rs.error_code == "0" and rs.next():
                rows.append(rs.get_row_data())
            if rs.error_code != "0" or not rows:
                print("missing",code,rs.error_code,flush=True)
                if rs.error_code!="0":
                    raise RuntimeError(rs.error_msg)
                continue
            tmp = file.with_suffix(".tmp")
            with tmp.open("w") as f:
                csv.writer(f).writerows([rs.fields]+rows)
            tmp.replace(file)
            print(i,code,len(rows),flush=True)
    finally:
        bs.logout()


if __name__ == "__main__":
    fetch(ROOT/sys.argv[1],int(sys.argv[2]),int(sys.argv[3]))


def fetch_risk(folder,worker,workers):
    """Download daily ST flags for Shanghai listings, including names that lost ST status."""
    import baostock as bs
    socket.setdefaulttimeout(35)
    listed = json.loads((folder/"catalog.json").read_text())["data"]["item"]
    codes = {r["thscode"] for r in listed if r["exchange"]=="SH" and r["list_date"]}
    out = folder/"risk"
    out.mkdir(exist_ok=True)
    if bs.login().error_code!="0":
        raise RuntimeError("BaoStock 登录失败")
    for i,code in enumerate(sorted(codes)):
        dest=out/(code+".json")
        if dest.exists() or i%workers!=worker:
            continue
        rs=bs.query_history_k_data_plus("sh."+code[:6],"date,isST",start_date="2021-08-20",
             end_date=str(date.fromisoformat(folder.name)),frequency="d",adjustflag="3")
        flags={}
        while rs.error_code=="0" and rs.next():
            day,st=rs.get_row_data()
            if st in ("0","1"):
                flags[day]=int(st)
        if rs.error_code!="0":
            raise ValueError(rs.error_msg)
        if flags:
            dest.write_text(json.dumps(flags))
        print(i,len(codes),code,len(flags),flush=True)
