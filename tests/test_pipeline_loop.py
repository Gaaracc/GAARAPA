"""Unit tests for the bounded Pure-PA Verification Loop & same-error circuit breaker."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from src.bpa_engine import analyze_bpa_structure
from src.llm_vision import VisionPAAnalyst
from src.market_data import generate_poc1_golden_cases
from src.pipeline import PurePAPipeline
from src.schemas import BPAStructureSnapshot, LLMUsageStats, PurePASetup
from src.validator import AlBrooksHardValidator, load_valid_rule_ids

RULES_PATH = Path(__file__).resolve().parents[1] / "rules" / "al_brooks_core.md"


class _ScriptedAnalyst(VisionPAAnalyst):
    def __init__(self, responses: list[PurePASetup]):
        self.responses = responses
        self.calls = 0
        self.received_feedbacks: list[Optional[str]] = []

    def analyze(
        self,
        rules_text: str,
        snapshot: BPAStructureSnapshot,
        image_paths: list[Path],
        repair_feedback: Optional[str] = None,
        dead_ends: Optional[list[str]] = None,
    ) -> tuple[PurePASetup, LLMUsageStats]:
        self.received_feedbacks.append(repair_feedback)
        resp = self.responses[min(self.calls, len(self.responses) - 1)]
        self.calls += 1
        return resp, LLMUsageStats(provider="mock", model="scripted")


def test_loop_repairs_on_second_attempt_with_expected_vs_saw_feedback() -> None:
    cases = {m.case_id: (h, l) for m, h, l in generate_poc1_golden_cases()}
    h, l = cases["case_02_bull_channel_h2_pullback"]
    snap = analyze_bpa_structure(h, l, "H2")
    p = snap.current_price
    atr = snap.atr_20_ltf

    # Attempt 1: R:R too low (1.1R)
    bad = PurePASetup(
        has_valid_setup=True,
        market_cycle_assessment="TIGHT_BULL_CHANNEL",
        always_in_assessment="ALWAYS_IN_LONG",
        direction="LONG",
        trade_style="SWING",
        setup_name="Bull H2",
        signal_bar_label="B0",
        entry_type="STOP",
        entry_price=round(p, 4),
        stop_loss=round(p - 1.2 * atr, 4),
        take_profit_1=round(p + 1.3 * atr, 4),
        invalidation_condition=f"close below {p - 1.2 * atr:.2f}",
        matched_rule_ids=["BPA-MC-002", "BPA-ENT-001"],
        rationale_zh="首次目标设太近",
    )
    # Attempt 2: Repaired to 2.5R
    fixed = bad.model_copy(update={"take_profit_1": round(p + 3.0 * atr, 4)})

    analyst = _ScriptedAnalyst([bad, fixed])
    validator = AlBrooksHardValidator(valid_rule_ids=load_valid_rule_ids(RULES_PATH))
    pipe = PurePAPipeline(analyst=analyst, validator=validator, rules_text=RULES_PATH.read_text(encoding="utf-8"), max_attempts=3)

    res = pipe.run("repair_test", snap, {})
    assert res.decision == "TRADE_PLAN"
    assert res.attempts == 2
    assert not res.circuit_broken
    assert analyst.received_feedbacks[1] is not None
    assert "EXPECTED:" in analyst.received_feedbacks[1] and "SAW:" in analyst.received_feedbacks[1]


def test_loop_breaks_immediately_on_same_validation_error_twice() -> None:
    cases = {m.case_id: (h, l) for m, h, l in generate_poc1_golden_cases()}
    h, l = cases["case_02_bull_channel_h2_pullback"]
    snap = analyze_bpa_structure(h, l, "H2")
    p = snap.current_price
    atr = snap.atr_20_ltf

    stubborn_bad = PurePASetup(
        has_valid_setup=True,
        market_cycle_assessment="TIGHT_BULL_CHANNEL",
        always_in_assessment="ALWAYS_IN_LONG",
        direction="LONG",
        trade_style="SWING",
        setup_name="Bull H2",
        signal_bar_label="B0",
        entry_type="STOP",
        entry_price=round(p, 4),
        stop_loss=round(p - 1.2 * atr, 4),
        take_profit_1=round(p + 1.0 * atr, 4),
        invalidation_condition=f"close below {p - 1.2 * atr:.2f}",
        matched_rule_ids=["BPA-MC-002", "BPA-ENT-001"],
        rationale_zh="固执重复同错",
    )

    analyst = _ScriptedAnalyst([stubborn_bad, stubborn_bad, stubborn_bad])
    validator = AlBrooksHardValidator(valid_rule_ids=load_valid_rule_ids(RULES_PATH))
    pipe = PurePAPipeline(analyst=analyst, validator=validator, rules_text=RULES_PATH.read_text(encoding="utf-8"), max_attempts=4)

    res = pipe.run("circuit_test", snap, {})
    assert res.decision == "NO_TRADE"
    assert res.circuit_broken is True
    assert res.circuit_break_reason == "SAME_VALIDATION_ERROR_TWICE"
    assert res.attempts == 2  # Stopped at attempt 2 instead of wasting attempts 3 & 4
