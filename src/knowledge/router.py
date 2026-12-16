"""F04: Deterministic 0-Token Al Brooks Knowledge Router & Anti-Confirmation-Bias Bundler.

Implements DD-F04 (F04-P01 .. F04-P07):
- Hot-reloading manifest.yaml cache keyed by mtime_ns (<25 ms SLA, 0-Token)
- Strict 3-mode filtering (STAGE1_HTF / STAGE2_1H_DRILLDOWN / POST_ENTRY_WATCH)
- Weighted scoring: 3*|P| + 2*|F| + 2*I(M_in) + 1*I(M_htf) + 5*B_watch
- Mandatory Anti-Confirmation-Bias trap pairing (protected from budget trimming)
- Visual Few-Shot selection (<= 2 cases, <= 3 PNGs)
- Context budget hard cap (MAX_CARDS=6, HARD_CAP=7)
"""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import yaml

from src.knowledge.models import (
    CardRole,
    ContextFingerprint,
    CoverageStatus,
    KnowledgeBundle,
    KnowledgeRouterError,
    LoadedCard,
    LoadedVisualCase,
    VisualPolarity,
)

logger = logging.getLogger(__name__)

# Static cycle-level default fallback cards (all-zero score fallback)
CYCLE_DEFAULT_CARDS: dict[str, list[str]] = {
    "SPIKE_BULL": ["CARD-15-01", "CARD-41-01", "CARD-15-02", "CARD-29-01"],
    "SPIKE_BEAR": ["CARD-15-01", "CARD-41-01", "CARD-15-02", "CARD-29-01"],
    "TIGHT_BULL_CHANNEL": ["CARD-17-01", "CARD-43-01", "CARD-14-03", "CARD-08-04"],
    "TIGHT_BEAR_CHANNEL": ["CARD-17-01", "CARD-14-03", "CARD-16-05", "CARD-08-04"],
    "BROAD_BULL_CHANNEL": ["CARD-12-02", "CARD-09-01", "CARD-16-05", "CARD-08-04"],
    "BROAD_BEAR_CHANNEL": ["CARD-46-01", "CARD-46-03", "CARD-46-08", "CARD-08-04"],
    "TRADING_RANGE": ["CARD-19-02", "CARD-47-01", "CARD-47-03", "CARD-08-04"],
}

# Static cycle-level fallback traps when pair_with_traps is empty or insufficient (F04-P04 Priority 2)
CYCLE_FALLBACK_TRAPS: dict[str, list[str]] = {
    "SPIKE_BULL": ["CARD-15-02", "CARD-29-01", "CARD-08-04"],
    "SPIKE_BEAR": ["CARD-15-02", "CARD-29-01", "CARD-08-04"],
    "TIGHT_BULL_CHANNEL": ["CARD-43-08", "CARD-14-03", "CARD-08-04"],
    "TIGHT_BEAR_CHANNEL": ["CARD-14-03", "CARD-16-05", "CARD-08-04"],
    "BROAD_BULL_CHANNEL": ["CARD-16-05", "CARD-09-03", "CARD-08-04"],
    "BROAD_BEAR_CHANNEL": ["CARD-46-09", "CARD-46-06", "CARD-08-04"],
    "TRADING_RANGE": ["CARD-47-04", "CARD-47-03", "CARD-08-04"],
}

# Deterministic 0-Token alias bridge from bpa_engine emitted flags -> manifest.yaml trigger flags
FLAG_ALIAS_EXPANSIONS: dict[str, tuple[str, ...]] = {
    "NEAR_50PCT_PB": ("PB_50_PCT", "PB_50PCT_PLUS_EMA20_REJECT", "FIFTY_PCT_ONE_THIRD_SHORT"),
    "PB_50_PCT": ("NEAR_50PCT_PB", "PB_50PCT_PLUS_EMA20_REJECT"),
    "PB_OVER_66PCT": ("PB_TWO_THIRDS", "DEEP_PB_OVER_50PCT"),
    "TTR_LOW_SPACE": ("TTR_HEIGHT_2_3X_AVG_BAR", "TTR_HEIGHT_2_3X_MIN_SCALP", "PROFIT_UNIT_MISMATCH"),
    "BARBWIRE": ("TTR_HEIGHT_2_3X_AVG_BAR", "PRE_ENTRY_TRAP_CHECK"),
    "ALWAYS_IN_3BARS": ("ALWAYS_IN_LONG", "ALWAYS_IN_SHORT", "GIVE_UP_BAR"),
    "GIVE_UP_3BAR": ("GIVE_UP_BAR", "NO_PULLBACK_SPIKE"),
    "EMA20_MAG_20BAR": ("FIRST_EMA_BREAK_EMA_GAP", "AWAY_FROM_EMA_20_FIRST_TOUCH_FAIL", "TREND_GE_20_BARS_FF"),
    "CLIMAX_EXHAUSTION_RISK": ("LATE_TREND_BIG_BULL_CLIMAX", "LATE_20BAR_EXHAUSTION_CHASE", "EXHAUSTION_GAP_ALERT"),
    "CHANNEL_20BAR_CLIMAX": ("LATE_20BAR_EXHAUSTION_CHASE", "TREND_GE_20_BARS_FF"),
    "BO_PB_GAP_OPEN": ("GAPS_STAY_OPEN_NO_OVERLAP", "OPEN_GAP_TREND"),
    "OPEN_GAP_EXTENDED": ("OVEREXTENDED_OPEN_GAP", "GAP_REVERSAL"),
    "STAIRS_PATTERN": ("STAIRS_PB_EXCEEDS_BO_POINT", "BROAD_CHANNEL_90PCT_IN_TR"),
    "CHANNEL_OVERSHOOT_VACUUM": ("CHANNEL_BO_75PCT_FAIL_5BARS", "BROAD_CHANNEL_75PCT_EDGE_BO_FAIL"),
    "FIRST_MC_BREAK": ("PULLBACK_1_TO_3_BARS", "PRE_ENTRY_TRAP_CHECK"),
    "TR_MID_ZONE": ("TR_TOP_BOTTOM_ONE_THIRD", "TR_80PCT_BO_FAIL"),
    "TR_EXTREME_ZONE": ("NEAR_TR_EXTREME", "TR_TOP_BOTTOM_ONE_THIRD", "BLSHS_MODE"),
    "BREAKOUT_PULLBACK": ("BREAKOUT_PULLBACK_ENTRY", "BO_TEST_HOLD", "FIRST_PB_AFTER_BO"),
    "WEDGE_3PUSH": ("WEDGE_THREE_PUSHES", "THREE_PUSH_WEDGE", "REVERSAL_ATTEMPT"),
    "OPEN_GAP_MAGNET": ("GAPS_STAY_OPEN_NO_OVERLAP", "OPEN_GAP_TREND", "GAP_MAGNET"),
    "CLIMAX_BAR_DETECTED": ("LATE_TREND_BIG_BULL_CLIMAX", "LATE_20BAR_EXHAUSTION_CHASE", "EXHAUSTION_GAP_ALERT"),
    "FINAL_FLAG_RISK": ("TREND_GE_20_BARS_FF", "FINAL_FLAG_REVERSAL"),
}

