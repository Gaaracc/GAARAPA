"""Layer 0 Data Standardization & Layer 1A Deterministic Facts Engine (V3.1 M2).

Terminology note (per V3.1 ADR §5.1):
- Layer 1A outputs are **Deterministic Facts** (100% deterministic calculations under
  explicit `data_source`, `session_mode`, `timezone_name`, `contract_symbol`, and
  `roll_policy` metadata — never claimed to be data-source-agnostic absolute truth).
- Explicitly isolates timeframe rules (e.g., 1H first-hour OR never reuses 5min rules),
  distinguishes Gap status (`OPEN` vs `TOUCHED` vs `FILLED`), flags CME quarterly
  futures roll-window abnormal gaps for ES/NQ, and merges same-price horizontal levels
  preserving combined dual-source labels.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal, Optional
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

from src.bpa_engine import compute_atr
from src.chart_protocol import (
    BarRecord,
    ChartLayer,
    SessionMode,
    StandardizedBarWindow,
    compute_closed_bar_data_hash,
    format_bar_id,
)

UTC = timezone.utc
NY_TZ = ZoneInfo("America/New_York")

FACT_RULE_VERSION = "v3.1-m2"
DATA_NORM_VERSION = "v3.1"

_FUTURES_DEFAULTS: dict[str, tuple[str, float]] = {
    "ES": ("ES=F", 0.25),
    "ES=F": ("ES=F", 0.25),
    "NQ": ("NQ=F", 0.25),
    "NQ=F": ("NQ=F", 0.25),
    "MES": ("MES=F", 0.25),
    "MNQ": ("MNQ=F", 0.25),
}


def resolve_symbol_defaults(symbol: str) -> tuple[str, float, bool]:
    """Return `(contract_symbol, tick_size, is_continuous_future)` for a ticker."""
    sym = symbol.strip().upper()
    if sym in _FUTURES_DEFAULTS:
        contract, tick = _FUTURES_DEFAULTS[sym]
        return contract, tick, True
    if sym.endswith("=F"):
        return sym, 0.25, True
    return sym, 0.01, False


def is_cme_quarterly_roll_window(ts_utc: datetime) -> bool:
    """True during CME quarterly equity-index roll week (Mar/Jun/Sep/Dec, days 8..21)."""
    dt_ny = ts_utc.astimezone(NY_TZ)
    return dt_ny.month in (3, 6, 9, 12) and (8 <= dt_ny.day <= 21)


def _extract_utc_timestamps(df: pd.DataFrame) -> pd.Series:
    """Extract normalized UTC timestamps from DataFrame column or DatetimeIndex."""
    if "bar_close_utc" in df.columns:
        ts = pd.to_datetime(df["bar_close_utc"], utc=True)
    elif "timestamp" in df.columns:
        ts = pd.to_datetime(df["timestamp"], utc=True)
    elif isinstance(df.index, pd.DatetimeIndex):
        ts = pd.to_datetime(df.index, utc=True)
    else:
        raise ValueError("DataFrame must have 'bar_close_utc', 'timestamp', or a DatetimeIndex")
    return pd.Series(ts, index=df.index)


def build_standardized_bar_window(
    df: pd.DataFrame,
    *,
    symbol: str,
    timeframe: str,
    session_mode: SessionMode = "RTH",
    data_source: str = "yfinance",
    tick_size: Optional[float] = None,
    now_utc: Optional[datetime] = None,
    max_bars: int = 80,
) -> StandardizedBarWindow:
    """Build a strictly closed, canonically ordered Layer-0 StandardizedBarWindow (`B-(N-1)..B0`)."""
    if df is None or df.empty:
        raise ValueError(f"Cannot build StandardizedBarWindow for empty DataFrame ({symbol} {timeframe})")

    contract_sym, default_tick, is_fut = resolve_symbol_defaults(symbol)
    eff_tick = tick_size if (tick_size is not None and tick_size > 0) else default_tick
    roll_policy = "continuous_unadjusted_roll_warning" if is_fut else "equity_split_adjusted"

    work = df.copy()
    work["_ts_utc"] = _extract_utc_timestamps(work)
    work = work.dropna(subset=["_ts_utc", "open", "high", "low", "close"])
    work = work.sort_values("_ts_utc").drop_duplicates(subset=["_ts_utc"], keep="last")

    # Strict closed-bar enforcement: drop any in-progress bar closing after `now_utc`
    if now_utc is not None:
        cutoff = now_utc.astimezone(UTC) if now_utc.tzinfo is not None else now_utc.replace(tzinfo=UTC)
        work = work[work["_ts_utc"] <= pd.Timestamp(cutoff)]

    if work.empty:
        raise ValueError(f"No closed bars remain for {symbol} {timeframe} as of {now_utc}")

    # Optional RTH session filter for intraday bars (fallback to all bars if synthetic timestamps)
    tf_upper = timeframe.strip().upper()
    if session_mode == "RTH" and tf_upper in ("1H", "15M", "5M", "30M"):
        ny_times = work["_ts_utc"].dt.tz_convert(NY_TZ)
        mins = ny_times.dt.hour * 60 + ny_times.dt.minute
        # RTH bars close between 09:31 ET and 16:05 ET (covers 5m/15m/1H closes)
        rth_mask = (mins >= 9 * 60 + 30) & (mins <= 16 * 60 + 5)
        if int(rth_mask.sum()) >= min(10, len(work)):
            work = work[rth_mask]

    work = work.reset_index(drop=True)
    atr_series = compute_atr(work, 20)
    atr_val = float(atr_series.iloc[-1]) if len(atr_series) else 0.0
    if not np.isfinite(atr_val) or atr_val <= 0.0:
        bar_ranges = (work["high"].astype(float) - work["low"].astype(float)).clip(lower=eff_tick)
        atr_val = max(float(bar_ranges.mean()), eff_tick)

    tail = work.iloc[-max_bars:].reset_index(drop=True)
    n = len(tail)
    records: list[BarRecord] = []
    for i in range(n):
        row = tail.iloc[i]
        ts_py = pd.Timestamp(row["_ts_utc"]).to_pydatetime().astimezone(UTC)
        o_v = float(row["open"])
        h_v = max(float(row["high"]), o_v, float(row["close"]))
        l_v = min(float(row["low"]), o_v, float(row["close"]))
        c_v = float(row["close"])
        records.append(
            BarRecord(
                bar_id=format_bar_id(i - (n - 1)),
                bar_close_utc=ts_py,
                open=o_v,
                high=h_v,
                low=l_v,
                close=c_v,
            )
        )

    data_hash = compute_closed_bar_data_hash(
        symbol=symbol,
        timeframe=tf_upper,
        session_mode=session_mode,
        bars=records,
        data_source=data_source,
        tick_size=eff_tick,
        data_normalization_version=DATA_NORM_VERSION,
    )

    return StandardizedBarWindow(
        symbol=symbol.strip().upper(),
        timeframe=tf_upper,
        session_mode=session_mode,
        timezone_name="America/New_York",
        data_source=data_source,
        contract_symbol=contract_sym,
        roll_policy=roll_policy,
        tick_size=eff_tick,
        data_normalization_version=DATA_NORM_VERSION,
        closed_bar_ts_utc=records[-1].bar_close_utc,
        atr_20=round(atr_val, 6),
        bars=records,
        closed_bar_data_hash=data_hash,
    )


# ---------------------------------------------------------------------------
# Layer 1A: Deterministic Facts Models
# ---------------------------------------------------------------------------


class GapFact(BaseModel):
    """Deterministic gap boundary separating kind and OPEN / TOUCHED / FILLED status."""

    model_config = ConfigDict(extra="forbid")

    gap_id: str
    timeframe: str
    bar_id: str
    gap_kind: Literal["TRAD_OPEN_GAP", "BREAKOUT_GAP", "WICK_GAP"]
    direction: Literal["UP", "DOWN"]
    edge_low: float
    edge_high: float
    status: Literal["OPEN", "TOUCHED", "FILLED"]
    is_roll_window_warning: bool = False


class OpeningRangeFact(BaseModel):
    """Timeframe-isolated Opening Range fact (1H first-hour OR never reuses 5min rules)."""

    model_config = ConfigDict(extra="forbid")

    session_date_ny: str = ""
    timeframe: str
    session_mode: SessionMode
    applicable: bool = False
    high: Optional[float] = None
    low: Optional[float] = None
    bar_ids: list[str] = Field(default_factory=list)
    rule_note: str = ""


class ObjectiveFactsBundle(BaseModel):
    """Layer 1A Deterministic Facts with full provenance & cross-timeframe isolation."""

    model_config = ConfigDict(extra="forbid")

    symbol: str
    timeframe: str
    session_mode: SessionMode = "RTH"
    timezone_name: str = "America/New_York"
    data_source: str = "yfinance"
    contract_symbol: str = ""
    roll_policy: str = "continuous_unadjusted_roll_warning"
    tick_size: float = 0.01
    fact_rule_version: str = FACT_RULE_VERSION
    source_data_hash: str
    as_of_bar_id: str = "B0"
    as_of_close_utc: datetime

    # Prior trading day deterministic OHLC
    prior_session_date_ny: Optional[str] = None
    pdh: Optional[float] = None
    pdl: Optional[float] = None
    pdo: Optional[float] = None
    pdc: Optional[float] = None

    # Current session extremes (strictly from closed bars)
    current_session_date_ny: Optional[str] = None
    session_open: Optional[float] = None
    session_high: Optional[float] = None
    session_low: Optional[float] = None

    # Opening range (timeframe-isolated)
    opening_range: OpeningRangeFact

    # Raw gap facts (explicit OPEN / TOUCHED / FILLED separation)
    gaps: list[GapFact] = Field(default_factory=list)

    # Volatility provenance
    atr_20: float
    atr_timeframe: str
    adr_20: Optional[float] = None
    adr_session_mode: SessionMode = "RTH"
    today_range_pct_of_adr: Optional[float] = None

    is_cme_roll_window: bool = False

    def active_unfilled_gaps(self) -> list[GapFact]:
        """Return OPEN or TOUCHED (not yet completely FILLED) gaps."""
        return [g for g in self.gaps if g.status in ("OPEN", "TOUCHED")]

    def to_prompt_text(self) -> str:
        """Concise Layer-1A deterministic facts text fed directly to AI for citation (no guessing)."""
        lines = [
            f"[Layer 1A 确定性计算事实 | {self.symbol} {self.timeframe} | "
            f"source={self.data_source} | session={self.session_mode} | tz={self.timezone_name} | "
            f"contract={self.contract_symbol or self.symbol} | rule={self.fact_rule_version}]"
        ]
        if self.pdh is not None and self.pdl is not None:
            pd_bits = [f"PDH={self.pdh:.2f}", f"PDL={self.pdl:.2f}"]
            if self.pdo is not None:
                pd_bits.append(f"PDO={self.pdo:.2f}")
            if self.pdc is not None:
                pd_bits.append(f"PDC={self.pdc:.2f}")
            d_tag = f"({self.prior_session_date_ny})" if self.prior_session_date_ny else ""
            lines.append(f"- 昨日 OHLC{d_tag}: " + " / ".join(pd_bits))
        if self.session_high is not None and self.session_low is not None:
            s_open = f"Open={self.session_open:.2f} / " if self.session_open is not None else ""
            adr_note = (
                f" (占 20日ADR[{self.adr_session_mode}]={self.adr_20:.2f} 的 {self.today_range_pct_of_adr * 100:.0f}%)"
                if (self.adr_20 and self.today_range_pct_of_adr is not None)
                else ""
            )
            lines.append(
                f"- 当日已收盘极值({self.current_session_date_ny or 'cur'}): "
                f"{s_open}High={self.session_high:.2f} / Low={self.session_low:.2f}{adr_note}"
            )
        if self.opening_range.applicable and self.opening_range.high is not None and self.opening_range.low is not None:
            lines.append(
                f"- 开盘区间({self.opening_range.rule_note}): "
                f"OR_High={self.opening_range.high:.2f} / OR_Low={self.opening_range.low:.2f}"
            )
        unfilled = self.active_unfilled_gaps()
        if unfilled:
            gap_strs = []
            for g in unfilled[-3:]:
                roll_w = " [⚠CME换月周跳空警示]" if g.is_roll_window_warning else ""
                gap_strs.append(
                    f"{g.gap_id}({g.gap_kind},{g.direction},{g.status}): {g.edge_low:.2f}~{g.edge_high:.2f}{roll_w}"
                )
            lines.append("- 未完全回补缺口: " + " ; ".join(gap_strs))
        lines.append(f"- 波动度: ATR20({self.atr_timeframe})={self.atr_20:.4f}")
        if self.is_cme_roll_window:
            lines.append("- ⚠ 期货换月提示: 当前处于 CME 季月换月窗口，请勿把连续合约换月价差误判为普通突破缺口。")
        return "\n".join(lines)


def _detect_raw_gaps(
    window: StandardizedBarWindow,
    is_continuous_future: bool,
) -> list[GapFact]:
    """Detect TRAD_OPEN_GAP, BREAKOUT_GAP, and WICK_GAP with strict OPEN/TOUCHED/FILLED states."""
    bars = window.bars
    n = len(bars)
    if n < 3:
        return []

    atr = max(float(window.atr_20), window.tick_size or 0.01, 1e-6)
    tf = window.timeframe
    gaps: list[GapFact] = []
    seen_ids: set[str] = set()

    for i in range(1, n):
        prev = bars[i - 1]
        curr = bars[i]
        later = bars[i + 1 :]
        roll_warn_base = is_continuous_future and is_cme_quarterly_roll_window(curr.bar_close_utc)

        # 1. Traditional open gap: no price overlap between prev and curr
        if curr.low > prev.high:
            e_lo, e_hi = prev.high, curr.low
            if later:
                min_after = min(b.low for b in later)
                status: Literal["OPEN", "TOUCHED", "FILLED"] = (
                    "FILLED" if min_after <= e_lo else ("TOUCHED" if min_after < e_hi else "OPEN")
                )
            else:
                status = "OPEN"
            is_roll_w = roll_warn_base and ((e_hi - e_lo) >= 1.5 * atr)
            gid = f"{tf}:TRAD_GAP_{curr.bar_id}"
            if gid not in seen_ids:
                seen_ids.add(gid)
                gaps.append(
                    GapFact(
                        gap_id=gid,
                        timeframe=tf,
                        bar_id=curr.bar_id,
                        gap_kind="TRAD_OPEN_GAP",
                        direction="UP",
                        edge_low=round(e_lo, 4),
                        edge_high=round(e_hi, 4),
                        status=status,
                        is_roll_window_warning=is_roll_w,
                    )
                )
        elif curr.high < prev.low:
            e_lo, e_hi = curr.high, prev.low
            if later:
                max_after = max(b.high for b in later)
                status = "FILLED" if max_after >= e_hi else ("TOUCHED" if max_after > e_lo else "OPEN")
            else:
                status = "OPEN"
            is_roll_w = roll_warn_base and ((e_hi - e_lo) >= 1.5 * atr)
            gid = f"{tf}:TRAD_GAP_{curr.bar_id}"
            if gid not in seen_ids:
                seen_ids.add(gid)
                gaps.append(
                    GapFact(
                        gap_id=gid,
                        timeframe=tf,
                        bar_id=curr.bar_id,
                        gap_kind="TRAD_OPEN_GAP",
                        direction="DOWN",
                        edge_low=round(e_lo, 4),
                        edge_high=round(e_hi, 4),
                        status=status,
                        is_roll_window_warning=is_roll_w,
                    )
                )

        # 2. Micro / Wick / Breakout gap across 3 consecutive bars (bars[i-2] vs bars[i])
        if i >= 2:
            left_b = bars[i - 2]
            mid_b = bars[i - 1]
            mid_body_ratio = abs(mid_b.close - mid_b.open) / max(mid_b.high - mid_b.low, 1e-9)
            if curr.low > left_b.high:
                e_lo, e_hi = left_b.high, curr.low
                if later:
                    min_after = min(b.low for b in later)
                    status = "FILLED" if min_after <= e_lo else ("TOUCHED" if min_after < e_hi else "OPEN")
                else:
                    status = "OPEN"
                g_kind: Literal["BREAKOUT_GAP", "WICK_GAP"] = (
                    "BREAKOUT_GAP"
                    if (mid_body_ratio >= 0.55 and (mid_b.high - mid_b.low) >= 1.2 * atr)
                    else "WICK_GAP"
                )
                gid = f"{tf}:{g_kind}_{mid_b.bar_id}"
                if gid not in seen_ids:
                    seen_ids.add(gid)
                    gaps.append(
                        GapFact(
                            gap_id=gid,
                            timeframe=tf,
                            bar_id=mid_b.bar_id,
                            gap_kind=g_kind,
                            direction="UP",
                            edge_low=round(e_lo, 4),
                            edge_high=round(e_hi, 4),
                            status=status,
                            is_roll_window_warning=False,
                        )
                    )
            elif curr.high < left_b.low:
                e_lo, e_hi = curr.high, left_b.low
                if later:
                    max_after = max(b.high for b in later)
                    status = "FILLED" if max_after >= e_hi else ("TOUCHED" if max_after > e_lo else "OPEN")
                else:
                    status = "OPEN"
                g_kind = (
                    "BREAKOUT_GAP"
                    if (mid_body_ratio >= 0.55 and (mid_b.high - mid_b.low) >= 1.2 * atr)
                    else "WICK_GAP"
                )
                gid = f"{tf}:{g_kind}_{mid_b.bar_id}"
                if gid not in seen_ids:
                    seen_ids.add(gid)
                    gaps.append(
                        GapFact(
                            gap_id=gid,
                            timeframe=tf,
                            bar_id=mid_b.bar_id,
                            gap_kind=g_kind,
                            direction="DOWN",
                            edge_low=round(e_lo, 4),
                            edge_high=round(e_hi, 4),
                            status=status,
                            is_roll_window_warning=False,
                        )
                    )

    # Prioritize active OPEN/TOUCHED gaps plus most recent filled gaps
    active = [g for g in gaps if g.status in ("OPEN", "TOUCHED")]
    filled = [g for g in gaps if g.status == "FILLED"]
    return (active[-6:] + filled[-2:])[-8:]


def compute_objective_facts(
    window: StandardizedBarWindow,
    *,
    df_1d: Optional[pd.DataFrame] = None,
) -> ObjectiveFactsBundle:
    """Compute Layer 1A Deterministic Facts from StandardizedBarWindow + optional 1D history."""
    _, _, is_fut = resolve_symbol_defaults(window.symbol)
    last_bar = window.bars[-1]
    cur_ny_dt = last_bar.bar_close_utc.astimezone(NY_TZ)
    cur_date_str = cur_ny_dt.strftime("%Y-%m-%d")

    # 1. Current session extremes & timeframe-isolated Opening Range
    same_day_bars = [
        b for b in window.bars if b.bar_close_utc.astimezone(NY_TZ).strftime("%Y-%m-%d") == cur_date_str
    ]
    sess_open = round(same_day_bars[0].open, 4) if same_day_bars else None
    sess_high = round(max(b.high for b in same_day_bars), 4) if same_day_bars else None
    sess_low = round(min(b.low for b in same_day_bars), 4) if same_day_bars else None

    if window.timeframe == "1H" and same_day_bars:
        # 1H first-hour OR: first closed bar of current NY trading day (explicitly isolated from 5m rules)
        or_bar = same_day_bars[0]
        opening_range = OpeningRangeFact(
            session_date_ny=cur_date_str,
            timeframe="1H",
            session_mode=window.session_mode,
            applicable=True,
            high=round(or_bar.high, 4),
            low=round(or_bar.low, 4),
            bar_ids=[or_bar.bar_id],
            rule_note=f"1H 首小时开盘区间({window.session_mode}, 独立于5m规则)",
        )
    elif window.timeframe in ("5M", "15M") and same_day_bars:
        or_n = 12 if window.timeframe == "5M" else 4
        or_slice = same_day_bars[:or_n]
        opening_range = OpeningRangeFact(
            session_date_ny=cur_date_str,
            timeframe=window.timeframe,
            session_mode=window.session_mode,
            applicable=True,
            high=round(max(b.high for b in or_slice), 4),
            low=round(min(b.low for b in or_slice), 4),
            bar_ids=[b.bar_id for b in or_slice],
            rule_note=f"{window.timeframe} 开盘前1小时区间({len(or_slice)}根, {window.session_mode})",
        )
    else:
        opening_range = OpeningRangeFact(
            session_date_ny=cur_date_str,
            timeframe=window.timeframe,
            session_mode=window.session_mode,
            applicable=False,
            rule_note=f"{window.timeframe} 周期不适用盘中 OR 规则",
        )

    # 2. Prior trading day OHLC (PDH/PDL/PDO/PDC) & 20-day ADR
    prior_date_str: Optional[str] = None
    pdh = pdl = pdo = pdc = None
    adr_20: Optional[float] = None
    today_pct_adr: Optional[float] = None

    if df_1d is not None and not df_1d.empty:
        d1 = df_1d.copy()
        d1["_ts_utc"] = _extract_utc_timestamps(d1)
        d1 = d1.dropna(subset=["_ts_utc", "open", "high", "low", "close"]).sort_values("_ts_utc")
        d1 = d1[d1["_ts_utc"] <= pd.Timestamp(last_bar.bar_close_utc)]
        d1["_date_ny"] = d1["_ts_utc"].dt.tz_convert(NY_TZ).dt.strftime("%Y-%m-%d")
        prior_rows = d1[d1["_date_ny"] < cur_date_str]
        if prior_rows.empty and len(d1) >= 2:
            prior_rows = d1.iloc[:-1]
        if not prior_rows.empty:
            p_row = prior_rows.iloc[-1]
            prior_date_str = str(p_row["_date_ny"])
            pdh = round(float(p_row["high"]), 4)
            pdl = round(float(p_row["low"]), 4)
            pdo = round(float(p_row["open"]), 4)
            pdc = round(float(p_row["close"]), 4)
        if len(d1) >= 5:
            daily_ranges = (d1["high"].astype(float) - d1["low"].astype(float)).tail(20)
            adr_val = float(daily_ranges.mean())
            if np.isfinite(adr_val) and adr_val > 0:
                adr_20 = round(adr_val, 4)
                if sess_high is not None and sess_low is not None:
                    today_pct_adr = round(max(sess_high - sess_low, 0.0) / adr_val, 4)
    else:
        # Fallback from intraday window's prior NY date bars if df_1d wasn't supplied
        prior_bars = [
            b for b in window.bars if b.bar_close_utc.astimezone(NY_TZ).strftime("%Y-%m-%d") < cur_date_str
        ]
        if prior_bars:
            p_date = prior_bars[-1].bar_close_utc.astimezone(NY_TZ).strftime("%Y-%m-%d")
            day_bars = [
                b for b in prior_bars if b.bar_close_utc.astimezone(NY_TZ).strftime("%Y-%m-%d") == p_date
            ]
            prior_date_str = p_date
            pdh = round(max(b.high for b in day_bars), 4)
            pdl = round(min(b.low for b in day_bars), 4)
            pdo = round(day_bars[0].open, 4)
            pdc = round(day_bars[-1].close, 4)

    gaps = _detect_raw_gaps(window, is_continuous_future=is_fut)
    roll_active = is_fut and is_cme_quarterly_roll_window(last_bar.bar_close_utc)

    return ObjectiveFactsBundle(
        symbol=window.symbol,
        timeframe=window.timeframe,
        session_mode=window.session_mode,
        timezone_name=window.timezone_name,
        data_source=window.data_source,
        contract_symbol=window.contract_symbol,
        roll_policy=window.roll_policy,
        tick_size=window.tick_size or 0.01,
        fact_rule_version=FACT_RULE_VERSION,
        source_data_hash=window.closed_bar_data_hash,
        as_of_bar_id="B0",
        as_of_close_utc=last_bar.bar_close_utc,
        prior_session_date_ny=prior_date_str,
        pdh=pdh,
        pdl=pdl,
        pdo=pdo,
        pdc=pdc,
        current_session_date_ny=cur_date_str,
        session_open=sess_open,
        session_high=sess_high,
        session_low=sess_low,
        opening_range=opening_range,
        gaps=gaps,
        atr_20=window.atr_20,
        atr_timeframe=window.timeframe,
        adr_20=adr_20,
        adr_session_mode=window.session_mode,
        today_range_pct_of_adr=today_pct_adr,
        is_cme_roll_window=roll_active,
    )


# ---------------------------------------------------------------------------
# Layer 4 Helper: Same-Price Semantic Merger & Category-Aware Priority Pruning
# ---------------------------------------------------------------------------


class PriceLevelItem(BaseModel):
    """Unified horizontal price level for Layer-1A / Layer-1B visual layering & merging."""

    model_config = ConfigDict(extra="forbid")

    price: float
    label: str
    layer: ChartLayer
    kind: str
    priority: int = Field(default=1, ge=1, le=3)
    source_labels: list[str] = Field(default_factory=list)


_LAYER_RANK: dict[ChartLayer, int] = {
    "LAYER_1A": 0,
    "LAYER_2_VERIFIED": 1,
    "LAYER_1B": 2,
}


def merge_same_price_levels(
    items: list[PriceLevelItem],
    *,
    atr: float,
    current_price: float,
    tol_atr: float = 0.12,
    max_layer1a: int = 4,
    max_layer1b: int = 3,
) -> list[PriceLevelItem]:
    """Merge co-located horizontal levels preserving dual-source labels + category-aware pruning.

    Guarantees key Layer 1A facts (e.g. PDH/PDL/OR/Gap) are never crowded out by general
    Layer 1B candidates (per V3.1 ADR §5.1 / §7.2).
    """
    if not items:
        return []
    atr_ref = max(float(atr), 1e-6)
    tol = tol_atr * atr_ref

    # Sort deterministically: Layer precedence -> priority -> proximity to current_price
    ordered = sorted(
        items,
        key=lambda x: (_LAYER_RANK[x.layer], x.priority, abs(x.price - current_price) / atr_ref, x.kind),
    )

    merged: list[PriceLevelItem] = []
    for item in ordered:
        hit_idx: Optional[int] = None
        for idx, ex in enumerate(merged):
            if abs(item.price - ex.price) <= tol:
                hit_idx = idx
                break
        if hit_idx is None:
            srcs = list(item.source_labels) if item.source_labels else [item.label]
            merged.append(item.model_copy(update={"source_labels": srcs}))
        else:
            ex = merged[hit_idx]
            combined_srcs = list(dict.fromkeys(ex.source_labels + (item.source_labels or [item.label])))
            # Build concise dual-source display label (e.g., "主要压力 430.50 + 区间上沿")
            parts = item.label.rsplit(" ", 1)
            if len(parts) == 2 and parts[1].replace(".", "", 1).replace("-", "", 1).isdigit():
                short_new = parts[0]
            else:
                short_new = item.label.split(" ")[0] if len(item.label) > 12 else item.label
            if ex.label.startswith("1D ") and short_new.startswith("1D "):
                short_new = short_new[3:]
            if short_new not in ex.label:
                new_lbl = f"{ex.label} + {short_new}"
            else:
                new_lbl = ex.label
            merged[hit_idx] = ex.model_copy(
                update={
                    "label": new_lbl,
                    "source_labels": combined_srcs,
                    "priority": min(ex.priority, item.priority),
                }
            )

    # Category-aware quota pruning (never drop key Layer 1A facts for Layer 1B candidates)
    l1a = [m for m in merged if m.layer == "LAYER_1A"][:max_layer1a]
    l2v = [m for m in merged if m.layer == "LAYER_2_VERIFIED"]
    l1b = [m for m in merged if m.layer == "LAYER_1B"][:max_layer1b]
    return l1a + l2v + l1b
