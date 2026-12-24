"""Evaluate frozen Layer-1 engine against human blind labels on Holdout Set A (or any labeled subset).

STRICT ANTI-CONTAMINATION RULES:
- ONLY loads samples that have non-empty `acceptable_cycles` in the human labels YAML.
- NEVER loads or executes Layer-1 on unlabeled samples (e.g. A06..A20) or Sealed Set B.
- Reports exact k/N fractions + Wilson 95% CI + case-by-case diagnostic breakdown for V2 Gates G1..G8.

Usage:
    uv run python scripts/eval_holdout_set.py --artifact-dir /path/to/artifacts
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import fields, replace
from pathlib import Path
from typing import Any

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.bpa_engine import (
    DEFAULT_THRESHOLDS,
    EngineThresholds,
    analyze_bpa_structure,
    compute_atr,
    compute_ema,
    detect_causal_swings,
    fit_channel_window,
    mark_major_swings,
)
from src.chart_renderer import BG_COLOR, _plot_context_panel, should_plot_pb50
from src.validator import is_bpa_nev_003_midrange_blocked


_FIXED_BAND_FIELDS = frozenset({"tr_efficiency_uncertain_center", "tr_efficiency_uncertain_halfwidth"})


def _wilson_95_ci(k: int, n: int) -> tuple[float, float]:
    if n <= 0:
        return (0.0, 0.0)
    z = 1.959963984540054
    p = k / float(n)
    denom = 1.0 + z * z / n
    center = (p + z * z / (2.0 * n)) / denom
    half = (z * math.sqrt((p * (1.0 - p) + z * z / (4.0 * n)) / n)) / denom
    return (round(max(0.0, center - half) * 100.0, 1), round(min(1.0, center + half) * 100.0, 1))


def _resample_1w(df_1d: pd.DataFrame) -> pd.DataFrame:
    df = df_1d.copy()
    df["bar_close_utc"] = pd.to_datetime(df["bar_close_utc"], utc=True)
    df = df.set_index("bar_close_utc")
    wk = df.resample("W-FRI").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
    ).dropna(subset=["open", "high", "low", "close"]).reset_index()
    return wk


def _check_g7_causal_prefix(df_slice: pd.DataFrame) -> tuple[bool, str]:
    """Verify strict causal prefix consistency for compute_atr & detect_causal_swings on the 140-bar window."""
    df140 = df_slice.iloc[-140:].copy().reset_index(drop=True)
    atr_full = compute_atr(df140, 20)
    sw_full = detect_causal_swings(df140, atr_full, 1.7, "MESO")
    for k in (50, 80, 110, 130):
        sub = df140.iloc[:k].reset_index(drop=True)
        atr_part = compute_atr(sub, 20)
        if not np.allclose(atr_full.iloc[:k].to_numpy(), atr_part.to_numpy(), equal_nan=True, atol=1e-12):
            return False, f"ATR prefix mismatch at k={k}"
        sw_part = detect_causal_swings(sub, atr_part, 1.7, "MESO")
        exp = [(s.bar_idx, s.kind, round(s.price, 6)) for s in sw_full if s.confirm_idx < k]
        got = [(s.bar_idx, s.kind, round(s.price, 6)) for s in sw_part]
        if exp != got:
            return False, f"Swing prefix mismatch at k={k}: exp={len(exp)} got={len(got)}"
    return True, "PASS"


def _check_required_objects(snap: Any, must_appear: list[str], key_levels: list[float]) -> list[tuple[str, bool, str]]:
    """Evaluate G5b required-object recall strictly against Layer-1 snapshot outputs."""
    out: list[tuple[str, bool, str]] = []
    vis_segs = [s for s in snap.segments if (min(s.end_idx, 139) - max(s.start_idx, 40) + 1) >= 8]
    has_ch_seg = any("CHANNEL" in s.cycle for s in vis_segs) or ("CHANNEL" in snap.ltf_market_cycle)
    has_tr_seg = any(s.cycle == "TRADING_RANGE" for s in vis_segs) or (snap.ltf_market_cycle == "TRADING_RANGE")

    for req in must_appear:
        if req == "OPEN_GAP":
            ok = bool(snap.open_gap_anchors)
            detail = f"{len(snap.open_gap_anchors)} gap(s): " + ", ".join(
                f"#{g.bar_idx}({g.direction},{g.status},{g.price:.1f})" for g in snap.open_gap_anchors[-3:]
            )
            out.append((req, ok, detail))
        elif req == "MAJOR_SWING_HL_LH":
            ok = (snap.major_hl_price is not None) or (snap.major_lh_price is not None)
            detail = f"MHL={snap.major_hl_price} (@#{snap.major_hl_bar_idx}), MLH={snap.major_lh_price} (@#{snap.major_lh_bar_idx})"
            out.append((req, ok, detail))
        elif req == "CHANNEL":
            ok = has_ch_seg
            detail = "vis_segs=" + ",".join(f"[{s.start_idx}..{s.end_idx}:{s.cycle}]" for s in vis_segs)
            out.append((req, ok, detail))
        elif req == "TR_BOUNDS":
            ok = has_tr_seg and (snap.tr_start_idx is not None)
            detail = f"tr_start={snap.tr_start_idx}, range=[{snap.range_low:.2f}, {snap.range_high:.2f}]"
            out.append((req, ok, detail))
        elif req == "PRIOR_TR_BOUNDS":
            ok = (snap.prior_tr_high is not None and snap.prior_tr_low is not None) or any(
                s.cycle == "TRADING_RANGE" for s in vis_segs[:-1]
            )
            detail = f"prior_tr=[{snap.prior_tr_low}, {snap.prior_tr_high}], vis_segs=" + ",".join(
                f"[{s.start_idx}..{s.end_idx}:{s.cycle}]" for s in vis_segs
            )
            out.append((req, ok, detail))
        elif req == "TR_MEASURED_MOVE":
            ok = bool(snap.measured_moves)
            detail = f"{len(snap.measured_moves)} MM(s): " + ", ".join(f"{m.price:.2f}" for m in snap.measured_moves[:3])
            out.append((req, ok, detail))
        elif req == "KEY_LEVEL":
            # Check whether any active anchor (MHL/MLH/TR bounds/open gap/MM/macro swing) sits within 1.5 ATR of mentioned key levels,
            # or if no numeric key level was given, whether structural levels (MHL/MLH/TR bounds) exist.
            cands: list[tuple[str, float]] = []
            if snap.major_hl_price is not None:
                cands.append(("MHL", snap.major_hl_price))
            if snap.major_lh_price is not None:
                cands.append(("MLH", snap.major_lh_price))
            if snap.tr_start_idx is not None:
                cands.append(("TR_HI", snap.range_high))
                cands.append(("TR_LO", snap.range_low))
            if snap.prior_tr_high is not None:
                cands.append(("PRIOR_TR_HI", snap.prior_tr_high))
            for g in snap.open_gap_anchors:
                cands.append((f"GAP@{g.bar_idx}", g.price))
            for kl_obj in getattr(snap, "horizontal_key_levels", []):
                cands.append((f"KL({kl_obj.touch_count}x)", kl_obj.price))
            if key_levels:
                tol = max(1.5 * snap.atr_20_ltf, 1e-6)
                hits = []
                for kl in key_levels:
                    near = [f"{lbl}={val:.1f}" for lbl, val in cands if abs(val - kl) <= tol]
                    hits.append((kl, near))
                ok = all(bool(near) for _, near in hits)
                detail = "; ".join(f"target {kl:.0f} -> {near if near else 'MISS'}" for kl, near in hits)
            else:
                ok = bool(cands)
                detail = ", ".join(f"{lbl}={val:.1f}" for lbl, val in cands[:4])
            out.append((req, ok, detail))
        else:
            out.append((req, False, f"Unknown required tag: {req}"))
    return out


def _render_eval_chart(df_slice: pd.DataFrame, snap: Any, out_path: Path) -> None:
    df_ctx = df_slice.iloc[-140:].copy().reset_index(drop=True)
    fig, ax = plt.subplots(figsize=(1500 / 150, 700 / 150), dpi=150)
    extra: list[tuple[float, str, str, str, float]] = []
    if should_plot_pb50(snap) and snap.pb_50_price is not None:
        extra.append((snap.pb_50_price, f"50%回调 {snap.pb_50_price:.2f}", "#7C3AED", ":", 0.65))
    _plot_context_panel(ax, df_ctx, snap, show_bars=100, extra_levels=extra)
    fig.subplots_adjust(top=0.90, bottom=0.10, left=0.02, right=0.915)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, facecolor=BG_COLOR)
    plt.close(fig)


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate Layer-1 against frozen Set A human blind labels.")
    parser.add_argument("--holdout-dir", default=str(PROJECT_ROOT / "data" / "holdout_v2"))
    parser.add_argument("--labels-yaml", default=str(PROJECT_ROOT / "data" / "holdout_v2" / "set_a_human_labels.yaml"))
    parser.add_argument("--artifact-dir", default="")
    parser.add_argument("--pct", type=float, default=0.35)
    args = parser.parse_args()

    holdout_dir = Path(args.holdout_dir)
    manifest = {m["sample_id"]: m for m in json.loads((holdout_dir / "set_a_manifest.json").read_text(encoding="utf-8"))}
    labels_doc = yaml.safe_load(Path(args.labels_yaml).read_text(encoding="utf-8"))
    all_samples = labels_doc.get("samples", {})

    # STRICT ANTI-CONTAMINATION: only evaluate samples with non-empty acceptable_cycles!
    labeled_ids = [sid for sid, cfg in all_samples.items() if cfg.get("acceptable_cycles")]
    if not labeled_ids:
        print("No labeled samples found.")
        return

    art_dir = Path(args.artifact_dir) if args.artifact_dir else None
    eval_charts_dir = holdout_dir / "set_a_eval_charts"
    eval_charts_dir.mkdir(parents=True, exist_ok=True)

    print(f"=== Layer-1 Blind Holdout Evaluation (n={len(labeled_ids)} labeled samples: {', '.join(labeled_ids)}) ===")
    print("(Unlabeled samples A06..A20 and Sealed Set B were NOT loaded or executed.)\n")

    loaded: list[dict[str, Any]] = []
    for sid in labeled_ids:
        m = manifest[sid]
        cfg = all_samples[sid]
        df_ltf = pd.read_parquet(holdout_dir / m["parquet_relpath"])
        df_htf = _resample_1w(df_ltf) if m["timeframe"] == "1D" else df_ltf.iloc[::7].reset_index(drop=True)
        htf_tf = "1W" if m["timeframe"] == "1D" else "1D"
        snap = analyze_bpa_structure(df_htf, df_ltf, m["symbol"], htf_timeframe=htf_tf, ltf_timeframe=m["timeframe"])

        # Render actual Layer-1 annotated chart for visual inspection
        out_png = eval_charts_dir / f"holdout_eval_{sid}.png"
        _render_eval_chart(df_ltf, snap, out_png)
        if art_dir:
            art_dir.mkdir(parents=True, exist_ok=True)
            (art_dir / f"holdout_eval_{sid}.png").write_bytes(out_png.read_bytes())

        loaded.append({"sid": sid, "meta": m, "cfg": cfg, "df_htf": df_htf, "df_ltf": df_ltf, "htf_tf": htf_tf, "snap": snap})

    # --- Per-sample G4, G5a, G5b, G6, G7 evaluation ---
    n = len(loaded)
    unc_cnt = 0
    g4_hits_certain = 0
    g4_hits_all = 0
    g5b_total = 0
    g5b_hits = 0
    g6_total_tps = 0
    g6_aligned_pm4 = 0
    g7_pass = 0
    report_records: list[dict[str, Any]] = []

    for item in loaded:
        sid = item["sid"]
        snap = item["snap"]
        cfg = item["cfg"]
        acc = set(cfg["acceptable_cycles"])
        eff_cycle = "UNCERTAIN" if snap.cycle_uncertain else snap.ltf_market_cycle
        hit = eff_cycle in acc
        if snap.cycle_uncertain:
            unc_cnt += 1
        else:
            if hit:
                g4_hits_certain += 1
        if hit:
            g4_hits_all += 1

        # G5b required objects
        req_results = _check_required_objects(snap, cfg.get("must_appear", []), cfg.get("key_levels_mentioned", []))
        for _, ok, _ in req_results:
            g5b_total += 1
            if ok:
                g5b_hits += 1

        # G6 non-circular turning points (±4 bars tolerance)
        code_boundaries = sorted({s.start_idx for s in snap.segments[1:]})  # internal turning points
        tp_checks: list[tuple[int, int | None, bool]] = []
        for htp in cfg.get("human_turning_points", []):
            g6_total_tps += 1
            if code_boundaries:
                nearest = min(code_boundaries, key=lambda b: abs(b - htp))
                err = nearest - htp
                ok = abs(err) <= 4
            else:
                nearest, err, ok = None, None, False
            if ok:
                g6_aligned_pm4 += 1
            tp_checks.append((htp, err, ok))

        # G7 strict causal prefix consistency
        g7_ok, g7_msg = _check_g7_causal_prefix(item["df_ltf"])
        if g7_ok:
            g7_pass += 1

        # Check G5a forbidden flags (structural sanity: no unconfirmed pattern in Pass-2, no broken MLH/MHL)
        prompt_d = snap.to_compact_prompt_dict()
        leaked_cand = [p for p in prompt_d.get("candidate_patterns", []) if p.get("lifecycle_status") != "CONFIRMED"]
        nev003 = is_bpa_nev_003_midrange_blocked(snap)

        rec = {
            "sid": sid,
            "symbol": item["meta"]["symbol"],
            "tf": item["meta"]["timeframe"],
            "human_acceptable": sorted(acc),
            "code_raw_cycle": snap.ltf_market_cycle,
            "code_effective_cycle": eff_cycle,
            "cycle_uncertain": snap.cycle_uncertain,
            "g4_hit": hit,
            "segments": [(s.start_idx, s.end_idx, s.cycle) for s in snap.segments],
            "code_boundaries": code_boundaries,
            "tp_checks": tp_checks,
            "req_results": req_results,
            "range_low": round(snap.range_low, 2),
            "range_high": round(snap.range_high, 2),
            "range_pos": round(snap.range_position_pct, 3),
            "nev003_blocked": nev003,
            "is_ttr": snap.is_ttr_low_space,
            "is_barbwire": snap.is_barbwire,
            "major_hl": (snap.major_hl_price, snap.major_hl_bar_idx),
            "major_lh": (snap.major_lh_price, snap.major_lh_bar_idx),
            "gaps": [(g.bar_idx, g.direction, g.status, g.gap_kind, g.price) for g in snap.open_gap_anchors],
            "patterns": [(p.pattern_type, p.direction_hint, p.lifecycle_status) for p in snap.candidate_patterns],
            "leaked_cand_to_pass2": len(leaked_cand),
            "g7_ok": g7_ok,
            "g7_msg": g7_msg,
            "raw_notes": cfg.get("raw_notes", ""),
            "must_not_appear": cfg.get("must_not_appear", []),
        }
        report_records.append(rec)

        print(f"--- {sid} ({rec['symbol']} {rec['tf']}) ---")
        print(f"  Human acceptable : {rec['human_acceptable']}")
        print(f"  Code output      : {eff_cycle} (raw={snap.ltf_market_cycle}, unc={snap.cycle_uncertain}) -> G4={'HIT' if hit else 'MISS'}")
        print(f"  Code segments    : {rec['segments']}")
        print(f"  G6 turning pts   : code_bnds={code_boundaries} | checks (human_tp, err_bars, ok±4)={tp_checks}")
        print(f"  TR/Risk state    : range=[{rec['range_low']}, {rec['range_high']}] pos={rec['range_pos']} NEV003={nev003} TTR={snap.is_ttr_low_space}")
        print(f"  MHL / MLH        : MHL={rec['major_hl']} | MLH={rec['major_lh']}")
        print(f"  Gaps             : {rec['gaps']}")
        print(f"  Patterns (all)   : {rec['patterns']} | Pass2_leaked={len(leaked_cand)}")
        for req, ok, det in req_results:
            print(f"  G5b [{req:<18s}] -> {'FOUND' if ok else 'MISS ':5s} | {det}")
        print(f"  G7 causal prefix : {g7_msg}\n")

    # --- G1+G2 Dual Trade-off Curves ---
    precomp = []
    for item in loaded:
        snap = item["snap"]
        l_df = item["df_ltf"]
        h_df = item["df_htf"]
        ltf140 = l_df.iloc[-140:].copy().reset_index(drop=True)
        atr_s = compute_atr(ltf140, 20)
        ema_s = compute_ema(ltf140["close"], 20)
        seg_len = (snap.segments[-1].end_idx - snap.segments[-1].start_idx + 1) if snap.segments else 0
        elig = bool(snap.segments and seg_len >= 20 and snap.ltf_market_cycle not in ("SPIKE_BULL", "SPIKE_BEAR"))
        shifts = {}
        c_end = {snap.ltf_market_cycle}
        if elig:
            for rad in (3, 5, 8):
                shifts[rad] = {
                    fit_channel_window(ltf140, atr_s, ema_s, window_bars=max(14, min(len(ltf140), seg_len + d))).classification
                    for d in (-rad, 0, +rad)
                }
            for trim in (1, 2):
                s_tr = analyze_bpa_structure(h_df, l_df.iloc[:-trim], item["meta"]["symbol"], item["htf_tf"], item["meta"]["timeframe"])
                c_end.add(s_tr.ltf_market_cycle)
        precomp.append({"sid": item["sid"], "elig": elig, "bnd_unc": snap.active_channel.cycle_boundary_uncertain, "shifts": shifts, "c_end": c_end})

    print(f"=== G1+G2 Dual Coverage-vs-Stability Curves (n={n}) ===")
    print(f"{'Mode':<11} {'Radius':<7} {'Uncertain':>10} {'Coverage':>13} {'Rem ±8':>9} {'Rem -1/-2':>10}")
    print("-" * 64)
    for inc_end in (False, True):
        for rad in (3, 5, 8):
            u_n = c_n = f8 = fend = 0
            for p in precomp:
                sf = p["elig"] and len(p["shifts"][rad]) > 1
                ef = p["elig"] and len(p["c_end"]) > 1
                is_u = p["bnd_unc"] or sf or (inc_end and ef)
                if is_u:
                    u_n += 1
                elif p["elig"]:
                    c_n += 1
                    f8 += int(len(p["shifts"][8]) > 1)
                    fend += int(ef)
            print(f"{'start+end' if inc_end else 'start-only':<11} ±{rad:<6d} {u_n:>3d}/{n:<6d} {n-u_n:>3d}/{n:<2d} ({100*(n-u_n)/n:>5.1f}%) {f8:>4d}/{c_n:<4d} {fend:>5d}/{c_n:<4d}")

    # --- G3 Decoupled ±35% Perturbation (Certain vs Uncertain split) ---
    n_cert = n - unc_cnt
    print(f"\n=== G3 Decoupled ±{int(args.pct*100)}% Sensitivity (certain={n_cert}, uncertain={unc_cnt}) ===")
    for f in fields(EngineThresholds):
        if f.name in _FIXED_BAND_FIELDS:
            continue
        raw_base = getattr(DEFAULT_THRESHOLDS, f.name)
        is_int = isinstance(raw_base, int) and not isinstance(raw_base, bool)
        bv = float(raw_base)
        def _sc(m_fac: float) -> Any:
            v = bv * m_fac
            return max(1, int(round(v))) if is_int else round(v, 6)
        th_lo = replace(DEFAULT_THRESHOLDS, **{f.name: _sc(1.0 - args.pct)})
        th_hi = replace(DEFAULT_THRESHOLDS, **{f.name: _sc(1.0 + args.pct)})
        c_cyc = c_nev = u_cyc = u_nev = 0
        c_nev_ids: list[str] = []
        for item in loaded:
            b = item["snap"]
            sl = analyze_bpa_structure(item["df_htf"], item["df_ltf"], item["meta"]["symbol"], item["htf_tf"], item["meta"]["timeframe"], thresholds=th_lo)
            sh = analyze_bpa_structure(item["df_htf"], item["df_ltf"], item["meta"]["symbol"], item["htf_tf"], item["meta"]["timeframe"], thresholds=th_hi)
            cf = (sl.ltf_market_cycle != b.ltf_market_cycle) or (sh.ltf_market_cycle != b.ltf_market_cycle)
            nf = (is_bpa_nev_003_midrange_blocked(sl) != is_bpa_nev_003_midrange_blocked(b)) or (is_bpa_nev_003_midrange_blocked(sh) != is_bpa_nev_003_midrange_blocked(b))
            if b.cycle_uncertain:
                u_cyc += int(cf); u_nev += int(nf)
            else:
                c_cyc += int(cf); c_nev += int(nf)
                if nf:
                    c_nev_ids.append(item["sid"])
        if c_cyc or c_nev or u_cyc or u_nev:
            ci_lo, ci_hi = _wilson_95_ci(c_nev, n_cert)
            print(f"  {f.name:<26s}: CertCyc={c_cyc}/{n_cert} CertNEV={c_nev}/{n_cert} [{ci_lo},{ci_hi}%] {c_nev_ids} | UncCyc={u_cyc}/{unc_cnt} UncNEV={u_nev}/{unc_cnt}")

    # --- G8 Ablation ---
    print(f"\n=== G8 Ablation (Disable Each Condition Individually, n={n}) ===")
    ablation_specs = {
        "tr_overlap_min": replace(DEFAULT_THRESHOLDS, tr_overlap_min=1.01),
        "tr_pullback_min": replace(DEFAULT_THRESHOLDS, tr_pullback_min=1.01),
        "tight_ema_side_min": replace(DEFAULT_THRESHOLDS, tight_ema_side_min=0.0),
        "tight_ema_touch_max": replace(DEFAULT_THRESHOLDS, tight_ema_touch_max=1.01),
        "tight_wrong_ema_streak_max": replace(DEFAULT_THRESHOLDS, tight_wrong_ema_streak_max=999),
        "tight_overlap_max": replace(DEFAULT_THRESHOLDS, tight_overlap_max=1.01),
    }
    for k_ab, th_ab in ablation_specs.items():
        flips = []
        for item in loaded:
            s_ab = analyze_bpa_structure(item["df_htf"], item["df_ltf"], item["meta"]["symbol"], item["htf_tf"], item["meta"]["timeframe"], thresholds=th_ab)
            if s_ab.ltf_market_cycle != item["snap"].ltf_market_cycle:
                flips.append(f"{item['sid']}:{item['snap'].ltf_market_cycle}->{s_ab.ltf_market_cycle}")
        print(f"  - disable {k_ab:<28s} -> {len(flips)}/{n} {flips}")

    print("\n=== SUMMARY SCORECARD (PILOT n=5) ===")
    print(f"  G4 Coverage             : {n_cert}/{n} ({100*n_cert/n:.1f}%)")
    if n_cert > 0:
        print(f"  G4 In-Coverage Hit Rate : {g4_hits_certain}/{n_cert} ({100*g4_hits_certain/n_cert:.1f}%)")
    print(f"  G4 Overall Hit Rate     : {g4_hits_all}/{n} ({100*g4_hits_all/n:.1f}%)")
    print(f"  G5b Required Recall     : {g5b_hits}/{g5b_total} ({100*g5b_hits/max(g5b_total,1):.1f}%)")
    print(f"  G6 Turning-Pt Align ±4  : {g6_aligned_pm4}/{g6_total_tps} ({100*g6_aligned_pm4/max(g6_total_tps,1):.1f}%)")
    print(f"  G7 Causal Prefix        : {g7_pass}/{n} (100% required)")

    (holdout_dir / "set_a_pilot_eval_report.json").write_text(
        json.dumps(report_records, indent=2, ensure_ascii=False), encoding="utf-8"
    )


if __name__ == "__main__":
    main()
