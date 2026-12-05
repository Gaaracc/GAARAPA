"""Unit tests for F08 (DD-F08): TC-F08-N01..N04, A01, B01, B02 + 20-position SLA (<150ms) + UI-IMG-05."""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from src.chart_renderer import render_invalidation_chart
from src.core.clock import SimulatedClock
from src.core.event_bus import InProcessEventBus
from src.core.events import EarningsSyncedEvent, HighImpactMacroEvent
from src.delivery.formatter import FORBIDDEN_AUTOTRADE_PHRASES
from src.invalidation_monitor import PostEntryInvalidationMonitor
from src.position_store import InMemoryPositionRepository, InvalidCustomEntryPriceError

UTC = timezone.utc


def _make_ohlcv_df(rows: list[tuple[float, float, float, float]], start_utc: datetime) -> pd.DataFrame:
    ts = [start_utc + timedelta(hours=i) for i in range(len(rows))]
    return pd.DataFrame(
        {
            "timestamp": ts,
            "open": [r[0] for r in rows],
            "high": [r[1] for r in rows],
            "low": [r[2] for r in rows],
            "close": [r[3] for r in rows],
            "volume": [1_000_000.0] * len(rows),
        }
    )


async def test_tc_f08_n01_unidirectional_mhl_ladder_advances_silently() -> None:
    """TC-F08-N01: Healthy bull rally forming confirmed higher low raises MHL silently (zero alerts)."""
    t0 = datetime(2026, 11, 20, 14, 0, tzinfo=UTC)
    clock = SimulatedClock(t0)
    bus = InProcessEventBus()
    q_alerts = bus.subscribe("position.invalidation_alert", "test")
    q_state = bus.subscribe("position.state_changed", "test")

    repo = InMemoryPositionRepository()
    mon = PostEntryInvalidationMonitor(repo=repo, event_bus=bus, clock=clock)
    pos = await mon.bind_entry_position(
        rec_id=10,
        symbol="NVDA",
        direction="LONG",
        monitor_timeframe="1H",
        entry_ref_price=100.0,
        initial_invalidation_level=96.0,
        signal_bar_extreme=98.0,
    )

    # Construct clear bull swing: rally to 108 -> pullback swing low at 103 (confirmed with right=2) -> breakout to 114
    rows = [
        (99.0, 100.5, 98.5, 100.2),
        (100.2, 102.0, 100.0, 101.8),
        (101.8, 104.0, 101.5, 103.6),
        (103.6, 106.5, 103.2, 106.0),
        (106.0, 108.0, 105.8, 107.5),  # Prior swing high 108.0
        (107.5, 107.6, 105.0, 105.4),
        (105.4, 105.6, 103.8, 104.2),
        (104.2, 104.5, 103.0, 103.9),  # Swing low L_new = 103.0 (> 96.0)
        (103.9, 106.0, 103.6, 105.8),
        (105.8, 108.2, 105.5, 108.0),
        (108.0, 111.0, 107.8, 110.8),  # Breakout well above 108 + 0.5*ATR
        (110.8, 114.0, 110.5, 113.5),
    ]
    df = _make_ohlcv_df(rows, t0)
    alerts = await mon.evaluate_candle_close("NVDA", "1H", df, bar_close_utc=t0 + timedelta(hours=12))
    assert alerts == []
    assert q_alerts.qsize() == 0
    updated = await repo.get_position(pos.position_id)  # type: ignore[arg-type]
    assert updated is not None
    assert updated.current_major_swing_level == pytest.approx(103.0)
    assert updated.initial_invalidation_level == pytest.approx(96.0)  # Unchanged!
    assert q_state.qsize() == 2  # Initial ACTIVE + MHL update


