"""Seam 5: OrderExecutionGateway contract — strictly disabled in V2.2.1.

Architectural Iron Rule #5 (Human Gate & Non-Overreach):
The system ONLY outputs entry recommendations and post-entry structural
invalidation alerts. Real order placement, stop-loss, and take-profit are 100%
decided and executed by the human trader.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime
from typing import Literal

from pydantic import BaseModel


class BracketOrderRequest(BaseModel):
    client_order_id: str
    symbol: str
    direction: Literal["LONG", "SHORT"]
    order_type: Literal["MARKET", "LIMIT", "STOP"]
    quantity: float
    entry_price: float
    stop_loss: float
    take_profit_1: float
    take_profit_2: float | None = None
    approval_token: str
    approval_expires_at_utc: datetime


class OrderExecutionGateway(ABC):
    """Future Seam 5 contract for human-authorized semi-auto execution."""

    @abstractmethod
    async def submit_bracket_order(self, req: BracketOrderRequest) -> dict: ...

    @abstractmethod
    async def cancel_order(self, order_id: str) -> bool: ...


class DisabledExecutionGateway(OrderExecutionGateway):
    """Default V2.2.1 gateway that hard-blocks any live order submission."""

    async def submit_bracket_order(self, req: BracketOrderRequest) -> dict:
        raise NotImplementedError(
            "Live order execution is strictly disabled in V2.2.1 (Human Gate Iron Rule #5)."
        )

    async def cancel_order(self, order_id: str) -> bool:
        raise NotImplementedError(
            "Live order cancellation is strictly disabled in V2.2.1 (Human Gate Iron Rule #5)."
        )
