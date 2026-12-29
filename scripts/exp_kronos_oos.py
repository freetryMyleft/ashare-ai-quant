#!/usr/bin/env python3
"""T-P2-05: Kronos 1/3/5 日离线 OOS 实证与现有本地账本只读诊断脚本。

严格约束：
- 零联网：强制设置 HF_HUB_OFFLINE=1 / TRANSFORMERS_OFFLINE=1 / HF_HUB_DISABLE_TELEMETRY=1。
- 零副作用：绝不写入 dashboard/.sim-portfolio/ 或 dashboard/.daily-picks/；
  所有 kronos_eval 账本计算仅在 TemporaryDirectory 临时副本中完成。
- 零私人持仓暴露：对既有账本中的 holdings 作用域仅输出匿名汇总统计，
  绝不打印或保存任何非指数个股代码或名称。
"""

from __future__ import annotations

import copy
import gzip
import json
import os
import pathlib
import statistics
import subprocess
import sys
import tempfile
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from dashboard import kronos_eval, kronos_forecast

SH = timezone(timedelta(hours=8))

LEDGER_PATH = REPO_ROOT / "dashboard" / ".sim-portfolio" / "kronos_eval_ledger.json"
CACHE_DIR = REPO_ROOT / "dashboard" / ".sim-portfolio" / "kronos_cache"
HISTORY_DIR = REPO_ROOT / "dashboard" / ".daily-picks" / "history" / "20261218"
KRONOS_REPO_DIR = REPO_ROOT / "dashboard" / ".kronos-repo"
KRONOS_ENV_PY = REPO_ROOT / "dashboard" / ".kronos-env" / "bin" / "python"
KRONOS_WORKER = REPO_ROOT / "dashboard" / "kronos_worker.py"

# 6 只公开流动性代表股（跨行业、跨板块：沪主板/深主板/创业板/科创板）
SAMPLE_STOCKS: list[tuple[str, str, str, str]] = [
    ("600519.SH", "贵州茅台", "白酒消费", "沪主板(10%)"),
    ("600036.SH", "招商银行", "银行金融", "沪主板(10%)"),
    ("002594.SZ", "比亚迪", "新能源整车", "深主板(10%)"),
    ("300750.SZ", "宁德时代", "锂电储能", "创业板(20%)"),
    ("601899.SH", "紫金矿业", "有色资源", "沪主板(10%)"),
    ("688981.SH", "中芯国际", "半导体科技", "科创板(20%)"),
]

# 5 个按事前市况（past20d / past60d 收益）选定的历史截断日（均满足前后 K 线完整）
CUTOFF_REGIMES: list[tuple[str, str]] = [
    ("2022-10-28", "熊市探底"),
    ("2023-11-15", "弱势震荡"),
    ("2024-10-08", "急涨高点"),
    ("2025-08-15", "温和上行"),
    ("2026-12-10", "近期偏弱"),
]

MODELS_TO_EVAL: list[str] = ["Kronos-small", "Kronos-base"]
MAX_INFER_BARS = kronos_forecast.MAX_INFER_BARS  # 90
SAMPLE_COUNT = 5
SEED = 42


def _ms_to_date(ms: int | float) -> str:
    return datetime.fromtimestamp(float(ms) / 1000.0, tz=SH).strftime("%Y-%m-%d")


def _load_sample_bars(target_codes: set[str]) -> dict[str, list[dict[str, Any]]]:
    """只读从 history/20261218 加载指定公开代表股的完整日线。"""
    out: dict[str, list[dict[str, Any]]] = {}
    for gz_path in sorted(HISTORY_DIR.glob("*.json.gz")):
        payload = json.loads(gzip.decompress(gz_path.read_bytes()).decode("utf-8"))
        for code in target_codes:
            if code in out or code not in payload:
                continue
            raw_list = payload[code]
            bars: list[dict[str, Any]] = []
            for b in raw_list:
                d_str = _ms_to_date(b["date_ms"])
                bars.append(
                    {
                        "date": d_str,
                        "open": float(b["open_price"]),
                        "high": float(b["high_price"]),
                        "low": float(b["low_price"]),
                        "close": float(b["close_price"]),
                        "volume": float(b.get("volume") or 0.0),
                        "amount": float(b.get("turnover") or 0.0),
                    }
                )
            bars.sort(key=lambda x: x["date"])
            out[code] = bars
        if len(out) == len(target_codes):
            break
    missing = target_codes - set(out.keys())
    if missing:
        raise RuntimeError(f"history/20261218 缺失标的: {sorted(missing)}")
    return out


