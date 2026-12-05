"""Seam 4: Abstract TradingRepository + PostgreSQL & In-Memory implementations.

Covers core F10 platform persistence operations (LLM usage budget ledger and
TBL-15 transactional notification outbox with differentiated lease recovery).
"""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from datetime import date, datetime, timedelta
from typing import Literal, Optional

from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


class OutboxItem(BaseModel):
    outbox_id: Optional[int] = None
    dedup_key: str
    channel_priority: Literal["P1", "P2", "P3", "P4"]
    delivery_semantics: Literal["AT_MOST_ONCE", "AT_LEAST_ONCE"]
    severity: Literal["INFO", "YELLOW", "ORANGE", "RED", "WARN", "CRIT"] = "INFO"
    payload: dict = Field(default_factory=dict)
    status: Literal[
        "PENDING",
        "SENDING",
        "SENT",
        "SUPPRESSED_MUTED",
        "AMBIGUOUS_TIMEOUT",
        "FAILED_EXPIRED",
    ] = "PENDING"
    retry_count: int = 0
    locked_until_utc: Optional[datetime] = None
    next_retry_at_utc: Optional[datetime] = None
    tg_message_id: Optional[int] = None
    last_error: Optional[str] = None


class LLMUsageEntry(BaseModel):
    utc_date: date
    run_id: Optional[str] = None
    role: Literal["macro_extract", "board_synth", "vision_pa", "macro_review", "inv_check"]
    provider: Literal["antigravity_native", "google", "anthropic", "openai", "offline"]
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    latency_ms: int = 0
    estimated_cost_usd: float = 0.0
    created_at_utc: datetime


class TradingRepository(ABC):
    """Seam 4 persistence contract decoupled from concrete DB backend."""

    @abstractmethod
    async def record_llm_usage(self, entry: LLMUsageEntry) -> None: ...

    @abstractmethod
    async def get_daily_external_spend_usd(self, utc_date: date) -> float: ...

    @abstractmethod
    async def enqueue_outbox(self, item: OutboxItem, now_utc: datetime) -> Optional[int]:
        """Atomically insert into TBL-15 via UNIQUE(dedup_key). Returns outbox_id or None if duplicate."""

    @abstractmethod
    async def claim_pending_outbox(
        self, now_utc: datetime, lease_seconds: int = 45, limit: int = 5
    ) -> list[OutboxItem]:
        """Claim PENDING items using FOR UPDATE SKIP LOCKED semantics."""

    @abstractmethod
    async def recover_expired_outbox_leases(
        self, now_utc: datetime, max_retries_at_least_once: int = 3
    ) -> dict[str, int]:
        """F10-P07: Reclaim expired SENDING leases respecting AT_LEAST_ONCE vs AT_MOST_ONCE."""


