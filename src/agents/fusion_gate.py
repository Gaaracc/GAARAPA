"""F06-P01, P03, P04, P07, P08: Deterministic Anti-Tamper, Risk Window, Benchmark & Overlap Guards.

Zero-LLM-hallucination code gates enforcing DD-F06 hard invariants:
- F06-P01: Recompute SHA256 over FrozenPurePASetup; reject any price tampering with ERR-F06-001.
- F06-P03: VAL-009 0-Token hard VETO inside active HIGH/EXTREME risk window ([T-30m, T+15m]).
- F06-P04: STK-NEV-003 symmetric SPY/QQQ headwind cap (APPROVE_REDUCED 0.5x max).
- F06-P07: Post-review code guard (DA >= 2 reasons of >= 12 chars, ERR-F06-004 downgrade,
           hard headwind override, locked size factor mapping).
- F06-P08: 1D interval IoU overlap > 0.70 anti-spam deduplication.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Literal, Optional

from src.agents.models import (
    VERDICT_SIZE_MAP,
    ActiveReferenceBand,
    BenchmarkMarketContext,
    FusionVerdict,
    HeadwindFlag,
    MacroReviewOutput,
    RawMacroReviewProposal,
)
from src.core.events import PASetupFrozenEvent
from src.macro.models import UpcomingRiskWindow
from src.schemas import PurePASetupV22, compute_frozen_pa_sha256

UTC = timezone.utc
MIN_DA_REASON_CHARS = 12


class TamperedFrozenPAError(RuntimeError):
    """ERR-F06-001: Raised immediately if FrozenPurePASetup SHA256 signature verification fails."""

    error_code = "ERR-F06-001"

    def __init__(self, message: str):
        super().__init__(f"[{self.error_code}] {message}")


def _ensure_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def verify_frozen_pa_integrity(event: PASetupFrozenEvent) -> PurePASetupV22:
    """F06-P01: Recompute canonical SHA256 and raise ERR-F06-001 on any mismatch."""
    setup = PurePASetupV22.model_validate(event.frozen_setup_json)
    recomputed = compute_frozen_pa_sha256(event.symbol, setup)
    if recomputed != event.frozen_pa_sha256:
        raise TamperedFrozenPAError(
            f"SHA256 mismatch for run_id={event.run_id} symbol={event.symbol}: "
            f"expected={event.frozen_pa_sha256}, recomputed={recomputed}"
        )
    if not setup.has_valid_setup or setup.direction not in ("LONG", "SHORT"):
        raise TamperedFrozenPAError(
            f"Frozen setup run_id={event.run_id} is not an actionable LONG/SHORT plan"
        )
    if (
        setup.entry_zone_low is None
        or setup.entry_zone_high is None
        or setup.initial_invalidation_level is None
        or setup.magnet_target_1 is None
    ):
        raise TamperedFrozenPAError(
            f"Frozen setup run_id={event.run_id} is missing immutable price anchors"
        )
    return setup


def find_active_veto_risk_window(
    windows: list[UpcomingRiskWindow],
    now_utc: datetime,
) -> Optional[UpcomingRiskWindow]:
    """F06-P03 (VAL-009): Return first active HIGH/EXTREME window containing `now_utc`."""
    now = _ensure_utc(now_utc)
    for w in windows:
        if w.severity in ("HIGH", "EXTREME"):
            if _ensure_utc(w.start_utc) <= now <= _ensure_utc(w.end_utc):
                return w
    return None


def find_imminent_wait_window(
    windows: list[UpcomingRiskWindow],
    now_utc: datetime,
    pre_window_buffer_minutes: int = 30,
) -> Optional[UpcomingRiskWindow]:
    """Check if a HIGH/EXTREME window starts within `(0, 30m]` (i.e. 30m..60m before release)."""
    now = _ensure_utc(now_utc)
    upper = now + timedelta(minutes=pre_window_buffer_minutes)
    for w in windows:
        start = _ensure_utc(w.start_utc)
        if w.severity in ("HIGH", "EXTREME") and now < start <= upper:
            return w
    return None


def evaluate_benchmark_headwind(
    symbol: str,
    direction: Literal["LONG", "SHORT"],
    benchmark: BenchmarkMarketContext,
) -> tuple[HeadwindFlag, FusionVerdict]:
    """F06-P04 (STK-NEV-003): Deterministic SPY/QQQ symmetric headwind decision table."""
    sym_upper = symbol.strip().upper()
    if sym_upper in ("SPY", "QQQ", "ES", "NQ"):
        return "SELF_BENCHMARK_EXEMPT", "APPROVE_FULL"

    cycles = (benchmark.spy_1d_cycle, benchmark.qqq_1d_cycle)
    if direction == "LONG":
        if any(c in ("SPIKE_BEAR", "TIGHT_BEAR_CHANNEL") for c in cycles):
            return "COUNTER_MARKET_HARD", "APPROVE_REDUCED"
        if any(c == "BROAD_BEAR_CHANNEL" for c in cycles):
            return "COUNTER_MARKET_SOFT", "APPROVE_FULL"
    elif direction == "SHORT":
        if any(c in ("SPIKE_BULL", "TIGHT_BULL_CHANNEL") for c in cycles):
            return "COUNTER_MARKET_HARD", "APPROVE_REDUCED"
        if any(c == "BROAD_BULL_CHANNEL" for c in cycles):
            return "COUNTER_MARKET_SOFT", "APPROVE_FULL"

    return "ALIGNED_OR_NEUTRAL", "APPROVE_FULL"


def clean_devils_advocate_reasons(
    node_c_reasons: list[str],
    node_b_tech_reasons: list[str],
) -> list[str]:
    """Deduplicate and enforce DD-F06 minimum length (>= 12 chars) for Devil's Advocate reasons."""
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in list(node_c_reasons) + list(node_b_tech_reasons):
        text = " ".join(str(raw).split()).strip()
        if len(text) < MIN_DA_REASON_CHARS:
            continue
        key = text.lower()
        if key not in seen:
            seen.add(key)
            cleaned.append(text)
    return cleaned


