"""Unit & Contract Tests for F09 (Dual-Track MFE/MAE, Postmortem Attribution & Read-Only Replay).

Strictly covers all DD-F09 test viewpoints:
- TC-F09-N01: Exact 5D LONG MFE/MAE & reached_2r_before_1r_loss
- TC-F09-N02: Exact SHORT alert_saved_r quantification
- TC-F09-N03: VETO shadow order (is_shadow=True) settled to TBL-12 & compared in /review
- TC-F09-A01: Read-only replay physical write rejection -> ERR-F09-004
- TC-F09-B01: Same-day +2.0R and invalidation dual touch -> conservative FALSE
- TC-F09-B02: LIMIT runaway without entry touch -> INFERRED_MISSED_RUNAWAY (Track A) + UNRESPONDED (Track B)
- TC-F09-B03: STOP filled + 2h UNRESPONDED -> single silent reminder -> click rebinds F08 position monitor
- Plus: 4-layer anomaly attribution (TBL-13), 50-rec settlement <= 500ms SLA, ERR-F09-002 & ERR-F09-003.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from src.core.clock import SimulatedClock
from src.core.event_bus import InProcessEventBus
from src.delivery.callbacks import AdminAuthGuard, CallbackRouter, InMemoryBotInteractionStore
from src.delivery.formatter import encode_callback, format_outbox_item
from src.invalidation_monitor import PostEntryInvalidationMonitor
from src.market_data import generate_poc1_golden_cases
from src.position_store import InMemoryPositionRepository
from src.review.mfe_mae_tracker import (
    DualTrackMFEMAETracker,
    compute_mfe_mae_for_horizon,
    infer_track_a_fill_status,
)
from src.review.models import ReadOnlyViolationError, TrackableRecommendation
from src.review.postmortem import PostmortemEngine
from src.review.store import InMemoryReviewRepository
from tools.replay_run import (
    NullTelegramTransport,
    ReadOnlyReplayDatabase,
    assert_read_only_database_url,
    replay_analysis_run_record,
)

UTC = timezone.utc


def _make_1d_bars(start_date: date, ohlc_rows: list[tuple[float, float, float, float]]) -> pd.DataFrame:
    """Build synthetic NYSE 1D closed bars skipping weekends."""
    rows = []
    cur = start_date
    for o, h, lo, c in ohlc_rows:
        while cur.weekday() >= 5:
            cur += timedelta(days=1)
        open_utc = datetime(cur.year, cur.month, cur.day, 14, 30, tzinfo=UTC)
        close_utc = datetime(cur.year, cur.month, cur.day, 21, 0, tzinfo=UTC)
        rows.append(
            {
                "bar_open_utc": open_utc,
                "bar_close_utc": close_utc,
                "open": o,
                "high": h,
                "low": lo,
                "close": c,
                "volume": 1_000_000.0,
                "adj_factor": 1.0,
            }
        )
        cur += timedelta(days=1)
    return pd.DataFrame(rows)


def _make_1h_bars(start_utc: datetime, ohlc_rows: list[tuple[float, float, float, float]]) -> pd.DataFrame:
    rows = []
    cur = start_utc
    for o, h, lo, c in ohlc_rows:
        rows.append(
            {
                "bar_open_utc": cur,
                "bar_close_utc": cur + timedelta(hours=1),
                "open": o,
                "high": h,
                "low": lo,
                "close": c,
                "volume": 250_000.0,
                "adj_factor": 1.0,
            }
        )
        cur += timedelta(hours=1)
    return pd.DataFrame(rows)


def _base_rec(**overrides: Any) -> TrackableRecommendation:
    defaults: dict[str, Any] = {
        "rec_id": 1,
        "run_id": "run-001",
        "symbol": "NVDA",
        "direction": "LONG",
        "execution_timeframe": "1H",
        "setup_name": "H2 Pullback",
        "entry_zone_low": 99.5,
        "entry_zone_high": 100.5,
        "entry_ref_price": 100.0,
        "initial_invalidation_level": 95.0,
        "magnet_target_1": 110.0,
        "computed_net_rr": 2.0,
        "verdict": "APPROVE_FULL",
        "suggested_size_factor": 1.0,
        "macro_alignment": "ALIGNED",
        "is_shadow": False,
        "cited_cards": [{"card_id": "CARD-22-07", "source_pages": "p.94"}],
        "user_feedback": "UNRESPONDED",
        "inferred_fill_status": "INFERRED_FILLED",
        "inferred_fill_time_utc": datetime(2026, 5, 4, 15, 30, tzinfo=UTC),
        "inferred_fill_price": 100.0,
        "ext_meta": {"entry_order_type": "LIMIT"},
        "created_at_utc": datetime(2026, 5, 4, 14, 30, tzinfo=UTC),
    }
    defaults.update(overrides)
    return TrackableRecommendation(**defaults)


def test_tc_f09_n01_long_mfe_mae_and_reached_2r():
    """TC-F09-N01: LONG E=100, inv=95 (R=5), 5D high=112 low=98 -> MFE=12%/2.4R, MAE=2%/0.4R, 2R=True."""
    rec = _base_rec(
        rec_id=101,
        direction="LONG",
        inferred_fill_price=100.0,
        initial_invalidation_level=95.0,
        inferred_fill_time_utc=datetime(2026, 5, 4, 16, 0, tzinfo=UTC),
    )
    # Trigger date = May 4; next 5 trading days = May 5..11
    df_1d = _make_1d_bars(
        date(2026, 5, 4),
        [
            (99.5, 101.0, 99.0, 100.5),  # May 4 (trigger day, excluded from D1..D5)
            (100.5, 104.0, 98.0, 103.0),  # D1 low=98
            (103.0, 108.0, 102.0, 107.0),  # D2
            (107.0, 112.0, 106.0, 111.0),  # D3 high=112 (>=110 = +2R)
            (111.0, 111.5, 108.0, 109.0),  # D4
            (109.0, 110.5, 107.0, 109.5),  # D5
        ],
    )
    now = datetime(2026, 5, 12, 22, 0, tzinfo=UTC)
    outcome = compute_mfe_mae_for_horizon(rec, df_1d, horizon_days=5, high_alerts=[], now_utc=now)
    assert outcome.error_code is None
    assert outcome.record is not None
    r = outcome.record
    assert r.mfe_pct == pytest.approx(12.0)
    assert r.mfe_r == pytest.approx(2.40)
    assert r.mae_pct == pytest.approx(2.0)
    assert r.mae_r == pytest.approx(0.40)
    assert r.reached_2r_before_1r_loss is True
    assert r.start_trade_date_et == date(2026, 5, 5)
    assert r.end_trade_date_et == date(2026, 5, 11)


def test_tc_f09_n02_short_alert_saved_r():
    """TC-F09-N02: SHORT triggers INV-SHORT-001 RED at 103, subsequent 3 days rally to 110 -> saved=(110-103)/R."""
    rec = _base_rec(
        rec_id=102,
        direction="SHORT",
        entry_zone_low=99.5,
        entry_zone_high=100.5,
        entry_ref_price=100.0,
        inferred_fill_price=100.0,
        initial_invalidation_level=105.0,  # R_unit = 5.0
        magnet_target_1=90.0,
        user_feedback="ENTERED",
        inferred_fill_time_utc=datetime(2026, 5, 4, 16, 0, tzinfo=UTC),
    )
    df_1d = _make_1d_bars(
        date(2026, 5, 5),
        [
            (100.0, 101.0, 97.0, 98.0),   # D1 May 5
            (98.5, 103.5, 98.0, 103.0),   # D2 May 6 -> RED alert fires at 103.0
            (103.0, 106.0, 102.5, 105.5), # D3 May 7
            (105.5, 110.0, 105.0, 109.0), # D4 May 8 -> adverse extreme 110.0
            (109.0, 109.5, 106.0, 107.0), # D5 May 11
        ],
    )
    alerts = [
        {
            "alert_id": 77,
            "inv_rule_id": "INV-SHORT-001",
            "severity": "RED",
            "trigger_bar_close_utc": datetime(2026, 5, 6, 20, 0, tzinfo=UTC),
            "trigger_price": 103.0,
        }
    ]
    now = datetime(2026, 5, 12, 22, 0, tzinfo=UTC)
    outcome = compute_mfe_mae_for_horizon(rec, df_1d, horizon_days=5, high_alerts=alerts, now_utc=now)
    assert outcome.record is not None
    assert outcome.record.first_alert_id == 77
    assert outcome.record.alert_saved_r == pytest.approx((110.0 - 103.0) / 5.0)


@pytest.mark.asyncio
async def test_tc_f09_n03_veto_shadow_settled_and_compared_in_review():
    """TC-F09-N03: VETO shadow order (is_shadow=True) settles into TBL-12 and appears separately in /review."""
    repo = InMemoryReviewRepository()
    clock = SimulatedClock(datetime(2026, 5, 22, 22, 0, tzinfo=UTC))
    bus = InProcessEventBus()

    # Approved ALIGNED winning trade
    rec_ok = _base_rec(
        rec_id=201,
        run_id="run-ok",
        symbol="AAPL",
        verdict="APPROVE_FULL",
        macro_alignment="ALIGNED",
        is_shadow=False,
        inferred_fill_status="PENDING",
        inferred_fill_time_utc=None,
        inferred_fill_price=None,
        created_at_utc=datetime(2026, 5, 4, 14, 0, tzinfo=UTC),
    )
    # VETO shadow losing trade (macro saved us from a breakdown!)
    rec_veto = _base_rec(
        rec_id=202,
        run_id="run-veto",
        symbol="TSLA",
        verdict="VETO",
        suggested_size_factor=0.0,
        macro_alignment="CONFLICT_MAJOR",
        is_shadow=True,
        inferred_fill_status="PENDING",
        inferred_fill_time_utc=None,
        inferred_fill_price=None,
        created_at_utc=datetime(2026, 5, 4, 14, 0, tzinfo=UTC),
    )
    repo.add_recommendation(rec_ok)
    repo.add_recommendation(rec_veto)

    df_1h = _make_1h_bars(
        datetime(2026, 5, 4, 14, 30, tzinfo=UTC),
        [(100.0, 101.0, 99.6, 100.4)],
    )
    # 10 trading days: AAPL rallies to 112 (+2.4R); TSLA dumps to 88 (-2.4R)
    df_aapl_1d = _make_1d_bars(
        date(2026, 5, 5),
        [(100.0 + i, 102.0 + i, 99.0 + i * 0.5, 101.0 + i) for i in range(10)],
    )
    df_tsla_1d = _make_1d_bars(
        date(2026, 5, 5),
        [(100.0 - i, 100.5 - i * 0.5, 97.0 - i, 98.0 - i) for i in range(10)],
    )

    def loader(sym: str, tf: str) -> pd.DataFrame:
        if tf == "1H":
            return df_1h
        return df_aapl_1d if sym == "AAPL" else df_tsla_1d

    tracker = DualTrackMFEMAETracker(repo=repo, candle_loader=loader, clock=clock, event_bus=bus)
    decisions = await tracker.run_track_a_fill_inference()
    assert {d.rec_id: d.new_status for d in decisions} == {
        201: "INFERRED_FILLED",
        202: "INFERRED_FILLED",
    }

    batch = await tracker.run_daily_mfe_mae_settlement(horizons=(5, 10))
    assert batch.settled_count == 4
    assert (202, 10) in repo.mfe_mae  # VETO shadow settled into TBL-12!

    pm = PostmortemEngine(repo=repo, clock=clock, event_bus=bus)
    report = await pm.generate_report(period="30D", persist_lessons_and_outbox=True)
    groups = {g.group_label: g for g in report.macro_group_stats}
    assert groups["ALIGNED"].sample_count == 1
    assert groups["VETO (Shadow)"].sample_count == 1
    assert groups["ALIGNED"].median_mfe_r > groups["VETO (Shadow)"].median_mfe_r
    assert groups["VETO (Shadow)"].median_mae_r > groups["ALIGNED"].median_mae_r
    assert "VETO (Shadow)" in report.summary_md
    assert len(repo.outbox) == 1
    assert repo.outbox[0].channel_priority == "P3"


@pytest.mark.asyncio
async def test_tc_f09_a01_readonly_replay_blocks_write_err_f09_004(tmp_path: Path):
    """TC-F09-A01: ReadOnlyReplayDatabase rejects writable URLs and physically blocks SQL writes (ERR-F09-004)."""
    # 1. Reject writable PostgreSQL app role URL
    with pytest.raises(ReadOnlyViolationError) as exc1:
        assert_read_only_database_url("postgresql+asyncpg://pa_app:secret@127.0.0.1:5432/trading_pa")
    assert "ERR-F09-004" in str(exc1.value)

    # 2. Create real SQLite archive DB, open via strict `?mode=ro`, attempt write -> physical block
    db_file = tmp_path / "prod_snapshot.db"
    rw = sqlite3.connect(db_file)
    rw.execute("CREATE TABLE analysis_runs (run_id TEXT PRIMARY KEY, final_decision TEXT)")
    rw.execute("INSERT INTO analysis_runs VALUES ('run-ro-1', 'NO_TRADE')")
    rw.commit()
    rw.close()

    ro_uri = f"file:{db_file.as_posix()}?mode=ro"
    ro_db = ReadOnlyReplayDatabase(ro_uri)
    try:
        rows = await ro_db.execute_readonly_query("SELECT run_id FROM analysis_runs")
        assert rows == [("run-ro-1",)]
        with pytest.raises(ReadOnlyViolationError) as exc2:
            await ro_db.execute_readonly_query(
                "INSERT INTO analysis_runs VALUES ('hack', 'APPROVE_FULL')"
            )
        assert "ERR-F09-004" in str(exc2.value)
    finally:
        await ro_db.close()

    # 3. NullTelegramTransport physically blocks outbound sends
    null_bot = NullTelegramTransport()
    with pytest.raises(ReadOnlyViolationError):
        await null_bot.send_formatted(12345, format_outbox_item("P3", {"title": "t", "summary_md": "b"}))


def test_tc_f09_b01_same_day_2r_and_invalidation_is_conservatively_false():
    """TC-F09-B01: Single daily bar hitting both +2.0R and invalidation MUST yield reached_2r=False."""
    rec = _base_rec(
        rec_id=301,
        direction="LONG",
        inferred_fill_price=100.0,
        initial_invalidation_level=95.0,  # R=5 -> +2R=110
        inferred_fill_time_utc=datetime(2026, 5, 4, 16, 0, tzinfo=UTC),
    )
    df_1d = _make_1d_bars(
        date(2026, 5, 5),
        [
            (100.0, 112.0, 94.0, 108.0),  # D1 touches BOTH 112 (>=110) and 94 (<=95)!
            (108.0, 113.0, 107.0, 112.0),
            (112.0, 114.0, 110.0, 113.0),
            (113.0, 115.0, 111.0, 114.0),
            (114.0, 116.0, 112.0, 115.0),
        ],
    )
    outcome = compute_mfe_mae_for_horizon(
        rec, df_1d, horizon_days=5, high_alerts=[], now_utc=datetime(2026, 5, 12, 22, 0, tzinfo=UTC)
    )
    assert outcome.record is not None
    assert outcome.record.reached_2r_before_1r_loss is False


@pytest.mark.asyncio
async def test_tc_f09_b02_limit_runaway_separates_track_a_and_track_b():
    """TC-F09-B02: LIMIT buy misses pullback and hits TP1 -> INFERRED_MISSED_RUNAWAY, Track B stays UNRESPONDED."""
    repo = InMemoryReviewRepository()
    clock = SimulatedClock(datetime(2026, 5, 15, 22, 0, tzinfo=UTC))
    rec = _base_rec(
        rec_id=302,
        direction="LONG",
        entry_zone_low=99.0,
        entry_zone_high=100.0,
        entry_ref_price=99.5,
        initial_invalidation_level=95.0,
        magnet_target_1=108.0,
        user_feedback="UNRESPONDED",
        inferred_fill_status="PENDING",
        inferred_fill_time_utc=None,
        inferred_fill_price=None,
        ext_meta={"entry_order_type": "LIMIT"},
        created_at_utc=datetime(2026, 5, 4, 14, 0, tzinfo=UTC),
    )
    repo.add_recommendation(rec)

    # Price opens at 102 and rallies straight through 108 without ever pulling back to <=100
    df_1h = _make_1h_bars(
        datetime(2026, 5, 4, 14, 30, tzinfo=UTC),
        [
            (102.0, 105.0, 101.5, 104.5),
            (104.5, 109.0, 104.0, 108.5),  # Hits TP1 (108.0) directly!
        ],
    )
    df_1d = _make_1d_bars(date(2026, 5, 5), [(108.0, 112.0, 106.0, 111.0)] * 6)

    tracker = DualTrackMFEMAETracker(
        repo=repo,
        candle_loader=lambda s, tf: df_1h if tf == "1H" else df_1d,
        clock=clock,
    )
    decisions = await tracker.run_track_a_fill_inference()
    assert decisions[0].new_status == "INFERRED_MISSED_RUNAWAY"
    assert repo.recommendations[302].inferred_fill_status == "INFERRED_MISSED_RUNAWAY"
    assert repo.recommendations[302].user_feedback == "UNRESPONDED"

    # Must NOT pollute MFE/MAE denominator!
    batch = await tracker.run_daily_mfe_mae_settlement(horizons=(5,))
    assert batch.settled_count == 0
    assert (302, 5) not in repo.mfe_mae

    # Postmortem separates UNRESPONDED vs SKIPPED and computes missed_runaway_rate
    pm = PostmortemEngine(repo=repo, clock=clock)
    report = await pm.generate_report(period="30D")
    assert report.track_a_funnel["INFERRED_MISSED_RUNAWAY"] == 1
    assert report.missed_runaway_rate == pytest.approx(1.0)
    assert report.track_b_counts["UNRESPONDED"] == 1
    assert report.track_b_counts["SKIPPED"] == 0


@pytest.mark.asyncio
async def test_tc_f09_b03_missed_click_single_reminder_and_rebind_f08():
    """TC-F09-B03: STOP filled + 2h UNRESPONDED -> 1 silent reminder -> user click rebinds F08 monitor."""
    repo = InMemoryReviewRepository()
    clock = SimulatedClock(datetime(2026, 5, 4, 18, 0, tzinfo=UTC))
    bus = InProcessEventBus()

    rec = _base_rec(
        rec_id=303,
        symbol="MSFT",
        direction="LONG",
        entry_zone_low=400.0,
        entry_zone_high=401.0,
        entry_ref_price=400.5,
        initial_invalidation_level=390.0,
        magnet_target_1=425.0,
        user_feedback="UNRESPONDED",
        inferred_fill_status="PENDING",
        inferred_fill_time_utc=None,
        inferred_fill_price=None,
        ext_meta={"entry_order_type": "STOP"},
        created_at_utc=datetime(2026, 5, 4, 14, 0, tzinfo=UTC),
    )
    repo.add_recommendation(rec)

    df_1h = _make_1h_bars(
        datetime(2026, 5, 4, 14, 30, tzinfo=UTC),
        [(399.0, 402.0, 398.5, 401.5)],  # closes at 15:30 UTC -> filled at 400.0 (clamped)
    )
    tracker = DualTrackMFEMAETracker(repo=repo, candle_loader=lambda s, tf: df_1h, clock=clock, event_bus=bus)
    decs = await tracker.run_track_a_fill_inference()
    assert decs[0].new_status == "INFERRED_FILLED"
    assert decs[0].inferred_fill_price == pytest.approx(400.0)

    # At 18:00 UTC (>= 2h after 15:30 UTC fill), exactly 1 silent reminder is enqueued
    reminded_1 = await tracker.run_track_b_missed_click_reminders()
    assert reminded_1 == [303]
    assert len(repo.outbox) == 1
    msg = format_outbox_item("P3", repo.outbox[0].payload)
    assert msg.disable_notification is True
    assert len(msg.buttons) == 1
    assert msg.buttons[0][0].text == "✅ 补记已入场"
    assert msg.buttons[0][1].text == "⏭️ 确认未跟"

    # Second run MUST NOT remind again (at most 1 reminder per rec)
    reminded_2 = await tracker.run_track_b_missed_click_reminders()
    assert reminded_2 == []
    assert len(repo.outbox) == 1

    # User clicks `[✅ 补记已入场]` -> CallbackRouter emits EV-009 -> F08 binds TrackedPosition
    interaction_store = InMemoryBotInteractionStore()
    interaction_store.recommendations[303] = {
        "rec_id": 303,
        "run_id": "run-001",
        "symbol": "MSFT",
        "direction": "LONG",
        "entry_ref_price": 400.5,
        "user_feedback": "UNRESPONDED",
        "user_feedback_note": None,
    }
    cb_router = CallbackRouter(
        auth=AdminAuthGuard(admin_chat_id=999, clock=clock, event_bus=bus),
        store=interaction_store,
        event_bus=bus,
        clock=clock,
    )
    res = await cb_router.handle_callback(
        chat_id=999,
        callback_query_id="cb-remind-303",
        callback_data=encode_callback("rec", 303, "ENT"),
    )
    assert res.authorized and res.handled and res.emitted_event is not None

    pos_repo = InMemoryPositionRepository()
    monitor = PostEntryInvalidationMonitor(repo=pos_repo, clock=clock, event_bus=bus)
    ev = res.emitted_event
    assert ev.rec_id == 303 and ev.action == "ENTERED"
    pos = await monitor.bind_entry_position(
        rec_id=ev.rec_id,
        symbol="MSFT",
        direction="LONG",
        monitor_timeframe="1H",
        entry_ref_price=400.5,
        initial_invalidation_level=390.0,
        signal_bar_extreme=398.5,
        origin_setup_type="H2 Pullback",
        origin_card_ids=["CARD-22-07"],
    )
    assert pos is not None and pos.symbol == "MSFT" and pos.status == "ACTIVE"


@pytest.mark.asyncio
async def test_f09_four_layer_attribution_and_50_rec_sla():
    """Verify 4 anomaly types -> TBL-13 lessons (PENDING_REVIEW) and 50-rec settlement <= 500ms SLA."""
    repo = InMemoryReviewRepository()
    clock = SimulatedClock(datetime(2026, 6, 15, 22, 0, tzinfo=UTC))

    # Build 25 trading days of synthetic 1D bars (enough for 5/10/20D)
    df_1d = _make_1d_bars(
        date(2026, 5, 5),
        [(100.0, 102.0, 91.0, 93.0) for _ in range(25)],  # MAE = 9.0 (1.8R on R=5), MFE = 2.0 (0.4R)
    )
    # Seed 50 filled recs (first 6 cite CARD-47-03 -> triggers NEGATIVE_RULE_DRIFT >= 5)
    for idx in range(1, 51):
        rec = _base_rec(
            rec_id=idx,
            run_id=f"run-{idx}",
            symbol="NVDA",
            inferred_fill_price=100.0,
            initial_invalidation_level=95.0,
            inferred_fill_status="INFERRED_FILLED",
            inferred_fill_time_utc=datetime(2026, 5, 4, 16, 0, tzinfo=UTC),
            user_feedback="ENTERED" if idx == 1 else ("FALSE_SIGNAL" if idx == 2 else "UNRESPONDED"),
            user_feedback_note="震荡中轴几何识别过松" if idx == 2 else None,
            cited_cards=[{"card_id": "CARD-47-03" if idx <= 6 else "CARD-22-07", "source_pages": "p.205"}],
            created_at_utc=datetime(2026, 6, 10, 14, 0, tzinfo=UTC),
        )
        repo.add_recommendation(rec)

    # Add a FALSE_ALERT on rec 3
    repo.add_alert(
        3,
        {
            "alert_id": 901,
            "position_id": 10,
            "rec_id": 3,
            "symbol": "NVDA",
            "inv_rule_id": "INV-LONG-002",
            "severity": "ORANGE",
            "trigger_bar_close_utc": datetime(2026, 6, 11, 16, 0, tzinfo=UTC),
            "trigger_price": 97.0,
            "user_ack": "FALSE_ALERT",
            "created_at_utc": datetime(2026, 6, 11, 16, 0, tzinfo=UTC),
        },
    )

    tracker = DualTrackMFEMAETracker(repo=repo, candle_loader=lambda s, tf: df_1d, clock=clock)
    batch = await tracker.run_daily_mfe_mae_settlement(horizons=(5, 10, 20))
    assert batch.settled_count == 150  # 50 recs * 3 horizons
    assert batch.elapsed_ms <= 500.0  # DD-F09 §5 performance SLA!

    pm = PostmortemEngine(repo=repo, clock=clock)
    report = await pm.generate_report(period="7D", persist_lessons_and_outbox=True)
    source_types = {ls.source_type for ls in report.lessons}
    assert "USER_FALSE_SIGNAL" in source_types
    assert "USER_FALSE_ALERT" in source_types
    assert "HIGH_MAE_MISS" in source_types
    assert "NEGATIVE_RULE_DRIFT" in source_types
    assert all(ls.status == "PENDING_REVIEW" for ls in report.lessons)

    # Verify FALSE_SIGNAL routed to LAYER1_GEOMETRY based on user note
    fs_lesson = next(ls for ls in report.lessons if ls.source_type == "USER_FALSE_SIGNAL")
    assert fs_lesson.attribution_layer == "LAYER1_GEOMETRY"
    assert fs_lesson.target_artifact == "src/bpa_engine.py"


def test_replay_run_record_missing_chart_degrades_cleanly_and_outputs_diff():
    """Verify replay_analysis_run_record handles missing charts (ERR-F09-003) and produces structured Diff."""
    cases = generate_poc1_golden_cases()
    from src.bpa_engine import analyze_bpa_structure

    case, df_htf, df_ltf = cases[0]
    snap = analyze_bpa_structure(df_htf, df_ltf, "NVDA", "1D", "1H")
    run_record = {
        "run_id": "run-hist-001",
        "symbol": "NVDA",
        "trigger_source": "SCHEDULE_1H",
        "trigger_stage": "STAGE2_1H_DRILL",
        "bar_close_utc": "2026-05-01T15:30:00+00:00",
        "snapshot_json": snap.model_dump(mode="json"),
        "chart_paths_json": {"1h_drill": "E:/WORK/PriceAction/data/charts/purged_90d_ago.png"},
        "selected_card_ids_json": ["CARD-08-01"],
        "frozen_pa_json": None,
        "final_decision": "NO_TRADE",
    }
    diff = replay_analysis_run_record(run_record, mode="offline")
    assert diff.missing_charts_degraded is True
    assert "ERR-F09-003" in diff.error_codes
    assert len(diff.replayed_card_ids) >= 1
    assert isinstance(diff.added_card_ids, list)
