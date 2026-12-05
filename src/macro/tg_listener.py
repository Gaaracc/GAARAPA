"""F01-P01..P03: Strictly read-only Telethon adapter & unified channel ingestor.

SECURITY INVARIANT (DD-F01 §1.2 & §6):
- This module MUST remain 100% READ-ONLY.
- AST static unit tests verify that ZERO Telegram write APIs exist in this file.
- Private channels are opt-in (`access_mode == 'private_telethon'`) and strictly
  obey FloodWait (+2s safety buffer), exponential backoff [5, 15, 45, 120, 300]s,
  and immediate stop + EV-014 CRIT alert on session revocation.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Optional

from src.core.clock import Clock, SystemClock
from src.core.config import TelegramChannelItem, TelegramChannelsConfig
from src.core.event_bus import EventBus
from src.core.events import RawTelegramMessageEvent, SystemHealthAlertEvent
from src.macro.sources.base import FetchedChannelMessage, IntelSourceAdapter
from src.macro.sources.public_web_adapter import PublicWebTelegramAdapter

logger = logging.getLogger(__name__)
UTC = timezone.utc

RECONNECT_BACKOFF_SCHEDULE: tuple[int, ...] = (5, 15, 45, 120, 300)
DISCONNECT_ALERT_THRESHOLD_SEC = 600


class TelethonSessionRevokedError(RuntimeError):
    """ERR-F01-001: Raised when a private Telethon session is revoked or unregistered."""

    error_code = "ERR-F01-001"


def _extract_flood_wait_seconds(exc: BaseException) -> Optional[int]:
    """Detect telethon FloodWaitError (real or mock) without requiring telethon installed."""
    cls_name = type(exc).__name__
    if cls_name == "FloodWaitError" and hasattr(exc, "seconds"):
        return int(getattr(exc, "seconds"))
    return None


def _is_session_revoked_error(exc: BaseException) -> bool:
    cls_name = type(exc).__name__
    return cls_name in (
        "AuthKeyUnregisteredError",
        "SessionRevokedError",
        "UserDeactivatedBanError",
        "UnauthorizedError",
    )


class ReadOnlyTelethonAdapter(IntelSourceAdapter):
    """Strict read-only MTProto adapter for optional `private_telethon` channels."""

    def __init__(
        self,
        client: Any,
        clock: Optional[Clock] = None,
        event_bus: Optional[EventBus] = None,
        sleep_fn: Optional[Callable[[float], Awaitable[None]]] = None,
    ):
        self._client = client
        self._clock = clock or SystemClock()
        self._event_bus = event_bus
        self._sleep = sleep_fn or asyncio.sleep
        self._entity_cache: dict[str, Any] = {}
        self._session_revoked: bool = False

    @property
    def is_session_revoked(self) -> bool:
        return self._session_revoked

    async def _call_with_guards(
        self,
        op_name: str,
        coro_factory: Callable[[], Awaitable[Any]],
    ) -> Any:
        """Execute a read-only Telethon call with FloodWait (+2s) and backoff guards (F01-P03)."""
        attempt = 0
        outage_elapsed_sec = 0
        alerted_outage = False

        while True:
            try:
                return await coro_factory()
            except Exception as exc:
                flood_sec = _extract_flood_wait_seconds(exc)
                if flood_sec is not None:
                    wait_sec = flood_sec + 2
                    logger.warning(
                        "Telethon FloodWaitError(%ds) during %s; sleeping %ds",
                        flood_sec,
                        op_name,
                        wait_sec,
                        extra={"service": "f01_telethon", "err_code": "ERR-F01-003"},
                    )
                    if flood_sec > 300 and self._event_bus is not None:
                        self._event_bus.publish(
                            SystemHealthAlertEvent(
                                occurred_at_utc=self._clock.now_utc(),
                                alert_code="ERR-F01-003",
                                service_name="f01_telethon",
                                severity="WARN",
                                detail_zh=f"Telegram FloodWait 限流 {flood_sec}s，已自动静默休眠 {wait_sec}s。",
                            )
                        )
                    await self._sleep(wait_sec)
                    continue

                if _is_session_revoked_error(exc):
                    self._session_revoked = True
                    logger.critical(
                        "Telethon session revoked during %s: %s",
                        op_name,
                        exc,
                        extra={"service": "f01_telethon", "err_code": "ERR-F01-001"},
                    )
                    if self._event_bus is not None:
                        self._event_bus.publish(
                            SystemHealthAlertEvent(
                                occurred_at_utc=self._clock.now_utc(),
                                alert_code="ERR-F01-001",
                                service_name="f01_telethon",
                                severity="CRIT",
                                detail_zh="私有电报只读 Session 已失效或被官方吊销，已停止重连循环，请人工重新鉴权。",
                            )
                        )
                    raise TelethonSessionRevokedError(
                        f"[ERR-F01-001] Telethon session revoked: {exc}"
                    ) from exc

                if isinstance(exc, (ConnectionError, TimeoutError, OSError)):
                    delay = RECONNECT_BACKOFF_SCHEDULE[
                        min(attempt, len(RECONNECT_BACKOFF_SCHEDULE) - 1)
                    ]
                    attempt += 1
                    outage_elapsed_sec += delay
                    logger.error(
                        "Telethon network error during %s: %s; retrying in %ds",
                        op_name,
                        exc,
                        delay,
                        extra={"service": "f01_telethon", "err_code": "ERR-F01-004"},
                    )
                    if outage_elapsed_sec >= DISCONNECT_ALERT_THRESHOLD_SEC and not alerted_outage:
                        alerted_outage = True
                        if self._event_bus is not None:
                            self._event_bus.publish(
                                SystemHealthAlertEvent(
                                    occurred_at_utc=self._clock.now_utc(),
                                    alert_code="ERR-F01-004",
                                    service_name="f01_telethon",
                                    severity="WARN",
                                    detail_zh="私有电报读端累计断连超过 10 分钟，持续退避重连并在恢复后自动补洞。",
                                )
                            )
                    await self._sleep(delay)
                    continue

                raise

    async def resolve_channel_entity(self, channel: TelegramChannelItem) -> Any:
        """Resolve and permanently cache channel entity once on startup (F01-P01)."""
        if channel.id not in self._entity_cache:
            entity = await self._call_with_guards(
                f"get_entity({channel.id})",
                lambda: self._client.get_entity(channel.id),
            )
            self._entity_cache[channel.id] = entity
        return self._entity_cache[channel.id]

    async def fetch_since(
        self,
        channel: TelegramChannelItem,
        last_message_id: Optional[int] = None,
        cutoff_utc: Optional[datetime] = None,
        limit: int = 30,
    ) -> list[FetchedChannelMessage]:
        """Read-only backfill via `get_messages` with FloodWait & reconnect guards."""
        entity = await self.resolve_channel_entity(channel)
        min_id = last_message_id or 0
        raw_msgs = await self._call_with_guards(
            f"get_messages({channel.id})",
            lambda: self._client.get_messages(entity, limit=limit, min_id=min_id),
        )
        results: list[FetchedChannelMessage] = []
        for m in raw_msgs or []:
            text = (getattr(m, "raw_text", None) or getattr(m, "message", None) or "").strip()
            if not text:
                continue
            msg_id = int(getattr(m, "id"))
            if last_message_id is not None and msg_id <= last_message_id:
                continue
            dt = getattr(m, "date", None) or self._clock.now_utc()
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            else:
                dt = dt.astimezone(UTC)
            if cutoff_utc is not None and dt < cutoff_utc:
                continue
            results.append(
                FetchedChannelMessage(
                    channel_id=channel.id,
                    channel_alias=channel.alias,
                    message_id=msg_id,
                    text=text,
                    published_at_utc=dt,
                    channel_weight=channel.weight,
                    channel_asset_hints=list(channel.asset_hints),
                )
            )
        results.sort(key=lambda item: item.message_id)
        return results

    async def close(self) -> None:
        disconnect = getattr(self._client, "disconnect", None)
        if callable(disconnect):
            maybe = disconnect()
            if asyncio.iscoroutine(maybe):
                await maybe


class TelegramChannelIngestor:
    """Orchestrates graded public_web/rsshub + optional private_telethon polling (F01-P01..P03)."""

    def __init__(
        self,
        config: TelegramChannelsConfig,
        event_bus: EventBus,
        clock: Optional[Clock] = None,
        public_adapter: Optional[IntelSourceAdapter] = None,
        private_adapter: Optional[IntelSourceAdapter] = None,
        last_msg_id_lookup: Optional[Callable[[str], Awaitable[Optional[int]]]] = None,
    ):
        self._config = config
        self._event_bus = event_bus
        self._clock = clock or SystemClock()
        self._public_adapter = public_adapter or PublicWebTelegramAdapter(clock=self._clock)
        self._private_adapter = private_adapter
        self._last_msg_id_lookup = last_msg_id_lookup
        self._cursors: dict[str, int] = {}

    def enabled_channels(self) -> list[TelegramChannelItem]:
        return [c for c in self._config.channels if c.enabled]

    async def _get_cursor(self, channel_id: str) -> Optional[int]:
        if channel_id in self._cursors:
            return self._cursors[channel_id]
        if self._last_msg_id_lookup is not None:
            stored = await self._last_msg_id_lookup(channel_id)
            if stored is not None:
                self._cursors[channel_id] = stored
                return stored
        return None

    async def poll_channel_once(
        self,
        channel: TelegramChannelItem,
        is_startup_backfill: bool = False,
    ) -> list[RawTelegramMessageEvent]:
        """Poll a single channel and emit ascending `EV-001` events without failing sibling channels."""
        adapter: Optional[IntelSourceAdapter]
        if channel.access_mode in ("public_web", "rsshub"):
            adapter = self._public_adapter
        else:
            adapter = self._private_adapter

        if adapter is None:
            logger.warning(
                "No adapter configured for channel %s (mode=%s); skipping",
                channel.id,
                channel.access_mode,
                extra={"service": "f01_ingestor", "err_code": "ERR-F01-002"},
            )
            return []

        last_id = await self._get_cursor(channel.id)
        cutoff: Optional[datetime] = None
        limit = self._config.global_settings.max_backfill_per_channel
        if is_startup_backfill or last_id is None:
            cutoff = self._clock.now_utc() - timedelta(
                minutes=self._config.global_settings.lookback_minutes_on_startup
            )

        try:
            fetched = await adapter.fetch_since(
                channel=channel,
                last_message_id=last_id,
                cutoff_utc=cutoff,
                limit=limit,
            )
        except TelethonSessionRevokedError:
            raise
        except Exception as exc:
            logger.warning(
                "Failed to poll channel %s (%s): %s",
                channel.id,
                channel.alias,
                exc,
                extra={"service": "f01_ingestor", "err_code": "ERR-F01-002"},
            )
            self._event_bus.publish(
                SystemHealthAlertEvent(
                    occurred_at_utc=self._clock.now_utc(),
                    alert_code="ERR-F01-002",
                    service_name="f01_ingestor",
                    severity="WARN",
                    detail_zh=f"频道 {channel.id} ({channel.alias}) 拉取失败，已跳过该频道并继续监听其余白名单频道。",
                )
            )
            return []

        emitted: list[RawTelegramMessageEvent] = []
        now_utc = self._clock.now_utc()
        for msg in fetched:
            ev = msg.to_event(occurred_at_utc=now_utc)
            self._event_bus.publish(ev)
            emitted.append(ev)
            prev = self._cursors.get(channel.id, 0)
            if msg.message_id > prev:
                self._cursors[channel.id] = msg.message_id
        return emitted

    async def poll_all_once(self, is_startup_backfill: bool = False) -> list[RawTelegramMessageEvent]:
        """Poll all enabled channels sequentially or concurrently with per-channel fault isolation."""
        all_events: list[RawTelegramMessageEvent] = []
        for ch in self.enabled_channels():
            try:
                events = await self.poll_channel_once(ch, is_startup_backfill=is_startup_backfill)
                all_events.extend(events)
            except TelethonSessionRevokedError:
                # Stop polling private channels after session revocation; public channels still run
                self._private_adapter = None
        return all_events

    async def close(self) -> None:
        await self._public_adapter.close()
        if self._private_adapter is not None:
            await self._private_adapter.close()
