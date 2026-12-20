"""Unit tests for Layer-1 Al Brooks PA deterministic geometry & zero look-ahead engine."""

from __future__ import annotations

import pandas as pd

from src.bpa_engine import (
    analyze_bpa_structure,
    compute_atr,
    detect_causal_swings,
)
from src.market_data import generate_poc1_golden_cases


def test_causal_swings_have_zero_lookahead_bias() -> None:
    """Appending extreme future bars must NEVER alter earlier causally confirmed swings."""
    cases = generate_poc1_golden_cases()
    _, _, df_ltf = cases[3]  # Head & shoulders wide-span case

    prefix = df_ltf.iloc[:110].copy()
    atr_pre = compute_atr(prefix, 20)
    swings_pre = detect_causal_swings(prefix, atr_pre, atr_mult=1.7, scale="MESO")
    assert len(swings_pre) >= 2

    # Append 20 violent future shock bars after bar 109
    future = df_ltf.iloc[110:130].copy()
    future["high"] = future["high"] * 1.25
    future["low"] = future["low"] * 0.75
    future["close"] = future["close"] * 1.15
    extended = pd.concat([prefix, future])
    atr_ext = compute_atr(extended, 20)
    swings_ext = detect_causal_swings(extended, atr_ext, atr_mult=1.7, scale="MESO")

    # Every swing confirmed at or before bar 109 must remain bit-for-bit identical
    confirmed_early = [s for s in swings_ext if s.confirm_idx <= 109]
    assert [(s.bar_idx, s.kind, round(s.price, 6)) for s in confirmed_early] == [
        (s.bar_idx, s.kind, round(s.price, 6)) for s in swings_pre
    ]


def test_detects_key_al_brooks_patterns_across_golden_cases() -> None:
    """Verify Layer-1 detects breakout, wide double bottom, H&S MTR, wedge, barbwire & tight channel."""
    cases = {meta.case_id: (meta, htf, ltf) for meta, htf, ltf in generate_poc1_golden_cases()}

    # Case 01: Strong bull breakout
    _, h1, l1 = cases["case_01_bull_breakout_spike"]
    s1 = analyze_bpa_structure(h1, l1, "TEST1")
    assert any(p.pattern_type == "BREAKOUT_BULL" for p in s1.candidate_patterns)
    assert s1.ltf_market_cycle in ("SPIKE_BULL", "TIGHT_BULL_CHANNEL")

    # Case 03: Wide-span HL double bottom (~65 bars)
    _, h3, l3 = cases["case_03_wide_hl_double_bottom"]
    s3 = analyze_bpa_structure(h3, l3, "TEST3")
    db = [p for p in s3.candidate_patterns if p.pattern_type == "DOUBLE_BOTTOM"]
    assert db, f"Expected DOUBLE_BOTTOM, got {[p.pattern_type for p in s3.candidate_patterns]}"
    assert db[0].span_bars >= 40

    # Case 04: Wide-span Head & Shoulders Top / MTR (~96 bars)
    _, h4, l4 = cases["case_04_head_and_shoulders_mtr_top"]
    s4 = analyze_bpa_structure(h4, l4, "TEST4")
    hs = [p for p in s4.candidate_patterns if p.pattern_type == "HEAD_AND_SHOULDERS_TOP"]
    assert hs, f"Expected HEAD_AND_SHOULDERS_TOP, got {[p.pattern_type for p in s4.candidate_patterns]}"
    assert hs[0].span_bars >= 60

    # Case 05: Three-push Wedge Bottom (~75 bars)
    _, h5, l5 = cases["case_05_three_push_wedge_bottom"]
    s5 = analyze_bpa_structure(h5, l5, "TEST5")
    wg = [p for p in s5.candidate_patterns if p.pattern_type == "WEDGE_BOTTOM"]
    assert wg, f"Expected WEDGE_BOTTOM, got {[p.pattern_type for p in s5.candidate_patterns]}"

    # Case 07: Barbwire trap
    _, h7, l7 = cases["case_07_trap_barbwire"]
    s7 = analyze_bpa_structure(h7, l7, "TEST7")
    assert s7.is_barbwire is True

    # Case 08: Tight bear channel trap (no TLB)
    _, h8, l8 = cases["case_08_trap_fade_tight_bear_channel"]
    s8 = analyze_bpa_structure(h8, l8, "TEST8")
    assert s8.ltf_market_cycle in ("TIGHT_BEAR_CHANNEL", "SPIKE_BEAR")
    assert s8.has_trendline_break is False

    # Case 09: Trading Range midline (~50%)
    _, h9, l9 = cases["case_09_trap_tr_midline_chop"]
    s9 = analyze_bpa_structure(h9, l9, "TEST9")
    assert s9.ltf_market_cycle == "TRADING_RANGE"
    assert 0.35 <= s9.range_position_pct <= 0.65


def test_v23_segments_no_forced_tr_channel_lines_and_ttr_box() -> None:
    """V2.3: TR must emit zero diagonal structural lines; segments cover window; Barbwire/TTR emits ttr_box."""
    cases = {meta.case_id: (meta, htf, ltf) for meta, htf, ltf in generate_poc1_golden_cases()}

    _, h9, l9 = cases["case_09_trap_tr_midline_chop"]
    s9 = analyze_bpa_structure(h9, l9, "TR_TEST")
    assert s9.ltf_market_cycle == "TRADING_RANGE"
    assert s9.structural_lines == [], "TR must NOT produce slanted parallel channel lines"
    assert len(s9.segments) >= 1
    assert s9.segments[0].start_idx == 0
    assert s9.segments[-1].end_idx == min(140, len(l9)) - 1

    _, h7, l7 = cases["case_07_trap_barbwire"]
    s7 = analyze_bpa_structure(h7, l7, "BW_TEST")
    assert s7.ttr_box is not None
    tb_s, tb_e, tb_lo, tb_hi = s7.ttr_box
    assert tb_s < tb_e and tb_lo < tb_hi

    _, h1, l1 = cases["case_01_bull_breakout_spike"]
    s1 = analyze_bpa_structure(h1, l1, "BO_TEST")
    assert len(s1.segments) >= 1
    assert s1.segments[-1].end_idx == min(140, len(l1)) - 1


