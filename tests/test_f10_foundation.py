"""Phase 0 (F10) comprehensive unit tests covering TC-F10-N01..B02 & TBL-15 semantics."""

from __future__ import annotations

import asyncio
import json
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from src.core.budget import BudgetExceededError, BudgetGuard
from src.core.clock import SimulatedClock
from src.core.config import (
    ConfigValidationError,
    EnvSettings,
    RiskGuardsConfig,
    load_app_config,
)
from src.core.event_bus import InProcessEventBus
from src.core.events import (
    CandleClosedEvent,
    PositionInvalidationAlertEvent,
)
from src.core.logging import REDACTED, configure_logging, redact_secrets
from src.core.supervisor import ServiceSupervisor
from src.execution.base import BracketOrderRequest, DisabledExecutionGateway
from src.storage.database import (
    DatabaseMigrationError,
    discover_migrations,
    split_pg_statements,
    verify_checksum_history,
)
from src.storage.repositories import InMemoryTestRepository, LLMUsageEntry, OutboxItem


def test_tc_f10_n01_simulated_clock_and_real_project_configs(tmp_path: Path) -> None:
    """TC-F10-N01: SimulatedClock determinism & real config/*.yaml loading."""
    t0 = datetime(2026, 11, 25, 23, 55, 0, tzinfo=timezone.utc)
    clock = SimulatedClock(t0)
    assert clock.today_utc() == date(2026, 11, 25)
    clock.advance(minutes=10)
    assert clock.today_utc() == date(2026, 11, 26)

    default_env = EnvSettings(_env_file=None)  # type: ignore[call-arg]
    assert default_env.data_dir == Path("data")
    assert default_env.tg_session_name == Path("data/tg_readonly_session")
    assert not str(default_env.data_dir).startswith("E:")

    env = EnvSettings(app_env="test", data_dir=tmp_path / "data")
    cfg = load_app_config(config_dir=Path("config"), env_settings=env, ensure_data_dirs=True)
    symbols = {w.symbol for w in cfg.watchlist.watchlist}
    # Verify all user-requested tickers are properly mapped (SPCX, ANT, PLTR, ORCL, etc.)
    for expected in (
        "NVDA", "AAPL", "MSFT", "META", "AMZN", "GOOGL", "TSLA",
        "AMD", "AVGO", "SMH", "ES", "NQ", "NBIS", "CRWV",
        "SPCX", "ANT", "PLTR", "ORCL",
    ):
        assert expected in symbols
    assert {"SPY", "QQQ", "^VIX"}.issubset(set(cfg.watchlist.benchmarks))
    assert cfg.watchlist.provider_priority == ["alpaca", "polygon", "yfinance"]
    assert cfg.watchlist.earnings_provider_priority == ["finnhub", "nasdaq", "yfinance"]
    assert (tmp_path / "data" / "candles").is_dir()


def test_tc_f10_a01_fail_fast_invalid_risk_guards(tmp_path: Path) -> None:
    """TC-F10-A01: Fail-Fast ERR-F10-001 on invalid max_pa_attempts or inverted SL bounds."""
    with pytest.raises(Exception):
        RiskGuardsConfig(max_pa_attempts=5)

    with pytest.raises(Exception):
        RiskGuardsConfig(min_sl_atr=4.0, max_sl_atr=2.0)

    bad_dir = tmp_path / "bad_cfg"
    bad_dir.mkdir()
    (bad_dir / "watchlist.yaml").write_text(Path("config/watchlist.yaml").read_text("utf-8"), "utf-8")
    (bad_dir / "telegram_channels.yaml").write_text(
        Path("config/telegram_channels.yaml").read_text("utf-8"), "utf-8"
    )
    (bad_dir / "risk_guards.yaml").write_text("max_pa_attempts: 5\n", "utf-8")

    with pytest.raises(ConfigValidationError) as exc_info:
        load_app_config(
            config_dir=bad_dir,
            env_settings=EnvSettings(app_env="test", data_dir=tmp_path / "data"),
        )
    assert "ERR-F10-001" in str(exc_info.value)