def apply_post_review_guards(
    proposal: RawMacroReviewProposal,
    node_b_tech_reasons: list[str],
    headwind_flag: HeadwindFlag,
    benchmark: BenchmarkMarketContext,
    direction: Literal["LONG", "SHORT"],
    imminent_wait_window: Optional[UpcomingRiskWindow],
    valid_active_event_ids: set[int],
    allow_da_insufficient_retry: bool = False,
) -> tuple[MacroReviewOutput, bool, list[str]]:
    """F06-P07: Deterministic post-review guardrails preventing LLM leniency.

    Returns `(final_output, needs_da_retry, warnings)`.
    """
    warnings: list[str] = []
    verdict: FusionVerdict = proposal.verdict
    veto_code = proposal.veto_reason_code

    # 1. Filter cited macro event IDs strictly against active TBL-03 IDs
    cited_ids = [eid for eid in proposal.cited_macro_event_ids if eid in valid_active_event_ids]

    # 2. Merge & filter DA reasons (>= 12 chars)
    da_reasons = clean_devils_advocate_reasons(
        proposal.devils_advocate_reasons, node_b_tech_reasons
    )

    # 3. STK-NEV-003 Hard Headwind Override (never allow APPROVE_FULL against tight/spike SPY/QQQ)
    if headwind_flag == "COUNTER_MARKET_HARD":
        headwind_note = (
            f"大盘硬逆风警示(STK-NEV-003)：SPY({benchmark.spy_1d_cycle})/QQQ({benchmark.qqq_1d_cycle}) "
            f"呈强单边反向通道，个股 {direction} 仓位上限强制锁定 0.5x。"
        )
        if verdict == "APPROVE_FULL":
            verdict = "APPROVE_REDUCED"
            warnings.append("STK-NEV-003_FORCED_DOWNGRADE_TO_0.5X")
        if not any("STK-NEV-003" in r or "大盘硬逆风" in r for r in da_reasons):
            da_reasons = [headwind_note] + da_reasons

    # 4. Imminent risk window (30m..60m before release) caps non-VETO verdicts at WAIT
    if imminent_wait_window is not None and verdict in ("APPROVE_FULL", "APPROVE_REDUCED"):
        verdict = "WAIT"
        wait_note = (
            f"临近重大风险窗({imminent_wait_window.event_name})，距公布 30–60 分钟内降级为观望 WAIT。"
        )
        if not any(imminent_wait_window.event_name in r for r in da_reasons):
            da_reasons = [wait_note] + da_reasons

    # 5. Enforce Devil's Advocate minimum count (>= 2) for approved plans
    needs_da_retry = False
    if verdict in ("APPROVE_FULL", "APPROVE_REDUCED") and len(da_reasons) < 2:
        if allow_da_insufficient_retry:
            needs_da_retry = True
        else:
            verdict = "WAIT"
            warnings.append("ERR-F06-004")
            if not da_reasons:
                da_reasons = ["ERR-F06-004：魔鬼代言人有效反证不足 2 条，系统保守降级为 WAIT。"]

    # Ensure non-empty rationale & at least 1 DA reason for WAIT/VETO schema validity
    rationale = proposal.macro_rationale_zh.strip()
    if len(rationale) < 10:
        rationale = f"节点C宏观融合研判：{rationale}（已按风控矩阵校验）。"
    if not da_reasons:
        da_reasons = ["当前信号存在宏观与结构双重不确定性，建议严控入场节奏。"]

    if verdict == "VETO" and veto_code is None:
        veto_code = "MACRO_HARD_CONFLICT"
    if verdict != "VETO":
        veto_code = None

    # 6. Lock size factor strictly by deterministic verdict map
    locked_size = VERDICT_SIZE_MAP[verdict]

    output = MacroReviewOutput(
        macro_alignment=proposal.macro_alignment,
        verdict=verdict,
        suggested_size_factor=locked_size,
        macro_rationale_zh=rationale[:220],
        cited_macro_event_ids=cited_ids,
        devils_advocate_reasons=da_reasons[:4],
        veto_reason_code=veto_code,
    )
    return output, needs_da_retry, warnings


