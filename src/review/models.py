"""Strong-typed Pydantic v2 contracts for F09 (TBL-12, TBL-13, Dual-Track MFE/MAE & Postmortem)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

InferredFillStatus = Literal[
    "PENDING",
    "INFERRED_FILLED",
    "INFERRED_MISSED_RUNAWAY",
    "INFERRED_FRONT_INVALIDATED",
    "INFERRED_EXPIRED",
]
UserFeedbackType = Literal["UNRESPONDED", "ENTERED", "SKIPPED", "FALSE_SIGNAL"]
LessonSourceType = Literal[
    "USER_FALSE_SIGNAL",
    "USER_FALSE_ALERT",
    "HIGH_MAE_MISS",
    "NEGATIVE_RULE_DRIFT",
]
AttributionLayer = Literal[
    "LAYER1_GEOMETRY",
    "KNOWLEDGE_ROUTER",
    "ATOMIC_CARD",
    "LAYER3_VALIDATOR",
    "MACRO_CHANNEL",
]
LessonStatus = Literal["PENDING_REVIEW", "APPROVED", "REJECTED", "IMPLEMENTED"]
ReviewPeriod = Literal["7D", "30D", "ALL"]


class ReadOnlyViolationError(PermissionError):
    """ERR-F09-004: Raised when offline replay detects or executes any write against production DB."""

    error_code = "ERR-F09-004"

    def __init__(self, message: str):
        super().__init__(f"[{self.error_code}] {message}")


class TrackableRecommendation(BaseModel):
    """Unified read model joining TBL-09 (`pa_recommendations`) with optional TBL-10 position info."""

    rec_id: int
    run_id: str
    symbol: str
    direction: Literal["LONG", "SHORT"]
    execution_timeframe: Literal["1D", "1H"] = "1H"
    setup_name: str = "Al Brooks Setup"
    entry_zone_low: float
    entry_zone_high: float
    entry_ref_price: float
    initial_invalidation_level: float
    magnet_target_1: float
    computed_net_rr: float = 2.0
    verdict: Literal["APPROVE_FULL", "APPROVE_REDUCED", "WAIT", "VETO"] = "APPROVE_FULL"
    suggested_size_factor: float = 1.0
    macro_alignment: Literal["ALIGNED", "NEUTRAL", "CONFLICT_MINOR", "CONFLICT_MAJOR"] = "NEUTRAL"
    is_shadow: bool = False
    cited_cards: list[dict[str, str]] = Field(default_factory=list)
    da_reasons: list[str] = Field(default_factory=list)
    user_feedback: UserFeedbackType = "UNRESPONDED"
    user_feedback_note: Optional[str] = None
    inferred_fill_status: InferredFillStatus = "PENDING"
    inferred_fill_time_utc: Optional[datetime] = None
    inferred_fill_price: Optional[float] = None
    missed_click_reminded: bool = False
    ext_meta: dict[str, Any] = Field(default_factory=dict)
    created_at_utc: datetime
    # Optional left-joined fields from TBL-10 (`tracked_positions`)
    position_id: Optional[int] = None
    actual_entry_price: Optional[float] = None

    @property
    def entry_order_type(self) -> Literal["MARKET", "STOP", "LIMIT"]:
        raw = str(self.ext_meta.get("entry_order_type", "LIMIT")).upper()
        if raw in ("MARKET", "STOP", "LIMIT"):
            return raw  # type: ignore[return-value]
        return "LIMIT"


class TrackAFillDecision(BaseModel):
    """Outcome of Track A objective 1H market-bar fill inference (F09-P01)."""

    rec_id: int
    new_status: InferredFillStatus
    inferred_fill_time_utc: Optional[datetime] = None
    inferred_fill_price: Optional[float] = None
    reason: str = ""


class MFEMAERecord(BaseModel):
    """Persistence model strictly matching TBL-12 (`mfe_mae_records`, DD-F09 §2.1)."""

    rec_id: int
    horizon_days: Literal[5, 10, 20]
    inferred_fill_status: InferredFillStatus
    user_feedback_snapshot: UserFeedbackType
    start_trade_date_et: date
    end_trade_date_et: date
    entry_ref_price: float
    risk_unit_price: float = Field(gt=0.0)
    mfe_price: float
    mae_price: float
    mfe_pct: float = Field(ge=0.0)
    mae_pct: float = Field(ge=0.0)
    mfe_r: float = Field(ge=0.0)
    mae_r: float = Field(ge=0.0)
    reached_2r_before_1r_loss: bool = False
    first_alert_id: Optional[int] = None
    alert_saved_r: Optional[float] = None
    computed_at_utc: datetime


class PostmortemLesson(BaseModel):
    """Persistence model strictly matching TBL-13 (`postmortem_lessons`, DD-F09 §2.2)."""

    lesson_id: Optional[int] = None
    period_label: str
    source_type: LessonSourceType
    related_rec_ids: list[int] = Field(default_factory=list)
    attribution_layer: AttributionLayer
    target_artifact: str
    diagnosis_zh: str = Field(max_length=300)
    proposed_action_zh: str
    status: LessonStatus = "PENDING_REVIEW"
    created_at_utc: datetime
    reviewed_at_utc: Optional[datetime] = None


class CardStatsRow(BaseModel):
    card_id: str
    sample_count: int
    median_mfe_r: float
    median_mae_r: float
    avg_mfe_r: float
    avg_mae_r: float
    reached_2r_rate: float
    negative_drift_warning: bool = False


class MacroGroupStatsRow(BaseModel):
    group_label: str  # ALIGNED / NEUTRAL / CONFLICT_MINOR / VETO_SHADOW
    sample_count: int
    median_mfe_r: float
    median_mae_r: float
    reached_2r_rate: float


class ChannelStatsRow(BaseModel):
    channel_alias: str
    linked_recs: int
    aligned_favorable_rate: float


class AlertQualityStats(BaseModel):
    total_alerts: int = 0
    false_alert_count: int = 0
    false_alert_rate: float = 0.0
    avg_alert_saved_r: float = 0.0
    saved_r_sample_count: int = 0


class WeeklyReviewReport(BaseModel):
    """Structured dual-track weekly/period postmortem report (F09-P04 .. F09-P07)."""

    report_id: str
    period: ReviewPeriod
    period_label: str
    generated_at_utc: datetime
    # Track A (objective market-inferred funnel — zero button dependency)
    total_recommendations: int = 0
    track_a_funnel: dict[str, int] = Field(default_factory=dict)
    missed_runaway_rate: float = 0.0
    # Track B (user behavior — strictly separating UNRESPONDED vs SKIPPED)
    track_b_counts: dict[str, int] = Field(default_factory=dict)
    track_a_median_mfe_r_10d: float = 0.0
    track_a_median_mae_r_10d: float = 0.0
    track_b_entered_median_mfe_r_10d: float = 0.0
    track_b_entered_median_mae_r_10d: float = 0.0
    # 4-Dimension tables
    card_stats: list[CardStatsRow] = Field(default_factory=list)
    macro_group_stats: list[MacroGroupStatsRow] = Field(default_factory=list)
    channel_stats: list[ChannelStatsRow] = Field(default_factory=list)
    alert_quality: AlertQualityStats = Field(default_factory=AlertQualityStats)
    # Generated lessons (PENDING_REVIEW)
    lessons: list[PostmortemLesson] = Field(default_factory=list)
    summary_md: str = ""
