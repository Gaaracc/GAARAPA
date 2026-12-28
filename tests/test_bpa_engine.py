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


def test_core_tr_bounds_trims_leading_launch_bar_and_ignores_isolated_spike() -> None:
    """Core TR bounds must trim a leading one-sided launch leg and refuse to let an isolated 1-bar spike bloat the box."""
    import numpy as np
    from src.bpa_engine import compute_atr, compute_core_tr_bounds

    # 2 leading launch bars rising from 272 -> 295, followed by 30 bars tightly oscillating in [292, 304],
    # plus 1 isolated downside fakeout spike to 280 at local idx 16 and 1 isolated upside spike to 316 at idx 24.
    n = 34
    opens = np.full(n, 298.0, dtype=float)
    closes = np.full(n, 298.0, dtype=float)
    highs = np.full(n, 301.0, dtype=float)
    lows = np.full(n, 295.0, dtype=float)

    # Leading bull launch leg (bars 0..1)
    opens[0], highs[0], lows[0], closes[0] = 272.0, 286.0, 271.5, 285.0
    opens[1], highs[1], lows[1], closes[1] = 285.0, 296.0, 284.5, 295.5

    # Horizontal congestion core [292..304] with multiple top/bottom touches
    xs = np.arange(n - 2, dtype=float)
    wave = 298.0 + 4.5 * np.sin(2.0 * np.pi * xs / 7.0)
    closes[2:] = wave
    opens[2:] = np.concatenate([[296.0], wave[:-1]])
    highs[2:] = np.maximum(opens[2:], closes[2:]) + 1.5
    lows[2:] = np.minimum(opens[2:], closes[2:]) - 1.5

    # Isolated 1-bar failed breakout spikes
    lows[16] = 278.0
    highs[24] = 318.0

    df = pd.DataFrame({"open": opens, "high": highs, "low": lows, "close": closes, "volume": 1000.0})
    atr = compute_atr(df, 20)
    cs, clo, chi, bo_bars = compute_core_tr_bounds(df, atr, 0, n - 1)

    assert cs >= 2, f"Leading launch bars should be trimmed, got core_start={cs}"
    assert clo >= 288.0, f"Isolated low spike 278 should not bloat core_lo, got {clo}"
    assert chi <= 308.0, f"Isolated high spike 318 should not bloat core_hi, got {chi}"
    assert 16 in bo_bars and 24 in bo_bars, f"Isolated spikes must be recorded in bo_bars, got {bo_bars}"


def test_major_touched_open_gap_not_crowded_out_by_tiny_micro_gaps() -> None:
    """A huge partially-retested TRAD_OPEN_GAP (>= 1.5 ATR) must stay Tier-0 even with many tiny OPEN micro gaps."""
    import numpy as np
    from src.bpa_engine import compute_atr, extract_open_gap_anchors

    n = 60
    opens = np.full(n, 150.0, dtype=float)
    closes = np.full(n, 150.0, dtype=float)
    highs = np.full(n, 151.5, dtype=float)
    lows = np.full(n, 148.5, dtype=float)

    # Bar 20: massive 4.5 ATR downward earnings gap (148.5 -> 130.0)
    for i in range(20, n):
        opens[i] = 128.0
        closes[i] = 128.5
        highs[i] = 130.0
        lows[i] = 126.5

    # Bar 28: partial retest into the giant gap up to 139.0 (TOUCHED, still 9.5 pts unfilled below 148.5!)
    highs[28] = 139.0
    closes[28] = 136.0

    # Bars 40..55: create 8 tiny OPEN upward breakout micro gaps of ~0.25 pts each
    px = 131.0
    for i in range(40, n):
        opens[i] = px
        closes[i] = px + 0.45
        highs[i] = px + 0.50
        lows[i] = px - 0.05
        px += 0.55

    df = pd.DataFrame({"open": opens, "high": highs, "low": lows, "close": closes, "volume": 1000.0})
    atr = compute_atr(df, 20)
    anchors = extract_open_gap_anchors(df, atr=atr, max_anchors=6)

    giant = [g for g in anchors if g.bar_idx == 19 and g.gap_kind == "TRAD_OPEN_GAP" and g.direction == "DOWN"]
    assert giant, f"Giant 4.5 ATR TOUCHED TRAD_OPEN_GAP was crowded out! anchors={anchors}"
    assert giant[0].status == "TOUCHED"
    assert giant[0].triggered_bar_idx == 28


def test_post_shock_gap_pullback_never_flips_to_opposite_channel() -> None:
    """A 15-bar bounce strictly below an unclosed giant downward gap must stay BEAR-aligned with zero mismatch."""
    import numpy as np

    # 80 bars flat/bearish around 160 -> 132, then giant gap down at bar 85 to 98, dip to 90, bounce to 112 (still << 130)
    n = 102
    c1 = np.linspace(162.0, 134.0, 85) + 1.5 * np.sin(np.arange(85) * 0.4)
    c2 = np.concatenate([np.linspace(98.0, 89.0, 6), np.linspace(91.0, 112.0, 11)])
    closes = np.concatenate([c1, c2])
    opens = np.concatenate([[162.5], closes[:-1]])
    opens[85] = 99.0  # crisp traditional open gap down
    highs = np.maximum(opens, closes) + 1.6
    lows = np.minimum(opens, closes) - 1.6
    highs[85] = 100.5  # strictly below bar 84 low (~131)

    df_1w, df_1d = _make_synthetic_ohlc(opens, highs, lows, closes)
    snap = analyze_bpa_structure(df_1w, df_1d, "SYN_GAP_PB", htf_timeframe="1W", ltf_timeframe="1D")

    assert snap.cycle_segment_consistent is True
    assert "BULL" not in snap.ltf_market_cycle
    assert "BULL" not in snap.segments[-1].cycle


def test_contracting_and_expanding_triangle_overlays_with_dashed_unconfirmed() -> None:
    """Contracting & Expanding Triangles must be detected as independent overlays with confirmed=False while inside."""
    import numpy as np
    from src.bpa_engine import compute_atr, compute_ema, detect_causal_swings, detect_independent_structural_overlays, fit_channel_window

    # 1) Contracting Triangle: highs 140 -> 130 -> 122, lows 95 -> 104 -> 111
    anchors_c = [(0, 118.0), (15, 140.0), (30, 95.0), (45, 130.0), (58, 104.0), (68, 122.0), (74, 114.0)]
    xs = np.arange(75, dtype=float)
    closes_c = np.interp(xs, [p[0] for p in anchors_c], [p[1] for p in anchors_c])
    opens_c = np.concatenate([[118.0], closes_c[:-1]])
    df_c = pd.DataFrame(
        {"open": opens_c, "high": np.maximum(opens_c, closes_c) + 1.2, "low": np.minimum(opens_c, closes_c) - 1.2, "close": closes_c, "volume": 1000.0}
    )
    atr_c = compute_atr(df_c, 20)
    ema_c = compute_ema(df_c["close"], 20)
    sw_c = detect_causal_swings(df_c, atr_c, 1.4, "MESO")
    ch_c = fit_channel_window(df_c, atr_c, ema_c, window_bars=len(df_c))
    ovs_c = detect_independent_structural_overlays(df_c, atr_c, ema_c, sw_c, [], ch_c, cycle_uncertain=True)
    ct = [o for o in ovs_c if o.kind == "CONTRACTING_TRIANGLE"]
    assert ct, f"Expected CONTRACTING_TRIANGLE overlay, got {ovs_c}"
    assert ct[0].confirmed is False
    assert ct[0].upper_end < ct[0].upper_start and ct[0].lower_end > ct[0].lower_start

    # 2) Expanding Triangle: realistic ATR-proportioned HH/LL broadening swings (112->118->123 / 104->99->95 -> inside 108)
    anchors_e = [(0, 108.0), (12, 112.0), (22, 104.0), (35, 117.0), (48, 99.0), (60, 122.0), (74, 107.0)]
    closes_e = np.interp(xs, [p[0] for p in anchors_e], [p[1] for p in anchors_e])
    opens_e = np.concatenate([[108.0], closes_e[:-1]])
    df_e = pd.DataFrame(
        {"open": opens_e, "high": np.maximum(opens_e, closes_e) + 1.4, "low": np.minimum(opens_e, closes_e) - 1.4, "close": closes_e, "volume": 1000.0}
    )
    atr_e = compute_atr(df_e, 20)
    ema_e = compute_ema(df_e["close"], 20)
    sw_e = detect_causal_swings(df_e, atr_e, 1.4, "MESO")
    ch_e = fit_channel_window(df_e, atr_e, ema_e, window_bars=len(df_e))
    ovs_e = detect_independent_structural_overlays(df_e, atr_e, ema_e, sw_e, [], ch_e, cycle_uncertain=False)
    et = [o for o in ovs_e if o.kind == "EXPANDING_TRIANGLE"]
    assert et, f"Expected EXPANDING_TRIANGLE overlay, got {ovs_e}"
    assert et[0].confirmed is False
    assert (et[0].upper_end - et[0].lower_end) > (et[0].upper_start - et[0].lower_start)


def test_measured_move_historical_reach_stays_reached_after_rebound() -> None:
    """Once price hits a PRIOR_TR_BREAKOUT_MM after origin_bar_idx (age >= 1), a later rebound must NOT resurrect it to ACTIVE."""
    import numpy as np
    from src.schemas import MM_BASIS_PRIOR_TR_BREAKOUT

    # Prior TR [480..520] for 40 bars -> gap/breakout down below 480 hitting 430 (below MM ~440) -> rebound back to 472
    xs1 = np.arange(45, dtype=float)
    c_tr = 500.0 + 18.0 * np.sin(2.0 * np.pi * xs1 / 10.0)
    c_bo = np.array([476.0, 462.0, 448.0, 434.0, 438.0, 446.0, 454.0, 462.0, 468.0, 473.0, 474.0, 475.0])
    # Prefix with 30 bars so TR is segments[-2]
    c_pre = np.linspace(430.0, 495.0, 30)
    closes = np.concatenate([c_pre, c_tr, c_bo])
    opens = np.concatenate([[429.0], closes[:-1]])
    highs = np.maximum(opens, closes) + 3.0
    lows = np.minimum(opens, closes) - 3.0
    lows[78] = 428.0  # clearly pierces any bearish MM around 440

    df_1w, df_1d = _make_synthetic_ohlc(opens, highs, lows, closes)
    snap = analyze_bpa_structure(df_1w, df_1d, "SYN_MM_TRIG", htf_timeframe="1W", ltf_timeframe="1D")

    prior_mms = [m for m in snap.measured_moves if m.basis == MM_BASIS_PRIOR_TR_BREAKOUT and m.direction == "BEARISH"]
    for m in prior_mms:
        if m.price >= 432.0:
            assert m.status == "REACHED", f"Historically achieved MM {m} resurrected to ACTIVE!"
            assert m.triggered_bar_idx is not None


def test_barbwire_box_stays_tight_and_never_crosses_shock_gap() -> None:
    """Pure Barbwire hatched box must hug the trailing <=6 overlapping bars and stop before a giant shock gap."""
    import numpy as np
    from src.bpa_engine import compute_atr, compute_ema, detect_ttr_box_and_mag20_span

    n = 40
    opens = np.full(n, 500.0, dtype=float)
    closes = np.full(n, 500.0, dtype=float)
    highs = np.full(n, 503.0, dtype=float)
    lows = np.full(n, 497.0, dtype=float)
    # Giant shock gap down at bar 32 (497 -> 445), then 7 overlapping dojis at 442..446
    for i in range(32, n):
        opens[i] = 444.0
        closes[i] = 444.2 if i % 2 == 0 else 443.8
        highs[i] = 446.0
        lows[i] = 442.0

    df = pd.DataFrame({"open": opens, "high": highs, "low": lows, "close": closes, "volume": 1000.0})
    atr = compute_atr(df, 20)
    ema = compute_ema(df["close"], 20)
    ttr_box, _, _ = detect_ttr_box_and_mag20_span(df, atr, ema, is_ttr=False, is_barbwire=True, is_mag=False)
    assert ttr_box is not None
    s_i, e_i, lo, hi = ttr_box
    assert s_i >= 34 and (e_i - s_i) <= 6, f"Barbwire box too wide: {ttr_box}"
    assert hi < 460.0, f"Barbwire box crossed giant shock gap: {ttr_box}"