def test_zigzag_prefix_consistency() -> None:
    """P1 property test: detect_causal_swings(df[:k]) MUST exactly equal full swings with confirm_idx < k for EVERY k."""
    cases = generate_poc1_golden_cases()
    _, _, df_ltf = cases[3]
    atr_full = compute_atr(df_ltf, 20)
    full = detect_causal_swings(df_ltf, atr_full, atr_mult=1.7, scale="MESO")
    assert len(full) >= 4

    for k in range(20, len(df_ltf)):
        part_df = df_ltf.iloc[:k].copy()
        part_atr = compute_atr(part_df, 20)
        part = detect_causal_swings(part_df, part_atr, atr_mult=1.7, scale="MESO")
        expected = [s for s in full if s.confirm_idx < k]
        assert [(s.bar_idx, s.kind, round(s.price, 6)) for s in part] == [
            (s.bar_idx, s.kind, round(s.price, 6)) for s in expected
        ], f"Prefix mismatch at k={k}"


def test_zigzag_edge_cases_equal_highs_outside_bar_exact_thresh_and_nan_zero_atr() -> None:
    """P1 foundation tests: equal-high tie-break, outside bar, exact threshold equality, and NaN/zero ATR warmup."""
    import numpy as np

    # 1. Equal highs (tie takes later bar) + exact threshold equality (10.0 - 8.0 == 2.0 == 2.0 * 1.0)
    df_eq = pd.DataFrame(
        {
            "open": [5.0, 7.0, 9.0, 9.5, 9.5, 8.5],
            "high": [6.0, 8.0, 10.0, 10.0, 9.8, 8.8],
            "low": [4.5, 6.5, 8.5, 9.0, 8.0, 7.5],
            "close": [5.5, 7.5, 9.5, 9.6, 8.2, 7.8],
        }
    )
    atr_one = pd.Series([1.0] * len(df_eq))
    sw_eq = detect_causal_swings(df_eq, atr_one, atr_mult=2.0, scale="MESO")
    eq_highs = [s for s in sw_eq if s.kind == "HIGH"]
    assert len(eq_highs) == 1
    assert eq_highs[0].bar_idx == 3  # Tie between bar 2 (10.0) and bar 3 (10.0) takes later bar 3
    assert eq_highs[0].confirm_idx == 4  # Exact threshold 10.0 - 8.0 == 2.0 triggers on bar 4

    # 2. Outside bar in uptrend updates extreme high first; reversal confirms on subsequent bar
    df_out = pd.DataFrame(
        {
            "open": [10.0, 11.0, 12.0, 12.5, 10.0, 9.5],
            "high": [10.5, 12.0, 13.0, 14.0, 11.0, 10.0],  # bar 3 is outside bar: high=14, low=10
            "low": [9.5, 10.5, 11.5, 10.0, 9.5, 9.0],
            "close": [10.2, 11.5, 12.5, 10.5, 9.8, 9.2],
        }
    )
    sw_out = detect_causal_swings(df_out, pd.Series([1.0] * len(df_out)), atr_mult=2.0, scale="MESO")
    out_highs = [s for s in sw_out if s.kind == "HIGH"]
    assert out_highs and out_highs[0].bar_idx == 3 and out_highs[0].price == 14.0

    # 3. Leading NaN ATR & zero ATR must NOT emit spurious swings on every bar
    df_nan = pd.DataFrame(
        {
            "open": [100.0, 101.0, 100.0, 102.0, 100.0, 103.0, 99.0],
            "high": [101.0, 102.0, 101.0, 103.0, 101.0, 104.0, 100.0],
            "low": [99.0, 100.0, 99.0, 101.0, 99.0, 102.0, 98.0],
            "close": [100.5, 101.5, 100.5, 102.5, 100.5, 103.5, 98.5],
        }
    )
    atr_bad = pd.Series([np.nan, np.nan, 0.0, 0.0, 2.0, 2.0, 2.0])
    sw_bad = detect_causal_swings(df_nan, atr_bad, atr_mult=2.0, scale="MESO")
    assert all(s.confirm_idx >= 5 for s in sw_bad), f"Spurious swing emitted during NaN/0 ATR warmup: {sw_bad}"


