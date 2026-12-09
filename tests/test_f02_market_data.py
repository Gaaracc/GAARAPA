"""Phase 1 (F02) comprehensive unit tests covering TC-F02-N01..B02 & Cross-Provider Sanity Check."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import pytest

from src.core.clock import SimulatedClock
from src.core.config import EnvSettings, load_app_config
from src.core.event_bus import InProcessEventBus
from src.market.calendar import (
    compute_bar_close_utc,
    compute_days_to_earnings,
    expected_1h_bar_schedule_utc,
    is_half_day,
    is_trading_day,
    rth_open_close_utc,
    trading_days_between,
)
from src.market.equity_provider import MarketDataProvider, cross_check_ohlcv
from src.market.models import MarketDataError, TimeframeV22
from src.market.parquet_store import (
    ParquetCandleStore,
    detect_split_adjustment_jump,
    filter_closed_and_validate_ohlcv,
)
from src.market.router import MarketDataRouter

UTC = timezone.utc


def _make_bars_df(start_open_utc: datetime, n: int, price: float = 100.0, tf: TimeframeV22 = "1D") -> pd.DataFrame:
    rows = []
    for i in range(n):
        open_ts = start_open_utc + (timedelta(days=i) if tf == "1D" else timedelta(hours=i))
        rows.append(
            {
                "bar_open_utc": open_ts,
                "bar_close_utc": compute_bar_close_utc(open_ts, tf),
                "open": price,
                "high": price + 2.0,
                "low": price - 2.0,
                "close": price + 1.0,
                "volume": 100000.0,
                "adj_factor": 1.0,
            }
        )
    return pd.DataFrame(rows)


def test_tc_f02_n01_dst_summer_and_winter_rth_close_utc() -> None:
    """TC-F02-N01: Summer EDT (UTC-4) 16:00 ET = 20:00 UTC; Winter EST (UTC-5) 16:00 ET = 21:00 UTC."""
    _, summer_close = rth_open_close_utc(date(2026, 7, 15))
    assert summer_close == datetime(2026, 7, 15, 20, 0, tzinfo=UTC)

    _, winter_close = rth_open_close_utc(date(2026, 11, 25))
    assert winter_close == datetime(2026, 11, 25, 21, 0, tzinfo=UTC)


def test_tc_f02_n02_black_friday_half_day_schedule() -> None:
    """TC-F02-N02: Thanksgiving is closed; Black Friday is 13:00 ET half-day with 4 RTH 1H bars."""
    # 2026 Thanksgiving = Nov 26 (4th Thu); Black Friday = Nov 27
    assert is_trading_day(date(2026, 11, 26)) is False
    assert is_trading_day(date(2026, 11, 27)) is True
    assert is_half_day(date(2026, 11, 27)) is True

    sched = expected_1h_bar_schedule_utc(date(2026, 11, 27))
    assert len(sched) == 4
    # Last bar closes at 13:00 EST = 18:00 UTC
    assert sched[-1][1] == datetime(2026, 11, 27, 18, 0, tzinfo=UTC)


def test_tc_f02_b01_and_b02_trading_days_to_earnings_boundaries() -> None:
    """TC-F02-B01 & B02: Weekend-aware trading day countdown (`+3`, `-1`, `-2`)."""
    # Fri 2026-11-13 -> next Wed 2026-11-18 = +3 trading days (Mon 16, Tue 17, Wed 18)
    assert trading_days_between(date(2026, 11, 13), date(2026, 11, 18)) == 3
    d_b01 = compute_days_to_earnings(date(2026, 11, 13), [date(2026, 11, 18)])
    assert d_b01 == 3  # inside STK-NEV-001 [-1, 3]

    # Yesterday earnings (-1) vs 2 trading days ago (-2)
    assert compute_days_to_earnings(date(2026, 11, 19), [date(2026, 11, 18)]) == -1
    assert compute_days_to_earnings(date(2026, 11, 20), [date(2026, 11, 18)]) == -2
    # 3 trading days ago falls outside recent_past_window(2), returns next future or None
    assert compute_days_to_earnings(date(2026, 11, 23), [date(2026, 11, 18), date(2027, 2, 18)]) > 30


def test_tc_f02_a01_zero_lookahead_drops_forming_tail_and_bad_ohlc() -> None:
    """TC-F02-A01: Forming tail bar (bar_close_utc > now_utc) and inverted OHLC rows are strictly removed."""
    now_utc = datetime(2026, 11, 25, 16, 30, tzinfo=UTC)  # 11:30 EST
    raw = pd.DataFrame(
        [
            # Closed 09:30-10:30 EST (14:30-15:30 UTC) -> KEEP
            {
                "bar_open_utc": datetime(2026, 11, 25, 14, 30, tzinfo=UTC),
                "open": 100.0, "high": 102.0, "low": 99.0, "close": 101.0, "volume": 5000.0,
            },
            # Closed 10:30-11:30 EST (15:30-16:30 UTC) -> KEEP
            {
                "bar_open_utc": datetime(2026, 11, 25, 15, 30, tzinfo=UTC),
                "open": 101.0, "high": 103.0, "low": 100.0, "close": 102.0, "volume": 6000.0,
            },
            # Inverted high < low (ERR-F02-003) -> DROP
            {
                "bar_open_utc": datetime(2026, 11, 24, 15, 30, tzinfo=UTC),
                "open": 101.0, "high": 98.0, "low": 105.0, "close": 100.0, "volume": 6000.0,
            },
            # Forming 11:30-12:30 EST (closes 17:30 UTC > 16:30 UTC) -> DROP
            {
                "bar_open_utc": datetime(2026, 11, 25, 16, 30, tzinfo=UTC),
                "open": 102.0, "high": 104.0, "low": 101.5, "close": 103.5, "volume": 1200.0,
            },
        ]
    )
    clean, dropped_invalid = filter_closed_and_validate_ohlcv(raw, now_utc=now_utc, timeframe="1H")
    assert dropped_invalid == 1
    assert len(clean) == 2
    assert (clean["bar_close_utc"] <= pd.Timestamp(now_utc)).all()


def test_tc_f02_n03_split_jump_detection_and_atomic_parquet(tmp_path: Path) -> None:
    """TC-F02-N03: 50% retroactive split adjustment triggers split_jump=True and atomic save works."""
    now_utc = datetime(2026, 11, 25, 22, 0, tzinfo=UTC)
    store = ParquetCandleStore(tmp_path / "data")
    old_df = _make_bars_df(datetime(2026, 11, 16, 14, 30, tzinfo=UTC), 5, price=200.0, tf="1D")
    store.upsert("NVDA", "1D", old_df, now_utc=now_utc)

    # Simulate 2-for-1 split (price halved to 100.0)
    new_df = _make_bars_df(datetime(2026, 11, 18, 14, 30, tzinfo=UTC), 4, price=100.0, tf="1D")
    jumped, diff = detect_split_adjustment_jump(old_df, new_df, threshold=0.005)
    assert jumped is True
    assert diff > 0.45

    loaded = store.load("NVDA", "1D")
    assert len(loaded) == 5


class _StubProvider(MarketDataProvider):
    def __init__(self, name: str, df: pd.DataFrame | None = None, fail: bool = False):
        self.name = name
        self._df = df
        self._fail = fail

    async def fetch_ohlcv(
        self, symbol: str, timeframe: TimeframeV22, start_utc: datetime, end_utc: datetime
    ) -> pd.DataFrame:
        if self._fail:
            raise MarketDataError("ERR-F02-001", f"{self.name} HTTP 429 simulated")
        return self._df.copy() if self._df is not None else pd.DataFrame()


async def test_tc_f02_a02_failover_and_cross_check_err_f02_007(tmp_path: Path) -> None:
    """TC-F02-A02 + F02-P10: Primary 429 fails over cleanly; >0.3% cross-source divergence triggers ERR-F02-007."""
    now_utc = datetime(2026, 11, 25, 22, 0, tzinfo=UTC)
    clock = SimulatedClock(now_utc)
    bus = InProcessEventBus()
    alert_q = bus.subscribe("system.health_alert", "bot")
    cfg = load_app_config(
        config_dir=Path("config"),
        env_settings=EnvSettings(app_env="test", data_dir=tmp_path / "data"),
    )
    cfg.watchlist.request_jitter_ms = (0, 0)
    store = ParquetCandleStore(tmp_path / "data")

    # 1. Failover test: Alpaca 429 -> yfinance succeeds
    good_df = _make_bars_df(datetime(2026, 11, 16, 14, 30, tzinfo=UTC), 5, price=580.0, tf="1D")
    router = MarketDataRouter(
        config=cfg,
        store=store,
        clock=clock,
        event_bus=bus,
        providers=[_StubProvider("alpaca", fail=True), _StubProvider("yfinance", df=good_df)],
    )
    res = await router.sync_symbol_timeframe("SPY", "1D", run_cross_check=False)
    assert res.data_health == "HEALTHY"
    assert res.provider_used == "yfinance"
    assert res.bars_total == 5

    # 2. Cross-provider sanity check failure (>0.3% close diff -> ERR-F02-007 & STALE)
    divergent_df = _make_bars_df(datetime(2026, 11, 16, 14, 30, tzinfo=UTC), 5, price=586.0, tf="1D")
    cc = cross_check_ohlcv("SPY", "1D", good_df, divergent_df, "alpaca", "yfinance")
    assert cc.passed is False
    assert cc.error_code == "ERR-F02-007"

    router_cc = MarketDataRouter(
        config=cfg,
        store=store,
        clock=clock,
        event_bus=bus,
        providers=[_StubProvider("alpaca", df=good_df), _StubProvider("yfinance", df=divergent_df)],
    )
    res_cc = await router_cc.sync_symbol_timeframe("SPY", "1D", run_cross_check=True)
    assert res_cc.data_health == "STALE"
    assert res_cc.error_code == "ERR-F02-007"
    assert alert_q.qsize() >= 1


@pytest.mark.asyncio
async def test_cme_futures_es_nq_mapping_failover_and_exemptions(tmp_path: Path) -> None:
    """Verify ES/NQ skip stock endpoints, map to ES=F/NQ=F, tolerate 0 volume, and bypass earnings/headwind."""
    from src.agents.fusion_gate import evaluate_benchmark_headwind
    from src.agents.models import BenchmarkMarketContext
    from src.market.equity_provider import (
        AlpacaEquityProvider,
        PolygonEquityProvider,
        _is_rth_bar_open_et,
        is_futures_symbol,
        resolve_yfinance_symbol,
    )
    from src.market.models import MarketDataError
    from src.pa_assistant import extract_symbol_from_question

    assert is_futures_symbol("ES") and is_futures_symbol("nq")
    assert not is_futures_symbol("NVDA")
    assert resolve_yfinance_symbol("ES") == "ES=F"
    assert resolve_yfinance_symbol("NQ") == "NQ=F"
    assert resolve_yfinance_symbol("NVDA") == "NVDA"

    # CME futures 60m opening bar at 09:00 ET (14:00 UTC in winter EST) is kept for futures
    bar_0900_et_utc = datetime(2026, 12, 8, 14, 0, tzinfo=UTC)
    assert _is_rth_bar_open_et(bar_0900_et_utc, is_futures=True) is True
    assert _is_rth_bar_open_et(bar_0900_et_utc, is_futures=False) is False

    # Stock-only providers MUST reject ES/NQ immediately so Alpaca never fetches Eversource Energy
    alpaca = AlpacaEquityProvider(api_key="k", secret_key="s")
    polygon = PolygonEquityProvider(api_key="k")
    try:
        for sym in ("ES", "NQ"):
            with pytest.raises(MarketDataError):
                await alpaca.fetch_ohlcv(sym, "1D", datetime(2026, 11, 1, tzinfo=UTC), datetime(2026, 12, 1, tzinfo=UTC))
            with pytest.raises(MarketDataError):
                await polygon.fetch_ohlcv(sym, "1D", datetime(2026, 11, 1, tzinfo=UTC), datetime(2026, 12, 1, tzinfo=UTC))
    finally:
        await alpaca.close()
        await polygon.close()

    # Router tolerates zero-volume bars on ES/NQ and skips earnings sync
    clock = SimulatedClock(datetime(2026, 12, 9, 15, 0, tzinfo=UTC))
    cfg = load_app_config(Path("config"), EnvSettings(app_env="test", data_dir=tmp_path / "data"))
    store = ParquetCandleStore(tmp_path / "data")
    fut_df = _make_bars_df(datetime(2026, 12, 1, 14, 0, tzinfo=UTC), 4, price=6100.0, tf="1D")
    fut_df["volume"] = 0.0
    router = MarketDataRouter(
        config=cfg,
        store=store,
        clock=clock,
        providers=[_StubProvider("yfinance", df=fut_df)],
    )
    res_es = await router.sync_symbol_timeframe("ES", "1D", run_cross_check=True)
    assert res_es.data_health == "HEALTHY"
    assert res_es.bars_total == 4
    assert await router.sync_earnings_for_symbol("ES", is_etf=False) is None
    assert await router.sync_earnings_for_symbol("NQ", is_etf=False) is None

    # Headwind & Chinese Q&A alias routing
    bench = BenchmarkMarketContext(spy_1d_cycle="TIGHT_BEAR_CHANNEL", qqq_1d_cycle="TIGHT_BEAR_CHANNEL")
    assert evaluate_benchmark_headwind("ES", "LONG", bench) == ("SELF_BENCHMARK_EXEMPT", "APPROVE_FULL")
    assert evaluate_benchmark_headwind("NQ", "LONG", bench) == ("SELF_BENCHMARK_EXEMPT", "APPROVE_FULL")
    assert extract_symbol_from_question("帮我看看ES现在能做多吗？", {"ES", "NQ"}) == "ES"
    assert extract_symbol_from_question("纳指目前1H什么结构？", {"ES", "NQ"}) == "NQ"

