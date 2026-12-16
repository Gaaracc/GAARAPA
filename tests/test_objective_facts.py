"""M2 (V3.1) Unit Tests: Layer 0 Bar Window, Layer 1A Deterministic Facts,
Same-Price Merging, Three-Tier Knowledge Router, and Chart Renderer Integration.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from src.bpa_engine import analyze_bpa_structure
from src.chart_protocol import StandardizedBarWindow
from src.chart_renderer import render_four_scale_charts
from src.knowledge.models import ContextFingerprint
from src.knowledge.router import KnowledgeRouter
from src.objective_facts import (
    PriceLevelItem,
    build_standardized_bar_window,
    compute_objective_facts,
    is_cme_quarterly_roll_window,
    merge_same_price_levels,
    resolve_symbol_defaults,
)
from src.pa_assistant import (
    FridayPAAssistant,
    _FridayStockChartVerdict,
)
from src.validator import AlBrooksHardValidator, load_valid_rule_ids

PROJECT_ROOT = Path(__file__).resolve().parents[1]
UTC = timezone.utc


def _make_rth_1h_df(
    dates_ny: list[str],
    base_price: float = 6000.0,
    step: float = 1.5,
) -> pd.DataFrame:
    """Create synthetic 1H RTH bars (7 bars/day closing 10:30..16:00 ET) for given NY dates."""
    from zoneinfo import ZoneInfo

    ny = ZoneInfo("America/New_York")
    rows = []
    px = base_price
    for d_idx, d_str in enumerate(dates_ny):
        y, m, d = (int(x) for x in d_str.split("-"))
        for h_idx, (hh, mm) in enumerate([(10, 30), (11, 30), (12, 30), (13, 30), (14, 30), (15, 30), (16, 0)]):
            ts_utc = datetime(y, m, d, hh, mm, tzinfo=ny).astimezone(UTC)
            o = px
            c = px + step * (1 if (h_idx % 2 == 0) else -0.4)
            hi = max(o, c) + 2.0
            lo = min(o, c) - 2.0
            rows.append(
                {
                    "bar_close_utc": ts_utc,
                    "open": round(o, 2),
                    "high": round(hi, 2),
                    "low": round(lo, 2),
                    "close": round(c, 2),
                    "volume": 10000 + d_idx * 100 + h_idx,
                }
            )
            px = c
    return pd.DataFrame(rows)


def _make_daily_df(end_date_ny: str, n_days: int = 30, base_price: float = 5950.0) -> pd.DataFrame:
    from zoneinfo import ZoneInfo

    ny = ZoneInfo("America/New_York")
    y, m, d = (int(x) for x in end_date_ny.split("-"))
    end_dt = datetime(y, m, d, 16, 0, tzinfo=ny)
    rows = []
    px = base_price
    for i in range(n_days):
        dt_ny = end_dt - timedelta(days=(n_days - 1 - i))
        ts_utc = dt_ny.astimezone(UTC)
        o = px
        c = px + 2.5
        rows.append(
            {
                "bar_close_utc": ts_utc,
                "open": round(o, 2),
                "high": round(max(o, c) + 12.0, 2),
                "low": round(min(o, c) - 10.0, 2),
                "close": round(c, 2),
                "volume": 500000,
            }
        )
        px = c
    return pd.DataFrame(rows)


# ---------------------------------------------------------------------------
# Layer 0: StandardizedBarWindow Tests
# ---------------------------------------------------------------------------


def test_layer0_closed_bar_enforcement_and_tick_normalized_hash() -> None:
    df = _make_rth_1h_df(["2026-04-06", "2026-04-07", "2026-04-08"], base_price=6000.0)
    # Add an unclosed future bar 30 minutes after the last bar
    last_ts = df["bar_close_utc"].iloc[-1]
    now_cutoff = last_ts
    future_row = pd.DataFrame(
        [
            {
                "bar_close_utc": last_ts + timedelta(hours=1),
                "open": 6050.0,
                "high": 6099.0,
                "low": 6040.0,
                "close": 6095.0,
                "volume": 999,
            }
        ]
    )
    df_with_unclosed = pd.concat([df, future_row], ignore_index=True)

    win = build_standardized_bar_window(
        df_with_unclosed,
        symbol="ES",
        timeframe="1H",
        session_mode="RTH",
        data_source="yfinance",
        now_utc=now_cutoff,
    )
    assert isinstance(win, StandardizedBarWindow)
    assert win.symbol == "ES"
    assert win.contract_symbol == "ES=F"
    assert win.tick_size == 0.25
    assert win.roll_policy == "continuous_unadjusted_roll_warning"
    assert win.closed_bar_ts_utc == last_ts
    assert win.bars[-1].bar_id == "B0"
    assert win.bars[0].bar_id == f"B-{len(win.bars) - 1}"
    # Unclosed future bar (close=6095) MUST NOT leak in
    assert win.bars[-1].close != 6095.0

    # Tiny floating point jitter below ES 0.25 tick tolerance -> IDENTICAL hash
    df_jitter = df.copy()
    df_jitter["close"] = df_jitter["close"] + 0.0001
    win_jitter = build_standardized_bar_window(
        df_jitter, symbol="ES", timeframe="1H", session_mode="RTH", data_source="yfinance", now_utc=now_cutoff
    )
    assert win_jitter.closed_bar_data_hash == win.closed_bar_data_hash

    # Changing data_source or a real price tick -> DIFFERENT hash
    win_other_src = build_standardized_bar_window(
        df, symbol="ES", timeframe="1H", session_mode="RTH", data_source="polygon", now_utc=now_cutoff
    )
    assert win_other_src.closed_bar_data_hash != win.closed_bar_data_hash


def test_resolve_symbol_defaults_and_cme_roll_window() -> None:
    assert resolve_symbol_defaults("ES") == ("ES=F", 0.25, True)
    assert resolve_symbol_defaults("NQ=F") == ("NQ=F", 0.25, True)
    assert resolve_symbol_defaults("AAPL") == ("AAPL", 0.01, False)

    # CME quarterly roll months: Mar/Jun/Sep/Dec days 8..21
    assert is_cme_quarterly_roll_window(datetime(2026, 6, 15, 16, 0, tzinfo=UTC)) is True
    assert is_cme_quarterly_roll_window(datetime(2026, 12, 14, 16, 0, tzinfo=UTC)) is True
    assert is_cme_quarterly_roll_window(datetime(2026, 4, 15, 16, 0, tzinfo=UTC)) is False
    assert is_cme_quarterly_roll_window(datetime(2026, 6, 2, 16, 0, tzinfo=UTC)) is False


# ---------------------------------------------------------------------------
# Layer 1A: Deterministic Facts Tests (PDH/PDL, OR Isolation, 3-State Gaps, Roll)
# ---------------------------------------------------------------------------


def test_layer1a_pdh_pdl_opening_range_isolation_and_adr() -> None:
    df_1h = _make_rth_1h_df(["2026-04-07", "2026-04-08"], base_price=6000.0)
    df_1d = _make_daily_df("2026-04-08", n_days=25, base_price=5940.0)

    win_1h = build_standardized_bar_window(df_1h, symbol="ES=F", timeframe="1H", session_mode="RTH")
    facts_1h = compute_objective_facts(win_1h, df_1d=df_1d)

    # Prior trading day from df_1d (2026-04-07)
    prior_1d = df_1d.iloc[-2]
    assert facts_1h.prior_session_date_ny == "2026-04-07"
    assert facts_1h.pdh == round(float(prior_1d["high"]), 4)
    assert facts_1h.pdl == round(float(prior_1d["low"]), 4)
    assert facts_1h.pdo == round(float(prior_1d["open"]), 4)
    assert facts_1h.pdc == round(float(prior_1d["close"]), 4)

    # 1H Opening Range strictly uses first closed 1H bar of current NY day (not 5m rule)
    assert facts_1h.opening_range.applicable is True
    assert facts_1h.opening_range.timeframe == "1H"
    assert len(facts_1h.opening_range.bar_ids) == 1
    assert "独立于5m" in facts_1h.opening_range.rule_note

    # ADR(20) populated with explicit session provenance
    assert facts_1h.adr_20 is not None and facts_1h.adr_20 > 0
    assert facts_1h.adr_session_mode == "RTH"
    assert facts_1h.today_range_pct_of_adr is not None

    # Prompt text exposes deterministic provenance & exact figures
    pt = facts_1h.to_prompt_text()
    assert "Layer 1A 确定性计算事实" in pt
    assert "PDH=" in pt and "OR_High=" in pt and "ADR" in pt

    # 1D timeframe MUST NOT apply intraday Opening Range rules
    win_1d = build_standardized_bar_window(df_1d, symbol="ES=F", timeframe="1D", session_mode="RTH")
    facts_1d = compute_objective_facts(win_1d, df_1d=df_1d)
    assert facts_1d.opening_range.applicable is False


def test_layer1a_gap_three_states_and_cme_roll_warning() -> None:
    """Verify OPEN vs TOUCHED vs FILLED gap separation + CME quarterly roll warning."""
    from zoneinfo import ZoneInfo

    ny = ZoneInfo("America/New_York")
    # Build 6 bars inside CME June roll window (2026-06-15)
    base_ts = [
        datetime(2026, 6, 15, h, 30, tzinfo=ny).astimezone(UTC)
        for h in (10, 11, 12, 13, 14, 15)
    ]
    rows = [
        # Bar 0: baseline 6000..6004
        {"bar_close_utc": base_ts[0], "open": 6001.0, "high": 6004.0, "low": 6000.0, "close": 6003.0},
        # Bar 1: big UP open gap (6004 -> 6044 = 40 pts >> 1.5*unbiased ATR) -> will be TOUCHED by Bar 2
        {"bar_close_utc": base_ts[1], "open": 6045.0, "high": 6049.0, "low": 6044.0, "close": 6048.0},
        # Bar 2: dips to 6030 (inside 6004..6044 -> TOUCHED, NOT FILLED!)
        {"bar_close_utc": base_ts[2], "open": 6047.0, "high": 6048.0, "low": 6030.0, "close": 6046.0},
        # Bar 3: UP open gap (6048 -> 6054) -> will be FILLED by Bar 4
        {"bar_close_utc": base_ts[3], "open": 6055.0, "high": 6058.0, "low": 6054.0, "close": 6057.0},
        # Bar 4: plunges to 6046 (<= 6048 -> FILLED!)
        {"bar_close_utc": base_ts[4], "open": 6056.0, "high": 6057.0, "low": 6046.0, "close": 6047.0},
        # Bar 5: UP open gap (6057 -> 6064) on last bar -> OPEN!
        {"bar_close_utc": base_ts[5], "open": 6065.0, "high": 6069.0, "low": 6064.0, "close": 6068.0},
    ]
    df = pd.DataFrame(rows)

    win_es = build_standardized_bar_window(df, symbol="ES=F", timeframe="1H", session_mode="RTH")
    facts_es = compute_objective_facts(win_es)

    trad_gaps = [g for g in facts_es.gaps if g.gap_kind == "TRAD_OPEN_GAP"]
    statuses = {g.bar_id: g.status for g in trad_gaps}
    assert statuses["B-4"] == "TOUCHED"
    assert statuses["B-2"] == "FILLED"
    assert statuses["B0"] == "OPEN"

    # Active unfilled gaps includes OPEN and TOUCHED, excludes FILLED
    active_ids = {g.bar_id for g in facts_es.active_unfilled_gaps() if g.gap_kind == "TRAD_OPEN_GAP"}
    assert "B0" in active_ids and "B-4" in active_ids and "B-2" not in active_ids

    # CME roll-window warning triggered on ES=F huge gap during June roll week
    assert facts_es.is_cme_roll_window is True
    gap_b4 = next(g for g in trad_gaps if g.bar_id == "B-4")
    assert gap_b4.is_roll_window_warning is True
    assert "CME 季月换月窗口" in facts_es.to_prompt_text()

    # Non-future equity (SPY) on the same date does NOT trigger CME roll warning
    win_spy = build_standardized_bar_window(df, symbol="SPY", timeframe="1H", session_mode="RTH")
    facts_spy = compute_objective_facts(win_spy)
    assert facts_spy.is_cme_roll_window is False
    assert all(not g.is_roll_window_warning for g in facts_spy.gaps)


# ---------------------------------------------------------------------------
# Layer 4: Same-Price Semantic Merger & Category-Aware Quota Pruning
# ---------------------------------------------------------------------------


def test_merge_same_price_levels_dual_label_and_layer1a_protection() -> None:
    items = [
        PriceLevelItem(price=6012.50, label="PDH 6012.50", layer="LAYER_1A", kind="FACT_PDH", priority=1),
        PriceLevelItem(price=6012.60, label="1D_TR_HIGH 6012.60", layer="LAYER_1B", kind="1D_TR_HIGH", priority=1),
        PriceLevelItem(price=5980.00, label="PDL 5980.00", layer="LAYER_1A", kind="FACT_PDL", priority=1),
        PriceLevelItem(price=6005.00, label="OR_H 6005.00", layer="LAYER_1A", kind="FACT_OR_HIGH", priority=2),
        PriceLevelItem(price=5992.00, label="OR_L 5992.00", layer="LAYER_1A", kind="FACT_OR_LOW", priority=2),
        # 5 distinct Layer 1B candidates trying to crowd the chart
        PriceLevelItem(price=6001.00, label="1D_EMA20 6001", layer="LAYER_1B", kind="1D_EMA20", priority=1),
        PriceLevelItem(price=5995.00, label="1D_TR_MID 5995", layer="LAYER_1B", kind="1D_TR_MID", priority=2),
        PriceLevelItem(price=6025.00, label="1D_MM 6025", layer="LAYER_1B", kind="1D_MM_TARGET", priority=2),
        PriceLevelItem(price=6035.00, label="1D_BO 6035", layer="LAYER_1B", kind="1D_BO_POINT", priority=2),
        PriceLevelItem(price=5970.00, label="1D_MHL 5970", layer="LAYER_1B", kind="1D_MAJOR_HL", priority=2),
    ]
    merged = merge_same_price_levels(
        items,
        atr=5.0,
        current_price=6002.0,
        tol_atr=0.12,  # 0.60 pts -> 6012.50 and 6012.60 MUST merge!
        max_layer1a=4,
        max_layer1b=3,
    )
    l1a = [m for m in merged if m.layer == "LAYER_1A"]
    l1b = [m for m in merged if m.layer == "LAYER_1B"]
    assert len(l1a) == 4  # All 4 Layer-1A facts protected from crowding
    assert len(l1b) == 3  # Layer-1B trimmed to quota

    pdh_item = next(m for m in l1a if m.kind == "FACT_PDH")
    assert "+" in pdh_item.label and "1D_TR_HIGH" in pdh_item.label
    assert len(pdh_item.source_labels) == 2


# ---------------------------------------------------------------------------
# Three-Tier Knowledge Router Tests (0-Match, Dynamic Expansion, Concept Graph, 4-State)
# ---------------------------------------------------------------------------


def test_router_zero_match_and_4state_coverage() -> None:
    router = KnowledgeRouter(PROJECT_ROOT)

    # 1. Zero-match on featureless fingerprint (no patterns & no flags) -> NO_MATCH, 0 cards, Tier-1 constitution intact
    fp_empty = ContextFingerprint(
        operating_mode="STAGE2_1H_DRILLDOWN",
        market_cycle="BROAD_BULL_CHANNEL",
        htf_market_cycle="BROAD_BULL_CHANNEL",
        candidate_patterns=[],
        active_flags=[],
    )
    b_zero = router.route(fp_empty, allow_zero_match=True)
    assert b_zero.selected_cards == []
    assert b_zero.coverage_status == "NO_MATCH"
    assert len(b_zero.constitution_text) > 100
    assert b_zero.routing_audit["zero_match"] is True

    # 2. Same featureless fingerprint with allow_zero_match=False -> UNKNOWN coverage
    b_unk = router.route(fp_empty, allow_zero_match=False)
    assert len(b_unk.selected_cards) >= 1
    assert b_unk.coverage_status == "UNKNOWN"

    # 3. Unknown exotic pattern -> INSUFFICIENT coverage
    fp_exotic = ContextFingerprint(
        operating_mode="STAGE2_1H_DRILLDOWN",
        market_cycle="TRADING_RANGE",
        candidate_patterns=["EXOTIC_UNCATALOGUED_PATTERN_XYZ"],
        active_flags=[],
    )
    b_insuff = router.route(fp_exotic)
    assert b_insuff.coverage_status == "INSUFFICIENT"
    assert "EXOTIC_UNCATALOGUED_PATTERN_XYZ" in b_insuff.routing_audit["uncovered_patterns"]

    # 4. Rich multi-pattern setup -> SUFFICIENT coverage + audit fields + dynamic expansion > 7 cards
    fp_complex = ContextFingerprint(
        operating_mode="STAGE2_1H_DRILLDOWN",
        market_cycle="TRADING_RANGE",
        htf_market_cycle="BROAD_BEAR_CHANNEL",
        candidate_patterns=["DOUBLE_TOP", "WEDGE_TOP", "SECOND_LEG_TRAP"],
        active_flags=["NEAR_50PCT_PB", "EVAL_SIGNAL_BAR", "TR_MID_ZONE", "CLIMAX_EXHAUSTION_RISK"],
    )
    b_default = router.route(fp_complex, allow_dynamic_expansion=False)
    assert len(b_default.selected_cards) <= 7
    assert b_default.coverage_status == "SUFFICIENT"
    assert len(b_default.matched_cards) > len(b_default.selected_cards)
    assert len(b_default.omitted_cards) >= 1
    assert all(c.card_id in b_default.retrieval_reason for c in b_default.selected_cards)

    b_expanded = router.route(fp_complex, allow_dynamic_expansion=True, max_expanded_cards=10)
    assert 8 <= len(b_expanded.selected_cards) <= 10
    assert b_expanded.coverage_status == "SUFFICIENT"


# ---------------------------------------------------------------------------
# End-to-End Chart Renderer + PA Prompt Layer-1A Wiring
# ---------------------------------------------------------------------------


def test_render_four_scale_charts_with_objective_facts(tmp_path: Path) -> None:
    df_1w = _make_daily_df("2026-04-08", n_days=40, base_price=5800.0)
    df_1d = _make_daily_df("2026-04-08", n_days=140, base_price=5650.0)
    # Build 20 trading days of 1H bars (140 bars)
    from zoneinfo import ZoneInfo

    ny = ZoneInfo("America/New_York")
    d0 = datetime(2026, 3, 18, 16, 0, tzinfo=ny)
    dates = [(d0 + timedelta(days=i)).strftime("%Y-%m-%d") for i in range(22)]
    df_1h = _make_rth_1h_df(dates, base_price=5980.0, step=0.6)

    snap_1d = analyze_bpa_structure(df_1w, df_1d, "ES=F", "1W", "1D", is_etf=True)
    snap_1h = analyze_bpa_structure(df_1d, df_1h, "ES=F", "1D", "1H", is_etf=True)
    win_1h = build_standardized_bar_window(df_1h, symbol="ES=F", timeframe="1H", session_mode="RTH")
    facts_1h = compute_objective_facts(win_1h, df_1d=df_1d)

    paths = render_four_scale_charts(
        df_1w=df_1w,
        df_1d=df_1d,
        df_1h=df_1h,
        snapshot_1d=snap_1d,
        snapshot_1h=snap_1h,
        output_dir=tmp_path,
        case_id="ES_m2_test",
        objective_facts=facts_1h,
    )
    assert set(paths.keys()) == {"1w_macro", "1d_ctx", "1d_micro", "1h_drill"}
    for p in paths.values():
        assert p.exists() and p.stat().st_size > 10_240


@pytest.mark.asyncio
async def test_pa_assistant_injects_layer1a_facts_cleanly(tmp_path: Path) -> None:
    df_1d = _make_daily_df("2026-04-08", n_days=60, base_price=5850.0)
    df_1h = _make_rth_1h_df(
        [f"2026-04-0{d}" for d in (1, 2, 3, 6, 7, 8)],
        base_price=5990.0,
    )
    snap_1h = analyze_bpa_structure(df_1d, df_1h, "ES=F", "1D", "1H", is_etf=True)
    win_1h = build_standardized_bar_window(df_1h, symbol="ES=F", timeframe="1H", session_mode="RTH")
    facts_1h = compute_objective_facts(win_1h, df_1d=df_1d)

    captured_prompts: list[str] = []

    class _StubRunner:
        async def run_structured(self, *, system_instruction, inputs, schema_cls, run_id=None) -> tuple[Any, str, int]:
            captured_prompts.append(inputs[0]["text"])
            return (
                _FridayStockChartVerdict(
                    verdict_action="WAIT",
                    one_line_verdict_zh="当前处于观望区间，等待突破 PDH 确认。",
                    chart_facts_zh="价格在 PDH 下方整理，未走出清晰信号 K。",
                    brooks_breakdown=["等待突破确认。", "遵守 80-20 惯性原则。"],
                    bull_trigger_zh="站稳 PDH 上方。",
                    bear_trigger_zh="跌破 PDL 下方。",
                    discipline_note_zh="区间中部不盲目追单，严守结构纪律。",
                    cited_cards=[],
                ),
                "stub-model",
                12,
            )

    router = KnowledgeRouter(PROJECT_ROOT)
    bundle = router.route(
        ContextFingerprint(
            operating_mode="STAGE2_1H_DRILLDOWN",
            market_cycle=snap_1h.ltf_market_cycle,
            candidate_patterns=[],
            active_flags=[],
        ),
        allow_zero_match=True,
    )
    validator = AlBrooksHardValidator(valid_rule_ids=load_valid_rule_ids(PROJECT_ROOT / "rules" / "al_brooks_core.md"))
    assistant = FridayPAAssistant(
        api_key="test-key",
        runner=_StubRunner(),  # type: ignore[arg-type]
        knowledge_router=router,
        validator=validator,
    )

    res = await assistant.analyze_stock_charts(
        symbol="ES=F",
        run_id="m2-prompt-test",
        snapshot_1d=None,
        snapshot_1h=snap_1h,
        stage1_status="CANDIDATE_ACTIVE",
        stage1_reason="test",
        forbidden_directions=[],
        chart_paths={},
        knowledge_bundle=bundle,
        macro_overlay_line_zh="SECRET_MACRO_MUST_NOT_LEAK",
        objective_facts_text=facts_1h.to_prompt_text(),
    )
    assert res.verdict_action == "WAIT"
    assert len(captured_prompts) == 1
    assert "Layer 1A 确定性计算事实" in captured_prompts[0]
    assert f"PDH={facts_1h.pdh:.2f}" in captured_prompts[0]
    assert "SECRET_MACRO_MUST_NOT_LEAK" not in captured_prompts[0]
