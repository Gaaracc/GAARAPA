"""W4-03 End-to-End Integration Test covering full BF-00 closed loop & 8-service runtime lifecycle.

Verifies the complete V2.2.1 chain in a single deterministic test run:
1. Mock Telegram public channel flash (EV-001) -> F01 prefilter/extractor -> US Equity MacroStateBoard
2. Closed multi-timeframe US equity OHLCV -> F03 Stage-1/Stage-2 + 4-scale PNG -> F04 Router
   -> F05 Clean-Room Node-B + Layer-3 Validator + SHA256 Freeze (EV-007)
3. F06 Node-C Macro Fusion + >=2 Devil's Advocate reasons -> atomic TBL-09 + TBL-15 (P1)
4. F07 OutboxDispatcher -> Mock Telegram Bot delivers P1 card + buttons (zero autotrade phrases)
5. User clicks `[✅ 我已入场]` -> CallbackRouter emits EV-009 -> F08 binds ACTIVE TrackedPosition
6. Subsequent 1H closed breakdown bars -> F08 fires INV-LONG-001 RED + UI-IMG-05 -> atomic TBL-11 + TBL-15 (P2)
   -> F07 delivers P2 RED alert (piercing `/mute`!)
7. Subsequent 5 trading days close -> F09 Track A fill inference + 5D MFE/MAE + `alert_saved_r`
   + Weekly Postmortem P3 report
8. `TradingBotApplication` boots all 8 supervised services and executes clean graceful shutdown.
"""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

import pandas as pd
import pytest

from src.agents.macro_reviewer import DeterministicMacroReviewerBackend, MacroFusionService
from src.agents.models import BenchmarkMarketContext
from src.agents.store import InMemoryFusionRepository
from src.bpa_engine import analyze_bpa_structure
from src.chart_renderer import render_invalidation_chart
from src.core.clock import SimulatedClock
from src.core.config import load_app_config
from src.core.event_bus import InProcessEventBus
from src.core.events import PASetupFrozenEvent, RawTelegramMessageEvent
from src.delivery.callbacks import AdminAuthGuard, CallbackRouter, InMemoryBotInteractionStore
from src.delivery.formatter import FormattedTelegramMessage, encode_callback
from src.delivery.outbox_dispatcher import (
    InMemoryOutboxStateStore,
    MuteController,
    OutboxDispatcher,
    TelegramTransport,
)
from src.invalidation_monitor import PostEntryInvalidationMonitor
from src.knowledge.models import ContextFingerprint
from src.knowledge.router import KnowledgeRouter
from src.llm_vision import VisionPAAnalyst
from src.macro.prefilter import TelegramPrefilter
from src.macro.state_board import MacroPipelineService, MacroStateBoardService
from src.macro.store import InMemoryMacroRepository
from src.main import TradingBotApplication
from src.market.parquet_store import ParquetCandleStore
from src.pipeline import PurePAPipeline
from src.position_store import InMemoryPositionRepository
from src.review.mfe_mae_tracker import DualTrackMFEMAETracker
from src.review.models import TrackableRecommendation
from src.review.postmortem import PostmortemEngine
from src.review.store import InMemoryReviewRepository
from src.schemas import (
    BPAStructureSnapshot,
    CardCitation,
    LLMUsageStats,
    PurePASetup,
    PurePASetupV22,
    compute_frozen_pa_sha256,
)
from src.storage.repositories import InMemoryTestRepository
from src.validator import AlBrooksHardValidator, load_valid_rule_ids

UTC = timezone.utc
PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent


class RecordingTelegramTransport(TelegramTransport):
    """Captures all outbound P1-P4 Telegram deliveries for end-to-end assertions."""

    def __init__(self) -> None:
        self.sent: list[tuple[int, FormattedTelegramMessage]] = []
        self._msg_id = 1000

    async def send_formatted(self, chat_id: int, message: FormattedTelegramMessage) -> int:
        self._msg_id += 1
        self.sent.append((chat_id, message))
        return self._msg_id


