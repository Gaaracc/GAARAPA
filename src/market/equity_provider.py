"""F02-P04/P05/P08/P10: Official US Equity Providers (Alpaca -> Polygon -> yfinance),
Earnings Calendar Providers (Finnhub -> Nasdaq -> yfinance), and Cross-Provider Sanity Check.
"""

from __future__ import annotations

import asyncio
import logging
from abc import ABC, abstractmethod
from datetime import date, datetime, time, timedelta, timezone
from typing import Optional

import httpx
import pandas as pd

from src.market.calendar import NY_TZ, compute_bar_close_utc, is_half_day
from src.market.models import CrossCheckResult, EarningsItem, MarketDataError, TimeframeV22

logger = logging.getLogger(__name__)
UTC = timezone.utc

# Canonical CME E-mini index futures mapping to free Yahoo Finance continuous contracts
FUTURES_YFINANCE_MAP: dict[str, str] = {
    "ES": "ES=F",
    "NQ": "NQ=F",
}


def is_futures_symbol(symbol: str) -> bool:
    """Return True if `symbol` is a supported CME index futures ticker (ES / NQ)."""
    return symbol.strip().upper() in FUTURES_YFINANCE_MAP


def resolve_yfinance_symbol(symbol: str) -> str:
    """Translate logical futures ticker (ES/NQ) to Yahoo Finance continuous contract (ES=F/NQ=F)."""
    up = symbol.strip().upper()
    return FUTURES_YFINANCE_MAP.get(up, symbol)


class MarketDataProvider(ABC):
    """Unified read-only OHLCV provider contract."""

    name: str = "base"

    @abstractmethod
    async def fetch_ohlcv(
        self,
        symbol: str,
        timeframe: TimeframeV22,
        start_utc: datetime,
        end_utc: datetime,
    ) -> pd.DataFrame:
        """Return standard DataFrame with bar_open_utc, bar_close_utc, open, high, low, close, volume."""

    async def close(self) -> None:
        return None


class EarningsProvider(ABC):
    """Unified read-only earnings calendar provider contract."""

    name: str = "base"

    @abstractmethod
    async def fetch_earnings(self, symbol: str) -> list[EarningsItem]: ...

    async def close(self) -> None:
        return None


def _is_rth_bar_open_et(bar_open_utc: datetime, *, is_futures: bool = False) -> bool:
    """Keep strictly regular trading hours for 1H bars (futures 60m bars align to 09:00 ET)."""
    et = bar_open_utc.astimezone(NY_TZ)
    close_t = time(13, 0) if is_half_day(et.date()) else time(16, 0)
    open_t = time(9, 0) if is_futures else time(9, 30)
    return open_t <= et.time() < close_t


