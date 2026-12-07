"""Unit tests for Fix A (catch-up CandleClosedEvent emission) & Fix B (automated CONDITIONAL push)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import pandas as pd

from src.core.clock import SimulatedClock
from src.core.config import EnvSettings, load_app_config
from src.core.event_bus import InProcessEventBus
from src.core.events import CandleClosedEvent
from src.macro.models import UpcomingRiskWindow
from src.macro.store import InMemoryMacroRepository
from src.main import TradingBotApplication
from src.market.equity_provider import MarketDataProvider
from src.market.models import TimeframeV22
from src.market.parquet_store import ParquetCandleStore
from src.market.router import MarketDataRouter
from src.pa_assistant import StockPAAnalysisResult
from src.storage.repositories import InMemoryTestRepository

PROJECT_ROOT = Path(__file__).resolve().parent.parent
UTC = timezone.utc


class _StubEquityProvider(MarketDataProvider):
    name = "stub"

    def __init__(self, df: pd.DataFrame):
        self._df = df

    async def fetch_ohlcv(
        self,
        symbol: str,
        timeframe: TimeframeV22,
        start_utc: datetime,
        end_utc: datetime,
    ) -> pd.DataFrame:
        return self._df.copy()


def _make_1h_bars(closes_utc: list[datetime]) -> pd.DataFrame:
    rows = []
    for idx, close_dt in enumerate(closes_utc):
        open_dt = close_dt - timedelta(hours=1)
        px = 100.0 + idx
        rows.append(
            {
                "bar_open_utc": open_dt,
                "bar_close_utc": close_dt,
                "open": px,
                "high": px + 1.5,
                "low": px - 0.8,
                "close": px + 0.9,
                "volume": 50000.0,
                "adj_factor": 1.0,
            }
        )
    return pd.DataFrame(rows)


def test_catchup_sync_emits_candle_closed_only_for_fresh_new_bars(tmp_path: Path) -> None:
    cfg = load_app_config(
        PROJECT_ROOT / "config",
        env_settings=EnvSettings(app_env="test", data_dir=tmp_path),
    )
    # Suppose 10:30 ET bar closed at 15:30 UTC, and yfinance delayed catch-up runs at 15:45 UTC
    bar1_close = datetime(2026, 12, 7, 14, 30, tzinfo=UTC)
    bar2_close = datetime(2026, 12, 7, 15, 30, tzinfo=UTC)
    now_utc = datetime(2026, 12, 7, 15, 45, tzinfo=UTC)

    clock = SimulatedClock(now_utc)
    bus = InProcessEventBus()
    q = bus.subscribe("market.candle_closed", "test_catchup")
    store = ParquetCandleStore(tmp_path)

    # 1. Cold backfill with emit_only_if_new=True -> must NOT flood CandleClosedEvent
    prov1 = _StubEquityProvider(_make_1h_bars([bar1_close]))
    router = MarketDataRouter(
        config=cfg,
        store=store,
        providers=[prov1],
        clock=clock,
        event_bus=bus,
    )
    res_cold = asyncio.run(
        router.sync_symbol_timeframe("NVDA", "1H", emit_event=True, emit_only_if_new=True)
    )
    assert res_cold.bars_added == 1
    assert q.empty()

    # 2. Repeat incremental sync with NO new bar -> must NOT emit
    res_same = asyncio.run(
        router.sync_symbol_timeframe("NVDA", "1H", emit_event=True, emit_only_if_new=True)
    )
    assert res_same.bars_added == 0
    assert q.empty()

    # 3. Delayed 10:30 ET bar finally arrives 15 min later -> MUST emit CandleClosedEvent!
    prov1._df = _make_1h_bars([bar1_close, bar2_close])
    res_new = asyncio.run(
        router.sync_symbol_timeframe("NVDA", "1H", emit_event=True, emit_only_if_new=True)
    )
    assert res_new.bars_added == 1
    assert not q.empty()
    ev = q.get_nowait()
    assert isinstance(ev, CandleClosedEvent)
    assert ev.symbol == "NVDA"
    assert ev.timeframe == "1H"
    assert ev.bar_close_utc == bar2_close

    # 4. Stale bar (>18h old) added during weekend catch-up -> must NOT emit
    old_bar = datetime(2026, 12, 4, 21, 0, tzinfo=UTC)
    clock.set_utc(datetime(2026, 12, 7, 15, 45, tzinfo=UTC))
    prov1._df = _make_1h_bars([old_bar - timedelta(hours=1), old_bar])
    store.save_atomic("AAPL", "1H", _make_1h_bars([old_bar - timedelta(hours=1)]))
    res_stale = asyncio.run(
        router.sync_symbol_timeframe("AAPL", "1H", emit_event=True, emit_only_if_new=True)
    )
    assert res_stale.bars_added == 1
    assert q.empty()


def test_auto_conditional_card_dedup_and_val009_guard(tmp_path: Path) -> None:
    now_utc = datetime(2026, 12, 7, 16, 0, tzinfo=UTC)  # Monday 11:00 ET
    clock = SimulatedClock(now_utc)
    cfg = load_app_config(
        PROJECT_ROOT / "config",
        env_settings=EnvSettings(app_env="test", data_dir=tmp_path),
    )
    macro_repo = InMemoryMacroRepository()
    trading_repo = InMemoryTestRepository()
    app = TradingBotApplication(
        config=cfg,
        clock=clock,
        trading_repo=trading_repo,
        macro_repo=macro_repo,
    )

    pa_res = StockPAAnalysisResult(
        symbol="NVDA",
        verdict_action="CONDITIONAL",
        html_card="<b>📐 NVDA · ⚡ 条件埋伏做多（待触发）</b>\n触发价 147.20",
        model_used="gemini-3.5-flash-lite",
        latency_ms=300,
        conditional_direction="LONG",
        conditional_trigger_price=147.20,
    )

    # 1. First automated CONDITIONAL push succeeds and enqueues P3 outbox alert with charts
    oid1 = asyncio.run(
        app._enqueue_auto_conditional_card(
            symbol="NVDA",
            run_id="run-cond-a",
            pa_res=pa_res,
            chart_paths={"1h_drill": str(tmp_path / "1h.png")},
        )
    )
    assert oid1 is not None
    assert len(app.trading_repo.outbox) == 1  # type: ignore[attr-defined]
    item = app.trading_repo.outbox[oid1]  # type: ignore[attr-defined]
    assert item.dedup_key == "cond:NVDA:LONG:2026-12-07"
    assert item.payload["disable_notification"] is False

    # 2. Second automated CONDITIONAL push same symbol/direction/day -> dedup-suppressed (returns None)
    oid2 = asyncio.run(
        app._enqueue_auto_conditional_card(
            symbol="NVDA",
            run_id="run-cond-b",
            pa_res=pa_res,
            chart_paths={"1h_drill": str(tmp_path / "1h.png")},
        )
    )
    assert oid2 is None
    assert len(app.trading_repo.outbox) == 1  # type: ignore[attr-defined]

    # 3. During active VAL-009 macro risk window ([-30m, +15m]), even a new symbol is suppressed
    asyncio.run(
        macro_repo.upsert_risk_window(
            UpcomingRiskWindow(
                event_name="US CPI Release",
                start_utc=now_utc - timedelta(minutes=10),
                end_utc=now_utc + timedelta(minutes=15),
                affected_assets=["us_equity"],
                severity="EXTREME",
                source="CALENDAR",
            ),
            now_utc=now_utc,
        )
    )
    pa_res_spy = StockPAAnalysisResult(
        symbol="SPY",
        verdict_action="CONDITIONAL",
        html_card="<b>📐 SPY · ⚡ 条件埋伏做空（待触发）</b>",
        model_used="gemini-3.5-flash-lite",
        latency_ms=280,
        conditional_direction="SHORT",
        conditional_trigger_price=725.5,
    )
    oid_vetoed: Optional[int] = asyncio.run(
        app._enqueue_auto_conditional_card(
            symbol="SPY",
            run_id="run-cond-cpi",
            pa_res=pa_res_spy,
        )
    )
    assert oid_vetoed is None
    assert len(app.trading_repo.outbox) == 1  # type: ignore[attr-defined]
