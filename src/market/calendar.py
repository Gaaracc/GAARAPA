"""F02-P01: US Equity (NYSE/NASDAQ) Trading Calendar, DST, Half-Days & RTH Bar Boundaries.

Pure-Python deterministic calendar supporting arbitrary years with exact
America/New_York EDT/EST transitions, NYSE holidays, 13:00 ET half-days,
exact 1H (7 RTH bars / 4 half-day bars) close timestamps, and trading-day
`days_to_earnings` calculation.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from functools import lru_cache
from typing import Iterable, Literal, Optional
from zoneinfo import ZoneInfo

from src.market.models import MarketSessionInfo, TimeframeV22

NY_TZ = ZoneInfo("America/New_York")
UTC = timezone.utc

# Standard NYSE RTH 1H bar open times (ET): 7 bars on full days, 4 on half days
RTH_1H_OPENS_FULL: tuple[time, ...] = (
    time(9, 30),
    time(10, 30),
    time(11, 30),
    time(12, 30),
    time(13, 30),
    time(14, 30),
    time(15, 30),
)
RTH_1H_CLOSES_FULL: tuple[time, ...] = (
    time(10, 30),
    time(11, 30),
    time(12, 30),
    time(13, 30),
    time(14, 30),
    time(15, 30),
    time(16, 0),
)
RTH_1H_OPENS_HALF: tuple[time, ...] = RTH_1H_OPENS_FULL[:4]
RTH_1H_CLOSES_HALF: tuple[time, ...] = (
    time(10, 30),
    time(11, 30),
    time(12, 30),
    time(13, 0),
)


def _observed_fixed_holiday(d: date) -> date:
    """NYSE weekend observation rule: Sat -> Fri, Sun -> Mon."""
    if d.weekday() == 5:
        return d - timedelta(days=1)
    if d.weekday() == 6:
        return d + timedelta(days=1)
    return d


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    first = date(year, month, 1)
    offset = (weekday - first.weekday()) % 7
    return first + timedelta(days=offset + 7 * (n - 1))


def _last_weekday(year: int, month: int, weekday: int) -> date:
    if month == 12:
        last = date(year, 12, 31)
    else:
        last = date(year, month + 1, 1) - timedelta(days=1)
    offset = (last.weekday() - weekday) % 7
    return last - timedelta(days=offset)


def _easter_sunday(year: int) -> date:
    """Anonymous Gregorian algorithm for Easter Sunday (to derive Good Friday)."""
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = ((h + l - 7 * m + 114) % 31) + 1
    return date(year, month, day)


@lru_cache(maxsize=32)
def nyse_holidays(year: int) -> frozenset[date]:
    """Return full-day NYSE market closures for `year`."""
    holidays: set[date] = set()

    # New Year's Day (if Jan 1 is Saturday, observed on Dec 31 of prior year -> handled there)
    nyd = date(year, 1, 1)
    if nyd.weekday() == 6:
        holidays.add(date(year, 1, 2))
    elif nyd.weekday() < 5:
        holidays.add(nyd)
    # Check if next year's Jan 1 is Saturday -> Dec 31 of current year is observed closure
    if date(year + 1, 1, 1).weekday() == 5:
        holidays.add(date(year, 12, 31))

    holidays.add(_nth_weekday(year, 1, 0, 3))                  # MLK Jr. Day
    holidays.add(_nth_weekday(year, 2, 0, 3))                  # Presidents' Day
    holidays.add(_easter_sunday(year) - timedelta(days=2))     # Good Friday
    holidays.add(_last_weekday(year, 5, 0))                    # Memorial Day
    if year >= 2022:
        holidays.add(_observed_fixed_holiday(date(year, 6, 19)))  # Juneteenth
    holidays.add(_observed_fixed_holiday(date(year, 7, 4)))    # Independence Day
    holidays.add(_nth_weekday(year, 9, 0, 1))                  # Labor Day
    holidays.add(_nth_weekday(year, 11, 3, 4))                 # Thanksgiving Day
    holidays.add(_observed_fixed_holiday(date(year, 12, 25)))  # Christmas Day

    # Special one-off historical NYSE closures
    if year == 2025:
        holidays.add(date(2025, 1, 9))  # National Day of Mourning (Jimmy Carter)

    return frozenset(holidays)


@lru_cache(maxsize=32)
def nyse_half_days(year: int) -> frozenset[date]:
    """Return NYSE 13:00 ET early-close half-days for `year`."""
    holidays = nyse_holidays(year)
    halfs: set[date] = set()

    # Day before Independence Day (July 3) if weekday and not itself holiday
    jul3 = date(year, 7, 3)
    if jul3.weekday() < 5 and jul3 not in holidays:
        halfs.add(jul3)

    # Black Friday (day after Thanksgiving)
    thanksgiving = _nth_weekday(year, 11, 3, 4)
    black_friday = thanksgiving + timedelta(days=1)
    if black_friday.weekday() < 5 and black_friday not in holidays:
        halfs.add(black_friday)

    # Christmas Eve (Dec 24) if weekday and not holiday
    dec24 = date(year, 12, 24)
    if dec24.weekday() < 5 and dec24 not in holidays:
        halfs.add(dec24)

    return frozenset(halfs)


def is_trading_day(d: date) -> bool:
    return d.weekday() < 5 and d not in nyse_holidays(d.year)


def is_half_day(d: date) -> bool:
    return is_trading_day(d) and d in nyse_half_days(d.year)


def rth_open_close_utc(d: date) -> tuple[datetime, datetime]:
    """Return exact (open_utc, close_utc) for a valid NYSE trading day."""
    open_et = datetime.combine(d, time(9, 30), tzinfo=NY_TZ)
    close_t = time(13, 0) if is_half_day(d) else time(16, 0)
    close_et = datetime.combine(d, close_t, tzinfo=NY_TZ)
    return open_et.astimezone(UTC), close_et.astimezone(UTC)


def get_market_session(now_utc: datetime) -> MarketSessionInfo:
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=UTC)
    now_et = now_utc.astimezone(NY_TZ)
    d = now_et.date()
    trading = is_trading_day(d)
    half = is_half_day(d)
    if not trading:
        return MarketSessionInfo(
            now_et=now_et,
            trade_date_et=d,
            is_trading_day=False,
            is_half_day=False,
            is_rth_open=False,
            session_label="CLOSED",
        )
    open_utc, close_utc = rth_open_close_utc(d)
    t = now_et.time()
    close_t = time(13, 0) if half else time(16, 0)
    if time(9, 30) <= t < close_t:
        label: Literal["US_PREMARKET", "US_REGULAR", "US_AFTERHOURS", "CLOSED"] = "US_REGULAR"
        is_open = True
    elif time(4, 0) <= t < time(9, 30):
        label = "US_PREMARKET"
        is_open = False
    elif close_t <= t < time(20, 0):
        label = "US_AFTERHOURS"
        is_open = False
    else:
        label = "CLOSED"
        is_open = False

    return MarketSessionInfo(
        now_et=now_et,
        trade_date_et=d,
        is_trading_day=True,
        is_half_day=half,
        is_rth_open=is_open,
        rth_open_utc=open_utc,
        rth_close_utc=close_utc,
        session_label=label,
    )


def expected_1h_bar_schedule_utc(d: date) -> list[tuple[datetime, datetime]]:
    """Return list of (bar_open_utc, bar_close_utc) for all RTH 1H bars on date `d`."""
    if not is_trading_day(d):
        return []
    opens = RTH_1H_OPENS_HALF if is_half_day(d) else RTH_1H_OPENS_FULL
    closes = RTH_1H_CLOSES_HALF if is_half_day(d) else RTH_1H_CLOSES_FULL
    return [
        (
            datetime.combine(d, o, tzinfo=NY_TZ).astimezone(UTC),
            datetime.combine(d, c, tzinfo=NY_TZ).astimezone(UTC),
        )
        for o, c in zip(opens, closes)
    ]


def compute_bar_close_utc(bar_open_utc: datetime, timeframe: TimeframeV22) -> datetime:
    """Deterministically map a bar's UTC open timestamp to its exact RTH close UTC timestamp."""
    if bar_open_utc.tzinfo is None:
        bar_open_utc = bar_open_utc.replace(tzinfo=UTC)
    open_et = bar_open_utc.astimezone(NY_TZ)
    d = open_et.date()

    if timeframe == "1H":
        close_t_day = time(13, 0) if is_half_day(d) else time(16, 0)
        day_close_et = datetime.combine(d, close_t_day, tzinfo=NY_TZ)
        # Standard 60m bar capped at RTH close (e.g., 15:30 -> 16:00 ET, or 12:30 -> 13:00 on half day)
        tentative = (bar_open_utc + timedelta(hours=1)).astimezone(NY_TZ)
        close_et = min(tentative, day_close_et)
        if close_et <= open_et:
            close_et = tentative
        return close_et.astimezone(UTC)

    if timeframe == "1D":
        close_t = time(13, 0) if is_half_day(d) else time(16, 0)
        return datetime.combine(d, close_t, tzinfo=NY_TZ).astimezone(UTC)

    # 1W: closes at the last trading day of that ISO week (Mon..Fri)
    monday = d - timedelta(days=d.weekday())
    friday = monday + timedelta(days=4)
    cur = friday
    while cur >= monday and not is_trading_day(cur):
        cur -= timedelta(days=1)
    if cur < monday:
        cur = friday
    close_t = time(13, 0) if is_half_day(cur) else time(16, 0)
    return datetime.combine(cur, close_t, tzinfo=NY_TZ).astimezone(UTC)


