"""F07-P02 & F07-P04: Transactional Outbox Dispatcher with Differentiated Timeout Semantics.

Core guarantees (DD-F07 §2.3, §3.1, §4):
- Claims rows from TBL-15 via `FOR UPDATE SKIP LOCKED` with a 45s lease.
- Mute policy: `/mute` suppresses P1, P3, P2-YELLOW/ORANGE, and P4-WARN,
  while **P2-RED and P4-CRIT ALWAYS pierce mute with sound**.
- Differentiated timeout semantics (`F07-P04`):
  - `AT_MOST_ONCE` (`P1`/`P3`): On `ReadTimeout` / `TimedOut` (ambiguous delivery), mark
    `AMBIGUOUS_TIMEOUT` and STOP retrying so traders never receive duplicate entry prompts.
  - `AT_LEAST_ONCE` (`P2`/`P4`): On `ReadTimeout` / `TimedOut`, increment `retry_count` and
    requeue to `PENDING` (up to `max_retries=3`); formatter automatically prepends `（重发 #n）`
    so high-risk position invalidation alerts are NEVER missed.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.core.clock import Clock, SystemClock
from src.delivery.formatter import FormattedTelegramMessage, format_outbox_item
from src.storage.repositories import (
    InMemoryTestRepository,
    OutboxItem,
    PostgreSQLRepository,
    TradingRepository,
)

logger = logging.getLogger(__name__)
UTC = timezone.utc

RETRY_BACKOFF_SECONDS: tuple[int, ...] = (5, 15, 45)
P1_MAX_AGE_MINUTES = 30


class AmbiguousDeliveryTimeoutError(TimeoutError):
    """Raised when the request left the host and response timed out (ReadTimeout / TimedOut)."""


class DefiniteNotSentError(RuntimeError):
    """Raised when the message definitely failed before reaching Telegram (DNS / Connect / RetryAfter)."""

    def __init__(self, message: str, retry_after_sec: Optional[int] = None):
        super().__init__(message)
        self.retry_after_sec = retry_after_sec


class TelegramTransport(ABC):
    """Abstract Telegram write-side transport (real python-telegram-bot or deterministic Mock)."""

    @abstractmethod
    async def send_formatted(
        self,
        chat_id: int,
        message: FormattedTelegramMessage,
    ) -> int:
        """Send media/text + inline keyboard + continuations. Returns primary Telegram `message_id`."""


class MuteController:
    """In-memory `/mute <1h|4h|12h|off>` controller with mandatory P2-RED & P4-CRIT piercing."""

    def __init__(self, clock: Clock):
        self._clock = clock
        self._muted_until_utc: Optional[datetime] = None

    @property
    def muted_until_utc(self) -> Optional[datetime]:
        return self._muted_until_utc

    def set_mute_hours(self, hours: int) -> datetime:
        until = self._clock.now_utc() + timedelta(hours=hours)
        self._muted_until_utc = until
        return until

    def clear_mute(self) -> None:
        self._muted_until_utc = None

    def is_muted(self, now_utc: Optional[datetime] = None) -> bool:
        now = now_utc or self._clock.now_utc()
        if self._muted_until_utc is None:
            return False
        if now >= self._muted_until_utc:
            self._muted_until_utc = None
            return False
        return True

    def should_suppress(
        self,
        channel_priority: str,
        severity: str,
        now_utc: Optional[datetime] = None,
    ) -> bool:
        """Return True if muted; P2-RED and P4-CRIT ALWAYS pierce mute (DD-F07 §3.1)."""
        if not self.is_muted(now_utc):
            return False
        prio = channel_priority.upper()
        sev = severity.upper()
        if prio == "P2" and sev == "RED":
            return False
        if prio == "P4" and sev == "CRIT":
            return False
        return True


class OutboxStateStore(ABC):
    """State transitions for TBL-15 rows after claim (plus business table `tg_message_id` backfill)."""

    @abstractmethod
    async def claim_pending(
        self, now_utc: datetime, lease_seconds: int = 45, limit: int = 5
    ) -> list[OutboxItem]: ...

    @abstractmethod
    async def mark_sent(
        self,
        item: OutboxItem,
        tg_message_id: int,
        now_utc: datetime,
    ) -> None: ...

    @abstractmethod
    async def mark_suppressed_muted(self, outbox_id: int) -> None: ...

    @abstractmethod
    async def mark_ambiguous_timeout(self, outbox_id: int, error_msg: str) -> None: ...

    @abstractmethod
    async def requeue_retry(
        self,
        outbox_id: int,
        new_retry_count: int,
        next_retry_at_utc: datetime,
        error_msg: str,
    ) -> None: ...

    @abstractmethod
    async def mark_failed_expired(self, outbox_id: int, error_msg: str) -> None: ...


class PostgreSQLOutboxStateStore(OutboxStateStore):
    """Production PostgreSQL 16+ outbox state manager with business-table `tg_message_id` backfill."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]):
        self._session_factory = session_factory
        self._repo = PostgreSQLRepository(session_factory)

    async def claim_pending(
        self, now_utc: datetime, lease_seconds: int = 45, limit: int = 5
    ) -> list[OutboxItem]:
        return await self._repo.claim_pending_outbox(
            now_utc=now_utc, lease_seconds=lease_seconds, limit=limit
        )

    async def mark_sent(
        self, item: OutboxItem, tg_message_id: int, now_utc: datetime
    ) -> None:
        assert item.outbox_id is not None
        async with self._session_factory() as session:
            async with session.begin():
                await session.execute(
                    text(
                        """
                        UPDATE notification_outbox
                        SET status = 'SENT',
                            tg_message_id = :mid,
                            locked_until_utc = NULL,
                            sent_at_utc = :now_utc
                        WHERE outbox_id = :oid
                        """
                    ),
                    {"mid": tg_message_id, "now_utc": now_utc, "oid": item.outbox_id},
                )
                # Backfill business table tg_message_id per F07-P04
                if item.channel_priority == "P1" and item.payload.get("rec_id"):
                    await session.execute(
                        text(
                            "UPDATE pa_recommendations SET tg_message_id = :mid WHERE rec_id = :rid"
                        ),
                        {"mid": tg_message_id, "rid": int(item.payload["rec_id"])},
                    )
                elif item.channel_priority == "P2" and item.payload.get("alert_id"):
                    await session.execute(
                        text(
                            "UPDATE invalidation_alerts SET tg_message_id = :mid WHERE alert_id = :aid"
                        ),
                        {"mid": tg_message_id, "aid": int(item.payload["alert_id"])},
                    )

    async def mark_suppressed_muted(self, outbox_id: int) -> None:
        async with self._session_factory() as session:
            async with session.begin():
                await session.execute(
                    text(
                        """
                        UPDATE notification_outbox
                        SET status = 'SUPPRESSED_MUTED',
                            locked_until_utc = NULL
                        WHERE outbox_id = :oid
                        """
                    ),
                    {"oid": outbox_id},
                )

    async def mark_ambiguous_timeout(self, outbox_id: int, error_msg: str) -> None:
        async with self._session_factory() as session:
            async with session.begin():
                await session.execute(
                    text(
                        """
                        UPDATE notification_outbox
                        SET status = 'AMBIGUOUS_TIMEOUT',
                            locked_until_utc = NULL,
                            last_error = :err
                        WHERE outbox_id = :oid
                        """
                    ),
                    {"oid": outbox_id, "err": error_msg[:400]},
                )

    async def requeue_retry(
        self,
        outbox_id: int,
        new_retry_count: int,
        next_retry_at_utc: datetime,
        error_msg: str,
    ) -> None:
        async with self._session_factory() as session:
            async with session.begin():
                await session.execute(
                    text(
                        """
                        UPDATE notification_outbox
                        SET status = 'PENDING',
                            retry_count = :rc,
                            locked_until_utc = NULL,
                            next_retry_at_utc = :next_at,
                            last_error = :err
                        WHERE outbox_id = :oid
                        """
                    ),
                    {
                        "rc": new_retry_count,
                        "next_at": next_retry_at_utc,
                        "err": error_msg[:400],
                        "oid": outbox_id,
                    },
                )

    async def mark_failed_expired(self, outbox_id: int, error_msg: str) -> None:
        async with self._session_factory() as session:
            async with session.begin():
                await session.execute(
                    text(
                        """
                        UPDATE notification_outbox
                        SET status = 'FAILED_EXPIRED',
                            locked_until_utc = NULL,
                            last_error = :err
                        WHERE outbox_id = :oid
                        """
                    ),
                    {"oid": outbox_id, "err": error_msg[:400]},
                )


