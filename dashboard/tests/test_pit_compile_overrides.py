"""脱敏测试夹具：验证 pit_overrides.json 抽离与 pit_compile.py 多日期编译兼容性。"""
import csv
import gzip
import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path

from dashboard import pit_compile
from dashboard.pick_feed import SH


def _ms(iso_date):
    return int(datetime.fromisoformat(iso_date).replace(tzinfo=SH).timestamp() * 1000)


def _write_xlsx(path, rows):
    """生成仅含内联字符串单元格的最小化 xlsx 夹具，供 xml.etree 解析。"""
    xml_rows = []
    for row in rows:
        cells = "".join(f'<c t="inlineStr"><is><t>{val}</t></is></c>' for val in row)
        xml_rows.append(f"<row>{cells}</row>")
    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData>{"".join(xml_rows)}</sheetData>'
        "</worksheet>"
    )
    with zipfile.ZipFile(path, "w") as book:
        book.writestr("xl/worksheets/sheet1.xml", sheet_xml.encode("utf-8"))


def _write_bj_fixture(pit_dir, code, trade_days, price="10.0", volume="1000"):
    prefix = code[:6]
    factor_payload = json.dumps({"data": [{"d": trade_days[0], "f": "1.0"}]}, ensure_ascii=False)
    (pit_dir / f"{prefix}.factor").write_text(f"var factor={factor_payload};", encoding="utf-8")
    sdaily = [
        {"day": d, "open": price, "high": price, "low": price, "close": price, "volume": volume}
        for d in trade_days
    ]
    (pit_dir / f"{prefix}.sdaily").write_text(json.dumps(sdaily, ensure_ascii=False), encoding="utf-8")