def trading_days_between(start_et: date, end_et: date) -> int:
    """Count signed NYSE trading days from `start_et` to `end_et` (exclusive of start, inclusive of end).

    Example: Fri -> next Wed (no holidays) = +3 trading days (Mon, Tue, Wed).
    """
    if start_et == end_et:
        return 0
    step = 1 if end_et > start_et else -1
    cur = start_et
    count = 0
    while cur != end_et:
        cur += timedelta(days=step)
        if is_trading_day(cur):
            count += step
    return count


def compute_days_to_earnings(
    today_et: date,
    earnings_dates: Iterable[date],
    recent_past_window: int = 2,
) -> Optional[int]:
    """Compute exact NYSE trading-day countdown to nearest relevant earnings date (F02-P08).

    - Future earnings `D > today`: positive trading day count (`+1`, `+3`, ...).
    - Today `D == today`: `0`.
    - Just-passed earnings within `recent_past_window` trading days (e.g. yesterday = `-1`):
      returned as negative integer so `STK-NEV-001` (`-1 <= d <= 3`) catches post-earnings gap risk.
    """
    dates = sorted(set(earnings_dates))
    if not dates:
        return None

    # Check exact today or recent past within window first if no closer future date exists
    past_recent: list[int] = []
    future: list[int] = []
    for d in dates:
        diff = trading_days_between(today_et, d)
        if diff == 0:
            return 0
        if diff > 0:
            future.append(diff)
        elif -recent_past_window <= diff < 0:
            past_recent.append(diff)

    if past_recent:
        # e.g. yesterday (-1) takes precedence over 60 days in future for STK-NEV-001 protection
        return max(past_recent)
    if future:
        return min(future)
    return None