# V3.1 Tier-3 Pattern Concept Association Graph (maps pattern family -> related PA concepts/tags)
PATTERN_CONCEPT_GRAPH: dict[str, tuple[str, ...]] = {
    "FAILED_BREAKOUT": ("TRADING_RANGE", "TR_80PCT_BO_FAIL", "EVAL_FOLLOW_THROUGH", "PRE_ENTRY_TRAP_CHECK", "BREAKOUT"),
    "TRADING_RANGE_FAILED_BO_BULL": ("TRADING_RANGE", "TR_80PCT_BO_FAIL", "EVAL_FOLLOW_THROUGH", "PRE_ENTRY_TRAP_CHECK"),
    "TRADING_RANGE_FAILED_BO_BEAR": ("TRADING_RANGE", "TR_80PCT_BO_FAIL", "EVAL_FOLLOW_THROUGH", "PRE_ENTRY_TRAP_CHECK"),
    "DOUBLE_TOP": ("DOUBLE_TOP", "MICRO_DOUBLE_TOP", "MTR", "SECOND_ENTRY", "LH_MTR"),
    "DOUBLE_BOTTOM": ("DOUBLE_BOTTOM", "MICRO_DOUBLE_BOTTOM", "MTR", "SECOND_ENTRY", "HL_MTR"),
    "MICRO_DOUBLE_TOP": ("DOUBLE_TOP", "MICRO_DOUBLE_TOP", "SECOND_ENTRY", "REVERSAL_ATTEMPT"),
    "MICRO_DOUBLE_BOTTOM": ("DOUBLE_BOTTOM", "MICRO_DOUBLE_BOTTOM", "SECOND_ENTRY", "REVERSAL_ATTEMPT"),
    "WEDGE_TOP": ("WEDGE_TOP", "WEDGE_3PUSH", "THREE_PUSH_WEDGE", "REVERSAL_ATTEMPT", "FINAL_FLAG_RISK"),
    "WEDGE_BOTTOM": ("WEDGE_BOTTOM", "WEDGE_3PUSH", "THREE_PUSH_WEDGE", "REVERSAL_ATTEMPT", "FINAL_FLAG_RISK"),
    "WEDGE_BULL_FLAG": ("WEDGE_BOTTOM", "WEDGE_3PUSH", "PULLBACK_IN_TREND", "SECOND_ENTRY"),
    "WEDGE_BEAR_FLAG": ("WEDGE_TOP", "WEDGE_3PUSH", "PULLBACK_IN_TREND", "SECOND_ENTRY"),
    "BREAKOUT_PULLBACK_BULL": ("BREAKOUT_PULLBACK", "GAPS_STAY_OPEN_NO_OVERLAP", "EVAL_FOLLOW_THROUGH", "PULLBACK_IN_TREND"),
    "BREAKOUT_PULLBACK_BEAR": ("BREAKOUT_PULLBACK", "GAPS_STAY_OPEN_NO_OVERLAP", "EVAL_FOLLOW_THROUGH", "PULLBACK_IN_TREND"),
    "SECOND_LEG_TRAP": ("PRE_ENTRY_TRAP_CHECK", "TR_80PCT_BO_FAIL", "LATE_20BAR_EXHAUSTION_CHASE", "EVAL_FOLLOW_THROUGH"),
    "FINAL_FLAG": ("TREND_GE_20_BARS_FF", "FINAL_FLAG_RISK", "LATE_TREND_BIG_BULL_CLIMAX"),
    "MAJOR_TREND_REVERSAL": ("MTR", "DOUBLE_TOP", "DOUBLE_BOTTOM", "FIRST_EMA_BREAK_EMA_GAP"),
    "TRENDLINE": ("CHANNEL", "BROAD_CHANNEL_75PCT_EDGE_BO_FAIL", "FIRST_MC_BREAK"),
    "OPENING_REVERSAL": ("OPENING", "OPEN_GAP_TREND", "OVEREXTENDED_OPEN_GAP", "GAP_REVERSAL"),
}

# Stage-2 dual-category keyword heuristics (HTF anchor bridge vs micro trigger)
STAGE2_ANCHOR_KEYWORDS = {
    "PB_50_PCT",
    "NEAR_50PCT_PB",
    "PULLBACK_IN_TREND",
    "CHANNEL",
    "EMA20",
    "OPENING",
    "GAP",
    "CARD-09-01",
    "CARD-22-07",
    "CARD-48-01",
}
STAGE2_TRIGGER_KEYWORDS = {
    "EVAL_SIGNAL_BAR",
    "EVAL_FOLLOW_THROUGH",
    "MICRO_COMBO_DETECTED",
    "BAR_COUNT",
    "CARD-08-01",
    "CARD-08-02",
    "CARD-09-02",
}


def format_source_pages(raw_pages: object) -> str:
    """Normalize manifest source_pages (e.g. [3, 4] or [94, 95] or 'p.3-4') into 'p.X-Y'."""
    if isinstance(raw_pages, str):
        s = raw_pages.strip()
        return s if s.startswith("p.") else f"p.{s}"
    if isinstance(raw_pages, (list, tuple)) and raw_pages:
        nums = sorted({int(x) for x in raw_pages})
        if len(nums) == 1:
            return f"p.{nums[0]}"
        # Contiguous span -> p.a-b, otherwise comma-separated ranges
        if nums[-1] - nums[0] + 1 == len(nums):
            return f"p.{nums[0]}-{nums[-1]}"
        return "p." + ",".join(str(n) for n in nums)
    return "p.?"


@dataclass(frozen=True)
class _CardMeta:
    card_id: str
    file: str
    chapter: str
    title: str
    source_pages: str
    role: CardRole
    applicable_stages: tuple[str, ...]
    trigger_cycles: tuple[str, ...]
    trigger_patterns: tuple[str, ...]
    trigger_flags: tuple[str, ...]
    pair_with_traps: tuple[str, ...]
    visual_cases: tuple[str, ...]


