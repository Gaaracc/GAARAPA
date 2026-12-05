"""Three-Scale Al Brooks Chart Pyramid Renderer (Macro / Context / Micro).

Uses headless Matplotlib (Agg) to render crisp, high-contrast bare candlestick
charts with deterministic Layer-1 geometry overlays (EMA20, channel bounds,
swing markers, pattern necklines, B-15..B0 coordinates, and H1/H2/L1/L2 tags).
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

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
from src.schemas import AnchorLine, BPAStructureSnapshot, HTFAnchors, PurePASetup

# High-contrast clean light theme modeled after Al Brooks' chart aesthetic
BG_COLOR = "#FFFFFF"
GRID_COLOR = "#E5E7EB"
BULL_FILL = "#10B981"
BULL_EDGE = "#047857"
BEAR_FILL = "#EF4444"
BEAR_EDGE = "#B91C1C"
EMA_COLOR = "#2563EB"
CHANNEL_COLOR = "#6366F1"
NECKLINE_COLOR = "#D97706"
HTF_ANCHOR_COLOR = "#7C3AED"
TEXT_COLOR = "#111827"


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
    ax.set_title(title, fontsize=11, fontweight="bold", color=TEXT_COLOR, loc="left", pad=8)
    ax.grid(True, linestyle="--", linewidth=0.5, color=GRID_COLOR, alpha=0.85, zorder=0)
    ax.spines["top"].set_visible(False)
    ax.spines["left"].set_visible(False)
    ax.yaxis.tick_right()
    ax.tick_params(axis="both", labelsize=8.5, colors="#374151")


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

    # Overlay fitted channel lines
    ch = snapshot.active_channel
    ax.plot(
        [ch.start_idx, ch.end_idx],
        [ch.upper_start, ch.upper_end],
        color=CHANNEL_COLOR,
        linestyle="--",
        linewidth=1.35,
        label=f"Channel ({ch.classification})",
        zorder=5,
    )
    ax.plot(
        [ch.start_idx, ch.end_idx],
        [ch.lower_start, ch.lower_end],
        color=CHANNEL_COLOR,
        linestyle="--",
        linewidth=1.35,
        zorder=5,
    )

    # Overlay Trading Range extremes if in TR
    if snapshot.ltf_market_cycle == "TRADING_RANGE":
        ax.axhline(snapshot.range_high, color="#9CA3AF", linestyle="-.", linewidth=1.0, alpha=0.8)
        ax.axhline(snapshot.range_low, color="#9CA3AF", linestyle="-.", linewidth=1.0, alpha=0.8)
        mid_lo = snapshot.range_low + 0.35 * (snapshot.range_high - snapshot.range_low)
        mid_hi = snapshot.range_low + 0.65 * (snapshot.range_high - snapshot.range_low)
        ax.axhspan(mid_lo, mid_hi, color="#FDE68A", alpha=0.18, zorder=1, label="TR Mid-Zone (No Chase)")

    # Overlay top candidate pattern key points & necklines
    palette = ["#D97706", "#7C3AED", "#0284C7"]
    for idx_p, pat in enumerate(snapshot.candidate_patterns[:3]):
        col = palette[idx_p % len(palette)]
        if pat.key_points:
            xs = [pt[0] for pt in pat.key_points]
            ys = [pt[1] for pt in pat.key_points]
            ax.plot(xs, ys, color=col, linewidth=1.4, linestyle="-", marker="o", markersize=4.5, zorder=6, label=pat.pattern_type)
            for bx, by, lbl in pat.key_points:
                ax.annotate(
                    lbl,
                    xy=(bx, by),
                    xytext=(0, 6),
                    textcoords="offset points",
                    ha="center",
                    fontsize=7.5,
                    fontweight="bold",
                    color=col,
                    zorder=7,
                )
        if pat.neckline_price is not None:
            ax.axhline(pat.neckline_price, color=col, linestyle=":", linewidth=1.1, alpha=0.85, zorder=4)

    # Highlight Micro zoom box on Context chart
    micro_start = max(0, n - 32)
    ax.axvspan(micro_start - 0.5, n - 0.5, color="#DBEAFE", alpha=0.16, zorder=1)
    ax.set_xlim(-1.5, n + 4.0)
    flags = []
    if snapshot.is_barbwire:
        flags.append("BARBWIRE!")
    if snapshot.is_mag_20_gap_bar:
        flags.append("MAG-20")
    flag_str = f" | FLAGS: {','.join(flags)}" if flags else ""
    _style_axis(
        ax,
        f"[2/3 CONTEXT] {snapshot.symbol} ({snapshot.ltf_timeframe}, {n} bars) | Cycle: {snapshot.ltf_market_cycle} | {snapshot.always_in}{flag_str}",
    )
    ax.legend(loc="upper left", fontsize=7.5, frameon=True, ncol=2)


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

            # Bar count label above/below bar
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

            # Micro combo tags (ii / ioi / oo)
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
        # Shaded reward / risk boxes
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

    # 1. Individual high-res panels for multimodal LLM vision precision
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

    # 2. Combined 3-in-1 review sheet for human visual inspection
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


def _plot_1h_drilldown_panel(
    ax: plt.Axes,
    df_1h: pd.DataFrame,
    snapshot_1h: BPAStructureSnapshot,
    htf_anchors: Optional[HTFAnchors] = None,
    plan: Optional[PurePASetup] = None,
    bars_to_show: int = 80,
) -> None:
    """Render UI-IMG-04: 1H drill-down chart with projected 1D anchors & B-15..B0 coordinates."""
    full_ema = compute_ema(df_1h["close"], 20).to_numpy(dtype=float)
    n_total = len(df_1h)
    start_idx = max(0, n_total - bars_to_show)
    sub = df_1h.iloc[start_idx:].copy().reset_index(drop=True)
    sub_ema = full_ema[start_idx:]
    m = len(sub)

    _draw_candlesticks(ax, sub)
    ax.plot(np.arange(m), sub_ema, color=EMA_COLOR, linewidth=1.45, label="1H EMA20", zorder=4)

    # Project up to 8 1D structural anchors onto 1H price axis
    anchors: list[AnchorLine] = (htf_anchors.anchor_lines if htf_anchors else [])[:8]
    y_min_vis = float(sub["low"].min())
    y_max_vis = float(sub["high"].max())
    y_pad = max((y_max_vis - y_min_vis) * 0.25, snapshot_1h.atr_20_ltf * 2.0, 1e-6)

    for anc in anchors:
        # Only draw anchors reasonably close to the visible 1H price range so Y-axis stays readable
        if anc.price < y_min_vis - y_pad or anc.price > y_max_vis + y_pad:
            continue
        is_structural = anc.kind in (
            "1D_CHANNEL_UPPER",
            "1D_CHANNEL_LOWER",
            "1D_EMA20",
            "1D_PB_50",
            "1D_PB_618",
            "1D_MAJOR_HL",
            "1D_MAJOR_LH",
        )
        col = HTF_ANCHOR_COLOR if is_structural else NECKLINE_COLOR
        lw = 1.45 if anc.priority == 1 else 1.0
        ls = "--" if is_structural else "-."
        ax.axhline(anc.price, color=col, linestyle=ls, linewidth=lw, alpha=0.88, zorder=5)
        ax.text(
            m + 0.6,
            anc.price,
            anc.label,
            fontsize=7.6,
            fontweight="bold" if anc.priority == 1 else "normal",
            color=col,
            va="center",
            bbox=dict(boxstyle="round,pad=0.14", facecolor="#FFFFFF", edgecolor=col, alpha=0.88, linewidth=0.6),
            zorder=9,
        )

    # Annotate recent B-15..B0 coordinates & H1-H3/L1-L3 counts
    atr_pad = max(snapshot_1h.atr_20_ltf * 0.30, 1e-6)
    # Map recent_bars by relative offset from end of df_1h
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

    if plan and plan.has_valid_setup:
        entry_ref = plan.effective_entry_ref()
        if entry_ref and plan.stop_loss and plan.take_profit_1:
            ax.axhline(entry_ref, color="#2563EB", linestyle="-", linewidth=1.2, zorder=6)
            ax.axhline(plan.stop_loss, color="#DC2626", linestyle="--", linewidth=1.2, zorder=6)
            ax.axhline(plan.take_profit_1, color="#059669", linestyle="--", linewidth=1.2, zorder=6)

    if x_ticks:
        ax.set_xticks(x_ticks)
        ax.set_xticklabels(x_tick_labels, fontsize=8)
    ax.set_xlim(-1.5, m + 12.5)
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
        if snapshot_1d.pb_50_price is not None:
            ax.axhline(snapshot_1d.pb_50_price, color=HTF_ANCHOR_COLOR, linestyle=":", linewidth=1.1, alpha=0.85, label=f"50%PB {snapshot_1d.pb_50_price:.2f}")
        if snapshot_1d.major_hl_price is not None:
            ax.axhline(snapshot_1d.major_hl_price, color="#059669", linestyle="-.", linewidth=1.0, alpha=0.75, label=f"MHL {snapshot_1d.major_hl_price:.2f}")
        if snapshot_1d.major_lh_price is not None:
            ax.axhline(snapshot_1d.major_lh_price, color="#DC2626", linestyle="-.", linewidth=1.0, alpha=0.75, label=f"MLH {snapshot_1d.major_lh_price:.2f}")
        ax.legend(loc="upper left", fontsize=7.2, frameon=True, ncol=2)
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
        _plot_1h_drilldown_panel(ax, df_1h, snapshot_1h, htf_anchors=htf_anchors, plan=plan)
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
        # ERR-F03-005: Clean up partial artifacts on error
        for path in created:
            try:
                if path.exists():
                    path.unlink()
            except OSError:
                pass
        raise RuntimeError(f"[ERR-F03-005] 4-scale chart rendering failed: {exc}") from exc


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

    # Dark red solid line: initial_invalidation_level
    ax.axhline(
        initial_invalidation_level,
        color="#991B1B",
        linestyle="-",
        linewidth=1.7,
        label=f"Init Invalidation {initial_invalidation_level:.2f}",
        zorder=5,
    )
    # Bright orange dashed line: current_major_swing_level (MHL / MLH)
    swing_tag = "MHL" if direction.upper() == "LONG" else "MLH"
    ax.axhline(
        current_major_swing_level,
        color="#F97316",
        linestyle="--",
        linewidth=1.7,
        label=f"Current {swing_tag} {current_major_swing_level:.2f}",
        zorder=5,
    )

    # Highlight triggering bar(s) with prominent red/orange triangle marker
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
