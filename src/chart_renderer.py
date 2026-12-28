"""Multi-Scale Al Brooks Chart Renderer (V3.1 Trader-Grade TradingView Pro Aesthetic).

Renders crisp, clutter-free institutional Price Action charts:
- TradingView Light Pro palette: unified teal-green / coral-red candles, smooth royal-blue EMA20,
  whisper-soft hairline grid, real ET date/time X-axis (zero overlapping B-k labels), and
  right-edge current-price tag.
- Ray-style structural overlays (OR starts at today's open, Gap starts at gap bar, PDH/PDL starts
  at prior day, Layer-1B HTF anchors stay subtle in the right zone) — zero full-width rainbow
  spaghetti and zero bulky legend boxes covering candlesticks.
- Defense-in-depth Layer 2 Verified rendering (draws ONLY PASS + CLEAR verified structures).
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

# Ensure writable Matplotlib cache inside project directory (avoids sandbox warnings)
if "MPLCONFIGDIR" not in os.environ:
    _cache_dir = Path(__file__).resolve().parents[1] / ".cache" / "matplotlib"
    _cache_dir.mkdir(parents=True, exist_ok=True)
    os.environ["MPLCONFIGDIR"] = str(_cache_dir)

import matplotlib

matplotlib.use("Agg")

import matplotlib.patches as mpatches
import matplotlib.patheffects as pe
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from src.bpa_engine import (
    compute_atr,
    compute_core_tr_bounds,
    compute_ema,
    fit_channel_window,
    is_valid_horizontal_tr_box,
)
from src.chart_protocol import VerifiedAnnotation, parse_bar_offset
from src.objective_facts import ObjectiveFactsBundle, PriceLevelItem, merge_same_price_levels
from src.schemas import (
    MM_BASIS_CONFIRMED_PATTERN,
    MM_BASIS_CONFIRMED_PATTERN_FULL,
    MM_BASIS_PRIOR_TR_BREAKOUT,
    AnchorLine,
    BPAStructureSnapshot,
    HTFAnchors,
    MarketSegment,
    PurePASetup,
    StructuralLine,
    StructuralOverlay,
)

# Cross-platform CJK font fallback so Chinese labels render cleanly on Linux & Windows
plt.rcParams["font.sans-serif"] = [
    "Microsoft YaHei",
    "Noto Sans CJK SC",
    "WenQuanYi Zen Hei",
    "SimHei",
    "PingFang SC",
    "DejaVu Sans",
]
plt.rcParams["axes.unicode_minus"] = False

NY_TZ = ZoneInfo("America/New_York")

# TradingView Pro Light aesthetic palette (distinct non-colliding EMA & Channel colors)
BG_COLOR = "#FFFFFF"
GRID_COLOR = "#EEF1F6"
SPINE_COLOR = "#CBD5E1"
BULL_FILL = "#26A69A"
BULL_EDGE = "#26A69A"
BEAR_FILL = "#EF5350"
BEAR_EDGE = "#EF5350"
EMA_COLOR = "#2563EB"       # Legacy default / 1H EMA20 (Royal Blue)
EMA_1H_COLOR = "#2563EB"    # 1H EMA20: Royal Blue
EMA_1D_COLOR = "#EA580C"    # 1D EMA20: Vibrant Orange (consistent across 1D & 1H!)
EMA_1W_COLOR = "#7C3AED"    # 1W EMA20: Violet
BULL_CH_LINE = "#0F766E"    # Bull Channel boundary: Deep Teal
BULL_CH_FILL = "#14B8A6"    # Bull Channel subtle fill
BEAR_CH_LINE = "#BE123C"    # Bear Channel boundary: Deep Rose
BEAR_CH_FILL = "#F43F5E"    # Bear Channel subtle fill
CHANNEL_COLOR = "#6366F1"
TRENDLINE_COLOR = "#4F46E5"
WEDGE_COLOR = "#D97706"
BREAKOUT_COLOR = "#0D9488"
NECKLINE_COLOR = "#D97706"
HTF_ANCHOR_COLOR = "#64748B"
MM_COLOR = "#0284C7"
MM2_COLOR = "#A21CAF"       # Distinct Plum-Magenta for H&S TP2 full-pattern MM (zero conflict with EMA/channels/NL/50%PB)
GAP_COLOR = "#D97706"
TEXT_COLOR = "#131722"
MUTED_TEXT = "#64748B"

_CYCLE_EN: dict[str, str] = {
    "SPIKE_BULL": "Bull BO",
    "SPIKE_BEAR": "Bear BO",
    "TIGHT_BULL_CHANNEL": "Bull TC",
    "TIGHT_BEAR_CHANNEL": "Bear TC",
    "BROAD_BULL_CHANNEL": "Bull BC",
    "BROAD_BEAR_CHANNEL": "Bear BC",
    "TRADING_RANGE": "TR",
    "UNCERTAIN": "TBD",
}

_CYCLE_ZH: dict[str, str] = {
    "SPIKE_BULL": "多头急速突破",
    "SPIKE_BEAR": "空头急速突破",
    "TIGHT_BULL_CHANNEL": "多头窄通道",
    "TIGHT_BEAR_CHANNEL": "空头窄通道",
    "BROAD_BULL_CHANNEL": "多头宽通道",
    "BROAD_BEAR_CHANNEL": "空头宽通道",
    "TRADING_RANGE": "震荡区间",
    "UNCERTAIN": "结构未定",
}

_ANCHOR_KIND_EN: dict[str, str] = {
    "1D_EMA20": "1D EMA20",
    "1D_TR_HIGH": "1D TRH",
    "1D_TR_LOW": "1D TRL",
    "1D_TR_MID": "1D Mid",
    "1D_BO_POINT": "1D BO",
    "1D_MM_TARGET": "1D MM",
    "1D_GAP_EDGE": "1D GAP",
    "1D_MAJOR_HL": "1D MHL",
    "1D_MAJOR_LH": "1D MLH",
    "1D_CHANNEL_UPPER": "1D ChH",
    "1D_CHANNEL_LOWER": "1D ChL",
    "1D_PB_50": "1D 50%",
    "PREV_DAY_HIGH": "PDH",
    "PREV_DAY_LOW": "PDL",
}

_HALO = [pe.withStroke(linewidth=2.6, foreground="#FFFFFF")]
_LIGHT_HALO = [pe.withStroke(linewidth=1.5, foreground="#FFFFFF")]


def _cycle_en(code: str) -> str:
    return _CYCLE_EN.get(code, code)


def _cycle_cn(code: str) -> str:
    return _CYCLE_ZH.get(code, code)


def _segment_label_en(seg: MarketSegment) -> str:
    if seg.local_regime in ("GAP_BREAKOUT_BULL", "GAP_BREAKOUT_BEAR"):
        return "Gap BO"
    if seg.local_regime in ("GAP_PULLBACK_BULL", "GAP_PULLBACK_BEAR"):
        return "Gap PB"
    if seg.local_regime == "EXPANDING_TRADING_RANGE":
        return "Exp TR"
    return _cycle_en(seg.cycle)


def _overlay_label_en(ov: StructuralOverlay) -> str:
    if ov.kind == "CONTRACTING_TRIANGLE":
        return "Tri" if ov.confirmed else "Tri?"
    if ov.kind == "EXPANDING_TRIANGLE":
        return "Exp Tri" if ov.confirmed else "Exp Tri?"
    if ov.kind == "TRADING_RANGE":
        return "Pre-Gap TR" if "跳空前" in ov.label_zh else "TR"
    if ov.kind == "SWING_TRENDLINE":
        return "TL BO" if ov.confirmed else "TL"
    if ov.kind == "CANDIDATE_TRENDLINE":
        return "TL?"
    return ov.kind


def _anchor_label_en(anc: AnchorLine) -> str:
    return _ANCHOR_KIND_EN.get(anc.kind, anc.kind)


def _compact_merged_en_label(raw_label: str) -> str:
    """Convert `merge_same_price_levels` `A + B` strings into concise `A/B` tags."""
    if " + " not in raw_label:
        return raw_label
    parts = [p.strip() for p in raw_label.split(" + ") if p.strip()]
    dedup: list[str] = []
    for p in parts:
        if p not in dedup:
            dedup.append(p)
    return "/".join(dedup[:2])


def _draw_mm_three_line_ruler(
    ax: plt.Axes,
    *,
    x_center: float,
    base_y: float,
    mid_y: float,
    target_y: float,
    status: str = "ACTIVE",
    half_width: float = 1.5,
    label_text: str = "MM",
    active_color: str = MM_COLOR,
    reached_color: str = "#94A3B8",
) -> list[float]:
    """Draw Al Brooks in-place 3-bar Measured Move ruler (0 / 0.5 / 1) in uniform color.

    Strictly matches trader spec:
    - Width = 3 bars (`[x_center - 1.5, x_center + 1.5]`), placed in-place at the pattern/breakout
      (never squeezed into the right-edge margin).
    - Identical color for all 3 levels (`active_color` active / `reached_color` reached), with distinct
      colors for `MM1` (`#0284C7` sky-blue) vs `MM2` (`#A21CAF` plum-magenta).
    - ZERO text on `0` (`base_y`) and `0.5` (`mid_y`); ONLY target `1` (`target_y`) carries `label_text` (+`✓` if reached).
    """
    col = active_color if status == "ACTIVE" else reached_color
    alp = 0.90 if status == "ACTIVE" else 0.65
    lw = 1.25 if status == "ACTIVE" else 1.00
    x0, x1 = x_center - half_width, x_center + half_width
    for y_val in (base_y, mid_y, target_y):
        ax.plot(
            [x0, x1],
            [y_val, y_val],
            color=col,
            linestyle="-",
            linewidth=lw,
            alpha=alp,
            solid_capstyle="round",
            zorder=7,
        )
    lbl = label_text if status == "ACTIVE" else f"{label_text}✓"
    ax.text(
        x_center,
        target_y,
        lbl,
        ha="center",
        va="center",
        fontsize=7.2,
        fontweight="normal",
        color=col,
        path_effects=_LIGHT_HALO,
        zorder=10,
    )
    return [base_y, mid_y, target_y]


def _draw_inline_dashed_line(
    ax: plt.Axes,
    *,
    x0: float,
    x1: float,
    y: float,
    label: str,
    color: str,
    text_on_line: bool = False,
    text_x_frac: float = 0.50,
    text_x: Optional[float] = None,
    ha: str = "center",
    va: Optional[str] = None,
    y_offset: float = 0.0,
    linewidth: float = 1.00,
    alpha: float = 0.80,
) -> None:
    """Draw a clean in-place dashed structural line with light, non-bold English PA tag (BO / BO/NL / TRH)."""
    ax.plot(
        [x0, x1],
        [y, y],
        color=color,
        linestyle=(0, (4, 3)),
        linewidth=linewidth,
        alpha=alpha,
        zorder=6,
    )
    x_txt = float(text_x) if text_x is not None else (x0 + (x1 - x0) * text_x_frac)
    eff_va = va if va is not None else ("center" if text_on_line else "bottom")
    ax.text(
        x_txt,
        y + y_offset,
        label,
        ha=ha,
        va=eff_va,
        fontsize=6.9,
        fontweight="normal",
        color=color,
        path_effects=_LIGHT_HALO,
        zorder=9,
    )


def _draw_gap_zone_box(
    ax: plt.Axes,
    x_left: float,
    x_right: float,
    edge_low: float,
    edge_high: float,
    *,
    direction: str = "UP",
    status: str = "OPEN",
) -> None:
    """Draw a pure translucent shaded rectangle for an unfilled/partially-filled gap (NO horizontal line, NO text)."""
    band_h = float(edge_high) - float(edge_low)
    width = float(x_right) - float(x_left)
    if band_h <= 0.0 or width <= 0.0:
        return
    is_down = direction == "DOWN"
    face_col = "#E11D48" if is_down else "#0D9488"
    if status == "OPEN":
        alpha_val = 0.22 if is_down else 0.25
    else:
        alpha_val = 0.11 if is_down else 0.13
    ax.add_patch(
        mpatches.Rectangle(
            (x_left, float(edge_low)),
            width,
            band_h,
            facecolor=face_col,
            edgecolor="none",
            alpha=alpha_val,
            zorder=1.5,
        )
    )


def should_plot_pb50(snapshot: BPAStructureSnapshot) -> bool:
    """Only plot 50% PB when actively pulling back and price is within 2.5 ATR of the level."""
    if snapshot.pb_50_price is None:
        return False
    if snapshot.ltf_market_cycle == "TRADING_RANGE":
        return False
    if snapshot.pullback_bars_count < 2:
        return False
    atr_ref = max(float(snapshot.atr_20_ltf), 1e-6)
    return abs(float(snapshot.current_price) - float(snapshot.pb_50_price)) <= 2.5 * atr_ref


def _spread_y_positions(
    items: list[tuple[float, Any]],
    min_gap: float,
) -> list[tuple[float, float, Any]]:
    """Greedy vertical collision solver for right-side price labels."""
    if not items:
        return []
    ordered = sorted(items, key=lambda x: x[0])
    out: list[tuple[float, float, Any]] = []
    last_y: Optional[float] = None
    for orig_y, payload in ordered:
        adj_y = orig_y
        if last_y is not None and adj_y - last_y < min_gap:
            adj_y = last_y + min_gap
        out.append((orig_y, adj_y, payload))
        last_y = adj_y
    return out


def _extract_ny_timestamps(df: pd.DataFrame) -> Optional[pd.DatetimeIndex]:
    """Return America/New_York DatetimeIndex if timestamp column exists, else None."""
    try:
        if "bar_close_utc" in df.columns:
            ts = pd.to_datetime(df["bar_close_utc"], utc=True)
            return pd.DatetimeIndex(ts).tz_convert(NY_TZ)
        if "timestamp" in df.columns:
            ts = pd.to_datetime(df["timestamp"], utc=True)
            return pd.DatetimeIndex(ts).tz_convert(NY_TZ)
        if isinstance(df.index, pd.DatetimeIndex):
            idx = df.index
            if idx.tz is None:
                idx = idx.tz_localize("UTC")
            return idx.tz_convert(NY_TZ)
    except Exception:
        return None
    return None


def _draw_candlesticks(ax: plt.Axes, df: pd.DataFrame, x_offset: int = 0) -> None:
    """Draw crisp TradingView-style candlesticks with adaptive body width."""
    opens = df["open"].to_numpy(dtype=float)
    highs = df["high"].to_numpy(dtype=float)
    lows = df["low"].to_numpy(dtype=float)
    closes = df["close"].to_numpy(dtype=float)
    n = len(df)

    width = 0.68 if n <= 40 else (0.62 if n <= 78 else 0.56)
    wick_lw = 1.05 if n <= 45 else (0.90 if n <= 85 else 0.78)

    for i in range(n):
        x = x_offset + i
        o, h, l, c = opens[i], highs[i], lows[i], closes[i]
        is_bull = c >= o
        col = BULL_FILL if is_bull else BEAR_FILL

        # Clean unified wick
        ax.plot([x, x], [l, h], color=col, linewidth=wick_lw, solid_capstyle="round", zorder=2)

        # Clean flat-filled body (visible hairline on doji bars)
        body_bottom = min(o, c)
        body_height = abs(c - o)
        min_vis = max((h - l) * 0.025, 1e-8)
        if body_height < min_vis:
            ax.plot([x - width / 2, x + width / 2], [c, c], color=col, linewidth=1.25, zorder=3)
        else:
            rect = mpatches.Rectangle(
                (x - width / 2, body_bottom),
                width,
                body_height,
                facecolor=col,
                edgecolor=col,
                linewidth=0.35,
                zorder=3,
            )
            ax.add_patch(rect)


def _apply_clean_style(
    ax: plt.Axes,
    title_left: str,
    subtitle_right: str = "",
    *,
    subtitle_color: str = MUTED_TEXT,
    subtitle_bold: bool = False,
) -> None:
    """Apply clean TradingView Light Pro axis styling with minimal chrome."""
    ax.set_facecolor(BG_COLOR)
    ax.grid(True, linestyle="-", linewidth=0.55, color=GRID_COLOR, alpha=0.95, zorder=0)
    ax.spines["top"].set_visible(False)
    ax.spines["left"].set_visible(False)
    ax.spines["bottom"].set_color(SPINE_COLOR)
    ax.spines["bottom"].set_linewidth(0.8)
    ax.spines["right"].set_color(SPINE_COLOR)
    ax.spines["right"].set_linewidth(0.8)
    ax.yaxis.tick_right()
    ax.tick_params(axis="x", labelsize=8.0, colors=MUTED_TEXT, length=3, width=0.7, pad=4)
    ax.tick_params(axis="y", labelsize=8.2, colors=MUTED_TEXT, length=3, width=0.7, pad=4)

    # Crisp single-line institutional header above axes
    ax.text(
        0.0,
        1.028,
        title_left,
        transform=ax.transAxes,
        ha="left",
        va="bottom",
        fontsize=10.5,
        fontweight="bold",
        color=TEXT_COLOR,
    )
    if subtitle_right:
        ax.text(
            1.0,
            1.028,
            subtitle_right,
            transform=ax.transAxes,
            ha="right",
            va="bottom",
            fontsize=8.3,
            fontweight="bold" if subtitle_bold else "normal",
            color=subtitle_color,
        )


def _apply_time_xaxis(
    ax: plt.Axes,
    df: pd.DataFrame,
    timeframe: str,
    *,
    show_b_sublabels: bool = False,
) -> None:
    """Apply non-overlapping human-readable ET date/time ticks on the X-axis."""
    m = len(df)
    if m <= 0:
        return
    ny_ts = _extract_ny_timestamps(df)
    target_ticks = 7 if m >= 55 else 6
    step = max(2, int(round(m / target_ticks)))

    # Anchor ticks cleanly from the right edge (B0) stepping left so B0 is always clean
    tick_positions = sorted({i for i in range(m - 1, -1, -step)})
    # Ensure left tick isn't jammed against 2nd tick
    if len(tick_positions) >= 2 and tick_positions[0] < step * 0.45 and tick_positions[1] - tick_positions[0] < step * 0.7:
        tick_positions = tick_positions[1:]

    tf_up = timeframe.upper()
    labels: list[str] = []
    for pos in tick_positions:
        offset = (m - 1) - pos
        b_tag = "B0" if offset == 0 else f"B-{offset}"
        if ny_ts is not None and pos < len(ny_ts):
            dt = ny_ts[pos]
            if tf_up == "1W":
                base_lbl = dt.strftime("%Y-%m")
            elif tf_up == "1D":
                base_lbl = dt.strftime("%m-%d")
            else:
                base_lbl = dt.strftime("%m-%d %H:%M")
            if show_b_sublabels and offset <= 15:
                labels.append(f"{base_lbl}\n{b_tag}")
            else:
                labels.append(base_lbl)
        else:
            labels.append(b_tag)

    ax.set_xticks(tick_positions)
    ax.set_xticklabels(labels, fontsize=7.9, color=MUTED_TEXT)


def _draw_session_day_dividers(ax: plt.Axes, df: pd.DataFrame) -> None:
    """Draw whisper-subtle vertical dotted dividers at each NY trading day open on intraday charts."""
    ny_ts = _extract_ny_timestamps(df)
    if ny_ts is None or len(ny_ts) < 5:
        return
    prev_date = ny_ts[0].date()
    for i in range(1, len(ny_ts)):
        cur_date = ny_ts[i].date()
        if cur_date != prev_date:
            ax.axvline(i - 0.5, color="#E2E8F0", linestyle=":", linewidth=0.75, zorder=1)
            prev_date = cur_date


def _draw_current_price_tag(
    ax: plt.Axes,
    df: pd.DataFrame,
    m: int,
    x_right_edge: float,
) -> None:
    """Draw subtle TradingView current-close dotted guide + crisp colored price tag."""
    if df.empty:
        return
    last_o = float(df["open"].iloc[-1])
    last_c = float(df["close"].iloc[-1])
    col = BULL_FILL if last_c >= last_o else BEAR_FILL

    ax.plot(
        [m - 1, x_right_edge],
        [last_c, last_c],
        color=col,
        linestyle=":",
        linewidth=0.80,
        alpha=0.50,
        zorder=4,
    )
    ax.annotate(
        f" {last_c:.2f} ",
        xy=(1.0, last_c),
        xycoords=("axes fraction", "data"),
        xytext=(3, 0),
        textcoords="offset points",
        ha="left",
        va="center",
        fontsize=7.8,
        fontweight="bold",
        color="#FFFFFF",
        bbox=dict(boxstyle="round,pad=0.18", facecolor=col, edgecolor=col, linewidth=0.5),
        annotation_clip=False,
        zorder=12,
    )


def _set_clean_ylim(
    ax: plt.Axes,
    df: pd.DataFrame,
    ema: np.ndarray,
    extra_ys: Optional[list[float]] = None,
    mm_ys: Optional[list[float]] = None,
) -> tuple[float, float]:
    """Set generous vertical breathing room (10% top & bottom) so candles and MM targets never clip."""
    y_lo = float(min(df["low"].min(), float(np.nanmin(ema))))
    y_hi = float(max(df["high"].max(), float(np.nanmax(ema))))
    base_span = max(y_hi - y_lo, 1e-6)
    if extra_ys:
        for y in extra_ys:
            if y_lo - base_span * 0.22 <= y <= y_hi + base_span * 0.22:
                y_lo = min(y_lo, y)
                y_hi = max(y_hi, y)
    if mm_ys:
        for y in mm_ys:
            if y_lo - base_span * 0.45 <= y <= y_hi + base_span * 0.45:
                y_lo = min(y_lo, y)
                y_hi = max(y_hi, y)
    span = max(y_hi - y_lo, 1e-6)
    ax.set_ylim(y_lo - span * 0.09, y_hi + span * 0.11)
    return y_lo, y_hi


def _draw_ray_with_label(
    ax: plt.Axes,
    *,
    x_start: float,
    x_end: float,
    orig_y: float,
    adj_y: float,
    label: str,
    color: str,
    linestyle: str = "-",
    linewidth: float = 1.0,
    alpha: float = 0.85,
    bg_face: str = "#FFFFFF",
    is_bold: bool = False,
    zorder: int = 5,
) -> None:
    """Draw a clean ray from origin bar -> right edge + compact anti-collision tag."""
    ax.plot(
        [x_start, x_end],
        [orig_y, orig_y],
        color=color,
        linestyle=linestyle,
        linewidth=linewidth,
        alpha=alpha,
        zorder=zorder,
    )
    if abs(adj_y - orig_y) > 1e-6:
        ax.plot(
            [x_end, x_end + 0.55],
            [orig_y, adj_y],
            color=color,
            linestyle="-",
            linewidth=0.55,
            alpha=0.45,
            zorder=zorder,
        )
    ax.text(
        x_end + 0.65,
        adj_y,
        label,
        fontsize=7.3,
        fontweight="bold" if is_bold else "normal",
        color=color,
        va="center",
        ha="left",
        bbox=dict(
            boxstyle="round,pad=0.14",
            facecolor=bg_face,
            edgecolor=color if is_bold else "#E2E8F0",
            alpha=0.92,
            linewidth=0.65 if is_bold else 0.45,
        ),
        zorder=10,
    )


def _draw_clean_bar_counts(
    ax: plt.Axes,
    sub: pd.DataFrame,
    snapshot: BPAStructureSnapshot,
    m: int,
    *,
    max_lookback: int = 14,
) -> None:
    """Draw subtle borderless typographic H1/H2/L1/L2 counts (no bulky boxes, no spam)."""
    atr_pad = max(snapshot.atr_20_ltf * 0.28, (float(sub["high"].max()) - float(sub["low"].min())) * 0.025, 1e-6)
    last_h_x = -99
    last_l_x = -99

    # Keep only meaningful recent counts spaced >= 2 bars apart on the same side
    for feat in snapshot.recent_bars:
        if not feat.bar_count_tag:
            continue
        offset = 0 if feat.label == "B0" else int(feat.label.split("-")[1])
        if offset > max_lookback:
            continue
        loc_i = (m - 1) - offset
        if loc_i < 0 or loc_i >= m:
            continue
        is_h = feat.bar_count_tag.startswith("H")
        if is_h:
            if loc_i - last_h_x < 2 and feat.bar_count_tag == "H1":
                continue
            last_h_x = loc_i
            y_pos = float(sub["high"].iloc[loc_i]) + atr_pad
            va = "bottom"
            col = "#0F766E"
        else:
            if loc_i - last_l_x < 2 and feat.bar_count_tag == "L1":
                continue
            last_l_x = loc_i
            y_pos = float(sub["low"].iloc[loc_i]) - atr_pad
            va = "top"
            col = "#BE123C"
        ax.text(
            loc_i,
            y_pos,
            feat.bar_count_tag,
            ha="center",
            va=va,
            fontsize=7.8,
            fontweight="bold",
            color=col,
            path_effects=_HALO,
            zorder=9,
        )


def _draw_structural_lines(ax: plt.Axes, lines: list[StructuralLine], start_shift: int = 0, n: int = 100) -> bool:
    """Draw real swing-anchored structural lines cleanly shifted to local view indices."""
    if not lines:
        return False
    style_map: dict[str, tuple[str, str, float]] = {
        "TRENDLINE": (TRENDLINE_COLOR, "-", 1.35),
        "CHANNEL_LINE": (CHANNEL_COLOR, "--", 1.05),
        "WEDGE_UPPER": (WEDGE_COLOR, "--", 1.2),
        "WEDGE_LOWER": (WEDGE_COLOR, "--", 1.2),
        "BREAKOUT_LEVEL": (BREAKOUT_COLOR, "-.", 1.1),
        "NECKLINE": (NECKLINE_COLOR, ":", 1.0),
    }
    drew_any = False
    for ln in lines[:4]:
        x0 = ln.start_idx - start_shift
        x1 = ln.end_idx - start_shift
        if x1 < 0 or x0 >= n:
            continue
        col, ls, lw = style_map.get(ln.kind, (CHANNEL_COLOR, "--", 1.05))
        ax.plot(
            [max(0, x0), min(n - 1, x1)],
            [
                ln.start_price if x0 >= 0 else ln.start_price + (ln.end_price - ln.start_price) * (-x0 / max(x1 - x0, 1e-9)),
                ln.end_price,
            ],
            color=col,
            linestyle=ls,
            linewidth=lw,
            alpha=0.78,
            zorder=5,
        )
        drew_any = True
    return drew_any


def _ema_color_for_tf(timeframe: str) -> str:
    tf = (timeframe or "").upper().strip()
    if tf == "1H":
        return EMA_1H_COLOR
    if tf == "1D":
        return EMA_1D_COLOR
    if tf == "1W":
        return EMA_1W_COLOR
    return EMA_COLOR


def _align_causal_htf_ema(
    df_ltf_vis: pd.DataFrame,
    df_htf: Optional[pd.DataFrame],
    fallback_value: Optional[float] = None,
) -> Optional[np.ndarray]:
    """Map strictly closed HTF EMA20 onto each visible LTF bar (zero look-ahead bias)."""
    m = len(df_ltf_vis)
    if m == 0:
        return None
    if (
        df_htf is not None
        and len(df_htf) >= 2
        and "bar_close_utc" in df_htf.columns
        and "bar_close_utc" in df_ltf_vis.columns
    ):
        htf_sorted = df_htf.sort_values("bar_close_utc").reset_index(drop=True)
        htf_ema = compute_ema(htf_sorted["close"], 20).to_numpy(dtype=float)
        ts_htf = pd.to_datetime(htf_sorted["bar_close_utc"], utc=True).astype("int64").to_numpy()
        ts_ltf = pd.to_datetime(df_ltf_vis["bar_close_utc"], utc=True).astype("int64").to_numpy()
        idx = np.searchsorted(ts_htf, ts_ltf, side="right") - 1
        valid_mask = idx >= 0
        if np.any(valid_mask):
            out = np.full(m, np.nan, dtype=float)
            out[valid_mask] = htf_ema[idx[valid_mask]]
            # Only fill leading NaN before first HTF bar if fallback exists, never peeking forward
            if fallback_value is not None and not np.all(valid_mask):
                out[~valid_mask] = float(fallback_value)
            return out
    if fallback_value is not None and np.isfinite(fallback_value):
        return np.full(m, float(fallback_value), dtype=float)
    return None


def _draw_ema_legend(ax: plt.Axes, entries: list[tuple[str, str, str]]) -> None:
    """Draw a compact TradingView-style color-coded EMA legend strip in the upper-left corner."""
    if not entries:
        return
    from matplotlib.lines import Line2D

    handles = [
        Line2D([0], [0], color=col, linestyle=ls, linewidth=1.8, label=lbl)
        for lbl, col, ls in entries
    ]
    leg = ax.legend(
        handles=handles,
        loc="upper left",
        ncol=len(handles),
        frameon=True,
        fancybox=True,
        framealpha=0.86,
        facecolor="#FFFFFF",
        edgecolor="#E2E8F0",
        fontsize=7.8,
        handlelength=1.6,
        handletextpad=0.45,
        columnspacing=0.95,
        borderpad=0.32,
    )
    leg.set_zorder(10)
    for txt, (_, col, _) in zip(leg.get_texts(), entries):
        txt.set_color(col)
        txt.set_fontweight("bold")


def _draw_segment_channels(
    ax: plt.Axes,
    df_snap: pd.DataFrame,
    snapshot: BPAStructureSnapshot,
    snap_offset: int,
    n_vis: int,
    *,
    pill_anchors: Optional[list[tuple[float, float]]] = None,
) -> tuple[bool, list[float]]:
    """Draw causal parallel channel boundaries + subtle fill + pill label for ALL visible channel segments.

    Strictly respects `snapshot.cycle_uncertain`: NEVER draws channel lines on an uncertain active rightmost segment.
    Returns `(drew_active_channel, extra_ys)` for clean Y-axis fitting.
    """
    if len(df_snap) < 12 or n_vis < 8:
        return False, []

    atr_full = compute_atr(df_snap, 20)
    ema_full = compute_ema(df_snap["close"], 20)
    drew_active = False
    extra_ys: list[float] = []

    def _draw_one_channel(
        s_idx: int,
        e_idx: int,
        u0: float,
        u1: float,
        l0: float,
        l1: float,
        cycle_code: str,
        label_text: str,
    ) -> None:
        vis_s = max(s_idx, snap_offset)
        vis_e = min(e_idx, snap_offset + n_vis - 1)
        if vis_e - vis_s + 1 < 6 or e_idx <= s_idx:
            return
        span_full = float(e_idx - s_idx)
        t0 = (vis_s - s_idx) / span_full
        t1 = (vis_e - s_idx) / span_full
        yu0 = u0 + (u1 - u0) * t0
        yu1 = u0 + (u1 - u0) * t1
        yl0 = l0 + (l1 - l0) * t0
        yl1 = l0 + (l1 - l0) * t1
        x0_loc = float(vis_s - snap_offset)
        x1_loc = float(vis_e - snap_offset)

        is_bull = "BULL" in cycle_code
        line_col = BULL_CH_LINE if is_bull else BEAR_CH_LINE
        fill_col = BULL_CH_FILL if is_bull else BEAR_CH_FILL
        pill_bg = "#F0FDFA" if is_bull else "#FFF1F2"

        ax.fill_between(
            [x0_loc, x1_loc],
            [yl0, yl1],
            [yu0, yu1],
            color=fill_col,
            alpha=0.065,
            zorder=1,
        )
        ax.plot([x0_loc, x1_loc], [yu0, yu1], color=line_col, linestyle="--", linewidth=1.20, alpha=0.80, zorder=5)
        ax.plot([x0_loc, x1_loc], [yl0, yl1], color=line_col, linestyle="--", linewidth=1.20, alpha=0.80, zorder=5)

        x_mid = 0.5 * (x0_loc + x1_loc)
        y_u_mid = 0.5 * (yu0 + yu1)
        ax.text(
            x_mid,
            y_u_mid,
            label_text,
            fontsize=7.2,
            fontweight="bold",
            color=line_col,
            ha="center",
            va="bottom",
            bbox=dict(boxstyle="round,pad=0.20", facecolor=pill_bg, edgecolor=line_col, linewidth=0.55, alpha=0.88),
            zorder=7,
        )
        if pill_anchors is not None:
            pill_anchors.append((x_mid, y_u_mid))
        extra_ys.extend([yu0, yu1, yl0, yl1])

    channel_cycles = ("TIGHT_BULL_CHANNEL", "BROAD_BULL_CHANNEL", "TIGHT_BEAR_CHANNEL", "BROAD_BEAR_CHANNEL")

    def _has_genuine_channel_support(
        sub_df_c: pd.DataFrame,
        sub_atr_c: pd.Series,
        ch_c: Any,
        vis_df_c: Optional[pd.DataFrame] = None,
        vis_u0: Optional[float] = None,
        vis_u1: Optional[float] = None,
        vis_l0: Optional[float] = None,
        vis_l1: Optional[float] = None,
    ) -> bool:
        """Never force-draw artificial parallel channel rails across giant gap cliffs, empty air, or SPIKE+Pause bursts."""
        if ch_c.width_in_atr > 6.2:
            return False
        if max(ch_c.upper_touches, ch_c.lower_touches) < 2 or (ch_c.upper_touches + ch_c.lower_touches) < 3:
            return False
        h_arr = sub_df_c["high"].to_numpy(dtype=float)
        l_arr = sub_df_c["low"].to_numpy(dtype=float)
        a_arr = sub_atr_c.to_numpy(dtype=float)
        fin_a = a_arr[np.isfinite(a_arr) & (a_arr > 0.0)]
        a_med = float(np.median(fin_a)) if len(fin_a) > 0 else 1e-9
        if len(h_arr) >= 3:
            gap_up_max = float(np.max(l_arr[1:] - h_arr[:-1]))
            gap_dn_max = float(np.max(l_arr[:-1] - h_arr[1:]))
            if max(gap_up_max, gap_dn_max) >= 2.0 * a_med:
                return False
            # Bar-containment guard: >= 65% of bar midpoints must lie inside the fitted channel envelope (±0.35 ATR)
            mids = 0.5 * (h_arr + l_arr)
            t_grid = np.linspace(0.0, 1.0, len(h_arr))
            u_line = ch_c.upper_start + (ch_c.upper_end - ch_c.upper_start) * t_grid
            l_line = ch_c.lower_start + (ch_c.lower_end - ch_c.lower_start) * t_grid
            pad = 0.35 * a_med
            containment = float(np.mean((mids >= l_line - pad) & (mids <= u_line + pad)))
            if containment < 0.65:
                return False

        # Validate the actually VISIBLE slice (prevents left-truncated stubs, floating rails in empty air,
        # and 3-bar breakout SPIKE + flat pause from being misdrawn as a Broad Channel)
        if vis_df_c is not None and len(vis_df_c) >= 6:
            vh = vis_df_c["high"].to_numpy(dtype=float)
            vl = vis_df_c["low"].to_numpy(dtype=float)
            vc = vis_df_c["close"].to_numpy(dtype=float)
            vo = vis_df_c["open"].to_numpy(dtype=float)
            vn = len(vh)
            v_gap = max(float(np.max(vl[1:] - vh[:-1])), float(np.max(vl[:-1] - vh[1:])))
            if v_gap >= 1.8 * a_med:
                return False
            # Reject SPIKE + flat pause masquerading as a short channel (<= 18 visible bars)
            if vn <= 18:
                total_net = vc[-1] - vo[0]
                if abs(total_net) >= 1.2 * a_med:
                    for k_sp in (3, 4):
                        if vn - k_sp >= 4:
                            sp_net = vc[k_sp - 1] - vo[0]
                            rest_net = vc[-1] - vc[k_sp - 1]
                            if (
                                (sp_net * total_net > 0.0)
                                and (abs(sp_net) >= 0.72 * abs(total_net))
                                and (abs(rest_net) <= 0.85 * a_med)
                            ):
                                return False
            # Both visible rails must anchor near visible bars (reject floating rail suspended in empty air)
            if vis_u0 is not None and vis_u1 is not None and vis_l0 is not None and vis_l1 is not None:
                vt = np.linspace(0.0, 1.0, vn)
                vu = vis_u0 + (vis_u1 - vis_u0) * vt
                vl_line = vis_l0 + (vis_l1 - vis_l0) * vt
                min_u_dist = float(np.min(np.abs(vh - vu)))
                min_l_dist = float(np.min(np.abs(vl - vl_line)))
                if min_u_dist > 1.35 * a_med or min_l_dist > 1.35 * a_med:
                    return False
                # Both left and right halves of visible slice must anchor near rails (reject floating rail in empty void)
                half_n = max(3, vn // 2)
                left_u_dist = float(np.min(np.abs(vh[:half_n] - vu[:half_n])))
                left_l_dist = float(np.min(np.abs(vl[:half_n] - vl_line[:half_n])))
                right_u_dist = float(np.min(np.abs(vh[half_n:] - vu[half_n:])))
                right_l_dist = float(np.min(np.abs(vl[half_n:] - vl_line[half_n:])))
                if max(left_u_dist, left_l_dist, right_u_dist, right_l_dist) > 2.1 * a_med:
                    return False
        return True

    if snapshot.segments:
        last_i = len(snapshot.segments) - 1
        for seg_i, seg in enumerate(snapshot.segments):
            if seg_i == last_i and snapshot.cycle_uncertain:
                continue  # Uncertain active regime is rendered with dashed overlay trendlines instead
            if seg.cycle not in channel_cycles:
                continue
            if seg.local_regime in ("GAP_PULLBACK_BULL", "GAP_PULLBACK_BEAR"):
                continue  # Never force parallel channel rails on a short post-shock-gap pullback tail
            s_clamped = max(0, min(seg.start_idx, len(df_snap) - 1))
            e_clamped = max(s_clamped, min(seg.end_idx, len(df_snap) - 1))
            vis_s = max(s_clamped, snap_offset)
            vis_e = min(e_clamped, snap_offset + n_vis - 1)
            if vis_e - vis_s + 1 < 8 or e_clamped <= s_clamped:
                continue
            sub_df = df_snap.iloc[s_clamped : e_clamped + 1].reset_index(drop=True)
            sub_atr = atr_full.iloc[s_clamped : e_clamped + 1].reset_index(drop=True)
            sub_ema = ema_full.iloc[s_clamped : e_clamped + 1].reset_index(drop=True)
            if len(sub_df) < 8:
                continue
            ch_fit = fit_channel_window(sub_df, sub_atr, sub_ema, window_bars=len(sub_df))
            span_f = float(e_clamped - s_clamped)
            t0_v = (vis_s - s_clamped) / span_f
            t1_v = (vis_e - s_clamped) / span_f
            vu0 = ch_fit.upper_start + (ch_fit.upper_end - ch_fit.upper_start) * t0_v
            vu1 = ch_fit.upper_start + (ch_fit.upper_end - ch_fit.upper_start) * t1_v
            vl0 = ch_fit.lower_start + (ch_fit.lower_end - ch_fit.lower_start) * t0_v
            vl1 = ch_fit.lower_start + (ch_fit.lower_end - ch_fit.lower_start) * t1_v
            vis_df = df_snap.iloc[vis_s : vis_e + 1].reset_index(drop=True)
            if not _has_genuine_channel_support(
                sub_df, sub_atr, ch_fit, vis_df_c=vis_df, vis_u0=vu0, vis_u1=vu1, vis_l0=vl0, vis_l1=vl1
            ):
                continue
            _draw_one_channel(
                s_clamped,
                e_clamped,
                ch_fit.upper_start,
                ch_fit.upper_end,
                ch_fit.lower_start,
                ch_fit.lower_end,
                seg.cycle,
                _segment_label_en(seg),
            )
            if seg_i == last_i:
                drew_active = True
    elif (not snapshot.cycle_uncertain) and snapshot.ltf_market_cycle in channel_cycles:
        ch = snapshot.active_channel
        if ch.width_in_atr <= 6.2 and (max(ch.upper_touches, ch.lower_touches) >= 2 and (ch.upper_touches + ch.lower_touches) >= 3):
            _draw_one_channel(
                ch.start_idx,
                ch.end_idx,
                ch.upper_start,
                ch.upper_end,
                ch.lower_start,
                ch.lower_end,
                snapshot.ltf_market_cycle,
                _cycle_en(snapshot.ltf_market_cycle),
            )
            drew_active = True

    return drew_active, extra_ys


def _draw_structural_overlays(
    ax: plt.Axes,
    overlays: list[StructuralOverlay],
    snap_offset: int,
    n_vis: int,
    *,
    main_tr_drawn: bool,
    suppress_tr_mid: bool = False,
    avoid_pill_anchors: Optional[list[tuple[float, float]]] = None,
) -> list[float]:
    """Draw independent, nestable overlays (Tri, Exp Tri, TR, TL, TL?) with pure English PA abbreviations."""
    extra_ys: list[float] = []
    if not overlays or n_vis < 8:
        return extra_ys

    tr_pill_anchors: list[tuple[float, float, float]] = []
    for ov0 in overlays:
        if ov0.kind == "TRADING_RANGE" and ov0.end_idx > ov0.start_idx:
            vs0 = max(ov0.start_idx, snap_offset)
            ve0 = min(ov0.end_idx, snap_offset + n_vis - 1)
            if ve0 - vs0 + 1 >= 8:
                tr_hi0 = max(ov0.upper_start, ov0.upper_end)
                tr_lo0 = min(ov0.lower_start, ov0.lower_end)
                tr_pill_anchors.append((0.5 * float(vs0 + ve0 - 2 * snap_offset), tr_hi0, max(tr_hi0 - tr_lo0, 1e-6)))

    for ov in overlays:
        if ov.end_idx <= ov.start_idx:
            continue
        vis_s = max(ov.start_idx, snap_offset)
        vis_e = min(ov.end_idx, snap_offset + n_vis - 1)
        if vis_e - vis_s + 1 < 8:
            continue

        span_full = float(ov.end_idx - ov.start_idx)
        t0 = (vis_s - ov.start_idx) / span_full
        t1 = (vis_e - ov.start_idx) / span_full
        yu0 = ov.upper_start + (ov.upper_end - ov.upper_start) * t0
        yu1 = ov.upper_start + (ov.upper_end - ov.upper_start) * t1
        yl0 = ov.lower_start + (ov.lower_end - ov.lower_start) * t0
        yl1 = ov.lower_start + (ov.lower_end - ov.lower_start) * t1
        x0_loc = float(vis_s - snap_offset)
        x1_loc = float(vis_e - snap_offset)
        ov_lbl_en = _overlay_label_en(ov)

        if ov.kind in ("CONTRACTING_TRIANGLE", "EXPANDING_TRIANGLE"):
            is_contract = ov.kind == "CONTRACTING_TRIANGLE"
            line_col = "#6366F1" if is_contract else "#D97706"
            fill_col = "#6366F1" if is_contract else "#F59E0B"
            pill_bg = "#EEF2FF" if is_contract else "#FFFBEB"
            ls = "-" if ov.confirmed else "--"
            lw = 1.40 if ov.confirmed else 1.30

            u_s_idx = ov.upper_start_idx if ov.upper_start_idx is not None else ov.start_idx
            l_s_idx = ov.lower_start_idx if ov.lower_start_idx is not None else ov.start_idx
            u_vis_s = max(u_s_idx, snap_offset)
            l_vis_s = max(l_s_idx, snap_offset)
            u_span = float(max(ov.end_idx - u_s_idx, 1))
            l_span = float(max(ov.end_idx - l_s_idx, 1))

            u_y0 = ov.upper_start + (ov.upper_end - ov.upper_start) * ((u_vis_s - u_s_idx) / u_span)
            u_y1 = ov.upper_start + (ov.upper_end - ov.upper_start) * ((vis_e - u_s_idx) / u_span)
            l_y0 = ov.lower_start + (ov.lower_end - ov.lower_start) * ((l_vis_s - l_s_idx) / l_span)
            l_y1 = ov.lower_start + (ov.lower_end - ov.lower_start) * ((vis_e - l_s_idx) / l_span)

            ux0, ux1 = float(u_vis_s - snap_offset), float(vis_e - snap_offset)
            lx0, lx1 = float(l_vis_s - snap_offset), float(vis_e - snap_offset)

            sh_s = max(u_vis_s, l_vis_s)
            if vis_e > sh_s:
                sh_u0 = ov.upper_start + (ov.upper_end - ov.upper_start) * ((sh_s - u_s_idx) / u_span)
                sh_l0 = ov.lower_start + (ov.lower_end - ov.lower_start) * ((sh_s - l_s_idx) / l_span)
                ax.fill_between(
                    [float(sh_s - snap_offset), float(vis_e - snap_offset)],
                    [sh_l0, l_y1],
                    [sh_u0, u_y1],
                    color=fill_col,
                    alpha=0.055 if ov.confirmed else 0.04,
                    zorder=2,
                )

            ax.plot([ux0, ux1], [u_y0, u_y1], color=line_col, linestyle=ls, linewidth=lw, alpha=0.88, zorder=6)
            ax.plot([lx0, lx1], [l_y0, l_y1], color=line_col, linestyle=ls, linewidth=lw, alpha=0.88, zorder=6)
            lbl_t = 0.62 if is_contract else 0.42
            ax.text(
                ux0 + (ux1 - ux0) * lbl_t,
                u_y0 + (u_y1 - u_y0) * lbl_t,
                ov_lbl_en,
                fontsize=7.1,
                fontweight="bold",
                color=line_col,
                ha="center",
                va="bottom",
                bbox=dict(boxstyle="round,pad=0.16", facecolor=pill_bg, edgecolor=line_col, linewidth=0.55, alpha=0.90),
                zorder=7,
            )
            extra_ys.extend([u_y0, u_y1, l_y0, l_y1])

        elif ov.kind == "TRADING_RANGE":
            tr_lo = min(yl0, yl1)
            tr_hi = max(yu0, yu1)
            tr_h = max(tr_hi - tr_lo, 1e-6)
            tr_w = (x1_loc - x0_loc) + 0.8
            ax.add_patch(
                mpatches.Rectangle(
                    (x0_loc - 0.4, tr_lo),
                    tr_w,
                    tr_h,
                    facecolor="#F8FAFC",
                    edgecolor="#475569",
                    linestyle="--",
                    linewidth=1.05,
                    alpha=0.42,
                    zorder=2,
                )
            )
            is_active_right = vis_e >= (snap_offset + n_vis - 2)
            has_tail_bo = bool(ov.breakout_bar_indices and max(ov.breakout_bar_indices) >= ov.end_idx - 1)
            if is_active_right and (not main_tr_drawn) and (not suppress_tr_mid) and (not has_tail_bo):
                mid_lo = tr_lo + 0.38 * tr_h
                mid_hi = tr_lo + 0.62 * tr_h
                ax.add_patch(
                    mpatches.Rectangle(
                        (x0_loc - 0.4, mid_lo),
                        tr_w,
                        mid_hi - mid_lo,
                        facecolor="#FDE68A",
                        edgecolor="none",
                        alpha=0.18,
                        zorder=1,
                    )
                )
                ax.text(
                    x0_loc + 0.8,
                    mid_lo + 0.02 * tr_h,
                    "TR Mid",
                    fontsize=6.8,
                    color="#92400E",
                    alpha=0.85,
                    va="bottom",
                    ha="left",
                    bbox=dict(boxstyle="round,pad=0.14", facecolor="#FEF3C7", edgecolor="none", alpha=0.70),
                    zorder=6,
                )
            pill_x = 0.5 * (x0_loc + x1_loc)
            if avoid_pill_anchors:
                near_y_xs = [
                    apx for apx, apy in avoid_pill_anchors
                    if abs(tr_hi - apy) < max(0.22 * tr_h, 1e-6)
                ]
                if near_y_xs and min(abs(pill_x - apx) for apx in near_y_xs) < 10.5:
                    cand_xs = [x0_loc + (x1_loc - x0_loc) * frac for frac in (0.16, 0.84, 0.06, 0.94, 0.50)]
                    pill_x = max(cand_xs, key=lambda cx: min(abs(cx - apx) for apx in near_y_xs))
            ax.text(
                pill_x,
                tr_hi,
                ov_lbl_en,
                fontsize=7.0,
                fontweight="bold",
                color="#334155",
                ha="center",
                va="bottom",
                bbox=dict(boxstyle="round,pad=0.16", facecolor="#F8FAFC", edgecolor="#64748B", linewidth=0.55, alpha=0.90),
                zorder=7,
            )
            extra_ys.extend([tr_hi, tr_lo])

        elif ov.kind == "SWING_TRENDLINE":
            is_upper_rail = ov.rail_side == "UPPER"
            r_s = ov.upper_start_idx if (is_upper_rail and ov.upper_start_idx is not None) else (
                ov.lower_start_idx if (not is_upper_rail and ov.lower_start_idx is not None) else ov.start_idx
            )
            r_vis_s = max(r_s, snap_offset)
            r_vis_e = min(ov.end_idx, snap_offset + n_vis - 1)
            if r_vis_e - r_vis_s < 4:
                continue
            r_span = max(float(ov.end_idx - r_s), 1.0)
            y_start_orig = ov.upper_start if is_upper_rail else ov.lower_start
            y_end_orig = ov.upper_end if is_upper_rail else ov.lower_end
            ry0 = y_start_orig + (y_end_orig - y_start_orig) * ((r_vis_s - r_s) / r_span)
            ry1 = y_start_orig + (y_end_orig - y_start_orig) * ((r_vis_e - r_s) / r_span)
            rx0 = float(r_vis_s - snap_offset)
            rx1 = float(r_vis_e - snap_offset)
            tl_col = "#BE123C" if is_upper_rail else "#0F766E"
            tl_bg = "#FFF1F2" if is_upper_rail else "#F0FDFA"
            tl_ls = "-" if ov.confirmed else "--"
            ax.plot([rx0, rx1], [ry0, ry1], color=tl_col, linestyle=tl_ls, linewidth=1.40, alpha=0.88, zorder=6)
            lbl_t = 0.45
            for cand_t in (0.45, 0.82, 0.18, 0.92):
                cx = rx0 + (rx1 - rx0) * cand_t
                cy = ry0 + (ry1 - ry0) * cand_t
                if not any(abs(cx - px) < 11.0 and abs(cy - py) < 0.22 * ph for px, py, ph in tr_pill_anchors):
                    lbl_t = cand_t
                    break
            ax.text(
                rx0 + (rx1 - rx0) * lbl_t,
                ry0 + (ry1 - ry0) * lbl_t,
                ov_lbl_en,
                fontsize=7.0,
                fontweight="bold",
                color=tl_col,
                ha="center",
                va="bottom" if is_upper_rail else "top",
                bbox=dict(boxstyle="round,pad=0.16", facecolor=tl_bg, edgecolor=tl_col, linestyle=tl_ls, linewidth=0.55, alpha=0.90),
                zorder=7,
            )
            extra_ys.extend([ry0, ry1])

        elif ov.kind == "CANDIDATE_TRENDLINE":
            line_col = "#64748B"
            ax.plot([x0_loc, x1_loc], [yu0, yu1], color=line_col, linestyle="--", linewidth=1.15, alpha=0.78, zorder=5)
            ax.plot([x0_loc, x1_loc], [yl0, yl1], color=line_col, linestyle="--", linewidth=1.15, alpha=0.78, zorder=5)
            ax.text(
                0.5 * (x0_loc + x1_loc),
                0.5 * (yu0 + yu1),
                ov_lbl_en,
                fontsize=6.9,
                fontweight="bold",
                color="#475569",
                ha="center",
                va="bottom",
                bbox=dict(boxstyle="round,pad=0.16", facecolor="#F8FAFC", edgecolor="#94A3B8", linestyle="--", linewidth=0.55, alpha=0.86),
                zorder=7,
            )
            extra_ys.extend([yu0, yu1, yl0, yl1])

    return extra_ys


def _tf_en_label(timeframe: str) -> str:
    """Return concise English timeframe label for chart headers."""
    tf = (timeframe or "").strip()
    tf_up = tf.upper()
    mapping = {
        "1W": "1W",
        "1D": "1D",
        "4H": "4H",
        "1H": "1H",
        "15M": "15m",
        "5M": "5m",
    }
    return mapping.get(tf_up, tf)


def _tf_cn_label(timeframe: str) -> str:
    """Backward-compatible Chinese timeframe label helper (chart rendering uses _tf_en_label)."""
    tf = (timeframe or "").strip()
    tf_up = tf.upper()
    mapping = {
        "1W": "周线 1W",
        "1D": "日线 1D",
        "4H": "4小时 4H",
        "1H": "1小时 1H",
        "15M": "15分钟 15m",
        "5M": "5分钟 5m",
    }
    return mapping.get(tf_up, tf)


def _plot_macro_panel(
    ax: plt.Axes,
    df_htf: pd.DataFrame,
    snapshot: BPAStructureSnapshot,
    benchmark_note: str = "",
) -> None:
    """Chart 1/4: Clean Weekly / HTF macro context chart (candles + distinct 1W EMA20 + current close)."""
    n_total = len(df_htf)
    bars_show = min(100, n_total)
    start_idx = max(0, n_total - bars_show)
    full_ema = compute_ema(df_htf["close"], 20).to_numpy(dtype=float)
    htf = df_htf.iloc[start_idx:].copy().reset_index(drop=True)
    ema = full_ema[start_idx:]
    m = len(htf)
    ema_col = _ema_color_for_tf(snapshot.htf_timeframe)

    _draw_candlesticks(ax, htf)
    ax.plot(np.arange(m), ema, color=ema_col, linewidth=1.45, alpha=0.92, zorder=4)
    _set_clean_ylim(ax, htf, ema)
    x_right = m + 1.8
    ax.set_xlim(-1.2, x_right)
    _draw_current_price_tag(ax, htf, m, x_right)
    _apply_time_xaxis(ax, htf, snapshot.htf_timeframe)

    last_close = float(htf["close"].iloc[-1])
    last_ema = float(ema[-1])
    _draw_ema_legend(ax, [(f"{snapshot.htf_timeframe} EMA20 {last_ema:.2f}", ema_col, "-")])
    title_l = f"{snapshot.symbol} · {_tf_en_label(snapshot.htf_timeframe)}  |  {last_close:.2f}  ·  {_cycle_en(snapshot.htf_market_cycle)}"
    _apply_clean_style(ax, title_l, benchmark_note)


_REV_PATTERN_EN_META: dict[str, bool] = {
    "DOUBLE_TOP": False,
    "DOUBLE_BOTTOM": True,
    "HEAD_AND_SHOULDERS_TOP": False,
    "HEAD_AND_SHOULDERS_BOTTOM": True,
}

_BO_PATTERN_EN_META: dict[str, tuple[str, bool]] = {
    "BREAKOUT_PULLBACK_BULL": ("BO", True),
    "BREAKOUT_PULLBACK_BEAR": ("BO", False),
    "BREAKOUT_BULL": ("BO", True),
    "BREAKOUT_BEAR": ("BO", False),
    "TRADING_RANGE_FAILED_BO_BULL": ("FBO", True),
    "TRADING_RANGE_FAILED_BO_BEAR": ("FBO", False),
}

_PT_EN: dict[str, str] = {
    "DB1": "DB1",
    "DB2": "DB2",
    "DT1": "DT1",
    "DT2": "DT2",
    "LS": "LS",
    "HEAD": "H",
    "RS": "RS",
}


def _plot_context_panel(
    ax: plt.Axes,
    df_ltf_ctx: pd.DataFrame,
    snapshot: BPAStructureSnapshot,
    *,
    show_bars: int = 100,
    extra_levels: Optional[list[tuple[float, str, str, str, float]]] = None,
) -> None:
    """Chart 2/4: Clean English-PA Daily Context chart with in-place 3-bar MM ruler, GAP/BOS/NL & zero Key Levels."""
    full_ema = compute_ema(df_ltf_ctx["close"], 20).to_numpy(dtype=float)
    n_total = len(df_ltf_ctx)
    start_shift = max(0, n_total - show_bars)
    ltf = df_ltf_ctx.iloc[start_shift:].copy().reset_index(drop=True)
    ema = full_ema[start_shift:]
    n = len(ltf)
    ema_col = _ema_color_for_tf(snapshot.ltf_timeframe)

    # Exact coordinate mapping from snapshot bar_idx -> local display x (handles df_1d > 140 bars cleanly)
    snap_last_idx = snapshot.active_channel.end_idx if snapshot.active_channel is not None else (n_total - 1)
    snap_offset = snap_last_idx - (n - 1)
    snap_df_start = max(0, n_total - (snap_last_idx + 1))
    df_snap = df_ltf_ctx.iloc[snap_df_start:].copy().reset_index(drop=True)

    def _to_local_x(bar_idx: Optional[int], default_x: int) -> int:
        if bar_idx is None:
            return max(0, min(default_x, max(0, n - 2)))
        lx = int(bar_idx) - snap_offset
        if lx < 0:
            return 0
        return min(lx, max(0, n - 2))

    def _stub_x0(span: int = 10) -> int:
        return max(0, n - span)

    _draw_candlesticks(ax, ltf)
    ax.plot(np.arange(n), ema, color=ema_col, linewidth=1.55, alpha=0.92, zorder=4)

    y_vis_min = float(ltf["low"].min())
    y_vis_max = float(ltf["high"].max())
    y_span = max(y_vis_max - y_vis_min, 1e-6)
    atr_ref = max(float(snapshot.atr_20_ltf), 1e-6)
    y_pad = max(y_span * 0.16, atr_ref * 2.2)

    # Draw ALL visible Bull/Bear channel segments with concise English pills (Bull TC/BC, Bear TC/BC)
    ch_pill_anchors: list[tuple[float, float]] = []
    drew_active_ch, ch_extra_ys = _draw_segment_channels(
        ax, df_snap, snapshot, snap_offset, n, pill_anchors=ch_pill_anchors
    )

    atr_snap_full = compute_atr(df_snap, 20)
    pre_tr_overlays = [
        ov for ov in snapshot.structural_overlays if ov.kind == "TRADING_RANGE" and ov.end_idx < snap_last_idx - 2
    ]
    is_fresh_spike_post_tr = (
        snapshot.ltf_market_cycle in ("SPIKE_BULL", "SPIKE_BEAR")
        and not snapshot.cycle_uncertain
        and snapshot.tr_breakout_state in ("BO_ATTEMPT", "BREAKOUT_CONFIRMED")
        and snapshot.prior_tr_high is not None
        and snapshot.prior_tr_low is not None
        and snapshot.prior_tr_start_idx is not None
    )
    is_active_tr_bo = (
        snapshot.has_valid_tr_range
        and snapshot.tr_breakout_state in ("BO_ATTEMPT", "BREAKOUT_CONFIRMED")
        and snapshot.tr_breakout_direction in ("UP", "DOWN")
    )

    tr_pill_anchors: list[tuple[float, float]] = []

    if snapshot.segments and len(snapshot.segments) >= 2:
        for idx_p, prior_seg in enumerate(snapshot.segments[:-1]):
            if prior_seg.cycle != "TRADING_RANGE":
                continue
            if is_fresh_spike_post_tr and idx_p == len(snapshot.segments) - 2:
                continue
            prior_span = max(prior_seg.end_idx - prior_seg.start_idx + 1, 1)
            if any(
                (min(ov.end_idx, prior_seg.end_idx) - max(ov.start_idx, prior_seg.start_idx) + 1) / prior_span >= 0.65
                for ov in pre_tr_overlays
            ):
                continue
            s_cl = max(0, min(prior_seg.start_idx, len(df_snap) - 1))
            e_cl = max(s_cl, min(prior_seg.end_idx, len(df_snap) - 1))
            if e_cl <= s_cl:
                continue
            c_s, seg_lo, seg_hi, _ = compute_core_tr_bounds(df_snap, atr_snap_full, s_cl, e_cl)
            vis_s = max(c_s, snap_offset)
            vis_e = min(e_cl, snap_offset + n - 1)
            if vis_e - vis_s + 1 < 8 or seg_hi <= seg_lo:
                continue
            if not is_valid_horizontal_tr_box(df_snap, atr_snap_full, c_s, e_cl, seg_lo, seg_hi):
                continue
            x0_loc = float(vis_s - snap_offset)
            x1_loc = float(vis_e - snap_offset)
            ax.add_patch(
                mpatches.Rectangle(
                    (x0_loc - 0.4, seg_lo),
                    (x1_loc - x0_loc) + 0.8,
                    max(seg_hi - seg_lo, 1e-6),
                    facecolor="#F1F5F9",
                    edgecolor="#64748B",
                    linestyle="--",
                    linewidth=0.95,
                    alpha=0.55,
                    zorder=1,
                )
            )
            ax.text(
                0.5 * (x0_loc + x1_loc),
                seg_hi,
                "Prior TR",
                fontsize=7.0,
                fontweight="bold",
                color="#475569",
                ha="center",
                va="bottom",
                bbox=dict(boxstyle="round,pad=0.16", facecolor="#F8FAFC", edgecolor="#94A3B8", linewidth=0.55, alpha=0.88),
                zorder=7,
            )
            tr_pill_anchors.append((0.5 * (x0_loc + x1_loc), seg_hi))
            ch_extra_ys.extend([seg_hi, seg_lo])

    # Right-edge compact reference items (ONLY MHL/MLH/TRH/TRL/50%/61.8% — NO MM, GAP, NL, BOS, or Key Levels!)
    level_items: list[PriceLevelItem] = []
    origin_x_by_kind: dict[str, int] = {}
    # kind -> (color, linestyle, linewidth, alpha, bg_face, is_bold)
    style_by_kind: dict[str, tuple[str, str, float, float, str, bool]] = {
        "1D_TR_HIGH": ("#475569", "--", 0.95, 0.80, "#F8FAFC", False),
        "1D_TR_LOW": ("#475569", "--", 0.95, 0.80, "#F8FAFC", False),
        "1D_MAJOR_HL": ("#059669", "-.", 1.00, 0.84, "#ECFDF5", False),
        "1D_MAJOR_LH": ("#DC2626", "-.", 1.00, 0.84, "#FEF2F2", False),
        "1D_PB_50": ("#7C3AED", ":", 0.90, 0.72, "#F5F3FF", False),
        "1D_PB_618": ("#8B5CF6", ":", 0.82, 0.66, "#F5F3FF", False),
    }

    main_tr_drawn = False
    merged_active_tr_ov: Optional[StructuralOverlay] = None
    if (snapshot.ltf_market_cycle == "TRADING_RANGE" and not snapshot.cycle_uncertain) or is_fresh_spike_post_tr:
        main_tr_drawn = True
        eff_tr_start_idx = snapshot.prior_tr_start_idx if is_fresh_spike_post_tr else snapshot.tr_start_idx
        if not is_fresh_spike_post_tr:
            for ov in snapshot.structural_overlays:
                if ov.kind == "TRADING_RANGE" and ov.end_idx >= snap_last_idx - 2:
                    if eff_tr_start_idx is None or ov.start_idx < eff_tr_start_idx:
                        eff_tr_start_idx = ov.start_idx
                    merged_active_tr_ov = ov
                    break
        tr_start = _to_local_x(eff_tr_start_idx, max(0, n - min(65, n)))
        tr_start = max(0, min(tr_start, max(0, n - 4)))
        tr_end_loc = (
            max(tr_start + 3, min(n - 1, _to_local_x(snapshot.prior_tr_end_idx, n - 1)))
            if is_fresh_spike_post_tr and snapshot.prior_tr_end_idx is not None
            else (n - 1)
        )
        tr_h = max(snapshot.range_high - snapshot.range_low, 1e-6)
        tr_w = (tr_end_loc - tr_start) + 0.8
        ax.add_patch(
            mpatches.Rectangle(
                (tr_start - 0.4, snapshot.range_low),
                tr_w,
                tr_h,
                facecolor="#F8FAFC",
                edgecolor="#94A3B8",
                linestyle="--",
                linewidth=0.85,
                alpha=0.50,
                zorder=1,
            )
        )
        if not is_fresh_spike_post_tr and not is_active_tr_bo:
            mid_lo = snapshot.range_low + 0.38 * tr_h
            mid_hi = snapshot.range_low + 0.62 * tr_h
            ax.add_patch(
                mpatches.Rectangle(
                    (tr_start - 0.4, mid_lo),
                    tr_w,
                    mid_hi - mid_lo,
                    facecolor="#FDE68A",
                    edgecolor="none",
                    alpha=0.20,
                    zorder=1,
                )
            )
            ax.text(
                tr_start + 0.6,
                mid_lo + 0.02 * tr_h,
                "TR Mid",
                fontsize=6.9,
                color="#92400E",
                alpha=0.88,
                va="bottom",
                ha="left",
                bbox=dict(boxstyle="round,pad=0.14", facecolor="#FEF3C7", edgecolor="none", alpha=0.72),
                zorder=6,
            )
        level_items.append(PriceLevelItem(price=snapshot.range_high, label="TRH", layer="LAYER_1B", kind="1D_TR_HIGH", priority=1))
        level_items.append(PriceLevelItem(price=snapshot.range_low, label="TRL", layer="LAYER_1B", kind="1D_TR_LOW", priority=1))
        origin_x_by_kind["1D_TR_HIGH"] = max(tr_start, n - 12)
        origin_x_by_kind["1D_TR_LOW"] = max(tr_start, n - 12)

    overlays_to_draw = [ov for ov in snapshot.structural_overlays if ov is not merged_active_tr_ov]
    pre_existing_pill_anchors = list(ch_pill_anchors) + list(tr_pill_anchors)
    for ov in overlays_to_draw:
        if ov.kind == "TRADING_RANGE" and ov.end_idx > ov.start_idx:
            vs = max(ov.start_idx, snap_offset)
            ve = min(ov.end_idx, snap_offset + n - 1)
            if ve - vs + 1 >= 8:
                tr_pill_anchors.append((0.5 * float(vs + ve - 2 * snap_offset), max(ov.upper_start, ov.upper_end)))
    ov_extra_ys = _draw_structural_overlays(
        ax,
        overlays_to_draw,
        snap_offset,
        n,
        main_tr_drawn=main_tr_drawn,
        suppress_tr_mid=is_active_tr_bo,
        avoid_pill_anchors=pre_existing_pill_anchors,
    )
    ch_extra_ys.extend(ov_extra_ys)

    has_right_ov = any(ov.end_idx >= snap_last_idx - 2 for ov in snapshot.structural_overlays)
    is_gap_or_spike_tail = bool(
        snapshot.ltf_market_cycle in ("SPIKE_BULL", "SPIKE_BEAR")
        or (
            snapshot.segments
            and snapshot.segments[-1].local_regime
            in ("GAP_PULLBACK_BULL", "GAP_PULLBACK_BEAR", "GAP_BREAKOUT_BULL", "GAP_BREAKOUT_BEAR")
        )
    )
    if (not main_tr_drawn) and (not drew_active_ch) and (not snapshot.cycle_uncertain) and (not has_right_ov) and (not is_gap_or_spike_tail):
        _draw_structural_lines(ax, snapshot.structural_lines, start_shift=snap_offset, n=n)

    # TTR / Barbwire subtle hatched zone
    if snapshot.ttr_box is not None:
        tb_s, tb_e, tb_lo, tb_hi = snapshot.ttr_box
        ls_i = max(0, tb_s - snap_offset)
        le_i = min(n - 1, tb_e - snap_offset)
        if le_i > ls_i:
            ax.add_patch(
                mpatches.Rectangle(
                    (ls_i - 0.4, tb_lo),
                    (le_i - ls_i) + 0.8,
                    max(tb_hi - tb_lo, 1e-6),
                    facecolor="#CBD5E1",
                    edgecolor="#64748B",
                    hatch="///",
                    linewidth=0.7,
                    alpha=0.18,
                    zorder=2,
                )
            )

    # ------------------------------------------------------------------
    # Unfilled / Partially-Filled Gaps: PURE translucent shaded rectangles ONLY
    # (NO horizontal lines, NO text clutter — matches trader reference screenshot)
    # ------------------------------------------------------------------
    gap_candidates: list[tuple[int, float, float, str, str, str]] = []
    for ga in snapshot.open_gap_anchors:
        gx0 = int(ga.bar_idx) - snap_offset
        if not (0 <= gx0 < n):
            continue
        band_h = float(ga.edge_high) - float(ga.edge_low)
        if band_h < max(0.08 * atr_ref, 1e-6):
            continue
        if not (y_vis_min - y_pad <= ga.edge_high and ga.edge_low <= y_vis_max + y_pad):
            continue
        gap_candidates.append((gx0, float(ga.edge_low), float(ga.edge_high), ga.direction, ga.status, ga.gap_kind))

    # Deduplicate adjacent overlapping gap zones (e.g. 2-bar TRAD_OPEN_GAP nested inside 3-bar BREAKOUT_GAP)
    # preferring the wider vertical span so translucent fills never double-stack unevenly.
    gap_candidates.sort(key=lambda item: (-(item[2] - item[1]), item[0]))
    drawn_gaps: list[tuple[int, float, float, str, str, str]] = []
    for cand_g in gap_candidates:
        gx0, e_lo, e_hi, g_dir, g_st, g_kind = cand_g
        overlaps_existing = any(
            abs(gx0 - ex[0]) <= 1 and max(e_lo, ex[1]) < min(e_hi, ex[2])
            for ex in drawn_gaps
        )
        if not overlaps_existing:
            drawn_gaps.append(cand_g)

    for gx0, e_lo, e_hi, g_dir, g_st, g_kind in drawn_gaps:
        if g_kind == "BREAKOUT_GAP":
            # 3-bar gap (ref_idx = i-2, gap bar = i-1, right-boundary bar = i): cover gap bar cleanly
            x_left = float(gx0) + 0.55
            x_right = min(float(n - 1) + 0.45, float(gx0) + 2.35)
        else:
            # 2-bar traditional open gap (ref_idx = i-1, gap-open bar = i): cover open air & gap bar
            x_left = float(gx0) + 0.15
            x_right = min(float(n - 1) + 0.45, float(gx0) + 1.95)
        _draw_gap_zone_box(
            ax,
            x_left=x_left,
            x_right=x_right,
            edge_low=e_lo,
            edge_high=e_hi,
            direction=g_dir,
            status=g_st,
        )

    # ------------------------------------------------------------------
    # In-place dashed structural lines: BO / BO/NL / TRH / TRL (merged when close)
    # ------------------------------------------------------------------
    inline_specs: list[dict[str, Any]] = []

    # 1) CONFIRMED Reversal Pattern Broken Neckline (`BO/NL`) + Vertex Markers (`DT1/DT2`, `DB1/DB2`, `LS/H/RS`)
    # Per CARD-25-03 (p.117): once a DT/DB/H&S neckline breaks, that neckline IS the breakout point (`BO/NL`).
    # Its equidistant MM is already promoted into `snapshot.measured_moves` at Priority 0 inside `bpa_engine.py`.
    confirmed_pats = [
        p for p in snapshot.candidate_patterns if p.lifecycle_status == "CONFIRMED" and p.neckline_price is not None
    ]
    confirmed_rev_neck_px: Optional[float] = None
    confirmed_rev_is_bull: Optional[bool] = None
    confirmed_rev_nl_x0: Optional[float] = None
    confirmed_rev_rs_x: Optional[float] = None
    confirmed_rev_head_x: Optional[float] = None
    marked_pivot_bars: set[int] = set()
    vertex_label_anchors: list[tuple[float, float]] = []
    y_mm_pad = max(y_span * 0.42, atr_ref * 4.5)

    rev_pats = [
        p for p in confirmed_pats
        if p.pattern_type in _REV_PATTERN_EN_META and (y_vis_min - y_pad <= float(p.neckline_price) <= y_vis_max + y_pad)
    ]
    if rev_pats:
        rev_p = rev_pats[0]
        is_bull_rev = _REV_PATTERN_EN_META[rev_p.pattern_type]
        confirmed_rev_is_bull = is_bull_rev
        neck_px = float(rev_p.neckline_price)
        confirmed_rev_neck_px = neck_px
        neck_bar_idx: Optional[int] = None
        for want_tag in ("NECK", "N2", "N1"):
            for b_idx, _, tag in rev_p.key_points:
                if tag == want_tag:
                    neck_bar_idx = b_idx
                    break
            if neck_bar_idx is not None:
                break
        if neck_bar_idx is None and rev_p.key_points:
            neck_bar_idx = rev_p.key_points[-1][0]
        nl_x0 = float(max(_to_local_x(neck_bar_idx, max(0, n - 24)), max(0, n - 30)))
        confirmed_rev_nl_x0 = nl_x0
        nl_x1 = float(n - 1)
        if nl_x1 - nl_x0 < 4.0:
            nl_x1 = float(n) + 0.4
        inline_specs.append(
            {
                "tag": "BO/NL",
                "y": neck_px,
                "x0": nl_x0,
                "x1": nl_x1,
                "col": NECKLINE_COLOR,
                "on_line": False,
                "prio": 1,
                "is_gap": False,
            }
        )

        # Draw clean English vertex markers (DT1/DT2, DB1/DB2, LS/H/RS)
        pt_col = "#047857" if is_bull_rev else "#BE123C"
        pt_marker = "^" if is_bull_rev else "v"
        pt_va = "top" if is_bull_rev else "bottom"
        pt_pad = atr_ref * 0.34
        for b_idx, pt_px, tag in rev_p.key_points:
            lx = int(b_idx) - snap_offset
            if tag == "RS":
                confirmed_rev_rs_x = float(lx)
            elif tag == "HEAD":
                confirmed_rev_head_x = float(lx)
            en_tag = _PT_EN.get(tag)
            if not en_tag:
                continue
            if 0 <= lx < n:
                marked_pivot_bars.add(lx)
                y_mark = pt_px - pt_pad * 0.45 if is_bull_rev else pt_px + pt_pad * 0.45
                y_txt = pt_px - pt_pad * 1.15 if is_bull_rev else pt_px + pt_pad * 1.15
                if not is_bull_rev and any(abs(lx - px) < 9.0 and abs(y_txt - py) < atr_ref * 1.35 for px, py in tr_pill_anchors):
                    y_txt = max(py for px, py in tr_pill_anchors if abs(lx - px) < 9.0) + atr_ref * 1.05
                ax.scatter([lx], [y_mark], color=pt_col, marker=pt_marker, s=26, alpha=0.90, zorder=9)
                ax.text(lx, y_txt, en_tag, ha="center", va=pt_va, fontsize=6.9, fontweight="bold", color=pt_col, path_effects=_LIGHT_HALO, zorder=10)
                vertex_label_anchors.append((float(lx), float(y_txt)))

    # 3) CONFIRMED Breakout / Breakout-Pullback (`BO` / `FBO`) + Prior / Frozen TR Breakout Edge (`BO`)
    # Suppress redundant BO/prior-TR lines that sit right next to an already-confirmed reversal `BO/NL`.
    bo_pats = [
        p for p in confirmed_pats
        if p.pattern_type in _BO_PATTERN_EN_META and (y_vis_min - y_pad <= float(p.neckline_price) <= y_vis_max + y_pad)
    ]
    if bo_pats:
        bo_p = bo_pats[0]
        bo_tag, is_bull_bo = _BO_PATTERN_EN_META[bo_p.pattern_type]
        bo_px = float(bo_p.neckline_price)
        redundant_with_rev_nl = (
            confirmed_rev_neck_px is not None
            and confirmed_rev_is_bull == is_bull_bo
            and abs(bo_px - confirmed_rev_neck_px) <= 1.2 * atr_ref
        )
        if not redundant_with_rev_nl:
            bo_bar_idx: Optional[int] = None
            for want_tag in ("BO", "BO_START", "BO_REF"):
                for b_idx, _, tag in bo_p.key_points:
                    if tag == want_tag:
                        bo_bar_idx = b_idx
                        break
                if bo_bar_idx is not None:
                    break
            bo_x0 = float(max(_to_local_x(bo_bar_idx, max(0, n - 16)), max(0, n - 20)))
            bo_x1 = float(n - 1)
            if bo_x1 - bo_x0 < 4.0:
                bo_x1 = float(n) + 0.4
            inline_specs.append(
                {
                    "tag": bo_tag,
                    "y": bo_px,
                    "x0": bo_x0,
                    "x1": bo_x1,
                    "col": "#0D9488" if is_bull_bo else "#BE123C",
                    "on_line": False,
                    "prio": 1,
                    "is_gap": False,
                }
            )

    has_bo_line = any(sp["tag"] in ("BO", "BO/NL") for sp in inline_specs)
    eff_c_ctx = snapshot.effective_market_cycle
    prior_tr_h = (
        max(snapshot.prior_tr_high - snapshot.prior_tr_low, atr_ref)
        if (snapshot.prior_tr_high is not None and snapshot.prior_tr_low is not None)
        else atr_ref
    )
    prior_tr_expiry_dist = max(2.2 * prior_tr_h, 6.0 * atr_ref)
    if (
        (not main_tr_drawn)
        and eff_c_ctx in ("SPIKE_BULL", "TIGHT_BULL_CHANNEL", "BROAD_BULL_CHANNEL")
        and snapshot.prior_tr_high is not None
        and (snapshot.current_price - snapshot.prior_tr_high) <= prior_tr_expiry_dist
        and (y_vis_min - y_pad <= snapshot.prior_tr_high <= y_vis_max + y_pad)
        and not (
            confirmed_rev_neck_px is not None
            and confirmed_rev_is_bull is True
            and abs(float(snapshot.prior_tr_high) - confirmed_rev_neck_px) <= 1.8 * atr_ref
        )
    ):
        bo_anchor = snapshot.prior_tr_end_idx if snapshot.prior_tr_end_idx is not None else snapshot.prior_tr_start_idx
        tr_x0 = float(max(_to_local_x(bo_anchor, max(0, n - 18)), max(0, n - 22)))
        tr_x1 = float(n - 1)
        if tr_x1 - tr_x0 < 4.0:
            tr_x1 = float(n) + 0.4
        tr_edge_tag = "TRH" if has_bo_line else ("BO" if is_active_tr_bo else "Prior TRH")
        inline_specs.append(
            {
                "tag": tr_edge_tag,
                "y": float(snapshot.prior_tr_high),
                "x0": tr_x0,
                "x1": tr_x1,
                "col": "#0D9488" if is_active_tr_bo else "#475569",
                "on_line": False,
                "prio": 1,
                "is_gap": False,
            }
        )
    elif (
        (not main_tr_drawn)
        and eff_c_ctx in ("SPIKE_BEAR", "TIGHT_BEAR_CHANNEL", "BROAD_BEAR_CHANNEL")
        and snapshot.prior_tr_low is not None
        and (snapshot.prior_tr_low - snapshot.current_price) <= prior_tr_expiry_dist
        and (y_vis_min - y_pad <= snapshot.prior_tr_low <= y_vis_max + y_pad)
        and not (
            confirmed_rev_neck_px is not None
            and confirmed_rev_is_bull is False
            and abs(float(snapshot.prior_tr_low) - confirmed_rev_neck_px) <= 1.8 * atr_ref
        )
    ):
        bo_anchor = snapshot.prior_tr_end_idx if snapshot.prior_tr_end_idx is not None else snapshot.prior_tr_start_idx
        tr_x0 = float(max(_to_local_x(bo_anchor, max(0, n - 18)), max(0, n - 22)))
        tr_x1 = float(n - 1)
        if tr_x1 - tr_x0 < 4.0:
            tr_x1 = float(n) + 0.4
        tr_edge_tag = "TRL" if has_bo_line else ("BO" if is_active_tr_bo else "Prior TRL")
        inline_specs.append(
            {
                "tag": tr_edge_tag,
                "y": float(snapshot.prior_tr_low),
                "x0": tr_x0,
                "x1": tr_x1,
                "col": "#BE123C" if is_active_tr_bo else "#475569",
                "on_line": False,
                "prio": 1,
                "is_gap": False,
            }
        )

    # Merge co-located inline lines ONLY if both price (<=0.16 ATR) AND time-origin overlap closely
    # (never drag a fresh 3-bar GAP leftward onto an earlier bar!).
    merged_inline: list[dict[str, Any]] = []
    for sp in sorted(inline_specs, key=lambda d: (d["prio"], -abs(d["x1"] - d["x0"]))):
        merged_hit = False
        for ex in merged_inline:
            same_price = abs(sp["y"] - ex["y"]) <= 0.16 * atr_ref
            x_overlaps = max(sp["x0"], ex["x0"]) <= min(sp["x1"], ex["x1"]) + 1.0
            close_origin = abs(sp["x0"] - ex["x0"]) <= 6.0
            if same_price and x_overlaps and close_origin:
                if sp["tag"] not in ex["tag"].split("/"):
                    tags_set = set(ex["tag"].split("/") + [sp["tag"]])
                    if tags_set in ({"BO", "NL"}, {"BO", "BO/NL"}):
                        ex["tag"] = "BO/NL"
                    elif tags_set in ({"BO", "TRH"}, {"BO", "TRL"}):
                        ex["tag"] = "BO"
                    else:
                        ex["tag"] = f"{ex['tag']}/{sp['tag']}"
                ex["x0"] = min(ex["x0"], sp["x0"])
                ex["x1"] = max(ex["x1"], sp["x1"])
                merged_hit = True
                break
        if not merged_hit:
            merged_inline.append(dict(sp))

    # Candle-dodging placement helper for inline dashed line labels & 3-bar MM ruler
    ltf_lows_arr = ltf["low"].to_numpy(dtype=float)
    ltf_highs_arr = ltf["high"].to_numpy(dtype=float)

    def _candle_overlap_count(cx: float, cy: float, half_x: float = 2.4, half_y_lo: float = 0.25, half_y_hi: float = 0.55) -> int:
        i0 = max(0, int(np.floor(cx - half_x)))
        i1 = min(n - 1, int(np.ceil(cx + half_x)))
        if i1 < i0:
            return 0
        y_bot = cy - half_y_lo * atr_ref
        y_top = cy + half_y_hi * atr_ref
        return int(np.sum((ltf_highs_arr[i0 : i1 + 1] >= y_bot) & (ltf_lows_arr[i0 : i1 + 1] <= y_top)))

    # Draw merged inline dashed lines with non-bold, candle-dodging text placement
    placed_inline_labels: list[tuple[float, float]] = list(ch_pill_anchors) + list(tr_pill_anchors) + list(vertex_label_anchors)
    for sp in merged_inline[:4]:
        line_len = sp["x1"] - sp["x0"]
        y_v = sp["y"]
        base_va = "center" if sp["on_line"] else "bottom"
        # Candidate placements: (text_x, ha, va, y_off, pref_bias)
        cands: list[tuple[float, str, str, float, float]] = []
        for idx_f, frac in enumerate((0.50, 0.28, 0.72, 0.16, 0.84)):
            cx = sp["x0"] + line_len * frac
            if sp["on_line"]:
                cands.append((cx, "center", "center", 0.0, 0.15 * idx_f))
                cands.append((cx, "center", "bottom", 0.10 * atr_ref, 0.40 + 0.15 * idx_f))
            else:
                cands.append((cx, "center", "bottom", 0.08 * atr_ref, 0.15 * idx_f))
                cands.append((cx, "center", "top", -0.10 * atr_ref, 0.35 + 0.15 * idx_f))
        # For short lines near the right side (e.g. a fresh 3-bar GAP or short BO/NL), allow clean right-tip label
        if sp["x1"] >= n - 2.0:
            cands.append((sp["x1"] + 0.45, "left", "center", 0.0, 0.60 if line_len > 8.0 else 0.10))

        best_cand = (sp["x0"] + line_len * 0.50, "center", base_va, 0.0)
        best_score = 1e9
        for cx, ha_c, va_c, y_off_c, pref_b in cands:
            cy_eval = y_v + y_off_c + (0.22 * atr_ref if va_c == "bottom" else (-0.22 * atr_ref if va_c == "top" else 0.0))
            c_hit = _candle_overlap_count(cx if ha_c == "center" else cx + 1.8, cy_eval, half_x=2.2, half_y_lo=0.22, half_y_hi=0.32)
            lbl_hit = sum(1 for px, py in placed_inline_labels if abs(cx - px) < 7.5 and abs(cy_eval - py) < 0.055 * y_span)
            score = c_hit * 10.0 + lbl_hit * 25.0 + pref_b
            if score < best_score:
                best_score = score
                best_cand = (cx, ha_c, va_c, y_off_c)

        tx_b, ha_b, va_b, yoff_b = best_cand
        _draw_inline_dashed_line(
            ax,
            x0=sp["x0"],
            x1=sp["x1"],
            y=y_v,
            label=sp["tag"],
            color=sp["col"],
            text_on_line=sp["on_line"],
            text_x=tx_b,
            ha=ha_b,
            va=va_b,
            y_offset=yoff_b,
        )
        placed_inline_labels.append((tx_b, y_v + yoff_b))
        ch_extra_ys.append(y_v)

    # ------------------------------------------------------------------
    # In-place 3-Bar Measured Move Ruler(s) (0 / 0.5 / 1)
    # Single-source-of-truth: consumes `snapshot.measured_moves` directly in engine priority order
    # (already sorted ACTIVE > REACHED and CONFIRMED_PATTERN_MM > CONFIRMED_PATTERN_FULL_MM >
    # GAP_BREAKOUT_MM > PRIOR_TR > others, with same-direction ACTIVE pattern-vs-gap conflict
    # resolution enforced in `bpa_engine.py`), guaranteeing Chart == AI == Scanner!
    # - Dual H&S targets (|TP2 - TP1| >= 1 ATR):
    #     MM1 (RS -> NL, Sky Blue `#0284C7`, anchored near RS) +
    #     MM2 (H -> NL, Plum-Magenta `#A21CAF`, anchored near H, separated >= 5.5 bars).
    # - Single targets (DT/DB, H&S with < 1 ATR gap, Gap MM, Prior TR MM):
    #     Single MM ruler (Sky Blue `#0284C7`, label `MM` / `MM✓`).
    # ONLY target `1` gets the label; 0 and 0.5 are pure 3-bar lines.
    # ------------------------------------------------------------------
    def _is_eligible_mm(mm_obj: Any) -> bool:
        if mm_obj.base_price is None or mm_obj.mid_price is None:
            return False
        if not (y_vis_min - y_mm_pad <= mm_obj.price <= y_vis_max + y_mm_pad):
            return False
        if abs(float(mm_obj.price) - float(mm_obj.mid_price)) < 0.35 * atr_ref:
            return False
        return True

    def _pick_clean_mm_x(
        raw_xc: float,
        b0: float,
        m05: float,
        t1: float,
        *,
        avoid_xs: tuple[float, ...] = (),
        shifts: tuple[float, ...] = (0.0, -4.5, -8.5, -12.5, 3.5, -16.5),
    ) -> float:
        base_x = max(3.5, min(float(n - 4.0), raw_xc))
        best_x = base_x
        best_sc = 1e9
        for idx_s, shift in enumerate(shifts):
            cand_x = max(3.5, min(float(n - 4.0), base_x + shift))
            c_pen = (
                _candle_overlap_count(cand_x, t1, half_x=2.0, half_y_lo=0.25, half_y_hi=0.25) * 8.0
                + _candle_overlap_count(cand_x, m05, half_x=1.8, half_y_lo=0.18, half_y_hi=0.18) * 2.5
                + _candle_overlap_count(cand_x, b0, half_x=1.8, half_y_lo=0.18, half_y_hi=0.18) * 2.5
            )
            l_pen = sum(
                20.0
                for px, py in placed_inline_labels
                if (abs(cand_x - px) < 6.0 and abs(t1 - py) < 0.055 * y_span)
                or (abs(cand_x - px) < 3.2 and abs(b0 - py) < 0.028 * y_span)
            )
            r_pen = sum(250.0 for ax_i in avoid_xs if abs(cand_x - ax_i) < 5.5)
            sc = c_pen + l_pen + r_pen + 0.35 * idx_s
            if sc < best_sc:
                best_sc = sc
                best_x = cand_x
        return best_x

    def _raw_xc_for_mm_obj(mm_obj: Any, *, is_dual_tp1: bool = False, is_dual_tp2: bool = False, partner_x: Optional[float] = None) -> float:
        m05 = float(mm_obj.mid_price)
        if is_dual_tp1:
            if confirmed_rev_rs_x is not None and confirmed_rev_rs_x >= 1.5:
                return min(float(n - 4.0), confirmed_rev_rs_x + 2.0)
            if confirmed_rev_nl_x0 is not None:
                bo_vis_x = (
                    float(int(mm_obj.origin_bar_idx) - snap_offset)
                    if mm_obj.origin_bar_idx is not None
                    else float(n - 1)
                )
                return 0.5 * (confirmed_rev_nl_x0 + min(float(n - 1), max(confirmed_rev_nl_x0, bo_vis_x)))
        if is_dual_tp2:
            if confirmed_rev_head_x is not None and confirmed_rev_head_x >= 1.5:
                return min(float(n - 4.0), confirmed_rev_head_x + 2.0)
            if partner_x is not None:
                return max(4.0, partner_x - 8.0)
            if confirmed_rev_nl_x0 is not None:
                return max(4.0, confirmed_rev_nl_x0 - 4.0)
        if mm_obj.basis in (MM_BASIS_CONFIRMED_PATTERN, MM_BASIS_CONFIRMED_PATTERN_FULL) and confirmed_rev_nl_x0 is not None:
            bo_vis_x = (
                float(int(mm_obj.origin_bar_idx) - snap_offset)
                if mm_obj.origin_bar_idx is not None
                else float(n - 1)
            )
            return 0.5 * (confirmed_rev_nl_x0 + min(float(n - 1), max(confirmed_rev_nl_x0, bo_vis_x)))
        if mm_obj.basis == MM_BASIS_PRIOR_TR_BREAKOUT:
            closes_vis = ltf["close"].to_numpy(dtype=float)
            cross_idxs = np.where(closes_vis > m05)[0] if mm_obj.direction == "BULLISH" else np.where(closes_vis < m05)[0]
            if len(cross_idxs) > 0:
                bo_vis_x_i = int(cross_idxs[-1])
                for k_b in range(len(cross_idxs) - 2, -1, -1):
                    if cross_idxs[k_b] >= bo_vis_x_i - 3:
                        bo_vis_x_i = int(cross_idxs[k_b])
                    else:
                        break
                return float(bo_vis_x_i)
            if mm_obj.origin_bar_idx is not None:
                return float(int(mm_obj.origin_bar_idx) - snap_offset)
            return float(n - 10)
        if mm_obj.origin_bar_idx is not None:
            return float(int(mm_obj.origin_bar_idx) - snap_offset)
        return float(n - 10)

    primary_mm = next((m for m in snapshot.measured_moves if _is_eligible_mm(m)), None)
    drawn_mm_ys: list[float] = []

    if primary_mm is not None:
        # Check if primary_mm belongs to an H&S dual-target pair (MM1 = RS->NL, MM2 = H->NL)
        partner_mm: Optional[Any] = None
        if primary_mm.basis in (MM_BASIS_CONFIRMED_PATTERN, MM_BASIS_CONFIRMED_PATTERN_FULL):
            want_basis = (
                MM_BASIS_CONFIRMED_PATTERN_FULL
                if primary_mm.basis == MM_BASIS_CONFIRMED_PATTERN
                else MM_BASIS_CONFIRMED_PATTERN
            )
            mid_tol = max(0.02, 0.05 * atr_ref)
            for cand_m in snapshot.measured_moves:
                if (
                    cand_m.basis == want_basis
                    and cand_m.direction == primary_mm.direction
                    and cand_m.mid_price is not None
                    and abs(float(cand_m.mid_price) - float(primary_mm.mid_price)) <= mid_tol
                ):
                    partner_mm = cand_m
                    break

        if partner_mm is not None:
            mm1_obj = primary_mm if primary_mm.basis == MM_BASIS_CONFIRMED_PATTERN else partner_mm
            mm2_obj = partner_mm if primary_mm.basis == MM_BASIS_CONFIRMED_PATTERN else primary_mm
            xc1: Optional[float] = None
            if _is_eligible_mm(mm1_obj):
                b0_1, m05_1, t1_1 = float(mm1_obj.base_price), float(mm1_obj.mid_price), float(mm1_obj.price)
                raw_xc1 = _raw_xc_for_mm_obj(mm1_obj, is_dual_tp1=True)
                xc1 = _pick_clean_mm_x(
                    raw_xc1,
                    b0_1,
                    m05_1,
                    t1_1,
                    shifts=(0.0, 3.5, 7.0, -3.5, 10.5, -7.0, -10.5),
                )
                drawn_mm_ys.extend(
                    _draw_mm_three_line_ruler(
                        ax,
                        x_center=xc1,
                        base_y=b0_1,
                        mid_y=m05_1,
                        target_y=t1_1,
                        status=mm1_obj.status,
                        half_width=1.5,
                        label_text="MM1",
                        active_color=MM_COLOR,
                        reached_color="#94A3B8",
                    )
                )
            if _is_eligible_mm(mm2_obj):
                b0_2, m05_2, t1_2 = float(mm2_obj.base_price), float(mm2_obj.mid_price), float(mm2_obj.price)
                raw_xc2 = _raw_xc_for_mm_obj(mm2_obj, is_dual_tp2=True, partner_x=xc1)
                xc2 = _pick_clean_mm_x(
                    raw_xc2,
                    b0_2,
                    m05_2,
                    t1_2,
                    avoid_xs=(xc1,) if xc1 is not None else (),
                    shifts=(0.0, 3.5, -3.5, 7.5, -7.5, 11.5, -11.5, 16.0, -16.0, 22.0, -22.0),
                )
                drawn_mm_ys.extend(
                    _draw_mm_three_line_ruler(
                        ax,
                        x_center=xc2,
                        base_y=b0_2,
                        mid_y=m05_2,
                        target_y=t1_2,
                        status=mm2_obj.status,
                        half_width=1.5,
                        label_text="MM2",
                        active_color=MM2_COLOR,
                        reached_color="#B48EB8",
                    )
                )
        else:
            b0, m05, t1 = float(primary_mm.base_price), float(primary_mm.mid_price), float(primary_mm.price)
            raw_xc = _raw_xc_for_mm_obj(primary_mm)
            xc = _pick_clean_mm_x(raw_xc, b0, m05, t1)
            drawn_mm_ys = _draw_mm_three_line_ruler(
                ax,
                x_center=xc,
                base_y=b0,
                mid_y=m05,
                target_y=t1,
                status=primary_mm.status,
                half_width=1.5,  # Strictly 3 bars wide!
                label_text="MM",
                active_color=MM_COLOR,
                reached_color="#94A3B8",
            )

    # ------------------------------------------------------------------
    # Compact Right-Edge Reference Levels (MHL, MLH, 50%, 61.8% — NO prices!)
    # ------------------------------------------------------------------
    if snapshot.major_hl_price is not None and (y_vis_min - y_pad <= snapshot.major_hl_price <= y_vis_max + y_pad):
        mhl_orig = _to_local_x(snapshot.major_hl_bar_idx, max(0, n - 14))
        is_near_mhl = (n - 1 - mhl_orig) <= 28
        level_items.append(PriceLevelItem(price=snapshot.major_hl_price, label="MHL", layer="LAYER_1B", kind="1D_MAJOR_HL", priority=1))
        origin_x_by_kind["1D_MAJOR_HL"] = mhl_orig if is_near_mhl else _stub_x0(11)
        if snapshot.major_hl_bar_idx is not None:
            raw_lx = int(snapshot.major_hl_bar_idx) - snap_offset
            if 0 <= raw_lx < n and raw_lx not in marked_pivot_bars:
                ax.scatter([raw_lx], [snapshot.major_hl_price], color="#059669", marker="^", s=30, edgecolors="#FFFFFF", linewidths=0.5, zorder=9)
                if not is_near_mhl:
                    ax.plot([raw_lx, min(n - 1, raw_lx + 5)], [snapshot.major_hl_price, snapshot.major_hl_price], color="#059669", linestyle="-.", linewidth=0.9, alpha=0.65, zorder=5)

    if snapshot.major_lh_price is not None and (y_vis_min - y_pad <= snapshot.major_lh_price <= y_vis_max + y_pad):
        mlh_orig = _to_local_x(snapshot.major_lh_bar_idx, max(0, n - 14))
        is_near_mlh = (n - 1 - mlh_orig) <= 28
        level_items.append(PriceLevelItem(price=snapshot.major_lh_price, label="MLH", layer="LAYER_1B", kind="1D_MAJOR_LH", priority=1))
        origin_x_by_kind["1D_MAJOR_LH"] = mlh_orig if is_near_mlh else _stub_x0(11)
        if snapshot.major_lh_bar_idx is not None:
            raw_lx = int(snapshot.major_lh_bar_idx) - snap_offset
            if 0 <= raw_lx < n and raw_lx not in marked_pivot_bars:
                ax.scatter([raw_lx], [snapshot.major_lh_price], color="#DC2626", marker="v", s=30, edgecolors="#FFFFFF", linewidths=0.5, zorder=9)
                if not is_near_mlh:
                    ax.plot([raw_lx, min(n - 1, raw_lx + 5)], [snapshot.major_lh_price, snapshot.major_lh_price], color="#DC2626", linestyle="-.", linewidth=0.9, alpha=0.65, zorder=5)

    # NOTE: Stage 2 horizontal_key_levels intentionally NOT rendered (Stage 3 Fail-Closed & trader decision).

    # On-demand 50% & 61.8% Pullback levels (only when actively pulling back within 2.5 ATR; ultra-short 9-bar right stubs!)
    if should_plot_pb50(snapshot) and snapshot.pb_50_price is not None:
        pb50 = float(snapshot.pb_50_price)
        if y_vis_min - y_pad <= pb50 <= y_vis_max + y_pad:
            level_items.append(PriceLevelItem(price=pb50, label="50%", layer="LAYER_1B", kind="1D_PB_50", priority=2))
            origin_x_by_kind["1D_PB_50"] = _stub_x0(9)
        if snapshot.pb_618_price is not None:
            pb618 = float(snapshot.pb_618_price)
            if (
                y_vis_min - y_pad <= pb618 <= y_vis_max + y_pad
                and abs(snapshot.current_price - pb618) <= 2.5 * atr_ref
                and abs(pb618 - pb50) >= 0.45 * atr_ref
            ):
                level_items.append(PriceLevelItem(price=pb618, label="61.8%", layer="LAYER_1B", kind="1D_PB_618", priority=2))
                origin_x_by_kind["1D_PB_618"] = _stub_x0(9)

    if extra_levels:
        for idx_ex, (y_v, lbl, col, ls, x_frac) in enumerate(extra_levels):
            if "50%" in lbl and any(it.kind == "1D_PB_50" for it in level_items):
                continue
            if y_vis_min - y_pad <= y_v <= y_vis_max + y_pad:
                ex_kind = f"EXTRA_{idx_ex}"
                level_items.append(PriceLevelItem(price=y_v, label=lbl, layer="LAYER_1B", kind=ex_kind, priority=2))
                origin_x_by_kind[ex_kind] = _stub_x0(10)
                style_by_kind[ex_kind] = (col, ls, 0.90, 0.72, "#FFFFFF", False)

    merged_levels = merge_same_price_levels(
        level_items,
        atr=atr_ref,
        current_price=snapshot.current_price,
        tol_atr=0.14,
        max_layer1a=2,
        max_layer1b=4,
    )

    ray_levels: list[tuple[float, dict[str, Any]]] = []
    for lv in merged_levels:
        col, ls, lw, alp, bg, is_bold = style_by_kind.get(lv.kind, ("#475569", "--", 0.92, 0.78, "#FFFFFF", False))
        ray_levels.append(
            (
                lv.price,
                {
                    "x0": origin_x_by_kind.get(lv.kind, _stub_x0(10)),
                    "lbl": _compact_merged_en_label(lv.label),
                    "col": col,
                    "ls": ls,
                    "lw": lw,
                    "alpha": alp,
                    "bg": bg,
                    "bold": is_bold,
                },
            )
        )

    extra_ys = [item[0] for item in ray_levels] + ch_extra_ys
    y_lo_f, y_hi_f = _set_clean_ylim(ax, ltf, ema, extra_ys=extra_ys, mm_ys=drawn_mm_ys)
    min_gap = max((y_hi_f - y_lo_f) * 0.056, 1e-6)
    x_ray_end = n + 0.5
    # Compact right margin (pure short English abbreviations -> larger candlesticks!)
    x_right = n + 7.5

    for orig_y, adj_y, meta in _spread_y_positions(ray_levels, min_gap=min_gap):
        _draw_ray_with_label(
            ax,
            x_start=meta["x0"],
            x_end=x_ray_end,
            orig_y=orig_y,
            adj_y=adj_y,
            label=meta["lbl"],
            color=meta["col"],
            linestyle=meta["ls"],
            linewidth=meta["lw"],
            alpha=meta["alpha"],
            bg_face=meta["bg"],
            is_bold=meta["bold"],
            zorder=5,
        )

    ax.set_xlim(-1.2, x_right)
    _draw_current_price_tag(ax, ltf, n, x_right)
    _apply_time_xaxis(ax, ltf, snapshot.ltf_timeframe)

    # Concise left->right English PA story summary restricted to visible segments (>= 8 bars)
    if snapshot.cycle_uncertain:
        seg_story = "TBD"
    elif snapshot.segments and snapshot.cycle_segment_consistent:
        vis_segs = [
            s for s in snapshot.segments
            if (min(s.end_idx, snap_last_idx) - max(s.start_idx, snap_offset) + 1) >= 8
        ]
        if vis_segs:
            dedup_lbls: list[str] = []
            for s in vis_segs[-3:]:
                s_en = _segment_label_en(s)
                if not dedup_lbls or dedup_lbls[-1] != s_en:
                    dedup_lbls.append(s_en)
            seg_story = " → ".join(dedup_lbls)
        else:
            seg_story = _cycle_en(snapshot.ltf_market_cycle)
    else:
        seg_story = _cycle_en(snapshot.ltf_market_cycle)
    last_close = float(ltf["close"].iloc[-1])
    last_ema = float(ema[-1])
    _draw_ema_legend(ax, [(f"{snapshot.ltf_timeframe} EMA20 {last_ema:.2f}", ema_col, "-")])

    flags: list[str] = []
    sub_col = MUTED_TEXT
    sub_bold = False
    if is_active_tr_bo:
        is_up_bo = snapshot.tr_breakout_direction == "UP"
        is_conf_bo = snapshot.tr_breakout_state == "BREAKOUT_CONFIRMED"
        bo_lbl = ("BO Up" if is_conf_bo else "BO Up?") if is_up_bo else ("BO Dn" if is_conf_bo else "BO Dn?")
        flags.append(bo_lbl)
        sub_col = "#0F766E" if is_up_bo else "#BE123C"
        sub_bold = True
    if snapshot.is_barbwire:
        flags.append("BW")
    elif snapshot.is_ttr_low_space:
        flags.append("TTR")
    if snapshot.is_mag_20_gap_bar:
        flags.append("MAG")
    title_l = f"{snapshot.symbol} · {_tf_en_label(snapshot.ltf_timeframe)}  |  {last_close:.2f}  ·  {seg_story}"
    _apply_clean_style(ax, title_l, " / ".join(flags), subtitle_color=sub_col, subtitle_bold=sub_bold)


def _plot_micro_panel(
    ax: plt.Axes,
    df_ltf_ctx: pd.DataFrame,
    snapshot: BPAStructureSnapshot,
    plan: Optional[PurePASetup] = None,
    micro_bars: int = 35,
    right_note: str = "",
) -> None:
    """Chart 3/4: Clean zoomed 35-bar Daily micro chart with distinct 1D EMA20 color & borderless bar counts."""
    full_ema = compute_ema(df_ltf_ctx["close"], 20).to_numpy(dtype=float)
    n_total = len(df_ltf_ctx)
    start_idx = max(0, n_total - micro_bars)
    sub = df_ltf_ctx.iloc[start_idx:].copy().reset_index(drop=True)
    sub_ema = full_ema[start_idx:]
    m = len(sub)
    ema_col = _ema_color_for_tf(snapshot.ltf_timeframe)

    _draw_candlesticks(ax, sub)
    ax.plot(np.arange(m), sub_ema, color=ema_col, linewidth=1.55, alpha=0.92, zorder=4)
    _draw_clean_bar_counts(ax, sub, snapshot, m, max_lookback=14)

    # Optional approved trade plan overlay (Entry / SL / TP1 shaded risk-reward zones)
    right_pad = 3.2
    extra_ys: list[float] = []
    if plan and plan.has_valid_setup and plan.entry_price and plan.stop_loss and plan.take_profit_1:
        right_pad = 6.5
        x0, x1 = m - 1, m + 5.2
        extra_ys.extend([plan.entry_price, plan.stop_loss, plan.take_profit_1])
        ax.plot([x0, x1], [plan.entry_price, plan.entry_price], color=EMA_COLOR, linestyle="-", linewidth=1.1, zorder=6)
        ax.plot([x0, x1], [plan.stop_loss, plan.stop_loss], color=BEAR_FILL, linestyle="--", linewidth=1.1, zorder=6)
        ax.plot([x0, x1], [plan.take_profit_1, plan.take_profit_1], color=BULL_FILL, linestyle="--", linewidth=1.1, zorder=6)
        ax.fill_between([x0, x1], plan.entry_price, plan.take_profit_1, color=BULL_FILL, alpha=0.11, zorder=2)
        ax.fill_between([x0, x1], plan.entry_price, plan.stop_loss, color=BEAR_FILL, alpha=0.11, zorder=2)
        ax.text(x0 + 0.4, plan.entry_price, "Entry", fontsize=7.6, color="#1D4ED8", va="center", fontweight="bold", path_effects=_HALO, zorder=9)
        ax.text(x0 + 0.4, plan.stop_loss, "SL", fontsize=7.6, color="#B91C1C", va="center", fontweight="bold", path_effects=_HALO, zorder=9)
        ax.text(x0 + 0.4, plan.take_profit_1, "TP1", fontsize=7.6, color="#047857", va="center", fontweight="bold", path_effects=_HALO, zorder=9)

    _set_clean_ylim(ax, sub, sub_ema, extra_ys=extra_ys)
    x_right = m + right_pad
    ax.set_xlim(-1.0, x_right)
    _draw_current_price_tag(ax, sub, m, x_right)
    _apply_time_xaxis(ax, sub, snapshot.ltf_timeframe, show_b_sublabels=True)

    last_close = float(sub["close"].iloc[-1])
    last_ema = float(sub_ema[-1])
    _draw_ema_legend(ax, [(f"{snapshot.ltf_timeframe} EMA20 {last_ema:.2f}", ema_col, "-")])
    title_l = f"{snapshot.symbol} · {_tf_en_label(snapshot.ltf_timeframe)} Micro  |  {last_close:.2f}  ·  Last {m} Bars"
    _apply_clean_style(ax, title_l, right_note)


def render_three_scale_charts(
    df_htf: pd.DataFrame,
    df_ltf: pd.DataFrame,
    snapshot: BPAStructureSnapshot,
    output_dir: Path,
    case_id: str,
    context_bars: int = 140,
    plan: Optional[PurePASetup] = None,
) -> dict[str, Path]:
    """Render Macro, Context, Micro individual PNGs + a combined 3-panel review sheet."""
    output_dir.mkdir(parents=True, exist_ok=True)
    df_ltf_ctx = df_ltf.iloc[-context_bars:].copy().reset_index(drop=True)

    paths: dict[str, Path] = {}

    macro_path = output_dir / f"{case_id}_1_macro.png"
    fig, ax = plt.subplots(figsize=(11, 4.8), dpi=130)
    _plot_macro_panel(ax, df_htf, snapshot)
    fig.subplots_adjust(top=0.90, bottom=0.11, left=0.025, right=0.905)
    fig.savefig(macro_path, facecolor=BG_COLOR)
    plt.close(fig)
    paths["macro"] = macro_path

    context_path = output_dir / f"{case_id}_2_context.png"
    fig, ax = plt.subplots(figsize=(12, 5.2), dpi=130)
    _plot_context_panel(ax, df_ltf_ctx, snapshot)
    fig.subplots_adjust(top=0.90, bottom=0.11, left=0.025, right=0.905)
    fig.savefig(context_path, facecolor=BG_COLOR)
    plt.close(fig)
    paths["context"] = context_path

    micro_path = output_dir / f"{case_id}_3_micro.png"
    fig, ax = plt.subplots(figsize=(11, 5.0), dpi=130)
    _plot_micro_panel(ax, df_ltf_ctx, snapshot, plan=plan)
    fig.subplots_adjust(top=0.90, bottom=0.13, left=0.025, right=0.905)
    fig.savefig(micro_path, facecolor=BG_COLOR)
    plt.close(fig)
    paths["micro"] = micro_path

    combined_path = output_dir / f"{case_id}_combined_pyramid.png"
    fig = plt.figure(figsize=(16.5, 10.6), dpi=130, facecolor=BG_COLOR)
    gs = fig.add_gridspec(2, 2, height_ratios=[1.0, 1.05], hspace=0.34, wspace=0.22)
    ax_macro = fig.add_subplot(gs[0, 0])
    ax_micro = fig.add_subplot(gs[0, 1])
    ax_context = fig.add_subplot(gs[1, :])

    _plot_macro_panel(ax_macro, df_htf, snapshot)
    _plot_micro_panel(ax_micro, df_ltf_ctx, snapshot, plan=plan)
    _plot_context_panel(ax_context, df_ltf_ctx, snapshot)

    fig.suptitle(
        f"Al Brooks PA Multi-Scale — {case_id}",
        fontsize=12.5,
        fontweight="bold",
        color=TEXT_COLOR,
        y=0.985,
    )
    fig.subplots_adjust(top=0.915, bottom=0.06, left=0.03, right=0.925)
    fig.savefig(combined_path, facecolor=BG_COLOR)
    plt.close(fig)
    paths["combined"] = combined_path

    return paths


def _draw_verified_layer2_annotations(
    ax: plt.Axes,
    m: int,
    verified_annotations: Optional[list[VerifiedAnnotation]],
    atr: float,
) -> None:
    """Layer 4 defense-in-depth renderer: draws ONLY PASS + CLEAR LAYER_2_VERIFIED annotations."""
    if not verified_annotations:
        return
    pad = max(atr * 0.35, 1e-6)
    for ann in verified_annotations:
        if not (
            ann.drawable
            and ann.status == "PASS"
            and ann.grade == "CLEAR"
            and ann.layer == "LAYER_2_VERIFIED"
        ):
            continue

        pts: list[tuple[int, float]] = []
        for anc in ann.anchors:
            try:
                off = parse_bar_offset(anc.resolved_bar_id)
            except ValueError:
                continue
            loc_i = (m - 1) + off
            if 0 <= loc_i < m:
                pts.append((loc_i, float(anc.price)))
        if len(pts) < 2:
            continue

        if ann.type == "micro_double_top":
            (x1, y1), (x2, y2) = pts[0], pts[1]
            col = "#BE123C"
            ax.plot([x1, x2], [y1, y2], color=col, linestyle="-", linewidth=1.35, alpha=0.88, zorder=9)
            ax.scatter([x1, x2], [y1, y2], color=col, marker="v", s=34, zorder=10)
            ax.text(
                0.5 * (x1 + x2),
                max(y1, y2) + pad,
                "mDT",
                ha="center",
                va="bottom",
                fontsize=7.8,
                fontweight="bold",
                color=col,
                path_effects=_HALO,
                zorder=11,
            )
        elif ann.type == "micro_double_bottom":
            (x1, y1), (x2, y2) = pts[0], pts[1]
            col = "#047857"
            ax.plot([x1, x2], [y1, y2], color=col, linestyle="-", linewidth=1.35, alpha=0.88, zorder=9)
            ax.scatter([x1, x2], [y1, y2], color=col, marker="^", s=34, zorder=10)
            ax.text(
                0.5 * (x1 + x2),
                min(y1, y2) - pad,
                "mDB",
                ha="center",
                va="top",
                fontsize=7.8,
                fontweight="bold",
                color=col,
                path_effects=_HALO,
                zorder=11,
            )
        elif ann.type == "trendline":
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            is_validated = ann.sub_classification == "validated_trendline"
            col = "#4F46E5" if is_validated else "#7C3AED"
            ls = "-" if is_validated else "--"
            lw = 1.45 if is_validated else 1.1
            slope = (ys[-1] - ys[0]) / max(xs[-1] - xs[0], 1e-9)
            x_end = min(m - 1, xs[-1] + 5)
            y_end = ys[0] + slope * (x_end - xs[0])
            ax.plot([xs[0], x_end], [ys[0], y_end], color=col, linestyle=ls, linewidth=lw, alpha=0.85, zorder=9)
            ax.scatter(xs, ys, color=col, marker="o", s=20, zorder=10)
            lbl = "TL" if is_validated else "TL?"
            va = "top" if ann.anchors[0].field == "low" else "bottom"
            y_lbl = y_end - pad * 0.55 if va == "top" else y_end + pad * 0.55
            ax.text(
                x_end,
                y_lbl,
                lbl,
                ha="right",
                va=va,
                fontsize=7.5,
                fontweight="bold" if is_validated else "normal",
                color=col,
                path_effects=_HALO,
                zorder=11,
            )


def _find_session_start_indices(sub: pd.DataFrame) -> tuple[int, int]:
    """Return `(today_start_idx, prior_day_start_idx)` within visible intraday window `sub`."""
    m = len(sub)
    ny_ts = _extract_ny_timestamps(sub)
    if ny_ts is None or m < 3:
        return max(0, m - 7), max(0, m - 14)
    dates = [t.date() for t in ny_ts]
    cur_d = dates[-1]
    today_start = m - 1
    while today_start > 0 and dates[today_start - 1] == cur_d:
        today_start -= 1
    prior_start = max(0, today_start - 1)
    if today_start > 0:
        prior_d = dates[today_start - 1]
        while prior_start > 0 and dates[prior_start - 1] == prior_d:
            prior_start -= 1
    return today_start, prior_start


def _plot_1h_drilldown_panel(
    ax: plt.Axes,
    df_1h: pd.DataFrame,
    snapshot_1h: BPAStructureSnapshot,
    htf_anchors: Optional[HTFAnchors] = None,
    plan: Optional[PurePASetup] = None,
    bars_to_show: int = 68,
    objective_facts: Optional[ObjectiveFactsBundle] = None,
    verified_annotations: Optional[list[VerifiedAnnotation]] = None,
    df_1d: Optional[pd.DataFrame] = None,
) -> None:
    """Chart 4/4: Trader-grade 1H drilldown with distinct 1H (blue) + 1D (orange) EMA20, visible 1H channels & facts."""
    full_ema = compute_ema(df_1h["close"], 20).to_numpy(dtype=float)
    n_total = len(df_1h)
    start_idx = max(0, n_total - bars_to_show)
    sub = df_1h.iloc[start_idx:].copy().reset_index(drop=True)
    sub_ema = full_ema[start_idx:]
    m = len(sub)

    _draw_session_day_dividers(ax, sub)
    _draw_candlesticks(ax, sub)
    ax.plot(np.arange(m), sub_ema, color=EMA_1H_COLOR, linewidth=1.50, alpha=0.92, zorder=4)

    y_min_vis = float(sub["low"].min())
    y_max_vis = float(sub["high"].max())
    y_span = max(y_max_vis - y_min_vis, 1e-6)
    y_pad = max(y_span * 0.22, snapshot_1h.atr_20_ltf * 1.8, 1e-6)
    today_start, prior_start = _find_session_start_indices(sub)

    # Distinct-color causal 1D EMA20 (Vibrant Orange) overlaid on 1H bars (zero look-ahead)
    d1_ema_fallback: Optional[float] = None
    if htf_anchors is not None:
        for anc in htf_anchors.anchor_lines:
            if anc.kind == "1D_EMA20":
                d1_ema_fallback = float(anc.price)
                break
    if d1_ema_fallback is None and snapshot_1h.ema20_htf is not None:
        d1_ema_fallback = float(snapshot_1h.ema20_htf)
    d1_ema_on_1h = _align_causal_htf_ema(sub, df_1d, fallback_value=d1_ema_fallback)
    d1_ema_drawn = False
    d1_ema_last_val: Optional[float] = d1_ema_fallback
    d1_ema_extra_ys: list[float] = []
    if d1_ema_on_1h is not None:
        finite_vals = d1_ema_on_1h[np.isfinite(d1_ema_on_1h)]
        if len(finite_vals) > 0:
            d1_ema_last_val = float(finite_vals[-1])
            in_band = finite_vals[(finite_vals >= y_min_vis - y_pad) & (finite_vals <= y_max_vis + y_pad)]
            if len(in_band) > 0:
                ax.plot(np.arange(m), d1_ema_on_1h, color=EMA_1D_COLOR, linewidth=1.50, linestyle="-", alpha=0.88, zorder=4)
                d1_ema_drawn = True
                d1_ema_extra_ys.extend([float(np.min(in_band)), float(np.max(in_band))])

    # Draw visible 1H Bull/Bear channel segments (respecting snapshot_1h.cycle_uncertain)
    snap_last_1h = snapshot_1h.active_channel.end_idx if snapshot_1h.active_channel is not None else (n_total - 1)
    snap_offset_1h = snap_last_1h - (m - 1)
    snap_df_start_1h = max(0, n_total - (snap_last_1h + 1))
    df_1h_snap = df_1h.iloc[snap_df_start_1h:].copy().reset_index(drop=True)
    _, ch_1h_extra_ys = _draw_segment_channels(ax, df_1h_snap, snapshot_1h, snap_offset_1h, m)

    # Subtle 1H TTR / Barbwire zone if inside visible window
    if snapshot_1h.ttr_box is not None:
        tb_s, tb_e, tb_lo, tb_hi = snapshot_1h.ttr_box
        snap_len = min(140, n_total)
        snap_base = n_total - snap_len
        loc_s = max(0, (snap_base + tb_s) - start_idx)
        loc_e = min(m - 1, (snap_base + tb_e) - start_idx)
        if loc_e > loc_s:
            ax.add_patch(
                mpatches.Rectangle(
                    (loc_s - 0.4, tb_lo),
                    (loc_e - loc_s) + 0.8,
                    max(tb_hi - tb_lo, 1e-6),
                    facecolor="#CBD5E1",
                    edgecolor="#64748B",
                    hatch="///",
                    linewidth=0.7,
                    alpha=0.18,
                    zorder=2,
                )
            )

    # Assemble clean ray-style levels: Layer 1A Facts (starts at origin!) vs Layer 1B Candidates (right-zone ray)
    level_items: list[PriceLevelItem] = []
    origin_x_by_kind: dict[str, float] = {}

    if objective_facts is not None:
        if objective_facts.pdh is not None and (y_min_vis - y_pad <= objective_facts.pdh <= y_max_vis + y_pad):
            level_items.append(
                PriceLevelItem(price=objective_facts.pdh, label="PDH", layer="LAYER_1A", kind="FACT_PDH", priority=1)
            )
            origin_x_by_kind["FACT_PDH"] = max(prior_start, m - 18)
        if objective_facts.pdl is not None and (y_min_vis - y_pad <= objective_facts.pdl <= y_max_vis + y_pad):
            level_items.append(
                PriceLevelItem(price=objective_facts.pdl, label="PDL", layer="LAYER_1A", kind="FACT_PDL", priority=1)
            )
            origin_x_by_kind["FACT_PDL"] = max(prior_start, m - 18)

        # Today's Opening Range: ONLY drawn from today's open -> right edge (never across past days!)
        or_fact = objective_facts.opening_range
        if or_fact.applicable and or_fact.high is not None and or_fact.low is not None:
            or_x0 = today_start
            if or_fact.bar_ids:
                try:
                    or_x0 = max(0, (m - 1) + parse_bar_offset(or_fact.bar_ids[0]))
                except ValueError:
                    or_x0 = today_start
            if y_min_vis - y_pad <= or_fact.high <= y_max_vis + y_pad and y_min_vis - y_pad <= or_fact.low <= y_max_vis + y_pad:
                ax.add_patch(
                    mpatches.Rectangle(
                        (or_x0 - 0.35, or_fact.low),
                        (m - 1 - or_x0) + 1.0,
                        max(or_fact.high - or_fact.low, 1e-6),
                        facecolor="#0D9488",
                        edgecolor="none",
                        alpha=0.055,
                        zorder=1,
                    )
                )
            if y_min_vis - y_pad <= or_fact.high <= y_max_vis + y_pad:
                level_items.append(
                    PriceLevelItem(price=or_fact.high, label="ORH", layer="LAYER_1A", kind="FACT_OR_HIGH", priority=2)
                )
                origin_x_by_kind["FACT_OR_HIGH"] = or_x0
            if y_min_vis - y_pad <= or_fact.low <= y_max_vis + y_pad:
                level_items.append(
                    PriceLevelItem(price=or_fact.low, label="ORL", layer="LAYER_1A", kind="FACT_OR_LOW", priority=2)
                )
                origin_x_by_kind["FACT_OR_LOW"] = or_x0

        # Active unfilled/partially-filled 1H gaps: PURE translucent shaded rectangles ONLY (NO horizontal lines!)
        unfilled = objective_facts.active_unfilled_gaps()
        for g in unfilled:
            if not (y_min_vis - y_pad <= g.edge_high and g.edge_low <= y_max_vis + y_pad):
                continue
            if (g.edge_high - g.edge_low) < max(0.08 * max(float(snapshot_1h.atr_20_ltf), 1e-6), 1e-6):
                continue
            try:
                gx0 = (m - 1) + parse_bar_offset(g.bar_id)
            except ValueError:
                continue
            if not (0 <= gx0 < m):
                continue
            x_left = max(0.0, float(gx0) - 0.55)
            x_right = min(float(m - 1) + 0.45, float(gx0) + 1.25)
            _draw_gap_zone_box(
                ax,
                x_left=x_left,
                x_right=x_right,
                edge_low=float(g.edge_low),
                edge_high=float(g.edge_high),
                direction=g.direction,
                status=g.status,
            )

    # Layer 1B 1D anchors (short right-zone stubs; pure English abbreviations, NO price numbers!)
    anchors: list[AnchorLine] = (htf_anchors.anchor_lines if htf_anchors else [])[:4]
    for anc in anchors:
        if d1_ema_drawn and anc.kind == "1D_EMA20":
            continue
        if y_min_vis - y_pad <= anc.price <= y_max_vis + y_pad:
            level_items.append(
                PriceLevelItem(
                    price=anc.price,
                    label=_anchor_label_en(anc),
                    layer="LAYER_1B",
                    kind=anc.kind,
                    priority=anc.priority,
                )
            )

    merged_levels = merge_same_price_levels(
        level_items,
        atr=snapshot_1h.atr_20_ltf,
        current_price=snapshot_1h.current_price,
        tol_atr=0.14,
        max_layer1a=3,
        max_layer1b=2 if objective_facts is not None else 3,
    )

    color_map = {
        "FACT_PDH": "#334155",
        "FACT_PDL": "#334155",
        "FACT_PDC": "#64748B",
        "FACT_OR_HIGH": "#0F766E",
        "FACT_OR_LOW": "#0F766E",
        "FACT_GAP": "#E11D48",
        "1D_EMA20": EMA_1D_COLOR,
        "1D_TR_HIGH": "#64748B",
        "1D_TR_LOW": "#64748B",
        "1D_TR_MID": "#B45309",
        "1D_BO_POINT": "#0D9488",
        "1D_MM_TARGET": "#0284C7",
        "1D_GAP_EDGE": "#D97706",
        "1D_MAJOR_HL": "#059669",
        "1D_MAJOR_LH": "#DC2626",
    }

    extra_ys = [lv.price for lv in merged_levels] + d1_ema_extra_ys + ch_1h_extra_ys
    y_lo_f, y_hi_f = _set_clean_ylim(ax, sub, sub_ema, extra_ys=extra_ys)
    min_gap = max((y_hi_f - y_lo_f) * 0.058, 1e-6)
    x_ray_end = m + 0.4
    x_right = m + 8.5

    visible_items: list[tuple[float, PriceLevelItem]] = [(lv.price, lv) for lv in merged_levels]
    for orig_y, adj_y, lv in _spread_y_positions(visible_items, min_gap=min_gap):
        col = color_map.get(lv.kind, HTF_ANCHOR_COLOR)
        is_fact = lv.layer == "LAYER_1A"
        x_start = origin_x_by_kind.get(lv.kind, max(0, m - 10))
        if is_fact:
            ls = "-" if lv.kind in ("FACT_PDH", "FACT_PDL") else "--"
            lw = 1.0 if lv.priority == 1 else 0.90
            alpha = 0.84
            bg_face = "#FFFBEB" if lv.kind == "FACT_GAP" else ("#F0FDFA" if lv.kind.startswith("FACT_OR") else "#F8FAFC")
        else:
            ls = "--"
            lw = 0.85
            alpha = 0.65
            bg_face = "#FFFFFF"
        _draw_ray_with_label(
            ax,
            x_start=x_start,
            x_end=x_ray_end,
            orig_y=orig_y,
            adj_y=adj_y,
            label=_compact_merged_en_label(lv.label),
            color=col,
            linestyle=ls,
            linewidth=lw,
            alpha=alpha,
            bg_face=bg_face,
            is_bold=is_fact and lv.priority == 1,
            zorder=6 if is_fact else 5,
        )

    # Clean borderless bar counts on the last 12 bars
    _draw_clean_bar_counts(ax, sub, snapshot_1h, m, max_lookback=12)

    # Layer 2 Verified Annotations (drawn ONLY when PASS + CLEAR + drawable)
    _draw_verified_layer2_annotations(ax, m, verified_annotations, snapshot_1h.atr_20_ltf)

    if plan and plan.has_valid_setup:
        entry_ref = plan.effective_entry_ref()
        if entry_ref and plan.stop_loss and plan.take_profit_1:
            ax.plot([m - 3, x_ray_end], [entry_ref, entry_ref], color=EMA_COLOR, linestyle="-", linewidth=1.1, zorder=7)
            ax.plot([m - 3, x_ray_end], [plan.stop_loss, plan.stop_loss], color=BEAR_FILL, linestyle="--", linewidth=1.1, zorder=7)
            ax.plot([m - 3, x_ray_end], [plan.take_profit_1, plan.take_profit_1], color=BULL_FILL, linestyle="--", linewidth=1.1, zorder=7)

    ax.set_xlim(-1.0, x_right)
    _draw_current_price_tag(ax, sub, m, x_right)
    _apply_time_xaxis(ax, sub, "1H", show_b_sublabels=True)

    # Color-coded top-left EMA legend strip (1H Royal Blue vs 1D Vibrant Orange)
    last_close = float(sub["close"].iloc[-1])
    last_ema = float(sub_ema[-1])
    ema_entries: list[tuple[str, str, str]] = [(f"1H EMA20 {last_ema:.2f}", EMA_1H_COLOR, "-")]
    if d1_ema_last_val is not None:
        ema_entries.append((f"1D EMA20 {d1_ema_last_val:.2f}", EMA_1D_COLOR, "-"))
    _draw_ema_legend(ax, ema_entries)

    # Crisp institutional header (pure English PA abbreviations!)
    d1_str = f"1D {_cycle_en(htf_anchors.htf_1d_cycle)} → " if htf_anchors else ""
    h1_lbl = "TBD" if snapshot_1h.cycle_uncertain else _cycle_en(snapshot_1h.ltf_market_cycle)
    title_l = f"{snapshot_1h.symbol} · 1H  |  {last_close:.2f}  ·  {d1_str}1H {h1_lbl}"

    right_bits: list[str] = []
    is_roll_warn = False
    if objective_facts is not None:
        if objective_facts.adr_20 is not None and objective_facts.today_range_pct_of_adr is not None:
            right_bits.append(f"ADR {objective_facts.today_range_pct_of_adr * 100:.0f}%")
        if objective_facts.is_cme_roll_window:
            right_bits.append("CME Roll")
            is_roll_warn = True
    _apply_clean_style(
        ax,
        title_l,
        "  ·  ".join(right_bits),
        subtitle_color="#B45309" if is_roll_warn else MUTED_TEXT,
        subtitle_bold=is_roll_warn,
    )


def render_four_scale_charts(
    df_1w: pd.DataFrame,
    df_1d: pd.DataFrame,
    df_1h: pd.DataFrame,
    snapshot_1d: BPAStructureSnapshot,
    snapshot_1h: BPAStructureSnapshot,
    output_dir: Path,
    case_id: str,
    htf_anchors: Optional[HTFAnchors] = None,
    plan: Optional[PurePASetup] = None,
    objective_facts: Optional[ObjectiveFactsBundle] = None,
    verified_annotations: Optional[list[VerifiedAnnotation]] = None,
) -> dict[str, Path]:
    """DD-F03 F03-P09: Render 4-scale US equity charts (UI-IMG-01..04) at 150 DPI with size verification."""
    output_dir.mkdir(parents=True, exist_ok=True)
    df_1d_ctx = df_1d.iloc[-140:].copy().reset_index(drop=True)
    created: list[Path] = []

    try:
        # UI-IMG-01: 01_1w_macro.png (1400 x 620 @ 150 DPI)
        p_1w = output_dir / f"{case_id}_01_1w_macro.png"
        fig, ax = plt.subplots(figsize=(1400 / 150, 620 / 150), dpi=150)
        bench_note = ""
        if htf_anchors is not None:
            bc = htf_anchors.benchmark_context
            vix_s = f" · VIX {bc.vix_close:.1f}" if bc.vix_close is not None else ""
            bench_note = f"SPY {_cycle_en(bc.spy_cycle)} / QQQ {_cycle_en(bc.qqq_cycle)}{vix_s}"
        _plot_macro_panel(ax, df_1w, snapshot_1d, benchmark_note=bench_note)
        fig.subplots_adjust(top=0.90, bottom=0.10, left=0.02, right=0.915)
        fig.savefig(p_1w, facecolor=BG_COLOR)
        plt.close(fig)
        created.append(p_1w)

        # UI-IMG-02: 02_1d_context.png (1500 x 700 @ 150 DPI)
        p_1d_ctx = output_dir / f"{case_id}_02_1d_context.png"
        fig, ax = plt.subplots(figsize=(1500 / 150, 700 / 150), dpi=150)
        _plot_context_panel(ax, df_1d_ctx, snapshot_1d, show_bars=100)
        fig.subplots_adjust(top=0.90, bottom=0.10, left=0.02, right=0.915)
        fig.savefig(p_1d_ctx, facecolor=BG_COLOR)
        plt.close(fig)
        created.append(p_1d_ctx)

        # UI-IMG-03: 03_1d_micro.png (1400 x 640 @ 150 DPI)
        p_1d_mic = output_dir / f"{case_id}_03_1d_micro.png"
        fig, ax = plt.subplots(figsize=(1400 / 150, 640 / 150), dpi=150)
        earn_note = ""
        if (not snapshot_1d.is_etf) and snapshot_1d.days_to_earnings is not None:
            earn_note = f"Earn T{snapshot_1d.days_to_earnings:+d}d"
        _plot_micro_panel(ax, df_1d_ctx, snapshot_1d, micro_bars=35, right_note=earn_note)
        fig.subplots_adjust(top=0.90, bottom=0.125, left=0.02, right=0.915)
        fig.savefig(p_1d_mic, facecolor=BG_COLOR)
        plt.close(fig)
        created.append(p_1d_mic)

        # UI-IMG-04: 04_1h_drilldown.png (1600 x 760 @ 150 DPI)
        p_1h = output_dir / f"{case_id}_04_1h_drilldown.png"
        fig, ax = plt.subplots(figsize=(1600 / 150, 760 / 150), dpi=150)
        _plot_1h_drilldown_panel(
            ax,
            df_1h,
            snapshot_1h,
            htf_anchors=htf_anchors,
            plan=plan,
            objective_facts=objective_facts,
            verified_annotations=verified_annotations,
            df_1d=df_1d,
        )
        fig.subplots_adjust(top=0.905, bottom=0.12, left=0.02, right=0.918)
        fig.savefig(p_1h, facecolor=BG_COLOR)
        plt.close(fig)
        created.append(p_1h)

        # DD-F03 F03-P09 integrity check (> 10,240 bytes each)
        for path in created:
            if not path.exists() or path.stat().st_size <= 10_240:
                raise RuntimeError(f"Rendered chart failed size check: {path}")

        return {
            "1w_macro": p_1w,
            "1d_ctx": p_1d_ctx,
            "1d_micro": p_1d_mic,
            "1h_drill": p_1h,
        }
    except Exception as exc:
        for path in created:
            try:
                if path.exists():
                    path.unlink()
            except OSError:
                pass
        raise RuntimeError(f"[ERR-F03-005] 4-scale chart rendering failed: {exc}") from exc


def render_1h_verified_drilldown_chart(
    df_1h: pd.DataFrame,
    snapshot_1h: BPAStructureSnapshot,
    output_path: Path,
    *,
    htf_anchors: Optional[HTFAnchors] = None,
    plan: Optional[PurePASetup] = None,
    objective_facts: Optional[ObjectiveFactsBundle] = None,
    verified_annotations: Optional[list[VerifiedAnnotation]] = None,
) -> Path:
    """Fast re-render of ONLY the 1H drilldown PNG overlaid with Layer-1A + 1B + Layer-2 Verified."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fig, ax = plt.subplots(figsize=(1600 / 150, 760 / 150), dpi=150)
    try:
        _plot_1h_drilldown_panel(
            ax,
            df_1h,
            snapshot_1h,
            htf_anchors=htf_anchors,
            plan=plan,
            objective_facts=objective_facts,
            verified_annotations=verified_annotations,
        )
        fig.subplots_adjust(top=0.905, bottom=0.12, left=0.02, right=0.918)
        fig.savefig(output_path, facecolor=BG_COLOR)
    finally:
        plt.close(fig)
    if not output_path.exists() or output_path.stat().st_size <= 10_240:
        raise RuntimeError(f"Verified 1H chart failed size check: {output_path}")
    return output_path


