"""Comprehensive unit & integration tests for Phase 1 W1-03..W1-06 (F03, F04, F05)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from src.bpa_engine import (
    analyze_bpa_structure,
    compute_atr,
    detect_causal_swings,
    detect_micro_channel,
    detect_ttr_low_space,
)
from src.core.event_bus import InProcessEventBus
from src.knowledge import ContextFingerprint, KnowledgeRouter, KnowledgeRouterError, PositionRouteContext
from src.llm_vision import VisionPAAnalyst
from src.pipeline import ContextContaminationError, PurePAPipeline
from src.scanner import BenchmarkContext, evaluate_stage1, evaluate_stage2_drilldown
from src.schemas import (
    AnchorLine,
    BPAStructureSnapshot,
    CardCitation,
    HTFAnchors,
    LLMUsageStats,
    PurePASetup,
)
from src.validator import AlBrooksHardValidator, load_valid_rule_ids

PROJECT_ROOT = Path(__file__).resolve().parents[1]
RULES_PATH = PROJECT_ROOT / "rules" / "al_brooks_core.md"
UTC = timezone.utc


def _make_ohlcv(closes: list[float], spread: float = 1.0, start_dt: datetime | None = None, step_hours: int = 24) -> pd.DataFrame:
    t0 = start_dt or datetime(2026, 1, 5, 14, 30, tzinfo=UTC)
    rows = []
    for i, c in enumerate(closes):
        o = closes[i - 1] if i > 0 else c - 0.2
        h = max(o, c) + spread * 0.45
        l = min(o, c) - spread * 0.45
        open_t = t0 + timedelta(hours=i * step_hours)
        rows.append(
            {
                "bar_open_utc": open_t,
                "bar_close_utc": open_t + timedelta(hours=step_hours),
                "open": float(o),
                "high": float(h),
                "low": float(l),
                "close": float(c),
                "volume": 1_000_000.0,
            }
        )
    return pd.DataFrame(rows)


def _build_broad_bull_pullback_1d() -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Build 1W/1D broad bull channel pulling back right onto 50% PB & EMA20 + 1H H2 trigger."""
    # 1W uptrend
    w_closes = [100.0 + i * 0.8 + np.sin(i * 0.4) * 1.5 for i in range(80)]
    df_1w = _make_ohlcv(w_closes, spread=2.0, step_hours=24 * 7)

    # 1D broad bull channel with recent impulse up then pullback to ~50% & EMA20
    d_closes = []
    px = 100.0
    for i in range(120):
        px += 0.45 + np.sin(i * 0.35) * 1.8
        d_closes.append(px)
    # Impulse leg from ~150 to 176 over 15 bars
    base = d_closes[-1]
    for k in range(1, 16):
        d_closes.append(base + k * 1.7)
    # Pullback 8 bars back to ~50% of impulse & EMA20
    peak = d_closes[-1]
    for k in range(1, 9):
        d_closes.append(peak - k * 1.55)
    t0_1d = datetime(2026, 6, 1, 13, 30, tzinfo=UTC)
    df_1d = _make_ohlcv(d_closes, spread=1.6, start_dt=t0_1d, step_hours=24)

    # 1H ending at exact same close date with spacious two-leg pullback & strong bull H2 reversal
    end_1d_close = pd.to_datetime(df_1d["bar_close_utc"].iloc[-1], utc=True).to_pydatetime()
    last_1d_close = float(df_1d["close"].iloc[-1])
    h_closes = [last_1d_close + 9.0 - i * 0.12 + np.sin(i * 0.45) * 2.4 for i in range(80)]
    # Clear two-leg swing pullback (~6pt height vs ~1.4pt bar range) then strong bull H2 bar at the end
    h_closes[-10:] = [
        last_1d_close + 5.2,
        last_1d_close + 3.6,
        last_1d_close + 1.8,
        last_1d_close + 0.1,
        last_1d_close - 1.4,
        last_1d_close + 0.5,
        last_1d_close - 0.8,
        last_1d_close - 1.9,
        last_1d_close - 0.4,
        last_1d_close + 1.2,
    ]
    start_1h = end_1d_close - timedelta(hours=len(h_closes))
    df_1h = _make_ohlcv(h_closes, spread=0.7, start_dt=start_1h, step_hours=1)
    # Make final bar a decisive bull reversal bar right on 1D EMA20/Channel Lower anchor
    df_1h.loc[df_1h.index[-1], "open"] = last_1d_close - 0.3
    df_1h.loc[df_1h.index[-1], "low"] = last_1d_close - 0.9
    df_1h.loc[df_1h.index[-1], "high"] = last_1d_close + 1.25
    df_1h.loc[df_1h.index[-1], "close"] = last_1d_close + 1.20
    return df_1w, df_1d, df_1h