def test_renderer_handles_overlays_and_rejects_spike_pause_fake_channel(tmp_path) -> None:
    """Renderer must cleanly render StructuralOverlays (including dashed triangles) and reject SPIKE+Pause fake channels."""
    import matplotlib.pyplot as plt
    import numpy as np
    from src.chart_renderer import _draw_segment_channels, render_three_scale_charts
    from src.schemas import MarketSegment, StructuralOverlay

    xs = np.arange(110, dtype=float)
    closes = 100.0 + 5.0 * np.sin(2.0 * np.pi * xs / 18.0)
    opens = np.concatenate([[100.0], closes[:-1]])
    df_1w, df_1d = _make_synthetic_ohlc(opens, np.maximum(opens, closes) + 1.0, np.minimum(opens, closes) - 1.0, closes)
    snap = analyze_bpa_structure(df_1w, df_1d, "SYN_OV_RND", htf_timeframe="1W", ltf_timeframe="1D")
    ov_tri = StructuralOverlay(
        kind="CONTRACTING_TRIANGLE",
        start_idx=65,
        end_idx=109,
        upper_start=106.0,
        upper_end=102.0,
        lower_start=94.0,
        lower_end=98.0,
        confirmed=False,
        label_zh="收敛三角(待突破)",
    )
    snap_ov = snap.model_copy(update={"structural_overlays": [ov_tri]})
    paths = render_three_scale_charts(df_1w, df_1d, snap_ov, output_dir=tmp_path, case_id="syn_ov_rnd")
    assert paths["context"].exists() and paths["context"].stat().st_size > 10_000

    # Explicit SPIKE+Pause check: 3 huge bull breakout bars (7350 -> 7780) + 7 flat pause bars (~7760)
    sp_o = np.array([7350.0, 7490.0, 7630.0, 7770.0, 7755.0, 7768.0, 7750.0, 7772.0, 7760.0, 7765.0])
    sp_c = np.array([7490.0, 7630.0, 7775.0, 7755.0, 7768.0, 7750.0, 7772.0, 7760.0, 7765.0, 7758.0])
    # Prepend 30 stable bars so ATR is realistic (~60) and slice [30..39] is visible
    pre_c = np.full(30, 7350.0, dtype=float)
    all_o = np.concatenate([pre_c, sp_o])
    all_c = np.concatenate([pre_c, sp_c])
    all_h = np.maximum(all_o, all_c) + 25.0
    all_l = np.minimum(all_o, all_c) - 25.0
    df_sp = pd.DataFrame({"open": all_o, "high": all_h, "low": all_l, "close": all_c, "volume": 1000.0})
    fake_seg = MarketSegment(
        start_idx=30, end_idx=39, cycle="BROAD_BULL_CHANNEL", local_regime="BROAD_BULL_CHANNEL", label_zh="多头宽通道"
    )
    snap_sp = snap.model_copy(update={"segments": [fake_seg], "cycle_uncertain": False})
    fig, ax = plt.subplots()
    drew, _ = _draw_segment_channels(ax, df_sp, snap_sp, snap_offset=30, n_vis=10)
    plt.close(fig)
    assert drew is False, "3-bar breakout SPIKE + 7-bar flat pause must NOT be drawn as a Broad Bull Channel!"


def test_core_tr_trims_single_contiguous_3bar_failed_breakout_excursion() -> None:
    """A single 3-bar failed breakout spike (breakout + climax + snap-back) must NOT hijack a multi-touch TR top."""
    import numpy as np
    from src.bpa_engine import compute_atr, compute_core_tr_bounds

    # 45-bar horizontal TR oscillating between 90 and 103 with multiple clean touches at ~103
    xs = np.arange(45, dtype=float)
    closes = 96.5 + 5.0 * np.sin(2.0 * np.pi * xs / 10.0)
    opens = np.concatenate([[96.5], closes[:-1]])
    highs = np.maximum(opens, closes) + 1.4
    lows = np.minimum(opens, closes) - 1.4
    # Inject a single contiguous 3-bar earnings/climax failed breakout at bars 16..18 that snaps straight back inside
    highs[16], closes[16] = 106.2, 105.0
    opens[17], highs[17], lows[17], closes[17] = 110.0, 114.2, 108.8, 112.8
    opens[18], highs[18], lows[18], closes[18] = 105.2, 108.5, 102.4, 103.0

    df = pd.DataFrame({"open": opens, "high": highs, "low": lows, "close": closes, "volume": 1000.0})
    atr = compute_atr(df, 20)
    _, core_lo, core_hi, bo_bars = compute_core_tr_bounds(df, atr, 0, len(df) - 1)
    assert core_hi < 105.5, f"3-bar single failed breakout hijacked Core TR ceiling: core_hi={core_hi}"
    assert core_lo >= 88.5
    assert 17 in bo_bars


def test_expanding_triangle_rejects_4point_tight_bull_channel_plus_v_crash() -> None:
    """Per CARD-26-01/02, a 4-point Tight Bull Channel + V-crash (H1-L1-H2-L2 without 5th push) is NOT an Expanding Triangle."""
    import numpy as np
    from src.bpa_engine import compute_atr, compute_ema, detect_causal_swings, detect_independent_structural_overlays, fit_channel_window

    # Tight bull channel (bars 0..45: 5000 -> 5350 -> 5210 -> 5720), then sharp V-crash to 5120 (bar 58) & rebound to 5650 (bar 74)
    anchors = [(0, 5020.0), (14, 5340.0), (20, 5210.0), (46, 5720.0), (59, 5130.0), (74, 5640.0)]
    xs = np.arange(75, dtype=float)
    closes = np.interp(xs, [p[0] for p in anchors], [p[1] for p in anchors])
    opens = np.concatenate([[5020.0], closes[:-1]])
    df = pd.DataFrame(
        {
            "open": opens,
            "high": np.maximum(opens, closes) + 28.0,
            "low": np.minimum(opens, closes) - 28.0,
            "close": closes,
            "volume": 1000.0,
        }
    )
    atr = compute_atr(df, 20)
    ema = compute_ema(df["close"], 20)
    sw = detect_causal_swings(df, atr, 1.4, "MESO")
    ch = fit_channel_window(df, atr, ema, window_bars=len(df))
    ovs = detect_independent_structural_overlays(df, atr, ema, sw, [], ch, cycle_uncertain=True)
    et = [o for o in ovs if o.kind == "EXPANDING_TRIANGLE"]
    assert not et, f"4-point Bull Channel + V-Crash must NEVER be classified as EXPANDING_TRIANGLE, got {et}"


def test_structural_overlays_excluded_from_compact_prompt_dict() -> None:
    """Unverified StructuralOverlays (triangles / candidate trendlines) MUST NEVER leak into AI prompt JSON."""
    import numpy as np
    from src.schemas import StructuralOverlay

    xs = np.arange(80, dtype=float)
    closes = 100.0 + 4.0 * np.sin(2.0 * np.pi * xs / 16.0)
    opens = np.concatenate([[100.0], closes[:-1]])
    df_1w, df_1d = _make_synthetic_ohlc(opens, np.maximum(opens, closes) + 1.0, np.minimum(opens, closes) - 1.0, closes)
    snap = analyze_bpa_structure(df_1w, df_1d, "SYN_OV_ISOLATION", htf_timeframe="1W", ltf_timeframe="1D")
    ov = StructuralOverlay(
        kind="CONTRACTING_TRIANGLE",
        start_idx=40,
        end_idx=79,
        upper_start=106.0,
        upper_end=102.0,
        lower_start=94.0,
        lower_end=98.0,
        confirmed=False,
        label_zh="收敛三角(待突破)",
    )
    snap_with_ov = snap.model_copy(update={"structural_overlays": [ov]})
    compact = snap_with_ov.to_compact_prompt_dict()
    assert "structural_overlays" not in compact
    assert "收敛三角" not in str(compact)


def test_causal_frozen_tr_bounds_day1_day2_day3_breakout_and_failed_bo_snapback() -> None:
    """Day-1/2/3 breakout bars MUST NOT inflate the frozen TR edge; range_pos stays unclipped (>1.0);
    Day-4 failed breakout snap-back wick MUST NOT pollute the frozen TR edge either."""
    import numpy as np

    # Build 60-bar clean horizontal TR strictly inside [248.0, 264.8]
    xs = np.arange(60, dtype=float)
    c_tr = 256.4 + 6.8 * np.sin(2.0 * np.pi * xs / 12.0)
    o_tr = np.concatenate([[256.4], c_tr[:-1]])
    h_tr = np.minimum(264.8, np.maximum(o_tr, c_tr) + 1.5)
    l_tr = np.maximum(248.0, np.minimum(o_tr, c_tr) - 1.5)

    def _run_with_tail(tail: list[tuple[float, float, float, float]]):
        o = np.concatenate([o_tr, [b[0] for b in tail]])
        h = np.concatenate([h_tr, [b[1] for b in tail]])
        l = np.concatenate([l_tr, [b[2] for b in tail]])
        c = np.concatenate([c_tr, [b[3] for b in tail]])
        df_1w, df_1d = _make_synthetic_ohlc(o, h, l, c)
        return analyze_bpa_structure(df_1w, df_1d, "SYN_FROZEN_BO", htf_timeframe="1W", ltf_timeframe="1D")

    # Day 1: single strong breakout bar closing at 275.0 (high 275.5)
    s_d1 = _run_with_tail([(263.5, 275.5, 263.0, 275.0)])
    assert s_d1.range_high <= 265.2, f"Day-1 breakout inflated range_high={s_d1.range_high}"
    assert s_d1.range_position_pct > 1.4, f"Expected unclipped range_pos > 1.4, got {s_d1.range_position_pct}"
    assert s_d1.tr_breakout_state == "BO_ATTEMPT"
    assert s_d1.tr_breakout_direction == "UP"

    # Day 2: 2 consecutive breakout closes (270.0, 275.0) -> BREAKOUT_CONFIRMED (BO + FT)
    s_d2 = _run_with_tail([(263.5, 270.6, 263.0, 270.0), (270.0, 275.5, 269.5, 275.0)])
    assert s_d2.range_high <= 265.2, f"Day-2 breakout inflated range_high={s_d2.range_high}"
    assert s_d2.range_position_pct > 1.4
    assert s_d2.tr_breakout_state == "BREAKOUT_CONFIRMED"
    assert s_d2.tr_breakout_direction == "UP"

    # Day 3: 3 consecutive breakout closes (270.0, 273.0, 276.0) -> even if SPIKE_BULL, range_high stays frozen!
    s_d3 = _run_with_tail(
        [(263.5, 270.6, 263.0, 270.0), (270.0, 273.8, 269.4, 273.0), (273.0, 276.5, 272.5, 276.0)]
    )
    assert s_d3.range_high <= 265.2, f"Day-3 SPIKE breakout inflated range_high={s_d3.range_high}"
    assert s_d3.range_position_pct > 1.5
    assert s_d3.tr_breakout_state == "BREAKOUT_CONFIRMED"
    assert s_d3.tr_breakout_direction == "UP"

    # Day 4: Failed breakout snap-back (long upper wick to 272, closes back inside at 260) -> edge still 264.8!
    s_d4 = _run_with_tail(
        [(263.5, 270.6, 263.0, 270.0), (270.0, 272.0, 259.5, 260.0)]
    )
    assert s_d4.range_high <= 265.2, f"Snap-back wick inflated range_high={s_d4.range_high}"
    assert s_d4.tr_breakout_state == "TEST"
    assert 0.55 <= s_d4.range_position_pct <= 0.85

    # Day 5: Quiet bar fully inside [256, 261] -> INSIDE, edge still 264.8!
    s_d5 = _run_with_tail(
        [(263.5, 270.6, 263.0, 270.0), (270.0, 272.0, 259.5, 260.0), (260.0, 261.2, 256.5, 258.5)]
    )
    assert s_d5.range_high <= 265.2
    assert s_d5.tr_breakout_state == "INSIDE"