def test_fit_channel_window_monotonic_gray_zone_and_v_reversal_not_tr() -> None:
    """P2: Tight vs Broad gray-zone MUST be monotonic in pullback_depth, and sharp V-reversal must NOT be TR."""
    import numpy as np
    from src.bpa_engine import compute_ema, fit_channel_window

    # 1. Monotonicity check: slope ~ 0.08 * ATR, width <= 4.5, shallow pullback (0.12) MUST be TIGHT (not BROAD!)
    n = 60
    xs = np.arange(n, dtype=float)
    closes_shallow = 100.0 + 0.08 * xs
    df_shallow = pd.DataFrame(
        {
            "open": closes_shallow - 0.15,
            "high": closes_shallow + 0.45,
            "low": closes_shallow - 0.45,
            "close": closes_shallow,
        }
    )
    atr_const = pd.Series([1.0] * n)
    ema_sh = compute_ema(df_shallow["close"], 20)
    ch_shallow = fit_channel_window(df_shallow, atr_const, ema_sh, window_bars=n)
    assert ch_shallow.classification == "TIGHT_BULL_CHANNEL"
    assert ch_shallow.channel_type_uncertain is True  # 0.07 <= norm_slope < 0.09 -> gray zone, still TIGHT!

    # 2. Sharp V-reversal (straight drop 100->70 then straight rip 70->98, low bar overlap, single apex touch) -> NOT TR
    v_closes = np.concatenate([np.linspace(100.0, 70.0, 20), np.linspace(71.5, 98.0, 20)])
    v_opens = np.concatenate([[101.0], v_closes[:-1]])
    df_v = pd.DataFrame(
        {
            "open": v_opens,
            "high": np.maximum(v_opens, v_closes) + 0.25,
            "low": np.minimum(v_opens, v_closes) - 0.25,
            "close": v_closes,
        }
    )
    ch_v = fit_channel_window(df_v, compute_atr(df_v, 20), compute_ema(df_v["close"], 20), window_bars=len(df_v))
    assert ch_v.classification != "TRADING_RANGE", f"Sharp V-reversal should not be TRADING_RANGE, got {ch_v}"


def test_spike_breakout_from_tr_preserves_prior_tr_bounds() -> None:
    """P2: When a fresh 4-bar SPIKE breaks out of a Trading Range, prior_tr_high/low MUST be preserved."""
    import numpy as np
    from datetime import datetime, timedelta, timezone

    rng = np.random.default_rng(19)
    rows = []
    cur_dt = datetime(2026, 1, 2, 20, 0, tzinfo=timezone.utc)
    # 76 bars of clean horizontal TR between 100 and 110
    for i in range(76):
        c = 105.0 + 4.2 * np.sin(i * 0.45) + float(rng.normal(0, 0.25))
        o = c + float(rng.normal(0, 0.4))
        h = max(o, c) + 0.8
        l = min(o, c) - 0.8
        rows.append({"bar_close_utc": cur_dt, "open": o, "high": h, "low": l, "close": c, "volume": 1000})
        cur_dt += timedelta(days=1)
    # 4 violent bull spike breakout bars closing well above 110
    px = 110.2
    for _ in range(4):
        o = px
        c = px + 3.2
        rows.append({"bar_close_utc": cur_dt, "open": o, "high": c + 0.2, "low": o - 0.1, "close": c, "volume": 5000})
        px = c
        cur_dt += timedelta(days=1)

    df = pd.DataFrame(rows)
    df_htf = df.iloc[::5].reset_index(drop=True)
    snap = analyze_bpa_structure(df_htf, df, "BO_TR", htf_timeframe="1W", ltf_timeframe="1D")
    assert snap.ltf_market_cycle == "SPIKE_BULL"
    assert snap.prior_tr_high is not None and snap.prior_tr_low is not None
    assert 108.0 <= snap.prior_tr_high <= 112.5
    assert 98.0 <= snap.prior_tr_low <= 102.5


def test_tr_full_swing_ratio_triggers_independently_when_neck_below_range_high() -> None:
    """Verify tr_full_swing_ratio (>=70% of TR height) independently downgrades DB even when neck << range_high."""
    import numpy as np
    from datetime import datetime, timedelta, timezone
    from src.bpa_engine import EngineThresholds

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

    df = pd.DataFrame(rows)
    df_htf = df.iloc[::5].reset_index(drop=True)
    snap_default = analyze_bpa_structure(df_htf, df, "FULL_SWING", htf_timeframe="1W", ltf_timeframe="1D")
    dbs_default = [p for p in snap_default.candidate_patterns if p.pattern_type == "DOUBLE_BOTTOM"]
    assert dbs_default, "Expected DOUBLE_BOTTOM on synthetic full-swing TR chart"
    # Neck (432) is far below range_high (460), yet leg/tr >= 0.70 downgrades it to NEUTRAL CANDIDATE!
    assert dbs_default[0].direction_hint == "NEUTRAL"
    assert dbs_default[0].lifecycle_status == "CANDIDATE"

    # Raising tr_full_swing_ratio to 0.99 proves that branch (not neck>=range_high) drove the downgrade!
    snap_relaxed = analyze_bpa_structure(
        df_htf, df, "FULL_SWING", htf_timeframe="1W", ltf_timeframe="1D",
        thresholds=EngineThresholds(tr_full_swing_ratio=0.99),
    )
    dbs_relaxed = [p for p in snap_relaxed.candidate_patterns if p.pattern_type == "DOUBLE_BOTTOM"]
    assert dbs_relaxed and dbs_relaxed[0].direction_hint == "BULLISH"


