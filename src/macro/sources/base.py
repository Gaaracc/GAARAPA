"""Seam 2: Abstract IntelSourceAdapter for read-only macro intelligence ingestion (DD-F01)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field

from src.core.config import TelegramChannelItem
from src.core.events import RawTelegramMessageEvent


class FetchedChannelMessage(BaseModel):
    """Normalized message fetched from a public web page, RSS feed, or read-only MTProto client."""

    channel_id: str
    channel_alias: str
    message_id: int
    text: str
    published_at_utc: datetime
    channel_weight: float = 1.0
    channel_asset_hints: list[str] = Field(default_factory=lambda: ["us_equity"])

    def to_event(self, occurred_at_utc: datetime) -> RawTelegramMessageEvent:
        return RawTelegramMessageEvent(
            occurred_at_utc=occurred_at_utc,
            channel_id=self.channel_id,
            channel_alias=self.channel_alias,
            message_id=self.message_id,
            text=self.text,
            published_at_utc=self.published_at_utc,
            channel_weight=self.channel_weight,
            channel_asset_hints=list(self.channel_asset_hints),
        )


class IntelSourceAdapter(ABC):
    """Seam 2 contract: strictly read-only source adapter."""

    @abstractmethod
    async def fetch_since(
        self,
        channel: TelegramChannelItem,
        last_message_id: Optional[int] = None,
        cutoff_utc: Optional[datetime] = None,
        limit: int = 30,
    ) -> list[FetchedChannelMessage]:
        """Fetch new messages strictly after `last_message_id` (ascending by message_id)."""

    @abstractmethod
    async def close(self) -> None:
        """Release underlying HTTP or client resources gracefully."""
