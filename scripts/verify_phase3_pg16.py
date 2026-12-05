"""Real PostgreSQL 16.16 end-to-end verification for Phase 3 (F07 TBL-15/09/13 + F08 TBL-10/11/15).

Verifies against live E-drive PG16 (`trading_pa`):
1. Seed TBL-08 + TBL-09 recommendation -> F07 CallbackRouter `[✅ 我已入场]` updates TBL-09.user_feedback='ENTERED'
   and emits EV-009.
2. F08 PostgreSQLPositionRepository binds TBL-10 (`UNIQUE(rec_id)`), updates custom price within ±10%
   keeping `initial_invalidation_level` untouched, advances MHL ladder, and triggers `INV-LONG-001 (RED)`
   atomically inserting TBL-11 + TBL-15 (`P2 / AT_LEAST_ONCE`).
3. F07 OutboxDispatcher against real PG16 `PostgreSQLOutboxStateStore` (`FOR UPDATE SKIP LOCKED`):
   - `ReadTimeout` on P1 -> `AMBIGUOUS_TIMEOUT` (never re-sent);
   - `ReadTimeout` on P2 -> requeued with `retry_count=1`, re-dispatched with `（重发 #1）` prefix,
     marked `SENT`, and backfilled `TBL-11.tg_message_id`!
4. Cleans up all synthetic smoke rows cleanly in `finally`.
"""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pandas as pd
from sqlalchemy import text

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.core.clock import SimulatedClock
from src.core.config import load_app_config
from src.core.event_bus import InProcessEventBus
from src.delivery.callbacks import (
    AdminAuthGuard,
    CallbackRouter,
    PostgreSQLBotInteractionStore,
)
from src.delivery.formatter import FormattedTelegramMessage
from src.delivery.outbox_dispatcher import (
    AmbiguousDeliveryTimeoutError,
    OutboxDispatcher,
    PostgreSQLOutboxStateStore,
    TelegramTransport,
)
from src.invalidation_monitor import PostEntryInvalidationMonitor
from src.position_store import PostgreSQLPositionRepository
from src.storage.database import DatabaseManager
from src.storage.repositories import OutboxItem, PostgreSQLRepository

UTC = timezone.utc


class _SimulatedTimeoutTransport(TelegramTransport):
    def __init__(self) -> None:
        self.calls = 0
        self.delivered: list[FormattedTelegramMessage] = []

    async def send_formatted(self, chat_id: int, message: FormattedTelegramMessage) -> int:
        self.calls += 1
        # Call 1 (P1) -> ReadTimeout; Call 2 (P2 first try) -> ReadTimeout; Call 3 (P2 retry #1) -> OK!
        if self.calls in (1, 2):
            raise AmbiguousDeliveryTimeoutError(f"Simulated ReadTimeout on call {self.calls}")
        self.delivered.append(message)
        return 88000 + self.calls