def test_tc_f10_b02_log_secret_redaction(tmp_path: Path) -> None:
    """TC-F10-B02: Secrets in logs are automatically scrubbed to ***REDACTED***."""
    fake_bot_token = "123456789:ABCdefGHIjklMNOpqrsTUVwxyz0123456789"
    fake_pg_uri = "postgresql+asyncpg://pa_app:SuperSecretPass99@127.0.0.1:5432/trading_pa"
    cleaned = redact_secrets(f"Bot={fake_bot_token} DB={fake_pg_uri}")
    assert fake_bot_token not in cleaned
    assert "SuperSecretPass99" not in cleaned
    assert REDACTED in cleaned

    clock = SimulatedClock(datetime(2026, 11, 25, 12, 0, tzinfo=timezone.utc))
    logger = configure_logging(
        log_dir=tmp_path / "logs",
        clock=clock,
        secrets=[fake_bot_token],
        logger_name="test_redaction_logger",
    )
    logger.info("Using token %s and %s", fake_bot_token, fake_pg_uri)
    for h in logger.handlers:
        h.flush()
    log_line = (tmp_path / "logs" / "app.jsonl").read_text("utf-8").strip().splitlines()[-1]
    record = json.loads(log_line)
    assert fake_bot_token not in record["msg"]
    assert "SuperSecretPass99" not in record["msg"]
    assert record["ts_utc"] == "2026-11-25T12:00:00+00:00"


async def test_tc_f10_n02_event_bus_backpressure_and_high_priority_eviction() -> None:
    """TC-F10-N02: Slow subscriber never blocks fast subscriber; high-priority evicts oldest."""
    clock = SimulatedClock(datetime(2026, 11, 25, 15, 0, tzinfo=timezone.utc))
    bus = InProcessEventBus(default_maxsize=500)
    slow_q = bus.subscribe("market.candle_closed", "slow_llm", maxsize=3)
    fast_q = bus.subscribe("market.candle_closed", "fast_monitor", maxsize=500)
    hp_q = bus.subscribe("*", "wildcard_alert_consumer", maxsize=2)

    for i in range(5):
        ev = CandleClosedEvent(
            occurred_at_utc=clock.now_utc(),
            symbol="NVDA",
            timeframe="1H",
            bar_close_utc=clock.now_utc() + timedelta(hours=i),
            close_price=135.0 + i,
        )
        bus.publish(ev)

    assert fast_q.qsize() == 5
    assert slow_q.qsize() == 3
    assert bus.dropped_count >= 2

    # High-priority P2 invalidation alert must evict oldest from full wildcard queue
    alert_ev = PositionInvalidationAlertEvent(
        occurred_at_utc=clock.now_utc(),
        alert_id=1,
        position_id=88,
        symbol="NVDA",
        severity="RED",
        inv_rule_id="INV-LONG-001",
        evidence_zh="跌破 MHL",
    )
    bus.publish(alert_ev)
    items = [hp_q.get_nowait(), hp_q.get_nowait()]
    assert any(it.event_type == "position.invalidation_alert" for it in items)
    assert bus.evicted_count >= 1