# =====================================================================
# F03 Tests: P0 Compiled CODE-* Rules, Two-Stage Scanner & 4-Scale Charts
# =====================================================================


def test_tc_f03_n02_endless_pullback_and_micro_channel_and_ttr() -> None:
    """TC-F03-N02: Detect Endless Pullback (>=20 bars), Micro Channel, and TTR low space."""
    # Endless PB: strong bull leg then 22 bars drifting slowly down without new high
    up = [100.0 + i * 1.2 for i in range(60)]
    pb = [up[-1] - 0.15 * k + (0.08 if k % 2 == 0 else -0.05) for k in range(1, 24)]
    df_epb = _make_ohlcv(up + pb, spread=1.0)
    snap = analyze_bpa_structure(df_epb, df_epb, "NVDA", "1W", "1D")
    assert snap.pullback_bars_count >= 20
    assert snap.is_endless_pullback is True
    assert "ENDLESS_PULLBACK" in snap.active_flags

    # Micro channel: last 6 bars strictly rising lows with no pullback
    mc = [100.0 + i * 0.5 for i in range(40)]
    df_mc = _make_ohlcv(mc, spread=0.4)
    is_mc, mc_dir = detect_micro_channel(df_mc)
    assert is_mc is True and mc_dir == "BULL"

    # TTR low space: flat tightly overlapping last 10 bars
    flat = [100.0 + (0.05 if i % 2 == 0 else -0.05) for i in range(30)]
    df_ttr = _make_ohlcv(flat, spread=1.0)
    assert detect_ttr_low_space(df_ttr) is True


def test_tc_f03_n03_causal_swings_zero_lookahead() -> None:
    """TC-F03-N03: Confirmed swings at time t never shift or mutate when future bars arrive."""
    rng = np.random.default_rng(7)
    closes = list(100.0 + np.cumsum(rng.normal(0.05, 1.4, size=150)))
    df = _make_ohlcv(closes, spread=1.2)
    atr_full = compute_atr(df, 20)
    swings_100 = detect_causal_swings(df.iloc[:100], atr_full.iloc[:100], atr_mult=1.7, scale="MESO")
    swings_150 = detect_causal_swings(df.iloc[:150], atr_full.iloc[:150], atr_mult=1.7, scale="MESO")
    assert len(swings_100) >= 3
    for s_old, s_new in zip(swings_100, swings_150[: len(swings_100)]):
        assert (s_old.bar_idx, s_old.confirm_idx, s_old.kind, s_old.price) == (
            s_new.bar_idx,
            s_new.confirm_idx,
            s_new.kind,
            s_new.price,
        )