async def test_tc_f08_n02_bear_body_close_below_mhl_triggers_red_and_renders_ui_img_05(
    tmp_path: Path,
) -> None:
    """TC-F08-N02: Strong bear close below raised MHL triggers INV-LONG-001 (RED), CARD-14-01 [p.31-32], UI-IMG-05, TBL-15 P2."""
    t0 = datetime(2026, 11, 20, 14, 0, tzinfo=UTC)
    clock = SimulatedClock(t0)
    bus = InProcessEventBus()
    q_alerts = bus.subscribe("position.invalidation_alert", "test")

    repo = InMemoryPositionRepository()
    mon = PostEntryInvalidationMonitor(
        repo=repo,
        event_bus=bus,
        clock=clock,
        chart_output_dir=tmp_path,
        chart_renderer_fn=render_invalidation_chart,
    )
    pos = await mon.bind_entry_position(
        rec_id=20,
        symbol="NVDA",
        direction="LONG",
        monitor_timeframe="1H",
        entry_ref_price=132.0,
        initial_invalidation_level=130.40,
        signal_bar_extreme=131.0,
    )
    # Manually raise MHL to 131.80 as if rally already happened
    await repo.update_position_tracking(
        position_id=pos.position_id,  # type: ignore[arg-type]
        current_major_swing_level=131.80,
        stop_zone_touch_count=0,
        bars_since_entry=10,
        last_checked_bar_utc=t0,
    )

    rows = [(132.0 + i * 0.1, 132.5 + i * 0.1, 131.9 + i * 0.1, 132.3 + i * 0.1) for i in range(15)]
    # Final bar B0: strong bear body closing at 131.25 < MHL 131.80
    rows.append((133.20, 133.30, 131.20, 131.25))
    df = _make_ohlcv_df(rows, t0)

    alerts = await mon.evaluate_candle_close("NVDA", "1H", df, bar_close_utc=t0 + timedelta(hours=16))
    assert len(alerts) == 1
    alt = alerts[0]
    assert alt.inv_rule_id == "INV-LONG-001"
    assert alt.severity == "RED"
    assert any(c["card_id"] == "CARD-14-01" and c["pages"] == "p.31-32" for c in alt.cited_cards)
    assert alt.chart_path is not None and Path(alt.chart_path).exists()
    assert Path(alt.chart_path).stat().st_size > 10_000
    assert q_alerts.qsize() == 1
    # Verify atomic P2 AT_LEAST_ONCE outbox & zero unauthorized phrasing
    assert len(repo.outbox) == 1
    ob = next(iter(repo.outbox.values()))
    assert ob.channel_priority == "P2"
    assert ob.delivery_semantics == "AT_LEAST_ONCE"
    for bad in FORBIDDEN_AUTOTRADE_PHRASES:
        assert bad not in alt.evidence_zh


async def test_tc_f08_n03_short_double_stop_zone_touch_triggers_inv_short_005() -> None:
    """TC-F08-N03: 1st touch of short stop zone = shakeout (silent, touch=1); 2nd touch after >=3 bars -> INV-SHORT-005 RED."""
    t0 = datetime(2026, 11, 20, 14, 0, tzinfo=UTC)
    clock = SimulatedClock(t0)
    bus = InProcessEventBus()
    repo = InMemoryPositionRepository()
    mon = PostEntryInvalidationMonitor(repo=repo, event_bus=bus, clock=clock)

    pos = await mon.bind_entry_position(
        rec_id=30,
        symbol="TSLA",
        direction="SHORT",
        monitor_timeframe="1H",
        entry_ref_price=300.0,
        initial_invalidation_level=310.0,
        signal_bar_extreme=306.0,
    )

    base = [(302.0, 303.0, 299.0, 300.0) for _ in range(10)]
    # Bar 1: first probe up to 310.2 then closes back at 306.0 (normal shakeout -> silent, touch=1)
    df1 = _make_ohlcv_df(base + [(304.0, 310.2, 303.5, 306.0)], t0)
    a1 = await mon.evaluate_candle_close("TSLA", "1H", df1, t0 + timedelta(hours=1))
    assert a1 == []
    p1 = await repo.get_position(pos.position_id)  # type: ignore[arg-type]
    assert p1 is not None and p1.stop_zone_touch_count == 1

    # 3 pullback bars away from stop zone
    for step in range(2, 5):
        df_mid = _make_ohlcv_df(base + [(303.0, 304.0, 299.0, 301.0)], t0)
        assert await mon.evaluate_candle_close("TSLA", "1H", df_mid, t0 + timedelta(hours=step)) == []

    # Bar 5 (>=3 bars later): second touch of stop zone 310.1 closing 307.0 -> INV-SHORT-005 RED!
    df2 = _make_ohlcv_df(base + [(304.0, 310.1, 303.8, 307.0)], t0)
    a2 = await mon.evaluate_candle_close("TSLA", "1H", df2, t0 + timedelta(hours=5))
    assert len(a2) == 1
    assert a2[0].inv_rule_id == "INV-SHORT-005"
    assert a2[0].severity == "RED"
    assert any(c["card_id"] == "CARD-38-03" and c["pages"] == "p.147" for c in a2[0].cited_cards)


