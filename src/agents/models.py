"""Strong-typed Pydantic contracts for F06 (DD-F06 §2.1 & §3.1)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, field_validator

from src.macro.models import MacroStateBoard, StoredMacroEvent, UpcomingRiskWindow
from src.schemas import MarketCycle

MacroAlignment = Literal["ALIGNED", "NEUTRAL", "CONFLICT_MINOR", "CONFLICT_MAJOR"]
FusionVerdict = Literal["APPROVE_FULL", "APPROVE_REDUCED", "WAIT", "VETO"]
VetoReasonCode = Literal["RISK_WINDOW", "MACRO_HARD_CONFLICT", "BENCHMARK_EXTREME"]
HeadwindFlag = Literal[
    "COUNTER_MARKET_HARD",
    "COUNTER_MARKET_SOFT",
    "SELF_BENCHMARK_EXEMPT",
    "ALIGNED_OR_NEUTRAL",
]

VERDICT_SIZE_MAP: dict[FusionVerdict, float] = {
    "APPROVE_FULL": 1.0,
    "APPROVE_REDUCED": 0.5,
    "WAIT": 0.0,
    "VETO": 0.0,
}


class BenchmarkMarketContext(BaseModel):
    """Daily SPY/QQQ market cycle & ^VIX regime snapshot for STK-NEV-003."""

    spy_1d_cycle: MarketCycle = "TRADING_RANGE"
    qqq_1d_cycle: MarketCycle = "TRADING_RANGE"
    vix_close: Optional[float] = None
    vix_sma20: Optional[float] = None


class MacroFusionContext(BaseModel):
    """Read-only macro context assembled by F06-P02 for Node-C review."""

    board: Optional[MacroStateBoard] = None
    macro_board_stale: bool = False
    macro_board_age_hours: Optional[float] = None
    active_events: list[StoredMacroEvent] = Field(default_factory=list)
    upcoming_windows: list[UpcomingRiskWindow] = Field(default_factory=list)
    benchmark: BenchmarkMarketContext = Field(default_factory=BenchmarkMarketContext)
    symbol_sector: str = "OTHER"
    atr_1h: float = 0.0


class RawMacroReviewProposal(BaseModel):
    """Unfiltered proposal from Node-C backend before F06-P07 deterministic code guards."""

    macro_alignment: MacroAlignment = "NEUTRAL"
    verdict: FusionVerdict = "WAIT"
    suggested_size_factor: float = 0.0
    macro_rationale_zh: str = Field(min_length=5, max_length=220)
    cited_macro_event_ids: list[int] = Field(default_factory=list)
    devils_advocate_reasons: list[str] = Field(default_factory=list)
    veto_reason_code: Optional[VetoReasonCode] = None


class MacroReviewOutput(BaseModel):
    """Validated final Node-C output contract (DD-F06 §2.1)."""

    macro_alignment: MacroAlignment
    verdict: FusionVerdict
    suggested_size_factor: float
    macro_rationale_zh: str = Field(min_length=10, max_length=220)
    cited_macro_event_ids: list[int] = Field(default_factory=list)
    devils_advocate_reasons: list[str] = Field(min_length=1, max_length=4)
    veto_reason_code: Optional[VetoReasonCode] = None

    @field_validator("suggested_size_factor")
    @classmethod
    def _validate_size_enum(cls, v: float) -> float:
        if v not in (0.0, 0.5, 1.0):
            raise ValueError(f"suggested_size_factor must be 1.0, 0.5, or 0.0, got {v}")
        return float(v)


class ActiveReferenceBand(BaseModel):
    """Reference entry band of an active position or recent 24h recommendation for F06-P08 IoU dedup."""

    source: Literal["POSITION", "RECOMMENDATION"]
    ref_id: int
    symbol: str
    direction: Literal["LONG", "SHORT"]
    zone_low: float
    zone_high: float


class RecommendationRecord(BaseModel):
    """Persistence contract for TBL-09 (pa_recommendations, DD-F06 §3.1)."""

    rec_id: Optional[int] = None
    run_id: str
    symbol: str
    direction: Literal["LONG", "SHORT"]
    execution_timeframe: Literal["1D", "1H"]
    setup_name: str
    entry_zone_low: float
    entry_zone_high: float
    entry_ref_price: float
    initial_invalidation_level: float
    magnet_target_1: float
    computed_net_rr: float
    verdict: FusionVerdict
    suggested_size_factor: float
    macro_alignment: MacroAlignment
    is_shadow: bool = False
    cited_cards: list[dict[str, str]] = Field(default_factory=list)
    da_reasons: list[str] = Field(default_factory=list)
    user_feedback: Literal["UNRESPONDED", "ENTERED", "SKIPPED", "FALSE_SIGNAL"] = "UNRESPONDED"
    inferred_fill_status: str = "PENDING"
    created_at_utc: datetime
    ext_meta: dict[str, Any] = Field(default_factory=dict)


class FusionResult(BaseModel):
    """End-to-end return value of F06 MacroFusionService."""

    run_id: str
    symbol: str
    verdict: FusionVerdict
    suggested_size_factor: float
    is_shadow: bool
    dedup_suppressed: bool = False
    overlap_iou: float = 0.0
    market_headwind_flag: HeadwindFlag
    macro_board_stale: bool = False
    rec_id: Optional[int] = None
    outbox_id: Optional[int] = None
    review: MacroReviewOutput
    recommendation: Optional[RecommendationRecord] = None
    warnings: list[str] = Field(default_factory=list)
