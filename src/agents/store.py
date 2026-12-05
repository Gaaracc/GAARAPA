"""Persistence repository for F06 (TBL-08, TBL-09, TBL-10 read, and atomic TBL-15 outbox enqueue)."""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.agents.models import ActiveReferenceBand, RecommendationRecord
from src.storage.repositories import OutboxItem

UTC = timezone.utc


def _ensure_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


class FusionRepository(ABC):
    """Abstract storage layer for F06 Node-C fusion and atomic recommendation/outbox commit."""

    @abstractmethod
    async def list_active_overlap_bands(
        self,
        symbol: str,
        direction: str,
        since_utc: datetime,
    ) -> list[ActiveReferenceBand]: ...

    @abstractmethod
    async def record_dedup_suppression(
        self,
        run_id: str,
        macro_review_json: dict[str, Any],
        final_decision: str,
    ) -> None: ...

    async def record_pa_run_result(
        self,
        *,
        run_id: str,
        selected_card_ids: list[str],
        pa_attempts: list[dict[str, Any]],
        frozen_pa_json: Optional[dict[str, Any]] = None,
        frozen_pa_sha256: Optional[str] = None,
        final_decision: Optional[str] = None,
        ext_meta: Optional[dict[str, Any]] = None,
    ) -> None:
        """Persist Node-B PA trace fields (cards, attempts, frozen setup & SHA256) back to TBL-08."""

    @abstractmethod
    async def commit_recommendation_atomically(
        self,
        rec: RecommendationRecord,
        macro_review_json: dict[str, Any],
        outbox_item: Optional[OutboxItem],
        now_utc: datetime,
    ) -> tuple[int, Optional[int]]:
        """Atomically insert TBL-09, update TBL-08, and (if non-VETO) insert TBL-15.

        Returns `(rec_id, outbox_id)`.
        """


