"""Persistence repository for F01 tables (TBL-02..05): PostgreSQL 16+ & In-Memory test backend."""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.macro.models import (
    FilterStatus,
    MacroStateBoard,
    RawMessageRecord,
    StoredMacroEvent,
    UpcomingRiskWindow,
)

UTC = timezone.utc


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _decode_json(val: object, default: object) -> object:
    if val is None:
        return default
    if isinstance(val, (dict, list)):
        return val
    if isinstance(val, str):
        return json.loads(val)
    return default


class MacroRepository(ABC):
    """Abstract persistence contract for F01 tables (`TBL-02` .. `TBL-05`)."""

    @abstractmethod
    async def get_last_message_id(self, channel_id: str) -> Optional[int]: ...

    @abstractmethod
    async def insert_raw_message(self, record: RawMessageRecord) -> Optional[int]:
        """Insert into TBL-02 with UNIQUE(channel_id, message_id). Returns id or None if duplicate."""

    @abstractmethod
    async def update_raw_message_status(
        self,
        raw_id: int,
        filter_status: FilterStatus,
        merged_into_event_id: Optional[int] = None,
    ) -> None: ...

    @abstractmethod
    async def list_recent_passed_raw_messages(
        self, since_utc: datetime, limit: int = 5000
    ) -> list[tuple[RawMessageRecord, Optional[int]]]:
        """Return recent PASSED raw messages paired with their created macro_event_id (if any)."""

    @abstractmethod
    async def insert_macro_event(self, event: StoredMacroEvent) -> int: ...

    @abstractmethod
    async def get_macro_event(self, event_id: int) -> Optional[StoredMacroEvent]: ...

    @abstractmethod
    async def merge_duplicate_and_corroborate(
        self,
        raw_record: RawMessageRecord,
        target_event_id: int,
        channel_weight: float,
    ) -> tuple[Optional[int], Optional[StoredMacroEvent], bool]:
        """Atomically insert MERGED_DUP raw row and boost target event's corroboration/confidence.

        Returns `(raw_id, updated_event, elevated_to_impact_4)`.
        """

    @abstractmethod
    async def list_active_macro_events(
        self,
        now_utc: datetime,
        board_scope: str = "us_equity",
        symbol: Optional[str] = None,
        sector: Optional[str] = None,
        min_impact: int = 1,
        limit: int = 8,
    ) -> list[StoredMacroEvent]: ...

    @abstractmethod
    async def expire_outdated_macro_events(self, now_utc: datetime) -> int: ...

    @abstractmethod
    async def upsert_risk_window(self, window: UpcomingRiskWindow, now_utc: datetime) -> int: ...

    @abstractmethod
    async def list_upcoming_risk_windows(
        self,
        now_utc: datetime,
        horizon_hours: int = 24,
        board_scope: str = "us_equity",
    ) -> list[UpcomingRiskWindow]: ...

    @abstractmethod
    async def get_latest_state_board(
        self, board_scope: str = "us_equity"
    ) -> Optional[MacroStateBoard]: ...

    @abstractmethod
    async def save_state_board(self, board: MacroStateBoard) -> MacroStateBoard: ...

    async def list_state_board_history(
        self,
        board_scope: str = "us_equity",
        since_utc: Optional[datetime] = None,
        limit: int = 500,
    ) -> list[MacroStateBoard]:
        """Return historical MacroStateBoard snapshots in chronological order (oldest -> newest)."""
        latest = await self.get_latest_state_board(board_scope)
        return [latest] if latest is not None else []


