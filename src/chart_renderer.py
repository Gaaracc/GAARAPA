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

from src.bpa_engine import compute_atr, compute_core_tr_bounds, compute_ema, fit_channel_window
from src.chart_protocol import VerifiedAnnotation, parse_bar_offset
from src.objective_facts import ObjectiveFactsBundle, PriceLevelItem, merge_same_price_levels
from src.schemas import (
    MM_BASIS_GAP_BREAKOUT,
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
GAP_COLOR = "#D97706"
TEXT_COLOR = "#131722"
MUTED_TEXT = "#64748B"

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

_HALO = [pe.withStroke(linewidth=2.6, foreground="#FFFFFF")]


def _cycle_cn(code: str) -> str:
    return _CYCLE_ZH.get(code, code)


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


def _set_clean_ylim(ax: plt.Axes, df: pd.DataFrame, ema: np.ndarray, extra_ys: Optional[list[float]] = None) -> tuple[float, float]:
    """Set generous vertical breathing room (10% top & bottom) so candles never clip."""
    y_lo = float(min(df["low"].min(), float(np.nanmin(ema))))
    y_hi = float(max(df["high"].max(), float(np.nanmax(ema))))
    if extra_ys:
        base_span = max(y_hi - y_lo, 1e-6)
        for y in extra_ys:
            if y_lo - base_span * 0.22 <= y <= y_hi + base_span * 0.22:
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
                seg.label_zh,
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
                _cycle_cn(snapshot.ltf_market_cycle),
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
) -> list[float]:
    """Draw independent, nestable overlays (Contracting/Expanding Triangles, Nested Core TRs, Dashed Tentative Lines).

    Unconfirmed structures (`confirmed=False`) ALWAYS draw with dashed trendlines (`--`) so traders see developing
    geometry clearly without mistaking it for confirmed breakout/trend structure.
    """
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

            # Fill strictly over the shared span where both rails coexist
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
                ov.label_zh,
                fontsize=7.1,
                fontweight="bold",
                color=line_col,
                ha="center",
                va="bottom",
                bbox=dict(boxstyle="round,pad=0.18", facecolor=pill_bg, edgecolor=line_col, linewidth=0.55, alpha=0.90),
                zorder=7,
            )
            extra_ys.extend([u_y0, u_y1, l_y0, l_y1])

        elif ov.kind == "TRADING_RANGE":
            tr_lo = min(yl0, yl1)
            tr_hi = max(yu0, yu1)
            tr_h = max(tr_hi - tr_lo, 1e-6)
            tr_w = (x1_loc - x0_loc) + 0.8
            # Subtle independent nested TR frame (never erases nested/preceding channels!)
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
            # If this nested TR reaches the active right edge and main TR didn't draw mid-band, show soft 38%-62% band
            is_active_right = vis_e >= (snap_offset + n_vis - 2)
            if is_active_right and not main_tr_drawn:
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
                    "区间中部禁追带 (38%–62%)",
                    fontsize=6.8,
                    color="#92400E",
                    alpha=0.85,
                    va="bottom",
                    ha="left",
                    bbox=dict(boxstyle="round,pad=0.16", facecolor="#FEF3C7", edgecolor="none", alpha=0.70),
                    zorder=6,
                )
            ax.text(
                0.5 * (x0_loc + x1_loc),
                tr_hi,
                ov.label_zh,
                fontsize=7.0,
                fontweight="bold",
                color="#334155",
                ha="center",
                va="bottom",
                bbox=dict(boxstyle="round,pad=0.18", facecolor="#F8FAFC", edgecolor="#64748B", linewidth=0.55, alpha=0.90),
                zorder=7,
            )
            extra_ys.extend([tr_hi, tr_lo])

        elif ov.kind == "SWING_TRENDLINE":
            # Single-rail swing-validated trendline (UPPER resistance or LOWER support; dashed if unbroken, solid if broken)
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
                ov.label_zh,
                fontsize=7.0,
                fontweight="bold",
                color=tl_col,
                ha="center",
                va="bottom" if is_upper_rail else "top",
                bbox=dict(boxstyle="round,pad=0.18", facecolor=tl_bg, edgecolor=tl_col, linestyle=tl_ls, linewidth=0.55, alpha=0.90),
                zorder=7,
            )
            extra_ys.extend([ry0, ry1])

        elif ov.kind == "CANDIDATE_TRENDLINE":
            # Dashed tentative trendlines for UNCERTAIN active structure (never solid, never heavy fill)
            line_col = "#64748B"
            ax.plot([x0_loc, x1_loc], [yu0, yu1], color=line_col, linestyle="--", linewidth=1.15, alpha=0.78, zorder=5)
            ax.plot([x0_loc, x1_loc], [yl0, yl1], color=line_col, linestyle="--", linewidth=1.15, alpha=0.78, zorder=5)
            ax.text(
                0.5 * (x0_loc + x1_loc),
                0.5 * (yu0 + yu1),
                ov.label_zh,
                fontsize=6.9,
                fontweight="bold",
                color="#475569",
                ha="center",
                va="bottom",
                bbox=dict(boxstyle="round,pad=0.18", facecolor="#F8FAFC", edgecolor="#94A3B8", linestyle="--", linewidth=0.55, alpha=0.86),
                zorder=7,
            )
            extra_ys.extend([yu0, yu1, yl0, yl1])

    return extra_ys


def _tf_cn_label(timeframe: str) -> str:
    """Return accurate Chinese timeframe label (never prepend 日线 onto 1H charts)."""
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
    title_l = f"{snapshot.symbol} · {_tf_cn_label(snapshot.htf_timeframe)}  |  {last_close:.2f}  ·  {_cycle_cn(snapshot.htf_market_cycle)}"
    _apply_clean_style(ax, title_l, benchmark_note)


