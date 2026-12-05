"""F08 Persistence Store for TBL-10 (`tracked_positions`), TBL-11 (`invalidation_alerts`), and atomic TBL-15 P2 outbox."""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.storage.repositories import OutboxItem

UTC = timezone.utc

PositionStatus = Literal["ACTIVE", "CLOSED", "ARCHIVED"]
AlertSeverity = Literal["YELLOW", "ORANGE", "RED"]
AlertTriggerTF = Literal["1H", "1D", "MACRO", "EARNINGS"]


class DuplicatePositionBindError(RuntimeError):
    """ERR-F08-001: Attempted duplicate bind for an already-tracked `rec_id`."""

    error_code = "ERR-F08-001"


class InvalidCustomEntryPriceError(ValueError):
    """ERR-F08-002: Custom actual entry price falls outside `entry_ref ± 10%` or is invalid."""

    error_code = "ERR-F08-002"


def _ensure_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _decode_json(val: object, default: object) -> object:
    if val is None:
        return default
    if isinstance(val, (dict, list)):
        return val
    if isinstance(val, str):
        return json.loads(val)
    return default


class TrackedPosition(BaseModel):
    """Persistence model for TBL-10 (`tracked_positions`)."""

    position_id: Optional[int] = None
    rec_id: int
    symbol: str
    direction: Literal["LONG", "SHORT"]
    monitor_timeframe: Literal["1H", "1D"] = "1H"
    entry_ref_price: float
    actual_entry_price: Optional[float] = None
    initial_invalidation_level: float
    current_major_swing_level: float
    signal_bar_extreme: float
    origin_setup_type: str = "SETUP"
    origin_card_ids: list[str] = Field(default_factory=list)
    stop_zone_touch_count: int = 0
    bars_since_entry: int = 0
    status: PositionStatus = "ACTIVE"
    entered_at_utc: datetime
    closed_at_utc: Optional[datetime] = None
    last_checked_bar_utc: Optional[datetime] = None
    ext_meta: dict[str, Any] = Field(default_factory=dict)


class InvalidationAlertRecord(BaseModel):
    """Persistence model for TBL-11 (`invalidation_alerts`)."""

    alert_id: Optional[int] = None
    position_id: int
    inv_rule_id: str
    severity: AlertSeverity
    trigger_timeframe: AlertTriggerTF
    trigger_bar_close_utc: datetime
    trigger_price: float
    evidence_zh: str
    cited_cards: list[dict[str, str]] = Field(default_factory=list)
    chart_path: Optional[str] = None
    user_ack: Literal["NONE", "CLOSED", "HOLD_WATCH", "FALSE_ALERT"] = "NONE"
    tg_message_id: Optional[int] = None
    created_at_utc: datetime


class PositionRepository(ABC):
    """Abstract storage layer for F08 (`TBL-10`, `TBL-11`, atomic `TBL-15` P2 enqueue)."""

    @abstractmethod
    async def create_position(self, pos: TrackedPosition) -> tuple[TrackedPosition, bool]:
        """Insert TBL-10 respecting UNIQUE(rec_id). Returns `(position, created_new)`."""

    @abstractmethod
    async def get_position(self, position_id: int) -> Optional[TrackedPosition]: ...

    @abstractmethod
    async def get_position_by_rec_id(self, rec_id: int) -> Optional[TrackedPosition]: ...

    @abstractmethod
    async def list_active_positions(
        self, symbol: Optional[str] = None
    ) -> list[TrackedPosition]: ...

    @abstractmethod
    async def update_actual_entry_price(
        self, position_id: int, actual_price: float
    ) -> TrackedPosition: ...

    @abstractmethod
    async def update_position_tracking(
        self,
        position_id: int,
        current_major_swing_level: float,
        stop_zone_touch_count: int,
        bars_since_entry: int,
        last_checked_bar_utc: datetime,
        ext_meta: Optional[dict[str, Any]] = None,
    ) -> TrackedPosition: ...

    @abstractmethod
    async def close_position(
        self, position_id: int, closed_at_utc: datetime, new_status: Literal["CLOSED", "ARCHIVED"] = "CLOSED"
    ) -> Optional[TrackedPosition]: ...

    @abstractmethod
    async def list_recent_alerts(
        self, position_id: int, since_utc: datetime
    ) -> list[InvalidationAlertRecord]: ...

    @abstractmethod
    async def commit_alert_atomically(
        self,
        alert: InvalidationAlertRecord,
        outbox_item: OutboxItem,
        now_utc: datetime,
    ) -> tuple[Optional[int], Optional[int]]:
        """Atomically insert TBL-11 (`ON CONFLICT DO NOTHING`) and TBL-15 P2 outbox (`AT_LEAST_ONCE`).

        Returns `(alert_id, outbox_id)`. If duplicate alert, returns `(None, None)`.
        """