class KnowledgeRouter:
    """0-Token deterministic knowledge router over knowledge/manifest.yaml."""

    MAX_CARDS = 6
    HARD_CAP = 7
    MAX_EXPANDED_CARDS = 10
    MAX_VISUAL_CASES = 2
    MAX_VISUAL_PNGS = 3
    CHAR_WARN_BUDGET = 48_000

    def __init__(
        self,
        project_root: Path,
        manifest_rel: str = "knowledge/manifest.yaml",
        constitution_rel: str = "rules/al_brooks_core.md",
    ):
        self.project_root = Path(project_root)
        self.manifest_path = self.project_root / manifest_rel
        self.constitution_path = self.project_root / constitution_rel
        self._manifest_mtime_ns: int = -1
        self._cards_by_id: dict[str, _CardMeta] = {}
        self._card_markdown_cache: dict[str, str] = {}
        self._constitution_cache: str = ""
        self._ensure_loaded()

    def _ensure_loaded(self) -> None:
        if not self.manifest_path.exists():
            if self._cards_by_id:
                logger.error("ERR-F04-002 manifest missing, using cached manifest")
                return
            raise KnowledgeRouterError("ERR-F04-002", f"Manifest not found: {self.manifest_path}")

        mtime = self.manifest_path.stat().st_mtime_ns
        if mtime == self._manifest_mtime_ns and self._cards_by_id:
            return

        try:
            raw = yaml.safe_load(self.manifest_path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict) or not isinstance(raw.get("cards"), list):
                raise ValueError("Invalid manifest structure: missing 'cards' list")
            parsed: dict[str, _CardMeta] = {}
            for item in raw["cards"]:
                cid = str(item["card_id"]).strip()
                role_raw = str(item.get("role", "DISCRIMINATOR")).strip()
                role: CardRole = (
                    role_raw if role_raw in ("ENTRY_PLAYBOOK", "DISCRIMINATOR", "TRAP_WARNING") else "DISCRIMINATOR"
                )
                parsed[cid] = _CardMeta(
                    card_id=cid,
                    file=str(item["file"]),
                    chapter=str(item.get("chapter", "")),
                    title=str(item.get("title", cid)),
                    source_pages=format_source_pages(item.get("source_pages")),
                    role=role,
                    applicable_stages=tuple(str(s) for s in (item.get("applicable_stages") or [])),
                    trigger_cycles=tuple(str(c) for c in (item.get("trigger_cycles") or [])),
                    trigger_patterns=tuple(str(p).upper() for p in (item.get("trigger_patterns") or [])),
                    trigger_flags=tuple(str(f).upper() for f in (item.get("trigger_flags") or [])),
                    pair_with_traps=tuple(str(t) for t in (item.get("pair_with_traps") or [])),
                    visual_cases=tuple(str(v) for v in (item.get("visual_cases") or [])),
                )
            self._cards_by_id = parsed
            self._card_markdown_cache = {}
            self._manifest_mtime_ns = mtime
            if self.constitution_path.exists():
                self._constitution_cache = self.constitution_path.read_text(encoding="utf-8")
        except Exception as exc:
            if self._cards_by_id:
                logger.error("ERR-F04-002 manifest reload failed, keeping last valid cache: %s", exc)
                return
            raise KnowledgeRouterError("ERR-F04-002", f"Failed to parse manifest.yaml: {exc}") from exc

    @property
    def all_cards(self) -> dict[str, _CardMeta]:
        self._ensure_loaded()
        return self._cards_by_id

    def get_expected_pages(self, card_id: str) -> Optional[str]:
        self._ensure_loaded()
        meta = self._cards_by_id.get(card_id)
        return meta.source_pages if meta else None

    def _is_stage2_anchor(self, c: _CardMeta) -> bool:
        return (
            c.card_id in STAGE2_ANCHOR_KEYWORDS
            or bool(set(c.trigger_flags) & STAGE2_ANCHOR_KEYWORDS)
            or any(k in c.title.upper() for k in ("50%", "EMA", "通道", "回调", "开盘"))
        )

    def _is_stage2_trigger(self, c: _CardMeta) -> bool:
        return (
            c.card_id in STAGE2_TRIGGER_KEYWORDS
            or bool(set(c.trigger_flags) & STAGE2_TRIGGER_KEYWORDS)
            or any(k in c.title.upper() for k in ("信号", "反转", "数 K", "跟随", "FT", "H1", "H2"))
        )

    def _filter_by_mode(self, fp: ContextFingerprint) -> list[_CardMeta]:
        """F04-P02: Strict 3-mode admission filter."""
        out: list[_CardMeta] = []
        for c in self._cards_by_id.values():
            if fp.operating_mode == "POST_ENTRY_WATCH":
                is_watch = ("POST_ENTRY_WATCH" in c.applicable_stages) or any(
                    "INVALIDATION" in f or "EXIT" in f for f in c.trigger_flags
                )
                if not is_watch:
                    continue
                # Exclude pure opening entry playbooks unless explicitly tagged for POST_ENTRY_WATCH
                if c.role == "ENTRY_PLAYBOOK" and "POST_ENTRY_WATCH" not in c.applicable_stages:
                    continue
                out.append(c)
            elif fp.operating_mode == "STAGE1_HTF":
                if "STAGE1_HTF" in c.applicable_stages:
                    out.append(c)
            else:  # STAGE2_1H_DRILLDOWN
                if "STAGE2_1H_DRILLDOWN" in c.applicable_stages:
                    out.append(c)
        return out

    def _score_card(self, c: _CardMeta, fp: ContextFingerprint) -> tuple[int, list[str]]:
        """F04-P03: Exact 0-Token weighted relevance score."""
        p_in = {p.upper() for p in fp.candidate_patterns}
        f_raw = {f.upper() for f in fp.active_flags}
        f_in = set(f_raw)
        # Expand canonical alias flags between bpa_engine and manifest.yaml
        for flag in f_raw:
            aliases = FLAG_ALIAS_EXPANSIONS.get(flag)
            if aliases:
                f_in.update(aliases)
        if "TTR_LOW_SPACE" in f_raw:
            p_in.add("TIGHT_TRADING_RANGE")
        if "BARBWIRE" in f_raw:
            p_in.add("BARBWIRE_PAUSE")

        p_match = sorted(p_in & set(c.trigger_patterns))
        f_match = sorted(f_in & set(c.trigger_flags))
        effective_cycles = {fp.market_cycle}
        if "TTR_LOW_SPACE" in f_raw or "BARBWIRE" in f_raw:
            effective_cycles.add("TIGHT_TRADING_RANGE")
        m_in_hit = 1 if bool(effective_cycles & set(c.trigger_cycles)) else 0
        m_htf_hit = 1 if (fp.htf_market_cycle and fp.htf_market_cycle in c.trigger_cycles) else 0

        b_watch = 0
        if fp.operating_mode == "POST_ENTRY_WATCH" and fp.position_context is not None:
            if c.card_id in fp.position_context.origin_card_ids:
                b_watch = 1
            elif any(inv.upper() in f for inv in fp.position_context.triggered_inv_rules for f in c.trigger_flags):
                b_watch = 1
            elif fp.position_context.direction == "LONG" and any(
                k in c.title for k in ("多头", "多单", "头肩底", "双底", "失效", "逃生")
            ):
                b_watch = 1
            elif fp.position_context.direction == "SHORT" and any(
                k in c.title for k in ("空头", "空单", "头肩顶", "双顶", "失效", "逃生")
            ):
                b_watch = 1

        score = 3 * len(p_match) + 2 * len(f_match) + 2 * m_in_hit + 1 * m_htf_hit + 5 * b_watch
        reasons: list[str] = []
        if p_match:
            reasons.append(f"patterns={p_match}")
        if f_match:
            reasons.append(f"flags={f_match}")
        if m_in_hit:
            reasons.append(f"cycle={fp.market_cycle}")
        if m_htf_hit:
            reasons.append(f"htf_cycle={fp.htf_market_cycle}")
        if b_watch:
            reasons.append("watch_match=+5")
        return score, reasons

    def _infer_case_polarity(self, caption: str, card_role: CardRole) -> VisualPolarity:
        lower = caption.lower()
        if any(k in caption for k in ("对比", "正反", "真假", "区分")) or "vs" in lower:
            return "CONTRAST"
        if card_role == "TRAP_WARNING" or any(k in caption for k in ("陷阱", "反例", "失败", "禁", "误区")):
            return "NEGATIVE"
        return "POSITIVE"

    def _card_covers_pattern(self, card: _CardMeta, pattern_upper: str) -> bool:
        """Check whether a card directly or conceptually covers a requested pattern family."""
        tags = set(card.trigger_patterns) | set(card.trigger_flags)
        if pattern_upper in tags:
            return True
        related = PATTERN_CONCEPT_GRAPH.get(pattern_upper, ())
        if related and bool(tags & set(related)):
            return True
        return False

    def route(
        self,
        fp: ContextFingerprint,
        *,
        allow_zero_match: bool = True,
        allow_dynamic_expansion: bool = False,
        max_expanded_cards: int = 10,
    ) -> KnowledgeBundle:
        """Execute V3.1 Three-Tier deterministic knowledge routing (F04-P01..P07).

        - Tier 1: Resident Core Rules (`constitution_text`, never uses card quota)
        - Tier 2: Full-112 Dynamic Special Card Retrieval (default 5-7 cards; 0-match allowed when no patterns/flags)
        - Tier 3: Concept Association Graph Supplemental Retrieval & 4-state `coverage_status`
        """
        # F04-P01: Validate input & ensure manifest loaded
        if fp.operating_mode == "POST_ENTRY_WATCH" and fp.position_context is None:
            raise KnowledgeRouterError(
                "ERR-F04-001", "POST_ENTRY_WATCH mode requires non-null position_context"
            )
        self._ensure_loaded()

        # F04-P02: Mode admission filter
        pool = self._filter_by_mode(fp)
        role_order = (
            {"TRAP_WARNING": 0, "DISCRIMINATOR": 1, "ENTRY_PLAYBOOK": 2}
            if fp.operating_mode == "POST_ENTRY_WATCH"
            else {"ENTRY_PLAYBOOK": 0, "DISCRIMINATOR": 1, "TRAP_WARNING": 2}
        )

        # V3.1 R1/R7: Allow 0-card retrieval on featureless charts (no patterns & no flags)
        if (
            allow_zero_match
            and fp.operating_mode != "POST_ENTRY_WATCH"
            and not fp.candidate_patterns
            and not fp.active_flags
        ):
            key_str = f"{fp.operating_mode}|NO_MATCH|{fp.market_cycle}"
            bundle_id = hashlib.sha256(key_str.encode("utf-8")).hexdigest()[:16]
            return KnowledgeBundle(
                bundle_id=bundle_id,
                operating_mode=fp.operating_mode,
                constitution_text=self._constitution_cache,
                selected_cards=[],
                visual_cases=[],
                source_pages_index={},
                matched_cards=[],
                omitted_cards=[],
                coverage_status="NO_MATCH",
                retrieval_reason={"_zero_match": "no_candidate_patterns_or_active_flags"},
                concept_graph_expansions=[],
                routing_audit={
                    "pool_size": len(pool),
                    "fallback_used": False,
                    "zero_match": True,
                    "coverage_status": "NO_MATCH",
                    "trap_pairing_sources": [],
                    "trimmed_card_ids": [],
                    "missing_cards": [],
                    "missing_cases": [],
                    "total_text_chars": len(self._constitution_cache),
                    "protected_trap_ids": [],
                },
            )

        # F04-P03: Score & deterministically sort across full mode-admitted 112-card corpus
        scored: list[tuple[int, _CardMeta, list[str]]] = []
        for c in pool:
            sc, reasons = self._score_card(c, fp)
            scored.append((sc, c, reasons))
        scored.sort(key=lambda item: (-item[0], role_order[item[1].role], item[1].card_id))

        score_map = {c.card_id: (sc, reasons) for sc, c, reasons in scored}
        matched_ids: list[str] = [c.card_id for sc, c, _ in scored if sc > 0]
        fallback_used = False

        effective_max_expanded = min(max(self.HARD_CAP, int(max_expanded_cards)), self.MAX_EXPANDED_CARDS)
        initial_take = effective_max_expanded if allow_dynamic_expansion else self.MAX_CARDS

        if not scored or scored[0][0] == 0:
            fallback_used = True
            default_ids = CYCLE_DEFAULT_CARDS.get(fp.market_cycle, ["CARD-08-01", "CARD-08-04"])
            selected_metas: list[_CardMeta] = [
                self._cards_by_id[cid] for cid in default_ids if cid in self._cards_by_id
            ]
        else:
            # Start with top scored cards (default 6; expandable when allow_dynamic_expansion=True)
            if allow_dynamic_expansion:
                selected_metas = [c for sc, c, _ in scored[:initial_take] if sc > 0]
                if not selected_metas:
                    selected_metas = [c for _, c, _ in scored[: self.MAX_CARDS]]
            else:
                selected_metas = [c for _, c, _ in scored[: self.MAX_CARDS]]

        # Stage-2 dual-category requirement (at least 1 HTF anchor bridge + 1 micro trigger)
        stage2_protected_ids: set[str] = set()
        if fp.operating_mode == "STAGE2_1H_DRILLDOWN":
            anchor_hit = next((c for c in selected_metas if self._is_stage2_anchor(c)), None)
            if anchor_hit is None:
                anchor_hit = next((c for _, c, _ in scored if self._is_stage2_anchor(c)), None)
                if anchor_hit is not None:
                    selected_metas.append(anchor_hit)
            if anchor_hit is not None:
                stage2_protected_ids.add(anchor_hit.card_id)

            trigger_hit = next((c for c in selected_metas if self._is_stage2_trigger(c)), None)
            if trigger_hit is None:
                trigger_hit = next((c for _, c, _ in scored if self._is_stage2_trigger(c)), None)
                if trigger_hit is not None:
                    selected_metas.append(trigger_hit)
            if trigger_hit is not None:
                stage2_protected_ids.add(trigger_hit.card_id)

        # Deduplicate preserving order
        seen_ids: set[str] = set()
        dedup_metas: list[_CardMeta] = []
        for c in selected_metas:
            if c.card_id not in seen_ids:
                seen_ids.add(c.card_id)
                dedup_metas.append(c)
        selected_metas = dedup_metas

        # Tier-3: Pattern Concept Association Graph supplemental coverage retrieval
        concept_graph_expansions: list[str] = []
        tier3_protected_ids: set[str] = set()
        req_patterns = [p.upper() for p in fp.candidate_patterns]
        for pat in req_patterns:
            if any(self._card_covers_pattern(c, pat) for c in selected_metas):
                continue
            related_concepts = set(PATTERN_CONCEPT_GRAPH.get(pat, ())) | {pat}
            best_cand: Optional[_CardMeta] = None
            best_overlap = 0
            for _, cand, _ in scored:
                if cand.card_id in seen_ids:
                    continue
                cand_tags = set(cand.trigger_patterns) | set(cand.trigger_flags)
                overlap = len(cand_tags & related_concepts)
                if overlap > best_overlap:
                    best_overlap = overlap
                    best_cand = cand
            if best_cand is not None:
                selected_metas.append(best_cand)
                seen_ids.add(best_cand.card_id)
                tier3_protected_ids.add(best_cand.card_id)
                concept_graph_expansions.append(f"{pat}->{best_cand.card_id}")
                if best_cand.card_id not in matched_ids:
                    matched_ids.append(best_cand.card_id)
                if best_cand.card_id in score_map:
                    sc_old, rs_old = score_map[best_cand.card_id]
                    score_map[best_cand.card_id] = (sc_old, list(rs_old) + [f"tier3_concept:{pat}"])

        # F04-P04: Mandatory Anti-Confirmation-Bias Trap Pairing
        entry_cards = [c for c in selected_metas if c.role == "ENTRY_PLAYBOOK"]
        anti_cards = [c for c in selected_metas if c.role in ("TRAP_WARNING", "DISCRIMINATOR")]
        protected_trap_ids: set[str] = set()
        trap_pairing_sources: list[str] = []

        if entry_cards:
            required_anti = 1 if len(entry_cards) <= 2 else 2
            # Priority 1: pull from entry_cards' pair_with_traps
            if len(anti_cards) < required_anti:
                pair_candidates: list[_CardMeta] = []
                for ec in entry_cards:
                    for tid in ec.pair_with_traps:
                        meta = self._cards_by_id.get(tid)
                        if (
                            meta is not None
                            and meta.role in ("TRAP_WARNING", "DISCRIMINATOR")
                            and meta.card_id not in seen_ids
                        ):
                            pair_candidates.append(meta)
                pair_candidates.sort(
                    key=lambda m: (-score_map.get(m.card_id, (0, []))[0], m.card_id)
                )
                for tc in pair_candidates:
                    if len(anti_cards) >= required_anti:
                        break
                    if tc.card_id not in seen_ids:
                        selected_metas.append(tc)
                        seen_ids.add(tc.card_id)
                        anti_cards.append(tc)
                        trap_pairing_sources.append(f"pair_with_traps:{tc.card_id}")

            # Priority 2: static cycle fallback traps
            if len(anti_cards) < required_anti:
                for tid in CYCLE_FALLBACK_TRAPS.get(fp.market_cycle, ["CARD-08-04"]):
                    if len(anti_cards) >= required_anti:
                        break
                    meta = self._cards_by_id.get(tid)
                    if meta is not None and meta.card_id not in seen_ids:
                        selected_metas.append(meta)
                        seen_ids.add(meta.card_id)
                        anti_cards.append(meta)
                        trap_pairing_sources.append(f"cycle_fallback:{tc_id if (tc_id := meta.card_id) else ''}")

            # Final hard assertion (ERR-F04-004)
            if not anti_cards:
                raise KnowledgeRouterError(
                    "ERR-F04-004",
                    f"Anti-confirmation-bias violation: {len(entry_cards)} ENTRY_PLAYBOOK cards selected with 0 traps",
                )
            for tc in anti_cards[:required_anti]:
                protected_trap_ids.add(tc.card_id)

        # F04-P06: Context Budget Trim (NEVER drop protected traps, Stage-2 anchors, or Tier-3 bridges)
        if allow_dynamic_expansion:
            cap = effective_max_expanded
        else:
            cap = (
                self.HARD_CAP
                if (len(protected_trap_ids | stage2_protected_ids | tier3_protected_ids) >= 3)
                else self.MAX_CARDS
            )
        trimmed_ids: list[str] = []
        if len(selected_metas) > cap:
            protected_set = protected_trap_ids | stage2_protected_ids | tier3_protected_ids
            protected = [c for c in selected_metas if c.card_id in protected_set]
            trimmable = [c for c in selected_metas if c.card_id not in protected_set]
            trimmable.sort(
                key=lambda c: (-score_map.get(c.card_id, (0, []))[0], role_order[c.role], c.card_id)
            )
            allowed_trim = max(0, cap - len(protected))
            kept_trim = trimmable[:allowed_trim]
            trimmed_ids = [c.card_id for c in trimmable[allowed_trim:]]
            selected_metas = kept_trim + protected
            selected_metas.sort(
                key=lambda c: (-score_map.get(c.card_id, (0, []))[0], role_order[c.role], c.card_id)
            )

        # Load full Markdown from disk (ERR-F04-003 handles missing card files)
        loaded_cards: list[LoadedCard] = []
        missing_cards: list[str] = []
        for meta in selected_metas:
            card_path = self.project_root / meta.file
            if not card_path.exists():
                missing_cards.append(meta.card_id)
                logger.error("ERR-F04-003 Card file missing on disk: %s", card_path)
                continue
            sc, reasons = score_map.get(meta.card_id, (0, ["paired_or_fallback"]))
            loaded_cards.append(
                LoadedCard(
                    card_id=meta.card_id,
                    role=meta.role,
                    title=meta.title,
                    source_pages=meta.source_pages,
                    match_score=sc,
                    match_reasons=list(reasons),
                    is_protected_trap=meta.card_id in protected_trap_ids,
                    is_stage2_anchor=meta.card_id in stage2_protected_ids and self._is_stage2_anchor(meta),
                    is_stage2_trigger=meta.card_id in stage2_protected_ids and self._is_stage2_trigger(meta),
                    full_markdown=card_path.read_text(encoding="utf-8"),
                )
            )

        if not loaded_cards:
            raise KnowledgeRouterError("ERR-F04-003", "All selected card files missing on disk")
        if any(c.role == "ENTRY_PLAYBOOK" for c in loaded_cards) and not any(
            c.role in ("TRAP_WARNING", "DISCRIMINATOR") for c in loaded_cards
        ):
            raise KnowledgeRouterError(
                "ERR-F04-004", "Loaded cards contain ENTRY_PLAYBOOK with zero TRAP/DISCRIMINATOR after file load"
            )

        # Compute 4-state coverage_status + matched / omitted / retrieval_reason audit fields
        loaded_metas = [self._cards_by_id[c.card_id] for c in loaded_cards if c.card_id in self._cards_by_id]
        final_selected_ids = {c.card_id for c in loaded_cards}
        omitted_ids = [cid for cid in matched_ids if cid not in final_selected_ids]

        uncovered_patterns: list[str] = []
        for pat in req_patterns:
            if not any(self._card_covers_pattern(m, pat) for m in loaded_metas):
                uncovered_patterns.append(pat)

        if not fp.candidate_patterns and not fp.active_flags:
            coverage_status: CoverageStatus = "UNKNOWN"
        elif uncovered_patterns:
            coverage_status = "INSUFFICIENT"
        else:
            # Check if at least one card matched a pattern, flag, or watch bonus (not purely fallback)
            has_specific_hit = any(
                any(r.startswith(("patterns=", "flags=", "tier3_concept:", "watch_match")) for r in c.match_reasons)
                for c in loaded_cards
            )
            if has_specific_hit or not fallback_used:
                coverage_status = "SUFFICIENT"
            else:
                coverage_status = "INSUFFICIENT"

        retrieval_reason: dict[str, str] = {}
        for c in loaded_cards:
            tag = ",".join(c.match_reasons) if c.match_reasons else "paired_or_fallback"
            retrieval_reason[c.card_id] = f"selected:score={c.match_score};{tag}"
        for cid in omitted_ids[:15]:
            sc_om, _ = score_map.get(cid, (0, []))
            why = f"budget_cap_{cap}" if cid in trimmed_ids else f"ranked_below_top_{cap}"
            retrieval_reason[cid] = f"omitted:{why};score={sc_om}"

        # F04-P05: Visual Few-Shot selection (<= 2 groups, <= 3 PNGs)
        visual_cases: list[LoadedVisualCase] = []
        missing_cases: list[str] = []
        case_candidates: list[tuple[int, int, str, _CardMeta, Path, Path, str, VisualPolarity]] = []
        seen_case_ids: set[str] = set()

        for card in loaded_cards:
            meta = self._cards_by_id[card.card_id]
            for cid in meta.visual_cases:
                if cid in seen_case_ids:
                    continue
                seen_case_ids.add(cid)
                png_path = self.project_root / "knowledge" / "cases" / f"{cid}.png"
                md_path = self.project_root / "knowledge" / "cases" / f"{cid}.md"
                if not png_path.exists() or not md_path.exists():
                    missing_cases.append(cid)
                    continue
                caption = md_path.read_text(encoding="utf-8")
                pol = self._infer_case_polarity(caption, meta.role)
                # Priority: 0=CONTRAST, 1=protected trap NEGATIVE, 2=top ENTRY POSITIVE, 3=other
                if pol == "CONTRAST":
                    prio = 0
                elif card.is_protected_trap and pol == "NEGATIVE":
                    prio = 1
                elif card.role == "ENTRY_PLAYBOOK" and pol == "POSITIVE":
                    prio = 2
                else:
                    prio = 3
                case_candidates.append((prio, -card.match_score, cid, meta, png_path, md_path, caption, pol))

        case_candidates.sort(key=lambda x: (x[0], x[1], x[2]))

        # Select <= 2 cases (preferring 1 contrast or 1 trap + 1 entry)
        picked_cases: list[tuple] = []
        if case_candidates:
            picked_cases.append(case_candidates[0])
            if len(case_candidates) > 1 and len(picked_cases) < self.MAX_VISUAL_CASES:
                first_pol = case_candidates[0][7]
                complement = next((x for x in case_candidates[1:] if x[7] != first_pol), case_candidates[1])
                picked_cases.append(complement)

        for item in picked_cases[: self.MAX_VISUAL_CASES]:
            _, _, cid, meta, png_path, _, caption, pol = item
            visual_cases.append(
                LoadedVisualCase(
                    case_id=cid,
                    png_path=str(png_path),
                    caption_markdown=caption,
                    polarity=pol,
                    source_card_id=meta.card_id,
                )
            )

        # F04-P06 char budget audit
        total_chars = len(self._constitution_cache) + sum(len(c.full_markdown) for c in loaded_cards)
        if total_chars > self.CHAR_WARN_BUDGET:
            logger.warning("KnowledgeBundle text size %d exceeds %d chars", total_chars, self.CHAR_WARN_BUDGET)

        # F04-P07: Deterministic bundle_id + source_pages_index
        key_str = "|".join([fp.operating_mode] + [c.card_id for c in loaded_cards] + [v.case_id for v in visual_cases])
        bundle_id = hashlib.sha256(key_str.encode("utf-8")).hexdigest()[:16]
        source_pages_index = {c.card_id: c.source_pages for c in loaded_cards}

        return KnowledgeBundle(
            bundle_id=bundle_id,
            operating_mode=fp.operating_mode,
            constitution_text=self._constitution_cache,
            selected_cards=loaded_cards,
            visual_cases=visual_cases,
            source_pages_index=source_pages_index,
            matched_cards=matched_ids,
            omitted_cards=omitted_ids,
            coverage_status=coverage_status,
            retrieval_reason=retrieval_reason,
            concept_graph_expansions=concept_graph_expansions,
            routing_audit={
                "pool_size": len(pool),
                "fallback_used": fallback_used,
                "zero_match": False,
                "coverage_status": coverage_status,
                "uncovered_patterns": uncovered_patterns,
                "concept_graph_expansions": concept_graph_expansions,
                "matched_count": len(matched_ids),
                "omitted_count": len(omitted_ids),
                "trap_pairing_sources": trap_pairing_sources,
                "trimmed_card_ids": trimmed_ids,
                "missing_cards": missing_cards,
                "missing_cases": missing_cases,
                "total_text_chars": total_chars,
                "protected_trap_ids": sorted(protected_trap_ids),
            },
        )

    # ------------------------------------------------------------------
    # Full-Corpus 0-Token Retrieval across ALL 112 Lossless Cards
    # (Powers Friday-style concept Q&A, arbitrary screenshot analysis & /analyze)
    # ------------------------------------------------------------------
    _PA_SYNONYM_GROUPS: tuple[tuple[str, ...], ...] = (
        ("收盘价缺口", "close gap", "body gap", "跳空缺口", "缺口", "gap", "micro gap", "微缺口"),
        ("假突破", "fbo", "failed breakout", "突破失败", "套牢"),
        ("震荡区间", "交易区间", "tr", "trading range", "横盘", "箱体", "blshs"),
        ("突破模式", "bom", "breakout mode", "三角形", "收敛"),
        ("第二入场", "第二入场点", "二次入场", "2nd signal", "2nd entry", "h2", "l2", "高2", "低2"),
        ("第一入场", "h1", "l1", "高1", "低1", "高3", "低3", "h3", "l3", "数k", "数k线", "bar counting"),
        ("铁丝网", "barbwire", "重叠十字星"),
        ("抛售高潮", "sell climax", "卖出高潮", "恐慌抛售"),
        ("买入高潮", "buy climax", "高潮", "exhaustion", "衰竭"),
        ("最终旗形", "final flag", "ff", "末端旗形"),
        ("主要趋势反转", "mtr", "头肩顶", "头肩底", "head and shoulders", "hl mtr", "lh mtr"),
        ("双底", "db", "double bottom"),
        ("双顶", "dt", "double top"),
        ("楔形", "wedge", "三推", "抛物线楔形", "wedge bull flag", "wedge bear flag"),
        ("窄通道", "tight channel", "tight bull channel", "tight bear channel", "tbc"),
        ("宽通道", "broad channel", "broad bull channel", "broad bear channel"),
        ("测量移动", "measured move", "mm", "等距测量", "ab=cd"),
        ("内包线", "inside bar", "ib", "ii", "ioi", "iii"),
        ("外包线", "outside bar", "ob"),
        ("信号k", "signal bar", "反转k", "reversal bar", "跟随柱", "follow through", "ft"),
        ("回调", "pullback", "pb", "50%", "五成", "回撤", "spbbt", "突破买反向"),
        ("止损", "stop loss", "sl", "失效", "invalidation", "盈亏比", "仓位", "风险"),
        ("开盘", "open", "opening", "开盘反转", "开盘突破", "尾盘"),
        ("磁体", "magnet", "支撑", "阻力", "前高", "前低"),
        ("极速", "spike", "突破", "breakout", "bo"),
        ("永远在场", "always in", "ail", "ais", "市场周期", "market cycle"),
        ("十字星", "doji", "影线", "上下影线"),
        ("趋势线破位", "tlb", "trendline break", "均线", "ema20", "ema"),
        ("窄震荡区间", "ttr", "tight trading range"),
        ("三不原则", "80-20", "80%", "惯性", "背景大于信号"),
    )

    def _get_card_markdown(self, card_id: str) -> str:
        cached = self._card_markdown_cache.get(card_id)
        if cached is not None:
            return cached
        meta = self._cards_by_id.get(card_id)
        if meta is None:
            return ""
        card_path = self.project_root / meta.file
        if not card_path.exists():
            return ""
        text = card_path.read_text(encoding="utf-8")
        self._card_markdown_cache[card_id] = text
        return text

    def build_compact_catalog_text(self) -> str:
        """Return compact 1-line-per-card index of all 112 cards (~4.5 KB) for exact LLM card selection."""
        self._ensure_loaded()
        role_short = {
            "ENTRY_PLAYBOOK": "ENTRY",
            "DISCRIMINATOR": "DISC",
            "TRAP_WARNING": "TRAP",
        }
        lines: list[str] = []
        for cid in sorted(self._cards_by_id.keys()):
            m = self._cards_by_id[cid]
            lines.append(f"{m.card_id} [{role_short.get(m.role, m.role)}|{m.source_pages}] {m.title}")
        return "\n".join(lines)

    def load_cards_by_ids(
        self,
        card_ids: list[str],
        include_trap_pair: bool = True,
        max_cards: int = 6,
    ) -> list[LoadedCard]:
        """Load exact cards by ID with full Markdown, optionally auto-pairing anti-bias traps."""
        self._ensure_loaded()
        selected: list[_CardMeta] = []
        seen: set[str] = set()
        for raw_id in card_ids:
            cid = str(raw_id).strip().upper()
            meta = self._cards_by_id.get(cid)
            if meta is not None and cid not in seen:
                selected.append(meta)
                seen.add(cid)
            if len(selected) >= max_cards:
                break

        if include_trap_pair and any(c.role == "ENTRY_PLAYBOOK" for c in selected):
            has_anti = any(c.role in ("TRAP_WARNING", "DISCRIMINATOR") for c in selected)
            if not has_anti:
                for ec in list(selected):
                    if ec.role != "ENTRY_PLAYBOOK":
                        continue
                    for tid in ec.pair_with_traps:
                        tmeta = self._cards_by_id.get(tid)
                        if tmeta is not None and tmeta.card_id not in seen:
                            if len(selected) >= max_cards:
                                selected[-1] = tmeta
                            else:
                                selected.append(tmeta)
                            seen.add(tmeta.card_id)
                            has_anti = True
                            break
                    if has_anti:
                        break
                if not has_anti and "CARD-08-04" in self._cards_by_id and "CARD-08-04" not in seen:
                    tmeta = self._cards_by_id["CARD-08-04"]
                    if len(selected) >= max_cards:
                        selected[-1] = tmeta
                    else:
                        selected.append(tmeta)

        loaded: list[LoadedCard] = []
        for meta in selected:
            md = self._get_card_markdown(meta.card_id)
            if not md:
                continue
            loaded.append(
                LoadedCard(
                    card_id=meta.card_id,
                    role=meta.role,
                    title=meta.title,
                    source_pages=meta.source_pages,
                    match_score=10,
                    match_reasons=["direct_id_load"],
                    is_protected_trap=(meta.role == "TRAP_WARNING"),
                    full_markdown=md,
                )
            )
        return loaded

    def search_by_query(
        self,
        query: str,
        max_cards: int = 6,
        include_trap_pair: bool = True,
    ) -> list[LoadedCard]:
        """0-Token full-text bilingual retrieval over all 112 Al Brooks lossless cards."""
        self._ensure_loaded()
        q_raw = (query or "").strip()
        if not q_raw:
            return self.load_cards_by_ids(
                ["CARD-08-01", "CARD-08-04", "CARD-12-01", "CARD-13-01"],
                include_trap_pair=include_trap_pair,
                max_cards=max_cards,
            )

        q_low = q_raw.lower()
        # Expand matched bilingual PA synonym groups
        expanded_terms: set[str] = set()
        for group in self._PA_SYNONYM_GROUPS:
            if any(term in q_low for term in group):
                expanded_terms.update(group)

        # Extract ASCII tokens (e.g., EMA20, MTR, FBO, H2, 50%) & CJK runs / 2-3 grams
        ascii_tokens = {
            tok.lower()
            for tok in re.findall(r"[A-Za-z0-9][A-Za-z0-9_%.\-]{1,20}", q_raw)
            if len(tok) >= 2
        }
        cjk_runs = re.findall(r"[\u4e00-\u9fff]{2,}", q_raw)
        cjk_ngrams: set[str] = set()
        stop_cjk = {"什么", "怎么", "请问", "一下", "这个", "图中", "分析", "行情", "可以", "应该", "哪些", "如何", "还是", "或者", "没有", "为什么", "一下", "后续", "属于", "交易", "建议"}
        for run in cjk_runs:
            if len(run) <= 6 and run not in stop_cjk:
                cjk_ngrams.add(run)
            for n in (2, 3):
                for i in range(0, max(0, len(run) - n + 1)):
                    g = run[i : i + n]
                    if g not in stop_cjk:
                        cjk_ngrams.add(g)

        all_terms = expanded_terms | ascii_tokens | cjk_ngrams

        scored: list[tuple[float, _CardMeta, list[str]]] = []
        for meta in self._cards_by_id.values():
            title_low = meta.title.lower()
            chap_low = meta.chapter.lower()
            tags_low = " ".join(meta.trigger_patterns + meta.trigger_flags).lower()
            body_low = self._get_card_markdown(meta.card_id).lower()

            score = 0.0
            hits: list[str] = []

            # Direct card_id mention gets instant top priority
            if meta.card_id.lower() in q_low:
                score += 100.0
                hits.append(f"id:{meta.card_id}")

            for term in expanded_terms:
                if term in title_low:
                    score += 12.0
                    hits.append(f"title:{term}")
                elif term in chap_low or term in tags_low:
                    score += 7.0
                    hits.append(f"meta:{term}")
                elif term in body_low:
                    cnt = min(body_low.count(term), 5)
                    score += 2.0 + 0.6 * cnt

            for tok in ascii_tokens:
                if tok in expanded_terms:
                    continue
                if tok in title_low:
                    score += 9.0
                    hits.append(f"title:{tok}")
                elif tok in tags_low or tok in chap_low:
                    score += 5.0
                elif tok in body_low:
                    score += 1.5

            for g in cjk_ngrams:
                if g in expanded_terms:
                    continue
                w = 1.6 if len(g) >= 3 else 1.0
                if g in title_low:
                    score += 5.5 * w
                    hits.append(f"title:{g}")
                elif g in body_low:
                    score += 0.9 * w

            if score > 0:
                scored.append((score, meta, hits[:6]))

        scored.sort(key=lambda item: (-item[0], item[1].card_id))
        if not scored:
            return self.load_cards_by_ids(
                ["CARD-08-01", "CARD-08-04", "CARD-12-01", "CARD-13-01"],
                include_trap_pair=include_trap_pair,
                max_cards=max_cards,
            )

        top_metas = [m for _, m, _ in scored[:max_cards]]
        seen = {m.card_id for m in top_metas}

        if include_trap_pair and any(m.role == "ENTRY_PLAYBOOK" for m in top_metas):
            if not any(m.role in ("TRAP_WARNING", "DISCRIMINATOR") for m in top_metas):
                paired: Optional[_CardMeta] = None
                for ec in top_metas:
                    for tid in ec.pair_with_traps:
                        cand = self._cards_by_id.get(tid)
                        if cand is not None and cand.card_id not in seen:
                            paired = cand
                            break
                    if paired is not None:
                        break
                if paired is None:
                    paired = self._cards_by_id.get("CARD-08-04")
                if paired is not None and paired.card_id not in seen:
                    if len(top_metas) >= max_cards:
                        top_metas[-1] = paired
                    else:
                        top_metas.append(paired)

        score_lookup = {m.card_id: (int(round(sc)), reasons) for sc, m, reasons in scored}
        out: list[LoadedCard] = []
        for meta in top_metas:
            md = self._get_card_markdown(meta.card_id)
            if not md:
                continue
            sc_i, reasons = score_lookup.get(meta.card_id, (1, ["paired_trap"]))
            out.append(
                LoadedCard(
                    card_id=meta.card_id,
                    role=meta.role,
                    title=meta.title,
                    source_pages=meta.source_pages,
                    match_score=sc_i,
                    match_reasons=reasons,
                    is_protected_trap=(meta.role == "TRAP_WARNING"),
                    full_markdown=md,
                )
            )
        return out
