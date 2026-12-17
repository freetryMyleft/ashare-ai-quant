"""保留已发布推荐版本。历史文件只追加，不覆盖。"""
import hashlib
import json
import os
import re
import tempfile
from datetime import datetime
from pathlib import Path

if __package__:
    from . import pick_feed as feed
else:
    import pick_feed as feed


def _digest(obj):
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, allow_nan=False)
    return hashlib.sha256(raw.encode()).hexdigest()[:24]


def _publish_once(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=path.parent) as stream:
        json.dump(data, stream, ensure_ascii=False, allow_nan=False)
        stream.flush()
        os.fsync(stream.fileno())
        try:
            os.link(stream.name, path)
        except FileExistsError:
            pass


def archive(report, fallback_time=None):
    if not report.get("items") or not report.get("as_of"):
        return
    day = report["as_of"][:10]
    datetime.strptime(day, "%Y-%m-%d")
    # 同次发布因重复加载不会重复记账。新生成版本即使内容一致也保留原时刻。
    created = report.get("published_at") or fallback_time or datetime.now(feed.SH).isoformat(timespec="seconds")
    items = [{k:v for k,v in row.items() if k != "review_id"} for row in report["items"]]
    version = _digest([day,created,items])
    records = []
    for rank, item in enumerate(items,1):
        ref = f"{version}-{rank}"
        report["items"][rank-1]["review_id"] = ref
        records.append(dict(id=ref,as_of=day,created_at=created,rank=rank,item=item,
                            timestamp_source="历史文件修改时间" if not report.get("published_at") and fallback_time else "生成时间"))
    path = feed.CACHE / "archive" / (version+".json")
    if not path.exists():
        _publish_once(path,records)


def import_report(path):
    with path.open(encoding="utf-8") as stream:
        stamp = datetime.fromtimestamp(os.fstat(stream.fileno()).st_mtime,feed.SH)
        report = json.load(stream)
    archive(report,stamp.isoformat(timespec="seconds"))
    return report


def records():
    for path in feed.CACHE.glob("[0-9]"*8+"/report.json"):
        import_report(path)
    rows = []
    for path in (feed.CACHE/"archive").glob("*.json"):
        rows.extend(json.loads(path.read_text()))
    return sorted(rows,key=lambda r:(r["created_at"],r["rank"]))


def validate_ref(ref,code):
    if not ref:
        return ""
    if isinstance(ref,str) and re.fullmatch(r"[a-f0-9]{24}-[1-9]\d?",ref):
        path = feed.CACHE / "archive" / (ref.split("-")[0]+".json")
        if path.exists() and any(r["id"]==ref and r["item"]["code"]==code
                                 for r in json.loads(path.read_text())):
            return ref
    raise ValueError("推荐版本与代码不一致，请刷新后核对")


def save_report(path,report):
    report["published_at"] = datetime.now(feed.SH).isoformat(timespec="seconds")
    archive(report)
    feed.write_json(path,report)
