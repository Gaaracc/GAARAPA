"""Frozen V3.0 Layer 0 Data Standardization & `pa_annotation_v1` Zero-Price Protocol.

Enforces the architectural invariants from docs/PA_CHART_ANNOTATION_ARCHITECTURE_OPTIONS.md:
- Layer 0: Strict closed-bar B-N..B0 bar numbering + deterministic `closed_bar_data_hash`
- Zero-Price AI Protocol (`pa_annotation_v1`): AI outputs ONLY `type`, `bar_id`, `field`,
  `role`, discrete `grade` (`CLEAR`/`BORDERLINE`/`UNCERTAIN`), `evidence`, `counter_evidence`,
  and `context`. Any price, pixel, slope, or float confidence field is rejected (`extra="forbid"`).
- Allows empty proposal lists and `unknown_structure` (R7).
- Standardizes the 11 Appendix-A `ReasonCode` values and 3-state `PASS`/`REJECT`/`INCONCLUSIVE`
  verifier verdict contract (`drawable` is strictly gated on `CLEAR` + `PASS`).
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from enum import Enum
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SCHEMA_VERSION: Literal["pa_annotation_v1"] = "pa_annotation_v1"

SessionMode = Literal["RTH", "ETH"]
AnchorField = Literal["high", "low", "open", "close"]
EvidenceGrade = Literal["CLEAR", "BORDERLINE", "UNCERTAIN"]
VerifierStatus = Literal["PASS", "REJECT", "INCONCLUSIVE"]
ChartLayer = Literal["LAYER_1A", "LAYER_1B", "LAYER_2_VERIFIED"]

StructureType = Literal[
    # Class A: Clean geometry (first whitelist pilot)
    "micro_double_top",
    "micro_double_bottom",
    # Class B: Geometry + sequence / Layer 1A-1B linked
    "trendline",
    "trading_range_box",
    "gap_level",
    "failed_breakout",
    # Class C: Context-heavy (sequentially validated later)
    "second_leg_trap",
    "climax_bar",
    "give_up_bar",
    "flattening_trendlines",
    # Class D: Complex nested (deferred)
    "nested_pattern",
    # R7: Honest unknown fallback (never drawn)
    "unknown_structure",
]

# Whitelist tier registry for phased rollout & governance
STRUCTURE_CLASS_TIER: dict[str, Literal["A", "B", "C", "D", "UNKNOWN"]] = {
    "micro_double_top": "A",
    "micro_double_bottom": "A",
    "trendline": "B",
    "trading_range_box": "B",
    "gap_level": "B",
    "failed_breakout": "B",
    "second_leg_trap": "C",
    "climax_bar": "C",
    "give_up_bar": "C",
    "flattening_trendlines": "C",
    "nested_pattern": "D",
    "unknown_structure": "UNKNOWN",
}

BAR_ID_RE = re.compile(r"^(?:B0|B-[1-9]\d*)$")


class ReasonCode(str, Enum):
    """Standardized verifier & renderer audit reason codes (Appendix A)."""

    SCHEMA_INVALID = "SCHEMA_INVALID"
    BAR_ID_OUT_OF_WINDOW = "BAR_ID_OUT_OF_WINDOW"
    ANCHOR_FIELD_INVALID = "ANCHOR_FIELD_INVALID"
    ANCHOR_NOT_UNIQUE = "ANCHOR_NOT_UNIQUE"
    GEOMETRY_FAILED = "GEOMETRY_FAILED"
    SEQUENCE_FAILED = "SEQUENCE_FAILED"
    COUNTER_EVIDENCE_FATAL = "COUNTER_EVIDENCE_FATAL"
    INSUFFICIENT_CONTEXT = "INSUFFICIENT_CONTEXT"
    GRADE_NOT_CLEAR = "GRADE_NOT_CLEAR"
    DUPLICATE_OR_MERGED = "DUPLICATE_OR_MERGED"
    PRUNED_LOW_PRIORITY = "PRUNED_LOW_PRIORITY"


def parse_bar_offset(bar_id: str) -> int:
    """Convert canonical bar_id ('B0' -> 0, 'B-8' -> -8) to non-positive integer offset."""
    if not BAR_ID_RE.match(bar_id):
        raise ValueError(f"Invalid bar_id '{bar_id}': must be 'B0' or 'B-<positive_int>'")
    if bar_id == "B0":
        return 0
    return -int(bar_id[2:])


def format_bar_id(offset: int) -> str:
    """Convert non-positive integer offset (0 -> 'B0', -8 -> 'B-8') to canonical bar_id."""
    if offset > 0:
        raise ValueError(f"Future bar offset is forbidden: {offset}")
    return "B0" if offset == 0 else f"B{offset}"


# ---------------------------------------------------------------------------
# Layer 0: Standardized Closed-Bar Window & Deterministic Snapshot Hash
# ---------------------------------------------------------------------------


class BarRecord(BaseModel):
    """Single closed OHLC bar inside a Layer 0 standardized window."""

    model_config = ConfigDict(extra="forbid")

    bar_id: str
    bar_close_utc: datetime
    open: float
    high: float
    low: float
    close: float

    @field_validator("bar_id")
    @classmethod
    def _validate_bar_id(cls, v: str) -> str:
        parse_bar_offset(v)
        return v

    @model_validator(mode="after")
    def _validate_ohlc_integrity(self) -> "BarRecord":
        if self.high < max(self.open, self.close) - 1e-9:
            raise ValueError(f"{self.bar_id}: high ({self.high}) < max(open, close)")
        if self.low > min(self.open, self.close) + 1e-9:
            raise ValueError(f"{self.bar_id}: low ({self.low}) > min(open, close)")
        if self.high < self.low:
            raise ValueError(f"{self.bar_id}: high ({self.high}) < low ({self.low})")
        return self


def _normalize_price(price: float, tick_size: Optional[float]) -> float:
    if tick_size is not None and tick_size > 0:
        return round(round(float(price) / tick_size) * tick_size, 6)
    return round(float(price), 6)


def compute_closed_bar_data_hash(
    *,
    symbol: str,
    timeframe: str,
    session_mode: SessionMode,
    bars: list[BarRecord],
    data_source: str = "unknown",
    tick_size: Optional[float] = None,
    data_normalization_version: str = "v3.1",
) -> str:
    """Deterministic SHA-256 fingerprint of normalized closed OHLC window for cache & audit replay."""
    canonical = {
        "norm_ver": data_normalization_version,
        "data_source": data_source,
        "symbol": symbol.upper(),
        "timeframe": timeframe.upper(),
        "session_mode": session_mode,
        "tick_size": tick_size,
        "bars": [
            [
                b.bar_id,
                b.bar_close_utc.astimezone(timezone.utc).replace(microsecond=0).isoformat(),
                _normalize_price(b.open, tick_size),
                _normalize_price(b.high, tick_size),
                _normalize_price(b.low, tick_size),
                _normalize_price(b.close, tick_size),
            ]
            for b in bars
        ],
    }
    raw = json.dumps(canonical, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


class StandardizedBarWindow(BaseModel):
    """Layer 0 single source of truth for closed-bar coordinates, provenance & snapshot hash."""

    model_config = ConfigDict(extra="forbid")

    symbol: str = Field(min_length=1, max_length=16)
    timeframe: str = Field(min_length=1, max_length=8)
    session_mode: SessionMode = "RTH"
    timezone_name: str = "America/New_York"
    data_source: str = "yfinance"
    contract_symbol: str = ""
    roll_policy: str = "continuous_unadjusted_roll_warning"
    tick_size: Optional[float] = Field(default=None, gt=0.0)
    data_normalization_version: str = "v3.1"
    closed_bar_ts_utc: datetime
    atr_20: float = Field(gt=0.0)
    bars: list[BarRecord] = Field(min_length=1)
    closed_bar_data_hash: str = Field(min_length=16)

    @model_validator(mode="after")
    def _validate_contiguous_bar_ids(self) -> "StandardizedBarWindow":
        n = len(self.bars)
        for i, bar in enumerate(self.bars):
            expected_offset = i - (n - 1)
            expected_id = format_bar_id(expected_offset)
            if bar.bar_id != expected_id:
                raise ValueError(
                    f"Non-contiguous Layer-0 bar_id at pos {i}: expected '{expected_id}', got '{bar.bar_id}'"
                )
        last_ts = self.bars[-1].bar_close_utc.astimezone(timezone.utc)
        if last_ts != self.closed_bar_ts_utc.astimezone(timezone.utc):
            raise ValueError("closed_bar_ts_utc must match B0 bar_close_utc exactly")
        return self

    def get_bar(self, bar_id: str) -> Optional[BarRecord]:
        offset = parse_bar_offset(bar_id)
        idx = (len(self.bars) - 1) + offset
        if 0 <= idx < len(self.bars):
            return self.bars[idx]
        return None

    def to_ohlc_table_text(self, max_bars: int = 41) -> str:
        """Compact B-40..B0 OHLC numbered data table aligned 1-to-1 with chart X-axis."""
        sub = self.bars[-max_bars:]
        lines = [
            f"# {self.symbol} {self.timeframe} ({self.session_mode}, tz={self.timezone_name}, ATR20={self.atr_20:.4f})",
            "bar_id | close_utc | open | high | low | close",
        ]
        for b in sub:
            ts_str = b.bar_close_utc.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M")
            lines.append(
                f"{b.bar_id} | {ts_str} | {b.open:.4f} | {b.high:.4f} | {b.low:.4f} | {b.close:.4f}"
            )
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# Layer 2 (AI Pass-1): Strictly Zero-Price Proposal Contract (pa_annotation_v1)
# ---------------------------------------------------------------------------


class AnchorRef(BaseModel):
    """Bar-ID + OHLC field + semantic role reference. Price/pixel fields are FORBIDDEN."""

    model_config = ConfigDict(extra="forbid")

    bar_id: str = Field(description="Canonical relative bar ID inside window, e.g. 'B-8' or 'B0'")
    field: AnchorField = Field(description="OHLC attribute to read from ground-truth data")
    role: str = Field(min_length=1, max_length=32, description="Semantic anchor role, e.g. first_peak / touch_1")

    @field_validator("bar_id")
    @classmethod
    def _validate_bar_id(cls, v: str) -> str:
        parse_bar_offset(v)
        return v


class StructureProposal(BaseModel):
    """Single AI Pass-1 structure hypothesis (zero price fields, mandatory evidence & counter_evidence)."""

    model_config = ConfigDict(extra="forbid")

    type: StructureType
    anchors: list[AnchorRef] = Field(default_factory=list, max_length=6)
    grade: EvidenceGrade
    evidence: list[str] = Field(default_factory=list, max_length=5)
    counter_evidence: list[str] = Field(default_factory=list, max_length=5)
    context: str = Field(default="", max_length=240)

    @model_validator(mode="after")
    def _validate_unknown_structure_grade(self) -> "StructureProposal":
        if self.type == "unknown_structure" and self.grade == "CLEAR":
            raise ValueError("unknown_structure cannot have grade='CLEAR'; use 'UNCERTAIN' or 'BORDERLINE'")
        return self


class AnnotationProposalBatch(BaseModel):
    """Top-level `pa_annotation_v1` payload emitted by AI Pass-1 (empty list is explicitly valid)."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["pa_annotation_v1"] = SCHEMA_VERSION
    annotations: list[StructureProposal] = Field(default_factory=list, max_length=8)