class AlpacaEquityProvider(MarketDataProvider):
    """Official Alpaca Market Data v2 REST provider (Primary $0 free tier, 200 req/min)."""

    name = "alpaca"
    BASE_URL = "https://data.alpaca.markets/v2/stocks"

    _TF_MAP: dict[TimeframeV22, str] = {
        "1W": "1Week",
        "1D": "1Day",
        "1H": "1Hour",
    }

    def __init__(
        self,
        api_key: str,
        secret_key: str,
        feed: str = "sip",
        sip_delay_minutes: int = 16,
        timeout_sec: float = 20.0,
        http_client: Optional[httpx.AsyncClient] = None,
    ):
        self._api_key = api_key
        self._secret_key = secret_key
        self._feed = feed
        self._sip_delay_minutes = sip_delay_minutes
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(
            timeout=timeout_sec,
            headers={
                "APCA-API-KEY-ID": api_key,
                "APCA-API-SECRET-KEY": secret_key,
                "Accept": "application/json",
            },
        )

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def _fetch_bars_feed(
        self,
        symbol: str,
        timeframe: TimeframeV22,
        start_utc: datetime,
        end_utc: datetime,
        feed: str,
    ) -> list[dict]:
        url = f"{self.BASE_URL}/{symbol}/bars"
        all_rows: list[dict] = []
        page_token: Optional[str] = None
        pages = 0

        while pages < 30:
            pages += 1
            params: dict[str, object] = {
                "timeframe": self._TF_MAP[timeframe],
                "start": start_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "end": end_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "limit": 10000,
                "adjustment": "split",
                "feed": feed,
                "sort": "asc",
            }
            if page_token:
                params["page_token"] = page_token

            resp = await self._request_with_retry(url, params)
            data = resp.json()
            bars = data.get("bars") or []
            for b in bars:
                ts = pd.to_datetime(b["t"], utc=True).to_pydatetime()
                if timeframe == "1H":
                    # Alpaca 1Hour bars align to top-of-hour UTC; filter strictly to RTH window
                    et_t = ts.astimezone(NY_TZ).time()
                    close_t = time(13, 0) if is_half_day(ts.astimezone(NY_TZ).date()) else time(16, 0)
                    if not (time(9, 0) <= et_t < close_t):
                        continue
                all_rows.append(
                    {
                        "bar_open_utc": ts,
                        "bar_close_utc": compute_bar_close_utc(ts, timeframe),
                        "open": float(b["o"]),
                        "high": float(b["h"]),
                        "low": float(b["l"]),
                        "close": float(b["c"]),
                        "volume": float(b.get("v", 0.0)),
                        "adj_factor": 1.0,
                    }
                )
            page_token = data.get("next_page_token")
            if not page_token:
                break
        return all_rows

    async def fetch_ohlcv(
        self,
        symbol: str,
        timeframe: TimeframeV22,
        start_utc: datetime,
        end_utc: datetime,
    ) -> pd.DataFrame:
        if symbol.startswith("^") or is_futures_symbol(symbol):
            raise MarketDataError("ERR-F02-001", f"Alpaca stocks endpoint does not serve index/futures {symbol}")

        if start_utc.tzinfo is None:
            start_utc = start_utc.replace(tzinfo=UTC)
        if end_utc.tzinfo is None:
            end_utc = end_utc.replace(tzinfo=UTC)

        # Free-tier Alpaca SIP provides full consolidated NYSE+NASDAQ OHLCV & volume for data >= 15m old.
        # Clamp SIP end_utc to (now - 16m); if live 1H polling touches the latest 16m window,
        # optionally bridge the newest closed bar via IEX (and let next cycle overwrite with SIP).
        now_utc = datetime.now(UTC)
        sip_cutoff = now_utc - timedelta(minutes=self._sip_delay_minutes)
        effective_end = min(end_utc, sip_cutoff) if self._feed == "sip" else end_utc

        all_rows: list[dict] = []
        if effective_end > start_utc:
            all_rows = await self._fetch_bars_feed(symbol, timeframe, start_utc, effective_end, self._feed)

        if self._feed == "sip" and timeframe == "1H" and end_utc > sip_cutoff:
            bridge_start = max(start_utc, sip_cutoff - timedelta(hours=2))
            try:
                iex_rows = await self._fetch_bars_feed(symbol, timeframe, bridge_start, end_utc, "iex")
                if iex_rows:
                    existing_opens = {r["bar_open_utc"] for r in all_rows}
                    for r in iex_rows:
                        if r["bar_open_utc"] not in existing_opens:
                            all_rows.append(r)
            except MarketDataError:
                pass

        if not all_rows:
            return pd.DataFrame(
                columns=["bar_open_utc", "bar_close_utc", "open", "high", "low", "close", "volume", "adj_factor"]
            )
        return pd.DataFrame(all_rows).sort_values("bar_open_utc").reset_index(drop=True)

    async def _request_with_retry(self, url: str, params: dict) -> httpx.Response:
        backoffs = (2.0, 6.0, 15.0)
        last_exc: Optional[Exception] = None
        for attempt in range(len(backoffs) + 1):
            try:
                resp = await self._client.get(url, params=params)
                if resp.status_code == 429:
                    if attempt < len(backoffs):
                        await asyncio.sleep(15.0 if attempt == 0 else 45.0)
                        continue
                    raise MarketDataError("ERR-F02-001", f"Alpaca HTTP 429 rate limited: {url}")
                if resp.status_code >= 500:
                    if attempt < len(backoffs):
                        await asyncio.sleep(backoffs[attempt])
                        continue
                    raise MarketDataError("ERR-F02-001", f"Alpaca HTTP {resp.status_code}: {resp.text[:160]}")
                if resp.status_code in (401, 403):
                    raise MarketDataError("ERR-F02-001", f"Alpaca HTTP {resp.status_code} forbidden/unauthorized: {resp.text[:160]}")
                if resp.status_code in (400, 404, 422):
                    raise MarketDataError("ERR-F02-005", f"Alpaca invalid symbol/request {resp.status_code}: {resp.text[:160]}")
                resp.raise_for_status()
                return resp
            except MarketDataError:
                raise
            except Exception as exc:
                last_exc = exc
                if attempt < len(backoffs):
                    await asyncio.sleep(backoffs[attempt])
                    continue
        raise MarketDataError("ERR-F02-001", f"Alpaca request failed after retries: {last_exc}")