def test_atr_warmup_true_on_short_history_suppresses_swing_patterns() -> None:
    """History < 40 bars sets atr_warmup=True (suppressing swing patterns); SMA-seeded Wilder ATR eliminates bar-0 36% bias."""
    from datetime import datetime, timedelta, timezone
    from src.bpa_engine import compute_atr

    cur_dt = datetime(2026, 6, 1, 20, 0, tzinfo=timezone.utc)
    rows = [
        {
            "bar_close_utc": cur_dt + timedelta(days=i),
            "open": 100.0 + i,
            "high": (130.0 if i == 0 else 102.0 + i),  # Huge bar-0 spike to test SMA seed vs raw ewm bar-0 bias
            "low": (70.0 if i == 0 else 99.0 + i),
            "close": 101.0 + i,
            "volume": 1000,
        }
        for i in range(50)
    ]
    df50 = pd.DataFrame(rows)
    df30 = df50.iloc[:30].reset_index(drop=True)

    # 30 bars (< 40) -> atr_warmup=True, no swing patterns
    snap30 = analyze_bpa_structure(df30.iloc[:6], df30, "IPO30", htf_timeframe="1W", ltf_timeframe="1D")
    assert snap30.atr_warmup is True
    assert snap30.to_compact_prompt_dict()["flags"]["atr_warmup"] is True
    assert all(p.pattern_type not in ("DOUBLE_BOTTOM", "DOUBLE_TOP", "WEDGE_BOTTOM", "WEDGE_TOP") for p in snap30.candidate_patterns)

    # 50 bars (>= 40) -> atr_warmup=False
    snap50 = analyze_bpa_structure(df50.iloc[::5].reset_index(drop=True), df50, "IPO50", htf_timeframe="1W", ltf_timeframe="1D")
    assert snap50.atr_warmup is False

    # SMA(20)-seeded Wilder ATR: bar 19 is exact mean of bars 0..19 (weight of bar 0 is 5%, NOT 36%!) and strictly causal
    atr_full = compute_atr(df50, period=20)
    assert not atr_full.isna().any()
    assert float(atr_full.iloc[19]) < 8.0, f"Bar-0 spike dominated SMA seed: {atr_full.iloc[19]}"
    atr_prefix = compute_atr(df30, period=20)
    assert (atr_full.iloc[:30].to_numpy() == atr_prefix.to_numpy()).all()


def test_cycle_uncertain_flagged_on_boundary_flip_and_no_live_swings() -> None:
    """Boundary-uncertain case sets cycle_uncertain=True & exposes UNCERTAIN to AI; zero LIVE_* swings exist."""
    cases = {meta.case_id: (meta, htf, ltf) for meta, htf, ltf in generate_poc1_golden_cases()}
    # Business definition upgrade: case_03 is now stably BROAD_BEAR_CHANNEL after Tight-channel EMA-touch discipline;
    # case_06 sits inside the fixed efficiency boundary uncertainty band -> MUST be flagged cycle_uncertain=True!
    _, h6, l6 = cases["case_06_tr_failed_breakdown_blshs"]
    s6 = analyze_bpa_structure(h6, l6, "TEST6")
    assert s6.cycle_uncertain is True
    prompt_d = s6.to_compact_prompt_dict()
    assert prompt_d["ltf_market_cycle"] == "UNCERTAIN"
    assert prompt_d["flags"]["cycle_uncertain"] is True

    # Verify zero LIVE_* virtual swings exist across all 10 golden cases
    for cid, (_, h, l) in cases.items():
        snap = analyze_bpa_structure(h, l, cid)
        for sw in snap.meso_swings + snap.macro_swings:
            assert not sw.label.startswith("LIVE")


def test_mark_major_swings_rejects_broken_and_higher_high_fake_mlh() -> None:
    """Active MHL/MLH rule: broken levels and non-LH Higher Highs MUST NEVER be emitted as MLH."""
    from src.bpa_engine import mark_major_swings
    from src.schemas import SwingPoint

    # 1. Higher High (376 -> 419) that is also broken later (close=430.5) -> MUST NOT be MLH!
    closes = [360.0] * 10 + [376.0] + [357.0] * 5 + [419.0] + [338.0] * 5 + [430.5] * 5
    df = pd.DataFrame({"open": closes, "high": closes, "low": closes, "close": closes})
    atr = pd.Series([10.0] * len(df))
    swings = [
        SwingPoint(bar_idx=10, confirm_idx=12, kind="HIGH", price=376.0, scale="MESO", label="mH1"),
        SwingPoint(bar_idx=13, confirm_idx=15, kind="LOW", price=357.0, scale="MESO", label="mL1"),
        SwingPoint(bar_idx=16, confirm_idx=18, kind="HIGH", price=419.0, scale="MESO", label="mH2"),
        SwingPoint(bar_idx=20, confirm_idx=22, kind="LOW", price=338.0, scale="MESO", label="mL2"),
    ]
    _, mlh = mark_major_swings(df, swings, atr)
    assert mlh is None, f"Broken Higher High must never be labeled MLH, got {mlh}"

    # 2. Genuine unbroken Lower High (420 -> 400 followed by break below 380 -> 350) -> MUST be active MLH=400!
    closes2 = [420.0] * 5 + [380.0] * 5 + [400.0] * 3 + [350.0] * 7
    df2 = pd.DataFrame({"open": closes2, "high": closes2, "low": closes2, "close": closes2})
    atr2 = pd.Series([10.0] * len(df2))
    swings2 = [
        SwingPoint(bar_idx=2, confirm_idx=4, kind="HIGH", price=420.0, scale="MESO", label="mH1"),
        SwingPoint(bar_idx=7, confirm_idx=9, kind="LOW", price=380.0, scale="MESO", label="mL1"),
        SwingPoint(bar_idx=11, confirm_idx=13, kind="HIGH", price=400.0, scale="MESO", label="mH2"),
    ]
    _, mlh2 = mark_major_swings(df2, swings2, atr2)
    assert mlh2 == 400.0


