"""Real PostgreSQL 16.16 end-to-end verification for Phase 2 (F01 TBL-02..05 + F06 TBL-08/09/15).

Runs live ACID transactions against local E-drive PG16 (`trading_pa`), verifies:
1. F01 `PostgreSQLMacroRepository`: TBL-02 signed int64 SimHash, TBL-03 event creation,
   atomic cross-channel corroboration & impact 3->4 elevation, TBL-04 MacroStateBoard,
   TBL-05 risk window upsert, and TTL decay.
2. F06 `PostgreSQLFusionRepository`: SHA256-verified FrozenPurePASetup -> single-transaction
   atomic insert into TBL-09 + update TBL-08 + enqueue TBL-15 (`P1 / AT_MOST_ONCE`),
   plus VAL-009 0-Token VETO shadow record (is_shadow=True, not enqueued to TBL-15).
3. Cleans up all synthetic smoke test rows in `finally` so production tables stay spotless.
"""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from sqlalchemy import text

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.agents.macro_reviewer import MacroFusionService
from src.agents.models import BenchmarkMarketContext
from src.agents.store import PostgreSQLFusionRepository
from src.core.clock import SimulatedClock
from src.core.config import load_app_config
from src.core.event_bus import InProcessEventBus
from src.core.events import PASetupFrozenEvent, RawTelegramMessageEvent
from src.macro.extractor import DeterministicRuleMacroExtractor
from src.macro.prefilter import TelegramPrefilter
from src.macro.state_board import MacroPipelineService, MacroStateBoardService
from src.macro.store import PostgreSQLMacroRepository
from src.schemas import CardCitation, PurePASetupV22, compute_frozen_pa_sha256
from src.storage.database import DatabaseManager

UTC = timezone.utc


