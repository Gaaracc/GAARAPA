"""P3 Threshold Sensitivity Scan (±20% perturbation across golden + structural + optional live charts).

Measures how often engine labels (ltf_market_cycle, last segment local_regime, and
candidate pattern type/direction/lifecycle) flip when each threshold in `EngineThresholds`
is perturbed by -20% and +20%.

Usage:
    uv run python scripts/run_threshold_sensitivity_scan.py
    uv run python scripts/run_threshold_sensitivity_scan.py --live-symbols ES=F,NQ=F,TSLA,SPY,NVDA
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import fields, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.bpa_engine import DEFAULT_THRESHOLDS, EngineThresholds, analyze_bpa_structure
from src.market_data import generate_poc1_golden_cases


def _make_tsla_style_df(seed: int, triple_bottom: bool = False) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    if triple_bottom:
        waypoints = [
            (0, 440.0), (20, 390.0), (42, 300.0), (70, 370.0), (92, 425.0),
            (104, 338.0), (112, 412.0), (120, 343.0), (128, 430.5), (134, 341.0), (139, 372.0),
        ]
    else:
        waypoints = [
            (0, 440.0), (12, 412.0), (20, 422.0), (32, 345.0), (42, 298.0),
            (54, 338.0), (62, 322.0), (76, 376.0), (84, 360.0), (98, 416.0),
            (112, 338.0), (118, 388.0), (124, 430.5), (130, 392.0), (134, 344.0), (139, 375.0),
        ]
    xs = np.arange(140)
    base = np.interp(xs, [w[0] for w in waypoints], [w[1] for w in waypoints])
    cur_dt = datetime(2026, 5, 1, 20, 0, tzinfo=timezone.utc)
    rows = []
    for i in range(140):
        c = float(base[i])
        o = float(base[i - 1]) if i > 0 else c + 2.0
        h = max(o, c) + abs(float(rng.normal(2.8, 0.9)))
        l = min(o, c) - abs(float(rng.normal(2.8, 0.9)))
        rows.append({"bar_close_utc": cur_dt, "open": o, "high": h, "low": l, "close": c, "volume": 1000})
        cur_dt += timedelta(days=1)
    return pd.DataFrame(rows)


def _make_v_reversal_df() -> pd.DataFrame:
    v_closes = np.concatenate([np.linspace(120.0, 100.0, 40), np.linspace(100.0, 72.0, 20), np.linspace(73.5, 99.0, 20)])
    v_opens = np.concatenate([[120.5], v_closes[:-1]])
    cur_dt = datetime(2026, 5, 1, 20, 0, tzinfo=timezone.utc)
    rows = []
    for i in range(len(v_closes)):
        o, c = float(v_opens[i]), float(v_closes[i])
        rows.append({"bar_close_utc": cur_dt, "open": o, "high": max(o, c) + 0.3, "low": min(o, c) - 0.3, "close": c, "volume": 1000})
        cur_dt += timedelta(days=1)
    return pd.DataFrame(rows)


def _make_expanding_tr_df() -> pd.DataFrame:
    rng = np.random.default_rng(42)
    cur_dt = datetime(2026, 5, 1, 20, 0, tzinfo=timezone.utc)
    rows = []
    for i in range(100):
        amp = 4.0 + 0.12 * i
        c = 200.0 + amp * np.sin(i * 0.42) + float(rng.normal(0, 0.5))
        o = c + float(rng.normal(0, 0.7))
        rows.append({"bar_close_utc": cur_dt, "open": o, "high": max(o, c) + 1.2, "low": min(o, c) - 1.2, "close": c, "volume": 1000})
        cur_dt += timedelta(days=1)
    return pd.DataFrame(rows)


def _make_spike_from_tr_df() -> pd.DataFrame:
    rng = np.random.default_rng(19)
    cur_dt = datetime(2026, 1, 2, 20, 0, tzinfo=timezone.utc)
    rows = []
    for i in range(76):
        c = 105.0 + 4.2 * np.sin(i * 0.45) + float(rng.normal(0, 0.25))
        o = c + float(rng.normal(0, 0.4))
        rows.append({"bar_close_utc": cur_dt, "open": o, "high": max(o, c) + 0.8, "low": min(o, c) - 0.8, "close": c, "volume": 1000})
        cur_dt += timedelta(days=1)
    px = 110.2
    for _ in range(4):
        o, c = px, px + 3.2
        rows.append({"bar_close_utc": cur_dt, "open": o, "high": c + 0.2, "low": o - 0.1, "close": c, "volume": 5000})
        px = c
        cur_dt += timedelta(days=1)
    return pd.DataFrame(rows)


def _make_deep_pb_broad_bull_df() -> pd.DataFrame:
    waypoints = [(0, 100.0), (20, 130.0), (35, 112.0), (60, 148.0), (75, 128.0), (99, 165.0)]
    xs = np.arange(100)
    base = np.interp(xs, [w[0] for w in waypoints], [w[1] for w in waypoints])
    rng = np.random.default_rng(31)
    cur_dt = datetime(2026, 4, 1, 20, 0, tzinfo=timezone.utc)
    rows = []
    for i in range(100):
        c = float(base[i])
        o = float(base[i - 1]) if i > 0 else c - 0.5
        rows.append(
            {
                "bar_close_utc": cur_dt,
                "open": o,
                "high": max(o, c) + abs(float(rng.normal(1.2, 0.4))),
                "low": min(o, c) - abs(float(rng.normal(1.2, 0.4))),
                "close": c,
                "volume": 1000,
            }
        )
        cur_dt += timedelta(days=1)
    return pd.DataFrame(rows)


def _build_samples(live_symbols: list[str]) -> list[tuple[str, pd.DataFrame, pd.DataFrame, str]]:
    samples: list[tuple[str, pd.DataFrame, pd.DataFrame, str]] = []
    for meta, df_htf, df_ltf in generate_poc1_golden_cases():
        samples.append((meta.case_id, df_htf, df_ltf, "15m"))

    for name, df_d in [
        ("tsla_range_top_db", _make_tsla_style_df(7, triple_bottom=False)),
        ("tsla_triple_bottom", _make_tsla_style_df(11, triple_bottom=True)),
        ("v_reversal_not_tr", _make_v_reversal_df()),
        ("expanding_tr", _make_expanding_tr_df()),
        ("spike_from_tr", _make_spike_from_tr_df()),
        ("deep_pb_broad_bull", _make_deep_pb_broad_bull_df()),
    ]:
        samples.append((name, df_d.iloc[::5].reset_index(drop=True), df_d, "1D"))

    if live_symbols:
        try:
            import yfinance as yf

            for sym in live_symbols:
                df_d = yf.download(sym, period="1y", interval="1d", progress=False, auto_adjust=False)
                if df_d is not None and len(df_d) >= 80:
                    if isinstance(df_d.columns, pd.MultiIndex):
                        df_d.columns = [c[0] for c in df_d.columns]
                    df_d = df_d.rename(columns=str.lower).reset_index()
                    ts_col = df_d.columns[0]
                    df_d = df_d.rename(columns={ts_col: "bar_close_utc"})
                    samples.append((f"live_{sym}_1D", df_d.iloc[::5].reset_index(drop=True), df_d, "1D"))
        except Exception as exc:
            print(f"[WARN] Skipped live download: {exc}")
    return samples


def _signature(df_htf: pd.DataFrame, df_ltf: pd.DataFrame, sym: str, tf: str, th: EngineThresholds) -> dict[str, Any]:
    snap = analyze_bpa_structure(df_htf, df_ltf, sym, htf_timeframe="1W", ltf_timeframe=tf, thresholds=th)
    last_seg_reg = snap.segments[-1].local_regime if snap.segments else None
    pats = sorted((p.pattern_type, p.direction_hint, p.lifecycle_status) for p in snap.candidate_patterns)
    return {"cycle": snap.ltf_market_cycle, "last_seg": last_seg_reg, "patterns": pats}


def run_sensitivity_scan(live_symbols: list[str], pct: float = 0.20) -> list[dict[str, Any]]:
    samples = _build_samples(live_symbols)
    base_sigs = {name: _signature(h, l, name, tf, DEFAULT_THRESHOLDS) for name, h, l, tf in samples}
    n_samples = len(samples)
    rows: list[dict[str, Any]] = []

    for f in fields(EngineThresholds):
        base_val = float(getattr(DEFAULT_THRESHOLDS, f.name))
        th_lo = replace(DEFAULT_THRESHOLDS, **{f.name: round(base_val * (1.0 - pct), 6)})
        th_hi = replace(DEFAULT_THRESHOLDS, **{f.name: round(base_val * (1.0 + pct), 6)})

        cycle_flips = 0
        seg_flips = 0
        pat_flips = 0
        any_flips = 0
        flipped_names: list[str] = []

        for name, h, l, tf in samples:
            b = base_sigs[name]
            s_lo = _signature(h, l, name, tf, th_lo)
            s_hi = _signature(h, l, name, tf, th_hi)
            c_flip = (s_lo["cycle"] != b["cycle"]) or (s_hi["cycle"] != b["cycle"])
            g_flip = (s_lo["last_seg"] != b["last_seg"]) or (s_hi["last_seg"] != b["last_seg"])
            p_flip = (s_lo["patterns"] != b["patterns"]) or (s_hi["patterns"] != b["patterns"])
            if c_flip:
                cycle_flips += 1
            if g_flip:
                seg_flips += 1
            if p_flip:
                pat_flips += 1
            if c_flip or g_flip or p_flip:
                any_flips += 1
                flipped_names.append(name)

        rows.append(
            {
                "param": f.name,
                "base": base_val,
                "minus_20": round(base_val * (1.0 - pct), 4),
                "plus_20": round(base_val * (1.0 + pct), 4),
                "cycle_flips": cycle_flips,
                "seg_flips": seg_flips,
                "pat_flips": pat_flips,
                "any_flips": any_flips,
                "flip_rate_pct": round(100.0 * any_flips / max(n_samples, 1), 1),
                "n_samples": n_samples,
                "flipped_samples": flipped_names,
            }
        )

    rows.sort(key=lambda r: (-r["any_flips"], r["param"]))
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description="Run ±20% threshold sensitivity scan for Layer-1 BPA engine.")
    parser.add_argument("--live-symbols", default="", help="Optional comma-separated live Yahoo symbols (e.g. ES=F,NQ=F,TSLA)")
    parser.add_argument("--pct", type=float, default=0.20, help="Perturbation fraction (default: 0.20 = ±20%%)")
    args = parser.parse_args()
    live_syms = [s.strip() for s in args.live_symbols.split(",") if s.strip()]

    results = run_sensitivity_scan(live_syms, pct=args.pct)
    n = results[0]["n_samples"] if results else 0
    print(f"=== P3 Threshold Sensitivity Scan (±{int(args.pct * 100)}%) across {n} charts ===")
    print(f"{'Parameter':<24} {'Base':>6} {'-20%':>6} {'+20%':>6} {'Cyc':>4} {'Seg':>4} {'Pat':>4} {'Any':>4} {'Flip%':>6}")
    print("-" * 74)
    for r in results:
        print(
            f"{r['param']:<24} {r['base']:>6.2f} {r['minus_20']:>6.2f} {r['plus_20']:>6.2f} "
            f"{r['cycle_flips']:>4d} {r['seg_flips']:>4d} {r['pat_flips']:>4d} {r['any_flips']:>4d} {r['flip_rate_pct']:>5.1f}%"
        )
        if r["flipped_samples"]:
            print(f"   -> flipped on: {', '.join(r['flipped_samples'])}")


if __name__ == "__main__":
    main()
