"""W4-04: 6 Production-Grade Chaos Engineering Drills (SPEC-002 W4-04).

Verifies system resilience under real operational failures:
- Drill 1: Alpaca HTTP 429 rate-limit -> automatic failover to Polygon / yfinance
- Drill 2: Dual-source 0.5% price divergence -> ERR-F02-007 circuit breaker (STALE, blocks bad data)
- Drill 3: Telegram ReadTimeout -> P1 stops at AMBIGUOUS_TIMEOUT; P2 retries with `（重发 #1）`
- Drill 4: Worker crash mid-lease -> F10 Supervisor auto-restart + 30s lease reclaim (P2 requeue / P1 stop)
- Drill 5: Daily LLM external budget hits 100% -> ERR-F10-005 blocks external API while 0-Token F08 runs normally
- Drill 6: SIGINT 4-phase graceful shutdown completes cleanly within 15s grace window
"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import pandas as pd
import pytest

from src.agents.store import InMemoryFusionRepository
from src.core.budget import BudgetExceededError, BudgetGuard
from src.core.clock import SimulatedClock
from src.core.config import load_app_config
from src.core.event_bus import InProcessEventBus
from src.core.events import ShutdownRequestedEvent, SystemHealthAlertEvent
from src.core.supervisor import ServiceSupervisor, run_outbox_lease_reclaimer
from src.delivery.callbacks import InMemoryBotInteractionStore
from src.delivery.formatter import FormattedTelegramMessage
from src.delivery.outbox_dispatcher import (
    AmbiguousDeliveryTimeoutError,
    InMemoryOutboxStateStore,
    MuteController,
    OutboxDispatcher,
    TelegramTransport,
)
from src.invalidation_monitor import PostEntryInvalidationMonitor
from src.macro.store import InMemoryMacroRepository
from src.main import TradingBotApplication
from src.market.equity_provider import MarketDataProvider
from src.market.models import MarketDataError, TimeframeV22
from src.market.parquet_store import ParquetCandleStore
from src.market.router import MarketDataRouter
from src.position_store import InMemoryPositionRepository
from src.review.store import InMemoryReviewRepository
from src.storage.repositories import InMemoryTestRepository, LLMUsageEntry, OutboxItem

UTC = timezone.utc
PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent


def _make_clean_1d_df(base_close: float, n: int = 10) -> pd.DataFrame:
    t0 = datetime(2026, 5, 1, 13, 30, tzinfo=UTC)
    rows = []
    for i in range(n):
        c = base_close + i * 0.2
        rows.append(
            {
                "bar_open_utc": t0 + timedelta(days=i),
                "bar_close_utc": t0 + timedelta(days=i, hours=6, minutes=30),
                "open": c - 0.5,
                "high": c + 0.8,
                "low": c - 0.9,
                "close": c,
                "volume": 2_000_000.0,
                "adj_factor": 1.0,
            }
        )
    return pd.DataFrame(rows)


class _StubProvider(MarketDataProvider):
    def __init__(self, provider_name: str, df: Optional[pd.DataFrame] = None, error: Optional[Exception] = None):
        self.name = provider_name
        self._df = df
        self._error = error
        self.calls = 0

    async def fetch_ohlcv(
        self, symbol: str, timeframe: TimeframeV22, start_utc: datetime, end_utc: datetime
    ) -> pd.DataFrame:
        self.calls += 1
        if self._error is not None:
            raise self._error
        assert self._df is not None
        return self._df.copy()


class _TimeoutThenSucceedTransport(TelegramTransport):
    """Simulates ReadTimeout on first delivery attempt per dedup/title, then succeeds."""

    def __init__(self) -> None:
        self.attempts: list[FormattedTelegramMessage] = []
        self.delivered: list[FormattedTelegramMessage] = []
        self._seen_keys: set[str] = set()
        self._msg_id = 5000

    async def send_formatted(self, chat_id: int, message: FormattedTelegramMessage) -> int:
        self.attempts.append(message)
        # First time we see a message without `（重发 #`, simulate ReadTimeout after leaving host
        if "（重发 #" not in message.caption_html:
            raise AmbiguousDeliveryTimeoutError("Simulated httpx.ReadTimeout after socket write")
        self._msg_id += 1
        self.delivered.append(message)
        return self._msg_id


# ---------------------------------------------------------------------------
# Chaos Drill 1: Alpaca 429 Failover -> Polygon -> yfinance
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_chaos_drill_1_alpaca_429_failover_to_polygon_and_yfinance(tmp_path: Path):
    cfg = load_app_config(config_dir=PROJECT_ROOT / "config", ensure_data_dirs=False)
    cfg.watchlist.request_jitter_ms = (0, 0)
    clock = SimulatedClock(datetime(2026, 5, 20, 22, 0, tzinfo=UTC))
    store = ParquetCandleStore(tmp_path)

    alpaca_429 = _StubProvider("alpaca", error=MarketDataError("ERR-F02-001", "HTTP 429 Too Many Requests"))
    polygon_503 = _StubProvider("polygon", error=MarketDataError("ERR-F02-001", "HTTP 503 Service Unavailable"))
    yfinance_ok = _StubProvider("yfinance", df=_make_clean_1d_df(150.0, n=12))

    router = MarketDataRouter(
        config=cfg,
        store=store,
        clock=clock,
        providers=[alpaca_429, polygon_503, yfinance_ok],
        earnings_providers=[],
    )
    res = await router.sync_symbol_timeframe("NVDA", "1D", force_full_backfill=True)
    assert res.data_health == "HEALTHY"
    assert res.provider_used == "yfinance"
    assert alpaca_429.calls == 1
    assert polygon_503.calls == 1
    assert yfinance_ok.calls == 1
    assert len(store.load("NVDA", "1D")) == 12


# ---------------------------------------------------------------------------
# Chaos Drill 2: Dual-Source 0.5% Divergence -> ERR-F02-007 Circuit Break
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_chaos_drill_2_dual_source_05pct_divergence_triggers_err_f02_007(tmp_path: Path):
    cfg = load_app_config(config_dir=PROJECT_ROOT / "config", ensure_data_dirs=False)
    cfg.watchlist.request_jitter_ms = (0, 0)
    clock = SimulatedClock(datetime(2026, 5, 20, 22, 0, tzinfo=UTC))
    bus = InProcessEventBus()
    q_health = bus.subscribe("system.health_alert", "chaos2")
    store = ParquetCandleStore(tmp_path)

    df_primary = _make_clean_1d_df(100.0, n=10)
    df_secondary = df_primary.copy()
    # Inject +0.5% close divergence on latest bar (exceeds 0.3% guard!)
    df_secondary.loc[df_secondary.index[-1], "close"] *= 1.005
    df_secondary.loc[df_secondary.index[-1], "high"] = max(
        df_secondary.loc[df_secondary.index[-1], "high"],
        df_secondary.loc[df_secondary.index[-1], "close"],
    )

    p1 = _StubProvider("alpaca", df=df_primary)
    p2 = _StubProvider("yfinance", df=df_secondary)
    router = MarketDataRouter(
        config=cfg,
        store=store,
        clock=clock,
        event_bus=bus,
        providers=[p1, p2],
        earnings_providers=[],
    )
    res = await router.sync_symbol_timeframe(
        "SPY", "1D", force_full_backfill=True, run_cross_check=True
    )
    assert res.data_health == "STALE"
    assert res.error_code == "ERR-F02-007"
    # Verify dirty data did NOT overwrite clean Parquet
    assert store.load("SPY", "1D").empty
    # Verify EV-014 health alert was emitted
    health_ev = q_health.get_nowait()
    assert isinstance(health_ev, SystemHealthAlertEvent)
    assert health_ev.alert_code == "ERR-F02-007"


# ---------------------------------------------------------------------------
# Chaos Drill 3: ReadTimeout -> P1 AMBIGUOUS_TIMEOUT (Stop) vs P2 Retry `(重发 #1)`
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_chaos_drill_3_read_timeout_differentiated_p1_stop_vs_p2_resend():
    t0 = datetime(2026, 5, 20, 15, 0, tzinfo=UTC)
    clock = SimulatedClock(t0)
    repo = InMemoryTestRepository()
    store = InMemoryOutboxStateStore(repo)
    transport = _TimeoutThenSucceedTransport()

    # Enqueue one P1 (AT_MOST_ONCE) and one P2 RED (AT_LEAST_ONCE)
    p1_id = await repo.enqueue_outbox(
        OutboxItem(
            dedup_key="chaos3:p1",
            channel_priority="P1",
            delivery_semantics="AT_MOST_ONCE",
            severity="INFO",
            payload={
                "rec_id": 88,
                "run_id": "run-c3",
                "symbol": "AAPL",
                "direction": "LONG",
                "execution_timeframe": "1H",
                "verdict": "APPROVE_FULL",
                "suggested_size_factor": 1.0,
                "computed_net_rr": 2.4,
                "entry_zone_low": 190.0,
                "entry_zone_high": 191.0,
                "initial_invalidation_level": 186.0,
                "magnet_target_1": 200.0,
                "da_reasons": ["大盘短期阻力待确认且量能未显著放大", "板块轮动加快需防高位长上影线回撤"],
            },
        ),
        now_utc=t0,
    )
    p2_id = await repo.enqueue_outbox(
        OutboxItem(
            dedup_key="chaos3:p2",
            channel_priority="P2",
            delivery_semantics="AT_LEAST_ONCE",
            severity="RED",
            payload={
                "alert_id": 99,
                "position_id": 12,
                "symbol": "NVDA",
                "direction": "LONG",
                "trigger_timeframe": "1H",
                "inv_rule_id": "INV-LONG-001",
                "severity": "RED",
                "initial_invalidation_level": 120.0,
                "current_major_swing_level": 122.0,
                "trigger_price": 119.2,
                "trigger_bar_close_utc": t0.isoformat(),
                "evidence_zh": "1H 强阴线收盘跌破初始失效防线 120.00。",
            },
        ),
        now_utc=t0,
    )
    assert p1_id is not None and p2_id is not None

    dispatcher = OutboxDispatcher(
        store=store,
        transport=transport,
        admin_chat_id=123456,
        mute_controller=MuteController(clock),
        clock=clock,
    )

    # First dispatch hits ReadTimeout on both
    st1 = await dispatcher.dispatch_batch(limit=5)
    assert st1["ambiguous_timeout"] == 1
    assert st1["requeued"] == 1
    assert repo.outbox[p1_id].status == "AMBIGUOUS_TIMEOUT"
    assert repo.outbox[p2_id].status == "PENDING"
    assert repo.outbox[p2_id].retry_count == 1

    # Advance past retry backoff (10s) -> P1 MUST stay stopped; P2 MUST deliver with `（重发 #1）`
    clock.advance(seconds=10)
    st2 = await dispatcher.dispatch_batch(limit=5)
    assert st2["sent"] == 1
    assert repo.outbox[p1_id].status == "AMBIGUOUS_TIMEOUT"
    assert repo.outbox[p2_id].status == "SENT"
    assert len(transport.delivered) == 1
    assert "（重发 #1）" in transport.delivered[0].caption_html


# ---------------------------------------------------------------------------
# Chaos Drill 4: Worker Crash Mid-Lease -> Supervisor Restart & 30s Lease Reclaim
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_chaos_drill_4_worker_crash_supervisor_restart_and_lease_reclaim():
    t0 = datetime(2026, 5, 20, 16, 0, tzinfo=UTC)
    clock = SimulatedClock(t0)
    bus = InProcessEventBus()
    q_health = bus.subscribe("system.health_alert", "chaos4")
    repo = InMemoryTestRepository()

    p1_id = await repo.enqueue_outbox(
        OutboxItem(
            dedup_key="chaos4:p1",
            channel_priority="P1",
            delivery_semantics="AT_MOST_ONCE",
            severity="INFO",
            payload={"symbol": "MSFT"},
        ),
        now_utc=t0,
    )
    p2_id = await repo.enqueue_outbox(
        OutboxItem(
            dedup_key="chaos4:p2",
            channel_priority="P2",
            delivery_semantics="AT_LEAST_ONCE",
            severity="RED",
            payload={"symbol": "MSFT", "severity": "RED"},
        ),
        now_utc=t0,
    )
    assert p1_id is not None and p2_id is not None

    # Supervised worker claims both rows (setting 45s lease -> SENDING) and crashes on run #1,
    # then recovers cleanly on run #2.
    run_counter = {"count": 0}
    recovered_evt = asyncio.Event()

    async def _flaky_consumer(stop_event: asyncio.Event) -> None:
        run_counter["count"] += 1
        if run_counter["count"] == 1:
            claimed = await repo.claim_pending_outbox(now_utc=clock.now_utc(), lease_seconds=45, limit=5)
            assert len(claimed) == 2
            raise RuntimeError("Simulated sudden worker crash during Telegram send")
        recovered_evt.set()
        await stop_event.wait()

    sup = ServiceSupervisor(clock=clock, event_bus=bus, backoff_schedule=(0.05, 0.1, 0.2))
    sup.register("outbox_consumer", _flaky_consumer)
    sup.start_all()

    await asyncio.wait_for(recovered_evt.wait(), timeout=2.0)
    assert sup.heartbeats["outbox_consumer"].restart_count == 1
    assert sup.heartbeats["outbox_consumer"].status == "RUNNING"

    # Advance clock past 45s lease expiration and run F10-P07 lease reclaimer
    clock.advance(seconds=60)
    reclaim_stop = asyncio.Event()
    reclaim_task = asyncio.create_task(
        run_outbox_lease_reclaimer(repo=repo, clock=clock, stop_event=reclaim_stop, interval_sec=0.05)
    )
    await asyncio.sleep(0.08)
    reclaim_stop.set()
    await reclaim_task

    assert repo.outbox[p2_id].status == "PENDING"
    assert repo.outbox[p2_id].retry_count == 1  # Next dispatch carries `（重发 #1）`
    assert repo.outbox[p1_id].status == "AMBIGUOUS_TIMEOUT"  # Never blindly resends P1!

    alert_ev = q_health.get_nowait()
    assert isinstance(alert_ev, SystemHealthAlertEvent)
    assert alert_ev.alert_code == "WARN-SERVICE-RESTART"
    await sup.shutdown(reason="CHAOS4_DONE", grace_timeout_sec=2.0)


# ---------------------------------------------------------------------------
# Chaos Drill 5: 100% Daily LLM Budget -> External Blocked, 0-Token F08 Unharmed
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_chaos_drill_5_daily_budget_100pct_blocks_external_llm_but_f08_runs_unharmed():
    t0 = datetime(2026, 5, 20, 17, 0, tzinfo=UTC)
    clock = SimulatedClock(t0)
    bus = InProcessEventBus()
    q_health = bus.subscribe("system.health_alert", "chaos5")
    repo = InMemoryTestRepository()

    # Record $5.00 external spend against $5.00 budget -> 100% exhausted
    await repo.record_llm_usage(
        LLMUsageEntry(
            utc_date=t0.date(),
            run_id="run-heavy",
            role="vision_pa",
            provider="google",
            model="gemini-2.5-pro",
            input_tokens=500_000,
            output_tokens=20_000,
            latency_ms=1200,
            estimated_cost_usd=5.00,
            created_at_utc=t0,
        )
    )
    guard = BudgetGuard(repo=repo, clock=clock, daily_budget_usd=5.00, event_bus=bus)

    # External API call is hard-blocked with ERR-F10-005 + CRIT alert
    with pytest.raises(BudgetExceededError) as exc:
        await guard.check_external_call_allowed("google")
    assert "ERR-F10-005" in str(exc.value)
    crit_ev = q_health.get_nowait()
    assert isinstance(crit_ev, SystemHealthAlertEvent)
    assert crit_ev.alert_code == "ERR-F10-005" and crit_ev.severity == "CRIT"

    # Antigravity native ($0) remains allowed
    assert await guard.check_external_call_allowed("antigravity_native") == 0.0

    # 0-Token F08 post-entry structural invalidation monitor continues 100% unimpeded
    pos_repo = InMemoryPositionRepository()
    monitor = PostEntryInvalidationMonitor(repo=pos_repo, event_bus=bus, clock=clock)
    await monitor.bind_entry_position(
        rec_id=501,
        symbol="NVDA",
        direction="LONG",
        monitor_timeframe="1H",
        entry_ref_price=130.0,
        initial_invalidation_level=125.0,
        signal_bar_extreme=125.0,
    )
    # Build 10 bars with final bar closing strongly below 125.0
    rows = []
    for i in range(9):
        rows.append(
            {
                "bar_open_utc": t0 - timedelta(hours=10 - i),
                "bar_close_utc": t0 - timedelta(hours=9 - i),
                "open": 130.0,
                "high": 131.5,
                "low": 129.0,
                "close": 130.5,
                "volume": 500_000.0,
            }
        )
    rows.append(
        {
            "bar_open_utc": t0 - timedelta(hours=1),
            "bar_close_utc": t0,
            "open": 129.5,
            "high": 129.8,
            "low": 122.0,
            "close": 122.5,
            "volume": 1_500_000.0,
        }
    )
    alerts = await monitor.evaluate_candle_close("NVDA", "1H", pd.DataFrame(rows), t0)
    assert any(a.inv_rule_id == "INV-LONG-001" and a.severity == "RED" for a in alerts)
    assert len(pos_repo.outbox) >= 1


# ---------------------------------------------------------------------------
# Chaos Drill 6: SIGINT 4-Phase Graceful Shutdown <= 15s
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_chaos_drill_6_sigint_graceful_shutdown_within_15s(tmp_path: Path):
    cfg = load_app_config(config_dir=PROJECT_ROOT / "config", ensure_data_dirs=False)
    cfg.env.data_dir = tmp_path
    for ch in cfg.telegram.channels:
        ch.enabled = False

    base_repo = InMemoryTestRepository()
    clock = SimulatedClock(datetime(2026, 5, 20, 18, 0, tzinfo=UTC))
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
        enable_ptb_polling=False,
        outbox_poll_interval_sec=0.1,
        lease_reclaim_interval_sec=0.1,
        ttl_decay_interval_sec=0.2,
        market_tick_interval_sec=0.2,
    )
    q_shut = app.event_bus.subscribe("system.shutdown_requested", "chaos6")

    # Add a simulated slow in-flight service that respects stop_event and finishes within 0.2s
    inflight_finished = {"ok": False}

    async def _inflight_worker(stop_event: asyncio.Event) -> None:
        await stop_event.wait()
        await asyncio.sleep(0.15)
        inflight_finished["ok"] = True

    app.supervisor.register("simulated_inflight_tx", _inflight_worker)
    await app.start()
    await asyncio.sleep(0.1)

    t_start = time.perf_counter()
    await app.shutdown(reason="SIGINT", grace_timeout_sec=15.0)
    elapsed = time.perf_counter() - t_start

    assert elapsed < 15.0
    assert inflight_finished["ok"] is True
    assert all(hb.status == "STOPPED" for hb in app.supervisor.heartbeats.values())
    shut_ev = q_shut.get_nowait()
    assert isinstance(shut_ev, ShutdownRequestedEvent)
    assert shut_ev.reason == "SIGINT"