# ==============================================================================
# Clean Vision Input for V3.1 Pass-1 Detective (Zero Pre-Drawn Bias)
# ==============================================================================


def _plot_clean_bare_panel(
    ax: plt.Axes,
    df: pd.DataFrame,
    title: str,
    bars_to_show: int = 80,
    swing_points: Optional[list[tuple[int, float]]] = None,
) -> None:
    """Render an unbiased clean chart (bare candlesticks + EMA20 + uniform B-k ticks)."""
    full_ema = compute_ema(df["close"], 20).to_numpy(dtype=float)
    n_total = len(df)
    start_idx = max(0, n_total - bars_to_show)
    sub = df.iloc[start_idx:].copy().reset_index(drop=True)
    sub_ema = full_ema[start_idx:]
    m = len(sub)

    _draw_candlesticks(ax, sub)
    ax.plot(np.arange(m), sub_ema, color=EMA_COLOR, linewidth=1.35, alpha=0.88, zorder=4)

    if swing_points:
        sx = [pt[0] for pt in swing_points if 0 <= pt[0] < m]
        sy = [pt[1] for pt in swing_points if 0 <= pt[0] < m]
        if sx:
            ax.scatter(sx, sy, s=14, color="#64748B", alpha=0.45, zorder=5)

    step = 10 if m >= 60 else 5
    x_ticks: list[int] = []
    x_labels: list[str] = []
    for loc_i in range(m):
        offset = (m - 1) - loc_i
        if offset == 0 or offset == 5 or (offset % step == 0):
            x_ticks.append(loc_i)
            x_labels.append("B0" if offset == 0 else f"B-{offset}")
    ax.set_xticks(x_ticks)
    ax.set_xticklabels(x_labels, fontsize=8, color=MUTED_TEXT)
    _set_clean_ylim(ax, sub, sub_ema)
    ax.set_xlim(-1.2, m + 2.5)
    _apply_clean_style(ax, title, f"EMA20 {float(sub_ema[-1]):.2f}")