@pytest.mark.asyncio
async def test_tc_f03_n01_stage1_and_stage2_four_scale_charts(tmp_path: Path) -> None:
    """TC-F03-N01: Stage 1 CANDIDATE_ACTIVE -> Stage 2 1H drill-down renders 4 PNGs > 10KB + EV-006."""
    df_1w, df_1d, df_1h = _build_broad_bull_pullback_1d()
    bus = InProcessEventBus()
    q_ev6 = bus.subscribe("scan.candidate_ready", "test_sub")

    s1 = evaluate_stage1("NVDA", df_1w, df_1d, BenchmarkContext(spy_cycle="BROAD_BULL_CHANNEL"), days_to_earnings=25)
    assert s1.stage1_status == "CANDIDATE_ACTIVE"
    assert s1.htf_anchors is not None
    assert 1 <= len(s1.htf_anchors.anchor_lines) <= 8

    s2 = await evaluate_stage2_drilldown(
        symbol="NVDA",
        df_1w=df_1w,
        df_1d=df_1d,
        df_1h=df_1h,
        stage1_res=s1,
        output_dir=tmp_path / "charts",
        pending_jobs_dir=tmp_path / "jobs",
        trigger_source="SCHEDULE_1H",
        event_bus=bus,
    )
    assert s2.triggered is True
    assert set(s2.chart_paths.keys()) == {"1w_macro", "1d_ctx", "1d_micro", "1h_drill"}
    for p_str in s2.chart_paths.values():
        p = Path(p_str)
        assert p.exists() and p.stat().st_size > 10_240
    assert s2.pending_job_path is not None and Path(s2.pending_job_path).exists()
    assert q_ev6.qsize() == 1 and q_ev6.get_nowait().symbol == "NVDA"


def test_tc_f03_a01_earnings_blackout_and_short_ipo_history() -> None:
    """TC-F03-A01: Earnings blackout short-circuits 0-Token; short IPO (<60 bars like ANT) returns IDLE."""
    df_1w, df_1d, _ = _build_broad_bull_pullback_1d()
    blocked = evaluate_stage1("AVGO", df_1w, df_1d, days_to_earnings=2, is_etf=False)
    assert blocked.stage1_status == "BLOCKED_EARNINGS"
    assert blocked.htf_anchors is None

    # Short-history IPO (e.g. ANT with 4 bars)
    df_short = df_1d.iloc[-4:].copy()
    ipo_res = evaluate_stage1("ANT", df_short, df_short, days_to_earnings=None, is_etf=False)
    assert ipo_res.stage1_status == "IDLE"
    assert ipo_res.error_code == "ERR-F03-001"


@pytest.mark.asyncio
async def test_tc_f03_a02_tight_bear_1d_blocks_1h_long_drilldown(tmp_path: Path) -> None:
    """TC-F03-A02: When 1D is TIGHT_BEAR_CHANNEL without TLB, Stage-2 blocks LONG-only 1H trigger."""
    df_1w, df_1d, df_1h = _build_broad_bull_pullback_1d()
    # Construct tight bear 1D
    bear_1d = _make_ohlcv([200.0 - i * 0.9 for i in range(100)], spread=0.6)
    s1 = evaluate_stage1("TSLA", bear_1d, bear_1d, manual_force=True)
    assert s1.htf_anchors is not None
    assert "LONG" in s1.htf_anchors.forbidden_directions

    # Align 1H timestamp to bear_1d close with only a bull trigger bar
    end_1d = pd.to_datetime(bear_1d["bar_close_utc"].iloc[-1], utc=True).to_pydatetime()
    last_px = float(bear_1d["close"].iloc[-1])
    h_closes = [last_px + 2.0 - i * 0.05 for i in range(60)]
    h_closes[-2] = last_px - 0.5
    h_closes[-1] = last_px + 0.6
    df_1h_bull = _make_ohlcv(h_closes, spread=0.5, start_dt=end_1d - timedelta(hours=60), step_hours=1)
    df_1h_bull.loc[df_1h_bull.index[-1], "open"] = last_px - 0.2
    df_1h_bull.loc[df_1h_bull.index[-1], "low"] = last_px - 0.7
    df_1h_bull.loc[df_1h_bull.index[-1], "high"] = last_px + 0.7
    df_1h_bull.loc[df_1h_bull.index[-1], "close"] = last_px + 0.65

    s2 = await evaluate_stage2_drilldown("TSLA", bear_1d, bear_1d, df_1h_bull, s1, tmp_path / "charts")
    assert s2.triggered is False
    assert "forbidden_directions" in s2.reason or "等待" in s2.reason


# =====================================================================
# F04 Tests: Zero-Token Knowledge Router & Anti-Confirmation Bias
# =====================================================================