def test_cycle_boundary_uncertain_on_synthetic_efficiency_band() -> None:
    """Case-independent synthetic OHLC: efficiency inside fixed [0.27, 0.41] triggers cycle_boundary_uncertain=True
    and stays invariant when tr_efficiency_max is perturbed by ±35% (decoupled band)."""
    import numpy as np
    from src.bpa_engine import EngineThresholds, compute_ema, fit_channel_window

    # 60 bars with linear drift = +11.0 and oscillation amplitude = ±7.0 -> Theil-Sen drift ~8.5, efficiency ~0.34!
    n = 60
    xs = np.arange(n, dtype=float)
    closes = 100.0 + (11.0 / (n - 1)) * xs + 7.0 * np.sin(2.0 * np.pi * xs / 15.0)
    df = pd.DataFrame(
        {
            "open": closes - 0.3,
            "high": closes + 1.0,
            "low": closes - 1.0,
            "close": closes,
        }
    )
    atr = pd.Series([2.0] * n)
    ema = compute_ema(df["close"], 20)

    cf_base = fit_channel_window(df, atr, ema, window_bars=n, thresholds=EngineThresholds())
    assert cf_base.cycle_boundary_uncertain is True

    # Perturbing tr_efficiency_max by ±35% MUST NOT shift the fixed [0.27, 0.41] uncertainty band!
    cf_lo = fit_channel_window(df, atr, ema, window_bars=n, thresholds=EngineThresholds(tr_efficiency_max=0.34 * 0.65))
    cf_hi = fit_channel_window(df, atr, ema, window_bars=n, thresholds=EngineThresholds(tr_efficiency_max=0.34 * 1.35))
    assert cf_lo.cycle_boundary_uncertain is True
    assert cf_hi.cycle_boundary_uncertain is True


def test_v_reversal_single_bottom_not_tr_becomes_uncertain() -> None:
    """Al Brooks first principle: a 2-leg V-reversal (1 crash + 1 sharp recovery, single bottom) is NOT a Trading Range
    and must flag cycle_boundary_uncertain=True (UNCERTAIN) instead of drawing a fake TR box."""
    import numpy as np
    from src.bpa_engine import EngineThresholds, compute_atr, compute_ema, fit_channel_window

    # 30 bars: starts at 5700, crashes straight down to 5120 on bar 15, V-recovers straight back to 5660 on bar 29
    leg_down = np.linspace(5700.0, 5150.0, 16)
    leg_up = np.linspace(5180.0, 5660.0, 14)
    closes = np.concatenate([leg_down, leg_up])
    opens = np.concatenate([[5705.0], closes[:-1]])
    highs = np.maximum(opens, closes) + 25.0
    lows = np.minimum(opens, closes) - 25.0
    lows[15] = 5120.0  # true panic bottom
    df = pd.DataFrame({"open": opens, "high": highs, "low": lows, "close": closes})
    atr = compute_atr(df, 20)
    ema = compute_ema(df["close"], 20)

    ch = fit_channel_window(df, atr, ema, window_bars=len(df), thresholds=EngineThresholds())
    assert ch.classification != "TRADING_RANGE", f"2-leg V-reversal must not be TRADING_RANGE, got {ch}"
    assert ch.cycle_boundary_uncertain is True


def test_tr_breakout_to_bull_channel_splits_and_computes_prior_tr_mm() -> None:
    """Generic TR -> Breakout Bull Channel trajectory must split cleanly into [..., TRADING_RANGE, *_BULL_CHANNEL],
    preserve prior_tr_high/low/start/end, and emit a PRIOR_TR_BREAKOUT_MM target above the broken TR."""
    import numpy as np
    from datetime import datetime, timedelta, timezone

    # 35-bar rally into range -> 35-bar compact horizontal TR [4080..4200] -> 35-bar bull breakout channel [4200..4480]
    rng = np.random.default_rng(19)
    n1, n2, n3 = 35, 35, 35
    leg1 = np.linspace(3850.0, 4120.0, n1) + rng.normal(0, 10.0, n1)
    xs2 = np.arange(n2, dtype=float)
    leg2 = 4140.0 + 42.0 * np.sin(2.0 * np.pi * xs2 / 9.0) + rng.normal(0, 6.0, n2)
    leg3 = np.linspace(4215.0, 4490.0, n3) + 18.0 * np.sin(2.0 * np.pi * np.arange(n3) / 10.0)
    closes = np.concatenate([leg1, leg2, leg3])
    opens = np.concatenate([[3845.0], closes[:-1]])
    highs = np.maximum(opens, closes) + 14.0
    lows = np.minimum(opens, closes) - 14.0

    cur_dt = datetime(2023, 1, 3, 21, 0, tzinfo=timezone.utc)
    rows = []
    for i in range(len(closes)):
        while cur_dt.weekday() >= 5:
            cur_dt += timedelta(days=1)
        rows.append(
            {
                "bar_close_utc": cur_dt,
                "open": float(opens[i]),
                "high": float(highs[i]),
                "low": float(lows[i]),
                "close": float(closes[i]),
                "volume": 100000,
            }
        )
        cur_dt += timedelta(days=1)
    df_1d = pd.DataFrame(rows)
    df_1w = df_1d.iloc[::5].reset_index(drop=True)

    snap = analyze_bpa_structure(df_1w, df_1d, "SYN_BO", htf_timeframe="1W", ltf_timeframe="1D")
    assert len(snap.segments) >= 2
    assert snap.segments[-2].cycle == "TRADING_RANGE", f"Expected prior TR segment, got {snap.segments}"
    assert snap.segments[-1].cycle in ("SPIKE_BULL", "TIGHT_BULL_CHANNEL", "BROAD_BULL_CHANNEL")
    assert snap.prior_tr_high is not None and snap.prior_tr_low is not None
    assert snap.prior_tr_start_idx is not None and snap.prior_tr_end_idx is not None
    bo_mms = [m for m in snap.measured_moves if m.basis == "PRIOR_TR_BREAKOUT_MM"]
    assert bo_mms, f"Expected PRIOR_TR_BREAKOUT_MM in {snap.measured_moves}"
    expected_mm = snap.prior_tr_high + (snap.prior_tr_high - snap.prior_tr_low)
    assert abs(bo_mms[0].price - expected_mm) <= 1e-2


