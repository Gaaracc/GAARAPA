"""Unit tests for W3-04 P1 Batch Compiled CODE-* Rules (Layer-1 + Layer-3)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

from src.bpa_engine import analyze_bpa_structure
from src.schemas import AnchorLine, HTFAnchors, PurePASetup
from src.validator import AlBrooksHardValidator, load_valid_rule_ids

UTC = timezone.utc


def _df_from_ohlc(rows: list[tuple[float, float, float, float]]) -> pd.DataFrame:
    t0 = datetime(2026, 10, 1, 13, 30, tzinfo=UTC)
    return pd.DataFrame(
        {
            "bar_close_utc": [t0 + timedelta(hours=i) for i in range(len(rows))],
            "open": [r[0] for r in rows],
            "high": [r[1] for r in rows],
            "low": [r[2] for r in rows],
            "close": [r[3] for r in rows],
            "volume": [1_000_000.0] * len(rows),
        }
    )


def _make_validator() -> AlBrooksHardValidator:
    rules = load_valid_rule_ids(Path("rules/al_brooks_core.md"))
    return AlBrooksHardValidator(valid_rule_ids=rules)


def test_p1_code_16_02_tsla_channel_overshoot_vacuum_blocks_short_chase() -> None:
    """CODE-16-02 / CARD-16-01: 1H Surprise bear bar smashing below 1D ChLo triggers CHANNEL_OVERSHOOT_VACUUM_BEAR and blocks SHORT chase."""
    # Steady bear drift from 320 down to 300, then final surprise bar smashes far below 1D ChLo=298.0 down to 290.0
    rows = []
    price = 320.0
    for i in range(55):
        o = price
        c = price - 0.35 + (0.20 if i % 4 == 0 else 0.0)
        h = max(o, c) + 0.6
        l = min(o, c) - 0.6
        rows.append((o, h, l, c))
        price = c
    # Final huge bear surprise bar smashing below 1D channel lower rail (298.0)
    rows.append((price, price + 0.2, price - 8.5, price - 8.0))
    df = _df_from_ohlc(rows)

    anchors = HTFAnchors(
        symbol="TSLA",
        as_of_1d_close_utc="2026-10-03T20:00:00+00:00",
        htf_1w_cycle="TRADING_RANGE",
        htf_1d_cycle="BROAD_BEAR_CHANNEL",
        always_in_1d="ALWAYS_IN_SHORT",
        allowed_directions=["SHORT"],
        forbidden_directions=[],
        anchor_lines=[AnchorLine(label="1D_ChLo", price=price - 1.5, source_tf="1D", kind="1D_CHANNEL_LOWER")],
    )
    snap = analyze_bpa_structure(df, df, symbol="TSLA", htf_timeframe="1D", ltf_timeframe="1H", htf_anchors=anchors)
    assert "CHANNEL_OVERSHOOT_VACUUM_BEAR" in snap.active_flags
    assert "SURPRISE_BAR" in snap.active_flags

    # Chasing SHORT STOP below the overshoot vacuum bar MUST be vetoed by CODE-16-02!
    b0 = snap.recent_bars[-1]
    setup = PurePASetup(
        has_valid_setup=True,
        market_cycle_assessment=snap.ltf_market_cycle,
        always_in_assessment=snap.always_in,
        direction="SHORT",
        trade_style="SWING",
        setup_name="Surprise Bear Channel Breakdown Chase",
        signal_bar_label="B0",
        entry_type="STOP",
        entry_price=b0.low - 0.1,
        stop_loss=b0.high + 0.2,
        take_profit_1=b0.low - 25.0,
        invalidation_condition=f"上破 {b0.high + 0.2:.2f} 失效",
        matched_rule_ids=["BPA-ENT-002"],
        rationale_zh="大阴线砸穿1D通道下轨追空。",
    )
    res = _make_validator().validate(setup, snap)
    assert not res.passed
    assert any(i.rule_id == "CODE-16-02" for i in res.issues)


def test_p1_code_15_03_give_up_3bar_and_code_17_02_first_mc_break() -> None:
    """CODE-15-03 (Give-up 3-Bar + MM) & CODE-17-02 (First Micro-Channel Break)."""
    # Sideways base then 3 consecutive strong bull give-up bars
    rows = [(100.0, 101.0, 99.5, 100.2) for _ in range(30)]
    rows.extend(
        [
            (100.2, 102.6, 100.1, 102.4),
            (102.4, 105.0, 102.3, 104.8),
            (104.8, 107.6, 104.7, 107.4),
        ]
    )
    df = _df_from_ohlc(rows)
    snap = analyze_bpa_structure(df, df, symbol="NVDA", htf_timeframe="1D", ltf_timeframe="1H")
    assert "GIVE_UP_3BAR_BULL" in snap.active_flags
    assert "CLOSE_BREAK_GE_20_BULL" in snap.active_flags
    assert any(m.name == "GIVE_UP_3BAR_BULL_MM" for m in snap.measured_moves)

    # Append 1 pullback bar breaking prior bar's low after bull micro-channel -> FIRST_MC_BREAK_BUY
    rows_mc = rows + [(107.4, 107.5, 104.0, 106.5)]
    df_mc = _df_from_ohlc(rows_mc)
    snap_mc = analyze_bpa_structure(df_mc, df_mc, symbol="NVDA", htf_timeframe="1D", ltf_timeframe="1H")
    assert "FIRST_MC_BREAK_BUY" in snap_mc.active_flags


def test_p1_code_14_03_bad_wedge_continuation_and_code_15_05_weak_bo_validator() -> None:
    """CODE-14-03 (forbid counter-trend Wedge in tight trend) & CODE-15-05 (weak breakout wick guard)."""
    rows = [(100.0 + i * 0.6, 100.9 + i * 0.6, 99.8 + i * 0.6, 100.7 + i * 0.6) for i in range(40)]
    df = _df_from_ohlc(rows)
    snap = analyze_bpa_structure(df, df, symbol="SPY", htf_timeframe="1D", ltf_timeframe="1H")
    snap_wedge = snap.model_copy(
        update={
            "always_in": "ALWAYS_IN_LONG",
            "active_flags": list(set(snap.active_flags + ["BAD_WEDGE_CONTINUATION", "WEAK_BO_EXPECT_DEEP_PB_10BAR_TR"])),
        }
    )
    v = _make_validator()

    # Counter-trend wedge top SHORT rejected by CODE-14-03
    wedge_short = PurePASetup(
        has_valid_setup=True,
        market_cycle_assessment="TIGHT_BULL_CHANNEL",
        always_in_assessment="ALWAYS_IN_LONG",
        direction="SHORT",
        trade_style="SWING",
        setup_name="Wedge Top Reversal Short",
        signal_bar_label="B0",
        entry_type="STOP",
        entry_price=snap.current_price,
        stop_loss=snap.current_price + 1.5,
        take_profit_1=snap.current_price - 4.0,
        invalidation_condition="上破前高 126.0 失效",
        matched_rule_ids=["BPA-ENT-004"],
        rationale_zh="强多头窄通道内逆势楔形顶做空。",
    )
    r1 = v.validate(wedge_short, snap_wedge)
    assert any(i.rule_id == "CODE-14-03" for i in r1.issues)

    # Weak breakout chase LONG rejected by CODE-15-05
    weak_bo = PurePASetup(
        has_valid_setup=True,
        market_cycle_assessment="BROAD_BULL_CHANNEL",
        always_in_assessment="ALWAYS_IN_LONG",
        direction="LONG",
        trade_style="SWING",
        setup_name="Breakout Chase",
        signal_bar_label="B0",
        entry_type="STOP",
        entry_price=snap.current_price,
        stop_loss=snap.current_price - 1.5,
        take_profit_1=snap.current_price + 4.0,
        invalidation_condition="跌破 122.0 失效",
        matched_rule_ids=["BPA-ENT-002"],
        rationale_zh="长上影弱突破直接追多。",
    )
    r2 = v.validate(weak_bo, snap_wedge)
    assert any(i.rule_id == "CODE-15-05" for i in r2.issues)
