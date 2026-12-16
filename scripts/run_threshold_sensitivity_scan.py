"""P3 Threshold Sensitivity & Stability Audit (±20% perturbation + decision-level BPA-NEV-003 flips + continuous drift + x0.3/x3 plumbing + ±3 shift).

Usage:
    uv run python scripts/run_threshold_sensitivity_scan.py
    uv run python scripts/run_threshold_sensitivity_scan.py --live-symbols ES=F,NQ=F,TSLA,SPY,NVDA
"""

from __future__ import annotations

import argparse
import math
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

from src.bpa_engine import (
    DEFAULT_THRESHOLDS,
    EngineThresholds,
    analyze_bpa_structure,
    compute_atr,
    compute_ema,
    fit_channel_window,
)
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


def _make_tr_full_swing_below_top_df() -> pd.DataFrame:
    """Synthetic TR where range_high=460 (early spike), DB1=345, NECK=432 (well below 460-0.5*ATR), DB2=348 -> leg/tr=76% >= 70%."""
    waypoints = [
        (0, 380.0), (12, 458.0), (26, 352.0), (40, 448.0), (58, 348.0),
        (72, 430.0), (84, 349.0), (94, 405.0), (99, 412.0),
    ]
    xs = np.arange(100)
    base = np.interp(xs, [w[0] for w in waypoints], [w[1] for w in waypoints])
    cur_dt = datetime(2026, 5, 1, 20, 0, tzinfo=timezone.utc)
    rows = []
    for i in range(100):
        c = float(base[i])
        o = float(base[i - 1]) if i > 0 else c
        h = max(o, c) + 2.2
        l = min(o, c) - 2.2
        if i == 12:
            h = 460.0
        elif i == 58:
            l = 345.0
        elif i == 72:
            h = 432.0
        elif i == 84:
            l = 348.0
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
        ("tr_full_swing_below_top", _make_tr_full_swing_below_top_df()),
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
    from src.validator import is_bpa_nev_003_midrange_blocked

    snap = analyze_bpa_structure(df_htf, df_ltf, sym, htf_timeframe="1W", ltf_timeframe=tf, thresholds=th)
    last_seg_reg = snap.segments[-1].local_regime if snap.segments else None
    pats = sorted((p.pattern_type, p.direction_hint, p.lifecycle_status) for p in snap.candidate_patterns)
    nev003_active = is_bpa_nev_003_midrange_blocked(snap)
    return {
        "cycle": snap.ltf_market_cycle,
        "cycle_uncertain": snap.cycle_uncertain,
        "last_seg": last_seg_reg,
        "seg_edges": tuple((sg.start_idx, sg.end_idx) for sg in snap.segments),
        "tr_start": snap.tr_start_idx,
        "range_pos": round(snap.range_position_pct, 4),
        "nev003_active": nev003_active,
        "patterns": pats,
    }


def _wilson_95_ci(k: int, n: int) -> tuple[float, float]:
    """Wilson score 95% confidence interval (returns percentages 0..100)."""
    if n <= 0:
        return (0.0, 0.0)
    z = 1.959963984540054
    p = k / float(n)
    denom = 1.0 + z * z / n
    center = (p + z * z / (2.0 * n)) / denom
    half = (z * math.sqrt((p * (1.0 - p) + z * z / (4.0 * n)) / n)) / denom
    return (round(max(0.0, center - half) * 100.0, 1), round(min(1.0, center + half) * 100.0, 1))


_FIXED_BAND_FIELDS = frozenset({"tr_efficiency_uncertain_center", "tr_efficiency_uncertain_halfwidth"})


