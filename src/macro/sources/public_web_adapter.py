"""F01-P01 / F01-P02: Zero-account public Telegram web (`t.me/s/<username>`) & RSSHub adapter.

Strictly read-only HTTPS GET polling with ETag/If-Modified-Since caching,
randomized User-Agent rotation, ±20% poll jitter, and optional pagination
(`?before=<msg_id>`) for 48-hour POC-2 backfill.
"""

from __future__ import annotations

import asyncio
import email.utils
import html
import logging
import random
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from typing import Optional

import httpx

from src.core.clock import Clock, SystemClock
from src.core.config import TelegramChannelItem
from src.macro.sources.base import FetchedChannelMessage, IntelSourceAdapter

logger = logging.getLogger(__name__)
UTC = timezone.utc

_USER_AGENTS = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
)

# Split Telegram `t.me/s/` page by message bubble wrapper blocks
_MSG_BLOCK_RE = re.compile(
    r'<div class="tgme_widget_message\b[^"]*"[^>]*data-post="([^"]+)"[^>]*>(.*?)(?=<div class="tgme_widget_message\b|</section>|\Z)',
    re.S,
)
_MSG_TEXT_RE = re.compile(
    r'<div class="tgme_widget_message_text js-message_text"[^>]*>(.*?)</div>',
    re.S,
)
_TIME_RE = re.compile(r'<time[^>]+datetime="([^"]+)"')
_LINK_POST_ID_RE = re.compile(r"/(\d+)$")


def _clean_html_fragment(fragment: str) -> str:
    text = re.sub(r"<br\s*/?>", "\n", fragment, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in text.splitlines()]
    return "\n".join(ln for ln in lines if ln).strip()


def _parse_iso_utc(raw: str) -> Optional[datetime]:
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.astimezone(UTC)
    except Exception:
        return None


def parse_telegram_public_html(
    html_body: str,
    channel: TelegramChannelItem,
) -> list[FetchedChannelMessage]:
    """Deterministically parse messages from a `https://t.me/s/<username>` HTML snapshot."""
    parsed: list[FetchedChannelMessage] = []
    seen_ids: set[int] = set()

    for match in _MSG_BLOCK_RE.finditer(html_body):
        data_post = match.group(1)
        block = match.group(2)
        id_match = _LINK_POST_ID_RE.search(data_post)
        if not id_match:
            continue
        msg_id = int(id_match.group(1))
        if msg_id in seen_ids:
            continue

        text_match = _MSG_TEXT_RE.search(block)
        if not text_match:
            continue
        text = _clean_html_fragment(text_match.group(1))
        if not text:
            continue

        time_match = _TIME_RE.search(block)
        if not time_match:
            continue
        pub_dt = _parse_iso_utc(time_match.group(1))
        if pub_dt is None:
            continue

        seen_ids.add(msg_id)
        parsed.append(
            FetchedChannelMessage(
                channel_id=channel.id,
                channel_alias=channel.alias,
                message_id=msg_id,
                text=text,
                published_at_utc=pub_dt,
                channel_weight=channel.weight,
                channel_asset_hints=list(channel.asset_hints),
            )
        )

    parsed.sort(key=lambda m: m.message_id)
    return parsed


def parse_rsshub_xml(
    xml_body: str,
    channel: TelegramChannelItem,
) -> list[FetchedChannelMessage]:
    """Parse RSS 2.0 XML emitted by self-hosted RSSHub (`/telegram/channel/:username`)."""
    parsed: list[FetchedChannelMessage] = []
    root = ET.fromstring(xml_body)
    seen_ids: set[int] = set()

    for item in root.findall(".//item"):
        link = (item.findtext("link") or item.findtext("guid") or "").strip()
        id_match = _LINK_POST_ID_RE.search(link)
        if not id_match:
            continue
        msg_id = int(id_match.group(1))
        if msg_id in seen_ids:
            continue

        desc = item.findtext("description") or item.findtext("title") or ""
        text = _clean_html_fragment(desc)
        if not text:
            continue

        pub_raw = (item.findtext("pubDate") or "").strip()
        pub_dt: Optional[datetime] = None
        if pub_raw:
            try:
                parsed_dt = email.utils.parsedate_to_datetime(pub_raw)
                pub_dt = (
                    parsed_dt.replace(tzinfo=UTC)
                    if parsed_dt.tzinfo is None
                    else parsed_dt.astimezone(UTC)
                )
            except Exception:
                pub_dt = _parse_iso_utc(pub_raw)
        if pub_dt is None:
            continue

        seen_ids.add(msg_id)
        parsed.append(
            FetchedChannelMessage(
                channel_id=channel.id,
                channel_alias=channel.alias,
                message_id=msg_id,
                text=text,
                published_at_utc=pub_dt,
                channel_weight=channel.weight,
                channel_asset_hints=list(channel.asset_hints),
            )
        )

    parsed.sort(key=lambda m: m.message_id)
    return parsed


