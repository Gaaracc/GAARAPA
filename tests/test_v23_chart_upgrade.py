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

    async def run_structured(
        self,
        *,
        system_instruction: str,
        inputs: list[dict[str, Any]],
        schema_cls: Any,
        run_id: str = "",
    ) -> tuple[Any, str, int]:
        self.last_system_instruction = system_instruction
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
