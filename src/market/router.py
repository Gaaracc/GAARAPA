"""F02 Market Data Router: Multi-Provider Failover, Cross-Check, Parquet & PG16 Sync."""

from __future__ import annotations

import asyncio
import logging
import random
from datetime import datetime, timedelta, timezone
from typing import Optional

import pandas as pd
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.core.clock import Clock, SystemClock
from src.core.config import AppConfig
from src.core.event_bus import EventBus
from src.core.events import CandleClosedEvent, EarningsSyncedEvent, SystemHealthAlertEvent
from src.market.calendar import NY_TZ, compute_days_to_earnings
from src.market.equity_provider import (
    AlpacaEquityProvider,
    EarningsProvider,
    FinnhubEarningsProvider,
    MarketDataProvider,
    PolygonEquityProvider,
    YFinanceEarningsProvider,
    YFinanceEquityProvider,
    cross_check_ohlcv,
    is_futures_symbol,
)
from src.market.models import EarningsItem, MarketDataError, SymbolSyncResult, TimeframeV22
from src.market.parquet_store import ParquetCandleStore, filter_closed_and_validate_ohlcv

logger = logging.getLogger(__name__)
UTC = timezone.utc

# Cold-start target lookback spans per DD-F02 §4 (F02-P04)
BACKFILL_LOOKBACK_DAYS: dict[TimeframeV22, int] = {
    "1W": 365 * 5 + 30,
    "1D": 365 * 5 + 30,
    "1H": 365,
}
INCREMENTAL_LOOKBACK_DAYS: dict[TimeframeV22, int] = {
    "1W": 45,
    "1D": 15,
    "1H": 7,
}


