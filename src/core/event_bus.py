"""Seam 3: Typed Async EventBus with per-subscriber backpressure isolation (F10-P05)."""

from __future__ import annotations

import asyncio
import logging
from abc import ABC, abstractmethod
from collections import defaultdict
from dataclasses import dataclass

from src.core.events import HIGH_PRIORITY_EVENT_TYPES, BaseEvent

logger = logging.getLogger(__name__)


class EventBus(ABC):
    """Abstract EventBus contract (Seam 3: replaceable by Redis Streams)."""

    @abstractmethod
    def subscribe(
        self, event_type: str, subscriber_name: str, maxsize: int = 500
    ) -> asyncio.Queue[BaseEvent]: ...

    @abstractmethod
    def publish(self, event: BaseEvent) -> int:
        """Non-blocking fan-out publish. Returns count of queues that accepted the event."""


@dataclass
class _Subscription:
    subscriber_name: str
    queue: asyncio.Queue[BaseEvent]


class InProcessEventBus(EventBus):
    """Single-process asyncio EventBus with isolated bounded queues per subscriber.

    Backpressure policy (DD-F10 F10-P05):
    - Each subscriber owns an independent `asyncio.Queue(maxsize=500)` so a slow
      consumer (e.g., LLM vision call) NEVER blocks fast consumers (market sync,
      post-entry invalidation monitor).
    - On `QueueFull`:
      - High-priority events (`EV-003/009/010/014/015`) evict the oldest item to
        guarantee delivery and log `ERR-F10-003 (ERROR)`.
      - Normal events are dropped for that slow subscriber with `ERR-F10-003 (WARNING)`.
    """

    def __init__(self, default_maxsize: int = 500):
        self._default_maxsize = default_maxsize
        self._subs: dict[str, list[_Subscription]] = defaultdict(list)
        self.dropped_count: int = 0
        self.evicted_count: int = 0

    def subscribe(
        self, event_type: str, subscriber_name: str, maxsize: int | None = None
    ) -> asyncio.Queue[BaseEvent]:
        q: asyncio.Queue[BaseEvent] = asyncio.Queue(
            maxsize=maxsize if maxsize is not None else self._default_maxsize
        )
        self._subs[event_type].append(_Subscription(subscriber_name=subscriber_name, queue=q))
        return q

    def publish(self, event: BaseEvent) -> int:
        delivered = 0
        is_high = event.event_type in HIGH_PRIORITY_EVENT_TYPES
        targets = list(self._subs.get(event.event_type, ())) + list(self._subs.get("*", ()))

        for sub in targets:
            try:
                sub.queue.put_nowait(event)
                delivered += 1
            except asyncio.QueueFull:
                if is_high:
                    try:
                        sub.queue.get_nowait()
                        sub.queue.put_nowait(event)
                        self.evicted_count += 1
                        delivered += 1
                        logger.error(
                            "EventBus queue full for subscriber=%s; evicted oldest event for high-priority %s",
                            sub.subscriber_name,
                            event.event_type,
                            extra={
                                "service": "event_bus",
                                "event_id": event.event_id,
                                "err_code": "ERR-F10-003",
                            },
                        )
                    except (asyncio.QueueEmpty, asyncio.QueueFull):
                        self.dropped_count += 1
                else:
                    self.dropped_count += 1
                    logger.warning(
                        "EventBus queue full for subscriber=%s; dropped normal event %s",
                        sub.subscriber_name,
                        event.event_type,
                        extra={
                            "service": "event_bus",
                            "event_id": event.event_id,
                            "err_code": "ERR-F10-003",
                        },
                    )
        return delivered
