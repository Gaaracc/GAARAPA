"""Unit tests for 0-Token backend 112-card telemetry & internal CLI report."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from src.knowledge.telemetry import (
    aggregate_card_usage,
    format_card_usage_text_report,
    parse_window_since,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
MANIFEST_PATH = PROJECT_ROOT / "knowledge" / "manifest.yaml"
UTC = timezone.utc


def test_aggregate_card_usage_empty_log(tmp_path: Path) -> None:
    missing_log = tmp_path / "pa_card_audit.jsonl"
    report = aggregate_card_usage(missing_log, MANIFEST_PATH)
    assert report.total_manifest_cards >= 112
    assert report.total_events == 0
    assert report.malformed_lines == 0
    assert report.downgraded_events == 0
    assert report.routed_unique_cards == 0
    assert report.cited_unique_cards == 0
    assert len(report.zero_hit_card_ids) == report.total_manifest_cards
    txt = format_card_usage_text_report(report, window_label="all")
    assert "Al Brooks 112-Card Internal Telemetry Report" in txt
    assert "0 hallucinations" in txt


def test_aggregate_card_usage_metrics_windows_and_resilience(tmp_path: Path) -> None:
    log_path = tmp_path / "pa_card_audit.jsonl"
    now = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
    old_ts = (now - timedelta(days=10)).isoformat()
    recent_ts_1 = (now - timedelta(hours=4)).isoformat()
    recent_ts_2 = (now - timedelta(hours=1)).isoformat()

    lines = [
        # Old event outside 7d window
        json.dumps(
            {
                "ts_utc": old_ts,
                "flow": "stock_chart",
                "routed_card_ids": ["CARD-08-01"],
                "cited_cards": [{"card_id": "CARD-08-01", "source_pages": "p.3-4"}],
                "validator_downgraded": False,
            }
        ),
        # Recent event with legacy `routed_cards` + valid & invalid cited ID + downgrade
        json.dumps(
            {
                "ts_utc": recent_ts_1,
                "flow": "stock_chart",
                "routed_cards": [{"card_id": "CARD-46-01"}, {"card_id": "CARD-46-09"}],
                "cited_cards": [
                    {"card_id": "CARD-46-01", "source_pages": "p.174-176"},
                    {"card_id": "CARD-99-99", "source_pages": "p.999"},
                ],
                "validator_downgraded": True,
            }
        ),
        # Recent text_qa event
        json.dumps(
            {
                "ts_utc": recent_ts_2,
                "flow": "text_qa",
                "routed_card_ids": ["CARD-46-01", "CARD-17-02"],
                "cited_cards": [{"card_id": "CARD-17-02", "source_pages": "p.57"}],
                "validator_downgraded": False,
            }
        ),
        # Malformed JSON line & non-dict JSON line (must be counted safely without crash)
        "{not valid json",
        "[1, 2, 3]",
    ]
    log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    # Full window (`all`)
    rep_all = aggregate_card_usage(log_path, MANIFEST_PATH)
    assert rep_all.total_events == 3
    assert rep_all.malformed_lines == 2
    assert rep_all.downgraded_events == 1
    assert rep_all.events_by_flow == {"stock_chart": 2, "text_qa": 1}
    assert rep_all.routed_unique_cards == 4
    assert rep_all.cited_unique_cards == 3
    assert rep_all.invalid_cited_counts == {"CARD-99-99": 1}
    assert len(rep_all.zero_hit_card_ids) == rep_all.total_manifest_cards - 4

    by_id = {s.card_id: s for s in rep_all.stats}
    assert by_id["CARD-46-01"].routed_count == 2
    assert by_id["CARD-46-01"].cited_count == 1
    assert by_id["CARD-46-01"].downgrade_count == 1
    assert abs(by_id["CARD-46-01"].citation_rate - 0.5) < 1e-6

    # 7d window must exclude the 10-day-old event
    since_7d = parse_window_since("7d", now_utc=now)
    assert since_7d is not None
    rep_7d = aggregate_card_usage(log_path, MANIFEST_PATH, since_utc=since_7d)
    assert rep_7d.total_events == 2
    assert rep_7d.routed_unique_cards == 3
    assert "CARD-08-01" in rep_7d.zero_hit_card_ids

    rendered = format_card_usage_text_report(rep_7d, window_label="7d", top_n=5)
    assert "CARD-46-01" in rendered
    assert "CARD-99-99" in rendered
    assert "Zero-Hit Cold Cards" in rendered