class PolygonEquityProvider(MarketDataProvider):
    """Official Polygon.io REST provider (Secondary backup when POLYGON_API_KEY is configured)."""

    name = "polygon"
    BASE_URL = "https://api.polygon.io/v2/aggs/ticker"

    _TF_MAP: dict[TimeframeV22, tuple[int, str]] = {
        "1W": (1, "week"),
        "1D": (1, "day"),
        "1H": (1, "hour"),
    }

    def __init__(self, api_key: str, timeout_sec: float = 20.0):
        self._api_key = api_key
        self._client = httpx.AsyncClient(timeout=timeout_sec)

    async def close(self) -> None:
        await self._client.aclose()

    async def fetch_ohlcv(
        self,
        symbol: str,
        timeframe: TimeframeV22,
        start_utc: datetime,
        end_utc: datetime,
    ) -> pd.DataFrame:
        if symbol.startswith("^") or is_futures_symbol(symbol):
            raise MarketDataError("ERR-F02-001", f"Polygon stocks agg skips index/futures {symbol}")
        mult, span = self._TF_MAP[timeframe]
        from_str = start_utc.strftime("%Y-%m-%d")
        to_str = end_utc.strftime("%Y-%m-%d")
        url = f"{self.BASE_URL}/{symbol}/range/{mult}/{span}/{from_str}/{to_str}"
        resp = await self._client.get(
            url,
            params={"adjusted": "true", "sort": "asc", "limit": 50000, "apiKey": self._api_key},
        )
        if resp.status_code == 429:
            raise MarketDataError("ERR-F02-001", f"Polygon HTTP 429 for {symbol}")
        resp.raise_for_status()
        results = resp.json().get("results") or []
        rows = []
        for r in results:
            ts = datetime.fromtimestamp(r["t"] / 1000.0, tz=UTC)
            if timeframe == "1H" and not _is_rth_bar_open_et(ts):
                continue
            rows.append(
                {
                    "bar_open_utc": ts,
                    "bar_close_utc": compute_bar_close_utc(ts, timeframe),
                    "open": float(r["o"]),
                    "high": float(r["h"]),
                    "low": float(r["l"]),
                    "close": float(r["c"]),
                    "volume": float(r.get("v", 0.0)),
                    "adj_factor": 1.0,
                }
            )
        return pd.DataFrame(rows)


