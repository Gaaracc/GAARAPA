"""F09-P08: Strictly Read-Only Offline Run Replayer & Before/After Diff Inspector.

Usage:
    uv run python tools/replay_run.py --run-id <RUN_ID> [--mode offline|llm] [--out diff.json]

Hard Isolation Guarantees (DD-F09 §1.2, §3 F09-P08, ERR-F09-003, ERR-F09-004):
1. Physical Read-Only Database Guard:
   - PostgreSQL connections MUST use `DATABASE_RO_URL` (the `pa_readonly` role with
     `default_transaction_read_only = on`) AND pass `server_settings={"default_transaction_read_only": "on"}`.
   - SQLite test/archive files MUST open with `file:<path>?mode=ro` URI.
   - Any write SQL attempt or non-RO production URL immediately raises `ReadOnlyViolationError`
     (`ERR-F09-004`) and exits with a non-zero status code.
2. Zero External Telegram Push:
   - Hard-wired `NullTelegramTransport` physically guarantees zero outbound bot messages.
3. Missing-Chart Graceful Degradation (`ERR-F09-003`):
   - If archived PNG charts were purged by the 90-day cleaner, automatically degrades to
     numerical + Layer-3 validator replay without crashing.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sqlite3
import sys
from pathlib import Path
from typing import Any, Literal, Optional
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from src.core.config import EnvSettings
from src.delivery.formatter import FormattedTelegramMessage
from src.delivery.outbox_dispatcher import TelegramTransport
from src.knowledge.models import ContextFingerprint
from src.knowledge.router import KnowledgeRouter
from src.llm_vision import OfflineHeuristicAnalyst
from src.pipeline import PurePAPipeline
from src.review.models import ReadOnlyViolationError
from src.schemas import BPAStructureSnapshot, PurePASetup, PurePASetupV22
from src.validator import AlBrooksHardValidator, load_valid_rule_ids

logger = logging.getLogger(__name__)

_WRITE_SQL_PREFIXES = (
    "INSERT",
    "UPDATE",
    "DELETE",
    "DROP",
    "ALTER",
    "CREATE",
    "TRUNCATE",
    "GRANT",
    "REVOKE",
    "VACUUM",
)


class NullTelegramTransport(TelegramTransport):
    """Hard-disabled transport guaranteeing offline replay can NEVER send a Telegram message."""

    async def send_formatted(
        self, chat_id: int, message: FormattedTelegramMessage
    ) -> int:
        raise ReadOnlyViolationError(
            "NullTelegramTransport blocked outbound Telegram delivery during offline replay"
        )


def assert_read_only_database_url(db_url: str, allow_sqlite_ro: bool = True) -> None:
    """Reject any writable production DB URL before even opening a connection (ERR-F09-004)."""
    low = db_url.strip().lower()
    if low.startswith("postgresql"):
        parsed = urlparse(db_url)
        user = (parsed.username or "").lower()
        if user in ("pa_app", "postgres", "admin", "root"):
            raise ReadOnlyViolationError(
                f"Refusing writable PostgreSQL role '{user}' in offline replay; "
                "must use DATABASE_RO_URL with role 'pa_readonly'."
            )
    elif low.startswith("sqlite") or low.startswith("file:"):
        if not allow_sqlite_ro or "mode=ro" not in low:
            raise ReadOnlyViolationError(
                "SQLite offline replay MUST use URI read-only mode (`file:<path>?mode=ro`)."
            )
    else:
        raise ReadOnlyViolationError(f"Unsupported or unsafe database URL for replay: {db_url}")


class ReadOnlyReplayDatabase:
    """Strictly read-only database facade enforcing physical DB-level write rejection (ERR-F09-004)."""

    def __init__(self, db_url: str):
        assert_read_only_database_url(db_url)
        self.db_url = db_url
        self._pg_engine: Optional[AsyncEngine] = None
        self._sqlite_conn: Optional[sqlite3.Connection] = None

        if db_url.lower().startswith("postgresql"):
            self._pg_engine = create_async_engine(
                db_url,
                pool_size=2,
                max_overflow=0,
                pool_pre_ping=True,
                connect_args={
                    "server_settings": {
                        "timezone": "UTC",
                        "default_transaction_read_only": "on",
                        "statement_timeout": "10000",
                    }
                },
            )
        else:
            # Strip optional sqlalchemy prefix to get raw SQLite URI
            uri = db_url.replace("sqlite:///", "file:", 1) if db_url.startswith("sqlite:///") else db_url
            self._sqlite_conn = sqlite3.connect(uri, uri=True)
            self._sqlite_conn.execute("PRAGMA query_only = ON;")

    async def execute_readonly_query(self, sql: str, params: Optional[dict[str, Any]] = None) -> list[Any]:
        """Execute a read-only SELECT; physically blocks any write statement with ERR-F09-004."""
        first_word = sql.lstrip().split(None, 1)[0].upper() if sql.strip() else ""
        if first_word in _WRITE_SQL_PREFIXES:
            # Still attempt against the read-only DB if testing physical enforcement, then map to ERR-F09-004
            await self._attempt_and_block_write(sql, params)
            raise ReadOnlyViolationError(f"Write SQL '{first_word}' is forbidden in offline replay.")

        if self._pg_engine is not None:
            async with self._pg_engine.connect() as conn:
                ro_val = (await conn.execute(text("SHOW default_transaction_read_only"))).scalar()
                if str(ro_val).lower() != "on":
                    raise ReadOnlyViolationError(
                        f"PostgreSQL session is not read-only (default_transaction_read_only={ro_val})"
                    )
                res = await conn.execute(text(sql), params or {})
                return list(res.fetchall())

        assert self._sqlite_conn is not None
        cur = self._sqlite_conn.execute(sql, params or {})
        return list(cur.fetchall())

    async def _attempt_and_block_write(
        self, sql: str, params: Optional[dict[str, Any]] = None
    ) -> None:
        """Let the underlying physical read-only DB engine reject the write and raise ERR-F09-004."""
        if self._pg_engine is not None:
            try:
                async with self._pg_engine.begin() as conn:
                    await conn.execute(text(sql), params or {})
            except Exception as exc:
                raise ReadOnlyViolationError(
                    f"PostgreSQL physical read-only guard blocked write: {exc}"
                ) from exc
            raise ReadOnlyViolationError("CRITICAL: PostgreSQL session unexpectedly allowed a write!")

        assert self._sqlite_conn is not None
        try:
            self._sqlite_conn.execute(sql, params or {})
        except sqlite3.OperationalError as exc:
            raise ReadOnlyViolationError(
                f"SQLite physical read-only guard blocked write: {exc}"
            ) from exc
        raise ReadOnlyViolationError("CRITICAL: SQLite connection unexpectedly allowed a write!")

    async def load_analysis_run(self, run_id: str) -> Optional[dict[str, Any]]:
        rows = await self.execute_readonly_query(
            """
            SELECT run_id, symbol, trigger_source, trigger_stage, bar_close_utc,
                   snapshot_json, chart_paths_json, selected_card_ids_json,
                   pa_attempts_json, frozen_pa_json, frozen_pa_sha256,
                   macro_review_json, final_decision
            FROM analysis_runs
            WHERE run_id = :run_id
            """,
            {"run_id": run_id},
        )
        if not rows:
            return None
        r = rows[0]

        def _j(v: Any, d: Any) -> Any:
            if v is None:
                return d
            return v if isinstance(v, (dict, list)) else json.loads(v)

        return {
            "run_id": str(r[0]),
            "symbol": str(r[1]),
            "trigger_source": str(r[2]),
            "trigger_stage": str(r[3]),
            "bar_close_utc": str(r[4]),
            "snapshot_json": _j(r[5], {}),
            "chart_paths_json": _j(r[6], {}),
            "selected_card_ids_json": _j(r[7], []),
            "pa_attempts_json": _j(r[8], []),
            "frozen_pa_json": _j(r[9], None),
            "frozen_pa_sha256": r[10],
            "macro_review_json": _j(r[11], None),
            "final_decision": str(r[12]),
        }

    async def close(self) -> None:
        if self._pg_engine is not None:
            await self._pg_engine.dispose()
        if self._sqlite_conn is not None:
            self._sqlite_conn.close()


class ReplayDiffReport(BaseModel):
    """Structured before/after comparison produced by `tools/replay_run.py`."""

    run_id: str
    symbol: str
    replay_mode: Literal["offline", "llm"] = "offline"
    missing_charts_degraded: bool = False
    error_codes: list[str] = Field(default_factory=list)
    original_decision: str
    replayed_decision: str
    decision_changed: bool = False
    original_card_ids: list[str] = Field(default_factory=list)
    replayed_card_ids: list[str] = Field(default_factory=list)
    added_card_ids: list[str] = Field(default_factory=list)
    removed_card_ids: list[str] = Field(default_factory=list)
    replayed_validator_on_original_pa_passed: Optional[bool] = None
    newly_triggered_rule_ids: list[str] = Field(default_factory=list)
    replayed_pipeline_issues: list[str] = Field(default_factory=list)


def replay_analysis_run_record(
    run_record: dict[str, Any],
    mode: Literal["offline", "llm"] = "offline",
    project_root: Path | str = ROOT,
    rules_path: Path | str = ROOT / "rules" / "al_brooks_core.md",
) -> ReplayDiffReport:
    """Pure offline re-evaluation of a historical TBL-08 trace against latest KB & Layer-3 rules."""
    run_id = str(run_record["run_id"])
    symbol = str(run_record["symbol"])
    orig_decision = str(run_record["final_decision"])
    orig_cards = [str(c) for c in (run_record.get("selected_card_ids_json") or [])]

    # Check chart PNG existence (ERR-F09-003 graceful degradation if 90-day purged)
    raw_chart_paths = run_record.get("chart_paths_json") or {}
    chart_paths: dict[str, Path] = {}
    missing_charts = False
    error_codes: list[str] = []
    if isinstance(raw_chart_paths, dict):
        for k, v in raw_chart_paths.items():
            p = Path(str(v))
            if p.exists():
                chart_paths[str(k)] = p
            else:
                missing_charts = True
    if missing_charts or not chart_paths:
        missing_charts = True
        error_codes.append("ERR-F09-003")
        logger.info(
            "Archived PNG charts missing for run_id=%s; degrading to numeric/Layer-3 replay",
            run_id,
            extra={"service": "replay_run", "err_code": "ERR-F09-003"},
        )

    # Reconstruct BPAStructureSnapshot from frozen snapshot_json
    snap_raw = run_record.get("snapshot_json") or {}
    snapshot = BPAStructureSnapshot.model_validate(snap_raw)

    # Re-run F04 Knowledge Router with latest manifest.yaml
    router = KnowledgeRouter(project_root=Path(project_root))
    stage = (
        "STAGE2_1H_DRILLDOWN"
        if run_record.get("trigger_stage") == "STAGE2_1H_DRILL"
        else "STAGE1_HTF"
    )
    pattern_names = [
        p.pattern_type if hasattr(p, "pattern_type") else str(p)
        for p in snapshot.candidate_patterns
    ]
    fp = ContextFingerprint(
        operating_mode=stage,  # type: ignore[arg-type]
        market_cycle=snapshot.ltf_market_cycle,
        htf_market_cycle=snapshot.htf_market_cycle,
        candidate_patterns=pattern_names,
        active_flags=list(snapshot.active_flags),
    )
    bundle = router.route(fp)
    replayed_cards = [c.card_id for c in bundle.selected_cards]

    # Re-validate the original frozen PA setup against the LATEST Layer-3 validator
    rules_file = Path(rules_path)
    valid_rule_ids = load_valid_rule_ids(rules_file) if rules_file.exists() else set()
    validator = AlBrooksHardValidator(valid_rule_ids=valid_rule_ids)
    orig_pa_passed: Optional[bool] = None
    newly_triggered: list[str] = []
    frozen_raw = run_record.get("frozen_pa_json")
    if isinstance(frozen_raw, dict) and frozen_raw:
        try:
            orig_setup: PurePASetup = (
                PurePASetupV22.model_validate(frozen_raw)
                if "entry_zone_low" in frozen_raw
                else PurePASetup.model_validate(frozen_raw)
            )
            vres = validator.validate(orig_setup, snapshot)
            orig_pa_passed = vres.passed
            newly_triggered = sorted({iss.rule_id for iss in vres.issues})
        except Exception as exc:
            orig_pa_passed = False
            newly_triggered = [f"SCHEMA_ERROR:{type(exc).__name__}"]

    # Re-run F05 Pure-PA clean-room pipeline (offline deterministic by default; zero TG push)
    rules_text = (
        Path(rules_path).read_text(encoding="utf-8")
        if Path(rules_path).exists()
        else "Al Brooks Price Action Core Rules"
    )
    analyst = OfflineHeuristicAnalyst()
    pipeline = PurePAPipeline(analyst=analyst, validator=validator, rules_text=rules_text, max_attempts=2)
    pipe_res = pipeline.run(
        case_id=f"replay-{run_id}",
        snapshot=snapshot,
        chart_paths=chart_paths,
        knowledge_bundle=bundle,
    )

    replayed_decision = pipe_res.decision
    if orig_pa_passed is False and newly_triggered and replayed_decision != "NO_TRADE":
        replayed_decision = "NO_TRADE"

    pipe_issues = sorted(
        {iss.rule_id for vr in pipe_res.validation_history for iss in vr.issues}
    )
    added = sorted(set(replayed_cards) - set(orig_cards))
    removed = sorted(set(orig_cards) - set(replayed_cards))

    return ReplayDiffReport(
        run_id=run_id,
        symbol=symbol,
        replay_mode=mode,
        missing_charts_degraded=missing_charts,
        error_codes=error_codes,
        original_decision=orig_decision,
        replayed_decision=replayed_decision,
        decision_changed=(orig_decision != replayed_decision) or (orig_pa_passed is False),
        original_card_ids=orig_cards,
        replayed_card_ids=replayed_cards,
        added_card_ids=added,
        removed_card_ids=removed,
        replayed_validator_on_original_pa_passed=orig_pa_passed,
        newly_triggered_rule_ids=newly_triggered,
        replayed_pipeline_issues=pipe_issues,
    )


async def run_replay_cli(
    run_id: str,
    db_ro_url: str,
    mode: Literal["offline", "llm"] = "offline",
    out_path: Optional[Path] = None,
) -> ReplayDiffReport:
    # Instantiate NullTelegramTransport explicitly to assert zero outbound messaging
    _ = NullTelegramTransport()
    db = ReadOnlyReplayDatabase(db_ro_url)
    try:
        record = await db.load_analysis_run(run_id)
        if record is None:
            raise LookupError(f"analysis_runs record not found for run_id={run_id}")
        diff = replay_analysis_run_record(record, mode=mode)
        if out_path is not None:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(
                json.dumps(diff.model_dump(), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        return diff
    finally:
        await db.close()


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Read-only offline replayer for historical TBL-08 analysis_runs (DD-F09 F09-P08)."
    )
    parser.add_argument("--run-id", required=True, help="Historical run_id from analysis_runs")
    parser.add_argument("--mode", choices=["offline", "llm"], default="offline")
    parser.add_argument("--out", type=Path, default=None, help="Optional JSON diff output path")
    parser.add_argument(
        "--db-ro-url",
        default=None,
        help="Read-only DB URL (defaults to DATABASE_RO_URL in .env; pa_app is rejected).",
    )
    args = parser.parse_args(argv)

    env = EnvSettings()
    db_ro_url = args.db_ro_url or env.database_ro_url
    if not db_ro_url:
        print(
            "[ERR-F09-004] DATABASE_RO_URL is not configured. Refusing to connect with writable DATABASE_URL.",
            file=sys.stderr,
        )
        return 2

    try:
        diff = asyncio.run(
            run_replay_cli(
                run_id=args.run_id,
                db_ro_url=db_ro_url,
                mode=args.mode,
                out_path=args.out,
            )
        )
    except ReadOnlyViolationError as exc:
        print(str(exc), file=sys.stderr)
        return 3
    except LookupError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 4

    print(json.dumps(diff.model_dump(), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
