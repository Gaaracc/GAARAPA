"""PostgreSQL 16+ Async Connection Pool & Tamper-Proof Migration Runner (F10-P02).

Uses SQLAlchemy 2.0 Async + asyncpg with strict UTC session timeouts and
SHA256 checksum verification against `TBL-01 (schema_migrations)`.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine


class DatabaseMigrationError(RuntimeError):
    """Raised when DB connection or migration checksum check fails (ERR-F10-002)."""

    error_code = "ERR-F10-002"


MIGRATION_FILE_RE = re.compile(r"^(\d{3})_([a-zA-Z0-9_]+)\.sql$")


@dataclass(frozen=True)
class MigrationScript:
    version: int
    name: str
    path: Path
    sql: str
    checksum_sha256: str


def discover_migrations(migrations_dir: Path) -> list[MigrationScript]:
    """Discover and deterministically order numbered `.sql` migration files."""
    if not migrations_dir.exists():
        raise DatabaseMigrationError(
            f"[{DatabaseMigrationError.error_code}] Migrations directory not found: {migrations_dir}"
        )

    scripts: list[MigrationScript] = []
    for file_path in sorted(migrations_dir.glob("*.sql")):
        match = MIGRATION_FILE_RE.match(file_path.name)
        if not match:
            continue
        version = int(match.group(1))
        name = file_path.stem
        sql_text = file_path.read_text(encoding="utf-8")
        checksum = hashlib.sha256(sql_text.encode("utf-8")).hexdigest()
        scripts.append(
            MigrationScript(
                version=version,
                name=name,
                path=file_path,
                sql=sql_text,
                checksum_sha256=checksum,
            )
        )
    scripts.sort(key=lambda s: s.version)
    return scripts


def verify_checksum_history(
    applied_map: dict[int, str],
    scripts: Iterable[MigrationScript],
) -> list[MigrationScript]:
    """Validate applied migration checksums and return pending scripts to run.

    Raises `DatabaseMigrationError` (ERR-F10-002) if any previously applied
    migration script has been modified.
    """
    pending: list[MigrationScript] = []
    for script in scripts:
        if script.version in applied_map:
            if applied_map[script.version] != script.checksum_sha256:
                raise DatabaseMigrationError(
                    f"[{DatabaseMigrationError.error_code}] Checksum mismatch for applied "
                    f"migration {script.version} ({script.name}): expected {applied_map[script.version]}, "
                    f"got {script.checksum_sha256}"
                )
        else:
            pending.append(script)
    return pending


def split_pg_statements(sql_text: str) -> list[str]:
    """Split PostgreSQL DDL script into statements while preserving `DO $$ ... $$;` blocks."""
    statements: list[str] = []
    buf: list[str] = []
    in_dollar = False
    i = 0
    n = len(sql_text)
    while i < n:
        ch = sql_text[i]
        # Skip single-line comments
        if not in_dollar and ch == "-" and i + 1 < n and sql_text[i + 1] == "-":
            newline_pos = sql_text.find("\n", i)
            i = n if newline_pos == -1 else newline_pos + 1
            continue
        if ch == "$" and i + 1 < n and sql_text[i + 1] == "$":
            in_dollar = not in_dollar
            buf.append("$$")
            i += 2
            continue
        if ch == ";" and not in_dollar:
            stmt = "".join(buf).strip()
            if stmt:
                statements.append(stmt)
            buf.clear()
            i += 1
            continue
        buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        statements.append(tail)
    return statements


class DatabaseManager:
    """Manages PostgreSQL 16+ async engine, sessions, and versioned migrations."""

    def __init__(
        self,
        database_url: str,
        pool_size: int = 5,
        max_overflow: int = 10,
        migrations_dir: Path | None = None,
    ):
        self.database_url = database_url
        self.migrations_dir = migrations_dir or (Path(__file__).resolve().parent / "migrations")
        connect_args = {}
        if database_url.startswith("postgresql+asyncpg://"):
            connect_args = {
                "server_settings": {
                    "timezone": "UTC",
                    "statement_timeout": "10000",
                    "lock_timeout": "5000",
                    "idle_in_transaction_session_timeout": "15000",
                }
            }
        self.engine: AsyncEngine = create_async_engine(
            database_url,
            pool_size=pool_size,
            max_overflow=max_overflow,
            pool_pre_ping=True,
            pool_recycle=1800,
            connect_args=connect_args,
        )
        self.session_factory: async_sessionmaker[AsyncSession] = async_sessionmaker(
            self.engine, expire_on_commit=False
        )

    async def health_check(self) -> bool:
        try:
            async with self.engine.connect() as conn:
                res = await conn.execute(text("SELECT 1"))
                return res.scalar() == 1
        except Exception as exc:
            raise DatabaseMigrationError(
                f"[{DatabaseMigrationError.error_code}] PostgreSQL health check failed: {exc}"
            ) from exc

    async def apply_migrations(self) -> list[int]:
        """Idempotently apply pending SQL migrations with SHA256 tamper protection."""
        scripts = discover_migrations(self.migrations_dir)
        applied_versions: list[int] = []
        try:
            async with self.engine.begin() as conn:
                await conn.execute(
                    text(
                        """
                        CREATE TABLE IF NOT EXISTS schema_migrations (
                            version INTEGER PRIMARY KEY,
                            name TEXT NOT NULL,
                            checksum_sha256 TEXT NOT NULL,
                            applied_at_utc TIMESTAMPTZ NOT NULL DEFAULT NOW()
                        )
                        """
                    )
                )
                rows = (
                    await conn.execute(
                        text("SELECT version, checksum_sha256 FROM schema_migrations")
                    )
                ).fetchall()
                applied_map = {int(r[0]): str(r[1]) for r in rows}
                pending = verify_checksum_history(applied_map, scripts)

                for script in pending:
                    for stmt in split_pg_statements(script.sql):
                        await conn.execute(text(stmt))
                    await conn.execute(
                        text(
                            """
                            INSERT INTO schema_migrations (version, name, checksum_sha256)
                            VALUES (:version, :name, :checksum)
                            """
                        ),
                        {
                            "version": script.version,
                            "name": script.name,
                            "checksum": script.checksum_sha256,
                        },
                    )
                    applied_versions.append(script.version)
        except DatabaseMigrationError:
            raise
        except Exception as exc:
            raise DatabaseMigrationError(
                f"[{DatabaseMigrationError.error_code}] Migration failed: {exc}"
            ) from exc
        return applied_versions

    async def dispose(self) -> None:
        """Gracefully drain and close PostgreSQL connection pool (F10-P04)."""
        await self.engine.dispose()
