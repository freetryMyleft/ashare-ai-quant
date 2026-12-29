"""Compile a dated membership and risk panel from archived exchange data, never from future snapshots."""
import csv
import gzip
import hashlib
import json
import math
import re
import sys
import zipfile
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from xml.etree import ElementTree as ET

if __package__:
    from .pit_fetch import ROOT, exchange_list
    from .pick_feed import SH, write_json
else:
    from pit_fetch import ROOT, exchange_list
    from pick_feed import SH, write_json


DEFAULT_OVERRIDES_PATH = Path(__file__).with_name("pit_overrides.json")


def _validate_as_of_date(name):
    """校验截止日期目录名为合法的 YYYYMMDD 格式。"""
    if not isinstance(name, str) or not re.fullmatch(r"\d{8}", name):
        raise ValueError(f"无效的截止日期目录名 {name!r}，必须为合法的 YYYYMMDD 格式")
    try:
        datetime.strptime(name, "%Y%m%d")
    except ValueError as exc:
        raise ValueError(f"无效的截止日期目录名 {name!r}，不是合法日历日期") from exc
    return name


def _load_tuple_map(raw, field, expected_len):
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError(f"PIT 覆盖配置字段 {field} 必须为对象映射")
    result = {}
    for code, entry in raw.items():
        if not isinstance(entry, (list, tuple)) or len(entry) != expected_len:
            raise ValueError(f"PIT 覆盖配置 {field}.{code} 必须包含 {expected_len} 个元素")
        if not all(isinstance(item, str) and item for item in entry):
            raise ValueError(f"PIT 覆盖配置 {field}.{code} 的所有元素必须为非空字符串")
        result[str(code)] = tuple(entry)
    return result


def _load_str_map(raw, field):
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError(f"PIT 覆盖配置字段 {field} 必须为对象映射")
    result = {}
    for k, v in raw.items():
        if not isinstance(k, str) or not k or not isinstance(v, str) or not v:
            raise ValueError(f"PIT 覆盖配置 {field}.{k} 必须为非空字符串映射")
        result[k] = v
    return result


def _load_reconcile_checks(raw):
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("PIT 覆盖配置字段 reconcile_checks 必须为按日期键的对象映射")
    result = {}
    for as_of, rules in raw.items():
        _validate_as_of_date(as_of)
        if not isinstance(rules, list):
            raise ValueError(f"PIT 覆盖配置 reconcile_checks.{as_of} 必须为数组")
        parsed = []
        for idx, rule in enumerate(rules):
            if not isinstance(rule, dict):
                raise ValueError(f"PIT 覆盖配置 reconcile_checks.{as_of}[{idx}] 必须为对象")
            file_name = rule.get("file")
            day = rule.get("date")
            if not isinstance(file_name, str) or not file_name or not isinstance(day, str) or not day:
                raise ValueError(f"PIT 覆盖配置 reconcile_checks.{as_of}[{idx}] 缺少有效的 file 或 date")
            try:
                datetime.strptime(day, "%Y-%m-%d")
            except ValueError as exc:
                raise ValueError(
                    f"PIT 覆盖配置 reconcile_checks.{as_of}[{idx}] 的 date 必须为 YYYY-MM-DD 格式：{day!r}"
                ) from exc
            parsed.append({"file": file_name, "date": day})
        result[as_of] = parsed
    return result


def load_overrides(overrides_path=None):
    """加载版本化 PIT 人工覆盖配置。"""
    path = Path(overrides_path) if overrides_path is not None else DEFAULT_OVERRIDES_PATH
    if not path.is_file():
        raise FileNotFoundError(f"PIT 覆盖配置文件不存在：{path}")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"PIT 覆盖配置文件 JSON 解析失败：{path}（{exc}）") from exc
    if not isinstance(raw, dict):
        raise ValueError(f"PIT 覆盖配置顶层必须为 JSON 对象：{path}")
    return {
        "schema_version": raw.get("schema_version", 1),
        "transfers": _load_tuple_map(raw.get("transfers"), "transfers", 3),
        "beijing": _load_tuple_map(raw.get("beijing"), "beijing", 3),
        "bj_risk": _load_tuple_map(raw.get("bj_risk"), "bj_risk", 2),
        "exit_board_overrides": _load_str_map(raw.get("exit_board_overrides"), "exit_board_overrides"),
        "ticker_changes": _load_str_map(raw.get("ticker_changes"), "ticker_changes"),
        "reconcile_checks": _load_reconcile_checks(raw.get("reconcile_checks")),
    }


# 兼容模块级导出符号，数据来源已统一抽离到 dashboard/pit_overrides.json。
_DEFAULT_OVERRIDES = load_overrides()
TRANSFERS = _DEFAULT_OVERRIDES["transfers"]
BEIJING = _DEFAULT_OVERRIDES["beijing"]
BJ_RISK = _DEFAULT_OVERRIDES["bj_risk"]


