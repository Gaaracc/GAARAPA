#!/usr/bin/env python3
"""Internal CLI report for Al Brooks 112-card routing & citation coverage.

Usage:
    uv run python scripts/card_usage_report.py
    uv run python scripts/card_usage_report.py --window 7d
    uv run python scripts/card_usage_report.py --audit-log data/logs/pa_card_audit.jsonl --top 30
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.knowledge.telemetry import (
    aggregate_card_usage,
    format_card_usage_text_report,
    parse_window_since,
)


def main() -> int:
    parser = argparse.ArgumentParser(description="Internal 112-card usage telemetry report")
    parser.add_argument(
        "--audit-log",
        type=Path,
        default=PROJECT_ROOT / "data" / "logs" / "pa_card_audit.jsonl",
        help="Path to pa_card_audit.jsonl",
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        default=PROJECT_ROOT / "knowledge" / "manifest.yaml",
        help="Path to knowledge/manifest.yaml",
    )
    parser.add_argument(
        "--window",
        type=str,
        default="all",
        help="Time window: 24h, 7d, 30d, or all",
    )
    parser.add_argument("--top", type=int, default=20, help="Number of top cards to display")
    args = parser.parse_args()

    since_utc = parse_window_since(args.window)
    report = aggregate_card_usage(args.audit_log, args.manifest, since_utc=since_utc)
    print(format_card_usage_text_report(report, window_label=args.window, top_n=args.top))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
