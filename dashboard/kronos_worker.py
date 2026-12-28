#!/usr/bin/env python3
"""Kronos 子进程推理器（运行在隔离 venv dashboard/.kronos-env 内）。

从 stdin 读取 JSON 请求，从 stdout 输出纯 JSON 推理结果，
避免把 torch / pandas 等重依赖引入主看盘服务进程。
支持两种输入格式：
1. 单标的：{..., bars: [...], future_dates: [...]}
2. 批量：{..., items: [{thscode, bars, future_dates}, ...]}（只加载一次模型权重）
"""

from __future__ import annotations

import json
import os
import sys
import time
from typing import Any


def _log(msg: str) -> None:
    print(f"[kronos_worker] {msg}", file=sys.stderr, flush=True)


MAX_INFER_BARS = 90


def _calc_time_stamps(ts_list: list[str], pd_mod: Any) -> Any:
    s = pd_mod.Series(pd_mod.to_datetime(ts_list))
    out = pd_mod.DataFrame()
    out["minute"] = s.dt.minute
    out["hour"] = s.dt.hour
    out["weekday"] = s.dt.weekday
    out["day"] = s.dt.day
    out["month"] = s.dt.month
    return out


def _pick_device(torch_mod: Any) -> str:
    env_dev = os.environ.get("KRONOS_DEVICE", "").strip()
    if env_dev:
        return env_dev
    if torch_mod.cuda.is_available():
        return "cuda:0"
    if hasattr(torch_mod.backends, "mps") and torch_mod.backends.mps.is_available():
        return "mps"
    return "cpu"


def _run_sampled_inference(
    tokenizer: Any,
    model: Any,
    sample_from_logits: Any,
    torch_mod: Any,
    np_mod: Any,
    x_np: Any,
    x_stamp_np: Any,
    y_stamp_np: Any,
    max_context: int,
    pred_len: int,
    clip: float,
    temperature: float,
    top_p: float,
    sample_count: int,
    device: str,
) -> Any:
    """一次 batch 并行采样 sample_count 条未来路径，返回 shape=(sample_count, pred_len, 6)。"""
    with torch_mod.no_grad():
        x_t = torch_mod.from_numpy(x_np.astype(np_mod.float32))[None, ...].to(device)
        x_st = torch_mod.from_numpy(x_stamp_np.astype(np_mod.float32))[None, ...].to(device)
        y_st = torch_mod.from_numpy(y_stamp_np.astype(np_mod.float32))[None, ...].to(device)

        x_t = torch_mod.clip(x_t, -clip, clip)
        x_t = x_t.unsqueeze(1).repeat(1, sample_count, 1, 1).reshape(-1, x_t.size(1), x_t.size(2))
        x_st = x_st.unsqueeze(1).repeat(1, sample_count, 1, 1).reshape(-1, x_st.size(1), x_st.size(2))
        y_st = y_st.unsqueeze(1).repeat(1, sample_count, 1, 1).reshape(-1, y_st.size(1), y_st.size(2))

        x_token = tokenizer.encode(x_t, half=True)
        initial_seq_len = x_t.size(1)
        batch_size = x_token[0].size(0)
        total_seq_len = initial_seq_len + pred_len
        full_stamp = torch_mod.cat([x_st, y_st], dim=1)

        generated_pre = x_token[0].new_empty(batch_size, pred_len)
        generated_post = x_token[1].new_empty(batch_size, pred_len)

        pre_buffer = x_token[0].new_zeros(batch_size, max_context)
        post_buffer = x_token[1].new_zeros(batch_size, max_context)
        buffer_len = min(initial_seq_len, max_context)
        if buffer_len > 0:
            start_idx = max(0, initial_seq_len - max_context)
            pre_buffer[:, :buffer_len] = x_token[0][:, start_idx : start_idx + buffer_len]
            post_buffer[:, :buffer_len] = x_token[1][:, start_idx : start_idx + buffer_len]

        for i in range(pred_len):
            current_seq_len = initial_seq_len + i
            window_len = min(current_seq_len, max_context)
            if current_seq_len <= max_context:
                input_tokens = [pre_buffer[:, :window_len], post_buffer[:, :window_len]]
            else:
                input_tokens = [pre_buffer, post_buffer]

            context_end = current_seq_len
            context_start = max(0, context_end - max_context)
            current_stamp = full_stamp[:, context_start:context_end, :].contiguous()

            s1_logits, context = model.decode_s1(input_tokens[0], input_tokens[1], current_stamp)
            s1_logits = s1_logits[:, -1, :]
            sample_pre = sample_from_logits(
                s1_logits, temperature=temperature, top_k=0, top_p=top_p, sample_logits=True
            )

            s2_logits = model.decode_s2(context, sample_pre)
            s2_logits = s2_logits[:, -1, :]
            sample_post = sample_from_logits(
                s2_logits, temperature=temperature, top_k=0, top_p=top_p, sample_logits=True
            )

            generated_pre[:, i] = sample_pre.squeeze(-1)
            generated_post[:, i] = sample_post.squeeze(-1)

            if current_seq_len < max_context:
                pre_buffer[:, current_seq_len] = sample_pre.squeeze(-1)
                post_buffer[:, current_seq_len] = sample_post.squeeze(-1)
            else:
                pre_buffer.copy_(torch_mod.roll(pre_buffer, shifts=-1, dims=1))
                post_buffer.copy_(torch_mod.roll(post_buffer, shifts=-1, dims=1))
                pre_buffer[:, -1] = sample_pre.squeeze(-1)
                post_buffer[:, -1] = sample_post.squeeze(-1)

        full_pre = torch_mod.cat([x_token[0], generated_pre], dim=1)
        full_post = torch_mod.cat([x_token[1], generated_post], dim=1)
        context_start = max(0, total_seq_len - max_context)
        input_tokens = [
            full_pre[:, context_start:total_seq_len].contiguous(),
            full_post[:, context_start:total_seq_len].contiguous(),
        ]
        z = tokenizer.decode(input_tokens, half=True)
        preds = z[:, -pred_len:, :].detach().cpu().numpy()
        return preds