def _make_synthetic_ohlc(opens, highs, lows, closes) -> tuple[pd.DataFrame, pd.DataFrame]:
    from datetime import datetime, timedelta, timezone

    cur_dt = datetime(2023, 1, 3, 21, 0, tzinfo=timezone.utc)
    rows = []
    for o, h, l, c in zip(opens, highs, lows, closes):
        while cur_dt.weekday() >= 5:
            cur_dt += timedelta(days=1)
        rows.append(
            {
                "bar_close_utc": cur_dt,
                "open": float(o),
                "high": float(h),
                "low": float(l),
                "close": float(c),
                "volume": 100000,
            }
        )
        cur_dt += timedelta(days=1)
    df_1d = pd.DataFrame(rows)
    df_1w = df_1d.iloc[::5].reset_index(drop=True)
    return df_1w, df_1d


def test_major_gap_breakout_splits_at_gap_and_emits_gap_mm() -> None:
    """Major sustained open gap (>= 1.8 ATR) must split cleanly at the gap bar as SPIKE_BULL (not a fake Broad Channel)
    and emit a Brooks GAP_BREAKOUT_MM target."""
    import numpy as np

    pre_c = np.linspace(20.0, 30.0, 85) + 0.35 * np.sin(np.arange(85) * 0.6)
    post_c = np.array([38.2, 38.8, 40.1, 39.2, 39.6, 39.0, 38.7, 38.4, 38.0, 38.5, 39.2, 39.8, 40.9, 42.1, 42.6])
    closes = np.concatenate([pre_c, post_c])
    opens = np.concatenate([[19.8], pre_c[:-1], [37.8], post_c[:-1]])
    highs = np.maximum(opens, closes) + 0.45
    lows = np.minimum(opens, closes) - 0.45
    lows[85] = 36.8
    highs[84] = 30.5

    df_1w, df_1d = _make_synthetic_ohlc(opens, highs, lows, closes)
    snap = analyze_bpa_structure(df_1w, df_1d, "SYN_GAP", htf_timeframe="1W", ltf_timeframe="1D")
    assert snap.ltf_market_cycle == "SPIKE_BULL", f"Expected SPIKE_BULL, got {snap.ltf_market_cycle}"
    assert snap.cycle_uncertain is False
    assert snap.segments[-1].start_idx == 85
    assert snap.segments[-1].local_regime == "GAP_BREAKOUT_BULL"
    gap_mms = [m for m in snap.measured_moves if m.basis == "GAP_BREAKOUT_MM"]
    assert gap_mms and gap_mms[0].price > 38.0


def test_leading_flat_shelf_not_swallowed_into_tight_bear_channel() -> None:
    """A flat wrong-EMA-side top shelf preceding a sharp one-sided bear selloff must be split off at the breakout bar
    rather than swallowed and distorting a Tight Bear Channel into a Broad Bear Channel."""
    import numpy as np

    leg1 = np.linspace(100.0, 130.0, 50) + 0.8 * np.sin(np.arange(50) * 0.5)
    # Peak right at bar 50, followed by 12 bars flat distribution shelf staying above EMA20
    shelf = np.array([131.5, 130.8, 130.2, 130.6, 130.1, 130.5, 129.9, 130.3, 129.8, 130.1, 129.6, 129.4])
    # Sharp tight bear channel with small realistic 1-bar pauses (not a ruler-straight 4-bar spike)
    leg3 = np.linspace(126.5, 86.0, 34) + 1.0 * np.sin(np.arange(34) * 1.3)
    leg3[-2] = leg3[-3] + 0.6
    leg3[-1] = leg3[-3] - 0.5
    closes = np.concatenate([leg1, shelf, leg3])
    opens = np.concatenate([[99.5], closes[:-1]])
    highs = np.maximum(opens, closes) + 0.35
    lows = np.minimum(opens, closes) - 0.35

    df_1w, df_1d = _make_synthetic_ohlc(opens, highs, lows, closes)
    snap = analyze_bpa_structure(df_1w, df_1d, "SYN_SHELF", htf_timeframe="1W", ltf_timeframe="1D")
    assert snap.ltf_market_cycle == "TIGHT_BEAR_CHANNEL"
    assert snap.cycle_uncertain is False
    assert snap.segments[-1].start_idx >= 58


def test_terminal_trend_channel_to_horizontal_tr_split() -> None:
    """A long bear trend channel that flattens out across EMA20 into a multi-swing horizontal TR must split
    into [..., *_BEAR_CHANNEL, TRADING_RANGE]."""
    import numpy as np

    leg1 = np.linspace(125.0, 150.0, 30)
    leg2 = np.linspace(149.0, 112.0, 35) + 2.2 * np.sin(np.arange(35) * 0.7)
    xs3 = np.arange(28, dtype=float)
    leg3 = 112.0 + 4.5 * np.sin(2.0 * np.pi * xs3 / 9.0)
    closes = np.concatenate([leg1, leg2, leg3])
    opens = np.concatenate([[124.5], closes[:-1]])
    highs = np.maximum(opens, closes) + 1.4
    lows = np.minimum(opens, closes) - 1.4

    df_1w, df_1d = _make_synthetic_ohlc(opens, highs, lows, closes)
    snap = analyze_bpa_structure(df_1w, df_1d, "SYN_TERM_TR", htf_timeframe="1W", ltf_timeframe="1D")
    assert snap.ltf_market_cycle == "TRADING_RANGE", f"Expected TRADING_RANGE, got {snap.ltf_market_cycle} segs={snap.segments}"
    assert snap.tr_start_idx is not None and snap.tr_start_idx >= 55
    assert any("BEAR" in s.cycle for s in snap.segments[:-1])


