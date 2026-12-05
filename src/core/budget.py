"""F10-P06: Daily External LLM API Budget Hard Circuit Breaker (80% WARN / 100% CRIT)."""

from __future__ import annotations

from datetime import date
from typing import Optional

from src.core.clock import Clock
from src.core.event_bus import EventBus
from src.core.events import SystemHealthAlertEvent
from src.storage.repositories import TradingRepository


class BudgetExceededError(RuntimeError):
    """Raised when daily external API spend hits 100% of LLM_DAILY_BUDGET_USD (ERR-F10-005)."""

    error_code = "ERR-F10-005"


class BudgetGuard:
    """Guards external paid LLM calls while keeping 0-Token & Antigravity native flows untouched."""

    def __init__(
        self,
        repo: TradingRepository,
        clock: Clock,
        daily_budget_usd: float,
        event_bus: Optional[EventBus] = None,
    ):
        self._repo = repo
        self._clock = clock
        self._daily_budget_usd = float(daily_budget_usd)
        self._event_bus = event_bus
        self._warned_date: Optional[date] = None
        self._tripped_date: Optional[date] = None

    async def check_external_call_allowed(self, provider: str) -> float:
        """Check whether an LLM call is permitted. Returns current usage ratio in [0, inf).

        - `antigravity_native` / `offline`: always allowed (`0.0` cost).
        - External APIs:
          - `ratio < 0.80`: allowed silently.
          - `0.80 <= ratio < 1.00`: allowed, emits `EV-014 (WARN)` once per UTC day.
          - `ratio >= 1.00`: emits `EV-014 (CRIT)` once per UTC day and raises `BudgetExceededError`.
        """
        if provider in ("antigravity_native", "offline"):
            return 0.0

        today = self._clock.today_utc()
        spend = await self._repo.get_daily_external_spend_usd(today)

        if self._daily_budget_usd <= 0.0:
            ratio = 1.0 if spend >= 0.0 else 0.0
        else:
            ratio = spend / self._daily_budget_usd

        if ratio >= 1.0:
            if self._tripped_date != today:
                self._tripped_date = today
                if self._event_bus is not None:
                    self._event_bus.publish(
                        SystemHealthAlertEvent(
                            occurred_at_utc=self._clock.now_utc(),
                            alert_code="ERR-F10-005",
                            service_name="budget_guard",
                            severity="CRIT",
                            detail_zh=(
                                f"当日外部 LLM 预算已达 100%（${spend:.2f} / ${self._daily_budget_usd:.2f}），"
                                "已熔断新外部 API 调用；0-Token 行情与持仓失效监控照常运行。"
                            ),
                        )
                    )
            raise BudgetExceededError(
                f"[{BudgetExceededError.error_code}] Daily LLM budget exhausted: "
                f"${spend:.4f} / ${self._daily_budget_usd:.4f}"
            )

        if ratio >= 0.80 and self._warned_date != today:
            self._warned_date = today
            if self._event_bus is not None:
                self._event_bus.publish(
                    SystemHealthAlertEvent(
                        occurred_at_utc=self._clock.now_utc(),
                        alert_code="WARN-BUDGET-80",
                        service_name="budget_guard",
                        severity="WARN",
                        detail_zh=(
                            f"当日外部 LLM 预算已使用 {ratio * 100:.1f}%"
                            f"（${spend:.2f} / ${self._daily_budget_usd:.2f}）。"
                        ),
                    )
                )
        return ratio