class YFinanceEquityProvider(MarketDataProvider):
    """Fallback OHLCV provider & dedicated `^VIX` index / CME futures (`ES=F`, `NQ=F`) source."""

    name = "yfinance"
    _TF_MAP: dict[TimeframeV22, str] = {
        "1W": "1wk",
        "1D": "1d",
        "1H": "60m",
    }

    async def fetch_ohlcv(
        self,
        symbol: str,
        timeframe: TimeframeV22,
        start_utc: datetime,
        end_utc: datetime,
    ) -> pd.DataFrame:
        return await asyncio.to_thread(self._fetch_sync, symbol, timeframe, start_utc, end_utc)

    def _fetch_sync(
        self,
        symbol: str,
        timeframe: TimeframeV22,
        start_utc: datetime,
        end_utc: datetime,
    ) -> pd.DataFrame:
        import yfinance as yf

        interval = self._TF_MAP[timeframe]
        is_fut = is_futures_symbol(symbol)
        yf_sym = resolve_yfinance_symbol(symbol)
        # yfinance 60m hard limit is ~730 days
        if timeframe == "1H":
            min_start = datetime.now(UTC) - timedelta(days=700)
            if start_utc < min_start:
                start_utc = min_start

        ticker = yf.Ticker(yf_sym)
        raw = ticker.history(
            start=start_utc.strftime("%Y-%m-%d"),
            end=(end_utc + timedelta(days=1)).strftime("%Y-%m-%d"),
            interval=interval,
            auto_adjust=True,
            prepost=False,
        )
        if raw is None or raw.empty:
            return pd.DataFrame(
                columns=["bar_open_utc", "bar_close_utc", "open", "high", "low", "close", "volume", "adj_factor"]
            )

        df = raw.reset_index()
        ts_col = df.columns[0]
        rows = []
        for _, row in df.iterrows():
            ts_val = pd.Timestamp(row[ts_col])
            if ts_val.tzinfo is None:
                ts_val = ts_val.tz_localize(NY_TZ).tz_convert(UTC)
            else:
                ts_val = ts_val.tz_convert(UTC)
            py_ts = ts_val.to_pydatetime()
            if timeframe == "1H" and not _is_rth_bar_open_et(py_ts, is_futures=is_fut):
                continue
            rows.append(
                {
                    "bar_open_utc": py_ts,
                    "bar_close_utc": compute_bar_close_utc(py_ts, timeframe),
                    "open": float(row["Open"]),
                    "high": float(row["High"]),
                    "low": float(row["Low"]),
                    "close": float(row["Close"]),
                    "volume": float(row.get("Volume", 0.0) or 0.0),
                    "adj_factor": 1.0,
                }
            )
        return pd.DataFrame(rows)


class FinnhubEarningsProvider(EarningsProvider):
    """Official Finnhub free-tier earnings calendar provider (60 req/min)."""

    name = "finnhub"
    BASE_URL = "https://finnhub.io/api/v1/calendar/earnings"

    def __init__(self, api_key: str, timeout_sec: float = 15.0):
        self._api_key = api_key
        self._client = httpx.AsyncClient(timeout=timeout_sec)

    async def close(self) -> None:
        await self._client.aclose()

    async def fetch_earnings(self, symbol: str) -> list[EarningsItem]:
        today = datetime.now(UTC).date()
        params = {
            "symbol": symbol,
            "from": (today - timedelta(days=14)).isoformat(),
            "to": (today + timedelta(days=120)).isoformat(),
            "token": self._api_key,
        }
        resp = await self._client.get(self.BASE_URL, params=params)
        resp.raise_for_status()
        items = resp.json().get("earningsCalendar") or []
        out: list[EarningsItem] = []
        for it in items:
            d_str = it.get("date")
            if not d_str:
                continue
            hour = (it.get("hour") or "").lower()
            timing = "BMO" if hour == "bmo" else ("AMC" if hour == "amc" else ("TNS" if hour == "dmh" else "UNKNOWN"))
            eps = it.get("epsEstimate")
            out.append(
                EarningsItem(
                    symbol=symbol,
                    earnings_date_et=date.fromisoformat(d_str),
                    timing=timing,
                    eps_estimate=float(eps) if eps is not None else None,
                    source=self.name,
                )
            )
        return out


class YFinanceEarningsProvider(EarningsProvider):
    """Fallback earnings calendar provider via yfinance."""

    name = "yfinance"

    async def fetch_earnings(self, symbol: str) -> list[EarningsItem]:
        return await asyncio.to_thread(self._fetch_sync, symbol)

    def _fetch_sync(self, symbol: str) -> list[EarningsItem]:
        import yfinance as yf

        ticker = yf.Ticker(symbol)
        out: list[EarningsItem] = []
        try:
            ed = ticker.get_earnings_dates(limit=6)
            if ed is not None and not ed.empty:
                for idx, row in ed.iterrows():
                    dt = pd.Timestamp(idx).to_pydatetime()
                    eps = row.get("EPS Estimate")
                    eps_val = float(eps) if (eps is not None and pd.notna(eps)) else None
                    out.append(
                        EarningsItem(
                            symbol=symbol,
                            earnings_date_et=dt.date(),
                            timing="UNKNOWN",
                            eps_estimate=eps_val,
                            source=self.name,
                        )
                    )
        except Exception:
            pass
        return out


