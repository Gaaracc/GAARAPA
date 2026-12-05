"""Strong-typed models for F02 US Equity Market Data & Earnings Calendar."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field

TimeframeV22 = Literal["1W", "1D", "1H"]


class MarketSessionInfo(BaseModel):
    now_et: datetime
    trade_date_et: date
    is_trading_day: bool
    is_half_day: bool
    is_rth_open: bool
    rth_open_utc: Optional[datetime] = None
    rth_close_utc: Optional[datetime] = None
    session_label: Literal["US_PREMARKET", "US_REGULAR", "US_AFTERHOURS", "CLOSED"]


class EarningsItem(BaseModel):
    symbol: str
    earnings_date_et: date
    timing: Literal["BMO", "AMC", "TNS", "UNKNOWN"] = "UNKNOWN"
    eps_estimate: Optional[float] = None
    source: str = "finnhub"


class CrossCheckResult(BaseModel):
    symbol: str
    timeframe: TimeframeV22
    bar_close_utc: datetime
    primary_source: str
    secondary_source: str
    close_diff_pct: float
    hl_diff_pct: float
    passed: bool
    error_code: Optional[str] = None
    detail: str = ""


class SymbolSyncResult(BaseModel):
    symbol: str
    timeframe: TimeframeV22
    provider_used: str
    bars_total: int = 0
    bars_added: int = 0
    latest_close_utc: Optional[datetime] = None
    split_resync_triggered: bool = False
    gap_backfilled: bool = False
    cross_check: Optional[CrossCheckResult] = None
    data_health: Literal["HEALTHY", "STALE", "ERROR"] = "HEALTHY"
    error_code: Optional[str] = None
    error_message: Optional[str] = None


class MarketDataError(RuntimeError):
    """Typed F02 error carrying explicit ERR-F02-nnn code."""

    def __init__(self, error_code: str, message: str):
        super().__init__(f"[{error_code}] {message}")
        self.error_code = error_code
