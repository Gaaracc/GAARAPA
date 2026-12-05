"""F05: Pure-PA Clean-Room Evidence Verification Loop (max 2 attempts + circuit breaker + SHA256 freeze)."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from src.core.event_bus import EventBus
from src.core.events import PASetupFrozenEvent
from src.knowledge.models import KnowledgeBundle
from src.llm_vision import VisionPAAnalyst
from src.schemas import (
    BPAStructureSnapshot,
    FrozenPurePASetup,
    PipelineResult,
    PurePASetup,
    PurePASetupV22,
    ValidationResult,
    compute_frozen_pa_sha256,
)
from src.validator import AlBrooksHardValidator, format_expected_vs_saw

UTC = timezone.utc

# DD-F05 F05-P01: Context Firewall Blacklist (zero Telegram/macro text allowed in Node B)
CLEAN_ROOM_BLACKLIST = (
    "macrostateboard",
    "dominant_narrative",
    "tg_raw_messages",
    "macro_events",
    "upcoming_risk_windows",
    "untrusted_telegram_data",
    "telegram_channel",
)


class ContextContaminationError(RuntimeError):
    """ERR-F05-001: Raised immediately if macro/Telegram data leaks into Node-B clean room."""

    error_code = "ERR-F05-001"

    def __init__(self, message: str):
        super().__init__(f"[{self.error_code}] {message}")


def assert_clean_room_payload(payload: Any, path: str = "root") -> None:
    """F05-P01: Recursively assert zero macro/Telegram contamination inside Node-B inputs."""
    if isinstance(payload, dict):
        for k, v in payload.items():
            k_low = str(k).lower()
            for banned in CLEAN_ROOM_BLACKLIST:
                if banned in k_low:
                    raise ContextContaminationError(
                        f"Forbidden key '{k}' (matched '{banned}') at {path}"
                    )
            assert_clean_room_payload(v, f"{path}.{k}")
    elif isinstance(payload, (list, tuple, set)):
        for idx, item in enumerate(payload):
            assert_clean_room_payload(item, f"{path}[{idx}]")
    elif isinstance(payload, str):
        low = payload.lower()
        for banned in CLEAN_ROOM_BLACKLIST:
            if banned in low:
                raise ContextContaminationError(
                    f"Forbidden macro/TG token '{banned}' detected in string at {path}"
                )


class PurePAPipeline:
    """Runs Layer 2 (Vision Analyst) + Layer 3 (Deterministic Validator) in a bounded clean-room loop."""

    def __init__(
        self,
        analyst: VisionPAAnalyst,
        validator: AlBrooksHardValidator,
        rules_text: str,
        max_attempts: int = 2,
        event_bus: Optional[EventBus] = None,
    ):
        self.analyst = analyst
        self.validator = validator
        self.rules_text = rules_text
        self.max_attempts = max(1, max_attempts)
        self.event_bus = event_bus

    def run(
        self,
        case_id: str,
        snapshot: BPAStructureSnapshot,
        chart_paths: dict[str, Path],
        knowledge_bundle: Optional[KnowledgeBundle] = None,
        strict_v22_citations: bool = False,
        extra_context: Optional[dict[str, Any]] = None,
    ) -> PipelineResult:
        # F05-P01: Mandatory Clean-Room Context Firewall before touching Layer 2
        compact_snap = snapshot.to_compact_prompt_dict()
        assert_clean_room_payload(compact_snap, path="snapshot")
        assert_clean_room_payload(self.rules_text, path="rules_text")
        if extra_context is not None:
            assert_clean_room_payload(extra_context, path="extra_context")

        # Assemble image order (supports both POC-1 3-scale & V2.2 4-scale charts + <=2 visual cases)
        preferred_keys = ("1w_macro", "1d_ctx", "1d_micro", "1h_drill", "macro", "context", "micro")
        vision_images = [
            chart_paths[k]
            for k in preferred_keys
            if k in chart_paths and chart_paths[k].exists()
        ]
        if knowledge_bundle is not None:
            for vc in knowledge_bundle.visual_cases[:2]:
                p = Path(vc.png_path)
                if p.exists():
                    vision_images.append(p)
        chart_path_strs = {k: str(v) for k, v in chart_paths.items()}

        # Build effective rules text (constitution + routed atomic cards if bundle provided)
        effective_rules = self.rules_text
        if knowledge_bundle is not None and knowledge_bundle.selected_cards:
            card_blocks = [
                f"\n\n=== ROUTED CARD {c.card_id} ({c.role}, {c.source_pages}) ===\n{c.full_markdown}"
                for c in knowledge_bundle.selected_cards
            ]
            effective_rules = self.rules_text + "".join(card_blocks)

        dead_ends: list[str] = []
        seen_signatures: set[tuple[str, ...]] = set()
        repair_feedback: str | None = None
        usages = []
        val_history: list[ValidationResult] = []
        last_setup: PurePASetup | None = None
        last_val: ValidationResult | None = None

        for attempt in range(1, self.max_attempts + 1):
            setup, usage = self.analyst.analyze(
                rules_text=effective_rules,
                snapshot=snapshot,
                image_paths=vision_images,
                repair_feedback=repair_feedback,
                dead_ends=dead_ends if dead_ends else None,
            )
            usages.append(usage)
            last_setup = setup

            # F05-P04: Honest NO_TRADE exits cleanly on first pass without retry
            if not setup.has_valid_setup:
                val = self.validator.validate(
                    setup,
                    snapshot,
                    knowledge_bundle=knowledge_bundle,
                    strict_v22_citations=strict_v22_citations,
                )
                val_history.append(val)
                return PipelineResult(
                    case_id=case_id,
                    decision="NO_TRADE",
                    attempts=attempt,
                    final_setup=setup,
                    validation=val,
                    validation_history=val_history,
                    usages=usages,
                    chart_paths=chart_path_strs,
                )

            # F05-P05: Deterministic Layer-3 Check (all 20 hard rules)
            val = self.validator.validate(
                setup,
                snapshot,
                knowledge_bundle=knowledge_bundle,
                strict_v22_citations=strict_v22_citations,
            )
            val_history.append(val)
            last_val = val

            if val.passed:
                # F05-P06: Deep freeze + SHA256 tamper-proof signature + EV-007
                frozen_legacy = setup.model_copy(deep=True)
                v22_setup = PurePASetupV22.from_pure_pa_setup(frozen_legacy)
                sha = compute_frozen_pa_sha256(snapshot.symbol, v22_setup)
                frozen_bundle = FrozenPurePASetup(
                    run_id=case_id,
                    symbol=snapshot.symbol,
                    setup=v22_setup,
                    computed_net_rr=val.computed_net_rr or 0.0,
                    immutable_payload_sha256=sha,
                )
                if self.event_bus is not None:
                    self.event_bus.publish(
                        PASetupFrozenEvent(
                            occurred_at_utc=datetime.now(UTC),
                            run_id=case_id,
                            symbol=snapshot.symbol,
                            frozen_setup_json=v22_setup.model_dump(),
                            frozen_pa_sha256=sha,
                            computed_net_rr=val.computed_net_rr or 0.0,
                            card_citations=[
                                {"card_id": c.card_id, "source_pages": c.source_pages}
                                for c in v22_setup.cited_cards
                            ],
                            chart_paths=chart_path_strs,
                        )
                    )
                return PipelineResult(
                    case_id=case_id,
                    decision="TRADE_PLAN",
                    attempts=attempt,
                    final_setup=frozen_legacy,
                    frozen_setup=frozen_bundle,
                    validation=val,
                    validation_history=val_history,
                    usages=usages,
                    chart_paths=chart_path_strs,
                )

            # F05-P07 / F05-P08: Same-error-twice circuit breaker
            sig = tuple(sorted(f"{i.rule_id}:{i.location}" for i in val.issues))
            if sig in seen_signatures:
                return PipelineResult(
                    case_id=case_id,
                    decision="NO_TRADE",
                    attempts=attempt,
                    circuit_broken=True,
                    circuit_break_reason="SAME_VALIDATION_ERROR_TWICE",
                    final_setup=setup,
                    validation=val,
                    validation_history=val_history,
                    usages=usages,
                    chart_paths=chart_path_strs,
                )
            seen_signatures.add(sig)

            dead_ends.append(
                f"attempt {attempt}: dir={setup.direction}, entry={setup.entry_price}, "
                f"sl={setup.stop_loss}, tp1={setup.take_profit_1} -> failed {list(sig)}"
            )
            repair_feedback = format_expected_vs_saw(val.issues)

        # Retry budget exhausted -> fail closed to NO_TRADE
        return PipelineResult(
            case_id=case_id,
            decision="NO_TRADE",
            attempts=self.max_attempts,
            circuit_broken=True,
            circuit_break_reason="MAX_ATTEMPTS_EXHAUSTED",
            final_setup=last_setup,
            validation=last_val,
            validation_history=val_history,
            usages=usages,
            chart_paths=chart_path_strs,
        )
