"""F02-P06/P07/P09: Local Parquet OHLCV Store with Zero Look-Ahead Guard, Gap & Split-Jump Detection.

All cached OHLCV Parquet files are stored under E:/WORK/PriceAction/data/candles/{symbol}/{tf}.parquet
using atomic temp-file + `os.replace` writes.
"""

from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd

from src.market.calendar import compute_bar_close_utc, expected_1h_bar_schedule_utc, is_trading_day, NY_TZ
from src.market.models import MarketDataError, TimeframeV22

logger = logging.getLogger(__name__)

UTC = timezone.utc

REQUIRED_COLUMNS: tuple[str, ...] = (
    "bar_open_utc",
    "bar_close_utc",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "adj_factor",
)


def safe_symbol_dirname(symbol: str) -> str:
    """Map symbols like `^VIX` or `BRK.B` to Windows-safe folder names."""
    clean = symbol.strip().upper()
    if clean.startswith("^"):
        return f"IDX_{clean[1:]}"
    return clean.replace("/", "_").replace(":", "_")


def filter_closed_and_validate_ohlcv(
    df: pd.DataFrame,
    now_utc: datetime,
    timeframe: TimeframeV22,
    allow_zero_volume: bool = False,
) -> tuple[pd.DataFrame, int]:
    """Enforce zero look-ahead (`bar_close_utc <= now_utc`) and physical OHLC validity (F02-P06).

    Returns `(clean_df, dropped_invalid_count)`.
    """
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=UTC)
    if df is None or df.empty:
        return pd.DataFrame(columns=list(REQUIRED_COLUMNS)), 0

    work = df.copy()
    if "bar_open_utc" not in work.columns:
        work = work.reset_index()
        first_col = work.columns[0]
        work = work.rename(columns={first_col: "bar_open_utc"})

    work["bar_open_utc"] = pd.to_datetime(work["bar_open_utc"], utc=True)
    if "bar_close_utc" not in work.columns or work["bar_close_utc"].isna().any():
        work["bar_close_utc"] = [
            compute_bar_close_utc(ts.to_pydatetime(), timeframe) for ts in work["bar_open_utc"]
        ]
    else:
        work["bar_close_utc"] = pd.to_datetime(work["bar_close_utc"], utc=True)

    if "adj_factor" not in work.columns:
        work["adj_factor"] = 1.0

    for col in ("open", "high", "low", "close", "volume", "adj_factor"):
        work[col] = pd.to_numeric(work[col], errors="coerce").astype("float64")

    # 1. Zero look-ahead bias: strictly cut forming tail bars
    work = work[work["bar_close_utc"] <= pd.Timestamp(now_utc)].copy()
    if work.empty:
        return pd.DataFrame(columns=list(REQUIRED_COLUMNS)), 0

    # 2. Physical OHLC validity checks (ERR-F02-003)
    finite_mask = np.isfinite(work[["open", "high", "low", "close", "volume"]].to_numpy()).all(axis=1)
    pos_mask = (work["open"] > 0) & (work["high"] > 0) & (work["low"] > 0) & (work["close"] > 0)
    vol_mask = (work["volume"] >= 0) if allow_zero_volume else (work["volume"] >= 0)
    oc_max = np.maximum(work["open"], work["close"])
    oc_min = np.minimum(work["open"], work["close"])
    geom_mask = (work["high"] >= oc_max - 1e-9) & (work["low"] <= oc_min + 1e-9) & (work["high"] >= work["low"])

    valid_mask = finite_mask & pos_mask & vol_mask & geom_mask
    dropped_invalid = int((~valid_mask).sum())
    if dropped_invalid > 0:
        logger.error(
            "Dropped %d physically invalid OHLCV rows (timeframe=%s)",
            dropped_invalid,
            timeframe,
            extra={"service": "parquet_store", "err_code": "ERR-F02-003"},
        )

    clean = work.loc[valid_mask, list(REQUIRED_COLUMNS)].copy()
    clean = clean.drop_duplicates(subset=["bar_open_utc"], keep="last")
    clean = clean.sort_values("bar_open_utc").reset_index(drop=True)
    return clean, dropped_invalid


def detect_split_adjustment_jump(
    existing_df: pd.DataFrame,
    incoming_df: pd.DataFrame,
    threshold: float = 0.005,
    overlap_bars: int = 3,
) -> tuple[bool, float]:
    """Detect corporate split / special dividend retroactive adjustment jump > 0.5% (F02-P07)."""
    if existing_df.empty or incoming_df.empty:
        return False, 0.0
    merged = pd.merge(
        existing_df[["bar_open_utc", "close"]],
        incoming_df[["bar_open_utc", "close"]],
        on="bar_open_utc",
        suffixes=("_old", "_new"),
    ).sort_values("bar_open_utc")
    if merged.empty:
        return False, 0.0
    sample = merged.tail(overlap_bars)
    rel_diff = ((sample["close_new"] - sample["close_old"]).abs() / sample["close_old"].abs().clip(lower=1e-9))
    max_diff = float(rel_diff.max())
    return max_diff > threshold, max_diff