async def test_tc_f10_b01_budget_guard_80_warn_and_100_hard_break() -> None:
    """TC-F10-B01: 79.9% silent, 80.0% WARN once, 100.0% raises ERR-F10-005; native $0 always allowed."""
    clock = SimulatedClock(datetime(2026, 11, 25, 14, 0, tzinfo=timezone.utc))
    repo = InMemoryTestRepository()
    bus = InProcessEventBus()
    alert_q = bus.subscribe("system.health_alert", "bot")
    guard = BudgetGuard(repo=repo, clock=clock, daily_budget_usd=5.0, event_bus=bus)

    # 79.9% ($3.995) -> silent pass
    await repo.record_llm_usage(
        LLMUsageEntry(
            utc_date=clock.today_utc(),
            role="vision_pa",
            provider="google",
            model="gemini-2.5-pro",
            estimated_cost_usd=3.995,
            created_at_utc=clock.now_utc(),
        )
    )
    ratio = await guard.check_external_call_allowed("google")
    assert ratio < 0.80
    assert alert_q.qsize() == 0

    # Cross 80.0% ($4.00) -> WARN emitted once
    await repo.record_llm_usage(
        LLMUsageEntry(
            utc_date=clock.today_utc(),
            role="macro_review",
            provider="anthropic",
            model="claude-sonnet",
            estimated_cost_usd=0.05,
            created_at_utc=clock.now_utc(),
        )
    )
    ratio = await guard.check_external_call_allowed("anthropic")
    assert 0.80 <= ratio < 1.00
    assert alert_q.qsize() == 1
    assert alert_q.get_nowait().severity == "WARN"  # type: ignore[attr-defined]

    # Hit 100.0% ($5.05) -> raises ERR-F10-005 + emits CRIT
    await repo.record_llm_usage(
        LLMUsageEntry(
            utc_date=clock.today_utc(),
            role="vision_pa",
            provider="openai",
            model="gpt-5",
            estimated_cost_usd=1.00,
            created_at_utc=clock.now_utc(),
        )
    )
    with pytest.raises(BudgetExceededError) as exc_info:
        await guard.check_external_call_allowed("openai")
    assert "ERR-F10-005" in str(exc_info.value)
    assert alert_q.get_nowait().severity == "CRIT"  # type: ignore[attr-defined]

    # Antigravity native $0 mode remains 100% unaffected
    assert await guard.check_external_call_allowed("antigravity_native") == 0.0

    # Advance to next UTC day -> budget resets automatically
    clock.advance(hours=12)
    assert await guard.check_external_call_allowed("google") == 0.0


async def test_tc_f10_a02_and_n03_supervisor_crash_breaker_and_graceful_shutdown() -> None:
    """TC-F10-A02 & TC-F10-N03: 4th crash trips DEGRADED_STOPPED while healthy peer stays alive & shuts down cleanly."""
    clock = SimulatedClock(datetime(2026, 11, 25, 16, 0, tzinfo=timezone.utc))
    bus = InProcessEventBus()
    alert_q = bus.subscribe("system.health_alert", "bot")
    sup = ServiceSupervisor(
        clock=clock,
        event_bus=bus,
        backoff_schedule=(0.01, 0.01, 0.01),
        max_crashes_in_window=3,
    )

    flaky_runs = 0
    drained = False

    async def flaky_service(stop_ev: asyncio.Event) -> None:
        nonlocal flaky_runs
        flaky_runs += 1
        raise RuntimeError("boom")

    async def healthy_service(stop_ev: asyncio.Event) -> None:
        await stop_ev.wait()

    async def on_drain() -> None:
        nonlocal drained
        drained = True

    sup.register("flaky", flaky_service)
    sup.register("healthy", healthy_service)
    sup.start_all()

    # Wait briefly for flaky to trip breaker
    for _ in range(50):
        if sup.heartbeats["flaky"].status == "DEGRADED_STOPPED":
            break
        await asyncio.sleep(0.01)

    assert flaky_runs == 4
    assert sup.heartbeats["flaky"].status == "DEGRADED_STOPPED"
    assert sup.heartbeats["healthy"].status == "RUNNING"

    alerts = []
    while not alert_q.empty():
        alerts.append(alert_q.get_nowait())
    assert any(a.alert_code == "ERR-F10-004" and a.severity == "CRIT" for a in alerts)  # type: ignore[attr-defined]

    await sup.shutdown(reason="TEST_SIGINT", grace_timeout_sec=2.0, on_drain_complete=on_drain)
    assert drained is True
    assert sup.heartbeats["healthy"].status == "STOPPED"