class PostgreSQLMacroRepository(MacroRepository):
    """Production PostgreSQL 16+ repository for F01 (`TBL-02` .. `TBL-05`)."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]):
        self._session_factory = session_factory

    async def get_last_message_id(self, channel_id: str) -> Optional[int]:
        async with self._session_factory() as session:
            res = await session.execute(
                text("SELECT MAX(message_id) FROM tg_raw_messages WHERE channel_id = :cid"),
                {"cid": channel_id},
            )
            val = res.scalar()
            return int(val) if val is not None else None

    async def insert_raw_message(self, record: RawMessageRecord) -> Optional[int]:
        async with self._session_factory() as session:
            async with session.begin():
                res = await session.execute(
                    text(
                        """
                        INSERT INTO tg_raw_messages (
                            channel_id, channel_alias, message_id, published_at_utc,
                            raw_text, normalized_text, content_sha256, simhash_64,
                            entity_sig, filter_status, merged_into_event_id, created_at_utc
                        ) VALUES (
                            :channel_id, :channel_alias, :message_id, :published_at_utc,
                            :raw_text, :normalized_text, :content_sha256, :simhash_64,
                            :entity_sig, :filter_status, :merged_into_event_id, :created_at_utc
                        )
                        ON CONFLICT (channel_id, message_id) DO NOTHING
                        RETURNING id
                        """
                    ),
                    {
                        "channel_id": record.channel_id,
                        "channel_alias": record.channel_alias,
                        "message_id": record.message_id,
                        "published_at_utc": _ensure_utc(record.published_at_utc),
                        "raw_text": record.raw_text,
                        "normalized_text": record.normalized_text,
                        "content_sha256": record.content_sha256,
                        "simhash_64": record.simhash_64,
                        "entity_sig": record.entity_sig,
                        "filter_status": record.filter_status,
                        "merged_into_event_id": record.merged_into_event_id,
                        "created_at_utc": _ensure_utc(record.created_at_utc),
                    },
                )
                row = res.first()
                return int(row[0]) if row else None

    async def update_raw_message_status(
        self,
        raw_id: int,
        filter_status: FilterStatus,
        merged_into_event_id: Optional[int] = None,
    ) -> None:
        async with self._session_factory() as session:
            async with session.begin():
                await session.execute(
                    text(
                        """
                        UPDATE tg_raw_messages
                        SET filter_status = :status,
                            merged_into_event_id = COALESCE(:merged_id, merged_into_event_id)
                        WHERE id = :raw_id
                        """
                    ),
                    {
                        "status": filter_status,
                        "merged_id": merged_into_event_id,
                        "raw_id": raw_id,
                    },
                )

    async def list_recent_passed_raw_messages(
        self, since_utc: datetime, limit: int = 5000
    ) -> list[tuple[RawMessageRecord, Optional[int]]]:
        async with self._session_factory() as session:
            rows = (
                await session.execute(
                    text(
                        """
                        SELECT r.id, r.channel_id, r.channel_alias, r.message_id,
                               r.published_at_utc, r.raw_text, r.normalized_text,
                               r.content_sha256, r.simhash_64, r.entity_sig,
                               r.filter_status, r.merged_into_event_id, r.created_at_utc,
                               e.id AS macro_event_id
                        FROM tg_raw_messages r
                        LEFT JOIN macro_events e ON e.first_raw_msg_id = r.id
                        WHERE r.filter_status = 'PASSED'
                          AND r.created_at_utc >= :since_utc
                        ORDER BY r.created_at_utc ASC
                        LIMIT :limit
                        """
                    ),
                    {"since_utc": _ensure_utc(since_utc), "limit": limit},
                )
            ).fetchall()
        out: list[tuple[RawMessageRecord, Optional[int]]] = []
        for r in rows:
            rec = RawMessageRecord(
                id=int(r[0]),
                channel_id=str(r[1]),
                channel_alias=str(r[2]),
                message_id=int(r[3]),
                published_at_utc=_ensure_utc(r[4]),
                raw_text=str(r[5]),
                normalized_text=str(r[6]),
                content_sha256=str(r[7]),
                simhash_64=int(r[8]),
                entity_sig=r[9],
                filter_status=r[10],
                merged_into_event_id=int(r[11]) if r[11] is not None else None,
                created_at_utc=_ensure_utc(r[12]),
            )
            ev_id = int(r[13]) if r[13] is not None else None
            out.append((rec, ev_id))
        return out

    async def insert_macro_event(self, event: StoredMacroEvent) -> int:
        async with self._session_factory() as session:
            async with session.begin():
                res = await session.execute(
                    text(
                        """
                        INSERT INTO macro_events (
                            first_raw_msg_id, is_market_relevant, asset_classes_json,
                            symbols_json, sectors_json, event_type, direction_json,
                            impact_score, corroboration_count, weighted_confidence,
                            concise_summary_zh, expires_at_utc, is_expired,
                            ext_meta_json, created_at_utc
                        ) VALUES (
                            :first_raw_msg_id, :is_market_relevant,
                            CAST(:asset_classes_json AS JSONB),
                            CAST(:symbols_json AS JSONB),
                            CAST(:sectors_json AS JSONB),
                            :event_type, CAST(:direction_json AS JSONB),
                            :impact_score, :corroboration_count, :weighted_confidence,
                            :concise_summary_zh, :expires_at_utc, :is_expired,
                            CAST(:ext_meta_json AS JSONB), :created_at_utc
                        )
                        RETURNING id
                        """
                    ),
                    {
                        "first_raw_msg_id": event.first_raw_msg_id,
                        "is_market_relevant": event.is_market_relevant,
                        "asset_classes_json": json.dumps(event.asset_classes, ensure_ascii=False),
                        "symbols_json": json.dumps(event.symbols, ensure_ascii=False),
                        "sectors_json": json.dumps(event.sectors, ensure_ascii=False),
                        "event_type": event.event_type,
                        "direction_json": json.dumps(event.direction_by_asset, ensure_ascii=False),
                        "impact_score": event.impact_score,
                        "corroboration_count": event.corroboration_count,
                        "weighted_confidence": min(5.0, float(event.weighted_confidence)),
                        "concise_summary_zh": event.concise_summary_zh[:160],
                        "expires_at_utc": _ensure_utc(event.expires_at_utc),
                        "is_expired": event.is_expired,
                        "ext_meta_json": json.dumps(event.ext_meta, ensure_ascii=False),
                        "created_at_utc": _ensure_utc(event.created_at_utc),
                    },
                )
                return int(res.scalar_one())

    @staticmethod
    def _row_to_event(r: tuple) -> StoredMacroEvent:
        return StoredMacroEvent(
            id=int(r[0]),
            first_raw_msg_id=int(r[1]),
            is_market_relevant=bool(r[2]),
            asset_classes=list(_decode_json(r[3], [])),  # type: ignore[arg-type]
            symbols=list(_decode_json(r[4], [])),  # type: ignore[arg-type]
            sectors=list(_decode_json(r[5], [])),  # type: ignore[arg-type]
            event_type=r[6],
            direction_by_asset=dict(_decode_json(r[7], {})),  # type: ignore[arg-type]
            impact_score=int(r[8]),
            corroboration_count=int(r[9]),
            weighted_confidence=float(r[10]),
            concise_summary_zh=str(r[11]),
            expires_at_utc=_ensure_utc(r[12]),
            is_expired=bool(r[13]),
            ext_meta=dict(_decode_json(r[14], {})),  # type: ignore[arg-type]
            created_at_utc=_ensure_utc(r[15]),
        )

    async def get_macro_event(self, event_id: int) -> Optional[StoredMacroEvent]:
        async with self._session_factory() as session:
            row = (
                await session.execute(
                    text(
                        """
                        SELECT id, first_raw_msg_id, is_market_relevant, asset_classes_json,
                               symbols_json, sectors_json, event_type, direction_json,
                               impact_score, corroboration_count, weighted_confidence,
                               concise_summary_zh, expires_at_utc, is_expired,
                               ext_meta_json, created_at_utc
                        FROM macro_events
                        WHERE id = :eid
                        """
                    ),
                    {"eid": event_id},
                )
            ).first()
            return self._row_to_event(tuple(row)) if row else None

    async def merge_duplicate_and_corroborate(
        self,
        raw_record: RawMessageRecord,
        target_event_id: int,
        channel_weight: float,
    ) -> tuple[Optional[int], Optional[StoredMacroEvent], bool]:
        elevated = False
        async with self._session_factory() as session:
            async with session.begin():
                res = await session.execute(
                    text(
                        """
                        INSERT INTO tg_raw_messages (
                            channel_id, channel_alias, message_id, published_at_utc,
                            raw_text, normalized_text, content_sha256, simhash_64,
                            entity_sig, filter_status, merged_into_event_id, created_at_utc
                        ) VALUES (
                            :channel_id, :channel_alias, :message_id, :published_at_utc,
                            :raw_text, :normalized_text, :content_sha256, :simhash_64,
                            :entity_sig, 'MERGED_DUP', :merged_into_event_id, :created_at_utc
                        )
                        ON CONFLICT (channel_id, message_id) DO NOTHING
                        RETURNING id
                        """
                    ),
                    {
                        "channel_id": raw_record.channel_id,
                        "channel_alias": raw_record.channel_alias,
                        "message_id": raw_record.message_id,
                        "published_at_utc": _ensure_utc(raw_record.published_at_utc),
                        "raw_text": raw_record.raw_text,
                        "normalized_text": raw_record.normalized_text,
                        "content_sha256": raw_record.content_sha256,
                        "simhash_64": raw_record.simhash_64,
                        "entity_sig": raw_record.entity_sig,
                        "merged_into_event_id": target_event_id,
                        "created_at_utc": _ensure_utc(raw_record.created_at_utc),
                    },
                )
                row = res.first()
                if not row:
                    return None, None, False
                raw_id = int(row[0])

                ev_row = (
                    await session.execute(
                        text(
                            """
                            SELECT id, impact_score, corroboration_count, weighted_confidence
                            FROM macro_events
                            WHERE id = :eid
                            FOR UPDATE
                            """
                        ),
                        {"eid": target_event_id},
                    )
                ).first()
                if not ev_row:
                    return raw_id, None, False

                old_impact = int(ev_row[1])
                new_corrob = int(ev_row[2]) + 1
                new_conf = min(5.0, float(ev_row[3]) + float(channel_weight) * 0.5)
                new_impact = old_impact
                if old_impact == 3 and new_corrob >= 4:
                    new_impact = 4
                    elevated = True

                updated = (
                    await session.execute(
                        text(
                            """
                            UPDATE macro_events
                            SET corroboration_count = :corrob,
                                weighted_confidence = :conf,
                                impact_score = :impact
                            WHERE id = :eid
                            RETURNING id, first_raw_msg_id, is_market_relevant, asset_classes_json,
                                      symbols_json, sectors_json, event_type, direction_json,
                                      impact_score, corroboration_count, weighted_confidence,
                                      concise_summary_zh, expires_at_utc, is_expired,
                                      ext_meta_json, created_at_utc
                            """
                        ),
                        {
                            "corrob": new_corrob,
                            "conf": new_conf,
                            "impact": new_impact,
                            "eid": target_event_id,
                        },
                    )
                ).first()
                return raw_id, (self._row_to_event(tuple(updated)) if updated else None), elevated

    async def list_active_macro_events(
        self,
        now_utc: datetime,
        board_scope: str = "us_equity",
        symbol: Optional[str] = None,
        sector: Optional[str] = None,
        min_impact: int = 1,
        limit: int = 8,
    ) -> list[StoredMacroEvent]:
        async with self._session_factory() as session:
            rows = (
                await session.execute(
                    text(
                        """
                        SELECT id, first_raw_msg_id, is_market_relevant, asset_classes_json,
                               symbols_json, sectors_json, event_type, direction_json,
                               impact_score, corroboration_count, weighted_confidence,
                               concise_summary_zh, expires_at_utc, is_expired,
                               ext_meta_json, created_at_utc
                        FROM macro_events
                        WHERE is_expired = FALSE
                          AND is_market_relevant = TRUE
                          AND expires_at_utc > :now_utc
                          AND impact_score >= :min_impact
                        ORDER BY (
                            impact_score * LEAST(weighted_confidence, 2.2)
                            / (1.0 + GREATEST(0.0, EXTRACT(EPOCH FROM (:now_utc - created_at_utc)) / 3600.0) / 10.0)
                        ) DESC, created_at_utc DESC
                        LIMIT 200
                        """
                    ),
                    {"now_utc": _ensure_utc(now_utc), "min_impact": min_impact},
                )
            ).fetchall()

        matched: list[StoredMacroEvent] = []
        for r in rows:
            ev = self._row_to_event(tuple(r))
            scope_ok = board_scope in ev.asset_classes
            sym_ok = bool(symbol and symbol in ev.symbols)
            sec_ok = bool(sector and sector in ev.sectors)
            if scope_ok or sym_ok or sec_ok or (board_scope == "us_equity" and bool(ev.symbols)):
                matched.append(ev)
                if len(matched) >= limit:
                    break
        return matched

    async def expire_outdated_macro_events(self, now_utc: datetime) -> int:
        async with self._session_factory() as session:
            async with session.begin():
                res = await session.execute(
                    text(
                        """
                        UPDATE macro_events
                        SET is_expired = TRUE
                        WHERE is_expired = FALSE
                          AND expires_at_utc <= :now_utc
                        """
                    ),
                    {"now_utc": _ensure_utc(now_utc)},
                )
                return int(res.rowcount or 0)

    async def upsert_risk_window(self, window: UpcomingRiskWindow, now_utc: datetime) -> int:
        start_utc = _ensure_utc(window.start_utc)
        end_utc = _ensure_utc(window.end_utc)
        created = _ensure_utc(window.created_at_utc or now_utc)
        lo = start_utc - timedelta(minutes=15)
        hi = start_utc + timedelta(minutes=15)

        async with self._session_factory() as session:
            async with session.begin():
                existing = (
                    await session.execute(
                        text(
                            """
                            SELECT id FROM upcoming_risk_windows
                            WHERE event_name = :name
                              AND start_utc BETWEEN :lo AND :hi
                            LIMIT 1
                            """
                        ),
                        {"name": window.event_name, "lo": lo, "hi": hi},
                    )
                ).first()
                if existing:
                    wid = int(existing[0])
                    await session.execute(
                        text(
                            """
                            UPDATE upcoming_risk_windows
                            SET start_utc = :start_utc,
                                end_utc = :end_utc,
                                severity = :severity,
                                affected_assets_json = CAST(:assets_json AS JSONB),
                                macro_event_id = COALESCE(:macro_event_id, macro_event_id)
                            WHERE id = :wid
                            """
                        ),
                        {
                            "start_utc": start_utc,
                            "end_utc": end_utc,
                            "severity": window.severity,
                            "assets_json": json.dumps(window.affected_assets, ensure_ascii=False),
                            "macro_event_id": window.macro_event_id,
                            "wid": wid,
                        },
                    )
                    return wid

                res = await session.execute(
                    text(
                        """
                        INSERT INTO upcoming_risk_windows (
                            macro_event_id, event_name, start_utc, end_utc,
                            affected_assets_json, severity, source, created_at_utc
                        ) VALUES (
                            :macro_event_id, :event_name, :start_utc, :end_utc,
                            CAST(:assets_json AS JSONB), :severity, :source, :created_at_utc
                        )
                        RETURNING id
                        """
                    ),
                    {
                        "macro_event_id": window.macro_event_id,
                        "event_name": window.event_name,
                        "start_utc": start_utc,
                        "end_utc": end_utc,
                        "assets_json": json.dumps(window.affected_assets, ensure_ascii=False),
                        "severity": window.severity,
                        "source": window.source,
                        "created_at_utc": created,
                    },
                )
                return int(res.scalar_one())

    async def list_upcoming_risk_windows(
        self,
        now_utc: datetime,
        horizon_hours: int = 24,
        board_scope: str = "us_equity",
    ) -> list[UpcomingRiskWindow]:
        now = _ensure_utc(now_utc)
        upper = now + timedelta(hours=horizon_hours)
        async with self._session_factory() as session:
            rows = (
                await session.execute(
                    text(
                        """
                        SELECT id, macro_event_id, event_name, start_utc, end_utc,
                               affected_assets_json, severity, source, created_at_utc
                        FROM upcoming_risk_windows
                        WHERE end_utc >= :now_utc
                          AND start_utc <= :upper_utc
                        ORDER BY start_utc ASC
                        """
                    ),
                    {"now_utc": now, "upper_utc": upper},
                )
            ).fetchall()
        windows: list[UpcomingRiskWindow] = []
        for r in rows:
            assets = list(_decode_json(r[5], ["us_equity"]))  # type: ignore[arg-type]
            if board_scope in assets or not assets:
                windows.append(
                    UpcomingRiskWindow(
                        id=int(r[0]),
                        macro_event_id=int(r[1]) if r[1] is not None else None,
                        event_name=str(r[2]),
                        start_utc=_ensure_utc(r[3]),
                        end_utc=_ensure_utc(r[4]),
                        affected_assets=assets,
                        severity=r[6],
                        source=r[7],
                        created_at_utc=_ensure_utc(r[8]),
                    )
                )
        return windows

    async def get_latest_state_board(
        self, board_scope: str = "us_equity"
    ) -> Optional[MacroStateBoard]:
        async with self._session_factory() as session:
            row = (
                await session.execute(
                    text(
                        """
                        SELECT id, board_scope, snapshot_version, net_bias, dominant_narrative,
                               key_drivers_json, sector_bias_json, active_event_ids_json,
                               last_high_impact_at_utc, updated_at_utc, analysis_meta_json
                        FROM macro_state_snapshots
                        WHERE board_scope = :scope
                        ORDER BY snapshot_version DESC
                        LIMIT 1
                        """
                    ),
                    {"scope": board_scope},
                )
            ).first()
            if not row:
                return None
            return MacroStateBoard(
                id=int(row[0]),
                board_scope=row[1],
                snapshot_version=int(row[2]),
                net_bias=row[3],
                dominant_narrative=str(row[4]),
                key_drivers=list(_decode_json(row[5], [])),  # type: ignore[arg-type]
                sector_bias=dict(_decode_json(row[6], {})),  # type: ignore[arg-type]
                active_event_ids=list(_decode_json(row[7], [])),  # type: ignore[arg-type]
                last_high_impact_at=_ensure_utc(row[8]) if row[8] is not None else None,
                updated_at_utc=_ensure_utc(row[9]),
                analysis_meta=dict(_decode_json(row[10], {})),  # type: ignore[arg-type]
            )

    async def save_state_board(self, board: MacroStateBoard) -> MacroStateBoard:
        async with self._session_factory() as session:
            async with session.begin():
                prev_ver = (
                    await session.execute(
                        text(
                            "SELECT COALESCE(MAX(snapshot_version), 0) FROM macro_state_snapshots WHERE board_scope = :scope"
                        ),
                        {"scope": board.board_scope},
                    )
                ).scalar_one()
                next_ver = int(prev_ver) + 1
                res = await session.execute(
                    text(
                        """
                        INSERT INTO macro_state_snapshots (
                            board_scope, snapshot_version, net_bias, dominant_narrative,
                            key_drivers_json, sector_bias_json, active_event_ids_json,
                            last_high_impact_at_utc, updated_at_utc, analysis_meta_json
                        ) VALUES (
                            :board_scope, :snapshot_version, :net_bias, :dominant_narrative,
                            CAST(:key_drivers_json AS JSONB),
                            CAST(:sector_bias_json AS JSONB),
                            CAST(:active_event_ids_json AS JSONB),
                            :last_high_impact_at_utc, :updated_at_utc,
                            CAST(:analysis_meta_json AS JSONB)
                        )
                        RETURNING id
                        """
                    ),
                    {
                        "board_scope": board.board_scope,
                        "snapshot_version": next_ver,
                        "net_bias": board.net_bias,
                        "dominant_narrative": board.dominant_narrative[:280],
                        "key_drivers_json": json.dumps(board.key_drivers[:5], ensure_ascii=False),
                        "sector_bias_json": json.dumps(board.sector_bias, ensure_ascii=False),
                        "active_event_ids_json": json.dumps(board.active_event_ids, ensure_ascii=False),
                        "last_high_impact_at_utc": (
                            _ensure_utc(board.last_high_impact_at)
                            if board.last_high_impact_at is not None
                            else None
                        ),
                        "updated_at_utc": _ensure_utc(board.updated_at_utc),
                        "analysis_meta_json": json.dumps(board.analysis_meta or {}, ensure_ascii=False),
                    },
                )
                bid = int(res.scalar_one())
        return board.model_copy(update={"id": bid, "snapshot_version": next_ver})

    async def list_state_board_history(
        self,
        board_scope: str = "us_equity",
        since_utc: Optional[datetime] = None,
        limit: int = 500,
    ) -> list[MacroStateBoard]:
        where_clauses = ["board_scope = :scope"]
        params: dict[str, Any] = {"scope": board_scope, "lim": max(1, int(limit))}
        if since_utc is not None:
            where_clauses.append("updated_at_utc >= :since_utc")
            params["since_utc"] = _ensure_utc(since_utc)

        sql = (
            "SELECT id, board_scope, snapshot_version, net_bias, dominant_narrative, "
            "       key_drivers_json, sector_bias_json, active_event_ids_json, "
            "       last_high_impact_at_utc, updated_at_utc, analysis_meta_json "
            "FROM macro_state_snapshots "
            f"WHERE {' AND '.join(where_clauses)} "
            "ORDER BY snapshot_version DESC "
            "LIMIT :lim"
        )
        async with self._session_factory() as session:
            rows = (await session.execute(text(sql), params)).fetchall()

        boards: list[MacroStateBoard] = []
        for row in reversed(rows):
            boards.append(
                MacroStateBoard(
                    id=int(row[0]),
                    board_scope=row[1],
                    snapshot_version=int(row[2]),
                    net_bias=row[3],
                    dominant_narrative=str(row[4]),
                    key_drivers=list(_decode_json(row[5], [])),  # type: ignore[arg-type]
                    sector_bias=dict(_decode_json(row[6], {})),  # type: ignore[arg-type]
                    active_event_ids=list(_decode_json(row[7], [])),  # type: ignore[arg-type]
                    last_high_impact_at=_ensure_utc(row[8]) if row[8] is not None else None,
                    updated_at_utc=_ensure_utc(row[9]),
                    analysis_meta=dict(_decode_json(row[10], {})),  # type: ignore[arg-type]
                )
            )
        return boards


class InMemoryMacroRepository(MacroRepository):
    """Fast zero-dependency repository for unit tests and offline POC-2 replay."""

    def __init__(self) -> None:
        self.raw_messages: dict[int, RawMessageRecord] = {}
        self._channel_msg_index: dict[tuple[str, int], int] = {}
        self.macro_events: dict[int, StoredMacroEvent] = {}
        self._raw_to_event: dict[int, int] = {}
        self.risk_windows: dict[int, UpcomingRiskWindow] = {}
        self.state_boards: list[MacroStateBoard] = []
        self._next_raw_id = 1
        self._next_event_id = 1
        self._next_window_id = 1
        self._next_board_id = 1

    async def get_last_message_id(self, channel_id: str) -> Optional[int]:
        ids = [r.message_id for r in self.raw_messages.values() if r.channel_id == channel_id]
        return max(ids) if ids else None

    async def insert_raw_message(self, record: RawMessageRecord) -> Optional[int]:
        key = (record.channel_id, record.message_id)
        if key in self._channel_msg_index:
            return None
        rid = self._next_raw_id
        self._next_raw_id += 1
        stored = record.model_copy(
            update={
                "id": rid,
                "published_at_utc": _ensure_utc(record.published_at_utc),
                "created_at_utc": _ensure_utc(record.created_at_utc),
            }
        )
        self.raw_messages[rid] = stored
        self._channel_msg_index[key] = rid
        return rid

    async def update_raw_message_status(
        self,
        raw_id: int,
        filter_status: FilterStatus,
        merged_into_event_id: Optional[int] = None,
    ) -> None:
        if raw_id in self.raw_messages:
            cur = self.raw_messages[raw_id]
            self.raw_messages[raw_id] = cur.model_copy(
                update={
                    "filter_status": filter_status,
                    "merged_into_event_id": (
                        merged_into_event_id
                        if merged_into_event_id is not None
                        else cur.merged_into_event_id
                    ),
                }
            )

    async def list_recent_passed_raw_messages(
        self, since_utc: datetime, limit: int = 5000
    ) -> list[tuple[RawMessageRecord, Optional[int]]]:
        cutoff = _ensure_utc(since_utc)
        rows = [
            r
            for r in self.raw_messages.values()
            if r.filter_status == "PASSED" and r.created_at_utc >= cutoff
        ]
        rows.sort(key=lambda r: r.created_at_utc)
        return [(r, self._raw_to_event.get(r.id or -1)) for r in rows[:limit]]

    async def insert_macro_event(self, event: StoredMacroEvent) -> int:
        eid = self._next_event_id
        self._next_event_id += 1
        stored = event.model_copy(
            update={
                "id": eid,
                "expires_at_utc": _ensure_utc(event.expires_at_utc),
                "created_at_utc": _ensure_utc(event.created_at_utc),
            }
        )
        self.macro_events[eid] = stored
        self._raw_to_event[event.first_raw_msg_id] = eid
        return eid

    async def get_macro_event(self, event_id: int) -> Optional[StoredMacroEvent]:
        return self.macro_events.get(event_id)

    async def merge_duplicate_and_corroborate(
        self,
        raw_record: RawMessageRecord,
        target_event_id: int,
        channel_weight: float,
    ) -> tuple[Optional[int], Optional[StoredMacroEvent], bool]:
        raw_id = await self.insert_raw_message(
            raw_record.model_copy(
                update={"filter_status": "MERGED_DUP", "merged_into_event_id": target_event_id}
            )
        )
        if raw_id is None:
            return None, None, False
        ev = self.macro_events.get(target_event_id)
        if ev is None:
            return raw_id, None, False
        new_corrob = ev.corroboration_count + 1
        new_conf = min(5.0, ev.weighted_confidence + channel_weight * 0.5)
        new_impact = ev.impact_score
        elevated = False
        if ev.impact_score == 3 and new_corrob >= 4:
            new_impact = 4
            elevated = True
        updated = ev.model_copy(
            update={
                "corroboration_count": new_corrob,
                "weighted_confidence": new_conf,
                "impact_score": new_impact,
            }
        )
        self.macro_events[target_event_id] = updated
        return raw_id, updated, elevated

    async def list_active_macro_events(
        self,
        now_utc: datetime,
        board_scope: str = "us_equity",
        symbol: Optional[str] = None,
        sector: Optional[str] = None,
        min_impact: int = 1,
        limit: int = 8,
    ) -> list[StoredMacroEvent]:
        now = _ensure_utc(now_utc)
        candidates = []
        for ev in self.macro_events.values():
            if ev.is_expired or not ev.is_market_relevant:
                continue
            if ev.expires_at_utc <= now or ev.impact_score < min_impact:
                continue
            scope_ok = board_scope in ev.asset_classes
            sym_ok = bool(symbol and symbol in ev.symbols)
            sec_ok = bool(sector and sector in ev.sectors)
            if scope_ok or sym_ok or sec_ok or (board_scope == "us_equity" and bool(ev.symbols)):
                candidates.append(ev)
        def _recency_rank(e: StoredMacroEvent) -> tuple[float, datetime]:
            age_h = max(0.0, (now - e.created_at_utc).total_seconds() / 3600.0)
            score = (e.impact_score * min(float(e.weighted_confidence), 2.2)) / (1.0 + age_h / 10.0)
            return (score, e.created_at_utc)

        candidates.sort(key=_recency_rank, reverse=True)
        return candidates[:limit]

    async def expire_outdated_macro_events(self, now_utc: datetime) -> int:
        now = _ensure_utc(now_utc)
        expired = 0
        for eid, ev in list(self.macro_events.items()):
            if not ev.is_expired and ev.expires_at_utc <= now:
                self.macro_events[eid] = ev.model_copy(update={"is_expired": True})
                expired += 1
        return expired

    async def upsert_risk_window(self, window: UpcomingRiskWindow, now_utc: datetime) -> int:
        start = _ensure_utc(window.start_utc)
        end = _ensure_utc(window.end_utc)
        for wid, cur in list(self.risk_windows.items()):
            if cur.event_name == window.event_name and abs((cur.start_utc - start).total_seconds()) <= 900:
                self.risk_windows[wid] = cur.model_copy(
                    update={
                        "start_utc": start,
                        "end_utc": end,
                        "severity": window.severity,
                        "affected_assets": list(window.affected_assets),
                        "macro_event_id": window.macro_event_id or cur.macro_event_id,
                    }
                )
                return wid
        wid = self._next_window_id
        self._next_window_id += 1
        self.risk_windows[wid] = window.model_copy(
            update={
                "id": wid,
                "start_utc": start,
                "end_utc": end,
                "created_at_utc": _ensure_utc(window.created_at_utc or now_utc),
            }
        )
        return wid

    async def list_upcoming_risk_windows(
        self,
        now_utc: datetime,
        horizon_hours: int = 24,
        board_scope: str = "us_equity",
    ) -> list[UpcomingRiskWindow]:
        now = _ensure_utc(now_utc)
        upper = now + timedelta(hours=horizon_hours)
        out = [
            w
            for w in self.risk_windows.values()
            if w.end_utc >= now
            and w.start_utc <= upper
            and (board_scope in w.affected_assets or not w.affected_assets)
        ]
        out.sort(key=lambda w: w.start_utc)
        return out

    async def get_latest_state_board(
        self, board_scope: str = "us_equity"
    ) -> Optional[MacroStateBoard]:
        matching = [b for b in self.state_boards if b.board_scope == board_scope]
        return matching[-1] if matching else None

    async def save_state_board(self, board: MacroStateBoard) -> MacroStateBoard:
        prev = await self.get_latest_state_board(board.board_scope)
        next_ver = (prev.snapshot_version + 1) if prev else 1
        bid = self._next_board_id
        self._next_board_id += 1
        saved = board.model_copy(
            update={
                "id": bid,
                "snapshot_version": next_ver,
                "dominant_narrative": board.dominant_narrative[:280],
                "key_drivers": board.key_drivers[:5],
                "updated_at_utc": _ensure_utc(board.updated_at_utc),
            }
        )
        self.state_boards.append(saved)
        return saved

    async def list_state_board_history(
        self,
        board_scope: str = "us_equity",
        since_utc: Optional[datetime] = None,
        limit: int = 500,
    ) -> list[MacroStateBoard]:
        matching = [b for b in self.state_boards if b.board_scope == board_scope]
        if since_utc is not None:
            cutoff = _ensure_utc(since_utc)
            matching = [b for b in matching if _ensure_utc(b.updated_at_utc) >= cutoff]
        matching.sort(key=lambda b: b.snapshot_version)
        lim = max(1, int(limit))
        return matching[-lim:]