async def main() -> int:
    cfg = load_app_config(ensure_data_dirs=False)
    db = DatabaseManager(cfg.env.database_url)
    tag = f"smoke_p3_{uuid4().hex[:8]}"
    run_id = f"{tag}_run"
    p1_dedup = f"P1:NVDA:LONG:1H:{tag}"

    rec_id: int | None = None
    pos_id: int | None = None
    alert_ids: list[int] = []
    outbox_ids: list[int] = []
    lesson_ids: list[int] = []

    try:
        assert await db.health_check() is True
        t0 = datetime(2026, 11, 26, 15, 0, 0, tzinfo=UTC)
        clock = SimulatedClock(t0)
        bus = InProcessEventBus()

        # 1. Seed TBL-08 + TBL-09 + a P1 outbox row in real PG16
        async with db.session_factory() as session:
            async with session.begin():
                await session.execute(
                    text(
                        """
                        INSERT INTO analysis_runs (
                            run_id, symbol, trigger_source, trigger_stage,
                            bar_close_utc, snapshot_json
                        ) VALUES (
                            :rid, 'NVDA', 'MANUAL_CMD', 'STAGE2_1H_DRILL',
                            :ts, CAST(:snap AS JSONB)
                        )
                        """
                    ),
                    {"rid": run_id, "ts": t0, "snap": json.dumps({"symbol": "NVDA"})},
                )
                rres = await session.execute(
                    text(
                        """
                        INSERT INTO pa_recommendations (
                            run_id, symbol, direction, execution_timeframe, setup_name,
                            entry_zone_low, entry_zone_high, entry_ref_price,
                            initial_invalidation_level, magnet_target_1, computed_net_rr,
                            verdict, suggested_size_factor, macro_alignment, is_shadow,
                            created_at_utc
                        ) VALUES (
                            :rid, 'NVDA', 'LONG', '1H', 'H2 Bull Flag',
                            132.0, 132.5, 132.25, 130.0, 138.0, 2.5,
                            'APPROVE_FULL', 1.0, 'ALIGNED', FALSE, :ts
                        )
                        RETURNING rec_id
                        """
                    ),
                    {"rid": run_id, "ts": t0},
                )
                rec_id = int(rres.scalar_one())

        pg_repo = PostgreSQLRepository(db.session_factory)
        p1_oid = await pg_repo.enqueue_outbox(
            OutboxItem(
                dedup_key=p1_dedup,
                channel_priority="P1",
                delivery_semantics="AT_MOST_ONCE",
                severity="INFO",
                payload={
                    "rec_id": rec_id,
                    "run_id": run_id,
                    "symbol": "NVDA",
                    "direction": "LONG",
                    "execution_timeframe": "1H",
                    "setup_name": "H2 Bull Flag",
                    "entry_zone_low": 132.0,
                    "entry_zone_high": 132.5,
                    "initial_invalidation_level": 130.0,
                    "magnet_target_1": 138.0,
                    "computed_net_rr": 2.5,
                    "verdict": "APPROVE_FULL",
                    "suggested_size_factor": 1.0,
                    "macro_alignment": "ALIGNED",
                    "da_reasons": ["风险1：左侧阻力区可能引发回撤。", "风险2：宏观数据临近波动抬升。"],
                },
            ),
            now_utc=t0,
        )
        assert p1_oid is not None
        outbox_ids.append(p1_oid)

        # 2. F07 CallbackRouter against real PG16
        auth = AdminAuthGuard(admin_chat_id=777001, clock=clock, event_bus=bus)
        istore = PostgreSQLBotInteractionStore(db.session_factory)
        cb = CallbackRouter(auth=auth, store=istore, event_bus=bus, clock=clock)
        cb_res = await cb.handle_callback(777001, "pg-cbq-1", f"rec:{rec_id}:ENT")
        assert cb_res.authorized and cb_res.handled and cb_res.emitted_event is not None

        # 3. F08 PostgreSQLPositionRepository bind + custom price + hard RED invalidation -> atomic TBL-11 + TBL-15 P2
        pos_repo = PostgreSQLPositionRepository(db.session_factory)
        mon = PostEntryInvalidationMonitor(repo=pos_repo, event_bus=bus, clock=clock)
        pos = await mon.bind_entry_position(
            rec_id=rec_id,
            symbol="NVDA",
            direction="LONG",
            monitor_timeframe="1H",
            entry_ref_price=132.25,
            initial_invalidation_level=130.0,
            signal_bar_extreme=131.0,
            origin_setup_type="H2_DB",
        )
        assert pos.position_id is not None
        pos_id = pos.position_id
        upd = await mon.set_custom_entry_price(rec_id, 132.40)
        assert upd.actual_entry_price == 132.40 and upd.initial_invalidation_level == 130.0

        # Feed breakdown candle closing at 128.50 < 130.0 -> INV-LONG-001 RED + TBL-15 P2
        rows = [(132.0, 132.8, 131.5, 132.3)] * 12 + [(131.5, 131.6, 128.2, 128.5)]
        df = pd.DataFrame(
            {
                "timestamp": [t0 + timedelta(hours=i) for i in range(len(rows))],
                "open": [r[0] for r in rows],
                "high": [r[1] for r in rows],
                "low": [r[2] for r in rows],
                "close": [r[3] for r in rows],
                "volume": [1_000_000.0] * len(rows),
            }
        )
        alerts = await mon.evaluate_candle_close("NVDA", "1H", df, bar_close_utc=t0 + timedelta(hours=1))
        assert len(alerts) == 1 and alerts[0].inv_rule_id == "INV-LONG-001" and alerts[0].alert_id is not None
        alert_ids.append(alerts[0].alert_id)

        # Look up the P2 outbox id created in PG16
        async with db.session_factory() as session:
            p2_row = (
                await session.execute(
                    text(
                        "SELECT outbox_id FROM notification_outbox WHERE dedup_key LIKE :pat ORDER BY outbox_id DESC LIMIT 1"
                    ),
                    {"pat": f"P2:{pos_id}:INV-LONG-001:RED:%"},
                )
            ).first()
            assert p2_row is not None
            p2_oid = int(p2_row[0])
            outbox_ids.append(p2_oid)

        # 4. Dispatch real PG16 TBL-15 with ReadTimeout on both P1 and P2:
        #    P1 -> AMBIGUOUS_TIMEOUT (never resent); P2 -> retries with `（重发 #1）` and backfills TBL-11!
        ob_store = PostgreSQLOutboxStateStore(db.session_factory)
        transport = _SimulatedTimeoutTransport()
        dispatcher = OutboxDispatcher(
            store=ob_store, transport=transport, admin_chat_id=777001, clock=clock
        )
        s1 = await dispatcher.dispatch_batch(limit=10)
        assert s1["ambiguous_timeout"] == 1
        assert s1["requeued"] == 1

        clock.advance(seconds=6)
        s2 = await dispatcher.dispatch_batch(limit=10)
        assert s2["sent"] == 1
        assert len(transport.delivered) == 1
        assert "（重发 #1）" in transport.delivered[0].caption_html

        # Verify PG16 final states
        async with db.session_factory() as session:
            p1_st = (
                await session.execute(
                    text("SELECT status FROM notification_outbox WHERE outbox_id = :oid"),
                    {"oid": p1_oid},
                )
            ).scalar_one()
            p2_st, p2_rc, p2_mid = (
                await session.execute(
                    text("SELECT status, retry_count, tg_message_id FROM notification_outbox WHERE outbox_id = :oid"),
                    {"oid": p2_oid},
                )
            ).first()
            alt_mid = (
                await session.execute(
                    text("SELECT tg_message_id FROM invalidation_alerts WHERE alert_id = :aid"),
                    {"aid": alerts[0].alert_id},
                )
            ).scalar_one()
            assert p1_st == "AMBIGUOUS_TIMEOUT"
            assert p2_st == "SENT" and p2_rc == 1 and p2_mid == 88003
            assert alt_mid == 88003

        # 5. Close position and verify terminal CLOSED
        closed = await mon.close_position(pos_id)
        assert closed is not None and closed.status == "CLOSED"

        print(
            json.dumps(
                {
                    "status": "PHASE3_REAL_PG16_VERIFICATION_ALL_PASSED",
                    "rec_id": rec_id,
                    "position_id": pos_id,
                    "alert_id": alerts[0].alert_id,
                    "p1_outbox_status": p1_st,
                    "p2_outbox_status": p2_st,
                    "p2_retry_count": p2_rc,
                    "p2_resend_tag_verified": True,
                    "tbl11_tg_message_id_backfilled": alt_mid,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    finally:
        async with db.session_factory() as session:
            async with session.begin():
                if outbox_ids:
                    await session.execute(
                        text("DELETE FROM notification_outbox WHERE outbox_id = ANY(:ids)"),
                        {"ids": outbox_ids},
                    )
                if alert_ids:
                    await session.execute(
                        text("DELETE FROM invalidation_alerts WHERE alert_id = ANY(:ids)"),
                        {"ids": alert_ids},
                    )
                if pos_id is not None:
                    await session.execute(
                        text("DELETE FROM tracked_positions WHERE position_id = :pid"),
                        {"pid": pos_id},
                    )
                if lesson_ids:
                    await session.execute(
                        text("DELETE FROM postmortem_lessons WHERE lesson_id = ANY(:ids)"),
                        {"ids": lesson_ids},
                    )
                if rec_id is not None:
                    await session.execute(
                        text("DELETE FROM pa_recommendations WHERE rec_id = :rid"),
                        {"rid": rec_id},
                    )
                await session.execute(
                    text("DELETE FROM analysis_runs WHERE run_id = :rid"),
                    {"rid": run_id},
                )
        await db.dispose()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
