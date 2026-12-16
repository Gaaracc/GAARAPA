"""Unit tests for Layer-3 Al Brooks Hard Rule Validator."""

from __future__ import annotations

from pathlib import Path

from src.bpa_engine import analyze_bpa_structure
from src.market_data import generate_poc1_golden_cases
from src.schemas import PurePASetup
from src.validator import AlBrooksHardValidator, load_valid_rule_ids

RULES_PATH = Path(__file__).resolve().parents[1] / "rules" / "al_brooks_core.md"


def _make_validator() -> AlBrooksHardValidator:
    return AlBrooksHardValidator(valid_rule_ids=load_valid_rule_ids(RULES_PATH), min_swing_rr=2.0)


def _valid_long_setup(price: float, atr: float) -> PurePASetup:
    sl = round(price - 1.2 * atr, 4)
    tp1 = round(price + 3.0 * atr, 4)
    return PurePASetup(
        has_valid_setup=True,
        market_cycle_assessment="TIGHT_BULL_CHANNEL",
        always_in_assessment="ALWAYS_IN_LONG",
        direction="LONG",
        trade_style="SWING",
        setup_name="Bull H2",
        signal_bar_label="B0",
        entry_type="STOP",
        entry_price=round(price, 4),
        stop_loss=sl,
        take_profit_1=tp1,
        invalidation_condition=f"15m close below {sl:.2f}",
        matched_rule_ids=["BPA-MC-002", "BPA-ENT-001"],
        rationale_zh="清晰多头回调 H2 买点",
    )


def test_validator_rejects_barbwire_even_if_llm_is_confident() -> None:
    cases = {m.case_id: (h, l) for m, h, l in generate_poc1_golden_cases()}
    h, l = cases["case_07_trap_barbwire"]
    snap = analyze_bpa_structure(h, l, "BW")
    setup = _valid_long_setup(snap.current_price, snap.atr_20_ltf)

    res = _make_validator().validate(setup, snap)
    assert not res.passed
    assert any(i.rule_id == "BPA-NEV-001" for i in res.issues)


def test_validator_rejects_fading_tight_bear_channel_without_tlb() -> None:
    cases = {m.case_id: (h, l) for m, h, l in generate_poc1_golden_cases()}
    h, l = cases["case_08_trap_fade_tight_bear_channel"]
    snap = analyze_bpa_structure(h, l, "TBC")
    setup = _valid_long_setup(snap.current_price, snap.atr_20_ltf)

    res = _make_validator().validate(setup, snap)
    assert not res.passed
    assert any(i.rule_id == "BPA-NEV-002" for i in res.issues)


def test_validator_rejects_midline_tr_and_low_rr_and_fake_rule_id() -> None:
    cases = {m.case_id: (h, l) for m, h, l in generate_poc1_golden_cases()}
    h, l = cases["case_09_trap_tr_midline_chop"]
    snap = analyze_bpa_structure(h, l, "TRMID")

    bad = _valid_long_setup(snap.current_price, snap.atr_20_ltf)
    bad.take_profit_1 = round(snap.current_price + 1.1 * snap.atr_20_ltf, 4)  # R:R < 2.0
    bad.matched_rule_ids = ["BPA-FAKE-999"]
    bad.invalidation_condition = "行情不好就走"  # no concrete price

    res = _make_validator().validate(bad, snap)
    rule_ids = {i.rule_id for i in res.issues}
    assert not res.passed
    assert "BPA-NEV-003" in rule_ids
    assert "BPA-EXT-002" in rule_ids
    assert "VAL-005" in rule_ids
    assert "BPA-EXT-003" in rule_ids


def test_validator_accepts_clean_aligned_setup() -> None:
    cases = {m.case_id: (h, l) for m, h, l in generate_poc1_golden_cases()}
    h, l = cases["case_02_bull_channel_h2_pullback"]
    snap = analyze_bpa_structure(h, l, "H2")
    setup = _valid_long_setup(snap.current_price, snap.atr_20_ltf)

    res = _make_validator().validate(setup, snap)
    assert res.passed, f"Expected pass, got issues: {res.issues}"
    assert res.computed_net_rr is not None and res.computed_net_rr >= 2.0