def test_tf_cn_label_never_prepends_daily_to_intraday() -> None:
    """Renderer timeframe title helper must label 1H as '1小时 1H', never '日线 1H'."""
    from src.chart_renderer import _tf_cn_label

    assert _tf_cn_label("1H") == "1小时 1H"
    assert _tf_cn_label("1D") == "日线 1D"
    assert _tf_cn_label("1W") == "周线 1W"
    assert "日线" not in _tf_cn_label("1H")


def test_effective_market_cycle_and_downstream_uncertain_safety() -> None:
    """When cycle_uncertain=True, downstream scanner/prompt MUST NEVER treat the snapshot as a directional channel."""
    import numpy as np
    from src.scanner import _extract_1d_anchors
    from src.schemas import BenchmarkContext

    closes = np.linspace(100.0, 140.0, 90)
    opens = np.concatenate([[99.5], closes[:-1]])
    highs = np.maximum(opens, closes) + 0.5
    lows = np.minimum(opens, closes) - 0.5
    df_1w, df_1d = _make_synthetic_ohlc(opens, highs, lows, closes)
    snap = analyze_bpa_structure(df_1w, df_1d, "SYN_UNC", htf_timeframe="1W", ltf_timeframe="1D")
    snap_unc = snap.model_copy(update={"cycle_uncertain": True})

    assert snap_unc.effective_market_cycle == "UNCERTAIN"
    prompt_d = snap_unc.to_compact_prompt_dict()
    assert prompt_d["ltf_market_cycle"] == "UNCERTAIN"
    assert prompt_d["channel_summary"]["classification"] == "UNCERTAIN"

    anc = _extract_1d_anchors(
        symbol="SYN_UNC",
        df_1d=df_1d,
        snap_1d=snap_unc,
        candidate_zone_types=["NEAR_EMA20"],
        benchmark_ctx=BenchmarkContext(spy_cycle="TRADING_RANGE", qqq_cycle="TRADING_RANGE", vix_level=16.0, market_regime="NEUTRAL"),
        days_to_earnings=None,
    )
    kinds = {a.kind for a in anc.anchor_lines}
    assert "1D_CHANNEL_UPPER" not in kinds and "1D_CHANNEL_LOWER" not in kinds
    assert anc.forbidden_directions == []


def test_measured_move_active_vs_reached_lifecycle_and_downstream_filtering() -> None:
    """Reached MMs MUST be tagged REACHED, sorted after ACTIVE, and NEVER leaked to Pass-2 AI or 1H anchor projection."""
    import numpy as np
    from src.scanner import _extract_1d_anchors
    from src.schemas import BenchmarkContext, MeasuredMoveLevel, MM_BASIS_PRIOR_TR_BREAKOUT

    closes = np.linspace(100.0, 140.0, 90)
    opens = np.concatenate([[99.5], closes[:-1]])
    highs = np.maximum(opens, closes) + 0.5
    lows = np.minimum(opens, closes) - 0.5
    df_1w, df_1d = _make_synthetic_ohlc(opens, highs, lows, closes)
    snap = analyze_bpa_structure(df_1w, df_1d, "SYN_MM", htf_timeframe="1W", ltf_timeframe="1D")

    mm_reached = MeasuredMoveLevel(
        name="前区间等距目标", direction="BULLISH", price=130.0, basis=MM_BASIS_PRIOR_TR_BREAKOUT, status="REACHED"
    )
    mm_active = MeasuredMoveLevel(
        name="跳空测量等距目标", direction="BULLISH", price=144.0, basis="GAP_BREAKOUT_MM", status="ACTIVE"
    )
    snap_mix = snap.model_copy(update={"measured_moves": [mm_reached, mm_active]})
    assert [m.price for m in snap_mix.active_measured_moves] == [144.0]
    prompt_mms = snap_mix.to_compact_prompt_dict()["measured_moves"]
    assert all(m["status"] == "ACTIVE" for m in prompt_mms)
    assert all(m["price"] != 130.0 for m in prompt_mms)

    anc = _extract_1d_anchors(
        symbol="SYN_MM",
        df_1d=df_1d,
        snap_1d=snap_mix.model_copy(update={"measured_moves": [mm_reached]}),
        candidate_zone_types=["NEAR_EMA20"],
        benchmark_ctx=BenchmarkContext(spy_cycle="TRADING_RANGE", qqq_cycle="TRADING_RANGE", vix_level=16.0, market_regime="NEUTRAL"),
        days_to_earnings=None,
    )
    assert not any(a.kind == "1D_MM_TARGET" for a in anc.anchor_lines)