class MarketDataRouter:
    """Orchestrates Alpaca -> Polygon -> yfinance failover, cross-checking, Parquet & PG sync."""

    def __init__(
        self,
        config: AppConfig,
        store: ParquetCandleStore,
        clock: Optional[Clock] = None,
        event_bus: Optional[EventBus] = None,
        session_factory: Optional[async_sessionmaker[AsyncSession]] = None,
        providers: Optional[list[MarketDataProvider]] = None,
        earnings_providers: Optional[list[EarningsProvider]] = None,
    ):
        self.config = config
        self.store = store
        self.clock = clock or SystemClock()
        self.event_bus = event_bus
        self.session_factory = session_factory
        self._sem = asyncio.Semaphore(config.watchlist.concurrency_limit)
        self.providers = providers if providers is not None else self._build_providers()
        self.earnings_providers = (
            earnings_providers if earnings_providers is not None else self._build_earnings_providers()
        )

    def _build_providers(self) -> list[MarketDataProvider]:
        env = self.config.env
        built: list[MarketDataProvider] = []
        for name in self.config.watchlist.provider_priority:
            if name == "alpaca" and env.alpaca_api_key and env.alpaca_secret_key:
                built.append(AlpacaEquityProvider(env.alpaca_api_key, env.alpaca_secret_key))
            elif name == "polygon" and env.polygon_api_key:
                built.append(PolygonEquityProvider(env.polygon_api_key))
            elif name == "yfinance":
                built.append(YFinanceEquityProvider())
        if not built:
            built.append(YFinanceEquityProvider())
        return built

    def _build_earnings_providers(self) -> list[EarningsProvider]:
        env = self.config.env
        built: list[EarningsProvider] = []
        for name in self.config.watchlist.earnings_provider_priority:
            if name == "finnhub" and env.finnhub_api_key:
                built.append(FinnhubEarningsProvider(env.finnhub_api_key))
            elif name == "yfinance":
                built.append(YFinanceEarningsProvider())
        if not built:
            built.append(YFinanceEarningsProvider())
        return built

    async def close(self) -> None:
        for p in self.providers:
            await p.close()
        for ep in self.earnings_providers:
            await ep.close()

    async def _fetch_with_failover(
        self,
        symbol: str,
        timeframe: TimeframeV22,
        start_utc: datetime,
        end_utc: datetime,
    ) -> tuple[pd.DataFrame, str]:
        """Try providers in priority order; index symbols (`^VIX`) route straight to yfinance."""
        candidates = (
            [p for p in self.providers if p.name == "yfinance"] or self.providers
            if symbol.startswith("^")
            else self.providers
        )
        errors: list[str] = []
        for provider in candidates:
            try:
                df = await provider.fetch_ohlcv(symbol, timeframe, start_utc, end_utc)
                if df is not None and not df.empty:
                    return df, provider.name
                errors.append(f"{provider.name}: empty")
            except MarketDataError as exc:
                errors.append(f"{provider.name}: {exc}")
                logger.warning(
                    "Provider %s failed for %s %s: %s",
                    provider.name,
                    symbol,
                    timeframe,
                    exc,
                    extra={"service": "market_router", "err_code": exc.error_code},
                )
            except Exception as exc:
                errors.append(f"{provider.name}: {exc}")
        raise MarketDataError("ERR-F02-001", f"All providers failed for {symbol} {timeframe}: {'; '.join(errors)}")

    async def sync_symbol_timeframe(
        self,
        symbol: str,
        timeframe: TimeframeV22,
        force_full_backfill: bool = False,
        run_cross_check: bool = False,
        emit_event: bool = True,
        emit_only_if_new: bool = False,
    ) -> SymbolSyncResult:
        """Sync one symbol/timeframe to local Parquet + PG16 TBL-06 with split-jump & cross-check guards."""
        now_utc = self.clock.now_utc()
        existing = pd.DataFrame()
        if not force_full_backfill:
            try:
                existing = self.store.load(symbol, timeframe)
            except MarketDataError:
                force_full_backfill = True

        is_cold = force_full_backfill or existing.empty
        lookback = BACKFILL_LOOKBACK_DAYS[timeframe] if is_cold else INCREMENTAL_LOOKBACK_DAYS[timeframe]
        start_utc = now_utc - timedelta(days=lookback)

        async with self._sem:
            lo_ms, hi_ms = self.config.watchlist.request_jitter_ms
            if hi_ms > 0:
                await asyncio.sleep(random.uniform(lo_ms, hi_ms) / 1000.0)

            try:
                raw_df, used_provider = await self._fetch_with_failover(symbol, timeframe, start_utc, now_utc)
            except MarketDataError as exc:
                await self._update_instrument_health(symbol, "STALE")
                if self.event_bus is not None:
                    self.event_bus.publish(
                        SystemHealthAlertEvent(
                            occurred_at_utc=now_utc,
                            alert_code=exc.error_code,
                            service_name="market_router",
                            severity="WARN",
                            detail_zh=f"行情同步失败 ({symbol} {timeframe}): {exc}",
                        )
                    )
                return SymbolSyncResult(
                    symbol=symbol,
                    timeframe=timeframe,
                    provider_used="none",
                    data_health="STALE",
                    error_code=exc.error_code,
                    error_message=str(exc),
                )

        allow_zero_vol = symbol.startswith("^") or is_futures_symbol(symbol)
        clean_inc, _ = filter_closed_and_validate_ohlcv(
            raw_df, now_utc=now_utc, timeframe=timeframe, allow_zero_volume=allow_zero_vol
        )

        # Optional F02-P10 Cross-Provider Sanity Check (mandatory on SPY/QQQ 1D or Stage-2 candidates)
        cc_result = None
        if run_cross_check and not allow_zero_vol and len(self.providers) >= 2 and not clean_inc.empty:
            secondary = next((p for p in self.providers if p.name != used_provider), None)
            if secondary is not None:
                try:
                    sec_raw = await secondary.fetch_ohlcv(
                        symbol, timeframe, now_utc - timedelta(days=10), now_utc
                    )
                    sec_clean, _ = filter_closed_and_validate_ohlcv(sec_raw, now_utc=now_utc, timeframe=timeframe)
                    cc_result = cross_check_ohlcv(
                        symbol=symbol,
                        timeframe=timeframe,
                        primary_df=clean_inc,
                        secondary_df=sec_clean,
                        primary_source=used_provider,
                        secondary_source=secondary.name,
                        max_close_diff_pct=self.config.watchlist.cross_check_max_diff_pct,
                        max_hl_diff_pct=self.config.watchlist.cross_check_max_hl_diff_pct,
                    )
                    if not cc_result.passed:
                        await self._update_instrument_health(symbol, "STALE")
                        if self.event_bus is not None:
                            self.event_bus.publish(
                                SystemHealthAlertEvent(
                                    occurred_at_utc=now_utc,
                                    alert_code="ERR-F02-007",
                                    service_name="market_router",
                                    severity="WARN",
                                    detail_zh=cc_result.detail,
                                )
                            )
                        return SymbolSyncResult(
                            symbol=symbol,
                            timeframe=timeframe,
                            provider_used=used_provider,
                            cross_check=cc_result,
                            data_health="STALE",
                            error_code="ERR-F02-007",
                            error_message=cc_result.detail,
                        )
                except Exception as exc:
                    logger.warning("Secondary cross-check skipped for %s: %s", symbol, exc)

        if force_full_backfill and not clean_inc.empty:
            self.store.save_atomic(symbol, timeframe, clean_inc)
            merged, added, split_jump = clean_inc, len(clean_inc), False
        else:
            merged, added, split_jump = self.store.upsert(
                symbol=symbol,
                timeframe=timeframe,
                incoming_df=clean_inc,
                now_utc=now_utc,
                allow_zero_volume=allow_zero_vol,
            )

        # F02-P07: If corporate split adjustment jump > 0.5% detected on incremental sync, trigger full resync
        if split_jump and not is_cold:
            logger.info("Split adjustment jump detected for %s %s -> triggering full resync", symbol, timeframe)
            full_raw, used_provider = await self._fetch_with_failover(
                symbol, timeframe, now_utc - timedelta(days=BACKFILL_LOOKBACK_DAYS[timeframe]), now_utc
            )
            full_clean, _ = filter_closed_and_validate_ohlcv(
                full_raw, now_utc=now_utc, timeframe=timeframe, allow_zero_volume=allow_zero_vol
            )
            if not full_clean.empty:
                self.store.save_atomic(symbol, timeframe, full_clean)
                merged = full_clean

        latest_close = (
            pd.to_datetime(merged["bar_close_utc"].iloc[-1], utc=True).to_pydatetime()
            if not merged.empty
            else None
        )
        await self._upsert_instrument_state(symbol, timeframe, latest_close, "HEALTHY")

        should_emit = emit_event and self.event_bus is not None and latest_close is not None and not merged.empty
        if should_emit and emit_only_if_new:
            max_age = timedelta(hours=18) if timeframe == "1H" else timedelta(hours=36)
            should_emit = (
                timeframe in ("1H", "1D")
                and added > 0
                and not is_cold
                and (now_utc - latest_close) <= max_age
            )

        if should_emit and self.event_bus is not None and latest_close is not None:
            self.event_bus.publish(
                CandleClosedEvent(
                    occurred_at_utc=now_utc,
                    symbol=symbol,
                    timeframe=timeframe,
                    bar_close_utc=latest_close,
                    close_price=float(merged["close"].iloc[-1]),
                    is_rth_close=True,
                )
            )

        return SymbolSyncResult(
            symbol=symbol,
            timeframe=timeframe,
            provider_used=used_provider,
            bars_total=len(merged),
            bars_added=added,
            latest_close_utc=latest_close,
            split_resync_triggered=split_jump and not is_cold,
            cross_check=cc_result,
            data_health="HEALTHY",
        )

    async def sync_earnings_for_symbol(self, symbol: str, is_etf: bool = False) -> Optional[int]:
        """F02-P08: Sync earnings calendar into PG16 TBL-07 and compute exact trading-day countdown."""
        if is_etf or symbol.startswith("^") or is_futures_symbol(symbol):
            return None
        now_utc = self.clock.now_utc()
        today_et = now_utc.astimezone(NY_TZ).date()
        items: list[EarningsItem] = []

        for provider in self.earnings_providers:
            try:
                items = await provider.fetch_earnings(symbol)
                if items:
                    break
            except Exception as exc:
                logger.warning("Earnings provider %s failed for %s: %s", provider.name, symbol, exc)

        if items and self.session_factory is not None:
            async with self.session_factory() as session:
                async with session.begin():
                    for it in items:
                        await session.execute(
                            text(
                                """
                                INSERT INTO earnings_calendar (
                                    symbol, earnings_date_et, timing, eps_estimate, source, synced_at_utc
                                ) VALUES (
                                    :symbol, :earnings_date_et, :timing, :eps_estimate, :source, :synced_at_utc
                                )
                                ON CONFLICT (symbol, earnings_date_et) DO UPDATE SET
                                    timing = EXCLUDED.timing,
                                    eps_estimate = COALESCE(EXCLUDED.eps_estimate, earnings_calendar.eps_estimate),
                                    source = EXCLUDED.source,
                                    synced_at_utc = EXCLUDED.synced_at_utc
                                """
                            ),
                            {
                                "symbol": it.symbol,
                                "earnings_date_et": it.earnings_date_et,
                                "timing": it.timing,
                                "eps_estimate": it.eps_estimate,
                                "source": it.source,
                                "synced_at_utc": now_utc,
                            },
                        )

        days = compute_days_to_earnings(today_et, [i.earnings_date_et for i in items])
        if self.event_bus is not None and items:
            nearest = min(items, key=lambda i: abs((i.earnings_date_et - today_et).days))
            self.event_bus.publish(
                EarningsSyncedEvent(
                    occurred_at_utc=now_utc,
                    symbol=symbol,
                    next_earnings_date_et=nearest.earnings_date_et.isoformat(),
                    timing=nearest.timing,
                    days_to_earnings=days,
                )
            )
        return days

    async def _update_instrument_health(self, symbol: str, health: str) -> None:
        if self.session_factory is None:
            return
        now_utc = self.clock.now_utc()
        async with self.session_factory() as session:
            async with session.begin():
                await session.execute(
                    text(
                        """
                        INSERT INTO instruments_state (symbol, data_health, updated_at_utc)
                        VALUES (:symbol, :health, :now_utc)
                        ON CONFLICT (symbol) DO UPDATE SET
                            data_health = EXCLUDED.data_health,
                            updated_at_utc = EXCLUDED.updated_at_utc
                        """
                    ),
                    {"symbol": symbol, "health": health, "now_utc": now_utc},
                )

    async def _upsert_instrument_state(
        self,
        symbol: str,
        timeframe: TimeframeV22,
        latest_close_utc: Optional[datetime],
        health: str,
    ) -> None:
        if self.session_factory is None:
            return
        now_utc = self.clock.now_utc()
        item = next((w for w in self.config.watchlist.watchlist if w.symbol == symbol), None)
        is_etf = item.is_etf if item else symbol.startswith("^")
        sector = item.sector if item else "MACRO_RATES"
        col = {"1W": "last_1w_close_utc", "1D": "last_1d_close_utc", "1H": "last_1h_close_utc"}[timeframe]

        async with self.session_factory() as session:
            async with session.begin():
                await session.execute(
                    text(
                        f"""
                        INSERT INTO instruments_state (symbol, is_etf, sector, {col}, data_health, updated_at_utc)
                        VALUES (:symbol, :is_etf, :sector, :close_utc, :health, :now_utc)
                        ON CONFLICT (symbol) DO UPDATE SET
                            is_etf = EXCLUDED.is_etf,
                            sector = EXCLUDED.sector,
                            {col} = COALESCE(EXCLUDED.{col}, instruments_state.{col}),
                            data_health = EXCLUDED.data_health,
                            updated_at_utc = EXCLUDED.updated_at_utc
                        """
                    ),
                    {
                        "symbol": symbol,
                        "is_etf": is_etf,
                        "sector": sector,
                        "close_utc": latest_close_utc,
                        "health": health,
                        "now_utc": now_utc,
                    },
                )