class InMemoryOutboxStateStore(OutboxStateStore):
    """In-memory adapter wrapping `InMemoryTestRepository` for fast F07 unit tests."""

    def __init__(self, repo: InMemoryTestRepository):
        self._repo = repo
        self.backfilled_rec_msg_ids: dict[int, int] = {}
        self.backfilled_alert_msg_ids: dict[int, int] = {}

    async def claim_pending(
        self, now_utc: datetime, lease_seconds: int = 45, limit: int = 5
    ) -> list[OutboxItem]:
        return await self._repo.claim_pending_outbox(
            now_utc=now_utc, lease_seconds=lease_seconds, limit=limit
        )

    async def mark_sent(
        self, item: OutboxItem, tg_message_id: int, now_utc: datetime
    ) -> None:
        assert item.outbox_id is not None
        cur = self._repo.outbox[item.outbox_id]
        self._repo.outbox[item.outbox_id] = cur.model_copy(
            update={"status": "SENT", "tg_message_id": tg_message_id, "locked_until_utc": None}
        )
        if item.channel_priority == "P1" and item.payload.get("rec_id"):
            self.backfilled_rec_msg_ids[int(item.payload["rec_id"])] = tg_message_id
        elif item.channel_priority == "P2" and item.payload.get("alert_id"):
            self.backfilled_alert_msg_ids[int(item.payload["alert_id"])] = tg_message_id

    async def mark_suppressed_muted(self, outbox_id: int) -> None:
        cur = self._repo.outbox[outbox_id]
        self._repo.outbox[outbox_id] = cur.model_copy(
            update={"status": "SUPPRESSED_MUTED", "locked_until_utc": None}
        )

    async def mark_ambiguous_timeout(self, outbox_id: int, error_msg: str) -> None:
        cur = self._repo.outbox[outbox_id]
        self._repo.outbox[outbox_id] = cur.model_copy(
            update={"status": "AMBIGUOUS_TIMEOUT", "locked_until_utc": None, "last_error": error_msg}
        )

    async def requeue_retry(
        self,
        outbox_id: int,
        new_retry_count: int,
        next_retry_at_utc: datetime,
        error_msg: str,
    ) -> None:
        cur = self._repo.outbox[outbox_id]
        self._repo.outbox[outbox_id] = cur.model_copy(
            update={
                "status": "PENDING",
                "retry_count": new_retry_count,
                "locked_until_utc": None,
                "next_retry_at_utc": next_retry_at_utc,
                "last_error": error_msg,
            }
        )

    async def mark_failed_expired(self, outbox_id: int, error_msg: str) -> None:
        cur = self._repo.outbox[outbox_id]
        self._repo.outbox[outbox_id] = cur.model_copy(
            update={"status": "FAILED_EXPIRED", "locked_until_utc": None, "last_error": error_msg}
        )