# ---------------------------------------------------------------------------
# Layer 3 -> Layer 4: Verified Annotation & Audit Output Contract
# ---------------------------------------------------------------------------


class ResolvedAnchor(BaseModel):
    """Ground-truth OHLC anchor resolved & optionally snapped by Python verifier."""

    model_config = ConfigDict(extra="forbid")

    original_bar_id: str
    resolved_bar_id: str
    field: AnchorField
    role: str
    price: float
    snapped: bool = False
    snap_bar_delta: int = 0
    snap_price_delta_atr: float = 0.0


class VerifiedAnnotation(BaseModel):
    """Standardized output of Layer-3 Verifier consumed by Layer-4 Renderer & Audit."""

    model_config = ConfigDict(extra="forbid")

    type: StructureType
    layer: ChartLayer
    status: VerifierStatus
    drawable: bool
    grade: EvidenceGrade
    anchors: list[ResolvedAnchor] = Field(default_factory=list)
    evidence: list[str] = Field(default_factory=list)
    counter_evidence: list[str] = Field(default_factory=list)
    context: str = ""
    reason_codes: list[ReasonCode] = Field(default_factory=list)
    verifier_rules_version: str = Field(default="v3.0.0-frozen", max_length=32)
    source_labels: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _enforce_drawability_gate(self) -> "VerifiedAnnotation":
        if self.layer == "LAYER_2_VERIFIED" and self.drawable:
            if self.status != "PASS" or self.grade != "CLEAR":
                raise ValueError(
                    "LAYER_2_VERIFIED annotation can ONLY be drawable when status=='PASS' AND grade=='CLEAR'"
                )
            if self.type == "unknown_structure":
                raise ValueError("unknown_structure must NEVER be drawable")
        return self
