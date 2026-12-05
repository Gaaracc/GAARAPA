"""Unit tests for F06 (DD-F06): TC-F06-N01, N02, A01, A02, B01, B02 + DA/Stale/Atomicity."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from src.agents.fusion_gate import TamperedFrozenPAError
from src.agents.macro_reviewer import MacroFusionService, MacroReviewerBackend
from src.agents.models import (
    BenchmarkMarketContext,
    HeadwindFlag,
    MacroFusionContext,
    RawMacroReviewProposal,
)
from src.agents.store import InMemoryFusionRepository
from src.core.clock import SimulatedClock
from src.core.event_bus import InProcessEventBus
from src.core.events import PASetupFrozenEvent
from src.macro.models import MacroStateBoard, StoredMacroEvent, UpcomingRiskWindow
from src.macro.store import InMemoryMacroRepository
from src.schemas import CardCitation, PurePASetupV22, compute_frozen_pa_sha256

UTC = timezone.utc


def _make_frozen_event(
    run_id: str = "run-001",
    symbol: str = "NVDA",
    direction: str = "LONG",
    zone_low: float = 130.0,
    zone_high: float = 132.0,
    invalidation: float = 126.0,
    target1: float = 142.0,
    tech_da: list[str] | None = None,
) -> PASetupFrozenEvent:
    setup = PurePASetupV22(
        has_valid_setup=True,
        execution_timeframe="1H",
        market_cycle_assessment="BROAD_BULL_CHANNEL",
        always_in_assessment="ALWAYS_IN_LONG",
        direction=direction,  # type: ignore[arg-type]
        trade_style="SWING",
        setup_name="H2 Bull Flag at 1D EMA20",
        signal_bar_label="B0",
        entry_type="STOP",
        entry_zone_low=zone_low,
        entry_zone_high=zone_high,
        initial_invalidation_level=invalidation,
        magnet_target_1=target1,
        invalidation_condition_zh="跌破 126.0 结构低点失效",
        matched_rule_ids=["BPA-MC-002", "BPA-ENT-001"],
        cited_cards=[CardCitation(card_id="CARD-22-07", source_pages="p.94-95")],
        technical_counter_arguments=tech_da
        or ["日线上方 145 存在前高卖压磁体，突破首次测试可能遇阻回撤。"],
        rationale_zh="日线宽多头通道回踩 1D EMA20，1H 形成标准 H2 强多头信号柱。",
    )
    sha = compute_frozen_pa_sha256(symbol, setup)
    return PASetupFrozenEvent(
        occurred_at_utc=datetime(2026, 11, 26, 15, 0, tzinfo=UTC),
        run_id=run_id,
        symbol=symbol,
        frozen_setup_json=setup.model_dump(),
        frozen_pa_sha256=sha,
        computed_net_rr=2.6,
        card_citations=[{"card_id": "CARD-22-07", "source_pages": "p.94-95"}],
        chart_paths={"1h_drill": "data/charts/nvda_1h.png"},
    )


async def test_tc_f06_n01_aligned_macro_and_broad_bull_spy_approves_full() -> None:
    """TC-F06-N01: NVDA LONG + RISK_ON + SPY BROAD_BULL + >=2 DA -> APPROVE_FULL (1.0x), TBL-09, TBL-15, EV-008."""
    t0 = datetime(2026, 11, 26, 15, 0, tzinfo=UTC)
    clock = SimulatedClock(t0)
    bus = InProcessEventBus()
    q_ev008 = bus.subscribe("rec.finalized", "test")

    macro_repo = InMemoryMacroRepository()
    await macro_repo.save_state_board(
        MacroStateBoard(
            board_scope="us_equity",
            snapshot_version=1,
            net_bias="RISK_ON",
            dominant_narrative="通胀温和降温叠加 AI 资本开支指引上调，科技半导体走强。",
            updated_at_utc=t0 - timedelta(minutes=20),
        )
    )
    fusion_repo = InMemoryFusionRepository()
    svc = MacroFusionService(macro_repo=macro_repo, fusion_repo=fusion_repo, event_bus=bus, clock=clock)

    res = await svc.fuse(
        event=_make_frozen_event("run-n01", "NVDA", "LONG"),
        benchmark=BenchmarkMarketContext(spy_1d_cycle="BROAD_BULL_CHANNEL", qqq_1d_cycle="BROAD_BULL_CHANNEL", vix_close=15.5),
        symbol_sector="SEMIS",
    )
    assert res.verdict == "APPROVE_FULL"
    assert res.suggested_size_factor == 1.0
    assert res.is_shadow is False
    assert res.rec_id == 1
    assert res.outbox_id == 1
    assert len(res.review.devils_advocate_reasons) >= 2
    # Prices MUST remain verbatim from FrozenPurePASetup
    assert res.recommendation is not None
    assert res.recommendation.entry_zone_low == 130.0
    assert res.recommendation.initial_invalidation_level == 126.0
    assert q_ev008.qsize() == 1
    assert fusion_repo.outbox[1].channel_priority == "P1"
    assert fusion_repo.outbox[1].delivery_semantics == "AT_MOST_ONCE"


async def test_tc_f06_n02_impact_5_bearish_shock_vetoes_as_shadow_record() -> None:
    """TC-F06-N02: Impact-5 bearish macro conflicts with LONG -> VETO (0.0x), is_shadow=True, no EV-008, no outbox."""
    t0 = datetime(2026, 11, 26, 15, 0, tzinfo=UTC)
    clock = SimulatedClock(t0)
    bus = InProcessEventBus()
    q_ev008 = bus.subscribe("rec.finalized", "test")

    macro_repo = InMemoryMacroRepository()
    await macro_repo.insert_macro_event(
        StoredMacroEvent(
            first_raw_msg_id=1,
            is_market_relevant=True,
            asset_classes=["us_equity"],
            symbols=["NVDA"],
            sectors=["SEMIS"],
            event_type="REGULATION_POLICY",
            direction_by_asset={"us_equity": "BEARISH", "NVDA": "BEARISH"},
            impact_score=5,
            weighted_confidence=2.5,
            concise_summary_zh="美国宣布全面升级 AI 芯片出口禁令，英伟达停发东南亚数据中心订单。",
            expires_at_utc=t0 + timedelta(hours=24),
            created_at_utc=t0 - timedelta(minutes=5),
        )
    )
    fusion_repo = InMemoryFusionRepository()
    svc = MacroFusionService(macro_repo=macro_repo, fusion_repo=fusion_repo, event_bus=bus, clock=clock)

    res = await svc.fuse(
        event=_make_frozen_event("run-n02", "NVDA", "LONG"),
        benchmark=BenchmarkMarketContext(spy_1d_cycle="TRADING_RANGE", qqq_1d_cycle="TRADING_RANGE"),
        symbol_sector="SEMIS",
    )
    assert res.verdict == "VETO"
    assert res.suggested_size_factor == 0.0
    assert res.is_shadow is True
    assert res.rec_id == 1
    assert res.outbox_id is None
    assert fusion_repo.recommendations[1].is_shadow is True
    assert q_ev008.qsize() == 0


async def test_tc_f06_a01_tampered_frozen_price_triggers_err_f06_001() -> None:
    """TC-F06-A01: Modifying `initial_invalidation_level` after freezing immediately raises ERR-F06-001."""
    t0 = datetime(2026, 11, 26, 15, 0, tzinfo=UTC)
    clock = SimulatedClock(t0)
    bus = InProcessEventBus()
    q_health = bus.subscribe("system.health_alert", "test")

    ev = _make_frozen_event("run-a01", "NVDA", "LONG")
    tampered_json = dict(ev.frozen_setup_json)
    tampered_json["initial_invalidation_level"] = 120.0  # Tampered!
    tampered_ev = ev.model_copy(update={"frozen_setup_json": tampered_json})

    svc = MacroFusionService(
        macro_repo=InMemoryMacroRepository(),
        fusion_repo=InMemoryFusionRepository(),
        event_bus=bus,
        clock=clock,
    )
    with pytest.raises(TamperedFrozenPAError) as exc_info:
        await svc.fuse(tampered_ev)
    assert "ERR-F06-001" in str(exc_info.value)
    assert q_health.qsize() == 1
    alert = q_health.get_nowait()
    assert alert.alert_code == "ERR-F06-001"
    assert alert.severity == "CRIT"


async def test_tc_f06_a02_spy_tight_bear_forces_downgrade_even_when_llm_approves_full() -> None:
    """TC-F06-A02: SPY in TIGHT_BEAR_CHANNEL + lenient LLM APPROVE_FULL -> code guard forces APPROVE_REDUCED (0.5x)."""
    t0 = datetime(2026, 11, 26, 15, 0, tzinfo=UTC)
    clock = SimulatedClock(t0)
    bus = InProcessEventBus()

    class _LenientLLM(MacroReviewerBackend):
        async def review(
            self,
            symbol: str,
            setup: PurePASetupV22,
            context: MacroFusionContext,
            headwind_flag: HeadwindFlag,
            retry_da_feedback: str | None = None,
        ) -> RawMacroReviewProposal:
            return RawMacroReviewProposal(
                macro_alignment="ALIGNED",
                verdict="APPROVE_FULL",
                suggested_size_factor=1.0,
                macro_rationale_zh="个股图形很强，直接给满仓建议。",
                devils_advocate_reasons=[
                    "上方前高压力位存在获利回吐可能，需观察突破跟进。",
                    "日内流动性波动可能引发首次测试回踩入场区。",
                ],
            )

    svc = MacroFusionService(
        macro_repo=InMemoryMacroRepository(),
        fusion_repo=InMemoryFusionRepository(),
        event_bus=bus,
        clock=clock,
        reviewer_backend=_LenientLLM(),
    )
    res = await svc.fuse(
        event=_make_frozen_event("run-a02", "NVDA", "LONG"),
        benchmark=BenchmarkMarketContext(spy_1d_cycle="TIGHT_BEAR_CHANNEL", qqq_1d_cycle="BROAD_BEAR_CHANNEL"),
        symbol_sector="SEMIS",
    )
    assert res.market_headwind_flag == "COUNTER_MARKET_HARD"
    assert res.verdict == "APPROVE_REDUCED"
    assert res.suggested_size_factor == 0.5
    assert "STK-NEV-003" in res.review.devils_advocate_reasons[0]


async def test_tc_f06_b01_risk_window_boundary_30m_veto_vs_31m_wait() -> None:
    """TC-F06-B01: US CPI release at 12:30 UTC -> 12:00 (30m left) 0-Token VETO; 11:59 (31m left) WAIT."""
    release_utc = datetime(2026, 11, 26, 12, 30, 0, tzinfo=UTC)
    macro_repo = InMemoryMacroRepository()
    await macro_repo.upsert_risk_window(
        UpcomingRiskWindow(
            event_name="US Core CPI Release",
            start_utc=release_utc - timedelta(minutes=30),  # 12:00 UTC
            end_utc=release_utc + timedelta(minutes=15),    # 12:45 UTC
            affected_assets=["us_equity"],
            severity="EXTREME",
            source="TELEGRAM",
        ),
        now_utc=release_utc - timedelta(hours=2),
    )

    reviewer_calls = 0

    class _CountingReviewer(MacroReviewerBackend):
        async def review(
            self,
            symbol: str,
            setup: PurePASetupV22,
            context: MacroFusionContext,
            headwind_flag: HeadwindFlag,
            retry_da_feedback: str | None = None,
        ) -> RawMacroReviewProposal:
            nonlocal reviewer_calls
            reviewer_calls += 1
            return RawMacroReviewProposal(
                macro_alignment="NEUTRAL",
                verdict="APPROVE_FULL",
                suggested_size_factor=1.0,
                macro_rationale_zh="常规技术结构与中性宏观共振分析。",
                devils_advocate_reasons=[
                    "上方日线阻力压制可能导致首次突破失败回落。",
                    "临近重磅通胀数据公布前资金趋于观望，波动放大。",
                ],
            )

    # Case 1: Exactly 30m before release (12:00 UTC) -> VAL-009 0-Token VETO without calling reviewer!
    clock_30 = SimulatedClock(datetime(2026, 11, 26, 12, 0, 0, tzinfo=UTC))
    svc_30 = MacroFusionService(
        macro_repo=macro_repo,
        fusion_repo=InMemoryFusionRepository(),
        event_bus=InProcessEventBus(),
        clock=clock_30,
        reviewer_backend=_CountingReviewer(),
    )
    res_30 = await svc_30.fuse(_make_frozen_event("run-b01-30", "NVDA", "LONG"))
    assert res_30.verdict == "VETO"
    assert res_30.is_shadow is True
    assert res_30.review.veto_reason_code == "RISK_WINDOW"
    assert reviewer_calls == 0

    # Case 2: Exactly 31m before release (11:59 UTC) -> outside veto window, enters Node-C and capped at WAIT!
    clock_31 = SimulatedClock(datetime(2026, 11, 26, 11, 59, 0, tzinfo=UTC))
    svc_31 = MacroFusionService(
        macro_repo=macro_repo,
        fusion_repo=InMemoryFusionRepository(),
        event_bus=InProcessEventBus(),
        clock=clock_31,
        reviewer_backend=_CountingReviewer(),
    )
    res_31 = await svc_31.fuse(_make_frozen_event("run-b01-31", "NVDA", "LONG"))
    assert reviewer_calls == 1
    assert res_31.verdict == "WAIT"
    assert res_31.suggested_size_factor == 0.0
    assert res_31.is_shadow is False


async def test_tc_f06_b02_signal_overlap_iou_071_suppressed_vs_069_allowed() -> None:
    """TC-F06-B02: Overlap IoU 0.71 is suppressed without EV-008; 0.69 is pushed as a new setup."""
    t0 = datetime(2026, 11, 26, 15, 0, tzinfo=UTC)
    clock = SimulatedClock(t0)
    bus = InProcessEventBus()
    q_ev008 = bus.subscribe("rec.finalized", "test")

    fusion_repo = InMemoryFusionRepository()
    svc = MacroFusionService(
        macro_repo=InMemoryMacroRepository(),
        fusion_repo=fusion_repo,
        event_bus=bus,
        clock=clock,
    )

    # First recommendation: entry zone [100.0, 110.0] (width = 10.0)
    r1 = await svc.fuse(
        _make_frozen_event("run-base", "AAPL", "LONG", zone_low=100.0, zone_high=110.0, invalidation=95.0, target1=125.0)
    )
    assert r1.dedup_suppressed is False
    assert r1.rec_id == 1
    assert q_ev008.qsize() == 1

    # Overlap IoU = 7.1 / 10.0 = 0.71 > 0.70 -> MUST suppress!
    # Zone [100.0, 107.1] vs [100.0, 110.0] -> inter = 7.1, union = 10.0 => IoU = 0.71
    r2 = await svc.fuse(
        _make_frozen_event("run-dup-71", "AAPL", "LONG", zone_low=100.0, zone_high=107.1, invalidation=95.0, target1=125.0)
    )
    assert r2.dedup_suppressed is True
    assert r2.overlap_iou == pytest.approx(0.71, abs=1e-3)
    assert r2.rec_id is None
    assert q_ev008.qsize() == 1

    # Overlap IoU = 6.9 / 10.0 = 0.69 <= 0.70 -> MUST publish!
    r3 = await svc.fuse(
        _make_frozen_event("run-new-69", "AAPL", "LONG", zone_low=100.0, zone_high=106.9, invalidation=95.0, target1=125.0)
    )
    assert r3.dedup_suppressed is False
    assert r3.overlap_iou == pytest.approx(0.69, abs=1e-3)
    assert r3.rec_id == 2
    assert q_ev008.qsize() == 2


async def test_f06_insufficient_da_triggers_retry_then_downgrades_to_wait_err_f06_004() -> None:
    """F06-P07: If Node-C fails to supply >=2 valid DA reasons even after 1 retry -> WAIT + ERR-F06-004."""
    t0 = datetime(2026, 11, 26, 15, 0, tzinfo=UTC)
    clock = SimulatedClock(t0)
    attempts = 0

    class _LazyDA(MacroReviewerBackend):
        async def review(
            self,
            symbol: str,
            setup: PurePASetupV22,
            context: MacroFusionContext,
            headwind_flag: HeadwindFlag,
            retry_da_feedback: str | None = None,
        ) -> RawMacroReviewProposal:
            nonlocal attempts
            attempts += 1
            return RawMacroReviewProposal(
                macro_alignment="ALIGNED",
                verdict="APPROVE_FULL",
                suggested_size_factor=1.0,
                macro_rationale_zh="宏观偏多共振但模型偷懒不写有效反证。",
                devils_advocate_reasons=["太短", "无风险"],  # Both < 12 chars!
            )

    svc = MacroFusionService(
        macro_repo=InMemoryMacroRepository(),
        fusion_repo=InMemoryFusionRepository(),
        event_bus=InProcessEventBus(),
        clock=clock,
        reviewer_backend=_LazyDA(),
    )
    ev = _make_frozen_event("run-da-lazy", "NVDA", "LONG", tech_da=[])
    res = await svc.fuse(ev)
    assert attempts == 2  # Initial + 1 retry
    assert res.verdict == "WAIT"
    assert res.suggested_size_factor == 0.0
    assert "ERR-F06-004" in res.warnings


async def test_pg_record_pa_run_result_uses_typed_dynamic_sql_without_null_case() -> None:
    """Regression: asyncpg rejects `CASE WHEN :param IS NULL ... CAST(:param AS JSONB)`."""
    from contextlib import asynccontextmanager

    from src.agents.store import PostgreSQLFusionRepository

    executed: list[tuple[str, dict]] = []

    class _FakeSession:
        @asynccontextmanager
        async def begin(self):
            yield

        async def execute(self, stmt, params):
            executed.append((str(stmt), dict(params)))

    @asynccontextmanager
    async def _fake_sf():
        yield _FakeSession()

    repo = PostgreSQLFusionRepository(_fake_sf)  # type: ignore[arg-type]

    # Case 1: WAIT / NO_TRADE (frozen_pa_json=None, frozen_pa_sha256=None)
    await repo.record_pa_run_result(
        run_id="run-wait-1",
        selected_card_ids=["CARD-08-04"],
        pa_attempts=[{"attempt": 1}],
        final_decision="NO_TRADE",
        ext_meta={"engine": "friday_pa_assistant"},
    )
    sql1, params1 = executed[0]
    assert "IS NULL" not in sql1
    assert "frozen_pa" not in params1
    assert "frozen_sha" not in params1
    assert all(v is not None for v in params1.values())

    # Case 2: LONG / SHORT frozen payload
    await repo.record_pa_run_result(
        run_id="run-long-1",
        selected_card_ids=["CARD-08-04"],
        pa_attempts=[{"attempt": 1}],
        frozen_pa_json={"direction": "LONG"},
        frozen_pa_sha256="abc123",
        final_decision="PENDING",
    )
    sql2, params2 = executed[1]
    assert "IS NULL" not in sql2
    assert "frozen_pa_json = CAST(:frozen_pa AS JSONB)" in sql2
    assert params2["frozen_sha"] == "abc123"
    assert all(v is not None for v in params2.values())