class DeterministicBullBreakoutAnalyst(VisionPAAnalyst):
    """Stub Node-B vision analyst returning a clean schema-compliant PurePASetupV22."""

    def __init__(self, card_id: str = "CARD-15-01", source_pages: str = "p.38-40"):
        self._card_id = card_id
        self._source_pages = source_pages

    def analyze(
        self,
        snapshot: BPAStructureSnapshot,
        image_paths: list[Path],
        rules_text: str,
        repair_feedback: Optional[str] = None,
        dead_ends: Optional[list[str]] = None,
    ) -> tuple[PurePASetup, LLMUsageStats]:
        px = snapshot.current_price
        atr = snapshot.atr_20_ltf
        entry_lo = round(px - 0.10 * atr, 2)
        entry_hi = round(px + 0.10 * atr, 2)
        inv_lvl = round(px - 1.5 * atr, 2)
        tp1 = round(px + 3.8 * atr, 2)  # >= 2.5R net
        setup = PurePASetupV22(
            has_valid_setup=True,
            execution_timeframe="1H",
            market_cycle_assessment=snapshot.ltf_market_cycle,
            always_in_assessment="ALWAYS_IN_LONG",
            direction="LONG",
            trade_style="SWING",
            setup_name="Strong Bull H2 Breakout Continuation",
            signal_bar_label="B0",
            entry_type="LIMIT",
            entry_zone_low=entry_lo,
            entry_zone_high=entry_hi,
            initial_invalidation_level=inv_lvl,
            magnet_target_1=tp1,
            invalidation_condition_zh=f"1H 实体收盘跌破 {inv_lvl:.2f} 则多头波段结构失效",
            matched_rule_ids=["BPA-MC-001", "BPA-ENT-001"],
            cited_cards=[CardCitation(card_id=self._card_id, source_pages=self._source_pages)],
            trap_exclusion_notes=["已逐条排除顶部高潮耗竭与 Barbwire 铁丝网震荡陷阱，信号柱实体饱满且收于高位。"],
            technical_counter_arguments=[
                "若上方前高阻力区出现连续长上影线滞涨，可能演变为高位宽幅震荡区间。",
                "若次根跟随柱未能延续收阳且回吞信号柱实体过半，短线多头动能将明显衰竭。",
            ],
            rationale_zh="日线多头趋势延续，1H 在均线与前高突破回踩处收出强势多头信号柱，顺势看向等距测量目标。",
        ).to_pure_pa_setup()
        usage = LLMUsageStats(
            provider="antigravity_native",
            model="e2e-stub-v1",
            input_tokens=0,
            output_tokens=0,
            latency_ms=5,
            estimated_cost_usd=0.0,
        )
        return setup, usage


def _build_trending_ohlcv(start_utc: datetime, n: int, step_hours: int, start_price: float, drift: float) -> pd.DataFrame:
    rows = []
    px = start_price
    cur = start_utc
    for i in range(n):
        o = px
        # Smooth upward trend with small healthy pullbacks every 6 bars
        delta = -drift * 0.4 if (i % 6 == 4 and i < n - 3) else drift
        c = o + delta
        h = max(o, c) + abs(drift) * 0.45
        lo = min(o, c) - abs(drift) * 0.35
        rows.append(
            {
                "bar_open_utc": cur,
                "bar_close_utc": cur + timedelta(hours=step_hours),
                "open": round(o, 4),
                "high": round(h, 4),
                "low": round(lo, 4),
                "close": round(c, 4),
                "volume": 500_000.0 + i * 1000.0,
                "adj_factor": 1.0,
            }
        )
        px = c
        cur += timedelta(hours=step_hours)
    return pd.DataFrame(rows)


def _build_1d_bars_from_date(start_d: date, ohlc_rows: list[tuple[float, float, float, float]]) -> pd.DataFrame:
    rows = []
    cur = start_d
    for o, h, lo, c in ohlc_rows:
        while cur.weekday() >= 5:
            cur += timedelta(days=1)
        rows.append(
            {
                "bar_open_utc": datetime(cur.year, cur.month, cur.day, 14, 30, tzinfo=UTC),
                "bar_close_utc": datetime(cur.year, cur.month, cur.day, 21, 0, tzinfo=UTC),
                "open": o,
                "high": h,
                "low": lo,
                "close": c,
                "volume": 1_500_000.0,
                "adj_factor": 1.0,
            }
        )
        cur += timedelta(days=1)
    return pd.DataFrame(rows)


