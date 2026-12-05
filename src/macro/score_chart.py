"""0-Token Matplotlib Trend Chart Renderer for US Equity Macro Quantitative Scores.

Renders a crisp 2-panel institutional trend chart from persisted TBL-04
(`macro_state_snapshots`) quantitative scores:
- Panel 1 (Top): Composite Macro Score [-10, +10] with RISK_ON (>=+2.2) /
  MIXED / RISK_OFF (<=-2.2) regime shading and latest/min/max callouts.
- Panel 2 (Bottom): Component breakdown curves (Market / Fed / News).

Auto-detects CJK fonts on Windows/macOS/Linux (falling back cleanly to English
labels when no CJK font is installed so charts never render tofu boxes).
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

if "MPLCONFIGDIR" not in os.environ:
    _cache_dir = Path(__file__).resolve().parents[2] / ".cache" / "matplotlib"
    _cache_dir.mkdir(parents=True, exist_ok=True)
    os.environ["MPLCONFIGDIR"] = str(_cache_dir)

import matplotlib

matplotlib.use("Agg")

import matplotlib.dates as mdates
import matplotlib.font_manager as fm
import matplotlib.pyplot as plt
import numpy as np

from src.delivery.formatter import escape_html
from src.macro.models import MacroStateBoard

UTC = timezone.utc

_CJK_FONT_CANDIDATES: tuple[str, ...] = (
    "Microsoft YaHei",
    "SimHei",
    "PingFang SC",
    "Hiragino Sans GB",
    "Noto Sans CJK SC",
    "Noto Sans SC",
    "WenQuanYi Micro Hei",
    "Source Han Sans SC",
)

_BIAS_SHORT_ZH: dict[str, str] = {
    "RISK_ON": "🟢 偏多顺风",
    "RISK_OFF": "🔴 偏空避险",
    "MIXED": "🟡 多空交织",
    "EVENT_PENDING": "⏳ 重磅事件前",
    "NEUTRAL": "⚪ 中性",
}

_WINDOW_RE = re.compile(r"^(\d+)([hdwm])$", re.IGNORECASE)


@dataclass(frozen=True)
class MacroScorePoint:
    snapshot_version: int
    updated_at_utc: datetime
    net_bias: str
    total_score: float
    market_score: Optional[float] = None
    fed_score: Optional[float] = None
    events_score: Optional[float] = None
    ai_calibration: Optional[float] = None


def parse_macro_chart_window(raw_arg: str = "") -> tuple[Optional[timedelta], str]:
    """Parse user window spec like `24h`, `3d`, `7d`, `30d`, `all` into `(delta, label_zh)`."""
    arg = (raw_arg or "").strip().lower()
    if not arg:
        return timedelta(hours=72), "近 72 小时"
    if arg in ("all", "全部", "max"):
        return None, "全部历史"
    if arg in ("today", "今天", "1d", "24h"):
        return timedelta(hours=24), "近 24 小时"
    if arg in ("week", "1w", "7d"):
        return timedelta(days=7), "近 7 天"
    if arg in ("month", "1m", "30d"):
        return timedelta(days=30), "近 30 天"

    m = _WINDOW_RE.match(arg)
    if m:
        num = int(m.group(1))
        unit = m.group(2).lower()
        if unit == "h":
            hrs = max(1, min(num, 24 * 90))
            return timedelta(hours=hrs), f"近 {hrs} 小时"
        if unit == "d":
            days = max(1, min(num, 90))
            return timedelta(days=days), f"近 {days} 天"
        if unit == "w":
            weeks = max(1, min(num, 12))
            return timedelta(weeks=weeks), f"近 {weeks} 周"
        if unit == "m":
            days = max(1, min(num * 30, 90))
            return timedelta(days=days), f"近 {days} 天"

    return timedelta(hours=72), "近 72 小时"


def extract_score_points(boards: list[MacroStateBoard]) -> list[MacroScorePoint]:
    """Extract chronologically ordered quantitative macro score points from persisted snapshots."""
    pts: list[MacroScorePoint] = []
    for b in boards:
        meta = b.analysis_meta if isinstance(b.analysis_meta, dict) else {}
        q = meta.get("quant_score") if isinstance(meta.get("quant_score"), dict) else None
        if not q or q.get("total_score") is None:
            continue
        try:
            total = float(q["total_score"])
        except (TypeError, ValueError):
            continue

        def _opt_float(key: str) -> Optional[float]:
            val = q.get(key)
            if val is None:
                return None
            try:
                return float(val)
            except (TypeError, ValueError):
                return None

        ts = b.updated_at_utc
        ts = ts.replace(tzinfo=UTC) if ts.tzinfo is None else ts.astimezone(UTC)
        pts.append(
            MacroScorePoint(
                snapshot_version=int(b.snapshot_version),
                updated_at_utc=ts,
                net_bias=str(b.net_bias),
                total_score=total,
                market_score=_opt_float("market_score"),
                fed_score=_opt_float("fed_score"),
                events_score=_opt_float("events_score"),
                ai_calibration=_opt_float("ai_calibration"),
            )
        )
    pts.sort(key=lambda p: (p.updated_at_utc, p.snapshot_version))
    return pts


def _find_true_gaps(
    points: list[MacroScorePoint],
    gap_hours: float = 2.0,
) -> set[tuple[datetime, datetime]]:
    """Detect genuine offline/no-snapshot gaps on raw un-downsampled snapshots."""
    gap_sec = gap_hours * 3600.0
    true_gaps: set[tuple[datetime, datetime]] = set()
    for i in range(1, len(points)):
        dt_sec = (points[i].updated_at_utc - points[i - 1].updated_at_utc).total_seconds()
        if dt_sec > gap_sec:
            true_gaps.add((points[i - 1].updated_at_utc, points[i].updated_at_utc))
    return true_gaps


def _downsample_preserving_extrema(
    points: list[MacroScorePoint],
    max_points: int = 180,
    gap_hours: float = 2.0,
    jump_threshold: float = 0.8,
) -> list[MacroScorePoint]:
    """Downsample long history while strictly keeping extrema, jump edges, and true gap boundaries."""
    n = len(points)
    if n <= max_points:
        return points
    keep_idx: set[int] = {0, n - 1}
    min_i = min(range(n), key=lambda i: points[i].total_score)
    max_i = max(range(n), key=lambda i: points[i].total_score)
    keep_idx.add(min_i)
    keep_idx.add(max_i)

    gap_sec = gap_hours * 3600.0
    for i in range(1, n):
        p_prev, p_cur = points[i - 1], points[i]
        dt_sec = (p_cur.updated_at_utc - p_prev.updated_at_utc).total_seconds()
        d_total = abs(p_cur.total_score - p_prev.total_score)
        d_mkt = (
            abs(p_cur.market_score - p_prev.market_score)
            if (p_cur.market_score is not None and p_prev.market_score is not None)
            else 0.0
        )
        d_evt = (
            abs(p_cur.events_score - p_prev.events_score)
            if (p_cur.events_score is not None and p_prev.events_score is not None)
            else 0.0
        )
        if dt_sec > gap_sec or d_total >= jump_threshold or d_mkt >= 1.5 or d_evt >= 2.0:
            keep_idx.add(i - 1)
            keep_idx.add(i)

    step = (n - 1) / float(max_points - 1)
    for k in range(max_points):
        keep_idx.add(int(round(k * step)))
    return [points[i] for i in sorted(keep_idx)]


def _build_gap_broken_series(
    sampled: list[MacroScorePoint],
    tz: ZoneInfo,
    true_gaps: Optional[set[tuple[datetime, datetime]]] = None,
    gap_hours: float = 2.0,
) -> tuple[
    list[datetime],
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    list[tuple[datetime, datetime]],
    list[int],
]:
    """Insert NaN breaks strictly across true offline/no-snapshot gaps."""
    gap_sec = gap_hours * 3600.0
    p_times: list[datetime] = []
    p_totals: list[float] = []
    p_markets: list[float] = []
    p_feds: list[float] = []
    p_events: list[float] = []
    gaps: list[tuple[datetime, datetime]] = []
    cur_seg_len = 0
    isolated_indices: list[int] = []

    for idx, pt in enumerate(sampled):
        cur_t = pt.updated_at_utc.astimezone(tz)
        if idx > 0:
            prev_pt = sampled[idx - 1]
            prev_t = prev_pt.updated_at_utc.astimezone(tz)
            dt_sec = (pt.updated_at_utc - prev_pt.updated_at_utc).total_seconds()
            is_gap = (
                (prev_pt.updated_at_utc, pt.updated_at_utc) in true_gaps
                if true_gaps is not None
                else dt_sec > gap_sec
            )
            if is_gap:
                if cur_seg_len == 1:
                    isolated_indices.append(idx - 1)
                cur_seg_len = 0
                gaps.append((prev_t, cur_t))
                mid_t = prev_t + timedelta(seconds=dt_sec * 0.5)
                p_times.append(mid_t)
                p_totals.append(np.nan)
                p_markets.append(np.nan)
                p_feds.append(np.nan)
                p_events.append(np.nan)

        p_times.append(cur_t)
        p_totals.append(float(pt.total_score))
        p_markets.append(float(pt.market_score) if pt.market_score is not None else np.nan)
        p_feds.append(float(pt.fed_score) if pt.fed_score is not None else np.nan)
        p_events.append(float(pt.events_score) if pt.events_score is not None else np.nan)
        cur_seg_len += 1

    if cur_seg_len == 1 and len(sampled) > 0:
        isolated_indices.append(len(sampled) - 1)

    return (
        p_times,
        np.array(p_totals, dtype=float),
        np.array(p_markets, dtype=float),
        np.array(p_feds, dtype=float),
        np.array(p_events, dtype=float),
        gaps,
        isolated_indices,
    )


def _detect_cjk_font() -> Optional[str]:
    installed = {f.name for f in fm.fontManager.ttflist}
    for cand in _CJK_FONT_CANDIDATES:
        if cand in installed:
            return cand
    return None


def render_macro_score_trend_chart(
    points: list[MacroScorePoint],
    output_path: Path,
    *,
    tz_name: str = "Asia/Tokyo",
    window_label: str = "近 72 小时",
    gap_hours: float = 2.0,
) -> Path:
    """Render 2-panel US equity macro quantitative score trend PNG to `output_path`."""
    if not points:
        raise ValueError("Cannot render macro trend chart with zero scored snapshots")

    tz = ZoneInfo(tz_name)
    tz_abbr = points[-1].updated_at_utc.astimezone(tz).tzname() or tz_name.split("/")[-1]
    true_gaps = _find_true_gaps(points, gap_hours=gap_hours)
    sampled = _downsample_preserving_extrema(points, max_points=180, gap_hours=gap_hours)

    cjk_font = _detect_cjk_font()
    use_zh = cjk_font is not None
    if cjk_font:
        plt.rcParams["font.sans-serif"] = [cjk_font, "DejaVu Sans"]
    else:
        plt.rcParams["font.sans-serif"] = ["DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False

    raw_times = [p.updated_at_utc.astimezone(tz) for p in sampled]
    raw_totals = np.array([p.total_score for p in sampled], dtype=float)
    times, totals, markets, feds, events, gaps, isolated_indices = _build_gap_broken_series(
        sampled, tz=tz, true_gaps=true_gaps, gap_hours=gap_hours
    )

    fig, (ax1, ax2) = plt.subplots(
        2,
        1,
        figsize=(11.0, 6.4),
        dpi=150,
        sharex=True,
        gridspec_kw={"height_ratios": [1.55, 1.0], "hspace": 0.14},
    )
    fig.patch.set_facecolor("#FFFFFF")

    # --- Panel 1: Composite Score [-10, +10] ---
    ax1.set_facecolor("#FFFFFF")
    ax1.axhspan(2.2, 10.6, color="#DCFCE7", alpha=0.45, zorder=0)
    ax1.axhspan(-2.2, 2.2, color="#F3F4F6", alpha=0.55, zorder=0)
    ax1.axhspan(-10.6, -2.2, color="#FEE2E2", alpha=0.45, zorder=0)

    # Shade offline/no-snapshot gaps subtly so missing intervals are never mistaken for linear trends
    gap_lbl = "无采样/未运行" if use_zh else "Offline / No data"
    widest_gap = max(gaps, key=lambda g: (g[1] - g[0]).total_seconds()) if gaps else None
    for g_start, g_end in gaps:
        ax1.axvspan(g_start, g_end, color="#E5E7EB", alpha=0.55, zorder=1)
        ax2.axvspan(g_start, g_end, color="#E5E7EB", alpha=0.55, zorder=1)
    if widest_gap is not None and (widest_gap[1] - widest_gap[0]).total_seconds() >= 4 * 3600:
        mid_gap = widest_gap[0] + (widest_gap[1] - widest_gap[0]) / 2
        ax1.text(
            mid_gap,
            0.35,
            gap_lbl,
            ha="center",
            va="bottom",
            fontsize=8,
            color="#6B7280",
            zorder=3,
        )

    ax1.axhline(0.0, color="#6B7280", linestyle="--", linewidth=0.9, zorder=1)
    ax1.axhline(2.2, color="#10B981", linestyle=":", linewidth=0.85, alpha=0.8, zorder=1)
    ax1.axhline(-2.2, color="#EF4444", linestyle=":", linewidth=0.85, alpha=0.8, zorder=1)

    lbl_total = "综合宏观评分" if use_zh else "Composite Score"
    lbl_on = "RISK_ON (+2.2)"
    lbl_off = "RISK_OFF (-2.2)"

    if len(sampled) >= 2:
        ax1.plot(
            times,
            totals,
            color="#0F172A",
            linewidth=2.3,
            marker="o" if len(sampled) <= 28 else None,
            markersize=3.8,
            label=lbl_total,
            zorder=4,
        )
        valid_mask = ~np.isnan(totals)
        ax1.fill_between(
            times,
            0.0,
            totals,
            where=(valid_mask & (totals >= 0.0)),
            interpolate=True,
            color="#10B981",
            alpha=0.16,
            zorder=2,
        )
        ax1.fill_between(
            times,
            0.0,
            totals,
            where=(valid_mask & (totals < 0.0)),
            interpolate=True,
            color="#EF4444",
            alpha=0.16,
            zorder=2,
        )
        if isolated_indices:
            iso_t = [raw_times[i] for i in isolated_indices]
            iso_v = [raw_totals[i] for i in isolated_indices]
            ax1.scatter(iso_t, iso_v, color="#0F172A", s=26, zorder=5)
    else:
        ax1.scatter(raw_times, raw_totals, color="#0F172A", s=55, zorder=5, label=lbl_total)

    # Highlight latest point + min/max markers (computed on non-NaN raw series)
    latest = sampled[-1]
    latest_color = "#059669" if latest.total_score >= 2.2 else ("#DC2626" if latest.total_score <= -2.2 else "#4B5563")
    ax1.scatter([raw_times[-1]], [raw_totals[-1]], color=latest_color, s=56, edgecolors="#FFFFFF", linewidths=1.2, zorder=6)
    ax1.annotate(
        f" {latest.total_score:+.1f} (v{latest.snapshot_version})",
        xy=(raw_times[-1], raw_totals[-1]),
        xytext=(6, 0),
        textcoords="offset points",
        va="center",
        ha="left",
        fontsize=9.5,
        fontweight="bold",
        color=latest_color,
        bbox={"boxstyle": "round,pad=0.22", "facecolor": "#FFFFFF", "edgecolor": latest_color, "alpha": 0.92},
        zorder=7,
    )

    if len(sampled) >= 3:
        min_idx = int(np.argmin(raw_totals))
        max_idx = int(np.argmax(raw_totals))
        if max_idx != len(sampled) - 1:
            ax1.scatter([raw_times[max_idx]], [raw_totals[max_idx]], color="#059669", s=28, zorder=5)
            ax1.annotate(
                f"H {raw_totals[max_idx]:+.1f}",
                xy=(raw_times[max_idx], raw_totals[max_idx]),
                xytext=(0, 7),
                textcoords="offset points",
                ha="center",
                fontsize=8,
                color="#047857",
                fontweight="bold",
            )
        if min_idx != len(sampled) - 1 and min_idx != max_idx:
            ax1.scatter([raw_times[min_idx]], [raw_totals[min_idx]], color="#DC2626", s=28, zorder=5)
            ax1.annotate(
                f"L {raw_totals[min_idx]:+.1f}",
                xy=(raw_times[min_idx], raw_totals[min_idx]),
                xytext=(0, -12),
                textcoords="offset points",
                ha="center",
                fontsize=8,
                color="#B91C1C",
                fontweight="bold",
            )

    ax1.set_ylim(-10.8, 10.8)
    ax1.set_yticks([-10, -5, -2.2, 0, 2.2, 5, 10])
    ax1.grid(True, linestyle="--", linewidth=0.5, color="#E5E7EB", alpha=0.85, zorder=0)
    ax1.spines["top"].set_visible(False)
    ax1.spines["left"].set_visible(False)
    ax1.yaxis.tick_right()
    ax1.tick_params(axis="both", labelsize=8.5, colors="#374151")

    title_str = (
        f"美股宏观量化评分走势（{window_label} · 共 {len(points)} 个快照 · {tz_abbr}）"
        if use_zh
        else f"US Equity Macro Score Trend ({len(points)} snapshots · {tz_abbr})"
    )
    ax1.set_title(title_str, fontsize=12, fontweight="bold", color="#111827", loc="left", pad=10)
    ax1.text(0.01, 0.93, lbl_on, transform=ax1.transAxes, fontsize=8, color="#047857", fontweight="bold")
    ax1.text(0.01, 0.05, lbl_off, transform=ax1.transAxes, fontsize=8, color="#B91C1C", fontweight="bold")

    # --- Panel 2: Component Breakdown (Market / Fed / News) ---
    ax2.set_facecolor("#FFFFFF")
    ax2.axhline(0.0, color="#6B7280", linestyle="--", linewidth=0.85, zorder=1)

    lbl_mkt = "盘面 (35%)" if use_zh else "Market (35%)"
    lbl_fed = "联储 (20%)" if use_zh else "Fed (20%)"
    lbl_news = "快讯 (35%)" if use_zh else "News (35%)"

    if not np.all(np.isnan(markets)):
        ax2.plot(times, markets, color="#2563EB", linewidth=1.6, label=lbl_mkt, zorder=3)
    if not np.all(np.isnan(feds)):
        ax2.plot(times, feds, color="#7C3AED", linewidth=1.6, linestyle="--", label=lbl_fed, zorder=3)
    if not np.all(np.isnan(events)):
        ax2.plot(times, events, color="#D97706", linewidth=1.5, alpha=0.9, label=lbl_news, zorder=3)

    if isolated_indices:
        iso_t = [raw_times[i] for i in isolated_indices]
        iso_m = [sampled[i].market_score for i in isolated_indices]
        iso_f = [sampled[i].fed_score for i in isolated_indices]
        iso_e = [sampled[i].events_score for i in isolated_indices]
        m_pts = [(t, v) for t, v in zip(iso_t, iso_m) if v is not None]
        f_pts = [(t, v) for t, v in zip(iso_t, iso_f) if v is not None]
        e_pts = [(t, v) for t, v in zip(iso_t, iso_e) if v is not None]
        if m_pts:
            ax2.scatter([p[0] for p in m_pts], [p[1] for p in m_pts], color="#2563EB", s=20, zorder=4)
        if f_pts:
            ax2.scatter([p[0] for p in f_pts], [p[1] for p in f_pts], color="#7C3AED", s=20, zorder=4)
        if e_pts:
            ax2.scatter([p[0] for p in e_pts], [p[1] for p in e_pts], color="#D97706", s=20, zorder=4)

    ax2.set_ylim(-10.8, 10.8)
    ax2.set_yticks([-10, -5, 0, 5, 10])
    ax2.grid(True, linestyle="--", linewidth=0.5, color="#E5E7EB", alpha=0.85, zorder=0)
    ax2.spines["top"].set_visible(False)
    ax2.spines["left"].set_visible(False)
    ax2.yaxis.tick_right()
    ax2.tick_params(axis="both", labelsize=8.5, colors="#374151")
    ax2.legend(loc="upper left", frameon=True, facecolor="#FFFFFF", framealpha=0.88, fontsize=8.5, ncol=3)
    sub_title = "分项评分构成（盘面 / 联储 / 快讯，满 ±10）" if use_zh else "Sub-Scores Breakdown (Market / Fed / News, -10..+10)"
    ax2.set_title(sub_title, fontsize=10, fontweight="bold", color="#374151", loc="left", pad=6)

    # Clean timezone-aware X-axis formatting with right padding for latest badge
    if len(times) >= 2:
        span_sec = max((times[-1] - times[0]).total_seconds(), 60.0)
        pad_right = timedelta(seconds=span_sec * 0.12)
        pad_left = timedelta(seconds=span_sec * 0.02)
        ax2.set_xlim(times[0] - pad_left, times[-1] + pad_right)
        fmt_str = "%m-%d" if span_sec >= 8 * 86400 else "%m-%d %H:%M"
    else:
        ax2.set_xlim(times[0] - timedelta(hours=1), times[0] + timedelta(hours=1))
        fmt_str = "%m-%d %H:%M"

    locator = mdates.AutoDateLocator(minticks=4, maxticks=8, tz=tz)
    ax2.xaxis.set_major_locator(locator)
    ax2.xaxis.set_major_formatter(mdates.DateFormatter(fmt_str, tz=tz))
    fig.autofmt_xdate(rotation=20, ha="right")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output_path, dpi=150, bbox_inches="tight", facecolor="#FFFFFF")
    plt.close(fig)
    return output_path


def build_macro_chart_caption(
    points: list[MacroScorePoint],
    *,
    tz_name: str = "Asia/Tokyo",
    window_label: str = "近 72 小时",
) -> str:
    """Build crisp, <=950-char Telegram HTML caption summarizing the score trend."""
    tz = ZoneInfo(tz_name)
    first = points[0]
    last = points[-1]
    hi = max(points, key=lambda p: p.total_score)
    lo = min(points, key=lambda p: p.total_score)

    delta = last.total_score - first.total_score
    bias_zh = _BIAS_SHORT_ZH.get(last.net_bias, escape_html(last.net_bias))

    comp_bits: list[str] = []
    if last.market_score is not None:
        comp_bits.append(f"盘面 {last.market_score:+.1f}")
    if last.fed_score is not None:
        comp_bits.append(f"联储 {last.fed_score:+.1f}")
    if last.events_score is not None:
        comp_bits.append(f"快讯 {last.events_score:+.1f}")

    lines = [
        f"📈 <b>美股宏观评分趋势（{escape_html(window_label)} · {len(points)} 个快照）</b>",
        f"当前：<b>{last.total_score:+.1f}分</b>（{bias_zh} · v{last.snapshot_version}）",
        f"区间变化：{first.total_score:+.1f} → {last.total_score:+.1f}（<b>{delta:+.1f}</b>）",
        f"区间极值：最高 {hi.total_score:+.1f}（{hi.updated_at_utc.astimezone(tz).strftime('%m-%d %H:%M')}）"
        f" ｜ 最低 {lo.total_score:+.1f}（{lo.updated_at_utc.astimezone(tz).strftime('%m-%d %H:%M')}）",
    ]
    if comp_bits:
        lines.append("当前构成：" + " ｜ ".join(comp_bits))
    lines.append("切换周期：<code>/macro_chart 24h</code> ｜ <code>3d</code> ｜ <code>7d</code> ｜ <code>30d</code>")
    return "\n".join(lines)