def _diagnose_existing_ledger_and_cache() -> dict[str, Any]:
    """仅在内存中只读诊断现有 kronos_eval_ledger.json 与 kronos_cache/。"""
    raw_ledger = json.loads(LEDGER_PATH.read_text(encoding="utf-8"))
    records = raw_ledger.get("records", {})

    by_scope = dict(Counter(str(r.get("scope") or "") for r in records.values()))
    by_status = dict(Counter(str(r.get("status") or "") for r in records.values()))
    by_model = dict(Counter(str(r.get("model") or "") for r in records.values()))
    by_engine = dict(Counter(str(r.get("engine") or "") for r in records.values()))
    by_scope_status = {
        f"{k[0]}|{k[1]}": v
        for k, v in Counter(
            (str(r.get("scope") or ""), str(r.get("status") or "")) for r in records.values()
        ).items()
    }
    pred_dates = sorted({str(r.get("pred_date") or "") for r in records.values() if r.get("pred_date")})
    target_dates = sorted({str(r.get("target_date") or "") for r in records.values() if r.get("target_date")})
    field_stats = {
        "has_horizons": sum(1 for r in records.values() if isinstance(r.get("horizons"), dict) and r.get("horizons")),
        "has_momentum_5d_pct": sum(1 for r in records.values() if r.get("momentum_5d_pct") is not None),
        "has_raw_pred_close": sum(1 for r in records.values() if r.get("raw_pred_close") is not None),
        "has_calibrated_pred_close": sum(1 for r in records.values() if r.get("calibrated_pred_close") is not None),
    }

    # 用新版 kronos_eval 仅在临时副本中计算汇总（绝不写原账本）
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = pathlib.Path(tmpdir) / "ledger_ro.json"
        tmp_path.write_text(json.dumps(copy.deepcopy(raw_ledger), ensure_ascii=False), encoding="utf-8")
        rep_all = kronos_eval.get_eval_report(scope="all", path=tmp_path)
        rep_market = kronos_eval.get_eval_report(scope="market", path=tmp_path)
        rep_holdings = kronos_eval.get_eval_report(scope="holdings", path=tmp_path)

    # 仅保留公开指数明细，holdings 仅输出脱敏汇总
    market_details: list[dict[str, Any]] = []
    for r in sorted(
        (x for x in records.values() if str(x.get("scope") or "") == "market"),
        key=lambda x: (str(x.get("pred_date")), str(x.get("thscode"))),
    ):
        market_details.append(
            {
                "thscode": r.get("thscode"),
                "name": r.get("name"),
                "model": r.get("model"),
                "pred_date": r.get("pred_date"),
                "target_date": r.get("target_date"),
                "status": r.get("status"),
                "base_close": r.get("base_close"),
                "pred_close": r.get("pred_close"),
                "actual_close": r.get("actual_close"),
                "pred_return_pct": r.get("pred_return_pct"),
                "actual_return_pct": r.get("actual_return_pct"),
                "abs_error_pct": r.get("abs_error_pct"),
                "direction_hit": r.get("direction_hit"),
                "in_band": r.get("in_band"),
            }
        )

    # kronos_cache 只读汇总
    cache_files = sorted(CACHE_DIR.glob("*.json"))
    cache_models: Counter[str] = Counter()
    cache_engines: Counter[str] = Counter()
    cache_last_dates: Counter[str] = Counter()
    cache_pred_lens: Counter[int] = Counter()
    index_count = 0
    cache_has_mom5 = 0
    extreme_index_t1: list[dict[str, Any]] = []
    for f in cache_files:
        d = json.loads(f.read_text(encoding="utf-8"))
        code = str(d.get("thscode") or f.stem.split("__")[0]).upper()
        is_idx = code in kronos_forecast.INDEX_CODES
        if is_idx:
            index_count += 1
        cache_models[str(d.get("model") or "")] += 1
        cache_engines[str(d.get("engine") or "")] += 1
        cache_last_dates[str(d.get("last_date") or "")] += 1
        fc = d.get("forecast")
        cache_pred_lens[len(fc) if isinstance(fc, list) else -1] += 1
        if d.get("momentum_5d_pct") is not None:
            cache_has_mom5 += 1
        if is_idx and isinstance(fc, list) and fc and d.get("last_close"):
            lc = float(d["last_close"])
            r1 = (float(fc[0]["close"]) - lc) / lc * 100.0
            if abs(r1) >= 5.0:
                extreme_index_t1.append(
                    {
                        "thscode": code,
                        "model": d.get("model"),
                        "last_date": d.get("last_date"),
                        "target_date": fc[0].get("date"),
                        "pred_t1_return_pct": round(r1, 2),
                    }
                )
    extreme_index_t1.sort(key=lambda x: abs(x["pred_t1_return_pct"]), reverse=True)

    return {
        "ledger": {
            "updated_at": raw_ledger.get("updated_at"),
            "total": len(records),
            "by_scope": by_scope,
            "by_status": by_status,
            "by_model": by_model,
            "by_engine": by_engine,
            "by_scope_status": by_scope_status,
            "pred_dates": pred_dates,
            "target_dates": target_dates,
            "field_stats": field_stats,
            "eval_summary_all": rep_all["summary"],
            "eval_summary_market": rep_market["summary"],
            "eval_summary_holdings_anon": rep_holdings["summary"],
            "by_horizon_all": {
                k: {
                    "settled_count": v["settled_count"],
                    "direction_hit_rate_pct": v["direction_hit_rate_pct"],
                    "mae_return_pct": v["mae_return_pct"],
                }
                for k, v in rep_all["by_horizon"].items()
            },
            "market_details": market_details,
        },
        "cache": {
            "total_files": len(cache_files),
            "index_files": index_count,
            "non_index_files": len(cache_files) - index_count,
            "by_model": dict(cache_models),
            "by_engine": dict(cache_engines),
            "by_last_date": dict(sorted(cache_last_dates.items())),
            "by_forecast_len": {str(k): v for k, v in sorted(cache_pred_lens.items())},
            "has_momentum_5d_pct": cache_has_mom5,
            "extreme_index_t1_ge_5pct_count": len(extreme_index_t1),
            "extreme_index_t1_samples": extreme_index_t1[:10],
        },
    }


