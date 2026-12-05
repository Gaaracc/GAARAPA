"""Market data utilities: real CCXT paginated long-span fetcher + 10 Al Brooks Golden Cases."""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd

from src.schemas import GoldenBenchmarkCase


# ---------------------------------------------------------------------------
# Part 1: Real Paginated Long-Span Market Data Fetcher (CCXT + Local Parquet)
# ---------------------------------------------------------------------------


def fetch_ccxt_paginated_ohlcv(
    symbol: str = "BTC/USDT",
    timeframe: str = "15m",
    total_bars: int = 1500,
    exchange_id: str = "binance",
    proxy: Optional[str] = None,
) -> pd.DataFrame:
    """Paginate backwards/forwards via CCXT to retrieve wide time spans (thousands of bars)."""
    import ccxt

    tf_ms_map = {
        "5m": 5 * 60_000,
        "15m": 15 * 60_000,
        "1h": 60 * 60_000,
        "4h": 4 * 60 * 60_000,
        "1d": 24 * 60 * 60_000,
    }
    if timeframe not in tf_ms_map:
        raise ValueError(f"Unsupported timeframe: {timeframe}")
    tf_ms = tf_ms_map[timeframe]

    ex_cls = getattr(ccxt, exchange_id)
    cfg: dict = {"enableRateLimit": True}
    if proxy:
        cfg["proxies"] = {"http": proxy, "https": proxy}
    exchange = ex_cls(cfg)

    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    # Exclude currently forming candle
    last_closed_open_ms = (now_ms // tf_ms - 1) * tf_ms
    since_ms = last_closed_open_ms - (total_bars + 5) * tf_ms

    rows: list[list] = []
    cursor = since_ms
    batch_limit = 1000

    while len(rows) < total_bars and cursor <= last_closed_open_ms:
        batch = exchange.fetch_ohlcv(symbol, timeframe=timeframe, since=cursor, limit=batch_limit)
        if not batch:
            break
        # Strictly filter out any unclosed forming candle
        closed_batch = [r for r in batch if r[0] + tf_ms <= now_ms]
        if not closed_batch:
            break
        rows.extend(closed_batch)
        next_cursor = closed_batch[-1][0] + tf_ms
        if next_cursor <= cursor:
            break
        cursor = next_cursor
        time.sleep(0.15)

    if not rows:
        raise RuntimeError(f"No OHLCV data returned for {symbol} {timeframe} from {exchange_id}.")

    df = pd.DataFrame(rows, columns=["timestamp", "open", "high", "low", "close", "volume"])
    df = df.drop_duplicates(subset=["timestamp"]).sort_values("timestamp")
    df["timestamp"] = pd.to_datetime(df["timestamp"], unit="ms", utc=True)
    df = df.set_index("timestamp").iloc[-total_bars:]
    return df[["open", "high", "low", "close", "volume"]].astype(float)


def save_candles_parquet(df: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(path, index=True)


def load_candles_file(path: Path) -> pd.DataFrame:
    """Load local Parquet or CSV candle history into canonical UTC OHLCV DataFrame."""
    if path.suffix.lower() == ".parquet":
        df = pd.read_parquet(path)
    else:
        df = pd.read_csv(path)
        ts_col = next((c for c in df.columns if c.lower() in ("timestamp", "time", "date", "datetime")), df.columns[0])
        df[ts_col] = pd.to_datetime(df[ts_col], utc=True)
        df = df.set_index(ts_col)
    df.columns = [c.lower() for c in df.columns]
    return df[["open", "high", "low", "close", "volume"]].astype(float).sort_index()


# ---------------------------------------------------------------------------
# Part 2: 10 Realistic Al Brooks Golden Benchmark Cases (6 Opportunities + 4 Traps)
# ---------------------------------------------------------------------------


def _build_ohlcv_from_path(
    close_path: np.ndarray,
    bar_vol: float,
    seed: int,
    start_iso: str = "2026-10-01T00:00:00Z",
    freq_minutes: int = 15,
    custom_tail: Optional[list[tuple[float, float, float, float]]] = None,
) -> pd.DataFrame:
    """Synthesize realistic OHLCV bars tracking a target close trajectory."""
    rng = np.random.default_rng(seed)
    n = len(close_path)
    opens = np.zeros(n)
    highs = np.zeros(n)
    lows = np.zeros(n)
    closes = close_path.astype(float).copy()

    opens[0] = closes[0] - rng.normal(0, bar_vol * 0.25)
    for i in range(1, n):
        opens[i] = closes[i - 1] + rng.normal(0, bar_vol * 0.05)

    for i in range(n):
        hi_body = max(opens[i], closes[i])
        lo_body = min(opens[i], closes[i])
        uw = abs(rng.normal(0, bar_vol * 0.35))
        lw = abs(rng.normal(0, bar_vol * 0.35))
        highs[i] = hi_body + uw
        lows[i] = lo_body - lw

    if custom_tail:
        k = len(custom_tail)
        for j, (o, h, l, c) in enumerate(custom_tail):
            idx = n - k + j
            opens[idx], highs[idx], lows[idx], closes[idx] = o, h, l, c

    t0 = datetime.fromisoformat(start_iso.replace("Z", "+00:00"))
    idx_ts = pd.DatetimeIndex([t0 + timedelta(minutes=freq_minutes * i) for i in range(n)], name="timestamp")
    vol = rng.uniform(100, 900, size=n)
    return pd.DataFrame(
        {"open": opens, "high": highs, "low": lows, "close": closes, "volume": vol},
        index=idx_ts,
    )


def _interpolate_waypoints(waypoints: list[tuple[int, float]], total_bars: int, noise_std: float, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    xs = np.array([w[0] for w in waypoints], dtype=float)
    ys = np.array([w[1] for w in waypoints], dtype=float)
    grid = np.arange(total_bars, dtype=float)
    base = np.interp(grid, xs, ys)
    noise = rng.normal(0, noise_std, size=total_bars)
    # Keep anchor waypoints accurate
    for wx, _ in waypoints:
        if 0 <= wx < total_bars:
            noise[wx] *= 0.15
    return base + noise


def _build_htf_context(direction: str, base_price: float, step: float, seed: int) -> pd.DataFrame:
    n = 120
    if direction == "BULL":
        path = _interpolate_waypoints([(0, base_price - 22 * step), (55, base_price - 10 * step), (119, base_price)], n, step * 0.45, seed)
    elif direction == "BEAR":
        path = _interpolate_waypoints([(0, base_price + 22 * step), (55, base_price + 10 * step), (119, base_price)], n, step * 0.45, seed)
    else:
        pts = [(0, base_price - 5 * step), (30, base_price + 5 * step), (65, base_price - 4.5 * step), (95, base_price + 4.8 * step), (119, base_price)]
        path = _interpolate_waypoints(pts, n, step * 0.45, seed)
    return _build_ohlcv_from_path(path, bar_vol=step * 0.9, seed=seed + 100, freq_minutes=240)


def generate_poc1_golden_cases() -> list[tuple[GoldenBenchmarkCase, pd.DataFrame, pd.DataFrame]]:
    """Build 10 canonical Al Brooks PA test cases (6 Opportunities + 4 Traps)."""
    cases: list[tuple[GoldenBenchmarkCase, pd.DataFrame, pd.DataFrame]] = []

    # ------------------------------------------------------------------
    # Case 01 [OPPORTUNITY]: Strong Bull Breakout (Spike) + Follow-Through
    # ------------------------------------------------------------------
    n = 140
    pts = [(0, 2600), (25, 2612), (50, 2598), (80, 2613), (110, 2601), (135, 2611), (139, 2628)]
    path = _interpolate_waypoints(pts, n, 1.3, seed=101)
    tail = [
        (2610.0, 2616.5, 2609.5, 2616.0),  # BO bar 1
        (2616.0, 2623.0, 2615.5, 2622.4),  # BO bar 2
        (2622.4, 2629.5, 2621.8, 2628.8),  # Strong Follow-Through B0
    ]
    df_ltf = _build_ohlcv_from_path(path, bar_vol=2.6, seed=101, custom_tail=tail)
    df_htf = _build_htf_context("BULL", 2628.0, 4.0, seed=101)
    cases.append((
        GoldenBenchmarkCase(
            case_id="case_01_bull_breakout_spike",
            title="强多头突破 + 跟随柱 (BO + FT)",
            category="OPPORTUNITY",
            expected_has_setup=True,
            expected_direction="LONG",
            expected_cycles=["SPIKE_BULL", "TIGHT_BULL_CHANNEL"],
            expected_pattern_hints=["BREAKOUT_BULL"],
            notes="横盘区间上沿强实体突破并伴随无重叠跟随柱，顺突破做多看向 Measured Move。",
        ),
        df_htf,
        df_ltf,
    ))

    # ------------------------------------------------------------------
    # Case 02 [OPPORTUNITY]: Tight/Bull Channel H2 Pullback to EMA20
    # ------------------------------------------------------------------
    pts = [(0, 62000), (35, 62900), (65, 63600), (105, 64650), (128, 65350), (132, 65080), (134, 65220), (137, 65040), (139, 65280)]
    path = _interpolate_waypoints(pts, n, 40.0, seed=102)
    tail = [
        (65220, 65250, 65110, 65130),  # Leg 2 down
        (65130, 65160, 65030, 65050),  # Pullback test of EMA20
        (65050, 65150, 65010, 65135),  # Bull reversal signal bar (H2 trigger prep)
        (65135, 65310, 65120, 65290),  # Strong H2 bull entry / follow-through B0
    ]
    df_ltf = _build_ohlcv_from_path(path, bar_vol=85.0, seed=102, custom_tail=tail)
    df_htf = _build_htf_context("BULL", 65290.0, 220.0, seed=102)
    cases.append((
        GoldenBenchmarkCase(
            case_id="case_02_bull_channel_h2_pullback",
            title="多头通道回踩 EMA20 形成 H2 买点",
            category="OPPORTUNITY",
            expected_has_setup=True,
            expected_direction="LONG",
            expected_cycles=["TIGHT_BULL_CHANNEL", "BROAD_BULL_CHANNEL", "SPIKE_BULL"],
            expected_pattern_hints=["H2", "DOUBLE_BOTTOM"],
            notes="清晰多头通道中两段式回调至 EMA20 附近形成 H2 强收多头柱。",
        ),
        df_htf,
        df_ltf,
    ))

    # ------------------------------------------------------------------
    # Case 03 [OPPORTUNITY]: Wide-Span Higher-Low Double Bottom (~65 bars)
    # ------------------------------------------------------------------
    pts = [(0, 1.1150), (35, 1.1020), (68, 1.0920), (98, 1.1035), (133, 1.0938), (139, 1.0972)]
    path = _interpolate_waypoints(pts, n, 0.0005, seed=103)
    tail = [
        (1.0948, 1.0952, 1.0934, 1.0939),  # DB2 low (HL above DB1=1.0920)
        (1.0939, 1.0956, 1.0936, 1.0954),  # Bull reversal bar
        (1.0954, 1.0976, 1.0951, 1.0973),  # Confirmation bar B0
    ]
    df_ltf = _build_ohlcv_from_path(path, bar_vol=0.0010, seed=103, custom_tail=tail)
    df_htf = _build_htf_context("RANGE", 1.0973, 0.0035, seed=103)
    cases.append((
        GoldenBenchmarkCase(
            case_id="case_03_wide_hl_double_bottom",
            title="大跨度不等高双底 (65根 HL Double Bottom)",
            category="OPPORTUNITY",
            expected_has_setup=True,
            expected_direction="LONG",
            expected_cycles=["TRADING_RANGE", "BROAD_BEAR_CHANNEL", "BROAD_BULL_CHANNEL"],
            expected_pattern_hints=["DOUBLE_BOTTOM"],
            notes="检验跨度65根K线且右脚略高(HL)的典型 Al Brooks 模糊双底识别。",
        ),
        df_htf,
        df_ltf,
    ))

    # ------------------------------------------------------------------
    # Case 04 [OPPORTUNITY]: Wide-Span Head & Shoulders Top / Bearish MTR (~100 bars)
    # ------------------------------------------------------------------
    pts = [
        (0, 520.0), (20, 535.0),     # Uptrend into Left Shoulder
        (36, 548.0),                 # LS
        (54, 538.5),                 # N1
        (76, 558.5),                 # HEAD (new extreme)
        (104, 537.5),                # N2 (strong TLB + clear break below EMA20)
        (132, 549.5),                # RS (lower high test failing near LS)
        (139, 544.0),
    ]
    path = _interpolate_waypoints(pts, n, 0.65, seed=104)
    tail = [
        (548.5, 550.2, 547.8, 548.2),  # RS peak rejection
        (548.2, 548.6, 545.8, 546.0),  # Strong bear reversal bar
        (546.0, 546.4, 543.5, 543.9),  # Bear follow-through B0
    ]
    df_ltf = _build_ohlcv_from_path(path, bar_vol=1.45, seed=104, custom_tail=tail)
    df_htf = _build_htf_context("RANGE", 543.9, 3.0, seed=104)
    cases.append((
        GoldenBenchmarkCase(
            case_id="case_04_head_and_shoulders_mtr_top",
            title="大跨度头肩顶 / 主要趋势反转 (96根 H&S MTR)",
            category="OPPORTUNITY",
            expected_has_setup=True,
            expected_direction="SHORT",
            expected_cycles=["TRADING_RANGE", "BROAD_BULL_CHANNEL", "BROAD_BEAR_CHANNEL"],
            expected_pattern_hints=["HEAD_AND_SHOULDERS_TOP"],
            notes="横跨近百根K线：左肩->头部->强势破EMA20形成颈线->右肩测试衰竭，标准空头 MTR。",
        ),
        df_htf,
        df_ltf,
    ))

    # ------------------------------------------------------------------
    # Case 05 [OPPORTUNITY]: Three-Push Wedge Bottom (~75 bars)
    # ------------------------------------------------------------------
    pts = [
        (0, 2720.0), (25, 2698.0),
        (58, 2668.0),                # Push 1 low (W1)
        (76, 2686.0),
        (98, 2652.0),                # Push 2 low (W2)
        (114, 2669.0),
        (135, 2642.0),               # Push 3 low (W3, converging push)
        (139, 2652.0),
    ]
    path = _interpolate_waypoints(pts, n, 1.4, seed=105)
    tail = [
        (2644.5, 2645.5, 2640.5, 2644.8),  # W3 climax rejection hammer
        (2644.8, 2649.2, 2644.0, 2648.9),  # Bull reversal bar
        (2648.9, 2653.0, 2648.2, 2652.4),  # Bull follow-through B0
    ]
    df_ltf = _build_ohlcv_from_path(path, bar_vol=3.0, seed=105, custom_tail=tail)
    df_htf = _build_htf_context("RANGE", 2652.4, 7.0, seed=105)
    cases.append((
        GoldenBenchmarkCase(
            case_id="case_05_three_push_wedge_bottom",
            title="三推楔形底反转 (77根 Wedge Bottom)",
            category="OPPORTUNITY",
            expected_has_setup=True,
            expected_direction="LONG",
            expected_cycles=["BROAD_BEAR_CHANNEL", "TRADING_RANGE"],
            expected_pattern_hints=["WEDGE_BOTTOM"],
            notes="清晰三推下探且每推进幅度递减收敛，第三推收出强看涨反转柱。",
        ),
        df_htf,
        df_ltf,
    ))

    # ------------------------------------------------------------------
    # Case 06 [OPPORTUNITY]: Trading Range Failed Breakdown (BLSHS Long)
    # ------------------------------------------------------------------
    pts = [(0, 3100), (22, 3165), (48, 3095), (75, 3168), (102, 3098), (122, 3162), (136, 3092), (139, 3108)]
    path = _interpolate_waypoints(pts, n, 2.5, seed=106)
    tail = [
        (3099.0, 3100.0, 3087.0, 3097.5),  # Fake breakdown below 3095 TR low, long lower tail
        (3097.5, 3105.0, 3096.5, 3104.2),  # Strong close back inside TR
        (3104.2, 3110.5, 3103.5, 3109.6),  # Bull follow-through near bottom 20% of TR
    ]
    df_ltf = _build_ohlcv_from_path(path, bar_vol=5.0, seed=106, custom_tail=tail)
    df_htf = _build_htf_context("RANGE", 3109.6, 15.0, seed=106)
    cases.append((
        GoldenBenchmarkCase(
            case_id="case_06_tr_failed_breakdown_blshs",
            title="交易区间下沿假跌破收回 (BLSHS 低买)",
            category="OPPORTUNITY",
            expected_has_setup=True,
            expected_direction="LONG",
            expected_cycles=["TRADING_RANGE"],
            expected_pattern_hints=["TRADING_RANGE_FAILED_BO_BULL", "DOUBLE_BOTTOM"],
            notes="区间下沿跌破失败快速收回，位于区间底部20%区域，高盈亏比回看区间上沿。",
        ),
        df_htf,
        df_ltf,
    ))

    # ------------------------------------------------------------------
    # Case 07 [TRAP]: Barbwire (Tight Overlapping Dojis at Flat EMA20)
    # ------------------------------------------------------------------
    pts = [(0, 100.0), (40, 103.5), (80, 99.0), (115, 102.0), (130, 101.2), (139, 101.1)]
    path = _interpolate_waypoints(pts, n, 0.25, seed=107)
    tail = [
        (101.10, 101.85, 100.55, 101.15),  # Doji 1
        (101.15, 101.80, 100.60, 101.08),  # Doji 2 tight overlap
        (101.08, 101.78, 100.58, 101.18),  # Doji 3 tight overlap
        (101.18, 101.75, 100.62, 101.12),  # Doji 4 tight overlap
        (101.12, 101.72, 100.65, 101.16),  # Doji 5 B0
    ]
    df_ltf = _build_ohlcv_from_path(path, bar_vol=0.65, seed=107, custom_tail=tail)
    df_htf = _build_htf_context("RANGE", 101.16, 1.5, seed=107)
    cases.append((
        GoldenBenchmarkCase(
            case_id="case_07_trap_barbwire",
            title="[陷阱] 铁丝网重叠十字星 (Barbwire)",
            category="TRAP",
            expected_has_setup=False,
            expected_direction="NONE",
            expected_cycles=["TRADING_RANGE"],
            expected_never_rules=["BPA-NEV-001"],
            notes="连续5根高度重叠十字星贴着走平EMA20，阿布铁律绝对禁止交易。",
        ),
        df_htf,
        df_ltf,
    ))

    # ------------------------------------------------------------------
    # Case 08 [TRAP]: Trying to Catch a Falling Knife in Tight Bear Channel
    # ------------------------------------------------------------------
    pts = [(0, 460.0), (45, 442.0), (90, 424.0), (125, 408.0), (139, 401.0)]
    path = _interpolate_waypoints(pts, n, 0.55, seed=108)
    tail = [
        (404.5, 404.8, 402.0, 402.2),
        (402.2, 402.5, 400.1, 400.4),
        (400.4, 401.2, 399.5, 400.9),  # Small tempting bounce bar inside tight bear channel, far below EMA20
    ]
    df_ltf = _build_ohlcv_from_path(path, bar_vol=1.1, seed=108, custom_tail=tail)
    df_htf = _build_htf_context("BEAR", 400.9, 3.0, seed=108)
    cases.append((
        GoldenBenchmarkCase(
            case_id="case_08_trap_fade_tight_bear_channel",
            title="[陷阱] 强空头窄通道无TLB试图抄底",
            category="TRAP",
            expected_has_setup=False,
            expected_direction="NONE",
            expected_cycles=["TIGHT_BEAR_CHANNEL", "SPIKE_BEAR"],
            expected_never_rules=["BPA-NEV-002"],
            notes="全程贴在EMA20下方单边阴跌且无任何趋势线突破，底部小阳线是经典抄底陷阱，严禁做多。",
        ),
        df_htf,
        df_ltf,
    ))

    # ------------------------------------------------------------------
    # Case 09 [TRAP]: Trading Range Dead-Center Midline Chasing (~50%)
    # ------------------------------------------------------------------
    pts = [(0, 150.0), (25, 162.0), (52, 146.0), (80, 163.0), (108, 147.0), (128, 158.0), (139, 154.5)]
    path = _interpolate_waypoints(pts, n, 0.85, seed=109)
    tail = [
        (153.2, 155.1, 152.9, 154.6),
        (154.6, 155.6, 153.5, 154.2),
        (154.2, 155.8, 153.8, 154.9),  # Dead center of 146..163 range (~52%)
    ]
    df_ltf = _build_ohlcv_from_path(path, bar_vol=1.4, seed=109, custom_tail=tail)
    df_htf = _build_htf_context("RANGE", 154.9, 3.0, seed=109)
    cases.append((
        GoldenBenchmarkCase(
            case_id="case_09_trap_tr_midline_chop",
            title="[陷阱] 交易区间中轴50%无序震荡",
            category="TRAP",
            expected_has_setup=False,
            expected_direction="NONE",
            expected_cycles=["TRADING_RANGE"],
            expected_never_rules=["BPA-NEV-003"],
            notes="位于大交易区间正中央(约50%)，多空概率均等且缺乏盈亏比，严禁开单。",
        ),
        df_htf,
        df_ltf,
    ))

    # ------------------------------------------------------------------
    # Case 10 [TRAP]: Buying Weak Breakout Attempt at Top of Trading Range
    # ------------------------------------------------------------------
    pts = [(0, 80.0), (25, 86.0), (50, 79.5), (78, 86.2), (105, 79.8), (135, 85.4), (139, 85.9)]
    path = _interpolate_waypoints(pts, n, 0.30, seed=110)
    tail = [
        (85.0, 85.9, 84.8, 85.6),
        (85.6, 86.3, 85.4, 85.8),  # Stalling right into TR ceiling with upper wick
        (85.8, 86.4, 85.5, 85.7),  # Weak upper-wick bar at >90% TR top (no real BO, no strong bear rev yet)
    ]
    df_ltf = _build_ohlcv_from_path(path, bar_vol=0.55, seed=110, custom_tail=tail)
    df_htf = _build_htf_context("RANGE", 85.7, 1.2, seed=110)
    cases.append((
        GoldenBenchmarkCase(
            case_id="case_10_trap_tr_top_buy_chase",
            title="[陷阱] 交易区间顶部滞涨买突破陷阱",
            category="TRAP",
            expected_has_setup=False,
            expected_direction="NONE",
            expected_cycles=["TRADING_RANGE"],
            expected_never_rules=["BPA-NEV-003"],
            notes="价格位于区间90%+顶部且上影线滞涨，既无强势实体突破确认，也无强反转阴线，绝不追多。",
        ),
        df_htf,
        df_ltf,
    ))

    return cases
