"""0-Token Backend Knowledge-Card Telemetry Aggregator (Internal Only).

Reads `data/logs/pa_card_audit.jsonl` and cross-references all 112 atomic cards in
`knowledge/manifest.yaml` to produce coverage, routing frequency, actual citation rate,
Layer-3 downgrade correlation, invalid/hallucinated citation counts, and zero-hit cold cards.

Strictly internal — NEVER printed on user-facing Telegram analysis cards.
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import yaml

UTC = timezone.utc


@dataclass(frozen=True)
class CardUsageStat:
    card_id: str
    role: str
    title: str
    routed_count: int
    cited_count: int
    downgrade_count: int
    last_used_utc: Optional[datetime] = None

    @property
    def citation_rate(self) -> float:
        return (self.cited_count / self.routed_count) if self.routed_count > 0 else 0.0


@dataclass(frozen=True)
class CardUsageReport:
    total_manifest_cards: int
    total_events: int
    malformed_lines: int
    downgraded_events: int
    events_by_flow: dict[str, int]
    routed_unique_cards: int
    cited_unique_cards: int
    invalid_cited_counts: dict[str, int]
    stats: list[CardUsageStat] = field(default_factory=list)
    zero_hit_card_ids: list[str] = field(default_factory=list)

    @property
    def routing_coverage(self) -> float:
        return (
            self.routed_unique_cards / self.total_manifest_cards
            if self.total_manifest_cards > 0
            else 0.0
        )

    @property
    def citation_coverage(self) -> float:
        return (
            self.cited_unique_cards / self.total_manifest_cards
            if self.total_manifest_cards > 0
            else 0.0
        )


def _parse_iso_utc(raw: object) -> Optional[datetime]:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        dt = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
        return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
    except ValueError:
        return None


def _load_manifest_index(manifest_path: Path) -> dict[str, tuple[str, str]]:
    """Return `{card_id: (role, title)}` for all cards in `knowledge/manifest.yaml`."""
    raw = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not isinstance(raw.get("cards"), list):
        raise ValueError(f"Invalid manifest structure at {manifest_path}")
    out: dict[str, tuple[str, str]] = {}
    for item in raw["cards"]:
        cid = str(item["card_id"]).strip()
        role = str(item.get("role", "DISCRIMINATOR")).strip()
        title = str(item.get("title", cid)).strip()
        out[cid] = (role, title)
    return out


def aggregate_card_usage(
    audit_log_path: Path,
    manifest_path: Path,
    *,
    since_utc: Optional[datetime] = None,
) -> CardUsageReport:
    """Aggregate backend PA card audit JSONL against the full 112-card manifest."""
    manifest_idx = _load_manifest_index(manifest_path)
    known_ids = set(manifest_idx.keys())
    since_bound = (
        (since_utc.replace(tzinfo=UTC) if since_utc.tzinfo is None else since_utc.astimezone(UTC))
        if since_utc is not None
        else None
    )

    routed_cnt: Counter[str] = Counter()
    cited_cnt: Counter[str] = Counter()
    downgrade_cnt: Counter[str] = Counter()
    invalid_cited: Counter[str] = Counter()
    flow_cnt: Counter[str] = Counter()
    last_used: dict[str, datetime] = {}

    total_events = 0
    malformed_lines = 0
    downgraded_events = 0

    if audit_log_path.exists():
        for raw_line in audit_log_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
                if not isinstance(rec, dict):
                    malformed_lines += 1
                    continue
            except json.JSONDecodeError:
                malformed_lines += 1
                continue

            ts = _parse_iso_utc(rec.get("ts_utc"))
            if since_bound is not None and ts is not None and ts < since_bound:
                continue

            total_events += 1
            flow = str(rec.get("flow") or "unknown")
            flow_cnt[flow] += 1
            was_downgraded = bool(rec.get("validator_downgraded", False))
            if was_downgraded:
                downgraded_events += 1

            # Extract routed card IDs (supports both new `routed_card_ids` and legacy `routed_cards` dicts)
            routed_ids: list[str] = []
            if isinstance(rec.get("routed_card_ids"), list):
                routed_ids = [str(x).strip() for x in rec["routed_card_ids"] if str(x).strip()]
            elif isinstance(rec.get("routed_cards"), list):
                for item in rec["routed_cards"]:
                    if isinstance(item, dict) and item.get("card_id"):
                        routed_ids.append(str(item["card_id"]).strip())
                    elif isinstance(item, str) and item.strip():
                        routed_ids.append(item.strip())

            for cid in dict.fromkeys(routed_ids):
                if cid in known_ids:
                    routed_cnt[cid] += 1
                    if was_downgraded:
                        downgrade_cnt[cid] += 1
                    if ts is not None and (cid not in last_used or ts > last_used[cid]):
                        last_used[cid] = ts

            # Extract cited card IDs (validate against 112-card manifest)
            cited_raw = rec.get("cited_cards") or []
            seen_cited: set[str] = set()
            if isinstance(cited_raw, list):
                for item in cited_raw:
                    cid = (
                        str(item.get("card_id", "")).strip()
                        if isinstance(item, dict)
                        else str(item or "").strip()
                    )
                    if not cid or cid in seen_cited:
                        continue
                    seen_cited.add(cid)
                    if cid in known_ids:
                        cited_cnt[cid] += 1
                        if ts is not None and (cid not in last_used or ts > last_used[cid]):
                            last_used[cid] = ts
                    else:
                        invalid_cited[cid] += 1

    stats: list[CardUsageStat] = []
    zero_hit: list[str] = []
    for cid in sorted(known_ids):
        role, title = manifest_idx[cid]
        rc = routed_cnt.get(cid, 0)
        cc = cited_cnt.get(cid, 0)
        dc = downgrade_cnt.get(cid, 0)
        if rc == 0 and cc == 0:
            zero_hit.append(cid)
        stats.append(
            CardUsageStat(
                card_id=cid,
                role=role,
                title=title,
                routed_count=rc,
                cited_count=cc,
                downgrade_count=dc,
                last_used_utc=last_used.get(cid),
            )
        )

    stats.sort(key=lambda s: (-s.routed_count, -s.cited_count, s.card_id))
    return CardUsageReport(
        total_manifest_cards=len(known_ids),
        total_events=total_events,
        malformed_lines=malformed_lines,
        downgraded_events=downgraded_events,
        events_by_flow=dict(flow_cnt),
        routed_unique_cards=sum(1 for s in stats if s.routed_count > 0),
        cited_unique_cards=sum(1 for s in stats if s.cited_count > 0),
        invalid_cited_counts=dict(invalid_cited),
        stats=stats,
        zero_hit_card_ids=zero_hit,
    )


def format_card_usage_text_report(
    report: CardUsageReport,
    *,
    window_label: str = "all",
    top_n: int = 20,
) -> str:
    """Format a crisp CLI audit report for internal maintenance."""
    lines = [
        f"=== Al Brooks 112-Card Internal Telemetry Report ({window_label}) ===",
        f"Total audit events   : {report.total_events} (downgraded={report.downgraded_events}, malformed={report.malformed_lines})",
        f"Events by flow       : {report.events_by_flow or {}}",
        f"Routing coverage     : {report.routed_unique_cards}/{report.total_manifest_cards} ({report.routing_coverage * 100:.1f}%)",
        f"Citation coverage    : {report.cited_unique_cards}/{report.total_manifest_cards} ({report.citation_coverage * 100:.1f}%)",
        f"Invalid cited IDs    : {report.invalid_cited_counts or 'None (0 hallucinations)'}",
        "",
        f"--- Top {top_n} Routed / Cited Cards ---",
    ]
    active = [s for s in report.stats if s.routed_count > 0 or s.cited_count > 0]
    if not active:
        lines.append("  (No card invocations logged in this window yet)")
    else:
        for s in active[:top_n]:
            lines.append(
                f"  {s.card_id:10s} [{s.role[:4]}] routed={s.routed_count:3d} cited={s.cited_count:3d} "
                f"({s.citation_rate * 100:5.1f}%) downgrades={s.downgrade_count:2d} | {s.title[:48]}"
            )
    lines.append("")
    lines.append(f"--- Zero-Hit Cold Cards ({len(report.zero_hit_card_ids)}/{report.total_manifest_cards}) ---")
    if report.zero_hit_card_ids:
        for i in range(0, len(report.zero_hit_card_ids), 8):
            lines.append("  " + ", ".join(report.zero_hit_card_ids[i : i + 8]))
    else:
        lines.append("  None — 100% coverage!")
    return "\n".join(lines)


def parse_window_since(window: str, now_utc: Optional[datetime] = None) -> Optional[datetime]:
    """Parse CLI window string (`7d`, `30d`, `24h`, `all`) into UTC cutoff datetime."""
    w = (window or "all").strip().lower()
    if w in ("all", "max", ""):
        return None
    ref = now_utc or datetime.now(UTC)
    if w.endswith("d") and w[:-1].isdigit():
        return ref - timedelta(days=int(w[:-1]))
    if w.endswith("h") and w[:-1].isdigit():
        return ref - timedelta(hours=int(w[:-1]))
    raise ValueError(f"Unsupported window spec: {window!r} (expected 24h, 7d, 30d, or all)")
