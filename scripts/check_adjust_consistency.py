#!/usr/bin/env python3
"""独立离线一次性前复权一致性核对脚本（T-P2-04）。

特点：
- 不引入任何在线 Web 服务依赖，默认仅读取本地缓存或夹具 JSON；
- 支持抽检最多 N 只（默认 20）跨分红送转标的，对比：
  1) 同花顺前复权历史缓存（.json.gz）；
  2) BaoStock 退市日线 CSV 缓存；
  3) 北交所本地 .factor + .sdaily 复权结果；
  4) 可选 --with-akshare 对比（仅显式开启时按需延迟导入 akshare）。
- 支持 --fixture 与 --dry-run，输出结构化偏差核对报告（JSON + 终端摘要）。
"""

from __future__ import annotations

import argparse
import csv
import gzip
import json
import math
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

SH_TZ = timezone(timedelta(hours=8))
DEFAULT_DAILY_PICKS_DIR = Path(__file__).resolve().parents[1] / "dashboard" / ".daily-picks"


def _to_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) and num > 0 else None


def _date_ms_to_str(ms: Any) -> str | None:
    try:
        val = float(ms)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(val) or val <= 0:
        return None
    sec = val / 1000.0 if val >= 1e11 else val
    return datetime.fromtimestamp(sec, tz=SH_TZ).strftime("%Y-%m-%d")


def _normalize_series(rows: Sequence[Mapping[str, Any]] | Mapping[str, Any]) -> dict[str, float]:
    """将不同结构的日线收盘价序列统一规范为 {YYYY-MM-DD: close}。"""
    out: dict[str, float] = {}
    if isinstance(rows, Mapping):
        for k, v in rows.items():
            d = str(k).strip()[:10]
            px = _to_float(v)
            if len(d) == 10 and px is not None:
                out[d] = px
        return out

    for row in rows:
        if not isinstance(row, Mapping):
            continue
        d_raw = row.get("date") or row.get("day") or row.get("日期")
        if d_raw:
            d = str(d_raw).strip()[:10]
        else:
            d = _date_ms_to_str(row.get("date_ms")) or ""
        px = None
        for key in ("close", "close_price", "收盘"):
            if key in row:
                px = _to_float(row.get(key))
                if px is not None:
                    break
        if len(d) == 10 and px is not None:
            out[d] = px
    return out


def compare_two_series(
    series_a: Mapping[str, float],
    series_b: Mapping[str, float],
    *,
    threshold_pct: float = 0.5,
) -> dict[str, Any]:
    """对比两条前复权收盘序列的价格相对差、比值漂移与日收益率偏差。

    说明：不同数据源前复权基准日可能不同，因此除直接价格差外，
    更关键的是比值漂移 ratio_drift_pct 与同日收益率差 max_daily_ret_diff_pct。
    """
    common_dates = sorted(set(series_a) & set(series_b))
    if len(common_dates) == 0:
        return {
            "overlap_days": 0,
            "max_price_rel_diff_pct": None,
            "max_price_diff_date": None,
            "ratio_drift_pct": None,
            "max_daily_ret_diff_pct": None,
            "max_ret_diff_date": None,
            "status": "no_overlap",
        }

    ratios: list[float] = []
    max_price_diff = 0.0
    max_price_date: str | None = None
    for d in common_dates:
        pa = series_a[d]
        pb = series_b[d]
        if pa <= 0 or pb <= 0:
            continue
        ratios.append(pa / pb)
        rel_diff = abs(pa / pb - 1.0) * 100.0
        if rel_diff >= max_price_diff:
            max_price_diff = rel_diff
            max_price_date = d

    ratio_drift_pct: float | None = None
    if ratios:
        r_min = min(ratios)
        r_max = max(ratios)
        if r_min > 0:
            ratio_drift_pct = round((r_max / r_min - 1.0) * 100.0, 4)

    max_ret_diff: float | None = None
    max_ret_date: str | None = None
    for prev_d, cur_d in zip(common_dates, common_dates[1:]):
        pa0, pa1 = series_a[prev_d], series_a[cur_d]
        pb0, pb1 = series_b[prev_d], series_b[cur_d]
        if pa0 <= 0 or pb0 <= 0:
            continue
        ret_a = (pa1 / pa0 - 1.0) * 100.0
        ret_b = (pb1 / pb0 - 1.0) * 100.0
        diff = abs(ret_a - ret_b)
        if max_ret_diff is None or diff >= max_ret_diff:
            max_ret_diff = diff
            max_ret_date = cur_d

    ret_diff_val = round(max_ret_diff, 4) if max_ret_diff is not None else None
    is_mismatch = (
        (ret_diff_val is not None and ret_diff_val > threshold_pct)
        or (ratio_drift_pct is not None and ratio_drift_pct > threshold_pct)
    )
    return {
        "overlap_days": len(common_dates),
        "max_price_rel_diff_pct": round(max_price_diff, 4),
        "max_price_diff_date": max_price_date,
        "ratio_drift_pct": ratio_drift_pct,
        "max_daily_ret_diff_pct": ret_diff_val,
        "max_ret_diff_date": max_ret_date,
        "status": "mismatch" if is_mismatch else "ok",
    }