async def test_tc_f08_n04_macro_shock_and_earnings_proximity_trigger_inv_006() -> None:
    """TC-F08-N04: Impact-5 bearish EV-003 OR days_to_earnings=2 on AAPL LONG triggers INV-LONG-006 RED."""
    t0 = datetime(2026, 11, 20, 14, 0, tzinfo=UTC)
    clock = SimulatedClock(t0)
    bus = InProcessEventBus()
    repo = InMemoryPositionRepository()
    mon = PostEntryInvalidationMonitor(repo=repo, event_bus=bus, clock=clock)

    await mon.bind_entry_position(
        rec_id=40,
        symbol="AAPL",
        direction="LONG",
        monitor_timeframe="1H",
        entry_ref_price=225.0,
        initial_invalidation_level=218.0,
        signal_bar_extreme=221.0,
    )

    # 1) Impact-5 bearish macro event
    macro_alerts = await mon.evaluate_high_impact_macro(
        HighImpactMacroEvent(
            occurred_at_utc=t0,
            macro_event_id=99,
            impact_score=5,
            affected_symbols=["AAPL"],
            direction_by_asset={"us_equity": "BEARISH", "AAPL": "BEARISH"},
            summary_zh="美国核心 CPI 远超预期叠加科技关税升级",
        ),
        latest_prices={"AAPL": 223.5},
    )
    assert len(macro_alerts) == 1
    assert macro_alerts[0].inv_rule_id == "INV-LONG-006"
    assert macro_alerts[0].severity == "RED"

    # 2) Separate AAPL position triggered by earnings <= 2 trading days
    repo2 = InMemoryPositionRepository()
    mon2 = PostEntryInvalidationMonitor(repo=repo2, event_bus=bus, clock=clock)
    await mon2.bind_entry_position(
        rec_id=41,
        symbol="AAPL",
        direction="LONG",
        monitor_timeframe="1H",
        entry_ref_price=225.0,
        initial_invalidation_level=218.0,
        signal_bar_extreme=221.0,
    )
    earn_alerts = await mon2.evaluate_earnings_proximity(
        EarningsSyncedEvent(
            occurred_at_utc=t0,
            symbol="AAPL",
            next_earnings_date_et="2026-11-24",
            timing="AMC",
            days_to_earnings=2,
        ),
        latest_price=224.0,
    )
    assert len(earn_alerts) == 1
    assert earn_alerts[0].inv_rule_id == "INV-LONG-006"
    assert earn_alerts[0].trigger_timeframe == "EARNINGS"


async def test_tc_f08_a01_closed_position_emits_zero_alerts_and_custom_price_bounds() -> None:
    """TC-F08-A01: Closed position emits zero alerts even on crash; custom price >±10% raises ERR-F08-002."""
    t0 = datetime(2026, 11, 20, 14, 0, tzinfo=UTC)
    clock = SimulatedClock(t0)
    bus = InProcessEventBus()
    repo = InMemoryPositionRepository()
    mon = PostEntryInvalidationMonitor(repo=repo, event_bus=bus, clock=clock)

    pos = await mon.bind_entry_position(
        rec_id=50,
        symbol="AMD",
        direction="LONG",
        monitor_timeframe="1H",
        entry_ref_price=150.0,
        initial_invalidation_level=144.0,
        signal_bar_extreme=146.0,
    )
    # Out-of-range custom price (>10% away) raises ERR-F08-002
    with pytest.raises(InvalidCustomEntryPriceError):
        await mon.set_custom_entry_price(50, 175.0)
    # Valid custom price updates actual_entry_price without touching initial_invalidation_level
    upd = await mon.set_custom_entry_price(50, 151.5)
    assert upd.actual_entry_price == pytest.approx(151.5)
    assert upd.initial_invalidation_level == pytest.approx(144.0)

    # Close position -> subsequent crash emits ZERO alerts
    await mon.close_position(pos.position_id)  # type: ignore[arg-type]
    crash_df = _make_ohlcv_df([(150.0, 151.0, 149.0, 150.0)] * 5 + [(149.0, 149.5, 130.0, 131.0)], t0)
    assert await mon.evaluate_candle_close("AMD", "1H", crash_df, t0 + timedelta(hours=1)) == []


