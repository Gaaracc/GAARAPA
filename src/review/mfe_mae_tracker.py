"""F09-P01 ~ F09-P03: Dual-Track Fill Inference, Missed-Click Reminders & 5/10/20D MFE/MAE Tracker.

Strict Architecture & Statistical Discipline (DD-F09):
- Track A (Objective Market Inference, 100% independent of manual Telegram clicks):
  Evaluates every PENDING recommendation (including VETO shadow records) against closed 1H bars
  with zero look-ahead (`bar_close_utc <= now_utc`) and classifies into 4 terminal states:
  `INFERRED_FILLED`, `INFERRED_MISSED_RUNAWAY`, `INFERRED_FRONT_INVALIDATED`, `INFERRED_EXPIRED`.
  Conservative priority applies when a single bar hits both entry zone and invalidation level.
- Track B (Manual Execution Tolerance):
  Never conflates `UNRESPONDED` with `SKIPPED`. Sends at most ONE silent 2-hour missed-click
  reminder via TBL-15 when Track A detects `INFERRED_FILLED` while `user_feedback == 'UNRESPONDED'`.
- Daily 5/10/20 Trading-Day Split-Adjusted MFE/MAE Settlement:
  Only settles `INFERRED_FILLED` (or manually confirmed `ENTERED`) recommendations; runaway/
  front-invalidated/expired records stay in the funnel stats and NEVER distort strategy MFE/MAE.
  Conservative tie-breaking for `reached_2r_before_1r_loss` (same-day hit -> FALSE).
  Quantifies objective post-entry alert saved risk (`alert_saved_r`) from TBL-11 ORANGE/RED alerts.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Optional

import numpy as np
import pandas as pd

from src.core.clock import Clock, SystemClock
from src.core.event_bus import EventBus
from src.core.events import SystemHealthAlertEvent
from src.market.calendar import NY_TZ
from src.review.models import (
    MFEMAERecord,
    TrackableRecommendation,
    TrackAFillDecision,
)
from src.review.store import ReviewRepository
from src.storage.repositories import OutboxItem

logger = logging.getLogger(__name__)
UTC = timezone.utc

VALID_WINDOW_1H_BARS = 12
VALID_WINDOW_1D_TRADING_DAYS = 3
DEFAULT_HORIZONS: tuple[int, ...] = (5, 10, 20)


def _ensure_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _normalize_bars_df(df: pd.DataFrame, now_utc: datetime) -> pd.DataFrame:
    """Return a clean time-sorted copy strictly cut to `bar_close_utc <= now_utc`."""
    if df is None or df.empty:
        return pd.DataFrame()
    work = df.copy()
    work["bar_open_utc"] = pd.to_datetime(work["bar_open_utc"], utc=True)
    work["bar_close_utc"] = pd.to_datetime(work["bar_close_utc"], utc=True)
    now_ts = pd.Timestamp(_ensure_utc(now_utc))
    work = work[work["bar_close_utc"] <= now_ts].sort_values("bar_open_utc").reset_index(drop=True)
    return work


def infer_track_a_fill_status(
    rec: TrackableRecommendation,
    df_1h: pd.DataFrame,
    now_utc: datetime,
) -> TrackAFillDecision:
    """F09-P01: Pure deterministic 4-state fill inference from closed 1H OHLCV bars."""
    clean = _normalize_bars_df(df_1h, now_utc)
    if clean.empty:
        return TrackAFillDecision(
            rec_id=rec.rec_id,
            new_status="PENDING",
            reason="NO_CLOSED_1H_BARS_YET",
        )

    created_ts = pd.Timestamp(_ensure_utc(rec.created_at_utc))
    post = clean[clean["bar_close_utc"] > created_ts].reset_index(drop=True)
    if post.empty:
        return TrackAFillDecision(
            rec_id=rec.rec_id,
            new_status="PENDING",
            reason="AWAITING_POST_REC_1H_CLOSE",
        )

    # Slice to the valid evaluation window
    window_exhausted = False
    if rec.execution_timeframe == "1H":
        window_exhausted = len(post) >= VALID_WINDOW_1H_BARS
        eval_bars = post.iloc[:VALID_WINDOW_1H_BARS]
    else:
        # 1D setup: valid window spans 3 distinct ET trading dates after creation
        et_dates = [ts.to_pydatetime().astimezone(NY_TZ).date() for ts in post["bar_open_utc"]]
        seen_dates: list[Any] = []
        keep_indices: list[int] = []
        for idx, d in enumerate(et_dates):
            if d not in seen_dates:
                if len(seen_dates) >= VALID_WINDOW_1D_TRADING_DAYS:
                    window_exhausted = True
                    break
                seen_dates.append(d)
            keep_indices.append(idx)
        eval_bars = post.iloc[keep_indices]

    order_type = rec.entry_order_type
    zone_lo = min(rec.entry_zone_low, rec.entry_zone_high)
    zone_hi = max(rec.entry_zone_low, rec.entry_zone_high)
    inv_lvl = rec.initial_invalidation_level
    tp1 = rec.magnet_target_1
    is_long = rec.direction == "LONG"

    for _, bar in eval_bars.iterrows():
        o = float(bar["open"])
        h = float(bar["high"])
        lo = float(bar["low"])
        bar_open_dt = bar["bar_open_utc"].to_pydatetime()
        bar_close_dt = bar["bar_close_utc"].to_pydatetime()

        hit_inv = (lo <= inv_lvl) if is_long else (h >= inv_lvl)
        hit_tp1 = (h >= tp1) if is_long else (lo <= tp1)
        hit_zone = (lo <= zone_hi) and (h >= zone_lo)

        if order_type == "MARKET":
            # Immediate fill at first closed post-rec bar open unless gapped already past invalidation
            if (is_long and o <= inv_lvl) or (not is_long and o >= inv_lvl):
                return TrackAFillDecision(
                    rec_id=rec.rec_id,
                    new_status="INFERRED_FRONT_INVALIDATED",
                    reason="MARKET_OPEN_BEYOND_INVALIDATION",
                )
            return TrackAFillDecision(
                rec_id=rec.rec_id,
                new_status="INFERRED_FILLED",
                inferred_fill_time_utc=bar_open_dt,
                inferred_fill_price=round(o, 6),
                reason="MARKET_FIRST_BAR_OPEN",
            )

        # STOP / LIMIT order semantics (DD-F09 F09-P01)
        if hit_zone:
            if hit_inv:
                # Conservative priority: same bar touching both zone and invalidation -> front-invalidated
                return TrackAFillDecision(
                    rec_id=rec.rec_id,
                    new_status="INFERRED_FRONT_INVALIDATED",
                    reason="SAME_BAR_ZONE_AND_INVALIDATION_CONSERVATIVE",
                )
            fill_price = min(max(o, zone_lo), zone_hi)
            return TrackAFillDecision(
                rec_id=rec.rec_id,
                new_status="INFERRED_FILLED",
                inferred_fill_time_utc=bar_close_dt,
                inferred_fill_price=round(fill_price, 6),
                reason=f"{order_type}_ZONE_INTERSECTED",
            )

        # Not yet filled: check front-run invalidation first, then missed runaway
        if hit_inv:
            return TrackAFillDecision(
                rec_id=rec.rec_id,
                new_status="INFERRED_FRONT_INVALIDATED",
                reason="BROKEN_INVALIDATION_BEFORE_ENTRY",
            )
        if hit_tp1:
            return TrackAFillDecision(
                rec_id=rec.rec_id,
                new_status="INFERRED_MISSED_RUNAWAY",
                reason="HIT_TARGET1_WITHOUT_TOUCHING_ENTRY_ZONE",
            )

    if window_exhausted:
        return TrackAFillDecision(
            rec_id=rec.rec_id,
            new_status="INFERRED_EXPIRED",
            reason="VALID_WINDOW_EXHAUSTED",
        )
    return TrackAFillDecision(
        rec_id=rec.rec_id,
        new_status="PENDING",
        reason="WITHIN_WINDOW_STILL_WAITING",
    )


@dataclass
class SettlementComputationOutcome:
    record: Optional[MFEMAERecord] = None
    error_code: Optional[str] = None
    detail: str = ""


def compute_mfe_mae_for_horizon(
    rec: TrackableRecommendation,
    df_1d: pd.DataFrame,
    horizon_days: int,
    high_alerts: list[dict[str, Any]],
    now_utc: datetime,
) -> SettlementComputationOutcome:
    """F09-P02 & F09-P03: Compute exact split-adjusted MFE/MAE & alert_saved_r for horizon H."""
    if horizon_days not in (5, 10, 20):
        raise ValueError(f"Unsupported horizon_days: {horizon_days}")

    clean = _normalize_bars_df(df_1d, now_utc)
    if clean.empty:
        return SettlementComputationOutcome(
            error_code="ERR-F09-001",
            detail=f"No closed 1D bars available for {rec.symbol}",
        )

    # Anchor entry price & risk unit (Track A inferred price primary; fallback manual actual/ref)
    entry_price = (
        rec.inferred_fill_price
        if rec.inferred_fill_price is not None
        else (rec.actual_entry_price if rec.actual_entry_price is not None else rec.entry_ref_price)
    )
    risk_unit = abs(entry_price - rec.initial_invalidation_level)
    if entry_price <= 0 or risk_unit <= 1e-9:
        return SettlementComputationOutcome(
            error_code="ERR-F09-002",
            detail=f"Zero/invalid risk_unit ({risk_unit}) for rec_id={rec.rec_id}",
        )

    anchor_utc = _ensure_utc(rec.inferred_fill_time_utc or rec.created_at_utc)
    anchor_date_et = anchor_utc.astimezone(NY_TZ).date()

    bar_dates_et = [ts.to_pydatetime().astimezone(NY_TZ).date() for ts in clean["bar_open_utc"]]
    clean = clean.assign(_trade_date_et=bar_dates_et)

    # DD-F09 §2.1: start_trade_date_et is the 1st trading day after trigger/recommendation day
    post_days = clean[clean["_trade_date_et"] > anchor_date_et].reset_index(drop=True)
    if len(post_days) < horizon_days:
        return SettlementComputationOutcome(
            error_code="ERR-F09-001",
            detail=(
                f"Insufficient post-trigger 1D bars for rec_id={rec.rec_id}: "
                f"have {len(post_days)}, need {horizon_days}"
            ),
        )

    window = post_days.iloc[:horizon_days]
    highs = window["high"].to_numpy(dtype=np.float64)
    lows = window["low"].to_numpy(dtype=np.float64)

    is_long = rec.direction == "LONG"
    inv_lvl = rec.initial_invalidation_level

    if is_long:
        mfe_price = float(np.max(highs))
        mae_price = float(np.min(lows))
        fav_move = max(0.0, mfe_price - entry_price)
        adv_move = max(0.0, entry_price - mae_price)
        target_2r = entry_price + 2.0 * risk_unit
    else:
        mfe_price = float(np.min(lows))
        mae_price = float(np.max(highs))
        fav_move = max(0.0, entry_price - mfe_price)
        adv_move = max(0.0, mae_price - entry_price)
        target_2r = entry_price - 2.0 * risk_unit

    mfe_pct = round(max(0.0, (fav_move / entry_price) * 100.0), 4)
    mae_pct = round(max(0.0, (adv_move / entry_price) * 100.0), 4)
    mfe_r = round(max(0.0, fav_move / risk_unit), 4)
    mae_r = round(max(0.0, adv_move / risk_unit), 4)

    # Conservative day-by-day sequence check for reached_2r_before_1r_loss (TC-F09-B01)
    reached_2r = False
    for hi, lo in zip(highs, lows):
        if is_long:
            hit_inv = lo <= inv_lvl
            hit_2r = hi >= target_2r
        else:
            hit_inv = hi >= inv_lvl
            hit_2r = lo <= target_2r
        if hit_inv:
            # Same-day dual touch or earlier invalidation -> strictly FALSE
            reached_2r = False
            break
        if hit_2r:
            reached_2r = True
            break

    # F09-P03: Structural invalidation alert saved risk (alert_saved_r)
    first_alert_id: Optional[int] = None
    alert_saved_r: Optional[float] = None
    window_end_close_utc = window["bar_close_utc"].iloc[-1].to_pydatetime()

    in_window_alerts = [
        a
        for a in high_alerts
        if str(a.get("severity", "")).upper() in ("ORANGE", "RED")
        and anchor_utc <= _ensure_utc(a["trigger_bar_close_utc"]) <= _ensure_utc(window_end_close_utc)
    ]
    if in_window_alerts:
        in_window_alerts.sort(
            key=lambda a: (_ensure_utc(a["trigger_bar_close_utc"]), int(a["alert_id"]))
        )
        first_alert = in_window_alerts[0]
        first_alert_id = int(first_alert["alert_id"])
        alert_price = float(first_alert["trigger_price"])
        alert_dt = _ensure_utc(first_alert["trigger_bar_close_utc"])
        alert_date_et = alert_dt.astimezone(NY_TZ).date()

        # Remaining bars from alert date (inclusive) through horizon end
        rem = window[window["_trade_date_et"] >= alert_date_et]
        if rem.empty:
            alert_saved_r = 0.0
        elif is_long:
            post_mae = float(np.min(rem["low"].to_numpy(dtype=np.float64)))
            alert_saved_r = round(max(0.0, (alert_price - post_mae) / risk_unit), 4)
        else:
            post_mae = float(np.max(rem["high"].to_numpy(dtype=np.float64)))
            alert_saved_r = round(max(0.0, (post_mae - alert_price) / risk_unit), 4)

    record = MFEMAERecord(
        rec_id=rec.rec_id,
        horizon_days=horizon_days,  # type: ignore[arg-type]
        inferred_fill_status=rec.inferred_fill_status,
        user_feedback_snapshot=rec.user_feedback,
        start_trade_date_et=window["_trade_date_et"].iloc[0],
        end_trade_date_et=window["_trade_date_et"].iloc[-1],
        entry_ref_price=round(entry_price, 6),
        risk_unit_price=round(risk_unit, 6),
        mfe_price=round(mfe_price, 6),
        mae_price=round(mae_price, 6),
        mfe_pct=mfe_pct,
        mae_pct=mae_pct,
        mfe_r=mfe_r,
        mae_r=mae_r,
        reached_2r_before_1r_loss=reached_2r,
        first_alert_id=first_alert_id,
        alert_saved_r=alert_saved_r,
        computed_at_utc=_ensure_utc(now_utc),
    )
    return SettlementComputationOutcome(record=record)


@dataclass
class SettlementBatchSummary:
    settled_count: int = 0
    skipped_incomplete_data: int = 0
    zero_risk_errors: int = 0
    elapsed_ms: float = 0.0
    settled_records: list[MFEMAERecord] = field(default_factory=list)


class DualTrackMFEMAETracker:
    """Orchestrates Track A fill inference, Track B 2h reminders, and 5/10/20D settlement."""

    def __init__(
        self,
        repo: ReviewRepository,
        candle_loader: Callable[[str, str], pd.DataFrame],
        clock: Optional[Clock] = None,
        event_bus: Optional[EventBus] = None,
    ):
        self._repo = repo
        self._candle_loader = candle_loader
        self._clock = clock or SystemClock()
        self._event_bus = event_bus

    async def run_track_a_fill_inference(
        self, now_utc: Optional[datetime] = None
    ) -> list[TrackAFillDecision]:
        """Run on every 1H close to infer objective 4-state fill status for all PENDING recs."""
        now = _ensure_utc(now_utc or self._clock.now_utc())
        pending = await self._repo.list_pending_fill_recommendations()
        decisions: list[TrackAFillDecision] = []
        df_cache: dict[str, pd.DataFrame] = {}

        for rec in pending:
            if rec.symbol not in df_cache:
                try:
                    df_cache[rec.symbol] = self._candle_loader(rec.symbol, "1H")
                except Exception as exc:
                    logger.warning(
                        "Failed loading 1H candles for Track A inference (%s): %s",
                        rec.symbol,
                        exc,
                        extra={"service": "f09_tracker", "err_code": "ERR-F09-001"},
                    )
                    df_cache[rec.symbol] = pd.DataFrame()

            dec = infer_track_a_fill_status(rec, df_cache[rec.symbol], now)
            decisions.append(dec)
            if dec.new_status != "PENDING":
                await self._repo.update_inferred_fill(
                    rec_id=rec.rec_id,
                    status=dec.new_status,
                    fill_time_utc=dec.inferred_fill_time_utc,
                    fill_price=dec.inferred_fill_price,
                )
        return decisions

    async def run_track_b_missed_click_reminders(
        self,
        now_utc: Optional[datetime] = None,
        delay_hours: int = 2,
    ) -> list[int]:
        """F09-P02: Send at most ONE silent reminder via TBL-15 when filled >=2h and UNRESPONDED."""
        now = _ensure_utc(now_utc or self._clock.now_utc())
        candidates = await self._repo.list_missed_click_candidates(
            now_utc=now, delay_hours=delay_hours
        )
        enqueued_rec_ids: list[int] = []
        for rec in candidates:
            outbox_item = OutboxItem(
                dedup_key=f"missed_click:{rec.rec_id}",
                channel_priority="P3",
                delivery_semantics="AT_MOST_ONCE",
                severity="INFO",
                payload={
                    "kind": "missed_click_reminder",
                    "rec_id": rec.rec_id,
                    "symbol": rec.symbol,
                    "direction": rec.direction,
                    "inferred_fill_price": rec.inferred_fill_price,
                    "inferred_fill_time_utc": (
                        rec.inferred_fill_time_utc.isoformat()
                        if rec.inferred_fill_time_utc
                        else None
                    ),
                },
                next_retry_at_utc=now,
            )
            oid = await self._repo.mark_missed_click_reminded_atomically(
                rec_id=rec.rec_id, outbox_item=outbox_item, now_utc=now
            )
            if oid is not None:
                enqueued_rec_ids.append(rec.rec_id)
        return enqueued_rec_ids

    async def run_daily_mfe_mae_settlement(
        self,
        now_utc: Optional[datetime] = None,
        horizons: tuple[int, ...] = DEFAULT_HORIZONS,
    ) -> SettlementBatchSummary:
        """F09-P02/P03: Daily 1D close batch settlement of 5/10/20D MFE/MAE into TBL-12."""
        t0 = time.perf_counter()
        now = _ensure_utc(now_utc or self._clock.now_utc())
        summary = SettlementBatchSummary()
        candidates = await self._repo.list_settlement_candidates()
        df_1d_cache: dict[str, pd.DataFrame] = {}

        for rec in candidates:
            existing = await self._repo.list_existing_horizons(rec.rec_id)
            missing_horizons = [h for h in horizons if h not in existing]
            if not missing_horizons:
                continue

            if rec.symbol not in df_1d_cache:
                try:
                    df_1d_cache[rec.symbol] = self._candle_loader(rec.symbol, "1D")
                except Exception as exc:
                    logger.warning(
                        "Missing 1D Parquet for MFE/MAE settlement (%s): %s",
                        rec.symbol,
                        exc,
                        extra={"service": "f09_tracker", "err_code": "ERR-F09-001"},
                    )
                    df_1d_cache[rec.symbol] = pd.DataFrame()

            high_alerts = await self._repo.list_position_high_alerts(rec.rec_id)
            for h in missing_horizons:
                outcome = compute_mfe_mae_for_horizon(
                    rec=rec,
                    df_1d=df_1d_cache[rec.symbol],
                    horizon_days=h,
                    high_alerts=high_alerts,
                    now_utc=now,
                )
                if outcome.record is not None:
                    await self._repo.save_mfe_mae_record(outcome.record)
                    summary.settled_count += 1
                    summary.settled_records.append(outcome.record)
                elif outcome.error_code == "ERR-F09-001":
                    summary.skipped_incomplete_data += 1
                elif outcome.error_code == "ERR-F09-002":
                    summary.zero_risk_errors += 1
                    logger.error(
                        "ERR-F09-002 invalid risk unit during MFE/MAE settlement: %s",
                        outcome.detail,
                        extra={"service": "f09_tracker", "err_code": "ERR-F09-002"},
                    )
                    if self._event_bus is not None:
                        self._event_bus.publish(
                            SystemHealthAlertEvent(
                                occurred_at_utc=now,
                                alert_code="ERR-F09-002",
                                service_name="f09_tracker",
                                severity="WARN",
                                detail_zh=f"MFE/MAE 结算跳过异常零风险距记录：{outcome.detail}",
                            )
                        )

        summary.elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return summary