def test_causal_frozen_tr_expands_on_second_independent_visit_without_locking_early() -> None:
    """After an early narrow 12-bar start [92..99], 2 independent visits to ~103.5 separated by a pullback MUST
    expand the TR upper edge to ~103.5 (avoiding permanent narrow-box lockup), while still excluding a 1-time 114 spike."""
    import numpy as np
    from src.bpa_engine import compute_atr, compute_causal_frozen_tr_bounds

    # Bars 0..11: narrow 92..99; Bars 12..17: 1st push to 103.5 with 1-bar 114 spike at bar 15;
    # Bars 18..24: pullback to 94..98; Bars 25..31: 2nd visit to 103.5; Bars 32..39: inside 93..99.
    anchors = [
        (0, 95.0), (4, 98.5), (8, 92.5), (11, 98.5),
        (14, 103.2), (16, 102.8), (20, 94.0), (24, 97.0),
        (28, 103.3), (32, 95.0), (36, 98.0), (39, 96.0),
    ]
    xs = np.arange(40, dtype=float)
    closes = np.interp(xs, [a[0] for a in anchors], [a[1] for a in anchors])
    opens = np.concatenate([[95.0], closes[:-1]])
    highs = np.maximum(opens, closes) + 0.8
    lows = np.minimum(opens, closes) - 0.8
    # Inject 1-time climax spike at bar 15 (never revisited)
    opens[15], highs[15], lows[15], closes[15] = 109.0, 114.0, 108.0, 112.5
    df = pd.DataFrame({"open": opens, "high": highs, "low": lows, "close": closes, "volume": 1000.0})
    atr = compute_atr(df, 20)
    _, lo, hi, _, st, _ = compute_causal_frozen_tr_bounds(df, atr, 0, len(df) - 1)
    assert 102.0 <= hi <= 105.5, f"Expected 2nd-visit expansion to ~103.5 (not early-locked 99 or 114 spike), got hi={hi}"
    assert lo <= 93.0
    assert st == "INSIDE"


def test_validator_exempts_confirmed_tr_breakout_while_blocking_test_and_inside() -> None:
    """Validator must allow LONG breakout (BPA-ENT-002) when tr_breakout_state==BREAKOUT_CONFIRMED (pos>1.0),
    but MUST still block LONG at TR top under TEST or INSIDE states; scanner 1D lock must also align."""
    from pathlib import Path

    from src.market_data import generate_poc1_golden_cases
    from src.scanner import _extract_1d_anchors
    from src.schemas import BenchmarkContext, PurePASetup
    from src.validator import AlBrooksHardValidator, load_valid_rule_ids

    validator = AlBrooksHardValidator(valid_rule_ids=load_valid_rule_ids(Path("rules/al_brooks_core.md")))
    bench = BenchmarkContext(spy_cycle="TRADING_RANGE", qqq_cycle="TRADING_RANGE", vix_close=16.0, vix_20d_pct=40.0)
    cases = {m.case_id: (m, htf, ltf) for m, htf, ltf in generate_poc1_golden_cases()}
    _, htf, ltf = cases["case_06_tr_failed_breakdown_blshs"]
    base_snap = analyze_bpa_structure(htf, ltf, "SYN_VAL_BO")

    snap_bo = base_snap.model_copy(
        update={
            "ltf_market_cycle": "TRADING_RANGE",
            "cycle_uncertain": False,
            "is_barbwire": False,
            "is_ttr_low_space": False,
            "range_low": 248.0,
            "range_high": 265.0,
            "current_price": 275.0,
            "range_position_pct": 1.588,
            "tr_breakout_state": "BREAKOUT_CONFIRMED",
            "tr_breakout_direction": "UP",
            "active_flags": ["TR_2ND_LEG_TRAP"],
        }
    )
    setup_long = PurePASetup(
        has_valid_setup=True,
        direction="LONG",
        setup_name="TR Bull Breakout Follow-Through",
        market_cycle_assessment="TRADING_RANGE",
        always_in_assessment="ALWAYS_IN_LONG",
        entry_type="STOP",
        entry_price=275.2,
        stop_loss=268.0,
        take_profit_1=292.0,
        matched_rule_ids=["BPA-MC-001", "BPA-ENT-002", "BPA-EXT-001", "BPA-EXT-002"],
        invalidation_condition="Close back below frozen TR upper boundary 265.0",
        rationale_zh="确认两连阳突破冻结区间上沿",
        confidence=0.72,
    )
    res_bo = validator.validate(setup_long, snap_bo)
    bo_rules = {iss.rule_id for iss in res_bo.issues}
    assert "BPA-NEV-003" not in bo_rules, f"Confirmed UP breakout should not trigger BPA-NEV-003: {res_bo.issues}"
    assert "BPA-NEV-007" not in bo_rules, f"Confirmed UP breakout with BPA-ENT-002 should not trigger TR_2ND_LEG_TRAP: {res_bo.issues}"

    # Scanner 1D anchor directional lock must NOT forbid LONG on a confirmed UP TR breakout!
    anc_bo = _extract_1d_anchors("SYN_VAL_BO", ltf, snap_bo, ["TR_BREAKOUT"], bench, None)
    assert "LONG" in anc_bo.allowed_directions
    assert "LONG" not in anc_bo.forbidden_directions

    # Under TEST state at TR top (pos=0.95), BOTH BPA-NEV-003 and TR_2ND_LEG_TRAP must still intercept!
    snap_test = snap_bo.model_copy(
        update={
            "current_price": 264.15,
            "range_position_pct": 0.95,
            "tr_breakout_state": "TEST",
            "tr_breakout_direction": "UP",
        }
    )
    setup_test = setup_long.model_copy(update={"entry_price": 264.5, "stop_loss": 259.0, "take_profit_1": 278.0})
    res_test = validator.validate(setup_test, snap_test)
    test_rules = {iss.rule_id for iss in res_test.issues}
    assert "BPA-NEV-003" in test_rules
    assert "BPA-NEV-007" in test_rules
    anc_test = _extract_1d_anchors("SYN_VAL_BO", ltf, snap_test, ["TR_EDGE"], bench, None)
    assert "LONG" in anc_test.forbidden_directions


def test_contracting_triangle_rejects_prior_bear_channel_top_plus_flat_tr() -> None:
    """A steep preceding bear channel followed by a flat bottom TR MUST NOT synthesize a fake
    CONTRACTING_TRIANGLE by stealing the bear-channel peak across the segment boundary."""
    import numpy as np

    # Bars 0..59: mild bull drift 500 -> 548; Bars 60..81: steep bear channel 548 -> 462;
    # Bars 82..109: flat horizontal TR [466, 488] (no genuine contracting triangle from 548!)
    c_up = np.linspace(500.0, 548.0, 60) + 1.5 * np.sin(np.arange(60) * 0.6)
    c_dn = np.linspace(548.0, 463.0, 22) + 2.0 * np.sin(np.arange(22) * 1.1)
    xs_tr = np.arange(28, dtype=float)
    c_tr = 477.0 + 9.0 * np.sin(2.0 * np.pi * xs_tr / 10.0)
    closes = np.concatenate([c_up, c_dn, c_tr])
    opens = np.concatenate([[closes[0]], closes[:-1]])
    highs = np.maximum(opens, closes) + 2.2
    lows = np.minimum(opens, closes) - 2.2
    df_1w, df_1d = _make_synthetic_ohlc(opens, highs, lows, closes)
    snap = analyze_bpa_structure(df_1w, df_1d, "SYN_NO_CLIFF_TRI", htf_timeframe="1W", ltf_timeframe="1D")
    bad_tris = [
        ov
        for ov in snap.structural_overlays
        if ov.kind == "CONTRACTING_TRIANGLE" and ov.upper_start >= 515.0
    ]
    assert not bad_tris, f"Contracting triangle stole preceding bear-channel peak: {bad_tris}"


def test_detect_horizontal_key_levels_finds_sr_flip_breakout_retest_causally() -> None:
    """Multi-touch horizontal S/R Polarity Flip (resistance -> breakout -> support -> breakdown) MUST be detected
    causally with accurate price, origin_bar_idx, and strict prefix consistency (no look-ahead)."""
    import numpy as np
    from src.bpa_engine import compute_atr, detect_causal_swings, detect_horizontal_key_levels

    # Construct 100 bars with a textbook S/R flip right around price 182.0:
    # 0..29: TR under resistance 182 (touches at ~182 on bars 8, 22; lows ~172)
    # 30..33: bull breakout above 182 to 192
    # 34..69: stays above 182, pulls back to test support 182 twice (bars 46, 62), rallies to 194
    # 70..89: breaks back down below 182, bounces to test resistance 182 at bar 80, closes near 175
    anchors = [
        (0, 174.0), (8, 181.8), (15, 173.0), (22, 182.1), (28, 175.0),
        (35, 191.5), (46, 182.2), (55, 193.0), (62, 181.9), (68, 190.0),
        (74, 177.0), (80, 182.0), (88, 174.5), (99, 175.5),
    ]
    xs_a = [a[0] for a in anchors]
    ys_a = [a[1] for a in anchors]
    closes = np.interp(np.arange(100, dtype=float), xs_a, ys_a)
    opens = np.concatenate([[closes[0]], closes[:-1]])
    highs = np.maximum(opens, closes) + 1.0
    lows = np.minimum(opens, closes) - 1.0
    # Pin exact clean test highs/lows at 182.0
    highs[8], closes[8] = 182.1, 180.5
    highs[22], closes[22] = 182.2, 180.4
    lows[46], closes[46] = 181.9, 183.6
    lows[62], closes[62] = 182.0, 183.8
    highs[80], closes[80] = 182.1, 180.2

    df = pd.DataFrame({"open": opens, "high": highs, "low": lows, "close": closes, "volume": 1000.0})
    atr = compute_atr(df, 20)
    swings = detect_causal_swings(df, atr, 1.7, "MESO")
    kls = detect_horizontal_key_levels(df, atr, swings, segments=[], max_levels=2, include_idle=True)
    assert kls, "Expected at least 1 horizontal key level around 182.0"
    hit_182 = [kl for kl in kls if abs(kl.price - 182.0) <= 1.8]
    assert hit_182, f"Expected S/R flip Key Level near 182.0, got {kls}"
    assert hit_182[0].is_sr_flip is True
    assert hit_182[0].flip_verified is True
    assert hit_182[0].state == "IDLE"
    assert hit_182[0].touch_count >= 3
    assert hit_182[0].origin_bar_idx <= 25
    # Verify causal prefix: before bar 46 (when only 2 resistance touches occurred), no SR_FLIP at 182 existed yet
    df_pre = df.iloc[:30].reset_index(drop=True)
    atr_pre = compute_atr(df_pre, 20)
    sw_pre = detect_causal_swings(df_pre, atr_pre, 1.7, "MESO")
    kls_pre = detect_horizontal_key_levels(df_pre, atr_pre, sw_pre, segments=[], max_levels=2, include_idle=True)
    assert not any(kl.is_sr_flip and abs(kl.price - 182.0) <= 1.5 for kl in kls_pre)