@pytest.mark.asyncio
async def test_e2e_full_bf00_chain_macro_to_p1_entry_p2_red_and_f09_mfe_mae(tmp_path: Path):
    """Full end-to-end chain from Telegram macro flash -> P1 -> Entry -> Breakdown P2 RED -> F09 MFE/MAE."""
    t0 = datetime(2026, 5, 4, 15, 30, tzinfo=UTC)
    clock = SimulatedClock(t0)
    bus = InProcessEventBus()
    cfg = load_app_config(config_dir=PROJECT_ROOT / "config", ensure_data_dirs=False)

    # 1. F01 Macro Ingestion: bullish NVDA / AI semiconductor news -> RISK_ON board
    macro_repo = InMemoryMacroRepository()
    prefilter = TelegramPrefilter(config=cfg.telegram, repo=macro_repo, clock=clock)
    board_svc = MacroStateBoardService(macro_repo, bus, clock=clock)
    macro_pipe = MacroPipelineService(prefilter, board_svc, macro_repo)

    raw_ev = RawTelegramMessageEvent(
        occurred_at_utc=t0,
        channel_id="@finguider_official",
        channel_alias="FinGuider",
        message_id=90001,
        text="美国核心 CPI 通胀低于市场预期，美联储降息预期升温，美股三大指数与英伟达 NVDA 半导体板块大涨走高",
        published_at_utc=t0 - timedelta(minutes=2),
        channel_weight=1.3,
    )
    mres = await macro_pipe.process_raw_event(raw_ev)
    assert mres["status"] == "EXTRACTED_RELEVANT"
    board = await macro_repo.get_latest_state_board("us_equity")
    assert board is not None and board.net_bias == "RISK_ON"

    # 2. F03/F04/F05: Layer-1 -> Knowledge Router -> Clean-Room Node-B -> SHA256 Freeze
    df_1d = _build_trending_ohlcv(t0 - timedelta(days=200), n=120, step_hours=24, start_price=90.0, drift=0.35)
    df_1h = _build_trending_ohlcv(t0 - timedelta(hours=140), n=140, step_hours=1, start_price=110.0, drift=0.16)
    snap_1h = analyze_bpa_structure(df_1d, df_1h, "NVDA", "1D", "1H")

    kb_router = KnowledgeRouter(project_root=PROJECT_ROOT)
    fp = ContextFingerprint(
        operating_mode="STAGE2_1H_DRILLDOWN",
        market_cycle=snap_1h.ltf_market_cycle,
        htf_market_cycle=snap_1h.htf_market_cycle,
        candidate_patterns=[p.pattern_type for p in snap_1h.candidate_patterns],
        active_flags=list(snap_1h.active_flags),
    )
    bundle = kb_router.route(fp)
    assert len(bundle.selected_cards) >= 2

    rules_file = PROJECT_ROOT / "rules" / "al_brooks_core.md"
    validator = AlBrooksHardValidator(valid_rule_ids=load_valid_rule_ids(rules_file))
    primary_card = bundle.selected_cards[0]
    pipeline = PurePAPipeline(
        analyst=DeterministicBullBreakoutAnalyst(
            card_id=primary_card.card_id, source_pages=primary_card.source_pages
        ),
        validator=validator,
        rules_text=rules_file.read_text(encoding="utf-8"),
        max_attempts=2,
        event_bus=bus,
    )
    pipe_res = pipeline.run(
        case_id="run-e2e-nvda-1",
        snapshot=snap_1h,
        chart_paths={},
        knowledge_bundle=bundle,
    )
    assert pipe_res.decision == "TRADE_PLAN", pipe_res.validation_history
    assert pipe_res.frozen_setup is not None
    frozen = pipe_res.frozen_setup
    assert frozen.verify_integrity() is True

    # 3. F06 Node-C Macro Fusion -> Atomic TBL-09 + TBL-15 (P1)
    fusion_repo = InMemoryFusionRepository()
    fusion_svc = MacroFusionService(
        macro_repo=macro_repo,
        fusion_repo=fusion_repo,
        event_bus=bus,
        clock=clock,
        reviewer_backend=DeterministicMacroReviewerBackend(),
    )
    ev_frozen = PASetupFrozenEvent(
        occurred_at_utc=t0,
        run_id="run-e2e-nvda-1",
        symbol="NVDA",
        frozen_setup_json=frozen.setup.model_dump(mode="json"),
        frozen_pa_sha256=compute_frozen_pa_sha256("NVDA", frozen.setup),
        computed_net_rr=frozen.computed_net_rr,
        card_citations=[{"card_id": "CARD-22-07", "source_pages": "p.94"}],
        chart_paths={},
    )
    fres = await fusion_svc.fuse(
        event=ev_frozen,
        benchmark=BenchmarkMarketContext(spy_1d_cycle="BROAD_BULL_CHANNEL", qqq_1d_cycle="BROAD_BULL_CHANNEL", vix_close=15.0),
        symbol_sector="SEMIS",
    )
    assert fres.verdict == "APPROVE_FULL"
    assert fres.rec_id is not None and fres.outbox_id is not None
    rec = fres.recommendation
    assert rec is not None
    assert len(rec.da_reasons) >= 2

    # 4. F07 OutboxDispatcher delivers P1 to Mock Phone Bot
    base_repo = InMemoryTestRepository()
    outbox_store = InMemoryOutboxStateStore(base_repo)
    for item in fusion_repo.outbox.values():
        await base_repo.enqueue_outbox(item, t0)

    transport = RecordingTelegramTransport()
    mute = MuteController(clock)
    dispatcher = OutboxDispatcher(
        store=outbox_store,
        transport=transport,
        admin_chat_id=777888,
        mute_controller=mute,
        clock=clock,
    )
    p1_stats = await dispatcher.dispatch_batch(limit=5)
    assert p1_stats["sent"] == 1
    assert len(transport.sent) == 1
    assert "NVDA" in transport.sent[0][1].caption_html
    assert "反证" in transport.sent[0][1].caption_html

    # 5. User clicks `[✅ 我已入场]` -> CallbackRouter -> EV-009 -> F08 binds ACTIVE position
    inter_store = InMemoryBotInteractionStore()
    inter_store.recommendations[fres.rec_id] = {
        "rec_id": fres.rec_id,
        "run_id": "run-e2e-nvda-1",
        "symbol": "NVDA",
        "direction": "LONG",
        "entry_ref_price": rec.entry_ref_price,
        "user_feedback": "UNRESPONDED",
        "user_feedback_note": None,
    }
    cb_router = CallbackRouter(
        auth=AdminAuthGuard(admin_chat_id=777888, clock=clock, event_bus=bus),
        store=inter_store,
        event_bus=bus,
        clock=clock,
    )
    cb_res = await cb_router.handle_callback(
        chat_id=777888,
        callback_query_id="cb-e2e-enter",
        callback_data=encode_callback("rec", fres.rec_id, "ENT"),
    )
    assert cb_res.authorized and cb_res.handled and cb_res.emitted_event is not None

    pos_repo = InMemoryPositionRepository()
    monitor = PostEntryInvalidationMonitor(
        repo=pos_repo,
        event_bus=bus,
        clock=clock,
        chart_output_dir=tmp_path / "inv_charts",
        chart_renderer_fn=render_invalidation_chart,
    )
    pos = await monitor.bind_entry_position(
        rec_id=fres.rec_id,
        symbol="NVDA",
        direction="LONG",
        monitor_timeframe="1H",
        entry_ref_price=rec.entry_ref_price,
        initial_invalidation_level=rec.initial_invalidation_level,
        signal_bar_extreme=rec.initial_invalidation_level,
        origin_setup_type=rec.setup_name,
        origin_card_ids=["CARD-22-07"],
    )
    assert pos.status == "ACTIVE"

    # 6. Enable /mute 4h -> Next 1H closes hard breakdown below initial_invalidation_level
    #    F08 emits RED INV-LONG-001 -> TBL-15 P2 -> F07 pierces /mute with UI-IMG-05 chart!
    mute.set_mute_hours(4)
    t_break = t0 + timedelta(hours=2)
    clock.set_utc(t_break)
    inv_lvl = rec.initial_invalidation_level
    df_break = df_1h.copy()
    # Append 2 strong bear bars closing firmly below initial_invalidation_level
    extra = pd.DataFrame(
        [
            {
                "bar_open_utc": t0,
                "bar_close_utc": t0 + timedelta(hours=1),
                "open": rec.entry_ref_price,
                "high": rec.entry_ref_price + 0.3,
                "low": inv_lvl - 0.8,
                "close": inv_lvl - 0.6,
                "volume": 900_000.0,
                "adj_factor": 1.0,
            },
            {
                "bar_open_utc": t0 + timedelta(hours=1),
                "bar_close_utc": t_break,
                "open": inv_lvl - 0.6,
                "high": inv_lvl - 0.5,
                "low": inv_lvl - 2.2,
                "close": inv_lvl - 2.0,
                "volume": 1_200_000.0,
                "adj_factor": 1.0,
            },
        ]
    )
    df_break = pd.concat([df_break, extra], ignore_index=True)

    alerts = await monitor.evaluate_candle_close("NVDA", "1H", df_break, t_break)
    assert len(alerts) >= 1
    red_alert = next(a for a in alerts if a.severity == "RED")
    assert red_alert.inv_rule_id == "INV-LONG-001"
    assert red_alert.chart_path is not None and Path(red_alert.chart_path).exists()

    for ob in (pos_repo.outbox.values() if isinstance(pos_repo.outbox, dict) else pos_repo.outbox):
        await base_repo.enqueue_outbox(ob, t_break)
    p2_stats = await dispatcher.dispatch_batch(limit=5)
    assert p2_stats["sent"] >= 1
    # P2 RED pierced mute!
    p2_sent = [m for _, m in transport.sent[1:] if "红警" in m.caption_html]
    assert len(p2_sent) >= 1
    assert any("INV-LONG-001" in m.caption_html for m in p2_sent)
    assert all(len(m.photo_paths) == 1 for m in p2_sent)

    # 7. F09 Dual-Track MFE/MAE Settlement & Postmortem (5 trading days later, price falls further -> alert_saved_r > 0)
    t_settle = datetime(2026, 5, 13, 22, 0, tzinfo=UTC)
    clock.set_utc(t_settle)
    review_repo = InMemoryReviewRepository()
    review_repo.add_recommendation(
        TrackableRecommendation(
            rec_id=fres.rec_id,
            run_id="run-e2e-nvda-1",
            symbol="NVDA",
            direction="LONG",
            execution_timeframe="1H",
            setup_name=rec.setup_name,
            entry_zone_low=rec.entry_zone_low,
            entry_zone_high=rec.entry_zone_high,
            entry_ref_price=rec.entry_ref_price,
            initial_invalidation_level=rec.initial_invalidation_level,
            magnet_target_1=rec.magnet_target_1,
            computed_net_rr=rec.computed_net_rr,
            verdict="APPROVE_FULL",
            suggested_size_factor=1.0,
            macro_alignment="ALIGNED",
            is_shadow=False,
            cited_cards=[{"card_id": "CARD-22-07", "source_pages": "p.94"}],
            user_feedback="ENTERED",
            inferred_fill_status="PENDING",
            ext_meta={"entry_order_type": "LIMIT"},
            created_at_utc=t0 - timedelta(minutes=30),
        )
    )
    review_repo.add_alert(
        fres.rec_id,
        {
            "alert_id": red_alert.alert_id,
            "position_id": pos.position_id,
            "rec_id": fres.rec_id,
            "symbol": "NVDA",
            "inv_rule_id": red_alert.inv_rule_id,
            "severity": "RED",
            "trigger_bar_close_utc": t_break,
            "trigger_price": red_alert.trigger_price,
            "user_ack": "CLOSED",
            "created_at_utc": t_break,
        },
    )

    # 1H bar touching entry zone without breaking inv_lvl on the entry bar itself
    df_fill_1h = pd.DataFrame(
        [
            {
                "bar_open_utc": t0 - timedelta(minutes=15),
                "bar_close_utc": t0 + timedelta(minutes=45),
                "open": rec.entry_ref_price,
                "high": rec.entry_zone_high + 0.2,
                "low": rec.entry_zone_low - 0.05,
                "close": rec.entry_ref_price,
                "volume": 400_000.0,
                "adj_factor": 1.0,
            }
        ]
    )
    # Next 5 trading days dump well below red_alert.trigger_price -> positive alert_saved_r!
    dump_base = red_alert.trigger_price
    df_post_1d = _build_1d_bars_from_date(
        date(2026, 5, 5),
        [
            (dump_base, dump_base + 0.5, dump_base - 3.0, dump_base - 2.5),
            (dump_base - 2.5, dump_base - 2.0, dump_base - 6.0, dump_base - 5.0),
            (dump_base - 5.0, dump_base - 4.0, dump_base - 7.0, dump_base - 6.0),
            (dump_base - 6.0, dump_base - 5.0, dump_base - 8.0, dump_base - 7.0),
            (dump_base - 7.0, dump_base - 6.0, dump_base - 9.0, dump_base - 8.5),
        ],
    )

    tracker = DualTrackMFEMAETracker(
        repo=review_repo,
        candle_loader=lambda sym, tf: df_fill_1h if tf == "1H" else df_post_1d,
        clock=clock,
        event_bus=bus,
    )
    fill_decs = await tracker.run_track_a_fill_inference(t_settle)
    assert fill_decs[0].new_status == "INFERRED_FILLED"

    settled = await tracker.run_daily_mfe_mae_settlement(t_settle, horizons=(5,))
    assert settled.settled_count == 1
    m5 = review_repo.mfe_mae[(fres.rec_id, 5)]
    assert m5.first_alert_id == red_alert.alert_id
    assert m5.alert_saved_r is not None and m5.alert_saved_r > 0.0

    pm = PostmortemEngine(repo=review_repo, clock=clock, event_bus=bus)
    report = await pm.generate_report(period="30D", now_utc=t_settle, persist_lessons_and_outbox=True)
    assert report.total_recommendations == 1
    assert report.alert_quality.avg_alert_saved_r > 0.0
    assert len(review_repo.outbox) == 1 and review_repo.outbox[0].channel_priority == "P3"


