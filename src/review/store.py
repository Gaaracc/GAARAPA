"""F09 Persistence Store: PostgreSQL 16+ & In-Memory repositories for TBL-09/11/12/13/15."""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.review.models import (
    InferredFillStatus,
    MFEMAERecord,
    PostmortemLesson,
    TrackableRecommendation,
)
from src.storage.repositories import OutboxItem

UTC = timezone.utc


def _ensure_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _decode_json(val: object, default: object) -> Any:
    if val is None:
        return default
    if isinstance(val, (dict, list)):
        return val
    if isinstance(val, str):
        return json.loads(val)
    return default


class ReviewRepository(ABC):
    """Abstract storage contract for F09 dual-track MFE/MAE & postmortem workflows."""

    @abstractmethod
    async def list_pending_fill_recommendations(self) -> list[TrackableRecommendation]: ...

    @abstractmethod
    async def update_inferred_fill(
        self,
        rec_id: int,
        status: InferredFillStatus,
        fill_time_utc: Optional[datetime],
        fill_price: Optional[float],
    ) -> None: ...

    @abstractmethod
    async def list_missed_click_candidates(
        self, now_utc: datetime, delay_hours: int = 2
    ) -> list[TrackableRecommendation]: ...

    @abstractmethod
    async def mark_missed_click_reminded_atomically(
        self,
        rec_id: int,
        outbox_item: OutboxItem,
        now_utc: datetime,
    ) -> Optional[int]: ...

    @abstractmethod
    async def list_settlement_candidates(self) -> list[TrackableRecommendation]: ...

    @abstractmethod
    async def list_existing_horizons(self, rec_id: int) -> set[int]: ...

    @abstractmethod
    async def list_position_high_alerts(self, rec_id: int) -> list[dict[str, Any]]: ...

    @abstractmethod
    async def save_mfe_mae_record(self, record: MFEMAERecord) -> None: ...

    @abstractmethod
    async def list_mfe_mae_records(
        self,
        since_utc: Optional[datetime] = None,
        horizon_days: Optional[int] = None,
    ) -> list[MFEMAERecord]: ...

    @abstractmethod
    async def list_recommendations_since(
        self, since_utc: Optional[datetime] = None
    ) -> list[TrackableRecommendation]: ...

    @abstractmethod
    async def list_alerts_since(
        self, since_utc: Optional[datetime] = None
    ) -> list[dict[str, Any]]: ...

    @abstractmethod
    async def get_analysis_run_trace(self, run_id: str) -> Optional[dict[str, Any]]: ...

    @abstractmethod
    async def list_macro_event_channels(
        self, macro_event_ids: list[int]
    ) -> dict[int, dict[str, Any]]: ...

    @abstractmethod
    async def list_existing_lessons(
        self, period_label: Optional[str] = None
    ) -> list[PostmortemLesson]: ...

    @abstractmethod
    async def commit_postmortem_report_atomically(
        self,
        lessons: list[PostmortemLesson],
        outbox_item: Optional[OutboxItem],
        now_utc: datetime,
    ) -> tuple[list[int], Optional[int]]: ...


def _row_to_trackable_rec(row: Any) -> TrackableRecommendation:
    return TrackableRecommendation(
        rec_id=int(row[0]),
        run_id=str(row[1]),
        symbol=str(row[2]),
        direction=row[3],
        execution_timeframe=row[4],
        setup_name=str(row[5]),
        entry_zone_low=float(row[6]),
        entry_zone_high=float(row[7]),
        entry_ref_price=float(row[8]),
        initial_invalidation_level=float(row[9]),
        magnet_target_1=float(row[10]),
        computed_net_rr=float(row[11]),
        verdict=row[12],
        suggested_size_factor=float(row[13]),
        macro_alignment=row[14],
        is_shadow=bool(row[15]),
        cited_cards=_decode_json(row[16], []),
        da_reasons=_decode_json(row[17], []),
        user_feedback=row[18],
        user_feedback_note=row[19],
        inferred_fill_status=row[20],
        inferred_fill_time_utc=_ensure_utc(row[21]) if row[21] else None,
        inferred_fill_price=float(row[22]) if row[22] is not None else None,
        missed_click_reminded=bool(row[23]),
        ext_meta=_decode_json(row[24], {}),
        created_at_utc=_ensure_utc(row[25]),
        position_id=int(row[26]) if row[26] is not None else None,
        actual_entry_price=float(row[27]) if row[27] is not None else None,
    )