def render_clean_vision_charts(
    df_1w: pd.DataFrame,
    df_1d: pd.DataFrame,
    df_1h: pd.DataFrame,
    snapshot_1d: BPAStructureSnapshot,
    snapshot_1h: BPAStructureSnapshot,
    output_dir: Path,
    case_id: str,
) -> dict[str, Path]:
    """Render unbiased clean 4-scale PNGs for LLM vision analysis (no pre-drawn channels/50% clutter)."""
    output_dir.mkdir(parents=True, exist_ok=True)
    paths: dict[str, Path] = {}

    p_1w = output_dir / f"{case_id}_clean_1w.png"
    fig, ax = plt.subplots(figsize=(1400 / 150, 620 / 150), dpi=150)
    _plot_clean_bare_panel(ax, df_1w, f"{snapshot_1d.symbol} · 1W Bare", bars_to_show=100)
    fig.subplots_adjust(top=0.90, bottom=0.10, left=0.02, right=0.92)
    fig.savefig(p_1w, facecolor=BG_COLOR)
    plt.close(fig)
    paths["1w_macro"] = p_1w

    p_1d = output_dir / f"{case_id}_clean_1d.png"
    df_1d_ctx = df_1d.iloc[-140:].copy().reset_index(drop=True)
    sw_1d = [(s.bar_idx - max(0, len(df_1d_ctx) - 100), s.price) for s in snapshot_1d.meso_swings]
    fig, ax = plt.subplots(figsize=(1500 / 150, 700 / 150), dpi=150)
    _plot_clean_bare_panel(ax, df_1d_ctx, f"{snapshot_1d.symbol} · 1D Bare (B-k)", bars_to_show=100, swing_points=sw_1d)
    fig.subplots_adjust(top=0.90, bottom=0.10, left=0.02, right=0.92)
    fig.savefig(p_1d, facecolor=BG_COLOR)
    plt.close(fig)
    paths["1d_ctx"] = p_1d

    p_1h = output_dir / f"{case_id}_clean_1h.png"
    df_1h_ctx = df_1h.iloc[-140:].copy().reset_index(drop=True)
    sw_1h = [(s.bar_idx - max(0, len(df_1h_ctx) - 80), s.price) for s in snapshot_1h.meso_swings]
    fig, ax = plt.subplots(figsize=(1600 / 150, 760 / 150), dpi=150)
    _plot_clean_bare_panel(ax, df_1h_ctx, f"{snapshot_1h.symbol} · 1H Bare (B-k)", bars_to_show=80, swing_points=sw_1h)
    fig.subplots_adjust(top=0.90, bottom=0.10, left=0.02, right=0.92)
    fig.savefig(p_1h, facecolor=BG_COLOR)
    plt.close(fig)
    paths["1h_drill"] = p_1h

    return paths


