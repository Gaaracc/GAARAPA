"""F08: 0-Token Post-Entry Structural Invalidation Monitor (INV-LONG/SHORT-001..006).

Strict Product & Risk Boundaries (DD-F08 §1.2):
- NEVER places broker orders, NEVER issues auto-SL/auto-TP/auto-breakeven commands.
- ONLY tracks Al Brooks structural health after user clicks `[✅ 我已入场]` and stops on
  `[🏁 我已平仓]`.
- Unidirectional dynamic MHL/MLH ladder progression (CODE-13-02, CODE-46-01).
- First stop-zone pullback test is recognized as normal shakeout (CODE-38-02), avoiding panic;
  second retest after >=3 bars separation immediately triggers RED `INV-SHORT-005` / symmetric RED.
- 4-hour debounce matrix (D1..D4): suppresses duplicate same/lower severity while ALWAYS piercing
  upgrades (`YELLOW -> ORANGE -> RED`) and deeper RED breakdowns on a new bar.
- Atomic commit to TBL-11 + TBL-15 (`P2 / AT_LEAST_ONCE`) + `EV-010`; chart render errors
  degrade cleanly to text-only alert (ERR-F08-004) without delaying risk notification.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

import numpy as np
import pandas as pd

from src.bpa_engine import compute_atr, compute_ema
from src.core.clock import Clock, SystemClock
from src.core.event_bus import EventBus
from src.core.events import (
    EarningsSyncedEvent,
    HighImpactMacroEvent,
    PositionInvalidationAlertEvent,
    PositionStateChangedEvent,
    SystemHealthAlertEvent,
)
from src.position_store import (
    AlertSeverity,
    AlertTriggerTF,
    InvalidationAlertRecord,
    PositionRepository,
    TrackedPosition,
)
from src.storage.repositories import OutboxItem

logger = logging.getLogger(__name__)
UTC = timezone.utc

SEVERITY_RANK: dict[AlertSeverity, int] = {"YELLOW": 1, "ORANGE": 2, "RED": 3}

RULE_CITATIONS: dict[str, list[dict[str, str]]] = {
    "INV-LONG-001": [
        {"card_id": "CARD-14-01", "pages": "p.31-32"},
        {"card_id": "CARD-25-02", "pages": "p.116"},
        {"card_id": "CARD-43-06", "pages": "p.169"},
    ],
    "INV-LONG-002": [
        {"card_id": "CARD-13-03", "pages": "p.28"},
        {"card_id": "CARD-22-10", "pages": "p.103"},
        {"card_id": "CARD-38-02", "pages": "p.144"},
    ],
    "INV-LONG-003": [
        {"card_id": "CARD-21-01", "pages": "p.67"},
        {"card_id": "CARD-22-05", "pages": "p.91"},
        {"card_id": "CARD-43-04", "pages": "p.161"},
    ],
    "INV-LONG-004": [
        {"card_id": "CARD-11-03", "pages": "p.15,17"},
        {"card_id": "CARD-29-02", "pages": "p.132"},
        {"card_id": "CARD-43-07", "pages": "p.170-173"},
    ],
    "INV-LONG-005": [
        {"card_id": "CARD-09-03", "pages": "p.11"},
        {"card_id": "CARD-21-02", "pages": "p.69"},
        {"card_id": "CARD-43-03", "pages": "p.160"},
    ],
    "INV-LONG-006": [{"card_id": "STK-NEV-001", "pages": "V2.2 US Equity"}],
    "INV-SHORT-001": [
        {"card_id": "CARD-22-10", "pages": "p.102"},
        {"card_id": "CARD-27-03", "pages": "p.127"},
        {"card_id": "CARD-46-08", "pages": "p.197"},
    ],
    "INV-SHORT-002": [
        {"card_id": "CARD-15-02", "pages": "p.41"},
        {"card_id": "CARD-21-02", "pages": "p.70"},
        {"card_id": "CARD-27-02", "pages": "p.126"},
        {"card_id": "CARD-38-02", "pages": "p.144"},
    ],
    "INV-SHORT-003": [
        {"card_id": "CARD-21-01", "pages": "p.66"},
        {"card_id": "CARD-22-08", "pages": "p.98"},
        {"card_id": "CARD-46-08", "pages": "p.198"},
    ],
    "INV-SHORT-004": [
        {"card_id": "CARD-11-03", "pages": "p.18,20"},
        {"card_id": "CARD-29-02", "pages": "p.134"},
        {"card_id": "CARD-29-05", "pages": "p.139"},
    ],
    "INV-SHORT-005": [{"card_id": "CARD-38-03", "pages": "p.147"}],
    "INV-SHORT-006": [{"card_id": "STK-NEV-001", "pages": "V2.2 US Equity"}],
}


@dataclass
class TriggeredInvalidation:
    inv_rule_id: str
    severity: AlertSeverity
    evidence_zh: str
    trigger_price: float
    highlight_bar_indices: list[int]


def _bar_metrics(o: float, h: float, l: float, c: float) -> tuple[bool, float, float]:
    rng = max(h - l, 1e-9)
    is_bull = c >= o
    body_ratio = abs(c - o) / rng
    close_pos = (c - l) / rng
    return is_bull, body_ratio, close_pos


def update_dynamic_ladder_and_touches(
    pos: TrackedPosition,
    df: pd.DataFrame,
) -> tuple[float, int, int, dict]:
    """F08-P05: Unidirectional MHL/MLH ladder progression & stop-zone touch counting (0-Token).

    Returns `(new_major_swing, new_touch_count, new_bars_since_entry, updated_meta)`.
    """
    n = len(df)
    if n < 5:
        return pos.current_major_swing_level, pos.stop_zone_touch_count, pos.bars_since_entry, dict(pos.ext_meta)

    closes = df["close"].to_numpy(dtype=float)
    highs = df["high"].to_numpy(dtype=float)
    lows = df["low"].to_numpy(dtype=float)
    atr_arr = compute_atr(df, period=min(20, max(5, n - 1))).to_numpy(dtype=float)
    atr = float(atr_arr[-1]) if np.isfinite(atr_arr[-1]) and atr_arr[-1] > 0 else max(float(np.mean(highs - lows)), 1e-6)

    new_mhl = pos.current_major_swing_level
    new_bse = pos.bars_since_entry + 1
    meta = dict(pos.ext_meta)

    # Causal local swings (left=2, right=2 strictly inside [2, n-3]) -> zero look-ahead bias
    swing_lows: list[tuple[int, float]] = []
    swing_highs: list[tuple[int, float]] = []
    for i in range(2, n - 2):
        if lows[i] <= np.min(lows[i - 2 : i + 3]) and lows[i] < max(lows[i - 1], lows[i + 1]):
            swing_lows.append((i, float(lows[i])))
        if highs[i] >= np.max(highs[i - 2 : i + 3]) and highs[i] > min(highs[i - 1], highs[i + 1]):
            swing_highs.append((i, float(highs[i])))

    if pos.direction == "LONG":
        # Find highest causal swing low above current MHL that was followed by a >=0.5*ATR new high breakout
        for sl_idx, sl_price in reversed(swing_lows):
            if sl_price <= new_mhl:
                continue
            prior_hi = max(
                (sh_p for sh_i, sh_p in swing_highs if sh_i < sl_idx),
                default=float(np.max(highs[: max(1, sl_idx)])),
            )
            post_closes = closes[sl_idx + 1 :]
            if len(post_closes) > 0 and float(np.max(post_closes)) >= prior_hi + 0.5 * atr:
                new_mhl = max(new_mhl, sl_price)
                break
    else:
        # Mirror for SHORT: lower MLH only after a confirmed lower high followed by >=0.5*ATR new low breakdown
        for sh_idx, sh_price in reversed(swing_highs):
            if sh_price >= new_mhl:
                continue
            prior_lo = min(
                (sl_p for sl_i, sl_p in swing_lows if sl_i < sh_idx),
                default=float(np.min(lows[: max(1, sh_idx)])),
            )
            post_closes = closes[sh_idx + 1 :]
            if len(post_closes) > 0 and float(np.min(post_closes)) <= prior_lo - 0.5 * atr:
                new_mhl = min(new_mhl, sh_price)
                break

    # Stop-zone touch counter (CODE-38-02): probe within ±0.15*ATR of invalidation without closing through;
    # consecutive bars count as one touch; require >= 3 bars separation for a second distinct touch.
    new_touches = pos.stop_zone_touch_count
    last_touch_bse = int(meta.get("last_touch_bse", -999))
    b0_low, b0_high, b0_close = float(lows[-1]), float(highs[-1]), float(closes[-1])
    tol = 0.15 * atr

    if pos.direction == "LONG":
        ref_stop = max(pos.initial_invalidation_level, new_mhl)
        probed_and_held = (b0_low <= ref_stop + tol) and (b0_close >= ref_stop)
        if probed_and_held and (new_bse - last_touch_bse) >= 3:
            new_touches += 1
            meta["last_touch_bse"] = new_bse
    else:
        ref_stop = min(pos.initial_invalidation_level, new_mhl)
        probed_and_held = (b0_high >= ref_stop - tol) and (b0_close <= ref_stop)
        if probed_and_held and (new_bse - last_touch_bse) >= 3:
            new_touches += 1
            meta["last_touch_bse"] = new_bse

    return new_mhl, new_touches, new_bse, meta


def evaluate_bar_invalidation_rules(
    pos: TrackedPosition,
    df: pd.DataFrame,
    current_major_swing: float,
    stop_zone_touch_count: int,
    bars_since_entry: int,
    on_rule_error: Optional[Callable[[str, Exception], None]] = None,
) -> list[TriggeredInvalidation]:
    """F08-P06: Pure 0-Token evaluation of all bar-based INV-LONG/SHORT-001..005 rules."""
    n = len(df)
    if n < 3:
        return []

    opens = df["open"].to_numpy(dtype=float)
    highs = df["high"].to_numpy(dtype=float)
    lows = df["low"].to_numpy(dtype=float)
    closes = df["close"].to_numpy(dtype=float)
    ema20 = compute_ema(df["close"], 20).to_numpy(dtype=float)
    atr_s = compute_atr(df, period=min(20, max(5, n - 1))).to_numpy(dtype=float)
    atr = float(atr_s[-1]) if np.isfinite(atr_s[-1]) and atr_s[-1] > 0 else max(float(np.mean(highs - lows)), 1e-6)

    b0_o, b0_h, b0_l, b0_c = float(opens[-1]), float(highs[-1]), float(lows[-1]), float(closes[-1])
    b0_bull, b0_body, b0_cpos = _bar_metrics(b0_o, b0_h, b0_l, b0_c)

    b1_o, b1_h, b1_l, b1_c = float(opens[-2]), float(highs[-2]), float(lows[-2]), float(closes[-2])
    b1_bull, b1_body, b1_cpos = _bar_metrics(b1_o, b1_h, b1_l, b1_c)

    b2_o, b2_h, b2_l, b2_c = float(opens[-3]), float(highs[-3]), float(lows[-3]), float(closes[-3])
    b2_bull, b2_body, b2_cpos = _bar_metrics(b2_o, b2_h, b2_l, b2_c)

    triggered: list[TriggeredInvalidation] = []

    def _safe_check(rule_id: str, fn: Callable[[], Optional[TriggeredInvalidation]]) -> None:
        try:
            res = fn()
            if res is not None:
                triggered.append(res)
        except Exception as exc:
            logger.error(
                "Error evaluating %s for pos=%s: %s",
                rule_id,
                pos.position_id,
                exc,
                extra={"service": "f08_monitor", "err_code": "ERR-F08-003"},
            )
            if on_rule_error is not None:
                on_rule_error(rule_id, exc)

    if pos.direction == "LONG":
        # INV-LONG-001 (RED): Closed below initial invalidation OR bear-body closed below raised MHL
        def _long_001() -> Optional[TriggeredInvalidation]:
            hard_floor = min(pos.initial_invalidation_level, current_major_swing)
            if b0_c < hard_floor:
                return TriggeredInvalidation(
                    inv_rule_id="INV-LONG-001",
                    severity="RED",
                    evidence_zh=(
                        f"最新闭合柱收于 {b0_c:.2f}，有效跌破初始/主要结构失效防线 {hard_floor:.2f}。"
                    ),
                    trigger_price=b0_c,
                    highlight_bar_indices=[n - 1],
                )
            if (
                current_major_swing > pos.initial_invalidation_level
                and b0_c < current_major_swing
                and (not b0_bull)
                and b0_body >= 0.40
            ):
                return TriggeredInvalidation(
                    inv_rule_id="INV-LONG-001",
                    severity="RED",
                    evidence_zh=(
                        f"最新闭合柱以实体阴线收于 {b0_c:.2f}（实体占比 {b0_body:.0%}），"
                        f"有效跌破动态阶梯 MHL {current_major_swing:.2f}。"
                    ),
                    trigger_price=b0_c,
                    highlight_bar_indices=[n - 1],
                )
            # Symmetric double stop-zone touch RED warning (CODE-38-03)
            if stop_zone_touch_count >= 2:
                return TriggeredInvalidation(
                    inv_rule_id="INV-LONG-001",
                    severity="RED",
                    evidence_zh=(
                        f"价格间隔反弹后第 {stop_zone_touch_count} 次回探多头结构止损区（参考 {current_major_swing:.2f}），"
                        "二次触损向下击穿概率剧增（CODE-38-03）。"
                    ),
                    trigger_price=b0_c,
                    highlight_bar_indices=[n - 1],
                )
            return None

        # INV-LONG-002 (RED): Failed reversal / breakout within 8 bars (2 strong bear bars closing < signal low)
        def _long_002() -> Optional[TriggeredInvalidation]:
            if (
                bars_since_entry <= 8
                and (not b0_bull)
                and (not b1_bull)
                and b0_body >= 0.50
                and b1_body >= 0.50
                and b0_cpos <= 0.30
                and b1_cpos <= 0.30
                and b0_c < pos.signal_bar_extreme
            ):
                return TriggeredInvalidation(
                    inv_rule_id="INV-LONG-002",
                    severity="RED",
                    evidence_zh=(
                        f"入场后 {bars_since_entry} 根内连续出现 2 根低收实体阴线且收于 {b0_c:.2f}，"
                        f"击穿原信号 K 低点 {pos.signal_bar_extreme:.2f}（突破/反转失败）。"
                    ),
                    trigger_price=b0_c,
                    highlight_bar_indices=[n - 2, n - 1],
                )
            return None

        # INV-LONG-003 (ORANGE): >=10 consecutive closes suppressed below EMA20 after TLB
        def _long_003() -> Optional[TriggeredInvalidation]:
            if n >= 10 and bool(np.all(closes[-10:] < ema20[-10:])):
                return TriggeredInvalidation(
                    inv_rule_id="INV-LONG-003",
                    severity="ORANGE",
                    evidence_zh=(
                        f"价格已连续 10 根闭合柱受压于 EMA20（{ema20[-1]:.2f}）下方，最新收 {b0_c:.2f}，"
                        "原多头通道结构面临向 LH MTR 或空头转换风险。"
                    ),
                    trigger_price=b0_c,
                    highlight_bar_indices=[n - 1],
                )
            return None

        # INV-LONG-004 (ORANGE; escalates RED on 3 consecutive escalating low-close bear bars CODE-43-03)
        def _long_004() -> Optional[TriggeredInvalidation]:
            # 3 consecutive strong low-close bear bars -> RED sell-off escalation (CODE-43-03)
            if (
                (not b0_bull)
                and (not b1_bull)
                and (not b2_bull)
                and b0_body >= 0.55
                and b1_body >= 0.50
                and b2_body >= 0.45
                and b0_cpos <= 0.25
                and b1_cpos <= 0.30
                and b0_c < b1_c < b2_c
            ):
                return TriggeredInvalidation(
                    inv_rule_id="INV-LONG-004",
                    severity="RED",
                    evidence_zh=(
                        f"连续出现 3 根递增低收空头趋势柱（最新收 {b0_c:.2f}，实体 {b0_body:.0%}），"
                        "触发窄通道末期三连空头抛售升级红警（CODE-43-03）。"
                    ),
                    trigger_price=b0_c,
                    highlight_bar_indices=[n - 3, n - 2, n - 1],
                )
            # Exhaustion buy climax (largest bull bar in 20 bars followed immediately by bad bear FT)
            if n >= 22:
                prev_bodies = np.abs(closes[-22:-2] - opens[-22:-2])
                b1_abs_body = abs(b1_c - b1_o)
                if b1_bull and b1_abs_body > float(np.max(prev_bodies)) * 1.15 and b1_abs_body >= 1.5 * atr:
                    if (not b0_bull) and b0_body >= 0.45 and b0_c < (b1_o + b1_c) * 0.5:
                        return TriggeredInvalidation(
                            inv_rule_id="INV-LONG-004",
                            severity="ORANGE",
                            evidence_zh=(
                                f"前柱出现近 20 根最大阳线高潮，紧跟阴线反包回撤超半程（收 {b0_c:.2f}），"
                                "存在竭尽买盘高潮风险（CARD-11-03）。"
                            ),
                            trigger_price=b0_c,
                            highlight_bar_indices=[n - 2, n - 1],
                        )
            return None

        # INV-LONG-005 (YELLOW): Endless PB >=20 bars OR >=6 bars stalling without strong bull trend bar
        def _long_005() -> Optional[TriggeredInvalidation]:
            if n >= 21:
                peak_idx = int(np.argmax(highs[-30:])) if n >= 30 else int(np.argmax(highs))
                bars_since_peak = (min(30, n) - 1) - peak_idx
                if bars_since_peak >= 20 and b0_c < float(np.max(highs[-30:])) - 0.5 * atr:
                    return TriggeredInvalidation(
                        inv_rule_id="INV-LONG-005",
                        severity="YELLOW",
                        evidence_zh=(
                            f"自波段高点回调整理已持续 {bars_since_peak} 根（Endless PB >= 20 根），"
                            "多头延续概率退化至 50/50（CARD-09-03）。"
                        ),
                        trigger_price=b0_c,
                        highlight_bar_indices=[n - 1],
                    )
            if n >= 6:
                recent6_strong_bull = any(
                    (closes[i] > opens[i])
                    and (abs(closes[i] - opens[i]) / max(highs[i] - lows[i], 1e-9) >= 0.50)
                    and ((closes[i] - lows[i]) / max(highs[i] - lows[i], 1e-9) >= 0.70)
                    for i in range(n - 6, n)
                )
                recent6_range = float(np.max(highs[-6:]) - np.min(lows[-6:]))
                if (not recent6_strong_bull) and recent6_range <= 1.8 * atr and bars_since_entry >= 6:
                    return TriggeredInvalidation(
                        inv_rule_id="INV-LONG-005",
                        severity="YELLOW",
                        evidence_zh=(
                            f"连续 6 根 K 线缩体横盘（6 柱总幅 {recent6_range / atr:.2f} ATR）且无强势高收阳线，"
                            "趋势动能明显衰减（CODE-43-02）。"
                        ),
                        trigger_price=b0_c,
                        highlight_bar_indices=[n - 1],
                    )
            return None

        for rid, fn in (
            ("INV-LONG-001", _long_001),
            ("INV-LONG-002", _long_002),
            ("INV-LONG-003", _long_003),
            ("INV-LONG-004", _long_004),
            ("INV-LONG-005", _long_005),
        ):
            _safe_check(rid, fn)

    else:
        # --- SHORT position rules (INV-SHORT-001..005) ---
        def _short_001() -> Optional[TriggeredInvalidation]:
            hard_ceil = max(pos.initial_invalidation_level, current_major_swing)
            if b0_c > hard_ceil:
                return TriggeredInvalidation(
                    inv_rule_id="INV-SHORT-001",
                    severity="RED",
                    evidence_zh=(
                        f"最新闭合柱收于 {b0_c:.2f}，有效向上突破空头初始/主要结构失效防线 {hard_ceil:.2f}。"
                    ),
                    trigger_price=b0_c,
                    highlight_bar_indices=[n - 1],
                )
            if (
                current_major_swing < pos.initial_invalidation_level
                and b0_c > current_major_swing
                and b0_bull
                and b0_body >= 0.40
            ):
                return TriggeredInvalidation(
                    inv_rule_id="INV-SHORT-001",
                    severity="RED",
                    evidence_zh=(
                        f"最新闭合柱以实体阳线收于 {b0_c:.2f}（实体占比 {b0_body:.0%}），"
                        f"有效向上收破动态阶梯 MLH {current_major_swing:.2f}。"
                    ),
                    trigger_price=b0_c,
                    highlight_bar_indices=[n - 1],
                )
            return None

        def _short_002() -> Optional[TriggeredInvalidation]:
            # 2 consecutive strong high-close bull give-up bars
            if (
                b0_bull
                and b1_bull
                and b0_body >= 0.55
                and b1_body >= 0.55
                and b0_cpos >= 0.70
                and b1_cpos >= 0.70
                and b0_c > b1_c
            ):
                return TriggeredInvalidation(
                    inv_rule_id="INV-SHORT-002",
                    severity="RED",
                    evidence_zh=(
                        f"连续出现 2 根高收大实体多头放弃 K（最新收 {b0_c:.2f}，收盘位 {b0_cpos:.0%}），"
                        "空头主导权被机构买盘强力扭转（CARD-15-02）。"
                    ),
                    trigger_price=b0_c,
                    highlight_bar_indices=[n - 2, n - 1],
                )
            # Institutional bear-FT immediately engulfed by big bull bar (CODE-22-02)
            if (
                (not b1_bull)
                and b0_bull
                and b0_body >= 0.60
                and b0_cpos >= 0.75
                and b0_c > b1_h
                and b0_c > pos.signal_bar_extreme
            ):
                return TriggeredInvalidation(
                    inv_rule_id="INV-SHORT-002",
                    severity="RED",
                    evidence_zh=(
                        f"阴线跟随柱次 K 立刻被大阳线反包并收破信号高点 {pos.signal_bar_extreme:.2f}（收 {b0_c:.2f}），"
                        "触发机构空头证伪红警（CODE-22-02）。"
                    ),
                    trigger_price=b0_c,
                    highlight_bar_indices=[n - 2, n - 1],
                )
            return None

        def _short_003() -> Optional[TriggeredInvalidation]:
            if n >= 10 and bool(np.all(closes[-10:] > ema20[-10:])):
                return TriggeredInvalidation(
                    inv_rule_id="INV-SHORT-003",
                    severity="ORANGE",
                    evidence_zh=(
                        f"价格已连续 10 根闭合柱站稳 EMA20（{ema20[-1]:.2f}）上方，最新收 {b0_c:.2f}，"
                        "空头趋势线破位且面临 HL MTR 反转风险（CARD-21-01）。"
                    ),
                    trigger_price=b0_c,
                    highlight_bar_indices=[n - 1],
                )
            return None

        def _short_004() -> Optional[TriggeredInvalidation]:
            if n >= 22:
                prev_bodies = np.abs(closes[-22:-2] - opens[-22:-2])
                b1_abs_body = abs(b1_c - b1_o)
                if (not b1_bull) and b1_abs_body > float(np.max(prev_bodies)) * 1.15 and b1_abs_body >= 1.5 * atr:
                    if b0_bull and b0_body >= 0.45 and b0_c > (b1_o + b1_c) * 0.5:
                        return TriggeredInvalidation(
                            inv_rule_id="INV-SHORT-004",
                            severity="ORANGE",
                            evidence_zh=(
                                f"前柱出现近 20 根最大阴线抛售高潮，紧跟阳线迅速回补超半程（收 {b0_c:.2f}），"
                                "存在竭尽卖盘高潮反转预警（CARD-11-03）。"
                            ),
                            trigger_price=b0_c,
                            highlight_bar_indices=[n - 2, n - 1],
                        )
            return None

        def _short_005() -> Optional[TriggeredInvalidation]:
            # Double touch of stop zone after >=3 bars separation -> RED (CARD-38-03 p.147)
            if stop_zone_touch_count >= 2:
                return TriggeredInvalidation(
                    inv_rule_id="INV-SHORT-005",
                    severity="RED",
                    evidence_zh=(
                        f"空头持仓首次回测后间隔反弹，第 {stop_zone_touch_count} 次再次向上触碰结构止损区"
                        f"（参考 {min(pos.initial_invalidation_level, current_major_swing):.2f}），"
                        "胜率骤降高概率向上突破（CARD-38-03 [p.147]）。"
                    ),
                    trigger_price=b0_c,
                    highlight_bar_indices=[n - 1],
                )
            return None

        for rid, fn in (
            ("INV-SHORT-001", _short_001),
            ("INV-SHORT-002", _short_002),
            ("INV-SHORT-003", _short_003),
            ("INV-SHORT-004", _short_004),
            ("INV-SHORT-005", _short_005),
        ):
            _safe_check(rid, fn)

    return triggered


def should_emit_after_debounce(
    candidate: TriggeredInvalidation,
    recent_alerts_4h: list[InvalidationAlertRecord],
    direction: str,
    trigger_bar_close_utc: datetime,
) -> bool:
    """F08-P08: 4-hour debounce & upgrade piercing matrix (D1..D4)."""
    if not recent_alerts_4h:
        return True  # D1: no prior alert in 4h

    cand_rank = SEVERITY_RANK[candidate.severity]
    max_prev_rank = max(SEVERITY_RANK[a.severity] for a in recent_alerts_4h)

    # D2: Severity strictly escalated (e.g., YELLOW -> ORANGE, ORANGE -> RED) -> ALWAYS pierce!
    if cand_rank > max_prev_rank:
        return True

    # Check rule-specific history within 4h
    same_rule = [a for a in recent_alerts_4h if a.inv_rule_id == candidate.inv_rule_id]
    if not same_rule:
        # Distinct rule at same or higher severity (e.g. INV-LONG-003 ORANGE after INV-LONG-005 YELLOW already handled above,
        # or a brand new rule firing at RED)
        return True

    latest_same = same_rule[0]
    latest_rank = SEVERITY_RANK[latest_same.severity]
    if cand_rank > latest_rank:
        return True  # D2 for same rule escalating

    # D4: RED alert after user clicked HOLD_WATCH -> pierce once if new bar deepened breakdown
    if (
        candidate.severity == "RED"
        and latest_same.user_ack == "HOLD_WATCH"
        and trigger_bar_close_utc > latest_same.trigger_bar_close_utc
    ):
        deepened = (
            (direction == "LONG" and candidate.trigger_price < latest_same.trigger_price)
            or (direction == "SHORT" and candidate.trigger_price > latest_same.trigger_price)
        )
        if deepened:
            return True

    # D3: Same or lower severity within 4h -> suppress spam
    return False


class PostEntryInvalidationMonitor:
    """F08 End-to-End 0-Token Structural Invalidation Monitor."""

    def __init__(
        self,
        repo: PositionRepository,
        event_bus: EventBus,
        clock: Optional[Clock] = None,
        chart_output_dir: Optional[Path] = None,
        chart_renderer_fn: Optional[Callable[..., Path]] = None,
        etf_symbols: Optional[set[str]] = None,
        symbol_sectors: Optional[dict[str, str]] = None,
    ):
        self._repo = repo
        self._event_bus = event_bus
        self._clock = clock or SystemClock()
        self._chart_dir = chart_output_dir
        self._chart_renderer = chart_renderer_fn
        self._etf_symbols = {s.upper() for s in (etf_symbols or {"SPY", "QQQ", "SMH", "ES", "NQ"})}
        self._symbol_sectors = {k.upper(): v for k, v in (symbol_sectors or {}).items()}

    async def bind_entry_position(
        self,
        rec_id: int,
        symbol: str,
        direction: str,
        monitor_timeframe: str,
        entry_ref_price: float,
        initial_invalidation_level: float,
        signal_bar_extreme: float,
        origin_setup_type: str = "SETUP",
        origin_card_ids: Optional[list[str]] = None,
        actual_entry_price: Optional[float] = None,
    ) -> TrackedPosition:
        """F08-P01: Bind active position upon `[✅ 我已入场]` (idempotent on UNIQUE rec_id)."""
        now_utc = self._clock.now_utc()
        pos = TrackedPosition(
            rec_id=rec_id,
            symbol=symbol.upper(),
            direction=direction.upper(),  # type: ignore[arg-type]
            monitor_timeframe="1D" if monitor_timeframe == "1D" else "1H",
            entry_ref_price=float(entry_ref_price),
            actual_entry_price=actual_entry_price,
            initial_invalidation_level=float(initial_invalidation_level),
            current_major_swing_level=float(initial_invalidation_level),
            signal_bar_extreme=float(signal_bar_extreme),
            origin_setup_type=origin_setup_type,
            origin_card_ids=list(origin_card_ids or []),
            entered_at_utc=now_utc,
        )
        stored, created = await self._repo.create_position(pos)
        if not created:
            logger.info(
                "Duplicate bind ignored for rec_id=%d (existing pos=%s)",
                rec_id,
                stored.position_id,
                extra={"service": "f08_monitor", "err_code": "ERR-F08-001"},
            )
            return stored

        assert stored.position_id is not None
        self._event_bus.publish(
            PositionStateChangedEvent(
                occurred_at_utc=now_utc,
                position_id=stored.position_id,
                old_status="NONE",
                new_status="ACTIVE",
                current_major_swing=stored.current_major_swing_level,
            )
        )
        return stored

    async def set_custom_entry_price(self, rec_id: int, actual_price: float) -> TrackedPosition:
        """F08-P02: Update actual entry price within ±10% while keeping invalidation level untouched."""
        pos = await self._repo.get_position_by_rec_id(rec_id)
        if pos is None or pos.position_id is None:
            raise ValueError(f"[ERR-F08-002] No tracked position found for rec_id={rec_id}")
        return await self._repo.update_actual_entry_price(pos.position_id, actual_price)

    async def close_position(self, position_id: int) -> Optional[TrackedPosition]:
        """F08-P03: Close position upon `[🏁 我已平仓]` -> terminal CLOSED, stops all monitoring."""
        now_utc = self._clock.now_utc()
        closed = await self._repo.close_position(position_id, closed_at_utc=now_utc)
        if closed is not None and closed.position_id is not None:
            self._event_bus.publish(
                PositionStateChangedEvent(
                    occurred_at_utc=now_utc,
                    position_id=closed.position_id,
                    old_status="ACTIVE",
                    new_status="CLOSED",
                    current_major_swing=closed.current_major_swing_level,
                )
            )
        return closed

    async def evaluate_candle_close(
        self,
        symbol: str,
        timeframe: Literal["1H", "1D"],
        df: pd.DataFrame,
        bar_close_utc: datetime,
    ) -> list[InvalidationAlertRecord]:
        """F08-P04..P09: Evaluate all ACTIVE positions for `symbol` on a newly closed 1H/1D bar."""
        active_positions = await self._repo.list_active_positions(symbol=symbol.upper())
        emitted: list[InvalidationAlertRecord] = []

        for pos in active_positions:
            assert pos.position_id is not None
            if pos.last_checked_bar_utc is not None and bar_close_utc <= pos.last_checked_bar_utc:
                continue

            # F08-P05: Unidirectional MHL/MLH ladder & stop-zone touch update
            new_mhl, new_touches, new_bse, new_meta = update_dynamic_ladder_and_touches(pos, df)
            mhl_changed = abs(new_mhl - pos.current_major_swing_level) > 1e-9
            pos = await self._repo.update_position_tracking(
                position_id=pos.position_id,
                current_major_swing_level=new_mhl,
                stop_zone_touch_count=new_touches,
                bars_since_entry=new_bse,
                last_checked_bar_utc=bar_close_utc,
                ext_meta=new_meta,
            )
            if mhl_changed:
                self._event_bus.publish(
                    PositionStateChangedEvent(
                        occurred_at_utc=self._clock.now_utc(),
                        position_id=pos.position_id,
                        old_status="ACTIVE",
                        new_status="ACTIVE",
                        current_major_swing=new_mhl,
                    )
                )

            # F08-P06: Evaluate bar-based INV rules with per-rule fault isolation (ERR-F08-003)
            def _on_err(rule_id: str, exc: Exception) -> None:
                self._event_bus.publish(
                    SystemHealthAlertEvent(
                        occurred_at_utc=self._clock.now_utc(),
                        alert_code="ERR-F08-003",
                        service_name="f08_monitor",
                        severity="WARN",
                        detail_zh=f"持仓 #{pos.position_id} 规则 {rule_id} 计算异常（已隔离不影响其余规则）：{exc}",
                    )
                )

            candidates = evaluate_bar_invalidation_rules(
                pos=pos,
                df=df,
                current_major_swing=new_mhl,
                stop_zone_touch_count=new_touches,
                bars_since_entry=new_bse,
                on_rule_error=_on_err,
            )
            if not candidates:
                continue

            # Process highest severity first
            candidates.sort(key=lambda c: SEVERITY_RANK[c.severity], reverse=True)
            for cand in candidates:
                alert = await self._maybe_emit_alert(
                    pos=pos,
                    cand=cand,
                    trigger_tf=timeframe,
                    trigger_bar_close_utc=bar_close_utc,
                    df=df,
                )
                if alert is not None:
                    emitted.append(alert)
        return emitted

    async def evaluate_high_impact_macro(
        self,
        macro_event: HighImpactMacroEvent,
        latest_prices: Optional[dict[str, float]] = None,
    ) -> list[InvalidationAlertRecord]:
        """F08-P06 (`INV-LONG-006` / `INV-SHORT-006`): Instant RED alert on opposite 4-5 shock."""
        if macro_event.impact_score < 4:
            return []
        active_positions = await self._repo.list_active_positions()
        emitted: list[InvalidationAlertRecord] = []
        now_utc = self._clock.now_utc()

        for pos in active_positions:
            assert pos.position_id is not None
            sec = self._symbol_sectors.get(pos.symbol, "OTHER")
            relevant = (
                pos.symbol in macro_event.affected_symbols
                or sec in macro_event.affected_sectors
                or "us_equity" in macro_event.direction_by_asset
            )
            if not relevant:
                continue
            ev_dir = (
                macro_event.direction_by_asset.get(pos.symbol)
                or macro_event.direction_by_asset.get("us_equity")
                or "NEUTRAL"
            )
            if pos.direction == "LONG" and ev_dir == "BEARISH":
                rule_id = "INV-LONG-006"
            elif pos.direction == "SHORT" and ev_dir == "BULLISH":
                rule_id = "INV-SHORT-006"
            else:
                continue

            price = (latest_prices or {}).get(pos.symbol, pos.entry_ref_price)
            cand = TriggeredInvalidation(
                inv_rule_id=rule_id,
                severity="RED",
                evidence_zh=(
                    f"突发 {macro_event.impact_score} 级反向重大宏观冲击（{ev_dir}）："
                    f"{macro_event.summary_zh[:110]}"
                ),
                trigger_price=float(price),
                highlight_bar_indices=[],
            )
            alert = await self._maybe_emit_alert(
                pos=pos,
                cand=cand,
                trigger_tf="MACRO",
                trigger_bar_close_utc=macro_event.occurred_at_utc or now_utc,
                df=None,
            )
            if alert is not None:
                emitted.append(alert)
        return emitted

    async def evaluate_earnings_proximity(
        self,
        earnings_event: EarningsSyncedEvent,
        latest_price: Optional[float] = None,
    ) -> list[InvalidationAlertRecord]:
        """F08-P06 (`INV-LONG-006` / `INV-SHORT-006`): RED alert when non-ETF `0 <= days_to_earnings <= 2`."""
        sym = earnings_event.symbol.upper()
        if sym in self._etf_symbols:
            return []
        dte = earnings_event.days_to_earnings
        if dte is None or not (0 <= dte <= 2):
            return []

        active_positions = await self._repo.list_active_positions(symbol=sym)
        emitted: list[InvalidationAlertRecord] = []
        now_utc = self._clock.now_utc()

        for pos in active_positions:
            assert pos.position_id is not None
            rule_id = "INV-LONG-006" if pos.direction == "LONG" else "INV-SHORT-006"
            cand = TriggeredInvalidation(
                inv_rule_id=rule_id,
                severity="RED",
                evidence_zh=(
                    f"正股财报窗口逼近：{sym} 距财报日（{earnings_event.next_earnings_date_et} "
                    f"{earnings_event.timing}）仅剩 {dte} 个交易日，隔夜财报跳空风险极高。"
                ),
                trigger_price=float(latest_price or pos.entry_ref_price),
                highlight_bar_indices=[],
            )
            alert = await self._maybe_emit_alert(
                pos=pos,
                cand=cand,
                trigger_tf="EARNINGS",
                trigger_bar_close_utc=now_utc,
                df=None,
            )
            if alert is not None:
                emitted.append(alert)
        return emitted

    async def _maybe_emit_alert(
        self,
        pos: TrackedPosition,
        cand: TriggeredInvalidation,
        trigger_tf: AlertTriggerTF,
        trigger_bar_close_utc: datetime,
        df: Optional[pd.DataFrame],
    ) -> Optional[InvalidationAlertRecord]:
        assert pos.position_id is not None
        now_utc = self._clock.now_utc()
        recent_4h = await self._repo.list_recent_alerts(
            position_id=pos.position_id,
            since_utc=now_utc - timedelta(hours=4),
        )
        if not should_emit_after_debounce(cand, recent_4h, pos.direction, trigger_bar_close_utc):
            return None

        # F08-P09: Render UI-IMG-05 chart (degrade cleanly to text-only on error ERR-F08-004)
        chart_path_str: Optional[str] = None
        if df is not None and self._chart_renderer is not None and self._chart_dir is not None:
            try:
                out_file = (
                    self._chart_dir
                    / now_utc.strftime("%Y-%m-%d")
                    / f"pos_{pos.position_id}_{cand.inv_rule_id}_{int(trigger_bar_close_utc.timestamp())}.png"
                )
                out_file.parent.mkdir(parents=True, exist_ok=True)
                rendered = self._chart_renderer(
                    df=df,
                    symbol=pos.symbol,
                    direction=pos.direction,
                    timeframe=trigger_tf,
                    initial_invalidation_level=pos.initial_invalidation_level,
                    current_major_swing_level=pos.current_major_swing_level,
                    inv_rule_id=cand.inv_rule_id,
                    severity=cand.severity,
                    highlight_indices=cand.highlight_bar_indices,
                    output_path=out_file,
                )
                chart_path_str = str(rendered)
            except Exception as exc:
                logger.warning(
                    "UI-IMG-05 chart render failed for pos=%d (degrading to text-only alert): %s",
                    pos.position_id,
                    exc,
                    extra={"service": "f08_monitor", "err_code": "ERR-F08-004"},
                )

        cited = list(RULE_CITATIONS.get(cand.inv_rule_id, []))
        record = InvalidationAlertRecord(
            position_id=pos.position_id,
            inv_rule_id=cand.inv_rule_id,
            severity=cand.severity,
            trigger_timeframe=trigger_tf,
            trigger_bar_close_utc=trigger_bar_close_utc,
            trigger_price=cand.trigger_price,
            evidence_zh=cand.evidence_zh,
            cited_cards=cited,
            chart_path=chart_path_str,
            created_at_utc=now_utc,
        )

        dedup_key = (
            f"P2:{pos.position_id}:{cand.inv_rule_id}:{cand.severity}:"
            f"{trigger_bar_close_utc.astimezone(UTC).isoformat()}"
        )
        outbox_item = OutboxItem(
            dedup_key=dedup_key,
            channel_priority="P2",
            delivery_semantics="AT_LEAST_ONCE",
            severity=cand.severity,
            payload={
                "position_id": pos.position_id,
                "symbol": pos.symbol,
                "direction": pos.direction,
                "severity": cand.severity,
                "inv_rule_id": cand.inv_rule_id,
                "trigger_timeframe": trigger_tf,
                "trigger_bar_close_utc": trigger_bar_close_utc.astimezone(UTC).isoformat(),
                "trigger_price": cand.trigger_price,
                "initial_invalidation_level": pos.initial_invalidation_level,
                "current_major_swing_level": pos.current_major_swing_level,
                "evidence_zh": cand.evidence_zh,
                "cited_cards": cited,
                "chart_path": chart_path_str,
            },
        )

        alert_id, _ = await self._repo.commit_alert_atomically(
            alert=record, outbox_item=outbox_item, now_utc=now_utc
        )
        if alert_id is None:
            return None

        saved = record.model_copy(update={"alert_id": alert_id})
        self._event_bus.publish(
            PositionInvalidationAlertEvent(
                occurred_at_utc=now_utc,
                alert_id=alert_id,
                position_id=pos.position_id,
                symbol=pos.symbol,
                severity=cand.severity,
                inv_rule_id=cand.inv_rule_id,
                evidence_zh=cand.evidence_zh,
                card_citations=cited,
                chart_path=chart_path_str,
            )
        )
        return saved