def _classify_transport_error(exc: BaseException) -> tuple[str, Optional[int]]:
    """Classify transport exceptions into `AMBIGUOUS_TIMEOUT` vs `DEFINITE_NOT_SENT`."""
    cls_name = type(exc).__name__
    if isinstance(exc, (AmbiguousDeliveryTimeoutError, TimeoutError)) or cls_name in (
        "ReadTimeout",
        "TimedOut",
        "WriteTimeout",
    ):
        return "AMBIGUOUS_TIMEOUT", None
    if isinstance(exc, DefiniteNotSentError):
        return "DEFINITE_NOT_SENT", exc.retry_after_sec
    if cls_name == "RetryAfter" and hasattr(exc, "retry_after"):
        return "DEFINITE_NOT_SENT", int(getattr(exc, "retry_after")) + 1
    return "DEFINITE_NOT_SENT", None


class OutboxDispatcher:
    """F07-P02..P04 worker consuming TBL-15 with differentiated delivery semantics."""

    def __init__(
        self,
        store: OutboxStateStore,
        transport: TelegramTransport,
        admin_chat_id: int,
        mute_controller: Optional[MuteController] = None,
        clock: Optional[Clock] = None,
        tz_name: str = "Asia/Shanghai",
        lease_seconds: int = 45,
        max_retries_at_least_once: int = 3,
    ):
        self._store = store
        self._transport = transport
        self._admin_chat_id = int(admin_chat_id)
        self._clock = clock or SystemClock()
        self._mute = mute_controller or MuteController(self._clock)
        self._tz_name = tz_name
        self._lease_seconds = lease_seconds
        self._max_retries = max_retries_at_least_once

    async def dispatch_batch(self, limit: int = 5) -> dict[str, int]:
        """Claim and dispatch up to `limit` pending outbox rows."""
        now_utc = self._clock.now_utc()
        items = await self._store.claim_pending(
            now_utc=now_utc, lease_seconds=self._lease_seconds, limit=limit
        )
        stats = {
            "claimed": len(items),
            "sent": 0,
            "suppressed_muted": 0,
            "ambiguous_timeout": 0,
            "requeued": 0,
            "failed_expired": 0,
        }

        for item in items:
            assert item.outbox_id is not None
            # 1. Mute check (P2-RED and P4-CRIT always pierce mute)
            if self._mute.should_suppress(item.channel_priority, item.severity, now_utc):
                await self._store.mark_suppressed_muted(item.outbox_id)
                stats["suppressed_muted"] += 1
                continue

            # 2. Format safe HTML message (with `（重发 #n）` for P2/P4 retry_count >= 1)
            formatted = format_outbox_item(
                channel_priority=item.channel_priority,
                payload=item.payload,
                retry_count=item.retry_count,
                tz_name=self._tz_name,
            )

            # 3. Deliver via official Bot API transport
            try:
                tg_msg_id = await self._transport.send_formatted(
                    chat_id=self._admin_chat_id,
                    message=formatted,
                )
                await self._store.mark_sent(item, tg_msg_id, self._clock.now_utc())
                stats["sent"] += 1
            except Exception as exc:
                err_kind, retry_after = _classify_transport_error(exc)
                err_str = f"{type(exc).__name__}: {exc}"
                logger.error(
                    "Outbox %d (%s/%s) failed [%s]: %s",
                    item.outbox_id,
                    item.channel_priority,
                    item.delivery_semantics,
                    err_kind,
                    err_str,
                    extra={"service": "f07_dispatcher", "err_code": "ERR-F07-003"},
                )

                if err_kind == "AMBIGUOUS_TIMEOUT":
                    if item.delivery_semantics == "AT_MOST_ONCE":
                        # P1/P3: NEVER blindly re-send on ambiguous timeout
                        await self._store.mark_ambiguous_timeout(item.outbox_id, err_str)
                        stats["ambiguous_timeout"] += 1
                    else:
                        # P2/P4: AT_LEAST_ONCE -> retry with `（重发 #n）` prefix up to max_retries
                        next_rc = item.retry_count + 1
                        if next_rc <= self._max_retries:
                            delay = RETRY_BACKOFF_SECONDS[
                                min(item.retry_count, len(RETRY_BACKOFF_SECONDS) - 1)
                            ]
                            await self._store.requeue_retry(
                                outbox_id=item.outbox_id,
                                new_retry_count=next_rc,
                                next_retry_at_utc=self._clock.now_utc() + timedelta(seconds=delay),
                                error_msg=err_str,
                            )
                            stats["requeued"] += 1
                        else:
                            await self._store.mark_failed_expired(item.outbox_id, err_str)
                            stats["failed_expired"] += 1
                else:
                    # DEFINITE_NOT_SENT: safe retry for both semantics (up to max_retries)
                    next_rc = item.retry_count + 1
                    if next_rc <= self._max_retries:
                        delay = (
                            retry_after
                            if retry_after is not None
                            else RETRY_BACKOFF_SECONDS[
                                min(item.retry_count, len(RETRY_BACKOFF_SECONDS) - 1)
                            ]
                        )
                        await self._store.requeue_retry(
                            outbox_id=item.outbox_id,
                            new_retry_count=next_rc,
                            next_retry_at_utc=self._clock.now_utc() + timedelta(seconds=delay),
                            error_msg=err_str,
                        )
                        stats["requeued"] += 1
                    else:
                        await self._store.mark_failed_expired(item.outbox_id, err_str)
                        stats["failed_expired"] += 1

        return stats
