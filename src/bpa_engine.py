"""Layer 1: Deterministic Al Brooks Price Action (BPA) math & geometry engine.

All algorithms are strictly causal (zero look-ahead bias) and designed for wide
time spans (from 5-bar micro setups to 180-bar channels, double tops/bottoms,
wedges, and Head & Shoulders / Major Trend Reversals).
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from typing import Literal, Optional

import numpy as np
import pandas as pd

from src.schemas import (
    MM_BASIS_CONFIRMED_PATTERN,
    MM_BASIS_CONFIRMED_PATTERN_FULL,
    MM_BASIS_GAP_BREAKOUT,
    MM_BASIS_PRIOR_TR_BREAKOUT,
    AlwaysInBias,
    BarFeature,
    BPAStructureSnapshot,
    CandidatePattern,
    ChannelFit,
    GapClassification,
    HorizontalKeyLevel,
    HTFAnchors,
    MarketCycle,
    MarketSegment,
    MeasuredMoveLevel,
    OpenGapAnchor,
    StructuralLine,
    StructuralOverlay,
    SwingPoint,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class EngineThresholds:
    """Centralized, auditable thresholds for P3 ±35% sensitivity scans (no buried magic numbers)."""

    tr_total_drift_atr: float = 2.2
    tr_efficiency_max: float = 0.34
    tr_pullback_min: float = 0.55
    tr_overlap_min: float = 0.45
    expanding_tr_ratio: float = 1.22
    pivot_prominence_atr: float = 2.2
    cluster_tol_atr: float = 0.50
    db_tol_atr: float = 1.25
    db_tol_leg_ratio: float = 0.20
    db_leg_min_atr_1d: float = 2.2
    db_leg_min_atr_ltf: float = 1.5
    db_dev_bounce_ratio: float = 0.42
    db_confirm_atr: float = 0.15
    tr_full_swing_ratio: float = 0.70
    # Decoupled fixed absolute uncertainty band around canonical tr_efficiency_max (does NOT drift when tr_efficiency_max is perturbed!)
    tr_efficiency_uncertain_center: float = 0.34
    tr_efficiency_uncertain_halfwidth: float = 0.07
    # Tight vs Broad Channel Brooks criteria (overlap + EMA20 touch & wrong-side close streak)
    tight_ema_side_min: float = 0.78
    tight_ema_touch_max: float = 0.32
    tight_wrong_ema_streak_max: int = 4
    tight_overlap_max: float = 0.62
    # Structural segmentation & regime-transition thresholds (auditable under ±35% sensitivity scans)
    v_reversal_pb_min: float = 0.65
    gap_split_min_atr: float = 1.8
    interior_tr_min_bars: int = 22
    interior_tr_max_width_atr: float = 3.6
    leading_shelf_ema_min: float = 0.88
    terminal_tr_min_bars: int = 16
    terminal_tr_max_drift_atr: float = 1.35
    terminal_tr_max_width_atr: float = 4.8
    # Core TR density/multi-touch, causal frozen breakout buffer & independent nested overlay thresholds
    tr_outlier_spike_atr: float = 0.95
    tr_breakout_buffer_atr: float = 0.15
    tr_freeze_max_bars: int = 20
    tr_flat_max_width_atr: float = 4.6
    tr_flat_max_slope: float = 0.025
    nested_tr_max_width_atr: float = 5.8
    nested_tr_max_seed_spike_atr: float = 1.50
    nested_tr_max_touch_zone_atr: float = 0.80
    nested_tr_min_fill_ratio: float = 0.85
    pre_gap_tr_max_trailing_bo_bars: int = 10
    prior_tr_touch_zone_max_atr: float = 0.65
    prior_tr_max_slope_atr: float = 0.055
    prior_tr_max_drift_atr: float = 1.65
    # Stage 2 Key Level 5-state machine & 3-step polarity-flip thresholds (Spec Section 1.5)
    key_level_zone_atr: float = 0.45
    key_level_reaction_min_atr: float = 1.0
    key_level_reaction_window_bars: int = 5
    key_level_break_close_atr: float = 0.25
    key_level_approach_atr: float = 0.75
    key_level_min_gap_bars: int = 5
    key_level_signal_min_range_atr: float = 0.45
    key_level_signal_close_pos: float = 0.65


DEFAULT_THRESHOLDS = EngineThresholds()


class BPAEngineError(RuntimeError):
    """Structured Layer-1 engine error carrying SPEC error codes (ERR-F03-001/002)."""

    def __init__(self, error_code: str, message: str):
        super().__init__(f"[{error_code}] {message}")
        self.error_code = error_code
        self.message = message


def compute_atr(df: pd.DataFrame, period: int = 20) -> pd.Series:
    """Strictly causal Wilder ATR(20) seeded by SMA(period) (no bfill, no bar-0 36% seed dominance).

    For bars 0..period-1: causal expanding mean of finite TR values so early bars have equal weight.
    For bars >= period: exact Wilder recurrence `atr[i] = ((period - 1) * atr[i-1] + tr[i]) / period`.
    """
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
    tr_vals = tr.to_numpy(dtype=float)
    n = len(tr_vals)
    out = np.full(n, np.nan, dtype=float)
    alpha = 1.0 / float(max(period, 1))
    valid_sum = 0.0
    valid_cnt = 0
    seeded = False
    prev_val = np.nan

    for i in range(n):
        v = float(tr_vals[i])
        if not math.isfinite(v):
            out[i] = prev_val if seeded else np.nan
            continue
        if not seeded:
            valid_sum += v
            valid_cnt += 1
            cur = valid_sum / float(valid_cnt)
            out[i] = cur
            prev_val = cur
            if valid_cnt >= period:
                seeded = True
        else:
            prev_val = (1.0 - alpha) * prev_val + alpha * v
            out[i] = prev_val

    return pd.Series(out, index=df.index, dtype=float)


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

    Uses strictly causal previous-bar ATR (`atr[t - 1]`) so a large reversal bar at `t`
    cannot inflate its own confirmation threshold. Leading NaN / zero ATR bars safely
    track extremes without emitting spurious swings.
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
    extreme_high = float(highs[0]) if math.isfinite(highs[0]) else -math.inf
    extreme_low = float(lows[0]) if math.isfinite(lows[0]) else math.inf
    high_idx = 0
    low_idx = 0
    h_count = 0
    l_count = 0
    prefix = "M_" if scale == "MACRO" else ""

    for i in range(1, n):
        hi_i = float(highs[i])
        lo_i = float(lows[i])
        if not (math.isfinite(hi_i) and math.isfinite(lo_i)):
            continue

        prev_atr = float(atrs[i - 1])
        has_valid_thresh = math.isfinite(prev_atr) and prev_atr > 0.0
        thresh = atr_mult * prev_atr if has_valid_thresh else math.inf

        if direction == 0:
            if hi_i >= extreme_high:
                extreme_high = hi_i
                high_idx = i
            if lo_i <= extreme_low:
                extreme_low = lo_i
                low_idx = i

            if not has_valid_thresh:
                continue

            if extreme_high - lo_i >= thresh and high_idx < i:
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
                extreme_low = lo_i
            elif hi_i - extreme_low >= thresh and low_idx < i:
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
                extreme_high = hi_i

        elif direction == 1:
            if hi_i >= extreme_high:
                extreme_high = hi_i
                extreme_idx = i
            elif has_valid_thresh and (extreme_high - lo_i >= thresh):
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
                extreme_low = lo_i

        else:  # direction == -1
            if lo_i <= extreme_low:
                extreme_low = lo_i
                extreme_idx = i
            elif has_valid_thresh and (hi_i - extreme_low >= thresh):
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
                extreme_high = hi_i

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
    thresholds: EngineThresholds = DEFAULT_THRESHOLDS,
) -> ChannelFit:
    """Fit parallel channel boundaries and classify Al Brooks market cycle.

    P2 hardened:
    - Uses window median ATR (immune to single tail-bar volatility drift).
    - Uses total window drift `abs(slope) * w / atr_ref` (window-length consistent).
    - Uses close-based counter-trend pullback (immune to single-bar freak wicks).
    - Monotonic Tight vs Broad channel decision (`is_tight` -> `strict` gray-zone flag).
    - TRADING_RANGE uses real Brooks criteria: upper/lower touches + bar overlap + low drift/efficiency
      (preventing V-reversals from being misclassified as Trading Ranges).
    """
    n = len(df)
    w = min(window_bars, n)
    start_idx = n - w
    end_idx = n - 1
    sub = df.iloc[start_idx:]
    sub_ema = ema20.iloc[start_idx:]
    sub_atr = atr.iloc[start_idx:].to_numpy(dtype=float)
    finite_atr = sub_atr[np.isfinite(sub_atr) & (sub_atr > 0.0)]
    if len(finite_atr) > 0:
        atr_ref = float(np.median(finite_atr))
    else:
        last_atr = float(atr.iloc[-1]) if len(atr) > 0 and math.isfinite(float(atr.iloc[-1])) else 0.0
        atr_ref = max(last_atr, 1e-9)

    x = np.arange(w, dtype=float)
    closes = sub["close"].to_numpy(dtype=float)
    highs = sub["high"].to_numpy(dtype=float)
    lows = sub["low"].to_numpy(dtype=float)
    opens = sub["open"].to_numpy(dtype=float)

    slope = _robust_slope(x, closes)
    norm_slope = slope / atr_ref
    total_drift_atr = abs(slope) * float(w) / atr_ref

    # Parallel upper / lower envelopes at 92nd / 8th residual percentiles
    res_high = highs - slope * x
    res_low = lows - slope * x
    upper_intercept = float(np.percentile(res_high, 92))
    lower_intercept = float(np.percentile(res_low, 8))

    upper_line = slope * x + upper_intercept
    lower_line = slope * x + lower_intercept
    width_in_atr = float(max(upper_intercept - lower_intercept, 0.0) / atr_ref)

    def _count_distinct_visits(mask: np.ndarray, min_gap: int = 4, min_away: int = 2) -> int:
        """Count independent boundary visits separated by a real departure (>= min_away non-touch bars) and >= min_gap bars."""
        visits = 0
        last_visit_start = -10_000
        away_bars = min_away
        for idx_b, hit in enumerate(mask):
            if hit:
                if away_bars >= min_away and (idx_b - last_visit_start) >= min_gap:
                    visits += 1
                    last_visit_start = idx_b
                away_bars = 0
            else:
                away_bars += 1
        return visits

    touch_tol = max(0.45 * atr_ref, 0.12 * max(upper_intercept - lower_intercept, 1e-9))
    upper_touches = _count_distinct_visits(np.abs(highs - upper_line) <= touch_tol, min_gap=4, min_away=2)
    lower_touches = _count_distinct_visits(np.abs(lows - lower_line) <= touch_tol, min_gap=4, min_away=2)

    # Count alternating outer-25% boundary swings (T -> B -> T -> B):
    # Al Brooks first principle: a true Trading Range requires >= 3 alternating legs (2 legs T->B->T is a V-reversal, NOT a TR).
    # Each alternating swing mathematically guarantees >= 2 full round-trip visits without adjacent-bar clustering.
    flat_hi = float(np.percentile(highs, 95))
    flat_lo = float(np.percentile(lows, 5))
    flat_span = max(flat_hi - flat_lo, 1e-9)
    alt_top_th = flat_hi - max(0.55 * atr_ref, 0.25 * flat_span)
    alt_bot_th = flat_lo + max(0.55 * atr_ref, 0.25 * flat_span)
    alt_state: Optional[str] = None
    alt_t_visits = 0
    alt_b_visits = 0
    for i_b in range(w):
        in_t = highs[i_b] >= alt_top_th
        in_b = lows[i_b] <= alt_bot_th
        if in_t and not in_b:
            if alt_state != "T":
                alt_state = "T"
                alt_t_visits += 1
        elif in_b and not in_t:
            if alt_state != "B":
                alt_state = "B"
                alt_b_visits += 1
    alt_legs = max(0, (alt_t_visits + alt_b_visits) - 1)
    flat_upper_touches = alt_t_visits
    flat_lower_touches = alt_b_visits

    overlaps = [
        bar_overlap_ratio(highs[i - 1], lows[i - 1], highs[i], lows[i])
        for i in range(1, w)
    ]
    avg_overlap = float(np.mean(overlaps)) if overlaps else 0.0

    # Directional efficiency using robust Theil-Sen net drift (immune to single-bar closes[0] boundary jitter)
    total_range = max(float(highs.max() - lows.min()), 1e-9)
    net_move_robust = abs(slope) * float(max(w - 1, 1))
    efficiency = float(min(1.0, net_move_robust / total_range))

    # Close-based counter-trend excursion (prevents single freak wick from faking deep pullback)
    close_span = max(float(closes.max() - closes.min()), 1e-9)
    if slope >= 0:
        running_peak_c = np.maximum.accumulate(closes)
        max_pb_c = float(np.max(running_peak_c - closes))
    else:
        running_trough_c = np.minimum.accumulate(closes)
        max_pb_c = float(np.max(closes - running_trough_c))
    pullback_depth = float(min(1.0, max_pb_c / close_span))

    # Skip initial launch bars (first ~5 bars off a major turning point climbing across EMA20)
    lead_skip = min(5, max(0, w // 6))
    # For directional channels, measure counter-trend pullback strictly AFTER the real launch extreme
    # inside the initial turning-point zone (so a pre-trend rebound tail never inflates pullback_depth).
    if slope >= 0 and w > lead_skip + 4:
        pb_start = int(np.argmin(closes[: lead_skip + 1]))
        c_dir = closes[pb_start:]
        dir_span = max(float(c_dir.max() - c_dir.min()), 1e-9)
        trend_pullback_depth = float(min(1.0, float(np.max(np.maximum.accumulate(c_dir) - c_dir)) / dir_span))
    elif slope < 0 and w > lead_skip + 4:
        pb_start = int(np.argmax(closes[: lead_skip + 1]))
        c_dir = closes[pb_start:]
        dir_span = max(float(c_dir.max() - c_dir.min()), 1e-9)
        trend_pullback_depth = float(min(1.0, float(np.max(c_dir - np.minimum.accumulate(c_dir))) / dir_span))
    else:
        trend_pullback_depth = pullback_depth

    ema_arr = sub_ema.to_numpy(dtype=float)
    ema_side_ratio = float(np.mean(closes > ema_arr))
    bull_ema_touch_ratio = float(np.mean(lows <= ema_arr))
    bear_ema_touch_ratio = float(np.mean(highs >= ema_arr))

    def _max_true_streak(flags: np.ndarray) -> int:
        best = 0
        cur = 0
        for f in flags:
            if f:
                cur += 1
                if cur > best:
                    best = cur
            else:
                cur = 0
        return best

    bull_wrong_streak = _max_true_streak(closes[lead_skip:] <= ema_arr[lead_skip:])
    bear_wrong_streak = _max_true_streak(closes[lead_skip:] >= ema_arr[lead_skip:])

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

    # Real Brooks Trading Range evidence:
    # 1) >= 3 alternating full-range swings (T->B->T->B, rejecting 2-leg V-reversals!), OR
    # 2) Compact flat congestion box (width <= 3.8 ATR) with flat drift and high bar overlap, OR
    # 3) Near-zero-slope horizontal high-overlap TR (prevents ±3 edge trims on a flat TR from flipping into fake channels).
    has_two_sided_tests = alt_legs >= 3
    is_compact_flat_tr = (
        total_drift_atr < thresholds.tr_total_drift_atr
        and width_in_atr <= 3.8
        and (has_two_sided_tests or avg_overlap >= thresholds.tr_overlap_min)
    )
    is_flat_horizontal_tr = (
        abs(norm_slope) <= thresholds.tr_flat_max_slope
        and total_drift_atr < thresholds.tr_total_drift_atr
        and width_in_atr <= thresholds.tr_flat_max_width_atr
        and avg_overlap >= min(0.38, thresholds.tr_overlap_min)
        and max(flat_upper_touches, flat_lower_touches) >= 2
        and min(flat_upper_touches, flat_lower_touches) >= 1
        and not (alt_legs <= 2 and pullback_depth >= thresholds.v_reversal_pb_min and avg_overlap < 0.48)
    )
    is_two_sided_flat_tr = total_drift_atr < thresholds.tr_total_drift_atr and has_two_sided_tests
    is_two_way_chop_tr = (
        has_two_sided_tests
        and efficiency < thresholds.tr_efficiency_max
        and (pullback_depth >= thresholds.tr_pullback_min or avg_overlap >= thresholds.tr_overlap_min)
    )
    is_tr = is_compact_flat_tr or is_flat_horizontal_tr or is_two_sided_flat_tr or is_two_way_chop_tr

    # Wide 2-leg V-reversal / inverted-V (1 leg down + 1 leg back up, alt_legs <= 2) with flat net drift:
    # NOT a Trading Range — honestly flag as directional conflict (cycle_boundary_uncertain=True -> UNCERTAIN).
    is_v_reversal_conflict = (
        not is_bull_spike
        and not is_bear_spike
        and not is_tr
        and total_drift_atr < thresholds.tr_total_drift_atr
        and pullback_depth >= thresholds.v_reversal_pb_min
        and alt_legs <= 2
    )

    # Classify Al Brooks Market Cycle (strictly monotonic Tight vs Broad + overlap/EMA20-touch discipline)
    channel_type_uncertain = False
    if is_bull_spike:
        cycle: MarketCycle = "SPIKE_BULL"
    elif is_bear_spike:
        cycle = "SPIKE_BEAR"
    elif is_tr:
        cycle = "TRADING_RANGE"
    elif norm_slope > 0:
        is_tight_bull = (
            norm_slope >= 0.07
            and trend_pullback_depth <= 0.42
            and ema_side_ratio >= thresholds.tight_ema_side_min
            and bull_ema_touch_ratio <= thresholds.tight_ema_touch_max
            and bull_wrong_streak <= thresholds.tight_wrong_ema_streak_max
            and not (avg_overlap > thresholds.tight_overlap_max and bull_ema_touch_ratio > 0.15)
            and width_in_atr <= 5.2
        )
        if is_tight_bull:
            strict_bull = (
                norm_slope >= 0.09
                and trend_pullback_depth <= 0.36
                and width_in_atr <= 4.5
                and bull_ema_touch_ratio <= 0.24
                and bull_wrong_streak <= 2
            )
            channel_type_uncertain = not strict_bull
            cycle = "TIGHT_BULL_CHANNEL"
        else:
            cycle = "BROAD_BULL_CHANNEL"
    else:
        bear_ema_side_ratio = 1.0 - ema_side_ratio
        is_tight_bear = (
            norm_slope <= -0.07
            and trend_pullback_depth <= 0.42
            and bear_ema_side_ratio >= thresholds.tight_ema_side_min
            and bear_ema_touch_ratio <= thresholds.tight_ema_touch_max
            and bear_wrong_streak <= thresholds.tight_wrong_ema_streak_max
            and not (avg_overlap > thresholds.tight_overlap_max and bear_ema_touch_ratio > 0.15)
            and width_in_atr <= 5.2
        )
        if is_tight_bear:
            strict_bear = (
                norm_slope <= -0.09
                and trend_pullback_depth <= 0.36
                and width_in_atr <= 4.5
                and bear_ema_touch_ratio <= 0.24
                and bear_wrong_streak <= 2
            )
            channel_type_uncertain = not strict_bear
            cycle = "TIGHT_BEAR_CHANNEL"
        else:
            cycle = "BROAD_BEAR_CHANNEL"

    # Fixed absolute threshold-distance uncertainty band (decoupled from tr_efficiency_max perturbation!)
    # Plus V-reversal two-sided conflict (1-leg crash + 1-leg recovery -> UNCERTAIN instead of fake TR box).
    eff_lo_band = thresholds.tr_efficiency_uncertain_center - thresholds.tr_efficiency_uncertain_halfwidth
    eff_hi_band = thresholds.tr_efficiency_uncertain_center + thresholds.tr_efficiency_uncertain_halfwidth
    cycle_boundary_uncertain = is_v_reversal_conflict or (
        cycle not in ("SPIKE_BULL", "SPIKE_BEAR")
        and has_two_sided_tests
        and (eff_lo_band <= efficiency <= eff_hi_band)
        and (total_drift_atr >= thresholds.tr_total_drift_atr)
    )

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
        upper_touches=max(upper_touches, flat_upper_touches) if cycle == "TRADING_RANGE" else upper_touches,
        lower_touches=max(lower_touches, flat_lower_touches) if cycle == "TRADING_RANGE" else lower_touches,
        avg_overlap_ratio=avg_overlap,
        pullback_depth_ratio=pullback_depth,
        ema20_side_ratio=ema_side_ratio,
        classification=cycle,
        channel_type_uncertain=channel_type_uncertain,
        cycle_boundary_uncertain=cycle_boundary_uncertain,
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
    *,
    tr_breakout_state: Literal["INSIDE", "TEST", "BO_ATTEMPT", "BREAKOUT_CONFIRMED"] = "INSIDE",
    tr_breakout_direction: Literal["NONE", "UP", "DOWN"] = "NONE",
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
                lifecycle_status="CONFIRMED",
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
                base_price=round(float(o[0]), 6),
                mid_price=round(float(c[-1]), 6),
                origin_bar_idx=n - 2,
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
                lifecycle_status="CONFIRMED",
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
                base_price=round(float(o[0]), 6),
                mid_price=round(float(c[-1]), 6),
                origin_bar_idx=n - 2,
            )
        )

    # Emit Trading Range height Measured Move ONLY when price has actually broken out of the TR
    # in that direction (never emit speculative unbroken TR targets or negative stock prices to AI/scanner!)
    tr_h = range_high - range_low
    if tr_h > 0 and tr_breakout_state in ("BO_ATTEMPT", "BREAKOUT_CONFIRMED"):
        if tr_breakout_direction == "UP" and (range_high + tr_h) > 0:
            mms.append(
                MeasuredMoveLevel(
                    name="MM_RANGE_UP",
                    direction="BULLISH",
                    price=round(range_high + tr_h, 6),
                    basis="Trading range height upward projection",
                    base_price=round(float(range_low), 6),
                    mid_price=round(float(range_high), 6),
                )
            )
        elif tr_breakout_direction == "DOWN" and (range_low - tr_h) > 0:
            mms.append(
                MeasuredMoveLevel(
                    name="MM_RANGE_DOWN",
                    direction="BEARISH",
                    price=round(range_low - tr_h, 6),
                    basis="Trading range height downward projection",
                    base_price=round(float(range_high), 6),
                    mid_price=round(float(range_low), 6),
                )
            )

    return patterns, mms


def _detect_swing_patterns(
    df: pd.DataFrame,
    swings: list[SwingPoint],
    atr_val: float,
    ema20: pd.Series,
    scale: Literal["MESO", "MACRO"],
    *,
    cycle: MarketCycle = "TRADING_RANGE",
    range_high: Optional[float] = None,
    range_low: Optional[float] = None,
    timeframe: str = "1D",
    thresholds: EngineThresholds = DEFAULT_THRESHOLDS,
) -> list[CandidatePattern]:
    """Detect Double Top/Bottom, Range Retests, 3-Push Wedges, and H&S/MTR with strict context & lifecycle."""
    patterns: list[CandidatePattern] = []
    n = len(df)
    if len(swings) < 3:
        return patterns

    current_close = float(df["close"].iloc[-1])
    current_low = float(df["low"].iloc[-1])
    current_high = float(df["high"].iloc[-1])
    recency_limit = 22 if scale == "MESO" else 34
    eff_range_hi = float(range_high) if range_high is not None else float(df["high"].iloc[-min(80, n) :].max())
    eff_range_lo = float(range_low) if range_low is not None else float(df["low"].iloc[-min(80, n) :].min())
    tr_height = max(eff_range_hi - eff_range_lo, 1e-9)

    # Use strictly confirmed causal ZigZag swings only (LIVE repainting virtual swings retired)
    highs = [s for s in swings if s.kind == "HIGH"]
    lows = [s for s in swings if s.kind == "LOW"]
    min_leg_atr = (
        thresholds.db_leg_min_atr_1d
        if (timeframe.upper() in ("1D", "1W") or scale == "MACRO")
        else thresholds.db_leg_min_atr_ltf
    )

    # 1. Double Bottom vs Neutral Range Bottom Triple-Retest
    if len(lows) >= 2:
        recent_lows = [s for s in lows if s.bar_idx >= lows[-1].bar_idx - 45]
        lo_min = min(s.price for s in recent_lows)
        low_cluster = [s for s in recent_lows if (s.price - lo_min) <= thresholds.cluster_tol_atr * atr_val]

        if len(low_cluster) >= 3 and (n - 1 - lows[-1].bar_idx) <= recency_limit:
            span_c = low_cluster[-1].bar_idx - low_cluster[0].bar_idx
            patterns.append(
                CandidatePattern(
                    pattern_type="RANGE_BOTTOM_RETEST",
                    scale=scale,
                    direction_hint="NEUTRAL",
                    lifecycle_status="CANDIDATE",
                    span_bars=max(1, span_c),
                    confidence_geom=0.55,
                    key_points=[(s.bar_idx, s.price, f"T{idx + 1}") for idx, s in enumerate(low_cluster[-3:])],
                    neckline_price=None,
                    measured_move_target=None,
                    description=(
                        f"{scale} Neutral Range Bottom Retest ({len(low_cluster)} tests near {lo_min:.4f} "
                        f"across {span_c} bars — NOT a confirmed bullish reversal)"
                    ),
                )
            )
        else:
            p1, p2 = lows[-2], lows[-1]
            span = p2.bar_idx - p1.bar_idx
            between_highs = [s for s in highs if p1.bar_idx < s.bar_idx < p2.bar_idx]
            if between_highs and 6 <= span <= 140 and (n - 1 - p2.bar_idx) <= recency_limit:
                neck = max(between_highs, key=lambda x: x.price)
                leg_height = max(neck.price - min(p1.price, p2.price), 1e-9)
                price_diff = abs(p2.price - p1.price)
                tol_px = min(thresholds.db_tol_atr * atr_val, thresholds.db_tol_leg_ratio * leg_height)
                if leg_height >= min_leg_atr * atr_val and price_diff <= tol_px:
                    if current_close >= p2.price - 0.15 * atr_val and current_close <= neck.price + 1.2 * atr_val:
                        variant = "HL DB" if p2.price > p1.price + 0.1 * atr_val else ("LL DB" if p2.price < p1.price - 0.1 * atr_val else "Exact DB")
                        bounce_ratio = (current_close - p2.price) / leg_height
                        if current_close > neck.price + thresholds.db_confirm_atr * atr_val:
                            db_lifecycle: Literal["CANDIDATE", "DEVELOPING", "CONFIRMED"] = "CONFIRMED"
                        elif bounce_ratio >= thresholds.db_dev_bounce_ratio:
                            db_lifecycle = "DEVELOPING"
                        else:
                            db_lifecycle = "CANDIDATE"

                        db_dir: Literal["BULLISH", "BEARISH", "NEUTRAL"] = "BULLISH"
                        if p2.label.startswith("LIVE") or p1.label.startswith("LIVE"):
                            db_lifecycle = "CANDIDATE"
                        in_tr_top_rejection = (
                            cycle == "TRADING_RANGE"
                            and (
                                neck.price >= eff_range_hi - 0.5 * atr_val
                                or leg_height >= thresholds.tr_full_swing_ratio * tr_height
                            )
                        )
                        if in_tr_top_rejection:
                            db_dir = "NEUTRAL"
                            db_lifecycle = "CANDIDATE"

                        mm_raw: Optional[float] = float(neck.price + leg_height)
                        if cycle == "TRADING_RANGE" and mm_raw is not None and mm_raw > eff_range_hi:
                            mm_raw = None
                        patterns.append(
                            CandidatePattern(
                                pattern_type="DOUBLE_BOTTOM",
                                scale=scale,
                                direction_hint=db_dir,
                                lifecycle_status=db_lifecycle,
                                span_bars=span,
                                confidence_geom=float(max(0.55, 0.90 - 0.22 * (price_diff / max(atr_val, 1e-9)))),
                                key_points=[
                                    (p1.bar_idx, p1.price, "DB1"),
                                    (neck.bar_idx, neck.price, "NECK"),
                                    (p2.bar_idx, p2.price, "DB2"),
                                ],
                                neckline_price=neck.price if db_lifecycle == "CONFIRMED" else None,
                                measured_move_target=mm_raw if db_lifecycle == "CONFIRMED" else None,
                                description=(
                                    f"{scale} {variant} [{db_lifecycle}/{db_dir}] across {span} bars "
                                    f"(DB1={p1.price:.4f}, DB2={p2.price:.4f}, Neck={neck.price:.4f})"
                                ),
                            )
                        )

    # 2. Double Top vs Neutral Range Top Triple-Retest
    if len(highs) >= 2:
        recent_highs = [s for s in highs if s.bar_idx >= highs[-1].bar_idx - 45]
        hi_max = max(s.price for s in recent_highs)
        high_cluster = [s for s in recent_highs if (hi_max - s.price) <= thresholds.cluster_tol_atr * atr_val]

        if len(high_cluster) >= 3 and (n - 1 - highs[-1].bar_idx) <= recency_limit:
            span_c = high_cluster[-1].bar_idx - high_cluster[0].bar_idx
            patterns.append(
                CandidatePattern(
                    pattern_type="RANGE_TOP_RETEST",
                    scale=scale,
                    direction_hint="NEUTRAL",
                    lifecycle_status="CANDIDATE",
                    span_bars=max(1, span_c),
                    confidence_geom=0.55,
                    key_points=[(s.bar_idx, s.price, f"T{idx + 1}") for idx, s in enumerate(high_cluster[-3:])],
                    neckline_price=None,
                    measured_move_target=None,
                    description=(
                        f"{scale} Neutral Range Top Retest ({len(high_cluster)} tests near {hi_max:.4f} "
                        f"across {span_c} bars — NOT a confirmed bearish reversal)"
                    ),
                )
            )
        else:
            p1, p2 = highs[-2], highs[-1]
            span = p2.bar_idx - p1.bar_idx
            between_lows = [s for s in lows if p1.bar_idx < s.bar_idx < p2.bar_idx]
            if between_lows and 6 <= span <= 140 and (n - 1 - p2.bar_idx) <= recency_limit:
                neck = min(between_lows, key=lambda x: x.price)
                leg_height = max(max(p1.price, p2.price) - neck.price, 1e-9)
                price_diff = abs(p2.price - p1.price)
                tol_px = min(thresholds.db_tol_atr * atr_val, thresholds.db_tol_leg_ratio * leg_height)
                if leg_height >= min_leg_atr * atr_val and price_diff <= tol_px:
                    if current_close <= p2.price + 0.15 * atr_val and current_close >= neck.price - 1.2 * atr_val:
                        variant = "LH DT" if p2.price < p1.price - 0.1 * atr_val else ("HH DT" if p2.price > p1.price + 0.1 * atr_val else "Exact DT")
                        drop_ratio = (p2.price - current_close) / leg_height
                        if current_close < neck.price - thresholds.db_confirm_atr * atr_val:
                            dt_lifecycle: Literal["CANDIDATE", "DEVELOPING", "CONFIRMED"] = "CONFIRMED"
                        elif drop_ratio >= thresholds.db_dev_bounce_ratio:
                            dt_lifecycle = "DEVELOPING"
                        else:
                            dt_lifecycle = "CANDIDATE"

                        dt_dir: Literal["BULLISH", "BEARISH", "NEUTRAL"] = "BEARISH"
                        if p2.label.startswith("LIVE") or p1.label.startswith("LIVE"):
                            dt_lifecycle = "CANDIDATE"
                        in_tr_bot_rejection = (
                            cycle == "TRADING_RANGE"
                            and (
                                neck.price <= eff_range_lo + 0.5 * atr_val
                                or leg_height >= thresholds.tr_full_swing_ratio * tr_height
                            )
                        )
                        if in_tr_bot_rejection:
                            dt_dir = "NEUTRAL"
                            dt_lifecycle = "CANDIDATE"

                        mm_raw = float(neck.price - leg_height)
                        if cycle == "TRADING_RANGE" and mm_raw < eff_range_lo:
                            mm_raw = None
                        patterns.append(
                            CandidatePattern(
                                pattern_type="DOUBLE_TOP",
                                scale=scale,
                                direction_hint=dt_dir,
                                lifecycle_status=dt_lifecycle,
                                span_bars=span,
                                confidence_geom=float(max(0.55, 0.90 - 0.22 * (price_diff / max(atr_val, 1e-9)))),
                                key_points=[
                                    (p1.bar_idx, p1.price, "DT1"),
                                    (neck.bar_idx, neck.price, "NECK"),
                                    (p2.bar_idx, p2.price, "DT2"),
                                ],
                                neckline_price=neck.price if dt_lifecycle == "CONFIRMED" else None,
                                measured_move_target=mm_raw if dt_lifecycle == "CONFIRMED" else None,
                                description=(
                                    f"{scale} {variant} [{dt_lifecycle}/{dt_dir}] across {span} bars "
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
                hs_life: Literal["CANDIDATE", "DEVELOPING", "CONFIRMED"] = (
                    "CONFIRMED"
                    if (not rs.label.startswith("LIVE") and current_close < neck_val - thresholds.db_confirm_atr * atr_val)
                    else "CANDIDATE"
                )
                patterns.append(
                    CandidatePattern(
                        pattern_type="HEAD_AND_SHOULDERS_TOP",
                        scale=scale,
                        direction_hint="BEARISH",
                        lifecycle_status=hs_life,
                        span_bars=span,
                        confidence_geom=0.82,
                        key_points=[
                            (ls.bar_idx, ls.price, "LS"),
                            (n1.bar_idx, n1.price, "N1"),
                            (head.bar_idx, head.price, "HEAD"),
                            (n2.bar_idx, n2.price, "N2"),
                            (rs.bar_idx, rs.price, "RS"),
                        ],
                        neckline_price=neck_val if hs_life == "CONFIRMED" else None,
                        measured_move_target=mm if hs_life == "CONFIRMED" else None,
                        description=f"{scale} Head & Shoulders Top / Bearish MTR [{hs_life}] across {span} bars (Head={head.price:.4f}, RS={rs.price:.4f})",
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
                hs_life = (
                    "CONFIRMED"
                    if (not rs.label.startswith("LIVE") and current_close > neck_val + thresholds.db_confirm_atr * atr_val)
                    else "CANDIDATE"
                )
                patterns.append(
                    CandidatePattern(
                        pattern_type="HEAD_AND_SHOULDERS_BOTTOM",
                        scale=scale,
                        direction_hint="BULLISH",
                        lifecycle_status=hs_life,
                        span_bars=span,
                        confidence_geom=0.82,
                        key_points=[
                            (ls.bar_idx, ls.price, "LS"),
                            (n1.bar_idx, n1.price, "N1"),
                            (head.bar_idx, head.price, "HEAD"),
                            (n2.bar_idx, n2.price, "N2"),
                            (rs.bar_idx, rs.price, "RS"),
                        ],
                        neckline_price=neck_val if hs_life == "CONFIRMED" else None,
                        measured_move_target=mm if hs_life == "CONFIRMED" else None,
                        description=f"{scale} Inverse Head & Shoulders / Bullish MTR [{hs_life}] across {span} bars (Head={head.price:.4f}, RS={rs.price:.4f})",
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
                lifecycle_status="CONFIRMED",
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
                lifecycle_status="CONFIRMED",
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
    """CODE-14-01 & CODE-46-01: Strictly causal, active Major Higher Low (MHL) / Major Lower High (MLH).

    An active MHL (swing LOW) must satisfy ALL THREE Al Brooks conditions:
    1. Subsequent close breaks above the preceding swing HIGH by >= 0.5 * ATR.
    2. Genuine Higher Low (or equal-low DB HL): if a prior swing LOW exists, curr_s.price >= prior_low - 0.25 * ATR.
    3. Still ACTIVE (unbroken): NO subsequent close after curr_s closed decisively below curr_s.price (-0.10 * ATR).

    Symmetric for an active MLH (swing HIGH):
    1. Subsequent close breaks below the preceding swing LOW by >= 0.5 * ATR.
    2. Genuine Lower High (or equal-high DT LH): if a prior swing HIGH exists, curr_s.price <= prior_high + 0.25 * ATR.
    3. Still ACTIVE (unbroken): NO subsequent close after curr_s closed decisively above curr_s.price (+0.10 * ATR).
    """
    for s in swings:
        s.is_major = False
    if len(swings) < 2:
        return None, None

    closes = df["close"].to_numpy(dtype=float)
    atrs = atr.to_numpy(dtype=float)
    n = len(df)

    major_hl: Optional[float] = None
    major_lh: Optional[float] = None
    prior_lows: list[SwingPoint] = []
    prior_highs: list[SwingPoint] = []

    for idx, curr_s in enumerate(swings):
        if idx >= 1:
            prev_s = swings[idx - 1]
            post_start = min(curr_s.bar_idx + 1, n - 1)
            ref_atr_raw = float(atrs[min(curr_s.confirm_idx, n - 1)])
            ref_atr = ref_atr_raw if (math.isfinite(ref_atr_raw) and ref_atr_raw > 0.0) else 1e-9

            if curr_s.kind == "LOW" and prev_s.kind == "HIGH" and post_start < n:
                post_closes = closes[post_start:]
                broke_prev_high = float(np.max(post_closes)) >= prev_s.price + 0.5 * ref_atr
                still_active = float(np.min(post_closes)) >= curr_s.price - 0.10 * ref_atr
                is_genuine_hl = (not prior_lows) or (curr_s.price >= prior_lows[-1].price - 0.25 * ref_atr)
                if broke_prev_high and still_active and is_genuine_hl:
                    curr_s.is_major = True
                    major_hl = curr_s.price
            elif curr_s.kind == "HIGH" and prev_s.kind == "LOW" and post_start < n:
                post_closes = closes[post_start:]
                broke_prev_low = float(np.min(post_closes)) <= prev_s.price - 0.5 * ref_atr
                still_active = float(np.max(post_closes)) <= curr_s.price + 0.10 * ref_atr
                is_genuine_lh = (not prior_highs) or (curr_s.price <= prior_highs[-1].price + 0.25 * ref_atr)
                if broke_prev_low and still_active and is_genuine_lh:
                    curr_s.is_major = True
                    major_lh = curr_s.price

        if curr_s.kind == "LOW":
            prior_lows.append(curr_s)
        else:
            prior_highs.append(curr_s)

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
    last_bull_gap_idx: Optional[int] = None
    last_bear_gap_idx: Optional[int] = None
    last_bull_gap_mid: Optional[float] = None
    last_bear_gap_mid: Optional[float] = None
    scan_start = max(2, n - 18)
    for i in range(scan_start, n):
        # Bull micro-gap: bar[i].low > bar[i-2].high and remains unclosed by subsequent lows
        if l[i] > h[i - 2]:
            min_after = float(np.min(l[i:]))
            if min_after > h[i - 2]:
                open_bull_gaps += 1
                last_bull_gap_idx = i - 1
                last_bull_gap_mid = 0.5 * (float(h[i - 2]) + float(min_after))
                open_gap_edges.append(round(float(h[i - 2]), 4))
        if h[i] < l[i - 2]:
            max_after = float(np.max(h[i:]))
            if max_after < l[i - 2]:
                open_bear_gaps += 1
                last_bear_gap_idx = i - 1
                last_bear_gap_mid = 0.5 * (float(l[i - 2]) + float(max_after))
                open_gap_edges.append(round(float(l[i - 2]), 4))

    has_continuous_open_gaps = (open_bull_gaps >= 2) or (open_bear_gaps >= 2)
    if has_continuous_open_gaps:
        flags.append("CONTINUOUS_GAPS_OPEN")
        flags.append("SMALL_PULLBACK_TREND")
        if gap_class == "NONE":
            gap_class = "MEASURING"

    # 3. Breakout-Pullback positive gap & Measuring Gap MM projection (CODE-10-03, CODE-11-02)
    # Per CARD-11-01 (p.15, CASE-p015-fig2): default uses true gap midpoint as 0.5 and pre-gap swing extreme as 0
    # (note: CARD-11-01 also notes pre-breakout low to gap high as an alternative method).
    if open_bull_gaps >= 1 and last_bull_gap_idx is not None and last_bull_gap_mid is not None and cycle in ("SPIKE_BULL", "TIGHT_BULL_CHANNEL", "BROAD_BULL_CHANNEL"):
        flags.append("BO_PB_GAP_OPEN")
        flags.append("POSITIVE_GAP")
        gap_mid = float(last_bull_gap_mid)
        pre_end = max(1, last_bull_gap_idx)
        pre_start = max(0, pre_end - 25)
        leg_origin = float(np.min(l[pre_start:pre_end]))
        mm_price = round(2.0 * gap_mid - leg_origin, 4)
        if mm_price > c[-1] and gap_mid > leg_origin:
            extra_mms.append(
                MeasuredMoveLevel(
                    name="MM_BULL_MEASURING_GAP",
                    direction="BULLISH",
                    price=mm_price,
                    basis="CODE-11-02 Measuring Gap midpoint projection",
                    base_price=round(leg_origin, 4),
                    mid_price=round(gap_mid, 4),
                    origin_bar_idx=last_bull_gap_idx,
                )
            )
    elif open_bear_gaps >= 1 and last_bear_gap_idx is not None and last_bear_gap_mid is not None and cycle in ("SPIKE_BEAR", "TIGHT_BEAR_CHANNEL", "BROAD_BEAR_CHANNEL"):
        flags.append("BO_PB_GAP_OPEN")
        flags.append("POSITIVE_GAP")
        gap_mid = float(last_bear_gap_mid)
        pre_end = max(1, last_bear_gap_idx)
        pre_start = max(0, pre_end - 25)
        leg_origin = float(np.max(h[pre_start:pre_end]))
        mm_price = round(2.0 * gap_mid - leg_origin, 4)
        if mm_price < c[-1] and leg_origin > gap_mid:
            extra_mms.append(
                MeasuredMoveLevel(
                    name="MM_BEAR_MEASURING_GAP",
                    direction="BEARISH",
                    price=mm_price,
                    basis="CODE-11-02 Measuring Gap midpoint projection",
                    base_price=round(leg_origin, 4),
                    mid_price=round(gap_mid, 4),
                    origin_bar_idx=last_bear_gap_idx,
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
                        base_price=round(float(o[-3]), 4),
                        mid_price=round(float(h[-1]), 4),
                        origin_bar_idx=len(df) - 1,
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
                        base_price=round(float(o[-3]), 4),
                        mid_price=round(float(l[-1]), 4),
                        origin_bar_idx=len(df) - 1,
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


def extract_open_gap_anchors(
    df: pd.DataFrame,
    atr: Optional[pd.Series] = None,
    max_anchors: int = 6,
) -> list[OpenGapAnchor]:
    """Return strictly causal unfilled gaps across the FULL window using objective_facts OPEN/TOUCHED/FILLED semantics.

    - Reuses the exact OPEN / TOUCHED / FILLED criteria from src/objective_facts.py:
      - Up gap (`low[i] > high[ref]`): FILLED if any later bar low <= edge_low; TOUCHED if min_after < edge_high; else OPEN.
      - Down gap (`high[i] < low[ref]`): FILLED if any later bar high >= edge_high; TOUCHED if max_after > edge_low; else OPEN.
    - Never truncates by a fixed 24-bar age limit: older major unfilled gaps (e.g. bar 38-40 on 140-bar daily) survive
      and are ranked by status (OPEN > TOUCHED), significance (gap height in ATR), and proximity to current price.
    """
    n = len(df)
    if n < 3:
        return []
    h = df["high"].to_numpy(dtype=float)
    l = df["low"].to_numpy(dtype=float)
    c = df["close"].to_numpy(dtype=float)
    curr_px = float(c[-1])

    if atr is not None and len(atr) == n:
        atr_vals = atr.to_numpy(dtype=float)
        fin = atr_vals[np.isfinite(atr_vals) & (atr_vals > 0.0)]
        atr_med = float(np.median(fin)) if len(fin) > 0 else max(float(np.median(h - l)), 1e-9)
    else:
        atr_med = max(float(np.median(h - l)), 1e-9)

    raw_candidates: list[tuple[tuple[int, float, float], OpenGapAnchor]] = []
    seen_keys: set[tuple[int, float]] = set()

    def _maybe_add(
        ref_idx: int,
        bar_i: int,
        e_lo: float,
        e_hi: float,
        direction: Literal["UP", "DOWN"],
        gap_kind: Literal["TRAD_OPEN_GAP", "BREAKOUT_GAP"],
    ) -> None:
        gap_size = e_hi - e_lo
        if gap_size <= 0.0:
            return
        age = (n - 1) - bar_i
        # Require non-trivial height for older gaps so noise specks don't crowd out major gaps
        min_size = 0.15 * atr_med if age > 24 else 0.04 * atr_med
        if gap_size < min_size:
            return

        triggered_bar_idx: Optional[int] = None
        unfilled_px = gap_size
        if bar_i + 1 < n:
            if direction == "UP":
                after_l = l[bar_i + 1 :]
                min_after = float(np.min(after_l))
                if min_after <= e_lo:
                    return  # FILLED
                touch_rel = np.flatnonzero(after_l < e_hi)
                if len(touch_rel) > 0:
                    status: Literal["OPEN", "TOUCHED"] = "TOUCHED"
                    triggered_bar_idx = int(bar_i + 1 + touch_rel[0])
                    unfilled_px = max(0.0, min_after - e_lo)
                else:
                    status = "OPEN"
            else:
                after_h = h[bar_i + 1 :]
                max_after = float(np.max(after_h))
                if max_after >= e_hi:
                    return  # FILLED
                touch_rel = np.flatnonzero(after_h > e_lo)
                if len(touch_rel) > 0:
                    status = "TOUCHED"
                    triggered_bar_idx = int(bar_i + 1 + touch_rel[0])
                    unfilled_px = max(0.0, e_hi - max_after)
                else:
                    status = "OPEN"
        else:
            status = "OPEN"

        # Magnet price is the unfilled far edge (e_lo for UP gap, e_hi for DOWN gap)
        magnet_px = round(e_lo if direction == "UP" else e_hi, 4)
        dedup_key = (ref_idx, magnet_px)
        if dedup_key in seen_keys:
            return
        seen_keys.add(dedup_key)

        anchor = OpenGapAnchor(
            bar_idx=ref_idx,
            price=magnet_px,
            edge_low=round(e_lo, 4),
            edge_high=round(e_hi, 4),
            direction=direction,
            status=status,
            gap_kind=gap_kind,
            triggered_bar_idx=triggered_bar_idx,
        )
        # Importance ranking:
        # Tier 0: Major unfilled traditional open gaps (>= 1.5 ATR original height & >= 0.35 ATR still unfilled),
        #         regardless of OPEN vs TOUCHED — never let tiny 0.05 ATR micro gaps crowd out earnings/macro gaps!
        # Tier 1: Regular OPEN (Fresh) gaps
        # Tier 2: Regular TOUCHED (Triggered) gaps
        dist_atr = abs(magnet_px - curr_px) / max(atr_med, 1e-9)
        size_atr = gap_size / max(atr_med, 1e-9)
        unfilled_atr = unfilled_px / max(atr_med, 1e-9)
        if gap_kind == "TRAD_OPEN_GAP" and size_atr >= 1.5 and unfilled_atr >= 0.35:
            tier = 0
        elif status == "OPEN":
            tier = 1
        else:
            tier = 2
        score_key = (tier, -round(size_atr, 2), dist_atr)
        raw_candidates.append((score_key, anchor))

    for i in range(1, n):
        # 1. Traditional adjacent open gap (bar[i] vs bar[i-1])
        if l[i] > h[i - 1]:
            _maybe_add(i - 1, i, float(h[i - 1]), float(l[i]), "UP", "TRAD_OPEN_GAP")
        elif h[i] < l[i - 1]:
            _maybe_add(i - 1, i, float(h[i]), float(l[i - 1]), "DOWN", "TRAD_OPEN_GAP")

        # 2. 3-bar breakout/micro gap (bar[i] vs bar[i-2], when bar[i-1] was a breakout bar)
        if i >= 2:
            if l[i] > h[i - 2]:
                _maybe_add(i - 2, i, float(h[i - 2]), float(l[i]), "UP", "BREAKOUT_GAP")
            elif h[i] < l[i - 2]:
                _maybe_add(i - 2, i, float(h[i]), float(l[i - 2]), "DOWN", "BREAKOUT_GAP")

    # Sort by importance, take top `max_anchors`, then return in chronological bar_idx order
    raw_candidates.sort(key=lambda item: item[0])
    chosen = [item[1] for item in raw_candidates[:max_anchors]]
    chosen.sort(key=lambda a: a.bar_idx)
    return chosen


def _core_bounds_from_arrays(
    highs: np.ndarray,
    lows: np.ndarray,
    closes: np.ndarray,
    atr_med: float,
    thresholds: EngineThresholds = DEFAULT_THRESHOLDS,
) -> tuple[float, float, list[int]]:
    """Fast pure-NumPy multi-touch Core TR bounds on an included bar subset (returns lo, hi, local_outlier_indices)."""
    m = len(highs)
    if m == 0:
        return 0.0, 0.0, []
    raw_hi = float(np.max(highs))
    raw_lo = float(np.min(lows))
    if m < 8:
        return raw_lo, raw_hi, []

    def _independent_extremes(vals: np.ndarray, descending: bool, min_sep: int = 3) -> list[tuple[float, int]]:
        order = np.argsort(-vals if descending else vals)
        clusters: list[tuple[float, int]] = []
        for idx_local in order:
            idx_i = int(idx_local)
            if all(abs(idx_i - ex_i) >= min_sep for _, ex_i in clusters):
                clusters.append((float(vals[idx_i]), idx_i))
                if len(clusters) >= 3:
                    break
        return clusters

    hi_clusters = _independent_extremes(highs, descending=True, min_sep=3)
    lo_clusters = _independent_extremes(lows, descending=False, min_sep=3)

    core_hi = raw_hi
    core_lo = raw_lo
    bo_local: list[int] = []

    if len(hi_clusters) >= 2:
        h1, _ = hi_clusters[0]
        h2, _ = hi_clusters[1]
        if (h1 - h2) > thresholds.tr_outlier_spike_atr * atr_med:
            out_hi = np.flatnonzero(highs > h2 + 0.35 * atr_med)
            out_hi_closes = int(np.sum(closes > h2 + 0.35 * atr_med))
            is_tiny_wick_poke = 1 <= len(out_hi) <= 2 and out_hi_closes <= 1
            has_h2_multi_touch = len(hi_clusters) >= 3 and (h2 - hi_clusters[2][0]) <= 0.85 * atr_med
            is_single_failed_bo = (
                len(out_hi) >= 1
                and int(out_hi[-1] - out_hi[0]) + 1 <= 4
                and len(out_hi) <= 4
                and out_hi_closes <= 3
                and int(out_hi[-1]) < m - 2
                and has_h2_multi_touch
            )
            if is_tiny_wick_poke or is_single_failed_bo:
                in_core_mask = np.ones(m, dtype=bool)
                in_core_mask[out_hi] = False
                core_hi = float(np.max(highs[in_core_mask])) if np.any(in_core_mask) else h2
                bo_local.extend(int(i) for i in out_hi)

    if len(lo_clusters) >= 2:
        l1, _ = lo_clusters[0]
        l2, _ = lo_clusters[1]
        if (l2 - l1) > thresholds.tr_outlier_spike_atr * atr_med:
            out_lo = np.flatnonzero(lows < l2 - 0.35 * atr_med)
            out_lo_closes = int(np.sum(closes < l2 - 0.35 * atr_med))
            is_tiny_wick_poke = 1 <= len(out_lo) <= 2 and out_lo_closes <= 1
            has_l2_multi_touch = len(lo_clusters) >= 3 and (lo_clusters[2][0] - l2) <= 0.85 * atr_med
            is_single_failed_bo = (
                len(out_lo) >= 1
                and int(out_lo[-1] - out_lo[0]) + 1 <= 4
                and len(out_lo) <= 4
                and out_lo_closes <= 3
                and int(out_lo[-1]) < m - 2
                and has_l2_multi_touch
            )
            if is_tiny_wick_poke or is_single_failed_bo:
                in_core_mask = np.ones(m, dtype=bool)
                in_core_mask[out_lo] = False
                core_lo = float(np.min(lows[in_core_mask])) if np.any(in_core_mask) else l2
                bo_local.extend(int(i) for i in out_lo)

    mids = 0.5 * (highs + lows)
    pad = 0.25 * atr_med
    core_contain = float(np.mean((mids >= core_lo - pad) & (mids <= core_hi + pad)))
    if (core_hi - core_lo) < 1.2 * atr_med or core_contain < 0.72:
        return raw_lo, raw_hi, []

    return core_lo, core_hi, sorted(set(bo_local))


def compute_core_tr_bounds(
    df: pd.DataFrame,
    atr: pd.Series,
    start_idx: int,
    end_idx: int,
    thresholds: EngineThresholds = DEFAULT_THRESHOLDS,
) -> tuple[int, float, float, list[int]]:
    """Compute Al Brooks Core Trading Range bounds: high-overlap multi-touch core, allowing isolated breakout spikes.

    First principles:
    1) Trim leading one-sided launch/breakout bars that sit far outside the subsequent horizontal congestion core
       and are never revisited (e.g., big bull launch bar into a flat pause).
    2) Determine upper/lower bounds from >= 2 independent tests (separated by >= 3 bars). If a single isolated
       failed breakout excursion pokes > `tr_outlier_spike_atr * ATR` beyond a proven multi-touch edge and snaps back,
       anchor the Core TR box on the multi-touch level and record the spike bar(s) as `breakout_bar_indices`.
    """
    n = len(df)
    s0 = max(0, min(start_idx, n - 1))
    e0 = max(s0, min(end_idx, n - 1))
    sub = df.iloc[s0 : e0 + 1]
    m = len(sub)
    if m == 0:
        return s0, 0.0, 0.0, []

    highs_all = sub["high"].to_numpy(dtype=float)
    lows_all = sub["low"].to_numpy(dtype=float)
    atr_sub = atr.iloc[s0 : e0 + 1].to_numpy(dtype=float)
    fin_a = atr_sub[np.isfinite(atr_sub) & (atr_sub > 0.0)]
    atr_med = float(np.median(fin_a)) if len(fin_a) > 0 else max(float(np.median(highs_all - lows_all)), 1e-9)

    if m < 10:
        return s0, float(np.min(lows_all)), float(np.max(highs_all)), []

    # Step 1: Trim leading one-sided breakout launch bars that never overlap the subsequent TR core
    anchor_off = max(3, int(m * 0.25))
    body_lo = float(np.percentile(lows_all[anchor_off:], 15))
    body_hi = float(np.percentile(highs_all[anchor_off:], 85))
    max_trim = min(6, max(0, m - 8))
    trim_k = 0
    for k in range(max_trim):
        rem_lo_core = float(np.percentile(lows_all[k + 1 :], 5))
        rem_hi_core = float(np.percentile(highs_all[k + 1 :], 95))
        is_low_launch = (
            lows_all[k] < body_lo - thresholds.tr_outlier_spike_atr * atr_med
            and rem_lo_core >= lows_all[k] + 0.65 * atr_med
        )
        is_high_launch = (
            highs_all[k] > body_hi + thresholds.tr_outlier_spike_atr * atr_med
            and rem_hi_core <= highs_all[k] - 0.65 * atr_med
        )
        if is_low_launch or is_high_launch:
            trim_k = k + 1
        else:
            break

    core_start = s0 + trim_k
    highs = highs_all[trim_k:]
    lows = lows_all[trim_k:]
    closes = sub["close"].to_numpy(dtype=float)[trim_k:]
    core_lo, core_hi, bo_local = _core_bounds_from_arrays(highs, lows, closes, atr_med, thresholds=thresholds)
    return core_start, core_lo, core_hi, [int(core_start + i) for i in bo_local]


def is_valid_horizontal_tr_box(
    df: pd.DataFrame,
    atr: pd.Series,
    start_idx: int,
    end_idx: int,
    lower: float,
    upper: float,
    thresholds: EngineThresholds = DEFAULT_THRESHOLDS,
) -> bool:
    """Validate whether `[start_idx..end_idx]` with horizontal bounds `[lower, upper]` meets Al Brooks'
    Trading Range definition (`CARD-47-01`, p.199):
    1. At least 2 independent touches near the horizontal upper edge AND >= 2 near the lower edge
       (within `min(prior_tr_touch_zone_max_atr * ATR, max(0.35 * ATR, 0.22 * height))`, separated by >=4 bars / >=2 away);
    2. At least 3 alternating top-bottom swings (>= 2 up legs and >= 2 down legs; rejects 1-touch diagonal drifts or single-peak arches);
    3. Horizontal flatness (`|slope_ols| / ATR <= prior_tr_max_slope_atr` and total drift `<= prior_tr_max_drift_atr`).
    """
    n = len(df)
    s0 = max(0, min(start_idx, n - 1))
    e0 = max(s0, min(end_idx, n - 1))
    span = e0 - s0 + 1
    if span < 12 or upper <= lower:
        return False

    hs = df["high"].to_numpy(dtype=float)[s0 : e0 + 1]
    ls = df["low"].to_numpy(dtype=float)[s0 : e0 + 1]
    cs = df["close"].to_numpy(dtype=float)[s0 : e0 + 1]
    aa = atr.to_numpy(dtype=float)[s0 : e0 + 1]
    fin = aa[np.isfinite(aa) & (aa > 0.0)]
    atr_loc = float(np.median(fin)) if len(fin) > 0 else max(float(np.median(hs - ls)), 1e-6)
    tr_h = upper - lower
    if tr_h < 1.2 * atr_loc:
        return False

    zb = min(thresholds.prior_tr_touch_zone_max_atr * atr_loc, max(0.35 * atr_loc, 0.22 * tr_h))

    def _distinct_visits(mask: np.ndarray, min_gap: int = 4, min_away: int = 2) -> int:
        hits = 0
        last_hit = -999
        away = min_away
        for idx_m, val in enumerate(mask):
            if bool(val):
                if away >= min_away and (idx_m - last_hit) >= min_gap:
                    hits += 1
                    last_hit = idx_m
                away = 0
            else:
                away += 1
        return hits

    u_vis = _distinct_visits((hs >= upper - zb) & (hs <= upper + 0.9 * atr_loc))
    l_vis = _distinct_visits((ls <= lower + zb) & (ls >= lower - 0.9 * atr_loc))
    if u_vis < 2 or l_vis < 2:
        return False

    alt_state: Optional[str] = None
    t_v = 0
    b_v = 0
    for k in range(span):
        in_t = hs[k] >= upper - zb
        in_b = ls[k] <= lower + zb
        if in_t and not in_b:
            if alt_state != "T":
                alt_state = "T"
                t_v += 1
        elif in_b and not in_t:
            if alt_state != "B":
                alt_state = "B"
                b_v += 1
    if (t_v + b_v - 1) < 3:
        return False

    xs = np.arange(span, dtype=float)
    xm = float(np.mean(xs))
    cm = float(np.mean(cs))
    denom = float(np.sum((xs - xm) ** 2))
    slope_ols = float(np.sum((xs - xm) * (cs - cm)) / max(denom, 1e-9))
    norm_s = abs(slope_ols) / atr_loc
    drift_atr = norm_s * float(span)
    if norm_s > thresholds.prior_tr_max_slope_atr or drift_atr > thresholds.prior_tr_max_drift_atr:
        return False

    return True


def compute_causal_frozen_tr_bounds(
    df: pd.DataFrame,
    atr: pd.Series,
    start_idx: int,
    end_idx: int,
    thresholds: EngineThresholds = DEFAULT_THRESHOLDS,
) -> tuple[
    int,
    float,
    float,
    list[int],
    Literal["INSIDE", "TEST", "BO_ATTEMPT", "BREAKOUT_CONFIRMED"],
    Literal["NONE", "UP", "DOWN"],
]:
    """Strictly causal TR boundary tracker: freeze bounds BEFORE evaluating each bar t, never let an active breakout
    bar expand its own TR edge, and only expand the TR boundary after >= 2 independent visits separated by a pullback.

    State semantics on final bar B0:
    - INSIDE: inside frozen [lo, hi]
    - TEST: wick pokes beyond edge OR close exceeds edge by <= `tr_breakout_buffer_atr * ATR` (still TR rules!)
    - BO_ATTEMPT: 1st close beyond `edge ± tr_breakout_buffer_atr * ATR` (frozen edge intact; range_pos unclipped)
    - BREAKOUT_CONFIRMED: >= 2 consecutive closes beyond `edge ± tr_breakout_buffer_atr * ATR` (BO + FT)
    """
    n = len(df)
    s0 = max(0, min(start_idx, n - 1))
    e0 = max(s0, min(end_idx, n - 1))
    sub = df.iloc[s0 : e0 + 1]
    m_all = len(sub)
    if m_all == 0:
        return s0, 0.0, 0.0, [], "INSIDE", "NONE"

    highs_all = sub["high"].to_numpy(dtype=float)
    lows_all = sub["low"].to_numpy(dtype=float)
    closes_all = sub["close"].to_numpy(dtype=float)
    atrs_all = atr.iloc[s0 : e0 + 1].to_numpy(dtype=float)
    fin_a = atrs_all[np.isfinite(atrs_all) & (atrs_all > 0.0)]
    atr_med = float(np.median(fin_a)) if len(fin_a) > 0 else max(float(np.median(highs_all - lows_all)), 1e-9)

    if m_all < 14:
        cs, clo, chi, bo_b = compute_core_tr_bounds(df, atr, s0, e0, thresholds=thresholds)
        return cs, clo, chi, bo_b, "INSIDE", "NONE"

    # Step 1: Trim leading one-sided launch bars (causal over the early window)
    anchor_off = max(3, int(m_all * 0.25))
    body_lo = float(np.percentile(lows_all[anchor_off:], 15))
    body_hi = float(np.percentile(highs_all[anchor_off:], 85))
    max_trim = min(6, max(0, m_all - 13))
    trim_k = 0
    for k in range(max_trim):
        rem_lo_core = float(np.percentile(lows_all[k + 1 :], 5))
        rem_hi_core = float(np.percentile(highs_all[k + 1 :], 95))
        is_low_launch = (
            lows_all[k] < body_lo - thresholds.tr_outlier_spike_atr * atr_med
            and rem_lo_core >= lows_all[k] + 0.65 * atr_med
        )
        is_high_launch = (
            highs_all[k] > body_hi + thresholds.tr_outlier_spike_atr * atr_med
            and rem_hi_core <= highs_all[k] - 0.65 * atr_med
        )
        if is_low_launch or is_high_launch:
            trim_k = k + 1
        else:
            break

    core_start = s0 + trim_k
    highs = highs_all[trim_k:]
    lows = lows_all[trim_k:]
    closes = closes_all[trim_k:]
    atrs = atrs_all[trim_k:]
    m = len(highs)
    init_len = min(12, m - 1)
    # Never freeze the initial TR box mid-swing on a monotonic first leg: extend until both the initial high
    # and initial low have stopped making new extremes for >= 2 bars (capped at min(20, m - 3)).
    while init_len < min(20, m - 3):
        hi_idx = int(np.argmax(highs[:init_len]))
        lo_idx = int(np.argmin(lows[:init_len]))
        if hi_idx >= init_len - 2 or lo_idx >= init_len - 2:
            init_len += 1
        else:
            break

    excluded = np.zeros(m, dtype=bool)
    lo, hi, init_bo = _core_bounds_from_arrays(
        highs[:init_len], lows[:init_len], closes[:init_len], atr_med, thresholds=thresholds
    )

    frozen_bounds: Optional[tuple[float, float]] = None
    frozen_dir: Literal["NONE", "UP", "DOWN"] = "NONE"
    consec_out = 0
    dirty = False

    # Completed historical excursion clusters: list of (start_local, end_local, bar_indices)
    up_clusters: list[tuple[int, int, list[int]]] = []
    dn_clusters: list[tuple[int, int, list[int]]] = []
    active_cluster: list[int] = []
    accepted_hi: Optional[float] = None
    accepted_lo: Optional[float] = None

    def _register_outlier_bars(bar_indices: list[int], ref_lo: float, ref_hi: float) -> None:
        """Record any `_core_bounds_from_arrays`-stripped extreme bars into up/dn_clusters so a
        2nd independent visit later in the TR recognizes the prior visit and expands the boundary."""
        if not bar_indices:
            return
        seen_up = {bi for _, _, cb in up_clusters for bi in cb}
        seen_dn = {bi for _, _, cb in dn_clusters for bi in cb}
        up_run: list[int] = []
        dn_run: list[int] = []
        for b_i in sorted(set(bar_indices)):
            if float(highs[b_i]) > ref_hi and b_i not in seen_up:
                if up_run and b_i > up_run[-1] + 2:
                    up_clusters.append((up_run[0], up_run[-1], list(up_run)))
                    up_run = []
                up_run.append(b_i)
            if float(lows[b_i]) < ref_lo and b_i not in seen_dn:
                if dn_run and b_i > dn_run[-1] + 2:
                    dn_clusters.append((dn_run[0], dn_run[-1], list(dn_run)))
                    dn_run = []
                dn_run.append(b_i)
        if up_run:
            up_clusters.append((up_run[0], up_run[-1], up_run))
        if dn_run:
            dn_clusters.append((dn_run[0], dn_run[-1], dn_run))

    for b_i in init_bo:
        excluded[b_i] = True
    _register_outlier_bars(init_bo, lo, hi)

    def _recompute_bounds(up_to: int) -> tuple[float, float]:
        keep_mask = ~excluded[:up_to]
        if int(np.sum(keep_mask)) < 6:
            return lo, hi
        orig_idxs = np.flatnonzero(keep_mask)
        n_lo, n_hi, sub_bo = _core_bounds_from_arrays(
            highs[:up_to][keep_mask],
            lows[:up_to][keep_mask],
            closes[:up_to][keep_mask],
            atr_med,
            thresholds=thresholds,
        )
        if accepted_hi is not None:
            n_hi = max(n_hi, accepted_hi)
        if accepted_lo is not None:
            n_lo = min(n_lo, accepted_lo)
        if sub_bo:
            mapped_bo = [int(orig_idxs[k]) for k in sub_bo]
            _register_outlier_bars(mapped_bo, n_lo, n_hi)
        return n_lo, n_hi

    for t in range(init_len, m):
        atr_prev = float(atrs[t - 1]) if (np.isfinite(atrs[t - 1]) and atrs[t - 1] > 0.0) else atr_med
        buf = thresholds.tr_breakout_buffer_atr * atr_prev

        if frozen_bounds is None:
            if dirty:
                lo, hi = _recompute_bounds(t)
                dirty = False
        else:
            lo, hi = frozen_bounds

        c_t = float(closes[t])
        h_t = float(highs[t])
        l_t = float(lows[t])
        out_up = c_t > hi + buf
        out_dn = c_t < lo - buf

        # Boundary acceptance rule (strictly causal: uses ONLY prior cluster bars < t):
        # If a 2nd independent visit breaks out on the same side >= 3 bars after an earlier completed
        # cluster on that side (`clusters[0][1]`), corroborate ONLY the prior cluster bars within
        # `1.25 * atr_prev` of bar `t`'s extreme (so a 2nd visit to ~103.5 accepts 103.5 without
        # absorbing a 1-time 114 climax spike!). Un-corroborated extreme spikes remain excluded.
        if out_up and frozen_dir != "UP" and up_clusters and (t - up_clusters[0][1]) >= 3:
            prior_max_hi = hi
            corr_cap = max(h_t, hi) + 1.25 * atr_prev
            rem_up: list[tuple[int, int, list[int]]] = []
            for cs_i, ce_i, c_bars in up_clusters:
                kept_spike: list[int] = []
                for bi in c_bars:
                    if float(highs[bi]) <= corr_cap:
                        excluded[bi] = False
                        prior_max_hi = max(prior_max_hi, float(highs[bi]))
                    else:
                        kept_spike.append(bi)
                if kept_spike:
                    rem_up.append((kept_spike[0], kept_spike[-1], kept_spike))
            up_clusters = rem_up
            if prior_max_hi > hi:
                accepted_hi = prior_max_hi if accepted_hi is None else max(accepted_hi, prior_max_hi)
            lo, hi = _recompute_bounds(t)
            if accepted_hi is not None:
                hi = max(hi, accepted_hi)
            out_up = c_t > hi + buf
            out_dn = c_t < lo - buf
        elif out_dn and frozen_dir != "DOWN" and dn_clusters and (t - dn_clusters[0][1]) >= 3:
            prior_min_lo = lo
            corr_floor = min(l_t, lo) - 1.25 * atr_prev
            rem_dn: list[tuple[int, int, list[int]]] = []
            for cs_i, ce_i, c_bars in dn_clusters:
                kept_spike = []
                for bi in c_bars:
                    if float(lows[bi]) >= corr_floor:
                        excluded[bi] = False
                        prior_min_lo = min(prior_min_lo, float(lows[bi]))
                    else:
                        kept_spike.append(bi)
                if kept_spike:
                    rem_dn.append((kept_spike[0], kept_spike[-1], kept_spike))
            dn_clusters = rem_dn
            if prior_min_lo < lo:
                accepted_lo = prior_min_lo if accepted_lo is None else min(accepted_lo, prior_min_lo)
            lo, hi = _recompute_bounds(t)
            if accepted_lo is not None:
                lo = min(lo, accepted_lo)
            out_up = c_t > hi + buf
            out_dn = c_t < lo - buf

        wick_up = h_t > hi + buf
        wick_dn = l_t < lo - buf

        def _is_minor_wobble(cluster_bars: list[int], side: Literal["NONE", "UP", "DOWN"]) -> bool:
            if len(cluster_bars) != 1 or side == "NONE":
                return False
            b0_i = cluster_bars[0]
            ov = (float(highs[b0_i]) - hi) if side == "UP" else (lo - float(lows[b0_i]))
            return ov <= 0.50 * atr_prev

        if out_up:
            excluded[t] = True
            if frozen_dir == "UP":
                consec_out += 1
                active_cluster.append(t)
            else:
                if frozen_dir == "DOWN" and active_cluster:
                    if _is_minor_wobble(active_cluster, "DOWN"):
                        excluded[active_cluster[0]] = False
                        lo = min(lo, float(lows[active_cluster[0]]))
                    else:
                        dn_clusters.append((active_cluster[0], active_cluster[-1], list(active_cluster)))
                frozen_dir = "UP"
                frozen_bounds = (lo, hi)
                consec_out = 1
                active_cluster = [t]
        elif out_dn:
            excluded[t] = True
            if frozen_dir == "DOWN":
                consec_out += 1
                active_cluster.append(t)
            else:
                if frozen_dir == "UP" and active_cluster:
                    if _is_minor_wobble(active_cluster, "UP"):
                        excluded[active_cluster[0]] = False
                        hi = max(hi, float(highs[active_cluster[0]]))
                    else:
                        up_clusters.append((active_cluster[0], active_cluster[-1], list(active_cluster)))
                frozen_dir = "DOWN"
                frozen_bounds = (lo, hi)
                consec_out = 1
                active_cluster = [t]
        else:
            # Close returned inside [lo - buf, hi + buf]
            if frozen_bounds is not None:
                # Strictly causal distinction: DURING the bar itself bounds stayed frozen. Once price
                # snaps back inside on the next bar, a minor 1-bar edge test (overshoot <= 0.50 ATR,
                # e.g. a Double Top neckline probe) is absorbed into the TR, whereas genuine failed-BO
                # spikes (> 0.50 ATR or multi-bar) remain excluded unless accepted by a 2nd visit.
                if _is_minor_wobble(active_cluster, frozen_dir):
                    excluded[active_cluster[0]] = False
                    if frozen_dir == "UP":
                        hi = max(hi, float(highs[active_cluster[0]]))
                    elif frozen_dir == "DOWN":
                        lo = min(lo, float(lows[active_cluster[0]]))
                    dirty = True
                else:
                    # Snap-back bar's upper/lower overshoot wick MUST NOT pollute the frozen boundary
                    if (frozen_dir == "UP" and wick_up) or (frozen_dir == "DOWN" and wick_dn):
                        excluded[t] = True
                        active_cluster.append(t)
                    else:
                        dirty = True
                    if frozen_dir == "UP" and active_cluster:
                        up_clusters.append((active_cluster[0], active_cluster[-1], list(active_cluster)))
                    elif frozen_dir == "DOWN" and active_cluster:
                        dn_clusters.append((active_cluster[0], active_cluster[-1], list(active_cluster)))
                active_cluster = []
                frozen_bounds = None
                frozen_dir = "NONE"
                consec_out = 0
            else:
                dirty = True

    # Classify final bar B0 against the causally frozen (lo, hi)
    atr_b0 = float(atrs[-2]) if (m >= 2 and np.isfinite(atrs[-2]) and atrs[-2] > 0.0) else atr_med
    buf_b0 = thresholds.tr_breakout_buffer_atr * atr_b0
    c_last = float(closes[-1])
    h_last = float(highs[-1])
    l_last = float(lows[-1])

    bo_state: Literal["INSIDE", "TEST", "BO_ATTEMPT", "BREAKOUT_CONFIRMED"] = "INSIDE"
    bo_dir: Literal["NONE", "UP", "DOWN"] = "NONE"
    if frozen_bounds is not None and frozen_dir == "UP" and c_last > hi + buf_b0:
        bo_dir = "UP"
        bo_state = "BREAKOUT_CONFIRMED" if consec_out >= 2 else "BO_ATTEMPT"
    elif frozen_bounds is not None and frozen_dir == "DOWN" and c_last < lo - buf_b0:
        bo_dir = "DOWN"
        bo_state = "BREAKOUT_CONFIRMED" if consec_out >= 2 else "BO_ATTEMPT"
    elif h_last > hi:
        bo_dir = "UP"
        bo_state = "TEST"
    elif l_last < lo:
        bo_dir = "DOWN"
        bo_state = "TEST"

    bo_bars = [int(core_start + i) for i in np.flatnonzero(excluded)]
    return core_start, float(lo), float(hi), bo_bars, bo_state, bo_dir


def track_causal_tr_freeze(
    df: pd.DataFrame,
    atr: pd.Series,
    ema20: pd.Series,
    thresholds: EngineThresholds = DEFAULT_THRESHOLDS,
) -> Optional[
    tuple[
        int,
        int,
        float,
        float,
        Literal["INSIDE", "TEST", "BO_ATTEMPT", "BREAKOUT_CONFIRMED"],
        Literal["NONE", "UP", "DOWN"],
    ]
]:
    """Segment-independent, strictly causal bar-by-bar TR breakout freeze tracker.

    Does NOT depend on `segments[-2]` (which recomputes on every new bar). Scans forward
    chronologically over `df`:
    1) Freezes a genuine pre-breakout horizontal TR `(lo, hi)` when bar `t` closes beyond
       `edge ± tr_breakout_buffer_atr * ATR[t-1]`.
    2) Keeps `(lo, hi)` frozen across Day-1..tr_freeze_max_bars even after the active cycle
       transitions from TRADING_RANGE -> SPIKE -> TIGHT/BROAD_CHANNEL.
    3) Handles all structural exits cleanly:
       - Close snaps back inside `[lo - buf, hi + buf]` -> exit breakout state, AND retain
         the original `(lo, hi)` as `reclaimed_tr` so failed-breakout highs/lows never inflate
         the range (e.g., 5-bar failed breakout snapping back to midline still yields ~0.41 pos!).
       - Direct opposite-side piercing (e.g. UP breakout slams straight below `lo - buf`) ->
         immediately flip `bo_dir` to `"DOWN"` (`consec_out = 1`, `BO_ATTEMPT`), never stuck in old side.
       - Continuous breakout exceeds `tr_freeze_max_bars` (default 20) -> graduate cleanly to
         mature trend state (expire TR breakout freeze & exemption).
       - New independent horizontal TR establishes outside the old box (`>= 15` bars fitting
         `TRADING_RANGE` with `>= 2` touches on both sides) -> unfreeze onto new TR immediately.
    """
    n = len(df)
    if n < 20:
        return None

    closes = df["close"].to_numpy(dtype=float)
    highs = df["high"].to_numpy(dtype=float)
    lows = df["low"].to_numpy(dtype=float)
    atrs = atr.to_numpy(dtype=float)
    fin_a = atrs[np.isfinite(atrs) & (atrs > 0.0)]
    atr_fallback = float(np.median(fin_a)) if len(fin_a) > 0 else max(float(np.median(highs - lows)), 1e-9)

    abs_diff = np.abs(np.diff(closes, prepend=closes[0]))
    abs_diff[0] = 0.0
    path_cs = np.cumsum(abs_diff)

    max_freeze_bars = max(10, int(thresholds.tr_freeze_max_bars))

    frozen_tr_start = -1
    frozen_tr_end = -1
    frozen_lo = 0.0
    frozen_hi = 0.0
    frozen_dir: Literal["NONE", "UP", "DOWN"] = "NONE"
    consec_out = 0
    bo_start_idx = -1
    max_excursion = 0.0
    # (tr_start, tr_end, lo, hi, return_bar_idx) when a failed breakout snapped back inside original TR
    reclaimed_tr: Optional[tuple[int, int, float, float, int]] = None
    # Prevents re-freezing on bars from an already-expired breakout's stale TR
    min_fresh_tr_start = 0

    scan_start = max(18, n - 85)
    for t in range(scan_start, n):
        atr_prev = float(atrs[t - 1]) if (np.isfinite(atrs[t - 1]) and atrs[t - 1] > 0.0) else atr_fallback
        buf = thresholds.tr_breakout_buffer_atr * atr_prev
        c_t = float(closes[t])

        if frozen_dir != "NONE":
            out_up = c_t > frozen_hi + buf
            out_dn = c_t < frozen_lo - buf
            if not out_up and not out_dn:
                # Failed breakout snapped back inside: keep original TR ONLY if it didn't already travel >= 1.0x TR height
                # away (1 full MM) and hasn't aged past 2*max_freeze_bars since the original TR ended.
                tr_h_old = max(frozen_hi - frozen_lo, atr_prev)
                stale_tr = (max_excursion >= 1.0 * tr_h_old) or ((t - frozen_tr_end) > 2 * max_freeze_bars)
                if stale_tr:
                    reclaimed_tr = None
                    min_fresh_tr_start = max(min_fresh_tr_start, frozen_tr_end + 1)
                else:
                    reclaimed_tr = (frozen_tr_start, frozen_tr_end, frozen_lo, frozen_hi, t)
                frozen_dir = "NONE"
                consec_out = 0
                bo_start_idx = -1
                max_excursion = 0.0
            elif (frozen_dir == "UP" and out_dn) or (frozen_dir == "DOWN" and out_up):
                # Direct opposite-side piercing: immediately flip breakout direction (never stuck in old side)
                frozen_dir = "DOWN" if out_dn else "UP"
                consec_out = 1
                bo_start_idx = t
                max_excursion = max(0.0, (frozen_lo - float(lows[t])) if out_dn else (float(highs[t]) - frozen_hi))
                reclaimed_tr = None
            else:
                # Continued same-side breakout
                consec_out += 1
                cur_exc = (float(highs[t]) - frozen_hi) if frozen_dir == "UP" else (frozen_lo - float(lows[t]))
                max_excursion = max(max_excursion, max(0.0, cur_exc))
                bars_out = t - bo_start_idx + 1
                if consec_out > max_freeze_bars:
                    # Mature trend transition: breakout freeze & TR exemption expire after tr_freeze_max_bars
                    frozen_dir = "NONE"
                    consec_out = 0
                    bo_start_idx = -1
                    max_excursion = 0.0
                    reclaimed_tr = None
                    min_fresh_tr_start = max(min_fresh_tr_start, t - 1)
                elif bars_out >= 15 and ((bars_out % 3 == 0) or t == n - 1):
                    # Test both full post-BO span (<=30) and trailing sideways sub-span (<=20, excluding launch spike)
                    sub_ws: list[int] = []
                    for w_s in (min(bars_out, 30), min(bars_out, 20)):
                        if w_s >= 15 and w_s not in sub_ws:
                            sub_ws.append(w_s)
                    for w_new in sub_ws:
                        path_new = float(path_cs[t] - path_cs[t - w_new + 1])
                        eff_new = abs(float(closes[t] - closes[t - w_new + 1])) / max(path_new, 1e-9)
                        if eff_new > thresholds.tr_efficiency_max + 0.12:
                            continue
                        ch_new = fit_channel_window(
                            df.iloc[: t + 1],
                            atr.iloc[: t + 1],
                            ema20.iloc[: t + 1],
                            window_bars=w_new,
                            thresholds=thresholds,
                        )
                        if (
                            ch_new.classification == "TRADING_RANGE"
                            and ch_new.upper_touches >= 2
                            and ch_new.lower_touches >= 2
                        ):
                            # Unfreeze condition #2: a new independent horizontal TR established outside old box
                            frozen_dir = "NONE"
                            consec_out = 0
                            bo_start_idx = -1
                            max_excursion = 0.0
                            reclaimed_tr = None
                            min_fresh_tr_start = max(min_fresh_tr_start, t - w_new + 1)
                            break
        elif reclaimed_tr is not None:
            r_s, r_e, r_lo, r_hi, r_ret = reclaimed_tr
            if (t - r_e) > 2 * max_freeze_bars or (t - r_ret) > max_freeze_bars:
                reclaimed_tr = None
            elif c_t > r_hi + buf:
                frozen_tr_start, frozen_tr_end, frozen_lo, frozen_hi = r_s, r_e, r_lo, r_hi
                frozen_dir = "UP"
                consec_out = 1
                bo_start_idx = t
                max_excursion = max(0.0, float(highs[t]) - r_hi)
                reclaimed_tr = None
            elif c_t < r_lo - buf:
                frozen_tr_start, frozen_tr_end, frozen_lo, frozen_hi = r_s, r_e, r_lo, r_hi
                frozen_dir = "DOWN"
                consec_out = 1
                bo_start_idx = t
                max_excursion = max(0.0, r_lo - float(lows[t]))
                reclaimed_tr = None
        else:
            # Cheap O(1) pre-check: bar t must clear trailing 15-bar closes AND 90/10th bar extremes
            win_c = closes[t - 15 : t]
            is_up_cand = c_t > float(np.max(win_c)) and c_t > float(np.percentile(highs[t - 15 : t], 90))
            is_dn_cand = c_t < float(np.min(win_c)) and c_t < float(np.percentile(lows[t - 15 : t], 10))
            if not (is_up_cand or is_dn_cand):
                continue

            # Check if a genuine horizontal TR sits immediately before bar t (strictly causal: df.iloc[:t])
            avail_bars = t - min_fresh_tr_start
            if avail_bars < 18:
                continue
            cand_ws: list[int] = []
            for w_raw in (50, 30, 18):
                w_c = min(avail_bars, w_raw)
                if w_c >= 18 and w_c not in cand_ws:
                    cand_ws.append(w_c)

            df_pre = df.iloc[:t]
            atr_pre = atr.iloc[:t]
            ema_pre = ema20.iloc[:t]
            for w_c in cand_ws:
                path_w = float(path_cs[t - 1] - path_cs[t - w_c])
                eff_w = abs(float(closes[t - 1] - closes[t - w_c])) / max(path_w, 1e-9)
                if eff_w > thresholds.tr_efficiency_max + 0.14:
                    continue
                if is_up_cand and (
                    c_t <= float(np.percentile(highs[t - w_c : t], 90))
                    or c_t <= float(np.percentile(closes[t - w_c : t], 93))
                ):
                    continue
                if is_dn_cand and (
                    c_t >= float(np.percentile(lows[t - w_c : t], 10))
                    or c_t >= float(np.percentile(closes[t - w_c : t], 7))
                ):
                    continue
                ch_pre = fit_channel_window(df_pre, atr_pre, ema_pre, window_bars=w_c, thresholds=thresholds)
                if ch_pre.classification == "TRADING_RANGE" and ch_pre.upper_touches >= 2 and ch_pre.lower_touches >= 2:
                    c_s, c_lo, c_hi, _, _, _ = compute_causal_frozen_tr_bounds(
                        df, atr, t - w_c, t - 1, thresholds=thresholds
                    )
                    if c_hi > c_lo:
                        if c_t > c_hi + buf:
                            frozen_tr_start = c_s
                            frozen_tr_end = t - 1
                            frozen_lo = c_lo
                            frozen_hi = c_hi
                            frozen_dir = "UP"
                            consec_out = 1
                            bo_start_idx = t
                            max_excursion = max(0.0, float(highs[t]) - c_hi)
                            break
                        if c_t < c_lo - buf:
                            frozen_tr_start = c_s
                            frozen_tr_end = t - 1
                            frozen_lo = c_lo
                            frozen_hi = c_hi
                            frozen_dir = "DOWN"
                            consec_out = 1
                            bo_start_idx = t
                            max_excursion = max(0.0, c_lo - float(lows[t]))
                            break

    if frozen_dir != "NONE":
        bo_st: Literal["INSIDE", "TEST", "BO_ATTEMPT", "BREAKOUT_CONFIRMED"] = (
            "BREAKOUT_CONFIRMED" if consec_out >= 2 else "BO_ATTEMPT"
        )
        return frozen_tr_start, frozen_tr_end, float(frozen_lo), float(frozen_hi), bo_st, frozen_dir

    if reclaimed_tr is not None:
        r_s, r_e, r_lo, r_hi, _ = reclaimed_tr
        ret_st: Literal["INSIDE", "TEST", "BO_ATTEMPT", "BREAKOUT_CONFIRMED"] = "INSIDE"
        ret_dr: Literal["NONE", "UP", "DOWN"] = "NONE"
        if float(highs[-1]) > r_hi:
            ret_st, ret_dr = "TEST", "UP"
        elif float(lows[-1]) < r_lo:
            ret_st, ret_dr = "TEST", "DOWN"
        return r_s, r_e, float(r_lo), float(r_hi), ret_st, ret_dr

    return None


def is_level_in_active_tr_midline(
    level_p: float,
    active_tr_low: Optional[float],
    active_tr_high: Optional[float],
) -> bool:
    """Deterministic pre-filter (Spec Section 1.1): exclude levels inside active TR 38%-62% midline chop zone."""
    if active_tr_low is None or active_tr_high is None or active_tr_high <= active_tr_low:
        return False
    tr_h = active_tr_high - active_tr_low
    return (active_tr_low + 0.38 * tr_h) <= level_p <= (active_tr_low + 0.62 * tr_h)


def count_level_body_slice_throughs(
    opens: np.ndarray,
    closes: np.ndarray,
    level_p: float,
    zone_tol: float,
    win_s: int,
    n: int,
) -> int:
    """Count full-body slice-through bars crossing straight across level_p (Spec Section 1.1 anti-chop filter)."""
    lo_b = np.minimum(opens[win_s:n], closes[win_s:n])
    hi_b = np.maximum(opens[win_s:n], closes[win_s:n])
    return int(np.sum((lo_b < level_p - 0.35 * zone_tol) & (hi_b > level_p + 0.35 * zone_tol)))


def evaluate_b0_key_level_signal_bar(
    opens: np.ndarray,
    highs: np.ndarray,
    lows: np.ndarray,
    closes: np.ndarray,
    atr_arr: np.ndarray,
    level_p: float,
    atr_ref: float,
    thresholds: EngineThresholds = DEFAULT_THRESHOLDS,
    allow_prev_bar: bool = True,
) -> Literal["BULL_REACTION", "BEAR_REACTION", "NONE"]:
    """Quantified current-bar (B0) Al Brooks Signal Bar Close trigger at a horizontal level (Spec Section 1.3).

    Shared between Treatment (`detect_horizontal_key_levels`) and Stage 3 Control Group (random levels)
    so both arms execute the exact same signal-bar trigger math with zero divergence.
    """
    n = len(closes)
    if n < 2:
        return "NONE"
    a_prev_raw = float(atr_arr[n - 2])
    atr_prev = a_prev_raw if (np.isfinite(a_prev_raw) and a_prev_raw > 0.0) else atr_ref
    zone_tol = thresholds.key_level_zone_atr * atr_ref

    o0 = float(opens[n - 1])
    h0 = float(highs[n - 1])
    l0 = float(lows[n - 1])
    c0 = float(closes[n - 1])
    rng0 = h0 - l0
    if rng0 <= 1e-9 or rng0 < thresholds.key_level_signal_min_range_atr * atr_prev:
        return "NONE"

    body0 = abs(c0 - o0)
    body_ratio0 = body0 / rng0
    close_pos0 = (c0 - l0) / rng0

    # Guard against B-1 itself being a strong breakout bar through level_p when B0 floats away without retesting
    o1 = float(opens[n - 2])
    h1 = float(highs[n - 2])
    l1 = float(lows[n - 2])
    c1 = float(closes[n - 2])
    rng1 = max(h1 - l1, 1e-9)
    br1 = abs(c1 - o1) / rng1
    prev_was_up_break = (c1 > level_p + 0.50 * atr_prev) and (c1 > o1) and (br1 >= 0.50)
    prev_was_dn_break = (c1 < level_p - 0.50 * atr_prev) and (c1 < o1) and (br1 >= 0.50)

    # Bull signal-bar rejection at support / bull polarity flip
    b0_sup_touch = (level_p - 0.90 * zone_tol) <= l0 <= (level_p + zone_tol)
    b1_sup_touch = (
        allow_prev_bar
        and (not prev_was_up_break)
        and (level_p - 0.90 * zone_tol) <= l1 <= (level_p + zone_tol)
        and l0 >= (level_p - 0.90 * zone_tol)
    )
    if (
        (b0_sup_touch or b1_sup_touch)
        and c0 >= level_p + 0.10 * atr_prev
        and close_pos0 >= thresholds.key_level_signal_close_pos
    ):
        lower_wick_ratio = (min(o0, c0) - l0) / rng0
        if (c0 > o0 and body_ratio0 >= 0.35) or (lower_wick_ratio >= 0.45 and c0 >= o0 - 0.15 * rng0):
            return "BULL_REACTION"

    # Bear signal-bar rejection at resistance / bear polarity flip (exact symmetric)
    b0_res_touch = (level_p - zone_tol) <= h0 <= (level_p + 0.90 * zone_tol)
    b1_res_touch = (
        allow_prev_bar
        and (not prev_was_dn_break)
        and (level_p - zone_tol) <= h1 <= (level_p + 0.90 * zone_tol)
        and h0 <= (level_p + 0.90 * zone_tol)
    )
    if (
        (b0_res_touch or b1_res_touch)
        and c0 <= level_p - 0.10 * atr_prev
        and close_pos0 <= (1.0 - thresholds.key_level_signal_close_pos)
    ):
        upper_wick_ratio = (h0 - max(o0, c0)) / rng0
        if (c0 < o0 and body_ratio0 >= 0.35) or (upper_wick_ratio >= 0.45 and c0 <= o0 + 0.15 * rng0):
            return "BEAR_REACTION"

    return "NONE"


def is_key_level_reaction_with_trend(
    reaction_dir: Literal["BULL_REACTION", "BEAR_REACTION", "NONE"],
    effective_cycle: MarketCycle,
    level_p: float,
    active_tr_low: Optional[float] = None,
    active_tr_high: Optional[float] = None,
    cycle_uncertain: bool = False,
) -> bool:
    """Objective alignment of a B0 key-level reaction with the active market cycle (Spec Section 1.5)."""
    if reaction_dir == "NONE" or cycle_uncertain:
        return False
    if effective_cycle in ("SPIKE_BULL", "TIGHT_BULL_CHANNEL", "BROAD_BULL_CHANNEL"):
        return reaction_dir == "BULL_REACTION"
    if effective_cycle in ("SPIKE_BEAR", "TIGHT_BEAR_CHANNEL", "BROAD_BEAR_CHANNEL"):
        return reaction_dir == "BEAR_REACTION"
    if (
        effective_cycle == "TRADING_RANGE"
        and active_tr_low is not None
        and active_tr_high is not None
        and active_tr_high > active_tr_low
    ):
        pos_l = (level_p - active_tr_low) / (active_tr_high - active_tr_low)
        return (reaction_dir == "BULL_REACTION" and pos_l <= 0.35) or (
            reaction_dir == "BEAR_REACTION" and pos_l >= 0.65
        )
    return False


def detect_horizontal_key_levels(
    df: pd.DataFrame,
    atr: pd.Series,
    swings: list[SwingPoint],
    segments: list[MarketSegment],
    prior_tr_low: Optional[float] = None,
    prior_tr_high: Optional[float] = None,
    effective_cycle: MarketCycle = "TRADING_RANGE",
    cycle_uncertain: bool = False,
    active_tr_low: Optional[float] = None,
    active_tr_high: Optional[float] = None,
    thresholds: EngineThresholds = DEFAULT_THRESHOLDS,
    max_levels: int = 2,
    include_idle: bool = False,
) -> list[HorizontalKeyLevel]:
    """Detect strictly causal reaction-verified horizontal Key Levels & 3-step S&R Flips (Stage 2 Spec Section 1).

    1) Zero look-ahead: confirmed swings (confirm_idx < n), prominent 3-bar local extremes (idx <= n - 4),
       and frozen/prior TR boundaries.
    2) Historical valid test requires >= key_level_reaction_min_atr * ATR reversal within
       key_level_reaction_window_bars BEFORE any opposite close break.
    3) Strict 3-step polarity flip (`flip_verified`): prior reaction -> close breakout -> opposite-side retest reaction.
    4) Current-bar (B0) mutually exclusive 5-state machine: BROKEN > REACTED (quantified Signal Bar Close) >
       TOUCHING > APPROACHING > IDLE.
    5) Deterministic pre-filters: active TR 38%-62% midline exclusion + anti-chop body slice-through guard.
    6) Ranking NEVER uses raw touch count: ranks by active state, flip_verified, with_trend, reaction crispness,
       and proximity to B0.close.
    """
    n = len(df)
    if n < 25:
        return []

    opens = df["open"].to_numpy(dtype=float)
    highs = df["high"].to_numpy(dtype=float)
    lows = df["low"].to_numpy(dtype=float)
    closes = df["close"].to_numpy(dtype=float)
    atr_arr = atr.to_numpy(dtype=float)
    fin_a = atr_arr[np.isfinite(atr_arr) & (atr_arr > 0.0)]
    atr_ref = float(fin_a[-1]) if len(fin_a) > 0 else max(float(np.median(highs - lows)), 1e-9)
    curr_close = float(closes[-1])

    win_s = max(0, n - 125)
    zone_tol = thresholds.key_level_zone_atr * atr_ref
    min_gap = max(3, int(thresholds.key_level_min_gap_bars))
    react_win = max(2, int(thresholds.key_level_reaction_window_bars))
    react_min_atr = float(thresholds.key_level_reaction_min_atr)
    break_close_atr = float(thresholds.key_level_break_close_atr)

    # 1) Collect strictly causal candidate price anchors
    raw_anchors: list[tuple[float, int]] = []
    for sw in swings:
        if sw.bar_idx >= win_s and sw.confirm_idx < n:
            raw_anchors.append((float(sw.price), int(sw.bar_idx)))

    for idx in range(max(win_s + 3, 3), n - 3):
        a_loc = float(atr_arr[idx]) if (np.isfinite(atr_arr[idx]) and atr_arr[idx] > 0.0) else atr_ref
        if highs[idx] >= float(np.max(highs[idx - 3 : idx])) and highs[idx] >= float(np.max(highs[idx + 1 : idx + 4])):
            local_base = min(float(np.min(lows[idx - 3 : idx + 1])), float(np.min(lows[idx : idx + 4])))
            if highs[idx] - local_base >= 0.90 * a_loc:
                raw_anchors.append((float(highs[idx]), idx))
        if lows[idx] <= float(np.min(lows[idx - 3 : idx])) and lows[idx] <= float(np.min(lows[idx + 1 : idx + 4])):
            local_peak = max(float(np.max(highs[idx - 3 : idx + 1])), float(np.max(highs[idx : idx + 4])))
            if local_peak - lows[idx] >= 0.90 * a_loc:
                raw_anchors.append((float(lows[idx]), idx))

    if prior_tr_high is not None and np.isfinite(prior_tr_high):
        raw_anchors.append((float(prior_tr_high), win_s))
    if prior_tr_low is not None and np.isfinite(prior_tr_low):
        raw_anchors.append((float(prior_tr_low), win_s))
    if active_tr_high is not None and np.isfinite(active_tr_high):
        raw_anchors.append((float(active_tr_high), win_s))
    if active_tr_low is not None and np.isfinite(active_tr_low):
        raw_anchors.append((float(active_tr_low), win_s))

    if not raw_anchors:
        return []

    # 2) Deterministic clustering within zone_tol
    raw_anchors.sort(key=lambda x: x[0])
    clusters: list[list[tuple[float, int]]] = [[raw_anchors[0]]]
    for item in raw_anchors[1:]:
        c_med = float(np.median([x[0] for x in clusters[-1]]))
        if abs(item[0] - c_med) <= zone_tol:
            clusters[-1].append(item)
        else:
            clusters.append([item])

    vis_slice_h = highs[max(0, n - 100) :]
    vis_slice_l = lows[max(0, n - 100) :]
    vis_hi = float(np.max(vis_slice_h))
    vis_lo = float(np.min(vis_slice_l))

    state_prio: dict[str, int] = {
        "REACTED": 4,
        "TOUCHING": 3,
        "APPROACHING": 2,
        "BROKEN": 1,
        "IDLE": 0,
    }
    candidates: list[tuple[tuple, HorizontalKeyLevel]] = []

    for cl in clusters:
        level_p = float(np.median([x[0] for x in cl]))
        if not (vis_lo - 0.5 * atr_ref <= level_p <= vis_hi + 0.5 * atr_ref):
            continue
        # Deterministic Pre-Filter #1: exclude active TR 38%-62% midline chop band
        if is_level_in_active_tr_midline(level_p, active_tr_low, active_tr_high):
            continue

        # 3) Strictly causal chronological scan for historical valid reactions & effective close breaks
        # Historical reaction tuple: (test_bar, side "R"/"S", confirm_bar, excursion_atr)
        hist_reactions: list[tuple[int, str, int, float]] = []
        last_react_test_bar = -999

        # Break events: (bar_idx, dir "UP"/"DOWN") — strictly requires crossing from the opposite established side
        # so a normal bounce away from support/resistance is NEVER misclassified as a duplicate breakout!
        break_events: list[tuple[int, str]] = []
        established_side: Optional[str] = None
        consec_above = 0
        consec_below = 0
        broke_on_b0 = False

        for k in range(win_s, n):
            a_prev_k = (
                float(atr_arr[k - 1])
                if (k >= 1 and np.isfinite(atr_arr[k - 1]) and atr_arr[k - 1] > 0.0)
                else atr_ref
            )
            o_k, h_k, l_k, c_k = float(opens[k]), float(highs[k]), float(lows[k]), float(closes[k])
            rng_k = max(h_k - l_k, 1e-9)
            body_ratio_k = abs(c_k - o_k) / rng_k
            brk_buf_k = break_close_atr * a_prev_k

            above_k = c_k > level_p + brk_buf_k
            below_k = c_k < level_p - brk_buf_k
            consec_above = (consec_above + 1) if above_k else 0
            consec_below = (consec_below + 1) if below_k else 0

            strong_up_brk = (c_k > level_p + 0.50 * a_prev_k) and (c_k > o_k) and (body_ratio_k >= 0.50)
            strong_dn_brk = (c_k < level_p - 0.50 * a_prev_k) and (c_k < o_k) and (body_ratio_k >= 0.50)

            if established_side is None:
                if above_k:
                    established_side = "ABOVE"
                elif below_k:
                    established_side = "BELOW"
            elif established_side == "BELOW" and (consec_above >= 2 or strong_up_brk):
                break_events.append((k, "UP"))
                established_side = "ABOVE"
                if k == n - 1:
                    broke_on_b0 = True
            elif established_side == "ABOVE" and (consec_below >= 2 or strong_dn_brk):
                break_events.append((k, "DOWN"))
                established_side = "BELOW"
                if k == n - 1:
                    broke_on_b0 = True

            # Historical reaction scan strictly for k <= n - 2 (needs >= 1 subsequent closed bar m < n)
            if k >= n - 1 or (k - last_react_test_bar) < min_gap:
                continue

            is_res = (
                (level_p - 0.35 * zone_tol) <= h_k <= (level_p + 0.85 * zone_tol)
                and c_k <= (level_p + 0.25 * zone_tol)
                and l_k < (level_p - 0.15 * zone_tol)
            )
            is_sup = (
                (level_p - 0.85 * zone_tol) <= l_k <= (level_p + 0.35 * zone_tol)
                and c_k >= (level_p - 0.25 * zone_tol)
                and h_k > (level_p + 0.15 * zone_tol)
            )
            if is_res and is_sup:
                if c_k <= level_p:
                    is_sup = False
                else:
                    is_res = False
            if not (is_res or is_sup):
                continue

            a_k = float(atr_arr[k]) if (np.isfinite(atr_arr[k]) and atr_arr[k] > 0.0) else atr_ref
            side_k = "R" if is_res else "S"
            m_end = min(k + react_win + 1, n)
            best_exc = 0.0
            confirm_m = -1
            for m in range(k + 1, m_end):
                a_m_prev = (
                    float(atr_arr[m - 1])
                    if (np.isfinite(atr_arr[m - 1]) and atr_arr[m - 1] > 0.0)
                    else a_k
                )
                if side_k == "R":
                    if float(closes[m]) > level_p + break_close_atr * a_m_prev:
                        break
                    exc_m = level_p - float(lows[m])
                else:
                    if float(closes[m]) < level_p - break_close_atr * a_m_prev:
                        break
                    exc_m = float(highs[m]) - level_p
                if exc_m > best_exc:
                    best_exc = exc_m
                if confirm_m < 0 and best_exc >= react_min_atr * a_k:
                    confirm_m = m
            if confirm_m >= 0:
                hist_reactions.append((k, side_k, confirm_m, best_exc / max(a_k, 1e-9)))
                last_react_test_bar = k

        # 4) Current bar B0 quantified Signal Bar Close & touch status (Spec Section 1.3)
        # Never treat a B-1 breakout bar itself as a subsequent opposite-side retest on B0
        last_break_bar = break_events[-1][0] if break_events else -1
        allow_prev_retest = last_break_bar != (n - 2)
        b0_react = evaluate_b0_key_level_signal_bar(
            opens,
            highs,
            lows,
            closes,
            atr_arr,
            level_p,
            atr_ref,
            thresholds=thresholds,
            allow_prev_bar=allow_prev_retest,
        )
        b0_touching = (
            (float(lows[-1]) <= level_p + zone_tol and float(highs[-1]) >= level_p - zone_tol)
            or (
                allow_prev_retest
                and n >= 2
                and float(lows[-2]) <= level_p + zone_tol
                and float(highs[-2]) >= level_p - zone_tol
            )
        )

        # 5) Strict 3-Step S&R Polarity Flip verification (Spec Section 1.2)
        # Bull Flip: confirmed R reaction at t1 -> UP close break at t2 > confirm(t1) -> S reaction at t3 > t2 (or B0 BULL_REACTION)
        # Bear Flip: confirmed S reaction at t1 -> DOWN close break at t2 > confirm(t1) -> R reaction at t3 > t2 (or B0 BEAR_REACTION)
        bull_flip_done = False
        bear_flip_done = False
        first_res_confirm = min((cm for _, sd, cm, _ in hist_reactions if sd == "R"), default=None)
        first_sup_confirm = min((cm for _, sd, cm, _ in hist_reactions if sd == "S"), default=None)
        if first_res_confirm is not None:
            up_brks_after = [tb for tb, dr in break_events if dr == "UP" and tb > first_res_confirm]
            if up_brks_after:
                t2_up = up_brks_after[0]
                if any(tk > t2_up and sd == "S" for tk, sd, _, _ in hist_reactions) or (
                    b0_react == "BULL_REACTION" and (n - 1) > t2_up and not broke_on_b0
                ):
                    bull_flip_done = True
        if first_sup_confirm is not None:
            dn_brks_after = [tb for tb, dr in break_events if dr == "DOWN" and tb > first_sup_confirm]
            if dn_brks_after:
                t2_dn = dn_brks_after[0]
                if any(tk > t2_dn and sd == "R" for tk, sd, _, _ in hist_reactions) or (
                    b0_react == "BEAR_REACTION" and (n - 1) > t2_dn and not broke_on_b0
                ):
                    bear_flip_done = True
        flip_verified = bull_flip_done or bear_flip_done

        n_hist = len(hist_reactions)
        n_res = sum(1 for _, sd, _, _ in hist_reactions if sd == "R")
        n_sup = sum(1 for _, sd, _, _ in hist_reactions if sd == "S")

        # Qualification gate (Spec Section 1.2): >= 2 confirmed historical reactions OR strict 3-step polarity flip
        if not (n_hist >= 2 or flip_verified):
            continue

        # Deterministic Pre-Filter #2: Anti-chop full-body slice-through guard (Spec Section 1.1)
        slice_throughs = count_level_body_slice_throughs(opens, closes, level_p, zone_tol, win_s, n)
        eff_react_cnt = n_hist + (1 if (b0_react != "NONE" and not broke_on_b0) else 0)
        if slice_throughs > max(2, eff_react_cnt):
            continue

        # 6) Mutually exclusive 5-state classification on B0 (Spec Section 1.4 Priority Order)
        last_react_bar = hist_reactions[-1][0] if hist_reactions else -1
        dist_atr = abs(curr_close - level_p) / max(atr_ref, 1e-9)

        kl_state: Literal["BROKEN", "REACTED", "TOUCHING", "APPROACHING", "IDLE"]
        final_react_dir: Literal["BULL_REACTION", "BEAR_REACTION", "NONE"] = "NONE"
        kl_break_idx: Optional[int] = None

        if broke_on_b0 or (last_break_bar > last_react_bar and not b0_touching and b0_react == "NONE"):
            kl_state = "BROKEN"
            kl_break_idx = last_break_bar
        elif b0_react != "NONE":
            kl_state = "REACTED"
            final_react_dir = b0_react
        elif b0_touching:
            kl_state = "TOUCHING"
        elif dist_atr <= thresholds.key_level_approach_atr:
            kl_state = "APPROACHING"
        else:
            kl_state = "IDLE"

        with_trend = (
            is_key_level_reaction_with_trend(
                final_react_dir,
                effective_cycle=effective_cycle,
                level_p=level_p,
                active_tr_low=active_tr_low,
                active_tr_high=active_tr_high,
                cycle_uncertain=cycle_uncertain,
            )
            if kl_state == "REACTED"
            else False
        )

        origin_idx = int(hist_reactions[0][0]) if hist_reactions else int(min(x[1] for x in cl))
        last_touch_idx = (
            (n - 1)
            if kl_state in ("REACTED", "TOUCHING")
            else (last_break_bar if kl_state == "BROKEN" and last_break_bar >= 0 else max(last_react_bar, origin_idx))
        )
        # Recency guard: ignore ancient levels with zero interaction in the last 80 bars
        if max(last_touch_idx, last_break_bar) < max(0, n - 80):
            continue

        # Reaction crispness = most recent confirmed reaction strength (or B0 bar range/ATR when fresh B0 flip)
        if hist_reactions:
            recent_strength = float(hist_reactions[-1][3])
        else:
            recent_strength = float((highs[-1] - lows[-1]) / max(atr_ref, 1e-9))

        if flip_verified:
            role: Literal["SR_FLIP", "RESISTANCE", "SUPPORT"] = "SR_FLIP"
            base_zh = "关键互换"
        elif n_res >= n_sup:
            role = "RESISTANCE"
            base_zh = "关键阻力"
        else:
            role = "SUPPORT"
            base_zh = "关键支撑"

        if kl_state == "REACTED":
            dir_zh = "顺势" if with_trend else "逆势"
            lbl_zh = f"{base_zh}(已反应·{dir_zh}) {level_p:.2f}"
        elif kl_state == "TOUCHING":
            lbl_zh = f"{base_zh}(触及中) {level_p:.2f}"
        elif kl_state == "APPROACHING":
            lbl_zh = f"{base_zh}(接近) {level_p:.2f}"
        elif kl_state == "BROKEN":
            lbl_zh = f"{base_zh}(已破) {level_p:.2f}"
        else:
            lbl_zh = f"{base_zh} {level_p:.2f}"

        rank_key = (
            state_prio[kl_state],
            int(flip_verified),
            int(with_trend),
            round(recent_strength, 3),
            -round(dist_atr, 3),
            -(n - 1 - last_touch_idx),
        )
        candidates.append(
            (
                rank_key,
                HorizontalKeyLevel(
                    price=round(level_p, 4),
                    origin_bar_idx=origin_idx,
                    last_touch_bar_idx=last_touch_idx,
                    state=kl_state,
                    reaction_direction=final_react_dir,
                    with_trend=with_trend,
                    reaction_count=n_hist,
                    reaction_strength_atr=round(recent_strength, 3),
                    distance_atr=round(dist_atr, 3),
                    flip_verified=flip_verified,
                    break_bar_idx=kl_break_idx,
                    touch_count=n_hist,
                    res_touches=n_res,
                    sup_touches=n_sup,
                    is_sr_flip=flip_verified,
                    role=role,
                    label_zh=lbl_zh[:40],
                ),
            )
        )

    candidates.sort(key=lambda item: item[0], reverse=True)
    selected: list[HorizontalKeyLevel] = []
    min_sep = 1.35 * atr_ref
    for _, kl in candidates:
        if (not include_idle) and kl.state == "IDLE":
            continue
        if any(abs(kl.price - ex.price) < min_sep for ex in selected):
            continue
        selected.append(kl)
        if len(selected) >= max_levels:
            break
    return selected


def detect_independent_structural_overlays(
    df: pd.DataFrame,
    atr: pd.Series,
    ema20: pd.Series,
    swings: list[SwingPoint],
    segments: list[MarketSegment],
    active_ch: ChannelFit,
    cycle_uncertain: bool,
    thresholds: EngineThresholds = DEFAULT_THRESHOLDS,
) -> list[StructuralOverlay]:
    """Detect independent, nestable Al Brooks geometric structures (strictly causal).

    Each pattern is evaluated independently and may legitimately nest inside/across channels:
    1) Contracting Triangle (HL + LH converging trendlines; dashed when awaiting breakout)
    2) Expanding Triangle (HH + LL diverging trendlines; dashed when unconfirmed)
    3) Independent Horizontal Core TR (high-overlap + >=2 touches both sides, including nested & pre-gap TRs)
    4) Candidate Trendlines (dashed rails when active cycle is UNCERTAIN and no triangle/TR covers right edge)
    """
    n = len(df)
    if n < 20:
        return []

    opens = df["open"].to_numpy(dtype=float)
    highs = df["high"].to_numpy(dtype=float)
    lows = df["low"].to_numpy(dtype=float)
    closes = df["close"].to_numpy(dtype=float)
    atr_arr = atr.to_numpy(dtype=float)
    fin_a = atr_arr[np.isfinite(atr_arr) & (atr_arr > 0.0)]
    atr_ref = float(fin_a[-1]) if len(fin_a) > 0 else max(float(np.median(highs - lows)), 1e-9)
    curr_close = float(closes[-1])
    gap_th = max(1.5, float(thresholds.gap_split_min_atr))

    overlays: list[StructuralOverlay] = []

    def _is_shock_gap_bar(g: int, mult_scale: float = 1.0) -> bool:
        if g <= 0 or g >= n:
            return False
        a_g = float(atr_arr[g - 1]) if (np.isfinite(atr_arr[g - 1]) and atr_arr[g - 1] > 0.0) else atr_ref
        air_g = max(lows[g] - highs[g - 1], lows[g - 1] - highs[g])
        open_g = abs(opens[g] - closes[g - 1])
        eff_th = gap_th * mult_scale
        return (air_g >= 0.85 * eff_th * a_g) or (open_g >= eff_th * a_g and air_g >= 0.50 * a_g)

    def _has_interior_giant_gap(s_i: int, e_i: int, mult: float = 2.0) -> bool:
        if e_i <= s_i + 1:
            return False
        scale = mult / max(gap_th, 1e-6)
        for g in range(s_i + 1, e_i + 1):
            if _is_shock_gap_bar(g, mult_scale=min(1.0, scale)):
                return True
        return False

    def _count_visits_1d(mask: np.ndarray, min_gap: int = 4, min_away: int = 2) -> int:
        visits = 0
        last_v = -10_000
        away = min_away
        for idx_b, hit in enumerate(mask):
            if hit:
                if away >= min_away and (idx_b - last_v) >= min_gap:
                    visits += 1
                    last_v = idx_b
                away = 0
            else:
                away += 1
        return visits

    # Shared causal swing-pivot floor for triangles & single-rail swing trendlines:
    # 1) Never reach backwards across a preceding directional trend boundary (even across an intermediate TR like A18).
    # 2) Never jump backwards across a shock-gap discontinuity (thresholds.gap_split_min_atr) inside the recent window.
    tri_win_start = max(0, n - 75)
    tri_min_start = tri_win_start
    if segments and len(segments) >= 2:
        last_seg = segments[-1]
        last_len = last_seg.end_idx - last_seg.start_idx + 1
        scan_end_idx = len(segments) - 1
        if (
            last_len < 18
            and last_seg.cycle in ("SPIKE_BULL", "SPIKE_BEAR")
            and segments[-2].cycle == "TRADING_RANGE"
        ):
            scan_end_idx = len(segments) - 2
        # Walk backwards to find the most recent preceding directional trend segment's right boundary
        for k_seg in range(scan_end_idx - 1, -1, -1):
            if segments[k_seg].cycle != "TRADING_RANGE":
                bound_idx = segments[k_seg + 1].start_idx if (k_seg + 1) < len(segments) else segments[k_seg].end_idx
                if (n - 1 - bound_idx) >= 16:
                    tri_min_start = max(tri_min_start, bound_idx - 2)
                break
    # Shock-gap floor: never anchor a triangle/trendline left of a shock-gap split if >= 14 bars sit after it
    for g_i in range(n - 13, max(tri_min_start, 1) - 1, -1):
        if _is_shock_gap_bar(g_i):
            tri_min_start = max(tri_min_start, g_i)
            break

    def _collect_causal_swing_pivots(min_start: int) -> tuple[list[tuple[int, float]], list[tuple[int, float]]]:
        """Strictly causal HH/HL/LH/LL swing points (confirmed swings + prominent >= 0.75 ATR 3-bar local extremes)."""
        h_pts: list[tuple[int, float]] = [
            (s.bar_idx, s.price) for s in swings if s.kind == "HIGH" and s.bar_idx >= min_start and s.confirm_idx < n
        ]
        l_pts: list[tuple[int, float]] = [
            (s.bar_idx, s.price) for s in swings if s.kind == "LOW" and s.bar_idx >= min_start and s.confirm_idx < n
        ]
        for idx in range(max(min_start + 3, 3), n - 3):
            a_loc = float(atr_arr[idx]) if (np.isfinite(atr_arr[idx]) and atr_arr[idx] > 0.0) else atr_ref
            if highs[idx] >= float(np.max(highs[idx - 3 : idx])) and highs[idx] >= float(np.max(highs[idx + 1 : idx + 4])):
                local_base = min(float(np.min(lows[idx - 3 : idx + 1])), float(np.min(lows[idx : idx + 4])))
                if (highs[idx] - local_base) >= 0.75 * a_loc and all(abs(idx - ex_i) >= 7 for ex_i, _ in h_pts):
                    h_pts.append((idx, float(highs[idx])))
            if lows[idx] <= float(np.min(lows[idx - 3 : idx])) and lows[idx] <= float(np.min(lows[idx + 1 : idx + 4])):
                local_peak = max(float(np.max(highs[idx - 3 : idx + 1])), float(np.max(highs[idx : idx + 4])))
                if (local_peak - lows[idx]) >= 0.75 * a_loc and all(abs(idx - ex_i) >= 7 for ex_i, _ in l_pts):
                    l_pts.append((idx, float(lows[idx])))
        h_pts.sort(key=lambda p: p[0])
        l_pts.sort(key=lambda p: p[0])
        return h_pts, l_pts

    def _eval_triangle(kind: Literal["CONTRACTING_TRIANGLE", "EXPANDING_TRIANGLE"]) -> Optional[StructuralOverlay]:
        hi_pts, lo_pts = _collect_causal_swing_pivots(tri_min_start)
        if len(hi_pts) < 2 or len(lo_pts) < 2:
            return None

        recent_hi = hi_pts[-7:]
        recent_lo = lo_pts[-7:]
        best_tri: Optional[tuple[float, StructuralOverlay]] = None

        for i1 in range(len(recent_hi)):
            for i2 in range(i1 + 1, len(recent_hi)):
                h1_i, h1_p = recent_hi[i1]
                h2_i, h2_p = recent_hi[i2]
                if h2_i - h1_i < 10:
                    continue
                if kind == "CONTRACTING_TRIANGLE" and h2_p >= h1_p - 0.30 * atr_ref:
                    continue
                if kind == "EXPANDING_TRIANGLE" and h2_p <= h1_p + 0.35 * atr_ref:
                    continue
                u_slope = (h2_p - h1_p) / float(h2_i - h1_i)
                if abs(u_slope) > 0.32 * atr_ref:
                    continue
                if kind == "CONTRACTING_TRIANGLE" and u_slope > -0.015 * atr_ref:
                    continue
                if kind == "EXPANDING_TRIANGLE" and u_slope < 0.015 * atr_ref:
                    continue

                for j1 in range(len(recent_lo)):
                    for j2 in range(j1 + 1, len(recent_lo)):
                        l1_i, l1_p = recent_lo[j1]
                        l2_i, l2_p = recent_lo[j2]
                        if l2_i - l1_i < 10:
                            continue
                        if kind == "CONTRACTING_TRIANGLE" and l2_p <= l1_p + 0.30 * atr_ref:
                            continue
                        if kind == "EXPANDING_TRIANGLE" and l2_p >= l1_p - 0.35 * atr_ref:
                            continue
                        l_slope = (l2_p - l1_p) / float(l2_i - l1_i)
                        if abs(l_slope) > 0.32 * atr_ref:
                            continue
                        if kind == "CONTRACTING_TRIANGLE" and l_slope < 0.015 * atr_ref:
                            continue
                        if kind == "EXPANDING_TRIANGLE" and l_slope > -0.015 * atr_ref:
                            continue

                        ov_s = min(h1_i, l1_i)
                        ov_e = n - 1
                        span = ov_e - ov_s + 1
                        max_span = 66 if kind == "EXPANDING_TRIANGLE" else 72
                        if not (15 <= span <= max_span):
                            continue
                        if kind == "CONTRACTING_TRIANGLE" and span < 20:
                            continue
                        # Latest anchor must be fresh (within 24 bars of right edge)
                        if (ov_e - max(h2_i, l2_i)) > 24:
                            continue
                        # Verify alternation across the 4 outer anchors (>= 2 allows 5/6-point H1-L1-H2-L2-H3)
                        pts4 = sorted(
                            [(h1_i, "H"), (h2_i, "H"), (l1_i, "L"), (l2_i, "L")],
                            key=lambda p: p[0],
                        )
                        alt_cnt = sum(1 for k in range(1, len(pts4)) if pts4[k][1] != pts4[k - 1][1])
                        if alt_cnt < 2:
                            continue
                        # Balanced rail start: prevent pairing a far-left prior-cycle pivot with a tiny recent opposite rail
                        if abs(h1_i - l1_i) > min(20, int(0.48 * span)):
                            continue
                        if _has_interior_giant_gap(ov_s, ov_e, mult=2.0):
                            continue

                        # Al Brooks Expanding Triangle (CARD-26-01 p.119, CARD-26-02 p.122, CARD-21-03 p.73):
                        # 1) MUST have >= 5 strictly alternating expanding pivots (3 pushes on one side + 2 on the other):
                        #    Top (HH MTR): H1 < L1 < H2(>H1) < L2(<L1) < H3(>H2)
                        #    Bottom (LL MTR): L1 < H1 < L2(<L1) < H2(>H1) < L3(<L2)
                        #    4 points alone (H1-L1-H2-L2) is indistinguishable from "Bull Trend + V-Crash"!
                        # 2) MUST be a sideways broadening TR oscillating across BOTH sides of EMA20 (never swallowing a
                        #    long one-sided Tight Channel), with balanced broadening rail slopes and non-TTR amplitude.
                        if kind == "EXPANDING_TRIANGLE":
                            has_5pt_top = (
                                h1_i < l1_i < l2_i < h2_i
                                and any(
                                    l1_i < hm_i < l2_i
                                    and hm_p >= h1_p + 0.25 * atr_ref
                                    and h2_p >= hm_p + 0.25 * atr_ref
                                    for hm_i, hm_p in hi_pts
                                )
                            )
                            has_5pt_bot = (
                                l1_i < h1_i < h2_i < l2_i
                                and any(
                                    h1_i < lm_i < h2_i
                                    and lm_p <= l1_p - 0.25 * atr_ref
                                    and l2_p <= lm_p - 0.25 * atr_ref
                                    for lm_i, lm_p in lo_pts
                                )
                            )
                            if not (has_5pt_top or has_5pt_bot):
                                continue
                            # Balanced broadening slopes (rejects steep bull channel + tiny dip asymmetry)
                            slope_hi_abs = abs(u_slope)
                            slope_lo_abs = abs(l_slope)
                            if max(slope_hi_abs, slope_lo_abs) > 3.5 * max(min(slope_hi_abs, slope_lo_abs), 1e-9):
                                continue
                            # Sideways two-sided EMA20 oscillation (cannot swallow a >= 18-bar one-sided Tight Channel!)
                            ema_sub = ema20.iloc[ov_s : ov_e + 1].to_numpy(dtype=float)
                            c_ov = closes[ov_s : ov_e + 1]
                            fin_e = np.isfinite(ema_sub)
                            if np.any(fin_e):
                                above_mask = c_ov[fin_e] > ema_sub[fin_e]
                                pct_above = float(np.mean(above_mask))
                                if not (0.22 <= pct_above <= 0.78):
                                    continue
                                max_streak = 0
                                cur_streak = 0
                                prev_side: Optional[bool] = None
                                for side in above_mask:
                                    b_side = bool(side)
                                    if prev_side is None or b_side == prev_side:
                                        cur_streak += 1
                                    else:
                                        cur_streak = 1
                                    prev_side = b_side
                                    if cur_streak > max_streak:
                                        max_streak = cur_streak
                                if max_streak >= 18:
                                    continue

                        # Anchor each trendline strictly at its first real pivot (zero backward floor-piercing extrapolation!)
                        u_start = float(h1_p)
                        u_end = h1_p + u_slope * float(ov_e - h1_i)
                        l_start = float(l1_p)
                        l_end = l1_p + l_slope * float(ov_e - l1_i)

                        common_s = max(h1_i, l1_i)
                        if (ov_e - common_s) < max(12, int(0.50 * span)):
                            continue
                        u_at_common = h1_p + u_slope * float(common_s - h1_i)
                        l_at_common = l1_p + l_slope * float(common_s - l1_i)
                        w_start = u_at_common - l_at_common
                        w_end = u_end - l_end
                        if w_start <= 0.0 or w_end <= 0.0:
                            continue

                        if kind == "CONTRACTING_TRIANGLE":
                            if w_start < 1.8 * atr_ref or w_end < 0.15 * atr_ref or w_end > 0.78 * w_start:
                                continue
                            # Reject "steep prior-trend cliff + flat bottom TR" illusions where the leading rail floats
                            # in empty sky far above/below the shared consolidation price action [common_s..ov_e].
                            post_hi = float(np.max(highs[common_s : ov_e + 1]))
                            post_lo = float(np.min(lows[common_s : ov_e + 1]))
                            if h1_i < l1_i:
                                lead_void_atr = (u_at_common - post_hi) / max(atr_ref, 1e-9)
                                unrev_ratio = (h1_p - post_hi) / max(h1_p - l1_p, 1e-9)
                            else:
                                lead_void_atr = (post_lo - l_at_common) / max(atr_ref, 1e-9)
                                unrev_ratio = (post_lo - l1_p) / max(h1_p - l1_p, 1e-9)
                            if lead_void_atr > 1.80 or unrev_ratio > 0.50:
                                continue
                        else:
                            if (
                                w_start < 1.0 * atr_ref
                                or w_end < 2.2 * atr_ref
                                or w_end < thresholds.expanding_tr_ratio * w_start
                                or w_end > 10.5 * atr_ref
                            ):
                                continue

                        # Bar containment & right-tail rail contact over the shared triangle span
                        xs = np.arange(common_s, ov_e + 1, dtype=float)
                        u_grid = h1_p + u_slope * (xs - float(h1_i))
                        l_grid = l1_p + l_slope * (xs - float(l1_i))
                        h_sub = highs[common_s : ov_e + 1]
                        l_sub = lows[common_s : ov_e + 1]
                        mids = 0.5 * (h_sub + l_sub)
                        c_sub = closes[common_s : ov_e + 1]
                        pad = 0.45 * atr_ref
                        contain = float(np.mean((mids >= l_grid - pad) & (mids <= u_grid + pad)))
                        if contain < 0.75:
                            continue

                        # Right-tail contact check: in the most recent 45% of the triangle, price must actively respect
                        # BOTH upper and lower rails (rejects stale expanding lines shooting off into empty sky!)
                        tail_off = max(0, int(len(xs) * 0.55))
                        tail_u_dist = float(np.min(np.abs(h_sub[tail_off:] - u_grid[tail_off:])))
                        tail_l_dist = float(np.min(np.abs(l_sub[tail_off:] - l_grid[tail_off:])))
                        if kind == "EXPANDING_TRIANGLE":
                            if tail_u_dist > 1.25 * atr_ref or tail_l_dist > 1.25 * atr_ref:
                                continue
                        else:
                            if tail_u_dist > 1.35 * atr_ref or tail_l_dist > 1.35 * atr_ref:
                                continue

                        # Per-rail full-span integrity (excluding last 3 bars): neither rail may slice across prior swings/closes
                        if ov_e - h1_i > 6:
                            xs_u = np.arange(h1_i, ov_e - 2, dtype=float)
                            u_full = h1_p + u_slope * (xs_u - float(h1_i))
                            if float(np.mean(closes[h1_i : ov_e - 2] > u_full + 0.50 * atr_ref)) > 0.10:
                                continue
                            if float(np.max(highs[h1_i : ov_e - 2] - u_full)) > 1.35 * atr_ref:
                                continue
                        if ov_e - l1_i > 6:
                            xs_l = np.arange(l1_i, ov_e - 2, dtype=float)
                            l_full = l1_p + l_slope * (xs_l - float(l1_i))
                            if float(np.mean(closes[l1_i : ov_e - 2] < l_full - 0.50 * atr_ref)) > 0.10:
                                continue
                            if float(np.min(lows[l1_i : ov_e - 2] - l_full)) < -1.35 * atr_ref:
                                continue

                        # Reject stale patterns where interior bars (excluding last 3 bars) closed well outside
                        if len(c_sub) > 6:
                            c_int = c_sub[:-3]
                            u_int = u_grid[:-3]
                            l_int = l_grid[:-3]
                            out_int = float(np.mean((c_int > u_int + 0.55 * atr_ref) | (c_int < l_int - 0.55 * atr_ref)))
                            if out_int > 0.12:
                                continue

                        # Check if price is still inside (developing/unconfirmed -> dashed) or broke out
                        broke_out = (curr_close > u_end + 0.15 * atr_ref) or (curr_close < l_end - 0.15 * atr_ref)
                        if kind == "CONTRACTING_TRIANGLE":
                            confirmed = broke_out
                            lbl_zh = "收敛三角(突破)" if broke_out else "收敛三角(待突破)"
                            geom_score = (1.0 - w_end / max(w_start, 1e-9)) * 2.0 + contain * 2.0 + alt_cnt * 0.4
                        else:
                            confirmed = broke_out
                            lbl_zh = "扩张三角(突破)" if broke_out else "扩张三角(未定)"
                            geom_score = min(1.5, (w_end / max(w_start, 1e-9)) - 1.0) * 1.5 + contain * 2.0 + alt_cnt * 0.4

                        # Slightly prefer recency and cleaner fit
                        score = geom_score - 0.01 * (ov_e - max(h2_i, l2_i)) + 0.015 * min(span, 50)
                        cand_ov = StructuralOverlay(
                            kind=kind,
                            start_idx=ov_s,
                            end_idx=ov_e,
                            upper_start_idx=h1_i,
                            lower_start_idx=l1_i,
                            upper_start=round(float(u_start), 4),
                            upper_end=round(float(u_end), 4),
                            lower_start=round(float(l_start), 4),
                            lower_end=round(float(l_end), 4),
                            confirmed=confirmed,
                            label_zh=lbl_zh,
                            upper_touches=2,
                            lower_touches=2,
                        )
                        if best_tri is None or score > best_tri[0]:
                            best_tri = (score, cand_ov)

        return best_tri[1] if best_tri is not None else None

    def _eval_single_swing_trendline() -> Optional[StructuralOverlay]:
        """Single-rail causal swing trendline fallback when only ONE side has valid HH/HL/LH/LL pivots.

        Never forces a fake 2-rail triangle if the opposite side has no valid converging rail; also never duplicates
        an active Trend Channel's own primary trendline (only emits in TR/UNCERTAIN or counter-channel direction).
        """
        eff_c = "UNCERTAIN" if cycle_uncertain else active_ch.classification
        if eff_c in ("SPIKE_BULL", "SPIKE_BEAR"):
            return None
        allow_upper = eff_c in ("TRADING_RANGE", "UNCERTAIN", "TIGHT_BULL_CHANNEL", "BROAD_BULL_CHANNEL")
        allow_lower = eff_c in ("TRADING_RANGE", "UNCERTAIN", "TIGHT_BEAR_CHANNEL", "BROAD_BEAR_CHANNEL")

        hi_pts, lo_pts = _collect_causal_swing_pivots(tri_min_start)
        ov_e = n - 1
        best_tl: Optional[tuple[float, StructuralOverlay]] = None

        if allow_upper and len(hi_pts) >= 2:
            rec_h = hi_pts[-6:]
            for i1 in range(len(rec_h)):
                for i2 in range(i1 + 1, len(rec_h)):
                    h1_i, h1_p = rec_h[i1]
                    h2_i, h2_p = rec_h[i2]
                    if h2_i - h1_i < 10 or (ov_e - h1_i + 1) < 14 or (ov_e - h2_i) > 20:
                        continue
                    if h2_p >= h1_p - 0.35 * atr_ref:
                        continue
                    u_sl = (h2_p - h1_p) / float(h2_i - h1_i)
                    if not (-0.28 * atr_ref <= u_sl <= -0.020 * atr_ref):
                        continue
                    if _has_interior_giant_gap(h1_i, ov_e, mult=2.0):
                        continue
                    # Require meaningful swing pullback between h1 and h2 (>= 1.0 ATR below rail)
                    mid_xs = np.arange(h1_i + 1, h2_i, dtype=float)
                    if len(mid_xs) == 0:
                        continue
                    mid_rail = h1_p + u_sl * (mid_xs - float(h1_i))
                    if float(np.max(mid_rail - lows[h1_i + 1 : h2_i])) < 1.0 * atr_ref:
                        continue
                    # Strict interior integrity (excluding last 3 bars where breakout may happen)
                    if ov_e - h1_i > 5:
                        xs_u = np.arange(h1_i, ov_e - 2, dtype=float)
                        u_full = h1_p + u_sl * (xs_u - float(h1_i))
                        if float(np.mean(closes[h1_i : ov_e - 2] > u_full + 0.35 * atr_ref)) > 0.05:
                            continue
                        if float(np.max(highs[h1_i : ov_e - 2] - u_full)) > 0.90 * atr_ref:
                            continue
                    # Right-tail relevance: price respected this rail within last 40% of span
                    xs_all = np.arange(h1_i, ov_e + 1, dtype=float)
                    u_all = h1_p + u_sl * (xs_all - float(h1_i))
                    t_off = max(0, int(len(xs_all) * 0.60))
                    if float(np.min(np.abs(highs[h1_i + t_off : ov_e + 1] - u_all[t_off:]))) > 1.10 * atr_ref:
                        continue
                    # Count distinct touch clusters along the rail
                    near_u = np.abs(highs[h1_i : ov_e + 1] - u_all) <= 0.45 * atr_ref
                    u_touches = max(2, _count_visits_1d(near_u, min_gap=5, min_away=2))
                    u_end = h1_p + u_sl * float(ov_e - h1_i)
                    broke = curr_close > u_end + 0.15 * atr_ref
                    lbl = "下降趋势线(突破)" if broke else "下降趋势线(未破)"
                    sc = u_touches * 1.5 + min(ov_e - h1_i, 45) * 0.03 - 0.02 * (ov_e - h2_i)
                    cand = StructuralOverlay(
                        kind="SWING_TRENDLINE",
                        start_idx=h1_i,
                        end_idx=ov_e,
                        upper_start_idx=h1_i,
                        lower_start_idx=None,
                        upper_start=round(float(h1_p), 4),
                        upper_end=round(float(u_end), 4),
                        lower_start=round(float(h1_p), 4),
                        lower_end=round(float(u_end), 4),
                        rail_side="UPPER",
                        confirmed=broke,
                        label_zh=lbl,
                        upper_touches=u_touches,
                        lower_touches=0,
                    )
                    if best_tl is None or sc > best_tl[0]:
                        best_tl = (sc, cand)

        if allow_lower and len(lo_pts) >= 2:
            rec_l = lo_pts[-6:]
            for j1 in range(len(rec_l)):
                for j2 in range(j1 + 1, len(rec_l)):
                    l1_i, l1_p = rec_l[j1]
                    l2_i, l2_p = rec_l[j2]
                    if l2_i - l1_i < 10 or (ov_e - l1_i + 1) < 14 or (ov_e - l2_i) > 20:
                        continue
                    if l2_p <= l1_p + 0.35 * atr_ref:
                        continue
                    l_sl = (l2_p - l1_p) / float(l2_i - l1_i)
                    if not (0.020 * atr_ref <= l_sl <= 0.28 * atr_ref):
                        continue
                    if _has_interior_giant_gap(l1_i, ov_e, mult=2.0):
                        continue
                    mid_xs = np.arange(l1_i + 1, l2_i, dtype=float)
                    if len(mid_xs) == 0:
                        continue
                    mid_rail = l1_p + l_sl * (mid_xs - float(l1_i))
                    if float(np.max(highs[l1_i + 1 : l2_i] - mid_rail)) < 1.0 * atr_ref:
                        continue
                    if ov_e - l1_i > 5:
                        xs_l = np.arange(l1_i, ov_e - 2, dtype=float)
                        l_full = l1_p + l_sl * (xs_l - float(l1_i))
                        if float(np.mean(closes[l1_i : ov_e - 2] < l_full - 0.35 * atr_ref)) > 0.05:
                            continue
                        if float(np.min(lows[l1_i : ov_e - 2] - l_full)) < -0.90 * atr_ref:
                            continue
                    xs_all = np.arange(l1_i, ov_e + 1, dtype=float)
                    l_all = l1_p + l_sl * (xs_all - float(l1_i))
                    t_off = max(0, int(len(xs_all) * 0.60))
                    if float(np.min(np.abs(lows[l1_i + t_off : ov_e + 1] - l_all[t_off:]))) > 1.10 * atr_ref:
                        continue
                    near_l = np.abs(lows[l1_i : ov_e + 1] - l_all) <= 0.45 * atr_ref
                    l_touches = max(2, _count_visits_1d(near_l, min_gap=5, min_away=2))
                    l_end = l1_p + l_sl * float(ov_e - l1_i)
                    broke = curr_close < l_end - 0.15 * atr_ref
                    lbl = "上升趋势线(突破)" if broke else "上升趋势线(未破)"
                    sc = l_touches * 1.5 + min(ov_e - l1_i, 45) * 0.03 - 0.02 * (ov_e - l2_i)
                    cand = StructuralOverlay(
                        kind="SWING_TRENDLINE",
                        start_idx=l1_i,
                        end_idx=ov_e,
                        upper_start_idx=None,
                        lower_start_idx=l1_i,
                        upper_start=round(float(l1_p), 4),
                        upper_end=round(float(l_end), 4),
                        lower_start=round(float(l1_p), 4),
                        lower_end=round(float(l_end), 4),
                        rail_side="LOWER",
                        confirmed=broke,
                        label_zh=lbl,
                        upper_touches=0,
                        lower_touches=l_touches,
                    )
                    if best_tl is None or sc > best_tl[0]:
                        best_tl = (sc, cand)

        return best_tl[1] if best_tl is not None else None

    # 1) Detect Contracting Triangle, Expanding Triangle, or Single-Rail Validated Swing Trendline fallback
    contracting_ov = _eval_triangle("CONTRACTING_TRIANGLE")
    if contracting_ov is not None:
        overlays.append(contracting_ov)
    else:
        expanding_ov = _eval_triangle("EXPANDING_TRIANGLE")
        if expanding_ov is not None:
            overlays.append(expanding_ov)
        else:
            single_tl_ov = _eval_single_swing_trendline()
            if single_tl_ov is not None:
                overlays.append(single_tl_ov)

    # 2) Detect Independent Nested Active Horizontal Core TR (may overlap trailing part of a preceding channel!)
    def _eval_horizontal_core_tr(s_min: int, s_max: int, end_i: int, require_near_close: bool) -> Optional[StructuralOverlay]:
        best_tr: Optional[tuple[float, StructuralOverlay]] = None
        for s_cand in range(s_min, s_max + 1, 3):
            if end_i - s_cand + 1 < 18:
                continue
            if _has_interior_giant_gap(s_cand, end_i, mult=2.0):
                continue
            cs, clo, chi, bo_bars, bo_st, _ = compute_causal_frozen_tr_bounds(
                df, atr, s_cand, end_i, thresholds=thresholds
            )
            is_active_bo = bo_st in ("BO_ATTEMPT", "BREAKOUT_CONFIRMED")
            if require_near_close:
                core_end = (
                    min(end_i, bo_bars[0] - 1)
                    if (is_active_bo and bo_bars and bo_bars[0] > cs + 14)
                    else end_i
                )
            else:
                # For Pre-Gap TR: keep frozen bounds and separate ONLY a recent trailing pre-gap breakout run
                trail_bo_start: Optional[int] = None
                if is_active_bo and bo_bars and bo_bars[-1] >= end_i - 2:
                    trail_bo_start = bo_bars[-1]
                    for b_i in reversed(bo_bars[:-1]):
                        if trail_bo_start - b_i <= 2:
                            trail_bo_start = b_i
                        else:
                            break
                if trail_bo_start is not None:
                    if (end_i - trail_bo_start + 1) > thresholds.pre_gap_tr_max_trailing_bo_bars:
                        continue
                    core_end = (trail_bo_start - 1) if (trail_bo_start > cs + 14) else end_i
                else:
                    core_end = end_i

            span = core_end - cs + 1
            if span < 15 or (end_i - cs + 1) < 18 or chi <= clo:
                continue
            tr_h = chi - clo
            if tr_h < 1.4 * atr_ref or tr_h > thresholds.nested_tr_max_width_atr * atr_ref:
                continue

            # Reject candidates whose initial 15-bar seed window swallows a leading >1.5 ATR climax leg
            seed_end = min(core_end, cs + 14)
            seed_over_atr = max(
                float(np.max(highs[cs : seed_end + 1])) - chi,
                clo - float(np.min(lows[cs : seed_end + 1])),
                0.0,
            ) / atr_ref
            if seed_over_atr > thresholds.nested_tr_max_seed_spike_atr:
                continue

            near_tol = 1.80 * atr_ref if is_active_bo else 0.50 * atr_ref
            if require_near_close and not (clo - near_tol <= closes[end_i] <= chi + near_tol):
                continue

            sub_h = highs[cs : core_end + 1]
            sub_l = lows[cs : core_end + 1]
            sub_c = closes[cs : core_end + 1]
            mids = 0.5 * (sub_h + sub_l)
            contain = float(np.mean((mids >= clo - 0.30 * atr_ref) & (mids <= chi + 0.30 * atr_ref)))
            if contain < 0.78:
                continue

            ovs = [bar_overlap_ratio(sub_h[k - 1], sub_l[k - 1], sub_h[k], sub_l[k]) for k in range(1, span)]
            mean_ov = float(np.mean(ovs)) if ovs else 0.0
            if mean_ov < 0.42:
                continue

            # Independent top & bottom boundary tests (>= 2 each) + >= 3 alternating swings;
            # cap touch zone at nested_tr_max_touch_zone_atr so bloated hollow walls cannot borrow distant bars
            zone_band = min(max(0.45 * atr_ref, 0.24 * tr_h), thresholds.nested_tr_max_touch_zone_atr * atr_ref)
            u_vis = _count_visits_1d((sub_h >= chi - zone_band) & (sub_h <= chi + 0.9 * atr_ref), min_gap=4, min_away=2)
            l_vis = _count_visits_1d((sub_l <= clo + zone_band) & (sub_l >= clo - 0.9 * atr_ref), min_gap=4, min_away=2)
            if u_vis < 2 or l_vis < 2:
                continue

            alt_state: Optional[str] = None
            t_v, b_v = 0, 0
            for k in range(span):
                in_t = sub_h[k] >= chi - zone_band
                in_b = sub_l[k] <= clo + zone_band
                if in_t and not in_b:
                    if alt_state != "T":
                        alt_state = "T"
                        t_v += 1
                elif in_b and not in_t:
                    if alt_state != "B":
                        alt_state = "B"
                        b_v += 1
            if (t_v + b_v - 1) < 3:
                continue

            # Horizontal flatness via simple OLS slope over closes
            xs = np.arange(span, dtype=float)
            xm = float(np.mean(xs))
            cm = float(np.mean(sub_c))
            denom = float(np.sum((xs - xm) ** 2))
            slope_ols = float(np.sum((xs - xm) * (sub_c - cm)) / max(denom, 1e-9))
            norm_s = abs(slope_ols) / atr_ref
            drift_atr = norm_s * float(span)
            max_slope = 0.036 if require_near_close else 0.068
            if norm_s > max_slope or (require_near_close and drift_atr > thresholds.tr_total_drift_atr * 1.15):
                continue

            # Clipped interior vertical utilization: penalize hollow boxes with >15% empty vertical air
            in_h = np.minimum(sub_h, chi)
            in_l = np.maximum(sub_l, clo)
            fill_in = max(
                0.0,
                min(1.0, (float(np.percentile(in_h, 95)) - float(np.percentile(in_l, 5))) / max(tr_h, 1e-6)),
            )
            hollow_pen = max(0.0, thresholds.nested_tr_min_fill_ratio - fill_in) * 14.0
            span_term = (min(span, 44) * 0.05) if not require_near_close else (span * 0.06)

            score = (
                span_term
                + ((u_vis + l_vis) * 0.55)
                + (contain * 2.0)
                + (mean_ov * 1.2)
                - hollow_pen
                - (norm_s * 18.0)
            )
            out_end = core_end if (not require_near_close and is_active_bo) else end_i
            cand_tr = StructuralOverlay(
                kind="TRADING_RANGE",
                start_idx=cs,
                end_idx=out_end,
                upper_start=round(float(chi), 4),
                upper_end=round(float(chi), 4),
                lower_start=round(float(clo), 4),
                lower_end=round(float(clo), 4),
                confirmed=True,
                label_zh=f"震荡区间 {clo:.0f}~{chi:.0f}" if chi >= 50.0 else f"震荡区间 {clo:.2f}~{chi:.2f}",
                upper_touches=u_vis,
                lower_touches=l_vis,
                breakout_bar_indices=bo_bars,
            )
            if best_tr is None or score > best_tr[0]:
                best_tr = (score, cand_tr)
        return best_tr[1] if best_tr is not None else None

    # Active trailing nested TR (independent of whether preceding bars belong to a channel)
    active_tr_ov = _eval_horizontal_core_tr(max(0, n - 82), max(0, n - 18), n - 1, require_near_close=True)
    if active_tr_ov is not None:
        # Emit if active cycle is not already an identical non-nested TR box, OR if nested TR spans >= 8 bars earlier
        is_redundant_main_tr = (
            (not cycle_uncertain)
            and active_ch.classification == "TRADING_RANGE"
            and segments
            and segments[-1].cycle == "TRADING_RANGE"
            and abs(active_tr_ov.start_idx - segments[-1].start_idx) < 8
        )
        if not is_redundant_main_tr:
            overlays.append(active_tr_ov)

    # 3) Pre-gap consolidated horizontal TR overlay (e.g., long EMA TR sitting cleanly right before a major shock gap)
    if segments and len(segments) >= 2:
        shock_gap_idx: Optional[int] = None
        cand_last_s = segments[-1].start_idx
        if 28 <= cand_last_s < n - 4:
            a_g0 = atr_arr[cand_last_s - 1] if (np.isfinite(atr_arr[cand_last_s - 1]) and atr_arr[cand_last_s - 1] > 0.0) else atr_ref
            if max(lows[cand_last_s] - highs[cand_last_s - 1], lows[cand_last_s - 1] - highs[cand_last_s]) >= thresholds.gap_split_min_atr * a_g0:
                shock_gap_idx = cand_last_s
        if shock_gap_idx is None:
            for g_scan in range(n - 5, 27, -1):
                a_gs = atr_arr[g_scan - 1] if (np.isfinite(atr_arr[g_scan - 1]) and atr_arr[g_scan - 1] > 0.0) else atr_ref
                if max(lows[g_scan] - highs[g_scan - 1], lows[g_scan - 1] - highs[g_scan]) >= max(2.2, thresholds.gap_split_min_atr) * a_gs:
                    shock_gap_idx = g_scan
                    break
        if shock_gap_idx is not None:
            pre_bound = max(0, shock_gap_idx - 80)
            for g_back in range(shock_gap_idx - 2, max(1, pre_bound), -1):
                ab = atr_arr[g_back - 1] if (np.isfinite(atr_arr[g_back - 1]) and atr_arr[g_back - 1] > 0.0) else atr_ref
                if max(lows[g_back] - highs[g_back - 1], lows[g_back - 1] - highs[g_back]) >= thresholds.gap_split_min_atr * ab:
                    pre_bound = g_back
                    break
            pre_end = shock_gap_idx - 1
            if pre_end - pre_bound + 1 >= 24:
                pre_gap_tr = _eval_horizontal_core_tr(pre_bound, max(pre_bound, pre_end - 22), pre_end, require_near_close=False)
                if pre_gap_tr is not None:
                    # Avoid duplicating if a single prior TR segment already covers >= 85% of the same span
                    already_covered = any(
                        seg.cycle == "TRADING_RANGE"
                        and abs(seg.start_idx - pre_gap_tr.start_idx) <= 5
                        and abs(seg.end_idx - pre_gap_tr.end_idx) <= 5
                        for seg in segments[:-1]
                    )
                    if not already_covered:
                        lbl_pre = (
                            f"跳空前震荡区间 {pre_gap_tr.lower_start:.0f}~{pre_gap_tr.upper_start:.0f}"
                            if pre_gap_tr.upper_start >= 50.0
                            else f"跳空前震荡区间 {pre_gap_tr.lower_start:.2f}~{pre_gap_tr.upper_start:.2f}"
                        )
                        overlays.append(pre_gap_tr.model_copy(update={"label_zh": lbl_pre}))

    # 4) Dashed candidate trendlines whenever active regime is UNCERTAIN and right edge has no triangle/active TR overlay
    has_right_overlay = any(ov.end_idx >= n - 2 for ov in overlays)
    if cycle_uncertain and not has_right_overlay and segments:
        last_seg = segments[-1]
        s_c = max(0, min(last_seg.start_idx, n - 12))
        e_c = n - 1
        if (e_c - s_c + 1) >= 12 and not _has_interior_giant_gap(s_c, e_c, mult=2.0):
            sub_df = df.iloc[s_c : e_c + 1]
            ch_cand = fit_channel_window(
                sub_df, atr.iloc[s_c : e_c + 1], ema20.iloc[s_c : e_c + 1], window_bars=len(sub_df), thresholds=thresholds
            )
            if ch_cand.width_in_atr <= 6.2:
                t_grid = np.linspace(0.0, 1.0, len(sub_df))
                u_l = ch_cand.upper_start + (ch_cand.upper_end - ch_cand.upper_start) * t_grid
                l_l = ch_cand.lower_start + (ch_cand.lower_end - ch_cand.lower_start) * t_grid
                mids = 0.5 * (highs[s_c : e_c + 1] + lows[s_c : e_c + 1])
                contain = float(np.mean((mids >= l_l - 0.40 * atr_ref) & (mids <= u_l + 0.40 * atr_ref)))
                if contain >= 0.65:
                    overlays.append(
                        StructuralOverlay(
                            kind="CANDIDATE_TRENDLINE",
                            start_idx=s_c,
                            end_idx=e_c,
                            upper_start=round(float(ch_cand.upper_start), 4),
                            upper_end=round(float(ch_cand.upper_end), 4),
                            lower_start=round(float(ch_cand.lower_start), 4),
                            lower_end=round(float(ch_cand.lower_end), 4),
                            confirmed=False,
                            label_zh="候选趋势线(未定)",
                            upper_touches=ch_cand.upper_touches,
                            lower_touches=ch_cand.lower_touches,
                        )
                    )

    return overlays[:3]


def _is_expanding_trading_range(
    sub_df: pd.DataFrame,
    thresholds: EngineThresholds = DEFAULT_THRESHOLDS,
) -> bool:
    """True when second half of a TRADING_RANGE segment expands both high and low wider than first half."""
    w = len(sub_df)
    if w < 14:
        return False
    mid = w // 2
    h1, l1 = float(sub_df["high"].iloc[:mid].max()), float(sub_df["low"].iloc[:mid].min())
    h2, l2 = float(sub_df["high"].iloc[mid:].max()), float(sub_df["low"].iloc[mid:].min())
    r1 = max(h1 - l1, 1e-9)
    r2 = max(h2 - l2, 1e-9)
    return (r2 >= thresholds.expanding_tr_ratio * r1) and (h2 > h1) and (l2 < l1)


def _regime_family(cycle: MarketCycle) -> str:
    """Coarse Al Brooks directional regime family: BULL trend, BEAR trend, or TR."""
    if cycle in ("SPIKE_BULL", "TIGHT_BULL_CHANNEL", "BROAD_BULL_CHANNEL"):
        return "BULL"
    if cycle in ("SPIKE_BEAR", "TIGHT_BEAR_CHANNEL", "BROAD_BEAR_CHANNEL"):
        return "BEAR"
    return "TR"


def _detect_nested_breakout_sub_legs(
    df: pd.DataFrame,
    atr: pd.Series,
    ema20: pd.Series,
    seg: MarketSegment,
) -> list[str]:
    """Detect strong interior directional breakout sub-legs inside a broader Channel or TR (structure-within-structure)."""
    seg_len = seg.end_idx - seg.start_idx + 1
    if seg_len < 24 or seg.cycle not in ("BROAD_BULL_CHANNEL", "BROAD_BEAR_CHANNEL", "TRADING_RANGE"):
        return []

    sub = df.iloc[seg.start_idx : seg.end_idx + 1]
    highs = sub["high"].to_numpy(dtype=float)
    lows = sub["low"].to_numpy(dtype=float)
    closes = sub["close"].to_numpy(dtype=float)
    ema_arr = ema20.iloc[seg.start_idx : seg.end_idx + 1].to_numpy(dtype=float)
    atr_arr = atr.iloc[seg.start_idx : seg.end_idx + 1].to_numpy(dtype=float)
    fin_atr = atr_arr[np.isfinite(atr_arr) & (atr_arr > 0.0)]
    atr_ref = float(np.median(fin_atr)) if len(fin_atr) > 0 else 1e-9

    m = len(sub)
    found: list[tuple[float, int, int, str]] = []
    # Find contiguous one-sided EMA20 thrust runs of 7..22 bars with >= 2.4 ATR net advance
    for direction in ("BULL", "BEAR"):
        on_side = (closes > ema_arr) if direction == "BULL" else (closes < ema_arr)
        i = 0
        while i < m:
            if not on_side[i]:
                i += 1
                continue
            j = i
            while j < m and on_side[j]:
                j += 1
            run_len = j - i
            if 7 <= run_len <= min(26, m - 6):
                net = (closes[j - 1] - lows[i]) if direction == "BULL" else (highs[i] - closes[j - 1])
                net_atr = net / max(atr_ref, 1e-9)
                if net_atr >= 2.4:
                    ovs = [
                        bar_overlap_ratio(highs[k - 1], lows[k - 1], highs[k], lows[k])
                        for k in range(i + 1, j)
                    ]
                    if ovs and float(np.mean(ovs)) <= 0.58:
                        found.append((net_atr, seg.start_idx + i, seg.start_idx + j - 1, direction))
            i = j

    found.sort(key=lambda item: -item[0])
    out: list[str] = []
    for _, s_i, e_i, d in found[:2]:
        out.append(f"{d}_BREAKOUT_LEG@#{s_i}..#{e_i}")
    return out


def segment_market_structure(
    df: pd.DataFrame,
    atr: pd.Series,
    ema20: pd.Series,
    max_segments: int = 4,
    swings: Optional[list[SwingPoint]] = None,
    thresholds: EngineThresholds = DEFAULT_THRESHOLDS,
) -> list[MarketSegment]:
    """Causally partition [0..n-1] at REAL structural turning points (never fixed 25%/75% quarters)."""
    n = len(df)
    if n < 18:
        ch = fit_channel_window(df, atr, ema20, window_bars=n, thresholds=thresholds)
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
    atr_arr = atr.to_numpy(dtype=float)
    fin_atr = atr_arr[np.isfinite(atr_arr) & (atr_arr > 0.0)]
    atr_ref = float(np.median(fin_atr)) if len(fin_atr) > 0 else 1e-9
    highs = df["high"].to_numpy(dtype=float)
    lows = df["low"].to_numpy(dtype=float)
    opens = df["open"].to_numpy(dtype=float)
    closes_all = df["close"].to_numpy(dtype=float)
    ema_all = ema20.to_numpy(dtype=float)

    # 1. Gather real structural turning points: global extrema + major sustained open gaps + major confirmed swings
    pivot_candidates: list[tuple[float, int]] = []
    g_lo_idx = int(np.argmin(lows))
    g_hi_idx = int(np.argmax(highs))
    total_span_px = max(float(highs[g_hi_idx] - lows[g_lo_idx]), atr_ref)
    for g_idx in (g_lo_idx, g_hi_idx):
        if min_seg_len <= g_idx <= n - min_seg_len:
            pivot_candidates.append((total_span_px * 2.0, g_idx))

    # Major sustained traditional open gaps (>= gap_split_min_atr discontinuity, e.g. earnings/macro shock breakout)
    # A giant unclosed gap creates a hard structural discontinuity: NEVER fit one parallel channel across it.
    gap_split_map: dict[int, tuple[str, float]] = {}
    min_gap_tail = 10
    for g in range(min_seg_len, n - min_gap_tail + 1):
        prev_atr = atr_arr[g - 1] if (np.isfinite(atr_arr[g - 1]) and atr_arr[g - 1] > 0.0) else atr_ref
        gap_up = lows[g] - highs[g - 1]
        gap_dn = lows[g - 1] - highs[g]
        if (
            gap_up >= thresholds.gap_split_min_atr * prev_atr
            and float(lows[g:].min()) >= highs[g - 1]
            and (closes_all[-1] >= highs[g - 1] + 0.5 * gap_up or gap_up >= 2.2 * prev_atr)
        ):
            gap_split_map[g] = ("UP", float(gap_up))
            pivot_candidates.append((max(gap_up * 3.5, total_span_px * 1.6), g))
        elif (
            gap_dn >= thresholds.gap_split_min_atr * prev_atr
            and float(highs[g:].max()) <= lows[g - 1]
            and (closes_all[-1] <= lows[g - 1] - 0.5 * gap_dn or gap_dn >= 2.2 * prev_atr)
        ):
            gap_split_map[g] = ("DOWN", float(gap_dn))
            pivot_candidates.append((max(gap_dn * 3.5, total_span_px * 1.6), g))

    if swings:
        for k in range(1, len(swings)):
            prev_s, curr_s = swings[k - 1], swings[k]
            if not (min_seg_len <= curr_s.bar_idx <= n - min_seg_len):
                continue
            if k < len(swings) - 1:
                next_price = swings[k + 1].price
            else:
                # Causal forward excursion after the final confirmed swing up to bar n-1
                next_price = (
                    float(highs[curr_s.bar_idx :].max())
                    if curr_s.kind == "LOW"
                    else float(lows[curr_s.bar_idx :].min())
                )
            prom = min(abs(curr_s.price - prev_s.price), abs(curr_s.price - next_price))
            if prom >= thresholds.pivot_prominence_atr * atr_ref:
                pivot_candidates.append((prom, curr_s.bar_idx))

    # Pick up to 3 most prominent well-spaced structural split points
    pivot_candidates.sort(key=lambda item: (-item[0], item[1]))
    chosen_splits: list[int] = []
    for _, idx in pivot_candidates:
        min_gap_dist = min_gap_tail if idx in gap_split_map else min_seg_len
        if all(abs(idx - ex) >= min_gap_dist for ex in chosen_splits):
            chosen_splits.append(idx)
        if len(chosen_splits) >= 3:
            break

    edges = [0] + sorted(chosen_splits) + [n - 1]
    fit_cache: dict[tuple[int, int], ChannelFit] = {}

    def _fit_window_cached(s_i: int, e_i: int) -> ChannelFit:
        key = (s_i, e_i)
        cached = fit_cache.get(key)
        if cached is not None:
            return cached
        sub_df = df.iloc[s_i : e_i + 1]
        res = fit_channel_window(
            sub_df,
            atr.iloc[s_i : e_i + 1],
            ema20.iloc[s_i : e_i + 1],
            window_bars=len(sub_df),
            thresholds=thresholds,
        )
        fit_cache[key] = res
        return res

    def _fit_segment(s_i: int, e_i: int) -> MarketSegment:
        sub_df = df.iloc[s_i : e_i + 1]
        seg_w = len(sub_df)

        # Major sustained gap-breakout launch (10..30 bars post-gap): honest SPIKE / GAP_PULLBACK, never a fake reversed channel
        if s_i in gap_split_map and 10 <= seg_w <= 30 and e_i == n - 1:
            g_dir, g_sz = gap_split_map[s_i]
            if g_dir == "UP" and closes_all[e_i] >= highs[s_i - 1] + g_sz and float(np.mean(closes_all[s_i : e_i + 1] > ema_all[s_i : e_i + 1])) >= 0.85:
                return MarketSegment(
                    start_idx=s_i,
                    end_idx=e_i,
                    cycle="SPIKE_BULL",
                    local_regime="GAP_BREAKOUT_BULL",
                    label_zh="跳空强势突破",
                )
            if g_dir == "DOWN" and closes_all[e_i] <= lows[s_i - 1] - g_sz and float(np.mean(closes_all[s_i : e_i + 1] < ema_all[s_i : e_i + 1])) >= 0.85:
                return MarketSegment(
                    start_idx=s_i,
                    end_idx=e_i,
                    cycle="SPIKE_BEAR",
                    local_regime="GAP_BREAKOUT_BEAR",
                    label_zh="跳空强势下破",
                )
            # Post-shock-gap pullback still on the gap side: NEVER classify as an opposite-direction channel!
            # Once post-gap sideways consolidation reaches >= 18 bars and fits TRADING_RANGE (CARD-12-03 / CARD-26-01),
            # release GAP_PULLBACK so horizontal TR & BPA-NEV-003 mid-range protection engage honestly.
            ch_gap_tail = _fit_window_cached(s_i, e_i)
            tail_fam = _regime_family(ch_gap_tail.classification)
            if g_dir == "DOWN" and closes_all[e_i] < lows[s_i - 1] and (
                tail_fam == "BULL" or (ch_gap_tail.classification == "TRADING_RANGE" and seg_w < 18)
            ):
                return MarketSegment(
                    start_idx=s_i,
                    end_idx=e_i,
                    cycle="BROAD_BEAR_CHANNEL",
                    local_regime="GAP_PULLBACK_BEAR",
                    label_zh="跳空下破回抽",
                )
            if g_dir == "UP" and closes_all[e_i] > highs[s_i - 1] and (
                tail_fam == "BEAR" or (ch_gap_tail.classification == "TRADING_RANGE" and seg_w < 18)
            ):
                return MarketSegment(
                    start_idx=s_i,
                    end_idx=e_i,
                    cycle="BROAD_BULL_CHANNEL",
                    local_regime="GAP_PULLBACK_BULL",
                    label_zh="跳空突破回抽",
                )

        ch = _fit_window_cached(s_i, e_i)
        cyc = ch.classification
        local_reg: str = cyc
        lbl = _SEGMENT_LABEL_ZH.get(cyc, "震荡区间")
        if cyc == "TRADING_RANGE" and _is_expanding_trading_range(sub_df, thresholds=thresholds):
            local_reg = "EXPANDING_TRADING_RANGE"
            lbl = "扩张震荡区间"
        return MarketSegment(
            start_idx=s_i,
            end_idx=e_i,
            cycle=cyc,
            local_regime=local_reg,
            label_zh=lbl,
        )

    raw_segs: list[MarketSegment] = []
    for k in range(len(edges) - 1):
        s_idx = edges[k]
        e_idx = edges[k + 1]
        # At a giant gap split `g`, end the left segment at `g - 1` so the gap bar never pollutes pre-gap geometry
        if e_idx in gap_split_map and e_idx > s_idx + 5:
            e_idx = e_idx - 1
        if e_idx - s_idx < 5:
            continue
        raw_segs.append(_fit_segment(s_idx, e_idx))

    if not raw_segs:
        return [_fit_segment(0, n - 1)]

    def _merge_adjacent(segs: list[MarketSegment]) -> list[MarketSegment]:
        """Merge adjacent identical segments ONLY if refitting the combined span preserves the same cycle."""
        out: list[MarketSegment] = [segs[0]]
        for seg in segs[1:]:
            prev = out[-1]
            # Never merge across a major gap discontinuity
            if seg.start_idx in gap_split_map:
                out.append(seg)
                continue
            if seg.cycle == prev.cycle and seg.local_regime == prev.local_regime:
                comb = _fit_segment(prev.start_idx, seg.end_idx)
                if comb.cycle == prev.cycle:
                    out[-1] = comb
                else:
                    out.append(seg)
            else:
                out.append(seg)
        return out

    merged = _merge_adjacent(raw_segs)

    # Generic piecewise TR -> Breakout Channel & Leading-Shelf refinement:
    # 1) Extend an existing preceding TRADING_RANGE rightward if the directional segment's leading bars
    #    are still inside that horizontal box before the real EMA20 breakout launch.
    # 2) Split an interior compact horizontal TR (>= interior_tr_min_bars) inside a long directional segment.
    # 3) Trim a leading wrong-EMA-side flat top/base shelf (6..20 bars) off a tight directional breakout leg.
    dir_cycles = ("BROAD_BULL_CHANNEL", "TIGHT_BULL_CHANNEL", "BROAD_BEAR_CHANNEL", "TIGHT_BEAR_CHANNEL")
    min_tr_bars = max(14, thresholds.interior_tr_min_bars)
    refined: list[MarketSegment] = []
    for seg in merged:
        seg_len = seg.end_idx - seg.start_idx + 1
        if seg.cycle not in dir_cycles or seg.start_idx in gap_split_map:
            refined.append(seg)
            continue

        is_bull_seg = "BULL" in seg.cycle
        full_ch = _fit_window_cached(seg.start_idx, seg.end_idx)
        full_trend_ema = full_ch.ema20_side_ratio if is_bull_seg else (1.0 - full_ch.ema20_side_ratio)

        # Pass 2A: Extend existing prior TRADING_RANGE rightward if seg's leading bars are still flat inside that TR
        extended_prior = False
        if refined and refined[-1].cycle == "TRADING_RANGE" and seg_len >= min_seg_len + 6:
            prev_tr = refined[-1]
            prev_hi = float(highs[prev_tr.start_idx : prev_tr.end_idx + 1].max())
            prev_lo = float(lows[prev_tr.start_idx : prev_tr.end_idx + 1].min())
            prev_height = max(prev_hi - prev_lo, atr_ref)
            best_ext: Optional[tuple[float, int]] = None
            max_te = min(seg.end_idx - min_seg_len + 1, seg.start_idx + 28)
            for t_e in range(seg.start_idx + 4, max_te + 1, 2):
                # Breakout anchor bar must still sit near/inside the prior TR box (don't eat into the breakout leg!)
                if is_bull_seg and closes_all[t_e] > prev_hi + 0.5 * atr_ref:
                    continue
                if (not is_bull_seg) and closes_all[t_e] < prev_lo - 0.5 * atr_ref:
                    continue
                ext_hi = float(highs[prev_tr.start_idx : t_e + 1].max())
                ext_lo = float(lows[prev_tr.start_idx : t_e + 1].min())
                if (ext_hi - ext_lo) > max(1.25 * prev_height, 3.8 * atr_ref):
                    continue
                bo_net = closes_all[seg.end_idx] - closes_all[t_e]
                if (is_bull_seg and bo_net < 1.8 * atr_ref) or ((not is_bull_seg) and (-bo_net) < 1.8 * atr_ref):
                    continue
                # Fast O(1) EMA side pre-filter before calling fit_channel_window
                bo_c_slice = closes_all[t_e : seg.end_idx + 1]
                bo_e_slice = ema_all[t_e : seg.end_idx + 1]
                bo_ema_fast = float(np.mean(bo_c_slice > bo_e_slice)) if is_bull_seg else float(np.mean(bo_c_slice <= bo_e_slice))
                if bo_ema_fast < max(0.82, full_trend_ema + 0.08):
                    continue

                bo_ch = _fit_window_cached(t_e, seg.end_idx)
                if _regime_family(bo_ch.classification) != ("BULL" if is_bull_seg else "BEAR"):
                    continue
                bo_drift = abs(bo_ch.normalized_slope) * max(seg.end_idx - t_e, 1)
                if bo_drift < thresholds.tr_total_drift_atr:
                    continue
                bo_trend_ema = bo_ch.ema20_side_ratio if is_bull_seg else (1.0 - bo_ch.ema20_side_ratio)
                upgraded_tight = ("BROAD" in seg.cycle) and ("TIGHT" in bo_ch.classification or "SPIKE" in bo_ch.classification)
                width_gain = full_ch.width_in_atr - bo_ch.width_in_atr
                if not (bo_trend_ema >= 0.82 and bo_trend_ema >= full_trend_ema + 0.08 and (upgraded_tight or width_gain >= 0.35)):
                    continue

                ext_ch = _fit_window_cached(prev_tr.start_idx, t_e)
                if ext_ch.classification != "TRADING_RANGE":
                    continue
                score = (1.5 if upgraded_tight else 0.0) + (bo_trend_ema * 2.5) + (width_gain * 0.9) - (0.04 * (t_e - seg.start_idx))
                if best_ext is None or score > best_ext[0]:
                    best_ext = (score, t_e)

            if best_ext is not None:
                _, best_te = best_ext
                refined[-1] = _fit_segment(prev_tr.start_idx, best_te)
                refined.append(_fit_segment(best_te, seg.end_idx))
                extended_prior = True

        if extended_prior:
            continue

        # Pass 2B: Interior compact TR (>= interior_tr_min_bars) -> Breakout Channel split
        # Fast O(1) pre-filter collects valid t_s candidates BEFORE any expensive Theil-Sen fit_channel_window call.
        best_split: Optional[tuple[float, int, int]] = None
        if seg_len >= min_tr_bars + min_seg_len:
            bo_close_last = float(closes_all[seg.end_idx])
            for t_e in range(seg.start_idx + min_tr_bars, seg.end_idx - min_seg_len + 2, 2):
                bo_net = bo_close_last - closes_all[t_e]
                if (is_bull_seg and bo_net < 1.5 * atr_ref) or ((not is_bull_seg) and (-bo_net) < 1.5 * atr_ref):
                    continue

                bo_hi_max = float(highs[t_e : seg.end_idx + 1].max())
                bo_lo_min = float(lows[t_e : seg.end_idx + 1].min())
                cand_ts: list[int] = []
                for t_s in range(seg.start_idx, t_e - min_tr_bars + 1, 2):
                    tr_hi = float(highs[t_s : t_e + 1].max())
                    tr_lo = float(lows[t_s : t_e + 1].min())
                    tr_height = max(tr_hi - tr_lo, atr_ref)
                    if tr_height > thresholds.terminal_tr_max_width_atr * atr_ref:
                        continue
                    if abs(closes_all[t_e] - closes_all[t_s]) > 1.6 * atr_ref:
                        continue
                    if is_bull_seg:
                        if bo_close_last <= tr_hi + 0.35 * atr_ref or (bo_hi_max - tr_hi) < 0.75 * tr_height:
                            continue
                    else:
                        if bo_close_last >= tr_lo - 0.35 * atr_ref or (tr_lo - bo_lo_min) < 0.75 * tr_height:
                            continue
                    cand_ts.append(t_s)

                if not cand_ts:
                    continue

                bo_ch = _fit_window_cached(t_e, seg.end_idx)
                if is_bull_seg:
                    if bo_ch.classification not in ("SPIKE_BULL", "TIGHT_BULL_CHANNEL", "BROAD_BULL_CHANNEL"):
                        continue
                else:
                    if bo_ch.classification not in ("SPIKE_BEAR", "TIGHT_BEAR_CHANNEL", "BROAD_BEAR_CHANNEL"):
                        continue
                bo_drift = abs(bo_ch.normalized_slope) * max(seg.end_idx - t_e, 1)
                if bo_drift < thresholds.tr_total_drift_atr:
                    continue

                for t_s in cand_ts:
                    tr_ch = _fit_window_cached(t_s, t_e)
                    if tr_ch.classification != "TRADING_RANGE":
                        continue
                    if tr_ch.width_in_atr > thresholds.interior_tr_max_width_atr:
                        continue
                    if tr_ch.width_in_atr > 0.85 * max(full_ch.width_in_atr, 1e-9):
                        continue
                    tr_drift = abs(tr_ch.normalized_slope) * max(t_e - t_s, 1)
                    if tr_drift >= thresholds.tr_total_drift_atr:
                        continue

                    tr_len_bars = t_e - t_s + 1
                    width_gain = max(0.0, full_ch.width_in_atr - tr_ch.width_in_atr)
                    flat_bonus = max(0.0, thresholds.tr_total_drift_atr - tr_drift)
                    score = (tr_len_bars * 0.12) + (width_gain * 1.4) + (flat_bonus * 1.1) - (tr_ch.width_in_atr * 0.6)
                    if best_split is None or score > best_split[0]:
                        best_split = (score, t_s, t_e)

        if best_split is not None:
            _, best_ts, best_te = best_split
            if best_ts - seg.start_idx >= 8:
                refined.append(_fit_segment(seg.start_idx, best_ts))
                refined.append(_fit_segment(best_ts, best_te))
            else:
                refined.append(_fit_segment(seg.start_idx, best_te))
            refined.append(_fit_segment(best_te, seg.end_idx))
            continue

        # Pass 2C: Trim a leading wrong-EMA-side flat top/base distribution shelf (6..20 bars) off a clean directional leg
        trimmed_shelf = False
        if seg_len >= 26 and full_trend_ema < 0.85:
            best_shelf: Optional[tuple[float, int]] = None
            max_shelf = min(seg.start_idx + 20, seg.end_idx - min_seg_len + 1)
            for t_e in range(seg.start_idx + 6, max_shelf + 1):
                lead_closes = closes_all[seg.start_idx : t_e]
                lead_emas = ema_all[seg.start_idx : t_e]
                wrong_side = float(np.mean(lead_closes <= lead_emas)) if is_bull_seg else float(np.mean(lead_closes >= lead_emas))
                if wrong_side < 0.65:
                    continue
                if abs(closes_all[t_e - 1] - closes_all[seg.start_idx]) > 1.6 * atr_ref:
                    continue
                # Bar t_e must cross to the trend side of EMA20
                if is_bull_seg and closes_all[t_e] <= ema_all[t_e]:
                    continue
                if (not is_bull_seg) and closes_all[t_e] >= ema_all[t_e]:
                    continue
                # Fast O(1) EMA dominance pre-filter before fit_channel_window
                bo_c_slice = closes_all[t_e : seg.end_idx + 1]
                bo_e_slice = ema_all[t_e : seg.end_idx + 1]
                bo_ema_fast = float(np.mean(bo_c_slice > bo_e_slice)) if is_bull_seg else float(np.mean(bo_c_slice <= bo_e_slice))
                if bo_ema_fast < thresholds.leading_shelf_ema_min:
                    continue

                bo_ch = _fit_window_cached(t_e, seg.end_idx)
                if _regime_family(bo_ch.classification) != ("BULL" if is_bull_seg else "BEAR"):
                    continue
                bo_drift = abs(bo_ch.normalized_slope) * max(seg.end_idx - t_e, 1)
                if bo_drift < max(thresholds.tr_total_drift_atr, 2.5):
                    continue
                bo_trend_ema = bo_ch.ema20_side_ratio if is_bull_seg else (1.0 - bo_ch.ema20_side_ratio)
                upgraded_tight = ("BROAD" in seg.cycle) and ("TIGHT" in bo_ch.classification or "SPIKE" in bo_ch.classification)
                width_gain = full_ch.width_in_atr - bo_ch.width_in_atr
                if bo_trend_ema >= thresholds.leading_shelf_ema_min and (upgraded_tight or width_gain >= 0.35):
                    # Favor earliest clean breakout bar so we don't trim valid trend bars
                    score = (2.0 if upgraded_tight else 0.0) + (bo_trend_ema * 2.0) + (width_gain * 0.6) - (0.08 * (t_e - seg.start_idx))
                    if best_shelf is None or score > best_shelf[0]:
                        best_shelf = (score, t_e)

            if best_shelf is not None:
                _, best_te = best_shelf
                if best_te - seg.start_idx >= 10:
                    refined.append(_fit_segment(seg.start_idx, best_te))
                elif refined:
                    refined[-1] = _fit_segment(refined[-1].start_idx, best_te)
                else:
                    refined.append(_fit_segment(seg.start_idx, best_te))
                refined.append(_fit_segment(best_te, seg.end_idx))
                trimmed_shelf = True

        if not trimmed_shelf:
            refined.append(seg)

    merged = _merge_adjacent(refined)

    # Pass 3: Terminal Trend Channel -> Horizontal TRADING_RANGE transition (Al Brooks Market Cycle: Channel -> TR)
    term_min_bars = max(12, thresholds.terminal_tr_min_bars)
    if merged and merged[-1].cycle in dir_cycles and merged[-1].start_idx not in gap_split_map:
        last_seg = merged[-1]
        last_len = last_seg.end_idx - last_seg.start_idx + 1
        if last_len >= term_min_bars + 18:
            is_bull_last = "BULL" in last_seg.cycle
            best_term_tr: Optional[tuple[float, int]] = None
            max_term_drift = min(thresholds.tr_total_drift_atr, thresholds.terminal_tr_max_drift_atr)
            for t_s in range(last_seg.start_idx + term_min_bars, last_seg.end_idx - term_min_bars + 1, 2):
                # Quick O(1) flatness & EMA20 straddle pre-filter on suffix [t_s..end]
                suf_closes = closes_all[t_s : last_seg.end_idx + 1]
                suf_emas = ema_all[t_s : last_seg.end_idx + 1]
                suf_ema_r = float(np.mean(suf_closes > suf_emas))
                if not (0.20 <= suf_ema_r <= 0.80):
                    continue
                if abs(suf_closes[-1] - suf_closes[0]) > 2.0 * atr_ref:
                    continue
                # Ensure right edge is NOT already breaking out of the terminal TR
                core_e = max(t_s + 10, last_seg.end_idx - 2)
                core_hi = float(highs[t_s : core_e + 1].max())
                core_lo = float(lows[t_s : core_e + 1].min())
                if suf_closes[-1] > core_hi + 0.35 * atr_ref or suf_closes[-1] < core_lo - 0.35 * atr_ref:
                    continue

                # Check selective short suffix BEFORE fitting longer prefix
                suf_ch = _fit_window_cached(t_s, last_seg.end_idx)
                if suf_ch.classification != "TRADING_RANGE":
                    continue
                suf_drift = abs(suf_ch.normalized_slope) * max(last_seg.end_idx - t_s, 1)
                if suf_drift >= max_term_drift:
                    continue
                if suf_ch.upper_touches < 2 or suf_ch.lower_touches < 2 or suf_ch.width_in_atr > thresholds.terminal_tr_max_width_atr:
                    continue

                pre_ch = _fit_window_cached(last_seg.start_idx, t_s)
                if _regime_family(pre_ch.classification) != ("BULL" if is_bull_last else "BEAR"):
                    continue
                if abs(pre_ch.normalized_slope) * max(t_s - last_seg.start_idx, 1) < thresholds.tr_total_drift_atr:
                    continue

                tr_len_bars = last_seg.end_idx - t_s + 1
                score = (tr_len_bars * 0.10) + (max_term_drift - suf_drift) * 1.2 - suf_ch.width_in_atr * 0.25
                if best_term_tr is None or score > best_term_tr[0]:
                    best_term_tr = (score, t_s)

            if best_term_tr is not None:
                _, best_ts = best_term_tr
                merged = merged[:-1] + [
                    _fit_segment(last_seg.start_idx, best_ts),
                    _fit_segment(best_ts, last_seg.end_idx),
                ]

    # Anti-over-segmentation guard: if a global flat horizontal Trading Range was chopped at every swing peak/trough
    # into >= 3 alternating Bull/Bear legs (e.g. sine-like TR oscillation), collapse it back into 1 TRADING_RANGE.
    if len(merged) >= 3 and all(seg.cycle in dir_cycles for seg in merged):
        dirs = ["BULL" if "BULL" in seg.cycle else "BEAR" for seg in merged]
        is_alternating = all(dirs[i] != dirs[i - 1] for i in range(1, len(dirs)))
        if is_alternating:
            whole_ch = fit_channel_window(df, atr, ema20, window_bars=n, thresholds=thresholds)
            whole_drift = abs(whole_ch.normalized_slope) * max(n - 1, 1)
            if (
                whole_ch.classification == "TRADING_RANGE"
                and whole_drift < 1.2
                and whole_ch.upper_touches >= 2
                and whole_ch.lower_touches >= 2
            ):
                merged = [_fit_segment(0, n - 1)]

    if merged[-1].end_idx != n - 1:
        merged[-1] = _fit_segment(merged[-1].start_idx, n - 1)

    # Annotate nested directional breakout sub-legs inside broader segments (structure-within-structure)
    final_segs: list[MarketSegment] = []
    for seg in merged[-max_segments:]:
        sub_legs = _detect_nested_breakout_sub_legs(df, atr, ema20, seg)
        if sub_legs:
            final_segs.append(seg.model_copy(update={"nested_sub_legs": sub_legs}))
        else:
            final_segs.append(seg)
    return final_segs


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
    if (is_ttr or is_barbwire) and n >= 6:
        # Pure Barbwire is detected on the trailing 5 bars; never stretch it across 14 bars or a shock gap cliff.
        max_w = min(14, n) if is_ttr else min(6, n)
        s_idx = n - max_w
        for idx_scan in range(n - 1, s_idx, -1):
            a_prev = atr_arr[idx_scan - 1]
            g_jump = max(lows[idx_scan] - highs[idx_scan - 1], lows[idx_scan - 1] - highs[idx_scan])
            if g_jump >= 1.5 * a_prev:
                s_idx = idx_scan
                break
        if (n - 1 - s_idx) >= 3:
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
                        lifecycle_status="CONFIRMED",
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
                        lifecycle_status="CONFIRMED",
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


def _finalize_measured_moves(
    raw_mms: list[MeasuredMoveLevel],
    *,
    highs: np.ndarray,
    lows: np.ndarray,
    current_price: float,
    atr_val: float,
) -> list[MeasuredMoveLevel]:
    """Normalize ACTIVE/REACHED causally, resolve same-direction ACTIVE pattern-vs-gap conflicts,
    sort by (ACTIVE first, canonical priority), and deduplicate redundant range-projection duplicates."""
    n_bars = len(highs)
    normalized: list[MeasuredMoveLevel] = []
    for mm in raw_mms:
        if mm.price <= 0.0:
            continue
        trig_idx: Optional[int] = mm.triggered_bar_idx
        is_reached = (
            (mm.direction == "BULLISH" and current_price >= mm.price - 0.15 * atr_val)
            or (mm.direction == "BEARISH" and current_price <= mm.price + 0.15 * atr_val)
        )
        if mm.origin_bar_idx is not None and mm.origin_bar_idx + 1 < n_bars:
            start_chk = mm.origin_bar_idx + 1
            if mm.direction == "BULLISH":
                hits = np.flatnonzero(highs[start_chk:] >= mm.price - 0.15 * atr_val)
            else:
                hits = np.flatnonzero(lows[start_chk:] <= mm.price + 0.15 * atr_val)
            if len(hits) > 0:
                is_reached = True
                trig_idx = int(start_chk + hits[0])
        elif is_reached and trig_idx is None:
            trig_idx = max(0, n_bars - 1)
        mm_status: Literal["ACTIVE", "REACHED"] = "REACHED" if is_reached else "ACTIVE"
        normalized.append(mm.model_copy(update={"status": mm_status, "triggered_bar_idx": trig_idx}))

    # Per CARD-11-01 & CARD-25-03: suppress competing gap MMs ONLY when an ACTIVE (unreached)
    # confirmed reversal pattern MM exists in the EXACT SAME direction.
    # Opposite-direction gap MMs and fresh gap MMs after a pattern MM is already REACHED are preserved!
    active_pattern_dirs = {
        m.direction
        for m in normalized
        if m.basis in (MM_BASIS_CONFIRMED_PATTERN, MM_BASIS_CONFIRMED_PATTERN_FULL) and m.status == "ACTIVE"
    }
    _gap_mm_bases = {MM_BASIS_GAP_BREAKOUT, "CODE-11-02 Measuring Gap midpoint projection"}
    filtered = [
        m
        for m in normalized
        if not (m.basis in _gap_mm_bases and m.direction in active_pattern_dirs)
    ]

    _mm_basis_prio: dict[str, int] = {
        MM_BASIS_CONFIRMED_PATTERN: 0,
        MM_BASIS_CONFIRMED_PATTERN_FULL: 1,
        MM_BASIS_GAP_BREAKOUT: 2,
        MM_BASIS_PRIOR_TR_BREAKOUT: 3,
        "2x breakout body projection": 4,
        "CODE-15-03 3-bar bull give-up leg projection": 4,
        "CODE-15-03 3-bar bear give-up leg projection": 4,
        "Trading range height upward projection": 5,
        "Trading range height downward projection": 5,
        "CODE-11-02 Measuring Gap midpoint projection": 6,
    }
    filtered.sort(key=lambda m: (0 if m.status == "ACTIVE" else 1, _mm_basis_prio.get(m.basis, 9)))

    _dedup_secondary_bases = {
        MM_BASIS_PRIOR_TR_BREAKOUT,
        "Trading range height upward projection",
        "Trading range height downward projection",
    }
    deduped: list[MeasuredMoveLevel] = []
    for mm in filtered:
        is_dup = mm.basis in _dedup_secondary_bases and any(
            ex.direction == mm.direction and ex.status == mm.status and abs(ex.price - mm.price) <= 0.25 * atr_val
            for ex in deduped
        )
        if not is_dup:
            deduped.append(mm)
    return deduped


def _build_confirmed_pattern_measured_moves(
    candidates: list[CandidatePattern],
    *,
    closes: np.ndarray,
    atr_val: float,
) -> list[MeasuredMoveLevel]:
    """Promote CONFIRMED reversal patterns into measured_moves so Engine == AI == Scanner == Chart.

    Rules:
    - Head & Shoulders Top/Bottom (`CARD-27-01` for full H->NL + practical conservative RS->NL):
      * When `|TP2 - TP1| >= 1.0 * ATR`, emit BOTH:
        1) TP1 (`RS -> NL`, `CONFIRMED_PATTERN_MM`, `"保守第一目标(...: RS->NL)"`)
        2) TP2 (`H -> NL`, `CONFIRMED_PATTERN_FULL_MM`, `"形态目标(...: H->NL)"`)
      * When `|TP2 - TP1| < 1.0 * ATR` (or RS missing), emit ONLY ONE target (`H -> NL`, `CONFIRMED_PATTERN_MM`).
    - Double Top / Double Bottom: two peaks/troughs are normally close -> emit ONLY ONE target (`CONFIRMED_PATTERN_MM`).
    """
    _rev_pattern_bull_map: dict[str, bool] = {
        "DOUBLE_BOTTOM": True,
        "HEAD_AND_SHOULDERS_BOTTOM": True,
        "DOUBLE_TOP": False,
        "HEAD_AND_SHOULDERS_TOP": False,
    }
    _extreme_tags = {"DT1", "DT2", "DB1", "DB2", "LS", "HEAD", "RS"}
    n_bars = len(closes)
    pattern_mms: list[MeasuredMoveLevel] = []

    for pat in candidates:
        if (
            pat.lifecycle_status != "CONFIRMED"
            or pat.pattern_type not in _rev_pattern_bull_map
            or pat.neckline_price is None
            or pat.measured_move_target is None
        ):
            continue
        is_bull_pat = _rev_pattern_bull_map[pat.pattern_type]
        is_hs_pat = pat.pattern_type in ("HEAD_AND_SHOULDERS_TOP", "HEAD_AND_SHOULDERS_BOTTOM")
        neck_px = float(pat.neckline_price)
        head_px: Optional[float] = None
        rs_px: Optional[float] = None
        ext_prices: list[float] = []
        vtx_bars: list[int] = []
        neck_bar_idx: Optional[int] = None
        for b_i, p_px, p_tag in pat.key_points:
            if p_tag in _extreme_tags:
                ext_prices.append(float(p_px))
                vtx_bars.append(int(b_i))
                if p_tag == "HEAD":
                    head_px = float(p_px)
                elif p_tag == "RS":
                    rs_px = float(p_px)
            if p_tag in ("NECK", "N2", "N1") and neck_bar_idx is None:
                neck_bar_idx = int(b_i)
        if not ext_prices or n_bars == 0:
            continue
        search_s = max(0, min(n_bars - 1, max(vtx_bars) if vtx_bars else (neck_bar_idx or 0)))
        cross_rel = (
            np.flatnonzero(closes[search_s:] > neck_px)
            if is_bull_pat
            else np.flatnonzero(closes[search_s:] < neck_px)
        )
        bo_origin_idx = int(search_s + cross_rel[0]) if len(cross_rel) > 0 else int(n_bars - 1)
        mm_dir: Literal["BULLISH", "BEARISH"] = "BULLISH" if is_bull_pat else "BEARISH"

        if is_hs_pat and head_px is not None:
            tp2_px = float(neck_px + (neck_px - head_px))
            rs_valid = rs_px is not None and ((rs_px < neck_px) if is_bull_pat else (rs_px > neck_px))
            tp1_px = float(neck_px + (neck_px - rs_px)) if (rs_valid and rs_px is not None) else None
            has_dual_targets = (
                tp1_px is not None
                and tp1_px > 0.0
                and tp2_px > 0.0
                and abs(tp1_px - neck_px) >= 0.25 * atr_val
                and abs(tp2_px - neck_px) >= 0.25 * atr_val
                and abs(tp2_px - tp1_px) >= 1.0 * atr_val
            )
            if has_dual_targets and tp1_px is not None and rs_px is not None:
                pattern_mms.append(
                    MeasuredMoveLevel(
                        name=f"保守第一目标({pat.pattern_type}: RS->NL)",
                        direction=mm_dir,
                        price=round(tp1_px, 4),
                        basis=MM_BASIS_CONFIRMED_PATTERN,
                        base_price=round(rs_px, 4),
                        mid_price=round(neck_px, 4),
                        origin_bar_idx=bo_origin_idx,
                    )
                )
                pattern_mms.append(
                    MeasuredMoveLevel(
                        name=f"形态目标({pat.pattern_type}: H->NL)",
                        direction=mm_dir,
                        price=round(tp2_px, 4),
                        basis=MM_BASIS_CONFIRMED_PATTERN_FULL,
                        base_price=round(head_px, 4),
                        mid_price=round(neck_px, 4),
                        origin_bar_idx=bo_origin_idx,
                    )
                )
            elif tp2_px > 0.0 and abs(tp2_px - neck_px) >= 0.25 * atr_val:
                pattern_mms.append(
                    MeasuredMoveLevel(
                        name=f"形态目标({pat.pattern_type})",
                        direction=mm_dir,
                        price=round(tp2_px, 4),
                        basis=MM_BASIS_CONFIRMED_PATTERN,
                        base_price=round(head_px, 4),
                        mid_price=round(neck_px, 4),
                        origin_bar_idx=bo_origin_idx,
                    )
                )
            elif tp1_px is not None and rs_px is not None and tp1_px > 0.0 and abs(tp1_px - neck_px) >= 0.25 * atr_val:
                pattern_mms.append(
                    MeasuredMoveLevel(
                        name=f"保守第一目标({pat.pattern_type}: RS->NL)",
                        direction=mm_dir,
                        price=round(tp1_px, 4),
                        basis=MM_BASIS_CONFIRMED_PATTERN,
                        base_price=round(rs_px, 4),
                        mid_price=round(neck_px, 4),
                        origin_bar_idx=bo_origin_idx,
                    )
                )
        else:
            base_ext = min(ext_prices) if is_bull_pat else max(ext_prices)
            mm_px = float(neck_px + (neck_px - base_ext))
            if mm_px <= 0.0 or abs(mm_px - neck_px) < 0.25 * atr_val:
                continue
            pattern_mms.append(
                MeasuredMoveLevel(
                    name=f"形态目标({pat.pattern_type})",
                    direction=mm_dir,
                    price=round(mm_px, 4),
                    basis=MM_BASIS_CONFIRMED_PATTERN,
                    base_price=round(base_ext, 4),
                    mid_price=round(neck_px, 4),
                    origin_bar_idx=bo_origin_idx,
                )
            )
    return pattern_mms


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
    thresholds: EngineThresholds = DEFAULT_THRESHOLDS,
) -> BPAStructureSnapshot:
    """Run complete Layer-1 Al Brooks Price Action deterministic analysis (V3.1 P0-P2 hardened)."""
    if len(df_ltf) < min_bars_required or len(df_htf) < min(5, min_bars_required):
        raise BPAEngineError(
            "ERR-F03-001",
            f"Insufficient history for {symbol}: ltf={len(df_ltf)}, htf={len(df_htf)} (min={min_bars_required})",
        )

    # P2: Long-history warmup for ATR, EMA, and ZigZag so window-edge startup artifacts don't drift
    warmup_bars = min(len(df_ltf), max(context_bars * 2, 300))
    ltf_warm = df_ltf.iloc[-warmup_bars:].copy().reset_index(drop=False)
    atr_warmup = len(ltf_warm) < 40
    warm_shift = max(0, len(ltf_warm) - context_bars)
    ltf = ltf_warm.iloc[warm_shift:].copy().reset_index(drop=True)
    htf = df_htf.iloc[-120:].copy().reset_index(drop=False)

    atr_warm = compute_atr(ltf_warm, 20)
    ema_warm = compute_ema(ltf_warm["close"], 20)
    atr_ltf = atr_warm.iloc[warm_shift:].reset_index(drop=True)
    ema_ltf = ema_warm.iloc[warm_shift:].reset_index(drop=True)
    atr_htf = compute_atr(htf, 20)
    ema_htf = compute_ema(htf["close"], 20)

    raw_atr_val = float(atr_ltf.iloc[-1])
    if not math.isfinite(raw_atr_val) or raw_atr_val <= 0.0:
        raise BPAEngineError("ERR-F03-002", f"Invalid ATR(20)={raw_atr_val} for {symbol} {ltf_timeframe}")
    atr_val = max(raw_atr_val, 1e-9)

    # Dual-scale strictly causal swings on warmup history (discard startup-edge first swing when warmed up)
    def _extract_warmed_swings(atr_mult: float, scale: Literal["MESO", "MACRO"]) -> list[SwingPoint]:
        raw_sw = detect_causal_swings(ltf_warm, atr_warm, atr_mult=atr_mult, scale=scale)
        if warm_shift > 0 and len(raw_sw) >= 2:
            # Drop the very first window-edge startup swing, then project into active context window
            raw_sw = raw_sw[1:]
        elif len(ltf_warm) >= 180 and len(raw_sw) >= 4 and raw_sw[0].bar_idx <= 12:
            raw_sw = raw_sw[1:]
        shifted: list[SwingPoint] = []
        for s in raw_sw:
            b_idx = s.bar_idx - warm_shift
            c_idx = s.confirm_idx - warm_shift
            if b_idx >= 0 and c_idx >= 0:
                shifted.append(s.model_copy(update={"bar_idx": b_idx, "confirm_idx": c_idx}))
        return shifted

    meso_swings = _extract_warmed_swings(1.7, "MESO")
    macro_swings = _extract_warmed_swings(3.2, "MACRO")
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

    # Multi-window baseline channels + HTF channel
    ch_short = fit_channel_window(ltf, atr_ltf, ema_ltf, window_bars=min(55, len(ltf)), thresholds=thresholds)
    ch_long = fit_channel_window(ltf, atr_ltf, ema_ltf, window_bars=min(120, len(ltf)), thresholds=thresholds)
    htf_ch = fit_channel_window(htf, atr_htf, ema_htf, window_bars=min(60, len(htf)), thresholds=thresholds)

    # V3.1 P2: Segment FIRST at real structural turning points, then refit active_ch from segments[-1]
    # and run -3 / 0 / +3 three-fit stability consensus (instability -> explicit cycle_uncertain=True!).
    segments = segment_market_structure(
        ltf,
        atr_ltf,
        ema_ltf,
        swings=macro_swings if len(macro_swings) >= 3 else meso_swings,
        thresholds=thresholds,
    )

    # Preserve pre-breakout TR bounds whenever a SPIKE or Breakout Channel breaks out of a prior Trading Range
    prior_tr_start_idx: Optional[int] = None
    prior_tr_end_idx: Optional[int] = None
    prior_tr_high: Optional[float] = None
    prior_tr_low: Optional[float] = None
    cycle_uncertain = False

    is_gap_bo_seg = bool(
        segments
        and segments[-1].local_regime in ("GAP_BREAKOUT_BULL", "GAP_BREAKOUT_BEAR")
        and (segments[-1].end_idx - segments[-1].start_idx + 1) >= 10
    )
    is_gap_pb_seg = bool(
        segments
        and segments[-1].local_regime in ("GAP_PULLBACK_BULL", "GAP_PULLBACK_BEAR")
        and (segments[-1].end_idx - segments[-1].start_idx + 1) >= 10
    )
    if is_gap_bo_seg or is_gap_pb_seg:
        last_seg = segments[-1]
        seg_len = last_seg.end_idx - last_seg.start_idx + 1
        ch_seg = fit_channel_window(ltf, atr_ltf, ema_ltf, window_bars=seg_len, thresholds=thresholds)
        active_ch = ch_seg.model_copy(
            update={
                "classification": last_seg.cycle,
                "cycle_boundary_uncertain": False,
            }
        )
    elif segments and (segments[-1].end_idx - segments[-1].start_idx + 1) >= 20:
        last_seg = segments[-1]
        seg_len = last_seg.end_idx - last_seg.start_idx + 1
        ch_seg = fit_channel_window(ltf, atr_ltf, ema_ltf, window_bars=seg_len, thresholds=thresholds)
        if ch_short.classification in ("SPIKE_BULL", "SPIKE_BEAR"):
            active_ch = ch_short
            # Keep pre-breakout frozen TR range if latest or preceding segment was a TR
            tr_seg_ref = (
                last_seg
                if last_seg.cycle == "TRADING_RANGE"
                else (segments[-2] if len(segments) >= 2 and segments[-2].cycle == "TRADING_RANGE" else None)
            )
            if tr_seg_ref is not None:
                c_s, c_lo, c_hi, bo_bars_sp, _, _ = compute_causal_frozen_tr_bounds(
                    ltf, atr_ltf, tr_seg_ref.start_idx, len(ltf) - 1, thresholds=thresholds
                )
                bo_set = set(bo_bars_sp)
                tr_end_excl = len(ltf) - 1
                while tr_end_excl > c_s and tr_end_excl in bo_set:
                    tr_end_excl -= 1
                prior_tr_start_idx = c_s
                prior_tr_end_idx = max(c_s + 1, min(tr_end_excl, len(ltf) - 2))
                prior_tr_high = c_hi
                prior_tr_low = c_lo
        else:
            active_ch = ch_seg
            # -3 / 0 / +3 start-shift consensus:
            # Coarse regime-family flip (BULL vs BEAR vs TR) -> explicit cycle_uncertain=True.
            # Same-direction Tight-vs-Broad border flip -> keep directional trend with channel_type_uncertain=True (CODE-12-01).
            # Never cross backwards over a shock-gap discontinuity into a disjoint pre-gap price shelf.
            s_i = last_seg.start_idx
            starts_at_shock_gap = False
            if s_i > 0:
                a_s_raw = float(atr_ltf.iat[s_i - 1])
                a_s = a_s_raw if (np.isfinite(a_s_raw) and a_s_raw > 0.0) else max(float(atr_ltf.iloc[-1]), 1e-6)
                air_s = max(
                    float(ltf["low"].iat[s_i]) - float(ltf["high"].iat[s_i - 1]),
                    float(ltf["low"].iat[s_i - 1]) - float(ltf["high"].iat[s_i]),
                )
                open_s = abs(float(ltf["open"].iat[s_i]) - float(ltf["close"].iat[s_i - 1]))
                gap_th_s = max(1.5, float(thresholds.gap_split_min_atr))
                starts_at_shock_gap = (air_s >= 0.85 * gap_th_s * a_s) or (
                    open_s >= gap_th_s * a_s and air_s >= 0.50 * a_s
                )
            if starts_at_shock_gap:
                w_lo = max(14, seg_len - 4)
                w_hi = max(14, seg_len - 2)
            else:
                w_lo = max(14, seg_len - 3)
                w_hi = min(len(ltf), seg_len + 3)
            c_lo = fit_channel_window(ltf, atr_ltf, ema_ltf, window_bars=w_lo, thresholds=thresholds).classification
            c_hi = fit_channel_window(ltf, atr_ltf, ema_ltf, window_bars=w_hi, thresholds=thresholds).classification
            if len({_regime_family(c_lo), _regime_family(ch_seg.classification), _regime_family(c_hi)}) > 1:
                cycle_uncertain = True
            elif len({c_lo, ch_seg.classification, c_hi}) > 1:
                active_ch = active_ch.model_copy(update={"channel_type_uncertain": True})
    else:
        if ch_short.classification in ("SPIKE_BULL", "SPIKE_BEAR", "TIGHT_BULL_CHANNEL", "TIGHT_BEAR_CHANNEL"):
            active_ch = ch_short
        elif ch_long.classification != "TRADING_RANGE" and abs(ch_long.normalized_slope) > abs(ch_short.normalized_slope):
            active_ch = ch_long
        else:
            active_ch = ch_short

    # Also preserve prior TR envelope when an active directional channel broke out of segments[-2] == TRADING_RANGE
    if (
        prior_tr_high is None
        and len(segments) >= 2
        and segments[-2].cycle == "TRADING_RANGE"
        and active_ch.classification
        in (
            "SPIKE_BULL",
            "SPIKE_BEAR",
            "TIGHT_BULL_CHANNEL",
            "BROAD_BULL_CHANNEL",
            "TIGHT_BEAR_CHANNEL",
            "BROAD_BEAR_CHANNEL",
        )
    ):
        prev_tr = segments[-2]
        if active_ch.classification in ("SPIKE_BULL", "SPIKE_BEAR"):
            c_s, c_lo, c_hi, bo_bars_sp, _, _ = compute_causal_frozen_tr_bounds(
                ltf, atr_ltf, prev_tr.start_idx, len(ltf) - 1, thresholds=thresholds
            )
            bo_set = set(bo_bars_sp)
            tr_end_excl = len(ltf) - 1
            while tr_end_excl > c_s and tr_end_excl in bo_set:
                tr_end_excl -= 1
            prior_tr_start_idx = c_s
            prior_tr_end_idx = max(c_s + 1, min(tr_end_excl, len(ltf) - 2))
            prior_tr_high = c_hi
            prior_tr_low = c_lo
        elif prev_tr.end_idx > prev_tr.start_idx:
            c_s, c_lo, c_hi, _, _, _ = compute_causal_frozen_tr_bounds(
                ltf, atr_ltf, prev_tr.start_idx, prev_tr.end_idx, thresholds=thresholds
            )
            prior_tr_start_idx = c_s
            prior_tr_end_idx = prev_tr.end_idx
            prior_tr_high = c_hi
            prior_tr_low = c_lo

    # Merge threshold-distance boundary uncertainty into explicit cycle_uncertain
    if active_ch.cycle_boundary_uncertain:
        cycle_uncertain = True

    # Sync last segment label if a fresh 4-bar SPIKE overrode it, otherwise verify single-source consistency
    cycle_segment_consistent = True
    if segments:
        if active_ch.classification != segments[-1].cycle:
            cycle_segment_consistent = False
            logger.warning(
                "Cycle/segment mismatch on %s %s: active_ch=%s vs segments[-1]=%s [%d..%d]",
                symbol,
                ltf_timeframe,
                active_ch.classification,
                segments[-1].cycle,
                segments[-1].start_idx,
                segments[-1].end_idx,
            )

    tr_start_idx: Optional[int] = None
    if segments and segments[-1].cycle == "TRADING_RANGE":
        tr_start_idx = segments[-1].start_idx
    elif active_ch.classification == "TRADING_RANGE":
        tr_start_idx = max(0, len(ltf) - min(65, len(ltf)))

    # Causal frozen Core TR boundary & 4-state breakout tracker (INSIDE / TEST / BO_ATTEMPT / BREAKOUT_CONFIRMED):
    # - Active TR: freeze bounds causally before evaluating each bar t so Day-1/Day-2 active breakouts NEVER inflate range_high/low.
    # - Fresh post-TR SPIKE (<= 12 bars past prior_tr_end_idx): stay anchored on frozen prior_tr bounds instead of 80-bar raw max.
    # - Once price stays outside into a new trend segment (> 12 bars or non-SPIKE channel), the new segment naturally releases the freeze.
    can_use_causal_tr_range = (
        not cycle_uncertain
        and active_ch.classification == "TRADING_RANGE"
        and tr_start_idx is not None
        and (len(ltf) - tr_start_idx) >= 15
        and (
            (active_ch.upper_touches >= 2 and active_ch.lower_touches >= 2)
            or (bool(segments) and segments[-1].cycle == "TRADING_RANGE")
        )
    )
    core_tr_high: Optional[float] = None
    core_tr_low: Optional[float] = None
    tr_breakout_state: Literal["INSIDE", "TEST", "BO_ATTEMPT", "BREAKOUT_CONFIRMED"] = "INSIDE"
    tr_breakout_direction: Literal["NONE", "UP", "DOWN"] = "NONE"
    is_frozen_tr_bounds = False
    current_price = float(ltf["close"].iloc[-1])

    if can_use_causal_tr_range and tr_start_idx is not None:
        core_s, core_lo, core_hi, _, bo_st, bo_dr = compute_causal_frozen_tr_bounds(
            ltf, atr_ltf, tr_start_idx, len(ltf) - 1, thresholds=thresholds
        )
        tr_start_idx = core_s
        core_tr_high = core_hi
        core_tr_low = core_lo
        range_high = core_hi
        range_low = core_lo
        tr_breakout_state = bo_st
        tr_breakout_direction = bo_dr
        is_frozen_tr_bounds = True
    else:
        # Segment-independent bar-by-bar causal TR freeze tracker:
        # Persists across Day-3..8+ ONLY after active_ch transitions to SPIKE / TIGHT / BROAD channel
        # (never hijack an uncertain active TRADING_RANGE like A11 with a narrow interior sub-box!).
        causal_freeze = (
            track_causal_tr_freeze(ltf, atr_ltf, ema_ltf, thresholds=thresholds)
            if active_ch.classification != "TRADING_RANGE"
            else None
        )
        if causal_freeze is not None:
            f_s, f_e, f_lo, f_hi, f_st, f_dr = causal_freeze
            range_high = f_hi
            range_low = f_lo
            core_tr_high = f_hi
            core_tr_low = f_lo
            tr_breakout_state = f_st
            tr_breakout_direction = f_dr
            is_frozen_tr_bounds = True
            if f_st in ("BO_ATTEMPT", "BREAKOUT_CONFIRMED") and (prior_tr_high is None or prior_tr_low is None):
                prior_tr_start_idx = f_s
                prior_tr_end_idx = f_e
                prior_tr_low = f_lo
                prior_tr_high = f_hi
        else:
            range_slice = ltf.iloc[-min(80, len(ltf)) :]
            range_high = float(range_slice["high"].max())
            range_low = float(range_slice["low"].min())

    raw_range_pos = float((current_price - range_low) / max(range_high - range_low, 1e-9))
    range_pos = raw_range_pos if is_frozen_tr_bounds else float(np.clip(raw_range_pos, 0.0, 1.0))
    has_valid_tr_range = bool(is_frozen_tr_bounds or active_ch.classification == "TRADING_RANGE" or cycle_uncertain)

    always_in = _infer_always_in(active_ch, ltf, ema_ltf)
    is_barbwire = detect_barbwire(ltf, atr_ltf, ema_ltf)
    is_mag = detect_mag_20_gap_bar(ltf, ema_ltf)
    is_ttr = detect_ttr_low_space(ltf)
    is_micro_ch, micro_dir = detect_micro_channel(ltf)

    # Trendline break detection + bars elapsed (CODE-21-01)
    has_tlb, tlb_bars_since = compute_tlb_bars_since(ltf, ema_ltf, ch_long, atr_val)

    # Aggregate candidate geometric patterns across all scales (skip ATR-gated swing patterns during atr_warmup)
    candidates: list[CandidatePattern] = []
    bo_candidates, measured_moves = _detect_breakout_candidates(
        ltf,
        atr_ltf,
        range_low,
        range_high,
        tr_breakout_state=tr_breakout_state,
        tr_breakout_direction=tr_breakout_direction,
    )
    # Prepend Brooks prior-TR Breakout Measured Move (TR height projected from broken TR edge)
    # Require confirmed close breakout beyond the broken TR edge (not merely proximity below/above edge)
    if prior_tr_high is not None and prior_tr_low is not None and prior_tr_high > prior_tr_low:
        tr_height_bo = prior_tr_high - prior_tr_low
        post_start = (prior_tr_end_idx + 1) if (prior_tr_end_idx is not None and prior_tr_end_idx + 1 < len(ltf)) else max(0, len(ltf) - 1)
        post_closes = ltf["close"].iloc[post_start:]
        has_bull_close_bo = bool(len(post_closes) > 0 and float(post_closes.max()) > prior_tr_high)
        has_bear_close_bo = bool(len(post_closes) > 0 and float(post_closes.min()) < prior_tr_low)
        if (
            active_ch.classification in ("SPIKE_BULL", "TIGHT_BULL_CHANNEL", "BROAD_BULL_CHANNEL")
            and has_bull_close_bo
            and current_price >= prior_tr_high - 0.25 * atr_val
        ):
            measured_moves.insert(
                0,
                MeasuredMoveLevel(
                    name="前区间等距目标",
                    direction="BULLISH",
                    price=round(prior_tr_high + tr_height_bo, 4),
                    basis=MM_BASIS_PRIOR_TR_BREAKOUT,
                    base_price=round(prior_tr_low, 4),
                    mid_price=round(prior_tr_high, 4),
                    origin_bar_idx=prior_tr_end_idx,
                ),
            )
        elif (
            active_ch.classification in ("SPIKE_BEAR", "TIGHT_BEAR_CHANNEL", "BROAD_BEAR_CHANNEL")
            and has_bear_close_bo
            and current_price <= prior_tr_low + 0.25 * atr_val
        ):
            measured_moves.insert(
                0,
                MeasuredMoveLevel(
                    name="前区间等距目标",
                    direction="BEARISH",
                    price=round(prior_tr_low - tr_height_bo, 4),
                    basis=MM_BASIS_PRIOR_TR_BREAKOUT,
                    base_price=round(prior_tr_high, 4),
                    mid_price=round(prior_tr_low, 4),
                    origin_bar_idx=prior_tr_end_idx,
                ),
            )
    # Prepend Brooks Measuring Gap Measured Move for major sustained gap breakouts (CARD-11-01 p.15, CASE-p015-fig2).
    # Default choice: 0 = causal pre-gap swing leg extreme, 0.5 = true gap midpoint, 1 = equidistant MM
    # (note: CARD-11-01 also permits measuring pre-breakout low to gap high; midpoint method is our default).
    if is_gap_bo_seg and segments:
        g_idx = segments[-1].start_idx
        if 1 <= g_idx < len(ltf):
            prev_seg_start = segments[-2].start_idx if len(segments) >= 2 else 0
            pre_start = max(prev_seg_start, g_idx - 40, 0)
            if segments[-1].local_regime == "GAP_BREAKOUT_BULL":
                gap_mid = 0.5 * (float(ltf["high"].iloc[g_idx - 1]) + float(ltf["low"].iloc[g_idx]))
                gap_bar_hi = float(ltf["high"].iloc[g_idx])
                cand_lows = [
                    s for s in meso_swings if s.kind == "LOW" and pre_start <= s.bar_idx < g_idx and s.price < gap_mid
                ]
                # Prefer the most recent genuine pre-gap swing low whose equidistant target is still above gap_bar_hi
                chosen_lows = [s for s in cand_lows if (2.0 * gap_mid - s.price) > gap_bar_hi]
                if chosen_lows:
                    pre_base = float(min(chosen_lows[-2:], key=lambda s: s.price).price)
                elif cand_lows:
                    pre_base = float(min(cand_lows, key=lambda s: s.price).price)
                else:
                    pre_base = float(ltf["low"].iloc[max(0, g_idx - 25) : g_idx].min())
                if gap_mid > pre_base:
                    measured_moves.insert(
                        0,
                        MeasuredMoveLevel(
                            name="跳空测量等距目标",
                            direction="BULLISH",
                            price=round(gap_mid + (gap_mid - pre_base), 4),
                            basis=MM_BASIS_GAP_BREAKOUT,
                            base_price=round(pre_base, 4),
                            mid_price=round(gap_mid, 4),
                            origin_bar_idx=g_idx,
                        ),
                    )
            elif segments[-1].local_regime == "GAP_BREAKOUT_BEAR":
                gap_mid = 0.5 * (float(ltf["low"].iloc[g_idx - 1]) + float(ltf["high"].iloc[g_idx]))
                gap_bar_lo = float(ltf["low"].iloc[g_idx])
                cand_highs = [
                    s for s in meso_swings if s.kind == "HIGH" and pre_start <= s.bar_idx < g_idx and s.price > gap_mid
                ]
                chosen_highs = [s for s in cand_highs if (2.0 * gap_mid - s.price) < gap_bar_lo]
                if chosen_highs:
                    pre_top = float(max(chosen_highs[-2:], key=lambda s: s.price).price)
                elif cand_highs:
                    pre_top = float(max(cand_highs, key=lambda s: s.price).price)
                else:
                    pre_top = float(ltf["high"].iloc[max(0, g_idx - 25) : g_idx].max())
                if pre_top > gap_mid:
                    measured_moves.insert(
                        0,
                        MeasuredMoveLevel(
                            name="跳空测量等距目标",
                            direction="BEARISH",
                            price=round(gap_mid - (pre_top - gap_mid), 4),
                            basis=MM_BASIS_GAP_BREAKOUT,
                            base_price=round(pre_top, 4),
                            mid_price=round(gap_mid, 4),
                            origin_bar_idx=g_idx,
                        ),
                    )
    candidates.extend(bo_candidates)
    if not atr_warmup:
        candidates.extend(
            _detect_swing_patterns(
                ltf,
                meso_swings,
                atr_val,
                ema_ltf,
                scale="MESO",
                cycle=active_ch.classification,
                range_high=range_high,
                range_low=range_low,
                timeframe=ltf_timeframe,
                thresholds=thresholds,
            )
        )
        candidates.extend(
            _detect_swing_patterns(
                ltf,
                macro_swings,
                atr_val,
                ema_ltf,
                scale="MACRO",
                cycle=active_ch.classification,
                range_high=range_high,
                range_low=range_low,
                timeframe=ltf_timeframe,
                thresholds=thresholds,
            )
        )
        candidates.extend(_detect_failed_tr_breakout(ltf, active_ch, atr_val, range_low, range_high))

    # Deduplicate same pattern_type preferring CONFIRMED > DEVELOPING > CANDIDATE, then wider scale
    _life_rank = {"CONFIRMED": 3, "DEVELOPING": 2, "CANDIDATE": 1}
    _scale_rank = {"MACRO": 3, "MESO": 2, "MICRO": 1}
    dedup: dict[str, CandidatePattern] = {}
    for cand in candidates:
        existing = dedup.get(cand.pattern_type)
        if existing is None or (
            _life_rank[cand.lifecycle_status],
            _scale_rank[cand.scale],
            cand.span_bars,
        ) > (
            _life_rank[existing.lifecycle_status],
            _scale_rank[existing.scale],
            existing.span_bars,
        ):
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
    gap_class, has_cont_gaps, legacy_gap_edges, gap_flags, gap_mms = classify_gaps_and_climax(
        ltf,
        atr_ltf,
        ema_ltf,
        active_ch.classification,
        pb_metrics["trend_bars_count"],
        recent_bars,
    )
    open_gap_anchors = extract_open_gap_anchors(ltf, atr=atr_ltf)
    open_gap_edges = [ga.price for ga in open_gap_anchors] if open_gap_anchors else legacy_gap_edges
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
        if existing is None or (
            _life_rank[cand.lifecycle_status],
            _scale_rank[cand.scale],
            cand.span_bars,
        ) > (
            _life_rank[existing.lifecycle_status],
            _scale_rank[existing.scale],
            existing.span_bars,
        ):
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

    # Single-source-of-truth Measured Move promotion & conflict resolution (aligned with Al Brooks notes
    # CARD-11-01, CARD-25-03, CARD-27-01): Chart, AI (`to_compact_prompt_dict()`), and `scanner.py`
    # MUST read the exact same prioritized `measured_moves` list!
    ltf_closes_arr = ltf["close"].to_numpy(dtype=float)
    ltf_highs_arr = ltf["high"].to_numpy(dtype=float)
    ltf_lows_arr = ltf["low"].to_numpy(dtype=float)
    pattern_mms = _build_confirmed_pattern_measured_moves(
        final_candidates,
        closes=ltf_closes_arr,
        atr_val=atr_val,
    )

    # 2) Prepend promoted pattern MMs, then normalize ACTIVE vs REACHED BEFORE conflict resolution
    #    so that pattern-vs-gap suppression ONLY applies when an ACTIVE (unreached) confirmed reversal
    #    pattern exists in the EXACT SAME direction (never lets an earlier/reached bull DB suppress a
    #    fresh bear breakdown gap or a new post-target bull gap!).
    if pattern_mms:
        measured_moves = pattern_mms + measured_moves

    measured_moves = _finalize_measured_moves(
        measured_moves,
        highs=ltf_highs_arr,
        lows=ltf_lows_arr,
        current_price=current_price,
        atr_val=atr_val,
    )

    # Independent nestable geometric overlays (Contracting/Expanding Triangles, Single Swing Trendlines, Nested Core TR)
    structural_overlays = detect_independent_structural_overlays(
        df=ltf,
        atr=atr_ltf,
        ema20=ema_ltf,
        swings=meso_swings if len(meso_swings) >= 3 else macro_swings,
        segments=segments,
        active_ch=active_ch,
        cycle_uncertain=cycle_uncertain,
        thresholds=thresholds,
    )

    # Stage 2 causal reaction-verified horizontal Key Levels & 3-step S&R Flips (<= 2 active non-IDLE levels; excluded from AI)
    eff_cycle_for_kl: MarketCycle = "TRADING_RANGE" if cycle_uncertain else active_ch.classification
    active_tr_lo_for_kl = core_tr_low if (has_valid_tr_range and core_tr_low is not None and core_tr_high is not None) else None
    active_tr_hi_for_kl = core_tr_high if (has_valid_tr_range and core_tr_low is not None and core_tr_high is not None) else None
    horizontal_key_levels = detect_horizontal_key_levels(
        df=ltf,
        atr=atr_ltf,
        swings=meso_swings if len(meso_swings) >= 3 else macro_swings,
        segments=segments,
        prior_tr_low=prior_tr_low,
        prior_tr_high=prior_tr_high,
        effective_cycle=eff_cycle_for_kl,
        cycle_uncertain=cycle_uncertain,
        active_tr_low=active_tr_lo_for_kl,
        active_tr_high=active_tr_hi_for_kl,
        thresholds=thresholds,
        max_levels=2,
        include_idle=False,
    )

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
    if active_ch.classification == "TRADING_RANGE" and has_valid_tr_range:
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
        core_tr_high=core_tr_high,
        core_tr_low=core_tr_low,
        tr_breakout_state=tr_breakout_state,
        tr_breakout_direction=tr_breakout_direction,
        has_valid_tr_range=has_valid_tr_range,
        prior_tr_high=prior_tr_high,
        prior_tr_low=prior_tr_low,
        prior_tr_start_idx=prior_tr_start_idx,
        prior_tr_end_idx=prior_tr_end_idx,
        cycle_segment_consistent=cycle_segment_consistent,
        cycle_uncertain=cycle_uncertain,
        atr_warmup=atr_warmup,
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
        structural_overlays=structural_overlays,
        horizontal_key_levels=horizontal_key_levels,
        climax_bars=climax_bars,
        ttr_box=ttr_box,
        mag20_span=mag20_span,
    )
