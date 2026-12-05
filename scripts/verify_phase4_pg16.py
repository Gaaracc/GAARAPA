"""Real PostgreSQL 16 ACID & Read-Only Isolation Verification for Phase 4 (F09 + tools/replay_run.py).

Verifies against live local E-drive PostgreSQL 16 (`trading_pa`):
1. `PostgreSQLReviewRepository`:
   - Track A `inferred_fill_status` update on TBL-09 (both approved & VETO shadow recs)
   - Track B `mark_missed_click_reminded_atomically` (TBL-09 flag + TBL-15 P3 dedup)
   - `save_mfe_mae_record` upsert into TBL-12 (5D/10D + `alert_saved_r` FK to TBL-11)
   - `commit_postmortem_report_atomically` writing TBL-13 (`PENDING_REVIEW`) + TBL-15 (`P3`) in one tx
2. `tools/replay_run.py` against REAL PostgreSQL `pa_readonly` role (`DATABASE_RO_URL`):
   - Reads real TBL-08 `analysis_runs` row and produces structured `ReplayDiffReport`
   - Attempting `INSERT` through `ReadOnlyReplayDatabase` is physically blocked by PostgreSQL
     and raises `ReadOnlyViolationError` (`ERR-F09-004`)
   - Attempting to connect with writable `DATABASE_URL` (`pa_app`) is rejected immediately (`ERR-F09-004`)
3. Clean teardown: deletes all smoke test rows leaving ZERO residual debris in `trading_pa`.
"""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pandas as pd
from sqlalchemy import text

from src.bpa_engine import analyze_bpa_structure
from src.core.clock import SimulatedClock
from src.core.config import EnvSettings
from src.core.event_bus import InProcessEventBus
from src.market_data import generate_poc1_golden_cases
from src.review.mfe_mae_tracker import DualTrackMFEMAETracker
from src.review.models import ReadOnlyViolationError
from src.review.postmortem import PostmortemEngine
from src.review.store import PostgreSQLReviewRepository
from src.storage.database import DatabaseManager
from tools.replay_run import (
    ReadOnlyReplayDatabase,
    assert_read_only_database_url,
    run_replay_cli,
)

UTC = timezone.utc


def _make_1d_df(start_d: date, n: int = 12) -> pd.DataFrame:
    rows = []
    cur = start_d
    for i in range(n):
        while cur.weekday() >= 5:
            cur += timedelta(days=1)
        rows.append(
            {
                "bar_open_utc": datetime(cur.year, cur.month, cur.day, 14, 30, tzinfo=UTC),
                "bar_close_utc": datetime(cur.year, cur.month, cur.day, 21, 0, tzinfo=UTC),
                "open": 100.0 + i * 0.5,
                "high": 102.0 + i * 1.1,
                "low": 98.5 + i * 0.3,
                "close": 101.0 + i * 0.9,
                "volume": 1_000_000.0,
                "adj_factor": 1.0,
            }
        )
        cur += timedelta(days=1)
    return pd.DataFrame(rows)


def _make_1h_df(t0: datetime) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "bar_open_utc": t0,
                "bar_close_utc": t0 + timedelta(hours=1),
                "open": 100.0,
                "high": 101.2,
                "low": 99.6,
                "close": 100.8,
                "volume": 300_000.0,
                "adj_factor": 1.0,
            }
        ]
    )