@pytest.mark.asyncio
async def test_app_runtime_boots_all_8_services_and_gracefully_shuts_down(tmp_path: Path):
    """Verify TradingBotApplication wires all 8 supervised services and shuts down cleanly."""
    cfg = load_app_config(config_dir=PROJECT_ROOT / "config", ensure_data_dirs=False)
    cfg.env.data_dir = tmp_path
    # Disable live web polling in unit test so zero network traffic is attempted
    for ch in cfg.telegram.channels:
        ch.enabled = False

    base_repo = InMemoryTestRepository()
    clock = SimulatedClock(datetime(2026, 5, 4, 15, 0, tzinfo=UTC))
    app = TradingBotApplication(
        config=cfg,
        clock=clock,
        trading_repo=base_repo,
        macro_repo=InMemoryMacroRepository(),
        fusion_repo=InMemoryFusionRepository(),
        position_repo=InMemoryPositionRepository(),
        review_repo=InMemoryReviewRepository(),
        outbox_store=InMemoryOutboxStateStore(base_repo),
        interaction_store=InMemoryBotInteractionStore(),
        telegram_transport=RecordingTelegramTransport(),
        enable_ptb_polling=False,
        outbox_poll_interval_sec=0.1,
        lease_reclaim_interval_sec=0.1,
        ttl_decay_interval_sec=0.2,
        market_tick_interval_sec=0.2,
    )
    assert len(app.supervisor.heartbeats) == 8
    await app.start()
    await asyncio.sleep(0.15)
    assert all(hb.status == "RUNNING" for hb in app.supervisor.heartbeats.values())

    # Seam 5: Verify execution gateway physically blocks any order attempt
    with pytest.raises(NotImplementedError):
        await app.execution_gateway.cancel_order("ord-forbidden-1")

    await app.shutdown(reason="TEST_SIGINT", grace_timeout_sec=5.0)
    assert all(hb.status == "STOPPED" for hb in app.supervisor.heartbeats.values())


