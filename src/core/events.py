"""Strong-typed internal EventBus contracts (EV-001 .. EV-015, SPEC-000 §5)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, Optional
from uuid import uuid4

from pydantic import BaseModel, Field


HIGH_PRIORITY_EVENT_TYPES: frozenset[str] = frozenset(
    {
        "macro.high_impact",           # EV-003
        "user.action_feedback",        # EV-009
        "position.invalidation_alert", # EV-010
        "system.health_alert",         # EV-014
        "system.shutdown_requested",   # EV-015
    }
)


class BaseEvent(BaseModel):
    event_id: str = Field(default_factory=lambda: uuid4().hex)
    event_type: str
    occurred_at_utc: datetime
    correlation_id: Optional[str] = None


class RawTelegramMessageEvent(BaseEvent):
    """EV-001"""

    event_type: Literal["tg.raw_message"] = "tg.raw_message"
    channel_id: str
    channel_alias: str
    message_id: int
    text: str
    published_at_utc: datetime
    channel_weight: float = 1.0
    channel_asset_hints: list[str] = Field(default_factory=lambda: ["us_equity"])


class MacroStateUpdatedEvent(BaseEvent):
    """EV-002"""

    event_type: Literal["macro.state_updated"] = "macro.state_updated"
    board_scope: str = "us_equity"
    snapshot_version: int
    net_bias: str
    dominant_narrative: str


class HighImpactMacroEvent(BaseEvent):
    """EV-003"""

    event_type: Literal["macro.high_impact"] = "macro.high_impact"
    macro_event_id: int
    impact_score: Literal[4, 5]
    affected_symbols: list[str] = Field(default_factory=list)
    affected_sectors: list[str] = Field(default_factory=list)
    direction_by_asset: dict[str, str] = Field(default_factory=dict)
    summary_zh: str


class CandleClosedEvent(BaseEvent):
    """EV-004"""

    event_type: Literal["market.candle_closed"] = "market.candle_closed"
    symbol: str
    timeframe: Literal["1H", "1D", "1W"]
    bar_close_utc: datetime
    close_price: float
    is_rth_close: bool = True


class EarningsSyncedEvent(BaseEvent):
    """EV-005"""

    event_type: Literal["market.earnings_synced"] = "market.earnings_synced"
    symbol: str
    next_earnings_date_et: Optional[str] = None
    timing: Literal["BMO", "AMC", "TNS", "UNKNOWN"] = "UNKNOWN"
    days_to_earnings: Optional[int] = None


class ScanCandidateReadyEvent(BaseEvent):
    """EV-006"""

    event_type: Literal["scan.candidate_ready"] = "scan.candidate_ready"
    job_id: str
    run_id: str
    symbol: str
    trigger_stage: Literal["STAGE1_ONLY", "STAGE2_1H_DRILL"]
    drill_tf: Literal["1D", "1H"]
    bar_close_utc: datetime
    snapshot_path: str
    chart_paths: dict[str, str] = Field(default_factory=dict)


class PASetupFrozenEvent(BaseEvent):
    """EV-007"""

    event_type: Literal["pa.setup_frozen"] = "pa.setup_frozen"
    run_id: str
    symbol: str
    frozen_setup_json: dict[str, Any]
    frozen_pa_sha256: str
    computed_net_rr: float
    card_citations: list[dict[str, str]] = Field(default_factory=list)
    chart_paths: dict[str, str] = Field(default_factory=dict)
    friday_card_html: Optional[str] = None
    trigger_source: Optional[str] = None
    atr_1h: float = 0.0
    bar_close_utc: Optional[datetime] = None


class RecommendationFinalizedEvent(BaseEvent):
    """EV-008"""

    event_type: Literal["rec.finalized"] = "rec.finalized"
    rec_id: int
    run_id: str
    symbol: str
    verdict: Literal["APPROVE_FULL", "APPROVE_REDUCED", "WAIT", "VETO"]
    suggested_size_factor: float
    da_reasons: list[str] = Field(default_factory=list)
    chart_paths: dict[str, str] = Field(default_factory=dict)


class UserActionFeedbackEvent(BaseEvent):
    """EV-009"""

    event_type: Literal["user.action_feedback"] = "user.action_feedback"
    callback_query_id: str
    rec_id: Optional[int] = None
    position_id: Optional[int] = None
    alert_id: Optional[int] = None
    action: Literal[
        "ENTERED", "SKIPPED", "FALSE_SIGNAL", "CLOSED", "HOLD_WATCH", "FALSE_ALERT"
    ]
    custom_price: Optional[float] = None
    note: Optional[str] = None


class PositionInvalidationAlertEvent(BaseEvent):
    """EV-010"""

    event_type: Literal["position.invalidation_alert"] = "position.invalidation_alert"
    alert_id: int
    position_id: int
    symbol: str
    severity: Literal["YELLOW", "ORANGE", "RED"]
    inv_rule_id: str
    evidence_zh: str
    card_citations: list[dict[str, str]] = Field(default_factory=list)
    chart_path: Optional[str] = None


class PositionStateChangedEvent(BaseEvent):
    """EV-011"""

    event_type: Literal["position.state_changed"] = "position.state_changed"
    position_id: int
    old_status: str
    new_status: str
    current_major_swing: float


class ReviewReportReadyEvent(BaseEvent):
    """EV-012"""

    event_type: Literal["review.report_ready"] = "review.report_ready"
    report_id: str
    period: Literal["7D", "30D", "ALL"]
    summary_md: str
    lesson_count: int = 0
    proposal_ids: list[int] = Field(default_factory=list)


class ManualAnalyzeRequestEvent(BaseEvent):
    """EV-013"""

    event_type: Literal["user.manual_analyze"] = "user.manual_analyze"
    request_id: str
    symbol: str
    force_stage2: bool = False
    fresh_rerun: bool = False
    requested_by_chat_id: int


class SystemHealthAlertEvent(BaseEvent):
    """EV-014"""

    event_type: Literal["system.health_alert"] = "system.health_alert"
    alert_code: str
    service_name: str
    severity: Literal["WARN", "CRIT"]
    detail_zh: str


class ShutdownRequestedEvent(BaseEvent):
    """EV-015"""

    event_type: Literal["system.shutdown_requested"] = "system.shutdown_requested"
    reason: str
    grace_timeout_sec: int = 15