class PostgreSQLRepository(TradingRepository):
    """Production PostgreSQL 16+ async repository."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]):
        self._session_factory = session_factory

    async def record_llm_usage(self, entry: LLMUsageEntry) -> None:
        async with self._session_factory() as session:
            async with session.begin():
                await session.execute(
                    text(
                        """
                        INSERT INTO llm_usage_ledger (
                            utc_date, run_id, role, provider, model,
                            input_tokens, output_tokens, latency_ms,
                            estimated_cost_usd, created_at_utc
                        ) VALUES (
                            :utc_date, :run_id, :role, :provider, :model,
                            :input_tokens, :output_tokens, :latency_ms,
                            :estimated_cost_usd, :created_at_utc
                        )
                        """
                    ),
                    entry.model_dump(),
                )

    async def get_daily_external_spend_usd(self, utc_date: date) -> float:
        async with self._session_factory() as session:
            res = await session.execute(
                text(
                    """
                    SELECT COALESCE(SUM(estimated_cost_usd), 0.0)
                    FROM llm_usage_ledger
                    WHERE utc_date = :utc_date
                      AND provider NOT IN ('antigravity_native', 'offline')
                    """
                ),
                {"utc_date": utc_date},
            )
            return float(res.scalar() or 0.0)

    async def enqueue_outbox(self, item: OutboxItem, now_utc: datetime) -> Optional[int]:
        next_retry = item.next_retry_at_utc or now_utc
        async with self._session_factory() as session:
            async with session.begin():
                res = await session.execute(
                    text(
                        """
                        INSERT INTO notification_outbox (
                            dedup_key, channel_priority, delivery_semantics,
                            severity, payload_json, status, retry_count,
                            next_retry_at_utc, created_at_utc
                        ) VALUES (
                            :dedup_key, :channel_priority, :delivery_semantics,
                            :severity, CAST(:payload_json AS JSONB), 'PENDING', :retry_count,
                            :next_retry_at_utc, :created_at_utc
                        )
                        ON CONFLICT (dedup_key) DO NOTHING
                        RETURNING outbox_id
                        """
                    ),
                    {
                        "dedup_key": item.dedup_key,
                        "channel_priority": item.channel_priority,
                        "delivery_semantics": item.delivery_semantics,
                        "severity": item.severity,
                        "payload_json": json.dumps(item.payload, ensure_ascii=False),
                        "retry_count": item.retry_count,
                        "next_retry_at_utc": next_retry,
                        "created_at_utc": now_utc,
                    },
                )
                row = res.first()
                return int(row[0]) if row else None

    async def claim_pending_outbox(
        self, now_utc: datetime, lease_seconds: int = 45, limit: int = 5
    ) -> list[OutboxItem]:
        lease_until = now_utc + timedelta(seconds=lease_seconds)
        async with self._session_factory() as session:
            async with session.begin():
                rows = (
                    await session.execute(
                        text(
                            """
                            WITH picked AS (
                                SELECT outbox_id
                                FROM notification_outbox
                                WHERE status = 'PENDING'
                                  AND next_retry_at_utc <= :now_utc
                                ORDER BY channel_priority ASC, outbox_id ASC
                                LIMIT :limit
                                FOR UPDATE SKIP LOCKED
                            )
                            UPDATE notification_outbox o
                            SET status = 'SENDING',
                                locked_until_utc = :lease_until
                            FROM picked
                            WHERE o.outbox_id = picked.outbox_id
                            RETURNING o.outbox_id, o.dedup_key, o.channel_priority,
                                      o.delivery_semantics, o.severity, o.payload_json,
                                      o.status, o.retry_count, o.locked_until_utc,
                                      o.next_retry_at_utc, o.tg_message_id, o.last_error
                            """
                        ),
                        {"now_utc": now_utc, "lease_until": lease_until, "limit": limit},
                    )
                ).fetchall()
        return [
            OutboxItem(
                outbox_id=int(r[0]),
                dedup_key=str(r[1]),
                channel_priority=r[2],
                delivery_semantics=r[3],
                severity=r[4],
                payload=r[5] if isinstance(r[5], dict) else json.loads(r[5]),
                status=r[6],
                retry_count=int(r[7]),
                locked_until_utc=r[8],
                next_retry_at_utc=r[9],
                tg_message_id=r[10],
                last_error=r[11],
            )
            for r in rows
        ]

    async def recover_expired_outbox_leases(
        self, now_utc: datetime, max_retries_at_least_once: int = 3
    ) -> dict[str, int]:
        """Reclaim crashed SENDING leases per V2.2.1 differentiated semantics."""
        async with self._session_factory() as session:
            async with session.begin():
                # P2/P4 (AT_LEAST_ONCE): requeue with retry_count += 1 so title carries (重发 #n)
                requeued = await session.execute(
                    text(
                        """
                        UPDATE notification_outbox
                        SET status = 'PENDING',
                            retry_count = retry_count + 1,
                            locked_until_utc = NULL,
                            next_retry_at_utc = :now_utc,
                            last_error = 'LEASE_EXPIRED_REQUEUE'
                        WHERE status = 'SENDING'
                          AND locked_until_utc < :now_utc
                          AND delivery_semantics = 'AT_LEAST_ONCE'
                          AND retry_count < :max_retries
                        """
                    ),
                    {"now_utc": now_utc, "max_retries": max_retries_at_least_once},
                )
                # P2/P4 retries exhausted -> FAILED_EXPIRED
                exhausted = await session.execute(
                    text(
                        """
                        UPDATE notification_outbox
                        SET status = 'FAILED_EXPIRED',
                            locked_until_utc = NULL,
                            last_error = 'LEASE_EXPIRED_MAX_RETRIES'
                        WHERE status = 'SENDING'
                          AND locked_until_utc < :now_utc
                          AND delivery_semantics = 'AT_LEAST_ONCE'
                          AND retry_count >= :max_retries
                        """
                    ),
                    {"now_utc": now_utc, "max_retries": max_retries_at_least_once},
                )
                # P1/P3 (AT_MOST_ONCE): mark AMBIGUOUS_TIMEOUT, NEVER blindly re-send
                ambiguous = await session.execute(
                    text(
                        """
                        UPDATE notification_outbox
                        SET status = 'AMBIGUOUS_TIMEOUT',
                            locked_until_utc = NULL,
                            last_error = 'LEASE_EXPIRED_AMBIGUOUS'
                        WHERE status = 'SENDING'
                          AND locked_until_utc < :now_utc
                          AND delivery_semantics = 'AT_MOST_ONCE'
                        """
                    ),
                    {"now_utc": now_utc},
                )
        return {
            "requeued_at_least_once": int(requeued.rowcount or 0),
            "exhausted_at_least_once": int(exhausted.rowcount or 0),
            "marked_ambiguous_at_most_once": int(ambiguous.rowcount or 0),
        }


class InMemoryTestRepository(TradingRepository):
    """Zero-dependency in-memory repository for fast deterministic unit tests."""

    def __init__(self) -> None:
        self.usage_entries: list[LLMUsageEntry] = []
        self.outbox: dict[int, OutboxItem] = {}
        self._dedup_keys: set[str] = set()
        self._next_outbox_id = 1

    async def record_llm_usage(self, entry: LLMUsageEntry) -> None:
        self.usage_entries.append(entry)

    async def get_daily_external_spend_usd(self, utc_date: date) -> float:
        return sum(
            e.estimated_cost_usd
            for e in self.usage_entries
            if e.utc_date == utc_date and e.provider not in ("antigravity_native", "offline")
        )

    async def enqueue_outbox(self, item: OutboxItem, now_utc: datetime) -> Optional[int]:
        if item.dedup_key in self._dedup_keys:
            return None
        self._dedup_keys.add(item.dedup_key)
        oid = self._next_outbox_id
        self._next_outbox_id += 1
        stored = item.model_copy(
            update={
                "outbox_id": oid,
                "status": "PENDING",
                "next_retry_at_utc": item.next_retry_at_utc or now_utc,
            }
        )
        self.outbox[oid] = stored
        return oid

    async def claim_pending_outbox(
        self, now_utc: datetime, lease_seconds: int = 45, limit: int = 5
    ) -> list[OutboxItem]:
        eligible = [
            it
            for it in self.outbox.values()
            if it.status == "PENDING"
            and (it.next_retry_at_utc is None or it.next_retry_at_utc <= now_utc)
        ]
        eligible.sort(key=lambda x: (x.channel_priority, x.outbox_id or 0))
        claimed: list[OutboxItem] = []
        lease_until = now_utc + timedelta(seconds=lease_seconds)
        for it in eligible[:limit]:
            updated = it.model_copy(update={"status": "SENDING", "locked_until_utc": lease_until})
            self.outbox[it.outbox_id] = updated  # type: ignore[index]
            claimed.append(updated)
        return claimed

    async def recover_expired_outbox_leases(
        self, now_utc: datetime, max_retries_at_least_once: int = 3
    ) -> dict[str, int]:
        requeued = 0
        exhausted = 0
        ambiguous = 0
        for oid, it in list(self.outbox.items()):
            if it.status != "SENDING" or it.locked_until_utc is None:
                continue
            if it.locked_until_utc >= now_utc:
                continue
            if it.delivery_semantics == "AT_LEAST_ONCE":
                if it.retry_count < max_retries_at_least_once:
                    self.outbox[oid] = it.model_copy(
                        update={
                            "status": "PENDING",
                            "retry_count": it.retry_count + 1,
                            "locked_until_utc": None,
                            "next_retry_at_utc": now_utc,
                            "last_error": "LEASE_EXPIRED_REQUEUE",
                        }
                    )
                    requeued += 1
                else:
                    self.outbox[oid] = it.model_copy(
                        update={
                            "status": "FAILED_EXPIRED",
                            "locked_until_utc": None,
                            "last_error": "LEASE_EXPIRED_MAX_RETRIES",
                        }
                    )
                    exhausted += 1
            else:
                self.outbox[oid] = it.model_copy(
                    update={
                        "status": "AMBIGUOUS_TIMEOUT",
                        "locked_until_utc": None,
                        "last_error": "LEASE_EXPIRED_AMBIGUOUS",
                    }
                )
                ambiguous += 1
        return {
            "requeued_at_least_once": requeued,
            "exhausted_at_least_once": exhausted,
            "marked_ambiguous_at_most_once": ambiguous,
        }
