"""F07-P05 & F07-P06: Admin Whitelist Auth, Idempotent Callback Router & Reply Capture State Machine.

Security & Idempotency invariants (DD-F07 §1.2, §2.1, §4):
- Strict whitelist: ANY `chat_id != TG_ADMIN_CHAT_ID` is silently dropped with zero reply
  and logged as `ERR-F07-002` (10 consecutive unauthorized attempts emit `EV-014 WARN`).
- Double-click idempotency: already-finalized recommendations or closed positions never emit
  duplicate `EV-009` events.
- 24h contextual reply tracker captures custom actual entry price (validates positive float ->
  ERR-F07-005 on bad input) and false-signal / false-alert notes into `TBL-09` & `TBL-13`.
"""

from __future__ import annotations

import json
import logging
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Literal, Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.core.clock import Clock, SystemClock
from src.core.event_bus import EventBus
from src.core.events import SystemHealthAlertEvent, UserActionFeedbackEvent
from src.delivery.formatter import (
    InlineButtonSpec,
    decode_callback,
    escape_html,
)

logger = logging.getLogger(__name__)
UTC = timezone.utc

ReplyPromptKind = Literal["CUSTOM_PRICE", "FALSE_SIGNAL_NOTE", "FALSE_ALERT_NOTE"]
_FLOAT_RE = re.compile(r"^\s*\$?\s*(\d+(?:\.\d+)?)\s*$")


class AdminAuthGuard:
    """Strict whitelist guard silencing all non-admin Telegram traffic (ERR-F07-002)."""

    def __init__(
        self,
        admin_chat_id: int,
        clock: Optional[Clock] = None,
        event_bus: Optional[EventBus] = None,
    ):
        self._admin_chat_id = int(admin_chat_id)
        self._clock = clock or SystemClock()
        self._event_bus = event_bus
        self._unauth_count = 0

    @property
    def admin_chat_id(self) -> int:
        return self._admin_chat_id

    @property
    def unauthorized_attempts(self) -> int:
        return self._unauth_count

    def is_authorized(self, chat_id: Optional[int], source: str = "unknown") -> bool:
        if chat_id is not None and int(chat_id) == self._admin_chat_id:
            return True
        self._unauth_count += 1
        logger.warning(
            "Unauthorized Telegram access blocked from chat_id=%s via %s",
            chat_id,
            source,
            extra={"service": "f07_auth", "err_code": "ERR-F07-002"},
        )
        if self._unauth_count % 10 == 0 and self._event_bus is not None:
            self._event_bus.publish(
                SystemHealthAlertEvent(
                    occurred_at_utc=self._clock.now_utc(),
                    alert_code="ERR-F07-002",
                    service_name="f07_auth",
                    severity="WARN",
                    detail_zh=f"检测到累计 {self._unauth_count} 次非白名单 ChatID 试图访问 Bot，已全部静默拦截。",
                )
            )
        return False


@dataclass
class PendingReplyPrompt:
    prompt_msg_id: int
    kind: ReplyPromptKind
    target_id: int  # rec_id or alert_id
    expires_at_utc: datetime


@dataclass
class CallbackActionResult:
    """Outcome of handling one Inline Keyboard button press."""

    authorized: bool
    handled: bool
    toast_text: str = ""
    locked_buttons: Optional[list[list[InlineButtonSpec]]] = None
    followup_html: Optional[str] = None
    edit_text_html: Optional[str] = None
    photo_path: Optional[str] = None
    edit_media_photo: bool = False
    document_path: Optional[str] = None
    document_filename: Optional[str] = None
    prompt_kind: Optional[ReplyPromptKind] = None
    prompt_target_id: Optional[int] = None
    emitted_event: Optional[UserActionFeedbackEvent] = None


@dataclass
class ReplyCaptureResult:
    """Outcome of handling a user's contextual reply message."""

    authorized: bool
    matched_prompt: bool
    reply_html: Optional[str] = None
    parsed_price: Optional[float] = None
    saved_note: Optional[str] = None
    error_code: Optional[str] = None