class PublicWebTelegramAdapter(IntelSourceAdapter):
    """Zero-account read-only adapter for `public_web` (`t.me/s/`) and `rsshub` channels."""

    def __init__(
        self,
        clock: Optional[Clock] = None,
        proxy: Optional[str] = None,
        rsshub_base_url: Optional[str] = None,
        timeout_sec: float = 15.0,
        client: Optional[httpx.AsyncClient] = None,
    ):
        self._clock = clock or SystemClock()
        self._rsshub_base_url = (rsshub_base_url or "https://rsshub.app").rstrip("/")
        self._owns_client = client is None
        if client is not None:
            self._client = client
        else:
            kwargs: dict = {"timeout": timeout_sec, "follow_redirects": True}
            if proxy:
                kwargs["proxy"] = proxy
            self._client = httpx.AsyncClient(**kwargs)
        self._etags: dict[str, str] = {}
        self._last_modified: dict[str, str] = {}

    @staticmethod
    def jittered_interval(base_seconds: int) -> float:
        """Return poll_interval_sec with ±20% uniform jitter (DD-F01 §2.1)."""
        return max(5.0, base_seconds * random.uniform(0.8, 1.2))

    def _build_url(self, channel: TelegramChannelItem, before_id: Optional[int] = None) -> str:
        username = channel.id.lstrip("@").strip()
        if channel.access_mode == "rsshub":
            return f"{self._rsshub_base_url}/telegram/channel/{username}"
        base = f"https://t.me/s/{username}"
        if before_id is not None:
            return f"{base}?before={before_id}"
        return base

    async def _fetch_page(
        self,
        channel: TelegramChannelItem,
        before_id: Optional[int] = None,
        use_cache_headers: bool = True,
    ) -> list[FetchedChannelMessage]:
        url = self._build_url(channel, before_id=before_id)
        headers = {"User-Agent": random.choice(_USER_AGENTS)}
        if use_cache_headers and before_id is None:
            if url in self._etags:
                headers["If-None-Match"] = self._etags[url]
            if url in self._last_modified:
                headers["If-Modified-Since"] = self._last_modified[url]

        resp = await self._client.get(url, headers=headers)
        if resp.status_code == 304:
            return []
        resp.raise_for_status()

        if use_cache_headers and before_id is None:
            if etag := resp.headers.get("ETag"):
                self._etags[url] = etag
            if lm := resp.headers.get("Last-Modified"):
                self._last_modified[url] = lm

        if channel.access_mode == "rsshub":
            return parse_rsshub_xml(resp.text, channel)
        return parse_telegram_public_html(resp.text, channel)

    async def fetch_since(
        self,
        channel: TelegramChannelItem,
        last_message_id: Optional[int] = None,
        cutoff_utc: Optional[datetime] = None,
        limit: int = 30,
    ) -> list[FetchedChannelMessage]:
        """Fetch latest messages strictly newer than `last_message_id` and >= `cutoff_utc`."""
        msgs = await self._fetch_page(channel, before_id=None, use_cache_headers=True)
        filtered = [
            m
            for m in msgs
            if (last_message_id is None or m.message_id > last_message_id)
            and (cutoff_utc is None or m.published_at_utc >= cutoff_utc)
        ]
        filtered.sort(key=lambda m: m.message_id)
        if limit > 0 and len(filtered) > limit:
            filtered = filtered[-limit:]
        return filtered

    async def fetch_history_window(
        self,
        channel: TelegramChannelItem,
        since_utc: datetime,
        max_pages: int = 12,
        page_delay_sec: float = 0.4,
    ) -> list[FetchedChannelMessage]:
        """Paginate backwards via `?before=<min_id>` for 48h POC-2 offline replay snapshots."""
        collected: dict[int, FetchedChannelMessage] = {}
        before_id: Optional[int] = None

        for page_idx in range(max_pages):
            batch = await self._fetch_page(
                channel, before_id=before_id, use_cache_headers=False
            )
            if not batch:
                break
            oldest_in_batch = min(m.message_id for m in batch)
            oldest_time = min(m.published_at_utc for m in batch)

            for m in batch:
                if m.published_at_utc >= since_utc:
                    collected[m.message_id] = m

            if oldest_time < since_utc or channel.access_mode == "rsshub":
                break
            if before_id is not None and oldest_in_batch >= before_id:
                break
            before_id = oldest_in_batch
            if page_idx + 1 < max_pages and page_delay_sec > 0:
                await asyncio.sleep(page_delay_sec)

        result = list(collected.values())
        result.sort(key=lambda m: (m.published_at_utc, m.message_id))
        return result

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()