def test_gap_pullback_releases_to_tr_after_18_bar_sideways_consolidation() -> None:
    """After a giant upward gap out of a bottom TR, a 26-bar horizontal consolidation around EMA20
    MUST release GAP_PULLBACK_BULL and classify honestly as TRADING_RANGE."""
    import numpy as np

    # Bars 0..49: bear drift 144 -> 125; Bars 50..69: bottom TR [126, 131];
    # Bar 70: giant +3.5 ATR gap up to 139, followed by 26-bar sideways TR [133, 143]
    c_dn = np.linspace(144.0, 126.0, 50) + 1.2 * np.sin(np.arange(50) * 0.7)
    c_bot = 128.5 + 1.8 * np.sin(2.0 * np.pi * np.arange(20) / 8.0)
    c_top = 138.0 + 4.2 * np.sin(2.0 * np.pi * np.arange(26) / 9.0)
    closes = np.concatenate([c_dn, c_bot, c_top])
    opens = np.concatenate([[closes[0]], closes[:-1]])
    opens[70] = 138.5  # True upward shock gap from bar 69 (~128.5)
    highs = np.maximum(opens, closes) + 1.1
    lows = np.minimum(opens, closes) - 1.1
    lows[70] = 137.5
    df_1w, df_1d = _make_synthetic_ohlc(opens, highs, lows, closes)
    snap = analyze_bpa_structure(df_1w, df_1d, "SYN_GAP_TO_TR", htf_timeframe="1W", ltf_timeframe="1D")
    assert snap.ltf_market_cycle == "TRADING_RANGE", f"Expected post-gap 26-bar consolidation to release to TRADING_RANGE, got {snap.ltf_market_cycle}"
    assert snap.cycle_uncertain is False, "Stability consensus must not cross backwards over shock gap into lower shelf"
    assert snap.segments and snap.segments[-1].local_regime != "GAP_PULLBACK_BULL"
    assert not any(
        ov.kind in ("CONTRACTING_TRIANGLE", "EXPANDING_TRIANGLE") and ov.start_idx < 70
        for ov in snap.structural_overlays
    ), f"Triangle must not bridge backwards across bar #70 shock gap: {snap.structural_overlays}"


def test_single_rail_swing_trendline_emits_when_opposite_rail_missing() -> None:
    """When causal LH->LH descending swing resistance exists over a flat horizontal floor (so no valid
    2-rail converging triangle can form), Layer-1 emits a single-rail SWING_TRENDLINE and keeps it out of AI prompt."""
    import numpy as np

    # 55-bar base TR [90, 110] followed by 28-bar descending resistance (110 -> 105 -> 101) over a FLAT floor at 92
    xs0 = np.arange(55, dtype=float)
    c0 = 100.0 + 7.5 * np.sin(2.0 * np.pi * xs0 / 11.0)
    anchors = [
        (0, 108.5), (5, 92.5), (12, 105.0), (17, 92.3), (23, 101.8), (27, 95.5),
    ]
    c1 = np.interp(np.arange(28, dtype=float), [a[0] for a in anchors], [a[1] for a in anchors])
    closes = np.concatenate([c0, c1])
    opens = np.concatenate([[closes[0]], closes[:-1]])
    highs = np.maximum(opens, closes) + 1.0
    lows = np.minimum(opens, closes) - 1.0
    # Enforce exact flat lows (~91.5) so lower rail is horizontal (cannot form contracting triangle),
    # while upper pivots descend cleanly: 109.5 -> 106.0 -> 102.8
    highs[55], lows[60], highs[67], lows[72], highs[78] = 109.5, 91.5, 106.0, 91.5, 102.8
    df_1w, df_1d = _make_synthetic_ohlc(opens, highs, lows, closes)
    snap = analyze_bpa_structure(df_1w, df_1d, "SYN_SINGLE_TL", htf_timeframe="1W", ltf_timeframe="1D")
    single_tls = [ov for ov in snap.structural_overlays if ov.kind == "SWING_TRENDLINE"]
    assert single_tls, f"Expected single-rail SWING_TRENDLINE fallback, got overlays={snap.structural_overlays}"
    assert single_tls[0].rail_side == "UPPER"
    # P0 AI isolation invariant: structural_overlays (including SWING_TRENDLINE) and unverified legacy
    # horizontal_key_levels MUST NEVER leak into compact prompt dict
    compact = snap.to_compact_prompt_dict()
    assert "structural_overlays" not in compact
    assert "horizontal_key_levels" not in compact
    assert "趋势线" not in str(compact)


def test_causal_frozen_tr_persists_day4_to_day8_and_handles_direct_opposite_pierce_and_new_tr() -> None:
    """Stage 1 regression:
    1) Day 4..8 consecutive breakout bars MUST keep original TR frozen (~248.18..264.82) with BREAKOUT_CONFIRMED
       even after cycle transitions to TIGHT/BROAD_BULL_CHANNEL (no dependence on segments[-2]).
    2) Direct opposite-side piercing from UP breakout straight below TR low MUST immediately flip to DOWN
       (never stuck in UP).
    3) Establishing a new high-level horizontal TR (45 bars) MUST cleanly unfreeze onto the new TR."""
    import numpy as np

    xs = np.arange(60, dtype=float)
    c_tr = 256.4 + 6.8 * np.sin(2.0 * np.pi * xs / 12.0)
    o_tr = np.concatenate([[256.4], c_tr[:-1]])
    h_tr = np.minimum(264.8, np.maximum(o_tr, c_tr) + 1.5)
    l_tr = np.maximum(248.0, np.minimum(o_tr, c_tr) - 1.5)

    def _run_with_tail(tail: list[tuple[float, float, float, float]]):
        o = np.concatenate([o_tr, [b[0] for b in tail]])
        h = np.concatenate([h_tr, [b[1] for b in tail]])
        l = np.concatenate([l_tr, [b[2] for b in tail]])
        c = np.concatenate([c_tr, [b[3] for b in tail]])
        df_1w, df_1d = _make_synthetic_ohlc(o, h, l, c)
        return analyze_bpa_structure(df_1w, df_1d, "SYN_STAGE1_BO", htf_timeframe="1W", ltf_timeframe="1D")

    # 1) Day 4, 5, 6, 8 steady breakout continuation (transitions from TR -> SPIKE -> TIGHT/BROAD channel)
    bo_seq = [
        (263.5, 270.6, 263.0, 270.0),  # Day 1
        (270.0, 273.8, 269.4, 273.0),  # Day 2
        (273.0, 276.5, 272.5, 276.0),  # Day 3
        (276.0, 279.0, 275.2, 278.4),  # Day 4 (previously unfroze!)
        (278.4, 281.5, 277.6, 280.8),  # Day 5
        (280.8, 283.6, 279.5, 282.5),  # Day 6
        (282.5, 285.0, 280.8, 284.2),  # Day 7
        (284.2, 287.2, 283.0, 286.4),  # Day 8
    ]
    for day_k in (4, 5, 6, 8):
        s_k = _run_with_tail(bo_seq[:day_k])
        assert s_k.range_high <= 265.2, f"Day-{day_k} ({s_k.ltf_market_cycle}) unfroze range_high={s_k.range_high}"
        assert s_k.range_low >= 247.8, f"Day-{day_k} shifted range_low={s_k.range_low}"
        assert s_k.tr_breakout_state == "BREAKOUT_CONFIRMED", f"Day-{day_k} lost BREAKOUT_CONFIRMED: {s_k.tr_breakout_state}"
        assert s_k.tr_breakout_direction == "UP"
        assert s_k.range_position_pct > 1.5, f"Day-{day_k} range_pos clipped: {s_k.range_position_pct}"

    # 2) Direct opposite-side crash: Day 1..3 UP breakout -> Day 4 slams straight below 248.0 to close 241.0!
    crash_d4 = bo_seq[:3] + [(275.5, 276.0, 240.0, 241.0)]
    s_flip1 = _run_with_tail(crash_d4)
    assert s_flip1.tr_breakout_direction == "DOWN", f"Direct opposite pierce stayed stuck in {s_flip1.tr_breakout_direction}"
    assert s_flip1.tr_breakout_state == "BO_ATTEMPT"
    assert s_flip1.range_position_pct < 0.0

    # Follow-through bear close at 237.0 -> BREAKOUT_CONFIRMED DOWN
    crash_d5 = crash_d4 + [(241.0, 242.0, 236.0, 237.0)]
    s_flip2 = _run_with_tail(crash_d5)
    assert s_flip2.tr_breakout_direction == "DOWN"
    assert s_flip2.tr_breakout_state == "BREAKOUT_CONFIRMED"
    assert s_flip2.range_position_pct < -0.5

    # 3) 5-bar failed breakout snapping back to 255 -> MUST retain original TR [248.1..264.8], range_pos ~0.41 (midline)!
    snap5_tail = [
        (263.5, 270.6, 263.0, 270.0),
        (270.0, 273.8, 269.4, 273.0),
        (273.0, 276.5, 272.5, 276.0),
        (276.0, 277.5, 274.5, 275.5),
        (275.5, 277.0, 272.0, 273.0),
        (273.0, 273.5, 254.0, 255.0),
    ]
    s_snap5 = _run_with_tail(snap5_tail)
    assert s_snap5.range_high <= 265.2, f"5-bar snap-back inflated range_high={s_snap5.range_high}"
    assert s_snap5.range_low >= 247.8
    assert 0.36 <= s_snap5.range_position_pct <= 0.48, f"Expected midline range_pos ~0.41, got {s_snap5.range_position_pct}"
    assert s_snap5.tr_breakout_state in ("INSIDE", "TEST")

    # Follow-up quiet bar inside [254..258] after 5-bar snap-back -> still retains original TR, state=INSIDE
    s_snap5_next = _run_with_tail(snap5_tail + [(255.0, 258.0, 254.0, 256.5)])
    assert s_snap5_next.range_high <= 265.2
    assert s_snap5_next.tr_breakout_state == "INSIDE"
    assert 0.44 <= s_snap5_next.range_position_pct <= 0.56

    # 4) Day 19 vs Day 22 / Day 30 continuous rally:
    #    - Day 19 (<= tr_freeze_max_bars=20): STILL frozen with has_valid_tr_range=True & BREAKOUT_CONFIRMED
    #    - Day 22 & Day 30 (> 20): graduated to mature trend -> has_valid_tr_range=False, NO phantom range in AI prompt!
    rally30 = []
    px = 268.0
    for k in range(30):
        o_k = px
        c_k = px + 2.2
        rally30.append((o_k, c_k + 0.8, o_k - 0.6, c_k))
        px = c_k
    s_d19 = _run_with_tail(rally30[:19])
    assert s_d19.has_valid_tr_range is True
    assert s_d19.range_high <= 265.2
    assert s_d19.tr_breakout_state == "BREAKOUT_CONFIRMED"

    for day_exp in (22, 30):
        s_exp = _run_with_tail(rally30[:day_exp])
        assert s_exp.has_valid_tr_range is False, f"Day-{day_exp} expired trend must set has_valid_tr_range=False"
        assert s_exp.tr_breakout_state == "INSIDE", f"Day-{day_exp} trend failed to expire TR freeze: {s_exp.tr_breakout_state}"
        assert s_exp.tr_breakout_direction == "NONE"
        rc_exp = s_exp.to_compact_prompt_dict()["range_context"]
        assert rc_exp["has_valid_tr_range"] is False
        assert "range_high" not in rc_exp and "range_position_pct" not in rc_exp

    # 5) New high-level TR (45 bars oscillating 282..298) -> MUST unfreeze cleanly onto new TR
    xs_hi = np.arange(45, dtype=float)
    c_hi = 290.0 + 6.5 * np.sin(2.0 * np.pi * xs_hi / 11.0)
    o_hi = np.concatenate([[286.4], c_hi[:-1]])
    h_hi = np.minimum(298.0, np.maximum(o_hi, c_hi) + 1.4)
    l_hi = np.maximum(282.0, np.minimum(o_hi, c_hi) - 1.4)
    new_tr_tail = bo_seq[:5] + list(zip(o_hi, h_hi, l_hi, c_hi))
    s_new_tr = _run_with_tail(new_tr_tail)
    assert s_new_tr.ltf_market_cycle == "TRADING_RANGE"
    assert s_new_tr.has_valid_tr_range is True
    assert s_new_tr.range_low >= 280.0, f"Expected unfreeze onto new high TR (~282..298), still stuck at {s_new_tr.range_low}"
    assert s_new_tr.range_high >= 295.0
    assert s_new_tr.tr_breakout_state in ("INSIDE", "TEST")