def _run_offline_batch(model_key: str, items: list[dict[str, Any]]) -> dict[str, Any]:
    """严格离线调用 kronos_worker.py 批量推理，绝不触碰 kronos_cache/。"""
    model_id, tokenizer_id, max_context = kronos_forecast.MODEL_SPECS[model_key]
    payload = {
        "repo_dir": str(KRONOS_REPO_DIR.resolve()),
        "model_id": model_id,
        "tokenizer_id": tokenizer_id,
        "max_context": max_context,
        "pred_len": 5,
        "temperature": kronos_forecast.DEFAULT_TEMPERATURE,
        "top_p": kronos_forecast.DEFAULT_TOP_P,
        "sample_count": SAMPLE_COUNT,
        "clip": 5.0,
        "seed": SEED,
        "items": [
            {
                "thscode": it["item_id"],
                "bars": it["feed_bars"],
                "future_dates": it["future_dates"],
            }
            for it in items
        ],
    }
    env = os.environ.copy()
    env["HF_HUB_OFFLINE"] = "1"
    env["TRANSFORMERS_OFFLINE"] = "1"
    env["HF_HUB_DISABLE_TELEMETRY"] = "1"

    t0 = time.monotonic()
    proc = subprocess.run(
        [str(KRONOS_ENV_PY), str(KRONOS_WORKER)],
        input=json.dumps(payload, ensure_ascii=False),
        text=True,
        capture_output=True,
        env=env,
        timeout=180,
        check=False,
    )
    wall_s = round(time.monotonic() - t0, 2)
    if proc.returncode != 0:
        raise RuntimeError(
            f"{model_key} worker 失败 (rc={proc.returncode}): {proc.stdout[:400]} | {proc.stderr[:400]}"
        )
    resp = json.loads(proc.stdout.strip().splitlines()[-1])
    if not resp.get("ok"):
        raise RuntimeError(f"{model_key} worker 返回 ok=False: {resp.get('error')}")
    resp["wall_s"] = wall_s
    resp["model_id"] = model_id
    resp["tokenizer_id"] = tokenizer_id
    return resp


