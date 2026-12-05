"""Utility to clear cached Telegram macro tables (TBL-02..05) for a clean re-ingest.

Usage:
    uv run python scripts/reset_macro_cache.py
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sqlalchemy import text

from src.core.config import EnvSettings
from src.storage.database import DatabaseManager


async def main() -> None:
    env = EnvSettings()
    db = DatabaseManager(env.database_url)
    try:
        async with db.session_factory() as session:
            async with session.begin():
                await session.execute(text("DELETE FROM upcoming_risk_windows"))
                await session.execute(text("DELETE FROM macro_state_snapshots"))
                await session.execute(text("UPDATE tg_raw_messages SET merged_into_event_id = NULL"))
                await session.execute(text("DELETE FROM macro_events"))
                await session.execute(text("DELETE FROM tg_raw_messages"))
        print("MACRO_CACHE_CLEANED_OK")
    finally:
        await db.dispose()


if __name__ == "__main__":
    asyncio.run(main())
