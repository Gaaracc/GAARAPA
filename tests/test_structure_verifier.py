"""M3 Unit Tests: Layer-3 Independent Geometric Structure Verifier, Pivot Cluster Snapping,
3-State Verdict (PASS/REJECT/INCONCLUSIVE), All 11 ReasonCodes, VerifiedStructureRegistry,
and Direction Consistency Arbitration.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from src.chart_protocol import (
    AnchorRef,
    AnnotationProposalBatch,
    BarRecord,
    ClaimedPatternRef,
    ReasonCode,
    StandardizedBarWindow,
    StructureProposal,
    compute_closed_bar_data_hash,
    format_bar_id,
)
from src.structure_verifier import (
    VerifierRuleConfig,
    enforce_direction_consistency,
    verify_proposal_batch,
    verify_single_proposal,
)

UTC = timezone.utc


def _make_window(ohlc_list: list[tuple[float, float, float, float]], atr_20: float = 4.0) -> StandardizedBarWindow:
    n = len(ohlc_list)
    t0 = datetime(2026, 4, 8, 14, 30, tzinfo=UTC)
    bars = [
        BarRecord(
            bar_id=format_bar_id(i - (n - 1)),
            bar_close_utc=t0 + timedelta(hours=i),
            open=o,
            high=h,
            low=l,
            close=c,
        )
        for i, (o, h, l, c) in enumerate(ohlc_list)
    ]
    hsh = compute_closed_bar_data_hash(
        symbol="ES=F",
        timeframe="1H",
        session_mode="RTH",
        bars=bars,
        data_source="yfinance",
        tick_size=0.25,
    )
    return StandardizedBarWindow(
        symbol="ES=F",
        timeframe="1H",
        session_mode="RTH",
        data_source="yfinance",
        contract_symbol="ES=F",
        tick_size=0.25,
        closed_bar_ts_utc=bars[-1].bar_close_utc,
        atr_20=atr_20,
        bars=bars,
        closed_bar_data_hash=hsh,
    )


def _clean_double_top_window() -> StandardizedBarWindow:
    # 12 bars: rally from 5980 -> peak1 at idx 4 (B-7, high=6020.0),
    # pullback to 6012.0 (2.0 ATR pullback!), peak2 at idx 9 (B-2, high=6019.5),
    # then bearish close at B-1 and B0 (6015 -> 6013).
    ohlc = [
        (5982.0, 5988.0, 5980.0, 5987.0),  # B-11
        (5987.0, 5996.0, 5986.0, 5995.0),  # B-10
        (5995.0, 6005.0, 5994.0, 6004.0),  # B-9
        (6004.0, 6014.0, 6003.0, 6013.0),  # B-8
        (6013.0, 6020.0, 6012.0, 6017.0),  # B-7 peak 1 (6020.0)
        (6017.0, 6018.0, 6013.0, 6014.0),  # B-6
        (6014.0, 6015.0, 6011.0, 6012.5),  # B-5 pullback low (6011.0 -> 9 pts = 2.25 ATR!)
        (6012.5, 6016.0, 6012.0, 6015.5),  # B-4
        (6015.5, 6018.5, 6014.5, 6018.0),  # B-3
        (6018.0, 6019.5, 6015.0, 6016.0),  # B-2 peak 2 (6019.5, diff=0.5 <= 0.45*4=1.8)
        (6016.0, 6016.5, 6013.0, 6014.0),  # B-1
        (6014.0, 6015.0, 6011.5, 6012.0),  # B0
    ]
    return _make_window(ohlc, atr_20=4.0)


def _clean_double_bottom_window() -> StandardizedBarWindow:
    ohlc = [
        (6040.0, 6042.0, 6034.0, 6035.0),  # B-11
        (6035.0, 6036.0, 6026.0, 6027.0),  # B-10
        (6027.0, 6028.0, 6018.0, 6019.0),  # B-9
        (6019.0, 6020.0, 6010.0, 6011.0),  # B-8
        (6011.0, 6012.0, 6000.0, 6003.0),  # B-7 trough 1 (6000.0)
        (6003.0, 6007.0, 6002.0, 6006.0),  # B-6
        (6006.0, 6009.5, 6005.0, 6008.0),  # B-5 bounce high (6009.5 -> 9.0 pts = 2.25 ATR)
        (6008.0, 6008.5, 6004.0, 6005.0),  # B-4
        (6005.0, 6006.0, 6001.5, 6002.5),  # B-3
        (6002.5, 6005.0, 6000.5, 6004.5),  # B-2 trough 2 (6000.5)
        (6004.5, 6007.5, 6003.5, 6007.0),  # B-1
        (6007.0, 6010.0, 6006.5, 6009.0),  # B0
    ]
    return _make_window(ohlc, atr_20=4.0)


def test_micro_double_top_and_bottom_pass_with_pivot_cluster() -> None:
    win_dt = _clean_double_top_window()
    prop_dt = StructureProposal(
        type="micro_double_top",
        anchors=[
            AnchorRef(bar_id="B-7", field="high", role="peak_1"),
            AnchorRef(bar_id="B-2", field="high", role="peak_2"),
        ],
        grade="CLEAR",
        evidence=["Two highs near 6020 with 2.25 ATR intermediate pullback"],
        counter_evidence=["Uptrend momentum earlier in window"],
    )
    res_dt = verify_single_proposal(win_dt, prop_dt)
    assert res_dt.status == "PASS"
    assert res_dt.drawable is True
    assert res_dt.anchors[0].price == 6020.0
    assert res_dt.anchors[1].price == 6019.5

    # Pivot Cluster test: make B-7 and B-6 consecutive identical highs (6020.0) -> SINGLE cluster, MUST PASS!
    bars_cluster = [
        (b.open, 6020.0 if b.bar_id == "B-6" else b.high, b.low, b.close) for b in win_dt.bars
    ]
    win_cluster = _make_window(bars_cluster, atr_20=4.0)
    res_cluster = verify_single_proposal(win_cluster, prop_dt)
    assert res_cluster.status == "PASS"
    assert res_cluster.drawable is True

    # Clean micro_double_bottom
    win_db = _clean_double_bottom_window()
    prop_db = StructureProposal(
        type="micro_double_bottom",
        anchors=[
            AnchorRef(bar_id="B-7", field="low", role="trough_1"),
            AnchorRef(bar_id="B-2", field="low", role="trough_2"),
        ],
        grade="CLEAR",
        evidence=["Two lows near 6000 with strong bounce"],
        counter_evidence=["Prior bear leg"],
    )
    res_db = verify_single_proposal(win_db, prop_db)
    assert res_db.status == "PASS"
    assert res_db.drawable is True


def test_anchor_not_unique_and_atr_snap_cap_reject() -> None:
    win = _clean_double_top_window()
    # Create TWO non-adjacent equal highs inside ±2 of B-7 (B-9=6020 and B-7=6020, with B-8 lower at 6014)
    rows = [(b.open, b.high, b.low, b.close) for b in win.bars]
    # idx 2 is B-9, idx 3 is B-8, idx 4 is B-7
    rows[2] = (6010.0, 6020.0, 6009.0, 6015.0)
    rows[3] = (6012.0, 6014.0, 6010.0, 6013.0)
    rows[4] = (6013.0, 6020.0, 6012.0, 6017.0)
    win_ambig = _make_window(rows, atr_20=4.0)

    prop = StructureProposal(
        type="micro_double_top",
        anchors=[
            AnchorRef(bar_id="B-8", field="high", role="peak_1"),
            AnchorRef(bar_id="B-2", field="high", role="peak_2"),
        ],
        grade="CLEAR",
    )
    res = verify_single_proposal(win_ambig, prop)
    assert res.status == "REJECT"
    assert res.drawable is False
    assert ReasonCode.ANCHOR_NOT_UNIQUE in res.reason_codes

    # ATR snap jump rejection: AI picks B-8 (high=6014.0) when true peak B-7 is 6020.0 (delta=6.0 = 1.5 ATR > 0.35 ATR!)
    prop_bad_snap = StructureProposal(
        type="micro_double_top",
        anchors=[
            AnchorRef(bar_id="B-8", field="high", role="peak_1"),
            AnchorRef(bar_id="B-2", field="high", role="peak_2"),
        ],
        grade="CLEAR",
    )
    res_snap = verify_single_proposal(win, prop_bad_snap)
    assert res_snap.status == "REJECT"
    assert ReasonCode.GEOMETRY_FAILED in res_snap.reason_codes


def test_significance_filter_post_invalidation_and_grade_gate() -> None:
    win = _clean_double_top_window()

    # 1. BORDERLINE grade MUST NOT be drawable even when geometry passes!
    prop_border = StructureProposal(
        type="micro_double_top",
        anchors=[
            AnchorRef(bar_id="B-7", field="high", role="peak_1"),
            AnchorRef(bar_id="B-2", field="high", role="peak_2"),
        ],
        grade="BORDERLINE",
    )
    res_b = verify_single_proposal(win, prop_border)
    assert res_b.status == "PASS"  # Geometry itself passed (audited!)
    assert res_b.drawable is False  # Draw gate strictly blocks non-CLEAR!
    assert ReasonCode.GRADE_NOT_CLEAR in res_b.reason_codes

    # 2. Post-structure invalidation: B0 closes cleanly above 6020 + 0.35*4 = 6021.4 -> COUNTER_EVIDENCE_FATAL
    rows_inv = [(b.open, b.high, b.low, b.close) for b in win.bars]
    rows_inv[-1] = (6018.0, 6025.0, 6017.0, 6024.0)
    win_inv = _make_window(rows_inv, atr_20=4.0)
    prop_clear = prop_border.model_copy(update={"grade": "CLEAR"})
    res_inv = verify_single_proposal(win_inv, prop_clear)
    assert res_inv.status == "REJECT"
    assert ReasonCode.COUNTER_EVIDENCE_FATAL in res_inv.reason_codes

    # 3. Noise filter: two highs with tiny 0.25 ATR pullback -> REJECT GEOMETRY_FAILED
    rows_noise = [(b.open, b.high, b.low, b.close) for b in win.bars]
    for i in (5, 6, 7, 8):
        rows_noise[i] = (6019.0, 6019.8, 6018.8, 6019.2)
    win_noise = _make_window(rows_noise, atr_20=4.0)
    res_noise = verify_single_proposal(win_noise, prop_clear)
    assert res_noise.status == "REJECT"
    assert ReasonCode.GEOMETRY_FAILED in res_noise.reason_codes


def test_trendline_validated_vs_candidate_and_body_penetration_reject() -> None:
    # Support trendline rising 1.0/bar: lows at idx 1=6001, idx 5=6005, idx 9=6009 (3 clean touches!)
    ohlc = []
    for i in range(12):
        base = 6000.0 + i * 1.0
        lo = base if i in (1, 5, 9) else base + 1.2
        op = lo + 1.0
        cl = lo + 2.5
        hi = cl + 0.8
        ohlc.append((op, hi, lo, cl))
    win = _make_window(ohlc, atr_20=3.0)

    prop_3t = StructureProposal(
        type="trendline",
        anchors=[
            AnchorRef(bar_id="B-10", field="low", role="touch_1"),
            AnchorRef(bar_id="B-6", field="low", role="touch_2"),
            AnchorRef(bar_id="B-2", field="low", role="touch_3"),
        ],
        grade="CLEAR",
        evidence=["3 clean support touches along rising trendline"],
    )
    res_val = verify_single_proposal(win, prop_3t)
    assert res_val.status == "PASS"
    assert res_val.drawable is True
    assert res_val.sub_classification == "validated_trendline"

    # Short 2-touch span (5 bars, no 3rd touch) -> candidate_trendline
    ohlc_2t = []
    for i in range(10):
        base = 6000.0 + i * 1.0
        lo = base if i in (2, 7) else base + 2.5
        ohlc_2t.append((lo + 0.8, lo + 3.0, lo, lo + 2.2))
    win_2t = _make_window(ohlc_2t, atr_20=3.0)
    prop_2t = StructureProposal(
        type="trendline",
        anchors=[
            AnchorRef(bar_id="B-7", field="low", role="touch_1"),
            AnchorRef(bar_id="B-2", field="low", role="touch_2"),
        ],
        grade="CLEAR",
    )
    res_cand = verify_single_proposal(win_2t, prop_2t)
    assert res_cand.status == "PASS"
    assert res_cand.sub_classification == "candidate_trendline"

    # Multiple body penetrations slicing through trendline -> REJECT COUNTER_EVIDENCE_FATAL
    ohlc_broken = list(ohlc)
    for k in (3, 4, 6):
        ohlc_broken[k] = (5996.0, 6004.0, 5994.0, 5995.0)
    win_broken = _make_window(ohlc_broken, atr_20=3.0)
    prop_broken = StructureProposal(
        type="trendline",
        anchors=[
            AnchorRef(bar_id="B-10", field="low", role="touch_1"),
            AnchorRef(bar_id="B-2", field="low", role="touch_2"),
        ],
        grade="CLEAR",
    )
    res_broken = verify_single_proposal(win_broken, prop_broken)
    assert res_broken.status == "REJECT"
    assert ReasonCode.COUNTER_EVIDENCE_FATAL in res_broken.reason_codes


def test_all_remaining_reason_codes_batch_dedup_registry_and_direction_consistency() -> None:
    win = _clean_double_top_window()

    # INSUFFICIENT_CONTEXT via short window & unknown_structure
    short_win = _make_window([(6000.0, 6004.0, 5999.0, 6003.0)] * 4, atr_20=4.0)
    res_short = verify_single_proposal(
        short_win,
        StructureProposal(
            type="micro_double_top",
            anchors=[
                AnchorRef(bar_id="B-3", field="high", role="p1"),
                AnchorRef(bar_id="B-1", field="high", role="p2"),
            ],
            grade="CLEAR",
        ),
    )
    assert res_short.status == "INCONCLUSIVE"
    assert ReasonCode.INSUFFICIENT_CONTEXT in res_short.reason_codes

    res_unk = verify_single_proposal(
        win,
        StructureProposal(type="unknown_structure", anchors=[], grade="UNCERTAIN"),
    )
    assert res_unk.status == "INCONCLUSIVE"
    assert res_unk.drawable is False
    assert ReasonCode.INSUFFICIENT_CONTEXT in res_unk.reason_codes

    # SCHEMA_INVALID (1 anchor), BAR_ID_OUT_OF_WINDOW (B-99), ANCHOR_FIELD_INVALID (low on DT), SEQUENCE_FAILED (reversed)
    assert ReasonCode.SCHEMA_INVALID in verify_single_proposal(
        win, StructureProposal(type="micro_double_top", anchors=[AnchorRef(bar_id="B-2", field="high", role="p1")], grade="CLEAR")
    ).reason_codes
    assert ReasonCode.BAR_ID_OUT_OF_WINDOW in verify_single_proposal(
        win,
        StructureProposal(
            type="micro_double_top",
            anchors=[AnchorRef(bar_id="B-99", field="high", role="p1"), AnchorRef(bar_id="B-2", field="high", role="p2")],
            grade="CLEAR",
        ),
    ).reason_codes
    assert ReasonCode.ANCHOR_FIELD_INVALID in verify_single_proposal(
        win,
        StructureProposal(
            type="micro_double_top",
            anchors=[AnchorRef(bar_id="B-7", field="low", role="p1"), AnchorRef(bar_id="B-2", field="high", role="p2")],
            grade="CLEAR",
        ),
    ).reason_codes
    assert ReasonCode.SEQUENCE_FAILED in verify_single_proposal(
        win,
        StructureProposal(
            type="micro_double_top",
            anchors=[AnchorRef(bar_id="B-2", field="high", role="p1"), AnchorRef(bar_id="B-7", field="high", role="p2")],
            grade="CLEAR",
        ),
    ).reason_codes

    # Batch dedup (DUPLICATE_OR_MERGED) + non-whitelisted type (PRUNED_LOW_PRIORITY) + Registry
    dt_prop = StructureProposal(
        type="micro_double_top",
        anchors=[AnchorRef(bar_id="B-7", field="high", role="p1"), AnchorRef(bar_id="B-2", field="high", role="p2")],
        grade="CLEAR",
    )
    non_wl_prop = StructureProposal(type="second_leg_trap", anchors=[], grade="CLEAR")
    batch = AnnotationProposalBatch(annotations=[dt_prop, dt_prop, non_wl_prop])
    verif = verify_proposal_batch(win, batch, cfg=VerifierRuleConfig())

    assert len(verif.drawable_annotations) == 1
    assert verif.drawable_annotations[0].annotation_id == "ann_001"
    assert ReasonCode.DUPLICATE_OR_MERGED in verif.all_results[1].reason_codes
    assert ReasonCode.PRUNED_LOW_PRIORITY in verif.all_results[2].reason_codes

    # VerifiedStructureRegistry 5 checks + prose anti-resurrection
    reg = verif.registry
    assert reg.allowed_structure_ids == ["ann_001"]
    ok = reg.validate_claimed_patterns(
        [ClaimedPatternRef(annotation_id="ann_001", type="micro_double_top", interpretation="resistance")],
        prose_text="末端形成微双顶压制，但无微双底信号。",
        expected_snapshot_hash=win.closed_bar_data_hash,
    )
    assert ok.passed is True

    bad_id = reg.validate_claimed_patterns(
        [ClaimedPatternRef(annotation_id="ann_999", type="micro_double_bottom")],
        prose_text="此处出现微双底支撑做多。",
        expected_snapshot_hash=win.closed_bar_data_hash,
    )
    assert bad_id.passed is False
    assert any("REG-001" in v for v in bad_id.violations)
    assert any("REG-PROSE" in v for v in bad_id.violations)

    # Direction consistency: verified micro_double_top conflicts with final LONG -> suppressed!
    kept, conflicts = enforce_direction_consistency(verif.drawable_annotations, "LONG")
    assert kept == []
    assert len(conflicts) == 1
    kept_short, conflicts_short = enforce_direction_consistency(verif.drawable_annotations, "SHORT")
    assert len(kept_short) == 1
    assert conflicts_short == []
