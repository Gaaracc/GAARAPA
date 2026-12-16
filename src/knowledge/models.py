"""F04 Knowledge Router strong-typed data contracts (DD-F04 §2)."""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field

from src.schemas import MarketCycle

OperatingMode = Literal["STAGE1_HTF", "STAGE2_1H_DRILLDOWN", "POST_ENTRY_WATCH"]
CardRole = Literal["ENTRY_PLAYBOOK", "DISCRIMINATOR", "TRAP_WARNING"]
VisualPolarity = Literal["POSITIVE", "NEGATIVE", "CONTRAST"]
CoverageStatus = Literal["NO_MATCH", "SUFFICIENT", "INSUFFICIENT", "UNKNOWN"]


class KnowledgeRouterError(RuntimeError):
    """Structured F04 error carrying SPEC error codes (ERR-F04-001..005)."""

    def __init__(self, error_code: str, message: str):
        super().__init__(f"[{error_code}] {message}")
        self.error_code = error_code
        self.message = message


class PositionRouteContext(BaseModel):
    """Required position context when operating_mode == POST_ENTRY_WATCH."""

    direction: Literal["LONG", "SHORT"]
    origin_card_ids: list[str] = Field(default_factory=list)
    triggered_inv_rules: list[str] = Field(default_factory=list)


class ContextFingerprint(BaseModel):
    """Deterministic routing fingerprint produced from Layer-1 snapshot or F08 monitor."""

    operating_mode: OperatingMode
    market_cycle: MarketCycle
    htf_market_cycle: Optional[MarketCycle] = None
    candidate_patterns: list[str] = Field(default_factory=list)
    active_flags: list[str] = Field(default_factory=list)
    position_context: Optional[PositionRouteContext] = None


class LoadedCard(BaseModel):
    card_id: str
    role: CardRole
    title: str
    source_pages: str
    match_score: int
    match_reasons: list[str] = Field(default_factory=list)
    is_protected_trap: bool = False
    is_stage2_anchor: bool = False
    is_stage2_trigger: bool = False
    full_markdown: str


class LoadedVisualCase(BaseModel):
    case_id: str
    png_path: str
    caption_markdown: str
    polarity: VisualPolarity = "CONTRAST"
    source_card_id: str = ""


class KnowledgeBundle(BaseModel):
    bundle_id: str
    operating_mode: OperatingMode
    constitution_text: str
    selected_cards: list[LoadedCard] = Field(default_factory=list)
    visual_cases: list[LoadedVisualCase] = Field(default_factory=list)
    source_pages_index: dict[str, str] = Field(default_factory=dict)
    matched_cards: list[str] = Field(default_factory=list)
    omitted_cards: list[str] = Field(default_factory=list)
    coverage_status: CoverageStatus = "UNKNOWN"
    retrieval_reason: dict[str, str] = Field(default_factory=dict)
    concept_graph_expansions: list[str] = Field(default_factory=list)
    routing_audit: dict = Field(default_factory=dict)