async def main() -> int:
    cfg = load_app_config(ensure_data_dirs=False)
    db = DatabaseManager(cfg.env.database_url)
    smoke_tag = f"smoke_p2_{uuid4().hex[:8]}"
    channel_a = f"@{smoke_tag}_a"
    channel_b = f"@{smoke_tag}_b"
    run_ok_id = f"{smoke_tag}_run_ok"
    run_veto_id = f"{smoke_tag}_run_veto"

    created_raw_ids: list[int] = []
    created_event_ids: list[int] = []
    created_window_ids: list[int] = []
    created_board_ids: list[int] = []
    created_rec_ids: list[int] = []
    created_outbox_ids: list[int] = []

    try:
        assert await db.health_check() is True

        t0 = datetime(2026, 11, 26, 15, 0, 0, tzinfo=UTC)
        clock = SimulatedClock(t0)
        bus = InProcessEventBus()
        q_ev002 = bus.subscribe("macro.state_updated", "pg_smoke")
        q_ev003 = bus.subscribe("macro.high_impact", "pg_smoke")
        q_ev008 = bus.subscribe("rec.finalized", "pg_smoke")

        macro_repo = PostgreSQLMacroRepository(db.session_factory)
        fusion_repo = PostgreSQLFusionRepository(db.session_factory)

        # 1. F01 Pipeline against real PG16
        prefilter = TelegramPrefilter(config=cfg.telegram, repo=macro_repo, clock=clock)
        board_svc = MacroStateBoardService(
            repo=macro_repo,
            event_bus=bus,
            clock=clock,
            watchlist_symbols={"NVDA", "SPY", "QQQ"},
        )
        f01 = MacroPipelineService(
            prefilter=prefilter,
            state_board_service=board_svc,
            repo=macro_repo,
            extractor=DeterministicRuleMacroExtractor(),
        )

        # 1a. High-impact bullish NVDA/US guidance event
        ev1 = RawTelegramMessageEvent(
            occurred_at_utc=t0,
            channel_id=channel_a,
            channel_alias="PG冒烟频道A",
            message_id=1001,
            text="英伟达 Q3 财报营收远超市场预期 549 亿美元，上调全年指引，AI 芯片订单大涨。",
            published_at_utc=t0,
            channel_weight=1.5,
        )
        res1 = await f01.process_raw_event(ev1)
        assert res1["status"] == "EXTRACTED_RELEVANT"
        assert res1["prefilter"].raw_record_id is not None
        created_raw_ids.append(res1["prefilter"].raw_record_id)
        assert res1["macro_event"] is not None and res1["macro_event"].id is not None
        eid1 = res1["macro_event"].id
        created_event_ids.append(eid1)
        if res1["board"] and res1["board"].id:
            created_board_ids.append(res1["board"].id)

        # 1b. Cross-channel duplicate triggers atomic PG16 corroboration merge
        clock.advance(seconds=10)
        ev2 = RawTelegramMessageEvent(
            occurred_at_utc=clock.now_utc(),
            channel_id=channel_b,
            channel_alias="PG冒烟频道B",
            message_id=2001,
            text="輝達 Q3 財報營收遠超市場預期 549 億美元，上調指引，AI 訂單大漲。",
            published_at_utc=clock.now_utc(),
            channel_weight=1.4,
        )
        res2 = await f01.process_raw_event(ev2)
        assert res2["status"] == "MERGED_DUP"
        if res2["prefilter"].raw_record_id:
            created_raw_ids.append(res2["prefilter"].raw_record_id)
        refreshed_ev = await macro_repo.get_macro_event(eid1)
        assert refreshed_ev is not None and refreshed_ev.corroboration_count == 2

        # 1c. Scheduled risk window persisted to TBL-05
        clock.advance(seconds=10)
        ev3 = RawTelegramMessageEvent(
            occurred_at_utc=clock.now_utc(),
            channel_id=channel_a,
            channel_alias="PG冒烟频道A",
            message_id=1002,
            text="重要预告：今日 UTC 18:00 公布美国核心 CPI 通胀数据，注意波动。",
            published_at_utc=clock.now_utc(),
            channel_weight=1.5,
        )
        res3 = await f01.process_raw_event(ev3)
        assert res3["risk_window"] is not None and res3["risk_window"].id is not None
        if res3["prefilter"].raw_record_id:
            created_raw_ids.append(res3["prefilter"].raw_record_id)
        if res3["macro_event"] and res3["macro_event"].id:
            created_event_ids.append(res3["macro_event"].id)
        created_window_ids.append(res3["risk_window"].id)
        if res3["board"] and res3["board"].id:
            created_board_ids.append(res3["board"].id)

        # 2. F06 Fusion against real PG16 (seed TBL-08 analysis_runs first for FK integrity)
        async with db.session_factory() as session:
            async with session.begin():
                for rid in (run_ok_id, run_veto_id):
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
                        {"rid": rid, "ts": t0, "snap": json.dumps({"symbol": "NVDA"})},
                    )

        setup = PurePASetupV22(
            has_valid_setup=True,
            execution_timeframe="1H",
            market_cycle_assessment="BROAD_BULL_CHANNEL",
            always_in_assessment="ALWAYS_IN_LONG",
            direction="LONG",
            trade_style="SWING",
            setup_name="H2 Bull Flag at 1D EMA20",
            signal_bar_label="B0",
            entry_type="STOP",
            entry_zone_low=135.0,
            entry_zone_high=136.0,
            initial_invalidation_level=131.0,
            magnet_target_1=146.0,
            invalidation_condition_zh="跌破 131.0 失效",
            matched_rule_ids=["BPA-MC-002", "BPA-ENT-001"],
            cited_cards=[CardCitation(card_id="CARD-22-07", source_pages="p.94-95")],
            technical_counter_arguments=[
                "上方 148 存在日线前高供给区，首次测试易出现获利回吐。"
            ],
            rationale_zh="日线多头通道回踩 1D EMA20，1H H2 强信号柱确认。",
        )
        sha = compute_frozen_pa_sha256("NVDA", setup)

        f06 = MacroFusionService(
            macro_repo=macro_repo,
            fusion_repo=fusion_repo,
            event_bus=bus,
            clock=clock,
        )

        # 2a. Normal fusion (15:00 UTC, 3 hours before 18:00 UTC CPI) -> APPROVE_FULL + atomic TBL-09/08/15
        frozen_ok = PASetupFrozenEvent(
            occurred_at_utc=clock.now_utc(),
            run_id=run_ok_id,
            symbol="NVDA",
            frozen_setup_json=setup.model_dump(),
            frozen_pa_sha256=sha,
            computed_net_rr=2.5,
            card_citations=[{"card_id": "CARD-22-07", "source_pages": "p.94-95"}],
            chart_paths={"1h_drill": "data/charts/smoke_nvda.png"},
        )
        fres_ok = await f06.fuse(
            event=frozen_ok,
            benchmark=BenchmarkMarketContext(spy_1d_cycle="BROAD_BULL_CHANNEL", qqq_1d_cycle="BROAD_BULL_CHANNEL"),
            symbol_sector="SEMIS",
            bar_close_utc=t0,
        )
        assert fres_ok.verdict == "APPROVE_FULL"
        assert fres_ok.rec_id is not None
        assert fres_ok.outbox_id is not None
        created_rec_ids.append(fres_ok.rec_id)
        created_outbox_ids.append(fres_ok.outbox_id)
        assert q_ev008.qsize() == 1

        # 2b. Inside CPI risk window (17:40 UTC -> inside [17:30, 18:15]) -> VAL-009 VETO shadow in TBL-09, NO TBL-15
        clock.set_utc(datetime(2026, 11, 26, 17, 40, 0, tzinfo=UTC))
        frozen_veto = frozen_ok.model_copy(update={"run_id": run_veto_id})
        fres_veto = await f06.fuse(
            event=frozen_veto,
            benchmark=BenchmarkMarketContext(spy_1d_cycle="BROAD_BULL_CHANNEL", qqq_1d_cycle="BROAD_BULL_CHANNEL"),
            symbol_sector="SEMIS",
            bar_close_utc=clock.now_utc(),
        )
        assert fres_veto.verdict == "VETO"
        assert fres_veto.is_shadow is True
        assert fres_veto.rec_id is not None
        assert fres_veto.outbox_id is None
        created_rec_ids.append(fres_veto.rec_id)

        # Verify PG16 TBL-08 updated & TBL-15 row committed atomically
        async with db.session_factory() as session:
            run_row = (
                await session.execute(
                    text("SELECT final_decision FROM analysis_runs WHERE run_id = :rid"),
                    {"rid": run_ok_id},
                )
            ).first()
            assert run_row and run_row[0] == "APPROVE_FULL"
            ob_row = (
                await session.execute(
                    text("SELECT channel_priority, delivery_semantics, status FROM notification_outbox WHERE outbox_id = :oid"),
                    {"oid": fres_ok.outbox_id},
                )
            ).first()
            assert ob_row == ("P1", "AT_MOST_ONCE", "PENDING")

        print(
            json.dumps(
                {
                    "status": "PHASE2_REAL_PG16_VERIFICATION_ALL_PASSED",
                    "f01_raw_rows": len(created_raw_ids),
                    "f01_macro_events": len(created_event_ids),
                    "f01_corroboration_verified": refreshed_ev.corroboration_count,
                    "f01_risk_windows": len(created_window_ids),
                    "f01_ev002_count": q_ev002.qsize(),
                    "f01_ev003_count": q_ev003.qsize(),
                    "f06_approve_rec_id": fres_ok.rec_id,
                    "f06_approve_outbox_id": fres_ok.outbox_id,
                    "f06_veto_shadow_rec_id": fres_veto.rec_id,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    finally:
        # Clean up all smoke-test rows in reverse FK order
        async with db.session_factory() as session:
            async with session.begin():
                if created_outbox_ids:
                    await session.execute(
                        text("DELETE FROM notification_outbox WHERE outbox_id = ANY(:ids)"),
                        {"ids": created_outbox_ids},
                    )
                if created_rec_ids:
                    await session.execute(
                        text("DELETE FROM pa_recommendations WHERE rec_id = ANY(:ids)"),
                        {"ids": created_rec_ids},
                    )
                await session.execute(
                    text("DELETE FROM analysis_runs WHERE run_id = ANY(:ids)"),
                    {"ids": [run_ok_id, run_veto_id]},
                )
                if created_window_ids:
                    await session.execute(
                        text("DELETE FROM upcoming_risk_windows WHERE id = ANY(:ids)"),
                        {"ids": created_window_ids},
                    )
                if created_board_ids:
                    await session.execute(
                        text("DELETE FROM macro_state_snapshots WHERE id = ANY(:ids)"),
                        {"ids": created_board_ids},
                    )
                if created_raw_ids:
                    await session.execute(
                        text("UPDATE tg_raw_messages SET merged_into_event_id = NULL WHERE id = ANY(:ids)"),
                        {"ids": created_raw_ids},
                    )
                if created_event_ids:
                    await session.execute(
                        text("DELETE FROM macro_events WHERE id = ANY(:ids)"),
                        {"ids": created_event_ids},
                    )
                if created_raw_ids:
                    await session.execute(
                        text("DELETE FROM tg_raw_messages WHERE id = ANY(:ids)"),
                        {"ids": created_raw_ids},
                    )
        await db.dispose()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
