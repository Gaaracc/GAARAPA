"""F01-P10..P14: Risk Window Scheduler, US Equity MacroStateBoard Synthesizer & Pipeline Orchestrator.

Handles:
- F01-P10: Persist extracted event to TBL-03 (`expires_at_utc = published_at_utc + ttl_hours`).
- F01-P11: Compute `[T - 30m, T + 15m]` upcoming risk windows into TBL-05.
- F01-P12: Incrementally synthesize `MacroStateBoard` (`<= 280 chars`, `<= 5 drivers`) -> TBL-04 + `EV-002`.
- F01-P13: Broadcast `EV-003 (HighImpactMacroEvent)` for impact >= 4 US equity / watchlist shocks.
- F01-P14: Every-10-min 0-Token TTL decay job resetting to `NEUTRAL` when active events drop to 0.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Optional

from src.core.clock import Clock, SystemClock
from src.core.event_bus import EventBus
from src.core.events import (
    HighImpactMacroEvent,
    MacroStateUpdatedEvent,
    RawTelegramMessageEvent,
    SystemHealthAlertEvent,
)
from src.macro.extractor import (
    DeterministicRuleMacroExtractor,
    MacroExtractor,
    PromptInjectionDetectedError,
    detect_prompt_injection,
    smart_summarize_sentence,
)
from src.macro.models import (
    BoardNetBias,
    ExtractedMacroEvent,
    MacroStateBoard,
    PrefilterDecision,
    StoredMacroEvent,
    UpcomingRiskWindow,
)
from src.macro.prefilter import TelegramPrefilter
from src.macro.store import MacroRepository

logger = logging.getLogger(__name__)
UTC = timezone.utc

DEFAULT_NEUTRAL_NARRATIVE = "当前无未过期高权重美股宏观事件，市场以纯技术结构主导。"


def synthesize_us_equity_board_deterministic(
    active_events: list[StoredMacroEvent],
    active_windows: list[UpcomingRiskWindow],
    now_utc: datetime,
    prev_board: Optional[MacroStateBoard] = None,
) -> MacroStateBoard:
    """0-Token deterministic incremental synthesizer for `MacroStateBoard` (DD-F01 F01-P12)."""
    high_weight_events = [e for e in active_events if e.impact_score >= 3]
    imminent_windows = [
        w
        for w in active_windows
        if w.end_utc >= now_utc and w.start_utc <= now_utc + timedelta(hours=2)
    ]

    if not high_weight_events:
        net_bias: BoardNetBias = "EVENT_PENDING" if imminent_windows else "NEUTRAL"
        narrative = (
            f"临近重大美股宏观风险窗（{imminent_windows[0].event_name}），市场观望情绪升温。"
            if imminent_windows
            else DEFAULT_NEUTRAL_NARRATIVE
        )
        return MacroStateBoard(
            board_scope="us_equity",
            snapshot_version=(prev_board.snapshot_version + 1) if prev_board else 1,
            net_bias=net_bias,
            dominant_narrative=smart_summarize_sentence(narrative, 275),
            key_drivers=[],
            sector_bias={},
            active_event_ids=[],
            active_risk_windows=active_windows,
            last_high_impact_at=prev_board.last_high_impact_at if prev_board else None,
            updated_at_utc=now_utc,
        )

    bull_score = 0.0
    bear_score = 0.0
    sector_scores: dict[str, float] = {}
    last_hi_at: Optional[datetime] = prev_board.last_high_impact_at if prev_board else None

    for ev in high_weight_events:
        weight = float(ev.impact_score) * float(ev.weighted_confidence)
        d = ev.direction_by_asset.get("us_equity", "NEUTRAL")
        if d == "BULLISH":
            bull_score += weight
        elif d == "BEARISH":
            bear_score += weight
        elif d == "MIXED":
            bull_score += weight * 0.4
            bear_score += weight * 0.4

        for sec in ev.sectors:
            delta = 0.0
            if d == "BULLISH":
                delta = weight
            elif d == "BEARISH":
                delta = -weight
            sector_scores[sec] = sector_scores.get(sec, 0.0) + delta

        if ev.impact_score >= 4:
            if last_hi_at is None or ev.created_at_utc > last_hi_at:
                last_hi_at = ev.created_at_utc

    if imminent_windows and max(bull_score, bear_score) < 6.0:
        net_bias = "EVENT_PENDING"
    elif bear_score >= bull_score * 1.4 and bear_score > 0:
        net_bias = "RISK_OFF"
    elif bull_score >= bear_score * 1.4 and bull_score > 0:
        net_bias = "RISK_ON"
    elif bull_score > 0 and bear_score > 0:
        net_bias = "MIXED"
    else:
        net_bias = "NEUTRAL"

    sector_bias: dict[str, str] = {}
    for sec, sc in sector_scores.items():
        if sc > 0.5:
            sector_bias[sec] = "BULLISH"
        elif sc < -0.5:
            sector_bias[sec] = "BEARISH"
        else:
            sector_bias[sec] = "NEUTRAL"

    top5 = high_weight_events[:5]
    key_drivers = [
        {
            "event_id": ev.id,
            "impact_score": ev.impact_score,
            "direction": ev.direction_by_asset.get("us_equity", "NEUTRAL"),
            "corroboration_count": ev.corroboration_count,
            "summary_zh": ev.concise_summary_zh[:150],
            "impact_logic_zh": str(ev.ext_meta.get("impact_logic_zh") or "")[:240],
            "published_at_utc": ev.ext_meta.get("published_at_utc") or ev.created_at_utc.isoformat(),
            "channel_alias": str(ev.ext_meta.get("channel_alias") or ""),
            "symbols": list(ev.symbols[:5]),
            "expires_at_utc": ev.expires_at_utc.isoformat(),
        }
        for ev in top5
    ]

    bias_label = {
        "RISK_ON": "偏多(RISK_ON)",
        "RISK_OFF": "偏空避险(RISK_OFF)",
        "MIXED": "多空交织(MIXED)",
        "EVENT_PENDING": "重磅数据前观望(EVENT_PENDING)",
        "NEUTRAL": "中性(NEUTRAL)",
    }[net_bias]
    top_snippets = " ".join(
        f"({idx}) {smart_summarize_sentence(ev.concise_summary_zh, 95)}"
        for idx, ev in enumerate(top5[:2], 1)
    )
    narrative = f"美股宏观{bias_label}：{top_snippets}"
    if imminent_windows:
        narrative += f"｜待公布风险窗：{imminent_windows[0].event_name}"

    return MacroStateBoard(
        board_scope="us_equity",
        snapshot_version=(prev_board.snapshot_version + 1) if prev_board else 1,
        net_bias=net_bias,
        dominant_narrative=smart_summarize_sentence(narrative, 275),
        key_drivers=key_drivers,
        sector_bias=sector_bias,
        active_event_ids=[ev.id for ev in high_weight_events if ev.id is not None],
        active_risk_windows=active_windows,
        last_high_impact_at=last_hi_at,
        analysis_meta={
            "mode": "deterministic_rule",
            "total_active_events": len(high_weight_events),
            "prev_version": prev_board.snapshot_version if prev_board else None,
        },
        updated_at_utc=now_utc,
    )


class MacroStateBoardService:
    """Manages F01-P10..P14: event persistence, risk windows, MacroStateBoard, EV-003 & TTL decay."""

    def __init__(
        self,
        repo: MacroRepository,
        event_bus: EventBus,
        clock: Optional[Clock] = None,
        watchlist_symbols: Optional[set[str]] = None,
        board_synthesizer: Optional[
            Callable[
                [list[StoredMacroEvent], list[UpcomingRiskWindow], datetime, Optional[MacroStateBoard]],
                Awaitable[MacroStateBoard],
            ]
        ] = None,
        window_before_minutes: int = 30,
        window_after_minutes: int = 15,
    ):
        self._repo = repo
        self._event_bus = event_bus
        self._clock = clock or SystemClock()
        self._watchlist_symbols = {s.upper() for s in (watchlist_symbols or set())}
        self._board_synthesizer = board_synthesizer
        self._win_before = window_before_minutes
        self._win_after = window_after_minutes
        self._consecutive_synth_errors = 0
        self._dirty_for_synthesis = False

    @property
    def has_pending_synthesis(self) -> bool:
        return self._dirty_for_synthesis

    def mark_dirty(self) -> None:
        self._dirty_for_synthesis = True

    def _is_us_equity_or_watchlist(self, ev: StoredMacroEvent) -> bool:
        if "us_equity" in ev.asset_classes:
            return True
        if self._watchlist_symbols and any(s in self._watchlist_symbols for s in ev.symbols):
            return True
        return bool(ev.symbols)

    def _broadcast_high_impact(self, ev: StoredMacroEvent) -> Optional[HighImpactMacroEvent]:
        """F01-P13: Broadcast EV-003 when impact_score >= 4 and relevant to US equities."""
        if not ev.is_market_relevant or ev.impact_score < 4:
            return None
        if not self._is_us_equity_or_watchlist(ev):
            return None
        if ev.id is None:
            return None

        score_lit = 5 if ev.impact_score >= 5 else 4
        hi_event = HighImpactMacroEvent(
            occurred_at_utc=self._clock.now_utc(),
            macro_event_id=ev.id,
            impact_score=score_lit,  # type: ignore[arg-type]
            affected_symbols=list(ev.symbols),
            affected_sectors=list(ev.sectors),
            direction_by_asset=dict(ev.direction_by_asset),
            summary_zh=ev.concise_summary_zh,
        )
        self._event_bus.publish(hi_event)
        return hi_event

    async def _maybe_register_risk_window(
        self,
        extracted: ExtractedMacroEvent,
        event_id: int,
    ) -> Optional[UpcomingRiskWindow]:
        """F01-P11: Compute and upsert `[T - 30m, T + 15m]` risk window into TBL-05."""
        if (
            not extracted.is_scheduled_warning
            or extracted.scheduled_time_utc is None
            or extracted.impact_score < 4
            or "us_equity" not in extracted.asset_classes
        ):
            return None

        sched = extracted.scheduled_time_utc
        if sched.tzinfo is None:
            sched = sched.replace(tzinfo=UTC)
        else:
            sched = sched.astimezone(UTC)

        start_utc = sched - timedelta(minutes=self._win_before)
        end_utc = sched + timedelta(minutes=self._win_after)
        severity = "EXTREME" if extracted.impact_score == 5 else "HIGH"
        window = UpcomingRiskWindow(
            macro_event_id=event_id,
            event_name=extracted.concise_summary_zh[:120],
            start_utc=start_utc,
            end_utc=end_utc,
            affected_assets=list(extracted.asset_classes),
            severity=severity,  # type: ignore[arg-type]
            source="TELEGRAM",
            created_at_utc=self._clock.now_utc(),
        )
        wid = await self._repo.upsert_risk_window(window, self._clock.now_utc())
        return window.model_copy(update={"id": wid})

    async def refresh_state_board(
        self,
        force: bool = False,
        trigger_event: Optional[StoredMacroEvent] = None,
    ) -> Optional[MacroStateBoard]:
        """F01-P12: Incrementally synthesize and persist `MacroStateBoard` to TBL-04 + EV-002."""
        now_utc = self._clock.now_utc()
        prev_board = await self._repo.get_latest_state_board("us_equity")

        should_update = force
        if trigger_event is not None:
            if (
                trigger_event.is_market_relevant
                and trigger_event.impact_score >= 3
                and self._is_us_equity_or_watchlist(trigger_event)
            ):
                should_update = True
        if prev_board is None:
            should_update = True
        elif (now_utc - prev_board.updated_at_utc) > timedelta(minutes=120):
            should_update = True

        if not should_update:
            return prev_board

        active_events = await self._repo.list_active_macro_events(
            now_utc=now_utc, board_scope="us_equity", min_impact=3, limit=80
        )
        active_windows = await self._repo.list_upcoming_risk_windows(
            now_utc=now_utc, horizon_hours=24, board_scope="us_equity"
        )

        try:
            if not active_events or self._board_synthesizer is None:
                candidate = synthesize_us_equity_board_deterministic(
                    active_events=active_events,
                    active_windows=active_windows,
                    now_utc=now_utc,
                    prev_board=prev_board,
                )
            else:
                candidate = await self._board_synthesizer(
                    active_events, active_windows, now_utc, prev_board
                )
            # Enforce DD-F01 §2.2 invariants strictly before persisting
            if len(candidate.dominant_narrative) > 280 or len(candidate.key_drivers) > 5:
                raise ValueError("Synthesized MacroStateBoard violated narrative/driver length bounds")
            self._consecutive_synth_errors = 0
        except Exception as exc:
            self._consecutive_synth_errors += 1
            logger.error(
                "MacroStateBoard synthesis failed (keeping previous snapshot): %s",
                exc,
                extra={"service": "f01_state_board", "err_code": "ERR-F01-007"},
            )
            if self._consecutive_synth_errors >= 3:
                self._event_bus.publish(
                    SystemHealthAlertEvent(
                        occurred_at_utc=now_utc,
                        alert_code="ERR-F01-007",
                        service_name="f01_state_board",
                        severity="WARN",
                        detail_zh=f"美股宏观状态板合成连续校验失败 {self._consecutive_synth_errors} 次，已保留旧快照继续服务。",
                    )
                )
            return prev_board

        saved = await self._repo.save_state_board(candidate)
        self._dirty_for_synthesis = False
        self._event_bus.publish(
            MacroStateUpdatedEvent(
                occurred_at_utc=now_utc,
                board_scope=saved.board_scope,
                snapshot_version=saved.snapshot_version,
                net_bias=saved.net_bias,
                dominant_narrative=saved.dominant_narrative,
            )
        )
        return saved

    async def ingest_extracted_event(
        self,
        raw_msg_id: int,
        extracted: ExtractedMacroEvent,
        published_at_utc: datetime,
        channel_weight: float,
        *,
        channel_alias: str = "",
        defer_board_refresh: bool = False,
    ) -> tuple[StoredMacroEvent, Optional[UpcomingRiskWindow], Optional[MacroStateBoard]]:
        """Execute F01-P10..P13 for a freshly extracted event."""
        now_utc = self._clock.now_utc()
        pub = published_at_utc.replace(tzinfo=UTC) if published_at_utc.tzinfo is None else published_at_utc.astimezone(UTC)
        expires_at = pub + timedelta(hours=extracted.ttl_hours)

        ext_meta: dict[str, Any] = {
            "published_at_utc": pub.isoformat(),
            "channel_alias": channel_alias,
            "impact_logic_zh": getattr(extracted, "impact_logic_zh", "") or "",
            "extractor_model": getattr(extracted, "extractor_model", "deterministic_rule") or "deterministic_rule",
        }
        stored = StoredMacroEvent(
            first_raw_msg_id=raw_msg_id,
            is_market_relevant=extracted.is_market_relevant,
            asset_classes=list(extracted.asset_classes),
            symbols=list(extracted.symbols),
            sectors=list(extracted.sectors),
            event_type=extracted.event_type,
            direction_by_asset=dict(extracted.direction_by_asset),
            impact_score=extracted.impact_score,
            corroboration_count=1,
            weighted_confidence=min(5.0, float(channel_weight)),
            concise_summary_zh=extracted.concise_summary_zh[:160],
            expires_at_utc=expires_at,
            is_expired=False,
            ext_meta=ext_meta,
            created_at_utc=now_utc,
        )
        event_id = await self._repo.insert_macro_event(stored)
        stored = stored.model_copy(update={"id": event_id})

        risk_window = await self._maybe_register_risk_window(extracted, event_id)
        needs_refresh = (
            risk_window is not None
            or (
                stored.is_market_relevant
                and stored.impact_score >= 3
                and self._is_us_equity_or_watchlist(stored)
            )
        )
        if defer_board_refresh:
            if needs_refresh:
                self._dirty_for_synthesis = True
            board = await self._repo.get_latest_state_board("us_equity")
        else:
            board = await self.refresh_state_board(
                force=(risk_window is not None),
                trigger_event=stored,
            )
        self._broadcast_high_impact(stored)
        return stored, risk_window, board

    async def handle_elevated_event(self, event_id: int) -> Optional[HighImpactMacroEvent]:
        """Broadcast EV-003 and refresh board when cross-channel corroboration lifts impact 3 -> 4."""
        ev = await self._repo.get_macro_event(event_id)
        if ev is None:
            return None
        await self.refresh_state_board(force=True, trigger_event=ev)
        return self._broadcast_high_impact(ev)

    async def run_ttl_decay_cycle(self) -> tuple[int, Optional[MacroStateBoard]]:
        """F01-P14: Every-10-min 0-Token TTL decay job."""
        now_utc = self._clock.now_utc()
        expired_count = await self._repo.expire_outdated_macro_events(now_utc)
        if expired_count > 0:
            board = await self.refresh_state_board(force=True)
            return expired_count, board
        return 0, await self._repo.get_latest_state_board("us_equity")


class MacroPipelineService:
    """End-to-end F01 pipeline tying Prefilter -> Injection Guard -> Extractor -> StateBoard."""

    def __init__(
        self,
        prefilter: TelegramPrefilter,
        state_board_service: MacroStateBoardService,
        repo: MacroRepository,
        extractor: Optional[MacroExtractor] = None,
        defer_board_refresh: bool = False,
    ):
        self._prefilter = prefilter
        self._state_board = state_board_service
        self._repo = repo
        self._extractor = extractor or DeterministicRuleMacroExtractor()
        self._defer_board_refresh = defer_board_refresh

    async def process_raw_event(
        self, event: RawTelegramMessageEvent
    ) -> dict[str, Any]:
        """Process one incoming `EV-001` message end-to-end through `BF-01`."""
        # Pre-check prompt injection before Stage 2 window insertion so attacks never pollute dedup cache
        if detect_prompt_injection(event.text):
            decision = await self._prefilter.record_injection_drop(event)
            logger.warning(
                "Blocked suspected prompt injection from %s msg_id=%s",
                event.channel_id,
                event.message_id,
                extra={"service": "f01_pipeline", "err_code": "ERR-F01-006"},
            )
            return {
                "status": "DROPPED_INJECTION",
                "prefilter": decision,
                "macro_event": None,
                "risk_window": None,
                "board": None,
            }

        decision: PrefilterDecision = await self._prefilter.process(event)

        if decision.filter_status != "PASSED":
            # If duplicate merge elevated an event from impact 3 -> 4, broadcast EV-003
            if decision.elevated_event_id is not None:
                await self._state_board.handle_elevated_event(decision.elevated_event_id)
            return {
                "status": decision.filter_status,
                "prefilter": decision,
                "macro_event": None,
                "risk_window": None,
                "board": None,
            }

        assert decision.raw_record_id is not None
        try:
            extracted = await self._extractor.extract(
                normalized_text=decision.normalized_text,
                channel_alias=event.channel_alias,
                published_at_utc=event.published_at_utc,
                asset_hints=event.channel_asset_hints,
            )
        except PromptInjectionDetectedError:
            await self._repo.update_raw_message_status(
                decision.raw_record_id, "DROPPED_INJECTION"
            )
            return {
                "status": "DROPPED_INJECTION",
                "prefilter": decision.model_copy(update={"filter_status": "DROPPED_INJECTION"}),
                "macro_event": None,
                "risk_window": None,
                "board": None,
            }

        if extracted.injection_suspected:
            await self._repo.update_raw_message_status(
                decision.raw_record_id, "DROPPED_INJECTION"
            )
            logger.warning(
                "Extractor flagged injection_suspected from %s msg_id=%s",
                event.channel_id,
                event.message_id,
                extra={"service": "f01_pipeline", "err_code": "ERR-F01-006"},
            )
            return {
                "status": "DROPPED_INJECTION",
                "prefilter": decision.model_copy(update={"filter_status": "DROPPED_INJECTION"}),
                "macro_event": None,
                "risk_window": None,
                "board": None,
            }

        stored_event, risk_window, board = await self._state_board.ingest_extracted_event(
            raw_msg_id=decision.raw_record_id,
            extracted=extracted,
            published_at_utc=event.published_at_utc,
            channel_weight=event.channel_weight,
            channel_alias=event.channel_alias,
            defer_board_refresh=self._defer_board_refresh,
        )
        if stored_event.id is not None:
            self._prefilter.bind_event_id(decision.raw_record_id, stored_event.id)

        return {
            "status": "EXTRACTED_RELEVANT" if stored_event.is_market_relevant else "EXTRACTED_IRRELEVANT",
            "prefilter": decision,
            "macro_event": stored_event,
            "risk_window": risk_window,
            "board": board,
        }

    async def process_raw_events_batch(
        self,
        events: list[RawTelegramMessageEvent],
        batch_size: int = 10,
    ) -> list[dict[str, Any]]:
        """Process a batch of `EV-001` messages using 0-Token prefilter + Batch LLM Triage (1 call per <=10 msgs)."""
        if not events:
            return []
        if len(events) == 1 or not hasattr(self._extractor, "extract_batch"):
            return [await self.process_raw_event(ev) for ev in events]

        results: list[Optional[dict[str, Any]]] = [None] * len(events)
        passed_items: list[tuple[int, RawTelegramMessageEvent, PrefilterDecision]] = []

        # Stage 1: 0-Token injection guard + ad/short-text/dedup/rate-limit prefilter
        for idx, event in enumerate(events):
            if detect_prompt_injection(event.text):
                decision = await self._prefilter.record_injection_drop(event)
                logger.warning(
                    "Blocked suspected prompt injection from %s msg_id=%s",
                    event.channel_id,
                    event.message_id,
                    extra={"service": "f01_pipeline", "err_code": "ERR-F01-006"},
                )
                results[idx] = {
                    "status": "DROPPED_INJECTION",
                    "prefilter": decision,
                    "macro_event": None,
                    "risk_window": None,
                    "board": None,
                }
                continue

            decision = await self._prefilter.process(event)
            if decision.filter_status != "PASSED":
                if decision.elevated_event_id is not None:
                    await self._state_board.handle_elevated_event(decision.elevated_event_id)
                results[idx] = {
                    "status": decision.filter_status,
                    "prefilter": decision,
                    "macro_event": None,
                    "risk_window": None,
                    "board": None,
                }
                continue

            passed_items.append((idx, event, decision))

        # Stage 2: 100% Brain-First Batch LLM Triage (chunked to <= batch_size per API call)
        chunk_sz = max(1, int(batch_size))
        for start in range(0, len(passed_items), chunk_sz):
            chunk = passed_items[start : start + chunk_sz]
            payload = [
                (
                    dec.normalized_text,
                    ev.channel_alias,
                    ev.published_at_utc,
                    ev.channel_asset_hints,
                )
                for _, ev, dec in chunk
            ]
            extracted_list: list[ExtractedMacroEvent] = await self._extractor.extract_batch(payload)  # type: ignore[attr-defined]
            for (orig_idx, event, decision), extracted in zip(chunk, extracted_list):
                assert decision.raw_record_id is not None
                if extracted.injection_suspected:
                    await self._repo.update_raw_message_status(
                        decision.raw_record_id, "DROPPED_INJECTION"
                    )
                    logger.warning(
                        "Extractor flagged injection_suspected from %s msg_id=%s",
                        event.channel_id,
                        event.message_id,
                        extra={"service": "f01_pipeline", "err_code": "ERR-F01-006"},
                    )
                    results[orig_idx] = {
                        "status": "DROPPED_INJECTION",
                        "prefilter": decision.model_copy(update={"filter_status": "DROPPED_INJECTION"}),
                        "macro_event": None,
                        "risk_window": None,
                        "board": None,
                    }
                    continue

                stored_event, risk_window, board = await self._state_board.ingest_extracted_event(
                    raw_msg_id=decision.raw_record_id,
                    extracted=extracted,
                    published_at_utc=event.published_at_utc,
                    channel_weight=event.channel_weight,
                    channel_alias=event.channel_alias,
                    defer_board_refresh=self._defer_board_refresh,
                )
                if stored_event.id is not None:
                    self._prefilter.bind_event_id(decision.raw_record_id, stored_event.id)
                results[orig_idx] = {
                    "status": (
                        "EXTRACTED_RELEVANT"
                        if stored_event.is_market_relevant
                        else "EXTRACTED_IRRELEVANT"
                    ),
                    "prefilter": decision,
                    "macro_event": stored_event,
                    "risk_window": risk_window,
                    "board": board,
                }

        return [r for r in results if r is not None]
