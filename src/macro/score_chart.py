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

import json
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
from matplotlib.colors import LinearSegmentedColormap
import numpy as np

from src.delivery.formatter import escape_html
from src.macro.models import MacroStateBoard

UTC = timezone.utc
ALL_WINDOW_HOURS = 99999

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
    dominant_narrative: str = ""
    key_drivers: tuple[str, ...] = ()


def _trim_on_sentence(text: str, max_len: int = 130) -> str:
    """Trim text cleanly at a Chinese/English sentence boundary (never mid-word)."""
    s = " ".join(str(text or "").split())
    if len(s) <= max_len:
        return s
    cand = s[:max_len]
    min_cut = max(24, int(max_len * 0.45))
    for sep in ("。", "！", "？", "；", ". "):
        pos = cand.rfind(sep)
        if pos >= min_cut:
            return cand[: pos + len(sep)].strip()
    for sep in ("，", ","):
        pos = cand.rfind(sep)
        if pos >= min_cut:
            return cand[:pos].rstrip("，, ") + "…"
    return cand.rstrip() + "…"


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


def window_hours_from_delta(delta: Optional[timedelta]) -> int:
    """Convert window timedelta into a compact positive integer code for callback_data."""
    if delta is None:
        return ALL_WINDOW_HOURS
    return max(1, int(round(delta.total_seconds() / 3600.0)))


def window_spec_from_hours(hours_code: int) -> tuple[Optional[timedelta], str]:
    """Inverse of `window_hours_from_delta` for Telegram inline button callbacks."""
    if hours_code >= ALL_WINDOW_HOURS:
        return None, "全部历史"
    hrs = max(1, min(int(hours_code), 24 * 90))
    if hrs == 24:
        return timedelta(hours=24), "近 24 小时"
    if hrs == 72:
        return timedelta(hours=72), "近 72 小时"
    if hrs % 24 == 0:
        days = hrs // 24
        return timedelta(days=days), f"近 {days} 天"
    return timedelta(hours=hrs), f"近 {hrs} 小时"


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
        narr = " ".join(str(b.dominant_narrative or "").split())
        drv_list: list[str] = []
        for item in (b.key_drivers or [])[:5]:
            if isinstance(item, dict):
                txt = (
                    item.get("summary_zh")
                    or item.get("summary")
                    or item.get("driver")
                    or item.get("text")
                    or item.get("title")
                    or ""
                )
            else:
                txt = str(item or "")
            cleaned = " ".join(str(txt).split())
            if cleaned:
                drv_list.append(cleaned)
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
                dominant_narrative=narr,
                key_drivers=tuple(drv_list),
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


def _compress_active_x_axis(
    sampled: list[MacroScorePoint],
    true_gaps: set[tuple[datetime, datetime]],
    gap_hours: float = 2.0,
) -> tuple[np.ndarray, list[tuple[float, float, float]], list[int]]:
    """Map snapshots onto [0, 1] proportional to active time while compressing true offline gaps."""
    n = len(sampled)
    if n == 0:
        return np.array([], dtype=float), [], []
    if n == 1:
        return np.array([0.5], dtype=float), [], [0]

    gap_sec = gap_hours * 3600.0
    is_gap: list[bool] = [False] * n
    raw_dt: list[float] = [0.0] * n
    for i in range(1, n):
        p_prev, p_cur = sampled[i - 1], sampled[i]
        dt = max((p_cur.updated_at_utc - p_prev.updated_at_utc).total_seconds(), 1.0)
        if (p_prev.updated_at_utc, p_cur.updated_at_utc) in true_gaps or (
            not true_gaps and dt > gap_sec * 4.0 and n <= 20
        ):
            is_gap[i] = True
            raw_dt[i] = dt
        else:
            raw_dt[i] = dt

    num_gaps = sum(1 for g in is_gap if g)
    total_active = sum(raw_dt[i] for i in range(1, n) if not is_gap[i])
    gap_frac = min(0.058, 0.22 / max(num_gaps, 1)) if num_gaps > 0 else 0.0
    active_frac = max(0.0, 1.0 - num_gaps * gap_frac)

    xs = np.zeros(n, dtype=float)
    gap_seams: list[tuple[float, float, float]] = []  # (x_left, x_right, gap_sec)
    isolated: list[int] = []
    seg_len = 1

    if total_active <= 0.0 and num_gaps > 0:
        step = 1.0 / max(n - 1, 1)
        for i in range(1, n):
            xs[i] = i * step
            if is_gap[i]:
                gap_seams.append((xs[i - 1], xs[i], raw_dt[i]))
                if seg_len == 1:
                    isolated.append(i - 1)
                seg_len = 1
            else:
                seg_len += 1
    else:
        for i in range(1, n):
            if is_gap[i]:
                xs[i] = xs[i - 1] + gap_frac
                gap_seams.append((xs[i - 1], xs[i], raw_dt[i]))
                if seg_len == 1:
                    isolated.append(i - 1)
                seg_len = 1
            else:
                xs[i] = xs[i - 1] + active_frac * (raw_dt[i] / total_active)
                seg_len += 1

    if seg_len == 1 and num_gaps > 0:
        isolated.append(n - 1)

    return xs, gap_seams, isolated


