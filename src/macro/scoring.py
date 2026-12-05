"""Deterministic Quantitative Macro & Sector Scoring Engine + Same-Topic Deduplication.

Replaces opaque discrete LLM label guessing with a transparent, auditable,
0-Token mathematical scoring model inspired by MacroMargin's quantitative index:
- Composite US Equity Macro Score in [-10.0, +10.0] (positive = bullish equities, negative = bearish)
  * Market Structure Score (35%): SPY/QQQ/SMH vs EMA20 + 5D/1D momentum + ^VIX level
  * Fed Policy Score (20%): MacroMargin Fed Hawk-Dove index, flow & risk balance (inverted for equity valuation)
  * Deduplicated News Event Score (35%): impact * recency decay * corroboration * direction
  * Bounded AI Semantic Calibration (10%, strictly clamped to [-1.5, +1.5])
- Hysteresis-stabilized `net_bias` (RISK_ON / MIXED / RISK_OFF / EVENT_PENDING / NEUTRAL)
- Deterministic Sector Scores in [-5.0, +5.0] eliminating `MACRO_RATES` (equity vs yield) ambiguity
- Canonical topic-key + containment deduplication folding duplicate wire stories cleanly
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal, Optional

from src.macro.models import BoardNetBias as MacroBias, StoredMacroEvent, UpcomingRiskWindow

UTC = timezone.utc

# Canonical topic extractors to prevent 3 wire copies of the same macro story
# (e.g., "10Y Treasury breaks 5.02%" / "5.06%") from triple-counting or hogging briefing slots.
_TOPIC_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "us10y_yield",
        re.compile(r"(?:10\s*年期|十年期|十债|10y).{0,16}(?:收益率|美债|国债|yield)", re.IGNORECASE),
    ),
    (
        "us2y_yield",
        re.compile(r"(?:2\s*年期|两年期|二债|2y).{0,16}(?:收益率|美债|国债|yield)", re.IGNORECASE),
    ),
    (
        "nvda_capex",
        re.compile(r"(?:英伟达|nvidia|nvda).{0,24}(?:资本支出|资本开支|capex|cfo|见顶|峰值)", re.IGNORECASE),
    ),
    (
        "nvda_gov_stake",
        re.compile(r"(?:英伟达|nvidia|nvda).{0,24}(?:入股|持股|国有|政府)", re.IGNORECASE),
    ),
    (
        "nvda_hearing",
        re.compile(r"(?:黄仁勋|英伟达|nvidia|nvda).{0,24}(?:听证会|众议院|参议院|国会问询|作证|证词)", re.IGNORECASE),
    ),
    (
        "openai_funding_burn",
        re.compile(r"(?:openai).{0,24}(?:现金消耗|烧钱|融资|估值|亏损|支出)", re.IGNORECASE),
    ),
    (
        "chip_export_ban",
        re.compile(r"(?:芯片|算力|gpu|半导体|asml|光刻机).{0,24}(?:出口|管制|限制|禁令|封堵|反制)", re.IGNORECASE),
    ),
    (
        "us_inflation_data",
        re.compile(r"(?:美国|美).{0,12}(?:核心\s*pce|pce|cpi|通胀).{0,16}(?:同比|环比|飙升|反弹|高于|低于|预期)", re.IGNORECASE),
    ),
    (
        "us_gdp_data",
        re.compile(r"(?:美国|美).{0,12}(?:gdp|国内生产总值).{0,16}(?:上修|下修|增速|季率)", re.IGNORECASE),
    ),
    (
        "us_jobs_nfp",
        re.compile(r"(?:美国|美).{0,12}(?:非农|失业率|初请|就业).{0,16}(?:万人|超预期|低于|上升|下降)", re.IGNORECASE),
    ),
    (
        "oil_mideast",
        re.compile(r"(?:原油|油价|布伦特|wti).{0,24}(?:伊朗|波斯湾|霍尔木兹|中东|冲突|航母)", re.IGNORECASE),
    ),
    (
        "fed_rate_path",
        re.compile(r"(?:美联储|fomc|鲍威尔|沃什).{0,20}(?:加息|降息|按兵不动|点阵图|利率决议)", re.IGNORECASE),
    ),
)

_IMPACT_WEIGHTS: dict[int, float] = {
    5: 3.0,
    4: 1.8,
    3: 0.9,
    2: 0.3,
    1: 0.1,
}


def _clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, val))


def _topic_signature(text: str, direction: str) -> Optional[str]:
    for key, pat in _TOPIC_PATTERNS:
        if pat.search(text):
            return f"{key}:{direction}"
    return None


def _cjk_bigrams(text: str) -> set[str]:
    cjk = "".join(re.findall(r"[\u4e00-\u9fff]", text))
    if len(cjk) >= 2:
        return {cjk[i : i + 2] for i in range(len(cjk) - 1)}
    toks = re.findall(r"[a-z0-9]{2,}", text.lower())
    return set(toks) if toks else {text[:16].lower()}


def event_published_utc(ev: StoredMacroEvent) -> datetime:
    """Resolve best UTC timestamp for an active macro event."""
    pub_raw = ev.ext_meta.get("published_at_utc")
    if isinstance(pub_raw, str) and pub_raw.strip():
        try:
            dt = datetime.fromisoformat(pub_raw.strip().replace("Z", "+00:00"))
            return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
        except ValueError:
            pass
    dt = ev.created_at_utc
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def recency_priority_score(ev: StoredMacroEvent, now_utc: datetime) -> float:
    """Time-decayed event priority so fresh high-impact catalysts are never crowded out by stale wire repeats."""
    now = now_utc.replace(tzinfo=UTC) if now_utc.tzinfo is None else now_utc.astimezone(UTC)
    pub = event_published_utc(ev)
    age_hours = max(0.0, (now - pub).total_seconds() / 3600.0)
    imp_base = _IMPACT_WEIGHTS.get(int(ev.impact_score), 0.5)
    corr_boost = 1.0 + 0.18 * min(max(0, int(ev.corroboration_count) - 1), 3)
    half_life = 12.0 if int(ev.impact_score) >= 5 else 8.0
    decay = 0.5 ** (age_hours / half_life)
    has_ai_logic = bool(str(ev.ext_meta.get("impact_logic_zh") or "").strip())
    ai_bonus = 1.12 if has_ai_logic else 0.85
    return imp_base * corr_boost * decay * ai_bonus


def dedup_macro_events_by_topic(
    events: list[StoredMacroEvent],
    limit: Optional[int] = None,
    now_utc: Optional[datetime] = None,
) -> list[StoredMacroEvent]:
    """Fold same-topic / near-duplicate wire events while accumulating corroboration_count."""
    if not events:
        return []

    if now_utc is not None:
        ordered = sorted(
            events,
            key=lambda ev: (recency_priority_score(ev, now_utc), event_published_utc(ev).timestamp()),
            reverse=True,
        )
    else:
        ordered = sorted(
            events,
            key=lambda ev: (ev.impact_score, event_published_utc(ev).timestamp()),
            reverse=True,
        )
    clusters: list[tuple[StoredMacroEvent, Optional[str], set[str], set[str]]] = []

    for ev in ordered:
        txt = (ev.concise_summary_zh or "").strip()
        us_dir = (ev.direction_by_asset or {}).get("us_equity", "NEUTRAL")
        sig = _topic_signature(txt, us_dir)
        grams = _cjk_bigrams(txt)
        ch = str(ev.ext_meta.get("channel_alias") or getattr(ev, "source_channel_id", "") or "")

        matched_idx: Optional[int] = None
        for idx, (rep, rep_sig, rep_grams, rep_chs) in enumerate(clusters):
            if sig is not None and rep_sig == sig:
                matched_idx = idx
                break
            inter = len(grams & rep_grams)
            union = len(grams | rep_grams)
            min_len = min(len(grams), len(rep_grams))
            if union > 0 and (inter / union >= 0.40 or (min_len >= 6 and inter / min_len >= 0.55)):
                matched_idx = idx
                break

        if matched_idx is None:
            clusters.append((ev, sig, grams, {ch} if ch else set()))
        else:
            rep, rep_sig, rep_grams, rep_chs = clusters[matched_idx]
            is_new_ch = bool(ch and ch not in rep_chs)
            if ch:
                rep_chs.add(ch)
            merged_corr = max(rep.corroboration_count, len(rep_chs), rep.corroboration_count + (1 if is_new_ch else 0))
            if merged_corr != rep.corroboration_count:
                rep = rep.model_copy(update={"corroboration_count": merged_corr})
                clusters[matched_idx] = (rep, rep_sig, rep_grams, rep_chs)

    out = [rep for rep, _, _, _ in clusters]
    if now_utc is not None:
        out.sort(
            key=lambda ev: (recency_priority_score(ev, now_utc), event_published_utc(ev).timestamp()),
            reverse=True,
        )
    return out[:limit] if limit is not None else out


@dataclass(frozen=True)
class QuantitativeMacroScore:
    """Transparent quantitative breakdown of US equity macro & sector biases."""

    total_score: float  # [-10.0, +10.0], positive = bullish equities
    prev_total_score: Optional[float]
    delta_score: Optional[float]
    net_bias: MacroBias
    market_score: Optional[float]  # [-10.0, +10.0]
    fed_score: Optional[float]  # [-10.0, +10.0]
    events_score: float  # [-10.0, +10.0]
    ai_calibration: float  # [-1.5, +1.5]
    sector_scores: dict[str, float] = field(default_factory=dict)  # [-5.0, +5.0]
    sector_bias: dict[str, Literal["BULLISH", "BEARISH", "NEUTRAL"]] = field(default_factory=dict)
    dedup_event_count: int = 0

    def breakdown_line_zh(self) -> str:
        parts: list[str] = []
        if self.market_score is not None:
            parts.append(f"盘面 {self.market_score:+.1f}")
        if self.fed_score is not None:
            parts.append(f"联储 {self.fed_score:+.1f}")
        parts.append(f"快讯 {self.events_score:+.1f}")
        if abs(self.ai_calibration) >= 0.05:
            parts.append(f"校准 {self.ai_calibration:+.1f}")
        return " ｜ ".join(parts)

    def to_meta_dict(self) -> dict[str, Any]:
        return {
            "total_score": self.total_score,
            "prev_total_score": self.prev_total_score,
            "delta_score": self.delta_score,
            "market_score": self.market_score,
            "fed_score": self.fed_score,
            "events_score": self.events_score,
            "ai_calibration": self.ai_calibration,
            "breakdown_line_zh": self.breakdown_line_zh(),
            "sector_scores": dict(self.sector_scores),
        }


def compute_market_structure_scores(
    market_anchor: dict[str, Any],
) -> tuple[Optional[float], dict[str, float]]:
    """Compute deterministic market score [-10, +10] and ETF-backed sector subscores [-5, +5]."""
    stats = market_anchor.get("symbol_stats")
    if not isinstance(stats, dict) or not stats:
        return None, {}

    def _idx_score(st: dict[str, Any]) -> float:
        vs_ema = float(st.get("vs_ema", 0.0))
        d5 = float(st.get("d5", 0.0))
        d1 = float(st.get("d1", 0.0))
        s = (
            _clamp(vs_ema / 4.0, -1.0, 1.0) * 5.0
            + _clamp(d5 / 4.0, -1.0, 1.0) * 3.0
            + _clamp(d1 / 2.0, -1.0, 1.0) * 2.0
        )
        return _clamp(s, -10.0, 10.0)

    weights = {"SPY": 0.40, "QQQ": 0.35, "SMH": 0.25}
    w_sum = 0.0
    weighted_val = 0.0
    per_sym: dict[str, float] = {}
    for sym, w in weights.items():
        if sym in stats:
            sc = _idx_score(stats[sym])
            per_sym[sym] = sc
            weighted_val += sc * w
            w_sum += w

    if w_sum <= 0:
        return None, {}

    mkt = weighted_val / w_sum

    # VIX fear/complacency adjustment
    vix_st = stats.get("^VIX")
    if isinstance(vix_st, dict) and vix_st.get("close") is not None:
        vix = float(vix_st["close"])
        if vix <= 15.0:
            mkt += 1.0
        elif vix >= 25.0:
            mkt -= _clamp(2.2 + (vix - 25.0) * 0.15, 2.2, 3.5)
        elif vix > 19.0:
            mkt -= ((vix - 19.0) / 6.0) * 2.2

    mkt = round(_clamp(mkt, -10.0, 10.0), 2)

    # ETF-backed sector baselines in [-5.0, +5.0]
    sec_mkt: dict[str, float] = {}
    if "SPY" in per_sym or "QQQ" in per_sym:
        broad = (
            (per_sym.get("SPY", per_sym.get("QQQ", 0.0)) * 0.55 + per_sym.get("QQQ", per_sym.get("SPY", 0.0)) * 0.45)
            / 2.0
        )
        sec_mkt["MACRO_RATES"] = round(_clamp(broad, -5.0, 5.0), 2)
    if "QQQ" in per_sym:
        sec_mkt["TECH"] = round(_clamp(per_sym["QQQ"] / 2.0, -5.0, 5.0), 2)
    if "SMH" in per_sym:
        sec_mkt["SEMIS"] = round(_clamp(per_sym["SMH"] / 2.0, -5.0, 5.0), 2)
    return mkt, sec_mkt


def compute_fed_policy_score(fed_anchor: dict[str, Any]) -> Optional[float]:
    """Convert MacroMargin Fed Hawk-Dove index + 3-month lead-lag factor into US equity score in [-10, +10].

    Empirically, the Fed Hawk-Dove Index leads risk assets by ~3 months:
    - `index_3m_ago` / `trailing_3m_avg` capture the lagged liquidity wave hitting equities right now.
    - `index` + `change_3m` (3M hawkish/dovish slope) + `trailing_3m_peak/trough` capture the incoming
      1-3 month liquidity pipeline and prevent false-all-clear signals on early pivots.
    Positive hawkish pressure = negative equity valuation score.
    """
    if not isinstance(fed_anchor, dict) or fed_anchor.get("index") is None:
        return None
    idx = float(fed_anchor["index"])
    flow = float(fed_anchor["flow"]) if fed_anchor.get("flow") is not None else idx
    rb = float(fed_anchor["official_risk_balance"]) if fed_anchor.get("official_risk_balance") is not None else 0.0

    idx_3m_ago = fed_anchor.get("index_3m_ago")
    change_3m = fed_anchor.get("change_3m")
    avg_3m = fed_anchor.get("trailing_3m_avg")
    peak_3m = fed_anchor.get("trailing_3m_peak")
    trough_3m = fed_anchor.get("trailing_3m_trough")

    if avg_3m is not None or change_3m is not None or idx_3m_ago is not None:
        a3 = float(avg_3m) if avg_3m is not None else idx
        lag3 = float(idx_3m_ago) if idx_3m_ago is not None else a3
        c3 = float(change_3m) if change_3m is not None else (idx - lag3)
        lagged_level = 0.50 * idx + 0.30 * a3 + 0.20 * lag3
        # Preserve lagged extreme overhang (e.g. peak hawkishness from 1-3 months ago still draining liquidity)
        if idx >= 0 and peak_3m is not None:
            extreme_overhang = float(peak_3m)
        elif idx < 0 and trough_3m is not None:
            extreme_overhang = float(trough_3m)
        else:
            extreme_overhang = a3
        slope_impulse = _clamp(c3, -2.5, 2.5) * 0.45
        hawkish_pressure = (
            0.55 * lagged_level
            + 0.20 * flow
            + 0.15 * rb
            + 0.10 * extreme_overhang
            + slope_impulse
        )
    else:
        hawkish_pressure = 0.60 * idx + 0.25 * flow + 0.15 * rb

    # Map +3.0 steady hawkish -> ~ -4.2 equity score; rapid 3M acceleration (+1.23) -> ~ -4.7
    return round(_clamp(-hawkish_pressure * 1.4, -10.0, 10.0), 2)


def compute_quantitative_macro_score(
    *,
    active_events: list[StoredMacroEvent],
    active_windows: list[UpcomingRiskWindow],
    now_utc: datetime,
    market_anchor: Optional[dict[str, Any]] = None,
    fed_anchor: Optional[dict[str, Any]] = None,
    ai_calibration: float = 0.0,
    prev_total_score: Optional[float] = None,
    prev_bias: Optional[MacroBias] = None,
) -> QuantitativeMacroScore:
    """Compute deterministic composite & per-sector macro scores with hysteresis anti-flicker."""
    deduped = dedup_macro_events_by_topic(active_events, now_utc=now_utc)

    # 1. Deduplicated News Events Score [-10.0, +10.0] + Per-Sector Event Raw Sums
    ev_raw_sum = 0.0
    sec_ev_raw: dict[str, float] = {}
    sec_ev_seen: set[str] = set()

    for ev in deduped:
        us_dir = (ev.direction_by_asset or {}).get("us_equity", "NEUTRAL")
        sign = 1.0 if us_dir == "BULLISH" else (-1.0 if us_dir == "BEARISH" else 0.0)
        imp_w = _IMPACT_WEIGHTS.get(int(ev.impact_score), 0.5)

        pub_dt = ev.created_at_utc
        pub_raw = ev.ext_meta.get("published_at_utc")
        if isinstance(pub_raw, str) and pub_raw.strip():
            try:
                dt = datetime.fromisoformat(pub_raw.strip().replace("Z", "+00:00"))
                pub_dt = dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
            except ValueError:
                pass
        age_hours = max(0.0, (now_utc - pub_dt).total_seconds() / 3600.0)
        half_life = 14.0 if ev.event_type in ("CENTRAL_BANK", "INFLATION_DATA", "LABOR_DATA", "RATES_YIELD") else 9.0
        decay = 0.5 ** (age_hours / half_life)
        corr_boost = 1.0 + 0.15 * min(max(0, ev.corroboration_count - 1), 3)

        contrib = sign * imp_w * decay * corr_boost
        ev_raw_sum += contrib

        for sec in ev.sectors or []:
            if sec and sec != "OTHER":
                sec_ev_seen.add(sec)
                sec_ev_raw[sec] = sec_ev_raw.get(sec, 0.0) + contrib

    events_score = round(10.0 * math.tanh(ev_raw_sum / 6.5), 2)

    # 2. Real Market Structure Score & Fed Hawk-Dove Score
    market_score, sec_mkt_base = compute_market_structure_scores(market_anchor or {})
    fed_score = compute_fed_policy_score(fed_anchor or {})

    # 3. Weighted composite (auto-renormalizes if market or fed anchor unavailable)
    weighted_terms: list[tuple[float, float]] = [(events_score, 0.35)]
    if market_score is not None:
        weighted_terms.append((market_score, 0.35))
    if fed_score is not None:
        weighted_terms.append((fed_score, 0.20))

    w_total = sum(w for _, w in weighted_terms)
    base_score = sum(v * w for v, w in weighted_terms) / w_total if w_total > 0 else 0.0

    # AI semantic calibration strictly bounded in [-1.5, +1.5]
    cal = round(_clamp(float(ai_calibration), -1.5, 1.5), 2)
    total_score = round(_clamp(base_score + cal, -10.0, 10.0), 1)
    delta_score = round(total_score - prev_total_score, 1) if prev_total_score is not None else None

    # 4. Hysteresis-stabilized Net Bias mapping
    imminent_high_win = any(
        w.severity == "CRITICAL" and 0 <= (w.start_utc - now_utc).total_seconds() <= 7200
        for w in active_windows
    )
    if imminent_high_win and abs(total_score) < 3.0:
        net_bias: MacroBias = "EVENT_PENDING"
    elif not deduped and market_score is None and fed_score is None:
        net_bias = "NEUTRAL"
    else:
        # Hysteresis band prevents flickering around +/- 2.2
        if prev_bias == "RISK_OFF" and total_score <= -1.8:
            net_bias = "RISK_OFF"
        elif prev_bias == "RISK_ON" and total_score >= 1.8:
            net_bias = "RISK_ON"
        elif total_score <= -2.2:
            net_bias = "RISK_OFF"
        elif total_score >= 2.2:
            net_bias = "RISK_ON"
        elif abs(total_score) < 0.7 and not deduped:
            net_bias = "NEUTRAL"
        else:
            net_bias = "MIXED"

    # 5. Deterministic Sector Scores [-5.0, +5.0] (strictly equity-directional; zero yield/equity flip!)
    sector_scores: dict[str, float] = {}
    sector_bias: dict[str, Literal["BULLISH", "BEARISH", "NEUTRAL"]] = {}
    candidate_sectors = set(sec_mkt_base.keys()) | sec_ev_seen

    for sec in sorted(candidate_sectors):
        ev_s = 5.0 * math.tanh(sec_ev_raw.get(sec, 0.0) / 3.8)
        if sec in sec_mkt_base:
            # Blend real ETF/index trend + direct sector events (+ Fed drag for broad market & long-duration tech)
            fed_drag = (fed_score / 2.0) if (fed_score is not None and sec in ("MACRO_RATES", "TECH", "SEMIS")) else 0.0
            if fed_score is not None and sec in ("MACRO_RATES", "TECH", "SEMIS"):
                if sec in sec_ev_seen:
                    s_val = 0.50 * sec_mkt_base[sec] + 0.30 * ev_s + 0.20 * fed_drag
                else:
                    s_val = 0.70 * sec_mkt_base[sec] + 0.30 * fed_drag
            else:
                s_val = 0.60 * sec_mkt_base[sec] + 0.40 * ev_s if sec in sec_ev_seen else sec_mkt_base[sec]
        else:
            # Non-ETF sectors only scored if they have meaningful direct event weight
            if abs(sec_ev_raw.get(sec, 0.0)) < 0.8:
                continue
            s_val = ev_s

        s_val = round(_clamp(s_val, -5.0, 5.0), 1)
        sector_scores[sec] = s_val
        if s_val >= 1.2:
            sector_bias[sec] = "BULLISH"
        elif s_val <= -1.2:
            sector_bias[sec] = "BEARISH"
        else:
            sector_bias[sec] = "NEUTRAL"

    return QuantitativeMacroScore(
        total_score=total_score,
        prev_total_score=prev_total_score,
        delta_score=delta_score,
        net_bias=net_bias,
        market_score=round(market_score, 1) if market_score is not None else None,
        fed_score=round(fed_score, 1) if fed_score is not None else None,
        events_score=round(events_score, 1),
        ai_calibration=round(cal, 1),
        sector_scores=sector_scores,
        sector_bias=sector_bias,
        dedup_event_count=len(deduped),
    )
