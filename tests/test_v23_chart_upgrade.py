"""V3.0 M1 Tests: Deterministic Base, Anti-Confirmation-Bias Prompt, and Frozen Chart Protocol."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from src.bpa_engine import analyze_bpa_structure
from src.chart_protocol import (
    AnchorRef,
    AnnotationProposalBatch,
    BarRecord,
    ReasonCode,
    ResolvedAnchor,
    StandardizedBarWindow,
    StructureProposal,
    VerifiedAnnotation,
    compute_closed_bar_data_hash,
    format_bar_id,
    parse_bar_offset,
)
from src.knowledge.models import KnowledgeBundle
from src.knowledge.router import KnowledgeRouter
from src.market_data import generate_poc1_golden_cases
from src.pa_assistant import (
    FridayPAAssistant,
    _CitedCardRef,
    _FridayStockChartVerdict,
)
from src.scanner import _extract_1d_anchors
from src.schemas import BenchmarkContext


class _DummyRunner:
    def __init__(self, verdict: _FridayStockChartVerdict) -> None:
        self._verdict = verdict
        self.last_system_instruction: str = ""
        self.last_inputs: list[dict[str, Any]] = []

    async def run_structured(
        self,
        *,
        system_instruction: str,
        inputs: list[dict[str, Any]],
        schema_cls: Any,
        run_id: str = "",
    ) -> tuple[Any, str, int]:
        self.last_system_instruction = system_instruction
        self.last_inputs = inputs
        return self._verdict, "gemini-test", 120


def test_extract_1d_anchors_tr_mode_excludes_channel_and_pb50() -> None:
    """In TRADING_RANGE, 1D anchors must show TR High/Low/Mid and NEVER slanted channels or 50%PB."""
    cases = {meta.case_id: (meta, htf, ltf) for meta, htf, ltf in generate_poc1_golden_cases()}
    _, df_htf, df_ltf = cases["case_09_trap_tr_midline_chop"]
    snap_tr = analyze_bpa_structure(df_htf, df_ltf, "ES")
    assert snap_tr.ltf_market_cycle == "TRADING_RANGE"

    htf_anc = _extract_1d_anchors(
        symbol="ES",
        df_1d=df_ltf,
        snap_1d=snap_tr,
        candidate_zone_types=["TR_EXTREME"],
        benchmark_ctx=BenchmarkContext(),
        days_to_earnings=None,
    )
    kinds = [a.kind for a in htf_anc.anchor_lines]
    assert len(kinds) <= 5
    assert "1D_EMA20" in kinds
    assert "1D_TR_HIGH" in kinds or "1D_TR_LOW" in kinds or "1D_TR_MID" in kinds
    assert "1D_CHANNEL_UPPER" not in kinds
    assert "1D_CHANNEL_LOWER" not in kinds
    assert "1D_PB_50" not in kinds


@pytest.mark.asyncio
async def test_analyze_stock_charts_dynamic_tr_header_and_anti_bias_rule() -> None:
    """Verify dynamic TR header strip (no hardcoded 50%回调) and V3.0 anti-confirmation-bias rule."""
    cases = {meta.case_id: (meta, htf, ltf) for meta, htf, ltf in generate_poc1_golden_cases()}
    _, df_htf, df_ltf = cases["case_09_trap_tr_midline_chop"]
    snap_1d = analyze_bpa_structure(df_htf, df_ltf, "NQ")
    htf_anc = _extract_1d_anchors(
        symbol="NQ",
        df_1d=df_ltf,
        snap_1d=snap_1d,
        candidate_zone_types=["TR_EXTREME"],
        benchmark_ctx=BenchmarkContext(),
        days_to_earnings=None,
    )
    snap_1h = analyze_bpa_structure(df_htf, df_ltf, "NQ", htf_anchors=htf_anc)

    verdict = _FridayStockChartVerdict(
        verdict_action="WAIT",
        one_line_verdict_zh="日线与1H均处于震荡区间中轴区域，双边反复重叠，按纪律暂不追单。",
        chart_facts_zh="左段下跌后切入横向交易区间，目前价格停留在区间中部，上下沿突破均缺乏跟随。",
        brooks_breakdown=[
            "震荡区间中部多空胜率接近五五开，追单数学期望为负。",
            "等待价格回到区间下沿或上沿出现失败突破信号K再评估。",
        ],
        bull_trigger_zh="回踩区间下沿出现强阳反转K且收回区间内。",
        bear_trigger_zh="反抽区间上沿出现上影线失败突破后跌破信号K低点。",
        discipline_note_zh="区间中部严禁开单，只做上下沿边界失败突破或强突破回测。",
        matched_rule_ids=["BPA-NEV-003"],
        cited_cards=[_CitedCardRef(card_id="CARD-47-01", source_pages="p.210")],
    )

    dummy_runner = _DummyRunner(verdict)
    assistant = FridayPAAssistant(
        api_key="test-key",
        runner=dummy_runner,  # type: ignore[arg-type]
        knowledge_router=KnowledgeRouter(Path(__file__).resolve().parents[1]),
        validator=None,
    )
    bundle = KnowledgeBundle(
        bundle_id="v3-m1-bundle",
        operating_mode="STAGE2_1H_DRILLDOWN",
        constitution_text="test",
        selected_cards=[],
        visual_cases=[],
        total_tokens_est=0,
    )

    res = await assistant.analyze_stock_charts(
        symbol="NQ",
        run_id="run-v3-m1",
        snapshot_1d=snap_1d,
        snapshot_1h=snap_1h,
        stage1_status="CANDIDATE_ACTIVE",
        stage1_reason="TR test",
        forbidden_directions=[],
        chart_paths={},
        knowledge_bundle=bundle,
    )
    assert "反确认偏误铁律" in dummy_runner.last_system_instruction
    assert "50%回调" not in res.html_card
    assert "区间" in res.html_card


def test_chart_protocol_zero_price_forbids_price_pixel_and_confidence() -> None:
    """pa_annotation_v1 strictly forbids any price, pixel, slope, or float confidence field."""
    valid_batch = AnnotationProposalBatch(
        annotations=[
            StructureProposal(
                type="micro_double_top",
                anchors=[
                    AnchorRef(bar_id="B-8", field="high", role="first_peak"),
                    AnchorRef(bar_id="B-3", field="high", role="second_peak"),
                ],
                grade="CLEAR",
                evidence=["两高点接近", "中间存在有效回撤"],
                counter_evidence=[],
                context="位于区间上沿附近",
            )
        ]
    )
    assert valid_batch.schema_version == "pa_annotation_v1"
    assert parse_bar_offset("B-8") == -8
    assert format_bar_id(-3) == "B-3"

    # Empty list & unknown_structure are explicitly valid (R7)
    empty_batch = AnnotationProposalBatch(annotations=[])
    assert empty_batch.annotations == []
    unk = StructureProposal(type="unknown_structure", anchors=[], grade="UNCERTAIN", evidence=[], counter_evidence=[])
    assert unk.type == "unknown_structure"

    # unknown_structure cannot claim CLEAR
    with pytest.raises(ValidationError):
        StructureProposal(type="unknown_structure", anchors=[], grade="CLEAR")

    # Future bar_id forbidden
    with pytest.raises(ValidationError):
        AnchorRef(bar_id="B1", field="high", role="peak")

    # Free price field forbidden on AnchorRef
    with pytest.raises(ValidationError):
        AnchorRef.model_validate({"bar_id": "B-3", "field": "high", "role": "peak", "price": 6012.5})

    # Float confidence forbidden on StructureProposal
    with pytest.raises(ValidationError):
        StructureProposal.model_validate(
            {"type": "micro_double_top", "anchors": [], "grade": "CLEAR", "confidence": 0.92}
        )


def test_chart_protocol_verified_annotation_drawability_gate_and_window_hash() -> None:
    """LAYER_2_VERIFIED can ONLY be drawable when status==PASS and grade==CLEAR; hash is deterministic."""
    base_ts = datetime(2026, 12, 15, 14, 0, tzinfo=timezone.utc)
    bars = [
        BarRecord(
            bar_id=format_bar_id(i - 4),
            bar_close_utc=base_ts + timedelta(hours=i),
            open=6000.0 + i,
            high=6005.0 + i,
            low=5998.0 + i,
            close=6002.0 + i,
        )
        for i in range(5)
    ]
    h1 = compute_closed_bar_data_hash(symbol="ES", timeframe="1H", session_mode="RTH", bars=bars)
    h2 = compute_closed_bar_data_hash(symbol="ES", timeframe="1H", session_mode="RTH", bars=bars)
    assert h1 == h2 and len(h1) == 64

    win = StandardizedBarWindow(
        symbol="ES",
        timeframe="1H",
        session_mode="RTH",
        closed_bar_ts_utc=bars[-1].bar_close_utc,
        atr_20=5.5,
        bars=bars,
        closed_bar_data_hash=h1,
    )
    assert win.get_bar("B0") == bars[-1]
    assert win.get_bar("B-4") == bars[0]
    assert win.get_bar("B-10") is None
    assert "B-4 |" in win.to_ohlc_table_text() and "B0 |" in win.to_ohlc_table_text()

    # Drawability invariant: BORDERLINE or REJECT/INCONCLUSIVE cannot be drawable
    anchor = ResolvedAnchor(
        original_bar_id="B-2",
        resolved_bar_id="B-2",
        field="high",
        role="first_peak",
        price=6007.0,
    )
    ok_ann = VerifiedAnnotation(
        type="micro_double_top",
        layer="LAYER_2_VERIFIED",
        status="PASS",
        drawable=True,
        grade="CLEAR",
        anchors=[anchor],
    )
    assert ok_ann.drawable is True

    with pytest.raises(ValidationError):
        VerifiedAnnotation(
            type="micro_double_top",
            layer="LAYER_2_VERIFIED",
            status="PASS",
            drawable=True,
            grade="BORDERLINE",
            anchors=[anchor],
        )

    with pytest.raises(ValidationError):
        VerifiedAnnotation(
            type="micro_double_top",
            layer="LAYER_2_VERIFIED",
            status="INCONCLUSIVE",
            drawable=True,
            grade="CLEAR",
            anchors=[anchor],
            reason_codes=[ReasonCode.INSUFFICIENT_CONTEXT],
        )

    assert len(ReasonCode) == 11


def test_v31_causal_pivot_segments_pattern_lifecycle_and_zero_backfill_anchors(tmp_path: Path) -> None:
    """Verify V3.1 underlying engine fixes on a 140-bar TSLA-like trajectory:
    1. Pivot-based segmentation (splits near real turning points ~42 & ~98, NOT fixed 35/105).
    2. Right wide two-way swing classified as TRADING_RANGE (NOT BROAD_BEAR_CHANNEL), unified with tr_start_idx & range_low.
    3. Unconfirmed DOUBLE_BOTTOM marked CANDIDATE (NOT CONFIRMED) and anchors the deeper low (~336-338).
    4. Unfilled gaps & major swings carry causal origin bar_idx for zero leftward backfilling.
    """
    import numpy as np
    import pandas as pd
    from src.chart_renderer import render_four_scale_charts

    rng = np.random.default_rng(7)
    waypoints = [
        (0, 440.0), (12, 412.0), (20, 422.0), (32, 345.0), (42, 298.0),
        (54, 338.0), (62, 322.0), (76, 376.0), (84, 360.0), (98, 416.0),
        (112, 338.0), (118, 388.0), (124, 430.5), (130, 392.0), (134, 344.0), (139, 375.0),
    ]
    xs = np.arange(140)
    base = np.interp(xs, [w[0] for w in waypoints], [w[1] for w in waypoints])

    rows = []
    cur_dt = datetime(2026, 5, 1, 20, 0, tzinfo=timezone.utc)
    for i in range(140):
        while cur_dt.weekday() >= 5:
            cur_dt += timedelta(days=1)
        c = float(base[i])
        prev_c = float(base[i - 1]) if i > 0 else c + 2.0
        o = prev_c + float(rng.normal(0, 1.5))
        if i == 135:
            o, c, h, l = 348.0, 351.0, 353.0, 344.5
        elif i == 136:
            o, c, h, l = 360.0, 366.0, 368.5, 358.5
        elif i == 137:
            o, c, h, l = 366.0, 370.0, 373.0, 364.0
        elif i == 138:
            o, c, h, l = 370.0, 372.5, 376.0, 367.5
        elif i == 139:
            o, c, h, l = 372.5, 375.0, 378.5, 370.0
        else:
            body_hi, body_lo = max(o, c), min(o, c)
            h = body_hi + abs(float(rng.normal(3.2, 1.2)))
            l = body_lo - abs(float(rng.normal(3.2, 1.2)))
        if i == 42:
            l = 298.0
        elif i == 112:
            l = 338.0
        elif i == 124:
            h = 430.5
        elif i == 134:
            l = 344.0
        rows.append(
            {
                "bar_close_utc": cur_dt,
                "open": round(o, 2),
                "high": round(h, 2),
                "low": round(l, 2),
                "close": round(c, 2),
                "volume": 1_000_000,
            }
        )
        cur_dt += timedelta(days=1)

    df_1d = pd.DataFrame(rows)
    df_1w = df_1d.iloc[::5].reset_index(drop=True)
    df_1h = df_1d.iloc[-80:].reset_index(drop=True)

    snap_1d = analyze_bpa_structure(df_1w, df_1d, "TSLA", htf_timeframe="1W", ltf_timeframe="1D")

    # 1. Real turning-point segmentation (not hardcoded 35 / 105)
    assert len(snap_1d.segments) == 3
    s0, s1, s2 = snap_1d.segments
    assert 38 <= s0.end_idx <= 48
    assert 92 <= s1.end_idx <= 104
    assert s0.cycle in ("SPIKE_BEAR", "TIGHT_BEAR_CHANNEL", "BROAD_BEAR_CHANNEL")
    # Business definition upgrade: segment [43..98] has 41% EMA touches & 64% overlap -> BROAD_BULL_CHANNEL (not TIGHT!)
    assert s1.cycle == "BROAD_BULL_CHANNEL"
    assert s2.cycle == "TRADING_RANGE"

    # 2. Business-spec upgrade (Al Brooks Core TR): anchor TR bounds on multi-touch core (`compute_core_tr_bounds`),
    #    trimming the single isolated 3-bar failed breakout spike (~437.35 at bar 124-125) back to the ~419.33 ceiling
    #    while preserving the multi-tested floor (`338.00`).
    assert snap_1d.ltf_market_cycle == "TRADING_RANGE"
    assert snap_1d.tr_start_idx == s2.start_idx
    assert snap_1d.range_low == pytest.approx(float(df_1d.iloc[snap_1d.tr_start_idx :]["low"].min()), abs=1e-4)
    raw_tr_max = float(df_1d.iloc[snap_1d.tr_start_idx :]["high"].max())
    assert snap_1d.core_tr_high == pytest.approx(snap_1d.range_high, abs=1e-4)
    assert 410.0 <= snap_1d.range_high < raw_tr_max - 5.0

    # 3. DOUBLE_BOTTOM at range top is downgraded to NEUTRAL CANDIDATE with blank targets
    db_list = [p for p in snap_1d.candidate_patterns if p.pattern_type == "DOUBLE_BOTTOM"]
    assert all(p.lifecycle_status == "CANDIDATE" and p.direction_hint == "NEUTRAL" for p in db_list)
    assert all(p.neckline_price is None and p.measured_move_target is None for p in db_list)

    # 4. Broken Higher High (bar 98 = 419.33, later exceeded by 430.50) MUST NOT be emitted as active MLH!
    assert snap_1d.major_lh_price is None or snap_1d.major_lh_price > 430.0
    assert snap_1d.open_gap_anchors, "Expected causal open_gap_anchors"
    assert all(0 <= ga.bar_idx < len(df_1d) and ga.edge_high >= ga.edge_low for ga in snap_1d.open_gap_anchors)
    assert any(ga.bar_idx == 135 and ga.direction == "UP" for ga in snap_1d.open_gap_anchors)

    # 5. Clean 4-scale render
    htf_anc = _extract_1d_anchors("TSLA", df_1d, snap_1d, ["TR_EXTREME"], BenchmarkContext(), None)
    snap_1h = analyze_bpa_structure(df_1d, df_1h, "TSLA", htf_timeframe="1D", ltf_timeframe="1H", htf_anchors=htf_anc)
    paths = render_four_scale_charts(df_1w, df_1d, df_1h, snap_1d, snap_1h, tmp_path, "tsla_v31", htf_anchors=htf_anc)
    assert len(paths) == 4
    assert all(p.exists() and p.stat().st_size > 10_240 for p in paths.values())


def test_candidate_never_reaches_pass2_prompt() -> None:
    """P0 regression: CANDIDATE patterns blank neckline/MM AND never appear in serialized Pass-2 prompt JSON."""
    import json
    from src.schemas import CandidatePattern

    cand = CandidatePattern(
        pattern_type="DOUBLE_BOTTOM",
        scale="MACRO",
        direction_hint="BULLISH",
        lifecycle_status="CANDIDATE",
        span_bars=25,
        confidence_geom=0.78,
        key_points=[(112, 338.0, "DB1"), (124, 430.5, "NECK"), (134, 344.0, "DB2")],
        neckline_price=430.5,
        measured_move_target=523.0,
        description="Unconfirmed DB candidate",
    )
    # P0 model_validator MUST blank targets on non-CONFIRMED patterns
    assert cand.neckline_price is None
    assert cand.measured_move_target is None

    cases = {meta.case_id: (meta, htf, ltf) for meta, htf, ltf in generate_poc1_golden_cases()}
    _, df_htf, df_ltf = cases["case_09_trap_tr_midline_chop"]
    snap = analyze_bpa_structure(df_htf, df_ltf, "TSLA")
    snap_with_cand = snap.model_copy(update={"candidate_patterns": [cand]})
    prompt_json = json.dumps(snap_with_cand.to_compact_prompt_dict(), ensure_ascii=False)
    assert "DOUBLE_BOTTOM" not in prompt_json
    assert "confidence_geom" not in prompt_json


def test_tsla_no_bullish_db_at_range_top() -> None:
    """P1 regression: TR bottom triple-test or range-top neckline MUST NEVER emit BULLISH DEVELOPING/CONFIRMED DB."""
    import numpy as np
    import pandas as pd

    rng = np.random.default_rng(11)
    # 3 tests near range bottom (338, 343, 341) with intermediate bounces to range top (~430)
    waypoints = [
        (0, 440.0), (20, 390.0), (42, 300.0), (70, 370.0), (92, 425.0),
        (104, 338.0), (112, 412.0), (120, 343.0), (128, 430.5), (134, 341.0), (139, 372.0),
    ]
    xs = np.arange(140)
    base = np.interp(xs, [w[0] for w in waypoints], [w[1] for w in waypoints])
    cur_dt = datetime(2026, 5, 1, 20, 0, tzinfo=timezone.utc)
    rows = []
    for i in range(140):
        c = float(base[i])
        o = float(base[i - 1]) if i > 0 else c + 2.0
        h = max(o, c) + abs(float(rng.normal(2.5, 0.7)))
        l = min(o, c) - abs(float(rng.normal(2.5, 0.7)))
        if i == 104:
            l = 338.0
        elif i == 120:
            l = 343.0
        elif i == 128:
            h = 430.5
        elif i == 134:
            l = 341.0
        rows.append({"bar_close_utc": cur_dt, "open": o, "high": h, "low": l, "close": c, "volume": 1000})
        cur_dt += timedelta(days=1)

    df_1d = pd.DataFrame(rows)
    df_1w = df_1d.iloc[::5].reset_index(drop=True)
    snap = analyze_bpa_structure(df_1w, df_1d, "TSLA", htf_timeframe="1W", ltf_timeframe="1D")
    bad_dbs = [
        p
        for p in snap.candidate_patterns
        if p.pattern_type == "DOUBLE_BOTTOM"
        and p.direction_hint == "BULLISH"
        and p.lifecycle_status in ("DEVELOPING", "CONFIRMED")
    ]
    assert bad_dbs == [], f"Unexpected bullish DEVELOPING/CONFIRMED DB at range top: {bad_dbs}"
    # Triple bottom test should divert cleanly to neutral RANGE_BOTTOM_RETEST or stay NEUTRAL CANDIDATE
    for p in snap.candidate_patterns:
        if p.pattern_type in ("DOUBLE_BOTTOM", "RANGE_BOTTOM_RETEST"):
            assert p.direction_hint == "NEUTRAL"
            assert p.lifecycle_status == "CANDIDATE"
            assert p.neckline_price is None and p.measured_move_target is None


def test_cycle_matches_last_segment() -> None:
    """P2 regression: Non-SPIKE ltf_market_cycle MUST match segments[-1].cycle (single source of truth)."""
    cases = {meta.case_id: (meta, htf, ltf) for meta, htf, ltf in generate_poc1_golden_cases()}
    for cid in ("case_03_wide_hl_double_bottom", "case_08_trap_fade_tight_bear_channel", "case_09_trap_tr_midline_chop"):
        _, htf, ltf = cases[cid]
        snap = analyze_bpa_structure(htf, ltf, cid)
        if snap.ltf_market_cycle not in ("SPIKE_BULL", "SPIKE_BEAR") and snap.segments:
            seg_len = snap.segments[-1].end_idx - snap.segments[-1].start_idx + 1
            if seg_len >= 20:
                assert snap.ltf_market_cycle == snap.segments[-1].cycle
                assert snap.cycle_segment_consistent is True


def test_open_gap_survives_beyond_24_bars() -> None:
    """P1 regression: Significant unfilled gaps older than 24 bars (e.g. bar 38) MUST survive with OPEN/TOUCHED states."""
    import numpy as np
    import pandas as pd

    cur_dt = datetime(2026, 3, 1, 20, 0, tzinfo=timezone.utc)
    rows = []
    # Bars 0..38: trade around 430..440
    for i in range(39):
        c = 435.0 + np.sin(i * 0.3) * 2.0
        rows.append({"bar_close_utc": cur_dt, "open": c - 0.5, "high": c + 2.0, "low": c - 2.0, "close": c, "volume": 1000})
        cur_dt += timedelta(days=1)
    # Bar 39: HUGE downward traditional open gap from low[38] ~ 433 down to high[39] = 415 (never filled!)
    rows.append({"bar_close_utc": cur_dt, "open": 414.0, "high": 415.0, "low": 405.0, "close": 408.0, "volume": 3000})
    cur_dt += timedelta(days=1)
    # Bars 40..139: trade in 340..400 (never reaches 415 -> bar 38 gap remains OPEN 100 bars later!)
    for i in range(40, 140):
        c = 370.0 + 20.0 * np.sin(i * 0.25)
        rows.append({"bar_close_utc": cur_dt, "open": c - 1.0, "high": c + 3.0, "low": c - 3.0, "close": c, "volume": 1000})
        cur_dt += timedelta(days=1)

    df_1d = pd.DataFrame(rows)
    df_1w = df_1d.iloc[::5].reset_index(drop=True)
    snap = analyze_bpa_structure(df_1w, df_1d, "TSLA", htf_timeframe="1W", ltf_timeframe="1D")
    old_gaps = [ga for ga in snap.open_gap_anchors if ga.bar_idx == 38 and ga.direction == "DOWN"]
    assert old_gaps, f"Expected bar-38 major gap to survive beyond 24 bars; got {snap.open_gap_anchors}"
    assert old_gaps[0].status == "OPEN"
    assert old_gaps[0].edge_low == pytest.approx(415.0, abs=0.5)
    assert old_gaps[0].edge_high > 430.0


def test_bilingual_mhl_mlh_preserved_and_neutral_never_maps_to_short() -> None:
    """Verify bilingual MHL主支撑/MLH主压力 labels on channel anchors and NEUTRAL safety in validator/offline provider."""
    from src.llm_vision import OfflineHeuristicAnalyst
    from src.schemas import CandidatePattern

    cases = {meta.case_id: (meta, htf, ltf) for meta, htf, ltf in generate_poc1_golden_cases()}
    _, htf, ltf = cases["case_08_trap_fade_tight_bear_channel"]
    snap = analyze_bpa_structure(htf, ltf, "ES", htf_timeframe="1W", ltf_timeframe="1D")
    htf_anc = _extract_1d_anchors("ES", ltf, snap, ["CHANNEL_PULLBACK"], BenchmarkContext(), None)
    major_labels = [a.label for a in htf_anc.anchor_lines if a.kind in ("1D_MAJOR_HL", "1D_MAJOR_LH")]
    assert all(("MHL主支撑" in lbl or "MLH主压力" in lbl) for lbl in major_labels)

    # Neutral RANGE_BOTTOM_RETEST / DOUBLE_BOTTOM must NEVER be turned into SHORT by OfflineHeuristicAnalyst
    _, h9, l9 = cases["case_09_trap_tr_midline_chop"]
    snap_tr = analyze_bpa_structure(h9, l9, "TR_NEU")
    neutral_db = CandidatePattern(
        pattern_type="DOUBLE_BOTTOM",
        scale="MACRO",
        direction_hint="NEUTRAL",
        lifecycle_status="CANDIDATE",
        span_bars=22,
        confidence_geom=0.6,
        key_points=[(110, 95.0, "DB1"), (122, 105.0, "NECK"), (134, 95.5, "DB2")],
        description="Neutral range bottom test",
    )
    snap_tr_mod = snap_tr.model_copy(update={"candidate_patterns": [neutral_db]})
    setup, _ = OfflineHeuristicAnalyst().analyze("rules", snap_tr_mod, [])
    assert setup.direction != "SHORT", f"NEUTRAL pattern must never map to SHORT; got {setup}"


@pytest.mark.asyncio
async def test_analyze_stock_charts_end_to_end_smoke_with_cycle_uncertain(tmp_path: Path) -> None:
    """End-to-end /analyze smoke test with cycle_uncertain=True:
    1. No Pydantic/runtime exception in chart render, router, Pass-2 prompt packing, or HTML card.
    2. Pass-2 receives UNCERTAIN (never a hard directional channel) and Telegram header displays 结构未定.
    3. Real AlBrooksHardValidator refuses to relax R:R to 1.0R and blocks mid-range setups into WAIT.
    """
    import json
    from src.chart_renderer import render_four_scale_charts
    from src.pa_assistant import _FridayStockSetupPlan
    from src.validator import AlBrooksHardValidator, load_valid_rule_ids

    root = Path(__file__).resolve().parents[1]
    rules_path = root / "rules" / "al_brooks_core.md"
    cases = {meta.case_id: (meta, htf, ltf) for meta, htf, ltf in generate_poc1_golden_cases()}
    # Business definition upgrade: case_03 is now stably BROAD_BEAR_CHANNEL; use boundary-uncertain case_06
    _, df_htf, df_ltf = cases["case_06_tr_failed_breakdown_blshs"]
    snap_1d = analyze_bpa_structure(df_htf, df_ltf, "ES", htf_timeframe="1W", ltf_timeframe="1D")
    assert snap_1d.cycle_uncertain is True

    htf_anc = _extract_1d_anchors(
        symbol="ES",
        df_1d=df_ltf,
        snap_1d=snap_1d,
        candidate_zone_types=["TR_EXTREME"],
        benchmark_ctx=BenchmarkContext(),
        days_to_earnings=None,
    )
    # Build a cycle_uncertain 1H snapshot with mid-range position (0.48) and nominal BROAD_BULL_CHANNEL
    # to prove validator NEVER treats cycle_uncertain as a directional channel!
    _, h2_htf, h2_ltf = cases["case_02_bull_channel_h2_pullback"]
    snap_1h_raw = analyze_bpa_structure(df_ltf, h2_ltf, "ES", htf_timeframe="1D", ltf_timeframe="1H", htf_anchors=htf_anc)
    snap_1h = snap_1h_raw.model_copy(
        update={
            "ltf_market_cycle": "BROAD_BULL_CHANNEL",
            "cycle_uncertain": True,
            "range_position_pct": 0.48,
        }
    )
    chart_paths = render_four_scale_charts(df_htf, df_ltf, h2_ltf, snap_1d, snap_1h, tmp_path, "es_uncertain", htf_anchors=htf_anc)
    assert len(chart_paths) == 4

    px = snap_1h.current_price
    atr = snap_1h.atr_20_ltf
    # Aggressive LONG with 1.50R in mid-range: would pass on certain channel, MUST be blocked on cycle_uncertain!
    aggressive_verdict = _FridayStockChartVerdict(
        verdict_action="LONG",
        one_line_verdict_zh="尝试顺势低吸做多。",
        chart_facts_zh="价格在日线大区间中游横盘震荡，短周期出现局部反弹阳线。",
        brooks_breakdown=[
            "结构边界尚未彻底明朗，需以保守风控评估盈亏比与区间位置。",
            "若处于震荡中部或无法满足高盈亏比空间，应由硬校验直接拦回观望。",
        ],
        setup_plan=_FridayStockSetupPlan(
            setup_name="Bull H2",
            entry_type="STOP",
            entry_price=round(px, 4),
            entry_zone_low=round(px - 0.05 * atr, 4),
            entry_zone_high=round(px + 0.05 * atr, 4),
            stop_loss=round(px - 1.0 * atr, 4),
            take_profit_1=round(px + 1.55 * atr, 4),
            invalidation_condition_zh=f"1H 收破 {px - 1.0 * atr:.2f} 失效",
        ),
        bull_trigger_zh="站稳区间上沿外侧并出现强跟随阳线。",
        bear_trigger_zh="跌破区间下沿并出现连续阴线实体。",
        discipline_note_zh="结构未定时按震荡保守标准执行，绝不降低盈亏比门槛。",
        matched_rule_ids=["BPA-EXT-002"],
        cited_cards=[],
    )

    dummy_runner = _DummyRunner(aggressive_verdict)
    validator = AlBrooksHardValidator(valid_rule_ids=load_valid_rule_ids(rules_path), min_swing_rr=2.0, min_with_trend_rr=1.0)
    assistant = FridayPAAssistant(
        api_key="test-key",
        runner=dummy_runner,  # type: ignore[arg-type]
        knowledge_router=KnowledgeRouter(root),
        validator=validator,
    )
    bundle = KnowledgeBundle(
        bundle_id="v3-uncertain-smoke",
        operating_mode="STAGE2_1H_DRILLDOWN",
        constitution_text="test",
        selected_cards=[],
        visual_cases=[],
        total_tokens_est=0,
    )

    res = await assistant.analyze_stock_charts(
        symbol="ES",
        run_id="run-uncertain-smoke",
        snapshot_1d=snap_1d,
        snapshot_1h=snap_1h,
        stage1_status="CANDIDATE_ACTIVE",
        stage1_reason="uncertain smoke",
        forbidden_directions=[],
        chart_paths=chart_paths,
        knowledge_bundle=bundle,
    )
    # 1. Prompt payload sent to Pass-2 carries UNCERTAIN cleanly
    inputs_blob = "\n".join(str(item.get("text", "")) for item in dummy_runner.last_inputs if item.get("type") == "text")
    assert '"cycle": "UNCERTAIN"' in inputs_blob
    assert '"ltf_market_cycle": "UNCERTAIN"' in inputs_blob
    # 2. Layer-3 validator blocks BOTH mid-range chase & sub-2R relaxation -> forced downgrade to WAIT
    assert res.verdict_action == "WAIT"
    assert res.validator_downgraded is True
    issues_joined = " | ".join(res.validator_issues)
    assert "BPA-NEV-003" in issues_joined
    assert "BPA-EXT-002" in issues_joined
    assert "结构未定" in res.html_card
    assert "原拟做多结构未通过 Layer-3 硬校验" in res.html_card


def test_chart_renderer_english_abbr_no_prices_mm_ruler_and_no_key_levels(tmp_path: Path) -> None:
    """Verify the chart simplification upgrade end-to-end:
    1) Zero Chinese characters on any chart panel (1D Context, 1H Drilldown, 3-scale composite);
    2) Structural line labels carry pure English PA abbreviations with NO price numbers;
    3) MM renders as an in-place 3-bar uniform-color 3-line ruler (0 / 0.5 / 1) with ONLY target `1` labeled `MM`;
    4) Speculative TR-height MM is NOT drawn while price stays INSIDE a TRADING_RANGE;
    5) Unverified horizontal_key_levels are NEVER rendered on the chart."""
    import re
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import pandas as pd

    from src.chart_renderer import (
        _plot_1h_drilldown_panel,
        _plot_context_panel,
        render_three_scale_charts,
    )
    from src.schemas import AnchorLine, HorizontalKeyLevel, HTFAnchors

    root = Path(__file__).resolve().parents[1]
    aapl_path = root / "data/holdout_v2/set_a_data/A17_AAPL_1D_2024-04-19.parquet"
    if aapl_path.exists():
        df_1d = pd.read_parquet(aapl_path)
        df_1d.columns = [c.lower() for c in df_1d.columns]
    else:
        cases = {meta.case_id: (meta, htf, ltf) for meta, htf, ltf in generate_poc1_golden_cases()}
        _, _, df_1d = cases["case_01_strong_bull_bo_follow_through"]

    snap_1d = analyze_bpa_structure(df_1d, df_1d, "AAPL", htf_timeframe="1W", ltf_timeframe="1D")
    # Inject a synthetic REACTED HorizontalKeyLevel to prove the renderer strictly ignores it!
    fake_kl = HorizontalKeyLevel(
        price=round(float(df_1d["close"].median()), 2),
        origin_bar_idx=10,
        last_touch_bar_idx=max(12, len(df_1d) - 2),
        state="REACTED",
        reaction_direction="BULL_REACTION",
        reaction_count=6,
        touch_count=6,
        flip_verified=True,
    )
    snap_with_kl = snap_1d.model_copy(update={"horizontal_key_levels": [fake_kl]})

    fig, ax = plt.subplots(figsize=(14, 7.6), dpi=120)
    _plot_context_panel(ax, df_1d, snap_with_kl)
    texts = [t.get_text() for t in ax.texts]
    title = ax.get_title()
    # 1) Zero CJK anywhere
    assert not any(re.search(r"[\u4e00-\u9fff]", s) for s in texts + [title]), f"Unexpected CJK on chart: {texts} | {title}"
    # 2) Zero Key Level labels or purple KL lines
    assert not any("KL" in s or "关键位" in s for s in texts), f"Key level leaked onto chart: {texts}"
    assert not any(ln.get_color() == "#6D28D9" for ln in ax.lines), "Purple horizontal key level line should not be drawn"

    if aapl_path.exists():
        # 3) Verify pure Al Brooks English PA tags (BO/NL, zero non-Brooks 'BOS', zero GAP text lines) & translucent gap boxes
        assert "BO Dn?" in texts, f"Expected Day-1 breakout below true neckline 167.11 labeled 'BO Dn?', got {texts}"
        assert "BO/NL" in texts, f"Expected broken DT neckline labeled 'BO/NL', got {texts}"
        assert not any(s in {"GAP", "GAP(T)"} for s in texts), f"GAP should render as pure translucent box with no line/text: {texts}"
        assert not any("BOS" in s for s in texts), f"Non-Al-Brooks term 'BOS' should not appear: {texts}"
        # Verify translucent gap boxes exist on ax.patches (borderless shaded rectangles behind candles)
        import matplotlib.patches as mpatches
        gap_boxes = [
            p for p in ax.patches
            if isinstance(p, mpatches.Rectangle)
            and p.get_alpha() is not None
            and 0.10 <= float(p.get_alpha()) <= 0.30
            and abs(float(p.get_zorder()) - 1.5) < 1e-6
        ]
        assert len(gap_boxes) >= 1, f"Expected >=1 translucent gap zone Rectangle patch, found {len(gap_boxes)}"
        assert "MM" in texts
        assert texts.count("MM") == 1, f"Expected ONLY target 1 labeled 'MM' (zero labels on 0/0.5), got {texts}"
        # Inline BO/NL and MM tags must be non-bold (regular weight) so they never look chunky or occlude candles
        for t_obj in ax.texts:
            if t_obj.get_text() in {"BO/NL", "MM"}:
                assert t_obj.get_fontweight() in ("normal", 400), f"Expected non-bold tag {t_obj.get_text()!r}, got {t_obj.get_fontweight()}"
        structural_tags = [
            s for s in texts
            if s != title
            and not re.fullmatch(r"\s*\d+\.\d+\s*", s)
            and "EMA20" not in s
            and " · " not in s
        ]
        for s in structural_tags:
            if s in {"DT1", "DT2", "DB1", "DB2", "50%", "61.8%"}:
                continue
            assert not re.search(r"\d+\.\d+", s), f"Price number leaked onto structural label: {s!r}"

        # Verify 3 sky-blue 3-bar MM lines match FULL Double Top height (178.67 -> 167.11 -> 155.55) == Engine & AI MM[0]!
        mm_lines = [
            ln for ln in ax.lines
            if ln.get_color() == "#0284C7"
            and len(ln.get_xdata()) == 2
            and abs(float(ln.get_ydata()[0]) - float(ln.get_ydata()[1])) < 1e-6
            and abs((float(ln.get_xdata()[1]) - float(ln.get_xdata()[0])) - 3.0) < 1e-3
        ]
        assert len(mm_lines) == 3, f"Expected 3 horizontal 3-bar sky-blue MM ruler lines (0/0.5/1), found {len(mm_lines)}"
        ys_mm = sorted(float(ln.get_ydata()[0]) for ln in mm_lines)
        ai_mm0 = snap_1d.to_compact_prompt_dict()["measured_moves"][0]["price"]
        assert abs(ys_mm[2] - 178.67) < 0.05, f"Expected AAPL DT MM 0.0 at 178.67, got {ys_mm}"
        assert abs(ys_mm[1] - 167.11) < 0.05, f"Expected AAPL DT MM 0.5 at BO/NL 167.11, got {ys_mm}"
        assert abs(ys_mm[0] - 155.55) < 0.05, f"Expected AAPL DT MM 1.0 at 155.55, got {ys_mm}"
        assert abs(ys_mm[0] - ai_mm0) < 1e-3, f"Chart MM ({ys_mm[0]}) != AI prompt MM[0] ({ai_mm0})"
        assert abs((ys_mm[2] - ys_mm[1]) - (ys_mm[1] - ys_mm[0])) < 1e-2, f"MM ruler lines not equidistant: {ys_mm}"
        n_vis = min(100, len(df_1d))
        assert all(float(ln.get_xdata()[1]) < n_vis - 2.5 for ln in mm_lines), "MM ruler should sit in-place, not in right margin"
    plt.close(fig)

    # 4) Verify TR-inside suppresses speculative TR-height MM & 1H drilldown translates Chinese AnchorLine labels to English
    nq_path = root / "data/holdout_v2/set_a_data/A09_NQ_F_1H_2024-11-26.parquet"
    if nq_path.exists():
        df_1h = pd.read_parquet(nq_path)
        df_1h.columns = [c.lower() for c in df_1h.columns]
        snap_1h = analyze_bpa_structure(df_1h, df_1h, "NQ=F", htf_timeframe="1D", ltf_timeframe="1H")
        fig2, ax2 = plt.subplots(figsize=(14, 7.6), dpi=120)
        _plot_context_panel(ax2, df_1h, snap_1h)
        texts_tr = [t.get_text() for t in ax2.texts]
        assert "MM" not in texts_tr, f"Speculative TR-height MM should not render when price is INSIDE range: {texts_tr}"
        assert not any(re.search(r"[\u4e00-\u9fff]", s) for s in texts_tr), f"CJK found on 1H context: {texts_tr}"
        plt.close(fig2)

        c_last = float(df_1h["close"].iloc[-1])
        htf_anc = HTFAnchors(
            symbol="NQ=F",
            as_of_1d_close_utc=datetime(2024, 11, 26, 21, 0, tzinfo=timezone.utc),
            htf_1w_cycle="TIGHT_BULL_CHANNEL",
            htf_1d_cycle="BROAD_BULL_CHANNEL",
            always_in_1d="ALWAYS_IN_LONG",
            anchor_lines=[
                AnchorLine(kind="1D_BO_POINT", price=round(c_last * 0.996, 2), label="1D 突破回踩点"),
                AnchorLine(kind="1D_MAJOR_HL", price=round(c_last * 0.992, 2), label="MHL主支撑"),
            ],
        )
        fig3, ax3 = plt.subplots(figsize=(14, 7.6), dpi=120)
        _plot_1h_drilldown_panel(ax3, df_1h, snap_1h, htf_anchors=htf_anc)
        texts_1h = [t.get_text() for t in ax3.texts]
        assert not any(re.search(r"[\u4e00-\u9fff]", s) for s in texts_1h + [ax3.get_title()]), f"CJK found on 1H drilldown: {texts_1h}"
        assert "1D BO" in texts_1h and "1D MHL" in texts_1h
        plt.close(fig3)

    # 5) 3-scale composite smoke check
    paths = render_three_scale_charts(df_1d, df_1d, snap_1d, tmp_path, "en_mm_smoke")
    assert paths["combined"].exists() and paths["combined"].stat().st_size > 10_000


def test_hs_dual_mm1_mm2_distinct_color_rulers() -> None:
    """Confirmed H&S charts MUST render TWO distinct-color 3-bar rulers (0 / 0.5 / 1):
    - MM1 (RS -> NL, Sky Blue `#0284C7`, muted `#94A3B8` when REACHED as `MM1✓`), anchored near RS
    - MM2 (H -> NL, Plum-Magenta `#A21CAF`), anchored near H, horizontally separated >= 5 bars."""
    import re
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import pandas as pd
    from src.bpa_engine import analyze_bpa_structure
    from src.chart_renderer import MM2_COLOR, MM_COLOR, _plot_context_panel

    root = Path(__file__).resolve().parents[1]
    iwm_path = root / "data/holdout_v2/set_a_data/A19_IWM_1D_2023-09-29.parquet"
    if iwm_path.exists():
        df_iwm = pd.read_parquet(iwm_path)
        df_iwm.columns = [c.lower() for c in df_iwm.columns]
        snap_iwm = analyze_bpa_structure(df_iwm, df_iwm, "IWM", htf_timeframe="1W", ltf_timeframe="1D")
        fig, ax = plt.subplots(figsize=(14.2, 7.6), dpi=120)
        _plot_context_panel(ax, df_iwm, snap_iwm)
        texts = [t.get_text() for t in ax.texts]
        assert not any(re.search(r"[\u4e00-\u9fff]", s) for s in texts + [ax.get_title()])
        assert texts.count("MM1") == 1, f"Expected single MM1 label, got {texts}"
        assert texts.count("MM2") == 1, f"Expected single MM2 label, got {texts}"
        assert "MM" not in texts, f"Dual H&S should label MM1 & MM2 (not bare MM): {texts}"
        for t_obj in ax.texts:
            if t_obj.get_text() in {"MM1", "MM2"}:
                assert t_obj.get_fontweight() in ("normal", 400)

        def _rulers_by_color(hex_col: str) -> list[tuple[float, float]]:
            out = []
            for ln in ax.lines:
                if ln.get_color() == hex_col and len(ln.get_xdata()) == 2:
                    x0, x1 = float(ln.get_xdata()[0]), float(ln.get_xdata()[1])
                    y0, y1 = float(ln.get_ydata()[0]), float(ln.get_ydata()[1])
                    if abs(y0 - y1) < 1e-6 and abs((x1 - x0) - 3.0) < 1e-3:
                        out.append((0.5 * (x0 + x1), y0))
            return out

        r1 = _rulers_by_color(MM_COLOR)
        r2 = _rulers_by_color(MM2_COLOR)
        assert len(r1) == 3, f"Expected 3 sky-blue 3-bar lines for MM1, found {r1}"
        assert len(r2) == 3, f"Expected 3 plum-magenta 3-bar lines for MM2, found {r2}"
        ys1 = sorted(y for _, y in r1)
        ys2 = sorted(y for _, y in r2)
        xc1, xc2 = r1[0][0], r2[0][0]
        assert abs(xc1 - xc2) >= 5.0, f"MM1 ({xc1}) and MM2 ({xc2}) must be horizontally separated"
        assert xc1 > xc2, f"MM1 ({xc1}, near RS) should sit to the right of MM2 ({xc2}, near H)"
        assert abs(ys1[2] - 191.86) < 0.05 and abs(ys1[1] - 181.165) < 0.05 and abs(ys1[0] - 170.47) < 0.05
        assert abs(ys2[2] - 198.75) < 0.05 and abs(ys2[1] - 181.165) < 0.05 and abs(ys2[0] - 163.58) < 0.05
        ai_mms = snap_iwm.to_compact_prompt_dict()["measured_moves"]
        assert abs(ys1[0] - ai_mms[0]["price"]) < 1e-3
        assert abs(ys2[0] - ai_mms[1]["price"]) < 1e-3
        plt.close(fig)

    amd_path = root / "data/holdout_v2/set_a_data/A16_AMD_1D_2024-04-26.parquet"
    if amd_path.exists():
        df_amd = pd.read_parquet(amd_path)
        df_amd.columns = [c.lower() for c in df_amd.columns]
        snap_amd = analyze_bpa_structure(df_amd, df_amd, "AMD", htf_timeframe="1W", ltf_timeframe="1D")
        fig2, ax2 = plt.subplots(figsize=(14.2, 7.6), dpi=120)
        _plot_context_panel(ax2, df_amd, snap_amd)
        texts2 = [t.get_text() for t in ax2.texts]
        assert "MM1✓" in texts2 and "MM2" in texts2, f"Expected reached MM1✓ + active MM2 on AMD A16, got {texts2}"
        plt.close(fig2)


def test_prior_tr_box_requires_card_47_01_multi_touch_validation() -> None:
    """Prior TR dashed box MUST reject 1-touch downward drifts (GOOGL) and single-peak arches (A12 META)
    while preserving genuine multi-touch horizontal Prior TRs (A02 ES=F 1D, A07 ES=F 1H)."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import pandas as pd
    from src.bpa_engine import analyze_bpa_structure
    from src.chart_renderer import _plot_context_panel

    root = Path(__file__).resolve().parents[1]

    def _rendered_texts(df_in: pd.DataFrame, sym: str, tf: str) -> list[str]:
        df_c = df_in.tail(220).reset_index(drop=True) if len(df_in) > 220 else df_in.reset_index(drop=True)
        df_c.columns = [c.lower() for c in df_c.columns]
        snap = analyze_bpa_structure(df_c, df_c, sym, htf_timeframe="1W" if tf == "1D" else "1D", ltf_timeframe=tf)
        fig, ax = plt.subplots(figsize=(14.0, 7.6), dpi=120)
        _plot_context_panel(ax, df_c, snap, show_bars=100)
        texts = [t.get_text() for t in ax.texts]
        plt.close(fig)
        return texts

    # 1) GOOGL cached yfinance: fake 1-touch drift Prior TR must NOT render; Pre-Gap TR stays intact
    googl_path = root / "data/kl_backtest_cache/ohlcv/GOOGL.parquet"
    if googl_path.exists():
        tx_g = _rendered_texts(pd.read_parquet(googl_path), "GOOGL", "1D")
        assert "Prior TR" not in tx_g, f"Fake 1-touch Prior TR should be filtered on GOOGL: {tx_g}"
        assert "Pre-Gap TR" in tx_g, f"Genuine Pre-Gap TR should remain on GOOGL: {tx_g}"

    # 2) A12 META: fake single-peak arch Prior TR must NOT render; Pre-Gap TR stays intact
    meta_path = root / "data/holdout_v2/set_a_data/A12_META_1D_2022-11-18.parquet"
    if meta_path.exists():
        tx_m = _rendered_texts(pd.read_parquet(meta_path), "META", "1D")
        assert "Prior TR" not in tx_m, f"Fake single-peak Prior TR should be filtered on A12 META: {tx_m}"
        assert "Pre-Gap TR" in tx_m, f"Genuine Pre-Gap TR should remain on A12 META: {tx_m}"

    # 3) A02 ES=F 1D & A07 ES=F 1H: genuine multi-touch horizontal Prior TRs MUST stay rendered
    a02_path = root / "data/holdout_v2/set_a_data/A02_ES_F_1D_2023-06-30.parquet"
    if a02_path.exists():
        tx_a02 = _rendered_texts(pd.read_parquet(a02_path), "ES=F", "1D")
        assert "Prior TR" in tx_a02, f"Genuine horizontal Prior TR must remain on A02 ES=F: {tx_a02}"

    a07_path = root / "data/holdout_v2/set_a_data/A07_ES_F_1H_2024-11-15.parquet"
    if a07_path.exists():
        tx_a07 = _rendered_texts(pd.read_parquet(a07_path), "ES=F", "1H")
        assert "Prior TR" in tx_a07, f"Genuine horizontal Prior TR must remain on A07 ES=F: {tx_a07}"