def _predict_one(
    tokenizer: Any,
    model: Any,
    sample_from_logits: Any,
    torch_mod: Any,
    np_mod: Any,
    pd_mod: Any,
    bars: list[dict[str, Any]],
    future_dates: list[str],
    max_context: int,
    pred_len: int,
    clip: float,
    temperature: float,
    top_p: float,
    sample_count: int,
    device: str,
) -> dict[str, Any]:
    # 仅取最近 MAX_INFER_BARS 根日线做归一化，避免跨牛熊/翻倍周期导致 last_close 落在 ±3σ 极端位引发均值回归跳变
    if len(bars) > MAX_INFER_BARS:
        bars = bars[-MAX_INFER_BARS:]
    rows = []
    hist_dates = []
    for b in bars:
        o = float(b["open"])
        h = float(b["high"])
        l = float(b["low"])
        c = float(b["close"])
        v = float(b.get("volume") or 0.0)
        amt = float(b.get("amount") or (v * (o + h + l + c) / 4.0))
        rows.append([o, h, l, c, v, amt])
        hist_dates.append(str(b["date"]))

    x_raw = np_mod.asarray(rows, dtype=np_mod.float32)
    x_mean = np_mod.mean(x_raw, axis=0)
    x_std = np_mod.std(x_raw, axis=0)
    x_norm = np_mod.clip((x_raw - x_mean) / (x_std + 1e-5), -clip, clip)

    x_stamp = _calc_time_stamps(hist_dates, pd_mod).values.astype(np_mod.float32)
    y_stamp = _calc_time_stamps(future_dates, pd_mod).values.astype(np_mod.float32)

    preds_norm = _run_sampled_inference(
        tokenizer=tokenizer,
        model=model,
        sample_from_logits=sample_from_logits,
        torch_mod=torch_mod,
        np_mod=np_mod,
        x_np=x_norm,
        x_stamp_np=x_stamp,
        y_stamp_np=y_stamp,
        max_context=max_context,
        pred_len=pred_len,
        clip=clip,
        temperature=temperature,
        top_p=top_p,
        sample_count=sample_count,
        device=device,
    )

    preds = preds_norm * (x_std + 1e-5) + x_mean
    last_close = float(x_raw[-1, 3])
    preds[:, :, :4] = np_mod.maximum(preds[:, :, :4], 0.01)

    # 使用中位数聚合多条采样路径，避免单条极端发散路径拉偏整体预测
    mean_ohlc = np_mod.median(preds[:, :, :4], axis=0)
    close_samples = preds[:, :, 3]
    std_close = np_mod.std(close_samples, axis=0)
    p15_close = np_mod.percentile(close_samples, 15, axis=0)
    p85_close = np_mod.percentile(close_samples, 85, axis=0)

    forecast = []
    for i, d_str in enumerate(future_dates):
        o = float(mean_ohlc[i, 0])
        h = float(mean_ohlc[i, 1])
        l = float(mean_ohlc[i, 2])
        c = float(mean_ohlc[i, 3])
        hi = max(h, o, c)
        lo = min(l, o, c)
        upper = float(max(p85_close[i], c + 0.5 * std_close[i], c))
        lower = float(max(0.01, min(p15_close[i], c - 0.5 * std_close[i], c)))
        forecast.append(
            {
                "date": d_str,
                "open": round(o, 4),
                "high": round(hi, 4),
                "low": round(lo, 4),
                "close": round(c, 4),
                "upper": round(upper, 4),
                "lower": round(lower, 4),
            }
        )

    final_closes = close_samples[:, -1]
    up_prob_pct = round(float(np_mod.mean(final_closes > last_close) * 100.0), 1)
    return {"up_prob_pct": up_prob_pct, "forecast": forecast}