_REC_SELECT_SQL = """
    SELECT r.rec_id, r.run_id, r.symbol, r.direction, r.execution_timeframe,
           r.setup_name, r.entry_zone_low, r.entry_zone_high, r.entry_ref_price,
           r.initial_invalidation_level, r.magnet_target_1, r.computed_net_rr,
           r.verdict, r.suggested_size_factor, r.macro_alignment, r.is_shadow,
           r.cited_cards_json, r.da_reasons_json, r.user_feedback,
           r.user_feedback_note, r.inferred_fill_status, r.inferred_fill_time_utc,
           r.inferred_fill_price, r.missed_click_reminded, r.ext_meta_json,
           r.created_at_utc, p.position_id, p.actual_entry_price
    FROM pa_recommendations r
    LEFT JOIN tracked_positions p ON p.rec_id = r.rec_id
"""


class PostgreSQLReviewRepository(ReviewRepository):
    """Production PostgreSQL 16+ async repository for F09."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]):
        self._session_factory = session_factory

    async def list_pending_fill_recommendations(self) -> list[TrackableRecommendation]:
        async with self._session_factory() as session:
            rows = (
                await session.execute(
                    text(
                        _REC_SELECT_SQL
                        + " WHERE r.inferred_fill_status = 'PENDING' ORDER BY r.created_at_utc ASC"
                    )
                )
            ).fetchall()
        return [_row_to_trackable_rec(r) for r in rows]

    async def update_inferred_fill(
        self,
        rec_id: int,
        status: InferredFillStatus,
        fill_time_utc: Optional[datetime],
        fill_price: Optional[float],
    ) -> None:
        async with self._session_factory() as session:
            async with session.begin():
                await session.execute(
                    text(
                        """
                        UPDATE pa_recommendations
                        SET inferred_fill_status = :st,
                            inferred_fill_time_utc = :ft,
                            inferred_fill_price = :fp
                        WHERE rec_id = :rid
                        """
                    ),
                    {
                        "st": status,
                        "ft": _ensure_utc(fill_time_utc) if fill_time_utc else None,
                        "fp": fill_price,
                        "rid": rec_id,
                    },
                )

    async def list_missed_click_candidates(
        self, now_utc: datetime, delay_hours: int = 2
    ) -> list[TrackableRecommendation]:
        cutoff = _ensure_utc(now_utc) - timedelta(hours=delay_hours)
        async with self._session_factory() as session:
            rows = (
                await session.execute(
                    text(
                        _REC_SELECT_SQL
                        + """
                        WHERE r.verdict IN ('APPROVE_FULL', 'APPROVE_REDUCED')
                          AND r.is_shadow = FALSE
                          AND r.inferred_fill_status = 'INFERRED_FILLED'
                          AND r.user_feedback = 'UNRESPONDED'
                          AND r.missed_click_reminded = FALSE
                          AND r.inferred_fill_time_utc IS NOT NULL
                          AND r.inferred_fill_time_utc <= :cutoff
                        ORDER BY r.inferred_fill_time_utc ASC
                        """
                    ),
                    {"cutoff": cutoff},
                )
            ).fetchall()
        return [_row_to_trackable_rec(r) for r in rows]

    async def mark_missed_click_reminded_atomically(
        self,
        rec_id: int,
        outbox_item: OutboxItem,
        now_utc: datetime,
    ) -> Optional[int]:
        now = _ensure_utc(now_utc)
        async with self._session_factory() as session:
            async with session.begin():
                upd = await session.execute(
                    text(
                        """
                        UPDATE pa_recommendations
                        SET missed_click_reminded = TRUE
                        WHERE rec_id = :rid
                          AND missed_click_reminded = FALSE
                        """
                    ),
                    {"rid": rec_id},
                )
                if not upd.rowcount:
                    return None
                res = await session.execute(
                    text(
                        """
                        INSERT INTO notification_outbox (
                            dedup_key, channel_priority, delivery_semantics,
                            severity, payload_json, status, retry_count,
                            next_retry_at_utc, created_at_utc
                        ) VALUES (
                            :dedup_key, :channel_priority, :delivery_semantics,
                            :severity, CAST(:payload_json AS JSONB), 'PENDING', 0,
                            :next_retry_at_utc, :created_at_utc
                        )
                        ON CONFLICT (dedup_key) DO NOTHING
                        RETURNING outbox_id
                        """
                    ),
                    {
                        "dedup_key": outbox_item.dedup_key,
                        "channel_priority": outbox_item.channel_priority,
                        "delivery_semantics": outbox_item.delivery_semantics,
                        "severity": outbox_item.severity,
                        "payload_json": json.dumps(outbox_item.payload, ensure_ascii=False),
                        "next_retry_at_utc": outbox_item.next_retry_at_utc or now,
                        "created_at_utc": now,
                    },
                )
                row = res.first()
                return int(row[0]) if row else None

    async def list_settlement_candidates(self) -> list[TrackableRecommendation]:
        async with self._session_factory() as session:
            rows = (
                await session.execute(
                    text(
                        _REC_SELECT_SQL
                        + """
                        WHERE r.inferred_fill_status = 'INFERRED_FILLED'
                           OR r.user_feedback = 'ENTERED'
                        ORDER BY r.created_at_utc ASC
                        """
                    )
                )
            ).fetchall()
        return [_row_to_trackable_rec(r) for r in rows]

    async def list_existing_horizons(self, rec_id: int) -> set[int]:
        async with self._session_factory() as session:
            rows = (
                await session.execute(
                    text("SELECT horizon_days FROM mfe_mae_records WHERE rec_id = :rid"),
                    {"rid": rec_id},
                )
            ).fetchall()
        return {int(r[0]) for r in rows}

    async def list_position_high_alerts(self, rec_id: int) -> list[dict[str, Any]]:
        async with self._session_factory() as session:
            rows = (
                await session.execute(
                    text(
                        """
                        SELECT a.alert_id, a.position_id, a.inv_rule_id, a.severity,
                               a.trigger_timeframe, a.trigger_bar_close_utc,
                               a.trigger_price, a.user_ack
                        FROM invalidation_alerts a
                        JOIN tracked_positions p ON p.position_id = a.position_id
                        WHERE p.rec_id = :rid
                          AND a.severity IN ('ORANGE', 'RED')
                        ORDER BY a.trigger_bar_close_utc ASC, a.alert_id ASC
                        """
                    ),
                    {"rid": rec_id},
                )
            ).fetchall()
        return [
            {
                "alert_id": int(r[0]),
                "position_id": int(r[1]),
                "inv_rule_id": str(r[2]),
                "severity": str(r[3]),
                "trigger_timeframe": str(r[4]),
                "trigger_bar_close_utc": _ensure_utc(r[5]),
                "trigger_price": float(r[6]),
                "user_ack": str(r[7]),
            }
            for r in rows
        ]

    async def save_mfe_mae_record(self, record: MFEMAERecord) -> None:
        async with self._session_factory() as session:
            async with session.begin():
                await session.execute(
                    text(
                        """
                        INSERT INTO mfe_mae_records (
                            rec_id, horizon_days, inferred_fill_status, user_feedback_snapshot,
                            start_trade_date_et, end_trade_date_et, entry_ref_price,
                            risk_unit_price, mfe_price, mae_price, mfe_pct, mae_pct,
                            mfe_r, mae_r, reached_2r_before_1r_loss, first_alert_id,
                            alert_saved_r, computed_at_utc
                        ) VALUES (
                            :rec_id, :horizon_days, :inferred_fill_status, :user_feedback_snapshot,
                            :start_trade_date_et, :end_trade_date_et, :entry_ref_price,
                            :risk_unit_price, :mfe_price, :mae_price, :mfe_pct, :mae_pct,
                            :mfe_r, :mae_r, :reached_2r_before_1r_loss, :first_alert_id,
                            :alert_saved_r, :computed_at_utc
                        )
                        ON CONFLICT (rec_id, horizon_days) DO UPDATE SET
                            inferred_fill_status = EXCLUDED.inferred_fill_status,
                            user_feedback_snapshot = EXCLUDED.user_feedback_snapshot,
                            mfe_price = EXCLUDED.mfe_price,
                            mae_price = EXCLUDED.mae_price,
                            mfe_pct = EXCLUDED.mfe_pct,
                            mae_pct = EXCLUDED.mae_pct,
                            mfe_r = EXCLUDED.mfe_r,
                            mae_r = EXCLUDED.mae_r,
                            reached_2r_before_1r_loss = EXCLUDED.reached_2r_before_1r_loss,
                            first_alert_id = EXCLUDED.first_alert_id,
                            alert_saved_r = EXCLUDED.alert_saved_r,
                            computed_at_utc = EXCLUDED.computed_at_utc
                        """
                    ),
                    record.model_dump(),
                )

    async def list_mfe_mae_records(
        self,
        since_utc: Optional[datetime] = None,
        horizon_days: Optional[int] = None,
    ) -> list[MFEMAERecord]:
        clauses: list[str] = []
        params: dict[str, Any] = {}
        if since_utc is not None:
            clauses.append("r.created_at_utc >= :since")
            params["since"] = _ensure_utc(since_utc)
        if horizon_days is not None:
            clauses.append("m.horizon_days = :h")
            params["h"] = int(horizon_days)
        where_sql = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        async with self._session_factory() as session:
            rows = (
                await session.execute(
                    text(
                        f"""
                        SELECT m.rec_id, m.horizon_days, m.inferred_fill_status,
                               m.user_feedback_snapshot, m.start_trade_date_et,
                               m.end_trade_date_et, m.entry_ref_price, m.risk_unit_price,
                               m.mfe_price, m.mae_price, m.mfe_pct, m.mae_pct,
                               m.mfe_r, m.mae_r, m.reached_2r_before_1r_loss,
                               m.first_alert_id, m.alert_saved_r, m.computed_at_utc
                        FROM mfe_mae_records m
                        JOIN pa_recommendations r ON r.rec_id = m.rec_id
                        {where_sql}
                        ORDER BY m.computed_at_utc DESC
                        """
                    ),
                    params,
                )
            ).fetchall()
        return [
            MFEMAERecord(
                rec_id=int(r[0]),
                horizon_days=int(r[1]),  # type: ignore[arg-type]
                inferred_fill_status=r[2],
                user_feedback_snapshot=r[3],
                start_trade_date_et=r[4],
                end_trade_date_et=r[5],
                entry_ref_price=float(r[6]),
                risk_unit_price=float(r[7]),
                mfe_price=float(r[8]),
                mae_price=float(r[9]),
                mfe_pct=float(r[10]),
                mae_pct=float(r[11]),
                mfe_r=float(r[12]),
                mae_r=float(r[13]),
                reached_2r_before_1r_loss=bool(r[14]),
                first_alert_id=int(r[15]) if r[15] is not None else None,
                alert_saved_r=float(r[16]) if r[16] is not None else None,
                computed_at_utc=_ensure_utc(r[17]),
            )
            for r in rows
        ]

    async def list_recommendations_since(
        self, since_utc: Optional[datetime] = None
    ) -> list[TrackableRecommendation]:
        async with self._session_factory() as session:
            if since_utc is not None:
                rows = (
                    await session.execute(
                        text(
                            _REC_SELECT_SQL
                            + " WHERE r.created_at_utc >= :since ORDER BY r.created_at_utc DESC"
                        ),
                        {"since": _ensure_utc(since_utc)},
                    )
                ).fetchall()
            else:
                rows = (
                    await session.execute(
                        text(_REC_SELECT_SQL + " ORDER BY r.created_at_utc DESC")
                    )
                ).fetchall()
        return [_row_to_trackable_rec(r) for r in rows]

    async def list_alerts_since(
        self, since_utc: Optional[datetime] = None
    ) -> list[dict[str, Any]]:
        async with self._session_factory() as session:
            if since_utc is not None:
                rows = (
                    await session.execute(
                        text(
                            """
                            SELECT a.alert_id, a.position_id, p.rec_id, p.symbol,
                                   a.inv_rule_id, a.severity, a.trigger_timeframe,
                                   a.trigger_bar_close_utc, a.trigger_price,
                                   a.evidence_zh, a.user_ack, a.created_at_utc
                            FROM invalidation_alerts a
                            JOIN tracked_positions p ON p.position_id = a.position_id
                            WHERE a.created_at_utc >= :since
                            ORDER BY a.created_at_utc DESC
                            """
                        ),
                        {"since": _ensure_utc(since_utc)},
                    )
                ).fetchall()
            else:
                rows = (
                    await session.execute(
                        text(
                            """
                            SELECT a.alert_id, a.position_id, p.rec_id, p.symbol,
                                   a.inv_rule_id, a.severity, a.trigger_timeframe,
                                   a.trigger_bar_close_utc, a.trigger_price,
                                   a.evidence_zh, a.user_ack, a.created_at_utc
                            FROM invalidation_alerts a
                            JOIN tracked_positions p ON p.position_id = a.position_id
                            ORDER BY a.created_at_utc DESC
                            """
                        )
                    )
                ).fetchall()
        return [
            {
                "alert_id": int(r[0]),
                "position_id": int(r[1]),
                "rec_id": int(r[2]),
                "symbol": str(r[3]),
                "inv_rule_id": str(r[4]),
                "severity": str(r[5]),
                "trigger_timeframe": str(r[6]),
                "trigger_bar_close_utc": _ensure_utc(r[7]),
                "trigger_price": float(r[8]),
                "evidence_zh": str(r[9]),
                "user_ack": str(r[10]),
                "created_at_utc": _ensure_utc(r[11]),
            }
            for r in rows
        ]

    async def get_analysis_run_trace(self, run_id: str) -> Optional[dict[str, Any]]:
        async with self._session_factory() as session:
            row = (
                await session.execute(
                    text(
                        """
                        SELECT run_id, symbol, trigger_source, trigger_stage,
                               bar_close_utc, snapshot_json, chart_paths_json,
                               selected_card_ids_json, pa_attempts_json,
                               frozen_pa_json, frozen_pa_sha256,
                               macro_review_json, final_decision, ext_meta_json,
                               created_at_utc
                        FROM analysis_runs
                        WHERE run_id = :rid
                        """
                    ),
                    {"rid": run_id},
                )
            ).first()
            if not row:
                return None
            return {
                "run_id": str(row[0]),
                "symbol": str(row[1]),
                "trigger_source": str(row[2]),
                "trigger_stage": str(row[3]),
                "bar_close_utc": _ensure_utc(row[4]),
                "snapshot_json": _decode_json(row[5], {}),
                "chart_paths_json": _decode_json(row[6], {}),
                "selected_card_ids_json": _decode_json(row[7], []),
                "pa_attempts_json": _decode_json(row[8], []),
                "frozen_pa_json": _decode_json(row[9], None),
                "frozen_pa_sha256": row[10],
                "macro_review_json": _decode_json(row[11], None),
                "final_decision": str(row[12]),
                "ext_meta_json": _decode_json(row[13], {}),
                "created_at_utc": _ensure_utc(row[14]),
            }

    async def list_macro_event_channels(
        self, macro_event_ids: list[int]
    ) -> dict[int, dict[str, Any]]:
        if not macro_event_ids:
            return {}
        ids = sorted({int(x) for x in macro_event_ids})
        async with self._session_factory() as session:
            rows = (
                await session.execute(
                    text(
                        """
                        SELECT e.id, m.channel_alias, e.direction_json, e.impact_score
                        FROM macro_events e
                        JOIN tg_raw_messages m ON m.id = e.first_raw_msg_id
                        WHERE e.id = ANY(:ids)
                        """
                    ),
                    {"ids": ids},
                )
            ).fetchall()
        return {
            int(r[0]): {
                "channel_alias": str(r[1]),
                "direction_by_asset": _decode_json(r[2], {}),
                "impact_score": int(r[3]),
            }
            for r in rows
        }

    async def list_existing_lessons(
        self, period_label: Optional[str] = None
    ) -> list[PostmortemLesson]:
        async with self._session_factory() as session:
            if period_label is not None:
                rows = (
                    await session.execute(
                        text(
                            """
                            SELECT lesson_id, period_label, source_type, related_rec_ids_json,
                                   attribution_layer, target_artifact, diagnosis_zh,
                                   proposed_action_zh, status, created_at_utc, reviewed_at_utc
                            FROM postmortem_lessons
                            WHERE period_label = :pl OR status = 'REJECTED'
                            ORDER BY lesson_id DESC
                            """
                        ),
                        {"pl": period_label},
                    )
                ).fetchall()
            else:
                rows = (
                    await session.execute(
                        text(
                            """
                            SELECT lesson_id, period_label, source_type, related_rec_ids_json,
                                   attribution_layer, target_artifact, diagnosis_zh,
                                   proposed_action_zh, status, created_at_utc, reviewed_at_utc
                            FROM postmortem_lessons
                            ORDER BY lesson_id DESC
                            """
                        )
                    )
                ).fetchall()
        return [
            PostmortemLesson(
                lesson_id=int(r[0]),
                period_label=str(r[1]),
                source_type=r[2],
                related_rec_ids=_decode_json(r[3], []),
                attribution_layer=r[4],
                target_artifact=str(r[5]),
                diagnosis_zh=str(r[6]),
                proposed_action_zh=str(r[7]),
                status=r[8],
                created_at_utc=_ensure_utc(r[9]),
                reviewed_at_utc=_ensure_utc(r[10]) if r[10] else None,
            )
            for r in rows
        ]

    async def commit_postmortem_report_atomically(
        self,
        lessons: list[PostmortemLesson],
        outbox_item: Optional[OutboxItem],
        now_utc: datetime,
    ) -> tuple[list[int], Optional[int]]:
        now = _ensure_utc(now_utc)
        lesson_ids: list[int] = []
        outbox_id: Optional[int] = None
        async with self._session_factory() as session:
            async with session.begin():
                for lesson in lessons:
                    res = await session.execute(
                        text(
                            """
                            INSERT INTO postmortem_lessons (
                                period_label, source_type, related_rec_ids_json,
                                attribution_layer, target_artifact, diagnosis_zh,
                                proposed_action_zh, status, created_at_utc
                            ) VALUES (
                                :period_label, :source_type, CAST(:related_json AS JSONB),
                                :attribution_layer, :target_artifact, :diagnosis_zh,
                                :proposed_action_zh, 'PENDING_REVIEW', :created_at_utc
                            )
                            RETURNING lesson_id
                            """
                        ),
                        {
                            "period_label": lesson.period_label,
                            "source_type": lesson.source_type,
                            "related_json": json.dumps(lesson.related_rec_ids),
                            "attribution_layer": lesson.attribution_layer,
                            "target_artifact": lesson.target_artifact,
                            "diagnosis_zh": lesson.diagnosis_zh[:300],
                            "proposed_action_zh": lesson.proposed_action_zh,
                            "created_at_utc": _ensure_utc(lesson.created_at_utc),
                        },
                    )
                    lesson_ids.append(int(res.scalar_one()))

                if outbox_item is not None:
                    ores = await session.execute(
                        text(
                            """
                            INSERT INTO notification_outbox (
                                dedup_key, channel_priority, delivery_semantics,
                                severity, payload_json, status, retry_count,
                                next_retry_at_utc, created_at_utc
                            ) VALUES (
                                :dedup_key, :channel_priority, :delivery_semantics,
                                :severity, CAST(:payload_json AS JSONB), 'PENDING', 0,
                                :next_retry_at_utc, :created_at_utc
                            )
                            ON CONFLICT (dedup_key) DO NOTHING
                            RETURNING outbox_id
                            """
                        ),
                        {
                            "dedup_key": outbox_item.dedup_key,
                            "channel_priority": outbox_item.channel_priority,
                            "delivery_semantics": outbox_item.delivery_semantics,
                            "severity": outbox_item.severity,
                            "payload_json": json.dumps(outbox_item.payload, ensure_ascii=False),
                            "next_retry_at_utc": outbox_item.next_retry_at_utc or now,
                            "created_at_utc": now,
                        },
                    )
                    row = ores.first()
                    outbox_id = int(row[0]) if row else None
        return lesson_ids, outbox_id


class InMemoryReviewRepository(ReviewRepository):
    """Zero-dependency in-memory F09 repository for deterministic unit & E2E tests."""

    def __init__(self) -> None:
        self.recommendations: dict[int, TrackableRecommendation] = {}
        self.alerts_by_rec: dict[int, list[dict[str, Any]]] = {}
        self.mfe_mae: dict[tuple[int, int], MFEMAERecord] = {}
        self.lessons: list[PostmortemLesson] = []
        self.traces: dict[str, dict[str, Any]] = {}
        self.macro_event_channels: dict[int, dict[str, Any]] = {}
        self.outbox: list[OutboxItem] = []
        self._dedup_keys: set[str] = set()
        self._next_lesson_id = 1
        self._next_outbox_id = 1

    def add_recommendation(self, rec: TrackableRecommendation) -> None:
        self.recommendations[rec.rec_id] = rec

    def add_alert(self, rec_id: int, alert: dict[str, Any]) -> None:
        self.alerts_by_rec.setdefault(rec_id, []).append(alert)

    def add_trace(self, run_id: str, trace: dict[str, Any]) -> None:
        self.traces[run_id] = trace

    async def list_pending_fill_recommendations(self) -> list[TrackableRecommendation]:
        return sorted(
            [r for r in self.recommendations.values() if r.inferred_fill_status == "PENDING"],
            key=lambda x: x.created_at_utc,
        )

    async def update_inferred_fill(
        self,
        rec_id: int,
        status: InferredFillStatus,
        fill_time_utc: Optional[datetime],
        fill_price: Optional[float],
    ) -> None:
        rec = self.recommendations[rec_id]
        self.recommendations[rec_id] = rec.model_copy(
            update={
                "inferred_fill_status": status,
                "inferred_fill_time_utc": _ensure_utc(fill_time_utc) if fill_time_utc else None,
                "inferred_fill_price": fill_price,
            }
        )

    async def list_missed_click_candidates(
        self, now_utc: datetime, delay_hours: int = 2
    ) -> list[TrackableRecommendation]:
        cutoff = _ensure_utc(now_utc) - timedelta(hours=delay_hours)
        return [
            r
            for r in self.recommendations.values()
            if r.verdict in ("APPROVE_FULL", "APPROVE_REDUCED")
            and not r.is_shadow
            and r.inferred_fill_status == "INFERRED_FILLED"
            and r.user_feedback == "UNRESPONDED"
            and not r.missed_click_reminded
            and r.inferred_fill_time_utc is not None
            and _ensure_utc(r.inferred_fill_time_utc) <= cutoff
        ]

    async def mark_missed_click_reminded_atomically(
        self,
        rec_id: int,
        outbox_item: OutboxItem,
        now_utc: datetime,
    ) -> Optional[int]:
        rec = self.recommendations.get(rec_id)
        if rec is None or rec.missed_click_reminded:
            return None
        self.recommendations[rec_id] = rec.model_copy(update={"missed_click_reminded": True})
        if outbox_item.dedup_key in self._dedup_keys:
            return None
        self._dedup_keys.add(outbox_item.dedup_key)
        oid = self._next_outbox_id
        self._next_outbox_id += 1
        self.outbox.append(outbox_item.model_copy(update={"outbox_id": oid}))
        return oid

    async def list_settlement_candidates(self) -> list[TrackableRecommendation]:
        return sorted(
            [
                r
                for r in self.recommendations.values()
                if r.inferred_fill_status == "INFERRED_FILLED" or r.user_feedback == "ENTERED"
            ],
            key=lambda x: x.created_at_utc,
        )

    async def list_existing_horizons(self, rec_id: int) -> set[int]:
        return {h for (rid, h) in self.mfe_mae.keys() if rid == rec_id}

    async def list_position_high_alerts(self, rec_id: int) -> list[dict[str, Any]]:
        alerts = [
            a
            for a in self.alerts_by_rec.get(rec_id, [])
            if str(a.get("severity", "")).upper() in ("ORANGE", "RED")
        ]
        alerts.sort(key=lambda a: (_ensure_utc(a["trigger_bar_close_utc"]), int(a["alert_id"])))
        return alerts

    async def save_mfe_mae_record(self, record: MFEMAERecord) -> None:
        self.mfe_mae[(record.rec_id, record.horizon_days)] = record

    async def list_mfe_mae_records(
        self,
        since_utc: Optional[datetime] = None,
        horizon_days: Optional[int] = None,
    ) -> list[MFEMAERecord]:
        out: list[MFEMAERecord] = []
        for rec_obj in self.mfe_mae.values():
            parent = self.recommendations.get(rec_obj.rec_id)
            if since_utc is not None and parent is not None:
                if _ensure_utc(parent.created_at_utc) < _ensure_utc(since_utc):
                    continue
            if horizon_days is not None and rec_obj.horizon_days != horizon_days:
                continue
            out.append(rec_obj)
        return out

    async def list_recommendations_since(
        self, since_utc: Optional[datetime] = None
    ) -> list[TrackableRecommendation]:
        res = list(self.recommendations.values())
        if since_utc is not None:
            cut = _ensure_utc(since_utc)
            res = [r for r in res if _ensure_utc(r.created_at_utc) >= cut]
        res.sort(key=lambda x: x.created_at_utc, reverse=True)
        return res

    async def list_alerts_since(
        self, since_utc: Optional[datetime] = None
    ) -> list[dict[str, Any]]:
        all_alerts: list[dict[str, Any]] = []
        for rec_id, items in self.alerts_by_rec.items():
            for a in items:
                merged = dict(a)
                merged.setdefault("rec_id", rec_id)
                if since_utc is not None:
                    ts = merged.get("created_at_utc") or merged.get("trigger_bar_close_utc")
                    if ts is not None and _ensure_utc(ts) < _ensure_utc(since_utc):
                        continue
                all_alerts.append(merged)
        return all_alerts

    async def get_analysis_run_trace(self, run_id: str) -> Optional[dict[str, Any]]:
        return self.traces.get(run_id)

    async def list_macro_event_channels(
        self, macro_event_ids: list[int]
    ) -> dict[int, dict[str, Any]]:
        return {
            eid: self.macro_event_channels[eid]
            for eid in macro_event_ids
            if eid in self.macro_event_channels
        }

    async def list_existing_lessons(
        self, period_label: Optional[str] = None
    ) -> list[PostmortemLesson]:
        if period_label is None:
            return list(self.lessons)
        return [
            ls
            for ls in self.lessons
            if ls.period_label == period_label or ls.status == "REJECTED"
        ]

    async def commit_postmortem_report_atomically(
        self,
        lessons: list[PostmortemLesson],
        outbox_item: Optional[OutboxItem],
        now_utc: datetime,
    ) -> tuple[list[int], Optional[int]]:
        ids: list[int] = []
        for ls in lessons:
            lid = self._next_lesson_id
            self._next_lesson_id += 1
            stored = ls.model_copy(update={"lesson_id": lid, "status": "PENDING_REVIEW"})
            self.lessons.append(stored)
            ids.append(lid)
        oid: Optional[int] = None
        if outbox_item is not None and outbox_item.dedup_key not in self._dedup_keys:
            self._dedup_keys.add(outbox_item.dedup_key)
            oid = self._next_outbox_id
            self._next_outbox_id += 1
            self.outbox.append(outbox_item.model_copy(update={"outbox_id": oid}))
        return ids, oid
