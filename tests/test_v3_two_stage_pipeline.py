"""M3 Unit Tests: Strict Two-Stage Isolated AI Pipeline, 3-Stage Independent Caching,
`--fresh` History Preservation, Pass-2 Anti-Resurrection Gate, Direction Consistency,
Pass-1 Timeout/503 Fallback to 1A+1B Chart, and Full JSONL Audit Telemetry.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from src.annotation_cache import AnnotationAuditLogger, AnnotationStageCache
from src.bpa_engine import analyze_bpa_structure
from src.chart_protocol import (
    AnchorRef,
    AnnotationProposalBatch,
    ClaimedPatternRef,
    StructureProposal,
)
from src.chart_renderer import render_1h_verified_drilldown_chart
from src.knowledge.models import ContextFingerprint
from src.knowledge.router import KnowledgeRouter
from src.objective_facts import build_standardized_bar_window, compute_objective_facts
from src.pa_assistant import (
    FridayPAAssistant,
    _FridayConditionalPlan,
    _FridayStockChartVerdict,
)
from src.validator import AlBrooksHardValidator, load_valid_rule_ids

PROJECT_ROOT = Path(__file__).resolve().parents[1]
UTC = timezone.utc


def _make_es_1h_double_top_df() -> tuple[pd.DataFrame, pd.DataFrame]:
    """Construct realistic 1D + 1H ES=F frames ending with a clean verifiable micro_double_top."""
    from zoneinfo import ZoneInfo

    ny = ZoneInfo("America/New_York")
    # 40 daily bars
    d0 = datetime(2026, 2, 20, 16, 0, tzinfo=ny)
    d_rows = []
    px = 5920.0
    for i in range(40):
        ts = (d0 + timedelta(days=i)).astimezone(UTC)
        o = px
        c = px + 2.0
        d_rows.append({"bar_close_utc": ts, "open": o, "high": max(o, c) + 8.0, "low": min(o, c) - 8.0, "close": c, "volume": 100000})
        px = c
    df_1d = pd.DataFrame(d_rows)

    # 30 hourly RTH bars ending with clean DT at B-7 (6020.0) & B-2 (6019.5)
    h_rows = []
    # First 18 warmup bars drifting 5975 -> 5985
    start_dt = datetime(2026, 4, 2, 10, 30, tzinfo=ny)
    for i in range(18):
        ts = (start_dt + timedelta(hours=i)).astimezone(UTC)
        o = 5975.0 + i * 0.4
        c = o + (1.0 if i % 2 == 0 else -0.3)
        h_rows.append({"bar_close_utc": ts, "open": o, "high": max(o, c) + 2.0, "low": min(o, c) - 2.0, "close": c, "volume": 5000})

    # Last 12 bars: exact verifiable micro_double_top at B-7 and B-2
    tail_ohlc = [
        (5982.0, 5988.0, 5980.0, 5987.0),  # B-11
        (5987.0, 5996.0, 5986.0, 5995.0),  # B-10
        (5995.0, 6005.0, 5994.0, 6004.0),  # B-9
        (6004.0, 6014.0, 6003.0, 6013.0),  # B-8
        (6013.0, 6020.0, 6012.0, 6017.0),  # B-7 peak 1
        (6017.0, 6018.0, 6013.0, 6014.0),  # B-6
        (6014.0, 6015.0, 6011.0, 6012.5),  # B-5 pullback low
        (6012.5, 6016.0, 6012.0, 6015.5),  # B-4
        (6015.5, 6018.5, 6014.5, 6018.0),  # B-3
        (6018.0, 6019.5, 6015.0, 6016.0),  # B-2 peak 2
        (6016.0, 6016.5, 6013.0, 6014.0),  # B-1
        (6014.0, 6015.0, 6011.5, 6012.0),  # B0
    ]
    day_end = datetime(2026, 4, 8, 10, 30, tzinfo=ny)
    for k, (o, h, l, c) in enumerate(tail_ohlc):
        ts = (day_end + timedelta(hours=k)).astimezone(UTC)
        h_rows.append({"bar_close_utc": ts, "open": o, "high": h, "low": l, "close": c, "volume": 6000})

    return df_1d, pd.DataFrame(h_rows)


def _clean_wait_verdict(
    *,
    one_line: str = "价格在区间上沿受阻，等待清晰信号柱确认。",
    facts: str = "当前运行于前期高点附近，末端 K 线收阴回落。",
    claimed: list[ClaimedPatternRef] | None = None,
) -> _FridayStockChartVerdict:
    return _FridayStockChartVerdict(
        verdict_action="WAIT",
        one_line_verdict_zh=one_line,
        chart_facts_zh=facts,
        brooks_breakdown=["等待收破关键低点确认。", "严格遵守 80-20 惯性与反追单纪律。"],
        bull_trigger_zh="强阳实体收稳前高上方。",
        bear_trigger_zh="强阴收破 B0 低点下方。",
        discipline_note_zh="不追单，严守结构失效位纪律。",
        cited_cards=[],
        claimed_patterns=claimed or [],
    )


@pytest.mark.asyncio
async def test_v3_two_stage_isolation_data_only_and_cache_plus_fresh(tmp_path: Path) -> None:
    df_1d, df_1h = _make_es_1h_double_top_df()
    snap_1h = analyze_bpa_structure(df_1d, df_1h, "ES=F", "1D", "1H", is_etf=True)
    win_1h = build_standardized_bar_window(df_1h, symbol="ES=F", timeframe="1H", session_mode="ETH")
    facts_1h = compute_objective_facts(win_1h, df_1d=df_1d)

    fake_png = tmp_path / "1h.png"
    fake_png.write_bytes(b"\x89PNG\r\n\x1a\nfake-bytes-for-test")

    recorded_calls: list[dict[str, Any]] = []

    class _TwoStageStubRunner:
        async def run_structured(self, *, system_instruction, inputs, schema_cls, run_id=None) -> tuple[Any, str, int]:
            recorded_calls.append({"schema": schema_cls.__name__, "inputs": inputs, "run_id": run_id})
            if schema_cls is AnnotationProposalBatch:
                # Pass-1 proposes: 1 valid micro_double_top (PASS), 1 fake micro_double_bottom (REJECT),
                # 1 BORDERLINE trendline, 1 unknown_structure
                return (
                    AnnotationProposalBatch(
                        annotations=[
                            StructureProposal(
                                type="micro_double_top",
                                anchors=[
                                    AnchorRef(bar_id="B-7", field="high", role="peak_1"),
                                    AnchorRef(bar_id="B-2", field="high", role="peak_2"),
                                ],
                                grade="CLEAR",
                                evidence=["SECRET_P1_DT_REASON"],
                            ),
                            StructureProposal(
                                type="micro_double_bottom",
                                anchors=[
                                    AnchorRef(bar_id="B-5", field="low", role="t1"),
                                    AnchorRef(bar_id="B-3", field="low", role="t2"),
                                ],
                                grade="CLEAR",
                                evidence=["SECRET_REJECTED_FAKE_DB_REASON"],
                            ),
                            StructureProposal(
                                type="trendline",
                                anchors=[
                                    AnchorRef(bar_id="B-10", field="low", role="t1"),
                                    AnchorRef(bar_id="B-4", field="low", role="t2"),
                                ],
                                grade="BORDERLINE",
                                evidence=["SECRET_BORDERLINE_TL"],
                            ),
                            StructureProposal(type="unknown_structure", anchors=[], grade="UNCERTAIN"),
                        ]
                    ),
                    "stub-p1",
                    15,
                )
            # Pass-2 references ONLY ann_001 (micro_double_top)
            return (
                _clean_wait_verdict(
                    one_line="已验微双顶压制，等待跌破确认。",
                    facts="价格在 B-7 与 B-2 形成微双顶压制。",
                    claimed=[ClaimedPatternRef(annotation_id="ann_001", type="micro_double_top")],
                ),
                "stub-p2",
                20,
            )

    cache = AnnotationStageCache(cache_path=tmp_path / "stage_cache.json")
    audit_path = tmp_path / "pa_annotation_audit.jsonl"
    audit = AnnotationAuditLogger(log_path=audit_path)
    router = KnowledgeRouter(PROJECT_ROOT)
    bundle = router.route(
        ContextFingerprint(
            operating_mode="STAGE2_1H_DRILLDOWN",
            market_cycle=snap_1h.ltf_market_cycle,
            candidate_patterns=["DOUBLE_TOP"],
            active_flags=["EVAL_SIGNAL_BAR"],
        )
    )
    validator = AlBrooksHardValidator(valid_rule_ids=load_valid_rule_ids(PROJECT_ROOT / "rules" / "al_brooks_core.md"))
    assistant = FridayPAAssistant(
        api_key="test-key",
        runner=_TwoStageStubRunner(),  # type: ignore[arg-type]
        knowledge_router=router,
        validator=validator,
        v3_annotation_mode="manual_only",
        pass2_vision_mode="data_only",
        stage_cache=cache,
        annotation_audit_logger=audit,
    )

    # Run 1: executes Pass-1 + Verifier + Pass-2
    res1 = await assistant.analyze_stock_charts(
        symbol="ES=F",
        run_id="run-1",
        snapshot_1d=None,
        snapshot_1h=snap_1h,
        stage1_status="CANDIDATE_ACTIVE",
        stage1_reason="test",
        forbidden_directions=[],
        chart_paths={"1h_drill": fake_png},
        knowledge_bundle=bundle,
        objective_facts_text=facts_1h.to_prompt_text(),
        bar_window_1h=win_1h,
        enable_v3_two_stage=True,
    )
    assert len(recorded_calls) == 2
    assert res1.pass1_cache_hit is False
    assert res1.pass2_cache_hit is False
    assert len(res1.verified_annotations) == 1
    assert res1.verified_annotations[0].annotation_id == "ann_001"
    assert res1.registry_violations == []

    # Verify STRICT PASS-2 ISOLATION:
    p2_call = recorded_calls[1]
    p2_inputs = p2_call["inputs"]
    # 1. data_only mode attaches ZERO images to Pass-2!
    assert len(p2_inputs) == 1 and p2_inputs[0]["type"] == "text"
    p2_text = p2_inputs[0]["text"]
    # 2. Pass-2 sees verified ann_001, NEVER rejected fake DB or Pass-1 reasoning!
    assert "ann_001" in p2_text
    assert "SECRET_REJECTED_FAKE_DB_REASON" not in p2_text
    assert "SECRET_BORDERLINE_TL" not in p2_text
    assert "SECRET_P1_DT_REASON" not in p2_text

    # Run 2 (same closed bar, same versions): EXACT CACHE HIT (0 new LLM calls!)
    res2 = await assistant.analyze_stock_charts(
        symbol="ES=F",
        run_id="run-2",
        snapshot_1d=None,
        snapshot_1h=snap_1h,
        stage1_status="CANDIDATE_ACTIVE",
        stage1_reason="test",
        forbidden_directions=[],
        chart_paths={"1h_drill": fake_png},
        knowledge_bundle=bundle,
        objective_facts_text=facts_1h.to_prompt_text(),
        bar_window_1h=win_1h,
        enable_v3_two_stage=True,
    )
    assert len(recorded_calls) == 2  # Zero extra LLM calls!
    assert res2.pass1_cache_hit is True
    assert res2.pass2_cache_hit is True
    assert res2.verified_annotations[0].annotation_id == "ann_001"

    # Run 3 (--fresh rerun): bypasses cache AND preserves prior history in cache archive + JSONL audit!
    res3 = await assistant.analyze_stock_charts(
        symbol="ES=F",
        run_id="run-3-fresh",
        snapshot_1d=None,
        snapshot_1h=snap_1h,
        stage1_status="CANDIDATE_ACTIVE",
        stage1_reason="test",
        forbidden_directions=[],
        chart_paths={"1h_drill": fake_png},
        knowledge_bundle=bundle,
        objective_facts_text=facts_1h.to_prompt_text(),
        bar_window_1h=win_1h,
        enable_v3_two_stage=True,
        fresh_rerun=True,
    )
    assert len(recorded_calls) == 4
    assert res3.pass1_cache_hit is False
    assert res3.pass2_cache_hit is False
    assert cache.history_count() >= 2  # Prior pass1 + pass2 entries preserved!

    # Verify full append-only JSONL audit records CLEAR_PASS, CLEAR_REJECT, BORDERLINE, UNKNOWN_STRUCTURE
    lines = [json.loads(line) for line in audit_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(lines) == 3
    counts = lines[0]["outcome_counts"]
    assert counts["CLEAR_PASS"] == 1
    assert counts["CLEAR_REJECT"] == 1
    assert counts["BORDERLINE"] == 1
    assert counts["UNKNOWN_STRUCTURE"] == 1
    assert lines[2]["fresh_rerun"] is True

    # Verify Layer-2 verified chart renders cleanly (>10 KB)
    out_png = render_1h_verified_drilldown_chart(
        df_1h=df_1h,
        snapshot_1h=snap_1h,
        output_path=tmp_path / "verified_1h.png",
        objective_facts=facts_1h,
        verified_annotations=res1.verified_annotations,
    )
    assert out_png.exists() and out_png.stat().st_size > 10_240


@pytest.mark.asyncio
async def test_anti_resurrection_gate_intercepts_and_repairs_fake_pattern() -> None:
    df_1d, df_1h = _make_es_1h_double_top_df()
    snap_1h = analyze_bpa_structure(df_1d, df_1h, "ES=F", "1D", "1H", is_etf=True)
    win_1h = build_standardized_bar_window(df_1h, symbol="ES=F", timeframe="1H", session_mode="ETH")

    p2_attempts = 0

    class _ResurrectionStubRunner:
        async def run_structured(self, *, system_instruction, inputs, schema_cls, run_id=None) -> tuple[Any, str, int]:
            nonlocal p2_attempts
            if schema_cls is AnnotationProposalBatch:
                # Pass-1 proposes nothing -> Registry is EMPTY!
                return AnnotationProposalBatch(annotations=[]), "stub-p1", 10
            p2_attempts += 1
            if p2_attempts == 1:
                # Pass-2 tries to resurrect a non-existent micro_double_top in prose AND claimed_patterns!
                return (
                    _clean_wait_verdict(
                        one_line="图上走出清晰微双顶压制，建议逢高做空。",
                        facts="末端在区间上沿形成微双顶结构压制。",
                        claimed=[ClaimedPatternRef(annotation_id="ann_fake", type="micro_double_top")],
                    ),
                    "stub-p2",
                    15,
                )
            # Repair pass removes the resurrected pattern cleanly!
            return (
                _clean_wait_verdict(
                    one_line="价格在区间上沿受阻整理，继续观望。",
                    facts="末端收阴回落，等待结构突破确认。",
                    claimed=[],
                ),
                "stub-p2",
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
    assistant = FridayPAAssistant(
        api_key="test-key",
        runner=_ResurrectionStubRunner(),  # type: ignore[arg-type]
        knowledge_router=router,
        validator=AlBrooksHardValidator(valid_rule_ids=load_valid_rule_ids(PROJECT_ROOT / "rules" / "al_brooks_core.md")),
    )
    res = await assistant.analyze_stock_charts(
        symbol="ES=F",
        run_id="anti-resurrect-1",
        snapshot_1d=None,
        snapshot_1h=snap_1h,
        stage1_status="CANDIDATE_ACTIVE",
        stage1_reason="test",
        forbidden_directions=[],
        chart_paths={},
        knowledge_bundle=bundle,
        bar_window_1h=win_1h,
        enable_v3_two_stage=True,
    )
    assert p2_attempts == 2  # Attempt 1 intercepted -> Attempt 2 repaired cleanly!
    assert res.attempts_log[0]["registry_violations"]
    assert res.registry_violations == []
    assert res.verdict_action == "WAIT"


@pytest.mark.asyncio
async def test_direction_consistency_and_pass1_timeout_fallback(tmp_path: Path) -> None:
    df_1d, df_1h = _make_es_1h_double_top_df()
    snap_1h = analyze_bpa_structure(df_1d, df_1h, "ES=F", "1D", "1H", is_etf=True)
    # Ensure not barbwire so CONDITIONAL LONG passes validator
    snap_1h = snap_1h.model_copy(update={"is_barbwire": False})
    win_1h = build_standardized_bar_window(df_1h, symbol="ES=F", timeframe="1H", session_mode="ETH")

    # Case A: Pass-1 + Verifier PASS micro_double_top, Pass-2 outputs CONDITIONAL LONG -> conflict suppressed!
    class _ConflictStubRunner:
        async def run_structured(self, *, system_instruction, inputs, schema_cls, run_id=None) -> tuple[Any, str, int]:
            if schema_cls is AnnotationProposalBatch:
                return (
                    AnnotationProposalBatch(
                        annotations=[
                            StructureProposal(
                                type="micro_double_top",
                                anchors=[
                                    AnchorRef(bar_id="B-7", field="high", role="peak_1"),
                                    AnchorRef(bar_id="B-2", field="high", role="peak_2"),
                                ],
                                grade="CLEAR",
                            )
                        ]
                    ),
                    "stub-p1",
                    10,
                )
            return (
                _FridayStockChartVerdict(
                    verdict_action="CONDITIONAL",
                    one_line_verdict_zh="若放量突破前高可挂突破多单条件埋伏。",
                    chart_facts_zh="价格在 6012 附近整理，上方 6021 存在突破买点。",
                    brooks_breakdown=["顺大周期多头等待突破。", "止损放结构低点下方。"],
                    conditional_plan=_FridayConditionalPlan(
                        direction="LONG",
                        setup_name="Breakout Long",
                        trigger_condition_zh="强阳突破 6021.00 上方触发",
                        trigger_price=6021.0,
                        invalidation_level=6010.0,
                        target_1=6040.0,
                    ),
                    bull_trigger_zh="突破 6021 挂多。",
                    bear_trigger_zh="跌破 6010 观望。",
                    discipline_note_zh="严格按结构位止损。",
                    cited_cards=[],
                    claimed_patterns=[],
                ),
                "stub-p2",
                15,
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
    assistant_conflict = FridayPAAssistant(
        api_key="test-key",
        runner=_ConflictStubRunner(),  # type: ignore[arg-type]
        knowledge_router=router,
        validator=validator,
    )
    res_c = await assistant_conflict.analyze_stock_charts(
        symbol="ES=F",
        run_id="conflict-1",
        snapshot_1d=None,
        snapshot_1h=snap_1h,
        stage1_status="CANDIDATE_ACTIVE",
        stage1_reason="test",
        forbidden_directions=[],
        chart_paths={},
        knowledge_bundle=bundle,
        bar_window_1h=win_1h,
        enable_v3_two_stage=True,
    )
    assert res_c.verdict_action == "CONDITIONAL"
    assert res_c.verified_annotations == []  # Conflicting bearish DT suppressed from chart!
    assert len(res_c.direction_conflicts) == 1

    # Case B: Pass-1 raises 503 TimeoutError -> graceful degradation to 1A+1B deterministic chart (zero crash!)
    class _Pass1TimeoutRunner:
        async def run_structured(self, *, system_instruction, inputs, schema_cls, run_id=None) -> tuple[Any, str, int]:
            if schema_cls is AnnotationProposalBatch:
                raise TimeoutError("503 service_unavailable")
            return _clean_wait_verdict(), "stub-p2", 10

    audit_path = tmp_path / "fallback_audit.jsonl"
    assistant_fb = FridayPAAssistant(
        api_key="test-key",
        runner=_Pass1TimeoutRunner(),  # type: ignore[arg-type]
        knowledge_router=router,
        validator=validator,
        annotation_audit_logger=AnnotationAuditLogger(log_path=audit_path),
    )
    res_fb = await assistant_fb.analyze_stock_charts(
        symbol="ES=F",
        run_id="fallback-503",
        snapshot_1d=None,
        snapshot_1h=snap_1h,
        stage1_status="CANDIDATE_ACTIVE",
        stage1_reason="test",
        forbidden_directions=[],
        chart_paths={},
        knowledge_bundle=bundle,
        bar_window_1h=win_1h,
        enable_v3_two_stage=True,
    )
    assert res_fb.verdict_action == "WAIT"
    assert res_fb.verified_annotations == []
    assert res_fb.pass1_fallback_error and "503" in res_fb.pass1_fallback_error
    audit_rows = [json.loads(l) for l in audit_path.read_text(encoding="utf-8").splitlines() if l.strip()]
    assert audit_rows[0]["outcome_counts"]["PASS1_FALLBACK"] == 1