def test_tsla_0382_midrange_hysteresis_decision_regression() -> None:
    """Decision-level regression for TSLA-like edge case (range_pos ~0.382 after restoring true high extremes):
    verifies BPA-NEV-003 hysteresis blocks core [0.38, 0.62] and suppresses boundary jitter flips."""
    from src.schemas import BarFeature
    from src.validator import is_bpa_nev_003_midrange_blocked

    df_1w, df_1d = _make_synthetic_ohlc(
        [100.0] * 60, [105.0] * 60, [95.0] * 60, [100.0] * 60
    )
    base = analyze_bpa_structure(df_1w, df_1d, "TSLA_REG", htf_timeframe="1W", ltf_timeframe="1D")
    # Range [300.0, 437.35], span=137.35; 0.382 -> ~352.47, 0.365 -> ~350.13
    bar_prev_in = BarFeature(
        bar_idx=58, label="B-1", open=352.0, high=354.0, low=350.0, close=352.5,
        body_ratio=0.12, close_pos=0.62, rel_size_atr=0.8, overlap_prev=0.6, is_bull=True, is_doji=True,
    )
    bar_prev_out = bar_prev_in.model_copy(update={"close": 344.0})  # pos = 0.320 (< 0.35)
    bar_curr = bar_prev_in.model_copy(update={"bar_idx": 59, "label": "B0", "close": 350.13})

    snap_0382 = base.model_copy(
        update={
            "ltf_market_cycle": "TRADING_RANGE",
            "cycle_uncertain": False,
            "range_low": 300.0,
            "range_high": 437.35,
            "range_position_pct": 0.382,
            "recent_bars": [bar_prev_out, bar_curr],
        }
    )
    assert is_bpa_nev_003_midrange_blocked(snap_0382) is True

    # Moving slightly out to 0.365 stays blocked when B-1 was inside [0.35, 0.65], preventing 1-bar jitter flip
    snap_hyst_stay = snap_0382.model_copy(
        update={"range_position_pct": 0.365, "recent_bars": [bar_prev_in, bar_curr]}
    )
    assert is_bpa_nev_003_midrange_blocked(snap_hyst_stay) is True

    # Same 0.365 is cleanly allowed when entering from outside [0.35, 0.65]
    snap_hyst_free = snap_0382.model_copy(
        update={"range_position_pct": 0.365, "recent_bars": [bar_prev_out, bar_curr]}
    )
    assert is_bpa_nev_003_midrange_blocked(snap_hyst_free) is False


def test_alt_legs_start_shift_stability_synthetic() -> None:
    """Verify TR (4+ alternating legs) vs V-reversal (2 legs) stays stable across ±3 / ±5 start-window shifts."""
    import numpy as np
    from src.bpa_engine import compute_atr, compute_ema, fit_channel_window

    # Clear 5-leg Trading Range (60 bars)
    xs = np.arange(60, dtype=float)
    closes_tr = 100.0 + 6.0 * np.sin(2.0 * np.pi * xs / 16.0)
    opens_tr = np.concatenate([[100.0], closes_tr[:-1]])
    df_tr = pd.DataFrame(
        {"open": opens_tr, "high": np.maximum(opens_tr, closes_tr) + 1.0, "low": np.minimum(opens_tr, closes_tr) - 1.0, "close": closes_tr, "volume": 1000.0}
    )
    atr_tr = compute_atr(df_tr, 20)
    ema_tr = compute_ema(df_tr["close"], 20)
    for shift in (-5, -3, 0, 3, 5):
        cf = fit_channel_window(df_tr, atr_tr, ema_tr, window_bars=48 + shift)
        assert cf.classification == "TRADING_RANGE", f"TR flipped at shift={shift}: {cf.classification}"

    # Clear 2-leg V-reversal (50 bars: 25 down + 25 up)
    c_v = np.concatenate([np.linspace(120.0, 95.0, 25), np.linspace(95.5, 120.0, 25)])
    o_v = np.concatenate([[120.0], c_v[:-1]])
    df_v = pd.DataFrame(
        {"open": o_v, "high": np.maximum(o_v, c_v) + 0.6, "low": np.minimum(o_v, c_v) - 0.6, "close": c_v, "volume": 1000.0}
    )
    atr_v = compute_atr(df_v, 20)
    ema_v = compute_ema(df_v["close"], 20)
    for shift in (-5, -3, 0):
        cf_v = fit_channel_window(df_v, atr_v, ema_v, window_bars=50 + shift)
        assert cf_v.classification != "TRADING_RANGE", f"V-reversal falsely became TR at shift={shift}"


def test_rolling_segment_boundary_drift_bounded() -> None:
    """Appending new bars bar-by-bar must not cause wild (>±4 bar) drift of already established segment boundaries."""
    import numpy as np

    rng = np.random.default_rng(7)
    leg1 = np.linspace(3850.0, 4120.0, 35) + rng.normal(0, 8.0, 35)
    xs2 = np.arange(35, dtype=float)
    leg2 = 4140.0 + 40.0 * np.sin(2.0 * np.pi * xs2 / 9.0) + rng.normal(0, 5.0, 35)
    leg3 = np.linspace(4215.0, 4560.0, 45) + 14.0 * np.sin(2.0 * np.pi * np.arange(45) / 10.0)
    closes = np.concatenate([leg1, leg2, leg3])
    opens = np.concatenate([[3845.0], closes[:-1]])
    highs = np.maximum(opens, closes) + 12.0
    lows = np.minimum(opens, closes) - 12.0
    df_1w, df_1d = _make_synthetic_ohlc(opens, highs, lows, closes)

    prev_bnd: int | None = None
    jumps = 0
    steps = 0
    for end_k in range(len(df_1d) - 9, len(df_1d) + 1):
        sub_1d = df_1d.iloc[:end_k].reset_index(drop=True)
        sub_1w = sub_1d.iloc[::5].reset_index(drop=True)
        snap = analyze_bpa_structure(sub_1w, sub_1d, "SYN_DRIFT", htf_timeframe="1W", ltf_timeframe="1D")
        cur_bnd = snap.segments[-1].start_idx
        if prev_bnd is not None:
            steps += 1
            if abs(cur_bnd - prev_bnd) > 4:
                jumps += 1
        prev_bnd = cur_bnd
    assert steps >= 8
    assert jumps / steps <= 0.25, f"Excessive rolling boundary drift: {jumps}/{steps}"