class PostgreSQLPositionRepository(PositionRepository):
    """Production PostgreSQL 16+ repository for F08 (`TBL-10`, `TBL-11`, `TBL-15`)."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]):
        self._session_factory = session_factory

    @staticmethod
    def _row_to_pos(r: tuple) -> TrackedPosition:
        return TrackedPosition(
            position_id=int(r[0]),
            rec_id=int(r[1]),
            symbol=str(r[2]),
            direction=r[3],
            monitor_timeframe=r[4],
            entry_ref_price=float(r[5]),
            actual_entry_price=float(r[6]) if r[6] is not None else None,
            initial_invalidation_level=float(r[7]),
            current_major_swing_level=float(r[8]),
            signal_bar_extreme=float(r[9]),
            origin_setup_type=str(r[10]),
            origin_card_ids=list(_decode_json(r[11], [])),  # type: ignore[arg-type]
            stop_zone_touch_count=int(r[12]),
            bars_since_entry=int(r[13]),
            status=r[14],
            entered_at_utc=_ensure_utc(r[15]),
            closed_at_utc=_ensure_utc(r[16]) if r[16] is not None else None,
            last_checked_bar_utc=_ensure_utc(r[17]) if r[17] is not None else None,
            ext_meta=dict(_decode_json(r[18], {})),  # type: ignore[arg-type]
        )

    @staticmethod
    def _row_to_alert(r: tuple) -> InvalidationAlertRecord:
        return InvalidationAlertRecord(
            alert_id=int(r[0]),
            position_id=int(r[1]),
            inv_rule_id=str(r[2]),
            severity=r[3],
            trigger_timeframe=r[4],
            trigger_bar_close_utc=_ensure_utc(r[5]),
            trigger_price=float(r[6]),
            evidence_zh=str(r[7]),
            cited_cards=list(_decode_json(r[8], [])),  # type: ignore[arg-type]
            chart_path=r[9],
            user_ack=r[10],
            tg_message_id=int(r[11]) if r[11] is not None else None,
            created_at_utc=_ensure_utc(r[12]),
        )

    async def create_position(self, pos: TrackedPosition) -> tuple[TrackedPosition, bool]:
        async with self._session_factory() as session:
            async with session.begin():
                res = await session.execute(
                    text(
                        """
                        INSERT INTO tracked_positions (
                            rec_id, symbol, direction, monitor_timeframe,
                            entry_ref_price, actual_entry_price,
                            initial_invalidation_level, current_major_swing_level,
                            signal_bar_extreme, origin_setup_type, origin_card_ids_json,
                            stop_zone_touch_count, bars_since_entry, status,
                            entered_at_utc, ext_meta_json
                        ) VALUES (
                            :rec_id, :symbol, :direction, :monitor_timeframe,
                            :entry_ref_price, :actual_entry_price,
                            :initial_invalidation_level, :current_major_swing_level,
                            :signal_bar_extreme, :origin_setup_type,
                            CAST(:origin_card_ids_json AS JSONB),
                            :stop_zone_touch_count, :bars_since_entry, 'ACTIVE',
                            :entered_at_utc, CAST(:ext_meta_json AS JSONB)
                        )
                        ON CONFLICT (rec_id) DO NOTHING
                        RETURNING position_id
                        """
                    ),
                    {
                        "rec_id": pos.rec_id,
                        "symbol": pos.symbol,
                        "direction": pos.direction,
                        "monitor_timeframe": pos.monitor_timeframe,
                        "entry_ref_price": pos.entry_ref_price,
                        "actual_entry_price": pos.actual_entry_price,
                        "initial_invalidation_level": pos.initial_invalidation_level,
                        "current_major_swing_level": pos.current_major_swing_level,
                        "signal_bar_extreme": pos.signal_bar_extreme,
                        "origin_setup_type": pos.origin_setup_type,
                        "origin_card_ids_json": json.dumps(pos.origin_card_ids, ensure_ascii=False),
                        "stop_zone_touch_count": pos.stop_zone_touch_count,
                        "bars_since_entry": pos.bars_since_entry,
                        "entered_at_utc": _ensure_utc(pos.entered_at_utc),
                        "ext_meta_json": json.dumps(pos.ext_meta, ensure_ascii=False),
                    },
                )
                row = res.first()
                if row:
                    return pos.model_copy(update={"position_id": int(row[0])}), True

        existing = await self.get_position_by_rec_id(pos.rec_id)
        assert existing is not None
        return existing, False

    async def get_position(self, position_id: int) -> Optional[TrackedPosition]:
        async with self._session_factory() as session:
            row = (
                await session.execute(
                    text(
                        """
                        SELECT position_id, rec_id, symbol, direction, monitor_timeframe,
                               entry_ref_price, actual_entry_price, initial_invalidation_level,
                               current_major_swing_level, signal_bar_extreme, origin_setup_type,
                               origin_card_ids_json, stop_zone_touch_count, bars_since_entry,
                               status, entered_at_utc, closed_at_utc, last_checked_bar_utc, ext_meta_json
                        FROM tracked_positions
                        WHERE position_id = :pid
                        """
                    ),
                    {"pid": position_id},
                )
            ).first()
            return self._row_to_pos(tuple(row)) if row else None

    async def get_position_by_rec_id(self, rec_id: int) -> Optional[TrackedPosition]:
        async with self._session_factory() as session:
            row = (
                await session.execute(
                    text(
                        """
                        SELECT position_id, rec_id, symbol, direction, monitor_timeframe,
                               entry_ref_price, actual_entry_price, initial_invalidation_level,
                               current_major_swing_level, signal_bar_extreme, origin_setup_type,
                               origin_card_ids_json, stop_zone_touch_count, bars_since_entry,
                               status, entered_at_utc, closed_at_utc, last_checked_bar_utc, ext_meta_json
                        FROM tracked_positions
                        WHERE rec_id = :rid
                        """
                    ),
                    {"rid": rec_id},
                )
            ).first()
            return self._row_to_pos(tuple(row)) if row else None

    async def list_active_positions(
        self, symbol: Optional[str] = None
    ) -> list[TrackedPosition]:
        async with self._session_factory() as session:
            if symbol is not None:
                rows = (
                    await session.execute(
                        text(
                            """
                            SELECT position_id, rec_id, symbol, direction, monitor_timeframe,
                                   entry_ref_price, actual_entry_price, initial_invalidation_level,
                                   current_major_swing_level, signal_bar_extreme, origin_setup_type,
                                   origin_card_ids_json, stop_zone_touch_count, bars_since_entry,
                                   status, entered_at_utc, closed_at_utc, last_checked_bar_utc, ext_meta_json
                            FROM tracked_positions
                            WHERE status = 'ACTIVE' AND symbol = :sym
                            ORDER BY position_id ASC
                            """
                        ),
                        {"sym": symbol.upper()},
                    )
                ).fetchall()
            else:
                rows = (
                    await session.execute(
                        text(
                            """
                            SELECT position_id, rec_id, symbol, direction, monitor_timeframe,
                                   entry_ref_price, actual_entry_price, initial_invalidation_level,
                                   current_major_swing_level, signal_bar_extreme, origin_setup_type,
                                   origin_card_ids_json, stop_zone_touch_count, bars_since_entry,
                                   status, entered_at_utc, closed_at_utc, last_checked_bar_utc, ext_meta_json
                            FROM tracked_positions
                            WHERE status = 'ACTIVE'
                            ORDER BY position_id ASC
                            """
                        )
                    )
                ).fetchall()
        return [self._row_to_pos(tuple(r)) for r in rows]

    async def update_actual_entry_price(
        self, position_id: int, actual_price: float
    ) -> TrackedPosition:
        pos = await self.get_position(position_id)
        if pos is None:
            raise InvalidCustomEntryPriceError(f"[ERR-F08-002] Position #{position_id} not found")
        lo, hi = pos.entry_ref_price * 0.90, pos.entry_ref_price * 1.10
        if not (lo <= actual_price <= hi):
            raise InvalidCustomEntryPriceError(
                f"[ERR-F08-002] actual_entry_price {actual_price:.4f} outside ±10% of ref "
                f"{pos.entry_ref_price:.4f} ([{lo:.4f}, {hi:.4f}])"
            )
        async with self._session_factory() as session:
            async with session.begin():
                # Strictly update ONLY actual_entry_price; NEVER alter initial_invalidation_level!
                await session.execute(
                    text(
                        "UPDATE tracked_positions SET actual_entry_price = :p WHERE position_id = :pid"
                    ),
                    {"p": float(actual_price), "pid": position_id},
                )
        return pos.model_copy(update={"actual_entry_price": float(actual_price)})

    async def update_position_tracking(
        self,
        position_id: int,
        current_major_swing_level: float,
        stop_zone_touch_count: int,
        bars_since_entry: int,
        last_checked_bar_utc: datetime,
        ext_meta: Optional[dict[str, Any]] = None,
    ) -> TrackedPosition:
        pos = await self.get_position(position_id)
        assert pos is not None
        merged_meta = dict(pos.ext_meta)
        if ext_meta:
            merged_meta.update(ext_meta)
        async with self._session_factory() as session:
            async with session.begin():
                await session.execute(
                    text(
                        """
                        UPDATE tracked_positions
                        SET current_major_swing_level = :mhl,
                            stop_zone_touch_count = :tc,
                            bars_since_entry = :bse,
                            last_checked_bar_utc = :lcb,
                            ext_meta_json = CAST(:meta AS JSONB)
                        WHERE position_id = :pid
                        """
                    ),
                    {
                        "mhl": float(current_major_swing_level),
                        "tc": int(stop_zone_touch_count),
                        "bse": int(bars_since_entry),
                        "lcb": _ensure_utc(last_checked_bar_utc),
                        "meta": json.dumps(merged_meta, ensure_ascii=False),
                        "pid": position_id,
                    },
                )
        return pos.model_copy(
            update={
                "current_major_swing_level": float(current_major_swing_level),
                "stop_zone_touch_count": int(stop_zone_touch_count),
                "bars_since_entry": int(bars_since_entry),
                "last_checked_bar_utc": _ensure_utc(last_checked_bar_utc),
                "ext_meta": merged_meta,
            }
        )

    async def close_position(
        self,
        position_id: int,
        closed_at_utc: datetime,
        new_status: Literal["CLOSED", "ARCHIVED"] = "CLOSED",
    ) -> Optional[TrackedPosition]:
        pos = await self.get_position(position_id)
        if pos is None:
            return None
        if pos.status in ("CLOSED", "ARCHIVED"):
            return pos
        async with self._session_factory() as session:
            async with session.begin():
                await session.execute(
                    text(
                        """
                        UPDATE tracked_positions
                        SET status = :st,
                            closed_at_utc = :closed_at
                        WHERE position_id = :pid AND status = 'ACTIVE'
                        """
                    ),
                    {"st": new_status, "closed_at": _ensure_utc(closed_at_utc), "pid": position_id},
                )
        return pos.model_copy(update={"status": new_status, "closed_at_utc": _ensure_utc(closed_at_utc)})

    async def list_recent_alerts(
        self, position_id: int, since_utc: datetime
    ) -> list[InvalidationAlertRecord]:
        async with self._session_factory() as session:
            rows = (
                await session.execute(
                    text(
                        """
                        SELECT alert_id, position_id, inv_rule_id, severity, trigger_timeframe,
                               trigger_bar_close_utc, trigger_price, evidence_zh, cited_cards_json,
                               chart_path, user_ack, tg_message_id, created_at_utc
                        FROM invalidation_alerts
                        WHERE position_id = :pid AND created_at_utc >= :since_utc
                        ORDER BY created_at_utc DESC
                        """
                    ),
                    {"pid": position_id, "since_utc": _ensure_utc(since_utc)},
                )
            ).fetchall()
        return [self._row_to_alert(tuple(r)) for r in rows]

    async def commit_alert_atomically(
        self,
        alert: InvalidationAlertRecord,
        outbox_item: OutboxItem,
        now_utc: datetime,
    ) -> tuple[Optional[int], Optional[int]]:
        """F08-P09: Single PG ACID transaction inserting TBL-11 + TBL-15 (P2 / AT_LEAST_ONCE)."""
        now = _ensure_utc(now_utc)
        async with self._session_factory() as session:
            async with session.begin():
                res = await session.execute(
                    text(
                        """
                        INSERT INTO invalidation_alerts (
                            position_id, inv_rule_id, severity, trigger_timeframe,
                            trigger_bar_close_utc, trigger_price, evidence_zh,
                            cited_cards_json, chart_path, user_ack, created_at_utc
                        ) VALUES (
                            :position_id, :inv_rule_id, :severity, :trigger_timeframe,
                            :trigger_bar_close_utc, :trigger_price, :evidence_zh,
                            CAST(:cited_cards_json AS JSONB), :chart_path, 'NONE', :created_at_utc
                        )
                        ON CONFLICT (position_id, inv_rule_id, severity, trigger_bar_close_utc)
                        DO NOTHING
                        RETURNING alert_id
                        """
                    ),
                    {
                        "position_id": alert.position_id,
                        "inv_rule_id": alert.inv_rule_id,
                        "severity": alert.severity,
                        "trigger_timeframe": alert.trigger_timeframe,
                        "trigger_bar_close_utc": _ensure_utc(alert.trigger_bar_close_utc),
                        "trigger_price": alert.trigger_price,
                        "evidence_zh": alert.evidence_zh,
                        "cited_cards_json": json.dumps(alert.cited_cards, ensure_ascii=False),
                        "chart_path": alert.chart_path,
                        "created_at_utc": _ensure_utc(alert.created_at_utc),
                    },
                )
                row = res.first()
                if not row:
                    return None, None
                alert_id = int(row[0])

                payload = dict(outbox_item.payload)
                payload["alert_id"] = alert_id
                ob_res = await session.execute(
                    text(
                        """
                        INSERT INTO notification_outbox (
                            dedup_key, channel_priority, delivery_semantics,
                            severity, payload_json, status, retry_count,
                            next_retry_at_utc, created_at_utc
                        ) VALUES (
                            :dedup_key, 'P2', 'AT_LEAST_ONCE',
                            :severity, CAST(:payload_json AS JSONB), 'PENDING', 0,
                            :next_retry_at_utc, :created_at_utc
                        )
                        ON CONFLICT (dedup_key) DO NOTHING
                        RETURNING outbox_id
                        """
                    ),
                    {
                        "dedup_key": outbox_item.dedup_key,
                        "severity": outbox_item.severity,
                        "payload_json": json.dumps(payload, ensure_ascii=False),
                        "next_retry_at_utc": now,
                        "created_at_utc": now,
                    },
                )
                ob_row = ob_res.first()
                outbox_id = int(ob_row[0]) if ob_row else None
                return alert_id, outbox_id


class InMemoryPositionRepository(PositionRepository):
    """Fast zero-dependency repository for deterministic F08 unit tests."""

    def __init__(self) -> None:
        self.positions: dict[int, TrackedPosition] = {}
        self._rec_to_pos: dict[int, int] = {}
        self.alerts: dict[int, InvalidationAlertRecord] = {}
        self._alert_dedup: set[tuple[int, str, str, datetime]] = set()
        self.outbox: dict[int, OutboxItem] = {}
        self._outbox_dedup: set[str] = set()
        self._next_pos_id = 1
        self._next_alert_id = 1
        self._next_outbox_id = 1

    async def create_position(self, pos: TrackedPosition) -> tuple[TrackedPosition, bool]:
        if pos.rec_id in self._rec_to_pos:
            return self.positions[self._rec_to_pos[pos.rec_id]], False
        pid = self._next_pos_id
        self._next_pos_id += 1
        stored = pos.model_copy(
            update={"position_id": pid, "status": "ACTIVE", "entered_at_utc": _ensure_utc(pos.entered_at_utc)}
        )
        self.positions[pid] = stored
        self._rec_to_pos[pos.rec_id] = pid
        return stored, True

    async def get_position(self, position_id: int) -> Optional[TrackedPosition]:
        return self.positions.get(position_id)

    async def get_position_by_rec_id(self, rec_id: int) -> Optional[TrackedPosition]:
        pid = self._rec_to_pos.get(rec_id)
        return self.positions.get(pid) if pid is not None else None

    async def list_active_positions(
        self, symbol: Optional[str] = None
    ) -> list[TrackedPosition]:
        out = [
            p
            for p in self.positions.values()
            if p.status == "ACTIVE" and (symbol is None or p.symbol == symbol.upper())
        ]
        out.sort(key=lambda p: p.position_id or 0)
        return out

    async def update_actual_entry_price(
        self, position_id: int, actual_price: float
    ) -> TrackedPosition:
        pos = self.positions.get(position_id)
        if pos is None:
            raise InvalidCustomEntryPriceError(f"[ERR-F08-002] Position #{position_id} not found")
        lo, hi = pos.entry_ref_price * 0.90, pos.entry_ref_price * 1.10
        if not (lo <= actual_price <= hi):
            raise InvalidCustomEntryPriceError(
                f"[ERR-F08-002] actual_entry_price {actual_price:.4f} outside ±10% of ref {pos.entry_ref_price:.4f}"
            )
        updated = pos.model_copy(update={"actual_entry_price": float(actual_price)})
        self.positions[position_id] = updated
        return updated

    async def update_position_tracking(
        self,
        position_id: int,
        current_major_swing_level: float,
        stop_zone_touch_count: int,
        bars_since_entry: int,
        last_checked_bar_utc: datetime,
        ext_meta: Optional[dict[str, Any]] = None,
    ) -> TrackedPosition:
        pos = self.positions[position_id]
        merged = dict(pos.ext_meta)
        if ext_meta:
            merged.update(ext_meta)
        updated = pos.model_copy(
            update={
                "current_major_swing_level": float(current_major_swing_level),
                "stop_zone_touch_count": int(stop_zone_touch_count),
                "bars_since_entry": int(bars_since_entry),
                "last_checked_bar_utc": _ensure_utc(last_checked_bar_utc),
                "ext_meta": merged,
            }
        )
        self.positions[position_id] = updated
        return updated

    async def close_position(
        self,
        position_id: int,
        closed_at_utc: datetime,
        new_status: Literal["CLOSED", "ARCHIVED"] = "CLOSED",
    ) -> Optional[TrackedPosition]:
        pos = self.positions.get(position_id)
        if pos is None:
            return None
        if pos.status in ("CLOSED", "ARCHIVED"):
            return pos
        updated = pos.model_copy(update={"status": new_status, "closed_at_utc": _ensure_utc(closed_at_utc)})
        self.positions[position_id] = updated
        return updated

    async def list_recent_alerts(
        self, position_id: int, since_utc: datetime
    ) -> list[InvalidationAlertRecord]:
        cutoff = _ensure_utc(since_utc)
        out = [
            a
            for a in self.alerts.values()
            if a.position_id == position_id and _ensure_utc(a.created_at_utc) >= cutoff
        ]
        out.sort(key=lambda a: a.created_at_utc, reverse=True)
        return out

    async def commit_alert_atomically(
        self,
        alert: InvalidationAlertRecord,
        outbox_item: OutboxItem,
        now_utc: datetime,
    ) -> tuple[Optional[int], Optional[int]]:
        uk = (
            alert.position_id,
            alert.inv_rule_id,
            alert.severity,
            _ensure_utc(alert.trigger_bar_close_utc),
        )
        if uk in self._alert_dedup:
            return None, None
        self._alert_dedup.add(uk)
        aid = self._next_alert_id
        self._next_alert_id += 1
        self.alerts[aid] = alert.model_copy(
            update={"alert_id": aid, "created_at_utc": _ensure_utc(alert.created_at_utc)}
        )

        outbox_id: Optional[int] = None
        if outbox_item.dedup_key not in self._outbox_dedup:
            self._outbox_dedup.add(outbox_item.dedup_key)
            oid = self._next_outbox_id
            self._next_outbox_id += 1
            payload = dict(outbox_item.payload)
            payload["alert_id"] = aid
            self.outbox[oid] = outbox_item.model_copy(
                update={
                    "outbox_id": oid,
                    "channel_priority": "P2",
                    "delivery_semantics": "AT_LEAST_ONCE",
                    "payload": payload,
                    "status": "PENDING",
                    "next_retry_at_utc": _ensure_utc(now_utc),
                }
            )
            outbox_id = oid
        return aid, outbox_id
