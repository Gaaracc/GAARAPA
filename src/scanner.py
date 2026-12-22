"""F03: Two-Stage Multi-Timeframe Scanner (1W/1D Stage-1 Filter -> 1H Stage-2 Drill-Down).

Strictly 0-Token deterministic local computation with:
- Earnings blackout 0-Token short-circuit (STK-NEV-001)
- Stage-1 Decision Table (DD-F03 F03-P05)
- 1D Anchor projection onto 1H (DD-F03 F03-P06)
- Cross-timeframe direction hard lock (allowed / forbidden directions)
- Persistent PG16 TBL-08 idempotent lock (uq_analysis_runs_auto_dedup)
- 4-scale PNG chart rendering & FS-03 pending job packaging
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, Optional

import pandas as pd
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.bpa_engine import BPAEngineError, analyze_bpa_structure
from src.chart_protocol import StandardizedBarWindow
from src.chart_renderer import render_four_scale_charts, should_plot_pb50
from src.core.event_bus import EventBus
from src.core.events import ScanCandidateReadyEvent
from src.objective_facts import (
    ObjectiveFactsBundle,
    build_standardized_bar_window,
    compute_objective_facts,
)
from src.schemas import (
    AnchorLine,
    BenchmarkContext,
    BPAStructureSnapshot,
    HTFAnchors,
)

UTC = timezone.utc

Stage1Status = Literal["IDLE", "CANDIDATE_ACTIVE", "BLOCKED_EARNINGS", "BLOCKED_TRAP"]
TriggerSource = Literal["SCHEDULE_1D", "SCHEDULE_1H", "MACRO_SURGE", "MANUAL_CMD"]


class Stage1ScanResult(BaseModel):
    symbol: str
    stage1_status: Stage1Status
    reason: str
    snapshot_1d: Optional[BPAStructureSnapshot] = None
    htf_anchors: Optional[HTFAnchors] = None
    error_code: Optional[str] = None


class Stage2DrillResult(BaseModel):
    symbol: str
    triggered: bool
    reason: str
    run_id: Optional[str] = None
    dedup_skipped: bool = False
    snapshot_1h: Optional[BPAStructureSnapshot] = None
    bar_window_1h: Optional[StandardizedBarWindow] = None
    objective_facts_1h: Optional[ObjectiveFactsBundle] = None
    chart_paths: dict[str, str] = Field(default_factory=dict)
    pending_job_path: Optional[str] = None
    error_code: Optional[str] = None


def _extract_bar_close_utc(df: pd.DataFrame) -> datetime:
    col = "bar_close_utc" if "bar_close_utc" in df.columns else df.columns[0]
    ts = pd.to_datetime(df[col].iloc[-1], utc=True)
    return ts.to_pydatetime()


def build_benchmark_context(
    df_spy_1w: Optional[pd.DataFrame],
    df_spy_1d: Optional[pd.DataFrame],
    df_qqq_1w: Optional[pd.DataFrame],
    df_qqq_1d: Optional[pd.DataFrame],
    df_vix_1d: Optional[pd.DataFrame] = None,
) -> BenchmarkContext:
    """Compute SPY/QQQ 1D market cycles and ^VIX 20-day percentile."""
    spy_cycle = "TRADING_RANGE"
    qqq_cycle = "TRADING_RANGE"
    vix_close = None
    vix_pct = None

    if df_spy_1w is not None and df_spy_1d is not None and len(df_spy_1d) >= 30:
        spy_snap = analyze_bpa_structure(df_spy_1w, df_spy_1d, "SPY", "1W", "1D", is_etf=True)
        spy_cycle = spy_snap.ltf_market_cycle
    if df_qqq_1w is not None and df_qqq_1d is not None and len(df_qqq_1d) >= 30:
        qqq_snap = analyze_bpa_structure(df_qqq_1w, df_qqq_1d, "QQQ", "1W", "1D", is_etf=True)
        qqq_cycle = qqq_snap.ltf_market_cycle
    if df_vix_1d is not None and not df_vix_1d.empty:
        closes = df_vix_1d["close"].astype(float)
        vix_close = round(float(closes.iloc[-1]), 2)
        tail = closes.iloc[-min(20, len(closes)) :]
        vix_pct = round(float((tail <= vix_close).mean() * 100.0), 1)

    return BenchmarkContext(
        spy_cycle=spy_cycle,
        qqq_cycle=qqq_cycle,
        vix_close=vix_close,
        vix_20d_pct=vix_pct,
    )


def _extract_1d_anchors(
    symbol: str,
    df_1d: pd.DataFrame,
    snap_1d: BPAStructureSnapshot,
    candidate_zone_types: list[str],
    benchmark_ctx: BenchmarkContext,
    days_to_earnings: Optional[int],
) -> HTFAnchors:
    """F03-P06 (V2.3): Cycle-aware + proximity-scored extraction of <= 5 actionable 1D AnchorLines."""
    anchors: list[AnchorLine] = []
    ch = snap_1d.active_channel
    c1d = snap_1d.effective_market_cycle
    px = float(snap_1d.current_price)
    atr_1d = max(float(snap_1d.atr_20_ltf), 1e-6)

    # Always include 1D EMA20 as core dynamic magnet
    anchors.append(
        AnchorLine(
            kind="1D_EMA20",
            price=round(snap_1d.ema20_ltf, 4),
            label=f"1D EMA20 {snap_1d.ema20_ltf:.2f}",
            priority=1,
        )
    )

    if c1d in ("TRADING_RANGE", "UNCERTAIN"):
        # Inside TR or UNCERTAIN: prioritize range bounds (never slanted parallel channels or 50%PB!)
        tr_mid = 0.5 * (snap_1d.range_high + snap_1d.range_low)
        anchors.append(
            AnchorLine(
                kind="1D_TR_HIGH",
                price=round(snap_1d.range_high, 4),
                label=f"1D 区间上沿 {snap_1d.range_high:.2f}",
                priority=1,
            )
        )
        anchors.append(
            AnchorLine(
                kind="1D_TR_LOW",
                price=round(snap_1d.range_low, 4),
                label=f"1D 区间下沿 {snap_1d.range_low:.2f}",
                priority=1,
            )
        )
        if c1d == "TRADING_RANGE":
            anchors.append(
                AnchorLine(
                    kind="1D_TR_MID",
                    price=round(tr_mid, 4),
                    label=f"1D 区间中轴 {tr_mid:.2f}",
                    priority=1,
                )
            )
    elif c1d in ("SPIKE_BULL", "SPIKE_BEAR"):
        # Breakout / Spike: prioritize prior TR edge (for BO Pullback) + Breakout Level + MM Target + Major Swing
        if c1d == "SPIKE_BULL" and snap_1d.prior_tr_high is not None:
            anchors.append(
                AnchorLine(
                    kind="1D_BO_POINT",
                    price=round(snap_1d.prior_tr_high, 4),
                    label=f"1D 原区间上沿 {snap_1d.prior_tr_high:.2f}",
                    priority=1,
                )
            )
        elif c1d == "SPIKE_BEAR" and snap_1d.prior_tr_low is not None:
            anchors.append(
                AnchorLine(
                    kind="1D_BO_POINT",
                    price=round(snap_1d.prior_tr_low, 4),
                    label=f"1D 原区间下沿 {snap_1d.prior_tr_low:.2f}",
                    priority=1,
                )
            )
        else:
            for ln in snap_1d.structural_lines:
                if ln.kind == "BREAKOUT_LEVEL":
                    anchors.append(
                        AnchorLine(
                            kind="1D_BO_POINT",
                            price=round(ln.end_price, 4),
                            label=f"1D 突破点 {ln.end_price:.2f}",
                            priority=1,
                        )
                    )
                    break
        want_dir = "BULLISH" if c1d == "SPIKE_BULL" else "BEARISH"
        dir_mms = [m for m in snap_1d.active_measured_moves if m.direction == want_dir]
        if dir_mms:
            best_mm = min(dir_mms, key=lambda m: abs(m.price - px))
            anchors.append(
                AnchorLine(
                    kind="1D_MM_TARGET",
                    price=round(best_mm.price, 4),
                    label=f"1D 等距目标 {best_mm.price:.2f}",
                    priority=1,
                )
            )
        if c1d == "SPIKE_BULL" and snap_1d.major_hl_price is not None:
            anchors.append(
                AnchorLine(
                    kind="1D_MAJOR_HL",
                    price=round(snap_1d.major_hl_price, 4),
                    label=f"1D MHL主支撑 {snap_1d.major_hl_price:.2f}",
                    priority=1,
                )
            )
        elif c1d == "SPIKE_BEAR" and snap_1d.major_lh_price is not None:
            anchors.append(
                AnchorLine(
                    kind="1D_MAJOR_LH",
                    price=round(snap_1d.major_lh_price, 4),
                    label=f"1D MLH主压力 {snap_1d.major_lh_price:.2f}",
                    priority=1,
                )
            )
    else:
        # Channel regimes: use real swing structural endpoints when available, and 50%PB strictly on-demand
        upper_ref = ch.upper_end
        lower_ref = ch.lower_end
        for ln in snap_1d.structural_lines:
            if ln.kind in ("WEDGE_UPPER", "CHANNEL_LINE") and ln.end_price >= px - 2.0 * atr_1d:
                upper_ref = ln.end_price
            elif ln.kind in ("WEDGE_LOWER", "TRENDLINE") and ln.end_price <= px + 2.0 * atr_1d:
                lower_ref = ln.end_price
        anchors.append(
            AnchorLine(
                kind="1D_CHANNEL_UPPER",
                price=round(upper_ref, 4),
                label=f"1D 通道上沿 {upper_ref:.2f}",
                priority=1,
            )
        )
        anchors.append(
            AnchorLine(
                kind="1D_CHANNEL_LOWER",
                price=round(lower_ref, 4),
                label=f"1D 通道下沿 {lower_ref:.2f}",
                priority=1,
            )
        )
        if should_plot_pb50(snap_1d) and snap_1d.pb_50_price is not None:
            anchors.append(
                AnchorLine(
                    kind="1D_PB_50",
                    price=round(snap_1d.pb_50_price, 4),
                    label=f"1D 50%PB {snap_1d.pb_50_price:.2f}",
                    priority=1,
                )
            )
        is_bull_ch = c1d in ("TIGHT_BULL_CHANNEL", "BROAD_BULL_CHANNEL")
        if snap_1d.major_hl_price is not None:
            anchors.append(
                AnchorLine(
                    kind="1D_MAJOR_HL",
                    price=round(snap_1d.major_hl_price, 4),
                    label=f"1D MHL主支撑 {snap_1d.major_hl_price:.2f}",
                    priority=1 if is_bull_ch else 2,
                )
            )
        if snap_1d.major_lh_price is not None:
            anchors.append(
                AnchorLine(
                    kind="1D_MAJOR_LH",
                    price=round(snap_1d.major_lh_price, 4),
                    label=f"1D MLH主压力 {snap_1d.major_lh_price:.2f}",
                    priority=1 if not is_bull_ch else 2,
                )
            )

    # Priority 2 magnets: open gap edge, nearest MM (if not already present), PDH/PDL
    if snap_1d.open_gap_edges:
        edge = min(snap_1d.open_gap_edges, key=lambda g: abs(g - px))
        anchors.append(
            AnchorLine(
                kind="1D_GAP_EDGE",
                price=round(edge, 4),
                label=f"1D 缺口 {edge:.2f}",
                priority=1 if abs(edge - px) <= 1.5 * atr_1d else 2,
            )
        )
    if not any(a.kind == "1D_MM_TARGET" for a in anchors) and snap_1d.active_measured_moves:
        near_mm = min(snap_1d.active_measured_moves, key=lambda m: abs(m.price - px))
        if abs(near_mm.price - px) <= 4.0 * atr_1d:
            anchors.append(
                AnchorLine(
                    kind="1D_MM_TARGET",
                    price=round(near_mm.price, 4),
                    label=f"1D 等距 {near_mm.price:.2f}",
                    priority=2,
                )
            )
    if len(df_1d) >= 2:
        prev = df_1d.iloc[-1]
        anchors.append(
            AnchorLine(
                kind="PREV_DAY_HIGH",
                price=round(float(prev["high"]), 4),
                label=f"PDH {float(prev['high']):.2f}",
                priority=2,
            )
        )
        anchors.append(
            AnchorLine(
                kind="PREV_DAY_LOW",
                price=round(float(prev["low"]), 4),
                label=f"PDL {float(prev['low']):.2f}",
                priority=2,
            )
        )

    # Score by (priority, normalized distance from current price), deduplicating overlapping levels
    anchors.sort(key=lambda a: (a.priority, abs(a.price - px) / atr_1d))
    deduped: list[AnchorLine] = []
    for anc in anchors:
        if any(abs(anc.price - ex.price) <= 0.12 * atr_1d and anc.kind != "1D_EMA20" for ex in deduped):
            continue
        deduped.append(anc)
        if len(deduped) >= 5:
            break
    anchors = deduped

    # Directional hard lock per DD-F03 F03-P06 (never lock direction on UNCERTAIN 1D structure)
    allowed: list[Literal["LONG", "SHORT"]]
    forbidden: list[Literal["LONG", "SHORT"]]
    c1d = snap_1d.effective_market_cycle
    if c1d in ("SPIKE_BULL", "TIGHT_BULL_CHANNEL") and not snap_1d.has_trendline_break:
        allowed, forbidden = ["LONG"], ["SHORT"]
    elif c1d in ("SPIKE_BEAR", "TIGHT_BEAR_CHANNEL") and not snap_1d.has_trendline_break:
        allowed, forbidden = ["SHORT"], ["LONG"]
    elif c1d == "TRADING_RANGE":
        if snap_1d.tr_breakout_state == "BREAKOUT_CONFIRMED" and snap_1d.tr_breakout_direction == "UP":
            allowed, forbidden = ["LONG"], ["SHORT"]
        elif snap_1d.tr_breakout_state == "BREAKOUT_CONFIRMED" and snap_1d.tr_breakout_direction == "DOWN":
            allowed, forbidden = ["SHORT"], ["LONG"]
        elif snap_1d.tr_breakout_state == "BO_ATTEMPT":
            allowed, forbidden = ["LONG", "SHORT"], []
        elif snap_1d.range_position_pct < 0.35:
            allowed, forbidden = ["LONG"], ["SHORT"]
        elif snap_1d.range_position_pct > 0.65:
            allowed, forbidden = ["SHORT"], ["LONG"]
        else:
            allowed, forbidden = ["LONG", "SHORT"], []
    else:
        allowed, forbidden = ["LONG", "SHORT"], []

    return HTFAnchors(
        symbol=symbol,
        as_of_1d_close_utc=_extract_bar_close_utc(df_1d),
        htf_1w_cycle=snap_1d.htf_market_cycle,
        htf_1d_cycle=snap_1d.ltf_market_cycle,
        always_in_1d=snap_1d.always_in,
        candidate_zone_types=candidate_zone_types,
        allowed_directions=allowed,
        forbidden_directions=forbidden,
        anchor_lines=anchors,
        benchmark_context=benchmark_ctx,
        days_to_earnings=days_to_earnings,
    )


def evaluate_stage1(
    symbol: str,
    df_1w: pd.DataFrame,
    df_1d: pd.DataFrame,
    benchmark_ctx: Optional[BenchmarkContext] = None,
    days_to_earnings: Optional[int] = None,
    is_etf: bool = False,
    manual_force: bool = False,
    min_1d_bars: int = 60,
) -> Stage1ScanResult:
    """F03-P02..P06: 0-Token Stage-1 1W/1D Opportunity Zone & Trap Filter."""
    bctx = benchmark_ctx or BenchmarkContext()

    # F03-P02: Earnings Blackout 0-Token Short-Circuit (STK-NEV-001)
    if (not is_etf) and (days_to_earnings is not None) and (-1 <= days_to_earnings <= 3) and (not manual_force):
        return Stage1ScanResult(
            symbol=symbol,
            stage1_status="BLOCKED_EARNINGS",
            reason=f"STK-NEV-001 财报静音窗短路拦截 (days_to_earnings={days_to_earnings})",
        )

    # F03-P03/P04: Run Layer-1 on 1W + 1D (gracefully handle short-history IPOs like ANT)
    if len(df_1d) < min_1d_bars:
        return Stage1ScanResult(
            symbol=symbol,
            stage1_status="IDLE",
            reason=f"ERR-F03-001 1D 历史不足 {min_1d_bars} 根 (当前 {len(df_1d)} 根，如次新股)",
            error_code="ERR-F03-001",
        )

    try:
        snap_1d = analyze_bpa_structure(
            df_htf=df_1w if len(df_1w) >= 5 else df_1d,
            df_ltf=df_1d,
            symbol=symbol,
            htf_timeframe="1W",
            ltf_timeframe="1D",
            context_bars=140,
            days_to_earnings=days_to_earnings,
            is_etf=is_etf,
            min_bars_required=min_1d_bars,
        )
    except BPAEngineError as exc:
        return Stage1ScanResult(
            symbol=symbol,
            stage1_status="IDLE",
            reason=str(exc),
            error_code=exc.error_code,
        )

    # F03-P05 Decision Table
    # Priority 1: Barbwire or TTR low space -> BLOCKED_TRAP
    if (snap_1d.is_barbwire or snap_1d.is_ttr_low_space) and not manual_force:
        return Stage1ScanResult(
            symbol=symbol,
            stage1_status="BLOCKED_TRAP",
            reason="Priority 1 禁区拦截: Barbwire 或 TTR 空间不足",
            snapshot_1d=snap_1d,
        )

    # Priority 2: TR (or cycle_uncertain) Mid-zone without confirmed extreme-origin MTR -> BLOCKED_TRAP
    has_mtr_cand = any(
        c.pattern_type in ("HEAD_AND_SHOULDERS_TOP", "HEAD_AND_SHOULDERS_BOTTOM", "DOUBLE_TOP", "DOUBLE_BOTTOM")
        and c.lifecycle_status != "CANDIDATE"
        and c.direction_hint in ("BULLISH", "BEARISH")
        for c in snap_1d.candidate_patterns
    )
    if (
        (snap_1d.ltf_market_cycle == "TRADING_RANGE" or snap_1d.cycle_uncertain)
        and 0.35 <= snap_1d.range_position_pct <= 0.65
        and not has_mtr_cand
        and not manual_force
    ):
        return Stage1ScanResult(
            symbol=symbol,
            stage1_status="BLOCKED_TRAP",
            reason=f"Priority 2 禁区拦截: {'结构未定' if snap_1d.cycle_uncertain else 'TR'} 中轴禁区 (range_pos={snap_1d.range_position_pct:.3f})",
            snapshot_1d=snap_1d,
        )

    zones: list[str] = []
    atr = max(snap_1d.atr_20_ltf, 1e-9)
    px = snap_1d.current_price
    ch = snap_1d.active_channel

    # Priority 3: Trend/Channel PB Zone (never treat cycle_uncertain as a directional trend channel!)
    if snap_1d.ltf_market_cycle != "TRADING_RANGE" and not snap_1d.cycle_uncertain:
        if abs(px - snap_1d.ema20_ltf) <= 0.8 * atr:
            zones.append("EMA20_TOUCH")
        if snap_1d.pb_50_price is not None and abs(px - snap_1d.pb_50_price) <= 0.8 * atr:
            zones.append("PB_50_618")
        elif snap_1d.pb_618_price is not None and abs(px - snap_1d.pb_618_price) <= 0.8 * atr:
            zones.append("PB_50_618")
        if abs(px - ch.lower_end) <= 0.8 * atr or abs(px - ch.upper_end) <= 0.8 * atr:
            zones.append("CHANNEL_PB")
        if any(abs(px - edge) <= 0.8 * atr for edge in snap_1d.open_gap_edges):
            zones.append("CHANNEL_PB")

    # Priority 4: Major Trend Reversal Zone (TLB + >=10 bars or MAG-20 + swing reversal candidate)
    if snap_1d.has_trendline_break and (snap_1d.tlb_bars_since >= 10 or snap_1d.is_mag_20_gap_bar):
        if any(
            c.pattern_type
            in ("DOUBLE_BOTTOM", "DOUBLE_TOP", "WEDGE_BOTTOM", "WEDGE_TOP", "HEAD_AND_SHOULDERS_TOP", "HEAD_AND_SHOULDERS_BOTTOM")
            for c in snap_1d.candidate_patterns
        ):
            zones.append("MTR_SECOND_TEST")

    # Priority 5: TR Extreme Zone (< 0.35 or > 0.65)
    if snap_1d.ltf_market_cycle == "TRADING_RANGE" and (
        snap_1d.range_position_pct < 0.35 or snap_1d.range_position_pct > 0.65
    ):
        zones.append("TR_EXTREME_FBO")

    # Priority 6: Strong 1D Breakout Follow-Through
    if any(c.pattern_type in ("BREAKOUT_BULL", "BREAKOUT_BEAR") for c in snap_1d.candidate_patterns):
        zones.append("BO_FOLLOW_THROUGH")

    zones = list(dict.fromkeys(zones))
    if zones or manual_force:
        anchors = _extract_1d_anchors(
            symbol=symbol,
            df_1d=df_1d,
            snap_1d=snap_1d,
            candidate_zone_types=zones or ["MANUAL_FORCE"],
            benchmark_ctx=bctx,
            days_to_earnings=days_to_earnings,
        )
        return Stage1ScanResult(
            symbol=symbol,
            stage1_status="CANDIDATE_ACTIVE",
            reason=f"命中大周期机会战区: {anchors.candidate_zone_types}",
            snapshot_1d=snap_1d,
            htf_anchors=anchors,
        )

    return Stage1ScanResult(
        symbol=symbol,
        stage1_status="IDLE",
        reason="当前远离 1D 关键结构锚点，保持 IDLE 静默观望",
        snapshot_1d=snap_1d,
    )


async def evaluate_stage2_drilldown(
    symbol: str,
    df_1w: pd.DataFrame,
    df_1d: pd.DataFrame,
    df_1h: pd.DataFrame,
    stage1_res: Stage1ScanResult,
    output_dir: Path,
    pending_jobs_dir: Optional[Path] = None,
    trigger_source: TriggerSource = "SCHEDULE_1H",
    session_factory: Optional[async_sessionmaker[AsyncSession]] = None,
    event_bus: Optional[EventBus] = None,
) -> Stage2DrillResult:
    """F03-P07..P10: Stage-2 1H Drill-Down, Anchor Resonance, PG Idempotent Lock & 4-Scale Charts."""
    if stage1_res.snapshot_1d is None or stage1_res.htf_anchors is None:
        return Stage2DrillResult(
            symbol=symbol,
            triggered=False,
            reason=f"Stage 1 未就绪 ({stage1_res.stage1_status}): {stage1_res.reason}",
        )

    if len(df_1h) < 30:
        return Stage2DrillResult(
            symbol=symbol,
            triggered=False,
            reason=f"ERR-F03-001 1H 历史不足 ({len(df_1h)} 根)",
            error_code="ERR-F03-001",
        )

    # ERR-F03-004: Ensure 1H latest timestamp is not lagging behind 1D close date by > 24h
    close_1h = _extract_bar_close_utc(df_1h)
    close_1d = stage1_res.htf_anchors.as_of_1d_close_utc
    if (close_1d - close_1h).total_seconds() > 86400:
        return Stage2DrillResult(
            symbol=symbol,
            triggered=False,
            reason=f"ERR-F03-004 1H 最新闭合({close_1h.isoformat()}) 落后于 1D({close_1d.isoformat()})",
            error_code="ERR-F03-004",
        )

    anchors = stage1_res.htf_anchors
    snap_1h = analyze_bpa_structure(
        df_htf=df_1d,
        df_ltf=df_1h,
        symbol=symbol,
        htf_timeframe="1D",
        ltf_timeframe="1H",
        context_bars=140,
        htf_anchors=anchors,
        days_to_earnings=anchors.days_to_earnings,
        is_etf=stage1_res.snapshot_1d.is_etf,
        min_bars_required=30,
    )

    is_forced = trigger_source in ("MACRO_SURGE", "MANUAL_CMD")
    if (snap_1h.is_barbwire or snap_1h.is_ttr_low_space) and not is_forced:
        return Stage2DrillResult(
            symbol=symbol,
            triggered=False,
            reason="1H 微观处于 Barbwire/TTR 禁区，静默等待下一根 1H",
            snapshot_1h=snap_1h,
        )

    # Check 1H directional trigger signals & cross-timeframe forbidden direction guard (TC-F03-A02)
    atr_1h = max(snap_1h.atr_20_ltf, 1e-9)
    px_1h = snap_1h.current_price
    near_anchor = any(abs(a.price - px_1h) <= 1.0 * atr_1h for a in anchors.anchor_lines)

    recent3 = snap_1h.recent_bars[-3:]
    bull_trigger = (
        any(b.bar_count_tag in ("H1", "H2", "H3") for b in recent3)
        or any(
            any(t in b.micro_tags for t in ("STRONG_BULL_SIG", "BULL_REVERSAL_BAR", "2B_REVERSAL_BULL"))
            for b in recent3
        )
        or any(c.direction_hint == "BULLISH" and c.lifecycle_status == "CONFIRMED" for c in snap_1h.candidate_patterns)
    )
    bear_trigger = (
        any(b.bar_count_tag in ("L1", "L2", "L3") for b in recent3)
        or any(
            any(t in b.micro_tags for t in ("STRONG_BEAR_SIG", "BEAR_REVERSAL_BAR", "2B_REVERSAL_BEAR"))
            for b in recent3
        )
        or any(c.direction_hint == "BEARISH" and c.lifecycle_status == "CONFIRMED" for c in snap_1h.candidate_patterns)
    )

    valid_bull = bull_trigger and ("LONG" not in anchors.forbidden_directions)
    valid_bear = bear_trigger and ("SHORT" not in anchors.forbidden_directions)

    if not is_forced:
        if not (valid_bull or valid_bear):
            if (bull_trigger and "LONG" in anchors.forbidden_directions) or (
                bear_trigger and "SHORT" in anchors.forbidden_directions
            ):
                return Stage2DrillResult(
                    symbol=symbol,
                    triggered=False,
                    reason=f"跨周期方向硬锁拦截: 1H 触发方向位于 1D forbidden_directions={anchors.forbidden_directions}",
                    snapshot_1h=snap_1h,
                )
            return Stage2DrillResult(
                symbol=symbol,
                triggered=False,
                reason="1H 尚未出现清晰入场信号柱或数 K 线扳机，继续等待",
                snapshot_1h=snap_1h,
            )
        if not (near_anchor or abs(px_1h - snap_1h.ema20_ltf) <= 1.0 * atr_1h):
            return Stage2DrillResult(
                symbol=symbol,
                triggered=False,
                reason="1H 现价距所有 1D 投影锚点及 1H EMA20 均超过 1.0 ATR，暂不下钻",
                snapshot_1h=snap_1h,
            )

    run_id = f"{datetime.now(UTC).strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:10]}"

    # F03-P01: Persistent PG16 TBL-08 row creation (+ idempotent lock for automated triggers)
    if session_factory is not None:
        async with session_factory() as session:
            async with session.begin():
                if trigger_source != "MANUAL_CMD":
                    res = await session.execute(
                        text(
                            """
                            INSERT INTO analysis_runs (
                                run_id, symbol, trigger_source, trigger_stage, bar_close_utc,
                                snapshot_json, chart_paths_json, selected_card_ids_json,
                                pa_attempts_json, final_decision, created_at_utc
                            ) VALUES (
                                :run_id, :symbol, :trigger_source, 'STAGE2_1H_DRILL', :bar_close_utc,
                                CAST(:snapshot_json AS jsonb), '{}'::jsonb, '[]'::jsonb,
                                '[]'::jsonb, 'PENDING', :now_utc
                            )
                            ON CONFLICT (symbol, trigger_stage, bar_close_utc)
                            WHERE trigger_source <> 'MANUAL_CMD'
                            DO NOTHING
                            RETURNING run_id
                            """
                        ),
                        {
                            "run_id": run_id,
                            "symbol": symbol,
                            "trigger_source": trigger_source,
                            "bar_close_utc": close_1h,
                            "snapshot_json": json.dumps(snap_1h.to_compact_prompt_dict(), ensure_ascii=False),
                            "now_utc": datetime.now(UTC),
                        },
                    )
                    if res.scalar_one_or_none() is None:
                        return Stage2DrillResult(
                            symbol=symbol,
                            triggered=False,
                            dedup_skipped=True,
                            reason="PG16 uq_analysis_runs_auto_dedup 持久化防重锁命中，静默跳过",
                            snapshot_1h=snap_1h,
                        )
                else:
                    await session.execute(
                        text(
                            """
                            INSERT INTO analysis_runs (
                                run_id, symbol, trigger_source, trigger_stage, bar_close_utc,
                                snapshot_json, chart_paths_json, selected_card_ids_json,
                                pa_attempts_json, final_decision, created_at_utc
                            ) VALUES (
                                :run_id, :symbol, 'MANUAL_CMD', 'STAGE2_1H_DRILL', :bar_close_utc,
                                CAST(:snapshot_json AS jsonb), '{}'::jsonb, '[]'::jsonb,
                                '[]'::jsonb, 'PENDING', :now_utc
                            )
                            """
                        ),
                        {
                            "run_id": run_id,
                            "symbol": symbol,
                            "bar_close_utc": close_1h,
                            "snapshot_json": json.dumps(snap_1h.to_compact_prompt_dict(), ensure_ascii=False),
                            "now_utc": datetime.now(UTC),
                        },
                    )

    # Layer 0 & Layer 1A: Standardized closed-bar window + Deterministic Facts (fault-tolerant)
    bar_window_1h: Optional[StandardizedBarWindow] = None
    facts_1h: Optional[ObjectiveFactsBundle] = None
    try:
        bar_window_1h = build_standardized_bar_window(
            df_1h,
            symbol=symbol,
            timeframe="1H",
            session_mode="RTH",
            max_bars=80,
        )
        facts_1h = compute_objective_facts(bar_window_1h, df_1d=df_1d)
    except Exception:
        bar_window_1h = None
        facts_1h = None

    # F03-P09: Render 4-scale PNG charts
    chart_paths_obj = render_four_scale_charts(
        df_1w=df_1w,
        df_1d=df_1d,
        df_1h=df_1h,
        snapshot_1d=stage1_res.snapshot_1d,
        snapshot_1h=snap_1h,
        output_dir=output_dir / run_id,
        case_id=f"{symbol}_{run_id[:8]}",
        htf_anchors=anchors,
        objective_facts=facts_1h,
    )
    chart_paths_str = {k: str(v) for k, v in chart_paths_obj.items()}

    # Update PG16 chart_paths_json if persisted
    if session_factory is not None:
        async with session_factory() as session:
            async with session.begin():
                await session.execute(
                    text("UPDATE analysis_runs SET chart_paths_json = CAST(:charts AS jsonb) WHERE run_id = :run_id"),
                    {"charts": json.dumps(chart_paths_str, ensure_ascii=False), "run_id": run_id},
                )

    # F03-P10: Write FS-03 pending job package (for $0 Antigravity native mode & replay)
    pending_path_str: Optional[str] = None
    if pending_jobs_dir is not None:
        pending_jobs_dir.mkdir(parents=True, exist_ok=True)
        job_file = pending_jobs_dir / f"{run_id}.json"
        job_payload = {
            "run_id": run_id,
            "symbol": symbol,
            "trigger_source": trigger_source,
            "bar_close_utc": close_1h.isoformat(),
            "chart_paths": chart_paths_str,
            "snapshot_1h": snap_1h.to_compact_prompt_dict(),
            "snapshot_1d": stage1_res.snapshot_1d.to_compact_prompt_dict(),
        }
        if facts_1h is not None:
            job_payload["objective_facts_1h"] = facts_1h.model_dump(mode="json")
        job_file.write_text(json.dumps(job_payload, ensure_ascii=False, indent=2), encoding="utf-8")
        pending_path_str = str(job_file)

    if event_bus is not None:
        event_bus.publish(
            ScanCandidateReadyEvent(
                occurred_at_utc=datetime.now(UTC),
                job_id=run_id,
                run_id=run_id,
                symbol=symbol,
                trigger_stage="STAGE2_1H_DRILL",
                drill_tf="1H",
                bar_close_utc=close_1h,
                snapshot_path=pending_path_str or "",
                chart_paths=chart_paths_str,
            )
        )

    return Stage2DrillResult(
        symbol=symbol,
        triggered=True,
        reason=f"Stage-2 1H 精细下钻就绪 (near_anchor={near_anchor}, bull={valid_bull}, bear={valid_bear})",
        run_id=run_id,
        snapshot_1h=snap_1h,
        bar_window_1h=bar_window_1h,
        objective_facts_1h=facts_1h,
        chart_paths=chart_paths_str,
        pending_job_path=pending_path_str,
    )