def test_validator_code_46_02_uses_channel_own_height_not_old_frozen_tr() -> None:
    """CODE-46-02 in BROAD_BULL_CHANNEL must evaluate against the active channel's OWN height:
    - Healthy 50% pullback inside a post-TR Broad Bull Channel MUST pass even when range_pos > 1.0 vs old TR;
    - Late-trend chase at the top (>0.88) of the Broad Bull Channel itself MUST still be blocked;
    - After freeze expiry (has_valid_tr_range=False), TR_2ND_LEG_TRAP MUST skip even if raw range_pos=0.99,
      delegating chase protection cleanly to CODE-46-02."""
    from pathlib import Path

    from src.market_data import generate_poc1_golden_cases
    from src.schemas import PurePASetup
    from src.validator import AlBrooksHardValidator, load_valid_rule_ids

    validator = AlBrooksHardValidator(valid_rule_ids=load_valid_rule_ids(Path("rules/al_brooks_core.md")))
    cases = {m.case_id: (m, htf, ltf) for m, htf, ltf in generate_poc1_golden_cases()}
    _, htf, ltf = cases["case_04_head_and_shoulders_mtr_top"]
    base_snap = analyze_bpa_structure(htf, ltf, "SYN_CODE4602")

    ch_broad = base_snap.active_channel.model_copy(
        update={
            "classification": "BROAD_BULL_CHANNEL",
            "lower_end": 266.0,
            "upper_end": 286.0,
        }
    )
    # 1) Pullback to 275.0 (channel_pos = 0.45), even though range_pos vs old frozen TR [248..264.8] is 1.61 > 0.88!
    snap_pb = base_snap.model_copy(
        update={
            "ltf_market_cycle": "BROAD_BULL_CHANNEL",
            "cycle_uncertain": False,
            "active_channel": ch_broad,
            "range_low": 248.0,
            "range_high": 264.8,
            "current_price": 275.0,
            "range_position_pct": 1.607,
            "tr_breakout_state": "BREAKOUT_CONFIRMED",
            "tr_breakout_direction": "UP",
            "has_valid_tr_range": True,
            "active_flags": [],
        }
    )
    setup_pb = PurePASetup(
        has_valid_setup=True,
        direction="LONG",
        setup_name="Broad Bull Channel H2 Pullback",
        market_cycle_assessment="BROAD_BULL_CHANNEL",
        always_in_assessment="ALWAYS_IN_LONG",
        entry_type="STOP",
        entry_price=275.4,
        stop_loss=268.0,
        take_profit_1=292.0,
        matched_rule_ids=["BPA-MC-001", "BPA-ENT-001", "BPA-EXT-001", "BPA-EXT-002"],
        invalidation_condition="Close below channel lower rail 266.0",
        rationale_zh="宽通道 50% 回踩做多",
        confidence=0.70,
    )
    res_pb = validator.validate(setup_pb, snap_pb)
    assert "CODE-46-02" not in {iss.rule_id for iss in res_pb.issues}, f"Healthy channel pullback falsely hit CODE-46-02: {res_pb.issues}"

    # 2) Chasing the very top of the SAME Broad Bull Channel (current_price = 285.0 -> channel_pos = 0.95 > 0.88)
    snap_chase = snap_pb.model_copy(update={"current_price": 285.0, "range_position_pct": 2.20})
    setup_chase = setup_pb.model_copy(update={"entry_price": 285.4, "stop_loss": 277.0, "take_profit_1": 304.0})
    res_chase = validator.validate(setup_chase, snap_chase)
    assert "CODE-46-02" in {iss.rule_id for iss in res_chase.issues}, f"Late-trend Broad Bull top chase must still trigger CODE-46-02: {res_chase.issues}"

    # 3) Expired freeze (Day 22+, has_valid_tr_range=False) with raw range_pos=0.99 & TR_2ND_LEG_TRAP flag:
    #    TR_2ND_LEG_TRAP (BPA-NEV-007) MUST skip; healthy pullback (channel_pos=0.45) passes; top chase still caught by CODE-46-02!
    snap_exp_pb = snap_pb.model_copy(
        update={
            "has_valid_tr_range": False,
            "tr_breakout_state": "INSIDE",
            "tr_breakout_direction": "NONE",
            "range_low": 248.18,
            "range_high": 312.50,
            "range_position_pct": 0.99,
            "active_flags": ["TR_2ND_LEG_TRAP"],
        }
    )
    res_exp_pb = validator.validate(setup_pb, snap_exp_pb)
    exp_pb_rules = {iss.rule_id for iss in res_exp_pb.issues}
    assert "BPA-NEV-007" not in exp_pb_rules, f"TR_2ND_LEG_TRAP must skip when has_valid_tr_range=False: {res_exp_pb.issues}"
    assert "CODE-46-02" not in exp_pb_rules

    snap_exp_chase = snap_exp_pb.model_copy(update={"current_price": 285.0})
    res_exp_chase = validator.validate(setup_chase, snap_exp_chase)
    exp_chase_rules = {iss.rule_id for iss in res_exp_chase.issues}
    assert "BPA-NEV-007" not in exp_chase_rules
    assert "CODE-46-02" in exp_chase_rules, f"Expired-freeze Broad Bull top chase must still be blocked by CODE-46-02: {res_exp_chase.issues}"


def test_stage2_key_level_rejects_weak_grazes_without_atr_reaction() -> None:
    """Stage 2 Spec §1.2: Price hovering/grazing a line without >= 1.0 ATR reversal within 5 bars
    MUST NOT qualify as a verified HorizontalKeyLevel."""
    import numpy as np
    from src.bpa_engine import compute_atr, detect_causal_swings, detect_horizontal_key_levels

    # 65 bars grazing 100.0 with max high-low excursion ~2.0 (< 0.55 * ATR=4.0), so zero tests reach >= 1.0 ATR reaction!
    xs_g = np.arange(65, dtype=float)
    c_g = 100.0 + 0.55 * np.sin(xs_g * 0.9)
    o_g = np.concatenate([[100.0], c_g[:-1]])
    h_g = np.maximum(o_g, c_g) + 0.45
    l_g = np.minimum(o_g, c_g) - 0.45
    df = pd.DataFrame({"open": o_g, "high": h_g, "low": l_g, "close": c_g, "volume": 1000.0})
    atr_const = pd.Series(np.full(len(df), 4.0))
    swings = detect_causal_swings(df, atr_const, 1.7, "MESO")
    kls = detect_horizontal_key_levels(df, atr_const, swings, segments=[], max_levels=2, include_idle=True)
    assert kls == [], f"Expected zero key levels on weak <1.0 ATR grazes, got {kls}"


def test_stage2_key_level_five_states_3step_flip_midline_filter_and_ai_exclusion() -> None:
    """Stage 2 Spec §1.1-1.5 comprehensive verification:
    1) Strict 3-step S&R flip (confirmed R reaction -> UP close break -> B0 bull signal-bar retest) -> REACTED + flip_verified + with_trend;
    2) All 5 mutually exclusive states (BROKEN, REACTED, TOUCHING, APPROACHING, IDLE), with IDLE hidden unless include_idle=True;
    3) B-1 strong breakout bar does NOT falsely trigger TOUCHING/REACTED on a non-touching B0 continuation bar (stays BROKEN);
    4) Active TR 38%-62% midline hard exclusion blocks midline levels;
    5) horizontal_key_levels remains strictly excluded from BPAStructureSnapshot.to_compact_prompt_dict()."""
    import numpy as np
    from src.bpa_engine import compute_atr, detect_causal_swings, detect_horizontal_key_levels

    anchors = [
        (0, 113.0), (12, 119.8), (19, 112.0), (28, 120.0), (35, 112.5),
        (41, 119.2), (43, 124.0), (48, 128.5),
    ]
    closes_base = np.interp(np.arange(49, dtype=float), [a[0] for a in anchors], [a[1] for a in anchors])
    opens_base = np.concatenate([[113.0], closes_base[:-1]])
    highs_base = np.maximum(opens_base, closes_base) + 0.9
    lows_base = np.minimum(opens_base, closes_base) - 0.9
    highs_base[12], closes_base[12] = 120.1, 118.6
    highs_base[28], closes_base[28] = 120.0, 118.4
    opens_base[42], highs_base[42], lows_base[42], closes_base[42] = 119.2, 123.4, 119.0, 123.0
    opens_base[43], highs_base[43], lows_base[43], closes_base[43] = 123.0, 125.0, 122.4, 124.5

    def _run_tail(
        extra_bars: list[tuple[float, float, float, float]],
        *,
        cycle: str = "BROAD_BULL_CHANNEL",
        active_tr: tuple[float, float] | None = None,
        include_idle: bool = False,
    ):
        o = np.concatenate([opens_base, [b[0] for b in extra_bars]])
        h = np.concatenate([highs_base, [b[1] for b in extra_bars]])
        l = np.concatenate([lows_base, [b[2] for b in extra_bars]])
        c = np.concatenate([closes_base, [b[3] for b in extra_bars]])
        df = pd.DataFrame({"open": o, "high": h, "low": l, "close": c, "volume": 1000.0})
        atr = compute_atr(df, 20)
        sw = detect_causal_swings(df, atr, 1.7, "MESO")
        lo_tr, hi_tr = active_tr if active_tr is not None else (None, None)
        return detect_horizontal_key_levels(
            df,
            atr,
            sw,
            segments=[],
            effective_cycle=cycle,  # type: ignore[arg-type]
            active_tr_low=lo_tr,
            active_tr_high=hi_tr,
            max_levels=2,
            include_idle=include_idle,
        )

    # State 1: BROKEN right after bar 42 UP break + non-touching B0 continuation bar (guard against B-1 break leak!)
    df_brk = pd.DataFrame(
        {
            "open": np.append(opens_base[:43], 123.1),
            "high": np.append(highs_base[:43], 125.5),
            "low": np.append(lows_base[:43], 122.9),
            "close": np.append(closes_base[:43], 125.1),
            "volume": 1000.0,
        }
    )
    atr_brk = compute_atr(df_brk, 20)
    sw_brk = detect_causal_swings(df_brk, atr_brk, 1.7, "MESO")
    kls_brk = detect_horizontal_key_levels(df_brk, atr_brk, sw_brk, segments=[], max_levels=2, include_idle=True)
    lvl_brk = [k for k in kls_brk if abs(k.price - 120.0) <= 1.2]
    assert lvl_brk and lvl_brk[0].state == "BROKEN", f"Expected BROKEN without B-1 leak, got {kls_brk}"
    assert lvl_brk[0].flip_verified is False, "Flip must NOT verify before opposite-side retest!"
    assert lvl_brk[0].break_bar_idx == 42

    # State 2: REACTED with strict 3-step flip on B0 bull rejection bar at 120.0
    kls_react = _run_tail(
        [
            (128.0, 128.4, 124.8, 125.2),
            (125.0, 125.4, 121.8, 122.4),
            (121.6, 123.6, 119.9, 123.2),
        ],
        cycle="BROAD_BULL_CHANNEL",
    )
    lvl_react = [k for k in kls_react if abs(k.price - 120.0) <= 1.2]
    assert lvl_react, f"Expected REACTED 3-step flip at 120.0, got {kls_react}"
    assert lvl_react[0].state == "REACTED"
    assert lvl_react[0].flip_verified is True
    assert lvl_react[0].reaction_direction == "BULL_REACTION"
    assert lvl_react[0].with_trend is True

    # State 3: TOUCHING (neutral 0.50 close_pos doji touching ~120.8 without directional signal-bar close)
    kls_touch = _run_tail(
        [
            (128.0, 128.4, 124.8, 125.2),
            (125.0, 125.4, 121.8, 122.4),
            (120.8, 121.4, 120.2, 120.8),
        ]
    )
    lvl_touch = [k for k in kls_touch if abs(k.price - 120.0) <= 1.2]
    assert lvl_touch and lvl_touch[0].state == "TOUCHING", f"Expected TOUCHING at 120.0, got {kls_touch}"
    assert lvl_touch[0].reaction_direction == "NONE"

    # State 4 & 5: After confirmed S retest reaction -> IDLE when far away, APPROACHING when within 0.75 ATR
    retest_and_rally = [
        (128.0, 128.4, 124.8, 125.2),
        (125.0, 125.4, 121.8, 122.4),
        (121.6, 123.6, 119.9, 123.2),
        (123.2, 126.4, 123.0, 125.8),
        (125.8, 127.8, 125.2, 127.2),
        (127.2, 128.5, 126.8, 128.0),
    ]
    kls_idle_hidden = _run_tail(retest_and_rally, include_idle=False)
    assert not any(abs(k.price - 120.0) <= 1.2 for k in kls_idle_hidden), "IDLE level must be omitted when include_idle=False"
    kls_idle_shown = _run_tail(retest_and_rally, include_idle=True)
    lvl_idle = [k for k in kls_idle_shown if abs(k.price - 120.0) <= 1.2]
    assert lvl_idle and lvl_idle[0].state == "IDLE", f"Expected IDLE when include_idle=True, got {kls_idle_shown}"
    assert lvl_idle[0].flip_verified is True

    kls_appr = _run_tail(
        retest_and_rally
        + [
            (127.5, 127.8, 124.2, 124.6),
            (124.5, 124.8, 122.6, 122.9),
            (122.8, 123.0, 122.2, 122.4),
        ],
        include_idle=False,
    )
    lvl_appr = [k for k in kls_appr if abs(k.price - 120.0) <= 1.2]
    assert lvl_appr and lvl_appr[0].state == "APPROACHING", f"Expected APPROACHING near 120.0, got {kls_appr}"

    # Deterministic Pre-Filter #1: Active TR [110.0, 130.0] midline band [117.6, 122.4] excludes 120.0
    kls_mid_excl = _run_tail(
        [
            (128.0, 128.4, 124.8, 125.2),
            (125.0, 125.4, 121.8, 122.4),
            (121.6, 123.6, 119.9, 123.2),
        ],
        cycle="TRADING_RANGE",
        active_tr=(110.0, 130.0),
        include_idle=True,
    )
    assert not any(abs(k.price - 120.0) <= 1.2 for k in kls_mid_excl), f"TR midline level 120.0 must be excluded: {kls_mid_excl}"

    # AI Fail-Closed Gate: full analyze_bpa_structure MUST still exclude horizontal_key_levels from AI prompt dict!
    o_full = np.concatenate([opens_base, [128.0, 125.0, 121.6]])
    h_full = np.concatenate([highs_base, [128.4, 125.4, 123.6]])
    l_full = np.concatenate([lows_base, [124.8, 121.8, 119.9]])
    c_full = np.concatenate([closes_base, [125.2, 122.4, 123.2]])
    df_1w, df_1d = _make_synthetic_ohlc(o_full, h_full, l_full, c_full)
    snap_full = analyze_bpa_structure(df_1w, df_1d, "SYN_STAGE2_KL", htf_timeframe="1W", ltf_timeframe="1D")
    assert "horizontal_key_levels" not in snap_full.to_compact_prompt_dict()