def _validate_required_files(folder, base_root, reconcile_rules):
    """启动编译前显式校验本地交易所与行情必需文件完整性。"""
    as_of = folder.name
    required = [
        (base_root / "history" / as_of / "calendar.json", "交易日历 calendar.json"),
        (base_root / as_of / "symbols.json", "当日股票列表 symbols.json"),
        (folder / "catalog.json", "股票目录 catalog.json"),
        (folder / "sznames.xlsx", "深市更名记录 sznames.xlsx"),
        (folder / "sh.json", "沪市退市名单 sh.json"),
        (folder / "sz.xlsx", "深市退市名单 sz.xlsx"),
        (folder / "sz.json", "深市退市元数据 sz.json"),
    ]
    for check in reconcile_rules:
        required.append((folder / check["file"], f"对账快照 {check['file']}（{check['date']}）"))
    missing = [f"{label}（{path}）" for path, label in required if not path.is_file()]
    if missing:
        raise FileNotFoundError(
            f"PIT 编译缺少必需文件（as_of={as_of}）：" + "；".join(missing)
        )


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


def compile_panel(folder, overrides_path=None):
    folder = Path(folder)
    as_of = _validate_as_of_date(folder.name)
    overrides = load_overrides(overrides_path)
    transfers = overrides["transfers"]
    beijing = overrides["beijing"]
    bj_risk = overrides["bj_risk"]
    exit_board_overrides = overrides["exit_board_overrides"]
    ticker_changes = overrides["ticker_changes"]
    reconcile_rules = overrides["reconcile_checks"].get(as_of, [])

    base_root = folder.parent.parent
    _validate_required_files(folder, base_root, reconcile_rules)

    calendar = json.loads((base_root/"history"/as_of/"calendar.json").read_text())
    if not calendar:
        raise ValueError(f"交易日历为空（as_of={as_of}）")
    days = {datetime.fromtimestamp(ms/1000,SH).date().isoformat():ms for ms in calendar}
    source=json.loads((folder/"catalog.json").read_text())
    current=json.loads((base_root/as_of/"symbols.json").read_text())
    if not source["ok"] or source["meta"].get("truncated") or {r["thscode"] for r in source["data"]["item"]}!=set(current):
        raise ValueError("股票目录与行情批次不一致")
    exits = {**exchange_list(folder),**beijing}
    members=membership(source["data"]["item"],exits,transfers)
    extra={}
    exit_board={}
    st={}
    for code,(_,start,end) in exits.items():
        if code in beijing:
            factor_file = folder/(code[:6]+".factor")
            sdaily_file = folder/(code[:6]+".sdaily")
            missing_bj = [str(p) for p in (factor_file, sdaily_file) if not p.is_file()]
            if missing_bj:
                raise FileNotFoundError(f"PIT 编译缺少北交所退市数据文件（{code}）：" + "、".join(missing_bj))
            extra[code],_=parse_bars(bj_rows(folder,code),days,start,end)
        else:
            bars_file = folder/"bars"/(code+".csv")
            if not bars_file.is_file():
                raise FileNotFoundError(f"PIT 编译缺少退市日线文件（{code}）：{bars_file}")
            with bars_file.open() as f:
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
        risk_file = folder/"risk"/(code+".json")
        if not risk_file.is_file():
            raise FileNotFoundError(f"PIT 编译缺少沪市风险警示文件（{code}）：{risk_file}")
        risk=json.loads(risk_file.read_text())
        if not risk:
            raise ValueError("风险警示记录为空 "+code)
        st[code]=[days[d] for d,v in risk.items() if v and d in days]
    for code,(since,name) in bj_risk.items():
        if code not in members:
            continue
        members[code][0]=name
        st[code]=[ms for day,ms in days.items() if since<=day and
                  (not members[code][2] or day<members[code][2])]
    for code,day in exit_board_overrides.items():
        if code in members:
            exit_board[code]=day
    history=changes(folder)
    renames={c:sorted(hist) for c,hist in history.items() if c in members}
    counts={}
    for day in days:
        counts[day]=sum(start<=day and (end is None or day<end) for _,start,end in members.values())
    for check in reconcile_rules:
        day = check["date"]
        with (folder/check["file"]).open() as f:
            observed={code[3:]+"."+code[:2].upper() for code,*_ in csv.reader(f)
                      if code.startswith(("sh.6","sz.0","sz.30"))}
        for old_code,new_code in ticker_changes.items():
            if old_code in observed:
                observed.remove(old_code)
                observed.add(new_code)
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
    panel=dict(as_of=as_of,exit_board=exit_board,members=members,counts=counts,st=st,renames=renames,
               transfers=list(transfers),exits=sorted(exits),bars=key)
    write_json(folder/"membership.json",panel)
    if reconcile_rules and all(check["date"] in counts for check in reconcile_rules):
        summary_counts = [counts[check["date"]] for check in reconcile_rules]
    elif counts:
        summary_counts = [counts[min(counts)], counts[max(counts)]]
    else:
        summary_counts = []
    print(len(exits),sum(map(len,extra.values())),len(st),len(renames),*summary_counts)


if __name__=="__main__":
    if len(sys.argv) < 2 or len(sys.argv) > 3:
        raise SystemExit("用法: python3 -m dashboard.pit_compile <YYYYMMDD> [overrides.json]")
    compile_panel(ROOT/sys.argv[1], sys.argv[2] if len(sys.argv) == 3 else None)
