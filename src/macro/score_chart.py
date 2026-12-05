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


def _downsample_preserving_extrema(
    points: list[MacroScorePoint],
    max_points: int = 180,
) -> list[MacroScorePoint]:
    """Downsample long history while strictly keeping first, last, min, and max points."""
    n = len(points)
    if n <= max_points:
        return points
    keep_idx: set[int] = {0, n - 1}
    min_i = min(range(n), key=lambda i: points[i].total_score)
    max_i = max(range(n), key=lambda i: points[i].total_score)
    keep_idx.add(min_i)
    keep_idx.add(max_i)
    step = (n - 1) / float(max_points - 1)
    for k in range(max_points):
        keep_idx.add(int(round(k * step)))
    return [points[i] for i in sorted(keep_idx)]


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
) -> Path:
    """Render 2-panel US equity macro quantitative score trend PNG to `output_path`."""
    if not points:
        raise ValueError("Cannot render macro trend chart with zero scored snapshots")

    tz = ZoneInfo(tz_name)
    tz_abbr = points[-1].updated_at_utc.astimezone(tz).tzname() or tz_name.split("/")[-1]
    sampled = _downsample_preserving_extrema(points, max_points=180)

    cjk_font = _detect_cjk_font()
    use_zh = cjk_font is not None
    if cjk_font:
        plt.rcParams["font.sans-serif"] = [cjk_font, "DejaVu Sans"]
    else:
        plt.rcParams["font.sans-serif"] = ["DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False

    times = [p.updated_at_utc.astimezone(tz) for p in sampled]
    totals = np.array([p.total_score for p in sampled], dtype=float)
    markets = np.array(
        [p.market_score if p.market_score is not None else np.nan for p in sampled], dtype=float
    )
    feds = np.array(
        [p.fed_score if p.fed_score is not None else np.nan for p in sampled], dtype=float
    )
    events = np.array(
        [p.events_score if p.events_score is not None else np.nan for p in sampled], dtype=float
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
        ax1.fill_between(
            times,
            0.0,
            totals,
            where=(totals >= 0.0),
            interpolate=True,
            color="#10B981",
            alpha=0.16,
            zorder=2,
        )
        ax1.fill_between(
            times,
            0.0,
            totals,
            where=(totals < 0.0),
            interpolate=True,
            color="#EF4444",
            alpha=0.16,
            zorder=2,
        )
    else:
        ax1.scatter(times, totals, color="#0F172A", s=55, zorder=5, label=lbl_total)

    # Highlight latest point + min/max markers
    latest = sampled[-1]
    latest_color = "#059669" if latest.total_score >= 2.2 else ("#DC2626" if latest.total_score <= -2.2 else "#4B5563")
    ax1.scatter([times[-1]], [totals[-1]], color=latest_color, s=56, edgecolors="#FFFFFF", linewidths=1.2, zorder=6)
    ax1.annotate(
        f" {latest.total_score:+.1f} (v{latest.snapshot_version})",
        xy=(times[-1], totals[-1]),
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
        min_idx = int(np.argmin(totals))
        max_idx = int(np.argmax(totals))
        if max_idx != len(sampled) - 1:
            ax1.scatter([times[max_idx]], [totals[max_idx]], color="#059669", s=28, zorder=5)
            ax1.annotate(
                f"H {totals[max_idx]:+.1f}",
                xy=(times[max_idx], totals[max_idx]),
                xytext=(0, 7),
                textcoords="offset points",
                ha="center",
                fontsize=8,
                color="#047857",
                fontweight="bold",
            )
        if min_idx != len(sampled) - 1 and min_idx != max_idx:
            ax1.scatter([times[min_idx]], [totals[min_idx]], color="#DC2626", s=28, zorder=5)
            ax1.annotate(
                f"L {totals[min_idx]:+.1f}",
                xy=(times[min_idx], totals[min_idx]),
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