@pytest.mark.asyncio
async def test_friday_pa_assistant_full_closed_loop_f06_p1_f08_f09(tmp_path: Path):
    """Verify Friday PA LONG -> analysis_runs -> F06 -> P1 Friday button card -> F08 -> F09 + VETO/WAIT paths."""
    from src.macro.models import MacroStateBoard, UpcomingRiskWindow
    from src.pa_assistant import (
        FridayPAAssistant,
        _CitedCardRef,
        _FridayStockChartVerdict,
        _FridayStockSetupPlan,
    )

    t0 = datetime(2026, 5, 4, 15, 30, tzinfo=UTC)
    clock = SimulatedClock(t0)
    cfg = load_app_config(config_dir=PROJECT_ROOT / "config", ensure_data_dirs=False)
    cfg.env.app_env = "test"
    cfg.env.data_dir = tmp_path
    cfg.env.tg_admin_chat_id = 777001
    for ch in cfg.telegram.channels:
        ch.enabled = False

    # Prepare realistic trending Parquet candles for NVDA + benchmarks (SPY, QQQ, ^VIX)
    pstore = ParquetCandleStore(tmp_path)
    df_1w = _build_trending_ohlcv(t0 - timedelta(days=900), n=120, step_hours=168, start_price=60.0, drift=0.55)
    df_1d = _build_trending_ohlcv(t0 - timedelta(days=200), n=120, step_hours=24, start_price=95.0, drift=0.35)
    df_1h = _build_trending_ohlcv(t0 - timedelta(hours=140), n=140, step_hours=1, start_price=110.0, drift=0.16)
    for sym in ("NVDA", "SPY", "QQQ"):
        pstore.save_atomic(sym, "1W", df_1w)
        pstore.save_atomic(sym, "1D", df_1d)
        pstore.save_atomic(sym, "1H", df_1h)
    df_vix = _build_trending_ohlcv(t0 - timedelta(days=200), n=120, step_hours=24, start_price=16.0, drift=0.01)
    pstore.save_atomic("^VIX", "1D", df_vix)

    last_px = float(df_1h["close"].iloc[-1])
    snap_probe = analyze_bpa_structure(df_1d, df_1h, "NVDA", "1D", "1H")
    atr = snap_probe.atr_20_ltf
    entry_lo = round(last_px - 0.15 * atr, 2)
    entry_hi = round(last_px + 0.15 * atr, 2)
    inv_lvl = round(last_px - 1.5 * atr, 2)
    tp1 = round(last_px + 4.0 * atr, 2)

    class _DynamicRunner:
        def __init__(self, verdict_box: list[_FridayStockChartVerdict]):
            self.verdict_box = verdict_box

        async def run_structured(self, *, system_instruction, inputs, schema_cls, run_id=None):
            return self.verdict_box[0], "gemini-3.5-flash-lite", 310

    long_verdict = _FridayStockChartVerdict(
        verdict_action="LONG",
        one_line_verdict_zh="日线多头延续，1H 回踩均线构筑 H2 强阳确认做多。",
        chart_facts_zh="1D 维持多头通道，1H 回踩 EMA20 后收出饱满阳线，买盘承接清晰。",
        brooks_breakdown=[
            "日线顺势多头背景清晰，1H 第二入场点配合饱满实体信号 K（p.8）。",
            "下方结构失效位明确，上方等距目标空间充裕。",
        ],
        setup_plan=_FridayStockSetupPlan(
            setup_name="1H H2 顺势突破回踩",
            entry_type="STOP",
            entry_price=round(0.5 * (entry_lo + entry_hi), 2),
            entry_zone_low=entry_lo,
            entry_zone_high=entry_hi,
            stop_loss=inv_lvl,
            take_profit_1=tp1,
            invalidation_condition_zh=f"1H 实体收盘跌破 {inv_lvl:.2f} 则多头结构失效",
        ),
        bear_trigger_zh="若连续收阴回吞信号柱并跌破下方摆动低点，则多头结构转弱。",
        discipline_note_zh="按结构位反推止损与仓位，下单/SL/TP 由您自主决策。",
        matched_rule_ids=["BPA-CTX-001", "BPA-ENT-001"],
        cited_cards=[_CitedCardRef(card_id="CARD-08-04", source_pages="p.8")],
    )
    verdict_box = [long_verdict]

    base_repo = InMemoryTestRepository()
    macro_repo = InMemoryMacroRepository()
    await macro_repo.save_state_board(
        MacroStateBoard(
            board_scope="us_equity",
            snapshot_version=1,
            net_bias="RISK_ON",
            sector_bias={"SEMIS": "BULLISH", "TECH": "BULLISH"},
            dominant_narrative="核心通胀温和，美股半导体板块资金流入顺风。",
            active_event_ids=[],
            updated_at_utc=t0,
        )
    )
    fusion_repo = InMemoryFusionRepository(outbox_repo=base_repo)
    pos_repo = InMemoryPositionRepository()
    review_repo = InMemoryReviewRepository()
    outbox_store = InMemoryOutboxStateStore(base_repo)
    interaction_store = InMemoryBotInteractionStore()
    transport = RecordingTelegramTransport()

    kb_router = KnowledgeRouter(project_root=PROJECT_ROOT)
    rules_file = PROJECT_ROOT / "rules" / "al_brooks_core.md"
    validator = AlBrooksHardValidator(valid_rule_ids=load_valid_rule_ids(rules_file))
    pa_assistant = FridayPAAssistant(
        api_key="test-key",
        knowledge_router=kb_router,
        validator=validator,
        runner=_DynamicRunner(verdict_box),  # type: ignore[arg-type]
        clock=clock,
    )

    app = TradingBotApplication(
        config=cfg,
        clock=clock,
        trading_repo=base_repo,
        macro_repo=macro_repo,
        fusion_repo=fusion_repo,
        position_repo=pos_repo,
        review_repo=review_repo,
        outbox_store=outbox_store,
        interaction_store=interaction_store,
        telegram_transport=transport,
        pa_assistant=pa_assistant,
        enable_ptb_polling=False,
    )

    # 1. Friday PA produces LONG -> writes back TBL-08 analysis_runs & emits EV-007 (NOT raw P3!)
    ev_frozen = await app.process_symbol_scan_and_pa("NVDA", "MANUAL_CMD", force_stage2=True)
    assert ev_frozen is not None
    assert ev_frozen.symbol == "NVDA"
    assert ev_frozen.friday_card_html is not None
    assert "<i>" not in ev_frozen.friday_card_html
    assert "p.8" not in ev_frozen.friday_card_html
    run_trace = fusion_repo.analysis_runs[ev_frozen.run_id]
    assert len(run_trace["selected_card_ids_json"]) >= 2
    assert len(run_trace["pa_attempts_json"]) == 1
    assert run_trace["frozen_pa_sha256"] == ev_frozen.frozen_pa_sha256
    assert run_trace["frozen_pa_json"]["direction"] == "LONG"
    assert len(base_repo.outbox) == 0  # Did NOT bypass F06 with a raw P3 card!

    # 2. F06 Node-C Fusion -> commits TBL-09 pa_recommendations + updates TBL-08 + enqueues TBL-15 P1
    fres = await app.process_frozen_pa_event(ev_frozen)
    assert fres.rec_id == 1
    assert fres.verdict in ("APPROVE_FULL", "APPROVE_REDUCED")
    assert fres.is_shadow is False
    saved_rec = fusion_repo.recommendations[1]
    assert saved_rec.symbol == "NVDA" and saved_rec.direction == "LONG"
    assert saved_rec.ext_meta.get("entry_order_type") == "STOP"
    assert fusion_repo.analysis_runs[ev_frozen.run_id]["final_decision"] == fres.verdict
    assert len(base_repo.outbox) == 1
    assert next(iter(base_repo.outbox.values())).channel_priority == "P1"

    # 3. F07 OutboxDispatcher delivers Friday-style P1 interactive button card
    stats = await app.outbox_dispatcher.dispatch_batch()
    assert stats["sent"] == 1
    assert len(transport.sent) == 1
    _, p1_msg = transport.sent[0]
    assert len(p1_msg.photo_paths) == 4
    assert "🟢 顺势做多机会（LONG）" in p1_msg.caption_html
    assert "阿布笔记拆解" in p1_msg.caption_html
    assert "宏观融合" in p1_msg.caption_html
    assert "反证风险" in p1_msg.caption_html
    assert "建议单 #1" in p1_msg.caption_html
    assert "<i>" not in p1_msg.caption_html
    assert "p.8" not in p1_msg.caption_html
    btn_map = {b.callback_data: b.text for row in p1_msg.buttons for b in row}
    assert btn_map["rec:1:ENT"] == "✅ 我已入场"
    assert btn_map["rec:1:SKP"] == "⏭️ 不跟"
    assert btn_map["rec:1:FLS"] == "❌ 误判"
    assert btn_map["trc:1:V"] == "🔍 完整 Trace"
    assert outbox_store.backfilled_rec_msg_ids[1] == 1001

    # 4. User clicks [✅ 我已入场] + replies custom fill price -> F08 binds & tracks ACTIVE position
    interaction_store.recommendations[1] = {
        "rec_id": 1,
        "run_id": ev_frozen.run_id,
        "symbol": "NVDA",
        "direction": "LONG",
        "entry_ref_price": saved_rec.entry_ref_price,
        "user_feedback": "UNRESPONDED",
    }
    cb_res = await app.callback_router.handle_callback(777001, "cbq-friday-1", "rec:1:ENT")
    assert cb_res.authorized and cb_res.handled and cb_res.emitted_event is not None
    await app._handle_f08_user_feedback(cb_res.emitted_event)
    active_positions = await pos_repo.list_active_positions()
    assert len(active_positions) == 1
    pos = active_positions[0]
    assert pos.rec_id == 1 and pos.symbol == "NVDA"

    app.callback_router.register_reply_prompt(8801, "CUSTOM_PRICE", 1)
    custom_px = round(saved_rec.entry_ref_price + 0.05, 2)
    reply_res = await app.callback_router.handle_reply_message(777001, 8801, str(custom_px))
    assert reply_res.matched_prompt and reply_res.parsed_price == custom_px
    updated_pos = await pos_repo.get_position_by_rec_id(1)
    assert updated_pos is not None
    assert updated_pos.actual_entry_price == custom_px
    assert updated_pos.initial_invalidation_level == saved_rec.initial_invalidation_level

    # 5. Breakdown 1H bars trigger F08 INV-LONG-001 RED alert -> feeds F09 MFE/MAE & Postmortem
    t_break = t0 + timedelta(hours=2)
    clock.set_utc(t_break)
    break_df = df_1h.copy()
    break_df.iloc[-1, break_df.columns.get_loc("open")] = inv_lvl + 0.2
    break_df.iloc[-1, break_df.columns.get_loc("high")] = inv_lvl + 0.3
    break_df.iloc[-1, break_df.columns.get_loc("low")] = inv_lvl - 2.0
    break_df.iloc[-1, break_df.columns.get_loc("close")] = inv_lvl - 1.5
    break_df.iloc[-1, break_df.columns.get_loc("bar_close_utc")] = t_break
    alerts = await app.invalidation_monitor.evaluate_candle_close("NVDA", "1H", break_df, t_break)
    red_alerts = [a for a in alerts if a.severity == "RED"]
    assert len(red_alerts) >= 1

    # Sync recommendation & alert into InMemoryReviewRepository and verify F09 settlement
    review_repo.add_recommendation(
        TrackableRecommendation(
            rec_id=1,
            run_id=ev_frozen.run_id,
            symbol="NVDA",
            direction="LONG",
            execution_timeframe="1H",
            setup_name=saved_rec.setup_name,
            entry_zone_low=saved_rec.entry_zone_low,
            entry_zone_high=saved_rec.entry_zone_high,
            entry_ref_price=saved_rec.entry_ref_price,
            actual_entry_price=custom_px,
            initial_invalidation_level=saved_rec.initial_invalidation_level,
            magnet_target_1=saved_rec.magnet_target_1,
            computed_net_rr=saved_rec.computed_net_rr,
            verdict=saved_rec.verdict,
            suggested_size_factor=saved_rec.suggested_size_factor,
            macro_alignment=saved_rec.macro_alignment,
            is_shadow=False,
            cited_cards=saved_rec.cited_cards,
            user_feedback="ENTERED",
            inferred_fill_status="PENDING",
            ext_meta=saved_rec.ext_meta,
            created_at_utc=t0,
        )
    )
    review_repo.add_alert(
        1,
        {
            "alert_id": red_alerts[0].alert_id,
            "position_id": pos.position_id,
            "rec_id": 1,
            "symbol": "NVDA",
            "inv_rule_id": red_alerts[0].inv_rule_id,
            "severity": "RED",
            "trigger_bar_close_utc": t_break,
            "trigger_price": red_alerts[0].trigger_price,
            "user_ack": "CLOSED",
            "created_at_utc": t_break,
        },
    )
    t_settle = datetime(2026, 5, 13, 22, 0, tzinfo=UTC)
    clock.set_utc(t_settle)
    df_fill_1h = pd.DataFrame(
        [
            {
                "bar_open_utc": t0 + timedelta(minutes=5),
                "bar_close_utc": t0 + timedelta(hours=1),
                "open": saved_rec.entry_ref_price - 0.1,
                "high": saved_rec.entry_zone_high + 0.3,
                "low": saved_rec.entry_zone_low,
                "close": saved_rec.entry_ref_price + 0.1,
                "volume": 300_000.0,
                "adj_factor": 1.0,
            }
        ]
    )
    dump_base = red_alerts[0].trigger_price
    df_post_1d = _build_1d_bars_from_date(
        date(2026, 5, 5),
        [
            (dump_base, dump_base + 0.4, dump_base - 3.0, dump_base - 2.5),
            (dump_base - 2.5, dump_base - 2.0, dump_base - 5.0, dump_base - 4.5),
            (dump_base - 4.5, dump_base - 4.0, dump_base - 7.0, dump_base - 6.0),
            (dump_base - 6.0, dump_base - 5.0, dump_base - 8.5, dump_base - 8.0),
            (dump_base - 8.0, dump_base - 7.5, dump_base - 9.5, dump_base - 9.0),
        ],
    )
    pstore.save_atomic("NVDA", "1H", df_fill_1h)
    pstore.save_atomic("NVDA", "1D", df_post_1d)
    fill_decs = await app.mfe_mae_tracker.run_track_a_fill_inference(t_settle)
    assert fill_decs[0].new_status == "INFERRED_FILLED"
    settled = await app.mfe_mae_tracker.run_daily_mfe_mae_settlement(t_settle, horizons=(5,))
    assert settled.settled_count == 1
    assert review_repo.mfe_mae[(1, 5)].alert_saved_r is not None
    report = await app.postmortem_engine.generate_report(
        period="30D", now_utc=t_settle, persist_lessons_and_outbox=True
    )
    assert report.total_recommendations == 1

    # 6. Manual `/analyze` when F06 VAL-009 risk window triggers VETO -> shadow TBL-09 + manual P3 notice
    clock.set_utc(t0)
    pstore.save_atomic("NVDA", "1H", df_1h)
    pstore.save_atomic("NVDA", "1D", df_1d)
    await macro_repo.upsert_risk_window(
        UpcomingRiskWindow(
            event_name="FOMC 利率决议",
            board_scope="us_equity",
            start_utc=t0 - timedelta(minutes=10),
            end_utc=t0 + timedelta(minutes=20),
            severity="EXTREME",
        ),
        now_utc=t0,
    )
    ev_veto = await app.process_symbol_scan_and_pa("NVDA", "MANUAL_CMD", force_stage2=True)
    assert ev_veto is not None
    fres_veto = await app.process_frozen_pa_event(ev_veto)
    assert fres_veto.verdict == "VETO" and fres_veto.is_shadow is True
    await app.outbox_dispatcher.dispatch_batch()
    assert len(transport.sent) == 2
    _, veto_msg = transport.sent[1]
    assert "VETO" in veto_msg.caption_html and veto_msg.buttons == []

    # 7. Manual `/analyze` when Friday outputs WAIT -> writes back analysis_runs NO_TRADE + P3 card
    verdict_box[0] = _FridayStockChartVerdict(
        verdict_action="WAIT",
        one_line_verdict_zh="1H 暂缺清晰信号柱，观望等待回踩确认。",
        chart_facts_zh="价格处于日线趋势回踩过渡段，1H 末端收十字星整理。",
        brooks_breakdown=[
            "当前缺乏饱满实体信号 K，按规则耐心等待下一根确认。",
            "回踩区未出现高质量第二入场信号前不宜提前博弈。",
        ],
        bull_trigger_zh="等 1H 收出饱满强阳突破前高。",
        bear_trigger_zh="等 1H 跌破下方低点并收强阴。",
        discipline_note_zh="不追十字星，耐心等高质量信号 K。",
    )
    ev_wait = await app.process_symbol_scan_and_pa("NVDA", "MANUAL_CMD", force_stage2=True)
    assert ev_wait is None
    assert any(r.get("final_decision") == "NO_TRADE" for r in fusion_repo.analysis_runs.values())
    await app.outbox_dispatcher.dispatch_batch()
    assert len(transport.sent) == 3
    _, wait_msg = transport.sent[2]
    assert "⏸️ 观望等待（WAIT）" in wait_msg.caption_html and wait_msg.buttons == []

