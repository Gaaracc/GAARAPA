"""Layer 1: Deterministic Al Brooks Price Action (BPA) math & geometry engine.

All algorithms are strictly causal (zero look-ahead bias) and designed for wide
time spans (from 5-bar micro setups to 180-bar channels, double tops/bottoms,
wedges, and Head & Shoulders / Major Trend Reversals).
"""

from __future__ import annotations

import math
from typing import Literal, Optional

import numpy as np
import pandas as pd

from src.schemas import (
    AlwaysInBias,
    BarFeature,
    BPAStructureSnapshot,
    CandidatePattern,
    ChannelFit,
    GapClassification,
    HTFAnchors,
    MarketCycle,
    MarketSegment,
    MeasuredMoveLevel,
    OpenGapAnchor,
    StructuralLine,
    SwingPoint,
)


class BPAEngineError(RuntimeError):
    """Structured Layer-1 engine error carrying SPEC error codes (ERR-F03-001/002)."""

    def __init__(self, error_code: str, message: str):
        super().__init__(f"[{error_code}] {message}")
        self.error_code = error_code
        self.message = message


def compute_atr(df: pd.DataFrame, period: int = 20) -> pd.Series:
    """Wilder-style / EMA ATR(20) aligned with Al Brooks' 20-bar reference."""
    high = df["high"].astype(float)
    low = df["low"].astype(float)
    prev_close = df["close"].astype(float).shift(1)
    tr = pd.concat(
        [
            (high - low).abs(),
            (high - prev_close).abs(),
            (low - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    return tr.ewm(alpha=1.0 / period, adjust=False).mean().bfill()


def compute_ema(series: pd.Series, period: int = 20) -> pd.Series:
    return series.astype(float).ewm(span=period, adjust=False).mean()


def bar_overlap_ratio(h1: float, l1: float, h2: float, l2: float) -> float:
    """Fraction of bar2's range overlapping bar1's range (in [0, 1])."""
    r2 = max(h2 - l2, 1e-12)
    inter = max(0.0, min(h1, h2) - max(l1, l2))
    return float(min(1.0, inter / r2))


def detect_causal_swings(
    df: pd.DataFrame,
    atr: pd.Series,
    atr_mult: float,
    scale: Literal["MESO", "MACRO"],
) -> list[SwingPoint]:
    """Strictly causal ATR-adaptive ZigZag swing extractor (zero look-ahead).

    A swing HIGH at index `cand_idx` is only emitted once a subsequent bar `t`
    retraces downward by at least `atr_mult * atr[t]`. Because confirmation only
    uses bars <= t, this works across arbitrary horizontal spans without peeking
    into the future.
    """
    n = len(df)
    if n < 5:
        return []

    highs = df["high"].to_numpy(dtype=float)
    lows = df["low"].to_numpy(dtype=float)
    atrs = atr.to_numpy(dtype=float)

    swings: list[SwingPoint] = []
    # 1 = searching for next swing high (uptrend leg), -1 = searching for next swing low
    direction = 0
    extreme_idx = 0
    extreme_high = highs[0]
    extreme_low = lows[0]
    high_idx = 0
    low_idx = 0
    h_count = 0
    l_count = 0
    prefix = "M_" if scale == "MACRO" else ""

    for i in range(1, n):
        thresh = max(atr_mult * float(atrs[i]), 1e-9)

        if direction == 0:
            if highs[i] > extreme_high:
                extreme_high = highs[i]
                high_idx = i
            if lows[i] < extreme_low:
                extreme_low = lows[i]
                low_idx = i

            if extreme_high - lows[i] >= thresh and high_idx < i:
                h_count += 1
                swings.append(
                    SwingPoint(
                        bar_idx=high_idx,
                        confirm_idx=i,
                        kind="HIGH",
                        price=float(extreme_high),
                        scale=scale,
                        label=f"{prefix}H{h_count}",
                    )
                )
                direction = -1
                extreme_idx = i
                extreme_low = lows[i]
            elif highs[i] - extreme_low >= thresh and low_idx < i:
                l_count += 1
                swings.append(
                    SwingPoint(
                        bar_idx=low_idx,
                        confirm_idx=i,
                        kind="LOW",
                        price=float(extreme_low),
                        scale=scale,
                        label=f"{prefix}L{l_count}",
                    )
                )
                direction = 1
                extreme_idx = i
                extreme_high = highs[i]

        elif direction == 1:
            if highs[i] >= extreme_high:
                extreme_high = highs[i]
                extreme_idx = i
            elif extreme_high - lows[i] >= thresh:
                h_count += 1
                swings.append(
                    SwingPoint(
                        bar_idx=extreme_idx,
                        confirm_idx=i,
                        kind="HIGH",
                        price=float(extreme_high),
                        scale=scale,
                        label=f"{prefix}H{h_count}",
                    )
                )
                direction = -1
                extreme_idx = i
                extreme_low = lows[i]

        else:  # direction == -1
            if lows[i] <= extreme_low:
                extreme_low = lows[i]
                extreme_idx = i
            elif highs[i] - extreme_low >= thresh:
                l_count += 1
                swings.append(
                    SwingPoint(
                        bar_idx=extreme_idx,
                        confirm_idx=i,
                        kind="LOW",
                        price=float(extreme_low),
                        scale=scale,
                        label=f"{prefix}L{l_count}",
                    )
                )
                direction = 1
                extreme_idx = i
                extreme_high = highs[i]

    return swings


def _robust_slope(x: np.ndarray, y: np.ndarray) -> float:
    """Theil-Sen median pairwise slope: robust against single-bar spike outliers."""
    m = len(x)
    if m < 2:
        return 0.0
    slopes: list[float] = []
    # Subsample deterministically if window is huge
    step = max(1, m // 40)
    xs = x[::step]
    ys = y[::step]
    k = len(xs)
    for i in range(k):
        for j in range(i + 1, k):
            dx = xs[j] - xs[i]
            if dx != 0:
                slopes.append((ys[j] - ys[i]) / dx)
    return float(np.median(slopes)) if slopes else 0.0


def fit_channel_window(
    df: pd.DataFrame,
    atr: pd.Series,
    ema20: pd.Series,
    window_bars: int,
) -> ChannelFit:
    """Fit parallel channel boundaries and classify Al Brooks market cycle."""
    n = len(df)
    w = min(window_bars, n)
    start_idx = n - w
    end_idx = n - 1
    sub = df.iloc[start_idx:]
    sub_ema = ema20.iloc[start_idx:]
    atr_ref = max(float(atr.iloc[-1]), 1e-9)

    x = np.arange(w, dtype=float)
    closes = sub["close"].to_numpy(dtype=float)
    highs = sub["high"].to_numpy(dtype=float)
    lows = sub["low"].to_numpy(dtype=float)
    opens = sub["open"].to_numpy(dtype=float)

    slope = _robust_slope(x, closes)
    norm_slope = slope / atr_ref

    # Parallel upper / lower envelopes at 92nd / 8th residual percentiles
    res_high = highs - slope * x
    res_low = lows - slope * x
    upper_intercept = float(np.percentile(res_high, 92))
    lower_intercept = float(np.percentile(res_low, 8))

    upper_line = slope * x + upper_intercept
    lower_line = slope * x + lower_intercept
    width_in_atr = float(max(upper_intercept - lower_intercept, 0.0) / atr_ref)

    touch_tol = 0.35 * atr_ref
    upper_touches = int(np.sum(np.abs(highs - upper_line) <= touch_tol))
    lower_touches = int(np.sum(np.abs(lows - lower_line) <= touch_tol))

    overlaps = [
        bar_overlap_ratio(highs[i - 1], lows[i - 1], highs[i], lows[i])
        for i in range(1, w)
    ]
    avg_overlap = float(np.mean(overlaps)) if overlaps else 0.0

    # Estimate counter-trend pullback depth ratio relative to total net progress
    net_move = abs(closes[-1] - closes[0])
    total_range = max(float(highs.max() - lows.min()), 1e-9)
    # Directional efficiency: 1.0 = straight line, 0.0 = pure chop
    efficiency = net_move / total_range

    # Max counter-trend excursion inside window
    if slope >= 0:
        running_peak = np.maximum.accumulate(highs)
        max_pb = float(np.max(running_peak - lows))
    else:
        running_trough = np.minimum.accumulate(lows)
        max_pb = float(np.max(highs - running_trough))
    pullback_depth = float(min(1.0, max_pb / total_range))

    ema_side_ratio = float(np.mean(closes > sub_ema.to_numpy(dtype=float)))

    # Check recent 4-bar breakout spike energy
    recent_k = min(4, w)
    recent_bodies = np.abs(closes[-recent_k:] - opens[-recent_k:])
    recent_ranges = np.maximum(highs[-recent_k:] - lows[-recent_k:], 1e-9)
    recent_body_ratios = recent_bodies / recent_ranges
    recent_signs = np.sign(closes[-recent_k:] - opens[-recent_k:])
    recent_overlaps = [
        bar_overlap_ratio(highs[i - 1], lows[i - 1], highs[i], lows[i])
        for i in range(w - recent_k + 1, w)
    ]
    recent_avg_overlap = float(np.mean(recent_overlaps)) if recent_overlaps else 1.0
    recent_net_atr = (closes[-1] - opens[-recent_k]) / atr_ref

    is_bull_spike = (
        recent_net_atr >= 2.6
        and np.sum(recent_signs > 0) >= recent_k - 1
        and float(np.mean(recent_body_ratios)) >= 0.58
        and recent_avg_overlap <= 0.42
    )
    is_bear_spike = (
        recent_net_atr <= -2.6
        and np.sum(recent_signs < 0) >= recent_k - 1
        and float(np.mean(recent_body_ratios)) >= 0.58
        and recent_avg_overlap <= 0.42
    )

    # Classify Al Brooks Market Cycle (with CODE-12-01 binary safety default on uncertain Tight vs Broad)
    channel_type_uncertain = False
    if is_bull_spike:
        cycle: MarketCycle = "SPIKE_BULL"
    elif is_bear_spike:
        cycle = "SPIKE_BEAR"
    elif (
        abs(norm_slope) < 0.045
        or (efficiency < 0.28 and pullback_depth > 0.62)
        or (pullback_depth >= 0.78 and efficiency < 0.48)
    ):
        cycle = "TRADING_RANGE"
    elif norm_slope > 0:
        if (
            norm_slope >= 0.09
            and pullback_depth <= 0.36
            and ema_side_ratio >= 0.72
            and width_in_atr <= 4.5
        ):
            cycle = "TIGHT_BULL_CHANNEL"
        elif (
            norm_slope >= 0.07
            and 0.28 <= pullback_depth <= 0.42
            and ema_side_ratio >= 0.72
            and width_in_atr <= 5.2
        ):
            # CODE-12-01 / CODE-16-04: Gray zone between Tight and Broad -> force TIGHT_CHANNEL
            channel_type_uncertain = True
            cycle = "TIGHT_BULL_CHANNEL"
        else:
            cycle = "BROAD_BULL_CHANNEL"
    else:
        if (
            norm_slope <= -0.09
            and pullback_depth <= 0.36
            and ema_side_ratio <= 0.28
            and width_in_atr <= 4.5
        ):
            cycle = "TIGHT_BEAR_CHANNEL"
        elif (
            norm_slope <= -0.07
            and 0.28 <= pullback_depth <= 0.42
            and ema_side_ratio <= 0.28
            and width_in_atr <= 5.2
        ):
            # CODE-12-01 / CODE-16-04: Gray zone between Tight and Broad -> force TIGHT_CHANNEL
            channel_type_uncertain = True
            cycle = "TIGHT_BEAR_CHANNEL"
        else:
            cycle = "BROAD_BEAR_CHANNEL"

    return ChannelFit(
        window_bars=w,
        start_idx=start_idx,
        end_idx=end_idx,
        slope_per_bar=float(slope),
        normalized_slope=float(norm_slope),
        upper_start=float(upper_line[0]),
        upper_end=float(upper_line[-1]),
        lower_start=float(lower_line[0]),
        lower_end=float(lower_line[-1]),
        width_in_atr=width_in_atr,
        upper_touches=upper_touches,
        lower_touches=lower_touches,
        avg_overlap_ratio=avg_overlap,
        pullback_depth_ratio=pullback_depth,
        ema20_side_ratio=ema_side_ratio,
        classification=cycle,
        channel_type_uncertain=channel_type_uncertain,
    )


def detect_barbwire(df: pd.DataFrame, atr: pd.Series, ema20: pd.Series) -> bool:
    """Al Brooks Barbwire detector: >=3 tightly overlapping bars with doji near flat EMA20."""
    if len(df) < 6:
        return False
    tail = df.iloc[-5:]
    h = tail["high"].to_numpy(dtype=float)
    l = tail["low"].to_numpy(dtype=float)
    o = tail["open"].to_numpy(dtype=float)
    c = tail["close"].to_numpy(dtype=float)
    e = ema20.iloc[-5:].to_numpy(dtype=float)
    atr_val = max(float(atr.iloc[-1]), 1e-9)

    overlaps = [bar_overlap_ratio(h[i - 1], l[i - 1], h[i], l[i]) for i in range(1, len(tail))]
    body_ratios = np.abs(c - o) / np.maximum(h - l, 1e-9)
    doji_count = int(np.sum(body_ratios < 0.32))
    near_ema = float(np.mean(np.abs(c - e) <= 0.9 * atr_val))
    ema_slope = abs(float(e[-1] - e[0])) / (4.0 * atr_val)

    # Last 3 consecutive overlaps must be high and contain at least one doji
    last3_overlap = float(np.mean(overlaps[-3:]))
    total_box_atr = (float(h[-4:].max() - l[-4:].min())) / atr_val

    return (
        last3_overlap >= 0.62
        and doji_count >= 2
        and near_ema >= 0.60
        and ema_slope <= 0.12
        and total_box_atr <= 2.3
    )


def detect_mag_20_gap_bar(df: pd.DataFrame, ema20: pd.Series) -> bool:
    """Detect Al Brooks 20-bar EMA Gap Bar (MAG) pullback touch."""
    if len(df) < 25:
        return False
    highs = df["high"].to_numpy(dtype=float)
    lows = df["low"].to_numpy(dtype=float)
    ema = ema20.to_numpy(dtype=float)

    # Check if the 20 bars BEFORE the last 2 bars stayed completely on one side of EMA20
    prev_h = highs[-22:-2]
    prev_l = lows[-22:-2]
    prev_e = ema[-22:-2]
    all_above = bool(np.all(prev_l > prev_e))
    all_below = bool(np.all(prev_h < prev_e))

    touch_now_bull = all_above and bool(lows[-1] <= ema[-1] or lows[-2] <= ema[-2])
    touch_now_bear = all_below and bool(highs[-1] >= ema[-1] or highs[-2] >= ema[-2])
    return touch_now_bull or touch_now_bear


def compute_bar_counting(
    df: pd.DataFrame,
    ema20: pd.Series,
    always_in: AlwaysInBias,
    lookback: int = 35,
) -> dict[int, str]:
    """Deterministic Al Brooks Bar Counting state machine (H1/H2/H3 & L1/L2/L3).

    Returns a mapping from absolute window bar_idx -> 'H1'|'H2'|'H3'|'L1'|'L2'|'L3'.
    """
    n = len(df)
    start = max(1, n - lookback)
    highs = df["high"].to_numpy(dtype=float)
    lows = df["low"].to_numpy(dtype=float)
    closes = df["close"].to_numpy(dtype=float)
    ema = ema20.to_numpy(dtype=float)

    counts: dict[int, str] = {}

    # Bull pullback counting (H1/H2/H3)
    in_bull_pb = False
    h_leg = 0
    pb_peak = highs[start - 1]
    prev_was_break = False

    # Bear rally counting (L1/L2/L3)
    in_bear_pb = False
    l_leg = 0
    pb_trough = lows[start - 1]
    prev_was_l_break = False

    for i in range(start, n):
        # Update running bull peak / pullback state
        if highs[i] > pb_peak:
            pb_peak = highs[i]
            in_bull_pb = False
            h_leg = 0
            prev_was_break = False
        elif lows[i] < lows[i - 1] or closes[i] < closes[i - 1]:
            in_bull_pb = True
            prev_was_break = False

        if in_bull_pb and highs[i] > highs[i - 1] and not prev_was_break:
            h_leg += 1
            prev_was_break = True
            if h_leg <= 3 and (always_in == "ALWAYS_IN_LONG" or closes[i] >= ema[i] * 0.995):
                counts[i] = f"H{h_leg}"

        # Update running bear trough / rally state
        if lows[i] < pb_trough:
            pb_trough = lows[i]
            in_bear_pb = False
            l_leg = 0
            prev_was_l_break = False
        elif highs[i] > highs[i - 1] or closes[i] > closes[i - 1]:
            in_bear_pb = True
            prev_was_l_break = False

        if in_bear_pb and lows[i] < lows[i - 1] and not prev_was_l_break:
            l_leg += 1
            prev_was_l_break = True
            if l_leg <= 3 and (always_in == "ALWAYS_IN_SHORT" or closes[i] <= ema[i] * 1.005):
                # Prefer trend-aligned label if both somehow trigger on an outside bar
                if i not in counts or always_in == "ALWAYS_IN_SHORT":
                    counts[i] = f"L{l_leg}"

    return counts


def _detect_breakout_candidates(
    df: pd.DataFrame,
    atr: pd.Series,
    range_low: float,
    range_high: float,
) -> tuple[list[CandidatePattern], list[MeasuredMoveLevel]]:
    """Detect Al Brooks Breakout (BO) + Follow-Through and compute Measured Moves."""
    patterns: list[CandidatePattern] = []
    mms: list[MeasuredMoveLevel] = []
    n = len(df)
    if n < 25:
        return patterns, mms

    atr_val = max(float(atr.iloc[-1]), 1e-9)
    prev20_high = float(df["high"].iloc[-23:-3].max())
    prev20_low = float(df["low"].iloc[-23:-3].min())
    recent = df.iloc[-3:]
    o = recent["open"].to_numpy(dtype=float)
    h = recent["high"].to_numpy(dtype=float)
    l = recent["low"].to_numpy(dtype=float)
    c = recent["close"].to_numpy(dtype=float)

    bo_body_bull = c[-1] - o[0]
    bo_body_bear = o[0] - c[-1]
    last_close_pos = (c[-1] - l[-1]) / max(h[-1] - l[-1], 1e-9)
    last_body_ratio = abs(c[-1] - o[-1]) / max(h[-1] - l[-1], 1e-9)

    # Bull breakout above prior 20-bar high with follow-through
    if c[-1] > prev20_high and bo_body_bull >= 1.8 * atr_val and last_close_pos >= 0.65:
        mm_price = float(c[-1] + bo_body_bull)
        conf = min(0.95, 0.55 + 0.2 * min(1.0, last_body_ratio) + 0.2 * min(1.0, bo_body_bull / (3.0 * atr_val)))
        patterns.append(
            CandidatePattern(
                pattern_type="BREAKOUT_BULL",
                scale="MICRO",
                direction_hint="BULLISH",
                span_bars=3,
                confidence_geom=float(conf),
                key_points=[(n - 3, float(o[0]), "BO_START"), (n - 1, float(c[-1]), "BO_FT")],
                neckline_price=prev20_high,
                measured_move_target=mm_price,
                description=f"Strong bull breakout above {prev20_high:.4f} with follow-through; MM target {mm_price:.4f}",
            )
        )
        mms.append(
            MeasuredMoveLevel(
                name="MM_BULL_BO_BODY",
                direction="BULLISH",
                price=round(mm_price, 6),
                basis="2x breakout body projection",
            )
        )

    # Bear breakout below prior 20-bar low with follow-through
    if c[-1] < prev20_low and bo_body_bear >= 1.8 * atr_val and last_close_pos <= 0.35:
        mm_price = float(c[-1] - bo_body_bear)
        conf = min(0.95, 0.55 + 0.2 * min(1.0, last_body_ratio) + 0.2 * min(1.0, bo_body_bear / (3.0 * atr_val)))
        patterns.append(
            CandidatePattern(
                pattern_type="BREAKOUT_BEAR",
                scale="MICRO",
                direction_hint="BEARISH",
                span_bars=3,
                confidence_geom=float(conf),
                key_points=[(n - 3, float(o[0]), "BO_START"), (n - 1, float(c[-1]), "BO_FT")],
                neckline_price=prev20_low,
                measured_move_target=mm_price,
                description=f"Strong bear breakout below {prev20_low:.4f} with follow-through; MM target {mm_price:.4f}",
            )
        )
        mms.append(
            MeasuredMoveLevel(
                name="MM_BEAR_BO_BODY",
                direction="BEARISH",
                price=round(mm_price, 6),
                basis="2x breakout body projection",
            )
        )

    # Also expose Trading Range height Measured Move references
    tr_h = range_high - range_low
    if tr_h > 0:
        mms.append(
            MeasuredMoveLevel(
                name="MM_RANGE_UP",
                direction="BULLISH",
                price=round(range_high + tr_h, 6),
                basis="Trading range height upward projection",
            )
        )
        mms.append(
            MeasuredMoveLevel(
                name="MM_RANGE_DOWN",
                direction="BEARISH",
                price=round(range_low - tr_h, 6),
                basis="Trading range height downward projection",
            )
        )

    return patterns, mms


def _detect_swing_patterns(
    df: pd.DataFrame,
    swings: list[SwingPoint],
    atr_val: float,
    ema20: pd.Series,
    scale: Literal["MESO", "MACRO"],
) -> list[CandidatePattern]:
    """Detect Double Top/Bottom (incl. HL/LH), 3-Push Wedges, and Head & Shoulders / MTR."""
    patterns: list[CandidatePattern] = []
    n = len(df)
    if len(swings) < 3:
        return patterns

    current_close = float(df["close"].iloc[-1])
    current_low = float(df["low"].iloc[-1])
    current_high = float(df["high"].iloc[-1])
    recency_limit = 22 if scale == "MESO" else 34

    # Include an unconfirmed live leg endpoint as virtual latest swing candidate
    # so patterns completing RIGHT NOW (at B0/B-1) are immediately detected!
    live_swings = list(swings)
    last_s = swings[-1]
    if n - 1 - last_s.bar_idx >= 3:
        tail = df.iloc[last_s.bar_idx + 1 :]
        if last_s.kind == "HIGH":
            min_pos = int(np.argmin(tail["low"].to_numpy(dtype=float)))
            live_idx = last_s.bar_idx + 1 + min_pos
            live_price = float(df["low"].iloc[live_idx])
            if last_s.price - live_price >= 0.85 * atr_val:
                live_swings.append(
                    SwingPoint(
                        bar_idx=live_idx,
                        confirm_idx=n - 1,
                        kind="LOW",
                        price=live_price,
                        scale=scale,
                        label="LIVE_L",
                    )
                )
        else:
            max_pos = int(np.argmax(tail["high"].to_numpy(dtype=float)))
            live_idx = last_s.bar_idx + 1 + max_pos
            live_price = float(df["high"].iloc[live_idx])
            if live_price - last_s.price >= 0.85 * atr_val:
                live_swings.append(
                    SwingPoint(
                        bar_idx=live_idx,
                        confirm_idx=n - 1,
                        kind="HIGH",
                        price=live_price,
                        scale=scale,
                        label="LIVE_H",
                    )
                )

    highs = [s for s in live_swings if s.kind == "HIGH"]
    lows = [s for s in live_swings if s.kind == "LOW"]

    # 1. Double Bottom (with honest lifecycle: CANDIDATE / DEVELOPING / CONFIRMED + no skipped deeper low)
    if len(lows) >= 2:
        p1, p2 = lows[-2], lows[-1]
        # Avoid skipping a significantly deeper swing low right before p1 (e.g. TR bottom triple test)
        if len(lows) >= 3:
            p0 = lows[-3]
            if (p1.bar_idx - p0.bar_idx) <= 18 and p0.price < min(p1.price, p2.price) - 0.35 * atr_val:
                p1 = p0
        span = p2.bar_idx - p1.bar_idx
        between_highs = [s for s in highs if p1.bar_idx < s.bar_idx < p2.bar_idx]
        if between_highs and 6 <= span <= 140 and (n - 1 - p2.bar_idx) <= recency_limit:
            neck = max(between_highs, key=lambda x: x.price)
            leg_height = max(neck.price - min(p1.price, p2.price), 1e-9)
            price_diff = abs(p2.price - p1.price)
            # Fuzzy Brooks tolerance: <= max(1.1*ATR, 28% of leg height)
            if leg_height >= 1.1 * atr_val and price_diff <= max(1.1 * atr_val, 0.28 * leg_height):
                if current_close >= p2.price - 0.15 * atr_val and current_close <= neck.price + 1.2 * atr_val:
                    variant = "HL DB" if p2.price > p1.price + 0.1 * atr_val else ("LL DB" if p2.price < p1.price - 0.1 * atr_val else "Exact DB")
                    bounce_ratio = (current_close - p2.price) / leg_height
                    if current_close > neck.price + 0.15 * atr_val:
                        db_lifecycle: Literal["CANDIDATE", "DEVELOPING", "CONFIRMED"] = "CONFIRMED"
                    elif bounce_ratio >= 0.42:
                        db_lifecycle = "DEVELOPING"
                    else:
                        db_lifecycle = "CANDIDATE"
                    mm = float(neck.price + leg_height)
                    patterns.append(
                        CandidatePattern(
                            pattern_type="DOUBLE_BOTTOM",
                            scale=scale,
                            direction_hint="BULLISH",
                            lifecycle_status=db_lifecycle,
                            span_bars=span,
                            confidence_geom=float(max(0.55, 0.90 - 0.22 * (price_diff / max(atr_val, 1e-9)))),
                            key_points=[
                                (p1.bar_idx, p1.price, "DB1"),
                                (neck.bar_idx, neck.price, "NECK"),
                                (p2.bar_idx, p2.price, "DB2"),
                            ],
                            neckline_price=neck.price,
                            measured_move_target=mm,
                            description=(
                                f"{scale} {variant} [{db_lifecycle}] across {span} bars "
                                f"(DB1={p1.price:.4f}, DB2={p2.price:.4f}, Neck={neck.price:.4f})"
                            ),
                        )
                    )

    # 2. Double Top (with honest lifecycle: CANDIDATE / DEVELOPING / CONFIRMED + no skipped higher high)
    if len(highs) >= 2:
        p1, p2 = highs[-2], highs[-1]
        if len(highs) >= 3:
            p0 = highs[-3]
            if (p1.bar_idx - p0.bar_idx) <= 18 and p0.price > max(p1.price, p2.price) + 0.35 * atr_val:
                p1 = p0
        span = p2.bar_idx - p1.bar_idx
        between_lows = [s for s in lows if p1.bar_idx < s.bar_idx < p2.bar_idx]
        if between_lows and 6 <= span <= 140 and (n - 1 - p2.bar_idx) <= recency_limit:
            neck = min(between_lows, key=lambda x: x.price)
            leg_height = max(max(p1.price, p2.price) - neck.price, 1e-9)
            price_diff = abs(p2.price - p1.price)
            if leg_height >= 1.1 * atr_val and price_diff <= max(1.1 * atr_val, 0.28 * leg_height):
                if current_close <= p2.price + 0.15 * atr_val and current_close >= neck.price - 1.2 * atr_val:
                    variant = "LH DT" if p2.price < p1.price - 0.1 * atr_val else ("HH DT" if p2.price > p1.price + 0.1 * atr_val else "Exact DT")
                    drop_ratio = (p2.price - current_close) / leg_height
                    if current_close < neck.price - 0.15 * atr_val:
                        dt_lifecycle: Literal["CANDIDATE", "DEVELOPING", "CONFIRMED"] = "CONFIRMED"
                    elif drop_ratio >= 0.42:
                        dt_lifecycle = "DEVELOPING"
                    else:
                        dt_lifecycle = "CANDIDATE"
                    mm = float(neck.price - leg_height)
                    patterns.append(
                        CandidatePattern(
                            pattern_type="DOUBLE_TOP",
                            scale=scale,
                            direction_hint="BEARISH",
                            lifecycle_status=dt_lifecycle,
                            span_bars=span,
                            confidence_geom=float(max(0.55, 0.90 - 0.22 * (price_diff / max(atr_val, 1e-9)))),
                            key_points=[
                                (p1.bar_idx, p1.price, "DT1"),
                                (neck.bar_idx, neck.price, "NECK"),
                                (p2.bar_idx, p2.price, "DT2"),
                            ],
                            neckline_price=neck.price,
                            measured_move_target=mm,
                            description=(
                                f"{scale} {variant} [{dt_lifecycle}] across {span} bars "
                                f"(DT1={p1.price:.4f}, DT2={p2.price:.4f}, Neck={neck.price:.4f})"
                            ),
                        )
                    )

    # 3. Three-Push Wedge Bottom (P1 > P2 > P3 with converging momentum)
    if len(lows) >= 3:
        p1, p2, p3 = lows[-3], lows[-2], lows[-1]
        span = p3.bar_idx - p1.bar_idx
        if (
            6 <= span <= 150
            and (n - 1 - p3.bar_idx) <= recency_limit
            and p1.price > p2.price
            and p2.price >= p3.price - 0.25 * atr_val  # allow truncated 3rd push
            and p3.price < p1.price
        ):
            push12 = p1.price - p2.price
            push23 = max(0.0, p2.price - p3.price)
            if push12 > 0.25 * atr_val and push23 <= 1.35 * push12 and current_close >= current_low:
                patterns.append(
                    CandidatePattern(
                        pattern_type="WEDGE_BOTTOM",
                        scale=scale,
                        direction_hint="BULLISH",
                        span_bars=span,
                        confidence_geom=0.78,
                        key_points=[
                            (p1.bar_idx, p1.price, "W1"),
                            (p2.bar_idx, p2.price, "W2"),
                            (p3.bar_idx, p3.price, "W3"),
                        ],
                        description=f"{scale} 3-Push Wedge Bottom across {span} bars (W1={p1.price:.4f}, W2={p2.price:.4f}, W3={p3.price:.4f})",
                    )
                )

    # 4. Three-Push Wedge Top (P1 < P2 < P3 with converging momentum)
    if len(highs) >= 3:
        p1, p2, p3 = highs[-3], highs[-2], highs[-1]
        span = p3.bar_idx - p1.bar_idx
        if (
            6 <= span <= 150
            and (n - 1 - p3.bar_idx) <= recency_limit
            and p1.price < p2.price
            and p2.price <= p3.price + 0.25 * atr_val
            and p3.price > p1.price
        ):
            push12 = p2.price - p1.price
            push23 = max(0.0, p3.price - p2.price)
            if push12 > 0.25 * atr_val and push23 <= 1.35 * push12 and current_close <= current_high:
                patterns.append(
                    CandidatePattern(
                        pattern_type="WEDGE_TOP",
                        scale=scale,
                        direction_hint="BEARISH",
                        span_bars=span,
                        confidence_geom=0.78,
                        key_points=[
                            (p1.bar_idx, p1.price, "W1"),
                            (p2.bar_idx, p2.price, "W2"),
                            (p3.bar_idx, p3.price, "W3"),
                        ],
                        description=f"{scale} 3-Push Wedge Top across {span} bars (W1={p1.price:.4f}, W2={p2.price:.4f}, W3={p3.price:.4f})",
                    )
                )

    # 5. Head & Shoulders Top / Bearish MTR (LS -> N1 -> Head -> N2 [breaks EMA20] -> RS)
    if len(highs) >= 3:
        ls, head, rs = highs[-3], highs[-2], highs[-1]
        n1_list = [s for s in lows if ls.bar_idx < s.bar_idx < head.bar_idx]
        n2_list = [s for s in lows if head.bar_idx < s.bar_idx < rs.bar_idx]
        span = rs.bar_idx - ls.bar_idx
        if n1_list and n2_list and 12 <= span <= 180 and (n - 1 - rs.bar_idx) <= recency_limit:
            n1 = min(n1_list, key=lambda x: x.price)
            n2 = min(n2_list, key=lambda x: x.price)
            head_prominence = head.price - max(ls.price, rs.price)
            shoulder_diff = abs(ls.price - rs.price)
            head_height = max(head.price - min(n1.price, n2.price), 1e-9)
            n2_broke_ema = n2.price < float(ema20.iloc[n2.bar_idx])
            if (
                head_prominence >= 0.45 * atr_val
                and shoulder_diff <= max(1.4 * atr_val, 0.35 * head_height)
                and n2_broke_ema
            ):
                neck_val = float(0.5 * (n1.price + n2.price))
                mm = float(neck_val - (head.price - neck_val))
                patterns.append(
                    CandidatePattern(
                        pattern_type="HEAD_AND_SHOULDERS_TOP",
                        scale=scale,
                        direction_hint="BEARISH",
                        span_bars=span,
                        confidence_geom=0.82,
                        key_points=[
                            (ls.bar_idx, ls.price, "LS"),
                            (n1.bar_idx, n1.price, "N1"),
                            (head.bar_idx, head.price, "HEAD"),
                            (n2.bar_idx, n2.price, "N2"),
                            (rs.bar_idx, rs.price, "RS"),
                        ],
                        neckline_price=neck_val,
                        measured_move_target=mm,
                        description=f"{scale} Head & Shoulders Top / Bearish MTR across {span} bars (Head={head.price:.4f}, RS={rs.price:.4f}, Neck~{neck_val:.4f})",
                    )
                )

    # 6. Head & Shoulders Bottom / Bullish MTR (LS -> N1 -> Head -> N2 [breaks EMA20] -> RS)
    if len(lows) >= 3:
        ls, head, rs = lows[-3], lows[-2], lows[-1]
        n1_list = [s for s in highs if ls.bar_idx < s.bar_idx < head.bar_idx]
        n2_list = [s for s in highs if head.bar_idx < s.bar_idx < rs.bar_idx]
        span = rs.bar_idx - ls.bar_idx
        if n1_list and n2_list and 12 <= span <= 180 and (n - 1 - rs.bar_idx) <= recency_limit:
            n1 = max(n1_list, key=lambda x: x.price)
            n2 = max(n2_list, key=lambda x: x.price)
            head_prominence = min(ls.price, rs.price) - head.price
            shoulder_diff = abs(ls.price - rs.price)
            head_height = max(max(n1.price, n2.price) - head.price, 1e-9)
            n2_broke_ema = n2.price > float(ema20.iloc[n2.bar_idx])
            if (
                head_prominence >= 0.45 * atr_val
                and shoulder_diff <= max(1.4 * atr_val, 0.35 * head_height)
                and n2_broke_ema
            ):
                neck_val = float(0.5 * (n1.price + n2.price))
                mm = float(neck_val + (neck_val - head.price))
                patterns.append(
                    CandidatePattern(
                        pattern_type="HEAD_AND_SHOULDERS_BOTTOM",
                        scale=scale,
                        direction_hint="BULLISH",
                        span_bars=span,
                        confidence_geom=0.82,
                        key_points=[
                            (ls.bar_idx, ls.price, "LS"),
                            (n1.bar_idx, n1.price, "N1"),
                            (head.bar_idx, head.price, "HEAD"),
                            (n2.bar_idx, n2.price, "N2"),
                            (rs.bar_idx, rs.price, "RS"),
                        ],
                        neckline_price=neck_val,
                        measured_move_target=mm,
                        description=f"{scale} Inverse Head & Shoulders / Bullish MTR across {span} bars (Head={head.price:.4f}, RS={rs.price:.4f}, Neck~{neck_val:.4f})",
                    )
                )

    return patterns


def _detect_failed_tr_breakout(
    df: pd.DataFrame,
    channel: ChannelFit,
    atr_val: float,
    range_low: float,
    range_high: float,
) -> list[CandidatePattern]:
    """Detect Al Brooks Trading Range extreme failed breakout (BLSHS reversal)."""
    if channel.classification != "TRADING_RANGE" or len(df) < 25:
        return []
    n = len(df)
    prior_high = float(df["high"].iloc[-50:-4].max()) if n >= 50 else range_high
    prior_low = float(df["low"].iloc[-50:-4].min()) if n >= 50 else range_low
    tail = df.iloc[-4:]
    c_last = float(tail["close"].iloc[-1])
    h_max = float(tail["high"].max())
    l_min = float(tail["low"].min())
    o_last = float(tail["open"].iloc[-1])

    out: list[CandidatePattern] = []
    # Failed bull breakout above TR high -> bearish fade back into range
    if h_max >= prior_high - 0.15 * atr_val and c_last < prior_high and c_last < o_last:
        out.append(
            CandidatePattern(
                pattern_type="TRADING_RANGE_FAILED_BO_BEAR",
                scale="MESO",
                direction_hint="BEARISH",
                span_bars=4,
                confidence_geom=0.76,
                key_points=[(n - 1, h_max, "FBO_HIGH")],
                neckline_price=prior_high,
                measured_move_target=float(0.5 * (prior_high + prior_low)),
                description=f"Failed breakout above TR high {prior_high:.4f} (BLSHS short setup)",
            )
        )
    # Failed bear breakout below TR low -> bullish fade back into range
    if l_min <= prior_low + 0.15 * atr_val and c_last > prior_low and c_last > o_last:
        out.append(
            CandidatePattern(
                pattern_type="TRADING_RANGE_FAILED_BO_BULL",
                scale="MESO",
                direction_hint="BULLISH",
                span_bars=4,
                confidence_geom=0.76,
                key_points=[(n - 1, l_min, "FBO_LOW")],
                neckline_price=prior_low,
                measured_move_target=float(0.5 * (prior_high + prior_low)),
                description=f"Failed breakdown below TR low {prior_low:.4f} (BLSHS long setup)",
            )
        )
    return out


def _build_recent_bar_features(
    df: pd.DataFrame,
    atr: pd.Series,
    bar_counts: dict[int, str],
    tail_n: int = 16,
    cycle: MarketCycle = "TRADING_RANGE",
) -> list[BarFeature]:
    """Build exact bar-by-bar micro features labeled B-(k-1) .. B0 (with P0 CODE-08/09/15 tags)."""
    n = len(df)
    start = max(0, n - tail_n)
    highs = df["high"].to_numpy(dtype=float)
    lows = df["low"].to_numpy(dtype=float)
    opens = df["open"].to_numpy(dtype=float)
    closes = df["close"].to_numpy(dtype=float)
    atrs = atr.to_numpy(dtype=float)

    features: list[BarFeature] = []
    for i in range(start, n):
        bar_range = max(highs[i] - lows[i], 1e-12)
        body = abs(closes[i] - opens[i])
        body_ratio = float(body / bar_range)
        close_pos = float((closes[i] - lows[i]) / bar_range)
        rel_size = float(bar_range / max(atrs[i], 1e-12))
        overlap_prev = (
            bar_overlap_ratio(highs[i - 1], lows[i - 1], highs[i], lows[i]) if i > 0 else 0.0
        )
        is_bull = bool(closes[i] >= opens[i])
        is_doji = bool(body_ratio < 0.28)
        upper_wick_ratio = float((highs[i] - max(opens[i], closes[i])) / bar_range)
        lower_wick_ratio = float((min(opens[i], closes[i]) - lows[i]) / bar_range)

        tags: list[str] = []
        if i >= 1 and highs[i] <= highs[i - 1] and lows[i] >= lows[i - 1]:
            tags.append("INSIDE")
            if i >= 2 and highs[i - 1] <= highs[i - 2] and lows[i - 1] >= lows[i - 2]:
                tags.append("ii")
                # CODE-08-04: iii (3 consecutive inside bars)
                if i >= 3 and highs[i - 2] <= highs[i - 3] and lows[i - 2] >= lows[i - 3]:
                    tags.append("iii")
            if (
                i >= 3
                and highs[i - 1] >= highs[i - 2]
                and lows[i - 1] <= lows[i - 2]
                and highs[i - 2] <= highs[i - 3]
                and lows[i - 2] >= lows[i - 3]
            ):
                tags.append("ioi")
        if i >= 1 and highs[i] > highs[i - 1] and lows[i] < lows[i - 1]:
            tags.append("OUTSIDE")
            if cycle == "TRADING_RANGE":
                tags.append("OB_TRAP")
            if i >= 2 and highs[i - 1] > highs[i - 2] and lows[i - 1] < lows[i - 2]:
                tags.append("oo")

        # CODE-08-01: TREND_BAR & STRONG_BULL_SIG / STRONG_BEAR_SIG
        if body_ratio >= 0.50:
            tags.append("TREND_BAR")
        if body_ratio >= 0.65 and rel_size >= 1.1:
            tags.append("STRONG_BULL_TREND_BAR" if is_bull else "STRONG_BEAR_TREND_BAR")
        elif is_doji:
            tags.append("DOJI")

        if (
            0.30 <= lower_wick_ratio <= 0.55
            and upper_wick_ratio < 0.15
            and close_pos >= 0.65
            and (i == 0 or closes[i] > closes[i - 1])
            and overlap_prev <= 0.70
        ):
            tags.append("STRONG_BULL_SIG")
        if (
            0.30 <= upper_wick_ratio <= 0.55
            and lower_wick_ratio < 0.15
            and close_pos <= 0.35
            and (i == 0 or closes[i] < closes[i - 1])
            and overlap_prev <= 0.70
        ):
            tags.append("STRONG_BEAR_SIG")

        if close_pos >= 0.78 and lower_wick_ratio >= 0.45:
            tags.append("BULL_REVERSAL_BAR")
        if close_pos <= 0.22 and upper_wick_ratio >= 0.45:
            tags.append("BEAR_REVERSAL_BAR")

        # CODE-08-03: 2-Bar Reversal
        if i >= 1:
            prev_range = max(highs[i - 1] - lows[i - 1], 1e-12)
            prev_body_ratio = abs(closes[i - 1] - opens[i - 1]) / prev_range
            prev_bull = closes[i - 1] >= opens[i - 1]
            if (not prev_bull) and is_bull and prev_body_ratio >= 0.45 and body_ratio >= 0.45 and closes[i] >= opens[i - 1]:
                tags.append("2B_REVERSAL_BULL")
            elif prev_bull and (not is_bull) and prev_body_ratio >= 0.45 and body_ratio >= 0.45 and closes[i] <= opens[i - 1]:
                tags.append("2B_REVERSAL_BEAR")

            # CODE-08-06: BAD_FT after prior strong trend bar
            if prev_body_ratio >= 0.60 and (
                is_doji
                or "INSIDE" in tags
                or (prev_bull and (not is_bull) and close_pos <= 0.35)
                or ((not prev_bull) and is_bull and close_pos >= 0.65)
            ):
                tags.append("BAD_FT")

            # CODE-09-01: Implied PB (pause/opposite bar not breaking prior bar extreme)
            if cycle in ("SPIKE_BULL", "TIGHT_BULL_CHANNEL", "BROAD_BULL_CHANNEL"):
                if ((not is_bull) or is_doji) and lows[i] >= lows[i - 1]:
                    tags.append("IMPLIED_PB_BULL")
            elif cycle in ("SPIKE_BEAR", "TIGHT_BEAR_CHANNEL", "BROAD_BEAR_CHANNEL"):
                if (is_bull or is_doji) and highs[i] <= highs[i - 1]:
                    tags.append("IMPLIED_PB_BEAR")

        # CODE-15-04: Surprise Bar (unexpectedly large body >= 1.8 * ATR)
        if body >= 1.8 * max(atrs[i], 1e-12) and body_ratio >= 0.60:
            tags.append("SURPRISE_BAR")

        offset = (n - 1) - i
        label = "B0" if offset == 0 else f"B-{offset}"
        features.append(
            BarFeature(
                bar_idx=i,
                label=label,
                open=float(opens[i]),
                high=float(highs[i]),
                low=float(lows[i]),
                close=float(closes[i]),
                body_ratio=body_ratio,
                close_pos=close_pos,
                rel_size_atr=rel_size,
                overlap_prev=overlap_prev,
                is_bull=is_bull,
                is_doji=is_doji,
                micro_tags=tags,
                bar_count_tag=bar_counts.get(i),
            )
        )
    return features


def mark_major_swings(
    df: pd.DataFrame,
    swings: list[SwingPoint],
    atr: pd.Series,
) -> tuple[Optional[float], Optional[float]]:
    """CODE-14-01 & CODE-46-01: Strictly causal Major Higher Low (MHL) / Major Lower High (MLH).

    A swing LOW upgrades to Major HL only after a subsequent close breaks above the preceding
    swing HIGH by >= 0.5 * ATR. Symmetric for Major LH.
    """
    if len(swings) < 2:
        return None, None

    closes = df["close"].to_numpy(dtype=float)
    atrs = atr.to_numpy(dtype=float)
    n = len(df)

    major_hl: Optional[float] = None
    major_lh: Optional[float] = None

    for idx in range(1, len(swings)):
        prev_s = swings[idx - 1]
        curr_s = swings[idx]
        if curr_s.kind == "LOW" and prev_s.kind == "HIGH":
            post_start = min(curr_s.bar_idx + 1, n - 1)
            if post_start < n:
                ref_atr = max(float(atrs[min(curr_s.confirm_idx, n - 1)]), 1e-9)
                if float(np.max(closes[post_start:])) >= prev_s.price + 0.5 * ref_atr:
                    curr_s.is_major = True
                    major_hl = curr_s.price
        elif curr_s.kind == "HIGH" and prev_s.kind == "LOW":
            post_start = min(curr_s.bar_idx + 1, n - 1)
            if post_start < n:
                ref_atr = max(float(atrs[min(curr_s.confirm_idx, n - 1)]), 1e-9)
                if float(np.min(closes[post_start:])) <= prev_s.price - 0.5 * ref_atr:
                    curr_s.is_major = True
                    major_lh = curr_s.price

    return major_hl, major_lh


def compute_trend_and_pullback_metrics(
    df: pd.DataFrame,
    ema20: pd.Series,
    swings: list[SwingPoint],
    cycle: MarketCycle,
) -> dict:
    """Compile CODE-09-02/04, CODE-11-04, CODE-12-02, CODE-18-01, CODE-23-01 metrics."""
    n = len(df)
    highs = df["high"].to_numpy(dtype=float)
    lows = df["low"].to_numpy(dtype=float)
    closes = df["close"].to_numpy(dtype=float)
    ema = ema20.to_numpy(dtype=float)
    current_close = float(closes[-1])

    is_bull_ctx = cycle in ("SPIKE_BULL", "TIGHT_BULL_CHANNEL", "BROAD_BULL_CHANNEL")
    is_bear_ctx = cycle in ("SPIKE_BEAR", "TIGHT_BEAR_CHANNEL", "BROAD_BEAR_CHANNEL")

    # 1. Trend duration count (bars since EMA20 side flip or major leg start)
    trend_bars = 0
    if is_bull_ctx:
        for i in range(n - 1, -1, -1):
            if closes[i] >= ema[i] or (i > 0 and closes[i - 1] >= ema[i - 1]):
                trend_bars += 1
            else:
                break
    elif is_bear_ctx:
        for i in range(n - 1, -1, -1):
            if closes[i] <= ema[i] or (i > 0 and closes[i - 1] <= ema[i - 1]):
                trend_bars += 1
            else:
                break

    # 2. Continuous pullback bar count since latest extreme (CODE-09-04 Endless PB >= 20)
    lookback = min(60, n)
    sub_h = highs[-lookback:]
    sub_l = lows[-lookback:]
    if is_bull_ctx:
        peak_rel = int(np.argmax(sub_h))
        pullback_bars = (lookback - 1) - peak_rel
        origin_price = float(np.min(sub_l[: peak_rel + 1])) if peak_rel > 0 else float(sub_l[0])
        extreme_price = float(sub_h[peak_rel])
        leg_span = max(extreme_price - origin_price, 1e-9)
        pb_50 = extreme_price - 0.50 * leg_span
        pb_618 = extreme_price - 0.618 * leg_span
        pb_depth = float(np.clip((extreme_price - current_close) / leg_span, 0.0, 1.5))
    elif is_bear_ctx:
        trough_rel = int(np.argmin(sub_l))
        pullback_bars = (lookback - 1) - trough_rel
        origin_price = float(np.max(sub_h[: trough_rel + 1])) if trough_rel > 0 else float(sub_h[0])
        extreme_price = float(sub_l[trough_rel])
        leg_span = max(origin_price - extreme_price, 1e-9)
        pb_50 = extreme_price + 0.50 * leg_span
        pb_618 = extreme_price + 0.618 * leg_span
        pb_depth = float(np.clip((current_close - extreme_price) / leg_span, 0.0, 1.5))
    else:
        # Use swing-based or recent 40-bar leg midpoint as reference
        w = min(40, n)
        hi_w = float(highs[-w:].max())
        lo_w = float(lows[-w:].min())
        span = max(hi_w - lo_w, 1e-9)
        pb_50 = lo_w + 0.50 * span
        pb_618 = lo_w + 0.618 * span
        pb_depth = float(np.clip((current_close - lo_w) / span, 0.0, 1.0))
        # Count bars inside local range (CODE-12-04 BOM_50_50)
        pullback_bars = 0
        for i in range(n - 1, max(0, n - 35), -1):
            if lo_w <= closes[i] <= hi_w:
                pullback_bars += 1

    # Refine origin/extreme with last confirmed swing pair when cleaner
    if is_bull_ctx and len(swings) >= 2:
        lows_s = [s for s in swings if s.kind == "LOW"]
        highs_s = [s for s in swings if s.kind == "HIGH"]
        if lows_s and highs_s and highs_s[-1].bar_idx > lows_s[-1].bar_idx:
            leg_span = max(highs_s[-1].price - lows_s[-1].price, 1e-9)
            pb_50 = highs_s[-1].price - 0.50 * leg_span
            pb_618 = highs_s[-1].price - 0.618 * leg_span
            pb_depth = float(np.clip((highs_s[-1].price - current_close) / leg_span, 0.0, 1.5))
    elif is_bear_ctx and len(swings) >= 2:
        lows_s = [s for s in swings if s.kind == "LOW"]
        highs_s = [s for s in swings if s.kind == "HIGH"]
        if lows_s and highs_s and lows_s[-1].bar_idx > highs_s[-1].bar_idx:
            leg_span = max(highs_s[-1].price - lows_s[-1].price, 1e-9)
            pb_50 = lows_s[-1].price + 0.50 * leg_span
            pb_618 = lows_s[-1].price + 0.618 * leg_span
            pb_depth = float(np.clip((current_close - lows_s[-1].price) / leg_span, 0.0, 1.5))

    is_endless = bool((is_bull_ctx or is_bear_ctx) and pullback_bars >= 20)
    return {
        "trend_bars_count": int(trend_bars),
        "pullback_bars_count": int(pullback_bars),
        "is_endless_pullback": is_endless,
        "pb_depth_ratio": float(pb_depth),
        "pb_50_price": round(float(pb_50), 4),
        "pb_618_price": round(float(pb_618), 4),
    }


def detect_ttr_low_space(df: pd.DataFrame) -> bool:
    """CODE-08-04 & CODE-17-03: Tight Trading Range (narrow height <= 2.2*avg_range, high overlap >= 0.65, flat net)."""
    if len(df) < 12:
        return False
    tail = df.iloc[-10:]
    h = tail["high"].to_numpy(dtype=float)
    l = tail["low"].to_numpy(dtype=float)
    c = tail["close"].to_numpy(dtype=float)
    avg_range = float(np.mean(np.maximum(h - l, 1e-9)))
    total_height = float(h.max() - l.min())
    net_disp = abs(float(c[-1] - c[0]))
    overlaps = [bar_overlap_ratio(h[i - 1], l[i - 1], h[i], l[i]) for i in range(1, len(tail))]
    return (
        (total_height <= 2.2 * avg_range)
        and (float(np.mean(overlaps)) >= 0.65)
        and (net_disp <= 0.85 * avg_range)
    )


def detect_micro_channel(df: pd.DataFrame) -> tuple[bool, Optional[str]]:
    """CODE-17-02: >= 3 consecutive bars with zero pullback (bull low[t]>=low[t-1] or bear high[t]<=high[t-1])."""
    if len(df) < 5:
        return False, None
    h = df["high"].to_numpy(dtype=float)
    l = df["low"].to_numpy(dtype=float)
    bull_streak = 1
    for i in range(len(df) - 1, max(0, len(df) - 12), -1):
        if l[i] >= l[i - 1]:
            bull_streak += 1
        else:
            break
    bear_streak = 1
    for i in range(len(df) - 1, max(0, len(df) - 12), -1):
        if h[i] <= h[i - 1]:
            bear_streak += 1
        else:
            break
    if bull_streak >= 4:
        return True, "BULL"
    if bear_streak >= 4:
        return True, "BEAR"
    return False, None


def detect_stairs_pattern(df: pd.DataFrame, swings: list[SwingPoint], cycle: MarketCycle) -> bool:
    """CODE-14-04 & CODE-43-02: Pullback penetrates prior breakout swing extreme (Stairs overlap)."""
    if len(swings) < 4:
        return False
    highs = [s for s in swings if s.kind == "HIGH"]
    lows = [s for s in swings if s.kind == "LOW"]
    if cycle in ("BROAD_BULL_CHANNEL", "TIGHT_BULL_CHANNEL") and len(highs) >= 2 and len(lows) >= 2:
        # Prior breakout high H_{k-1} is penetrated downward by subsequent pullback low L_k
        prev_bo_high = highs[-2]
        later_lows = [s for s in lows if s.bar_idx > prev_bo_high.bar_idx]
        if later_lows and later_lows[-1].price < prev_bo_high.price:
            return True
    if cycle in ("BROAD_BEAR_CHANNEL", "TIGHT_BEAR_CHANNEL") and len(highs) >= 2 and len(lows) >= 2:
        prev_bo_low = lows[-2]
        later_highs = [s for s in highs if s.bar_idx > prev_bo_low.bar_idx]
        if later_highs and later_highs[-1].price > prev_bo_low.price:
            return True
    return False


def classify_gaps_and_climax(
    df: pd.DataFrame,
    atr: pd.Series,
    ema20: pd.Series,
    cycle: MarketCycle,
    trend_bars_count: int,
    recent_bars: list[BarFeature],
) -> tuple[GapClassification, bool, list[float], list[str], list[MeasuredMoveLevel]]:
    """Compile CODE-11-01..06, CODE-15-03/04, CODE-29-01/02, CODE-47-02, CODE-48-02."""
    n = len(df)
    flags: list[str] = []
    open_gap_edges: list[float] = []
    extra_mms: list[MeasuredMoveLevel] = []
    gap_class: GapClassification = "NONE"

    if n < 6:
        return gap_class, False, open_gap_edges, flags, extra_mms

    o = df["open"].to_numpy(dtype=float)
    h = df["high"].to_numpy(dtype=float)
    l = df["low"].to_numpy(dtype=float)
    c = df["close"].to_numpy(dtype=float)
    e = ema20.to_numpy(dtype=float)
    atr_val = max(float(atr.iloc[-1]), 1e-9)

    # 1. Traditional gap on recent bars (CODE-11-01)
    if l[-1] > h[-2]:
        gap_class = "TRAD_GAP_UP"
        open_gap_edges.append(round(float(h[-2]), 4))
        flags.append("TRAD_GAP_UP")
        if cycle == "TRADING_RANGE":
            flags.append("TR_GAP_IGNORE")
    elif h[-1] < l[-2]:
        gap_class = "TRAD_GAP_DOWN"
        open_gap_edges.append(round(float(l[-2]), 4))
        flags.append("TRAD_GAP_DOWN")
        if cycle == "TRADING_RANGE":
            flags.append("TR_GAP_IGNORE")

    # 2. Open micro-gaps across last 15 bars (CODE-11-05, CODE-47-02 Small Pullback Trend)
    open_bull_gaps = 0
    open_bear_gaps = 0
    scan_start = max(2, n - 18)
    for i in range(scan_start, n):
        # Bull micro-gap: bar[i].low > bar[i-2].high and remains unclosed by subsequent lows
        if l[i] > h[i - 2]:
            min_after = float(np.min(l[i:]))
            if min_after > h[i - 2]:
                open_bull_gaps += 1
                open_gap_edges.append(round(float(h[i - 2]), 4))
        if h[i] < l[i - 2]:
            max_after = float(np.max(h[i:]))
            if max_after < l[i - 2]:
                open_bear_gaps += 1
                open_gap_edges.append(round(float(l[i - 2]), 4))

    has_continuous_open_gaps = (open_bull_gaps >= 2) or (open_bear_gaps >= 2)
    if has_continuous_open_gaps:
        flags.append("CONTINUOUS_GAPS_OPEN")
        flags.append("SMALL_PULLBACK_TREND")
        if gap_class == "NONE":
            gap_class = "MEASURING"

    # 3. Breakout-Pullback positive gap & Measuring Gap MM projection (CODE-10-03, CODE-11-02)
    if open_bull_gaps >= 1 and cycle in ("SPIKE_BULL", "TIGHT_BULL_CHANNEL", "BROAD_BULL_CHANNEL"):
        flags.append("BO_PB_GAP_OPEN")
        flags.append("POSITIVE_GAP")
        gap_mid = float(open_gap_edges[-1])
        leg_origin = float(np.min(l[max(0, n - 25) :]))
        mm_price = round(2.0 * gap_mid - leg_origin, 4)
        if mm_price > c[-1]:
            extra_mms.append(
                MeasuredMoveLevel(
                    name="MM_BULL_MEASURING_GAP",
                    direction="BULLISH",
                    price=mm_price,
                    basis="CODE-11-02 Measuring Gap midpoint projection",
                )
            )
    elif open_bear_gaps >= 1 and cycle in ("SPIKE_BEAR", "TIGHT_BEAR_CHANNEL", "BROAD_BEAR_CHANNEL"):
        flags.append("BO_PB_GAP_OPEN")
        flags.append("POSITIVE_GAP")
        gap_mid = float(open_gap_edges[-1])
        leg_origin = float(np.max(h[max(0, n - 25) :]))
        mm_price = round(2.0 * gap_mid - leg_origin, 4)
        if mm_price < c[-1]:
            extra_mms.append(
                MeasuredMoveLevel(
                    name="MM_BEAR_MEASURING_GAP",
                    direction="BEARISH",
                    price=mm_price,
                    basis="CODE-11-02 Measuring Gap midpoint projection",
                )
            )

    # 4. 3-bar Always-In / Give-up sequence (CODE-11-05, CODE-15-03)
    if len(recent_bars) >= 3:
        last3 = recent_bars[-3:]
        if all(b.is_bull and b.body_ratio >= 0.55 and b.close_pos >= 0.70 for b in last3):
            flags.append("ALWAYS_IN_3BARS")
            flags.append("GIVE_UP_3BAR")
            if gap_class == "NONE":
                gap_class = "BREAKAWAY"
        elif all((not b.is_bull) and b.body_ratio >= 0.55 and b.close_pos <= 0.30 for b in last3):
            flags.append("ALWAYS_IN_3BARS")
            flags.append("GIVE_UP_3BAR")
            if gap_class == "NONE":
                gap_class = "BREAKAWAY"

    # 5. Late-trend Climax & Exhaustion Gap sentinel (CODE-11-04, CODE-16-05, CODE-29-01/02)
    win20 = min(20, n)
    bodies20 = np.abs(c[-win20:] - o[-win20:])
    last_body = float(bodies20[-1])
    prev_max_body = float(np.max(bodies20[:-1])) if win20 > 1 else 0.0
    is_20bar_max_body = last_body >= prev_max_body and last_body >= 1.6 * atr_val
    b0 = recent_bars[-1] if recent_bars else None
    has_bad_ft = b0 is not None and ("BAD_FT" in b0.micro_tags)

    if trend_bars_count >= 15 and (is_20bar_max_body or (b0 is not None and "SURPRISE_BAR" in b0.micro_tags)):
        # CODE-11-06 exception: fresh Spike / tight channel with continuous open gaps & NO bad FT is measuring, not exhaustion
        if cycle in ("SPIKE_BULL", "SPIKE_BEAR", "TIGHT_BULL_CHANNEL", "TIGHT_BEAR_CHANNEL") and has_continuous_open_gaps and not has_bad_ft:
            gap_class = "MEASURING"
        else:
            flags.append("CLIMAX_EXHAUSTION_RISK")
            flags.append("CHANNEL_20BAR_CLIMAX")
            gap_class = "EXHAUSTION_CONFIRMED" if has_bad_ft else "EXHAUSTION_RISK"
            if has_bad_ft or trend_bars_count >= 20:
                flags.append("EXHAUSTION_GAP_ALERT")

    # 6. Opening gap extended / reversal filter (STK-NEV-002, CODE-48-02)
    gap_dist_ema = abs(o[-1] - e[-1]) / atr_val
    if abs(o[-1] - c[-2]) >= 1.0 * atr_val and gap_dist_ema > 2.5:
        flags.append("OPEN_GAP_EXTENDED")
    if len(recent_bars) >= 4:
        # Gap up followed by 3+ consecutive weak/low-closing bear bars
        if o[-4] > c[-5] + 0.5 * atr_val if n >= 5 else False:
            if all((not b.is_bull) and b.close_pos <= 0.35 for b in recent_bars[-3:]):
                flags.append("GAP_UP_BEAR_REVERSAL")
        if o[-4] < c[-5] - 0.5 * atr_val if n >= 5 else False:
            if all(b.is_bull and b.close_pos >= 0.65 for b in recent_bars[-3:]):
                flags.append("GAP_DOWN_BULL_REVERSAL")

    # Keep unique edges capped at 4 most recent
    dedup_edges = list(dict.fromkeys(open_gap_edges))[-4:]
    return gap_class, has_continuous_open_gaps, dedup_edges, flags, extra_mms


def compute_pressure_and_streaks(df: pd.DataFrame) -> tuple[float, float, list[str]]:
    """CODE-10-01, CODE-16-03, CODE-22-01, CODE-23-02: Buying/selling pressure & consecutive bar streaks."""
    n = len(df)
    if n < 5:
        return 0.0, 0.0, []
    w = min(20, n)
    o = df["open"].iloc[-w:].to_numpy(dtype=float)
    h = df["high"].iloc[-w:].to_numpy(dtype=float)
    l = df["low"].iloc[-w:].to_numpy(dtype=float)
    c = df["close"].iloc[-w:].to_numpy(dtype=float)
    rng = np.maximum(h - l, 1e-9)
    body_r = np.abs(c - o) / rng
    close_p = (c - l) / rng

    bull_strong = (c > o) & (body_r >= 0.50) & (close_p >= 0.65)
    bear_strong = (c < o) & (body_r >= 0.50) & (close_p <= 0.35)
    buy_score = float(np.mean(bull_strong) * 100.0)
    sell_score = float(np.mean(bear_strong) * 100.0)

    # Trailing streaks
    bull_tail = 0
    for i in range(w - 1, -1, -1):
        if c[i] > o[i] and body_r[i] >= 0.35:
            bull_tail += 1
        else:
            break
    bear_tail = 0
    for i in range(w - 1, -1, -1):
        if c[i] < o[i] and body_r[i] >= 0.35:
            bear_tail += 1
        else:
            break

    flags: list[str] = []
    if bear_tail >= 5:
        flags.append("FIVE_CONSEC_BEAR_BARS")
    if bull_tail >= 5:
        flags.append("FIVE_CONSEC_BULL_BARS")
    if bull_tail >= 3:
        flags.append("CONSEC_BULL_BARS_3PLUS")
    if bear_tail >= 3:
        flags.append("CONSEC_BEAR_BARS_3PLUS")
    return buy_score, sell_score, flags


def compute_tlb_bars_since(df: pd.DataFrame, ema20: pd.Series, ch_long: ChannelFit, atr_val: float) -> tuple[bool, int]:
    """CODE-21-01: Detect Trend Line / EMA20 break and count bars elapsed since break."""
    n = len(df)
    if n < 12:
        return False, 0
    lows = df["low"].to_numpy(dtype=float)
    highs = df["high"].to_numpy(dtype=float)
    ema = ema20.to_numpy(dtype=float)

    look = min(35, n)
    if ch_long.normalized_slope > 0.05:
        broke_indices = [i for i in range(n - look, n) if lows[i] < ema[i] - 0.5 * atr_val]
        if broke_indices and (n - 1 - broke_indices[-1]) <= 18:
            return True, int((n - 1) - broke_indices[0])
    elif ch_long.normalized_slope < -0.05:
        broke_indices = [i for i in range(n - look, n) if highs[i] > ema[i] + 0.5 * atr_val]
        if broke_indices and (n - 1 - broke_indices[-1]) <= 18:
            return True, int((n - 1) - broke_indices[0])
    return False, 0


def infer_opening_bar_index(df: pd.DataFrame, timeframe: str) -> Optional[int]:
    """CODE-48-01: For US equity 1H RTH bars, compute 1-based intraday bar index (1..7)."""
    if timeframe.upper() != "1H" or df.empty:
        return None
    ts_col = (
        "bar_open_utc"
        if "bar_open_utc" in df.columns
        else ("bar_close_utc" if "bar_close_utc" in df.columns else df.columns[0])
    )
    try:
        from zoneinfo import ZoneInfo

        ts = pd.to_datetime(df[ts_col].iloc[-1], utc=True).floor("s").to_pydatetime()
        et = ts.astimezone(ZoneInfo("America/New_York"))
        hour = et.hour
        if 9 <= hour <= 15:
            return hour - 8  # 09:xx -> 1, 10:xx -> 2, ..., 15:xx -> 7
    except Exception:
        return None
    return None


def compute_p1_enhanced_flags_and_mms(
    df: pd.DataFrame,
    atr: pd.Series,
    ema20: pd.Series,
    active_ch: ChannelFit,
    cycle: MarketCycle,
    always_in: AlwaysInBias,
    trend_bars_count: int,
    range_pos: float,
    recent_bars: list[BarFeature],
    pb_50_price: Optional[float],
    candidates: list[CandidatePattern],
    htf_anchors: Optional[HTFAnchors],
    opening_bar_idx: Optional[int],
) -> tuple[list[str], list[MeasuredMoveLevel]]:
    """W3-04 P1 Batch Compiled CODE-* Detectors (CODE-10/15/16/17/22/48 + TSLA overshoot vacuum guard)."""
    n = len(df)
    if n < 6 or not recent_bars:
        return [], []

    o = df["open"].to_numpy(dtype=float)
    h = df["high"].to_numpy(dtype=float)
    l = df["low"].to_numpy(dtype=float)
    c = df["close"].to_numpy(dtype=float)
    e = ema20.to_numpy(dtype=float)
    atr_val = max(float(atr.iloc[-1]), 1e-9)
    rng = np.maximum(h - l, 1e-9)
    body = np.abs(c - o)
    body_r = body / rng
    close_p = (c - l) / rng

    flags: list[str] = []
    mms: list[MeasuredMoveLevel] = []

    # 1. CODE-10-02: Close break lookback >= 20 bars
    if n >= 21:
        if c[-1] > float(np.max(h[-21:-1])):
            flags.append("CLOSE_BREAK_GE_20_BULL")
        elif c[-1] < float(np.min(l[-21:-1])):
            flags.append("CLOSE_BREAK_GE_20_BEAR")

    # 2. CODE-10-03: Positive vs Negative gap on recent pullback after breakout
    if n >= 6:
        if c[-1] > o[-1] and l[-1] > h[-4]:
            flags.append("POSITIVE_GAP_BULL")
        elif c[-1] < o[-1] and h[-1] < l[-4]:
            flags.append("POSITIVE_GAP_BEAR")
        elif c[-1] > o[-1] and l[-1] <= h[-4] and c[-1] > h[-4]:
            flags.append("NEGATIVE_GAP_BULL")
        elif c[-1] < o[-1] and h[-1] >= l[-4] and c[-1] < l[-4]:
            flags.append("NEGATIVE_GAP_BEAR")

    # 3. CODE-15-03: Give-up 3-Bar reversal breakout + automatic MM target
    if n >= 4:
        b3_bull = all(
            (c[-k] > o[-k]) and (body_r[-k] >= 0.55) and (close_p[-k] >= 0.70)
            for k in (1, 2, 3)
        ) and (c[-1] > c[-2] > c[-3])
        b3_bear = all(
            (c[-k] < o[-k]) and (body_r[-k] >= 0.55) and (close_p[-k] <= 0.30)
            for k in (1, 2, 3)
        ) and (c[-1] < c[-2] < c[-3])
        if b3_bull:
            flags.append("GIVE_UP_3BAR_BULL")
            leg = float(h[-1] - o[-3])
            if leg >= 1.2 * atr_val:
                mms.append(
                    MeasuredMoveLevel(
                        name="GIVE_UP_3BAR_BULL_MM",
                        direction="BULLISH",
                        price=round(float(h[-1] + leg), 4),
                        basis="CODE-15-03 3-bar bull give-up leg projection",
                    )
                )
        elif b3_bear:
            flags.append("GIVE_UP_3BAR_BEAR")
            leg = float(o[-3] - l[-1])
            if leg >= 1.2 * atr_val:
                mms.append(
                    MeasuredMoveLevel(
                        name="GIVE_UP_3BAR_BEAR_MM",
                        direction="BEARISH",
                        price=round(float(l[-1] - leg), 4),
                        basis="CODE-15-03 3-bar bear give-up leg projection",
                    )
                )

    # 4. CODE-15-04: Surprise Bar 5-type contextual classification (`body >= 1.8 * ATR`)
    b0_is_surprise = body[-1] >= 1.8 * atr_val
    b0_bull = c[-1] >= o[-1]
    if b0_is_surprise:
        flags.append("SURPRISE_BAR")
        pat_types = {p.pattern_type for p in candidates}
        if trend_bars_count >= 20 and (
            (b0_bull and always_in == "ALWAYS_IN_LONG") or ((not b0_bull) and always_in == "ALWAYS_IN_SHORT")
        ):
            flags.append("SURPRISE_EXHAUSTION")
        elif cycle == "TRADING_RANGE" and (
            (b0_bull and range_pos >= 0.85) or ((not b0_bull) and range_pos <= 0.15)
        ):
            flags.append("SURPRISE_TR_2ND_LEG_TRAP")
        elif ("GIVE_UP_3BAR_BULL" in flags or "GIVE_UP_3BAR_BEAR" in flags) or (
            (b0_bull and always_in == "ALWAYS_IN_SHORT") or ((not b0_bull) and always_in == "ALWAYS_IN_LONG")
        ):
            flags.append("SURPRISE_GIVE_UP")
        elif (b0_bull and "DOUBLE_BOTTOM" in pat_types) or ((not b0_bull) and "DOUBLE_TOP" in pat_types):
            flags.append("SURPRISE_DB_DT_REV")
        else:
            flags.append("SURPRISE_BO_MID")

    # 5. CODE-15-05: Weak breakout continuity warning (long leading wick >= 35%, no 2-bar body follow-through)
    upper_wick_r = (h[-1] - max(o[-1], c[-1])) / rng[-1]
    lower_wick_r = (min(o[-1], c[-1]) - l[-1]) / rng[-1]
    if n >= 20:
        if b0_bull and h[-1] > float(np.max(h[-20:-1])) and upper_wick_r >= 0.35 and body_r[-1] < 0.50:
            flags.append("WEAK_BO_EXPECT_DEEP_PB_10BAR_TR")
        elif (not b0_bull) and l[-1] < float(np.min(l[-20:-1])) and lower_wick_r >= 0.35 and body_r[-1] < 0.50:
            flags.append("WEAK_BO_EXPECT_DEEP_PB_10BAR_TR")

    # 6. CODE-16-02 / CARD-16-01: Channel Overshoot Vacuum Guard (learned directly from TSLA -1.02R blind sim!)
    # Check both current LTF fitted channel boundary AND projected 1D ChLo/ChHi anchor lines.
    ch_lo_refs = []
    ch_hi_refs = []
    if cycle in ("BROAD_BEAR_CHANNEL", "TIGHT_BEAR_CHANNEL", "BROAD_BULL_CHANNEL", "TIGHT_BULL_CHANNEL"):
        ch_lo_refs.append(float(active_ch.lower_end))
        ch_hi_refs.append(float(active_ch.upper_end))
    if htf_anchors is not None:
        for anc in htf_anchors.anchor_lines:
            lbl_up = anc.label.upper()
            if anc.kind == "1D_CHANNEL_LOWER" or "CHLO" in lbl_up or "CH_LO" in lbl_up or "CHANNEL_LOW" in lbl_up:
                ch_lo_refs.append(float(anc.price))
            elif anc.kind == "1D_CHANNEL_UPPER" or "CHHI" in lbl_up or "CH_HI" in lbl_up or "CHANNEL_HIGH" in lbl_up:
                ch_hi_refs.append(float(anc.price))

    if ch_lo_refs and (not b0_bull) and (body[-1] >= 1.35 * atr_val or b0_is_surprise):
        ref_lo = min(ch_lo_refs)
        if c[-1] < ref_lo - 0.25 * atr_val:
            flags.append("CHANNEL_OVERSHOOT_VACUUM_BEAR")
    if ch_hi_refs and b0_bull and (body[-1] >= 1.35 * atr_val or b0_is_surprise):
        ref_hi = max(ch_hi_refs)
        if c[-1] > ref_hi + 0.25 * atr_val:
            flags.append("CHANNEL_OVERSHOOT_VACUUM_BULL")

    # 7. CODE-17-02: First break of a Micro Channel (high-probability with-trend entry)
    if n >= 6:
        prev_bull_mc = all(l[i] >= l[i - 1] - 0.03 * atr_val for i in range(n - 4, n - 1)) and (
            c[-2] > c[-5] + 0.8 * atr_val
        )
        if prev_bull_mc and l[-1] < l[-2]:
            flags.append("FIRST_MC_BREAK_BUY")
        prev_bear_mc = all(h[i] <= h[i - 1] + 0.03 * atr_val for i in range(n - 4, n - 1)) and (
            c[-2] < c[-5] - 0.8 * atr_val
        )
        if prev_bear_mc and h[-1] > h[-2]:
            flags.append("FIRST_MC_BREAK_SELL")

    # 8. CODE-22-04: 50% PB + EMA20 confluence (high-score 2nd entry zone)
    if pb_50_price is not None and cycle != "TRADING_RANGE":
        near_pb50 = abs(c[-1] - pb_50_price) <= 0.45 * atr_val
        near_ema = abs(c[-1] - e[-1]) <= 0.45 * atr_val
        if near_pb50 and near_ema:
            flags.append("PB50_EMA20_CONFLUENCE")

    # 9. CODE-48-01 / CODE-48-03: US Equity 1H intraday open range & mid-session trend window
    if opening_bar_idx is not None:
        if opening_bar_idx == 1 and (h[-1] - l[-1]) >= 1.6 * atr_val:
            flags.append("HIGH_OPEN_RANGE_TR_RISK")
        elif opening_bar_idx == 4 and cycle == "TRADING_RANGE":
            flags.append("IMMINENT_TREND_WINDOW")

    return flags, mms


def _has_local_always_in_thrust(
    df: pd.DataFrame,
    ema20: pd.Series,
    direction: Literal["BULL", "BEAR"],
    recent_bars: Optional[list[BarMicroDetail]] = None,
) -> bool:
    """CARD-11-04 / CARD-13-01 / CARD-46-05: In a Broad Channel or TR, require 3 consecutive strong trend bars on the trend side of EMA20 for local Always-In."""
    if len(df) < 3:
        return False
    last_close = float(df["close"].iloc[-1])
    last_ema = float(ema20.iloc[-1])
    if direction == "BULL" and last_close < last_ema:
        return False
    if direction == "BEAR" and last_close > last_ema:
        return False

    if recent_bars and len(recent_bars) >= 3:
        last3 = recent_bars[-3:]
        if direction == "BULL":
            return all(b.is_bull and b.body_ratio >= 0.55 and b.close_pos >= 0.70 for b in last3)
        return all((not b.is_bull) and b.body_ratio >= 0.55 and b.close_pos <= 0.30 for b in last3)

    tail = df.iloc[-3:]
    for _, row in tail.iterrows():
        hi, lo, op, cl = float(row["high"]), float(row["low"]), float(row["open"]), float(row["close"])
        rng = max(hi - lo, 1e-9)
        body_ratio = abs(cl - op) / rng
        close_pos = (cl - lo) / rng
        if direction == "BULL":
            if not (cl > op and body_ratio >= 0.55 and close_pos >= 0.70):
                return False
        else:
            if not (cl < op and body_ratio >= 0.55 and close_pos <= 0.30):
                return False
    return True


def _infer_always_in(
    channel: ChannelFit,
    df: pd.DataFrame,
    ema20: pd.Series,
    recent_bars: Optional[list[BarMicroDetail]] = None,
) -> AlwaysInBias:
    if channel.classification in ("SPIKE_BULL", "TIGHT_BULL_CHANNEL"):
        return "ALWAYS_IN_LONG"
    if channel.classification in ("SPIKE_BEAR", "TIGHT_BEAR_CHANNEL"):
        return "ALWAYS_IN_SHORT"
    if channel.classification == "BROAD_BULL_CHANNEL":
        return "ALWAYS_IN_LONG" if _has_local_always_in_thrust(df, ema20, "BULL", recent_bars) else "NEUTRAL"
    if channel.classification == "BROAD_BEAR_CHANNEL":
        return "ALWAYS_IN_SHORT" if _has_local_always_in_thrust(df, ema20, "BEAR", recent_bars) else "NEUTRAL"
    # Trading Range: only genuine 3-bar give-up thrust qualifies as local Always-In
    if _has_local_always_in_thrust(df, ema20, "BULL", recent_bars):
        return "ALWAYS_IN_LONG"
    if _has_local_always_in_thrust(df, ema20, "BEAR", recent_bars):
        return "ALWAYS_IN_SHORT"
    return "NEUTRAL"


_SEGMENT_LABEL_ZH: dict[str, str] = {
    "SPIKE_BULL": "多头急速",
    "SPIKE_BEAR": "空头急速",
    "TIGHT_BULL_CHANNEL": "多头窄通道",
    "TIGHT_BEAR_CHANNEL": "空头窄通道",
    "BROAD_BULL_CHANNEL": "多头宽通道",
    "BROAD_BEAR_CHANNEL": "空头宽通道",
    "TRADING_RANGE": "震荡区间",
}


def extract_open_gap_anchors(df: pd.DataFrame, lookback: int = 24) -> list[OpenGapAnchor]:
    """Return strictly causal unfilled gaps with exact origin bar_idx (prevents leftward backfilling)."""
    n = len(df)
    if n < 3:
        return []
    h = df["high"].to_numpy(dtype=float)
    l = df["low"].to_numpy(dtype=float)
    scan_start = max(1, n - lookback)
    anchors: list[OpenGapAnchor] = []
    seen_prices: set[float] = set()

    for i in range(scan_start, n):
        # 1. Traditional adjacent open gap (bar[i] vs bar[i-1])
        if l[i] > h[i - 1] and float(np.min(l[i:])) > h[i - 1]:
            p = round(float(h[i - 1]), 4)
            if p not in seen_prices:
                seen_prices.add(p)
                anchors.append(
                    OpenGapAnchor(bar_idx=i - 1, price=p, edge_low=p, edge_high=round(float(l[i]), 4), direction="UP")
                )
        elif h[i] < l[i - 1] and float(np.max(h[i:])) < l[i - 1]:
            p = round(float(l[i - 1]), 4)
            if p not in seen_prices:
                seen_prices.add(p)
                anchors.append(
                    OpenGapAnchor(bar_idx=i - 1, price=p, edge_low=round(float(h[i]), 4), edge_high=p, direction="DOWN")
                )
        # 2. 3-bar micro/breakout gap (bar[i] vs bar[i-2])
        if i >= 2:
            if l[i] > h[i - 2] and float(np.min(l[i:])) > h[i - 2]:
                p = round(float(h[i - 2]), 4)
                if p not in seen_prices:
                    seen_prices.add(p)
                    anchors.append(
                        OpenGapAnchor(bar_idx=i - 2, price=p, edge_low=p, edge_high=round(float(l[i]), 4), direction="UP")
                    )
            elif h[i] < l[i - 2] and float(np.max(h[i:])) < l[i - 2]:
                p = round(float(l[i - 2]), 4)
                if p not in seen_prices:
                    seen_prices.add(p)
                    anchors.append(
                        OpenGapAnchor(bar_idx=i - 2, price=p, edge_low=round(float(h[i]), 4), edge_high=p, direction="DOWN")
                    )

    return anchors[-4:]


def _is_expanding_trading_range(sub_df: pd.DataFrame) -> bool:
    """True when second half of a TRADING_RANGE segment expands both high and low wider than first half."""
    w = len(sub_df)
    if w < 14:
        return False
    mid = w // 2
    h1, l1 = float(sub_df["high"].iloc[:mid].max()), float(sub_df["low"].iloc[:mid].min())
    h2, l2 = float(sub_df["high"].iloc[mid:].max()), float(sub_df["low"].iloc[mid:].min())
    r1 = max(h1 - l1, 1e-9)
    r2 = max(h2 - l2, 1e-9)
    return (r2 >= 1.22 * r1) and (h2 > h1) and (l2 < l1)


def segment_market_structure(
    df: pd.DataFrame,
    atr: pd.Series,
    ema20: pd.Series,
    max_segments: int = 4,
    swings: Optional[list[SwingPoint]] = None,
) -> list[MarketSegment]:
    """Causally partition [0..n-1] at REAL structural turning points (never fixed 25%/75% quarters)."""
    n = len(df)
    if n < 18:
        ch = fit_channel_window(df, atr, ema20, window_bars=n)
        return [
            MarketSegment(
                start_idx=0,
                end_idx=max(0, n - 1),
                cycle=ch.classification,
                local_regime=ch.classification,
                label_zh=_SEGMENT_LABEL_ZH.get(ch.classification, "震荡区间"),
            )
        ]

    min_seg_len = max(14, n // 7)
    atr_ref = max(float(atr.iloc[-1]), 1e-9)
    highs = df["high"].to_numpy(dtype=float)
    lows = df["low"].to_numpy(dtype=float)

    # 1. Gather real structural turning points: global extrema + major confirmed swings
    pivot_candidates: list[tuple[float, int]] = []
    g_lo_idx = int(np.argmin(lows))
    g_hi_idx = int(np.argmax(highs))
    total_span_px = max(float(highs[g_hi_idx] - lows[g_lo_idx]), atr_ref)
    for g_idx in (g_lo_idx, g_hi_idx):
        if min_seg_len <= g_idx <= n - min_seg_len:
            pivot_candidates.append((total_span_px * 2.0, g_idx))

    if swings:
        for k in range(1, len(swings) - 1):
            prev_s, curr_s, next_s = swings[k - 1], swings[k], swings[k + 1]
            if not (min_seg_len <= curr_s.bar_idx <= n - min_seg_len):
                continue
            prom = min(abs(curr_s.price - prev_s.price), abs(curr_s.price - next_s.price))
            if prom >= 2.2 * atr_ref:
                pivot_candidates.append((prom, curr_s.bar_idx))

    # Pick up to 3 most prominent well-spaced structural split points
    pivot_candidates.sort(key=lambda item: (-item[0], item[1]))
    chosen_splits: list[int] = []
    for _, idx in pivot_candidates:
        if all(abs(idx - ex) >= min_seg_len for ex in chosen_splits):
            chosen_splits.append(idx)
        if len(chosen_splits) >= 3:
            break

    edges = [0] + sorted(chosen_splits) + [n - 1]

    raw_segs: list[MarketSegment] = []
    for k in range(len(edges) - 1):
        s_idx = edges[k]
        e_idx = edges[k + 1]
        if e_idx - s_idx < 5:
            continue
        sub_df = df.iloc[s_idx : e_idx + 1]
        sub_atr = atr.iloc[s_idx : e_idx + 1]
        sub_ema = ema20.iloc[s_idx : e_idx + 1]
        ch = fit_channel_window(sub_df, sub_atr, sub_ema, window_bars=len(sub_df))
        cyc = ch.classification
        local_reg: str = cyc
        lbl = _SEGMENT_LABEL_ZH.get(cyc, "震荡区间")
        if cyc == "TRADING_RANGE" and _is_expanding_trading_range(sub_df):
            local_reg = "EXPANDING_TRADING_RANGE"
            lbl = "扩张震荡区间"
        raw_segs.append(
            MarketSegment(
                start_idx=s_idx,
                end_idx=e_idx,
                cycle=cyc,
                local_regime=local_reg,
                label_zh=lbl,
            )
        )

    if not raw_segs:
        ch = fit_channel_window(df, atr, ema20, window_bars=n)
        return [
            MarketSegment(
                start_idx=0,
                end_idx=n - 1,
                cycle=ch.classification,
                local_regime=ch.classification,
                label_zh=_SEGMENT_LABEL_ZH.get(ch.classification, "震荡区间"),
            )
        ]

    # Merge adjacent segments sharing the exact same regime
    merged: list[MarketSegment] = [raw_segs[0]]
    for seg in raw_segs[1:]:
        prev = merged[-1]
        if seg.cycle == prev.cycle and seg.local_regime == prev.local_regime:
            merged[-1] = MarketSegment(
                start_idx=prev.start_idx,
                end_idx=seg.end_idx,
                cycle=prev.cycle,
                local_regime=prev.local_regime,
                label_zh=prev.label_zh,
            )
        else:
            merged.append(seg)

    if merged[-1].end_idx != n - 1:
        last = merged[-1]
        merged[-1] = MarketSegment(
            start_idx=last.start_idx,
            end_idx=n - 1,
            cycle=last.cycle,
            local_regime=last.local_regime,
            label_zh=last.label_zh,
        )
    return merged[-max_segments:]


def fit_swing_structural_lines(
    df: pd.DataFrame,
    swings: list[SwingPoint],
    atr_val: float,
    cycle: MarketCycle,
    range_low: float,
    range_high: float,
) -> list[StructuralLine]:
    """Fit causal structural lines on confirmed SwingPoints (NO forced parallel lines on TR)."""
    n = len(df)
    if n < 12:
        return []

    lines: list[StructuralLine] = []
    # Never draw diagonal parallel channel lines inside a Trading Range
    if cycle == "TRADING_RANGE":
        return lines

    win_min_low = float(df["low"].min())
    win_max_high = float(df["high"].max())
    y_lo_cap = win_min_low - 2.5 * atr_val
    y_hi_cap = win_max_high + 2.5 * atr_val

    # Use confirmed swings within the recent 75% of the visible window
    min_bar = max(0, int(n * 0.15))
    recent_swings = [s for s in swings if s.bar_idx >= min_bar]
    highs = [s for s in recent_swings if s.kind == "HIGH"]
    lows = [s for s in recent_swings if s.kind == "LOW"]

    # For SPIKE / BREAKOUT regimes, anchor a horizontal breakout level at the prior swing edge
    if cycle == "SPIKE_BULL" and len(highs) >= 1:
        ref_h = highs[-1]
        if ref_h.bar_idx < n - 2:
            lines.append(
                StructuralLine(
                    kind="BREAKOUT_LEVEL",
                    start_idx=ref_h.bar_idx,
                    start_price=round(ref_h.price, 4),
                    end_idx=n - 1,
                    end_price=round(ref_h.price, 4),
                    label=f"BO Level {ref_h.price:.2f}",
                )
            )
    elif cycle == "SPIKE_BEAR" and len(lows) >= 1:
        ref_l = lows[-1]
        if ref_l.bar_idx < n - 2:
            lines.append(
                StructuralLine(
                    kind="BREAKOUT_LEVEL",
                    start_idx=ref_l.bar_idx,
                    start_price=round(ref_l.price, 4),
                    end_idx=n - 1,
                    end_price=round(ref_l.price, 4),
                    label=f"BO Level {ref_l.price:.2f}",
                )
            )

    def _project_pair(p1: SwingPoint, p2: SwingPoint) -> Optional[tuple[int, float, int, float, float]]:
        dx = p2.bar_idx - p1.bar_idx
        if dx < 5:
            return None
        slope = (p2.price - p1.price) / float(dx)
        end_idx = n - 1
        end_price = p1.price + slope * float(end_idx - p1.bar_idx)
        if not (y_lo_cap <= end_price <= y_hi_cap):
            # Clip endpoint back to p2 if projection explodes off-screen
            end_idx = p2.bar_idx
            end_price = p2.price
        return (p1.bar_idx, p1.price, end_idx, float(end_price), float(slope))

    upper_proj = _project_pair(highs[-2], highs[-1]) if len(highs) >= 2 else None
    lower_proj = _project_pair(lows[-2], lows[-1]) if len(lows) >= 2 else None

    if upper_proj is not None and lower_proj is not None:
        u_s, u_sp, u_e, u_ep, u_slope = upper_proj
        l_s, l_sp, l_e, l_ep, l_slope = lower_proj
        # Check convergence (wedge / triangle): width shrinks >= 25% or slopes oppose
        common_start = max(u_s, l_s)
        u_at_start = u_sp + u_slope * (common_start - u_s)
        l_at_start = l_sp + l_slope * (common_start - l_s)
        start_width = u_at_start - l_at_start
        end_width = u_ep - l_ep
        is_converging = (
            start_width > 0.5 * atr_val
            and end_width > 0.0
            and (end_width <= 0.75 * start_width or (u_slope < 0 and l_slope > 0))
        )
        if is_converging:
            lines.append(
                StructuralLine(
                    kind="WEDGE_UPPER",
                    start_idx=u_s,
                    start_price=round(u_sp, 4),
                    end_idx=u_e,
                    end_price=round(u_ep, 4),
                    label="Wedge Upper",
                )
            )
            lines.append(
                StructuralLine(
                    kind="WEDGE_LOWER",
                    start_idx=l_s,
                    start_price=round(l_sp, 4),
                    end_idx=l_e,
                    end_price=round(l_ep, 4),
                    label="Wedge Lower",
                )
            )
        else:
            is_bull_ctx = cycle in ("SPIKE_BULL", "TIGHT_BULL_CHANNEL", "BROAD_BULL_CHANNEL")
            lines.append(
                StructuralLine(
                    kind="CHANNEL_LINE" if is_bull_ctx else "TRENDLINE",
                    start_idx=u_s,
                    start_price=round(u_sp, 4),
                    end_idx=u_e,
                    end_price=round(u_ep, 4),
                    label="Channel Upper" if is_bull_ctx else "Bear Trendline",
                )
            )
            lines.append(
                StructuralLine(
                    kind="TRENDLINE" if is_bull_ctx else "CHANNEL_LINE",
                    start_idx=l_s,
                    start_price=round(l_sp, 4),
                    end_idx=l_e,
                    end_price=round(l_ep, 4),
                    label="Bull Trendline" if is_bull_ctx else "Channel Lower",
                )
            )
    elif lower_proj is not None and cycle in ("SPIKE_BULL", "TIGHT_BULL_CHANNEL", "BROAD_BULL_CHANNEL"):
        l_s, l_sp, l_e, l_ep, _ = lower_proj
        lines.append(
            StructuralLine(
                kind="TRENDLINE",
                start_idx=l_s,
                start_price=round(l_sp, 4),
                end_idx=l_e,
                end_price=round(l_ep, 4),
                label="Bull Trendline",
            )
        )
    elif upper_proj is not None and cycle in ("SPIKE_BEAR", "TIGHT_BEAR_CHANNEL", "BROAD_BEAR_CHANNEL"):
        u_s, u_sp, u_e, u_ep, _ = upper_proj
        lines.append(
            StructuralLine(
                kind="TRENDLINE",
                start_idx=u_s,
                start_price=round(u_sp, 4),
                end_idx=u_e,
                end_price=round(u_ep, 4),
                label="Bear Trendline",
            )
        )

    return lines[:4]


def detect_ttr_box_and_mag20_span(
    df: pd.DataFrame,
    atr: pd.Series,
    ema20: pd.Series,
    is_ttr: bool,
    is_barbwire: bool,
    is_mag: bool,
) -> tuple[Optional[tuple[int, int, float, float]], Optional[tuple[int, int]], list[int]]:
    """Extract causal coordinates for TTR/Barbwire box, 20-bar MAG span, and climax bars."""
    n = len(df)
    highs = df["high"].to_numpy(dtype=float)
    lows = df["low"].to_numpy(dtype=float)
    opens = df["open"].to_numpy(dtype=float)
    closes = df["close"].to_numpy(dtype=float)
    ema_arr = ema20.to_numpy(dtype=float)
    atr_arr = np.maximum(atr.to_numpy(dtype=float), 1e-9)

    ttr_box: Optional[tuple[int, int, float, float]] = None
    if (is_ttr or is_barbwire) and n >= 8:
        w = min(14, n)
        s_idx = n - w
        ttr_box = (s_idx, n - 1, float(np.min(lows[s_idx:])), float(np.max(highs[s_idx:])))

    mag20_span: Optional[tuple[int, int]] = None
    if n >= 21:
        # Check uninterrupted streak on one side of EMA20 ending at n-2 (touch at n-1) or n-1
        for end_anchor in (n - 2, n - 1):
            if end_anchor < 20:
                continue
            bull_streak = 0
            bear_streak = 0
            for idx in range(end_anchor, -1, -1):
                if lows[idx] > ema_arr[idx]:
                    if bear_streak > 0:
                        break
                    bull_streak += 1
                elif highs[idx] < ema_arr[idx]:
                    if bull_streak > 0:
                        break
                    bear_streak += 1
                else:
                    break
            streak = max(bull_streak, bear_streak)
            if streak >= 20:
                mag20_span = (max(0, end_anchor - streak + 1), n - 1)
                break
        if mag20_span is None and is_mag:
            mag20_span = (max(0, n - 21), n - 1)

    climax_bars: list[int] = []
    scan_start = max(5, n - 25)
    for idx in range(scan_start, n):
        bar_rng = highs[idx] - lows[idx]
        body = abs(closes[idx] - opens[idx])
        if bar_rng >= 2.2 * atr_arr[idx] and (body / max(bar_rng, 1e-9)) >= 0.60:
            is_bull_bar = closes[idx] > opens[idx]
            prev_closes = closes[idx - 5 : idx]
            prior_aligned = (
                int(np.sum(prev_closes > ema_arr[idx - 5 : idx])) >= 4
                if is_bull_bar
                else int(np.sum(prev_closes < ema_arr[idx - 5 : idx])) >= 4
            )
            if prior_aligned:
                climax_bars.append(idx)

    return ttr_box, mag20_span, climax_bars[-3:]


def _detect_bo_pullback_and_climax_patterns(
    df: pd.DataFrame,
    swings: list[SwingPoint],
    atr_val: float,
    cycle: MarketCycle,
    trend_bars_count: int,
    is_ttr: bool,
    climax_bars: list[int],
    recent_bars: list[BarFeature],
) -> list[CandidatePattern]:
    """Detect high-frequency Brooks setups: Breakout Pullback Test, Final Flag, and Climax Reversal."""
    patterns: list[CandidatePattern] = []
    n = len(df)
    if n < 15:
        return patterns

    closes = df["close"].to_numpy(dtype=float)
    highs = df["high"].to_numpy(dtype=float)
    lows = df["low"].to_numpy(dtype=float)
    opens = df["open"].to_numpy(dtype=float)

    # 1. Breakout Pullback (BO + PB Test): confirmed swing broken 3-14 bars ago, retested within +/-0.6 ATR & holding
    highs_sw = [s for s in swings if s.kind == "HIGH" and s.bar_idx < n - 4]
    lows_sw = [s for s in swings if s.kind == "LOW" and s.bar_idx < n - 4]

    if highs_sw:
        ref_h = max(highs_sw[-3:], key=lambda s: s.price)
        bo_idx: Optional[int] = None
        for idx in range(max(ref_h.bar_idx + 1, n - 14), n - 2):
            if closes[idx] > ref_h.price + 0.35 * atr_val:
                bo_idx = idx
                break
        if bo_idx is not None:
            tail_low = float(np.min(lows[bo_idx + 1 :]))
            if (
                abs(tail_low - ref_h.price) <= 0.65 * atr_val
                and closes[-1] > ref_h.price
                and closes[-1] >= opens[-1]
            ):
                leg_h = max(float(np.max(highs[bo_idx:])) - ref_h.price, atr_val)
                patterns.append(
                    CandidatePattern(
                        pattern_type="BREAKOUT_PULLBACK_BULL",
                        scale="MESO",
                        direction_hint="BULLISH",
                        span_bars=int((n - 1) - ref_h.bar_idx),
                        confidence_geom=0.79,
                        key_points=[
                            (ref_h.bar_idx, ref_h.price, "BO_REF"),
                            (bo_idx, float(closes[bo_idx]), "BO"),
                            (n - 1, float(lows[-1]), "PB_TEST"),
                        ],
                        neckline_price=ref_h.price,
                        measured_move_target=round(float(ref_h.price + leg_h), 4),
                        description=f"Bull Breakout Pullback holding prior breakout level {ref_h.price:.4f}",
                    )
                )

    if lows_sw:
        ref_l = min(lows_sw[-3:], key=lambda s: s.price)
        bo_idx = None
        for idx in range(max(ref_l.bar_idx + 1, n - 14), n - 2):
            if closes[idx] < ref_l.price - 0.35 * atr_val:
                bo_idx = idx
                break
        if bo_idx is not None:
            tail_high = float(np.max(highs[bo_idx + 1 :]))
            if (
                abs(tail_high - ref_l.price) <= 0.65 * atr_val
                and closes[-1] < ref_l.price
                and closes[-1] <= opens[-1]
            ):
                leg_h = max(ref_l.price - float(np.min(lows[bo_idx:])), atr_val)
                patterns.append(
                    CandidatePattern(
                        pattern_type="BREAKOUT_PULLBACK_BEAR",
                        scale="MESO",
                        direction_hint="BEARISH",
                        span_bars=int((n - 1) - ref_l.bar_idx),
                        confidence_geom=0.79,
                        key_points=[
                            (ref_l.bar_idx, ref_l.price, "BO_REF"),
                            (bo_idx, float(closes[bo_idx]), "BO"),
                            (n - 1, float(highs[-1]), "PB_TEST"),
                        ],
                        neckline_price=ref_l.price,
                        measured_move_target=round(float(ref_l.price - leg_h), 4),
                        description=f"Bear Breakout Pullback rejecting prior breakdown level {ref_l.price:.4f}",
                    )
                )

    # 2. Final Flag Risk (trend >= 20 bars + TTR / ii compression)
    has_micro_flag = is_ttr or any("ii" in b.micro_tags or "iii" in b.micro_tags for b in recent_bars[-3:])
    if trend_bars_count >= 20 and has_micro_flag:
        if cycle in ("SPIKE_BULL", "TIGHT_BULL_CHANNEL", "BROAD_BULL_CHANNEL"):
            patterns.append(
                CandidatePattern(
                    pattern_type="FINAL_FLAG_BULL",
                    scale="MICRO",
                    direction_hint="BEARISH",
                    span_bars=min(10, n - 1),
                    confidence_geom=0.70,
                    key_points=[(n - 1, float(highs[-1]), "FINAL_FLAG")],
                    description=f"Late bull trend ({trend_bars_count} bars) tight flag / ii — watch Final Flag exhaustion",
                )
            )
        elif cycle in ("SPIKE_BEAR", "TIGHT_BEAR_CHANNEL", "BROAD_BEAR_CHANNEL"):
            patterns.append(
                CandidatePattern(
                    pattern_type="FINAL_FLAG_BEAR",
                    scale="MICRO",
                    direction_hint="BULLISH",
                    span_bars=min(10, n - 1),
                    confidence_geom=0.70,
                    key_points=[(n - 1, float(lows[-1]), "FINAL_FLAG")],
                    description=f"Late bear trend ({trend_bars_count} bars) tight flag / ii — watch Final Flag exhaustion",
                )
            )

    # 3. Climax Reversal Warning (recent climax bar within last 4 bars followed by failed FT / opposite bar)
    if climax_bars:
        cb = climax_bars[-1]
        if (n - 1) - cb in (1, 2, 3):
            cb_is_bull = closes[cb] > opens[cb]
            curr_is_opp = (closes[-1] < opens[-1]) if cb_is_bull else (closes[-1] > opens[-1])
            if curr_is_opp:
                patterns.append(
                    CandidatePattern(
                        pattern_type="CLIMAX_REVERSAL_BEAR" if cb_is_bull else "CLIMAX_REVERSAL_BULL",
                        scale="MICRO",
                        direction_hint="BEARISH" if cb_is_bull else "BULLISH",
                        span_bars=max(2, (n - 1) - cb + 1),
                        confidence_geom=0.72,
                        key_points=[
                            (cb, float(highs[cb] if cb_is_bull else lows[cb]), "CLIMAX"),
                            (n - 1, float(closes[-1]), "REV"),
                        ],
                        description=f"{'Buy' if cb_is_bull else 'Sell'} climax exhaustion with failed follow-through",
                    )
                )

    return patterns


def analyze_bpa_structure(
    df_htf: pd.DataFrame,
    df_ltf: pd.DataFrame,
    symbol: str,
    htf_timeframe: str = "4h",
    ltf_timeframe: str = "15m",
    context_bars: int = 140,
    spread_estimate: float = 0.0,
    commission_bps: float = 4.0,
    htf_anchors: Optional[HTFAnchors] = None,
    days_to_earnings: Optional[int] = None,
    is_etf: bool = False,
    fbo_consecutive_losses: int = 0,
    min_bars_required: int = 10,
) -> BPAStructureSnapshot:
    """Run complete Layer-1 Al Brooks Price Action deterministic analysis (P0 V2.2.1 compiled)."""
    if len(df_ltf) < min_bars_required or len(df_htf) < min(5, min_bars_required):
        raise BPAEngineError(
            "ERR-F03-001",
            f"Insufficient history for {symbol}: ltf={len(df_ltf)}, htf={len(df_htf)} (min={min_bars_required})",
        )

    ltf = df_ltf.iloc[-context_bars:].copy().reset_index(drop=False)
    htf = df_htf.iloc[-120:].copy().reset_index(drop=False)

    atr_ltf = compute_atr(ltf, 20)
    atr_htf = compute_atr(htf, 20)
    ema_ltf = compute_ema(ltf["close"], 20)
    ema_htf = compute_ema(htf["close"], 20)

    raw_atr_val = float(atr_ltf.iloc[-1])
    if not math.isfinite(raw_atr_val) or raw_atr_val <= 0.0:
        raise BPAEngineError("ERR-F03-002", f"Invalid ATR(20)={raw_atr_val} for {symbol} {ltf_timeframe}")
    atr_val = max(raw_atr_val, 1e-9)

    # Multi-window channel analysis: 55-bar active window & 120-bar macro-context window
    ch_short = fit_channel_window(ltf, atr_ltf, ema_ltf, window_bars=min(55, len(ltf)))
    ch_long = fit_channel_window(ltf, atr_ltf, ema_ltf, window_bars=min(120, len(ltf)))
    htf_ch = fit_channel_window(htf, atr_htf, ema_htf, window_bars=min(60, len(htf)))

    # Select active channel: prefer spike/tight recent channel, else longer structural channel
    if ch_short.classification in ("SPIKE_BULL", "SPIKE_BEAR", "TIGHT_BULL_CHANNEL", "TIGHT_BEAR_CHANNEL"):
        active_ch = ch_short
    elif ch_long.classification != "TRADING_RANGE" and abs(ch_long.normalized_slope) > abs(ch_short.normalized_slope):
        active_ch = ch_long
    else:
        active_ch = ch_short

    always_in = _infer_always_in(active_ch, ltf, ema_ltf)
    is_barbwire = detect_barbwire(ltf, atr_ltf, ema_ltf)
    is_mag = detect_mag_20_gap_bar(ltf, ema_ltf)
    is_ttr = detect_ttr_low_space(ltf)
    is_micro_ch, micro_dir = detect_micro_channel(ltf)

    # Dual-scale causal swings (zero look-ahead) + Major HL/LH upgrade with causal origin bar_idx
    meso_swings = detect_causal_swings(ltf, atr_ltf, atr_mult=1.7, scale="MESO")
    macro_swings = detect_causal_swings(ltf, atr_ltf, atr_mult=3.2, scale="MACRO")
    major_hl_meso, major_lh_meso = mark_major_swings(ltf, meso_swings, atr_ltf)
    major_hl_macro, major_lh_macro = mark_major_swings(ltf, macro_swings, atr_ltf)
    major_hl_price = major_hl_meso if major_hl_meso is not None else major_hl_macro
    major_lh_price = major_lh_meso if major_lh_meso is not None else major_lh_macro

    hl_src = meso_swings if major_hl_meso is not None else macro_swings
    lh_src = meso_swings if major_lh_meso is not None else macro_swings
    major_hl_swings = [s for s in hl_src if s.kind == "LOW" and s.is_major]
    major_lh_swings = [s for s in lh_src if s.kind == "HIGH" and s.is_major]
    major_hl_bar_idx = major_hl_swings[-1].bar_idx if major_hl_swings else None
    major_lh_bar_idx = major_lh_swings[-1].bar_idx if major_lh_swings else None

    # V3.1 Unified causal segments at real structural turning points + TR start index (single source of truth)
    segments = segment_market_structure(
        ltf,
        atr_ltf,
        ema_ltf,
        swings=macro_swings if len(macro_swings) >= 3 else meso_swings,
    )
    tr_start_idx: Optional[int] = None
    if segments and segments[-1].cycle == "TRADING_RANGE":
        tr_start_idx = segments[-1].start_idx
    elif active_ch.classification == "TRADING_RANGE":
        tr_start_idx = max(0, len(ltf) - min(65, len(ltf)))

    # Range reference unified with causal TR start when in TRADING_RANGE (never leaks earlier trend bars!)
    if active_ch.classification == "TRADING_RANGE" and tr_start_idx is not None and (len(ltf) - tr_start_idx) >= 15:
        range_slice = ltf.iloc[tr_start_idx:]
    else:
        range_slice = ltf.iloc[-min(80, len(ltf)) :]
    range_high = float(range_slice["high"].max())
    range_low = float(range_slice["low"].min())
    current_price = float(ltf["close"].iloc[-1])
    range_pos = float(np.clip((current_price - range_low) / max(range_high - range_low, 1e-9), 0.0, 1.0))

    # Trendline break detection + bars elapsed (CODE-21-01)
    has_tlb, tlb_bars_since = compute_tlb_bars_since(ltf, ema_ltf, ch_long, atr_val)

    # Aggregate candidate geometric patterns across all scales
    candidates: list[CandidatePattern] = []
    bo_candidates, measured_moves = _detect_breakout_candidates(ltf, atr_ltf, range_low, range_high)
    candidates.extend(bo_candidates)
    candidates.extend(_detect_swing_patterns(ltf, meso_swings, atr_val, ema_ltf, scale="MESO"))
    candidates.extend(_detect_swing_patterns(ltf, macro_swings, atr_val, ema_ltf, scale="MACRO"))
    candidates.extend(_detect_failed_tr_breakout(ltf, active_ch, atr_val, range_low, range_high))

    # Deduplicate same pattern_type keeping highest confidence
    dedup: dict[str, CandidatePattern] = {}
    for cand in candidates:
        existing = dedup.get(cand.pattern_type)
        if existing is None or cand.confidence_geom > existing.confidence_geom:
            dedup[cand.pattern_type] = cand
    final_candidates = list(dedup.values())

    bar_counts = compute_bar_counting(ltf, ema_ltf, always_in, lookback=35)
    recent_bars = _build_recent_bar_features(
        ltf, atr_ltf, bar_counts, tail_n=16, cycle=active_ch.classification
    )

    latest_count: Optional[str] = None
    for b in reversed(recent_bars[-5:]):
        if b.bar_count_tag:
            latest_count = f"{b.bar_count_tag}@{b.label}"
            break

    # P0 Compiled V2.2 Metrics & Flags
    pb_metrics = compute_trend_and_pullback_metrics(ltf, ema_ltf, meso_swings, active_ch.classification)
    is_stairs = detect_stairs_pattern(ltf, meso_swings, active_ch.classification)
    gap_class, has_cont_gaps, open_gap_edges, gap_flags, gap_mms = classify_gaps_and_climax(
        ltf,
        atr_ltf,
        ema_ltf,
        active_ch.classification,
        pb_metrics["trend_bars_count"],
        recent_bars,
    )
    open_gap_anchors = extract_open_gap_anchors(ltf)
    measured_moves.extend(gap_mms)
    buy_score, sell_score, streak_flags = compute_pressure_and_streaks(ltf)
    opening_bar_idx = infer_opening_bar_index(ltf, ltf_timeframe)

    structural_lines = fit_swing_structural_lines(
        ltf,
        meso_swings if len(meso_swings) >= 3 else macro_swings,
        atr_val,
        active_ch.classification,
        range_low,
        range_high,
    )
    ttr_box, mag20_span, climax_bars = detect_ttr_box_and_mag20_span(
        ltf, atr_ltf, ema_ltf, is_ttr=is_ttr, is_barbwire=is_barbwire, is_mag=is_mag
    )
    extra_patterns = _detect_bo_pullback_and_climax_patterns(
        df=ltf,
        swings=meso_swings if len(meso_swings) >= 2 else macro_swings,
        atr_val=atr_val,
        cycle=active_ch.classification,
        trend_bars_count=pb_metrics["trend_bars_count"],
        is_ttr=is_ttr,
        climax_bars=climax_bars,
        recent_bars=recent_bars,
    )
    for cand in extra_patterns:
        existing = dedup.get(cand.pattern_type)
        if existing is None or cand.confidence_geom > existing.confidence_geom:
            dedup[cand.pattern_type] = cand
    final_candidates = list(dedup.values())

    p1_flags, p1_mms = compute_p1_enhanced_flags_and_mms(
        df=ltf,
        atr=atr_ltf,
        ema20=ema_ltf,
        active_ch=active_ch,
        cycle=active_ch.classification,
        always_in=always_in,
        trend_bars_count=pb_metrics["trend_bars_count"],
        range_pos=range_pos,
        recent_bars=recent_bars,
        pb_50_price=pb_metrics["pb_50_price"],
        candidates=final_candidates,
        htf_anchors=htf_anchors,
        opening_bar_idx=opening_bar_idx,
    )
    measured_moves.extend(p1_mms)

    # Assemble standardized active_flags for F04 Router & F05 Validator
    active_flags: list[str] = []
    if is_barbwire:
        active_flags.append("BARBWIRE")
    if is_ttr:
        active_flags.extend(["TTR_NO_TRADE", "TTR_DETECTED"])
    if is_mag:
        active_flags.append("MAG_20")
    if has_tlb:
        active_flags.append("TRENDLINE_BREAK")
        if tlb_bars_since >= 10:
            active_flags.append("TLB_GE_10_BARS")
    if is_micro_ch:
        active_flags.append("MICRO_CHANNEL")
        if micro_dir:
            active_flags.append(f"MICRO_CHANNEL_{micro_dir}")
    if is_stairs:
        active_flags.append("STAIRS_PATTERN")
    if active_ch.channel_type_uncertain:
        active_flags.append("CHANNEL_UNCERTAIN_DEFAULT_TIGHT")
    if pb_metrics["trend_bars_count"] >= 20:
        active_flags.append("TREND_BARS_GE_20")
    if pb_metrics["is_endless_pullback"]:
        active_flags.extend(["ENDLESS_PULLBACK", "PULLBACK_GE_20_TR_BIAS"])
    if 0.45 <= pb_metrics["pb_depth_ratio"] <= 0.55 and active_ch.classification != "TRADING_RANGE":
        active_flags.extend(["NEAR_50PCT_PB", "PB_50_PCT"])
    elif pb_metrics["pb_depth_ratio"] >= 0.667 and active_ch.classification != "TRADING_RANGE":
        active_flags.extend(["PB_TWO_THIRDS_50_50", "DEEP_PULLBACK"])
    if active_ch.classification == "TRADING_RANGE":
        if range_pos <= 0.35 or range_pos >= 0.65:
            active_flags.append("NEAR_TR_EXTREME")
        if pb_metrics["pullback_bars_count"] >= 20:
            active_flags.append("BOM_50_50")
        # CODE-26-02: TR 2nd Leg Trap (strong trend bar closing at outer TR edge)
        if recent_bars and (
            ("STRONG_BULL_TREND_BAR" in recent_bars[-1].micro_tags and range_pos >= 0.85)
            or ("STRONG_BEAR_TREND_BAR" in recent_bars[-1].micro_tags and range_pos <= 0.15)
        ):
            active_flags.append("TR_2ND_LEG_TRAP")

    # CODE-23-01: Final Flag Risk (trend >= 20 + ii/TTR)
    if pb_metrics["trend_bars_count"] >= 20 and (
        is_ttr or any("ii" in b.micro_tags or "iii" in b.micro_tags for b in recent_bars[-3:])
    ):
        active_flags.append("FINAL_FLAG_RISK")

    # CODE-24-01: Bad Wedge Continuation inside Tight Channel / Small Pullback Trend
    if any(c.pattern_type in ("WEDGE_TOP", "WEDGE_BOTTOM") for c in final_candidates):
        active_flags.append("WEDGE_3PUSH")
        if (
            active_ch.classification in ("SPIKE_BULL", "SPIKE_BEAR", "TIGHT_BULL_CHANNEL", "TIGHT_BEAR_CHANNEL")
            or has_cont_gaps
        ):
            active_flags.append("BAD_WEDGE_CONTINUATION")

    # V2.3 pattern flags feeding F04 112-card router
    if any(c.pattern_type in ("BREAKOUT_PULLBACK_BULL", "BREAKOUT_PULLBACK_BEAR") for c in final_candidates):
        active_flags.append("BREAKOUT_PULLBACK")
    if open_gap_edges:
        active_flags.append("OPEN_GAP_MAGNET")
    if climax_bars:
        active_flags.append("CLIMAX_BAR_DETECTED")

    if recent_bars:
        for tag in ("ii", "ioi", "iii", "OB_TRAP", "BAD_FT", "IMPLIED_PB_BULL", "IMPLIED_PB_BEAR", "SURPRISE_BAR"):
            if tag in recent_bars[-1].micro_tags:
                active_flags.append(tag)
        if any(t in recent_bars[-1].micro_tags for t in ("ii", "ioi", "iii", "INSIDE", "OUTSIDE")):
            active_flags.append("MICRO_COMBO_DETECTED")
        if any(t in recent_bars[-1].micro_tags for t in ("STRONG_BULL_SIG", "STRONG_BEAR_SIG", "BULL_REVERSAL_BAR", "BEAR_REVERSAL_BAR")):
            active_flags.append("EVAL_SIGNAL_BAR")

    active_flags.extend(gap_flags)
    active_flags.extend(streak_flags)
    active_flags.extend(p1_flags)
    if (not is_etf) and days_to_earnings is not None and (-1 <= days_to_earnings <= 3):
        active_flags.append("EARNINGS_BLACKOUT_ACTIVE")
    if fbo_consecutive_losses >= 2:
        active_flags.append("TR_FBO_DOUBLE_LOSS_LOCK")

    # Deduplicate preserving order
    active_flags = list(dict.fromkeys(active_flags))

    # Timestamp string
    ts_col = "bar_close_utc" if "bar_close_utc" in ltf.columns else ltf.columns[0]
    as_of_val = ltf[ts_col].iloc[-1]
    as_of_iso = as_of_val.isoformat() if hasattr(as_of_val, "isoformat") else str(as_of_val)

    return BPAStructureSnapshot(
        symbol=symbol,
        htf_timeframe=htf_timeframe,
        ltf_timeframe=ltf_timeframe,
        as_of_iso=as_of_iso,
        current_price=current_price,
        atr_20_ltf=float(atr_val),
        atr_20_htf=float(atr_htf.iloc[-1]),
        ema20_ltf=float(ema_ltf.iloc[-1]),
        ema20_htf=float(ema_htf.iloc[-1]),
        htf_market_cycle=htf_ch.classification,
        ltf_market_cycle=active_ch.classification,
        always_in=always_in,
        is_barbwire=is_barbwire,
        is_mag_20_gap_bar=is_mag,
        has_trendline_break=has_tlb,
        range_high=range_high,
        range_low=range_low,
        range_position_pct=range_pos,
        active_channel=active_ch,
        macro_swings=macro_swings,
        meso_swings=meso_swings,
        candidate_patterns=final_candidates,
        measured_moves=measured_moves,
        latest_bar_count=latest_count,
        recent_bars=recent_bars,
        spread_estimate=spread_estimate,
        commission_bps=commission_bps,
        trend_bars_count=pb_metrics["trend_bars_count"],
        pullback_bars_count=pb_metrics["pullback_bars_count"],
        is_endless_pullback=pb_metrics["is_endless_pullback"],
        is_ttr_low_space=is_ttr,
        is_micro_channel=is_micro_ch,
        is_stairs_pattern=is_stairs,
        has_continuous_open_gaps=has_cont_gaps,
        gap_classification=gap_class,
        pb_depth_ratio=pb_metrics["pb_depth_ratio"],
        pb_50_price=pb_metrics["pb_50_price"],
        pb_618_price=pb_metrics["pb_618_price"],
        major_hl_price=major_hl_price,
        major_lh_price=major_lh_price,
        major_hl_bar_idx=major_hl_bar_idx,
        major_lh_bar_idx=major_lh_bar_idx,
        open_gap_edges=open_gap_edges,
        open_gap_anchors=open_gap_anchors,
        tr_start_idx=tr_start_idx,
        buying_pressure_score=buy_score,
        selling_pressure_score=sell_score,
        tlb_bars_since=tlb_bars_since,
        days_to_earnings=days_to_earnings,
        is_etf=is_etf,
        fbo_consecutive_losses=fbo_consecutive_losses,
        opening_bar_index=opening_bar_idx,
        active_flags=active_flags,
        htf_anchors=htf_anchors,
        segments=segments,
        structural_lines=structural_lines,
        climax_bars=climax_bars,
        ttr_box=ttr_box,
        mag20_span=mag20_span,
    )
