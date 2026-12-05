"""Apply PostgreSQL 16 migrations (TBL-01..TBL-15) and verify idempotency + read-only guard."""

from __future__ import annotations

import asyncio
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sqlalchemy import text

from src.core.config import load_app_config
from src.storage.database import DatabaseManager
from src.storage.repositories import OutboxItem, PostgreSQLRepository


async def main() -> None:
    cfg = load_app_config()
    db = DatabaseManager(
        database_url=cfg.env.database_url,
        pool_size=cfg.env.db_pool_size,
        max_overflow=cfg.env.db_max_overflow,
    )
    ro_db = (
        DatabaseManager(database_url=cfg.env.database_ro_url, pool_size=2, max_overflow=0)
        if cfg.env.database_ro_url
        else None
    )

    try:
        # 1. Health check & server version/timezone
        assert await db.health_check() is True
        async with db.engine.connect() as conn:
            ver = (await conn.execute(text("SHOW server_version"))).scalar()
            tz = (await conn.execute(text("SHOW timezone"))).scalar()
            print(f"PG_CONNECTED: version={ver} | timezone={tz}")

        # 2. Apply migrations twice to verify idempotency
        applied_1 = await db.apply_migrations()
        applied_2 = await db.apply_migrations()
        print(f"MIGRATIONS_RUN1: {applied_1} | MIGRATIONS_RUN2 (idempotent): {applied_2}")
        assert applied_2 == []

        # 3. Verify all 15 physical tables exist
        async with db.engine.connect() as conn:
            rows = (
                await conn.execute(
                    text(
                        "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename"
                    )
                )
            ).fetchall()
            tables = [r[0] for r in rows]
        print(f"TABLES_COUNT: {len(tables)} -> {tables}")
        assert len(tables) == 15

        # 4. Real PG test on TBL-15: UNIQUE(dedup_key) + FOR UPDATE SKIP LOCKED + lease recovery
        repo = PostgreSQLRepository(db.session_factory)
        now = datetime.now(timezone.utc)
        k1 = f"VERIFY_P1_{now.timestamp()}"
        k2 = f"VERIFY_P2_{now.timestamp()}"
        id1 = await repo.enqueue_outbox(
            OutboxItem(
                dedup_key=k1,
                channel_priority="P1",
                delivery_semantics="AT_MOST_ONCE",
                payload={"verify": True},
            ),
            now,
        )
        dup = await repo.enqueue_outbox(
            OutboxItem(
                dedup_key=k1,
                channel_priority="P1",
                delivery_semantics="AT_MOST_ONCE",
                payload={"verify": True},
            ),
            now,
        )
        id2 = await repo.enqueue_outbox(
            OutboxItem(
                dedup_key=k2,
                channel_priority="P2",
                delivery_semantics="AT_LEAST_ONCE",
                severity="RED",
                payload={"verify": True},
            ),
            now,
        )
        assert id1 is not None and dup is None and id2 is not None
        claimed = await repo.claim_pending_outbox(now, lease_seconds=10, limit=5)
        assert len(claimed) == 2

        stats = await repo.recover_expired_outbox_leases(
            now + timedelta(seconds=30), max_retries_at_least_once=3
        )
        print(f"OUTBOX_LEASE_RECOVERY_PG: {stats}")
        assert stats["marked_ambiguous_at_most_once"] == 1
        assert stats["requeued_at_least_once"] == 1

        # Clean up smoke test rows
        async with db.engine.begin() as conn:
            await conn.execute(
                text("DELETE FROM notification_outbox WHERE dedup_key IN (:k1, :k2)"),
                {"k1": k1, "k2": k2},
            )

        # 5. Verify pa_readonly role enforces read-only isolation
        if ro_db is not None:
            async with ro_db.engine.connect() as conn:
                cnt = (await conn.execute(text("SELECT COUNT(*) FROM schema_migrations"))).scalar()
                print(f"RO_ROLE_SELECT_OK: schema_migrations={cnt}")
            ro_blocked = False
            try:
                async with ro_db.engine.begin() as conn:
                    await conn.execute(
                        text(
                            "INSERT INTO instruments_state (symbol) VALUES ('__SHOULD_FAIL__')"
                        )
                    )
            except Exception as exc:
                orig = getattr(exc, "orig", exc)
                sqlstate = getattr(orig, "sqlstate", None)
                msg_low = str(exc).lower()
                ro_blocked = (
                    sqlstate in ("25006", "42501")
                    or "read-only" in msg_low
                    or "只读" in msg_low
                    or "permission denied" in msg_low
                    or "权限不够" in msg_low
                )
                print(f"RO_ROLE_WRITE_BLOCKED_OK: {type(orig).__name__} (sqlstate={sqlstate})")
            assert ro_blocked is True

        print("REAL_PG16_VERIFICATION_ALL_PASSED")
    finally:
        await db.dispose()
        if ro_db is not None:
            await ro_db.dispose()


if __name__ == "__main__":
    asyncio.run(main())