def run_sensitivity_scan(live_symbols: list[str], pct: float = 0.35) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    samples = _build_samples(live_symbols)
    base_sigs = {name: _signature(h, l, name, tf, DEFAULT_THRESHOLDS) for name, h, l, tf in samples}
    n_samples = len(samples)
    rows: list[dict[str, Any]] = []

    for f in fields(EngineThresholds):
        if f.name in _FIXED_BAND_FIELDS:
            continue
        raw_base = getattr(DEFAULT_THRESHOLDS, f.name)
        is_int = isinstance(raw_base, int) and not isinstance(raw_base, bool)
        base_val = float(raw_base)

        def _scale(mult: float) -> Any:
            val = base_val * mult
            return max(1, int(round(val))) if is_int else round(val, 6)

        th_lo = replace(DEFAULT_THRESHOLDS, **{f.name: _scale(1.0 - pct)})
        th_hi = replace(DEFAULT_THRESHOLDS, **{f.name: _scale(1.0 + pct)})
        th_ex_lo = replace(DEFAULT_THRESHOLDS, **{f.name: _scale(0.30)})
        th_ex_hi = replace(DEFAULT_THRESHOLDS, **{f.name: _scale(3.00)})

        cycle_flips = seg_flips = pat_flips = any_flips = 0
        nev003_flips = cont_flips = extreme_hits = 0
        cert_cyc_flips = cert_nev_flips = unc_cyc_flips = unc_nev_flips = 0
        max_drp = 0.0
        flipped_names: list[str] = []
        nev003_flipped_names: list[str] = []

        for name, h, l, tf in samples:
            b = base_sigs[name]
            s_lo = _signature(h, l, name, tf, th_lo)
            s_hi = _signature(h, l, name, tf, th_hi)
            c_flip = (s_lo["cycle"] != b["cycle"]) or (s_hi["cycle"] != b["cycle"])
            g_flip = (s_lo["last_seg"] != b["last_seg"]) or (s_hi["last_seg"] != b["last_seg"])
            p_flip = (s_lo["patterns"] != b["patterns"]) or (s_hi["patterns"] != b["patterns"])
            d_flip = (s_lo["nev003_active"] != b["nev003_active"]) or (s_hi["nev003_active"] != b["nev003_active"])
            k_flip = any(
                s[k] != b[k] for s in (s_lo, s_hi) for k in ("seg_edges", "tr_start", "range_pos")
            )
            drp = max(abs(s_lo["range_pos"] - b["range_pos"]), abs(s_hi["range_pos"] - b["range_pos"]))
            max_drp = max(max_drp, drp)

            is_base_unc = bool(b.get("cycle_uncertain", False))
            if c_flip:
                cycle_flips += 1
                if is_base_unc:
                    unc_cyc_flips += 1
                else:
                    cert_cyc_flips += 1
            if g_flip:
                seg_flips += 1
            if p_flip:
                pat_flips += 1
            if d_flip:
                nev003_flips += 1
                nev003_flipped_names.append(name)
                if is_base_unc:
                    unc_nev_flips += 1
                else:
                    cert_nev_flips += 1
            if k_flip:
                cont_flips += 1
            if c_flip or g_flip or p_flip:
                any_flips += 1
                flipped_names.append(name)

            ex_l = _signature(h, l, name, tf, th_ex_lo)
            ex_h = _signature(h, l, name, tf, th_ex_hi)
            if any(
                s[k] != b[k]
                for s in (ex_l, ex_h)
                for k in ("cycle", "last_seg", "patterns", "seg_edges", "tr_start", "range_pos")
            ):
                extreme_hits += 1

        n_unc_base = sum(1 for b in base_sigs.values() if b.get("cycle_uncertain", False))
        n_cert_base = n_samples - n_unc_base
        rows.append(
            {
                "param": f.name,
                "base": base_val,
                "cycle_flips": cycle_flips,
                "seg_flips": seg_flips,
                "pat_flips": pat_flips,
                "nev003_flips": nev003_flips,
                "nev003_ci95": _wilson_95_ci(nev003_flips, n_samples),
                "cert_cyc_flips": cert_cyc_flips,
                "cert_nev_flips": cert_nev_flips,
                "cert_nev_ci95": _wilson_95_ci(cert_nev_flips, n_cert_base),
                "unc_cyc_flips": unc_cyc_flips,
                "unc_nev_flips": unc_nev_flips,
                "n_cert_base": n_cert_base,
                "n_unc_base": n_unc_base,
                "nev003_flipped_names": nev003_flipped_names,
                "cont_flips": cont_flips,
                "max_drp": round(max_drp, 4),
                "extreme_hits": extreme_hits,
                "any_flips": any_flips,
                "flip_rate_pct": round(100.0 * any_flips / max(n_samples, 1), 1),
                "n_samples": n_samples,
                "flipped_samples": flipped_names,
            }
        )

    rows.sort(key=lambda r: (-r["nev003_flips"], -r["any_flips"], -r["cont_flips"], r["param"]))

    # Dual Coverage-vs-Stability trade-off curves:
    # (A) start-only consensus (±3 / ±5 / ±8) vs (B) start + endpoint (-2/-1/0) consensus
    precomputed: list[dict[str, Any]] = []
    for name, h, l, tf in samples:
        snap = analyze_bpa_structure(h, l, name, htf_timeframe="1W", ltf_timeframe=tf)
        ltf = l.iloc[-140:].copy().reset_index(drop=True)
        atr_s = compute_atr(ltf, 20)
        ema_s = compute_ema(ltf["close"], 20)
        seg_len = (snap.segments[-1].end_idx - snap.segments[-1].start_idx + 1) if snap.segments else 0
        eligible = bool(snap.segments and seg_len >= 20 and snap.ltf_market_cycle not in ("SPIKE_BULL", "SPIKE_BEAR"))
        bnd_unc = bool(snap.active_channel.cycle_boundary_uncertain)

        shifts: dict[int, set[str]] = {}
        if eligible:
            for rad in (3, 5, 8):
                shifts[rad] = {
                    fit_channel_window(ltf, atr_s, ema_s, window_bars=max(14, min(len(ltf), seg_len + d))).classification
                    for d in (-rad, 0, +rad)
                }
            c_end = {snap.ltf_market_cycle}
            for trim in (1, 2):
                if len(l) - trim >= 25:
                    s_trim = analyze_bpa_structure(h, l.iloc[:-trim], name, htf_timeframe="1W", ltf_timeframe=tf)
                    c_end.add(s_trim.ltf_market_cycle)
        else:
            c_end = {snap.ltf_market_cycle}

        precomputed.append(
            {
                "name": name,
                "snap_unc": snap.cycle_uncertain,
                "bnd_unc": bnd_unc,
                "eligible": eligible,
                "shifts": shifts,
                "c_end": c_end,
            }
        )

    tradeoff_curve: list[dict[str, Any]] = []
    for include_end in (False, True):
        for rad in (3, 5, 8):
            unc_n = 0
            cert_n = 0
            flip_pm8 = 0
            flip_end12 = 0
            for item in precomputed:
                start_flip = item["eligible"] and len(item["shifts"][rad]) > 1
                end_flip = item["eligible"] and len(item["c_end"]) > 1
                is_unc = item["bnd_unc"] or start_flip or (include_end and end_flip)
                if is_unc:
                    unc_n += 1
                elif item["eligible"]:
                    cert_n += 1
                    if len(item["shifts"][8]) > 1:
                        flip_pm8 += 1
                    if end_flip:
                        flip_end12 += 1
            tradeoff_curve.append(
                {
                    "mode": "start+end" if include_end else "start-only",
                    "consensus_radius": rad,
                    "uncertain_count": unc_n,
                    "coverage_count": n_samples - unc_n,
                    "coverage_pct": round(100.0 * (n_samples - unc_n) / max(n_samples, 1), 1),
                    "certain_eligible": cert_n,
                    "rem_flip_pm8": flip_pm8,
                    "rem_flip_end12": flip_end12,
                }
            )

    # Baseline (±3 production) non-tautological flip details
    uncertain_count = sum(1 for item in precomputed if item["snap_unc"])
    certain_checked = sum(1 for item in precomputed if (not item["snap_unc"]) and item["eligible"])
    certain_flip_pm5 = 0
    certain_flip_pm8 = 0
    certain_flip_end12 = 0
    certain_flip_details: list[str] = []
    for item in precomputed:
        if item["snap_unc"] or not item["eligible"]:
            continue
        if len(item["shifts"][5]) > 1:
            certain_flip_pm5 += 1
            certain_flip_details.append(f"[±5 start] {item['name']}: {sorted(item['shifts'][5])}")
        if len(item["shifts"][8]) > 1:
            certain_flip_pm8 += 1
            certain_flip_details.append(f"[±8 start] {item['name']}: {sorted(item['shifts'][8])}")
        if len(item["c_end"]) > 1:
            certain_flip_end12 += 1
            certain_flip_details.append(f"[-1/-2 end] {item['name']}: {sorted(item['c_end'])}")

    # Ablation for OR-paired TR criteria + Tight-channel 4 conditions
    ablation_specs = {
        "tr_overlap_min": replace(DEFAULT_THRESHOLDS, tr_overlap_min=1.01),
        "tr_pullback_min": replace(DEFAULT_THRESHOLDS, tr_pullback_min=1.01),
        "tight_ema_side_min": replace(DEFAULT_THRESHOLDS, tight_ema_side_min=0.0),
        "tight_ema_touch_max": replace(DEFAULT_THRESHOLDS, tight_ema_touch_max=1.01),
        "tight_wrong_ema_streak_max": replace(DEFAULT_THRESHOLDS, tight_wrong_ema_streak_max=999),
        "tight_overlap_max": replace(DEFAULT_THRESHOLDS, tight_overlap_max=1.01),
    }
    ablation_counts: dict[str, int] = {}
    for k_ab, th_ab in ablation_specs.items():
        ablation_counts[k_ab] = sum(
            1 for name, h, l, tf in samples if _signature(h, l, name, tf, th_ab)["cycle"] != base_sigs[name]["cycle"]
        )

    stability_summary = {
        "n_samples": n_samples,
        "uncertain_count": uncertain_count,
        "certain_checked": certain_checked,
        "certain_flip_pm5": certain_flip_pm5,
        "certain_flip_pm8": certain_flip_pm8,
        "certain_flip_end12": certain_flip_end12,
        "ablation_counts": ablation_counts,
        "tradeoff_curve": tradeoff_curve,
        "details": certain_flip_details,
    }
    return rows, stability_summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Run P3 decoupled sensitivity (±35%), certain/uncertain split, dual curves & ablation audit.")
    parser.add_argument("--live-symbols", default="", help="Optional comma-separated live Yahoo symbols (e.g. ES=F,NQ=F,TSLA)")
    parser.add_argument("--pct", type=float, default=0.35, help="Perturbation fraction (default: 0.35 = ±35%%)")
    args = parser.parse_args()
    live_syms = [s.strip() for s in args.live_symbols.split(",") if s.strip()]

    results, stab = run_sensitivity_scan(live_syms, pct=args.pct)
    n = stab["n_samples"]
    n_c = results[0]["n_cert_base"] if results else 0
    n_u = results[0]["n_unc_base"] if results else 0
    print(f"=== P3 Decoupled Sensitivity & Plumbing Audit (±{int(args.pct * 100)}%, n={n} = {n_c} certain + {n_u} uncertain) ===")
    print(
        f"{'Parameter':<26} {'Base':>5} {'CertCyc':>7} {'CertNEV (95% CI)':>18} "
        f"{'UncCyc':>6} {'UncNEV':>6} {'MaxΔrp':>7} {'x0.3/3':>6}"
    )
    print("-" * 92)
    for r in results:
        ci_lo, ci_hi = r["cert_nev_ci95"]
        c_nev_str = f"{r['cert_nev_flips']:>2d}/{n_c:<2d} [{ci_lo:>4.1f},{ci_hi:>4.1f}%]"
        print(
            f"{r['param']:<26} {r['base']:>5.2f} "
            f"{r['cert_cyc_flips']:>2d}/{n_c:<4d} {c_nev_str:>18} "
            f"{r['unc_cyc_flips']:>2d}/{n_u:<3d} {r['unc_nev_flips']:>2d}/{n_u:<3d} "
            f"{r['max_drp']:>7.4f} {r['extreme_hits']:>6d}"
        )
        if r["nev003_flipped_names"]:
            print(f"    -> NEV003 flipped: {r['nev003_flipped_names']}")

    print(f"\n=== Dual Coverage vs Stability Trade-off Curves (n={n}, fixed ±0.07 eff band) ===")
    print(f"{'Mode':<11} {'Radius':<7} {'Uncertain':>10} {'Coverage':>14} {'Rem ±8 Flip':>13} {'Rem -1/-2 Flip':>15}")
    print("-" * 74)
    for pt in stab["tradeoff_curve"]:
        print(
            f"{pt['mode']:<11} ±{pt['consensus_radius']:<6d} {pt['uncertain_count']:>3d}/{n:<6d} "
            f"{pt['coverage_count']:>3d}/{n:<3d} ({pt['coverage_pct']:>5.1f}%) "
            f"{pt['rem_flip_pm8']:>5d}/{pt['certain_eligible']:<7d} "
            f"{pt['rem_flip_end12']:>6d}/{pt['certain_eligible']:<8d}"
        )

    print(f"\n=== Ablation (Disable Each Condition Individually, n={n}) ===")
    for k_ab, cnt in stab["ablation_counts"].items():
        print(f"  - disable {k_ab:<28s} -> {cnt}/{n} cycle flips")

    cc = stab["certain_checked"]
    print(f"\n=== Baseline (±3 start-only) Non-Tautological Flip Details (n={n}) ===")
    print(f"  - cycle_uncertain: {stab['uncertain_count']}/{n} | ±5: {stab['certain_flip_pm5']}/{cc} | ±8: {stab['certain_flip_pm8']}/{cc} | -1/-2 end: {stab['certain_flip_end12']}/{cc}")
    for line in stab["details"]:
        print(f"    * {line}")


if __name__ == "__main__":
    main()