def test_validator_rejects_doji_signal_bar_at_tr_top() -> None:
    cases = {m.case_id: (h, l) for m, h, l in generate_poc1_golden_cases()}
    h, l = cases["case_10_trap_tr_top_buy_chase"]
    snap = analyze_bpa_structure(h, l, "TRTOP")
    p = snap.current_price
    atr = snap.atr_20_ltf

    weak_short = PurePASetup(
        has_valid_setup=True,
        market_cycle_assessment="TRADING_RANGE",
        always_in_assessment="NEUTRAL",
        direction="SHORT",
        trade_style="SWING",
        setup_name="DT Top",
        signal_bar_label="B0",
        entry_type="STOP",
        entry_price=round(p, 4),
        stop_loss=round(p + 1.2 * atr, 4),
        take_profit_1=round(p - 3.0 * atr, 4),
        invalidation_condition=f"close above {p + 1.2 * atr:.2f}",
        matched_rule_ids=["BPA-ENT-004"],
        rationale_zh="弱十字星做空应被拦",
    )
    res = _make_validator().validate(weak_short, snap)
    assert not res.passed
    assert any(i.rule_id == "BPA-NEV-004" for i in res.issues)


def test_validator_traders_equation_with_trend_vs_countertrend_mtr() -> None:
    """Al Brooks Trader's Equation: with-trend >= 1.0R passes; counter-trend/MTR requires >= 2.0R."""
    cases = {m.case_id: (h, l) for m, h, l in generate_poc1_golden_cases()}
    h, l = cases["case_02_bull_channel_h2_pullback"]
    snap = analyze_bpa_structure(h, l, "H2")
    p = snap.current_price
    atr = snap.atr_20_ltf
    val = AlBrooksHardValidator(
        valid_rule_ids=load_valid_rule_ids(RULES_PATH),
        min_swing_rr=2.0,
        min_with_trend_rr=1.0,
    )

    # 1. With-trend Bull H2 at ~1.72R gross (~1.47R net after 20bps friction) -> MUST PASS
    wt_172 = _valid_long_setup(p, atr).model_copy(
        update={
            "stop_loss": round(p - 1.0 * atr, 4),
            "take_profit_1": round(p + 1.72 * atr, 4),
        }
    )
    res_wt = val.validate(wt_172, snap)
    assert res_wt.passed, f"With-trend ~1.72R should pass Trader's Equation: {res_wt.issues}"
    assert res_wt.computed_net_rr is not None and 1.0 <= res_wt.computed_net_rr < 2.0

    # 2. With-trend below universal 1.0R floor -> MUST FAIL BPA-EXT-002
    wt_sub1 = wt_172.model_copy(update={"take_profit_1": round(p + 0.85 * atr, 4)})
    res_sub1 = val.validate(wt_sub1, snap)
    assert not res_sub1.passed
    assert any(i.rule_id == "BPA-EXT-002" for i in res_sub1.issues)

    # 3. Counter-trend MTR reversal at 1.50R without >=2.0R TP2 -> MUST FAIL BPA-EXT-002
    mtr_low = wt_172.model_copy(
        update={
            "setup_name": "Major Trend Reversal (MTR)",
            "take_profit_1": round(p + 1.50 * atr, 4),
            "take_profit_2": None,
        }
    )
    res_mtr_low = val.validate(mtr_low, snap)
    assert not res_mtr_low.passed
    assert any(i.rule_id == "BPA-EXT-002" for i in res_mtr_low.issues)

    # 4. Counter-trend MTR with TP1=1.50R and structural magnet TP2=2.80R (net > 2.0R) -> MUST PASS
    mtr_ok = mtr_low.model_copy(update={"take_profit_2": round(p + 2.80 * atr, 4)})
    res_mtr_ok = val.validate(mtr_ok, snap)
    assert res_mtr_ok.passed, f"MTR with >=2.0R TP2 should pass: {res_mtr_ok.issues}"