def _evaluate_model_predictions(
    model_key: str,
    samples: list[dict[str, Any]],
    worker_resp: dict[str, Any],
    *,
    apply_limits: bool,
) -> dict[str, Any]:
    """用新版 dashboard.kronos_eval 在临时目录中完成 T+1/T+3/T+5 多日结算与基准对比。"""
    results = worker_resp["results"]
    hist_map: dict[tuple[str, str], float] = {}
    clamped_count = 0
    clamped_t1_count = 0
    sample_records_out: list[dict[str, Any]] = []

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_ledger = pathlib.Path(tmpdir) / "oos_ledger.json"

        for s in samples:
            item_id = s["item_id"]
            if item_id not in results:
                continue
            raw_fc = results[item_id]["forecast"]
            if apply_limits:
                fc, was_clamped = kronos_forecast._enforce_ashare_limits(
                    s["code"], s["last_close"], raw_fc, is_index=False
                )
                if was_clamped:
                    clamped_count += 1
                if abs(float(fc[0]["close"]) - float(raw_fc[0]["close"])) > 1e-4:
                    clamped_t1_count += 1
            else:
                fc = copy.deepcopy(raw_fc)

            # 注意：kronos_eval 以 f"{target_date}|{thscode}|holdings" 为键，
            # 不同截断日的 target_date 均不重复，因此 30 条样本互不覆盖。
            for fbar, abar in zip(fc, s["actual_future_bars"]):
                hist_map[(s["code"], fbar["date"])] = float(abar["close"])

            snap = {
                "ran_at": f"{s['cutoff_date']} 15:05:00 +0800",
                "model": model_key,
                "engine": "kronos",
                "names": {s["code"]: s["name"]},
                "items": {
                    s["code"]: {
                        "thscode": s["code"],
                        "name": s["name"],
                        "last_date": s["cutoff_date"],
                        "last_close": s["last_close"],
                        "model": model_key,
                        "engine": "kronos",
                        "momentum_5d_pct": s["momentum_5d_pct"],
                        "forecast": fc,
                    }
                },
            }
            kronos_eval.record_batch_snapshot(snap, path=tmp_ledger)

        def _history_fetcher(code: str, target_date: str) -> float | None:
            return hist_map.get((code, target_date))

        report = kronos_eval.reconcile_predictions(
            quote_fetcher=None,
            history_fetcher=_history_fetcher,
            now=datetime(2026, 12, 29, 16, 0, tzinfo=SH),
            path=tmp_ledger,
        )

        # 读取完整已结算记录（按市况与失败案例分组分析）
        ledger_data = json.loads(tmp_ledger.read_text(encoding="utf-8"))
        meta_by_key = {f"{s['future_dates'][0]}|{s['code']}|holdings": s for s in samples}
        for key, rec in ledger_data["records"].items():
            meta = meta_by_key.get(key)
            if not meta:
                continue
            row = {
                "code": meta["code"],
                "name": meta["name"],
                "sector": meta["sector"],
                "board": meta["board"],
                "cutoff_date": meta["cutoff_date"],
                "regime": meta["regime"],
                "momentum_5d_pct": rec.get("momentum_5d_pct"),
                "T+1": _slim_horizon(rec["horizons"]["T+1"]),
                "T+3": _slim_horizon(rec["horizons"]["T+3"]),
                "T+5": _slim_horizon(rec["horizons"]["T+5"]),
            }
            sample_records_out.append(row)

    # 分市况汇总（T+1 与 T+5）
    by_regime: dict[str, Any] = {}
    for _, reg_name in CUTOFF_REGIMES:
        rows = [r for r in sample_records_out if r["regime"] == reg_name]
        if not rows:
            continue
        by_regime[reg_name] = {
            "count": len(rows),
            "T+1": _quick_stats([r["T+1"] for r in rows], 1, rows),
            "T+3": _quick_stats([r["T+3"] for r in rows], 3, rows),
            "T+5": _quick_stats([r["T+5"] for r in rows], 5, rows),
        }

    # 最差失败案例（按 T+5 绝对误差与 T+1 绝对误差各取 Top 5）
    worst_t1 = sorted(sample_records_out, key=lambda r: r["T+1"]["abs_error_pct"] or 0.0, reverse=True)[:5]
    worst_t5 = sorted(sample_records_out, key=lambda r: r["T+5"]["abs_error_pct"] or 0.0, reverse=True)[:5]

    return {
        "model": model_key,
        "apply_limits": apply_limits,
        "clamped_samples": clamped_count,
        "clamped_t1_changed_samples": clamped_t1_count,
        "sample_count": len(sample_records_out),
        "by_horizon": report["by_horizon"],
        "by_regime": by_regime,
        "worst_t1": worst_t1,
        "worst_t5": worst_t5,
        "records": sample_records_out,
    }