def load_bj_factor_series(folder: Path, code: str) -> dict[str, float]:
    """按 dashboard/pit_compile.py 同口径解析北交所本地 .factor + .sdaily 前复权收盘价。"""
    prefix = code[:6]
    factor_path = folder / f"{prefix}.factor"
    daily_path = folder / f"{prefix}.sdaily"
    if not (factor_path.is_file() and daily_path.is_file()):
        return {}
    raw_factor = factor_path.read_text(encoding="utf-8")
    factors_json = raw_factor.split("=", 1)[1] if "=" in raw_factor else raw_factor
    adjustments = json.JSONDecoder().raw_decode(factors_json)[0]["data"]
    rows = json.loads(daily_path.read_text(encoding="utf-8"))
    out: dict[str, float] = {}
    for row in rows:
        day = str(row.get("day") or "")[:10]
        if len(day) != 10:
            continue
        eligible = [a for a in adjustments if str(a.get("d") or "")[:10] <= day]
        if not eligible:
            continue
        factor = _to_float(max(eligible, key=lambda a: str(a.get("d") or ""))["f"])
        close = _to_float(row.get("close"))
        if factor is not None and close is not None:
            out[day] = close / factor
    return out


def load_baostock_csv_series(csv_path: Path) -> dict[str, float]:
    """读取 BaoStock 退市股前复权 CSV 缓存。"""
    if not csv_path.is_file():
        return {}
    out: dict[str, float] = {}
    with csv_path.open("r", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            day = str(row.get("date") or "")[:10]
            close = _to_float(row.get("close"))
            if len(day) == 10 and close is not None:
                out[day] = close
    return out


def load_ths_cache_sources(ths_dir: Path, target_codes: set[str] | None = None) -> dict[str, dict[str, float]]:
    """扫描本地同花顺 .json.gz 历史日线缓存。"""
    found: dict[str, dict[str, float]] = {}
    if not ths_dir.is_dir():
        return found
    for gz_path in sorted(ths_dir.glob("*.json.gz")):
        try:
            with gzip.open(gz_path, "rt", encoding="utf-8") as fh:
                batch = json.load(fh)
        except (OSError, ValueError):
            continue
        if not isinstance(batch, dict):
            continue
        for code, bars in batch.items():
            norm_code = str(code).strip().upper()
            if target_codes is not None and norm_code not in target_codes:
                continue
            if isinstance(bars, list):
                s = _normalize_series(bars)
                if s:
                    found[norm_code] = s
        if target_codes is not None and target_codes.issubset(found):
            break
    return found


def fetch_akshare_series(code: str, start_date: str, end_date: str) -> tuple[dict[str, float], str | None]:
    """按需延迟导入 akshare 获取前复权日线（仅在 --with-akshare 显式开启时调用）。"""
    try:
        import akshare as ak  # type: ignore
    except ImportError:
        return {}, "未安装 akshare，已跳过"

    symbol = code[:6]
    try:
        df = ak.stock_zh_a_hist(
            symbol=symbol,
            period="daily",
            start_date=start_date.replace("-", ""),
            end_date=end_date.replace("-", ""),
            adjust="qfq",
        )
    except Exception as exc:
        return {}, f"akshare 拉取失败: {type(exc).__name__}"

    out: dict[str, float] = {}
    try:
        for _, row in df.iterrows():
            d = str(row.get("日期") or "")[:10]
            px = _to_float(row.get("收盘"))
            if len(d) == 10 and px is not None:
                out[d] = px
    except Exception as exc:
        return {}, f"akshare 解析失败: {type(exc).__name__}"
    return out, None


def evaluate_symbols(
    symbol_sources: Mapping[str, Mapping[str, Sequence[Mapping[str, Any]] | Mapping[str, Any]]],
    *,
    threshold_pct: float = 0.5,
    mode: str = "local",
    warnings: Sequence[str] = (),
) -> dict[str, Any]:
    """对多源收盘价字典执行两两一致性比较并生成结构化报告。"""
    results: list[dict[str, Any]] = []
    mismatches: list[dict[str, Any]] = []
    source_names_seen: set[str] = set()

    for code in sorted(symbol_sources.keys()):
        raw_sources = symbol_sources[code]
        normalized: dict[str, dict[str, float]] = {}
        for src_name, raw_data in sorted(raw_sources.items()):
            series = _normalize_series(raw_data)
            if series:
                normalized[src_name] = series
                source_names_seen.add(src_name)

        names = sorted(normalized.keys())
        pairs: dict[str, dict[str, Any]] = {}
        sym_status = "single_source" if len(names) < 2 else "ok"
        max_ret_diff_seen: float | None = None
        max_ratio_drift_seen: float | None = None

        for i in range(len(names)):
            for j in range(i + 1, len(names)):
                sa, sb = names[i], names[j]
                pair_key = f"{sa}_vs_{sb}"
                cmp_res = compare_two_series(
                    normalized[sa], normalized[sb], threshold_pct=threshold_pct
                )
                pairs[pair_key] = cmp_res
                if cmp_res["status"] == "mismatch":
                    sym_status = "mismatch"
                rd = cmp_res["max_daily_ret_diff_pct"]
                if rd is not None and (max_ret_diff_seen is None or rd > max_ret_diff_seen):
                    max_ret_diff_seen = rd
                dr = cmp_res["ratio_drift_pct"]
                if dr is not None and (max_ratio_drift_seen is None or dr > max_ratio_drift_seen):
                    max_ratio_drift_seen = dr

        if len(names) >= 2 and all(p["status"] == "no_overlap" for p in pairs.values()):
            sym_status = "no_overlap"

        entry = {
            "code": code,
            "sources": names,
            "status": sym_status,
            "max_daily_ret_diff_pct": max_ret_diff_seen,
            "ratio_drift_pct": max_ratio_drift_seen,
            "pairs": pairs,
        }
        results.append(entry)
        if sym_status == "mismatch":
            mismatches.append(entry)

    ok_count = sum(1 for r in results if r["status"] == "ok")
    single_count = sum(1 for r in results if r["status"] == "single_source")
    no_overlap_count = sum(1 for r in results if r["status"] == "no_overlap")
    return {
        "mode": mode,
        "threshold_pct": float(threshold_pct),
        "sources_checked": sorted(source_names_seen),
        "warnings": list(warnings),
        "summary": {
            "total_symbols": len(results),
            "ok_count": ok_count,
            "mismatch_count": len(mismatches),
            "single_source_count": single_count,
            "no_overlap_count": no_overlap_count,
        },
        "symbols": results,
        "mismatches": mismatches,
    }


def check_consistency_from_fixture(
    fixture_path: Path,
    *,
    threshold_pct: float = 0.5,
    sample_size: int = 20,
) -> dict[str, Any]:
    """从离线夹具 JSON 加载多源数据并执行复权一致性核对。"""
    payload = json.loads(fixture_path.read_text(encoding="utf-8"))
    raw_symbols = payload.get("symbols") if isinstance(payload, dict) and "symbols" in payload else payload
    if not isinstance(raw_symbols, dict):
        raise ValueError("夹具 JSON 必须包含 symbols 映射或顶层为 {code: {source: [...]}}")
    selected_codes = sorted(raw_symbols.keys())[: max(1, int(sample_size))]
    subset = {c: raw_symbols[c] for c in selected_codes if isinstance(raw_symbols[c], dict)}
    return evaluate_symbols(subset, threshold_pct=threshold_pct, mode="fixture")


def _discover_latest_subdir(parent: Path) -> Path | None:
    if not parent.is_dir():
        return None
    dirs = sorted((p for p in parent.iterdir() if p.is_dir() and p.name.isdigit()), reverse=True)
    return dirs[0] if dirs else None


def collect_local_sources(
    *,
    ths_dir: Path | None = None,
    baostock_dir: Path | None = None,
    bj_dir: Path | None = None,
    symbols: Sequence[str] | None = None,
    sample_size: int = 20,
    with_akshare: bool = False,
    dry_run: bool = False,
) -> tuple[dict[str, dict[str, dict[str, float]]], list[str]]:
    """收集本地同花顺/BaoStock/北交所 .factor 缓存，并可选叠加 akshare 对比。"""
    warnings: list[str] = []
    if ths_dir is None:
        ths_dir = _discover_latest_subdir(DEFAULT_DAILY_PICKS_DIR / "history")
    if baostock_dir is None:
        pit_latest = _discover_latest_subdir(DEFAULT_DAILY_PICKS_DIR / "pit")
        baostock_dir = (pit_latest / "bars") if pit_latest else None
    if bj_dir is None:
        pit_latest = _discover_latest_subdir(DEFAULT_DAILY_PICKS_DIR / "pit")
        bj_dir = pit_latest

    explicit_codes = [c.strip().upper() for c in (symbols or []) if c.strip()]
    collected: dict[str, dict[str, dict[str, float]]] = {}

    bs_codes: list[str] = []
    if baostock_dir and baostock_dir.is_dir():
        bs_codes = sorted(p.stem.upper() for p in baostock_dir.glob("*.csv"))
    else:
        warnings.append("未发现本地 BaoStock 缓存目录，已跳过 baostock 源")

    bj_codes: list[str] = []
    if bj_dir and bj_dir.is_dir():
        for fp in sorted(bj_dir.glob("*.factor")):
            if (bj_dir / f"{fp.stem}.sdaily").is_file():
                bj_codes.append(f"{fp.stem}.BJ")
    else:
        warnings.append("未发现本地北交所 .factor 缓存目录，已跳过 bj_factor 源")

    if explicit_codes:
        candidate_codes = explicit_codes[: max(1, sample_size)]
    else:
        # 优先挑选跨源重叠/退市/北交所标的，最多抽检 sample_size 只
        seen: list[str] = []
        for c in bs_codes + bj_codes:
            if c not in seen:
                seen.append(c)
        candidate_codes = seen[: max(1, sample_size)]

    if ths_dir and ths_dir.is_dir():
        target_set = set(candidate_codes) if candidate_codes else None
        ths_data = load_ths_cache_sources(ths_dir, target_codes=target_set)
        if not candidate_codes:
            candidate_codes = sorted(ths_data.keys())[: max(1, sample_size)]
        for code in candidate_codes:
            if code in ths_data:
                collected.setdefault(code, {})["ths"] = ths_data[code]
    else:
        warnings.append("未发现本地同花顺历史缓存目录，已跳过 ths 源")

    for code in candidate_codes:
        if baostock_dir and baostock_dir.is_dir():
            s_bs = load_baostock_csv_series(baostock_dir / f"{code}.csv")
            if s_bs:
                collected.setdefault(code, {})["baostock"] = s_bs
        if bj_dir and bj_dir.is_dir() and code.endswith(".BJ"):
            s_bj = load_bj_factor_series(bj_dir, code)
            if s_bj:
                collected.setdefault(code, {})["bj_factor"] = s_bj

    if with_akshare and not dry_run:
        for code in candidate_codes:
            existing = collected.get(code) or {}
            all_dates = sorted(d for src in existing.values() for d in src.keys())
            start_d = all_dates[0] if all_dates else "2022-01-01"
            end_d = all_dates[-1] if all_dates else datetime.now(SH_TZ).strftime("%Y-%m-%d")
            s_ak, err = fetch_akshare_series(code, start_d, end_d)
            if err:
                warnings.append(f"{code}: {err}")
                if "未安装 akshare" in err:
                    break
            elif s_ak:
                collected.setdefault(code, {})["akshare"] = s_ak
    elif with_akshare and dry_run:
        warnings.append("dry-run 模式：未实际发起 akshare 请求")

    return collected, warnings


def format_report_text(report: Mapping[str, Any]) -> str:
    s = report["summary"]
    lines = [
        f"[前复权一致性核对报告] 模式={report['mode']} 阈值={report['threshold_pct']:.2f}%",
        f"数据源: {', '.join(report['sources_checked']) or '无'}",
        (
            f"总标的={s['total_symbols']} 一致={s['ok_count']} "
            f"偏差={s['mismatch_count']} 单源={s['single_source_count']} 无重叠={s['no_overlap_count']}"
        ),
    ]
    for w in report.get("warnings") or []:
        lines.append(f"警告: {w}")
    for item in report.get("symbols") or []:
        rd = "-" if item["max_daily_ret_diff_pct"] is None else f"{item['max_daily_ret_diff_pct']:.4f}%"
        dr = "-" if item["ratio_drift_pct"] is None else f"{item['ratio_drift_pct']:.4f}%"
        lines.append(
            f"  {item['code']} [{item['status']}] 源={','.join(item['sources'])} "
            f"最大日收益差={rd} 比值漂移={dr}"
        )
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="离线抽检多源前复权一致性（T-P2-04）")
    parser.add_argument("--fixture", type=Path, help="离线夹具 JSON 路径")
    parser.add_argument("--ths-dir", type=Path, help="同花顺历史 .json.gz 缓存目录")
    parser.add_argument("--baostock-dir", type=Path, help="BaoStock 退市 CSV 缓存目录")
    parser.add_argument("--bj-dir", type=Path, help="北交所 .factor/.sdaily 目录")
    parser.add_argument("--symbols", help="逗号分隔的抽检代码列表，如 600519.SH,000001.SZ")
    parser.add_argument("--sample-size", type=int, default=20, help="抽检标的数量上限（默认 20）")
    parser.add_argument("--threshold-pct", type=float, default=0.5, help="偏差告警阈值百分数（默认 0.5）")
    parser.add_argument("--with-akshare", action="store_true", help="显式开启 AKShare 前复权对比（默认关闭）")
    parser.add_argument("--dry-run", action="store_true", help="仅预演检查范围，不调用外部源、不写输出文件")
    parser.add_argument("--output", type=Path, help="可选输出 JSON 报告路径")
    args = parser.parse_args(argv)

    if args.fixture:
        report = check_consistency_from_fixture(
            args.fixture, threshold_pct=args.threshold_pct, sample_size=args.sample_size
        )
    else:
        sym_list = [x.strip() for x in args.symbols.split(",")] if args.symbols else None
        collected, warnings = collect_local_sources(
            ths_dir=args.ths_dir,
            baostock_dir=args.baostock_dir,
            bj_dir=args.bj_dir,
            symbols=sym_list,
            sample_size=args.sample_size,
            with_akshare=args.with_akshare,
            dry_run=args.dry_run,
        )
        mode = "dry-run" if args.dry_run else ("local+akshare" if args.with_akshare else "local")
        report = evaluate_symbols(
            collected, threshold_pct=args.threshold_pct, mode=mode, warnings=warnings
        )

    print(format_report_text(report))
    if args.output and not args.dry_run:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