def detect_missing_rth_bars(
    df: pd.DataFrame,
    timeframe: TimeframeV22,
    lookback_days: int = 10,
) -> list[datetime]:
    """Detect missing RTH bars inside recent trading days (ignores holidays/weekends)."""
    if df.empty or timeframe == "1W" or len(df) < 2:
        return []
    actual_opens = set(pd.to_datetime(df["bar_open_utc"], utc=True).dt.to_pydatetime())
    end_ts = max(actual_opens)
    start_ts = max(min(actual_opens), end_ts - timedelta(days=lookback_days))
    start_et = start_ts.astimezone(NY_TZ).date()
    end_et = end_ts.astimezone(NY_TZ).date()

    missing: list[datetime] = []
    cur = start_et
    while cur <= end_et:
        if is_trading_day(cur):
            if timeframe == "1H":
                for open_utc, _ in expected_1h_bar_schedule_utc(cur):
                    if start_ts <= open_utc <= end_ts and open_utc not in actual_opens:
                        missing.append(open_utc)
            elif timeframe == "1D":
                has_day = any(ts.astimezone(NY_TZ).date() == cur for ts in actual_opens)
                if not has_day:
                    missing.append(datetime(cur.year, cur.month, cur.day, tzinfo=NY_TZ).astimezone(UTC))
        cur += timedelta(days=1)
    return missing


class ParquetCandleStore:
    """Atomic local Parquet OHLCV store rooted at `{data_dir}/candles`."""

    def __init__(self, data_dir: Path | str):
        self.candles_root = Path(data_dir) / "candles"
        self.candles_root.mkdir(parents=True, exist_ok=True)

    def path_for(self, symbol: str, timeframe: TimeframeV22) -> Path:
        sym_dir = self.candles_root / safe_symbol_dirname(symbol)
        return sym_dir / f"{timeframe}.parquet"

    def load(self, symbol: str, timeframe: TimeframeV22) -> pd.DataFrame:
        path = self.path_for(symbol, timeframe)
        if not path.exists():
            return pd.DataFrame(columns=list(REQUIRED_COLUMNS))
        try:
            df = pd.read_parquet(path)
            for col in ("bar_open_utc", "bar_close_utc"):
                if col in df.columns:
                    df[col] = pd.to_datetime(df[col], utc=True)
            return df.sort_values("bar_open_utc").reset_index(drop=True)
        except Exception as exc:
            corrupt_path = path.with_suffix(".parquet.corrupt")
            try:
                os.replace(path, corrupt_path)
            except OSError:
                pass
            raise MarketDataError(
                "ERR-F02-006",
                f"Corrupted Parquet for {symbol} {timeframe}, moved to {corrupt_path}: {exc}",
            ) from exc

    def save_atomic(self, symbol: str, timeframe: TimeframeV22, df: pd.DataFrame) -> Path:
        path = self.path_for(symbol, timeframe)
        path.parent.mkdir(parents=True, exist_ok=True)
        out = df[list(REQUIRED_COLUMNS)].copy()
        out = out.drop_duplicates(subset=["bar_open_utc"], keep="last").sort_values("bar_open_utc").reset_index(drop=True)

        tmp_path = path.with_name(f"{timeframe}.parquet.tmp.{os.getpid()}")
        out.to_parquet(tmp_path, engine="pyarrow", compression="snappy", index=False)
        os.replace(tmp_path, path)
        return path

    def upsert(
        self,
        symbol: str,
        timeframe: TimeframeV22,
        incoming_df: pd.DataFrame,
        now_utc: datetime,
        allow_zero_volume: bool = False,
    ) -> tuple[pd.DataFrame, int, bool]:
        """Validate incoming bars, check split-jump, merge with existing, and atomically persist.

        Returns `(merged_df, added_count, split_jump_detected)`.
        """
        clean_inc, _ = filter_closed_and_validate_ohlcv(
            incoming_df, now_utc=now_utc, timeframe=timeframe, allow_zero_volume=allow_zero_volume
        )
        try:
            existing = self.load(symbol, timeframe)
        except MarketDataError:
            existing = pd.DataFrame(columns=list(REQUIRED_COLUMNS))

        if clean_inc.empty:
            return existing, 0, False

        split_jump, _ = detect_split_adjustment_jump(existing, clean_inc)
        if existing.empty:
            merged = clean_inc
            added = len(clean_inc)
        else:
            prev_len = len(existing)
            merged = pd.concat([existing, clean_inc], ignore_index=True)
            merged = (
                merged.drop_duplicates(subset=["bar_open_utc"], keep="last")
                .sort_values("bar_open_utc")
                .reset_index(drop=True)
            )
            added = max(0, len(merged) - prev_len)

        self.save_atomic(symbol, timeframe, merged)
        return merged, added, split_jump
