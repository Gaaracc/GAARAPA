"""F10-P03/P04/P07: Single-Process Asyncio Supervisor, Graceful Shutdown & Outbox Lease Reclaimer."""

from __future__ import annotations

import asyncio
import logging
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Awaitable, Callable, Literal, Optional

from src.core.clock import Clock
from src.core.event_bus import EventBus
from src.core.events import ShutdownRequestedEvent, SystemHealthAlertEvent
from src.storage.repositories import TradingRepository

logger = logging.getLogger(__name__)

ServiceFactory = Callable[[asyncio.Event], Awaitable[None]]


@dataclass
class ServiceHeartbeat:
    name: str
    status: Literal["INIT", "RUNNING", "RESTARTING", "DEGRADED_STOPPED", "STOPPED"] = "INIT"
    last_ok_utc: Optional[datetime] = None
    restart_count: int = 0
    recent_crashes: deque[datetime] = field(default_factory=deque)


class ServiceSupervisor:
    """Supervises background services with crash-loop breaking and 4-phase graceful shutdown."""

    def __init__(
        self,
        clock: Clock,
        event_bus: EventBus,
        backoff_schedule: tuple[float, ...] = (3.0, 10.0, 30.0),
        max_crashes_in_window: int = 3,
        crash_window_seconds: int = 300,
    ):
        self._clock = clock
        self._event_bus = event_bus
        self._backoff_schedule = backoff_schedule
        self._max_crashes = max_crashes_in_window
        self._crash_window = timedelta(seconds=crash_window_seconds)
        self._services: dict[str, ServiceFactory] = {}
        self.heartbeats: dict[str, ServiceHeartbeat] = {}
        self.stop_event = asyncio.Event()
        self._tasks: dict[str, asyncio.Task[None]] = {}

    def register(self, name: str, factory: ServiceFactory) -> None:
        self._services[name] = factory
        self.heartbeats[name] = ServiceHeartbeat(name=name)

    async def _supervise(self, name: str, factory: ServiceFactory) -> None:
        hb = self.heartbeats[name]
        while not self.stop_event.is_set():
            hb.status = "RUNNING"
            hb.last_ok_utc = self._clock.now_utc()
            try:
                await factory(self.stop_event)
                if self.stop_event.is_set():
                    hb.status = "STOPPED"
                    return
                # Unexpected clean return while stop_event is unset -> treat as restartable exit
                hb.status = "STOPPED"
                return
            except asyncio.CancelledError:
                hb.status = "STOPPED"
                raise
            except Exception as exc:
                now = self._clock.now_utc()
                hb.recent_crashes.append(now)
                cutoff = now - self._crash_window
                while hb.recent_crashes and hb.recent_crashes[0] < cutoff:
                    hb.recent_crashes.popleft()

                crash_cnt = len(hb.recent_crashes)
                logger.exception(
                    "Supervised service %s crashed (%d/%d in window): %s",
                    name,
                    crash_cnt,
                    self._max_crashes,
                    exc,
                    extra={"service": name, "err_code": "ERR-F10-004"},
                )

                if crash_cnt > self._max_crashes:
                    hb.status = "DEGRADED_STOPPED"
                    self._event_bus.publish(
                        SystemHealthAlertEvent(
                            occurred_at_utc=now,
                            alert_code="ERR-F10-004",
                            service_name=name,
                            severity="CRIT",
                            detail_zh=(
                                f"后台服务 {name} 在 5 分钟内连续崩溃超过 {self._max_crashes} 次，"
                                "已熔断停机保护，其余服务照常运行。"
                            ),
                        )
                    )
                    return

                hb.status = "RESTARTING"
                hb.restart_count += 1
                self._event_bus.publish(
                    SystemHealthAlertEvent(
                        occurred_at_utc=now,
                        alert_code="WARN-SERVICE-RESTART",
                        service_name=name,
                        severity="WARN",
                        detail_zh=f"后台服务 {name} 异常退出，正在第 {hb.restart_count} 次自动重启。",
                    )
                )
                delay = self._backoff_schedule[min(crash_cnt - 1, len(self._backoff_schedule) - 1)]
                try:
                    await asyncio.wait_for(self.stop_event.wait(), timeout=delay)
                    hb.status = "STOPPED"
                    return
                except asyncio.TimeoutError:
                    continue

    def start_all(self) -> None:
        """Spawn all registered services as supervised asyncio tasks."""
        for name, factory in self._services.items():
            self._tasks[name] = asyncio.create_task(
                self._supervise(name, factory), name=f"sup:{name}"
            )

    async def shutdown(
        self,
        reason: str = "SIGTERM",
        grace_timeout_sec: float = 15.0,
        on_drain_complete: Optional[Callable[[], Awaitable[None]]] = None,
    ) -> None:
        """Execute 4-phase graceful shutdown (DD-F10 F10-P04)."""
        # Phase 1: Stop entry listeners and broadcast EV-015
        self.stop_event.set()
        self._event_bus.publish(
            ShutdownRequestedEvent(
                occurred_at_utc=self._clock.now_utc(),
                reason=reason,
                grace_timeout_sec=int(grace_timeout_sec),
            )
        )

        # Phase 2: Wait for in-flight tasks up to grace budget
        pending_tasks = [t for t in self._tasks.values() if not t.done()]
        if pending_tasks:
            done, still_pending = await asyncio.wait(
                pending_tasks, timeout=max(0.1, grace_timeout_sec * 0.67)
            )
            # Phase 3: Force cancel hung tasks
            if still_pending:
                for task in still_pending:
                    task.cancel()
                await asyncio.gather(*still_pending, return_exceptions=True)

        # Phase 4: Drain DB pool / close external sessions
        if on_drain_complete is not None:
            await on_drain_complete()


async def run_outbox_lease_reclaimer(
    repo: TradingRepository,
    clock: Clock,
    stop_event: asyncio.Event,
    interval_sec: float = 30.0,
    max_retries_at_least_once: int = 3,
) -> None:
    """Periodic F10-P07 worker reclaiming expired TBL-15 SENDING leases every 30s."""
    while not stop_event.is_set():
        await repo.recover_expired_outbox_leases(
            now_utc=clock.now_utc(),
            max_retries_at_least_once=max_retries_at_least_once,
        )
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=interval_sec)
        except asyncio.TimeoutError:
            continue