class BotInteractionStore(ABC):
    """Persistence contract for F07 callback idempotency, Trace lookup, and feedback notes."""

    @abstractmethod
    async def get_recommendation_feedback(self, rec_id: int) -> Optional[dict[str, Any]]: ...

    @abstractmethod
    async def set_recommendation_feedback(
        self, rec_id: int, feedback: str, note: Optional[str] = None
    ) -> bool: ...

    @abstractmethod
    async def get_trace_summary(self, rec_id: int) -> Optional[dict[str, Any]]: ...

    @abstractmethod
    async def get_position_status(self, position_id: int) -> Optional[str]: ...

    @abstractmethod
    async def get_alert_ack(self, alert_id: int) -> Optional[dict[str, Any]]: ...

    @abstractmethod
    async def set_alert_ack(self, alert_id: int, ack: str) -> bool: ...

    @abstractmethod
    async def save_postmortem_draft(
        self,
        source_type: Literal["USER_FALSE_SIGNAL", "USER_FALSE_ALERT"],
        related_rec_id: Optional[int],
        note_zh: str,
        now_utc: datetime,
    ) -> int: ...


class PostgreSQLBotInteractionStore(BotInteractionStore):
    """Production PostgreSQL 16+ interaction store for F07 (`TBL-08/09/10/11/13`)."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]):
        self._session_factory = session_factory

    async def get_recommendation_feedback(self, rec_id: int) -> Optional[dict[str, Any]]:
        async with self._session_factory() as session:
            row = (
                await session.execute(
                    text(
                        """
                        SELECT rec_id, run_id, symbol, direction, entry_ref_price,
                               user_feedback, user_feedback_note
                        FROM pa_recommendations
                        WHERE rec_id = :rid
                        """
                    ),
                    {"rid": rec_id},
                )
            ).first()
            if not row:
                return None
            return {
                "rec_id": int(row[0]),
                "run_id": str(row[1]),
                "symbol": str(row[2]),
                "direction": str(row[3]),
                "entry_ref_price": float(row[4]),
                "user_feedback": str(row[5]),
                "user_feedback_note": row[6],
            }

    async def set_recommendation_feedback(
        self, rec_id: int, feedback: str, note: Optional[str] = None
    ) -> bool:
        async with self._session_factory() as session:
            async with session.begin():
                res = await session.execute(
                    text(
                        """
                        UPDATE pa_recommendations
                        SET user_feedback = :fb,
                            user_feedback_note = COALESCE(:note, user_feedback_note)
                        WHERE rec_id = :rid
                        """
                    ),
                    {"fb": feedback, "note": note, "rid": rec_id},
                )
                return bool(res.rowcount and res.rowcount > 0)

    async def get_trace_summary(self, rec_id: int) -> Optional[dict[str, Any]]:
        async with self._session_factory() as session:
            row = (
                await session.execute(
                    text(
                        """
                        SELECT r.rec_id, r.run_id, r.symbol, r.direction, r.verdict,
                               r.computed_net_rr, r.cited_cards_json,
                               a.trigger_stage, a.selected_card_ids_json, a.pa_attempts_json,
                               a.final_decision
                        FROM pa_recommendations r
                        JOIN analysis_runs a ON a.run_id = r.run_id
                        WHERE r.rec_id = :rid
                        """
                    ),
                    {"rid": rec_id},
                )
            ).first()
            if not row:
                return None
            return {
                "rec_id": int(row[0]),
                "run_id": str(row[1]),
                "symbol": str(row[2]),
                "direction": str(row[3]),
                "verdict": str(row[4]),
                "computed_net_rr": float(row[5]),
                "cited_cards": row[6],
                "trigger_stage": str(row[7]),
                "selected_card_ids": row[8],
                "pa_attempts": row[9],
                "final_decision": str(row[10]),
            }

    async def get_position_status(self, position_id: int) -> Optional[str]:
        async with self._session_factory() as session:
            row = (
                await session.execute(
                    text("SELECT status FROM tracked_positions WHERE position_id = :pid"),
                    {"pid": position_id},
                )
            ).first()
            return str(row[0]) if row else None

    async def get_alert_ack(self, alert_id: int) -> Optional[dict[str, Any]]:
        async with self._session_factory() as session:
            row = (
                await session.execute(
                    text(
                        """
                        SELECT a.alert_id, a.position_id, a.inv_rule_id, a.severity, a.user_ack, p.rec_id
                        FROM invalidation_alerts a
                        JOIN tracked_positions p ON p.position_id = a.position_id
                        WHERE a.alert_id = :aid
                        """
                    ),
                    {"aid": alert_id},
                )
            ).first()
            if not row:
                return None
            return {
                "alert_id": int(row[0]),
                "position_id": int(row[1]),
                "inv_rule_id": str(row[2]),
                "severity": str(row[3]),
                "user_ack": str(row[4]),
                "rec_id": int(row[5]),
            }

    async def set_alert_ack(self, alert_id: int, ack: str) -> bool:
        async with self._session_factory() as session:
            async with session.begin():
                res = await session.execute(
                    text("UPDATE invalidation_alerts SET user_ack = :ack WHERE alert_id = :aid"),
                    {"ack": ack, "aid": alert_id},
                )
                return bool(res.rowcount and res.rowcount > 0)

    async def save_postmortem_draft(
        self,
        source_type: Literal["USER_FALSE_SIGNAL", "USER_FALSE_ALERT"],
        related_rec_id: Optional[int],
        note_zh: str,
        now_utc: datetime,
    ) -> int:
        period = now_utc.strftime("%Y-W%W")
        rec_ids = [related_rec_id] if related_rec_id is not None else []
        async with self._session_factory() as session:
            async with session.begin():
                res = await session.execute(
                    text(
                        """
                        INSERT INTO postmortem_lessons (
                            period_label, source_type, related_rec_ids_json,
                            attribution_layer, target_artifact, diagnosis_zh,
                            proposed_action_zh, status, created_at_utc
                        ) VALUES (
                            :period, :src, CAST(:rec_ids AS JSONB),
                            'ATOMIC_CARD', 'pending_weekly_triage', :diag,
                            '待周度复盘核查是否需要补充硬校验或知识卡片陷阱例', 'PENDING_REVIEW', :ts
                        )
                        RETURNING lesson_id
                        """
                    ),
                    {
                        "period": period,
                        "src": source_type,
                        "rec_ids": json.dumps(rec_ids),
                        "diag": note_zh[:400],
                        "ts": now_utc,
                    },
                )
                return int(res.scalar_one())


class InMemoryBotInteractionStore(BotInteractionStore):
    """Zero-dependency in-memory interaction store for F07 unit tests."""

    def __init__(self) -> None:
        self.recommendations: dict[int, dict[str, Any]] = {}
        self.traces: dict[int, dict[str, Any]] = {}
        self.positions: dict[int, str] = {}
        self.alerts: dict[int, dict[str, Any]] = {}
        self.lessons: list[dict[str, Any]] = []

    async def get_recommendation_feedback(self, rec_id: int) -> Optional[dict[str, Any]]:
        return self.recommendations.get(rec_id)

    async def set_recommendation_feedback(
        self, rec_id: int, feedback: str, note: Optional[str] = None
    ) -> bool:
        if rec_id not in self.recommendations:
            return False
        self.recommendations[rec_id]["user_feedback"] = feedback
        if note is not None:
            self.recommendations[rec_id]["user_feedback_note"] = note
        return True

    async def get_trace_summary(self, rec_id: int) -> Optional[dict[str, Any]]:
        return self.traces.get(rec_id)

    async def get_position_status(self, position_id: int) -> Optional[str]:
        return self.positions.get(position_id)

    async def get_alert_ack(self, alert_id: int) -> Optional[dict[str, Any]]:
        return self.alerts.get(alert_id)

    async def set_alert_ack(self, alert_id: int, ack: str) -> bool:
        if alert_id not in self.alerts:
            return False
        self.alerts[alert_id]["user_ack"] = ack
        return True

    async def save_postmortem_draft(
        self,
        source_type: Literal["USER_FALSE_SIGNAL", "USER_FALSE_ALERT"],
        related_rec_id: Optional[int],
        note_zh: str,
        now_utc: datetime,
    ) -> int:
        lid = len(self.lessons) + 1
        self.lessons.append(
            {
                "lesson_id": lid,
                "source_type": source_type,
                "related_rec_id": related_rec_id,
                "note_zh": note_zh,
                "created_at_utc": now_utc,
            }
        )
        return lid


class CallbackRouter:
    """F07-P05/P06 idempotent Inline Keyboard handler & 24h contextual reply state machine."""

    def __init__(
        self,
        auth: AdminAuthGuard,
        store: BotInteractionStore,
        event_bus: EventBus,
        clock: Optional[Clock] = None,
        on_custom_price: Optional[Callable[[int, float], Awaitable[str]]] = None,
        macro_chart_handler: Optional[Callable[[int, str], Awaitable[CallbackActionResult]]] = None,
    ):
        self._auth = auth
        self._store = store
        self._event_bus = event_bus
        self._clock = clock or SystemClock()
        self._on_custom_price = on_custom_price
        self._macro_chart_handler = macro_chart_handler
        self._pending_replies: dict[int, PendingReplyPrompt] = {}

    def set_macro_chart_handler(
        self,
        handler: Callable[[int, str], Awaitable[CallbackActionResult]],
    ) -> None:
        self._macro_chart_handler = handler

    def register_reply_prompt(
        self,
        prompt_msg_id: int,
        kind: ReplyPromptKind,
        target_id: int,
        ttl_hours: int = 24,
    ) -> None:
        now = self._clock.now_utc()
        self._prune_expired_prompts(now)
        self._pending_replies[prompt_msg_id] = PendingReplyPrompt(
            prompt_msg_id=prompt_msg_id,
            kind=kind,
            target_id=target_id,
            expires_at_utc=now + timedelta(hours=ttl_hours),
        )

    def _prune_expired_prompts(self, now: datetime) -> None:
        expired = [k for k, v in self._pending_replies.items() if v.expires_at_utc <= now]
        for k in expired:
            self._pending_replies.pop(k, None)

    async def handle_callback(
        self,
        chat_id: Optional[int],
        callback_query_id: str,
        callback_data: str,
    ) -> CallbackActionResult:
        """Process one Inline Keyboard click with strict whitelist & double-click idempotency."""
        if not self._auth.is_authorized(chat_id, source="callback"):
            return CallbackActionResult(authorized=False, handled=False)

        decoded = decode_callback(callback_data)
        if decoded is None:
            logger.warning(
                "Malformed callback_data=%r",
                callback_data,
                extra={"service": "f07_callbacks", "err_code": "ERR-F07-004"},
            )
            return CallbackActionResult(
                authorized=True,
                handled=False,
                toast_text="该按钮数据已损坏或过期",
            )

        domain, obj_id, action = decoded
        now_utc = self._clock.now_utc()

        # --- Macro Score Chart view switcher (Option 4 combo: BAR / HTML / TXT) ---
        if domain == "mch":
            if self._macro_chart_handler is None:
                return CallbackActionResult(
                    authorized=True,
                    handled=False,
                    toast_text="宏观图表服务尚未初始化",
                )
            return await self._macro_chart_handler(obj_id, action)

        # --- Trace lookup (read-only, no state change) ---
        if domain == "trc" and action == "V":
            trace = await self._store.get_trace_summary(obj_id)
            if trace is None:
                return CallbackActionResult(
                    authorized=True, handled=False, toast_text="该建议 Trace 不存在或已过期"
                )
            text_html = (
                f"🔍 <b>完整 Trace · 建议单 #{obj_id}</b>\n"
                f"• Run: <code>{escape_html(trace.get('run_id', ''))}</code>\n"
                f"• 标的/方向：{escape_html(trace.get('symbol', ''))} {escape_html(trace.get('direction', ''))}\n"
                f"• 阶段/终判：{escape_html(trace.get('trigger_stage', ''))} → {escape_html(trace.get('final_decision', ''))}\n"
                f"• 验算净盈亏比：{float(trace.get('computed_net_rr', 0.0)):.2f}R\n"
                f"• 路由卡片：{escape_html(trace.get('selected_card_ids', []))}"
            )
            return CallbackActionResult(
                authorized=True,
                handled=True,
                toast_text="已回传完整分析 Trace",
                followup_html=text_html,
            )

        # --- Recommendation feedback actions (ENT / SKP / FLS / LENT / LSKP) ---
        if domain == "rec":
            rec = await self._store.get_recommendation_feedback(obj_id)
            if rec is None:
                return CallbackActionResult(
                    authorized=True, handled=False, toast_text="该建议单不存在或已过期"
                )
            cur_fb = rec["user_feedback"]
            if action in ("ENT", "LENT"):
                if cur_fb == "ENTERED":
                    return CallbackActionResult(
                        authorized=True,
                        handled=True,
                        toast_text="已处于结构监控中，无需重复点击",
                    )
                await self._store.set_recommendation_feedback(obj_id, "ENTERED")
                ev = UserActionFeedbackEvent(
                    occurred_at_utc=now_utc,
                    callback_query_id=callback_query_id,
                    rec_id=obj_id,
                    action="ENTERED",
                )
                self._event_bus.publish(ev)
                return CallbackActionResult(
                    authorized=True,
                    handled=True,
                    toast_text="✅ 已开启 0-Token 持仓结构监控",
                    locked_buttons=[[InlineButtonSpec("✅ 已入场(监控中)", f"rec:{obj_id}:ENT")]],
                    followup_html=(
                        f"✅ 已为建议单 <b>#{obj_id}</b>（{escape_html(rec['symbol'])}）开启持仓结构失效监控。\n"
                        f"如需记录实际成交价，请<b>直接回复本条消息</b>输入数字（如 <code>{rec['entry_ref_price']:.2f}</code>），"
                        "不影响初始结构失效位。"
                    ),
                    prompt_kind="CUSTOM_PRICE",
                    prompt_target_id=obj_id,
                    emitted_event=ev,
                )

            if action in ("SKP", "LSKP"):
                if cur_fb in ("SKIPPED", "ENTERED", "FALSE_SIGNAL"):
                    return CallbackActionResult(
                        authorized=True,
                        handled=True,
                        toast_text=f"当前状态已锁定为 {cur_fb}，无需重复操作",
                    )
                await self._store.set_recommendation_feedback(obj_id, "SKIPPED")
                ev = UserActionFeedbackEvent(
                    occurred_at_utc=now_utc,
                    callback_query_id=callback_query_id,
                    rec_id=obj_id,
                    action="SKIPPED",
                )
                self._event_bus.publish(ev)
                return CallbackActionResult(
                    authorized=True,
                    handled=True,
                    toast_text="⏭️ 已标记为跳过",
                    locked_buttons=[[InlineButtonSpec("⏭️ 已跳过", f"rec:{obj_id}:SKP")]],
                    emitted_event=ev,
                )

            if action == "FLS":
                if cur_fb == "FALSE_SIGNAL":
                    return CallbackActionResult(
                        authorized=True,
                        handled=True,
                        toast_text="已标注为误判，无需重复点击",
                    )
                await self._store.set_recommendation_feedback(obj_id, "FALSE_SIGNAL")
                ev = UserActionFeedbackEvent(
                    occurred_at_utc=now_utc,
                    callback_query_id=callback_query_id,
                    rec_id=obj_id,
                    action="FALSE_SIGNAL",
                )
                self._event_bus.publish(ev)
                return CallbackActionResult(
                    authorized=True,
                    handled=True,
                    toast_text="❌ 已记录误判标注",
                    locked_buttons=[[InlineButtonSpec("❌ 已标注误判", f"rec:{obj_id}:FLS")]],
                    followup_html=(
                        f"❌ 已将建议单 <b>#{obj_id}</b> 记为误判样本。\n"
                        "请<b>直接回复本条消息</b>写一句误判原因，将自动归档至周度复盘库（TBL-13）。"
                    ),
                    prompt_kind="FALSE_SIGNAL_NOTE",
                    prompt_target_id=obj_id,
                    emitted_event=ev,
                )

        # --- Position close action (pos:{pos_id}:CLS) ---
        if domain == "pos" and action == "CLS":
            status = await self._store.get_position_status(obj_id)
            if status is None:
                return CallbackActionResult(
                    authorized=True, handled=False, toast_text="该持仓记录不存在或已过期"
                )
            if status in ("CLOSED", "ARCHIVED"):
                return CallbackActionResult(
                    authorized=True,
                    handled=True,
                    toast_text="该持仓已平仓/归档，监控已终止",
                )
            ev = UserActionFeedbackEvent(
                occurred_at_utc=now_utc,
                callback_query_id=callback_query_id,
                position_id=obj_id,
                action="CLOSED",
            )
            self._event_bus.publish(ev)
            return CallbackActionResult(
                authorized=True,
                handled=True,
                toast_text="🏁 已终止该持仓结构监控",
                locked_buttons=[[InlineButtonSpec("🏁 已平仓(监控结束)", f"pos:{obj_id}:CLS")]],
                emitted_event=ev,
            )

        # --- Alert acknowledgement actions (alt:{alert_id}:HLD|FAL) ---
        if domain == "alt":
            alt = await self._store.get_alert_ack(obj_id)
            if alt is None:
                return CallbackActionResult(
                    authorized=True, handled=False, toast_text="该预警记录不存在或已过期"
                )
            if action == "HLD":
                if alt["user_ack"] == "HOLD_WATCH":
                    return CallbackActionResult(
                        authorized=True, handled=True, toast_text="已记录继续持有观察"
                    )
                await self._store.set_alert_ack(obj_id, "HOLD_WATCH")
                ev = UserActionFeedbackEvent(
                    occurred_at_utc=now_utc,
                    callback_query_id=callback_query_id,
                    position_id=alt["position_id"],
                    alert_id=obj_id,
                    action="HOLD_WATCH",
                )
                self._event_bus.publish(ev)
                return CallbackActionResult(
                    authorized=True,
                    handled=True,
                    toast_text="👀 已记为继续持有观察（红警破位加深仍穿透提醒）",
                    locked_buttons=[[InlineButtonSpec("👀 已选继续观察", f"alt:{obj_id}:HLD")]],
                    emitted_event=ev,
                )
            if action == "FAL":
                if alt["user_ack"] == "FALSE_ALERT":
                    return CallbackActionResult(
                        authorized=True, handled=True, toast_text="已标注为误报"
                    )
                await self._store.set_alert_ack(obj_id, "FALSE_ALERT")
                ev = UserActionFeedbackEvent(
                    occurred_at_utc=now_utc,
                    callback_query_id=callback_query_id,
                    position_id=alt["position_id"],
                    alert_id=obj_id,
                    action="FALSE_ALERT",
                )
                self._event_bus.publish(ev)
                return CallbackActionResult(
                    authorized=True,
                    handled=True,
                    toast_text="❌ 已标注为误报",
                    locked_buttons=[[InlineButtonSpec("❌ 已标注误报", f"alt:{obj_id}:FAL")]],
                    followup_html=(
                        f"❌ 已将预警 <b>#{obj_id}</b> 标注为误报。\n"
                        "请<b>直接回复本条消息</b>输入误报说明，将自动写入周度复盘库。"
                    ),
                    prompt_kind="FALSE_ALERT_NOTE",
                    prompt_target_id=obj_id,
                    emitted_event=ev,
                )

        return CallbackActionResult(authorized=True, handled=False, toast_text="未知操作")

    async def handle_reply_message(
        self,
        chat_id: Optional[int],
        reply_to_msg_id: Optional[int],
        text_body: str,
    ) -> ReplyCaptureResult:
        """Capture contextual admin reply to a Bot prompt (custom entry price or feedback note)."""
        if not self._auth.is_authorized(chat_id, source="reply"):
            return ReplyCaptureResult(authorized=False, matched_prompt=False)
        if reply_to_msg_id is None:
            return ReplyCaptureResult(authorized=True, matched_prompt=False)

        now_utc = self._clock.now_utc()
        self._prune_expired_prompts(now_utc)
        prompt = self._pending_replies.get(reply_to_msg_id)
        if prompt is None:
            return ReplyCaptureResult(authorized=True, matched_prompt=False)

        if prompt.kind == "CUSTOM_PRICE":
            match = _FLOAT_RE.match(text_body or "")
            if not match:
                logger.info(
                    "Invalid custom price reply '%s' for rec_id=%d",
                    text_body,
                    prompt.target_id,
                    extra={"service": "f07_callbacks", "err_code": "ERR-F07-005"},
                )
                return ReplyCaptureResult(
                    authorized=True,
                    matched_prompt=True,
                    reply_html="⚠️ 无法解析为正数价格，请直接回复纯数字（例如 <code>132.45</code>），原参考价保持不变。",
                    error_code="ERR-F07-005",
                )
            price = float(match.group(1))
            if price <= 0.0:
                return ReplyCaptureResult(
                    authorized=True,
                    matched_prompt=True,
                    reply_html="⚠️ 成交价必须大于 0，请核对后重新回复。",
                    error_code="ERR-F07-005",
                )
            feedback_msg = f"✅ 已记录建议单 #{prompt.target_id} 实际成交价：<b>{price:.2f}</b>（结构失效防线维持不变）。"
            if self._on_custom_price is not None:
                feedback_msg = await self._on_custom_price(prompt.target_id, price)
            self._pending_replies.pop(reply_to_msg_id, None)
            return ReplyCaptureResult(
                authorized=True,
                matched_prompt=True,
                reply_html=feedback_msg,
                parsed_price=price,
            )

        note = (text_body or "").strip()
        if not note:
            return ReplyCaptureResult(
                authorized=True,
                matched_prompt=True,
                reply_html="⚠️ 备注内容不能为空，请回复简短原因。",
            )

        if prompt.kind == "FALSE_SIGNAL_NOTE":
            await self._store.set_recommendation_feedback(
                prompt.target_id, "FALSE_SIGNAL", note=note
            )
            lesson_id = await self._store.save_postmortem_draft(
                source_type="USER_FALSE_SIGNAL",
                related_rec_id=prompt.target_id,
                note_zh=note,
                now_utc=now_utc,
            )
            self._pending_replies.pop(reply_to_msg_id, None)
            return ReplyCaptureResult(
                authorized=True,
                matched_prompt=True,
                reply_html=f"📝 已保存误判备注至建议单 #{prompt.target_id} 与复盘归因草稿 #{lesson_id}。",
                saved_note=note,
            )

        if prompt.kind == "FALSE_ALERT_NOTE":
            alt = await self._store.get_alert_ack(prompt.target_id)
            rel_rec = alt["rec_id"] if alt else None
            lesson_id = await self._store.save_postmortem_draft(
                source_type="USER_FALSE_ALERT",
                related_rec_id=rel_rec,
                note_zh=note,
                now_utc=now_utc,
            )
            self._pending_replies.pop(reply_to_msg_id, None)
            return ReplyCaptureResult(
                authorized=True,
                matched_prompt=True,
                reply_html=f"📝 已保存误报说明至复盘归因草稿 #{lesson_id}。",
                saved_note=note,
            )

        return ReplyCaptureResult(authorized=True, matched_prompt=False)