def test_measured_move_three_point_anchors_equidistant_and_prompt_excluded() -> None:
    """Every populated MeasuredMoveLevel (0=base_price, 0.5=mid_price, 1=price) must satisfy exact equidistant
    geometry and remain excluded from to_compact_prompt_dict() so AI prompt tokens stay unchanged."""
    from pathlib import Path
    import numpy as np

    # 1) Synthetic TR (248..265) + 2-bar confirmed upward breakout -> triggers PRIOR_TR_BREAKOUT_MM + MM_RANGE_UP/DOWN
    xs = np.arange(70, dtype=float)
    base_c = 256.5 + 6.5 * np.sin(xs * 0.48)
    base_o = np.concatenate([[256.5], base_c[:-1]])
    base_h = np.maximum(base_o, base_c) + 1.8
    base_l = np.minimum(base_o, base_c) - 1.8
    o = np.concatenate([base_o, [264.0, 270.0]])
    h = np.concatenate([base_h, [271.2, 276.5]])
    l = np.concatenate([base_l, [263.5, 269.2]])
    c = np.concatenate([base_c, [270.4, 275.5]])
    df_1w, df_1d = _make_synthetic_ohlc(o, h, l, c)
    snap = analyze_bpa_structure(df_1w, df_1d, "SYN_MM_3PT", htf_timeframe="1W", ltf_timeframe="1D")

    mms_with_3pt = [m for m in snap.measured_moves if m.base_price is not None and m.mid_price is not None]
    assert len(mms_with_3pt) >= 2, f"Expected >=2 MMs with 0/0.5/1 anchors, got {snap.measured_moves}"
    for m in mms_with_3pt:
        leg_a = m.mid_price - m.base_price
        leg_b = m.price - m.mid_price
        assert abs(leg_a - leg_b) < 1e-2, f"Non-equidistant MM {m.basis}: 0={m.base_price}, 0.5={m.mid_price}, 1={m.price}"

    # Verify AI prompt compact dict excludes base_price & mid_price
    prompt_dict = snap.to_compact_prompt_dict()
    assert prompt_dict.get("measured_moves"), f"Expected non-empty measured_moves in prompt_dict: {prompt_dict.keys()}"
    for pm in prompt_dict["measured_moves"]:
        assert "base_price" not in pm, f"base_price leaked into AI prompt dict: {pm}"
        assert "mid_price" not in pm, f"mid_price leaked into AI prompt dict: {pm}"

    # 2) Also verify GAP_BREAKOUT_MM on Set A NVDA A10 if present in repo
    nvda_p = Path(__file__).resolve().parents[1] / "data/holdout_v2/set_a_data/A10_NVDA_1D_2023-06-15.parquet"
    if nvda_p.exists():
        df_nv = pd.read_parquet(nvda_p)
        df_nv.columns = [col.lower() for col in df_nv.columns]
        snap_nv = analyze_bpa_structure(df_nv, df_nv, "NVDA", htf_timeframe="1W", ltf_timeframe="1D")
        gap_mms = [m for m in snap_nv.measured_moves if m.basis == "GAP_BREAKOUT_MM"]
        assert gap_mms and gap_mms[0].base_price is not None and gap_mms[0].mid_price is not None
        g0 = gap_mms[0]
        assert abs((g0.price - g0.mid_price) - (g0.mid_price - g0.base_price)) < 1e-2
        assert all(m.price > 0.0 for m in snap_nv.measured_moves), f"Non-positive MM price leaked: {snap_nv.measured_moves}"
        assert not any(m.basis.startswith("Trading range height") for m in snap_nv.measured_moves)


def test_nested_tr_overlay_stays_causally_frozen_on_trailing_breakout() -> None:
    """Nested TRADING_RANGE overlay (_eval_horizontal_core_tr) must use causal frozen TR bounds so a trailing
    downward breakout bar breaks cleanly OUTSIDE the gray TR box instead of stretching its bottom edge down."""
    from pathlib import Path
    import numpy as np

    # 1) Synthetic Bear Channel (200 -> 172 over 45 bars) -> Nested TR (168..178 over 35 bars) -> Breakout bar (low=163.0, close=164.0)
    n_bear = 45
    bear_c = np.linspace(200.0, 173.0, n_bear) + 1.4 * np.sin(np.arange(n_bear) * 0.7)
    bear_o = np.concatenate([[201.0], bear_c[:-1]])
    bear_h = np.maximum(bear_o, bear_c) + 1.2
    bear_l = np.minimum(bear_o, bear_c) - 1.2

    n_tr = 35
    tr_xs = np.arange(n_tr, dtype=float)
    tr_c = 173.0 + 3.6 * np.sin(tr_xs * 0.62)
    tr_o = np.concatenate([[173.0], tr_c[:-1]])
    tr_h = np.maximum(tr_o, tr_c) + 1.3
    tr_l = np.minimum(tr_o, tr_c) - 1.3

    o = np.concatenate([bear_o, tr_o, [168.5]])
    h = np.concatenate([bear_h, tr_h, [168.8]])
    l = np.concatenate([bear_l, tr_l, [162.8]])
    c = np.concatenate([bear_c, tr_c, [163.4]])
    df_1w, df_1d = _make_synthetic_ohlc(o, h, l, c)
    snap = analyze_bpa_structure(df_1w, df_1d, "SYN_NESTED_TR_BO", htf_timeframe="1W", ltf_timeframe="1D")
    nested_trs = [ov for ov in snap.structural_overlays if ov.kind == "TRADING_RANGE"]
    for ov in nested_trs:
        assert min(ov.lower_start, ov.lower_end) > 165.0, (
            f"Nested TR bottom stretched down to trailing breakout bar low (162.8): {ov}"
        )

    # 2) Real Set A AAPL A17 regression:
    #    - trailing 2024-04-19 bar (low=164.08, close=165.00) must break BELOW frozen nested TR box;
    #    - engine range_low/range_high & prior_tr MUST NOT be cropped to [168.27, 174.31] — must anchor on [167.11, 178.67];
    #    - engine measured_moves[0] == AI to_compact_prompt_dict()["measured_moves"][0] == 155.55 (CONFIRMED_PATTERN_MM),
    #      with zero competing Measuring Gap MM when a confirmed Double Top exists.
    aapl_p = Path(__file__).resolve().parents[1] / "data/holdout_v2/set_a_data/A17_AAPL_1D_2024-04-19.parquet"
    if aapl_p.exists():
        df_ap = pd.read_parquet(aapl_p)
        df_ap.columns = [col.lower() for col in df_ap.columns]
        snap_ap = analyze_bpa_structure(df_ap, df_ap, "AAPL", htf_timeframe="1W", ltf_timeframe="1D")
        ap_trs = [ov for ov in snap_ap.structural_overlays if ov.kind == "TRADING_RANGE"]
        assert ap_trs, "Expected nested TRADING_RANGE overlay on AAPL A17"
        assert min(ap_trs[0].lower_start, ap_trs[0].lower_end) >= 166.0, (
            f"AAPL A17 nested TR bottom should stay frozen near ~167.11, not stretched to 164.08: {ap_trs[0]}"
        )
        assert abs(snap_ap.range_low - 167.11) < 0.10, f"AAPL A17 range_low mis-cropped: {snap_ap.range_low}"
        assert abs(snap_ap.range_high - 178.67) < 0.10, f"AAPL A17 range_high mis-cropped: {snap_ap.range_high}"
        assert snap_ap.prior_tr_low is not None and abs(snap_ap.prior_tr_low - 167.11) < 0.10
        assert snap_ap.prior_tr_high is not None and abs(snap_ap.prior_tr_high - 178.67) < 0.10
        assert snap_ap.measured_moves, "Expected CONFIRMED_PATTERN_MM in AAPL A17 measured_moves"
        assert snap_ap.measured_moves[0].basis == "CONFIRMED_PATTERN_MM"
        assert abs(snap_ap.measured_moves[0].price - 155.55) < 0.05
        assert not any("Measuring Gap" in m.basis for m in snap_ap.measured_moves)
        ai_mms = snap_ap.to_compact_prompt_dict()["measured_moves"]
        assert ai_mms and ai_mms[0]["basis"] == "CONFIRMED_PATTERN_MM"
        assert abs(ai_mms[0]["price"] - 155.55) < 0.05