class PostgreSQLFusionRepository(FusionRepository):
    """Production PostgreSQL 16+ repository executing F06-P09 in a single ACID transaction."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]):
        self._session_factory = session_factory

    async def list_active_overlap_bands(
        self,
        symbol: str,
        direction: str,
        since_utc: datetime,
    ) -> list[ActiveReferenceBand]:
        bands: list[ActiveReferenceBand] = []
        async with self._session_factory() as session:
            pos_rows = (
                await session.execute(
                    text(
                        """
                        SELECT position_id, entry_ref_price
                        FROM tracked_positions
                        WHERE symbol = :sym
                          AND direction = :dir
                          AND status = 'ACTIVE'
                        """
                    ),
                    {"sym": symbol, "dir": direction},
                )
            ).fetchall()
            for r in pos_rows:
                ref = float(r[1])
                bands.append(
                    ActiveReferenceBand(
                        source="POSITION",
                        ref_id=int(r[0]),
                        symbol=symbol,
                        direction=direction,  # type: ignore[arg-type]
                        zone_low=ref,
                        zone_high=ref,
                    )
                )

            rec_rows = (
                await session.execute(
                    text(
                        """
                        SELECT rec_id, entry_zone_low, entry_zone_high
                        FROM pa_recommendations
                        WHERE symbol = :sym
                          AND direction = :dir
                          AND is_shadow = FALSE
                          AND verdict IN ('APPROVE_FULL', 'APPROVE_REDUCED')
                          AND created_at_utc >= :since_utc
                        ORDER BY created_at_utc DESC
                        """
                    ),
                    {"sym": symbol, "dir": direction, "since_utc": _ensure_utc(since_utc)},
                )
            ).fetchall()
            for r in rec_rows:
                bands.append(
                    ActiveReferenceBand(
                        source="RECOMMENDATION",
                        ref_id=int(r[0]),
                        symbol=symbol,
                        direction=direction,  # type: ignore[arg-type]
                        zone_low=float(r[1]),
                        zone_high=float(r[2]),
                    )
                )
        return bands

    async def record_dedup_suppression(
        self,
        run_id: str,
        macro_review_json: dict[str, Any],
        final_decision: str,
    ) -> None:
        async with self._session_factory() as session:
            async with session.begin():
                await session.execute(
                    text(
                        """
                        UPDATE analysis_runs
                        SET macro_review_json = CAST(:mr_json AS JSONB),
                            final_decision = :decision
                        WHERE run_id = :run_id
                        """
                    ),
                    {
                        "mr_json": json.dumps(macro_review_json, ensure_ascii=False),
                        "decision": final_decision,
                        "run_id": run_id,
                    },
                )

    async def record_pa_run_result(
        self,
        *,
        run_id: str,
        selected_card_ids: list[str],
        pa_attempts: list[dict[str, Any]],
        frozen_pa_json: Optional[dict[str, Any]] = None,
        frozen_pa_sha256: Optional[str] = None,
        final_decision: Optional[str] = None,
        ext_meta: Optional[dict[str, Any]] = None,
    ) -> None:
        async with self._session_factory() as session:
            async with session.begin():
                await session.execute(
                    text(
                        """
                        UPDATE analysis_runs
                        SET selected_card_ids_json = CAST(:card_ids AS JSONB),
                            pa_attempts_json = CAST(:attempts AS JSONB),
                            frozen_pa_json = CASE
                                WHEN :frozen_pa IS NULL THEN frozen_pa_json
                                ELSE CAST(:frozen_pa AS JSONB)
                            END,
                            frozen_pa_sha256 = COALESCE(:frozen_sha, frozen_pa_sha256),
                            final_decision = COALESCE(:decision, final_decision),
                            ext_meta_json = COALESCE(ext_meta_json, '{}'::jsonb) || CAST(:ext_meta AS JSONB)
                        WHERE run_id = :run_id
                        """
                    ),
                    {
                        "card_ids": json.dumps(selected_card_ids, ensure_ascii=False),
                        "attempts": json.dumps(pa_attempts, ensure_ascii=False),
                        "frozen_pa": (
                            json.dumps(frozen_pa_json, ensure_ascii=False)
                            if frozen_pa_json is not None
                            else None
                        ),
                        "frozen_sha": frozen_pa_sha256,
                        "decision": final_decision,
                        "ext_meta": json.dumps(ext_meta or {}, ensure_ascii=False),
                        "run_id": run_id,
                    },
                )

    async def commit_recommendation_atomically(
        self,
        rec: RecommendationRecord,
        macro_review_json: dict[str, Any],
        outbox_item: Optional[OutboxItem],
        now_utc: datetime,
    ) -> tuple[int, Optional[int]]:
        """F06-P09: Single PG transaction inserting TBL-09, updating TBL-08, and enqueuing TBL-15."""
        now = _ensure_utc(now_utc)
        async with self._session_factory() as session:
            async with session.begin():
                rec_res = await session.execute(
                    text(
                        """
                        INSERT INTO pa_recommendations (
                            run_id, symbol, direction, execution_timeframe, setup_name,
                            entry_zone_low, entry_zone_high, entry_ref_price,
                            initial_invalidation_level, magnet_target_1, computed_net_rr,
                            verdict, suggested_size_factor, macro_alignment, is_shadow,
                            cited_cards_json, da_reasons_json, user_feedback,
                            inferred_fill_status, ext_meta_json, created_at_utc
                        ) VALUES (
                            :run_id, :symbol, :direction, :execution_timeframe, :setup_name,
                            :entry_zone_low, :entry_zone_high, :entry_ref_price,
                            :initial_invalidation_level, :magnet_target_1, :computed_net_rr,
                            :verdict, :suggested_size_factor, :macro_alignment, :is_shadow,
                            CAST(:cited_cards_json AS JSONB), CAST(:da_reasons_json AS JSONB),
                            :user_feedback, :inferred_fill_status, CAST(:ext_meta_json AS JSONB),
                            :created_at_utc
                        )
                        RETURNING rec_id
                        """
                    ),
                    {
                        "run_id": rec.run_id,
                        "symbol": rec.symbol,
                        "direction": rec.direction,
                        "execution_timeframe": rec.execution_timeframe,
                        "setup_name": rec.setup_name,
                        "entry_zone_low": rec.entry_zone_low,
                        "entry_zone_high": rec.entry_zone_high,
                        "entry_ref_price": rec.entry_ref_price,
                        "initial_invalidation_level": rec.initial_invalidation_level,
                        "magnet_target_1": rec.magnet_target_1,
                        "computed_net_rr": rec.computed_net_rr,
                        "verdict": rec.verdict,
                        "suggested_size_factor": rec.suggested_size_factor,
                        "macro_alignment": rec.macro_alignment,
                        "is_shadow": rec.is_shadow,
                        "cited_cards_json": json.dumps(rec.cited_cards, ensure_ascii=False),
                        "da_reasons_json": json.dumps(rec.da_reasons, ensure_ascii=False),
                        "user_feedback": rec.user_feedback,
                        "inferred_fill_status": rec.inferred_fill_status,
                        "ext_meta_json": json.dumps(rec.ext_meta, ensure_ascii=False),
                        "created_at_utc": _ensure_utc(rec.created_at_utc),
                    },
                )
                rec_id = int(rec_res.scalar_one())

                await session.execute(
                    text(
                        """
                        UPDATE analysis_runs
                        SET macro_review_json = CAST(:mr_json AS JSONB),
                            final_decision = :decision
                        WHERE run_id = :run_id
                        """
                    ),
                    {
                        "mr_json": json.dumps(macro_review_json, ensure_ascii=False),
                        "decision": rec.verdict,
                        "run_id": rec.run_id,
                    },
                )

                outbox_id: Optional[int] = None
                if outbox_item is not None:
                    payload = dict(outbox_item.payload)
                    payload["rec_id"] = rec_id
                    ob_res = await session.execute(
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
                            "payload_json": json.dumps(payload, ensure_ascii=False),
                            "next_retry_at_utc": now,
                            "created_at_utc": now,
                        },
                    )
                    row = ob_res.first()
                    if row:
                        outbox_id = int(row[0])
                return rec_id, outbox_id


class InMemoryFusionRepository(FusionRepository):
    """Fast zero-dependency repository for deterministic F06 unit tests."""

    def __init__(self, outbox_repo: Optional[Any] = None) -> None:
        self._outbox_repo = outbox_repo
        self.recommendations: dict[int, RecommendationRecord] = {}
        self.active_positions: list[ActiveReferenceBand] = []
        self.analysis_runs: dict[str, dict[str, Any]] = {}
        self.outbox: dict[int, OutboxItem] = {}
        self._dedup_keys: set[str] = set()
        self._next_rec_id = 1
        self._next_outbox_id = 1

    async def list_active_overlap_bands(
        self,
        symbol: str,
        direction: str,
        since_utc: datetime,
    ) -> list[ActiveReferenceBand]:
        cutoff = _ensure_utc(since_utc)
        bands = [
            b
            for b in self.active_positions
            if b.symbol == symbol and b.direction == direction
        ]
        for rec in self.recommendations.values():
            if (
                rec.symbol == symbol
                and rec.direction == direction
                and not rec.is_shadow
                and rec.verdict in ("APPROVE_FULL", "APPROVE_REDUCED")
                and _ensure_utc(rec.created_at_utc) >= cutoff
            ):
                bands.append(
                    ActiveReferenceBand(
                        source="RECOMMENDATION",
                        ref_id=rec.rec_id or 0,
                        symbol=rec.symbol,
                        direction=rec.direction,
                        zone_low=rec.entry_zone_low,
                        zone_high=rec.entry_zone_high,
                    )
                )
        return bands

    async def record_dedup_suppression(
        self,
        run_id: str,
        macro_review_json: dict[str, Any],
        final_decision: str,
    ) -> None:
        entry = self.analysis_runs.setdefault(run_id, {})
        entry.update(
            {
                "macro_review_json": macro_review_json,
                "final_decision": final_decision,
                "dedup_suppressed": True,
            }
        )

    async def record_pa_run_result(
        self,
        *,
        run_id: str,
        selected_card_ids: list[str],
        pa_attempts: list[dict[str, Any]],
        frozen_pa_json: Optional[dict[str, Any]] = None,
        frozen_pa_sha256: Optional[str] = None,
        final_decision: Optional[str] = None,
        ext_meta: Optional[dict[str, Any]] = None,
    ) -> None:
        entry = self.analysis_runs.setdefault(run_id, {})
        entry["selected_card_ids_json"] = list(selected_card_ids)
        entry["pa_attempts_json"] = list(pa_attempts)
        if frozen_pa_json is not None:
            entry["frozen_pa_json"] = dict(frozen_pa_json)
        if frozen_pa_sha256 is not None:
            entry["frozen_pa_sha256"] = frozen_pa_sha256
        if final_decision is not None:
            entry["final_decision"] = final_decision
        if ext_meta:
            merged_meta = dict(entry.get("ext_meta_json") or {})
            merged_meta.update(ext_meta)
            entry["ext_meta_json"] = merged_meta

    async def commit_recommendation_atomically(
        self,
        rec: RecommendationRecord,
        macro_review_json: dict[str, Any],
        outbox_item: Optional[OutboxItem],
        now_utc: datetime,
    ) -> tuple[int, Optional[int]]:
        rid = self._next_rec_id
        self._next_rec_id += 1
        stored = rec.model_copy(update={"rec_id": rid})
        self.recommendations[rid] = stored
        entry = self.analysis_runs.setdefault(rec.run_id, {})
        entry.update(
            {
                "macro_review_json": macro_review_json,
                "final_decision": rec.verdict,
                "rec_id": rid,
            }
        )
        outbox_id: Optional[int] = None
        if outbox_item is not None and outbox_item.dedup_key not in self._dedup_keys:
            self._dedup_keys.add(outbox_item.dedup_key)
            oid = self._next_outbox_id
            self._next_outbox_id += 1
            payload = dict(outbox_item.payload)
            payload["rec_id"] = rid
            stored_item = outbox_item.model_copy(
                update={
                    "outbox_id": oid,
                    "payload": payload,
                    "status": "PENDING",
                    "next_retry_at_utc": _ensure_utc(now_utc),
                }
            )
            self.outbox[oid] = stored_item
            if self._outbox_repo is not None:
                shared_oid = await self._outbox_repo.enqueue_outbox(
                    stored_item.model_copy(update={"outbox_id": None}),
                    now_utc=_ensure_utc(now_utc),
                )
                if shared_oid is not None:
                    oid = shared_oid
            outbox_id = oid
        return rid, outbox_id
