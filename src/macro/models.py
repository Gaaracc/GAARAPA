"""Strong-typed Pydantic contracts for F01 (DD-F01 §2.2)."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, field_validator

AssetClass = Literal["us_equity", "fx_gold", "crypto"]
SectorType = Literal[
    "TECH",
    "SEMIS",
    "FINANCE",
    "ENERGY",
    "HEALTHCARE",
    "CONSUMER",
    "INDUSTRIAL",
    "MACRO_RATES",
]
MacroEventType = Literal[
    "CENTRAL_BANK",
    "INFLATION_DATA",
    "LABOR_DATA",
    "RATES_YIELD",
    "GEOPOLITICS",
    "REGULATION_POLICY",
    "EARNINGS_GUIDANCE",
    "CAPITAL_FLOW",
    "RISK_EVENT",
    "OTHER",
]
AssetDirection = Literal["BULLISH", "BEARISH", "MIXED", "NEUTRAL"]
FilterStatus = Literal[
    "PASSED",
    "DROPPED_AD",
    "DROPPED_IRRELEVANT",
    "MERGED_DUP",
    "DROPPED_RATE_LIMIT",
    "DROPPED_INJECTION",
]
BoardNetBias = Literal["RISK_ON", "RISK_OFF", "NEUTRAL", "MIXED", "EVENT_PENDING"]

_SYMBOL_RE = re.compile(r"^[A-Z.\-^]{1,10}$")


class RawMessageRecord(BaseModel):
    """Persistence contract for TBL-02 (tg_raw_messages)."""

    id: Optional[int] = None
    channel_id: str
    channel_alias: str
    message_id: int
    published_at_utc: datetime
    raw_text: str
    normalized_text: str
    content_sha256: str
    simhash_64: int = 0  # Signed 64-bit integer safe for PostgreSQL BIGINT
    entity_sig: Optional[str] = None
    filter_status: FilterStatus
    merged_into_event_id: Optional[int] = None
    created_at_utc: datetime


class ExtractedMacroEvent(BaseModel):
    """Structured output contract from F01-P09 extraction (DD-F01 §2.2 A)."""

    is_market_relevant: bool
    asset_classes: list[AssetClass] = Field(default_factory=list)
    symbols: list[str] = Field(default_factory=list)
    sectors: list[SectorType] = Field(default_factory=list)
    event_type: MacroEventType = "OTHER"
    direction_by_asset: dict[str, AssetDirection] = Field(default_factory=dict)
    impact_score: int = Field(default=1, ge=1, le=5)
    ttl_hours: int = Field(default=6, ge=1, le=168)
    is_scheduled_warning: bool = False
    scheduled_time_utc: Optional[datetime] = None
    concise_summary_zh: str = Field(min_length=5, max_length=160)
    impact_logic_zh: str = Field(default="", max_length=260)
    extractor_model: str = Field(default="deterministic_rule", max_length=64)
    injection_suspected: bool = False

    @field_validator("symbols")
    @classmethod
    def _validate_symbols(cls, values: list[str]) -> list[str]:
        cleaned: list[str] = []
        seen: set[str] = set()
        for raw in values:
            sym = raw.strip().upper()
            if _SYMBOL_RE.match(sym) and sym not in seen:
                seen.add(sym)
                cleaned.append(sym)
        return cleaned


class StoredMacroEvent(BaseModel):
    """Persistence contract for TBL-03 (macro_events)."""

    id: Optional[int] = None
    first_raw_msg_id: int
    is_market_relevant: bool = False
    asset_classes: list[AssetClass] = Field(default_factory=list)
    symbols: list[str] = Field(default_factory=list)
    sectors: list[str] = Field(default_factory=list)
    event_type: MacroEventType = "OTHER"
    direction_by_asset: dict[str, AssetDirection] = Field(default_factory=dict)
    impact_score: int = Field(default=1, ge=1, le=5)
    corroboration_count: int = Field(default=1, ge=1)
    weighted_confidence: float = Field(default=1.0, ge=0.0, le=5.0)
    concise_summary_zh: str = Field(min_length=1, max_length=160)
    expires_at_utc: datetime
    is_expired: bool = False
    ext_meta: dict[str, Any] = Field(default_factory=dict)
    created_at_utc: datetime


class UpcomingRiskWindow(BaseModel):
    """Persistence contract for TBL-05 (upcoming_risk_windows)."""

    id: Optional[int] = None
    macro_event_id: Optional[int] = None
    event_name: str = Field(min_length=1, max_length=160)
    start_utc: datetime
    end_utc: datetime
    affected_assets: list[str] = Field(default_factory=lambda: ["us_equity"])
    severity: Literal["HIGH", "EXTREME"] = "HIGH"
    source: Literal["TELEGRAM", "CALENDAR"] = "TELEGRAM"
    created_at_utc: Optional[datetime] = None


class MacroStateBoard(BaseModel):
    """Snapshot contract for TBL-04 (macro_state_snapshots, DD-F01 §2.2 B)."""

    id: Optional[int] = None
    board_scope: AssetClass = "us_equity"
    snapshot_version: int = Field(default=1, ge=1)
    net_bias: BoardNetBias = "NEUTRAL"
    dominant_narrative: str = Field(max_length=280)
    key_drivers: list[dict[str, Any]] = Field(default_factory=list, max_length=5)
    sector_bias: dict[str, str] = Field(default_factory=dict)
    active_event_ids: list[int] = Field(default_factory=list)
    active_risk_windows: list[UpcomingRiskWindow] = Field(default_factory=list)
    last_high_impact_at: Optional[datetime] = None
    analysis_meta: dict[str, Any] = Field(default_factory=dict)
    updated_at_utc: datetime


class PrefilterDecision(BaseModel):
    """Result returned by the 0-Token 3-stage prefilter."""

    raw_record_id: Optional[int] = None
    filter_status: FilterStatus
    normalized_text: str
    content_sha256: str
    simhash_64: int
    entity_sig: Optional[str] = None
    merged_into_event_id: Optional[int] = None
    match_reason: Optional[str] = None
    elevated_event_id: Optional[int] = None  # Set if corroboration >= 4 upgraded impact 3 -> 4
    used_emergency_quota: bool = False
    latency_ms: float = 0.0