def _split_pos_neg_series(
    px: np.ndarray,
    py: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Insert exact zero-crossing points so emerald (>=0) and rose (<=0) curves join seamlessly."""
    out_x: list[float] = []
    out_pos: list[float] = []
    out_neg: list[float] = []

    for i in range(len(px)):
        xi, yi = float(px[i]), float(py[i])
        if np.isnan(yi):
            out_x.append(xi)
            out_pos.append(np.nan)
            out_neg.append(np.nan)
            continue

        if i > 0 and not np.isnan(py[i - 1]):
            x0, y0 = float(px[i - 1]), float(py[i - 1])
            if (y0 > 0.0 and yi < 0.0) or (y0 < 0.0 and yi > 0.0):
                t = y0 / (y0 - yi)
                xz = x0 + t * (xi - x0)
                out_x.append(xz)
                out_pos.append(0.0)
                out_neg.append(0.0)

        out_x.append(xi)
        out_pos.append(yi if yi >= 0.0 else np.nan)
        out_neg.append(yi if yi <= 0.0 else np.nan)

    return np.array(out_x, dtype=float), np.array(out_pos, dtype=float), np.array(out_neg, dtype=float)


def render_macro_score_trend_chart(
    points: list[MacroScorePoint],
    output_path: Path,
    *,
    tz_name: str = "Asia/Tokyo",
    window_label: str = "近 72 小时",
    gap_hours: float = 2.0,
) -> Path:
    """Render an institutional dark-slate 2-panel US equity macro score line chart PNG."""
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

    # Dark-slate TradingView / Linear financial palette
    BG_OUTER = "#0B1120"
    BG_PANEL = "#111827"
    BORDER = "#1F2937"
    GRID = "#1E293B"
    TEXT_PRI = "#F8FAFC"
    TEXT_MUTED = "#94A3B8"
    GREEN = "#10B981"
    RED = "#F43F5E"
    BLUE = "#38BDF8"
    VIOLET = "#A78BFA"
    AMBER = "#FBBF24"

    raw_x, gap_seams, isolated_indices = _compress_active_x_axis(sampled, true_gaps, gap_hours=gap_hours)
    raw_totals = np.array([p.total_score for p in sampled], dtype=float)
    raw_times = [p.updated_at_utc.astimezone(tz) for p in sampled]

    # Build NaN-broken arrays aligned to compressed active-time coordinates
    gap_left_set = {round(g[0], 9) for g in gap_seams}
    px_list: list[float] = []
    pt_list: list[float] = []
    pm_list: list[float] = []
    pf_list: list[float] = []
    pe_list: list[float] = []
    for i, p in enumerate(sampled):
        if i > 0 and round(float(raw_x[i - 1]), 9) in gap_left_set:
            px_list.append(0.5 * (float(raw_x[i - 1]) + float(raw_x[i])))
            pt_list.append(np.nan)
            pm_list.append(np.nan)
            pf_list.append(np.nan)
            pe_list.append(np.nan)
        px_list.append(float(raw_x[i]))
        pt_list.append(float(p.total_score))
        pm_list.append(float(p.market_score) if p.market_score is not None else np.nan)
        pf_list.append(float(p.fed_score) if p.fed_score is not None else np.nan)
        pe_list.append(float(p.events_score) if p.events_score is not None else np.nan)

    px = np.array(px_list, dtype=float)
    totals = np.array(pt_list, dtype=float)
    markets = np.array(pm_list, dtype=float)
    feds = np.array(pf_list, dtype=float)
    events = np.array(pe_list, dtype=float)

    fig = plt.figure(figsize=(9.8, 6.4), dpi=160, facecolor=BG_OUTER)
    gs = fig.add_gridspec(
        2,
        1,
        height_ratios=[1.85, 1.0],
        hspace=0.18,
        left=0.055,
        right=0.925,
        top=0.835,
        bottom=0.11,
    )
    ax1 = fig.add_subplot(gs[0])
    ax2 = fig.add_subplot(gs[1], sharex=ax1)

    # --- Top Card Header (Clean Breathing Room + KPI Pill) ---
    first, latest = points[0], points[-1]
    net_delta = latest.total_score - first.total_score
    accent = GREEN if latest.total_score >= 2.2 else (RED if latest.total_score <= -2.2 else TEXT_MUTED)
    bias_txt = (
        ("偏多顺风" if latest.total_score >= 2.2 else ("偏空避险" if latest.total_score <= -2.2 else "多空交织"))
        if use_zh
        else latest.net_bias
    )
    hdr_title = "美股宏观量化评分走势" if use_zh else "US Equity Macro Quant Score"
    gap_note = " · 已压缩停机空白" if (use_zh and gap_seams) else ""
    hdr_sub = (
        f"{window_label} · 共 {len(points)} 个快照 · 时区 {tz_abbr}{gap_note}"
        if use_zh
        else f"{len(points)} snapshots · {tz_abbr}"
    )
    fig.text(0.055, 0.935, hdr_title, fontsize=15.0, fontweight="bold", color=TEXT_PRI, ha="left", va="top")
    fig.text(0.055, 0.882, hdr_sub, fontsize=9.2, color=TEXT_MUTED, ha="left", va="top")

    kpi_text = (
        f" {latest.total_score:+.1f}  {bias_txt}  |  区间 {net_delta:+.1f}  ·  v{latest.snapshot_version} "
        if use_zh
        else f" {latest.total_score:+.1f}  {bias_txt}  |  {net_delta:+.1f}  ·  v{latest.snapshot_version} "
    )
    fig.text(
        0.925,
        0.922,
        kpi_text,
        fontsize=10.5,
        fontweight="bold",
        color=accent,
        ha="right",
        va="top",
        bbox={
            "boxstyle": "round,pad=0.45",
            "facecolor": "#1E293B",
            "edgecolor": accent,
            "linewidth": 1.4,
        },
    )

    # --- Panel 1: Composite Score [-10, +10] ---
    ax1.set_facecolor(BG_PANEL)
    ax1.axhspan(2.2, 11.2, color=GREEN, alpha=0.055, zorder=0)
    ax1.axhspan(-11.2, -2.2, color=RED, alpha=0.055, zorder=0)
    ax1.axhline(0.0, color="#475569", linestyle="-", linewidth=1.0, zorder=1)
    ax1.axhline(2.2, color=GREEN, linestyle=":", linewidth=0.95, alpha=0.55, zorder=1)
    ax1.axhline(-2.2, color=RED, linestyle=":", linewidth=0.95, alpha=0.55, zorder=1)

    # Subtle compressed offline gap seams
    for gx_l, gx_r, g_sec in gap_seams:
        g_mid = 0.5 * (gx_l + gx_r)
        ax1.axvspan(gx_l, gx_r, color="#1E293B", alpha=0.65, zorder=1)
        ax2.axvspan(gx_l, gx_r, color="#1E293B", alpha=0.65, zorder=1)
        ax1.axvline(g_mid, color="#475569", linestyle="--", linewidth=1.0, alpha=0.75, zorder=2)
        ax2.axvline(g_mid, color="#475569", linestyle="--", linewidth=1.0, alpha=0.75, zorder=2)
        g_lbl = f"停机 {_fmt_gap_duration(g_sec)}" if use_zh else f"Gap {_fmt_gap_duration(g_sec)}"
        ax1.text(
            g_mid,
            10.2,
            g_lbl,
            ha="center",
            va="top",
            fontsize=7.8,
            fontweight="bold",
            color="#CBD5E1",
            bbox={"boxstyle": "round,pad=0.22", "facecolor": "#0F172A", "edgecolor": "#475569", "alpha": 0.92},
            zorder=6,
        )

    if len(sampled) >= 2:
        sx, pos_y, neg_y = _split_pos_neg_series(px, totals)
        pos_valid = ~np.isnan(pos_y)
        neg_valid = ~np.isnan(neg_y)

        # Soft glow + crisp foreground stroke + translucent area fill
        if np.any(pos_valid):
            ax1.plot(sx, pos_y, color=GREEN, linewidth=5.5, alpha=0.14, solid_capstyle="round", zorder=3)
            ax1.plot(sx, pos_y, color=GREEN, linewidth=2.3, solid_capstyle="round", zorder=4)
            ax1.fill_between(sx, 0.0, pos_y, where=pos_valid, interpolate=True, color=GREEN, alpha=0.17, zorder=2)
        if np.any(neg_valid):
            ax1.plot(sx, neg_y, color=RED, linewidth=5.5, alpha=0.14, solid_capstyle="round", zorder=3)
            ax1.plot(sx, neg_y, color=RED, linewidth=2.3, solid_capstyle="round", zorder=4)
            ax1.fill_between(sx, 0.0, neg_y, where=neg_valid, interpolate=True, color=RED, alpha=0.17, zorder=2)

        if isolated_indices:
            iso_x = [float(raw_x[i]) for i in isolated_indices]
            iso_v = [float(raw_totals[i]) for i in isolated_indices]
            iso_c = [GREEN if v >= 0.0 else RED for v in iso_v]
            ax1.scatter(iso_x, iso_v, color=iso_c, s=34, edgecolors=BG_PANEL, linewidths=1.0, zorder=5)
    else:
        ax1.scatter(raw_x, raw_totals, color=accent, s=64, zorder=5)

    # Glowing latest point marker + crisp callout
    lx, ly = float(raw_x[-1]), float(raw_totals[-1])
    ax1.scatter([lx], [ly], color=accent, s=160, alpha=0.22, zorder=5)
    ax1.scatter([lx], [ly], color=accent, s=48, edgecolors="#FFFFFF", linewidths=1.3, zorder=6)
    ax1.annotate(
        f" {latest.total_score:+.1f}",
        xy=(lx, ly),
        xytext=(8, 0),
        textcoords="offset points",
        va="center",
        ha="left",
        fontsize=9.8,
        fontweight="bold",
        color="#FFFFFF",
        bbox={"boxstyle": "round,pad=0.24", "facecolor": accent, "edgecolor": "none", "alpha": 0.95},
        zorder=7,
    )

    # Peak (H) and Trough (L) callouts (clean, non-overlapping, clamped inside edges)
    if len(sampled) >= 3:
        min_idx = int(np.argmin(raw_totals))
        max_idx = int(np.argmax(raw_totals))
        if max_idx != len(sampled) - 1 and float(raw_x[max_idx]) < 0.93:
            mx = float(raw_x[max_idx])
            m_ha = "left" if mx < 0.09 else ("right" if mx > 0.88 else "center")
            ax1.scatter([mx], [raw_totals[max_idx]], color=GREEN, s=30, edgecolors="#FFFFFF", linewidths=0.9, zorder=6)
            ax1.annotate(
                f"最高 {raw_totals[max_idx]:+.1f}" if use_zh else f"H {raw_totals[max_idx]:+.1f}",
                xy=(mx, raw_totals[max_idx]),
                xytext=(0, 8),
                textcoords="offset points",
                ha=m_ha,
                va="bottom",
                fontsize=8.2,
                fontweight="bold",
                color="#6EE7B7",
                bbox={"boxstyle": "round,pad=0.18", "facecolor": "#0F172A", "edgecolor": "#065F46", "alpha": 0.88},
                zorder=6,
            )
        if min_idx != len(sampled) - 1 and min_idx != max_idx and abs(float(raw_x[min_idx]) - lx) > 0.08:
            nx = float(raw_x[min_idx])
            n_ha = "left" if nx < 0.09 else ("right" if nx > 0.88 else "center")
            ax1.scatter([nx], [raw_totals[min_idx]], color=RED, s=30, edgecolors="#FFFFFF", linewidths=0.9, zorder=6)
            ax1.annotate(
                f"最低 {raw_totals[min_idx]:+.1f}" if use_zh else f"L {raw_totals[min_idx]:+.1f}",
                xy=(nx, raw_totals[min_idx]),
                xytext=(0, -10),
                textcoords="offset points",
                ha=n_ha,
                va="top",
                fontsize=8.2,
                fontweight="bold",
                color="#FDA4AF",
                bbox={"boxstyle": "round,pad=0.18", "facecolor": "#0F172A", "edgecolor": "#9F1239", "alpha": 0.88},
                zorder=6,
            )

    ax1.text(0.012, 0.92, "RISK_ON  +2.2", transform=ax1.transAxes, fontsize=8.0, color="#34D399", alpha=0.85, fontweight="bold")
    ax1.text(0.012, 0.05, "RISK_OFF  -2.2", transform=ax1.transAxes, fontsize=8.0, color="#FB7185", alpha=0.85, fontweight="bold")
    ax1.set_ylim(-11.2, 11.2)
    ax1.set_yticks([-10, -5, -2.2, 0, 2.2, 5, 10])
    ax1.yaxis.tick_right()
    ax1.grid(axis="y", linestyle="--", linewidth=0.55, color=GRID, zorder=0)
    ax1.tick_params(axis="y", labelsize=8.5, colors=TEXT_MUTED, length=0)
    ax1.tick_params(axis="x", labelbottom=False, length=0)
    for sp in ("top", "left", "right", "bottom"):
        ax1.spines[sp].set_color(BORDER)
        ax1.spines[sp].set_linewidth(0.9)

    # --- Panel 2: Sub-Scores (Market / Fed / News) with Live Values in Header ---
    ax2.set_facecolor(BG_PANEL)
    ax2.axhline(0.0, color="#475569", linestyle="-", linewidth=0.9, zorder=1)

    m_cur = f" {latest.market_score:+.1f}" if latest.market_score is not None else ""
    f_cur = f" {latest.fed_score:+.1f}" if latest.fed_score is not None else ""
    e_cur = f" {latest.events_score:+.1f}" if latest.events_score is not None else ""
    lbl_mkt = f"盘面(35%){m_cur}" if use_zh else f"Market{m_cur}"
    lbl_fed = f"联储(20%){f_cur}" if use_zh else f"Fed{f_cur}"
    lbl_news = f"快讯(35%){e_cur}" if use_zh else f"News{e_cur}"

    if not np.all(np.isnan(markets)):
        ax2.plot(px, markets, color=BLUE, linewidth=1.9, label=lbl_mkt, zorder=3)
    if not np.all(np.isnan(feds)):
        ax2.plot(px, feds, color=VIOLET, linewidth=1.8, linestyle="--", label=lbl_fed, zorder=3)
    if not np.all(np.isnan(events)):
        ax2.plot(px, events, color=AMBER, linewidth=1.8, alpha=0.92, label=lbl_news, zorder=3)

    if isolated_indices:
        iso_x = [float(raw_x[i]) for i in isolated_indices]
        for arr_attr, col in (("market_score", BLUE), ("fed_score", VIOLET), ("events_score", AMBER)):
            pts_sub = [(x, getattr(sampled[i], arr_attr)) for x, i in zip(iso_x, isolated_indices) if getattr(sampled[i], arr_attr) is not None]
            if pts_sub:
                ax2.scatter([p[0] for p in pts_sub], [p[1] for p in pts_sub], color=col, s=22, zorder=4)

    ax2.set_ylim(-11.2, 11.2)
    ax2.set_yticks([-10, -5, 0, 5, 10])
    ax2.yaxis.tick_right()
    ax2.grid(axis="y", linestyle="--", linewidth=0.55, color=GRID, zorder=0)
    ax2.tick_params(axis="y", labelsize=8.5, colors=TEXT_MUTED, length=0)
    ax2.tick_params(axis="x", labelsize=8.3, colors=TEXT_MUTED, pad=6, length=3, color=BORDER)
    for sp in ("top", "left", "right", "bottom"):
        ax2.spines[sp].set_color(BORDER)
        ax2.spines[sp].set_linewidth(0.9)

    leg = ax2.legend(
        loc="upper left",
        bbox_to_anchor=(0.0, 1.24),
        ncol=3,
        frameon=False,
        fontsize=8.8,
        handlelength=1.8,
        columnspacing=1.4,
    )
    for txt in leg.get_texts():
        txt.set_color("#E2E8F0")
        txt.set_fontweight("bold")

    # Clean horizontal non-overlapping X ticks snapped to real timestamps
    ax2.set_xlim(-0.025, 1.075)
    span_sec = max((points[-1].updated_at_utc - points[0].updated_at_utc).total_seconds(), 60.0)
    fmt_str = "%m-%d" if span_sec >= 10 * 86400 else "%m-%d\n%H:%M"
    if len(sampled) == 1:
        tick_pos = [float(raw_x[0])]
        tick_lbl = [raw_times[0].strftime(fmt_str)]
    else:
        targets = np.linspace(0.0, 1.0, min(6, len(sampled)))
        tick_pos = []
        tick_lbl = []
        for tgt in targets:
            nearest = int(np.argmin(np.abs(raw_x - tgt)))
            xp = float(raw_x[nearest])
            if tick_pos and abs(xp - tick_pos[-1]) < 0.11:
                continue
            tick_pos.append(xp)
            tick_lbl.append(raw_times[nearest].strftime(fmt_str))
    ax2.set_xticks(tick_pos)
    ax2.set_xticklabels(tick_lbl)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output_path, dpi=160, facecolor=BG_OUTER)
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


def _score_dot(score: float) -> str:
    if score >= 2.2:
        return "🟢"
    if score <= -2.2:
        return "🔴"
    return "🟡"


def _regime_bucket(score: float) -> str:
    if score >= 2.2:
        return "ON"
    if score <= -2.2:
        return "OFF"
    return "MIX"


def _fmt_gap_duration(seconds: float) -> str:
    hrs = seconds / 3600.0
    if hrs >= 48.0:
        return f"{hrs / 24.0:.1f}天"
    if hrs >= 10.0:
        return f"{int(round(hrs))}h"
    return f"{hrs:.1f}h"


def _select_timeline_events(
    points: list[MacroScorePoint],
    *,
    gap_hours: float = 2.0,
    jump_threshold: float = 1.2,
    max_rows: int = 11,
) -> tuple[list[tuple[int, Optional[float], Optional[float]]], Optional[tuple[int, int, float]]]:
    """Select key inflection points (first, regime flips, sharp jumps, gap edges, periodic anchors, latest).

    Returns `(rows, biggest_jump)` where each row is `(point_idx, gap_hours_before, delta_from_prev_raw)`
    and `biggest_jump` is `(prev_idx, cur_idx, delta)` if a jump >= 1.5 occurred.
    """
    n = len(points)
    if n == 0:
        return [], None
    if n == 1:
        return [(0, None, None)], None

    gap_sec = gap_hours * 3600.0
    total_span_h = max((points[-1].updated_at_utc - points[0].updated_at_utc).total_seconds() / 3600.0, 1.0)
    anchor_gap_h = 6.0 if total_span_h <= 26.0 else (16.0 if total_span_h <= 96.0 else 36.0)

    # Track biggest raw single-step jump (for summary callout)
    biggest_jump: Optional[tuple[int, int, float]] = None
    for i in range(1, n):
        d = points[i].total_score - points[i - 1].total_score
        if abs(d) >= 1.5 and (biggest_jump is None or abs(d) > abs(biggest_jump[2])):
            biggest_jump = (i - 1, i, d)

    # Assign priority scores to candidate indices so we can cap cleanly at max_rows
    # Priority: 3 = first/last, 2 = sharp jump / regime flip / gap boundary, 1 = periodic anchor
    priorities: dict[int, tuple[int, float]] = {0: (3, 99.0), n - 1: (3, 99.0)}
    last_kept_idx = 0

    for i in range(1, n):
        prev, cur = points[i - 1], points[i]
        anchor = points[last_kept_idx]
        dt_sec = (cur.updated_at_utc - prev.updated_at_utc).total_seconds()
        d_from_anchor = cur.total_score - anchor.total_score
        flipped_from_anchor = _regime_bucket(anchor.total_score) != _regime_bucket(cur.total_score)
        if dt_sec > gap_sec:
            priorities[i - 1] = max(priorities.get(i - 1, (0, 0.0)), (2, 10.0))
            priorities[i] = max(priorities.get(i, (0, 0.0)), (2, 10.0))
            last_kept_idx = i
        elif abs(d_from_anchor) >= max(jump_threshold, 1.5) or flipped_from_anchor:
            priorities[i] = max(
                priorities.get(i, (0, 0.0)),
                (2, abs(d_from_anchor) + (2.0 if flipped_from_anchor else 0.0)),
            )
            last_kept_idx = i
        elif (cur.updated_at_utc - anchor.updated_at_utc).total_seconds() >= anchor_gap_h * 3600.0:
            priorities[i] = max(priorities.get(i, (0, 0.0)), (1, 0.5))
            last_kept_idx = i

    chosen = sorted(priorities.keys())
    if len(chosen) > max_rows:
        # Keep top priority entries while always preserving first and last
        ranked = sorted(
            [idx for idx in chosen if idx not in (0, n - 1)],
            key=lambda idx: (priorities[idx][0], priorities[idx][1]),
            reverse=True,
        )
        chosen = sorted([0, n - 1] + ranked[: max(0, max_rows - 2)])

    # Deduplicate adjacent rows within 3 minutes that have almost identical scores
    deduped: list[int] = [chosen[0]]
    for idx in chosen[1:]:
        prev_idx = deduped[-1]
        dt_s = (points[idx].updated_at_utc - points[prev_idx].updated_at_utc).total_seconds()
        if idx != n - 1 and dt_s < 180 and abs(points[idx].total_score - points[prev_idx].total_score) < 0.4:
            continue
        deduped.append(idx)

    rows: list[tuple[int, Optional[float], Optional[float]]] = []
    for pos, idx in enumerate(deduped):
        gap_before_h: Optional[float] = None
        delta_val: Optional[float] = None
        if pos > 0:
            prev_idx = deduped[pos - 1]
            # Check whether a true gap occurred anywhere between prev_idx and idx
            max_step_s = max(
                (points[k].updated_at_utc - points[k - 1].updated_at_utc).total_seconds()
                for k in range(prev_idx + 1, idx + 1)
            )
            if max_step_s > gap_sec:
                gap_before_h = max_step_s / 3600.0
            delta_val = points[idx].total_score - points[prev_idx].total_score
        rows.append((idx, gap_before_h, delta_val))

    return rows, biggest_jump


def build_macro_timeline_card_html(
    points: list[MacroScorePoint],
    *,
    tz_name: str = "Asia/Tokyo",
    window_label: str = "近 72 小时",
) -> str:
    """Option 2: Ultra-clean, 0-image Telegram HTML inflection-point timeline card."""
    if not points:
        raise ValueError("Cannot build macro timeline with zero scored snapshots")

    tz = ZoneInfo(tz_name)
    tz_abbr = points[-1].updated_at_utc.astimezone(tz).tzname() or tz_name.split("/")[-1]
    first = points[0]
    last = points[-1]
    hi = max(points, key=lambda p: p.total_score)
    lo = min(points, key=lambda p: p.total_score)
    total_delta = last.total_score - first.total_score
    bias_zh = _BIAS_SHORT_ZH.get(last.net_bias, escape_html(last.net_bias))

    lines: list[str] = [
        f"📈 <b>美股宏观评分变化（{escape_html(window_label)} · {len(points)} 快照 · {escape_html(tz_abbr)}）</b>",
        f"当前：<b>{last.total_score:+.1f}分</b>（{bias_zh} · v{last.snapshot_version}）",
        f"区间：{first.total_score:+.1f} → {last.total_score:+.1f}（<b>{total_delta:+.1f}</b>）"
        f" ｜ 最高 {hi.total_score:+.1f} ｜ 最低 {lo.total_score:+.1f}",
        "━━━━━━━━━━━━━━━━━━",
    ]

    rows, biggest_jump = _select_timeline_events(points)
    for pos, (idx, gap_before_h, delta_val) in enumerate(rows):
        if gap_before_h is not None:
            lines.append(f"  <code>⋯ 停机/无采样 {_fmt_gap_duration(gap_before_h * 3600.0)} ⋯</code>")
        pt = points[idx]
        ts_str = pt.updated_at_utc.astimezone(tz).strftime("%m-%d %H:%M")
        dot = _score_dot(pt.total_score)
        subs: list[str] = []
        if pt.market_score is not None:
            subs.append(f"盘{pt.market_score:+.1f}")
        if pt.fed_score is not None:
            subs.append(f"联{pt.fed_score:+.1f}")
        if pt.events_score is not None:
            subs.append(f"讯{pt.events_score:+.1f}")
        sub_txt = "｜".join(subs)

        tag = ""
        if delta_val is not None and abs(delta_val) >= 2.0:
            arrow = "🚀" if delta_val > 0 else "⚡"
            tag = f"  {arrow}<b>{delta_val:+.1f}</b>"
        elif pos == len(rows) - 1:
            tag = "  ←当前"

        lines.append(f"<code>{ts_str}</code> {dot} <b>{pt.total_score:+.1f}</b>  {sub_txt}{tag}")

    if biggest_jump is not None:
        p_idx, c_idx, j_delta = biggest_jump
        prev_pt, cur_pt = points[p_idx], points[c_idx]
        j_ts = cur_pt.updated_at_utc.astimezone(tz).strftime("%m-%d %H:%M")
        drivers: list[str] = []
        if cur_pt.market_score is not None and prev_pt.market_score is not None:
            dm = cur_pt.market_score - prev_pt.market_score
            if abs(dm) >= 0.8:
                drivers.append(f"盘面 {dm:+.1f}")
        if cur_pt.fed_score is not None and prev_pt.fed_score is not None:
            df = cur_pt.fed_score - prev_pt.fed_score
            if abs(df) >= 0.5:
                drivers.append(f"联储 {df:+.1f}")
        if cur_pt.events_score is not None and prev_pt.events_score is not None:
            de = cur_pt.events_score - prev_pt.events_score
            if abs(de) >= 1.0:
                drivers.append(f"快讯 {de:+.1f}")
        drv_str = f"（{' · '.join(drivers)}）" if drivers else ""
        lines.append("━━━━━━━━━━━━━━━━━━")
        lines.append(
            f"💡 <b>最大拐点</b>（{j_ts}）：{prev_pt.total_score:+.1f} → {cur_pt.total_score:+.1f}"
            f"（<b>{j_delta:+.1f}</b>）{drv_str}"
        )
        if cur_pt.dominant_narrative:
            lines.append(f"📝 {escape_html(_trim_on_sentence(cur_pt.dominant_narrative, 130))}")

    lines.append("👇 点按钮切换周期，或生成<b>极简红绿柱图 / 交互式网页图</b>")
    return "\n".join(lines)


@dataclass(frozen=True)
class _RegimeBarBucket:
    label: str
    end_utc: datetime
    total_score: float
    market_score: Optional[float]
    fed_score: Optional[float]
    events_score: Optional[float]
    snapshot_version: int
    gap_before_hours: Optional[float] = None


def _aggregate_regime_buckets(
    points: list[MacroScorePoint],
    tz: ZoneInfo,
    *,
    gap_hours: float = 2.0,
    max_bars: int = 16,
) -> list[_RegimeBarBucket]:
    """Aggregate snapshots into <= `max_bars` chunky active bars, skipping empty offline windows."""
    if not points:
        return []
    if len(points) == 1:
        p = points[0]
        return [
            _RegimeBarBucket(
                label=p.updated_at_utc.astimezone(tz).strftime("%m-%d\n%H:%M"),
                end_utc=p.updated_at_utc,
                total_score=p.total_score,
                market_score=p.market_score,
                fed_score=p.fed_score,
                events_score=p.events_score,
                snapshot_version=p.snapshot_version,
            )
        ]

    # Pick smallest clean bucket size that yields <= max_bars non-empty buckets
    candidate_hours = (1, 2, 4, 6, 8, 12, 24, 48, 72, 120, 168)
    span_h = max((points[-1].updated_at_utc - points[0].updated_at_utc).total_seconds() / 3600.0, 1.0)
    min_h = 1 if span_h <= 26 else (4 if span_h <= 96 else (8 if span_h <= 240 else 24))
    chosen_groups: list[list[MacroScorePoint]] = []
    chosen_bh = min_h

    for bh in candidate_hours:
        if bh < min_h:
            continue
        bucket_sec = bh * 3600
        grouped: dict[int, list[MacroScorePoint]] = {}
        for p in points:
            key = int(p.updated_at_utc.timestamp()) // bucket_sec
            grouped.setdefault(key, []).append(p)
        ordered = [grouped[k] for k in sorted(grouped.keys())]
        chosen_groups = ordered
        chosen_bh = bh
        if len(ordered) <= max_bars:
            break

    # If still > max_bars (extremely long span), merge into evenly chunked groups
    if len(chosen_groups) > max_bars:
        step = len(chosen_groups) / float(max_bars)
        merged: list[list[MacroScorePoint]] = []
        for idx in range(max_bars):
            lo = int(round(idx * step))
            hi = int(round((idx + 1) * step))
            chunk = [p for grp in chosen_groups[lo:hi] for p in grp]
            if chunk:
                merged.append(chunk)
        chosen_groups = merged

    gap_sec = gap_hours * 3600.0
    use_day_fmt = chosen_bh >= 24
    buckets: list[_RegimeBarBucket] = []
    for g_idx, grp in enumerate(chosen_groups):
        rep = grp[-1]  # closing snapshot of this active bucket
        gap_before_h: Optional[float] = None
        if g_idx > 0:
            prev_last = chosen_groups[g_idx - 1][-1]
            dt_s = (grp[0].updated_at_utc - prev_last.updated_at_utc).total_seconds()
            if dt_s > max(gap_sec, chosen_bh * 3600 * 1.6):
                gap_before_h = dt_s / 3600.0
        local_dt = rep.updated_at_utc.astimezone(tz)
        lbl = local_dt.strftime("%m-%d") if use_day_fmt else local_dt.strftime("%m-%d\n%H:%M")
        buckets.append(
            _RegimeBarBucket(
                label=lbl,
                end_utc=rep.updated_at_utc,
                total_score=rep.total_score,
                market_score=rep.market_score,
                fed_score=rep.fed_score,
                events_score=rep.events_score,
                snapshot_version=rep.snapshot_version,
                gap_before_hours=gap_before_h,
            )
        )
    return buckets


def render_macro_regime_bar_chart(
    points: list[MacroScorePoint],
    output_path: Path,
    *,
    tz_name: str = "Asia/Tokyo",
    window_label: str = "近 72 小时",
    gap_hours: float = 2.0,
) -> Path:
    """Option 1: Mobile-friendly 4:3 red/green regime bar chart + 3-row component heatmap strip."""
    if not points:
        raise ValueError("Cannot render regime bar chart with zero scored snapshots")

    tz = ZoneInfo(tz_name)
    tz_abbr = points[-1].updated_at_utc.astimezone(tz).tzname() or tz_name.split("/")[-1]
    buckets = _aggregate_regime_buckets(points, tz=tz, gap_hours=gap_hours, max_bars=16)

    cjk_font = _detect_cjk_font()
    use_zh = cjk_font is not None
    if cjk_font:
        plt.rcParams["font.sans-serif"] = [cjk_font, "DejaVu Sans"]
    else:
        plt.rcParams["font.sans-serif"] = ["DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False

    n = len(buckets)
    xs = np.arange(n, dtype=float)
    vals = np.array([b.total_score for b in buckets], dtype=float)
    bar_colors = [
        "#10B981" if v >= 2.2 else ("#EF4444" if v <= -2.2 else "#94A3B8")
        for v in vals
    ]

    fig, (ax1, ax2) = plt.subplots(
        2,
        1,
        figsize=(8.6, 6.2),
        dpi=150,
        sharex=True,
        gridspec_kw={"height_ratios": [2.25, 1.0], "hspace": 0.14},
    )
    fig.patch.set_facecolor("#FFFFFF")

    # --- Panel 1: Bold Red/Green Regime Bars ---
    ax1.set_facecolor("#FFFFFF")
    ax1.axhspan(2.2, 11.4, color="#ECFDF5", alpha=0.55, zorder=0)
    ax1.axhspan(-2.2, 2.2, color="#F8FAFC", alpha=0.7, zorder=0)
    ax1.axhspan(-11.4, -2.2, color="#FEF2F2", alpha=0.55, zorder=0)
    ax1.axhline(0.0, color="#475569", linewidth=1.1, zorder=2)
    ax1.axhline(2.2, color="#10B981", linestyle=":", linewidth=0.9, alpha=0.75, zorder=1)
    ax1.axhline(-2.2, color="#EF4444", linestyle=":", linewidth=0.9, alpha=0.75, zorder=1)

    bar_w = 0.66 if n >= 5 else 0.44
    bars = ax1.bar(xs, vals, width=bar_w, color=bar_colors, edgecolor="#FFFFFF", linewidth=0.8, zorder=3)
    # Outline latest bar cleanly
    bars[-1].set_edgecolor("#0F172A")
    bars[-1].set_linewidth(1.8)

    # Direct numeric labels on bars (crisp, no overlapping)
    for i, v in enumerate(vals):
        y_off = 0.45 if v >= 0 else -0.45
        va = "bottom" if v >= 0 else "top"
        txt_col = "#047857" if v >= 2.2 else ("#B91C1C" if v <= -2.2 else "#475569")
        fw = "bold" if (i == n - 1 or abs(v) >= 2.2) else "normal"
        ax1.text(
            xs[i],
            v + y_off,
            f"{v:+.1f}",
            ha="center",
            va=va,
            fontsize=9.0 if n <= 12 else 8.0,
            fontweight=fw,
            color=txt_col,
            zorder=5,
        )

    # Mark compressed offline gaps with clean vertical dashed divider + pill badge
    for i, b in enumerate(buckets):
        if b.gap_before_hours is not None:
            div_x = i - 0.5
            ax1.axvline(div_x, color="#64748B", linestyle="--", linewidth=1.3, alpha=0.85, zorder=4)
            ax2.axvline(div_x, color="#64748B", linestyle="--", linewidth=1.3, alpha=0.85, zorder=4)
            gap_tag = (
                f"停机 {_fmt_gap_duration(b.gap_before_hours * 3600.0)}"
                if use_zh
                else f"Gap {_fmt_gap_duration(b.gap_before_hours * 3600.0)}"
            )
            ax1.text(
                div_x,
                10.6,
                gap_tag,
                ha="center",
                va="top",
                fontsize=8.2,
                fontweight="bold",
                color="#475569",
                bbox={"boxstyle": "round,pad=0.22", "facecolor": "#F1F5F9", "edgecolor": "#94A3B8", "alpha": 0.95},
                zorder=6,
            )

    latest = points[-1]
    latest_bias_txt = (
        ("偏多" if latest.total_score >= 2.2 else ("偏空" if latest.total_score <= -2.2 else "震荡"))
        if use_zh
        else latest.net_bias
    )
    title_str = (
        f"美股宏观评分柱图 · {window_label}（当前 {latest.total_score:+.1f} {latest_bias_txt} · v{latest.snapshot_version}）"
        if use_zh
        else f"US Equity Macro Score ({latest.total_score:+.1f} {latest_bias_txt} · v{latest.snapshot_version})"
    )
    ax1.set_title(title_str, fontsize=12.5, fontweight="bold", color="#0F172A", loc="left", pad=12)
    ax1.text(0.01, 0.92, "RISK_ON (+2.2)", transform=ax1.transAxes, fontsize=8.2, color="#047857", fontweight="bold")
    ax1.text(0.01, 0.04, "RISK_OFF (-2.2)", transform=ax1.transAxes, fontsize=8.2, color="#B91C1C", fontweight="bold")
    ax1.set_ylim(-11.5, 11.5)
    ax1.set_yticks([-10, -5, 0, 5, 10])
    ax1.spines["top"].set_visible(False)
    ax1.spines["left"].set_visible(False)
    ax1.yaxis.tick_right()
    ax1.grid(axis="y", linestyle="--", linewidth=0.5, color="#E2E8F0", zorder=0)
    ax1.tick_params(axis="both", labelsize=9.0, colors="#334155")

    # --- Panel 2: 3-Row Sub-Score Heatmap Strip (Market / Fed / News) ---
    matrix = np.full((3, n), np.nan, dtype=float)
    for i, b in enumerate(buckets):
        if b.market_score is not None:
            matrix[0, i] = b.market_score
        if b.fed_score is not None:
            matrix[1, i] = b.fed_score
        if b.events_score is not None:
            matrix[2, i] = b.events_score

    cmap = LinearSegmentedColormap.from_list(
        "macro_rg",
        ["#DC2626", "#FCA5A5", "#F8FAFC", "#86EFAC", "#059669"],
    ).with_extremes(bad="#F1F5F9")
    ax2.imshow(
        matrix,
        aspect="auto",
        cmap=cmap,
        vmin=-10.0,
        vmax=10.0,
        extent=[-0.5, n - 0.5, 2.5, -0.5],
        zorder=1,
    )
    # Subtle cell grid lines
    for y_sep in (0.5, 1.5):
        ax2.axhline(y_sep, color="#FFFFFF", linewidth=1.6, zorder=2)
    for x_sep in range(n - 1):
        ax2.axvline(x_sep + 0.5, color="#FFFFFF", linewidth=1.1, zorder=2)

    for r in range(3):
        for c in range(n):
            val = matrix[r, c]
            if np.isnan(val):
                continue
            txt_color = "#FFFFFF" if abs(val) >= 6.2 else "#0F172A"
            val_str = f"{val:+.0f}" if n >= 13 and abs(val) >= 9.95 else f"{val:+.1f}"
            ax2.text(
                c,
                r,
                val_str,
                ha="center",
                va="center",
                fontsize=8.2 if n <= 12 else 7.2,
                fontweight="bold",
                color=txt_color,
                zorder=3,
            )

    row_labels = ["盘面 35%", "联储 20%", "快讯 35%"] if use_zh else ["Market", "Fed", "News"]
    ax2.set_yticks([0, 1, 2])
    ax2.set_yticklabels(row_labels, fontsize=9.2, fontweight="bold", color="#1E293B")
    ax2.set_xticks(xs)
    ax2.set_xticklabels([b.label for b in buckets], fontsize=8.0 if n <= 12 else 7.2, color="#334155")
    ax2.set_xlim(-0.55, n - 0.45)
    for spine in ("top", "right", "left", "bottom"):
        ax2.spines[spine].set_color("#CBD5E1")
        ax2.spines[spine].set_linewidth(0.8)
    sub_hdr = (
        f"分项热力条（绿=偏多 · 红=偏空 · 时区 {tz_abbr} · 已压缩停机空白）"
        if use_zh
        else f"Sub-Score Heatmap (Green=Bullish · Red=Bearish · {tz_abbr})"
    )
    ax2.set_title(sub_hdr, fontsize=9.8, fontweight="bold", color="#334155", loc="left", pad=6)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output_path, dpi=150, bbox_inches="tight", facecolor="#FFFFFF")
    plt.close(fig)
    return output_path


def render_macro_interactive_html(
    points: list[MacroScorePoint],
    output_path: Path,
    *,
    tz_name: str = "Asia/Tokyo",
    window_label: str = "近 72 小时",
    gap_hours: float = 2.0,
) -> Path:
    """Option 3A: Zero-CDN, 100% offline self-contained interactive HTML chart for mobile & desktop."""
    if not points:
        raise ValueError("Cannot render interactive HTML with zero scored snapshots")

    tz = ZoneInfo(tz_name)
    tz_abbr = points[-1].updated_at_utc.astimezone(tz).tzname() or tz_name.split("/")[-1]
    sampled = _downsample_preserving_extrema(points, max_points=360, gap_hours=gap_hours, jump_threshold=0.6)
    true_gaps = _find_true_gaps(points, gap_hours=gap_hours)

    payload: list[dict[str, object]] = []
    for idx, p in enumerate(sampled):
        dt_local = p.updated_at_utc.astimezone(tz)
        gap_before_h = 0.0
        if idx > 0 and (sampled[idx - 1].updated_at_utc, p.updated_at_utc) in true_gaps:
            gap_before_h = round(
                (p.updated_at_utc - sampled[idx - 1].updated_at_utc).total_seconds() / 3600.0, 1
            )
        payload.append(
            {
                "t": dt_local.strftime("%m-%d %H:%M"),
                "ts": int(p.updated_at_utc.timestamp() * 1000),
                "v": p.snapshot_version,
                "s": round(p.total_score, 2),
                "m": round(p.market_score, 2) if p.market_score is not None else None,
                "f": round(p.fed_score, 2) if p.fed_score is not None else None,
                "e": round(p.events_score, 2) if p.events_score is not None else None,
                "b": p.net_bias,
                "n": p.dominant_narrative,
                "d": list(p.key_drivers),
                "g": gap_before_h,
            }
        )

    first, last = points[0], points[-1]
    hi = max(points, key=lambda p: p.total_score)
    lo = min(points, key=lambda p: p.total_score)
    delta = last.total_score - first.total_score
    data_json = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")

    title_safe = escape_html(f"美股宏观评分交互看板 · {window_label}")
    bias_zh = _BIAS_SHORT_ZH.get(last.net_bias, escape_html(last.net_bias))

    html_doc = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1">
<title>{title_safe}</title>
<style>
  :root {{ --bg:#0f172a; --card:#1e293b; --muted:#94a3b8; --text:#f8fafc; --border:#334155; --green:#10b981; --red:#ef4444; --amber:#f59e0b; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; padding:14px; font-family:-apple-system,BlinkMacSystemFont,"Microsoft YaHei","PingFang SC",sans-serif; background:var(--bg); color:var(--text); }}
  .wrap {{ max-width:980px; margin:0 auto; }}
  .hdr {{ display:flex; flex-wrap:wrap; justify-content:space-between; align-items:baseline; gap:8px; margin-bottom:12px; }}
  .hdr h1 {{ margin:0; font-size:18px; }}
  .sub {{ color:var(--muted); font-size:12px; }}
  .kpis {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(145px,1fr)); gap:10px; margin-bottom:12px; }}
  .kpi {{ background:var(--card); border:1px solid var(--border); border-radius:10px; padding:10px 12px; }}
  .kpi .lbl {{ color:var(--muted); font-size:11px; margin-bottom:4px; }}
  .kpi .val {{ font-size:19px; font-weight:700; }}
  .pos {{ color:var(--green); }} .neg {{ color:var(--red); }} .neu {{ color:#e2e8f0; }}
  .bar {{ display:flex; flex-wrap:wrap; gap:8px; margin-bottom:10px; align-items:center; }}
  button {{ background:var(--card); color:var(--text); border:1px solid var(--border); border-radius:8px; padding:6px 11px; font-size:12px; cursor:pointer; }}
  button.active {{ background:#2563eb; border-color:#3b82f6; font-weight:600; }}
  .panel {{ background:var(--card); border:1px solid var(--border); border-radius:12px; padding:12px; margin-bottom:12px; position:relative; }}
  canvas {{ width:100%; display:block; touch-action:pan-y; }}
  #tip {{ margin-top:10px; padding:12px 14px; background:#0b1220; border:1px solid var(--border); border-radius:8px; font-size:13px; line-height:1.65; min-height:72px; height:auto; overflow:visible; white-space:normal; word-break:break-word; overflow-wrap:anywhere; }}
  .drv-list {{ margin:6px 0 0 0; padding-left:18px; color:#94a3b8; font-size:12px; line-height:1.55; }}
  .tbl-wrap {{ width:100%; overflow-x:auto; }}
  .tbl {{ width:100%; border-collapse:collapse; font-size:12.5px; }}
  .tbl th,.tbl td {{ padding:8px 8px; border-bottom:1px solid var(--border); text-align:left; vertical-align:top; line-height:1.55; }}
  .tbl td.narr-cell {{ min-width:240px; white-space:normal; word-break:break-word; overflow-wrap:anywhere; }}
  .tbl th {{ color:var(--muted); font-weight:600; white-space:nowrap; }}
  .pill {{ display:inline-block; padding:2px 7px; border-radius:999px; font-size:11px; font-weight:600; }}
</style>
</head>
<body>
<div class="wrap">
  <div class="hdr">
    <h1>📈 {title_safe}</h1>
    <div class="sub">共 {len(points)} 个原始快照 · 时区 {escape_html(tz_abbr)} · 鼠标悬停或手指滑动图表查看任意时刻详情</div>
  </div>
  <div class="kpis">
    <div class="kpi"><div class="lbl">当前评分 · v{last.snapshot_version}</div><div class="val {'pos' if last.total_score >= 2.2 else ('neg' if last.total_score <= -2.2 else 'neu')}">{last.total_score:+.1f} ({escape_html(bias_zh)})</div></div>
    <div class="kpi"><div class="lbl">区间净变化</div><div class="val {'pos' if delta >= 0 else 'neg'}">{first.total_score:+.1f} → {last.total_score:+.1f} ({delta:+.1f})</div></div>
    <div class="kpi"><div class="lbl">区间最高 / 最低</div><div class="val neu"><span class="pos">{hi.total_score:+.1f}</span> / <span class="neg">{lo.total_score:+.1f}</span></div></div>
    <div class="kpi"><div class="lbl">当前三分项（盘 / 联 / 讯）</div><div class="val neu" style="font-size:15px">{f"{last.market_score:+.1f}" if last.market_score is not None else "—"} / {f"{last.fed_score:+.1f}" if last.fed_score is not None else "—"} / {f"{last.events_score:+.1f}" if last.events_score is not None else "—"}</div></div>
  </div>
  <div class="bar">
    <button id="mLine" class="active" onclick="setMode('line')">📈 折线图</button>
    <button id="mBar" onclick="setMode('bar')">📊 红绿柱图</button>
    <button id="gComp" class="active" onclick="toggleGap()">✂️ 压缩停机空窗</button>
    <button onclick="setRange('all')">全部</button>
    <button onclick="setRange('24h')">近 24h</button>
    <button onclick="setRange('50')">最后 50 点</button>
  </div>
  <div class="panel">
    <canvas id="c1" height="270"></canvas>
    <canvas id="c2" height="145" style="margin-top:8px"></canvas>
    <div id="tip">👆 移动鼠标或用手指在图上左右滑动，可实时查看每个快照的精确时间、盘面/联储/快讯分值与完整主导叙事。</div>
  </div>
  <div class="panel">
    <div style="font-weight:700;margin-bottom:8px;font-size:14px;">⚡ 关键拐点与状态切换记录</div>
    <div class="tbl-wrap">
      <table class="tbl">
        <thead><tr><th>时间 ({escape_html(tz_abbr)})</th><th>总分</th><th>盘 / 联 / 讯</th><th>变化</th><th>完整主导叙事</th></tr></thead>
        <tbody id="jumpBody"></tbody>
      </table>
    </div>
  </div>
</div>
<script>
const ALL = {data_json};
let view = ALL.slice();
let mode = 'line';
let compressGap = true;
let hoverIdx = view.length - 1;

function fmt(v) {{ return v === null || v === undefined ? '—' : (v >= 0 ? '+' : '') + v.toFixed(1); }}
function colFor(v) {{ return v >= 2.2 ? '#10b981' : (v <= -2.2 ? '#f43f5e' : '#94a3b8'); }}
function esc(s) {{ return String(s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;'); }}

function setMode(m) {{
  mode = m;
  document.getElementById('mBar').classList.toggle('active', m === 'bar');
  document.getElementById('mLine').classList.toggle('active', m === 'line');
  draw();
}}
function toggleGap() {{
  compressGap = !compressGap;
  document.getElementById('gComp').classList.toggle('active', compressGap);
  document.getElementById('gComp').textContent = compressGap ? '✂️ 压缩停机空窗' : '🕒 真实时间轴';
  draw();
}}
function setRange(r) {{
  if (r === 'all') view = ALL.slice();
  else if (r === '50') view = ALL.slice(-50);
  else if (r === '24h') {{
    const cut = ALL[ALL.length - 1].ts - 24 * 3600 * 1000;
    view = ALL.filter(d => d.ts >= cut);
    if (view.length < 2) view = ALL.slice(-20);
  }}
  hoverIdx = view.length - 1;
  draw();
}}

function xPositions(W, padL, padR) {{
  const n = view.length;
  const usable = W - padL - padR;
  if (n <= 1) return [padL + usable / 2];
  if (compressGap) {{
    return view.map((_, i) => padL + (i / (n - 1)) * usable);
  }}
  const t0 = view[0].ts, span = Math.max(view[n - 1].ts - t0, 60000);
  return view.map(d => padL + ((d.ts - t0) / span) * usable);
}}

function setupCanvas(id, cssH) {{
  const c = document.getElementById(id);
  const dpr = window.devicePixelRatio || 1;
  const W = c.clientWidth || 720;
  c.width = Math.round(W * dpr);
  c.height = Math.round(cssH * dpr);
  const ctx = c.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  return {{ c, ctx, W, H: cssH }};
}}

function draw() {{
  const padL = 14, padR = 44, padT = 18, padB = 26;
  const {{ ctx: g1, W, H: H1 }} = setupCanvas('c1', 270);
  const {{ ctx: g2, H: H2 }} = setupCanvas('c2', 145);
  const xs = xPositions(W, padL, padR);
  const y1 = v => padT + ((10.8 - v) / 21.6) * (H1 - padT - padB);
  const y2 = v => 20 + ((10.8 - v) / 21.6) * (H2 - 48);

  // Panel 1 background zones
  g1.fillStyle = 'rgba(16,185,129,0.07)'; g1.fillRect(padL, y1(10.8), W - padL - padR, y1(2.2) - y1(10.8));
  g1.fillStyle = 'rgba(244,63,94,0.07)'; g1.fillRect(padL, y1(-2.2), W - padL - padR, y1(-10.8) - y1(-2.2));
  [-10, -5, -2.2, 0, 2.2, 5, 10].forEach(lv => {{
    const yy = y1(lv);
    g1.strokeStyle = lv === 0 ? '#64748b' : (lv === 2.2 ? 'rgba(16,185,129,0.45)' : (lv === -2.2 ? 'rgba(244,63,94,0.45)' : 'rgba(148,163,184,0.16)'));
    g1.setLineDash(lv === 0 ? [] : [4, 4]);
    g1.beginPath(); g1.moveTo(padL, yy); g1.lineTo(W - padR, yy); g1.stroke();
    g1.setLineDash([]);
    g1.fillStyle = '#94a3b8'; g1.font = '11px sans-serif'; g1.textAlign = 'left';
    g1.fillText((lv > 0 ? '+' : '') + lv, W - padR + 5, yy + 4);
  }});

  // Gap markers
  view.forEach((d, i) => {{
    if (i > 0 && d.g >= 2) {{
      const gx = (xs[i - 1] + xs[i]) / 2;
      if (!compressGap) {{
        g1.fillStyle = 'rgba(148,163,184,0.12)';
        g1.fillRect(xs[i - 1], padT, xs[i] - xs[i - 1], H1 - padT - padB);
      }}
      g1.strokeStyle = '#94a3b8'; g1.setLineDash([4, 3]);
      g1.beginPath(); g1.moveTo(gx, padT); g1.lineTo(gx, H1 - padB); g1.stroke();
      g1.setLineDash([]);
      g1.fillStyle = '#cbd5e1'; g1.font = '10px sans-serif'; g1.textAlign = 'center';
      g1.fillText('⏸' + d.g + 'h', gx, padT + 11);
    }}
  }});

  if (mode === 'bar') {{
    const bw = Math.max(2, Math.min(18, ((W - padL - padR) / Math.max(view.length, 1)) * 0.72));
    const y0 = y1(0);
    view.forEach((d, i) => {{
      const yy = y1(d.s);
      g1.fillStyle = colFor(d.s);
      g1.fillRect(xs[i] - bw / 2, Math.min(y0, yy), bw, Math.max(1.5, Math.abs(yy - y0)));
    }});
  }} else {{
    const y0 = y1(0);
    for (let i = 1; i < view.length; i++) {{
      if (view[i].g >= 2) continue;
      const x0 = xs[i - 1], x1 = xs[i], v0 = view[i - 1].s, v1 = view[i].s;
      const drawSeg = (ax, av, bx, bv) => {{
        const pos = (av + bv) >= 0;
        const col = pos ? '#10b981' : '#f43f5e';
        const fill = pos ? 'rgba(16,185,129,0.16)' : 'rgba(244,63,94,0.16)';
        g1.fillStyle = fill;
        g1.beginPath(); g1.moveTo(ax, y0); g1.lineTo(ax, y1(av)); g1.lineTo(bx, y1(bv)); g1.lineTo(bx, y0); g1.closePath(); g1.fill();
        g1.strokeStyle = col; g1.lineWidth = 2.4; g1.lineCap = 'round';
        g1.beginPath(); g1.moveTo(ax, y1(av)); g1.lineTo(bx, y1(bv)); g1.stroke();
      }};
      if ((v0 > 0 && v1 < 0) || (v0 < 0 && v1 > 0)) {{
        const xz = x0 + (v0 / (v0 - v1)) * (x1 - x0);
        drawSeg(x0, v0, xz, 0);
        drawSeg(xz, 0, x1, v1);
      }} else {{
        drawSeg(x0, v0, x1, v1);
      }}
    }}
  }}

  // Panel 2 sub-scores + right axis scale
  [-10, 0, 10].forEach(lv => {{
    const yy = y2(lv);
    g2.strokeStyle = lv === 0 ? '#475569' : 'rgba(148,163,184,0.14)';
    g2.setLineDash(lv === 0 ? [] : [3, 3]);
    g2.beginPath(); g2.moveTo(padL, yy); g2.lineTo(W - padR, yy); g2.stroke();
    g2.setLineDash([]);
    g2.fillStyle = '#64748b'; g2.font = '10px sans-serif'; g2.textAlign = 'left';
    g2.fillText((lv > 0 ? '+' : '') + lv, W - padR + 5, yy + 3);
  }});
  const series = [['m', '#38bdf8', '盘面'], ['f', '#a78bfa', '联储'], ['e', '#fbbf24', '快讯']];
  series.forEach(([k, col, lbl], si) => {{
    g2.strokeStyle = col; g2.lineWidth = 1.7;
    g2.beginPath();
    let pen = false;
    view.forEach((d, i) => {{
      if (d[k] === null || (i > 0 && d.g >= 2)) {{ pen = false; return; }}
      const yy = y2(d[k]);
      if (!pen) {{ g2.moveTo(xs[i], yy); pen = true; }} else {{ g2.lineTo(xs[i], yy); }}
    }});
    g2.stroke();
    g2.fillStyle = col; g2.font = '11px sans-serif'; g2.textAlign = 'left';
    g2.fillText('■ ' + lbl, padL + si * 58, 12);
  }});

  // X ticks on Panel 2 (clean spacing below -10 line)
  const tickCount = Math.min(6, view.length);
  g2.fillStyle = '#94a3b8'; g2.font = '10.5px sans-serif'; g2.textAlign = 'center';
  for (let k = 0; k < tickCount; k++) {{
    const idx = tickCount === 1 ? 0 : Math.round((k / (tickCount - 1)) * (view.length - 1));
    g2.fillText(view[idx].t, Math.max(padL + 30, Math.min(W - padR - 30, xs[idx])), H2 - 5);
  }}

  // Hover crosshair + complete detail box
  if (hoverIdx >= 0 && hoverIdx < view.length) {{
    const d = view[hoverIdx], hx = xs[hoverIdx];
    [{{ g: g1, h: H1, b: 18 }}, {{ g: g2, h: H2, b: 24 }}].forEach(o => {{
      o.g.strokeStyle = 'rgba(248,250,252,0.55)'; o.g.setLineDash([3, 3]);
      o.g.beginPath(); o.g.moveTo(hx, 8); o.g.lineTo(hx, o.h - o.b); o.g.stroke();
      o.g.setLineDash([]);
    }});
    g1.fillStyle = '#ffffff'; g1.beginPath(); g1.arc(hx, y1(d.s), 4.5, 0, Math.PI * 2); g1.fill();
    const narr = d.n ? '<div style="margin-top:6px;color:#e2e8f0">📝 ' + esc(d.n) + '</div>' : '';
    const drvs = (d.d && d.d.length)
      ? '<ul class="drv-list">' + d.d.map(x => '<li>' + esc(x) + '</li>').join('') + '</ul>'
      : '';
    document.getElementById('tip').innerHTML =
      '<div><b>' + d.t + '</b> (v' + d.v + ') ｜ 综合评分 <b style="color:' + colFor(d.s) + '">' + fmt(d.s) + '</b> (' + esc(d.b) + ')' +
      ' ｜ 盘面 <b>' + fmt(d.m) + '</b> · 联储 <b>' + fmt(d.f) + '</b> · 快讯 <b>' + fmt(d.e) + '</b></div>' + narr + drvs;
  }}
}}

function handlePointer(evt, canvas) {{
  const rect = canvas.getBoundingClientRect();
  const cx = (evt.touches ? evt.touches[0].clientX : evt.clientX) - rect.left;
  const xs = xPositions(rect.width, 14, 44);
  let best = 0, bestD = Infinity;
  xs.forEach((x, i) => {{ const d = Math.abs(x - cx); if (d < bestD) {{ bestD = d; best = i; }} }});
  hoverIdx = best;
  draw();
}}

['c1', 'c2'].forEach(id => {{
  const el = document.getElementById(id);
  el.addEventListener('mousemove', e => handlePointer(e, el));
  el.addEventListener('touchmove', e => handlePointer(e, el), {{ passive: true }});
  el.addEventListener('click', e => handlePointer(e, el));
}});

// Populate turning points table
const tbody = document.getElementById('jumpBody');
const jumps = [];
for (let i = 1; i < ALL.length; i++) {{
  const d = ALL[i].s - ALL[i - 1].s;
  if (Math.abs(d) >= 1.2 || ALL[i].g >= 2) jumps.push({{ cur: ALL[i], prev: ALL[i - 1], d }});
}}
if (!jumps.length && ALL.length) jumps.push({{ cur: ALL[ALL.length - 1], prev: ALL[0], d: ALL[ALL.length - 1].s - ALL[0].s }});
jumps.slice(-15).reverse().forEach(j => {{
  const tr = document.createElement('tr');
  const tag = j.cur.g >= 2 ? '⏸停机' + j.cur.g + 'h ' : '';
  tr.innerHTML = '<td style="white-space:nowrap">' + j.cur.t + '</td>' +
    '<td style="font-weight:700;white-space:nowrap;color:' + colFor(j.cur.s) + '">' + fmt(j.cur.s) + '</td>' +
    '<td style="white-space:nowrap">' + fmt(j.cur.m) + ' / ' + fmt(j.cur.f) + ' / ' + fmt(j.cur.e) + '</td>' +
    '<td style="white-space:nowrap;color:' + (j.d >= 0 ? '#10b981' : '#f43f5e') + '">' + tag + fmt(j.d) + '</td>' +
    '<td class="narr-cell" style="color:#cbd5e1">' + esc(j.cur.n || '—') + '</td>';
  tbody.appendChild(tr);
}});

window.addEventListener('resize', draw);
draw();
</script>
</body>
</html>
"""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(html_doc, encoding="utf-8")
    return output_path

