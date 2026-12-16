"""Layer 3 Independent Pure-Python Geometric Structure Verifier (V3.1 M3).

Strictly deterministic referee enforcing V3.1 Frozen ADR rules:
- Reads ONLY raw Layer-0 `StandardizedBarWindow` OHLC + ATR(20) + canonical bar IDs.
- NEVER loosens thresholds based on AI prose or self-reported confidence.
- Rule-classified conditional snapping (±2 bars for pivots with Pivot Cluster uniqueness
  & strict ATR jump cap; 0-bar lock for single-bar events).
- Returns 3-state verdict (`PASS` / `REJECT` / `INCONCLUSIVE`) and standardized
  Appendix-A `ReasonCode`s.
- First whitelist batch: `micro_double_top`, `micro_double_bottom`, `trendline`
  (distinguishing `candidate_trendline` vs `validated_trendline`).
- Builds single-snapshot `VerifiedStructureRegistry` with unique `annotation_id`s
  so Pass-2 can ONLY reference verified PASS structures.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Optional

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from src.chart_protocol import (
    AnchorField,
    AnchorRef,
    AnnotationProposalBatch,
    ReasonCode,
    ResolvedAnchor,
    StandardizedBarWindow,
    StructureProposal,
    VerifiedAnnotation,
    VerifiedStructureRegistry,
    VerifierStatus,
    parse_bar_offset,
)

VERIFIER_RULES_VERSION = "v3.1.0-alpha1"

DEFAULT_ENABLED_VERIFIER_TYPES: tuple[str, ...] = (
    "micro_double_top",
    "micro_double_bottom",
    "trendline",
)

_PIVOT_CLASS_TYPES = frozenset({"micro_double_top", "micro_double_bottom", "trendline"})
_EVENT_CLASS_TYPES = frozenset({"climax_bar", "give_up_bar"})


@dataclass(frozen=True)
class VerifierRuleConfig:
    """Centralized, versioned geometric thresholds (calibrated in M4 on ES/NQ holdout)."""

    rules_version: str = VERIFIER_RULES_VERSION
    enabled_types: tuple[str, ...] = DEFAULT_ENABLED_VERIFIER_TYPES

    # Conditional snapping bounds
    pivot_snap_radius: int = 2
    pivot_cluster_tol_atr: float = 0.05
    max_snap_price_delta_atr: float = 0.35

    # Micro Double Top / Bottom thresholds
    min_bars_for_double_pattern: int = 8
    min_dt_bar_span: int = 2
    max_dt_bar_span: int = 18
    max_peak_diff_atr: float = 0.45
    min_pullback_atr: float = 0.60
    max_mid_overshoot_atr: float = 0.20
    min_significance_atr: float = 0.75
    min_window_range_atr_for_pos_check: float = 2.5
    dt_min_range_pos: float = 0.55
    db_max_range_pos: float = 0.45
    post_invalidation_close_atr: float = 0.35

    # Trendline thresholds
    min_bars_for_trendline: int = 6
    min_tl_span: int = 4
    max_tl_fit_error_atr: float = 0.35
    tl_body_pen_tol_atr: float = 0.15
    tl_wick_pen_tol_atr: float = 0.25
    max_tl_body_penetrations: int = 1
    max_tl_wick_pen_ratio: float = 0.35
    tl_touch_tol_atr: float = 0.22
    validated_tl_min_touches: int = 3
    validated_tl_two_touch_min_span: int = 8

    # Layer-2 chart density cap
    max_drawable_layer2: int = 3


class VerificationBatchResult(BaseModel):
    """Complete output of running Layer-3 Verifier on a Pass-1 proposal batch."""

    model_config = ConfigDict(extra="forbid")

    verifier_rules_version: str
    snapshot_hash: str
    all_results: list[VerifiedAnnotation] = Field(default_factory=list)
    drawable_annotations: list[VerifiedAnnotation] = Field(default_factory=list)
    registry: VerifiedStructureRegistry


def _bar_index(window: StandardizedBarWindow, bar_id: str) -> Optional[int]:
    try:
        offset = parse_bar_offset(bar_id)
    except ValueError:
        return None
    idx = (len(window.bars) - 1) + offset
    if 0 <= idx < len(window.bars):
        return idx
    return None


def _bar_field_price(window: StandardizedBarWindow, idx: int, field: AnchorField) -> float:
    b = window.bars[idx]
    return float(getattr(b, field))


def _resolve_and_snap_anchor(
    window: StandardizedBarWindow,
    anchor: AnchorRef,
    *,
    structure_type: str,
    allowed_fields: tuple[AnchorField, ...],
    cfg: VerifierRuleConfig,
) -> tuple[Optional[ResolvedAnchor], Optional[ReasonCode]]:
    """Resolve `bar_id + field` to ground-truth OHLC with Pivot Cluster uniqueness & ATR cap."""
    idx = _bar_index(window, anchor.bar_id)
    if idx is None:
        return None, ReasonCode.BAR_ID_OUT_OF_WINDOW

    if anchor.field not in allowed_fields:
        return None, ReasonCode.ANCHOR_FIELD_INVALID

    atr = max(float(window.atr_20), window.tick_size or 0.01, 1e-6)
    orig_price = _bar_field_price(window, idx, anchor.field)

    # Event-class structures lock strictly to original bar_id (zero snapping)
    if structure_type in _EVENT_CLASS_TYPES or structure_type not in _PIVOT_CLASS_TYPES:
        return (
            ResolvedAnchor(
                original_bar_id=anchor.bar_id,
                resolved_bar_id=anchor.bar_id,
                field=anchor.field,
                role=anchor.role,
                price=round(orig_price, 6),
                snapped=False,
                snap_bar_delta=0,
                snap_price_delta_atr=0.0,
            ),
            None,
        )

    # Pivot-class conditional snapping within ±pivot_snap_radius:
    # If the AI-cited bar is ALREADY a genuine ±1 local extremum, lock onto it directly
    # (never jump across a valley/bounce onto a separate breakout/breakdown bar 2 bars away!).
    n = len(window.bars)
    is_high = anchor.field == "high"
    cluster_tol = cfg.pivot_cluster_tol_atr * atr

    left_ok = (idx == 0) or (
        orig_price >= _bar_field_price(window, idx - 1, anchor.field) - cluster_tol
        if is_high
        else orig_price <= _bar_field_price(window, idx - 1, anchor.field) + cluster_tol
    )
    right_ok = (idx == n - 1) or (
        orig_price >= _bar_field_price(window, idx + 1, anchor.field) - cluster_tol
        if is_high
        else orig_price <= _bar_field_price(window, idx + 1, anchor.field) + cluster_tol
    )
    if left_ok and right_ok:
        return (
            ResolvedAnchor(
                original_bar_id=anchor.bar_id,
                resolved_bar_id=anchor.bar_id,
                field=anchor.field,
                role=anchor.role,
                price=round(orig_price, 6),
                snapped=False,
                snap_bar_delta=0,
                snap_price_delta_atr=0.0,
            ),
            None,
        )

    lo_i = max(0, idx - cfg.pivot_snap_radius)
    hi_i = min(n - 1, idx + cfg.pivot_snap_radius)
    prices = [_bar_field_price(window, k, anchor.field) for k in range(lo_i, hi_i + 1)]
    ext_price = max(prices) if is_high else min(prices)

    # Collect indices matching the window extremum within cluster_tol
    ext_indices = [
        lo_i + pos
        for pos, val in enumerate(prices)
        if abs(val - ext_price) <= cluster_tol
    ]

    # Group contiguous indices into Pivot Clusters (per V3.1 §5.2: adjacent equal-high bars = 1 cluster)
    clusters: list[list[int]] = []
    for k in ext_indices:
        if not clusters or k > clusters[-1][-1] + 1:
            clusters.append([k])
        else:
            clusters[-1].append(k)

    # Multiple non-adjacent equal extrema inside ±2 bars -> ambiguous anchor!
    if len(clusters) > 1:
        return None, ReasonCode.ANCHOR_NOT_UNIQUE

    cluster = clusters[0]
    # Canonical representative within single cluster: exact extremum closest to original idx (tie-break latest)
    best_idx = min(
        cluster,
        key=lambda k: (
            abs(_bar_field_price(window, k, anchor.field) - ext_price),
            abs(k - idx),
            -k,
        ),
    )
    resolved_price = _bar_field_price(window, best_idx, anchor.field)
    price_delta_atr = abs(resolved_price - orig_price) / atr

    if price_delta_atr > cfg.max_snap_price_delta_atr:
        return None, ReasonCode.GEOMETRY_FAILED

    resolved_bar_id = window.bars[best_idx].bar_id
    return (
        ResolvedAnchor(
            original_bar_id=anchor.bar_id,
            resolved_bar_id=resolved_bar_id,
            field=anchor.field,
            role=anchor.role,
            price=round(resolved_price, 6),
            snapped=(best_idx != idx),
            snap_bar_delta=best_idx - idx,
            snap_price_delta_atr=round(price_delta_atr, 4),
        ),
        None,
    )


def _verify_micro_double_top_or_bottom(
    window: StandardizedBarWindow,
    proposal: StructureProposal,
    cfg: VerifierRuleConfig,
) -> tuple[VerifierStatus, list[ResolvedAnchor], list[ReasonCode], Optional[str]]:
    is_top = proposal.type == "micro_double_top"
    req_field: AnchorField = "high" if is_top else "low"

    if len(window.bars) < cfg.min_bars_for_double_pattern:
        return "INCONCLUSIVE", [], [ReasonCode.INSUFFICIENT_CONTEXT], None

    if len(proposal.anchors) != 2:
        return "REJECT", [], [ReasonCode.SCHEMA_INVALID], None

    resolved: list[ResolvedAnchor] = []
    for anc in proposal.anchors:
        ra, err = _resolve_and_snap_anchor(
            window,
            anc,
            structure_type=proposal.type,
            allowed_fields=(req_field,),
            cfg=cfg,
        )
        if err is not None or ra is None:
            return "REJECT", resolved, [err or ReasonCode.GEOMETRY_FAILED], None
        resolved.append(ra)

    idx1 = _bar_index(window, resolved[0].resolved_bar_id)
    idx2 = _bar_index(window, resolved[1].resolved_bar_id)
    assert idx1 is not None and idx2 is not None

    # 1. Chronological order & span check
    span = idx2 - idx1
    if span < cfg.min_dt_bar_span or span > cfg.max_dt_bar_span:
        return "REJECT", resolved, [ReasonCode.SEQUENCE_FAILED], None

    atr = max(float(window.atr_20), window.tick_size or 0.01, 1e-6)
    p1 = resolved[0].price
    p2 = resolved[1].price

    # 2. Height / price similarity check
    if abs(p1 - p2) > cfg.max_peak_diff_atr * atr:
        return "REJECT", resolved, [ReasonCode.GEOMETRY_FAILED], None

    # 3. Intermediate pullback depth & no-overshoot check
    mid_bars = window.bars[idx1 + 1 : idx2]
    if not mid_bars:
        return "REJECT", resolved, [ReasonCode.SEQUENCE_FAILED], None

    if is_top:
        peak_max = max(p1, p2)
        peak_min = min(p1, p2)
        mid_extreme_opp = min(b.low for b in mid_bars)
        mid_extreme_same = max(b.high for b in mid_bars)
        pullback = peak_min - mid_extreme_opp
        overshoot = mid_extreme_same - peak_max
    else:
        trough_min = min(p1, p2)
        trough_max = max(p1, p2)
        mid_extreme_opp = max(b.high for b in mid_bars)
        mid_extreme_same = min(b.low for b in mid_bars)
        pullback = mid_extreme_opp - trough_max
        overshoot = trough_min - mid_extreme_same

    if overshoot > cfg.max_mid_overshoot_atr * atr:
        return "REJECT", resolved, [ReasonCode.COUNTER_EVIDENCE_FATAL], None

    if pullback < cfg.min_pullback_atr * atr:
        return "REJECT", resolved, [ReasonCode.GEOMETRY_FAILED], None

    # 4. Significance check: minimum pattern amplitude + meaningful position (anti-mid-noise)
    pattern_amp = (max(p1, p2) - mid_extreme_opp) if is_top else (mid_extreme_opp - min(p1, p2))
    if pattern_amp < cfg.min_significance_atr * atr:
        return "REJECT", resolved, [ReasonCode.GEOMETRY_FAILED], None

    win_hi = max(b.high for b in window.bars)
    win_lo = min(b.low for b in window.bars)
    win_rng = win_hi - win_lo
    if win_rng >= cfg.min_window_range_atr_for_pos_check * atr:
        ref_px = 0.5 * (p1 + p2)
        pos = (ref_px - win_lo) / max(win_rng, 1e-9)
        if is_top and pos < cfg.dt_min_range_pos:
            return "REJECT", resolved, [ReasonCode.GEOMETRY_FAILED], None
        if (not is_top) and pos > cfg.db_max_range_pos:
            return "REJECT", resolved, [ReasonCode.GEOMETRY_FAILED], None

    # 5. Post-structure invalidation check (price already blew cleanly past pattern)
    after_bars = window.bars[idx2 + 1 :]
    if is_top:
        inval_lvl = max(p1, p2) + cfg.post_invalidation_close_atr * atr
        if any(b.close > inval_lvl for b in after_bars):
            return "REJECT", resolved, [ReasonCode.COUNTER_EVIDENCE_FATAL], None
    else:
        inval_lvl = min(p1, p2) - cfg.post_invalidation_close_atr * atr
        if any(b.close < inval_lvl for b in after_bars):
            return "REJECT", resolved, [ReasonCode.COUNTER_EVIDENCE_FATAL], None

    sub = "micro_double_top_verified" if is_top else "micro_double_bottom_verified"
    return "PASS", resolved, [], sub


def _verify_trendline(
    window: StandardizedBarWindow,
    proposal: StructureProposal,
    cfg: VerifierRuleConfig,
) -> tuple[VerifierStatus, list[ResolvedAnchor], list[ReasonCode], Optional[str]]:
    if len(window.bars) < cfg.min_bars_for_trendline:
        return "INCONCLUSIVE", [], [ReasonCode.INSUFFICIENT_CONTEXT], None

    if len(proposal.anchors) < 2 or len(proposal.anchors) > 4:
        return "REJECT", [], [ReasonCode.SCHEMA_INVALID], None

    fields = {a.field for a in proposal.anchors}
    if len(fields) != 1 or not fields.issubset({"high", "low"}):
        return "REJECT", [], [ReasonCode.ANCHOR_FIELD_INVALID], None
    side_field: AnchorField = next(iter(fields))
    is_support = side_field == "low"

    resolved: list[ResolvedAnchor] = []
    for anc in proposal.anchors:
        ra, err = _resolve_and_snap_anchor(
            window,
            anc,
            structure_type="trendline",
            allowed_fields=(side_field,),
            cfg=cfg,
        )
        if err is not None or ra is None:
            return "REJECT", resolved, [err or ReasonCode.GEOMETRY_FAILED], None
        resolved.append(ra)

    indices = [_bar_index(window, r.resolved_bar_id) for r in resolved]
    if any(i is None for i in indices):
        return "REJECT", resolved, [ReasonCode.BAR_ID_OUT_OF_WINDOW], None
    idx_list = [int(i) for i in indices if i is not None]

    # Strict chronological ordering + minimum time span
    for k in range(len(idx_list) - 1):
        if idx_list[k] >= idx_list[k + 1]:
            return "REJECT", resolved, [ReasonCode.SEQUENCE_FAILED], None

    span = idx_list[-1] - idx_list[0]
    if span < cfg.min_tl_span:
        return "REJECT", resolved, [ReasonCode.SEQUENCE_FAILED], None

    atr = max(float(window.atr_20), window.tick_size or 0.01, 1e-6)
    xs = np.array(idx_list, dtype=float)
    ys = np.array([r.price for r in resolved], dtype=float)

    # Fit line (exact for 2 points; least squares for >= 3 points)
    if len(idx_list) == 2:
        slope = float((ys[1] - ys[0]) / max(xs[1] - xs[0], 1e-9))
        intercept = float(ys[0] - slope * xs[0])
    else:
        slope, intercept = (float(v) for v in np.polyfit(xs, ys, 1))
        residuals = np.abs((slope * xs + intercept) - ys)
        if float(residuals.max()) > cfg.max_tl_fit_error_atr * atr:
            return "REJECT", resolved, [ReasonCode.GEOMETRY_FAILED], None

    # Separate body penetration vs wick penetration across intermediate bars
    mid_count = max(1, idx_list[-1] - idx_list[0] - 1)
    body_pens = 0
    wick_pens = 0
    touch_indices: set[int] = set(idx_list)

    body_tol = cfg.tl_body_pen_tol_atr * atr
    wick_tol = cfg.tl_wick_pen_tol_atr * atr
    touch_tol = cfg.tl_touch_tol_atr * atr

    for k in range(idx_list[0] + 1, idx_list[-1]):
        b = window.bars[k]
        line_y = slope * k + intercept
        body_lo = min(b.open, b.close)
        body_hi = max(b.open, b.close)
        if is_support:
            if body_lo < line_y - body_tol:
                body_pens += 1
            elif b.low < line_y - wick_tol:
                wick_pens += 1
            if abs(b.low - line_y) <= touch_tol:
                touch_indices.add(k)
        else:
            if body_hi > line_y + body_tol:
                body_pens += 1
            elif b.high > line_y + wick_tol:
                wick_pens += 1
            if abs(b.high - line_y) <= touch_tol:
                touch_indices.add(k)

    if body_pens > cfg.max_tl_body_penetrations or (wick_pens / mid_count) > cfg.max_tl_wick_pen_ratio:
        return "REJECT", resolved, [ReasonCode.COUNTER_EVIDENCE_FATAL], None

    # Count distinct non-adjacent touches (clusters >= 2 bars apart)
    sorted_t = sorted(touch_indices)
    distinct_touches = 0
    last_t = -999
    for t in sorted_t:
        if t - last_t >= 2:
            distinct_touches += 1
            last_t = t

    # V3.1 §5.2: Distinguish validated_trendline vs candidate_trendline
    if distinct_touches >= cfg.validated_tl_min_touches or (
        distinct_touches >= 2 and body_pens == 0 and span >= cfg.validated_tl_two_touch_min_span
    ):
        sub = "validated_trendline"
    else:
        sub = "candidate_trendline"

    return "PASS", resolved, [], sub


def verify_single_proposal(
    window: StandardizedBarWindow,
    proposal: StructureProposal,
    cfg: Optional[VerifierRuleConfig] = None,
) -> VerifiedAnnotation:
    """Verify a single AI Pass-1 `StructureProposal` against Layer-0 ground-truth OHLC."""
    rule_cfg = cfg or VerifierRuleConfig()

    # R7: honest unknown_structure -> INCONCLUSIVE, never drawable
    if proposal.type == "unknown_structure":
        return VerifiedAnnotation(
            type="unknown_structure",
            layer="LAYER_2_VERIFIED",
            status="INCONCLUSIVE",
            drawable=False,
            grade=proposal.grade,
            anchors=[],
            evidence=list(proposal.evidence),
            counter_evidence=list(proposal.counter_evidence),
            context=proposal.context,
            reason_codes=[ReasonCode.INSUFFICIENT_CONTEXT],
            verifier_rules_version=rule_cfg.rules_version,
        )

    # Non-whitelisted structure types are never auto-verified/drawn in this batch
    if proposal.type not in rule_cfg.enabled_types:
        return VerifiedAnnotation(
            type=proposal.type,
            layer="LAYER_2_VERIFIED",
            status="INCONCLUSIVE",
            drawable=False,
            grade=proposal.grade,
            anchors=[],
            evidence=list(proposal.evidence),
            counter_evidence=list(proposal.counter_evidence),
            context=proposal.context,
            reason_codes=[ReasonCode.PRUNED_LOW_PRIORITY],
            verifier_rules_version=rule_cfg.rules_version,
        )

    # Run independent geometry verification (even on BORDERLINE/UNCERTAIN for audit telemetry!)
    if proposal.type in ("micro_double_top", "micro_double_bottom"):
        geom_status, resolved, reasons, sub = _verify_micro_double_top_or_bottom(window, proposal, rule_cfg)
    elif proposal.type == "trendline":
        geom_status, resolved, reasons, sub = _verify_trendline(window, proposal, rule_cfg)
    else:
        geom_status, resolved, reasons, sub = "INCONCLUSIVE", [], [ReasonCode.INSUFFICIENT_CONTEXT], None

    final_reasons = list(reasons)
    if proposal.grade != "CLEAR":
        if ReasonCode.GRADE_NOT_CLEAR not in final_reasons:
            final_reasons.append(ReasonCode.GRADE_NOT_CLEAR)
        # Non-CLEAR proposals can NEVER be drawable even if geometry passed
        return VerifiedAnnotation(
            type=proposal.type,
            sub_classification=sub,
            layer="LAYER_2_VERIFIED",
            status=geom_status,
            drawable=False,
            grade=proposal.grade,
            anchors=resolved,
            evidence=list(proposal.evidence),
            counter_evidence=list(proposal.counter_evidence),
            context=proposal.context,
            reason_codes=final_reasons,
            verifier_rules_version=rule_cfg.rules_version,
        )

    is_drawable = geom_status == "PASS" and proposal.grade == "CLEAR"
    return VerifiedAnnotation(
        type=proposal.type,
        sub_classification=sub,
        layer="LAYER_2_VERIFIED",
        status=geom_status,
        drawable=is_drawable,
        grade=proposal.grade,
        anchors=resolved,
        evidence=list(proposal.evidence),
        counter_evidence=list(proposal.counter_evidence),
        context=proposal.context,
        reason_codes=final_reasons,
        verifier_rules_version=rule_cfg.rules_version,
    )


def verify_proposal_batch(
    window: StandardizedBarWindow,
    batch: AnnotationProposalBatch,
    cfg: Optional[VerifierRuleConfig] = None,
) -> VerificationBatchResult:
    """Verify full Pass-1 batch, deduplicate, cap Layer-2 density, and build VerifiedStructureRegistry."""
    rule_cfg = cfg or VerifierRuleConfig()
    raw_results = [verify_single_proposal(window, prop, rule_cfg) for prop in batch.annotations]

    # Deduplicate overlapping PASS+drawable annotations + enforce max_drawable_layer2 cap
    seen_sigs: set[tuple[str, tuple[str, ...]]] = set()
    final_results: list[VerifiedAnnotation] = []
    drawable_list: list[VerifiedAnnotation] = []
    registry_entries: dict[str, VerifiedAnnotation] = {}
    next_id = 1

    for ann in raw_results:
        if not ann.drawable:
            final_results.append(ann)
            continue

        sig = (ann.type, tuple(a.resolved_bar_id for a in ann.anchors))
        if sig in seen_sigs:
            deduped = ann.model_copy(
                update={
                    "drawable": False,
                    "reason_codes": list(ann.reason_codes) + [ReasonCode.DUPLICATE_OR_MERGED],
                }
            )
            final_results.append(deduped)
            continue

        if len(drawable_list) >= rule_cfg.max_drawable_layer2:
            pruned = ann.model_copy(
                update={
                    "drawable": False,
                    "reason_codes": list(ann.reason_codes) + [ReasonCode.PRUNED_LOW_PRIORITY],
                }
            )
            final_results.append(pruned)
            continue

        seen_sigs.add(sig)
        aid = f"ann_{next_id:03d}"
        next_id += 1
        assigned = ann.model_copy(update={"annotation_id": aid})
        final_results.append(assigned)
        drawable_list.append(assigned)
        registry_entries[aid] = assigned

    registry = VerifiedStructureRegistry(
        snapshot_hash=window.closed_bar_data_hash,
        verifier_rules_version=rule_cfg.rules_version,
        enabled_types=rule_cfg.enabled_types,
        entries=registry_entries,
    )
    return VerificationBatchResult(
        verifier_rules_version=rule_cfg.rules_version,
        snapshot_hash=window.closed_bar_data_hash,
        all_results=final_results,
        drawable_annotations=drawable_list,
        registry=registry,
    )


def enforce_direction_consistency(
    drawable_annotations: list[VerifiedAnnotation],
    final_action: Literal["LONG", "SHORT", "CONDITIONAL", "WAIT"],
    *,
    conditional_direction: Optional[Literal["LONG", "SHORT"]] = None,
) -> tuple[list[VerifiedAnnotation], list[str]]:
    """Ensure plotted Layer-2 verified patterns do not contradict final risk-approved trade direction.

    When a conflict occurs, the risk-validated `final_action` wins: the conflicting
    annotation is suppressed from plotting and an explicit explanation note is returned.
    """
    eff_dir: Optional[Literal["LONG", "SHORT"]] = None
    if final_action in ("LONG", "SHORT"):
        eff_dir = final_action
    elif final_action == "CONDITIONAL" and conditional_direction in ("LONG", "SHORT"):
        eff_dir = conditional_direction

    if eff_dir is None or not drawable_annotations:
        return list(drawable_annotations), []

    kept: list[VerifiedAnnotation] = []
    conflict_notes: list[str] = []
    for ann in drawable_annotations:
        if eff_dir == "LONG" and ann.type == "micro_double_top":
            conflict_notes.append(
                f"图文一致性仲裁：已验 {ann.annotation_id}(微双顶) 与最终风控建议 LONG 方向冲突，已按风控裁判隐藏该冲突标注。"
            )
            continue
        if eff_dir == "SHORT" and ann.type == "micro_double_bottom":
            conflict_notes.append(
                f"图文一致性仲裁：已验 {ann.annotation_id}(微双底) 与最终风控建议 SHORT 方向冲突，已按风控裁判隐藏该冲突标注。"
            )
            continue
        kept.append(ann)

    return kept, conflict_notes