def compute_interval_iou(
    low1: float,
    high1: float,
    low2: float,
    high2: float,
    atr_pad: float = 0.0,
) -> float:
    """F06-P08: 1D interval Intersection-over-Union (IoU) with optional ±0.5*ATR padding."""
    a_lo, a_hi = (min(low1, high1) - atr_pad), (max(low1, high1) + atr_pad)
    b_lo, b_hi = (min(low2, high2) - atr_pad), (max(low2, high2) + atr_pad)
    inter = max(0.0, min(a_hi, b_hi) - max(a_lo, b_lo))
    union = max(1e-9, max(a_hi, b_hi) - min(a_lo, b_lo))
    return inter / union


def check_signal_overlap_suppression(
    new_low: float,
    new_high: float,
    existing_bands: list[ActiveReferenceBand],
    atr_1h: float = 0.0,
    threshold: float = 0.70,
) -> tuple[bool, float, Optional[ActiveReferenceBand]]:
    """F06-P08: Suppress duplicate push if 1D IoU overlap strictly exceeds `threshold` (0.70)."""
    # Only apply ±0.5*ATR expansion when an interval is degenerate (single-price point)
    max_iou = 0.0
    matched: Optional[ActiveReferenceBand] = None
    for band in existing_bands:
        is_point = (abs(new_high - new_low) < 1e-9) or (abs(band.zone_high - band.zone_low) < 1e-9)
        pad = 0.5 * atr_1h if (is_point and atr_1h > 0) else 0.0
        iou = compute_interval_iou(new_low, new_high, band.zone_low, band.zone_high, atr_pad=pad)
        if iou > max_iou:
            max_iou = iou
            matched = band
    return (max_iou > threshold), round(max_iou, 4), matched