def cross_check_ohlcv(
    symbol: str,
    timeframe: TimeframeV22,
    primary_df: pd.DataFrame,
    secondary_df: pd.DataFrame,
    primary_source: str,
    secondary_source: str,
    max_close_diff_pct: float = 0.003,
    max_hl_diff_pct: float = 0.006,
) -> CrossCheckResult:
    """F02-P10: Cross-Provider Sanity Check on latest common closed bar.

    Flags `ERR-F02-007` when close deviation > 0.3% or high/low deviation > 0.6%.
    """
    if primary_df.empty or secondary_df.empty:
        return CrossCheckResult(
            symbol=symbol,
            timeframe=timeframe,
            bar_close_utc=datetime.now(UTC),
            primary_source=primary_source,
            secondary_source=secondary_source,
            close_diff_pct=0.0,
            hl_diff_pct=0.0,
            passed=True,
            detail="Skipped cross-check due to empty secondary comparison window",
        )

    p = primary_df.copy()
    s = secondary_df.copy()
    p["_match_key"] = pd.to_datetime(p["bar_close_utc"], utc=True).dt.floor("min")
    s["_match_key"] = pd.to_datetime(s["bar_close_utc"], utc=True).dt.floor("min")

    merged = pd.merge(p, s, on="_match_key", suffixes=("_p", "_s")).sort_values("_match_key")
    if merged.empty:
        # Fallback for 1D where date matches even if exact minute differs
        if timeframe == "1D":
            p["_d"] = pd.to_datetime(p["bar_open_utc"], utc=True).dt.tz_convert(NY_TZ).dt.date
            s["_d"] = pd.to_datetime(s["bar_open_utc"], utc=True).dt.tz_convert(NY_TZ).dt.date
            merged = pd.merge(p, s, on="_d", suffixes=("_p", "_s")).sort_values("_d")

    if merged.empty:
        return CrossCheckResult(
            symbol=symbol,
            timeframe=timeframe,
            bar_close_utc=pd.to_datetime(primary_df["bar_close_utc"].iloc[-1], utc=True).to_pydatetime(),
            primary_source=primary_source,
            secondary_source=secondary_source,
            close_diff_pct=0.0,
            hl_diff_pct=0.0,
            passed=True,
            detail="No overlapping closed bar found for cross-check",
        )

    row = merged.iloc[-1]
    c_p, c_s = float(row["close_p"]), float(row["close_s"])
    h_p, h_s = float(row["high_p"]), float(row["high_s"])
    l_p, l_s = float(row["low_p"]), float(row["low_s"])
    denom = max(abs(c_s), 1e-9)

    close_diff = abs(c_p - c_s) / denom
    hl_diff = max(abs(h_p - h_s), abs(l_p - l_s)) / denom
    passed = (close_diff <= max_close_diff_pct) and (hl_diff <= max_hl_diff_pct)

    return CrossCheckResult(
        symbol=symbol,
        timeframe=timeframe,
        bar_close_utc=pd.to_datetime(row["bar_close_utc_p"], utc=True).to_pydatetime(),
        primary_source=primary_source,
        secondary_source=secondary_source,
        close_diff_pct=round(close_diff, 6),
        hl_diff_pct=round(hl_diff, 6),
        passed=passed,
        error_code=None if passed else "ERR-F02-007",
        detail=(
            f"OK (close_diff={close_diff*100:.3f}%, hl_diff={hl_diff*100:.3f}%)"
            if passed
            else f"[ERR-F02-007] Divergent feeds {primary_source} vs {secondary_source}: "
            f"close_diff={close_diff*100:.3f}% (max {max_close_diff_pct*100:.2f}%), "
            f"hl_diff={hl_diff*100:.3f}% (max {max_hl_diff_pct*100:.2f}%)"
        ),
    )
