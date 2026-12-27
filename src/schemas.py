"""Strong-typed Pydantic schemas for Al Brooks PA V2.2.1 (backward-compatible with POC-1)."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field, model_validator

MarketCycle = Literal[
    "SPIKE_BULL",
    "SPIKE_BEAR",
    "TIGHT_BULL_CHANNEL",
    "TIGHT_BEAR_CHANNEL",
    "BROAD_BULL_CHANNEL",
    "BROAD_BEAR_CHANNEL",
    "TRADING_RANGE",
]

AlwaysInBias = Literal["ALWAYS_IN_LONG", "ALWAYS_IN_SHORT", "NEUTRAL"]

GapClassification = Literal[
    "NONE",
    "TRAD_GAP_UP",
    "TRAD_GAP_DOWN",
    "BREAKAWAY",
    "MEASURING",
    "EXHAUSTION_RISK",
    "EXHAUSTION_CONFIRMED",
]

AnchorKind = Literal[
    "1D_CHANNEL_UPPER",
    "1D_CHANNEL_LOWER",
    "1D_EMA20",
    "1D_PB_50",
    "1D_PB_618",
    "1D_GAP_EDGE",
    "1D_MAJOR_HL",
    "1D_MAJOR_LH",
    "1D_TR_HIGH",
    "1D_TR_LOW",
    "1D_TR_MID",
    "1D_BO_POINT",
    "1D_MM_TARGET",
    "PREV_DAY_HIGH",
    "PREV_DAY_LOW",
    "PREV_DAY_OPEN",
    "PREV_DAY_CLOSE",
]


class AnchorLine(BaseModel):
    """A 1D structural price level projected onto the 1H drill-down chart."""

    kind: AnchorKind
    price: float
    label: str
    priority: int = Field(default=1, ge=1, le=2)


class BenchmarkContext(BaseModel):
    """US equity market benchmark context (SPY, QQQ, ^VIX)."""

    spy_cycle: MarketCycle = "TRADING_RANGE"
    qqq_cycle: MarketCycle = "TRADING_RANGE"
    vix_close: Optional[float] = None
    vix_20d_pct: Optional[float] = None


class HTFAnchors(BaseModel):
    """Stage-1 cross-timeframe anchors passed into Stage-2 1H drill-down & F05 validation."""

    symbol: str
    as_of_1d_close_utc: datetime
    htf_1w_cycle: MarketCycle
    htf_1d_cycle: MarketCycle
    always_in_1d: AlwaysInBias
    candidate_zone_types: list[str] = Field(default_factory=list)
    allowed_directions: list[Literal["LONG", "SHORT"]] = Field(default_factory=list)
    forbidden_directions: list[Literal["LONG", "SHORT"]] = Field(default_factory=list)
    anchor_lines: list[AnchorLine] = Field(default_factory=list)
    benchmark_context: BenchmarkContext = Field(default_factory=BenchmarkContext)
    days_to_earnings: Optional[int] = None


class SwingPoint(BaseModel):
    """A causally confirmed swing high or swing low (zero look-ahead)."""

    bar_idx: int = Field(description="0-based index inside the LTF analysis window")
    confirm_idx: int = Field(description="Bar index at which the swing was causally confirmed")
    kind: Literal["HIGH", "LOW"]
    price: float
    scale: Literal["MESO", "MACRO"]
    label: str = Field(description="Display label on chart, e.g. H1/L1 or M_H1")
    is_major: bool = Field(default=False, description="True if confirmed as Major HL / Major LH")


class ChannelFit(BaseModel):
    """Fitted price channel geometry across a sliding window."""

    window_bars: int
    start_idx: int
    end_idx: int
    slope_per_bar: float
    normalized_slope: float = Field(description="slope_per_bar / ATR")
    upper_start: float
    upper_end: float
    lower_start: float
    lower_end: float
    width_in_atr: float
    upper_touches: int
    lower_touches: int
    avg_overlap_ratio: float
    pullback_depth_ratio: float
    ema20_side_ratio: float = Field(description="Fraction of closes above EMA20 in [0, 1]")
    classification: MarketCycle
    channel_type_uncertain: bool = Field(
        default=False,
        description="CODE-12-01 binary safety default: uncertain Tight/Broad downgraded to TIGHT_CHANNEL",
    )
    cycle_boundary_uncertain: bool = Field(
        default=False,
        description="True when efficiency sits within ±20% boundary zone of TR/Channel cutoff",
    )


class MarketSegment(BaseModel):
    """A causally segmented regime slice within the active analysis window."""

    start_idx: int = Field(ge=0)
    end_idx: int = Field(ge=0)
    cycle: MarketCycle
    local_regime: Optional[str] = Field(default=None, max_length=36)
    label_zh: str = Field(max_length=24)
    nested_sub_legs: list[str] = Field(
        default_factory=list,
        description="Nested directional breakout sub-legs inside a broader segment (structure-within-structure)",
    )


class OpenGapAnchor(BaseModel):
    """Causal origin-anchored unfilled gap aligned with objective_facts OPEN/TOUCHED/FILLED states."""

    bar_idx: int = Field(ge=0)
    price: float
    edge_low: float
    edge_high: float
    direction: Literal["UP", "DOWN"]
    status: Literal["OPEN", "TOUCHED"] = "OPEN"
    gap_kind: Literal["TRAD_OPEN_GAP", "BREAKOUT_GAP", "WICK_GAP"] = "TRAD_OPEN_GAP"
    triggered_bar_idx: Optional[int] = Field(
        default=None,
        description="First causal bar (age >= 1) that touched/tested this Fresh gap zone",
    )


class StructuralLine(BaseModel):
    """A causal structural line anchored on real confirmed swings or breakout edges."""

    kind: Literal[
        "TRENDLINE",
        "CHANNEL_LINE",
        "WEDGE_UPPER",
        "WEDGE_LOWER",
        "BREAKOUT_LEVEL",
        "NECKLINE",
    ]
    start_idx: int = Field(ge=0)
    start_price: float
    end_idx: int = Field(ge=0)
    end_price: float
    label: str = Field(default="", max_length=32)


OverlayKind = Literal[
    "TRADING_RANGE",
    "CONTRACTING_TRIANGLE",
    "EXPANDING_TRIANGLE",
    "SWING_TRENDLINE",
    "CANDIDATE_TRENDLINE",
]


class StructuralOverlay(BaseModel):
    """An independent, nestable Al Brooks geometric structure (TR, Triangle, Single Swing Trendline, or Tentative Rails).

    Unlike 1-D exclusive `segments`, overlays can legitimately overlap/nest with channels or each other.
    Unconfirmed overlays (`confirmed=False`) render with dashed trendlines so traders see developing geometry
    without mistaking it for confirmed trend structure.
    """

    kind: OverlayKind
    start_idx: int = Field(ge=0)
    end_idx: int = Field(ge=0)
    upper_start_idx: Optional[int] = Field(
        default=None,
        description="Exact causal start bar of the upper trendline (prevents backward extrapolation past first high pivot)",
    )
    lower_start_idx: Optional[int] = Field(
        default=None,
        description="Exact causal start bar of the lower trendline (prevents backward extrapolation past first low pivot)",
    )
    upper_start: float
    upper_end: float
    lower_start: float
    lower_end: float
    rail_side: Literal["BOTH", "UPPER", "LOWER"] = Field(
        default="BOTH",
        description="BOTH for triangles/TR/channels; UPPER or LOWER for single-rail validated swing trendlines",
    )
    confirmed: bool = True
    label_zh: str = Field(max_length=32)
    upper_touches: int = 0
    lower_touches: int = 0
    breakout_bar_indices: list[int] = Field(
        default_factory=list,
        description="Isolated breakout / failed-breakout bars piercing outside core TR bounds",
    )


KeyLevelState = Literal["BROKEN", "REACTED", "TOUCHING", "APPROACHING", "IDLE"]
KeyLevelReactionDir = Literal["BULL_REACTION", "BEAR_REACTION", "NONE"]


class HorizontalKeyLevel(BaseModel):
    """Causal reaction-verified horizontal S/R or strict 3-step Breakout-Retest Polarity Flip Key Level (Stage 2 Spec)."""

    price: float
    origin_bar_idx: int = Field(ge=0, description="Earliest causal bar where this horizontal key level emerged")
    last_touch_bar_idx: int = Field(ge=0, description="Most recent causal test/reaction bar index")
    state: KeyLevelState = Field(default="IDLE", description="Mutually exclusive 5-state machine on B0")
    reaction_direction: KeyLevelReactionDir = Field(
        default="NONE",
        description="BULL_REACTION / BEAR_REACTION on B0 when state==REACTED; NONE otherwise",
    )
    with_trend: bool = Field(
        default=False,
        description="Objective alignment of reaction_direction with effective_market_cycle (Layer-1 metadata only)",
    )
    reaction_count: int = Field(
        default=0, ge=0, description="Causally confirmed historical >=R_min*ATR reactions"
    )
    reaction_strength_atr: float = Field(
        default=0.0, ge=0.0, description="Most recent confirmed reaction excursion in ATR (crispness)"
    )
    distance_atr: float = Field(default=0.0, ge=0.0, description="|B0.close - price| / ATR")
    flip_verified: bool = Field(
        default=False,
        description="True ONLY after strict 3-step S&R polarity flip: prior reaction -> close breakout -> opposite-side retest reaction",
    )
    break_bar_idx: Optional[int] = Field(
        default=None, description="Bar index of most recent effective close break (for chart truncation on BROKEN)"
    )
    # Backward-compatible summary fields synced with Stage 2 reaction metrics
    touch_count: int = Field(default=0, ge=0, description="Synced to reaction_count (confirmed reactions)")
    res_touches: int = Field(default=0, ge=0, description="Confirmed resistance rejections from below")
    sup_touches: int = Field(default=0, ge=0, description="Confirmed support bounces from above")
    is_sr_flip: bool = Field(default=False, description="Synced to flip_verified (strict 3-step polarity flip)")
    role: Literal["SR_FLIP", "RESISTANCE", "SUPPORT"] = "SR_FLIP"
    label_zh: str = Field(default="", max_length=40)


class CandidatePattern(BaseModel):
    """A geometric Al Brooks candidate pattern detected by Layer 1."""

    pattern_type: Literal[
        "BREAKOUT_BULL",
        "BREAKOUT_BEAR",
        "BREAKOUT_PULLBACK_BULL",
        "BREAKOUT_PULLBACK_BEAR",
        "DOUBLE_BOTTOM",
        "DOUBLE_TOP",
        "RANGE_BOTTOM_RETEST",
        "RANGE_TOP_RETEST",
        "WEDGE_BOTTOM",
        "WEDGE_TOP",
        "HEAD_AND_SHOULDERS_TOP",
        "HEAD_AND_SHOULDERS_BOTTOM",
        "MTR_BULL",
        "MTR_BEAR",
        "FINAL_FLAG_BULL",
        "FINAL_FLAG_BEAR",
        "CLIMAX_REVERSAL_BULL",
        "CLIMAX_REVERSAL_BEAR",
        "TRADING_RANGE_FAILED_BO_BULL",
        "TRADING_RANGE_FAILED_BO_BEAR",
    ]
    scale: Literal["MICRO", "MESO", "MACRO"]
    direction_hint: Literal["BULLISH", "BEARISH", "NEUTRAL"]
    lifecycle_status: Literal["CANDIDATE", "DEVELOPING", "CONFIRMED"] = "CANDIDATE"
    span_bars: int = Field(description="Total horizontal span of the pattern in bars")
    confidence_geom: float = Field(ge=0.0, le=1.0)
    key_points: list[tuple[int, float, str]] = Field(
        default_factory=list,
        description="List of (bar_idx, price, point_label) for chart overlay",
    )
    neckline_price: Optional[float] = None
    measured_move_target: Optional[float] = None
    description: str

    @model_validator(mode="after")
    def _enforce_unconfirmed_target_blanking(self) -> "CandidatePattern":
        """P0 invariant: non-CONFIRMED patterns NEVER expose neckline_price or measured_move_target."""
        if self.lifecycle_status != "CONFIRMED":
            self.neckline_price = None
            self.measured_move_target = None
        return self


class BarFeature(BaseModel):
    """Quantified bar-by-bar micro features matching B-k labels on the Micro chart."""

    bar_idx: int
    label: str = Field(description="B-15 .. B0, where B0 is the latest closed bar")
    open: float
    high: float
    low: float
    close: float
    body_ratio: float
    close_pos: float = Field(description="(close - low) / (high - low) in [0, 1]")
    rel_size_atr: float
    overlap_prev: float
    is_bull: bool
    is_doji: bool
    micro_tags: list[str] = Field(default_factory=list)
    bar_count_tag: Optional[str] = None  # H1 / H2 / H3 / L1 / L2 / L3


MM_BASIS_CONFIRMED_PATTERN = "CONFIRMED_PATTERN_MM"
MM_BASIS_CONFIRMED_PATTERN_FULL = "CONFIRMED_PATTERN_FULL_MM"
MM_BASIS_PRIOR_TR_BREAKOUT = "PRIOR_TR_BREAKOUT_MM"
MM_BASIS_GAP_BREAKOUT = "GAP_BREAKOUT_MM"

MeasuredMoveBasis = Literal[
    "CONFIRMED_PATTERN_MM",
    "CONFIRMED_PATTERN_FULL_MM",
    "PRIOR_TR_BREAKOUT_MM",
    "GAP_BREAKOUT_MM",
    "2x breakout body projection",
    "Trading range height upward projection",
    "Trading range height downward projection",
    "CODE-11-02 Measuring Gap midpoint projection",
    "CODE-15-03 3-bar bull give-up leg projection",
    "CODE-15-03 3-bar bear give-up leg projection",
]


class MeasuredMoveLevel(BaseModel):
    name: str
    direction: Literal["BULLISH", "BEARISH"]
    price: float
    basis: MeasuredMoveBasis
    base_price: Optional[float] = Field(
        default=None,
        description="0.0 anchor price of the Measured Move leg (base extreme)",
    )
    mid_price: Optional[float] = Field(
        default=None,
        description="0.5 midpoint / neckline / breakout-edge price of the Measured Move",
    )
    status: Literal["ACTIVE", "REACHED"] = Field(
        default="ACTIVE",
        description="ACTIVE=still ahead of current price and unreached since origin; REACHED=already achieved/surpassed",
    )
    origin_bar_idx: Optional[int] = Field(
        default=None,
        description="Causal breakout/origin bar index used for historical reach detection (age >= 1)",
    )
    triggered_bar_idx: Optional[int] = Field(
        default=None,
        description="First causal bar (after origin) that achieved/touched this measured move target",
    )


class BPAStructureSnapshot(BaseModel):
    """Complete deterministic Layer-1 output fed to Layer 2 (LLM) & Layer 3 (Validator)."""

    symbol: str
    htf_timeframe: str
    ltf_timeframe: str
    as_of_iso: str
    current_price: float
    atr_20_ltf: float
    atr_20_htf: float
    ema20_ltf: float
    ema20_htf: float
    htf_market_cycle: MarketCycle
    ltf_market_cycle: MarketCycle
    always_in: AlwaysInBias
    is_barbwire: bool
    is_mag_20_gap_bar: bool
    has_trendline_break: bool
    range_high: float
    range_low: float
    range_position_pct: float = Field(
        description="0.0=frozen range low, 1.0=frozen range high; unclipped (>1.0 or <0.0) during active TR breakout"
    )
    active_channel: ChannelFit
    macro_swings: list[SwingPoint] = Field(default_factory=list)
    meso_swings: list[SwingPoint] = Field(default_factory=list)
    candidate_patterns: list[CandidatePattern] = Field(default_factory=list)
    measured_moves: list[MeasuredMoveLevel] = Field(default_factory=list)
    latest_bar_count: Optional[str] = None
    recent_bars: list[BarFeature] = Field(default_factory=list)
    spread_estimate: float = 0.0
    commission_bps: float = 4.0

    # --- V2.2.1 P0 Compiled CODE-* Deterministic Fields (all backward-compatible defaults) ---
    trend_bars_count: int = 0
    pullback_bars_count: int = 0
    is_endless_pullback: bool = False
    is_ttr_low_space: bool = False
    is_micro_channel: bool = False
    is_stairs_pattern: bool = False
    has_continuous_open_gaps: bool = False
    gap_classification: GapClassification = "NONE"
    pb_depth_ratio: float = 0.0
    pb_50_price: Optional[float] = None
    pb_618_price: Optional[float] = None
    major_hl_price: Optional[float] = None
    major_lh_price: Optional[float] = None
    open_gap_edges: list[float] = Field(default_factory=list)
    buying_pressure_score: float = 0.0
    selling_pressure_score: float = 0.0
    tlb_bars_since: int = 0
    days_to_earnings: Optional[int] = None
    is_etf: bool = False
    fbo_consecutive_losses: int = 0
    opening_bar_index: Optional[int] = None
    active_flags: list[str] = Field(default_factory=list)
    htf_anchors: Optional[HTFAnchors] = None

    # --- V2.3 / V3.1 Causal Structure Origin & Rendering Fields ---
    major_hl_bar_idx: Optional[int] = None
    major_lh_bar_idx: Optional[int] = None
    open_gap_anchors: list[OpenGapAnchor] = Field(default_factory=list)
    tr_start_idx: Optional[int] = None
    core_tr_high: Optional[float] = None
    core_tr_low: Optional[float] = None
    tr_breakout_state: Literal["INSIDE", "TEST", "BO_ATTEMPT", "BREAKOUT_CONFIRMED"] = "INSIDE"
    tr_breakout_direction: Literal["NONE", "UP", "DOWN"] = "NONE"
    has_valid_tr_range: bool = Field(
        default=True,
        description="True ONLY when range_low/range_high/range_position_pct represent an active, reclaimed, or causally frozen TR; False in mature trends after freeze expiry (TR-position rules skip; channel chase uses CODE-46-02)",
    )
    prior_tr_high: Optional[float] = None
    prior_tr_low: Optional[float] = None
    prior_tr_start_idx: Optional[int] = None
    prior_tr_end_idx: Optional[int] = None
    cycle_segment_consistent: bool = True
    cycle_uncertain: bool = False
    atr_warmup: bool = False
    segments: list[MarketSegment] = Field(default_factory=list)
    structural_lines: list[StructuralLine] = Field(default_factory=list)
    structural_overlays: list[StructuralOverlay] = Field(
        default_factory=list,
        description="Independent nestable overlays (Core TR, Contracting/Expanding Triangles, Single Swing Trendlines, Candidate Rails)",
    )
    horizontal_key_levels: list[HorizontalKeyLevel] = Field(
        default_factory=list,
        description="Deterministic causal multi-touch horizontal S/R & breakout-point polarity-flip Key Levels (<= 2)",
    )
    climax_bars: list[int] = Field(default_factory=list)
    ttr_box: Optional[tuple[int, int, float, float]] = None
    mag20_span: Optional[tuple[int, int]] = None

    @property
    def effective_market_cycle(self) -> str:
        """Single source of truth for downstream consumers: returns 'UNCERTAIN' whenever cycle_uncertain=True."""
        return "UNCERTAIN" if self.cycle_uncertain else self.ltf_market_cycle

    @property
    def active_measured_moves(self) -> list[MeasuredMoveLevel]:
        """Return only unreached (ACTIVE) measured move targets."""
        return [m for m in self.measured_moves if m.status == "ACTIVE"]

    def to_compact_prompt_dict(self) -> dict:
        """Compact JSON view for Layer-2 prompt to save attention budget (pure PA, zero macro/TG).

        P0 invariant: NEVER exposes CANDIDATE or DEVELOPING patterns, nor uncalibrated
        confidence_geom scores, nor already-reached stale measured moves as active targets.
        """
        if self.has_valid_tr_range:
            range_ctx: dict = {
                "has_valid_tr_range": True,
                "range_low": round(self.range_low, 6),
                "range_high": round(self.range_high, 6),
                "range_position_pct": round(self.range_position_pct, 3),
            }
            if self.tr_breakout_state != "INSIDE":
                range_ctx["tr_breakout_state"] = self.tr_breakout_state
                range_ctx["tr_breakout_direction"] = self.tr_breakout_direction
        else:
            range_ctx = {"has_valid_tr_range": False}
        if self.prior_tr_high is not None and self.prior_tr_low is not None:
            range_ctx["prior_tr_high"] = round(self.prior_tr_high, 6)
            range_ctx["prior_tr_low"] = round(self.prior_tr_low, 6)

        confirmed_only = [
            {
                "type": p.pattern_type,
                "lifecycle": p.lifecycle_status,
                "scale": p.scale,
                "direction": p.direction_hint,
                "span_bars": p.span_bars,
                "neckline": round(p.neckline_price, 6) if p.neckline_price is not None else None,
                "measured_move": round(p.measured_move_target, 6) if p.measured_move_target is not None else None,
                "description": p.description,
            }
            for p in self.candidate_patterns
            if p.lifecycle_status == "CONFIRMED"
        ]

        payload: dict = {
            "symbol": self.symbol,
            "timeframes": {"htf": self.htf_timeframe, "ltf": self.ltf_timeframe},
            "as_of": self.as_of_iso,
            "current_price": round(self.current_price, 6),
            "atr_20_ltf": round(self.atr_20_ltf, 6),
            "ema20_ltf": round(self.ema20_ltf, 6),
            "ema20_htf": round(self.ema20_htf, 6),
            "htf_market_cycle": self.htf_market_cycle,
            "ltf_market_cycle": self.effective_market_cycle,
            "ltf_market_cycle_raw": self.ltf_market_cycle,
            "always_in": self.always_in,
            "flags": {
                "is_barbwire": self.is_barbwire,
                "is_ttr_low_space": self.is_ttr_low_space,
                "is_mag_20_gap_bar": self.is_mag_20_gap_bar,
                "has_trendline_break": self.has_trendline_break,
                "tlb_bars_since": self.tlb_bars_since,
                "is_endless_pullback": self.is_endless_pullback,
                "is_micro_channel": self.is_micro_channel,
                "is_stairs_pattern": self.is_stairs_pattern,
                "has_continuous_open_gaps": self.has_continuous_open_gaps,
                "gap_classification": self.gap_classification,
                "channel_type_uncertain": self.active_channel.channel_type_uncertain,
                "cycle_uncertain": self.cycle_uncertain,
                "atr_warmup": self.atr_warmup,
            },
            "active_flags": self.active_flags,
            "trend_and_pullback": {
                "trend_bars_count": self.trend_bars_count,
                "pullback_bars_count": self.pullback_bars_count,
                "pb_depth_ratio": round(self.pb_depth_ratio, 3),
                "pb_50_price": round(self.pb_50_price, 4) if self.pb_50_price is not None else None,
                "pb_618_price": round(self.pb_618_price, 4) if self.pb_618_price is not None else None,
                "major_hl_price": round(self.major_hl_price, 4) if self.major_hl_price is not None else None,
                "major_lh_price": round(self.major_lh_price, 4) if self.major_lh_price is not None else None,
                "buying_pressure_score": round(self.buying_pressure_score, 2),
                "selling_pressure_score": round(self.selling_pressure_score, 2),
            },
            "range_context": range_ctx,
            "channel_summary": {
                "window_bars": self.active_channel.window_bars,
                "classification": self.effective_market_cycle,
                "normalized_slope": round(self.active_channel.normalized_slope, 4),
                "width_in_atr": round(self.active_channel.width_in_atr, 2),
                "upper_end": round(self.active_channel.upper_end, 6),
                "lower_end": round(self.active_channel.lower_end, 6),
                "avg_overlap_ratio": round(self.active_channel.avg_overlap_ratio, 3),
                "pullback_depth_ratio": round(self.active_channel.pullback_depth_ratio, 3),
            },
            "latest_bar_count": self.latest_bar_count,
            "confirmed_patterns": confirmed_only,
            "measured_moves": [
                m.model_dump(exclude={"base_price", "mid_price"}) for m in self.active_measured_moves[:4]
            ],
            # NOTE: Legacy touch-count `horizontal_key_levels` are excluded from AI input until the Stage 2/3
            # reaction state machine passes both Random-Walk and 1R/2R Out-of-Sample backtest gates.
            "recent_bars": [
                {
                    "label": b.label,
                    "o": round(b.open, 6),
                    "h": round(b.high, 6),
                    "l": round(b.low, 6),
                    "c": round(b.close, 6),
                    "body_pct": round(b.body_ratio, 2),
                    "close_pos": round(b.close_pos, 2),
                    "rel_atr": round(b.rel_size_atr, 2),
                    "tags": b.micro_tags,
                    "count": b.bar_count_tag,
                }
                for b in self.recent_bars[-12:]
            ],
        }
        if self.segments:
            payload["market_segments"] = [
                {
                    "start_idx": s.start_idx,
                    "end_idx": s.end_idx,
                    "cycle": s.cycle,
                    "local_regime": s.local_regime,
                    "label_zh": s.label_zh,
                }
                for s in self.segments
            ]
        # NOTE: `structural_overlays` (unconfirmed triangles / candidate trendlines / nested TRs) are strictly
        # render & audit layers and MUST NOT enter `to_compact_prompt_dict()` (prevents unverified patterns leaking to AI).
        if self.open_gap_edges:
            payload["open_gap_edges"] = [round(g, 4) for g in self.open_gap_edges[-4:]]
        if self.climax_bars:
            payload["climax_bars"] = list(self.climax_bars[-4:])
        if self.ttr_box is not None:
            payload["ttr_box"] = {
                "start_idx": self.ttr_box[0],
                "end_idx": self.ttr_box[1],
                "low": round(self.ttr_box[2], 4),
                "high": round(self.ttr_box[3], 4),
            }
        if self.mag20_span is not None:
            payload["mag20_span"] = {"start_idx": self.mag20_span[0], "end_idx": self.mag20_span[1]}
        if self.days_to_earnings is not None:
            payload["days_to_earnings"] = self.days_to_earnings
        if self.opening_bar_index is not None:
            payload["opening_bar_index"] = self.opening_bar_index
        if self.htf_anchors is not None:
            payload["htf_anchors"] = {
                "htf_1w_cycle": self.htf_anchors.htf_1w_cycle,
                "htf_1d_cycle": self.htf_anchors.htf_1d_cycle,
                "always_in_1d": self.htf_anchors.always_in_1d,
                "candidate_zone_types": self.htf_anchors.candidate_zone_types,
                "allowed_directions": self.htf_anchors.allowed_directions,
                "forbidden_directions": self.htf_anchors.forbidden_directions,
                "anchor_lines": [a.model_dump() for a in self.htf_anchors.anchor_lines],
                "benchmark_context": self.htf_anchors.benchmark_context.model_dump(),
            }
        return payload


class CardCitation(BaseModel):
    """Traceable Al Brooks knowledge card + original PDF page citation."""

    card_id: str
    source_pages: str


class PurePASetup(BaseModel):
    """Structured Layer-2 output from the Al Brooks Multimodal Analyst (POC-1 + V2.2 extended)."""

    has_valid_setup: bool = Field(
        description="True ONLY if a clean, high-probability Al Brooks setup exists with zero NEVER violations."
    )
    market_cycle_assessment: MarketCycle = Field(
        description="Your visual + contextual Al Brooks market cycle assessment on LTF."
    )
    always_in_assessment: AlwaysInBias
    direction: Literal["LONG", "SHORT", "NONE"]
    trade_style: Literal["SWING", "SCALP", "NONE"] = "SWING"
    setup_name: str = Field(description="Specific Al Brooks setup name or NONE")
    signal_bar_label: Optional[str] = Field(
        default=None, description="Signal bar label on Micro chart, e.g. B0 or B-1"
    )
    entry_type: Literal["STOP", "LIMIT", "MARKET", "NONE"] = "NONE"
    entry_price: Optional[float] = None
    stop_loss: Optional[float] = None
    take_profit_1: Optional[float] = None
    take_profit_2: Optional[float] = None
    invalidation_condition: str = Field(
        description="Exact price or bar-close invalidation condition; write 'N/A' if no setup."
    )
    matched_rule_ids: list[str] = Field(
        default_factory=list,
        description="Exact rule IDs from rules/al_brooks_core.md, e.g. ['BPA-MC-002', 'BPA-ENT-001']",
    )
    confirmed_patterns: list[str] = Field(
        default_factory=list,
        description="Candidate patterns confirmed visually, or empty if rejected/none",
    )
    rejected_candidates: list[str] = Field(
        default_factory=list,
        description="Code-detected candidate patterns you visually rejected as traps/noise",
    )
    rationale_zh: str = Field(
        description="Concise Chinese Al Brooks bar-by-bar & context reasoning (<= 260 chars)"
    )

    # --- Optional V2.2 Traceability & Counter-Evidence Fields ---
    execution_timeframe: Literal["1D", "1H", "15m"] = "1H"
    entry_zone_low: Optional[float] = None
    entry_zone_high: Optional[float] = None
    cited_cards: list[CardCitation] = Field(default_factory=list)
    visual_case_comparison_zh: Optional[str] = None
    trap_exclusion_notes: list[str] = Field(default_factory=list)
    technical_counter_arguments: list[str] = Field(default_factory=list)

    def effective_entry_zone(self) -> tuple[Optional[float], Optional[float]]:
        if self.entry_zone_low is not None and self.entry_zone_high is not None:
            return float(self.entry_zone_low), float(self.entry_zone_high)
        if self.entry_price is not None:
            p = float(self.entry_price)
            return p, p
        return None, None

    def effective_entry_ref(self) -> Optional[float]:
        lo, hi = self.effective_entry_zone()
        if lo is not None and hi is not None:
            return 0.5 * (lo + hi)
        return None


class PurePASetupV22(BaseModel):
    """Strict V2.2 Node-B contract per DD-F05 §2.1 (entry zone + initial invalidation + magnet targets)."""

    has_valid_setup: bool
    execution_timeframe: Literal["1D", "1H"] = "1H"
    market_cycle_assessment: MarketCycle
    always_in_assessment: AlwaysInBias
    direction: Literal["LONG", "SHORT", "NONE"]
    trade_style: Literal["SWING", "NONE"] = "SWING"
    setup_name: str
    signal_bar_label: Optional[str] = None
    entry_type: Literal["STOP", "LIMIT", "MARKET", "NONE"] = "NONE"
    entry_zone_low: Optional[float] = None
    entry_zone_high: Optional[float] = None
    initial_invalidation_level: Optional[float] = None
    magnet_target_1: Optional[float] = None
    magnet_target_2: Optional[float] = None
    invalidation_condition_zh: str = "N/A"
    matched_rule_ids: list[str] = Field(default_factory=list)
    cited_cards: list[CardCitation] = Field(default_factory=list)
    visual_case_comparison_zh: Optional[str] = None
    trap_exclusion_notes: list[str] = Field(default_factory=list)
    technical_counter_arguments: list[str] = Field(default_factory=list)
    confirmed_patterns: list[str] = Field(default_factory=list)
    rejected_candidates: list[str] = Field(default_factory=list)
    rationale_zh: str

    def to_pure_pa_setup(self) -> PurePASetup:
        entry_ref = (
            0.5 * (self.entry_zone_low + self.entry_zone_high)
            if self.entry_zone_low is not None and self.entry_zone_high is not None
            else self.entry_zone_low
        )
        return PurePASetup(
            has_valid_setup=self.has_valid_setup,
            execution_timeframe=self.execution_timeframe,
            market_cycle_assessment=self.market_cycle_assessment,
            always_in_assessment=self.always_in_assessment,
            direction=self.direction,
            trade_style=self.trade_style,
            setup_name=self.setup_name,
            signal_bar_label=self.signal_bar_label,
            entry_type=self.entry_type,
            entry_price=entry_ref,
            entry_zone_low=self.entry_zone_low,
            entry_zone_high=self.entry_zone_high,
            stop_loss=self.initial_invalidation_level,
            take_profit_1=self.magnet_target_1,
            take_profit_2=self.magnet_target_2,
            invalidation_condition=self.invalidation_condition_zh,
            matched_rule_ids=list(self.matched_rule_ids),
            cited_cards=list(self.cited_cards),
            visual_case_comparison_zh=self.visual_case_comparison_zh,
            trap_exclusion_notes=list(self.trap_exclusion_notes),
            technical_counter_arguments=list(self.technical_counter_arguments),
            confirmed_patterns=list(self.confirmed_patterns),
            rejected_candidates=list(self.rejected_candidates),
            rationale_zh=self.rationale_zh,
        )

    @classmethod
    def from_pure_pa_setup(cls, setup: PurePASetup) -> "PurePASetupV22":
        lo, hi = setup.effective_entry_zone()
        tf: Literal["1D", "1H"] = "1D" if setup.execution_timeframe == "1D" else "1H"
        style: Literal["SWING", "NONE"] = "NONE" if not setup.has_valid_setup or setup.trade_style == "NONE" else "SWING"
        return cls(
            has_valid_setup=setup.has_valid_setup,
            execution_timeframe=tf,
            market_cycle_assessment=setup.market_cycle_assessment,
            always_in_assessment=setup.always_in_assessment,
            direction=setup.direction,
            trade_style=style,
            setup_name=setup.setup_name,
            signal_bar_label=setup.signal_bar_label,
            entry_type=setup.entry_type,
            entry_zone_low=lo,
            entry_zone_high=hi,
            initial_invalidation_level=setup.stop_loss,
            magnet_target_1=setup.take_profit_1,
            magnet_target_2=setup.take_profit_2,
            invalidation_condition_zh=setup.invalidation_condition,
            matched_rule_ids=list(setup.matched_rule_ids),
            cited_cards=list(setup.cited_cards),
            visual_case_comparison_zh=setup.visual_case_comparison_zh,
            trap_exclusion_notes=list(setup.trap_exclusion_notes),
            technical_counter_arguments=list(setup.technical_counter_arguments),
            confirmed_patterns=list(setup.confirmed_patterns),
            rejected_candidates=list(setup.rejected_candidates),
            rationale_zh=setup.rationale_zh,
        )


def compute_frozen_pa_sha256(symbol: str, setup: PurePASetupV22) -> str:
    """Compute canonical tamper-proof SHA256 over the frozen Pure-PA core payload (DD-F05 §2.2)."""
    canonical = {
        "symbol": symbol,
        "direction": setup.direction,
        "execution_timeframe": setup.execution_timeframe,
        "entry_zone_low": setup.entry_zone_low,
        "entry_zone_high": setup.entry_zone_high,
        "initial_invalidation_level": setup.initial_invalidation_level,
        "magnet_target_1": setup.magnet_target_1,
        "matched_rule_ids": sorted(setup.matched_rule_ids),
        "cited_cards": [{"card_id": c.card_id, "source_pages": c.source_pages} for c in setup.cited_cards],
    }
    raw = json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


class FrozenPurePASetup(BaseModel):
    """Immutable Node-B output frozen with SHA256 before entering Node-C Macro Fusion."""

    model_config = {"frozen": True}

    run_id: str
    symbol: str
    setup: PurePASetupV22
    computed_net_rr: float
    immutable_payload_sha256: str

    def verify_integrity(self) -> bool:
        return compute_frozen_pa_sha256(self.symbol, self.setup) == self.immutable_payload_sha256


class ValidationIssue(BaseModel):
    rule_id: str
    location: str
    expected: str
    saw: str


class ValidationResult(BaseModel):
    passed: bool
    issues: list[ValidationIssue] = Field(default_factory=list)
    computed_net_rr: Optional[float] = None
    rejected_by_cycle_uncertain_rr: bool = False


class LLMUsageStats(BaseModel):
    provider: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    latency_ms: int = 0
    estimated_cost_usd: float = 0.0


class PipelineResult(BaseModel):
    case_id: str
    decision: Literal["TRADE_PLAN", "NO_TRADE"]
    attempts: int
    circuit_broken: bool = False
    circuit_break_reason: Optional[str] = None
    final_setup: Optional[PurePASetup] = None
    frozen_setup: Optional[FrozenPurePASetup] = None
    validation: Optional[ValidationResult] = None
    validation_history: list[ValidationResult] = Field(default_factory=list)
    usages: list[LLMUsageStats] = Field(default_factory=list)
    chart_paths: dict[str, str] = Field(default_factory=dict)


class GoldenBenchmarkCase(BaseModel):
    """Metadata and ground-truth expectations for one POC-1 evaluation case."""

    case_id: str
    title: str
    category: Literal["OPPORTUNITY", "TRAP"]
    expected_has_setup: bool
    expected_direction: Literal["LONG", "SHORT", "NONE"]
    expected_cycles: list[MarketCycle]
    expected_pattern_hints: list[str] = Field(default_factory=list)
    expected_never_rules: list[str] = Field(default_factory=list)
    notes: str