def _plot_context_panel(
    ax: plt.Axes,
    df_ltf_ctx: pd.DataFrame,
    snapshot: BPAStructureSnapshot,
    *,
    show_bars: int = 100,
    extra_levels: Optional[list[tuple[float, str, str, str, float]]] = None,
) -> None:
    """Chart 2/4: Clean Daily / Context chart with distinct 1D EMA20 color, visible segment channels & TR box."""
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
    # Alignment slice matching snapshot indices [0..snap_last_idx]
    snap_df_start = max(0, n_total - (snap_last_idx + 1))
    df_snap = df_ltf_ctx.iloc[snap_df_start:].copy().reset_index(drop=True)

    def _to_local_x(bar_idx: Optional[int], default_x: int) -> int:
        if bar_idx is None:
            return max(0, min(default_x, max(0, n - 2)))
        lx = int(bar_idx) - snap_offset
        if lx < 0:
            return 0  # Confirmed before left edge of visible window -> legitimately spans from x=0
        return min(lx, max(0, n - 2))

    _draw_candlesticks(ax, ltf)
    ax.plot(np.arange(n), ema, color=ema_col, linewidth=1.55, alpha=0.92, zorder=4)

    y_vis_min = float(ltf["low"].min())
    y_vis_max = float(ltf["high"].max())
    y_span = max(y_vis_max - y_vis_min, 1e-6)
    atr_ref = max(float(snapshot.atr_20_ltf), 1e-6)
    y_pad = max(y_span * 0.16, atr_ref * 2.2)

    # Draw ALL visible Bull/Bear channel segments (left/mid/right) with distinct Teal/Rose parallel lines + pill labels
    drew_active_ch, ch_extra_ys = _draw_segment_channels(ax, df_snap, snapshot, snap_offset, n)

    # Also draw visible PRIOR Trading Range segment boxes using Core TR bounds (trims launch bars & tolerates isolated spikes)
    atr_snap_full = compute_atr(df_snap, 20)
    pre_tr_overlays = [ov for ov in snapshot.structural_overlays if ov.kind == "TRADING_RANGE" and ov.end_idx < snap_last_idx - 2]
    is_fresh_spike_post_tr = (
        snapshot.ltf_market_cycle in ("SPIKE_BULL", "SPIKE_BEAR")
        and not snapshot.cycle_uncertain
        and snapshot.tr_breakout_state in ("BO_ATTEMPT", "BREAKOUT_CONFIRMED")
        and snapshot.prior_tr_high is not None
        and snapshot.prior_tr_low is not None
        and snapshot.prior_tr_start_idx is not None
    )

    if snapshot.segments and len(snapshot.segments) >= 2:
        for idx_p, prior_seg in enumerate(snapshot.segments[:-1]):
            if prior_seg.cycle != "TRADING_RANGE":
                continue
            # Avoid duplicate box when fresh post-TR SPIKE renders the unified frozen TR envelope below
            if is_fresh_spike_post_tr and idx_p == len(snapshot.segments) - 2:
                continue
            # Skip fragmented sub-TR already enveloped by a consolidated pre-gap TR overlay
            if any(ov.start_idx <= prior_seg.start_idx and ov.end_idx >= prior_seg.end_idx for ov in pre_tr_overlays):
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
            lbl_prior = f"前震荡区间 {seg_lo:.0f}~{seg_hi:.0f}" if seg_hi >= 50.0 else f"前震荡区间 {seg_lo:.2f}~{seg_hi:.2f}"
            ax.text(
                0.5 * (x0_loc + x1_loc),
                seg_hi,
                lbl_prior,
                fontsize=7.0,
                fontweight="bold",
                color="#475569",
                ha="center",
                va="bottom",
                bbox=dict(boxstyle="round,pad=0.18", facecolor="#F8FAFC", edgecolor="#94A3B8", linewidth=0.55, alpha=0.88),
                zorder=7,
            )
            ch_extra_ys.extend([seg_hi, seg_lo])

    # Unified level collection with causal origin_x & semantic deduplication via merge_same_price_levels
    level_items: list[PriceLevelItem] = []
    origin_x_by_kind: dict[str, int] = {}
    style_by_kind: dict[str, tuple[str, str, float, str]] = {
        "1D_GAP_EDGE": (GAP_COLOR, ":", 1.0, "#FFFBEB"),
        "1D_GAP_EDGE_2": (GAP_COLOR, ":", 0.90, "#FFFBEB"),
        "1D_TR_HIGH": ("#475569", "--", 0.95, "#F8FAFC"),
        "1D_TR_LOW": ("#475569", "--", 0.95, "#F8FAFC"),
        "1D_MAJOR_HL": ("#059669", "-.", 0.95, "#FFFFFF"),
        "1D_MAJOR_LH": ("#DC2626", "-.", 0.95, "#FFFFFF"),
        "1D_KEY_LEVEL_1": ("#4F46E5", "-.", 1.25, "#EEF2FF"),
        "1D_KEY_LEVEL_2": ("#4F46E5", ":", 1.05, "#EEF2FF"),
        "1D_KEY_LEVEL_APPROACH": ("#818CF8", ":", 0.85, "#F5F3FF"),
        "1D_KEY_LEVEL_APPROACH_2": ("#818CF8", ":", 0.85, "#F5F3FF"),
        "1D_MM_TARGET": (MM_COLOR, "--", 0.95, "#F0F9FF"),
        "1D_MM_TARGET_REACHED": ("#94A3B8", ":", 0.80, "#F8FAFC"),
        "1D_PB_50": ("#7C3AED", ":", 0.95, "#FFFFFF"),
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
        if not is_fresh_spike_post_tr:
            # Draw BPA-NEV-003 core mid-range no-chase band [0.38, 0.62] strictly inside the TR span
            mid_lo = snapshot.range_low + 0.38 * tr_h
            mid_hi = snapshot.range_low + 0.62 * tr_h
            ax.add_patch(
                mpatches.Rectangle(
                    (tr_start - 0.4, mid_lo),
                    tr_w,
                    mid_hi - mid_lo,
                    facecolor="#FDE68A",
                    edgecolor="none",
                    alpha=0.22,
                    zorder=1,
                )
            )
            ax.text(
                tr_start + 0.6,
                mid_lo + 0.02 * tr_h,
                "区间中部禁追带 (38%–62%)",
                fontsize=7.0,
                color="#92400E",
                alpha=0.88,
                va="bottom",
                ha="left",
                bbox=dict(boxstyle="round,pad=0.18", facecolor="#FEF3C7", edgecolor="none", alpha=0.72),
                zorder=6,
            )
        # Visual badge when price is actively breaking out of frozen Core TR bounds
        if snapshot.tr_breakout_state in ("BO_ATTEMPT", "BREAKOUT_CONFIRMED") and snapshot.tr_breakout_direction in ("UP", "DOWN"):
            is_up_bo = snapshot.tr_breakout_direction == "UP"
            is_conf_bo = snapshot.tr_breakout_state == "BREAKOUT_CONFIRMED"
            bo_lbl = (
                ("上破确认" if is_conf_bo else "上破试探")
                if is_up_bo
                else ("下破确认" if is_conf_bo else "下破试探")
            )
            bo_col = "#0F766E" if is_up_bo else "#BE123C"
            bo_bg = "#CCFBF1" if is_up_bo else "#FFE4E6"
            bo_y = snapshot.range_high if is_up_bo else snapshot.range_low
            ax.text(
                n - 1.5,
                bo_y,
                f"{bo_lbl} (pos={snapshot.range_position_pct:.2f})",
                fontsize=7.1,
                fontweight="bold",
                color=bo_col,
                ha="right",
                va="bottom" if is_up_bo else "top",
                bbox=dict(boxstyle="round,pad=0.18", facecolor=bo_bg, edgecolor=bo_col, linewidth=0.65, alpha=0.92),
                zorder=8,
            )
        tr_hi_lbl = f"冻结上沿 {snapshot.range_high:.2f}" if snapshot.tr_breakout_state in ("BO_ATTEMPT", "BREAKOUT_CONFIRMED") else f"区间上沿 {snapshot.range_high:.2f}"
        tr_lo_lbl = f"冻结下沿 {snapshot.range_low:.2f}" if snapshot.tr_breakout_state in ("BO_ATTEMPT", "BREAKOUT_CONFIRMED") else f"区间下沿 {snapshot.range_low:.2f}"
        level_items.append(
            PriceLevelItem(
                price=snapshot.range_high,
                label=tr_hi_lbl,
                layer="LAYER_1B",
                kind="1D_TR_HIGH",
                priority=1,
            )
        )
        level_items.append(
            PriceLevelItem(
                price=snapshot.range_low,
                label=tr_lo_lbl,
                layer="LAYER_1B",
                kind="1D_TR_LOW",
                priority=1,
            )
        )
        origin_x_by_kind["1D_TR_HIGH"] = tr_start
        origin_x_by_kind["1D_TR_LOW"] = tr_start

    # Independent nestable overlays (Contracting/Expanding Triangles, Nested Core TRs, Dashed Tentative Lines)
    overlays_to_draw = [ov for ov in snapshot.structural_overlays if ov is not merged_active_tr_ov]
    ov_extra_ys = _draw_structural_overlays(
        ax, overlays_to_draw, snap_offset, n, main_tr_drawn=main_tr_drawn
    )
    ch_extra_ys.extend(ov_extra_ys)

    has_right_ov = any(ov.end_idx >= snap_last_idx - 2 for ov in snapshot.structural_overlays)
    is_gap_pb_tail = bool(
        snapshot.segments and snapshot.segments[-1].local_regime in ("GAP_PULLBACK_BULL", "GAP_PULLBACK_BEAR")
    )
    if (not main_tr_drawn) and (not drew_active_ch) and (not snapshot.cycle_uncertain) and (not has_right_ov) and (not is_gap_pb_tail):
        _draw_structural_lines(ax, snapshot.structural_lines, start_shift=snap_offset, n=n)

    # TTR / Barbwire subtle hatched zone (only inside its real causal span)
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

    # Display up to 2 major/nearest distinct unfilled gaps (prioritize all major TRAD_OPEN_GAP >= 1.5 ATR first!)
    vis_gap_anchors = [
        ga for ga in snapshot.open_gap_anchors
        if y_vis_min - y_pad <= ga.price <= y_vis_max + y_pad
    ]
    if vis_gap_anchors:
        major_trad_gaps = sorted(
            [
                ga for ga in vis_gap_anchors
                if ga.gap_kind == "TRAD_OPEN_GAP" and (ga.edge_high - ga.edge_low) >= 1.5 * atr_ref
            ],
            key=lambda ga: (-(ga.edge_high - ga.edge_low), -ga.bar_idx),
        )
        chosen_gaps: list[Any] = []
        for mg in major_trad_gaps:
            if all(abs(mg.price - ex.price) >= 1.2 * atr_ref for ex in chosen_gaps):
                chosen_gaps.append(mg)
            if len(chosen_gaps) >= 2:
                break
        if len(chosen_gaps) < 2:
            nearest_ga = min(vis_gap_anchors, key=lambda ga: abs(ga.price - snapshot.current_price))
            if all(abs(nearest_ga.price - ex.price) >= 1.2 * atr_ref for ex in chosen_gaps):
                chosen_gaps.append(nearest_ga)

        for idx_g, ga in enumerate(chosen_gaps[:2]):
            gx0 = _to_local_x(ga.bar_idx, int(n * 0.60))
            if ga.edge_high > ga.edge_low:
                # Fresh vs Triggered dual-stage shading (brighter before first touch, softer after touch)
                trig_x = _to_local_x(ga.triggered_bar_idx, n - 1) if ga.triggered_bar_idx is not None else None
                if ga.status == "TOUCHED" and trig_x is not None and trig_x > gx0:
                    ax.add_patch(
                        mpatches.Rectangle(
                            (gx0 - 0.3, ga.edge_low),
                            (trig_x - gx0) + 0.3,
                            max(ga.edge_high - ga.edge_low, 1e-6),
                            facecolor="#F59E0B",
                            edgecolor="none",
                            alpha=0.11,
                            zorder=1,
                        )
                    )
                    ax.add_patch(
                        mpatches.Rectangle(
                            (trig_x, ga.edge_low),
                            (n - 1 - trig_x) + 0.95,
                            max(ga.edge_high - ga.edge_low, 1e-6),
                            facecolor="#F59E0B",
                            edgecolor="none",
                            alpha=0.055,
                            zorder=1,
                        )
                    )
                else:
                    ax.add_patch(
                        mpatches.Rectangle(
                            (gx0 - 0.3, ga.edge_low),
                            (n - 1 - gx0) + 0.95,
                            max(ga.edge_high - ga.edge_low, 1e-6),
                            facecolor="#F59E0B",
                            edgecolor="none",
                            alpha=0.11 if ga.status == "OPEN" else 0.06,
                            zorder=1,
                        )
                    )
            if ga.gap_kind == "TRAD_OPEN_GAP" and (ga.edge_high - ga.edge_low) >= 1.5 * atr_ref:
                gap_lbl_prefix = "跳空缺口" if ga.status == "OPEN" else "跳空缺口(测)"
            elif ga.gap_kind == "BREAKOUT_GAP":
                gap_lbl_prefix = "突破微缺口" if ga.status == "OPEN" else "突破缺口(测)"
            else:
                gap_lbl_prefix = "未补缺口" if ga.status == "OPEN" else "缺口(测)"
            g_kind = "1D_GAP_EDGE" if idx_g == 0 else "1D_GAP_EDGE_2"
            level_items.append(
                PriceLevelItem(
                    price=ga.price,
                    label=f"{gap_lbl_prefix} {ga.price:.2f}",
                    layer="LAYER_1A",
                    kind=g_kind,
                    priority=1 if idx_g == 0 else 2,
                )
            )
            origin_x_by_kind[g_kind] = gx0
    else:
        vis_gaps = [g for g in snapshot.open_gap_edges if y_vis_min - y_pad <= g <= y_vis_max + y_pad]
        if vis_gaps:
            nearest_g = min(vis_gaps, key=lambda g: abs(g - snapshot.current_price))
            level_items.append(
                PriceLevelItem(
                    price=nearest_g,
                    label=f"未补缺口 {nearest_g:.2f}",
                    layer="LAYER_1A",
                    kind="1D_GAP_EDGE",
                    priority=1,
                )
            )
            origin_x_by_kind["1D_GAP_EDGE"] = int(n * 0.60)

    # Preserve broken prior TR boundary on SPIKE or Breakout Channel while still relevant (expire once far beyond 2x TR height)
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
    ):
        if y_vis_min - y_pad <= snapshot.prior_tr_high <= y_vis_max + y_pad:
            level_items.append(
                PriceLevelItem(
                    price=snapshot.prior_tr_high,
                    label=f"原区间上沿 {snapshot.prior_tr_high:.2f}",
                    layer="LAYER_1B",
                    kind="1D_TR_HIGH",
                    priority=1,
                )
            )
            origin_x_by_kind["1D_TR_HIGH"] = _to_local_x(snapshot.prior_tr_start_idx, int(n * 0.45))
    elif (
        (not main_tr_drawn)
        and eff_c_ctx in ("SPIKE_BEAR", "TIGHT_BEAR_CHANNEL", "BROAD_BEAR_CHANNEL")
        and snapshot.prior_tr_low is not None
        and (snapshot.prior_tr_low - snapshot.current_price) <= prior_tr_expiry_dist
    ):
        if y_vis_min - y_pad <= snapshot.prior_tr_low <= y_vis_max + y_pad:
            level_items.append(
                PriceLevelItem(
                    price=snapshot.prior_tr_low,
                    label=f"原区间下沿 {snapshot.prior_tr_low:.2f}",
                    layer="LAYER_1B",
                    kind="1D_TR_LOW",
                    priority=1,
                )
            )
            origin_x_by_kind["1D_TR_LOW"] = _to_local_x(snapshot.prior_tr_start_idx, int(n * 0.45))

    # Major structural support / resistance strictly projected rightward from causal swing bar_idx
    if snapshot.major_hl_price is not None and (y_vis_min - y_pad <= snapshot.major_hl_price <= y_vis_max + y_pad):
        level_items.append(
            PriceLevelItem(
                price=snapshot.major_hl_price,
                label=f"MHL主支撑 {snapshot.major_hl_price:.2f}",
                layer="LAYER_1B",
                kind="1D_MAJOR_HL",
                priority=1,
            )
        )
        origin_x_by_kind["1D_MAJOR_HL"] = _to_local_x(snapshot.major_hl_bar_idx, int(n * 0.55))
    if snapshot.major_lh_price is not None and (y_vis_min - y_pad <= snapshot.major_lh_price <= y_vis_max + y_pad):
        level_items.append(
            PriceLevelItem(
                price=snapshot.major_lh_price,
                label=f"MLH主压力 {snapshot.major_lh_price:.2f}",
                layer="LAYER_1B",
                kind="1D_MAJOR_LH",
                priority=1,
            )
        )
        origin_x_by_kind["1D_MAJOR_LH"] = _to_local_x(snapshot.major_lh_bar_idx, int(n * 0.55))

    # Stage 2 reaction-verified horizontal Key Levels (5-state visual hierarchy; IDLE hidden, BROKEN dimmed/truncated)
    tr_edge_prices = [
        item.price for item in level_items if item.kind in ("1D_TR_HIGH", "1D_TR_LOW")
    ]
    kl_slot = 0
    for kl in snapshot.horizontal_key_levels[:2]:
        if kl.state == "IDLE":
            continue
        if not (y_vis_min - y_pad <= kl.price <= y_vis_max + y_pad):
            continue
        # Skip if virtually identical to an already-drawn active/prior TR boundary edge
        if any(abs(kl.price - ep) <= 0.35 * atr_ref for ep in tr_edge_prices):
            continue
        if kl.state == "BROKEN":
            # Dimmed horizontal segment truncated at break_bar_idx so broken levels never compete with active price pills
            x_s = float(_to_local_x(kl.origin_bar_idx, 0))
            x_e = float(_to_local_x(kl.break_bar_idx, n - 1))
            if x_e > x_s + 2.0:
                ax.plot([x_s, x_e], [kl.price, kl.price], color="#94A3B8", linestyle=":", linewidth=0.90, alpha=0.50, zorder=2)
            continue
        kl_slot += 1
        if kl.state == "APPROACHING":
            kl_kind = "1D_KEY_LEVEL_APPROACH" if kl_slot == 1 else "1D_KEY_LEVEL_APPROACH_2"
            kl_prio = 2
        else:
            kl_kind = "1D_KEY_LEVEL_1" if kl_slot == 1 else "1D_KEY_LEVEL_2"
            kl_prio = 1 if (kl.state == "REACTED" or kl.flip_verified or kl_slot == 1) else 2
        level_items.append(
            PriceLevelItem(
                price=kl.price,
                label=kl.label_zh or f"关键位 {kl.price:.2f}",
                layer="LAYER_1B",
                kind=kl_kind,
                priority=kl_prio,
            )
        )
        origin_x_by_kind[kl_kind] = _to_local_x(kl.origin_bar_idx, 0)

    # At most 1 Measured Move target within visible range (prioritize ACTIVE GAP_BREAKOUT_MM > ACTIVE PRIOR_TR_BREAKOUT_MM;
    # degrade REACHED historical targets to muted gray dotted style with '(已达)' badge)
    vis_mms = [mm for mm in snapshot.measured_moves if y_vis_min - y_pad <= mm.price <= y_vis_max + y_pad]
    if vis_mms:
        active_vis_mms = [mm for mm in vis_mms if mm.status == "ACTIVE"]
        gap_bo_active = [mm for mm in active_vis_mms if mm.basis == MM_BASIS_GAP_BREAKOUT]
        prior_tr_active = [mm for mm in active_vis_mms if mm.basis == MM_BASIS_PRIOR_TR_BREAKOUT]
        gap_bo_all = [mm for mm in vis_mms if mm.basis == MM_BASIS_GAP_BREAKOUT]
        prior_tr_all = [mm for mm in vis_mms if mm.basis == MM_BASIS_PRIOR_TR_BREAKOUT]

        if gap_bo_active:
            chosen_mm = gap_bo_active[0]
            mm_lbl = f"跳空等距MM {chosen_mm.price:.2f}"
            mm_prio = 1
            mm_x0 = _to_local_x(snapshot.segments[-1].start_idx if snapshot.segments else None, int(n * 0.65))
        elif prior_tr_active:
            chosen_mm = prior_tr_active[0]
            mm_lbl = f"区间等距MM {chosen_mm.price:.2f}"
            mm_prio = 1
            mm_x0 = _to_local_x(snapshot.prior_tr_end_idx, int(n * 0.60))
        elif active_vis_mms:
            chosen_mm = min(active_vis_mms, key=lambda m_item: abs(m_item.price - snapshot.current_price))
            mm_lbl = f"等距目标 {chosen_mm.price:.2f}"
            mm_prio = 2
            mm_x0 = int(n * 0.65)
        elif gap_bo_all:
            chosen_mm = gap_bo_all[0]
            mm_lbl = f"跳空等距MM(已达) {chosen_mm.price:.2f}"
            mm_prio = 2
            mm_x0 = _to_local_x(snapshot.segments[-1].start_idx if snapshot.segments else None, int(n * 0.65))
        elif prior_tr_all:
            chosen_mm = prior_tr_all[0]
            mm_lbl = f"区间等距MM(已达) {chosen_mm.price:.2f}"
            mm_prio = 2
            mm_x0 = _to_local_x(snapshot.prior_tr_end_idx, int(n * 0.60))
        else:
            chosen_mm = min(vis_mms, key=lambda m_item: abs(m_item.price - snapshot.current_price))
            mm_lbl = f"等距目标(已达) {chosen_mm.price:.2f}"
            mm_prio = 2
            mm_x0 = int(n * 0.65)

        mm_kind = "1D_MM_TARGET" if chosen_mm.status == "ACTIVE" else "1D_MM_TARGET_REACHED"
        level_items.append(
            PriceLevelItem(
                price=chosen_mm.price,
                label=mm_lbl,
                layer="LAYER_1B",
                kind=mm_kind,
                priority=mm_prio,
            )
        )
        origin_x_by_kind[mm_kind] = mm_x0

    # Extra caller-provided levels (e.g., on-demand 50% PB)
    if extra_levels:
        for idx_ex, (y_v, lbl, col, ls, x_frac) in enumerate(extra_levels):
            if y_vis_min - y_pad <= y_v <= y_vis_max + y_pad:
                ex_kind = f"EXTRA_{idx_ex}"
                level_items.append(
                    PriceLevelItem(
                        price=y_v,
                        label=lbl,
                        layer="LAYER_1B",
                        kind=ex_kind,
                        priority=2,
                    )
                )
                origin_x_by_kind[ex_kind] = int(n * x_frac)
                style_by_kind[ex_kind] = (col, ls, 0.95, "#FFFFFF")

    # Semantic deduplication (merges co-located levels e.g. MLH主压力 430.50 + 区间上沿)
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
        col, ls, lw, bg = style_by_kind.get(lv.kind, ("#475569", "--", 0.95, "#FFFFFF"))
        ray_levels.append(
            (
                lv.price,
                {
                    "x0": origin_x_by_kind.get(lv.kind, int(n * 0.55)),
                    "lbl": lv.label,
                    "col": col,
                    "ls": ls,
                    "lw": lw,
                    "bg": bg,
                    "bold": False,
                },
            )
        )

    extra_ys = [item[0] for item in ray_levels] + ch_extra_ys
    y_lo_f, y_hi_f = _set_clean_ylim(ax, ltf, ema, extra_ys=extra_ys)
    min_gap = max((y_hi_f - y_lo_f) * 0.058, 1e-6)
    x_ray_end = n + 0.5
    x_right = n + 15.5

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
            alpha=0.80,
            bg_face=meta["bg"],
            is_bold=meta["bold"],
            zorder=5,
        )

    ax.set_xlim(-1.2, x_right)
    _draw_current_price_tag(ax, ltf, n, x_right)
    _apply_time_xaxis(ax, ltf, snapshot.ltf_timeframe)

    # Concise left->right pivot-based story summary restricted strictly to VISIBLE segments (>=8 bars on canvas)
    if snapshot.cycle_uncertain:
        seg_story = "结构未定"
    elif snapshot.segments and snapshot.cycle_segment_consistent:
        vis_segs = [
            s
            for s in snapshot.segments
            if (min(s.end_idx, snap_last_idx) - max(s.start_idx, snap_offset) + 1) >= 8
        ]
        if vis_segs:
            dedup_lbls: list[str] = []
            for s in vis_segs[-3:]:
                if not dedup_lbls or dedup_lbls[-1] != s.label_zh:
                    dedup_lbls.append(s.label_zh)
            seg_story = " → ".join(dedup_lbls)
        else:
            seg_story = _cycle_cn(snapshot.ltf_market_cycle)
    else:
        seg_story = _cycle_cn(snapshot.ltf_market_cycle)
    last_close = float(ltf["close"].iloc[-1])
    last_ema = float(ema[-1])
    _draw_ema_legend(ax, [(f"{snapshot.ltf_timeframe} EMA20 {last_ema:.2f}", ema_col, "-")])
    flags: list[str] = []
    if snapshot.is_barbwire:
        flags.append("铁丝网禁区")
    elif snapshot.is_ttr_low_space:
        flags.append("窄震荡TTR")
    if snapshot.is_mag_20_gap_bar:
        flags.append("20均线缺口")
    sub_r = " / ".join(flags)
    title_l = f"{snapshot.symbol} · {_tf_cn_label(snapshot.ltf_timeframe)}  |  {last_close:.2f}  ·  {seg_story}"
    _apply_clean_style(ax, title_l, sub_r)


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
        right_pad = 8.5
        x0, x1 = m - 1, m + 7.2
        extra_ys.extend([plan.entry_price, plan.stop_loss, plan.take_profit_1])
        ax.plot([x0, x1], [plan.entry_price, plan.entry_price], color=EMA_COLOR, linestyle="-", linewidth=1.1, zorder=6)
        ax.plot([x0, x1], [plan.stop_loss, plan.stop_loss], color=BEAR_FILL, linestyle="--", linewidth=1.1, zorder=6)
        ax.plot([x0, x1], [plan.take_profit_1, plan.take_profit_1], color=BULL_FILL, linestyle="--", linewidth=1.1, zorder=6)
        ax.fill_between([x0, x1], plan.entry_price, plan.take_profit_1, color=BULL_FILL, alpha=0.11, zorder=2)
        ax.fill_between([x0, x1], plan.entry_price, plan.stop_loss, color=BEAR_FILL, alpha=0.11, zorder=2)
        ax.text(x0 + 0.4, plan.entry_price, f"入场 {plan.entry_price:.2f}", fontsize=7.6, color="#1D4ED8", va="center", fontweight="bold", path_effects=_HALO, zorder=9)
        ax.text(x0 + 0.4, plan.stop_loss, f"止损 {plan.stop_loss:.2f}", fontsize=7.6, color="#B91C1C", va="center", fontweight="bold", path_effects=_HALO, zorder=9)
        ax.text(x0 + 0.4, plan.take_profit_1, f"目标1 {plan.take_profit_1:.2f}", fontsize=7.6, color="#047857", va="center", fontweight="bold", path_effects=_HALO, zorder=9)

    _set_clean_ylim(ax, sub, sub_ema, extra_ys=extra_ys)
    x_right = m + right_pad
    ax.set_xlim(-1.0, x_right)
    _draw_current_price_tag(ax, sub, m, x_right)
    _apply_time_xaxis(ax, sub, snapshot.ltf_timeframe, show_b_sublabels=True)

    last_close = float(sub["close"].iloc[-1])
    last_ema = float(sub_ema[-1])
    _draw_ema_legend(ax, [(f"{snapshot.ltf_timeframe} EMA20 {last_ema:.2f}", ema_col, "-")])
    title_l = f"{snapshot.symbol} · {_tf_cn_label(snapshot.ltf_timeframe)} 局部  |  {last_close:.2f}  ·  近 {m} 根 K 线"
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
        f"Al Brooks PA 多周期视图 — {case_id}",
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
                "微双顶",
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
                "微双底",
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
            lbl = "趋势线" if is_validated else "候选趋势线"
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
                PriceLevelItem(price=objective_facts.pdh, label=f"PDH {objective_facts.pdh:.2f}", layer="LAYER_1A", kind="FACT_PDH", priority=1)
            )
            origin_x_by_kind["FACT_PDH"] = prior_start
        if objective_facts.pdl is not None and (y_min_vis - y_pad <= objective_facts.pdl <= y_max_vis + y_pad):
            level_items.append(
                PriceLevelItem(price=objective_facts.pdl, label=f"PDL {objective_facts.pdl:.2f}", layer="LAYER_1A", kind="FACT_PDL", priority=1)
            )
            origin_x_by_kind["FACT_PDL"] = prior_start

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
                # Whisper-light translucent OR band for today ONLY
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
                    PriceLevelItem(price=or_fact.high, label=f"OR高 {or_fact.high:.2f}", layer="LAYER_1A", kind="FACT_OR_HIGH", priority=2)
                )
                origin_x_by_kind["FACT_OR_HIGH"] = or_x0
            if y_min_vis - y_pad <= or_fact.low <= y_max_vis + y_pad:
                level_items.append(
                    PriceLevelItem(price=or_fact.low, label=f"OR低 {or_fact.low:.2f}", layer="LAYER_1A", kind="FACT_OR_LOW", priority=2)
                )
                origin_x_by_kind["FACT_OR_LOW"] = or_x0

        # At most 1 nearest active unfilled gap (shaded band starting ONLY from gap origin bar!)
        unfilled = objective_facts.active_unfilled_gaps()
        vis_unfilled = [
            g for g in unfilled
            if y_min_vis - y_pad <= (g.edge_low if g.direction == "UP" else g.edge_high) <= y_max_vis + y_pad
        ]
        if vis_unfilled:
            g = min(
                vis_unfilled,
                key=lambda item: abs((item.edge_low if item.direction == "UP" else item.edge_high) - snapshot_1h.current_price),
            )
            edge = g.edge_low if g.direction == "UP" else g.edge_high
            try:
                gx0 = max(0, (m - 1) + parse_bar_offset(g.bar_id))
            except ValueError:
                gx0 = max(0, int(m * 0.6))
            ax.add_patch(
                mpatches.Rectangle(
                    (gx0 - 0.3, g.edge_low),
                    (m - 1 - gx0) + 0.95,
                    max(g.edge_high - g.edge_low, 1e-6),
                    facecolor="#F59E0B",
                    edgecolor="none",
                    alpha=0.11,
                    zorder=1,
                )
            )
            g_tag = "缺口" if g.status == "OPEN" else "缺口(测)"
            level_items.append(
                PriceLevelItem(price=edge, label=f"{g_tag} {edge:.2f}", layer="LAYER_1A", kind="FACT_GAP", priority=2)
            )
            origin_x_by_kind["FACT_GAP"] = gx0

    # Layer 1B 1D anchors (restrained right-zone rays; skip 1D_EMA20 when already drawn as orange curve!)
    anchors: list[AnchorLine] = (htf_anchors.anchor_lines if htf_anchors else [])[:4]
    for anc in anchors:
        if d1_ema_drawn and anc.kind == "1D_EMA20":
            continue
        if y_min_vis - y_pad <= anc.price <= y_max_vis + y_pad:
            level_items.append(
                PriceLevelItem(price=anc.price, label=anc.label, layer="LAYER_1B", kind=anc.kind, priority=anc.priority)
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
        "FACT_GAP": "#B45309",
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
    x_right = m + 15.5

    visible_items: list[tuple[float, PriceLevelItem]] = [(lv.price, lv) for lv in merged_levels]
    for orig_y, adj_y, lv in _spread_y_positions(visible_items, min_gap=min_gap):
        col = color_map.get(lv.kind, HTF_ANCHOR_COLOR)
        is_fact = lv.layer == "LAYER_1A"
        x_start = origin_x_by_kind.get(lv.kind, max(0, int(m * 0.65)))
        if is_fact:
            ls = "-" if lv.kind in ("FACT_PDH", "FACT_PDL") else "--"
            lw = 1.0 if lv.priority == 1 else 0.90
            alpha = 0.84
            bg_face = "#FFFBEB" if lv.kind == "FACT_GAP" else ("#F0FDFA" if lv.kind.startswith("FACT_OR") else "#F8FAFC")
        else:
            ls = "--"
            lw = 0.85
            alpha = 0.62
            bg_face = "#FFFFFF"
        _draw_ray_with_label(
            ax,
            x_start=x_start,
            x_end=x_ray_end,
            orig_y=orig_y,
            adj_y=adj_y,
            label=lv.label,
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

    # Crisp institutional header (zero Python enums, zero overlapping boxes!)
    d1_str = f"1D {_cycle_cn(htf_anchors.htf_1d_cycle)} → " if htf_anchors else ""
    h1_lbl = "结构未定" if snapshot_1h.cycle_uncertain else _cycle_cn(snapshot_1h.ltf_market_cycle)
    title_l = f"{snapshot_1h.symbol} · 1H 精细入场  |  {last_close:.2f}  ·  {d1_str}1H {h1_lbl}"

    right_bits: list[str] = []
    is_roll_warn = False
    if objective_facts is not None:
        if objective_facts.adr_20 is not None and objective_facts.today_range_pct_of_adr is not None:
            right_bits.append(f"ADR {objective_facts.today_range_pct_of_adr * 100:.0f}%")
        if objective_facts.is_cme_roll_window:
            right_bits.append("⚠ CME换月周")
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
            bench_note = f"SPY {_cycle_cn(bc.spy_cycle)} / QQQ {_cycle_cn(bc.qqq_cycle)}{vix_s}"
        _plot_macro_panel(ax, df_1w, snapshot_1d, benchmark_note=bench_note)
        fig.subplots_adjust(top=0.90, bottom=0.10, left=0.02, right=0.915)
        fig.savefig(p_1w, facecolor=BG_COLOR)
        plt.close(fig)
        created.append(p_1w)

        # UI-IMG-02: 02_1d_context.png (1500 x 700 @ 150 DPI)
        p_1d_ctx = output_dir / f"{case_id}_02_1d_context.png"
        fig, ax = plt.subplots(figsize=(1500 / 150, 700 / 150), dpi=150)
        extra_1d: list[tuple[float, str, str, str, float]] = []
        if should_plot_pb50(snapshot_1d) and snapshot_1d.pb_50_price is not None:
            extra_1d.append((snapshot_1d.pb_50_price, f"50%回调 {snapshot_1d.pb_50_price:.2f}", "#7C3AED", ":", 0.65))
        _plot_context_panel(ax, df_1d_ctx, snapshot_1d, show_bars=100, extra_levels=extra_1d)
        fig.subplots_adjust(top=0.90, bottom=0.10, left=0.02, right=0.915)
        fig.savefig(p_1d_ctx, facecolor=BG_COLOR)
        plt.close(fig)
        created.append(p_1d_ctx)

        # UI-IMG-03: 03_1d_micro.png (1400 x 640 @ 150 DPI)
        p_1d_mic = output_dir / f"{case_id}_03_1d_micro.png"
        fig, ax = plt.subplots(figsize=(1400 / 150, 640 / 150), dpi=150)
        earn_note = ""
        if (not snapshot_1d.is_etf) and snapshot_1d.days_to_earnings is not None:
            earn_note = f"财报 T{snapshot_1d.days_to_earnings:+d}日"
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
    _plot_clean_bare_panel(ax, df_1w, f"{snapshot_1d.symbol} · 1W 裸K图", bars_to_show=100)
    fig.subplots_adjust(top=0.90, bottom=0.10, left=0.02, right=0.92)
    fig.savefig(p_1w, facecolor=BG_COLOR)
    plt.close(fig)
    paths["1w_macro"] = p_1w

    p_1d = output_dir / f"{case_id}_clean_1d.png"
    df_1d_ctx = df_1d.iloc[-140:].copy().reset_index(drop=True)
    sw_1d = [(s.bar_idx - max(0, len(df_1d_ctx) - 100), s.price) for s in snapshot_1d.meso_swings]
    fig, ax = plt.subplots(figsize=(1500 / 150, 700 / 150), dpi=150)
    _plot_clean_bare_panel(ax, df_1d_ctx, f"{snapshot_1d.symbol} · 1D 裸K图 (B-k)", bars_to_show=100, swing_points=sw_1d)
    fig.subplots_adjust(top=0.90, bottom=0.10, left=0.02, right=0.92)
    fig.savefig(p_1d, facecolor=BG_COLOR)
    plt.close(fig)
    paths["1d_ctx"] = p_1d

    p_1h = output_dir / f"{case_id}_clean_1h.png"
    df_1h_ctx = df_1h.iloc[-140:].copy().reset_index(drop=True)
    sw_1h = [(s.bar_idx - max(0, len(df_1h_ctx) - 80), s.price) for s in snapshot_1h.meso_swings]
    fig, ax = plt.subplots(figsize=(1600 / 150, 760 / 150), dpi=150)
    _plot_clean_bare_panel(ax, df_1h_ctx, f"{snapshot_1h.symbol} · 1H 裸K图 (B-k)", bars_to_show=80, swing_points=sw_1h)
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

    swing_tag = "MHL主支撑" if direction.upper() == "LONG" else "MLH主压力"
    x_ray_end = m + 0.4
    x_right = m + 11.5
    y_lo_f, y_hi_f = _set_clean_ylim(
        ax, sub, sub_ema, extra_ys=[initial_invalidation_level, current_major_swing_level]
    )
    min_gap = max((y_hi_f - y_lo_f) * 0.06, 1e-6)
    inv_items = [
        (initial_invalidation_level, (f"初始失效 {initial_invalidation_level:.2f}", "#BE123C", "-", "#FFF1F2", True)),
        (current_major_swing_level, (f"动态{swing_tag} {current_major_swing_level:.2f}", "#EA580C", "--", "#FFF7ED", False)),
    ]
    for orig_y, adj_y, (lbl, col, ls, bg, bold) in _spread_y_positions(inv_items, min_gap=min_gap):
        _draw_ray_with_label(
            ax,
            x_start=max(0, int(m * 0.25)),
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
        f"{symbol} · 结构失效预警 ({timeframe} {direction})",
        f"{severity} · {inv_rule_id}",
        subtitle_color=sev_col,
        subtitle_bold=True,
    )
    fig.subplots_adjust(top=0.90, bottom=0.11, left=0.02, right=0.915)
    fig.savefig(output_path, facecolor=BG_COLOR)
    plt.close(fig)
    return output_path