def _write_bars_csv(pit_dir, code, rows):
    bars_dir = pit_dir / "bars"
    bars_dir.mkdir(exist_ok=True)
    with (bars_dir / f"{code}.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["date", "open", "high", "low", "close", "volume", "tradestatus", "isST"])
        writer.writerows(rows)


def _write_reconcile_csv(path, codes):
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        for code in codes:
            num, ex = code.split(".")
            writer.writerow([f"{ex.lower()}.{num}", "10.0"])


def _build_fixture(
    root,
    as_of,
    *,
    dates,
    catalog_items,
    sh_delists=None,
    sz_delists=None,
    sz_renames=None,
    risk_flags=None,
    bj_files=None,
    bars_csv=None,
    reconcile_files=None,
):
    pit_dir = root / "pit" / as_of
    pit_dir.mkdir(parents=True, exist_ok=True)
    hist_dir = root / "history" / as_of
    hist_dir.mkdir(parents=True, exist_ok=True)
    cur_dir = root / as_of
    cur_dir.mkdir(parents=True, exist_ok=True)

    (hist_dir / "calendar.json").write_text(json.dumps([_ms(d) for d in dates]), encoding="utf-8")
    symbols = {item["thscode"]: item["name"] for item in catalog_items}
    (cur_dir / "symbols.json").write_text(json.dumps(symbols, ensure_ascii=False), encoding="utf-8")
    (pit_dir / "catalog.json").write_text(
        json.dumps({"ok": True, "meta": {"truncated": False}, "data": {"item": catalog_items}}, ensure_ascii=False),
        encoding="utf-8",
    )

    sh_delists = sh_delists or []
    (pit_dir / "sh.json").write_text(
        json.dumps({"result": sh_delists, "pageHelp": {"total": len(sh_delists)}}, ensure_ascii=False),
        encoding="utf-8",
    )

    sz_delists = sz_delists or []
    _write_xlsx(pit_dir / "sz.xlsx", [("代码", "简称", "上市日期", "终止上市日期")] + sz_delists)
    (pit_dir / "sz.json").write_text(
        json.dumps([{}, {"metadata": {"recordcount": str(len(sz_delists))}}]),
        encoding="utf-8",
    )

    sz_renames = sz_renames or []
    _write_xlsx(pit_dir / "sznames.xlsx", [("变更日期", "证券代码", "类型", "原简称", "新简称")] + sz_renames)

    for code, flags in (risk_flags or {}).items():
        risk_dir = pit_dir / "risk"
        risk_dir.mkdir(exist_ok=True)
        (risk_dir / f"{code}.json").write_text(json.dumps(flags), encoding="utf-8")

    for code, bj_days in (bj_files or {}).items():
        _write_bj_fixture(pit_dir, code, bj_days)

    for code, rows in (bars_csv or {}).items():
        _write_bars_csv(pit_dir, code, rows)

    for fname, codes in (reconcile_files or {}).items():
        _write_reconcile_csv(pit_dir / fname, codes)

    return pit_dir


class TestPitCompileOverrides(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def test_module_level_symbols_loaded_from_overrides_json(self):
        raw = json.loads(pit_compile.DEFAULT_OVERRIDES_PATH.read_text(encoding="utf-8"))
        self.assertEqual(raw["schema_version"], 1)
        self.assertEqual(pit_compile.TRANSFERS, {k: tuple(v) for k, v in raw["transfers"].items()})
        self.assertEqual(pit_compile.BEIJING, {k: tuple(v) for k, v in raw["beijing"].items()})
        self.assertEqual(pit_compile.BJ_RISK, {k: tuple(v) for k, v in raw["bj_risk"].items()})
        self.assertEqual(raw["exit_board_overrides"], {"920680.BJ": "2025-12-11", "920305.BJ": "2026-07-09"})
        self.assertEqual(raw["ticker_changes"], {"300114.SZ": "302132.SZ"})
        self.assertIn("20261218", raw["reconcile_checks"])

    def test_compile_new_date_folder_with_default_overrides(self):
        dates = ["2025-05-06", "2025-12-11", "2026-01-05", "2026-07-09", "2027-03-15"]
        catalog = [
            {"thscode": "600001.SH", "name": "示例甲", "list_date": "2020-01-02"},
            {"thscode": "000002.SZ", "name": "示例乙", "list_date": "2021-03-01"},
        ]
        pit_dir = _build_fixture(
            self.root,
            "20270315",
            dates=dates,
            catalog_items=catalog,
            risk_flags={"600001.SH": {"2025-05-06": 0, "2027-03-15": 1}},
            bj_files={
                "920680.BJ": ["2025-05-06", "2025-12-11"],
                "920305.BJ": ["2025-05-06", "2026-01-05", "2026-07-09"],
            },
            sz_renames=[("2026-01-05", "000002", "变更", "示例乙旧", "示例乙")],
        )
        buf = io.StringIO()
        with redirect_stdout(buf):
            pit_compile.compile_panel(pit_dir)

        panel_path = pit_dir / "membership.json"
        self.assertTrue(panel_path.is_file())
        panel = json.loads(panel_path.read_text(encoding="utf-8"))
        self.assertEqual(panel["as_of"], "20270315")
        self.assertEqual(panel["transfers"], list(pit_compile.TRANSFERS))
        self.assertEqual(panel["exits"], ["920305.BJ", "920680.BJ"])
        self.assertEqual(panel["exit_board"], {"920680.BJ": "2025-12-11", "920305.BJ": "2026-07-09"})
        self.assertEqual(panel["st"]["600001.SH"], [_ms("2027-03-15")])
        self.assertEqual(panel["st"]["920680.BJ"], [_ms("2025-05-06"), _ms("2025-12-11")])
        self.assertEqual(panel["renames"]["000002.SZ"], [["2026-01-05", "示例乙旧", "示例乙"]])
        self.assertEqual(panel["counts"]["2027-03-15"], 2)

        gz_path = pit_dir / f"{panel['bars']}.json.gz"
        raw = gz_path.read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), panel["bars"])
        bars = json.loads(gzip.decompress(raw).decode("utf-8"))
        self.assertEqual(sorted(bars), ["920305.BJ", "920680.BJ"])

    def test_legacy_20261218_compatibility_and_reconcile(self):
        dates = ["2021-12-20", "2025-05-06", "2025-12-11", "2026-01-05", "2026-07-09", "2026-12-18"]
        catalog = [
            {"thscode": "600001.SH", "name": "沪市样本", "list_date": "2020-01-02"},
            {"thscode": "302132.SZ", "name": "更码样本", "list_date": "2010-08-27"},
            {"thscode": "920090.BJ", "name": "北交风险样本", "list_date": "2021-11-15"},
        ]
        pit_dir = _build_fixture(
            self.root,
            "20261218",
            dates=dates,
            catalog_items=catalog,
            risk_flags={"600001.SH": {"2021-12-20": 0, "2026-12-18": 0}},
            bj_files={
                "920680.BJ": ["2021-12-20", "2025-05-06", "2025-12-11"],
                "920305.BJ": ["2021-12-20", "2025-05-06", "2026-07-09"],
            },
            reconcile_files={
                "20211220.csv": ["600001.SH", "300114.SZ"],
                "1218.csv": ["600001.SH", "302132.SZ"],
            },
        )
        with redirect_stdout(io.StringIO()):
            pit_compile.compile_panel(pit_dir)

        panel = json.loads((pit_dir / "membership.json").read_text(encoding="utf-8"))
        self.assertEqual(panel["as_of"], "20261218")
        self.assertEqual(panel["members"]["920090.BJ"][0], "同辉信息")
        self.assertEqual(panel["st"]["920090.BJ"], [_ms("2026-07-09"), _ms("2026-12-18")])
        self.assertEqual(panel["exit_board"], {"920680.BJ": "2025-12-11", "920305.BJ": "2026-07-09"})
        self.assertEqual(panel["transfers"], ["832317.BJ", "833874.BJ", "833994.BJ"])
        self.assertEqual(panel["counts"]["2021-12-20"], 8)
        self.assertEqual(panel["counts"]["2026-12-18"], 3)

        # 验证 20261218 对账失败会显式报错（缺少 300114/302132 映射后名单不一致）
        _write_reconcile_csv(pit_dir / "1218.csv", ["600001.SH"])
        with self.assertRaisesRegex(ValueError, "2026-12-18 沪深名单差异"):
            pit_compile.compile_panel(pit_dir)

    def test_custom_overrides_path_injection(self):
        dates = ["2027-01-04", "2027-02-01", "2027-03-15"]
        catalog = [
            {"thscode": "600010.SH", "name": "主甲", "list_date": "2022-01-01"},
            {"thscode": "309999.SZ", "name": "新码", "list_date": "2022-01-01"},
            {"thscode": "929901.BJ", "name": "北交风险", "list_date": "2022-01-01"},
        ]
        pit_dir = _build_fixture(
            self.root,
            "20270315",
            dates=dates,
            catalog_items=catalog,
            risk_flags={"600010.SH": {"2027-01-04": 0}},
            bj_files={"929900.BJ": ["2027-01-04", "2027-02-01"]},
            reconcile_files={"custom_check.csv": ["600010.SH", "308888.SZ"]},
        )
        custom_overrides = self.root / "custom_overrides.json"
        custom_overrides.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "transfers": {"839999.BJ": ["自定义转板", "2022-01-01", "2023-01-01"]},
                    "beijing": {"929900.BJ": ["自定义北交退市", "2022-01-01", "2027-03-15"]},
                    "bj_risk": {"929901.BJ": ["2027-02-01", "自定义警示名"]},
                    "exit_board_overrides": {"929900.BJ": "2027-02-01"},
                    "ticker_changes": {"308888.SZ": "309999.SZ"},
                    "reconcile_checks": {
                        "20270315": [{"file": "custom_check.csv", "date": "2027-03-15"}]
                    },
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        with redirect_stdout(io.StringIO()):
            pit_compile.compile_panel(pit_dir, overrides_path=custom_overrides)

        panel = json.loads((pit_dir / "membership.json").read_text(encoding="utf-8"))
        self.assertEqual(panel["transfers"], ["839999.BJ"])
        self.assertEqual(panel["exits"], ["929900.BJ"])
        self.assertEqual(panel["exit_board"], {"929900.BJ": "2027-02-01"})
        self.assertEqual(panel["members"]["929901.BJ"][0], "自定义警示名")
        self.assertEqual(panel["st"]["929901.BJ"], [_ms("2027-02-01"), _ms("2027-03-15")])

    def test_missing_required_files_raise_clear_chinese_error(self):
        dates = ["2027-03-15"]
        catalog = [{"thscode": "600001.SH", "name": "示例", "list_date": "2020-01-02"}]
        empty_overrides = self.root / "empty_overrides.json"
        empty_overrides.write_text(json.dumps({"schema_version": 1}), encoding="utf-8")

        for missing_rel in (
            "history/20270315/calendar.json",
            "20270315/symbols.json",
            "pit/20270315/catalog.json",
            "pit/20270315/sznames.xlsx",
            "pit/20270315/sh.json",
            "pit/20270315/sz.xlsx",
            "pit/20270315/sz.json",
        ):
            with self.subTest(missing=missing_rel):
                case_root = self.root / f"case_{missing_rel.replace('/', '_')}"
                pit_dir = _build_fixture(case_root, "20270315", dates=dates, catalog_items=catalog)
                (case_root / missing_rel).unlink()
                with self.assertRaises(FileNotFoundError) as ctx:
                    pit_compile.compile_panel(pit_dir, overrides_path=empty_overrides)
                msg = str(ctx.exception)
                self.assertIn("缺少必需文件", msg)
                self.assertIn(Path(missing_rel).name, msg)

        # 缺失按日期配置的对账文件
        rec_root = self.root / "case_missing_reconcile"
        pit_dir = _build_fixture(rec_root, "20270315", dates=dates, catalog_items=catalog)
        rec_overrides = self.root / "rec_overrides.json"
        rec_overrides.write_text(
            json.dumps({"reconcile_checks": {"20270315": [{"file": "need.csv", "date": "2027-03-15"}]}}),
            encoding="utf-8",
        )
        with self.assertRaises(FileNotFoundError) as ctx:
            pit_compile.compile_panel(pit_dir, overrides_path=rec_overrides)
        self.assertIn("need.csv", str(ctx.exception))

    def test_invalid_folder_name_rejected(self):
        for bad_name in ("2026-12-18", "202612", "20261301", "20260230", "latest", "20261218a"):
            with self.subTest(name=bad_name):
                bad_dir = self.root / "pit" / bad_name
                bad_dir.mkdir(parents=True, exist_ok=True)
                with self.assertRaisesRegex(ValueError, "无效的截止日期目录名"):
                    pit_compile.compile_panel(bad_dir)


if __name__ == "__main__":
    unittest.main()
