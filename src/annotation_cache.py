"""V3.1 Three-Stage Independent Cache & Append-Only Annotation Audit Logger (M3).

Implements V3.1 §5.2 caching & audit invariants:
- Independent cache keys for Pass-1 (detective), Layer-3 Verifier, and Pass-2 (verdict),
  covering full version tuples (data_normalization_version, objective_facts_version,
  router_version, prompt_ver, model_ver, model_params_hash, schema_ver, verifier_ver,
  vision_mode, renderer_version).
- Deterministic replay: unchanged closed bar + unchanged versions -> exact cache hit.
- `--fresh` rerun bypasses cache read and preserves historical records without overwriting
  or deleting prior audit entries.
- Append-only `pa_annotation_audit.jsonl` records CLEAR(PASS), CLEAR(REJECT), BORDERLINE,
  UNCERTAIN, INCONCLUSIVE, UNKNOWN_STRUCTURE, PASS1_FALLBACK, and Pass-2 registry violations.
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, Optional

from src.chart_protocol import AnnotationProposalBatch, VerifiedAnnotation

logger = logging.getLogger(__name__)
UTC = timezone.utc

StageName = Literal["pass1", "verifier", "pass2"]

PASS1_PROMPT_VERSION = "pa_pass1_v3.1.0"
PASS2_PROMPT_VERSION = "pa_pass2_v3.1.0"
ROUTER_VERSION = "f04_router_v3.1.0"
RENDERER_VERSION = "renderer_v3.1.0"


def _sha256_canonical(obj: dict[str, Any]) -> str:
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def compute_selected_cards_hash(card_ids: list[str]) -> str:
    return _sha256_canonical({"cards": sorted(card_ids)})[:24]


def compute_model_params_hash(params: Optional[dict[str, Any]] = None) -> str:
    return _sha256_canonical(params or {"temperature": 0.0})[:16]


def compute_pass1_cache_key(
    *,
    symbol: str,
    timeframe: str,
    session_mode: str,
    closed_bar_data_hash: str,
    selected_cards_hash: str,
    objective_facts_version: str,
    data_normalization_version: str,
    router_version: str = ROUTER_VERSION,
    pass1_prompt_version: str = PASS1_PROMPT_VERSION,
    model_version: str = "unknown",
    model_params_hash: Optional[str] = None,
    schema_version: str = "pa_annotation_v1",
) -> str:
    return _sha256_canonical(
        {
            "stage": "pass1",
            "symbol": symbol.upper(),
            "timeframe": timeframe.upper(),
            "session_mode": session_mode,
            "closed_bar_data_hash": closed_bar_data_hash,
            "selected_cards_hash": selected_cards_hash,
            "objective_facts_version": objective_facts_version,
            "data_normalization_version": data_normalization_version,
            "router_version": router_version,
            "pass1_prompt_version": pass1_prompt_version,
            "model_version": model_version,
            "model_params_hash": model_params_hash or compute_model_params_hash(),
            "schema_version": schema_version,
        }
    )


def compute_verifier_cache_key(
    *,
    closed_bar_data_hash: str,
    pass1_batch: AnnotationProposalBatch,
    verifier_rules_version: str,
) -> str:
    pass1_hash = _sha256_canonical(pass1_batch.model_dump(mode="json"))[:24]
    return _sha256_canonical(
        {
            "stage": "verifier",
            "closed_bar_data_hash": closed_bar_data_hash,
            "pass1_payload_hash": pass1_hash,
            "verifier_rules_version": verifier_rules_version,
        }
    )


def compute_pass2_cache_key(
    *,
    symbol: str,
    timeframe: str,
    session_mode: str,
    closed_bar_data_hash: str,
    verified_registry_hash: str,
    selected_cards_hash: str,
    objective_facts_version: str,
    pass2_prompt_version: str = PASS2_PROMPT_VERSION,
    model_version: str = "unknown",
    model_params_hash: Optional[str] = None,
    vision_mode: str = "data_only",
    renderer_version: str = RENDERER_VERSION,
) -> str:
    return _sha256_canonical(
        {
            "stage": "pass2",
            "symbol": symbol.upper(),
            "timeframe": timeframe.upper(),
            "session_mode": session_mode,
            "closed_bar_data_hash": closed_bar_data_hash,
            "verified_registry_hash": verified_registry_hash,
            "selected_cards_hash": selected_cards_hash,
            "objective_facts_version": objective_facts_version,
            "pass2_prompt_version": pass2_prompt_version,
            "model_version": model_version,
            "model_params_hash": model_params_hash or compute_model_params_hash(),
            "vision_mode": vision_mode,
            "renderer_version": renderer_version,
        }
    )


class AnnotationStageCache:
    """Three-stage independent cache preserving `--fresh` rerun history without overwriting archives."""

    def __init__(self, cache_path: Optional[Path] = None, max_entries_per_stage: int = 256):
        self._cache_path = cache_path
        self._max_entries = max(16, int(max_entries_per_stage))
        self._store: dict[str, dict[str, Any]] = {"pass1": {}, "verifier": {}, "pass2": {}}
        self._history: list[dict[str, Any]] = []
        if self._cache_path is not None and self._cache_path.exists():
            self._load()

    def _load(self) -> None:
        if self._cache_path is None:
            return
        try:
            raw = json.loads(self._cache_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for stage in ("pass1", "verifier", "pass2"):
                    if isinstance(raw.get(stage), dict):
                        self._store[stage] = raw[stage]
                if isinstance(raw.get("history"), list):
                    self._history = raw["history"][-500:]
        except Exception as exc:
            logger.debug("Ignoring corrupt V3 stage cache load: %s", exc)

    def _save(self) -> None:
        if self._cache_path is None:
            return
        try:
            self._cache_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._cache_path.with_suffix(".tmp")
            payload = {
                "pass1": self._store["pass1"],
                "verifier": self._store["verifier"],
                "pass2": self._store["pass2"],
                "history": self._history[-500:],
            }
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self._cache_path)
        except OSError as exc:
            logger.debug("Ignoring V3 stage cache persist error: %s", exc)

    def get(self, stage: StageName, key: str, *, fresh: bool = False) -> Optional[dict[str, Any]]:
        if fresh:
            return None
        entry = self._store[stage].get(key)
        if not isinstance(entry, dict):
            return None
        return entry.get("payload")

    def put(
        self,
        stage: StageName,
        key: str,
        payload: dict[str, Any],
        *,
        fresh_rerun: bool = False,
    ) -> None:
        ts = datetime.now(UTC).isoformat()
        bucket = self._store[stage]
        if fresh_rerun and key in bucket:
            # Preserve prior record in history archive before updating active slot
            self._history.append(
                {
                    "archived_at_utc": ts,
                    "stage": stage,
                    "key": key,
                    "previous": bucket[key],
                }
            )
        bucket[key] = {"stored_at_utc": ts, "fresh_rerun": fresh_rerun, "payload": payload}
        # Trim oldest entries if over max size
        if len(bucket) > self._max_entries:
            oldest = sorted(bucket.items(), key=lambda kv: str(kv[1].get("stored_at_utc", "")))
            for k_drop, _ in oldest[: len(bucket) - self._max_entries]:
                bucket.pop(k_drop, None)
        self._save()

    def history_count(self) -> int:
        return len(self._history)


def _classify_audit_outcome(ann: VerifiedAnnotation) -> str:
    if ann.type == "unknown_structure":
        return "UNKNOWN_STRUCTURE"
    if ann.grade == "BORDERLINE":
        return "BORDERLINE"
    if ann.grade == "UNCERTAIN":
        return "UNCERTAIN"
    if ann.status == "INCONCLUSIVE":
        return "INCONCLUSIVE"
    if ann.status == "PASS" and ann.drawable:
        return "CLEAR_PASS"
    if ann.status == "PASS" and not ann.drawable:
        return "CLEAR_PASS_SUPPRESSED"
    return "CLEAR_REJECT"


class AnnotationAuditLogger:
    """Append-only JSONL telemetry logger for M3/M4 Precision/Recall/FP evaluation."""

    def __init__(self, log_path: Optional[Path] = None):
        self.log_path = log_path
        self.records: list[dict[str, Any]] = []

    def log_run(
        self,
        *,
        run_id: str,
        symbol: str,
        timeframe: str,
        session_mode: str,
        closed_bar_data_hash: str,
        verifier_rules_version: str,
        vision_mode: str,
        pass1_cache_hit: bool,
        pass1_fallback_error: Optional[str] = None,
        fresh_rerun: bool = False,
        raw_proposals: Optional[AnnotationProposalBatch] = None,
        verified_results: Optional[list[VerifiedAnnotation]] = None,
        selected_cards: Optional[list[str]] = None,
        omitted_cards: Optional[list[str]] = None,
        coverage_status: str = "UNKNOWN",
        registry_violations: Optional[list[str]] = None,
        direction_conflicts: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        results = verified_results or []
        outcome_counts: dict[str, int] = {}
        item_logs: list[dict[str, Any]] = []
        for ann in results:
            cat = _classify_audit_outcome(ann)
            outcome_counts[cat] = outcome_counts.get(cat, 0) + 1
            item_logs.append(
                {
                    "annotation_id": ann.annotation_id,
                    "type": ann.type,
                    "sub_classification": ann.sub_classification,
                    "grade": ann.grade,
                    "status": ann.status,
                    "drawable": ann.drawable,
                    "audit_category": cat,
                    "reason_codes": [rc.value for rc in ann.reason_codes],
                    "anchors": [a.model_dump(mode="json") for a in ann.anchors],
                    "evidence": list(ann.evidence),
                    "counter_evidence": list(ann.counter_evidence),
                }
            )

        if pass1_fallback_error:
            outcome_counts["PASS1_FALLBACK"] = outcome_counts.get("PASS1_FALLBACK", 0) + 1

        record: dict[str, Any] = {
            "ts_utc": datetime.now(UTC).isoformat(),
            "run_id": run_id,
            "symbol": symbol,
            "timeframe": timeframe,
            "session_mode": session_mode,
            "closed_bar_data_hash": closed_bar_data_hash,
            "verifier_rules_version": verifier_rules_version,
            "pass2_vision_mode": vision_mode,
            "pass1_cache_hit": pass1_cache_hit,
            "pass1_fallback_error": pass1_fallback_error,
            "fresh_rerun": fresh_rerun,
            "selected_cards": list(selected_cards or []),
            "omitted_cards": list(omitted_cards or []),
            "coverage_status": coverage_status,
            "outcome_counts": outcome_counts,
            "raw_proposals": raw_proposals.model_dump(mode="json") if raw_proposals is not None else None,
            "verified_items": item_logs,
            "registry_violations": list(registry_violations or []),
            "direction_conflicts": list(direction_conflicts or []),
        }
        self.records.append(record)
        if self.log_path is not None:
            try:
                self.log_path.parent.mkdir(parents=True, exist_ok=True)
                with self.log_path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            except OSError as exc:
                logger.debug("Ignoring PA annotation audit JSONL write error: %s", exc)
        return record
