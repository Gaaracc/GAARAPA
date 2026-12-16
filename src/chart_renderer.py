"""Multi-Scale Al Brooks Chart Renderer (V3.0 M1 Deterministic Base + Clean Vision Input).

Uses headless Matplotlib (Agg) to render crisp, high-contrast candlestick charts:
- Deterministic Base: State-adaptive overlays (TR boxes without forced channels,
  real confirmed Swing structural lines & converging wedges, TTR/Barbwire no-trade zones,
  Measured Moves, Open Gaps, Climax markers, top regime-transition strip, and on-demand 50% PB).
- Clean Vision Input: Unbiased bare candlestick charts with B-k relative coordinates ready
  for V3.0 Pass-1 zero-price bar-ID protocol.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Literal, Optional

# Ensure writable Matplotlib cache inside project directory (avoids sandbox warnings)
if "MPLCONFIGDIR" not in os.environ:
    _cache_dir = Path(__file__).resolve().parents[1] / ".cache" / "matplotlib"
    _cache_dir.mkdir(parents=True, exist_ok=True)
    os.environ["MPLCONFIGDIR"] = str(_cache_dir)

import matplotlib

matplotlib.use("Agg")

import matplotlib.patches as mpatches
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from src.bpa_engine import compute_ema
from src.chart_protocol import VerifiedAnnotation, parse_bar_offset
from src.objective_facts import ObjectiveFactsBundle, PriceLevelItem, merge_same_price_levels
from src.schemas import (
    AnchorLine,
    BPAStructureSnapshot,
    HTFAnchors,
    MarketSegment,
    PurePASetup,
    StructuralLine,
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

# High-contrast clean light theme modeled after Al Brooks' chart aesthetic
BG_COLOR = "#FFFFFF"
GRID_COLOR = "#E5E7EB"
BULL_FILL = "#10B981"
BULL_EDGE = "#047857"
BEAR_FILL = "#EF4444"
BEAR_EDGE = "#B91C1C"
EMA_COLOR = "#2563EB"
CHANNEL_COLOR = "#6366F1"
TRENDLINE_COLOR = "#4338CA"
WEDGE_COLOR = "#D97706"
BREAKOUT_COLOR = "#0D9488"
NECKLINE_COLOR = "#D97706"
HTF_ANCHOR_COLOR = "#7C3AED"
MM_COLOR = "#0891B2"
GAP_COLOR = "#F59E0B"
TEXT_COLOR = "#111827"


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
    """Greedy vertical collision solver for right-side price labels.

    Returns list of `(original_y, adjusted_y, payload)` sorted by y ascending.
    """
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


def _draw_candlesticks(ax: plt.Axes, df: pd.DataFrame, x_offset: int = 0) -> None:
    opens = df["open"].to_numpy(dtype=float)
    highs = df["high"].to_numpy(dtype=float)
    lows = df["low"].to_numpy(dtype=float)
    closes = df["close"].to_numpy(dtype=float)
    n = len(df)
    width = 0.62

    for i in range(n):
        x = x_offset + i
        o, h, l, c = opens[i], highs[i], lows[i], closes[i]
        is_bull = c >= o
        face = BULL_FILL if is_bull else BEAR_FILL
        edge = BULL_EDGE if is_bull else BEAR_EDGE

        # Wick
        ax.plot([x, x], [l, h], color=edge, linewidth=0.95, zorder=2)

        # Body (ensure visible hairline on doji bars)
        body_bottom = min(o, c)
        body_height = abs(c - o)
        min_vis = max((h - l) * 0.03, 1e-8)
        if body_height < min_vis:
            ax.plot([x - width / 2, x + width / 2], [c, c], color=edge, linewidth=1.3, zorder=3)
        else:
            rect = mpatches.Rectangle(
                (x - width / 2, body_bottom),
                width,
                body_height,
                facecolor=face,
                edgecolor=edge,
                linewidth=0.7,
                zorder=3,
            )
            ax.add_patch(rect)


def _style_axis(ax: plt.Axes, title: str) -> None:
    ax.set_facecolor(BG_COLOR)
    ax.set_title(title, fontsize=10.5, fontweight="bold", color=TEXT_COLOR, loc="left", pad=8)
    ax.grid(True, linestyle="--", linewidth=0.5, color=GRID_COLOR, alpha=0.85, zorder=0)
    ax.spines["top"].set_visible(False)
    ax.spines["left"].set_visible(False)
    ax.yaxis.tick_right()
    ax.tick_params(axis="both", labelsize=8.5, colors="#374151")


def _draw_segment_strip(ax: plt.Axes, segments: list[MarketSegment], n_bars: int) -> None:
    """Draw a subtle top regime-transition ribbon along the top edge of the chart."""
    if not segments or n_bars <= 0:
        return
    seg_colors = {
        "SPIKE_BULL": ("#DCFCE7", "#166534"),
        "TIGHT_BULL_CHANNEL": ("#D1FAE5", "#065F46"),
        "BROAD_BULL_CHANNEL": ("#ECFDF5", "#047857"),
        "SPIKE_BEAR": ("#FEE2E2", "#991B1B"),
        "TIGHT_BEAR_CHANNEL": ("#FECACA", "#991B1B"),
        "BROAD_BEAR_CHANNEL": ("#FEF2F2", "#B91C1C"),
        "TRADING_RANGE": ("#FEF3C7", "#92400E"),
    }
    for seg in segments:
        x0 = max(0, seg.start_idx) - 0.4
        x1 = min(n_bars - 1, seg.end_idx) + 0.4
        if x1 <= x0:
            continue
        bg, fg = seg_colors.get(seg.cycle, ("#F3F4F6", "#374151"))
        ax.axvspan(x0, x1, ymin=0.935, ymax=0.995, facecolor=bg, alpha=0.85, zorder=1)
        ax.axvline(x0, ymin=0.935, ymax=0.995, color="#D1D5DB", linewidth=0.7, zorder=2)
        if x1 - x0 >= 8:
            mid_x = 0.5 * (x0 + x1)
            ax.text(
                mid_x,
                0.965,
                seg.label_zh,
                transform=ax.get_xaxis_transform(),
                ha="center",
                va="center",
                fontsize=7.3,
                fontweight="bold",
                color=fg,
                zorder=9,
            )


def _draw_structural_lines(ax: plt.Axes, lines: list[StructuralLine]) -> bool:
    """Draw real swing-anchored structural lines; returns True if any line was drawn."""
    if not lines:
        return False
    style_map: dict[str, tuple[str, str, float]] = {
        "TRENDLINE": (TRENDLINE_COLOR, "-", 1.55),
        "CHANNEL_LINE": (CHANNEL_COLOR, "--", 1.3),
        "WEDGE_UPPER": (WEDGE_COLOR, "--", 1.45),
        "WEDGE_LOWER": (WEDGE_COLOR, "--", 1.45),
        "BREAKOUT_LEVEL": (BREAKOUT_COLOR, "-.", 1.35),
        "NECKLINE": (NECKLINE_COLOR, ":", 1.25),
    }
    seen_labels: set[str] = set()
    for ln in lines:
        col, ls, lw = style_map.get(ln.kind, (CHANNEL_COLOR, "--", 1.25))
        lbl = ln.label if ln.label and ln.label not in seen_labels else None
        if lbl:
            seen_labels.add(lbl)
        ax.plot(
            [ln.start_idx, ln.end_idx],
            [ln.start_price, ln.end_price],
            color=col,
            linestyle=ls,
            linewidth=lw,
            label=lbl,
            zorder=5,
        )
    return True


def _plot_macro_panel(ax: plt.Axes, df_htf: pd.DataFrame, snapshot: BPAStructureSnapshot) -> None:
    htf = df_htf.iloc[-120:].copy().reset_index(drop=True)
    ema = compute_ema(htf["close"], 20).to_numpy(dtype=float)
    _draw_candlesticks(ax, htf)
    ax.plot(np.arange(len(htf)), ema, color=EMA_COLOR, linewidth=1.3, label="EMA20", zorder=4)
    ax.axhline(snapshot.current_price, color="#6B7280", linestyle=":", linewidth=0.9, zorder=1)
    ax.set_xlim(-1.5, len(htf) + 2.5)
    _style_axis(
        ax,
        f"[1/3 MACRO] {snapshot.htf_timeframe} ({len(htf)} bars) | {snapshot.htf_market_cycle}",
    )
    ax.legend(loc="upper left", fontsize=8, frameon=True)


def _plot_context_panel(
    ax: plt.Axes,
    df_ltf_ctx: pd.DataFrame,
    snapshot: BPAStructureSnapshot,
) -> None:
    ltf = df_ltf_ctx.reset_index(drop=True)
    ema = compute_ema(ltf["close"], 20).to_numpy(dtype=float)
    n = len(ltf)
    _draw_candlesticks(ax, ltf)
    ax.plot(np.arange(n), ema, color=EMA_COLOR, linewidth=1.3, label="EMA20", zorder=4)

    y_vis_min = float(ltf["low"].min())
    y_vis_max = float(ltf["high"].max())
    atr_ref = max(float(snapshot.atr_20_ltf), 1e-6)
    y_pad = max((y_vis_max - y_vis_min) * 0.18, atr_ref * 2.5)

    # 1. Top regime-transition strip (left -> right causal story segments)
    _draw_segment_strip(ax, snapshot.segments, n)

    # 2. State-adaptive primary structure (NO unconditional 55-bar parallel channel on TR!)
    if snapshot.ltf_market_cycle == "TRADING_RANGE":
        tr_start = max(0, n - min(80, n))
        tr_rect = mpatches.Rectangle(
            (tr_start - 0.4, snapshot.range_low),
            (n - 1 - tr_start) + 0.8,
            max(snapshot.range_high - snapshot.range_low, 1e-6),
            facecolor="#FEF9C3",
            edgecolor="#9CA3AF",
            linestyle="-.",
            linewidth=1.1,
            alpha=0.14,
            zorder=1,
            label="TR 震荡区间框",
        )
        ax.add_patch(tr_rect)
        ax.axhline(snapshot.range_high, color="#6B7280", linestyle="-.", linewidth=1.05, alpha=0.85, zorder=4)
        ax.axhline(snapshot.range_low, color="#6B7280", linestyle="-.", linewidth=1.05, alpha=0.85, zorder=4)
        mid_lo = snapshot.range_low + 0.35 * (snapshot.range_high - snapshot.range_low)
        mid_hi = snapshot.range_low + 0.65 * (snapshot.range_high - snapshot.range_low)
        ax.axhspan(mid_lo, mid_hi, color="#FDE68A", alpha=0.22, zorder=1, label="区间中部禁追带")
    else:
        drew_real = _draw_structural_lines(ax, snapshot.structural_lines)
        if not drew_real:
            # Fallback to active_channel only in channel/spike regimes when <2 confirmed swings exist
            ch = snapshot.active_channel
            ax.plot(
                [ch.start_idx, ch.end_idx],
                [ch.upper_start, ch.upper_end],
                color=CHANNEL_COLOR,
                linestyle="--",
                linewidth=1.25,
                label=f"Channel ({ch.classification})",
                zorder=5,
            )
            ax.plot(
                [ch.start_idx, ch.end_idx],
                [ch.lower_start, ch.lower_end],
                color=CHANNEL_COLOR,
                linestyle="--",
                linewidth=1.25,
                zorder=5,
            )

    # 3. TTR / Barbwire no-trade zone box
    if snapshot.ttr_box is not None:
        tb_s, tb_e, tb_lo, tb_hi = snapshot.ttr_box
        ttr_patch = mpatches.Rectangle(
            (tb_s - 0.4, tb_lo),
            max(1.0, (tb_e - tb_s) + 0.8),
            max(tb_hi - tb_lo, 1e-6),
            facecolor="#9CA3AF",
            edgecolor="#4B5563",
            hatch="///",
            linewidth=1.0,
            alpha=0.22,
            zorder=2,
            label="TTR/铁丝网禁区",
        )
        ax.add_patch(ttr_patch)

    # 4. 20-bar MAG streak subtle span
    if snapshot.mag20_span is not None:
        ms, me = snapshot.mag20_span
        ax.axvspan(ms - 0.3, me + 0.3, ymin=0.0, ymax=0.04, color="#2563EB", alpha=0.45, zorder=2, label="20-MAG 均线缺口")

    # 5. Open gap magnet edges (up to 2 within visible range)
    visible_gaps = [g for g in snapshot.open_gap_edges if y_vis_min - y_pad <= g <= y_vis_max + y_pad][-2:]
    for idx_g, g_price in enumerate(visible_gaps):
        ax.axhline(
            g_price,
            color=GAP_COLOR,
            linestyle=":",
            linewidth=1.15,
            alpha=0.85,
            label="未补缺口" if idx_g == 0 else None,
            zorder=4,
        )

    # 6. Measured Moves (up to 2 nearest within visible price window)
    vis_mms = [
        mm
        for mm in snapshot.measured_moves
        if y_vis_min - y_pad <= mm.price <= y_vis_max + y_pad
    ]
    vis_mms.sort(key=lambda m: abs(m.price - snapshot.current_price))
    for idx_m, mm in enumerate(vis_mms[:2]):
        ax.axhline(
            mm.price,
            color=MM_COLOR,
            linestyle=(0, (3, 2)),
            linewidth=1.1,
            alpha=0.85,
            label=f"MM {mm.price:.2f}" if idx_m == 0 else None,
            zorder=4,
        )
        ax.text(
            n + 0.4,
            mm.price,
            f"MM {mm.price:.2f}",
            fontsize=7.2,
            color=MM_COLOR,
            va="center",
            fontweight="bold",
            bbox=dict(boxstyle="round,pad=0.12", facecolor="#FFFFFF", edgecolor=MM_COLOR, alpha=0.85, linewidth=0.5),
            zorder=8,
        )

    # 7. Climax bar markers
    for idx_c, cb in enumerate(snapshot.climax_bars):
        if 0 <= cb < n:
            is_bull_c = float(ltf["close"].iloc[cb]) >= float(ltf["open"].iloc[cb])
            cy = float(ltf["high"].iloc[cb]) + 0.35 * atr_ref if is_bull_c else float(ltf["low"].iloc[cb]) - 0.35 * atr_ref
            ax.scatter(
                [cb],
                [cy],
                marker="D",
                s=34,
                color="#DC2626" if is_bull_c else "#059669",
                zorder=8,
                label="高潮柱" if idx_c == 0 else None,
            )

    # 8. Overlay top candidate pattern key points & necklines
    palette = ["#D97706", "#7C3AED", "#0284C7"]
    for idx_p, pat in enumerate(snapshot.candidate_patterns[:3]):
        col = palette[idx_p % len(palette)]
        if pat.key_points:
            xs = [pt[0] for pt in pat.key_points]
            ys = [pt[1] for pt in pat.key_points]
            ax.plot(
                xs,
                ys,
                color=col,
                linewidth=1.45,
                linestyle="-",
                marker="o",
                markersize=4.5,
                zorder=6,
                label=pat.pattern_type,
            )
            for bx, by, lbl in pat.key_points:
                ax.annotate(
                    lbl,
                    xy=(bx, by),
                    xytext=(0, 6),
                    textcoords="offset points",
                    ha="center",
                    fontsize=7.4,
                    fontweight="bold",
                    color=col,
                    zorder=7,
                )
        if pat.neckline_price is not None and (y_vis_min - y_pad <= pat.neckline_price <= y_vis_max + y_pad):
            ax.axhline(pat.neckline_price, color=col, linestyle=":", linewidth=1.1, alpha=0.85, zorder=4)

    # Highlight Micro zoom box on Context chart
    micro_start = max(0, n - 32)
    ax.axvspan(micro_start - 0.5, n - 0.5, color="#DBEAFE", alpha=0.14, zorder=1)
    ax.set_xlim(-1.5, n + 7.5)
    flags = []
    if snapshot.is_barbwire:
        flags.append("BARBWIRE!")
    if snapshot.is_ttr_low_space:
        flags.append("TTR")
    if snapshot.is_mag_20_gap_bar:
        flags.append("MAG-20")
    if snapshot.has_trendline_break:
        flags.append("TLB")
    flag_str = f" | FLAGS: {','.join(flags)}" if flags else ""
    _style_axis(
        ax,
        f"[2/3 CONTEXT] {snapshot.symbol} ({snapshot.ltf_timeframe}, {n} bars) | Cycle: {snapshot.ltf_market_cycle} | {snapshot.always_in}{flag_str}",
    )
    ax.legend(loc="lower left", fontsize=7.2, frameon=True, ncol=2, framealpha=0.88)


def _plot_micro_panel(
    ax: plt.Axes,
    df_ltf_ctx: pd.DataFrame,
    snapshot: BPAStructureSnapshot,
    plan: Optional[PurePASetup] = None,
    micro_bars: int = 32,
) -> None:
    full_ema = compute_ema(df_ltf_ctx["close"], 20).to_numpy(dtype=float)
    n_total = len(df_ltf_ctx)
    start_idx = max(0, n_total - micro_bars)
    sub = df_ltf_ctx.iloc[start_idx:].copy().reset_index(drop=True)
    sub_ema = full_ema[start_idx:]
    m = len(sub)

    _draw_candlesticks(ax, sub)
    ax.plot(np.arange(m), sub_ema, color=EMA_COLOR, linewidth=1.6, label="EMA20", zorder=4)

    # Annotate bar-by-bar labels (B-15..B0), H1/H2/L1/L2 counts, and micro tags (ii/ioi)
    atr_pad = max(snapshot.atr_20_ltf * 0.25, 1e-6)
    bar_map = {b.bar_idx: b for b in snapshot.recent_bars}
    x_ticks = []
    x_tick_labels = []

    for local_i in range(m):
        abs_i = start_idx + local_i
        feat = bar_map.get(abs_i)
        if feat is not None:
            if local_i % 2 == 0 or feat.label in ("B0", "B-1", "B-2"):
                x_ticks.append(local_i)
                x_tick_labels.append(feat.label)

            if feat.bar_count_tag:
                is_h = feat.bar_count_tag.startswith("H")
                y_pos = sub["high"].iloc[local_i] + atr_pad if is_h else sub["low"].iloc[local_i] - atr_pad
                va = "bottom" if is_h else "top"
                color = "#047857" if is_h else "#B91C1C"
                ax.text(
                    local_i,
                    y_pos,
                    feat.bar_count_tag,
                    ha="center",
                    va=va,
                    fontsize=8.5,
                    fontweight="bold",
                    color=color,
                    bbox=dict(boxstyle="round,pad=0.15", facecolor="#F9FAFB", edgecolor=color, linewidth=0.7),
                    zorder=8,
                )

            combo = [t for t in feat.micro_tags if t in ("ii", "ioi", "oo")]
            if combo:
                ax.text(
                    local_i,
                    sub["low"].iloc[local_i] - atr_pad * 1.4,
                    "/".join(combo),
                    ha="center",
                    va="top",
                    fontsize=7.5,
                    fontweight="bold",
                    color="#7C3AED",
                    zorder=8,
                )

    # Optional approved trade plan overlay (Entry / SL / TP1 / TP2 zones)
    right_pad = 3.0
    if plan and plan.has_valid_setup and plan.entry_price and plan.stop_loss and plan.take_profit_1:
        right_pad = 9.5
        x0, x1 = m - 1, m + 8.5
        ax.axhline(plan.entry_price, color="#2563EB", linestyle="-", linewidth=1.2, zorder=6)
        ax.axhline(plan.stop_loss, color="#DC2626", linestyle="--", linewidth=1.2, zorder=6)
        ax.axhline(plan.take_profit_1, color="#059669", linestyle="--", linewidth=1.2, zorder=6)
        ax.fill_between([x0, x1], plan.entry_price, plan.take_profit_1, color="#10B981", alpha=0.16, zorder=2)
        ax.fill_between([x0, x1], plan.entry_price, plan.stop_loss, color="#EF4444", alpha=0.16, zorder=2)
        box_kw = dict(boxstyle="round,pad=0.18", facecolor="#FFFFFF", alpha=0.88, linewidth=0.6)
        ax.text(x0 + 0.5, plan.entry_price, f"ENTRY {plan.entry_price:.2f}", fontsize=7.8, color="#1D4ED8", va="center", fontweight="bold", bbox=dict(edgecolor="#2563EB", **box_kw), zorder=9)
        ax.text(x0 + 0.5, plan.stop_loss, f"SL {plan.stop_loss:.2f}", fontsize=7.8, color="#B91C1C", va="center", fontweight="bold", bbox=dict(edgecolor="#DC2626", **box_kw), zorder=9)
        ax.text(x0 + 0.5, plan.take_profit_1, f"TP1 {plan.take_profit_1:.2f}", fontsize=7.8, color="#047857", va="center", fontweight="bold", bbox=dict(edgecolor="#059669", **box_kw), zorder=9)

    ax.set_xticks(x_ticks)
    ax.set_xticklabels(x_tick_labels, fontsize=8)
    ax.set_xlim(-1.0, m + right_pad)
    count_info = f" | Count: {snapshot.latest_bar_count}" if snapshot.latest_bar_count else ""
    _style_axis(
        ax,
        f"[3/3 MICRO] Last {m} bars ({snapshot.ltf_timeframe}, B-15..B0){count_info}",
    )
    ax.legend(loc="upper left", fontsize=8, frameon=True)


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
    fig.tight_layout()
    fig.savefig(macro_path, facecolor=BG_COLOR)
    plt.close(fig)
    paths["macro"] = macro_path

    context_path = output_dir / f"{case_id}_2_context.png"
    fig, ax = plt.subplots(figsize=(12, 5.2), dpi=130)
    _plot_context_panel(ax, df_ltf_ctx, snapshot)
    fig.tight_layout()
    fig.savefig(context_path, facecolor=BG_COLOR)
    plt.close(fig)
    paths["context"] = context_path

    micro_path = output_dir / f"{case_id}_3_micro.png"
    fig, ax = plt.subplots(figsize=(11, 5.0), dpi=130)
    _plot_micro_panel(ax, df_ltf_ctx, snapshot, plan=plan)
    fig.tight_layout()
    fig.savefig(micro_path, facecolor=BG_COLOR)
    plt.close(fig)
    paths["micro"] = micro_path

    combined_path = output_dir / f"{case_id}_combined_pyramid.png"
    fig = plt.figure(figsize=(16.5, 10.6), dpi=130, facecolor=BG_COLOR)
    gs = fig.add_gridspec(2, 2, height_ratios=[1.0, 1.05], hspace=0.30, wspace=0.22)
    ax_macro = fig.add_subplot(gs[0, 0])
    ax_micro = fig.add_subplot(gs[0, 1])
    ax_context = fig.add_subplot(gs[1, :])

    _plot_macro_panel(ax_macro, df_htf, snapshot)
    _plot_micro_panel(ax_micro, df_ltf_ctx, snapshot, plan=plan)
    _plot_context_panel(ax_context, df_ltf_ctx, snapshot)

    fig.suptitle(
        f"Al Brooks PA Three-Scale Pyramid — {case_id}",
        fontsize=13,
        fontweight="bold",
        color=TEXT_COLOR,
        y=0.985,
    )
    fig.subplots_adjust(top=0.925, bottom=0.05, left=0.03, right=0.945)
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
            ax.plot([x1, x2], [y1, y2], color=col, linestyle="-", linewidth=1.6, alpha=0.92, zorder=9)
            ax.scatter([x1, x2], [y1, y2], color=col, marker="v", s=46, zorder=10)
            ax.text(
                0.5 * (x1 + x2),
                max(y1, y2) + pad,
                "[已验] 微双顶",
                ha="center",
                va="bottom",
                fontsize=7.6,
                fontweight="bold",
                color=col,
                bbox=dict(boxstyle="round,pad=0.16", facecolor="#FFF1F2", edgecolor=col, linewidth=0.8),
                zorder=11,
            )
        elif ann.type == "micro_double_bottom":
            (x1, y1), (x2, y2) = pts[0], pts[1]
            col = "#047857"
            ax.plot([x1, x2], [y1, y2], color=col, linestyle="-", linewidth=1.6, alpha=0.92, zorder=9)
            ax.scatter([x1, x2], [y1, y2], color=col, marker="^", s=46, zorder=10)
            ax.text(
                0.5 * (x1 + x2),
                min(y1, y2) - pad,
                "[已验] 微双底",
                ha="center",
                va="top",
                fontsize=7.6,
                fontweight="bold",
                color=col,
                bbox=dict(boxstyle="round,pad=0.16", facecolor="#ECFDF5", edgecolor=col, linewidth=0.8),
                zorder=11,
            )
        elif ann.type == "trendline":
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            is_validated = ann.sub_classification == "validated_trendline"
            col = "#7C3AED" if is_validated else "#9333EA"
            ls = "-" if is_validated else "-."
            lw = 1.7 if is_validated else 1.2
            # Project modestly forward to B0 (m - 1) if close
            slope = (ys[-1] - ys[0]) / max(xs[-1] - xs[0], 1e-9)
            x_end = min(m - 1, xs[-1] + 6)
            y_end = ys[0] + slope * (x_end - xs[0])
            ax.plot([xs[0], x_end], [ys[0], y_end], color=col, linestyle=ls, linewidth=lw, alpha=0.90, zorder=9)
            ax.scatter(xs, ys, color=col, marker="o", s=26, zorder=10)
            lbl = "[已验] 趋势线" if is_validated else "[候选] 趋势线"
            va = "top" if ann.anchors[0].field == "low" else "bottom"
            y_lbl = y_end - pad * 0.6 if va == "top" else y_end + pad * 0.6
            ax.text(
                x_end,
                y_lbl,
                lbl,
                ha="right",
                va=va,
                fontsize=7.4,
                fontweight="bold" if is_validated else "normal",
                color=col,
                bbox=dict(boxstyle="round,pad=0.15", facecolor="#F5F3FF", edgecolor=col, linewidth=0.7),
                zorder=11,
            )


def _plot_1h_drilldown_panel(
    ax: plt.Axes,
    df_1h: pd.DataFrame,
    snapshot_1h: BPAStructureSnapshot,
    htf_anchors: Optional[HTFAnchors] = None,
    plan: Optional[PurePASetup] = None,
    bars_to_show: int = 80,
    objective_facts: Optional[ObjectiveFactsBundle] = None,
    verified_annotations: Optional[list[VerifiedAnnotation]] = None,
) -> None:
    """Render UI-IMG-04: 1H drill-down chart with Layer-1A facts, Layer-1B candidates, Layer-2 verified & B-15..B0."""
    full_ema = compute_ema(df_1h["close"], 20).to_numpy(dtype=float)
    n_total = len(df_1h)
    start_idx = max(0, n_total - bars_to_show)
    sub = df_1h.iloc[start_idx:].copy().reset_index(drop=True)
    sub_ema = full_ema[start_idx:]
    m = len(sub)

    _draw_candlesticks(ax, sub)
    ax.plot(np.arange(m), sub_ema, color=EMA_COLOR, linewidth=1.45, label="1H EMA20", zorder=4)

    y_min_vis = float(sub["low"].min())
    y_max_vis = float(sub["high"].max())
    y_span = max(y_max_vis - y_min_vis, 1e-6)
    y_pad = max(y_span * 0.25, snapshot_1h.atr_20_ltf * 2.0, 1e-6)

    # 1H TTR / Barbwire box if present inside visible window
    if snapshot_1h.ttr_box is not None:
        tb_s, tb_e, tb_lo, tb_hi = snapshot_1h.ttr_box
        # Translate snapshot indices (relative to last context_bars) to local 1H indices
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
                    facecolor="#9CA3AF",
                    edgecolor="#4B5563",
                    hatch="///",
                    linewidth=0.9,
                    alpha=0.20,
                    zorder=2,
                    label="1H TTR 禁区",
                )
            )

    # Assemble unified horizontal levels: Layer 1A Deterministic Facts vs Layer 1B Deterministic Candidates
    level_items: list[PriceLevelItem] = []

    if objective_facts is not None:
        if objective_facts.pdh is not None and (y_min_vis - y_pad <= objective_facts.pdh <= y_max_vis + y_pad):
            level_items.append(
                PriceLevelItem(
                    price=objective_facts.pdh,
                    label=f"PDH {objective_facts.pdh:.2f}",
                    layer="LAYER_1A",
                    kind="FACT_PDH",
                    priority=1,
                )
            )
        if objective_facts.pdl is not None and (y_min_vis - y_pad <= objective_facts.pdl <= y_max_vis + y_pad):
            level_items.append(
                PriceLevelItem(
                    price=objective_facts.pdl,
                    label=f"PDL {objective_facts.pdl:.2f}",
                    layer="LAYER_1A",
                    kind="FACT_PDL",
                    priority=1,
                )
            )
        if objective_facts.pdc is not None and (y_min_vis - y_pad <= objective_facts.pdc <= y_max_vis + y_pad):
            level_items.append(
                PriceLevelItem(
                    price=objective_facts.pdc,
                    label=f"PDC {objective_facts.pdc:.2f}",
                    layer="LAYER_1A",
                    kind="FACT_PDC",
                    priority=2,
                )
            )
        or_fact = objective_facts.opening_range
        if or_fact.applicable and or_fact.high is not None and or_fact.low is not None:
            if y_min_vis - y_pad <= or_fact.high <= y_max_vis + y_pad:
                level_items.append(
                    PriceLevelItem(
                        price=or_fact.high,
                        label=f"OR_H {or_fact.high:.2f}",
                        layer="LAYER_1A",
                        kind="FACT_OR_HIGH",
                        priority=2,
                    )
                )
            if y_min_vis - y_pad <= or_fact.low <= y_max_vis + y_pad:
                level_items.append(
                    PriceLevelItem(
                        price=or_fact.low,
                        label=f"OR_L {or_fact.low:.2f}",
                        layer="LAYER_1A",
                        kind="FACT_OR_LOW",
                        priority=2,
                    )
                )
        for g in objective_facts.active_unfilled_gaps()[-2:]:
            edge = g.edge_low if g.direction == "UP" else g.edge_high
            if y_min_vis - y_pad <= edge <= y_max_vis + y_pad:
                g_tag = "Gap(T)" if g.status == "TOUCHED" else "Gap"
                level_items.append(
                    PriceLevelItem(
                        price=edge,
                        label=f"{g_tag} {edge:.2f}",
                        layer="LAYER_1A",
                        kind="FACT_GAP",
                        priority=2,
                    )
                )

    anchors: list[AnchorLine] = (htf_anchors.anchor_lines if htf_anchors else [])[:6]
    for anc in anchors:
        if y_min_vis - y_pad <= anc.price <= y_max_vis + y_pad:
            level_items.append(
                PriceLevelItem(
                    price=anc.price,
                    label=anc.label,
                    layer="LAYER_1B",
                    kind=anc.kind,
                    priority=anc.priority,
                )
            )

    merged_levels = merge_same_price_levels(
        level_items,
        atr=snapshot_1h.atr_20_ltf,
        current_price=snapshot_1h.current_price,
        tol_atr=0.12,
        max_layer1a=4,
        max_layer1b=3 if objective_facts is not None else 6,
    )

    color_map = {
        # Layer 1A: Deterministic Facts (crisp solid lines)
        "FACT_PDH": "#1E293B",
        "FACT_PDL": "#1E293B",
        "FACT_PDC": "#475569",
        "FACT_OR_HIGH": "#0F766E",
        "FACT_OR_LOW": "#0F766E",
        "FACT_GAP": "#B45309",
        # Layer 1B: Deterministic Candidates (lighter dashed overlays)
        "1D_EMA20": "#2563EB",
        "1D_TR_HIGH": "#6B7280",
        "1D_TR_LOW": "#6B7280",
        "1D_TR_MID": "#D97706",
        "1D_BO_POINT": BREAKOUT_COLOR,
        "1D_MM_TARGET": MM_COLOR,
        "1D_GAP_EDGE": GAP_COLOR,
        "1D_MAJOR_HL": "#059669",
        "1D_MAJOR_LH": "#DC2626",
    }
    visible_items: list[tuple[float, PriceLevelItem]] = [(lv.price, lv) for lv in merged_levels]
    for orig_y, adj_y, lv in _spread_y_positions(visible_items, min_gap=y_span * 0.055):
        col = color_map.get(lv.kind, HTF_ANCHOR_COLOR)
        is_fact = lv.layer == "LAYER_1A"
        if is_fact:
            ls = "-"
            lw = 1.35 if lv.priority == 1 else 1.15
            alpha = 0.92
            bg_face = "#FEF3C7" if lv.kind == "FACT_GAP" else ("#CCFBF1" if lv.kind.startswith("FACT_OR") else "#F1F5F9")
            fw = "bold"
            z_line = 6
        else:
            ls = "--" if lv.priority == 1 else "-."
            lw = 1.15 if lv.priority == 1 else 0.95
            alpha = 0.76
            bg_face = "#FFFFFF"
            fw = "normal"
            z_line = 5
        ax.axhline(orig_y, color=col, linestyle=ls, linewidth=lw, alpha=alpha, zorder=z_line)
        ax.text(
            m + 0.6,
            adj_y,
            lv.label,
            fontsize=7.4,
            fontweight=fw,
            color=col,
            va="center",
            bbox=dict(
                boxstyle="round,pad=0.14",
                facecolor=bg_face,
                edgecolor=col,
                alpha=0.92,
                linewidth=0.85 if is_fact else 0.55,
            ),
            zorder=9,
        )

    # Compact Layer-1A ADR / CME roll-window provenance badge in top-right
    if objective_facts is not None:
        badge_parts: list[str] = []
        if objective_facts.adr_20 is not None and objective_facts.today_range_pct_of_adr is not None:
            badge_parts.append(
                f"ADR20({objective_facts.adr_session_mode})={objective_facts.adr_20:.2f} "
                f"({objective_facts.today_range_pct_of_adr * 100:.0f}%)"
            )
        if objective_facts.is_cme_roll_window:
            badge_parts.append("⚠ CME换月周")
        if badge_parts:
            badge_col = "#B45309" if objective_facts.is_cme_roll_window else "#334155"
            badge_bg = "#FEF3C7" if objective_facts.is_cme_roll_window else "#F8FAFC"
            ax.text(
                0.99,
                0.97,
                " | ".join(badge_parts),
                transform=ax.transAxes,
                ha="right",
                va="top",
                fontsize=7.5,
                fontweight="bold" if objective_facts.is_cme_roll_window else "normal",
                color=badge_col,
                bbox=dict(boxstyle="round,pad=0.20", facecolor=badge_bg, edgecolor=badge_col, linewidth=0.7),
                zorder=10,
            )

    # Annotate recent B-15..B0 coordinates & H1-H3/L1-L3 counts
    atr_pad = max(snapshot_1h.atr_20_ltf * 0.30, 1e-6)
    x_ticks: list[int] = []
    x_tick_labels: list[str] = []
    for feat in snapshot_1h.recent_bars:
        offset = 0 if feat.label == "B0" else int(feat.label.split("-")[1])
        local_i = (m - 1) - offset
        if local_i < 0 or local_i >= m:
            continue
        if offset % 3 == 0 or feat.label in ("B0", "B-1", "B-2"):
            x_ticks.append(local_i)
            x_tick_labels.append(feat.label)
        if feat.bar_count_tag:
            is_h = feat.bar_count_tag.startswith("H")
            y_pos = float(sub["high"].iloc[local_i]) + atr_pad if is_h else float(sub["low"].iloc[local_i]) - atr_pad
            va = "bottom" if is_h else "top"
            col = "#047857" if is_h else "#B91C1C"
            ax.text(
                local_i,
                y_pos,
                feat.bar_count_tag,
                ha="center",
                va=va,
                fontsize=8.0,
                fontweight="bold",
                color=col,
                bbox=dict(boxstyle="round,pad=0.14", facecolor="#F9FAFB", edgecolor=col, linewidth=0.6),
                zorder=8,
            )

    # Layer 2 Verified Annotations (drawn ONLY when PASS + CLEAR + drawable)
    _draw_verified_layer2_annotations(ax, m, verified_annotations, snapshot_1h.atr_20_ltf)

    if plan and plan.has_valid_setup:
        entry_ref = plan.effective_entry_ref()
        if entry_ref and plan.stop_loss and plan.take_profit_1:
            ax.axhline(entry_ref, color="#2563EB", linestyle="-", linewidth=1.2, zorder=6)
            ax.axhline(plan.stop_loss, color="#DC2626", linestyle="--", linewidth=1.2, zorder=6)
            ax.axhline(plan.take_profit_1, color="#059669", linestyle="--", linewidth=1.2, zorder=6)

    if x_ticks:
        ax.set_xticks(x_ticks)
        ax.set_xticklabels(x_tick_labels, fontsize=8)
    ax.set_xlim(-1.5, m + 15.0)
    htf_note = f" | 1D={htf_anchors.htf_1d_cycle}" if htf_anchors else ""
    count_note = f" | Count={snapshot_1h.latest_bar_count}" if snapshot_1h.latest_bar_count else ""
    _style_axis(
        ax,
        f"[4/4 1H DRILL-DOWN] {snapshot_1h.symbol} (1H, {m} bars) | 1H={snapshot_1h.ltf_market_cycle}{htf_note}{count_note}",
    )
    ax.legend(loc="upper left", fontsize=8, frameon=True)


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
        _plot_macro_panel(ax, df_1w, snapshot_1d)
        if htf_anchors is not None:
            bc = htf_anchors.benchmark_context
            vix_s = f" VIX={bc.vix_close:.1f}" if bc.vix_close is not None else ""
            ax.text(
                0.99,
                0.96,
                f"SPY:{bc.spy_cycle} | QQQ:{bc.qqq_cycle}{vix_s}",
                transform=ax.transAxes,
                ha="right",
                va="top",
                fontsize=7.5,
                color="#374151",
                bbox=dict(boxstyle="round,pad=0.2", facecolor="#F3F4F6", edgecolor="#D1D5DB"),
            )
        fig.tight_layout()
        fig.savefig(p_1w, facecolor=BG_COLOR)
        plt.close(fig)
        created.append(p_1w)

        # UI-IMG-02: 02_1d_context.png (1500 x 700 @ 150 DPI)
        p_1d_ctx = output_dir / f"{case_id}_02_1d_context.png"
        fig, ax = plt.subplots(figsize=(1500 / 150, 700 / 150), dpi=150)
        _plot_context_panel(ax, df_1d_ctx, snapshot_1d)
        y_lo_1d = float(df_1d_ctx["low"].min())
        y_hi_1d = float(df_1d_ctx["high"].max())
        pad_1d = max((y_hi_1d - y_lo_1d) * 0.15, snapshot_1d.atr_20_ltf * 2.0, 1e-6)
        # On-demand 50% PB (never blindly plotted outside active pullbacks!)
        if should_plot_pb50(snapshot_1d) and snapshot_1d.pb_50_price is not None:
            ax.axhline(
                snapshot_1d.pb_50_price,
                color=HTF_ANCHOR_COLOR,
                linestyle=":",
                linewidth=1.15,
                alpha=0.88,
                label=f"50%PB {snapshot_1d.pb_50_price:.2f}",
            )
        if snapshot_1d.major_hl_price is not None and (y_lo_1d - pad_1d <= snapshot_1d.major_hl_price <= y_hi_1d + pad_1d):
            ax.axhline(
                snapshot_1d.major_hl_price,
                color="#059669",
                linestyle="-.",
                linewidth=1.0,
                alpha=0.75,
                label=f"MHL {snapshot_1d.major_hl_price:.2f}",
            )
        if snapshot_1d.major_lh_price is not None and (y_lo_1d - pad_1d <= snapshot_1d.major_lh_price <= y_hi_1d + pad_1d):
            ax.axhline(
                snapshot_1d.major_lh_price,
                color="#DC2626",
                linestyle="-.",
                linewidth=1.0,
                alpha=0.75,
                label=f"MLH {snapshot_1d.major_lh_price:.2f}",
            )
        ax.legend(loc="lower left", fontsize=7.2, frameon=True, ncol=2, framealpha=0.88)
        fig.tight_layout()
        fig.savefig(p_1d_ctx, facecolor=BG_COLOR)
        plt.close(fig)
        created.append(p_1d_ctx)

        # UI-IMG-03: 03_1d_micro.png (1400 x 640 @ 150 DPI)
        p_1d_mic = output_dir / f"{case_id}_03_1d_micro.png"
        fig, ax = plt.subplots(figsize=(1400 / 150, 640 / 150), dpi=150)
        _plot_micro_panel(ax, df_1d_ctx, snapshot_1d)
        if (not snapshot_1d.is_etf) and snapshot_1d.days_to_earnings is not None:
            d_e = snapshot_1d.days_to_earnings
            badge_col = "#DC2626" if -1 <= d_e <= 3 else "#2563EB"
            ax.text(
                0.99,
                0.96,
                f"Earnings: T{d_e:+d}d",
                transform=ax.transAxes,
                ha="right",
                va="top",
                fontsize=8.0,
                fontweight="bold",
                color=badge_col,
                bbox=dict(boxstyle="round,pad=0.22", facecolor="#FFFFFF", edgecolor=badge_col),
            )
        fig.tight_layout()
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
        )
        fig.tight_layout()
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
        fig.tight_layout()
        fig.savefig(output_path, facecolor=BG_COLOR)
    finally:
        plt.close(fig)
    if not output_path.exists() or output_path.stat().st_size <= 10_240:
        raise RuntimeError(f"Verified 1H chart failed size check: {output_path}")
    return output_path


# ==============================================================================
# Phase 2 (Hybrid): Unbiased Clean Vision Input + Post-Analysis LLM Live Chart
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
    ax.plot(np.arange(m), sub_ema, color=EMA_COLOR, linewidth=1.45, label="EMA20", zorder=4)

    if swing_points:
        sx = [pt[0] for pt in swing_points if 0 <= pt[0] < m]
        sy = [pt[1] for pt in swing_points if 0 <= pt[0] < m]
        if sx:
            ax.scatter(sx, sy, s=16, color="#6B7280", alpha=0.55, zorder=5)

    # Uniform relative B-k x-axis ticks so LLM can reference exact bar_offset coordinates
    step = 10 if m >= 60 else 5
    x_ticks: list[int] = []
    x_labels: list[str] = []
    for loc_i in range(m):
        offset = (m - 1) - loc_i
        if offset == 0 or offset == 5 or (offset % step == 0):
            x_ticks.append(loc_i)
            x_labels.append("B0" if offset == 0 else f"B-{offset}")
    ax.set_xticks(x_ticks)
    ax.set_xticklabels(x_labels, fontsize=8)
    ax.set_xlim(-1.5, m + 3.0)
    _style_axis(ax, title)
    ax.legend(loc="upper left", fontsize=8, frameon=True)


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
    _plot_clean_bare_panel(ax, df_1w, f"[CLEAN 1W] {snapshot_1d.symbol} (Weekly, EMA20)", bars_to_show=100)
    fig.tight_layout()
    fig.savefig(p_1w, facecolor=BG_COLOR)
    plt.close(fig)
    paths["1w_macro"] = p_1w

    p_1d = output_dir / f"{case_id}_clean_1d.png"
    df_1d_ctx = df_1d.iloc[-140:].copy().reset_index(drop=True)
    sw_1d = [(s.bar_idx - max(0, len(df_1d_ctx) - 100), s.price) for s in snapshot_1d.meso_swings]
    fig, ax = plt.subplots(figsize=(1500 / 150, 700 / 150), dpi=150)
    _plot_clean_bare_panel(
        ax,
        df_1d_ctx,
        f"[CLEAN 1D] {snapshot_1d.symbol} (Daily, B-k coordinates)",
        bars_to_show=100,
        swing_points=sw_1d,
    )
    fig.tight_layout()
    fig.savefig(p_1d, facecolor=BG_COLOR)
    plt.close(fig)
    paths["1d_ctx"] = p_1d

    p_1h = output_dir / f"{case_id}_clean_1h.png"
    df_1h_ctx = df_1h.iloc[-140:].copy().reset_index(drop=True)
    sw_1h = [(s.bar_idx - max(0, len(df_1h_ctx) - 80), s.price) for s in snapshot_1h.meso_swings]
    fig, ax = plt.subplots(figsize=(1600 / 150, 760 / 150), dpi=150)
    _plot_clean_bare_panel(
        ax,
        df_1h_ctx,
        f"[CLEAN 1H] {snapshot_1h.symbol} (1H, B-k coordinates for live annotation)",
        bars_to_show=80,
        swing_points=sw_1h,
    )
    fig.tight_layout()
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
    ax.plot(np.arange(m), sub_ema, color=EMA_COLOR, linewidth=1.6, label="EMA20", zorder=4)

    ax.axhline(
        initial_invalidation_level,
        color="#991B1B",
        linestyle="-",
        linewidth=1.7,
        label=f"Init Invalidation {initial_invalidation_level:.2f}",
        zorder=5,
    )
    swing_tag = "MHL" if direction.upper() == "LONG" else "MLH"
    ax.axhline(
        current_major_swing_level,
        color="#F97316",
        linestyle="--",
        linewidth=1.7,
        label=f"Current {swing_tag} {current_major_swing_level:.2f}",
        zorder=5,
    )

    marker_color = "#DC2626" if severity.upper() == "RED" else "#EA580C"
    price_span = max(float(sub["high"].max() - sub["low"].min()), 1e-6)
    pad = price_span * 0.05
    for abs_idx in highlight_indices or [n_total - 1]:
        local_i = abs_idx - start_idx
        if 0 <= local_i < m:
            if direction.upper() == "LONG":
                y_mark = float(sub["high"].iloc[local_i]) + pad
                marker = "v"
            else:
                y_mark = float(sub["low"].iloc[local_i]) - pad
                marker = "^"
            ax.scatter(
                [local_i],
                [y_mark],
                color=marker_color,
                marker=marker,
                s=110,
                zorder=8,
                label=f"Trigger ({inv_rule_id})" if abs_idx == (highlight_indices or [n_total - 1])[0] else None,
            )

    ax.set_xlim(-1.5, m + 2.5)
    _style_axis(
        ax,
        f"[UI-IMG-05 | {severity}] {symbol} {direction} ({timeframe}) — {inv_rule_id}",
    )
    ax.legend(loc="upper left", fontsize=8.0, frameon=True, ncol=2)
    fig.tight_layout()
    fig.savefig(output_path, facecolor=BG_COLOR)
    plt.close(fig)
    return output_path