def test_tc_f04_n01_n02_n03_a02_b01_b02_real_112_card_manifest() -> None:
    """Verify F04 against the real 112-card knowledge/manifest.yaml & 210 visual cases."""
    router = KnowledgeRouter(PROJECT_ROOT)
    assert len(router.all_cards) == 112

    # TC-F04-N01 & N03: Stage-1 deterministic routing + anti-confirmation bias + visual cap
    fp1 = ContextFingerprint(
        operating_mode="STAGE1_HTF",
        market_cycle="BROAD_BEAR_CHANNEL",
        candidate_patterns=["DOUBLE_TOP", "WEDGE_TOP"],
        active_flags=["NEAR_50PCT_PB", "MAG_20"],
    )
    b1 = router.route(fp1)
    b2 = router.route(fp1)
    assert b1.bundle_id == b2.bundle_id
    assert [c.card_id for c in b1.selected_cards] == [c.card_id for c in b2.selected_cards]
    assert 1 <= len(b1.selected_cards) <= 7
    assert len(b1.visual_cases) <= 2
    if any(c.role == "ENTRY_PLAYBOOK" for c in b1.selected_cards):
        traps = [c for c in b1.selected_cards if c.role in ("TRAP_WARNING", "DISCRIMINATOR")]
        assert len(traps) >= 1
        assert any(c.is_protected_trap for c in traps)

    # TC-F04-N02: POST_ENTRY_WATCH isolation
    fp_watch = ContextFingerprint(
        operating_mode="POST_ENTRY_WATCH",
        market_cycle="BROAD_BULL_CHANNEL",
        active_flags=["MAG_20", "STAIRS_PATTERN"],
        position_context=PositionRouteContext(direction="LONG", triggered_inv_rules=["INV-LONG-002"]),
    )
    bw = router.route(fp_watch)
    assert len(bw.selected_cards) >= 1
    for card in bw.selected_cards:
        meta = router.all_cards[card.card_id]
        assert ("POST_ENTRY_WATCH" in meta.applicable_stages) or any(
            "INVALIDATION" in f or "EXIT" in f for f in meta.trigger_flags
        )

    # TC-F04-A02: POST_ENTRY_WATCH without position_context -> ERR-F04-001
    with pytest.raises(KnowledgeRouterError) as exc_info:
        router.route(ContextFingerprint(operating_mode="POST_ENTRY_WATCH", market_cycle="TRADING_RANGE"))
    assert exc_info.value.error_code == "ERR-F04-001"

    # STAGE2 dual-category check + budget cap
    fp2 = ContextFingerprint(
        operating_mode="STAGE2_1H_DRILLDOWN",
        market_cycle="BROAD_BULL_CHANNEL",
        htf_market_cycle="BROAD_BULL_CHANNEL",
        candidate_patterns=["DOUBLE_BOTTOM", "WEDGE_BOTTOM"],
        active_flags=["NEAR_50PCT_PB", "EVAL_SIGNAL_BAR", "MICRO_COMBO_DETECTED"],
    )
    b_s2 = router.route(fp2)
    assert len(b_s2.selected_cards) <= 7
    assert any(c.is_protected_trap for c in b_s2.selected_cards)


# =====================================================================
# F05 Tests: 20 Hard Rules, Clean-Room Firewall & SHA256 Frozen Payload
# =====================================================================


class _StaticAnalyst(VisionPAAnalyst):
    def __init__(self, setups: list[PurePASetup]):
        self._setups = setups
        self._idx = 0

    def analyze(self, rules_text, snapshot, image_paths, repair_feedback=None, dead_ends=None):
        s = self._setups[min(self._idx, len(self._setups) - 1)]
        self._idx += 1
        return s, LLMUsageStats(provider="test", model="stub")