def _slim_horizon(h: dict[str, Any]) -> dict[str, Any]:
    return {
        "target_date": h.get("target_date"),
        "base_close": h.get("base_close"),
        "pred_close": h.get("pred_close"),
        "actual_close": h.get("actual_close"),
        "pred_return_pct": h.get("pred_return_pct"),
        "actual_return_pct": h.get("actual_return_pct"),
        "abs_error_pct": h.get("abs_error_pct"),
        "return_diff_pct": h.get("return_diff_pct"),
        "direction_hit": h.get("direction_hit"),
        "in_band": h.get("in_band"),
    }


def _quick_stats(h_rows: list[dict[str, Any]], h_days: int, parent_rows: list[dict[str, Any]]) -> dict[str, Any]:
    abs_err = [float(x["abs_error_pct"]) for x in h_rows if x["abs_error_pct"] is not None]
    rw_err = [abs(float(x["actual_return_pct"])) for x in h_rows if x["actual_return_pct"] is not None]
    hits = [bool(x["direction_hit"]) for x in h_rows if isinstance(x["direction_hit"], bool)]
    mom_err = []
    mom_hits = []
    scale = h_days / 5.0
    for h, p in zip(h_rows, parent_rows):
        if p["momentum_5d_pct"] is not None and h["actual_return_pct"] is not None:
            pred = float(p["momentum_5d_pct"]) * scale
            act = float(h["actual_return_pct"])
            mom_err.append(abs(act - pred))
            mom_hits.append((pred > 0) == (act > 0) if (pred != 0 and act != 0) else pred == act)
    return {
        "kronos_mae": round(statistics.mean(abs_err), 4) if abs_err else None,
        "rw_mae": round(statistics.mean(rw_err), 4) if rw_err else None,
        "mom5_mae": round(statistics.mean(mom_err), 4) if mom_err else None,
        "kronos_hit_pct": round(sum(hits) / len(hits) * 100.0, 2) if hits else None,
        "mom5_hit_pct": round(sum(mom_hits) / len(mom_hits) * 100.0, 2) if mom_hits else None,
    }


def _build_samples() -> tuple[list[dict[str, Any]], dict[str, dict[str, float]]]:
    """构造 6×5=30 组严格时间截断样本（只喂 T 及之前 MAX_INFER_BARS 根 K 线）。"""
    codes = {c for c, _, _, _ in SAMPLE_STOCKS}
    bars_map = _load_sample_bars(codes)
    samples: list[dict[str, Any]] = []
    regime_stats: dict[str, dict[str, float]] = {}

    for cutoff_date, regime_name in CUTOFF_REGIMES:
        p20_list, p60_list, f1_list, f3_list, f5_list = [], [], [], [], []
        for code, name, sector, board in SAMPLE_STOCKS:
            bars = bars_map[code]
            dates = [b["date"] for b in bars]
            if cutoff_date not in dates:
                raise RuntimeError(f"{code} 缺失截断日 {cutoff_date}")
            idx = dates.index(cutoff_date)
            if idx < MAX_INFER_BARS or idx + 5 >= len(bars):
                raise RuntimeError(f"{code} 在 {cutoff_date} 前后 K 线不足 (idx={idx}, len={len(bars)})")

            hist_bars = bars[: idx + 1]
            feed_bars = hist_bars[-MAX_INFER_BARS:]
            assert feed_bars[-1]["date"] == cutoff_date, "严禁未来函数泄漏"

            future_dates = kronos_forecast.next_trading_dates(cutoff_date, 5)
            actual_future = bars[idx + 1 : idx + 6]
            actual_dates = [b["date"] for b in actual_future]
            if future_dates != actual_dates:
                raise RuntimeError(
                    f"{code} {cutoff_date}: next_trading_dates={future_dates} != actual_dates={actual_dates}"
                )

            mom5 = kronos_forecast._calc_momentum_5d_pct(hist_bars)
            p20 = (bars[idx]["close"] / bars[idx - 20]["close"] - 1.0) * 100.0
            p60 = (bars[idx]["close"] / bars[idx - 60]["close"] - 1.0) * 100.0
            f1 = (actual_future[0]["close"] / bars[idx]["close"] - 1.0) * 100.0
            f3 = (actual_future[2]["close"] / bars[idx]["close"] - 1.0) * 100.0
            f5 = (actual_future[4]["close"] / bars[idx]["close"] - 1.0) * 100.0
            p20_list.append(p20)
            p60_list.append(p60)
            f1_list.append(f1)
            f3_list.append(f3)
            f5_list.append(f5)

            samples.append(
                {
                    "item_id": f"{code}@{cutoff_date}",
                    "code": code,
                    "name": name,
                    "sector": sector,
                    "board": board,
                    "cutoff_date": cutoff_date,
                    "regime": regime_name,
                    "last_close": bars[idx]["close"],
                    "momentum_5d_pct": mom5,
                    "past_20d_pct": round(p20, 2),
                    "past_60d_pct": round(p60, 2),
                    "feed_bars": feed_bars,
                    "future_dates": future_dates,
                    "actual_future_bars": actual_future,
                }
            )
        regime_stats[cutoff_date] = {
            "regime": regime_name,
            "avg_past_20d_pct": round(statistics.mean(p20_list), 2),
            "avg_past_60d_pct": round(statistics.mean(p60_list), 2),
            "avg_fwd_1d_pct": round(statistics.mean(f1_list), 2),
            "avg_fwd_3d_pct": round(statistics.mean(f3_list), 2),
            "avg_fwd_5d_pct": round(statistics.mean(f5_list), 2),
            "end_date": samples[-1]["future_dates"][-1],
        }
    return samples, regime_stats


