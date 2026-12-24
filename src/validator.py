"""Layer 3: Deterministic Al Brooks & US Equity Hard Rule Validator (V2.2.1 — 20 Hard Rules).

Implements the 'Write It Twice' principle (DD-F05 §3 F05-P05):
every rule in rules/al_brooks_core.md and compiled P0 CODE-* constraints are
independently enforced in deterministic Python (<5 ms, 0-Token) with Expected-vs-Saw feedback.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Optional

from src.knowledge.models import KnowledgeBundle
from src.schemas import (
    BPAStructureSnapshot,
    PurePASetup,
    PurePASetupV22,
    ValidationIssue,
    ValidationResult,
)

logger = logging.getLogger(__name__)
RULE_ID_PATTERN = re.compile(r"\b(?:BPA-(?:MC|ENT|EXT|NEV)|STK-NEV)-\d{3}\b")


def load_valid_rule_ids(rules_path: Path) -> set[str]:
    """Extract all defined BPA-* and STK-* rule IDs directly from rules/al_brooks_core.md."""
    text = rules_path.read_text(encoding="utf-8")
    return set(RULE_ID_PATTERN.findall(text))


def is_bpa_nev_003_midrange_blocked(snapshot: BPAStructureSnapshot) -> bool:
    """Hysteresis-buffered BPA-NEV-003 mid-range chop detector (entry [0.38, 0.62], release <0.32 / >0.68).

    Applies whenever `ltf_market_cycle == "TRADING_RANGE"` OR `cycle_uncertain` is True (conservative).
    - Core band `[0.38, 0.62]` is ALWAYS blocked.
    - Outer hysteresis band `[0.32, 0.68]` stays blocked if previous closed bar `B-1` was already
      inside `[0.35, 0.65]`, preventing 1-tick edge jitter from repeatedly toggling the rule.
    """
    if not (snapshot.cycle_uncertain or (snapshot.ltf_market_cycle == "TRADING_RANGE" and snapshot.has_valid_tr_range)):
        return False
    pos = float(snapshot.range_position_pct)
    if 0.38 <= pos <= 0.62:
        return True
    if 0.32 <= pos <= 0.68:
        tr_span = max(snapshot.range_high - snapshot.range_low, 1e-9)
        if len(snapshot.recent_bars) >= 2:
            prev_close = float(snapshot.recent_bars[-2].close)
            prev_pos = (prev_close - snapshot.range_low) / tr_span
            return 0.35 <= prev_pos <= 0.65
        return 0.35 <= pos <= 0.65
    return False


class AlBrooksHardValidator:
    """Enforces all 20 deterministic Al Brooks + US Equity hard constraints (DD-F05 F05-P05)."""

    def __init__(
        self,
        valid_rule_ids: set[str],
        min_swing_rr: float = 2.0,
        min_with_trend_rr: float = 1.0,
        min_scalp_rr: float = 1.0,
        allow_scalp: bool = False,
        min_sl_atr: float = 0.30,
        max_sl_atr: float = 3.80,
        spike_max_sl_atr: float = 5.50,
        max_entry_offset_atr: float = 2.20,
        manifest_card_pages: Optional[dict[str, str]] = None,
    ):
        self.valid_rule_ids = valid_rule_ids
        self.min_swing_rr = min_swing_rr
        self.min_with_trend_rr = min_with_trend_rr
        self.min_scalp_rr = min_scalp_rr
        self.allow_scalp = allow_scalp
        self.min_sl_atr = min_sl_atr
        self.max_sl_atr = max_sl_atr
        self.spike_max_sl_atr = spike_max_sl_atr
        self.max_entry_offset_atr = max_entry_offset_atr
        self.manifest_card_pages = manifest_card_pages or {}

    @staticmethod
    def _is_countertrend_or_reversal_setup(
        setup: PurePASetup,
        snapshot: BPAStructureSnapshot,
    ) -> bool:
        """Identify ~40% win-rate reversal / MTR / counter-HTF setups requiring >= 2.0R magnet space (CARD-21-01, CARD-22-02)."""
        name_up = (setup.setup_name or "").upper()
        reversal_tokens = (
            "MTR",
            "REVERSAL",
            "反转",
            "WEDGE TOP",
            "WEDGE BOTTOM",
            "楔形顶",
            "楔形底",
            "HEAD",
            "头肩",
            "DOUBLE TOP",
            "DOUBLE BOTTOM",
            "摸顶",
            "抄底",
        )
        if any(tok in name_up for tok in reversal_tokens):
            return True
        if "BPA-ENT-004" in (setup.matched_rule_ids or []):
            return True
        htf_c = (
            snapshot.htf_anchors.htf_1d_cycle
            if snapshot.htf_anchors is not None
            else snapshot.htf_market_cycle
        )
        if setup.direction == "LONG" and htf_c in ("SPIKE_BEAR", "TIGHT_BEAR_CHANNEL", "BROAD_BEAR_CHANNEL"):
            return True
        if setup.direction == "SHORT" and htf_c in ("SPIKE_BULL", "TIGHT_BULL_CHANNEL", "BROAD_BULL_CHANNEL"):
            return True
        return False

    def validate(
        self,
        setup: PurePASetup | PurePASetupV22,
        snapshot: BPAStructureSnapshot,
        knowledge_bundle: Optional[KnowledgeBundle] = None,
        strict_v22_citations: bool = False,
    ) -> ValidationResult:
        """Validate PurePASetup (or PurePASetupV22) against all 20+ deterministic rules."""
        if isinstance(setup, PurePASetupV22):
            setup = setup.to_pure_pa_setup()
        if not setup.has_valid_setup:
            return ValidationResult(passed=True, issues=[], computed_net_rr=None)

        issues: list[ValidationIssue] = []
        atr = max(snapshot.atr_20_ltf, 1e-9)
        flags = set(snapshot.active_flags)
        enforce_v22 = strict_v22_citations or (knowledge_bundle is not None)

        # [Rule 8] BPA-NEV-001: Hard veto on Barbwire & low-space TTR (CODE-08-05, CODE-17-03)
        if snapshot.is_barbwire or snapshot.is_ttr_low_space:
            issues.append(
                ValidationIssue(
                    rule_id="BPA-NEV-001",
                    location="has_valid_setup",
                    expected="has_valid_setup=False during Barbwire or low-space TTR",
                    saw=f"has_valid_setup=True (is_barbwire={snapshot.is_barbwire}, is_ttr_low_space={snapshot.is_ttr_low_space})",
                )
            )

        # [Rule 15] STK-NEV-001: US Equity earnings blackout window (-1..+3 trading days)
        if (not snapshot.is_etf) and (snapshot.days_to_earnings is not None) and (-1 <= snapshot.days_to_earnings <= 3):
            issues.append(
                ValidationIssue(
                    rule_id="STK-NEV-001",
                    location="has_valid_setup",
                    expected="has_valid_setup=False inside earnings blackout window [-1, +3] trading days",
                    saw=f"has_valid_setup=True with days_to_earnings={snapshot.days_to_earnings}",
                )
            )

        # Required direction & price fields
        if setup.direction not in ("LONG", "SHORT"):
            issues.append(
                ValidationIssue(
                    rule_id="VAL-001",
                    location="direction",
                    expected="LONG or SHORT when has_valid_setup=True",
                    saw=str(setup.direction),
                )
            )
            return ValidationResult(passed=False, issues=issues)

        entry_lo, entry_hi = setup.effective_entry_zone()
        entry_ref = setup.effective_entry_ref()
        if entry_lo is None or entry_hi is None or entry_ref is None or setup.stop_loss is None or setup.take_profit_1 is None:
            issues.append(
                ValidationIssue(
                    rule_id="VAL-001",
                    location="prices",
                    expected="Non-null entry_price/entry_zone, stop_loss, take_profit_1",
                    saw=f"entry=({entry_lo},{entry_hi}), sl={setup.stop_loss}, tp1={setup.take_profit_1}",
                )
            )
            return ValidationResult(passed=False, issues=issues)

        entry = float(entry_ref)
        sl = float(setup.stop_loss)
        tp1 = float(setup.take_profit_1)
        tp2 = float(setup.take_profit_2) if setup.take_profit_2 is not None else None

        # [Rule 1] VAL-001: Strict geometric ordering
        if entry_lo > entry_hi:
            issues.append(
                ValidationIssue(
                    rule_id="VAL-001",
                    location="entry_zone",
                    expected="entry_zone_low <= entry_zone_high",
                    saw=f"low={entry_lo}, high={entry_hi}",
                )
            )
        if setup.direction == "LONG":
            if not (sl < entry_lo <= entry_hi < tp1):
                issues.append(
                    ValidationIssue(
                        rule_id="VAL-001",
                        location="prices",
                        expected="SL < Entry_Low <= Entry_High < TP1 for LONG",
                        saw=f"SL={sl}, Entry=[{entry_lo},{entry_hi}], TP1={tp1}",
                    )
                )
            if tp2 is not None and tp2 < tp1:
                issues.append(
                    ValidationIssue(
                        rule_id="VAL-001",
                        location="take_profit_2",
                        expected="TP2 >= TP1 for LONG",
                        saw=f"TP1={tp1}, TP2={tp2}",
                    )
                )
        else:
            if not (sl > entry_hi >= entry_lo > tp1):
                issues.append(
                    ValidationIssue(
                        rule_id="VAL-001",
                        location="prices",
                        expected="SL > Entry_High >= Entry_Low > TP1 for SHORT",
                        saw=f"SL={sl}, Entry=[{entry_lo},{entry_hi}], TP1={tp1}",
                    )
                )
            if tp2 is not None and tp2 > tp1:
                issues.append(
                    ValidationIssue(
                        rule_id="VAL-001",
                        location="take_profit_2",
                        expected="TP2 <= TP1 for SHORT",
                        saw=f"TP1={tp1}, TP2={tp2}",
                    )
                )

        # [Rule 2] VAL-002 / BPA-EXT-002: Al Brooks Trader's Equation Net R:R after spread & fees
        # - With-trend / TR-edge high-win-rate setups (~55-60%): net TP1 R:R >= min_with_trend_rr (1.0R, CARD-09-01/43-06)
        # - Counter-trend / MTR reversal setups (~40%): TP1 >= 1.0R AND magnet space (TP1 or TP2) >= min_swing_rr (2.0R, CARD-21-01/22-02)
        risk = abs(entry - sl)
        reward = abs(tp1 - entry)
        friction = snapshot.spread_estimate + entry * (2.0 * snapshot.commission_bps / 10000.0)
        net_rr = (reward - friction) / risk if risk > 1e-12 else 0.0
        net_rr_tp2: Optional[float] = None
        if tp2 is not None and risk > 1e-12:
            reward2 = abs(tp2 - entry)
            net_rr_tp2 = (reward2 - friction) / risk

        if setup.trade_style == "SCALP" and not self.allow_scalp:
            issues.append(
                ValidationIssue(
                    rule_id="BPA-EXT-002",
                    location="trade_style",
                    expected="SWING (scalping disabled in risk guards)",
                    saw="SCALP",
                )
            )

        floor_rr = (
            self.min_scalp_rr
            if (setup.trade_style == "SCALP" and self.allow_scalp)
            else self.min_with_trend_rr
        )
        is_base_reversal_or_ct = self._is_countertrend_or_reversal_setup(setup, snapshot)
        is_reversal_or_ct = is_base_reversal_or_ct or snapshot.cycle_uncertain
        rejected_by_cycle_uncertain_rr = False

        if net_rr + 1e-9 < floor_rr:
            issues.append(
                ValidationIssue(
                    rule_id="BPA-EXT-002",
                    location="take_profit_1",
                    expected=f"net R:R >= {floor_rr:.2f} (Trader's Equation floor after spread/fees)",
                    saw=f"net R:R = {net_rr:.3f} (Entry={entry}, SL={sl}, TP1={tp1})",
                )
            )
        elif is_reversal_or_ct:
            best_rr = max(net_rr, net_rr_tp2) if net_rr_tp2 is not None else net_rr
            if best_rr + 1e-9 < self.min_swing_rr:
                tp2_note = f", TP2={tp2} ({net_rr_tp2:.2f}R)" if net_rr_tp2 is not None else ""
                if (not is_base_reversal_or_ct) and snapshot.cycle_uncertain:
                    rejected_by_cycle_uncertain_rr = True
                    logger.info(
                        "cycle_uncertain_rr_upgrade_reject symbol=%s tf=%s direction=%s net_rr=%.3f required=%.2f",
                        snapshot.symbol,
                        snapshot.ltf_timeframe,
                        setup.direction,
                        best_rr,
                        self.min_swing_rr,
                    )
                    issues.append(
                        ValidationIssue(
                            rule_id="BPA-EXT-002",
                            location="take_profit_1",
                            expected=(
                                f"[cycle_uncertain_rr_upgrade] cycle_uncertain=True requires magnet target >= "
                                f"{self.min_swing_rr:.2f}R (with-trend 1.0R relaxation disabled)"
                            ),
                            saw=f"max net R:R = {best_rr:.3f} (Entry={entry}, SL={sl}, TP1={tp1}{tp2_note})",
                        )
                    )
                else:
                    issues.append(
                        ValidationIssue(
                            rule_id="BPA-EXT-002",
                            location="take_profit_1",
                            expected=(
                                f"Counter-trend/MTR reversal (~40% win rate) requires magnet target >= "
                                f"{self.min_swing_rr:.2f}R (CARD-21-01/22-02)"
                            ),
                            saw=f"max net R:R = {best_rr:.3f} (Entry={entry}, SL={sl}, TP1={tp1}{tp2_note})",
                        )
                    )

        # [Rule 3] VAL-003 / BPA-EXT-001: Structural invalidation width within ATR bounds
        effective_max_sl_atr = (
            self.spike_max_sl_atr
            if snapshot.ltf_market_cycle in ("SPIKE_BULL", "SPIKE_BEAR")
            else self.max_sl_atr
        )
        sl_atr = risk / atr
        if sl_atr < self.min_sl_atr or sl_atr > effective_max_sl_atr:
            issues.append(
                ValidationIssue(
                    rule_id="BPA-EXT-001",
                    location="stop_loss",
                    expected=f"SL distance in [{self.min_sl_atr}, {effective_max_sl_atr:.2f}] ATR",
                    saw=f"{sl_atr:.2f} ATR (risk={risk:.4f}, ATR={atr:.4f})",
                )
            )

        # [Rule 4] VAL-004: Entry proximity to current price
        entry_dist_atr = abs(entry - snapshot.current_price) / atr
        if setup.entry_type == "MARKET" and entry_dist_atr > 0.35:
            issues.append(
                ValidationIssue(
                    rule_id="VAL-004",
                    location="entry_price",
                    expected=f"MARKET entry within 0.35 ATR of current price {snapshot.current_price:.4f}",
                    saw=f"entry={entry:.4f} ({entry_dist_atr:.2f} ATR away)",
                )
            )
        elif entry_dist_atr > self.max_entry_offset_atr:
            issues.append(
                ValidationIssue(
                    rule_id="VAL-004",
                    location="entry_price",
                    expected=f"entry within {self.max_entry_offset_atr} ATR of current price {snapshot.current_price:.4f}",
                    saw=f"entry={entry:.4f} ({entry_dist_atr:.2f} ATR away)",
                )
            )

        # [Rule 5] VAL-005: Rule IDs & Knowledge Card/Page Citation Authenticity
        if not setup.matched_rule_ids:
            issues.append(
                ValidationIssue(
                    rule_id="VAL-005",
                    location="matched_rule_ids",
                    expected="At least one valid rule ID from rules/al_brooks_core.md",
                    saw="[]",
                )
            )
        else:
            unknown = [r for r in setup.matched_rule_ids if r not in self.valid_rule_ids]
            if unknown:
                issues.append(
                    ValidationIssue(
                        rule_id="VAL-005",
                        location="matched_rule_ids",
                        expected="Only rule IDs defined in rules/al_brooks_core.md",
                        saw=f"unknown IDs: {unknown}",
                    )
                )

        if enforce_v22 or setup.cited_cards:
            allowed_pages = (
                knowledge_bundle.source_pages_index
                if knowledge_bundle is not None
                else self.manifest_card_pages
            )
            if enforce_v22 and not setup.cited_cards:
                issues.append(
                    ValidationIssue(
                        rule_id="VAL-005",
                        location="cited_cards",
                        expected="At least 1 traceable CardCitation from current KnowledgeBundle",
                        saw="[]",
                    )
                )
            elif allowed_pages:
                for cit in setup.cited_cards:
                    if cit.card_id not in allowed_pages:
                        issues.append(
                            ValidationIssue(
                                rule_id="VAL-005",
                                location="cited_cards",
                                expected=f"card_id in active KnowledgeBundle {sorted(allowed_pages.keys())}",
                                saw=f"unknown/unrouted card_id={cit.card_id}",
                            )
                        )
                    elif cit.source_pages.strip() != allowed_pages[cit.card_id]:
                        issues.append(
                            ValidationIssue(
                                rule_id="VAL-005",
                                location="cited_cards",
                                expected=f"{cit.card_id} source_pages == '{allowed_pages[cit.card_id]}'",
                                saw=f"{cit.card_id} source_pages == '{cit.source_pages}'",
                            )
                        )

        # [Rule 6] VAL-006: Structural invalidation externalized beyond signal bar extreme (strict V2.2)
        if enforce_v22 and setup.signal_bar_label:
            sig_bar_ext = next((b for b in snapshot.recent_bars if b.label == setup.signal_bar_label), None)
            if sig_bar_ext is not None:
                if setup.direction == "LONG" and sl > sig_bar_ext.low + 0.05 * atr:
                    issues.append(
                        ValidationIssue(
                            rule_id="VAL-006",
                            location="stop_loss",
                            expected=f"LONG invalidation <= signal bar {sig_bar_ext.label} low ({sig_bar_ext.low:.4f})",
                            saw=f"SL={sl:.4f} placed inside signal bar body",
                        )
                    )
                elif setup.direction == "SHORT" and sl < sig_bar_ext.high - 0.05 * atr:
                    issues.append(
                        ValidationIssue(
                            rule_id="VAL-006",
                            location="stop_loss",
                            expected=f"SHORT invalidation >= signal bar {sig_bar_ext.label} high ({sig_bar_ext.high:.4f})",
                            saw=f"SL={sl:.4f} placed inside signal bar body",
                        )
                    )

        # [Rule 7] VAL-010 / BPA-EXT-003: Explicit invalidation condition + V2.2 counter-evidence completeness
        inv = (setup.invalidation_condition or "").strip()
        if len(inv) < 8 or not re.search(r"\d", inv):
            issues.append(
                ValidationIssue(
                    rule_id="BPA-EXT-003",
                    location="invalidation_condition",
                    expected="Explicit invalidation condition referencing a concrete price level or bar",
                    saw=f"'{inv}'",
                )
            )
        if enforce_v22:
            valid_counters = [c for c in setup.technical_counter_arguments if len(c.strip()) >= 12]
            if len(valid_counters) < 2:
                issues.append(
                    ValidationIssue(
                        rule_id="VAL-010",
                        location="technical_counter_arguments",
                        expected=">= 2 concrete technical counter-arguments (each >= 12 chars)",
                        saw=f"{len(valid_counters)} valid counter-arguments",
                    )
                )
            if len(setup.trap_exclusion_notes) < 1:
                issues.append(
                    ValidationIssue(
                        rule_id="VAL-010",
                        location="trap_exclusion_notes",
                        expected=">= 1 explicit trap exclusion note referencing KnowledgeBundle TRAP_WARNING",
                        saw="[]",
                    )
                )

        # [Rule 20] CROSS-TF-001: Cross-timeframe 1D hard directional lock
        if snapshot.htf_anchors is not None and setup.direction in snapshot.htf_anchors.forbidden_directions:
            issues.append(
                ValidationIssue(
                    rule_id="CROSS-TF-001",
                    location="direction",
                    expected=f"Direction in 1D allowed_directions={snapshot.htf_anchors.allowed_directions}",
                    saw=f"{setup.direction} forbidden by 1D cycle {snapshot.htf_anchors.htf_1d_cycle}",
                )
            )

        # [Rule 9] BPA-NEV-002: Never fade Tight Channel / Spike / Micro Channel / Continuous Open Gaps without TLB
        eff_cycle = snapshot.effective_market_cycle
        htf_c = snapshot.htf_anchors.htf_1d_cycle if snapshot.htf_anchors else None
        is_strong_bull_env = (
            eff_cycle in ("SPIKE_BULL", "TIGHT_BULL_CHANNEL")
            or (htf_c in ("SPIKE_BULL", "TIGHT_BULL_CHANNEL") and not snapshot.has_trendline_break)
            or ("MICRO_CHANNEL_BULL" in flags)
            or (snapshot.has_continuous_open_gaps and snapshot.always_in == "ALWAYS_IN_LONG")
        )
        is_strong_bear_env = (
            eff_cycle in ("SPIKE_BEAR", "TIGHT_BEAR_CHANNEL")
            or (htf_c in ("SPIKE_BEAR", "TIGHT_BEAR_CHANNEL") and not snapshot.has_trendline_break)
            or ("MICRO_CHANNEL_BEAR" in flags)
            or (snapshot.has_continuous_open_gaps and snapshot.always_in == "ALWAYS_IN_SHORT")
        )
        if is_strong_bull_env and setup.direction == "SHORT" and not snapshot.has_trendline_break:
            issues.append(
                ValidationIssue(
                    rule_id="BPA-NEV-002",
                    location="direction",
                    expected="No counter-trend SHORT in tight bull channel/spike/micro-channel without TLB",
                    saw=f"SHORT in {eff_cycle} (has_trendline_break=False)",
                )
            )
        if is_strong_bear_env and setup.direction == "LONG" and not snapshot.has_trendline_break:
            issues.append(
                ValidationIssue(
                    rule_id="BPA-NEV-002",
                    location="direction",
                    expected="No counter-trend LONG in tight bear channel/spike/micro-channel without TLB",
                    saw=f"LONG in {eff_cycle} (has_trendline_break=False)",
                )
            )

        # [Rule 12] BPA-NEV-006: Broad channel first-attempt counter-trend veto (no TLB/EMA break)
        if eff_cycle == "BROAD_BULL_CHANNEL" and snapshot.always_in == "ALWAYS_IN_LONG":
            if setup.direction == "SHORT" and not snapshot.has_trendline_break:
                issues.append(
                    ValidationIssue(
                        rule_id="BPA-NEV-006",
                        location="direction",
                        expected="Do not top-pick SHORT in ALWAYS_IN_LONG channel before TLB/EMA20 break",
                        saw="SHORT in ALWAYS_IN_LONG BROAD_BULL_CHANNEL with has_trendline_break=False",
                    )
                )
        if eff_cycle == "BROAD_BEAR_CHANNEL" and snapshot.always_in == "ALWAYS_IN_SHORT":
            if setup.direction == "LONG" and not snapshot.has_trendline_break:
                issues.append(
                    ValidationIssue(
                        rule_id="BPA-NEV-006",
                        location="direction",
                        expected="Do not bottom-pick LONG in ALWAYS_IN_SHORT channel before TLB/EMA20 break",
                        saw="LONG in ALWAYS_IN_SHORT BROAD_BEAR_CHANNEL with has_trendline_break=False",
                    )
                )

        # [Rule 10] BPA-NEV-003: BLSHS in Trading Range (or cycle_uncertain conservative fallback)
        # Hysteresis band: core entry [0.38, 0.62] always blocked; outer release [0.32, 0.68] stays blocked
        # if previous closed bar B-1 was already inside [0.35, 0.65] (eliminates boundary jitter flips).
        if snapshot.cycle_uncertain or (snapshot.ltf_market_cycle == "TRADING_RANGE" and snapshot.has_valid_tr_range):
            pos = snapshot.range_position_pct
            tr_span = max(snapshot.range_high - snapshot.range_low, 1e-9)
            in_midrange_hyst = is_bpa_nev_003_midrange_blocked(snapshot)
            has_extreme_origin_mtr = False
            if "BPA-ENT-004" in setup.matched_rule_ids:
                for cand in snapshot.candidate_patterns:
                    if cand.direction_hint not in ("BULLISH", "BEARISH"):
                        continue
                    if cand.lifecycle_status == "CANDIDATE":
                        continue
                    cand_dir = "LONG" if cand.direction_hint == "BULLISH" else "SHORT"
                    if cand_dir != setup.direction or not cand.key_points:
                        continue
                    anchor_price = cand.key_points[-1][1]
                    anchor_pos = (anchor_price - snapshot.range_low) / tr_span
                    if cand.pattern_type == "HEAD_AND_SHOULDERS_TOP" and anchor_pos >= 0.50:
                        has_extreme_origin_mtr = True
                    elif cand.pattern_type == "HEAD_AND_SHOULDERS_BOTTOM" and anchor_pos <= 0.50:
                        has_extreme_origin_mtr = True
                    elif cand.pattern_type == "DOUBLE_BOTTOM" and anchor_pos <= 0.35:
                        has_extreme_origin_mtr = True
                    elif cand.pattern_type == "DOUBLE_TOP" and anchor_pos >= 0.65:
                        has_extreme_origin_mtr = True

            if not has_extreme_origin_mtr:
                is_bo_exempt_long = (
                    snapshot.tr_breakout_state == "BREAKOUT_CONFIRMED"
                    and snapshot.tr_breakout_direction == "UP"
                ) or (
                    snapshot.tr_breakout_state == "BO_ATTEMPT"
                    and snapshot.tr_breakout_direction == "UP"
                    and "BPA-ENT-002" in setup.matched_rule_ids
                )
                is_bo_exempt_short = (
                    snapshot.tr_breakout_state == "BREAKOUT_CONFIRMED"
                    and snapshot.tr_breakout_direction == "DOWN"
                ) or (
                    snapshot.tr_breakout_state == "BO_ATTEMPT"
                    and snapshot.tr_breakout_direction == "DOWN"
                    and "BPA-ENT-002" in setup.matched_rule_ids
                )
                if in_midrange_hyst:
                    issues.append(
                        ValidationIssue(
                            rule_id="BPA-NEV-003",
                            location="has_valid_setup",
                            expected="In TRADING_RANGE (or UNCERTAIN cycle), trade only near extremes (<0.35 for LONG or >0.65 for SHORT)",
                            saw=f"{setup.direction} at mid-range position {pos:.2f}",
                        )
                    )
                elif snapshot.ltf_market_cycle == "TRADING_RANGE" and setup.direction == "LONG" and pos > 0.65 and not is_bo_exempt_long:
                    issues.append(
                        ValidationIssue(
                            rule_id="BPA-NEV-003",
                            location="direction",
                            expected="BLSHS: Do not buy top third (>0.65) of a Trading Range unless breakout is confirmed",
                            saw=f"LONG at range position {pos:.2f} (tr_state={snapshot.tr_breakout_state})",
                        )
                    )
                elif snapshot.ltf_market_cycle == "TRADING_RANGE" and setup.direction == "SHORT" and pos < 0.35 and not is_bo_exempt_short:
                    issues.append(
                        ValidationIssue(
                            rule_id="BPA-NEV-003",
                            location="direction",
                            expected="BLSHS: Do not sell bottom third (<0.35) of a Trading Range unless breakout is confirmed",
                            saw=f"SHORT at range position {pos:.2f} (tr_state={snapshot.tr_breakout_state})",
                        )
                    )

        # [Rule 11] BPA-NEV-004: Signal bar quality (with CODE-08-02 trend pullback exception)
        if setup.entry_type in ("STOP", "MARKET") and setup.signal_bar_label:
            sig_bar = next((b for b in snapshot.recent_bars if b.label == setup.signal_bar_label), None)
            if sig_bar is not None:
                is_trend_pb_long = (
                    setup.direction == "LONG"
                    and snapshot.always_in == "ALWAYS_IN_LONG"
                    and "BPA-ENT-001" in setup.matched_rule_ids
                )
                is_trend_pb_short = (
                    setup.direction == "SHORT"
                    and snapshot.always_in == "ALWAYS_IN_SHORT"
                    and "BPA-ENT-001" in setup.matched_rule_ids
                )
                if setup.direction == "LONG":
                    # CODE-08-02: In trend PB allow bear-body buy reversal bar if close_pos > 0.50 & non-doji
                    ok_pb = is_trend_pb_long and (sig_bar.close_pos > 0.50) and (not sig_bar.is_doji)
                    if (not ok_pb) and (
                        sig_bar.close_pos < 0.45
                        or (sig_bar.is_doji and "BULL_REVERSAL_BAR" not in sig_bar.micro_tags)
                    ):
                        issues.append(
                            ValidationIssue(
                                rule_id="BPA-NEV-004",
                                location="signal_bar_label",
                                expected="Strong bull signal bar (close_pos >= 0.45, non-doji) for STOP/MARKET entry",
                                saw=f"{sig_bar.label} close_pos={sig_bar.close_pos:.2f}, is_doji={sig_bar.is_doji}",
                            )
                        )
                elif setup.direction == "SHORT":
                    ok_pb = is_trend_pb_short and (sig_bar.close_pos < 0.50) and (not sig_bar.is_doji)
                    if (not ok_pb) and (
                        sig_bar.close_pos > 0.55
                        or (sig_bar.is_doji and "BEAR_REVERSAL_BAR" not in sig_bar.micro_tags)
                    ):
                        issues.append(
                            ValidationIssue(
                                rule_id="BPA-NEV-004",
                                location="signal_bar_label",
                                expected="Strong bear signal bar (close_pos <= 0.55, non-doji) for STOP/MARKET entry",
                                saw=f"{sig_bar.label} close_pos={sig_bar.close_pos:.2f}, is_doji={sig_bar.is_doji}",
                            )
                        )

        # [Rule 13] BPA-NEV-007: Late-trend Climax / Exhaustion Gap & TR 2nd Leg Trap chasing veto
        climax_hit = ("CLIMAX_EXHAUSTION_RISK" in flags) or ("EXHAUSTION_GAP_ALERT" in flags)
        # CODE-11-06 exemption: tight channel with continuous open gaps and NO BAD_FT (never exempt when cycle_uncertain)
        climax_exempt = (
            eff_cycle in ("TIGHT_BULL_CHANNEL", "TIGHT_BEAR_CHANNEL")
            and snapshot.has_continuous_open_gaps
            and ("BAD_FT" not in flags)
        )
        if climax_hit and (not climax_exempt):
            chasing_bull = setup.direction == "LONG" and snapshot.always_in == "ALWAYS_IN_LONG" and setup.entry_type in ("STOP", "MARKET")
            chasing_bear = setup.direction == "SHORT" and snapshot.always_in == "ALWAYS_IN_SHORT" and setup.entry_type in ("STOP", "MARKET")
            if chasing_bull or chasing_bear:
                issues.append(
                    ValidationIssue(
                        rule_id="BPA-NEV-007",
                        location="has_valid_setup",
                        expected="Do not chase late-trend climax / exhaustion gap breakout",
                        saw=f"{setup.direction} {setup.entry_type} during {snapshot.gap_classification} climax",
                    )
                )
        if snapshot.has_valid_tr_range and "TR_2ND_LEG_TRAP" in flags and setup.entry_type in ("STOP", "MARKET"):
            confirmed_bo_aligned = (
                snapshot.tr_breakout_state == "BREAKOUT_CONFIRMED"
                and "BPA-ENT-002" in setup.matched_rule_ids
                and (
                    (setup.direction == "LONG" and snapshot.tr_breakout_direction == "UP")
                    or (setup.direction == "SHORT" and snapshot.tr_breakout_direction == "DOWN")
                )
            )
            if (not confirmed_bo_aligned) and (
                (setup.direction == "LONG" and snapshot.range_position_pct >= 0.80)
                or (setup.direction == "SHORT" and snapshot.range_position_pct <= 0.20)
            ):
                issues.append(
                    ValidationIssue(
                        rule_id="BPA-NEV-007",
                        location="direction",
                        expected="Do not chase TR 2nd Leg Trap at outer range boundary",
                        saw=f"{setup.direction} chase at range_pos={snapshot.range_position_pct:.2f} (tr_state={snapshot.tr_breakout_state})",
                    )
                )

        # [Rule 14] BPA-NEV-008: TR FBO double consecutive loss circuit breaker (CODE-47-03)
        if snapshot.ltf_market_cycle == "TRADING_RANGE" and (
            snapshot.fbo_consecutive_losses >= 2 or "TR_FBO_DOUBLE_LOSS_LOCK" in flags
        ):
            issues.append(
                ValidationIssue(
                    rule_id="BPA-NEV-008",
                    location="has_valid_setup",
                    expected="Stop fading TR boundary after >= 2 consecutive FBO losses",
                    saw=f"fbo_consecutive_losses={snapshot.fbo_consecutive_losses}",
                )
            )

        # [Rule 16] STK-NEV-002: Extended opening gap / gap-reversal chasing veto (CODE-48-02)
        if "OPEN_GAP_EXTENDED" in flags and setup.entry_type in ("MARKET", "STOP") and "BPA-ENT-001" not in setup.matched_rule_ids:
            issues.append(
                ValidationIssue(
                    rule_id="STK-NEV-002",
                    location="entry_type",
                    expected="Wait for 1H EMA20/50%PB pullback rather than chasing extended >2.5 ATR opening gap",
                    saw=f"{setup.direction} {setup.entry_type} during OPEN_GAP_EXTENDED",
                )
            )
        if "GAP_UP_BEAR_REVERSAL" in flags and setup.direction == "LONG":
            issues.append(
                ValidationIssue(
                    rule_id="STK-NEV-002",
                    location="direction",
                    expected="Do not buy blind bull trend after Gap Up + 3 consecutive bear reversal bars",
                    saw="LONG during GAP_UP_BEAR_REVERSAL",
                )
            )
        if "GAP_DOWN_BULL_REVERSAL" in flags and setup.direction == "SHORT":
            issues.append(
                ValidationIssue(
                    rule_id="STK-NEV-002",
                    location="direction",
                    expected="Do not chase bear trend after Gap Down + 3 consecutive bull reversal bars",
                    saw="SHORT during GAP_DOWN_BULL_REVERSAL",
                )
            )

        # [Rule 17] CODE-09-05: Endless Pullback (>= 20 bars) forbids standard flag entry without strong BO+FT
        if snapshot.is_endless_pullback and ("BPA-ENT-001" in setup.matched_rule_ids) and ("BPA-ENT-002" not in setup.matched_rule_ids):
            issues.append(
                ValidationIssue(
                    rule_id="CODE-09-05",
                    location="matched_rule_ids",
                    expected="Endless Pullback (>=20 bars) degrades to 50/50; require strong BO+FT (BPA-ENT-002) instead of routine flag",
                    saw=f"is_endless_pullback=True with {setup.matched_rule_ids}",
                )
            )

        # [Rule 18] CODE-16-03 / CODE-22-01 / CODE-23-02: 5-bar strong streak forbids 1st counter-trend stop entry
        if setup.entry_type == "STOP":
            if setup.direction == "LONG" and "FIVE_CONSEC_BEAR_BARS" in flags:
                issues.append(
                    ValidationIssue(
                        rule_id="CODE-16-03",
                        location="direction",
                        expected="Wait for 2nd entry (DB/HL) instead of placing LONG stop order after >=5 consecutive bear bars",
                        saw="LONG STOP immediately after FIVE_CONSEC_BEAR_BARS",
                    )
                )
            elif setup.direction == "SHORT" and ("FIVE_CONSEC_BULL_BARS" in flags or (
                "CONSEC_BULL_BARS_3PLUS" in flags and snapshot.always_in == "ALWAYS_IN_LONG"
            )):
                issues.append(
                    ValidationIssue(
                        rule_id="CODE-16-03",
                        location="direction",
                        expected="Wait for 2nd entry (DT/LH) instead of placing SHORT stop order below 3-5 consecutive bull bars",
                        saw="SHORT STOP immediately after consecutive bull bars",
                    )
                )

        # [Rule 19] CODE-46-02: Broad Bear Channel forbids chasing SHORT at fresh lows (symmetric Broad Bull at highs).
        # Measure strictly against the active channel's OWN height (lower_end..upper_end) so a post-TR frozen range
        # below/above does not false-block healthy channel pullbacks while late-trend channel-edge chases stay blocked.
        ch_active = snapshot.active_channel
        ch_height = float(ch_active.upper_end - ch_active.lower_end)
        ch_pos_own = (
            float((snapshot.current_price - ch_active.lower_end) / ch_height)
            if ch_height > 1e-9
            else float(snapshot.range_position_pct)
        )
        if eff_cycle == "BROAD_BEAR_CHANNEL" and setup.direction == "SHORT":
            if ch_pos_own < 0.12 and "BPA-ENT-002" not in setup.matched_rule_ids:
                issues.append(
                    ValidationIssue(
                        rule_id="CODE-46-02",
                        location="entry_price",
                        expected="In BROAD_BEAR_CHANNEL, sell 50%-61.8% rally / top third rather than chasing new lows (<0.12 of channel height)",
                        saw=f"SHORT at channel_pos={ch_pos_own:.2f} (range_pos={snapshot.range_position_pct:.2f})",
                    )
                )
        if eff_cycle == "BROAD_BULL_CHANNEL" and setup.direction == "LONG":
            if ch_pos_own > 0.88 and "BPA-ENT-002" not in setup.matched_rule_ids:
                issues.append(
                    ValidationIssue(
                        rule_id="CODE-46-02",
                        location="entry_price",
                        expected="In BROAD_BULL_CHANNEL, buy 50%-61.8% pullback / bottom third rather than chasing new highs (>0.88 of channel height)",
                        saw=f"LONG at channel_pos={ch_pos_own:.2f} (range_pos={snapshot.range_position_pct:.2f})",
                    )
                )

        # [Rule 21] CODE-16-02 / CARD-16-01: Channel Boundary Overshoot Vacuum Guard (TSLA -1.02R lesson)
        if "CHANNEL_OVERSHOOT_VACUUM_BEAR" in flags and setup.direction == "SHORT" and setup.entry_type in ("STOP", "MARKET"):
            issues.append(
                ValidationIssue(
                    rule_id="CODE-16-02",
                    location="has_valid_setup",
                    expected="Do not chase SHORT breakout below channel lower rail (70% 5-bar overshoot vacuum reversal risk, CARD-16-01)",
                    saw="SHORT chase during CHANNEL_OVERSHOOT_VACUUM_BEAR",
                )
            )
        if "CHANNEL_OVERSHOOT_VACUUM_BULL" in flags and setup.direction == "LONG" and setup.entry_type in ("STOP", "MARKET"):
            issues.append(
                ValidationIssue(
                    rule_id="CODE-16-02",
                    location="has_valid_setup",
                    expected="Do not chase LONG breakout above channel upper rail (70% 5-bar overshoot vacuum reversal risk, CARD-16-01)",
                    saw="LONG chase during CHANNEL_OVERSHOOT_VACUUM_BULL",
                )
            )

        # [Rule 22] CODE-14-03 / CODE-24-01: Never fade a strong trend via Wedge Top/Bottom (70% fail rate)
        if "BAD_WEDGE_CONTINUATION" in flags and "WEDGE" in setup.setup_name.upper():
            counter_bull = setup.direction == "SHORT" and snapshot.always_in == "ALWAYS_IN_LONG"
            counter_bear = setup.direction == "LONG" and snapshot.always_in == "ALWAYS_IN_SHORT"
            if counter_bull or counter_bear:
                issues.append(
                    ValidationIssue(
                        rule_id="CODE-14-03",
                        location="setup_name",
                        expected="Do not take counter-trend Wedge reversal inside tight trend / continuous open gaps",
                        saw=f"{setup.direction} '{setup.setup_name}' during BAD_WEDGE_CONTINUATION",
                    )
                )

        # [Rule 23] CODE-15-05: Weak breakout continuity guard (long leading wick, no follow-through)
        if "WEAK_BO_EXPECT_DEEP_PB_10BAR_TR" in flags and "BPA-ENT-002" in setup.matched_rule_ids and setup.entry_type in ("STOP", "MARKET"):
            issues.append(
                ValidationIssue(
                    rule_id="CODE-15-05",
                    location="entry_type",
                    expected="Wait for deep pullback instead of chasing weak breakout bar with long leading wick",
                    saw=f"{setup.direction} {setup.entry_type} breakout during WEAK_BO_EXPECT_DEEP_PB_10BAR_TR",
                )
            )

        return ValidationResult(
            passed=len(issues) == 0,
            issues=issues,
            computed_net_rr=round(net_rr, 3),
            rejected_by_cycle_uncertain_rr=rejected_by_cycle_uncertain_rr,
        )


def format_expected_vs_saw(issues: list[ValidationIssue]) -> str:
    """Render deterministic validator failures into concise Expected-vs-Saw feedback."""
    lines = ["Deterministic Al Brooks Validator REJECTED the setup. Fix or output has_valid_setup=false:"]
    for issue in issues:
        lines.append(
            f"- [{issue.rule_id}] field={issue.location} | EXPECTED: {issue.expected} | SAW: {issue.saw}"
        )
    return "\n".join(lines)