def test_stale_tr_retires_after_full_mm_excursion_and_cannot_resurrect() -> None:
    """A long-expired horizontal TR must retire once price travels >= 1.0x TR height away (1 full MM)
    or exceeds 2*tr_freeze_max_bars elapsed, so it can never resurrect 60+ bars later like a ghost box."""
    import numpy as np
    from src.bpa_engine import compute_atr, compute_ema, track_causal_tr_freeze

    # Bars 0..29: horizontal TR around 345..370 (height ~25)
    xs_tr = np.arange(30, dtype=float)
    c_tr = 357.5 + 9.5 * np.sin(xs_tr * 0.72)
    o_tr = np.concatenate([[357.5], c_tr[:-1]])
    h_tr = np.maximum(o_tr, c_tr) + 2.5
    l_tr = np.minimum(o_tr, c_tr) - 2.5

    # Bars 30..44: crash down by 65 points (~2.6x TR height!) to 280
    c_dn = np.linspace(340.0, 280.0, 15)
    o_dn = np.concatenate([[348.0], c_dn[:-1]])
    h_dn = np.maximum(o_dn, c_dn) + 3.0
    l_dn = np.minimum(o_dn, c_dn) - 3.0

    # Bars 45..74: rally back up through 350 and break above 380 (45 bars after old TR ended!)
    c_up = np.linspace(285.0, 390.0, 30)
    o_up = np.concatenate([[280.0], c_up[:-1]])
    h_up = np.maximum(o_up, c_up) + 3.0
    l_up = np.minimum(o_up, c_up) - 3.0

    df = pd.DataFrame(
        {
            "open": np.concatenate([o_tr, o_dn, o_up]),
            "high": np.concatenate([h_tr, h_dn, h_up]),
            "low": np.concatenate([l_tr, l_dn, l_up]),
            "close": np.concatenate([c_tr, c_dn, c_up]),
            "volume": 1000.0,
        }
    )
    res = track_causal_tr_freeze(df, compute_atr(df, 20), compute_ema(df["close"], 20))
    if res is not None:
        f_s, f_e, _, _, _, _ = res
        assert f_e > 35, f"Stale TR [0..29] should have retired after 2.6x crash + 45 bars, got {res}"


def test_pattern_vs_gap_mm_suppression_requires_active_same_direction() -> None:
    """A confirmed reversal pattern MM may suppress competing gap MMs ONLY when the pattern MM
    is still ACTIVE (unreached) AND in the SAME direction.
    1) Earlier BULLISH DB (ACTIVE) MUST NOT suppress a fresh BEARISH downward gap MM;
    2) Already-REACHED BULLISH DB MUST NOT suppress a fresh BULLISH gap MM;
    3) ACTIVE BEARISH DT MUST suppress a competing BEARISH Measuring Gap MM."""
    import numpy as np
    from src.bpa_engine import _finalize_measured_moves
    from src.schemas import MM_BASIS_CONFIRMED_PATTERN, MM_BASIS_GAP_BREAKOUT, MeasuredMoveLevel

    highs = np.full(40, 105.0, dtype=float)
    lows = np.full(40, 95.0, dtype=float)

    # Case 1: ACTIVE BULLISH DB (target 120) + fresh BEARISH breakdown gap (target 85) -> BOTH survive!
    bull_db_active = MeasuredMoveLevel(
        name="形态等距目标(DOUBLE_BOTTOM)",
        direction="BULLISH",
        price=120.0,
        basis=MM_BASIS_CONFIRMED_PATTERN,
        base_price=90.0,
        mid_price=105.0,
        origin_bar_idx=10,
    )
    bear_gap_active = MeasuredMoveLevel(
        name="跳空测量等距目标",
        direction="BEARISH",
        price=85.0,
        basis=MM_BASIS_GAP_BREAKOUT,
        base_price=105.0,
        mid_price=95.0,
        origin_bar_idx=38,
    )
    res1 = _finalize_measured_moves(
        [bull_db_active, bear_gap_active], highs=highs, lows=lows, current_price=96.0, atr_val=2.0
    )
    assert any(m.basis == MM_BASIS_GAP_BREAKOUT and m.direction == "BEARISH" and m.status == "ACTIVE" for m in res1), (
        f"Active bullish DB wrongly suppressed opposite-direction bearish gap MM: {res1}"
    )
    assert any(m.basis == MM_BASIS_CONFIRMED_PATTERN and m.direction == "BULLISH" for m in res1)

    # Case 2: Already-REACHED BULLISH DB (hit 121 on bar 20) + fresh BULLISH Measuring Gap (target 135) -> gap survives!
    highs_hit = highs.copy()
    highs_hit[20] = 121.0
    bull_gap_new = MeasuredMoveLevel(
        name="MM_BULL_MEASURING_GAP",
        direction="BULLISH",
        price=135.0,
        basis="CODE-11-02 Measuring Gap midpoint projection",
        base_price=105.0,
        mid_price=120.0,
        origin_bar_idx=38,
    )
    res2 = _finalize_measured_moves(
        [bull_db_active, bull_gap_new], highs=highs_hit, lows=lows, current_price=122.0, atr_val=2.0
    )
    assert res2[0].basis == "CODE-11-02 Measuring Gap midpoint projection" and res2[0].status == "ACTIVE", (
        f"Already-REACHED bull DB wrongly suppressed fresh bull gap MM: {res2}"
    )
    assert any(m.basis == MM_BASIS_CONFIRMED_PATTERN and m.status == "REACHED" for m in res2)

    # Case 3: ACTIVE BEARISH DT (target 80) + competing BEARISH Measuring Gap (target 81) -> gap suppressed!
    bear_dt_active = MeasuredMoveLevel(
        name="形态等距目标(DOUBLE_TOP)",
        direction="BEARISH",
        price=80.0,
        basis=MM_BASIS_CONFIRMED_PATTERN,
        base_price=110.0,
        mid_price=95.0,
        origin_bar_idx=35,
    )
    bear_meas_gap = MeasuredMoveLevel(
        name="MM_BEAR_MEASURING_GAP",
        direction="BEARISH",
        price=81.0,
        basis="CODE-11-02 Measuring Gap midpoint projection",
        base_price=110.0,
        mid_price=95.5,
        origin_bar_idx=38,
    )
    res3 = _finalize_measured_moves(
        [bear_dt_active, bear_meas_gap], highs=highs, lows=lows, current_price=92.0, atr_val=2.0
    )
    assert len(res3) == 1 and res3[0].basis == MM_BASIS_CONFIRMED_PATTERN and res3[0].price == 80.0


def test_hs_dual_measured_moves_tp1_tp2_and_atr_gate() -> None:
    """Confirmed H&S emits BOTH TP1 (RS->NL, 保守第一目标) and TP2 (H->NL, 形态目标)
    when |TP2 - TP1| >= 1.0 ATR; collapses to a single target when |TP2 - TP1| < 1.0 ATR
    or on Double Top / Double Bottom; and keeps Engine == AI prompt consistent."""
    from pathlib import Path
    import numpy as np
    import pandas as pd
    from src.bpa_engine import _build_confirmed_pattern_measured_moves, analyze_bpa_structure
    from src.schemas import (
        CandidatePattern,
        MM_BASIS_CONFIRMED_PATTERN,
        MM_BASIS_CONFIRMED_PATTERN_FULL,
    )

    closes = np.full(60, 185.0, dtype=float)
    closes[45:] = 178.0

    # 1) Synthetic H&S Top with |TP2 - TP1| = 6.89 >= 1.0 * ATR (2.5) -> BOTH TP1 and TP2 emitted
    hs_wide = CandidatePattern(
        pattern_type="HEAD_AND_SHOULDERS_TOP",
        scale="MACRO",
        direction_hint="BEARISH",
        lifecycle_status="CONFIRMED",
        span_bars=30,
        confidence_geom=0.85,
        neckline_price=181.165,
        measured_move_target=163.58,
        description="Synthetic H&S Top (wide H vs RS)",
        key_points=[
            (10, 188.84, "LS"),
            (15, 180.72, "N1"),
            (25, 198.75, "HEAD"),
            (35, 181.61, "N2"),
            (40, 191.86, "RS"),
        ],
    )
    mms_wide = _build_confirmed_pattern_measured_moves([hs_wide], closes=closes, atr_val=2.5)
    assert len(mms_wide) == 2
    assert mms_wide[0].basis == MM_BASIS_CONFIRMED_PATTERN
    assert "保守第一目标" in mms_wide[0].name
    assert abs(mms_wide[0].price - 170.47) < 0.05
    assert abs((mms_wide[0].base_price or 0.0) - 191.86) < 0.05
    assert mms_wide[1].basis == MM_BASIS_CONFIRMED_PATTERN_FULL
    assert "形态目标" in mms_wide[1].name
    assert abs(mms_wide[1].price - 163.58) < 0.05
    assert abs((mms_wide[1].base_price or 0.0) - 198.75) < 0.05

    # 2) Synthetic H&S Top with |TP2 - TP1| = 1.5 < 1.0 * ATR (2.5) -> SINGLE target only
    hs_narrow = CandidatePattern(
        pattern_type="HEAD_AND_SHOULDERS_TOP",
        scale="MACRO",
        direction_hint="BEARISH",
        lifecycle_status="CONFIRMED",
        span_bars=30,
        confidence_geom=0.85,
        neckline_price=181.0,
        measured_move_target=168.0,
        description="Synthetic H&S Top (narrow H vs RS < 1 ATR)",
        key_points=[
            (10, 191.0, "LS"),
            (15, 181.0, "N1"),
            (25, 194.0, "HEAD"),
            (35, 181.0, "N2"),
            (40, 192.5, "RS"),
        ],
    )
    mms_narrow = _build_confirmed_pattern_measured_moves([hs_narrow], closes=closes, atr_val=2.5)
    assert len(mms_narrow) == 1
    assert mms_narrow[0].basis == MM_BASIS_CONFIRMED_PATTERN
    assert abs(mms_narrow[0].price - 168.0) < 0.05

    # 3) Synthetic Double Top -> SINGLE target only even if DT1/DT2 differ by > 1 ATR
    dt_pat = CandidatePattern(
        pattern_type="DOUBLE_TOP",
        scale="MESO",
        direction_hint="BEARISH",
        lifecycle_status="CONFIRMED",
        span_bars=20,
        confidence_geom=0.85,
        neckline_price=167.11,
        measured_move_target=155.55,
        description="Synthetic Double Top",
        key_points=[(15, 178.67, "DT1"), (25, 167.11, "NECK"), (35, 175.00, "DT2")],
    )
    mms_dt = _build_confirmed_pattern_measured_moves([dt_pat], closes=closes, atr_val=2.5)
    assert len(mms_dt) == 1
    assert mms_dt[0].basis == MM_BASIS_CONFIRMED_PATTERN
    assert abs(mms_dt[0].price - 155.55) < 0.05

    # 4) Real IWM A19 (HST): BOTH TP1=170.47 and TP2=163.58 active in Engine + AI prompt
    root = Path(__file__).resolve().parents[1]
    iwm_path = root / "data/holdout_v2/set_a_data/A19_IWM_1D_2023-09-29.parquet"
    if iwm_path.exists():
        df_iwm = pd.read_parquet(iwm_path)
        df_iwm.columns = [c.lower() for c in df_iwm.columns]
        snap_iwm = analyze_bpa_structure(df_iwm, df_iwm, "IWM", htf_timeframe="1W", ltf_timeframe="1D")
        assert len(snap_iwm.measured_moves) >= 2
        assert snap_iwm.measured_moves[0].basis == MM_BASIS_CONFIRMED_PATTERN
        assert snap_iwm.measured_moves[0].status == "ACTIVE"
        assert "保守第一目标" in snap_iwm.measured_moves[0].name
        assert abs(snap_iwm.measured_moves[0].price - 170.47) < 0.05
        assert snap_iwm.measured_moves[1].basis == MM_BASIS_CONFIRMED_PATTERN_FULL
        assert snap_iwm.measured_moves[1].status == "ACTIVE"
        assert "形态目标" in snap_iwm.measured_moves[1].name
        assert abs(snap_iwm.measured_moves[1].price - 163.58) < 0.05
        ai_mms = snap_iwm.to_compact_prompt_dict()["measured_moves"]
        assert len(ai_mms) >= 2
        assert ai_mms[0]["basis"] == MM_BASIS_CONFIRMED_PATTERN and abs(ai_mms[0]["price"] - 170.47) < 0.05
        assert ai_mms[1]["basis"] == MM_BASIS_CONFIRMED_PATTERN_FULL and abs(ai_mms[1]["price"] - 163.58) < 0.05
        assert "base_price" not in ai_mms[0] and "mid_price" not in ai_mms[0]
        assert "base_price" not in ai_mms[1] and "mid_price" not in ai_mms[1]

    # 5) Real AMD A16 (HST): TP1=146.57 already REACHED, TP2=106.51 promoted to ACTIVE[0]
    amd_path = root / "data/holdout_v2/set_a_data/A16_AMD_1D_2024-04-26.parquet"
    if amd_path.exists():
        df_amd = pd.read_parquet(amd_path)
        df_amd.columns = [c.lower() for c in df_amd.columns]
        snap_amd = analyze_bpa_structure(df_amd, df_amd, "AMD", htf_timeframe="1W", ltf_timeframe="1D")
        assert snap_amd.measured_moves[0].basis == MM_BASIS_CONFIRMED_PATTERN_FULL
        assert snap_amd.measured_moves[0].status == "ACTIVE"
        assert abs(snap_amd.measured_moves[0].price - 106.51) < 0.1
        tp1_amd = next((m for m in snap_amd.measured_moves if m.basis == MM_BASIS_CONFIRMED_PATTERN), None)
        assert tp1_amd is not None and tp1_amd.status == "REACHED" and abs(tp1_amd.price - 146.57) < 0.1
        ai_amd = snap_amd.to_compact_prompt_dict()["measured_moves"]
        assert ai_amd and ai_amd[0]["basis"] == MM_BASIS_CONFIRMED_PATTERN_FULL