async def main() -> None:
    env = EnvSettings()
    assert env.database_url, "DATABASE_URL required"
    assert env.database_ro_url, "DATABASE_RO_URL (pa_readonly) required for Phase 4 verification"

    # Reject writable pa_app URL at static guard
    try:
        assert_read_only_database_url(env.database_url)
        raise AssertionError("Expected ReadOnlyViolationError for writable DATABASE_URL")
    except ReadOnlyViolationError as exc:
        assert "ERR-F09-004" in str(exc)

    db = DatabaseManager(env.database_url)
    assert await db.health_check() is True
    await db.apply_migrations()

    smoke_run_id = "smoke-p4-run-001"
    smoke_shadow_run_id = "smoke-p4-run-veto-002"
    smoke_period_label = "2026-W21"
    t0 = datetime(2026, 5, 4, 14, 0, tzinfo=UTC)
    t_settle = datetime(2026, 5, 22, 22, 0, tzinfo=UTC)

    created_rec_ids: list[int] = []
    created_lesson_ids: list[int] = []
    created_outbox_keys: list[str] = []

    try:
        # Build a valid real BPAStructureSnapshot for TBL-08 replay testing
        _, df_htf, df_ltf = generate_poc1_golden_cases()[0]
        snap = analyze_bpa_structure(df_htf, df_ltf, "NVDA", "1D", "1H")
        snap_json = json.dumps(snap.model_dump(mode="json"), ensure_ascii=False)

        # Seed TBL-08 + TBL-09 (1 approved rec + 1 VETO shadow rec)
        async with db.session_factory() as session:
            async with session.begin():
                for rid in (smoke_run_id, smoke_shadow_run_id):
                    await session.execute(
                        text(
                            """
                            INSERT INTO analysis_runs (
                                run_id, symbol, trigger_source, trigger_stage, bar_close_utc,
                                snapshot_json, chart_paths_json, selected_card_ids_json,
                                pa_attempts_json, final_decision, created_at_utc
                            ) VALUES (
                                :rid, 'NVDA', 'MANUAL_CMD', 'STAGE2_1H_DRILL', :bclose,
                                CAST(:snap AS JSONB), '{"1h_drill": "nonexistent_90d_purged.png"}'::jsonb,
                                '["CARD-08-01"]'::jsonb, '[]'::jsonb, 'APPROVE_FULL', :now
                            )
                            """
                        ),
                        {"rid": rid, "bclose": t0, "snap": snap_json, "now": t0},
                    )

                r1 = (
                    await session.execute(
                        text(
                            """
                            INSERT INTO pa_recommendations (
                                run_id, symbol, direction, execution_timeframe, setup_name,
                                entry_zone_low, entry_zone_high, entry_ref_price,
                                initial_invalidation_level, magnet_target_1, computed_net_rr,
                                verdict, suggested_size_factor, macro_alignment, is_shadow,
                                cited_cards_json, da_reasons_json, user_feedback,
                                inferred_fill_status, ext_meta_json, created_at_utc
                            ) VALUES (
                                :rid, 'NVDA', 'LONG', '1H', 'Smoke H2',
                                99.5, 100.5, 100.0, 95.0, 112.0, 2.4,
                                'APPROVE_FULL', 1.0, 'ALIGNED', FALSE,
                                '[{"card_id": "CARD-22-07", "source_pages": "p.94"}]'::jsonb,
                                '["反证A: 阻力测试风险", "反证B: 大盘波动风险"]'::jsonb,
                                'UNRESPONDED', 'PENDING', '{"entry_order_type": "LIMIT"}'::jsonb, :now
                            ) RETURNING rec_id
                            """
                        ),
                        {"rid": smoke_run_id, "now": t0},
                    )
                ).scalar_one()
                r2 = (
                    await session.execute(
                        text(
                            """
                            INSERT INTO pa_recommendations (
                                run_id, symbol, direction, execution_timeframe, setup_name,
                                entry_zone_low, entry_zone_high, entry_ref_price,
                                initial_invalidation_level, magnet_target_1, computed_net_rr,
                                verdict, suggested_size_factor, macro_alignment, is_shadow,
                                cited_cards_json, da_reasons_json, user_feedback,
                                inferred_fill_status, ext_meta_json, created_at_utc
                            ) VALUES (
                                :rid, 'NVDA', 'LONG', '1H', 'Smoke VETO Shadow',
                                99.5, 100.5, 100.0, 95.0, 112.0, 2.4,
                                'VETO', 0.0, 'CONFLICT_MAJOR', TRUE,
                                '[{"card_id": "CARD-22-07", "source_pages": "p.94"}]'::jsonb,
                                '["反证A: 重大逆风宏观事件", "反证B: 高位阻力风险"]'::jsonb,
                                'UNRESPONDED', 'PENDING', '{"entry_order_type": "LIMIT"}'::jsonb, :now
                            ) RETURNING rec_id
                            """
                        ),
                        {"rid": smoke_shadow_run_id, "now": t0},
                    )
                ).scalar_one()
                created_rec_ids.extend([int(r1), int(r2)])

        # 1. Verify PostgreSQLReviewRepository: Track A -> Track B 2h reminder -> 5D/10D MFE/MAE
        repo = PostgreSQLReviewRepository(db.session_factory)
        clock = SimulatedClock(t_settle)
        bus = InProcessEventBus()
        df_1h = _make_1h_df(t0 + timedelta(minutes=30))
        df_1d = _make_1d_df(date(2026, 5, 5), n=12)

        tracker = DualTrackMFEMAETracker(
            repo=repo,
            candle_loader=lambda s, tf: df_1h if tf == "1H" else df_1d,
            clock=clock,
            event_bus=bus,
        )
        fill_decs = await tracker.run_track_a_fill_inference(t_settle)
        dec_map = {d.rec_id: d.new_status for d in fill_decs if d.rec_id in created_rec_ids}
        assert dec_map == {created_rec_ids[0]: "INFERRED_FILLED", created_rec_ids[1]: "INFERRED_FILLED"}

        reminded = await tracker.run_track_b_missed_click_reminders(t_settle)
        assert created_rec_ids[0] in reminded
        assert created_rec_ids[1] not in reminded  # VETO shadow MUST NOT remind user
        created_outbox_keys.append(f"missed_click:{created_rec_ids[0]}")

        batch = await tracker.run_daily_mfe_mae_settlement(t_settle, horizons=(5, 10))
        assert batch.settled_count >= 4

        # 2. Verify PostmortemEngine atomic commit to TBL-13 + TBL-15 P3
        pm = PostmortemEngine(repo=repo, clock=clock, event_bus=bus)
        report = await pm.generate_report(
            period="30D", now_utc=t_settle, persist_lessons_and_outbox=True
        )
        assert report.total_recommendations >= 2
        created_outbox_keys.append(f"review:30D:{report.period_label}")
        created_lesson_ids.extend([ls.lesson_id for ls in report.lessons if ls.lesson_id is not None])

        # 3. Verify tools/replay_run.py against REAL PostgreSQL `pa_readonly` role
        diff = await run_replay_cli(
            run_id=smoke_run_id,
            db_ro_url=env.database_ro_url,
            mode="offline",
        )
        assert diff.run_id == smoke_run_id
        assert diff.missing_charts_degraded is True
        assert "ERR-F09-003" in diff.error_codes
        assert len(diff.replayed_card_ids) >= 2

        # Physically verify PostgreSQL `pa_readonly` blocks any write attempt with ERR-F09-004
        ro_db = ReadOnlyReplayDatabase(env.database_ro_url)
        try:
            try:
                await ro_db.execute_readonly_query(
                    "DELETE FROM analysis_runs WHERE run_id = :rid",
                    {"rid": smoke_run_id},
                )
                raise AssertionError("Expected PostgreSQL pa_readonly to block DELETE!")
            except ReadOnlyViolationError as exc:
                assert "ERR-F09-004" in str(exc)
        finally:
            await ro_db.close()

        print("PHASE4_REAL_PG16_VERIFICATION_ALL_PASSED")
    finally:
        # Clean teardown: zero smoke debris left in trading_pa
        async with db.session_factory() as session:
            async with session.begin():
                if created_outbox_keys:
                    await session.execute(
                        text("DELETE FROM notification_outbox WHERE dedup_key = ANY(:ks)"),
                        {"ks": created_outbox_keys},
                    )
                if created_lesson_ids:
                    await session.execute(
                        text("DELETE FROM postmortem_lessons WHERE lesson_id = ANY(:ids)"),
                        {"ids": created_lesson_ids},
                    )
                if created_rec_ids:
                    await session.execute(
                        text("DELETE FROM mfe_mae_records WHERE rec_id = ANY(:ids)"),
                        {"ids": created_rec_ids},
                    )
                    await session.execute(
                        text("DELETE FROM pa_recommendations WHERE rec_id = ANY(:ids)"),
                        {"ids": created_rec_ids},
                    )
                await session.execute(
                    text("DELETE FROM analysis_runs WHERE run_id IN (:r1, :r2)"),
                    {"r1": smoke_run_id, "r2": smoke_shadow_run_id},
                )
        await db.dispose()


if __name__ == "__main__":
    asyncio.run(main())