def render_invalidation_chart(
    df: pd.DataFrame,
    symbol: str,
    direction: str,
    timeframe: str,
    initial_invalidation_level: float,
    current_major_swing_level: float,
    inv_rule_id: str,
    severity: str,
    highlight_indices: list[int],
    output_path: Path,
    window_bars: int = 60,
) -> Path:
    """Render UI-IMG-05 (1400 x 680 px @ 150 DPI) post-entry invalidation alert chart (DD-F08 F08-P09)."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    n_total = len(df)
    start_idx = max(0, n_total - window_bars)
    sub = df.iloc[start_idx:].copy().reset_index(drop=True)
    full_ema = compute_ema(df["close"], 20).to_numpy(dtype=float)
    sub_ema = full_ema[start_idx:]
    m = len(sub)

    fig, ax = plt.subplots(figsize=(1400 / 150, 680 / 150), dpi=150)
    _draw_candlesticks(ax, sub)
    ax.plot(np.arange(m), sub_ema, color=EMA_COLOR, linewidth=1.4, alpha=0.90, zorder=4)

    swing_tag = "MHL" if direction.upper() == "LONG" else "MLH"
    x_ray_end = m + 0.4
    x_right = m + 7.5
    y_lo_f, y_hi_f = _set_clean_ylim(
        ax, sub, sub_ema, extra_ys=[initial_invalidation_level, current_major_swing_level]
    )
    min_gap = max((y_hi_f - y_lo_f) * 0.06, 1e-6)
    inv_items = [
        (initial_invalidation_level, ("Init SL", "#BE123C", "-", "#FFF1F2", True)),
        (current_major_swing_level, (swing_tag, "#EA580C", "--", "#FFF7ED", False)),
    ]
    for orig_y, adj_y, (lbl, col, ls, bg, bold) in _spread_y_positions(inv_items, min_gap=min_gap):
        _draw_ray_with_label(
            ax,
            x_start=max(0, int(m * 0.55)),
            x_end=x_ray_end,
            orig_y=orig_y,
            adj_y=adj_y,
            label=lbl,
            color=col,
            linestyle=ls,
            linewidth=1.3 if bold else 1.1,
            alpha=0.90,
            bg_face=bg,
            is_bold=bold,
            zorder=6,
        )

    marker_color = "#DC2626" if severity.upper() == "RED" else "#EA580C"
    price_span = max(float(sub["high"].max() - sub["low"].min()), 1e-6)
    pad = price_span * 0.05
    for abs_idx in highlight_indices or [n_total - 1]:
        local_i = abs_idx - start_idx
        if 0 <= local_i < m:
            is_long = direction.upper() == "LONG"
            y_mark = float(sub["high"].iloc[local_i]) + pad if is_long else float(sub["low"].iloc[local_i]) - pad
            marker = "v" if is_long else "^"
            ax.scatter([local_i], [y_mark], color=marker_color, marker=marker, s=90, zorder=9)

    ax.set_xlim(-1.0, x_right)
    _draw_current_price_tag(ax, sub, m, x_right)
    _apply_time_xaxis(ax, sub, timeframe)
    sev_col = "#DC2626" if severity.upper() == "RED" else "#EA580C"
    _apply_clean_style(
        ax,
        f"{symbol} · INV Alert ({timeframe} {direction})",
        f"{severity} · {inv_rule_id}",
        subtitle_color=sev_col,
        subtitle_bold=True,
    )
    fig.subplots_adjust(top=0.90, bottom=0.11, left=0.02, right=0.915)
    fig.savefig(output_path, facecolor=BG_COLOR)
    plt.close(fig)
    return output_path
