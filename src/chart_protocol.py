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

    annotation_id: str = Field(default="", max_length=32)
    type: StructureType
    sub_classification: Optional[str] = Field(default=None, max_length=40)
    layer: ChartLayer
    status: VerifierStatus
    drawable: bool
    grade: EvidenceGrade
    anchors: list[ResolvedAnchor] = Field(default_factory=list)
    evidence: list[str] = Field(default_factory=list)
    counter_evidence: list[str] = Field(default_factory=list)
    context: str = ""
    reason_codes: list[ReasonCode] = Field(default_factory=list)
    verifier_rules_version: str = Field(default="v3.1.0-alpha1", max_length=32)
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


# ---------------------------------------------------------------------------
# V3.1 §5.2: Verified Structure Registry & Pass-2 Anti-Resurrection Gate
# ---------------------------------------------------------------------------


class ClaimedPatternRef(BaseModel):
    """Structured pattern reference that Pass-2 MUST emit when citing a verified structure."""

    model_config = ConfigDict(extra="forbid")

    annotation_id: str = Field(min_length=1, max_length=32)
    type: StructureType
    interpretation: str = Field(default="", max_length=200)


class RegistryCheckResult(BaseModel):
    """Result of validating Pass-2 claimed_patterns & prose against VerifiedStructureRegistry."""

    model_config = ConfigDict(extra="forbid")

    passed: bool
    violations: list[str] = Field(default_factory=list)
    resurrected_types: list[str] = Field(default_factory=list)
    valid_claimed_ids: list[str] = Field(default_factory=list)


# Whitelisted pattern prose keywords for anti-resurrection checks (checked only for enabled_types)
_PATTERN_PROSE_KEYWORDS: dict[str, tuple[str, ...]] = {
    "micro_double_top": ("微双顶", "微型双顶", "micro double top", "micro_double_top"),
    "micro_double_bottom": ("微双底", "微型双底", "micro double bottom", "micro_double_bottom"),
    "trendline": ("已验趋势线", "有效趋势线", "支撑趋势线", "阻力趋势线", "validated_trendline"),
}
_NEGATION_PREFIXES = ("无", "没有", "未见", "未形成", "不存在", "并非", "不是", "拒绝", "未通过", "未确认")


class VerifiedStructureRegistry(BaseModel):
    """Single-snapshot whitelist of verifier-PASS structures handed to Pass-2 (blocks resurrection)."""

    model_config = ConfigDict(extra="forbid")

    snapshot_hash: str = Field(min_length=8)
    verifier_rules_version: str = Field(default="v3.1.0-alpha1", max_length=32)
    enabled_types: tuple[str, ...] = ("micro_double_top", "micro_double_bottom", "trendline")
    entries: dict[str, VerifiedAnnotation] = Field(default_factory=dict)

    @property
    def allowed_structure_ids(self) -> list[str]:
        return sorted(self.entries.keys())

    @property
    def allowed_types(self) -> list[str]:
        return sorted({ann.type for ann in self.entries.values()})

    def registry_hash(self) -> str:
        payload = {
            "snapshot_hash": self.snapshot_hash,
            "verifier_rules_version": self.verifier_rules_version,
            "entries": [
                {
                    "id": aid,
                    "type": ann.type,
                    "sub": ann.sub_classification,
                    "anchors": [(a.resolved_bar_id, a.field, round(a.price, 6)) for a in ann.anchors],
                }
                for aid, ann in sorted(self.entries.items())
            ],
        }
        raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()[:24]

    def to_pass2_prompt_text(self) -> str:
        """Render ONLY verified PASS structures for Pass-2; rejected proposals are NEVER exposed."""
        if not self.entries:
            return (
                "[Verified Structure Registry: 空]\n"
                "- 本次没有任何主观形态通过 Python 几何验真；\n"
                "- 严禁在正文中声称图上存在微双顶、微双底或已验趋势线，claimed_patterns 必须输出空列表 []。"
            )
        lines = [
            f"[Verified Structure Registry | snapshot={self.snapshot_hash[:12]} | rules={self.verifier_rules_version}]",
            "以下为本次唯一通过独立 Python 几何验真的结构（引用时必须在 claimed_patterns 填入对应 annotation_id；严禁编造列表之外的任何形态）：",
        ]
        for aid, ann in sorted(self.entries.items()):
            anc_desc = ", ".join(
                f"{a.role}={a.resolved_bar_id}.{a.field}({a.price:.2f})" for a in ann.anchors
            )
            sub_tag = f" [{ann.sub_classification}]" if ann.sub_classification else ""
            lines.append(f"- {aid}: type={ann.type}{sub_tag} | anchors=[{anc_desc}]")
        return "\n".join(lines)

    def validate_claimed_patterns(
        self,
        claimed_patterns: list[ClaimedPatternRef],
        *,
        prose_text: str = "",
        expected_snapshot_hash: Optional[str] = None,
    ) -> RegistryCheckResult:
        """Enforce all 5 V3.1 §5.2 registry checks + prose anti-resurrection check."""
        violations: list[str] = []
        resurrected: list[str] = []
        valid_ids: list[str] = []

        # Check 2: snapshot ownership
        if expected_snapshot_hash is not None and expected_snapshot_hash != self.snapshot_hash:
            violations.append(
                f"REG-002: registry snapshot_hash ({self.snapshot_hash[:12]}) != current ({expected_snapshot_hash[:12]})"
            )

        for ref in claimed_patterns:
            ann = self.entries.get(ref.annotation_id)
            # Check 1: ID exists
            if ann is None:
                violations.append(f"REG-001: unknown or unverified annotation_id '{ref.annotation_id}' ({ref.type})")
                resurrected.append(ref.type)
                continue
            # Check 3: PASS status & drawable
            if ann.status != "PASS" or not ann.drawable:
                violations.append(f"REG-003: annotation '{ref.annotation_id}' is not PASS/drawable ({ann.status})")
                resurrected.append(ref.type)
                continue
            # Check 4: type consistency
            if ann.type != ref.type:
                violations.append(
                    f"REG-004: annotation '{ref.annotation_id}' type mismatch (claimed={ref.type}, actual={ann.type})"
                )
                resurrected.append(ref.type)
                continue
            # Check 5: still in enabled whitelist
            if ann.type not in self.enabled_types:
                violations.append(f"REG-005: annotation '{ref.annotation_id}' type '{ann.type}' not in enabled_types")
                resurrected.append(ref.type)
                continue
            valid_ids.append(ref.annotation_id)

        # Prose anti-resurrection check: if Pass-2 affirmatively claims an enabled pattern type
        # that is NOT present in the verified registry, flag it!
        if prose_text:
            low_text = prose_text.lower()
            allowed_type_set = set(self.allowed_types)
            for ptype in self.enabled_types:
                if ptype in allowed_type_set:
                    continue
                for kw in _PATTERN_PROSE_KEYWORDS.get(ptype, ()):
                    idx = low_text.find(kw.lower())
                    if idx == -1:
                        continue
                    prefix = prose_text[max(0, idx - 8) : idx]
                    if any(neg in prefix for neg in _NEGATION_PREFIXES):
                        continue
                    violations.append(
                        f"REG-PROSE: Pass-2 prose affirmatively claimed unverified whitelisted pattern '{ptype}' via '{kw}'"
                    )
                    resurrected.append(ptype)
                    break

        return RegistryCheckResult(
            passed=len(violations) == 0,
            violations=violations,
            resurrected_types=sorted(set(resurrected)),
            valid_claimed_ids=valid_ids,
        )
