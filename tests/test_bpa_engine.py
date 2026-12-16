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