def test_tc_f05_all_new_hard_rules_and_clean_room_firewall() -> None:
    """Verify TC-F05-N01, A01 (ERR-F05-001), A03 (fake card/page), B01 (1.999 vs 2.0), B02 (SPIKE SL), B03 (CROSS-TF)."""
    valid_rules = load_valid_rule_ids(RULES_PATH)
    router = KnowledgeRouter(PROJECT_ROOT)
    df_1w, df_1d, df_1h = _build_broad_bull_pullback_1d()
    snap = analyze_bpa_structure(df_1d, df_1h, "NVDA", "1D", "1H")
    bundle = router.route(
        ContextFingerprint(
            operating_mode="STAGE2_1H_DRILLDOWN",
            market_cycle=snap.ltf_market_cycle,
            htf_market_cycle="BROAD_BULL_CHANNEL",
            candidate_patterns=["DOUBLE_BOTTOM"],
            active_flags=["NEAR_50PCT_PB", "EVAL_SIGNAL_BAR"],
        )
    )
    first_card = bundle.selected_cards[0]
    atr = snap.atr_20_ltf
    px = snap.current_price
    b0 = snap.recent_bars[-1]
    sl = round(min(b0.low - 0.2 * atr, px - 1.2 * atr), 4)
    risk = px - sl

    good_setup = PurePASetup(
        has_valid_setup=True,
        execution_timeframe="1H",
        market_cycle_assessment=snap.ltf_market_cycle,
        always_in_assessment=snap.always_in,
        direction="LONG",
        trade_style="SWING",
        setup_name="1D 50%PB + 1H H2 Bull Flag",
        signal_bar_label="B0",
        entry_type="STOP",
        entry_price=px,
        entry_zone_low=round(px - 0.05 * atr, 4),
        entry_zone_high=round(px + 0.05 * atr, 4),
        stop_loss=sl,
        take_profit_1=round(px + 2.5 * risk, 4),
        invalidation_condition=f"1H 收盘实体跌破 {sl:.2f} 则牛旗结构失效",
        matched_rule_ids=["BPA-MC-003", "BPA-ENT-001", "BPA-EXT-001", "BPA-EXT-002"],
        cited_cards=[CardCitation(card_id=first_card.card_id, source_pages=first_card.source_pages)],
        trap_exclusion_notes=["已逐条排除高潮与 TTR 陷阱卡，当前空间充足"],
        technical_counter_arguments=[
            "上方前高存在部分多头获利盘回吐压力，可能引发二次回踩",
            "若次根 1H 跟随柱收出长上影阴线则说明突破力度不足",
        ],
        rationale_zh="1D 宽多头回调至 50% 锚点附近，1H 收出强阳反转 H2，满足 >=2R。",
    )

    validator = AlBrooksHardValidator(valid_rule_ids=valid_rules)
    # Override neutral/bearish cycle on synthetic snap so good_setup tests clean pass
    clean_snap = snap.model_copy(
        update={
            "ltf_market_cycle": "BROAD_BULL_CHANNEL",
            "always_in": "ALWAYS_IN_LONG",
            "cycle_uncertain": False,
            "is_barbwire": False,
            "is_ttr_low_space": False,
            "is_endless_pullback": False,
            "range_position_pct": 0.40,
            "active_flags": ["NEAR_50PCT_PB"],
        }
    )

    # TC-F05-N01: Clean pass + SHA256 frozen payload + EV-007
    bus = InProcessEventBus()
    q_ev7 = bus.subscribe("pa.setup_frozen", "test_sub")
    pipe = PurePAPipeline(
        analyst=_StaticAnalyst([good_setup]),
        validator=validator,
        rules_text=RULES_PATH.read_text(encoding="utf-8"),
        event_bus=bus,
    )
    res = pipe.run("RUN-001", clean_snap, {}, knowledge_bundle=bundle)
    assert res.decision == "TRADE_PLAN"
    assert res.frozen_setup is not None
    assert res.frozen_setup.verify_integrity() is True
    assert q_ev7.qsize() == 1

    # TC-F05-A01: Clean-room firewall blocks MacroStateBoard contamination (ERR-F05-001)
    with pytest.raises(ContextContaminationError):
        pipe.run(
            "RUN-CONTAM",
            clean_snap,
            {},
            knowledge_bundle=bundle,
            extra_context={"MacroStateBoard": {"dominant_narrative": "Fed hawkish"}},
        )

    # TC-F05-A03: Fake card_id & mismatched pages rejected by VAL-005
    bad_card = good_setup.model_copy(
        update={"cited_cards": [CardCitation(card_id="CARD-99-99", source_pages="p.999")]}
    )
    v_bad_card = validator.validate(bad_card, clean_snap, knowledge_bundle=bundle)
    assert not v_bad_card.passed
    assert any(i.rule_id == "VAL-005" and i.location == "cited_cards" for i in v_bad_card.issues)

    # TC-F05-B01: Trader's Equation exact Net R:R boundaries (zero commission for exact math)
    # With-trend H2 Bull Flag: 0.99R fails (< 1.0R floor), 1.01R passes (>= 1.0R)
    zero_fee_snap = clean_snap.model_copy(update={"commission_bps": 0.0, "spread_estimate": 0.0})
    wt_rr_fail = good_setup.model_copy(update={"take_profit_1": round(px + 0.99 * risk, 6)})
    wt_rr_ok = good_setup.model_copy(update={"take_profit_1": round(px + 1.01 * risk, 6)})
    assert not validator.validate(wt_rr_fail, zero_fee_snap, knowledge_bundle=bundle).passed
    assert validator.validate(wt_rr_ok, zero_fee_snap, knowledge_bundle=bundle).passed
    # Counter-trend / MTR reversal (~40% win rate): 1.99R fails, 2.01R passes
    mtr_rr_fail = good_setup.model_copy(
        update={"setup_name": "Major Trend Reversal (MTR)", "take_profit_1": round(px + 1.99 * risk, 6)}
    )
    mtr_rr_ok = good_setup.model_copy(
        update={"setup_name": "Major Trend Reversal (MTR)", "take_profit_1": round(px + 2.01 * risk, 6)}
    )
    assert not validator.validate(mtr_rr_fail, zero_fee_snap, knowledge_bundle=bundle).passed
    assert validator.validate(mtr_rr_ok, zero_fee_snap, knowledge_bundle=bundle).passed

    # TC-F05-B02: SPIKE_BULL allows 4.9 ATR stop (<=5.5), BROAD_BULL_CHANNEL rejects 4.0 ATR (>3.8)
    wide_sl_49 = round(px - 4.9 * atr, 4)
    wide_setup = good_setup.model_copy(
        update={"stop_loss": wide_sl_49, "take_profit_1": round(px + 2.5 * 4.9 * atr, 4)}
    )
    spike_snap = clean_snap.model_copy(update={"ltf_market_cycle": "SPIKE_BULL"})
    assert validator.validate(wide_setup, spike_snap, knowledge_bundle=bundle).passed
    assert any(
        i.rule_id == "BPA-EXT-001"
        for i in validator.validate(wide_setup, clean_snap, knowledge_bundle=bundle).issues
    )

    # TC-F05-B03: CROSS-TF-001 + STK-NEV-001 + CODE-09-05 + BPA-NEV-008
    locked_snap = clean_snap.model_copy(
        update={
            "days_to_earnings": 1,
            "is_etf": False,
            "is_endless_pullback": True,
            "htf_anchors": HTFAnchors(
                symbol="NVDA",
                as_of_1d_close_utc=datetime.now(UTC),
                htf_1w_cycle="TIGHT_BEAR_CHANNEL",
                htf_1d_cycle="TIGHT_BEAR_CHANNEL",
                always_in_1d="ALWAYS_IN_SHORT",
                allowed_directions=["SHORT"],
                forbidden_directions=["LONG"],
                anchor_lines=[AnchorLine(kind="1D_EMA20", price=px, label="1D EMA20", priority=1)],
            ),
        }
    )
    v_multi = validator.validate(good_setup, locked_snap, knowledge_bundle=bundle)
    ids = {i.rule_id for i in v_multi.issues}
    assert {"STK-NEV-001", "CROSS-TF-001", "CODE-09-05"}.issubset(ids)