def test_validator_bpa_nev_003_hysteresis_and_cycle_uncertain_conservative_guard() -> None:
    """Verify BPA-NEV-003 entry/exit hysteresis band and cycle_uncertain conservative fallback."""
    from src.validator import is_bpa_nev_003_midrange_blocked

    cases = {m.case_id: (h, l) for m, h, l in generate_poc1_golden_cases()}
    h9, l9 = cases["case_09_trap_tr_midline_chop"]
    snap_tr = analyze_bpa_structure(h9, l9, "TR_HYST")
    r_lo = snap_tr.range_low
    r_span = snap_tr.range_high - r_lo
    assert r_span > 0

    def _with_pos(pos_b0: float, pos_b1: float) -> object:
        bars = [b.model_copy() for b in snap_tr.recent_bars]
        bars[-2] = bars[-2].model_copy(update={"close": r_lo + pos_b1 * r_span})
        bars[-1] = bars[-1].model_copy(update={"close": r_lo + pos_b0 * r_span})
        return snap_tr.model_copy(
            update={
                "ltf_market_cycle": "TRADING_RANGE",
                "cycle_uncertain": False,
                "range_position_pct": pos_b0,
                "recent_bars": bars,
            }
        )

    # 1. Core band [0.38, 0.62]: blocked regardless of B-1 position
    assert is_bpa_nev_003_midrange_blocked(_with_pos(0.40, 0.15)) is True
    assert is_bpa_nev_003_midrange_blocked(_with_pos(0.60, 0.85)) is True

    # 2. Outer hysteresis band [0.32, 0.68]: blocked when B-1 was inside [0.35, 0.65], allowed when B-1 was outside
    assert is_bpa_nev_003_midrange_blocked(_with_pos(0.35, 0.48)) is True
    assert is_bpa_nev_003_midrange_blocked(_with_pos(0.35, 0.20)) is False
    assert is_bpa_nev_003_midrange_blocked(_with_pos(0.65, 0.52)) is True
    assert is_bpa_nev_003_midrange_blocked(_with_pos(0.65, 0.82)) is False

    # 3. Outside [0.32, 0.68]: never blocked
    assert is_bpa_nev_003_midrange_blocked(_with_pos(0.28, 0.50)) is False
    assert is_bpa_nev_003_midrange_blocked(_with_pos(0.75, 0.50)) is False

    # 4. cycle_uncertain=True on a nominal channel MUST:
    #    (a) enforce BPA-NEV-003 mid-range block even though ltf_market_cycle == BROAD_BULL_CHANNEL
    #    (b) require >=2.0R (never relax to 1.0R with-trend!)
    h2, l2 = cases["case_02_bull_channel_h2_pullback"]
    snap_h2 = analyze_bpa_structure(h2, l2, "H2_UNC")
    p = snap_h2.current_price
    atr = snap_h2.atr_20_ltf
    val = AlBrooksHardValidator(valid_rule_ids=load_valid_rule_ids(RULES_PATH), min_swing_rr=2.0, min_with_trend_rr=1.0)

    # Edge position (0.20) + 1.50R setup: passes when certain, FAILS BPA-EXT-002 when cycle_uncertain=True
    snap_cert_edge = snap_h2.model_copy(update={"cycle_uncertain": False, "range_position_pct": 0.20})
    snap_unc_edge = snap_h2.model_copy(update={"cycle_uncertain": True, "range_position_pct": 0.20})
    setup_15r = _valid_long_setup(p, atr).model_copy(
        update={"stop_loss": round(p - 1.0 * atr, 4), "take_profit_1": round(p + 1.60 * atr, 4)}
    )
    assert val.validate(setup_15r, snap_cert_edge).passed
    res_unc_rr = val.validate(setup_15r, snap_unc_edge)
    assert not res_unc_rr.passed
    assert res_unc_rr.rejected_by_cycle_uncertain_rr is True
    assert any(
        i.rule_id == "BPA-EXT-002" and "[cycle_uncertain_rr_upgrade]" in i.expected
        for i in res_unc_rr.issues
    )

    # Mid-range position (0.48) + 2.50R setup: blocked by BPA-NEV-003 when cycle_uncertain=True
    snap_unc_mid = snap_h2.model_copy(update={"cycle_uncertain": True, "range_position_pct": 0.48})
    setup_25r = _valid_long_setup(p, atr)
    res_unc_mid = val.validate(setup_25r, snap_unc_mid)
    assert not res_unc_mid.passed
    assert any(i.rule_id == "BPA-NEV-003" for i in res_unc_mid.issues)