def main() -> int:
    t_start = time.monotonic()
    print("[exp_kronos_oos] 1) 只读诊断现有账本与缓存...", file=sys.stderr)
    diag = _diagnose_existing_ledger_and_cache()

    print("[exp_kronos_oos] 2) 构造 6×5=30 组严格时间截断样本...", file=sys.stderr)
    samples, regime_stats = _build_samples()

    model_runs: dict[str, Any] = {}
    for model_key in MODELS_TO_EVAL:
        print(f"[exp_kronos_oos] 3) 离线推理 {model_key} (30 组)...", file=sys.stderr)
        resp = _run_offline_batch(model_key, samples)
        eval_clamped = _evaluate_model_predictions(model_key, samples, resp, apply_limits=True)
        eval_raw = _evaluate_model_predictions(model_key, samples, resp, apply_limits=False)
        model_runs[model_key] = {
            "model_id": resp["model_id"],
            "tokenizer_id": resp["tokenizer_id"],
            "device": resp["device"],
            "worker_elapsed_ms": resp["elapsed_ms"],
            "wall_s": resp["wall_s"],
            "errors": resp.get("errors", {}),
            "eval_production_clamped": eval_clamped,
            "eval_raw_unclamped": {
                "by_horizon": eval_raw["by_horizon"],
                "worst_t1_max_abs_err": max(
                    (r["T+1"]["abs_error_pct"] or 0.0) for r in eval_raw["records"]
                ),
                "worst_t5_max_abs_err": max(
                    (r["T+5"]["abs_error_pct"] or 0.0) for r in eval_raw["records"]
                ),
            },
        }
        print(
            f"[exp_kronos_oos]    {model_key} 完成: device={resp['device']}, "
            f"wall={resp['wall_s']}s, errors={len(resp.get('errors', {}))}",
            file=sys.stderr,
        )

    total_wall_s = round(time.monotonic() - t_start, 2)
    output = {
        "run_date": "2026-12-29",
        "experiment": "T-P2-05 Kronos 1/3/5日离线 OOS 实证",
        "total_wall_s": total_wall_s,
        "config": {
            "sample_stocks": SAMPLE_STOCKS,
            "cutoff_regimes": CUTOFF_REGIMES,
            "sample_count": len(samples),
            "max_infer_bars": MAX_INFER_BARS,
            "sample_count_per_infer": SAMPLE_COUNT,
            "temperature": kronos_forecast.DEFAULT_TEMPERATURE,
            "top_p": kronos_forecast.DEFAULT_TOP_P,
            "seed": SEED,
            "offline_env": True,
        },
        "regime_stats": regime_stats,
        "existing_diagnosis": diag,
        "model_runs": model_runs,
    }
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
