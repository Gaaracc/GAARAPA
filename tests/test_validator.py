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