async def test_tbl15_outbox_dedup_and_differentiated_lease_recovery() -> None:
    """Verify TBL-15 UNIQUE(dedup_key) & differentiated lease recovery: P1 -> AMBIGUOUS, P2 -> requeued (重发 #1)."""
    clock = SimulatedClock(datetime(2026, 11, 25, 16, 0, tzinfo=timezone.utc))
    repo = InMemoryTestRepository()

    p1 = OutboxItem(
        dedup_key="P1:NVDA:LONG:1H:2026-11-25T16:00:00Z",
        channel_priority="P1",
        delivery_semantics="AT_MOST_ONCE",
        payload={"symbol": "NVDA"},
    )
    p2 = OutboxItem(
        dedup_key="P2:88:INV-LONG-001:RED:2026-11-25T16:00:00Z",
        channel_priority="P2",
        delivery_semantics="AT_LEAST_ONCE",
        severity="RED",
        payload={"position_id": 88},
    )

    id1 = await repo.enqueue_outbox(p1, clock.now_utc())
    dup = await repo.enqueue_outbox(p1, clock.now_utc())
    id2 = await repo.enqueue_outbox(p2, clock.now_utc())
    assert id1 is not None and dup is None and id2 is not None

    claimed = await repo.claim_pending_outbox(clock.now_utc(), lease_seconds=45, limit=5)
    assert len(claimed) == 2

    # Simulate consumer crash -> lease expires after 50s
    clock.advance(seconds=50)
    stats = await repo.recover_expired_outbox_leases(clock.now_utc(), max_retries_at_least_once=3)
    assert stats["marked_ambiguous_at_most_once"] == 1
    assert stats["requeued_at_least_once"] == 1
    assert repo.outbox[id1].status == "AMBIGUOUS_TIMEOUT"
    assert repo.outbox[id2].status == "PENDING"
    assert repo.outbox[id2].retry_count == 1  # triggers (重发 #1) prefix on retry


def test_migration_001_contains_all_15_tables_and_detects_tampering() -> None:
    """Verify 001_init_v221_core_tables.sql defines all TBL-01..TBL-15 and checksum tamper check works."""
    scripts = discover_migrations(Path("src/storage/migrations"))
    assert len(scripts) >= 1
    sql = scripts[0].sql
    expected_tables = [
        "schema_migrations",
        "tg_raw_messages",
        "macro_events",
        "macro_state_snapshots",
        "upcoming_risk_windows",
        "instruments_state",
        "earnings_calendar",
        "analysis_runs",
        "pa_recommendations",
        "tracked_positions",
        "invalidation_alerts",
        "mfe_mae_records",
        "postmortem_lessons",
        "llm_usage_ledger",
        "notification_outbox",
    ]
    for tbl in expected_tables:
        assert re.search(rf"CREATE TABLE IF NOT EXISTS\s+{tbl}\b", sql), f"Missing table DDL: {tbl}"
    assert "uq_analysis_runs_auto_dedup" in sql
    assert "uq_inv_alert_dedup" in sql
    stmts = split_pg_statements(sql)
    assert len(stmts) >= 25

    # Tamper detection (ERR-F10-002)
    with pytest.raises(DatabaseMigrationError) as exc_info:
        verify_checksum_history({1: "tampered_checksum"}, scripts)
    assert "ERR-F10-002" in str(exc_info.value)


async def test_seam5_disabled_execution_gateway_blocks_live_orders() -> None:
    """Human Gate Iron Rule #5: DisabledExecutionGateway must raise NotImplementedError."""
    gw = DisabledExecutionGateway()
    req = BracketOrderRequest(
        client_order_id="run_1",
        symbol="NVDA",
        direction="LONG",
        order_type="STOP",
        quantity=10,
        entry_price=135.0,
        stop_loss=131.0,
        take_profit_1=143.0,
        approval_token="tok",
        approval_expires_at_utc=datetime(2026, 11, 25, 17, 0, tzinfo=timezone.utc),
    )
    with pytest.raises(NotImplementedError):
        await gw.submit_bracket_order(req)