async def test_tc_f08_b01_debounce_suppresses_repeat_yellow_but_pierces_orange_and_red() -> None:
    """TC-F08-B01: Repeat YELLOW within 4h suppressed; ORANGE and RED pierce debounce immediately."""
    t0 = datetime(2026, 11, 20, 14, 0, tzinfo=UTC)
    clock = SimulatedClock(t0)
    bus = InProcessEventBus()
    repo = InMemoryPositionRepository()
    mon = PostEntryInvalidationMonitor(repo=repo, event_bus=bus, clock=clock)

    pos = await mon.bind_entry_position(
        rec_id=60,
        symbol="MSFT",
        direction="LONG",
        monitor_timeframe="1H",
        entry_ref_price=420.0,
        initial_invalidation_level=410.0,
        signal_bar_extreme=415.0,
    )
    await repo.update_position_tracking(
        position_id=pos.position_id,  # type: ignore[arg-type]
        current_major_swing_level=410.0,
        stop_zone_touch_count=0,
        bars_since_entry=8,
        last_checked_bar_utc=t0 - timedelta(hours=1),
    )

    # 1) Stalling 6 bars -> triggers INV-LONG-005 YELLOW
    stall_rows = [(420.0, 422.0, 418.0, 421.0)] * 10 + [(420.5, 421.0, 419.8, 420.2)] * 6
    a1 = await mon.evaluate_candle_close("MSFT", "1H", _make_ohlcv_df(stall_rows, t0), t0)
    assert len(a1) == 1 and a1[0].severity == "YELLOW"

    # 2) 1h later, same YELLOW stalling -> SUPPRESSED by 4h debounce!
    clock.advance(hours=1)
    a2 = await mon.evaluate_candle_close("MSFT", "1H", _make_ohlcv_df(stall_rows, t0), clock.now_utc())
    assert a2 == []

    # 3) 2h later, 10 bars below EMA20 AND hard close below 410 -> ORANGE (INV-LONG-003) & RED (INV-LONG-001) pierce!
    clock.advance(hours=1)
    down_rows = [(425.0, 426.0, 424.0, 425.0)] * 10 + [
        (417.0 - i * 0.5, 417.5 - i * 0.5, 415.5 - i * 0.5, 416.0 - i * 0.5) for i in range(9)
    ] + [(412.0, 412.2, 408.0, 408.5)]
    a3 = await mon.evaluate_candle_close("MSFT", "1H", _make_ohlcv_df(down_rows, t0), clock.now_utc())
    sevs = {a.severity for a in a3}
    assert "RED" in sevs
    assert "ORANGE" in sevs


async def test_tc_f08_b02_wick_pierce_recovers_above_mhl_no_false_red_and_20_pos_sla() -> None:
    """TC-F08-B02: Long lower wick below MHL closing strongly above MHL does NOT fire INV-LONG-001; 20 positions <150ms."""
    t0 = datetime(2026, 11, 20, 14, 0, tzinfo=UTC)
    clock = SimulatedClock(t0)
    bus = InProcessEventBus()
    repo = InMemoryPositionRepository()
    mon = PostEntryInvalidationMonitor(repo=repo, event_bus=bus, clock=clock)

    pos = await mon.bind_entry_position(
        rec_id=70,
        symbol="META",
        direction="LONG",
        monitor_timeframe="1H",
        entry_ref_price=580.0,
        initial_invalidation_level=570.0,
        signal_bar_extreme=575.0,
    )
    # Wick drops to 567.0 (< 570.0) but closes strongly back at 578.0 (> 570.0)
    rows = [(579.0, 581.0, 578.0, 580.0)] * 15 + [(576.0, 579.0, 567.0, 578.0)]
    df = _make_ohlcv_df(rows, t0)
    alerts = await mon.evaluate_candle_close("META", "1H", df, t0 + timedelta(hours=1))
    assert alerts == []
    updated = await repo.get_position(pos.position_id)  # type: ignore[arg-type]
    assert updated is not None and updated.stop_zone_touch_count == 1

    # SLA benchmark: 20 active positions full check <= 150ms
    repo20 = InMemoryPositionRepository()
    mon20 = PostEntryInvalidationMonitor(repo=repo20, event_bus=bus, clock=clock)
    for i in range(20):
        await mon20.bind_entry_position(
            rec_id=100 + i,
            symbol="SPY",
            direction="LONG",
            monitor_timeframe="1H",
            entry_ref_price=580.0,
            initial_invalidation_level=560.0,
            signal_bar_extreme=570.0,
        )
    df60 = _make_ohlcv_df(
        [(580.0 + k * 0.1, 581.0 + k * 0.1, 579.5 + k * 0.1, 580.5 + k * 0.1) for k in range(60)],
        t0,
    )
    t_start = time.perf_counter()
    await mon20.evaluate_candle_close("SPY", "1H", df60, t0 + timedelta(hours=2))
    elapsed_ms = (time.perf_counter() - t_start) * 1000.0
    assert elapsed_ms < 150.0, f"20-position check took {elapsed_ms:.2f}ms (SLA <= 150ms)"