def main() -> int:
    t0 = time.monotonic()
    raw = sys.stdin.read()
    if not raw.strip():
        print(json.dumps({"ok": False, "error": "empty stdin payload"}, ensure_ascii=False))
        return 1

    req = json.loads(raw)
    repo_dir = str(req["repo_dir"])
    model_id = str(req["model_id"])
    tokenizer_id = str(req["tokenizer_id"])
    max_context = int(req.get("max_context", 512))
    pred_len = int(req.get("pred_len", 5))
    temperature = float(req.get("temperature", 0.6))
    top_p = float(req.get("top_p", 0.85))
    sample_count = int(req.get("sample_count", 5))
    clip = float(req.get("clip", 5.0))
    seed = int(req.get("seed", 42))

    is_batch = isinstance(req.get("items"), list)

    if repo_dir not in sys.path:
        sys.path.insert(0, repo_dir)

    import numpy as np
    import pandas as pd
    import torch

    from model import Kronos, KronosTokenizer
    from model.kronos import sample_from_logits

    np.random.seed(seed)
    torch.manual_seed(seed)

    def _load_pretrained(cls: Any, repo_id: str) -> Any:
        try:
            return cls.from_pretrained(repo_id, local_files_only=True)
        except Exception:
            return cls.from_pretrained(repo_id)

    tokenizer = _load_pretrained(KronosTokenizer, tokenizer_id)
    model = _load_pretrained(Kronos, model_id)

    device = _pick_device(torch)
    used_device = device
    tokenizer = tokenizer.to(used_device).eval()
    model = model.to(used_device).eval()

    def _run_with_fallback(bars: list[dict[str, Any]], future_dates: list[str]) -> dict[str, Any]:
        nonlocal used_device, tokenizer, model
        try:
            return _predict_one(
                tokenizer=tokenizer,
                model=model,
                sample_from_logits=sample_from_logits,
                torch_mod=torch,
                np_mod=np,
                pd_mod=pd,
                bars=bars,
                future_dates=future_dates,
                max_context=max_context,
                pred_len=pred_len,
                clip=clip,
                temperature=temperature,
                top_p=top_p,
                sample_count=sample_count,
                device=used_device,
            )
        except Exception as exc:
            if used_device != "cpu":
                _log(f"{used_device} inference failed ({exc}), switching to cpu")
                used_device = "cpu"
                tokenizer = tokenizer.to("cpu").eval()
                model = model.to("cpu").eval()
                return _predict_one(
                    tokenizer=tokenizer,
                    model=model,
                    sample_from_logits=sample_from_logits,
                    torch_mod=torch,
                    np_mod=np,
                    pd_mod=pd,
                    bars=bars,
                    future_dates=future_dates,
                    max_context=max_context,
                    pred_len=pred_len,
                    clip=clip,
                    temperature=temperature,
                    top_p=top_p,
                    sample_count=sample_count,
                    device="cpu",
                )
            raise

    if is_batch:
        results: dict[str, dict[str, Any]] = {}
        errors: dict[str, str] = {}
        for item in req["items"]:
            code = str(item.get("thscode") or "").upper()
            try:
                results[code] = _run_with_fallback(item["bars"], item["future_dates"])
            except Exception as exc:
                errors[code] = str(exc)[:200]
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        print(
            json.dumps(
                {
                    "ok": True,
                    "device": used_device,
                    "elapsed_ms": elapsed_ms,
                    "results": results,
                    "errors": errors,
                },
                ensure_ascii=False,
            )
        )
        return 0

    one = _run_with_fallback(req["bars"], req["future_dates"])
    elapsed_ms = int((time.monotonic() - t0) * 1000)
    print(
        json.dumps(
            {
                "ok": True,
                "device": used_device,
                "elapsed_ms": elapsed_ms,
                "up_prob_pct": one["up_prob_pct"],
                "forecast": one["forecast"],
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as err:
        print(json.dumps({"ok": False, "error": str(err)}, ensure_ascii=False))
        raise SystemExit(1)