def test_pre_gap_tr_uses_causal_frozen_bounds_and_rejects_leading_climax() -> None:
    """Pre-Gap TR overlays MUST use causal frozen bounds so neither a leading climax spike
    nor a trailing pre-gap breakdown leg stretches the horizontal TR walls into empty air."""
    from pathlib import Path
    import numpy as np
    import pandas as pd
    from src.bpa_engine import analyze_bpa_structure

    # 1) Synthetic stress test:
    #    - bars 0..34: prior low/rally climax spiking to 136 then dropping into 100..112
    #    - bars 35..84: tight dense horizontal TR strictly in [100.0, 112.0] (multiple visits to 100 & 112)
    #    - bars 85..89: 5-bar bear breakdown down to 92.0 right BEFORE a giant gap down
    #    - bars 90..139: post-gap lower TR in [72.0, 84.0]
    rng = np.random.default_rng(20261228)
    rows: list[tuple[float, float, float, float]] = []
    # Pre-climax & climax (bars 0..34)
    for i in range(35):
        if i < 24:
            base = 96.0 + 0.3 * i
        elif i < 31:
            base = 104.0 + 4.0 * (i - 23)  # shoots up to ~132
        elif i == 31:
            base = 135.0
        else:
            base = 132.0 - 7.5 * (i - 31)  # crashes back toward 110
        o = base + (0.6 if i == 31 else -0.4)
        c = base - (3.0 if i >= 31 else -0.6)
        h = max(o, c) + (2.5 if i == 31 else 0.9)
        l = min(o, c) - 0.9
        rows.append((o, h, l, c))

    # Tight dense horizontal TR (bars 35..84): clean swings between 100.0 and 112.0 with realistic TR bar overlap
    wave_anchors = [108, 104, 100.5, 105, 111.5, 107, 102, 100.2, 106, 111.8, 107, 101, 100.5, 107, 111.6, 106, 101.2]
    for j in range(50):
        pos = j / 49.0 * (len(wave_anchors) - 1)
        idx0 = int(pos)
        idx1 = min(idx0 + 1, len(wave_anchors) - 1)
        frac = pos - idx0
        mid = wave_anchors[idx0] * (1.0 - frac) + wave_anchors[idx1] * frac
        o = mid + float(rng.uniform(-1.0, 1.0))
        c = mid + float(rng.uniform(-1.0, 1.0))
        h = min(112.0, max(o, c) + 1.8)
        l = max(100.0, min(o, c) - 1.8)
        rows.append((o, h, l, c))

    # 5-bar bear breakdown below 100.0 down to 91.5 right before gap down (bars 85..89)
    for target_c in [98.0, 96.0, 94.0, 92.2, 93.0]:
        o = target_c + 1.2
        c = target_c
        rows.append((o, o + 0.6, target_c - 0.8, c))

    # Giant earnings gap down at bar 90 -> post-gap TR in [72.0, 84.0] (bars 90..139)
    post_anchors = [78, 73, 79, 83.5, 76, 72.5, 80, 83.8, 75, 73, 81, 78]
    for j in range(50):
        pos = j / 49.0 * (len(post_anchors) - 1)
        idx0 = int(pos)
        idx1 = min(idx0 + 1, len(post_anchors) - 1)
        frac = pos - idx0
        mid = post_anchors[idx0] * (1.0 - frac) + post_anchors[idx1] * frac
        o = mid + float(rng.uniform(-0.9, 0.9))
        c = mid + float(rng.uniform(-0.9, 0.9))
        h = min(84.0, max(o, c) + 1.6)
        l = max(72.0, min(o, c) - 1.6)
        rows.append((o, h, l, c))

    idx_dt = pd.date_range("2025-06-01", periods=len(rows), freq="B", tz="UTC")
    df_syn = pd.DataFrame(rows, columns=["open", "high", "low", "close"], index=idx_dt)
    df_syn["volume"] = 1_000_000.0
    snap = analyze_bpa_structure(df_syn, df_syn, "SYN", htf_timeframe="1W", ltf_timeframe="1D")
    pre_trs = [o for o in snap.structural_overlays if o.kind == "TRADING_RANGE" and "跳空前" in o.label_zh]
    assert pre_trs, f"Expected a Pre-Gap TR overlay on synthetic fixture, got {snap.structural_overlays}"
    pre_ov = pre_trs[0]
    assert pre_ov.start_idx >= 33, f"Pre-Gap TR must not start before leading climax bar 31: {pre_ov}"
    assert pre_ov.end_idx <= 86, f"Pre-Gap TR must terminate before the 5-bar breakdown leg (85..89): {pre_ov}"
    assert pre_ov.lower_start >= 99.0, f"Pre-Gap TR floor was dragged into breakdown leg (91.5): {pre_ov.lower_start}"
    assert pre_ov.upper_start <= 114.0, f"Pre-Gap TR ceiling was stretched into leading climax (135): {pre_ov.upper_start}"

    # 2) Real cached GOOGL fixture (if present): Pre-Gap TR must stay tight (>=326, <=361) and end before breakdown
    root = Path(__file__).resolve().parents[1]
    googl_path = root / "data/kl_backtest_cache/ohlcv/GOOGL.parquet"
    if googl_path.exists():
        df_g = pd.read_parquet(googl_path)
        df_g.columns = [c.lower() for c in df_g.columns]
        d220 = df_g.tail(220).reset_index(drop=True)
        snap_g = analyze_bpa_structure(d220, d220, "GOOGL", htf_timeframe="1W", ltf_timeframe="1D")
        g_pre = [o for o in snap_g.structural_overlays if o.kind == "TRADING_RANGE" and "跳空前" in o.label_zh]
        assert g_pre, "Expected Pre-Gap TR on cached GOOGL"
        assert g_pre[0].lower_start >= 326.0, f"GOOGL Pre-Gap TR floor stretched into breakdown: {g_pre[0]}"
        assert g_pre[0].upper_start <= 361.0, f"GOOGL Pre-Gap TR ceiling stretched into climax: {g_pre[0]}"
        assert g_pre[0].end_idx <= 96, f"GOOGL Pre-Gap TR must stop before breakdown bars 96..100: {g_pre[0]}"


def test_is_valid_horizontal_tr_box_enforces_card_47_01() -> None:
    """Al Brooks CARD-47-01 (p.199): a horizontal TR box requires >=2 upper touches, >=2 lower touches,
    >=3 alternating top-bottom swings, and horizontal flatness; 1-touch drifts & single-peak arches must fail."""
    import pandas as pd
    from src.bpa_engine import compute_atr, is_valid_horizontal_tr_box

    def _make_df(mids: list[float], half_rng: float = 1.4) -> tuple[pd.DataFrame, pd.Series]:
        rows = [(m - 0.3, m + half_rng, m - half_rng, m + 0.3) for m in mids]
        idx = pd.date_range("2025-01-01", periods=len(rows), freq="B", tz="UTC")
        df = pd.DataFrame(rows, columns=["open", "high", "low", "close"], index=idx)
        df["volume"] = 1_000_000.0
        return df, compute_atr(df, 20)

    # 1) Genuine horizontal TR: >=2 up legs & >=2 down legs across [100, 112]
    tr_mids = [
        102.0, 105.0, 108.5, 110.8, 108.0, 104.5, 101.4, 103.5, 107.0, 110.9,
        108.0, 104.0, 101.5, 105.0, 109.5, 110.7, 107.0, 103.0, 101.6, 106.0,
    ]
    df_tr, atr_tr = _make_df(tr_mids)
    assert is_valid_horizontal_tr_box(df_tr, atr_tr, 0, len(df_tr) - 1, 100.0, 112.2)

    # 2) 1-touch downward drift (like GOOGL seg[1]): starts high, drifts down, 1 top touch & 1 bottom touch
    drift_mids = [110.5 - 0.55 * i for i in range(22)]
    df_dr, atr_dr = _make_df(drift_mids)
    assert not is_valid_horizontal_tr_box(
        df_dr, atr_dr, 0, len(df_dr) - 1, float(df_dr["low"].min()), float(df_dr["high"].max())
    )

    # 3) Single-peak arch (like A12 META seg[1]): bottom -> single top peak -> bottom (only 1 top visit)
    arch_mids = [
        101.5, 103.0, 105.0, 107.0, 109.0, 111.0, 110.8, 109.0, 107.0, 105.0,
        103.0, 101.5, 102.0, 103.5, 104.5, 103.0, 102.0, 101.4,
    ]
    df_ar, atr_ar = _make_df(arch_mids)
    assert not is_valid_horizontal_tr_box(
        df_ar, atr_ar, 0, len(df_ar) - 1, float(df_ar["low"].min()), float(df_ar["high"].max())
    )

    # 4) Window too short (< 12 bars) must fail even with oscillation
    df_short, atr_short = _make_df(tr_mids[:10])
    assert not is_valid_horizontal_tr_box(df_short, atr_short, 0, len(df_short) - 1, 100.0, 112.2)
