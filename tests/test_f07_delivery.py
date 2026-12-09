"""Unit tests for F07 (DD-F07): TC-F07-N01..N03, A01, A02, B01..B03 + 8 admin commands."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from src.core.clock import SimulatedClock
from src.core.event_bus import InProcessEventBus
from src.delivery.callbacks import (
    AdminAuthGuard,
    CallbackRouter,
    InMemoryBotInteractionStore,
)
from src.delivery.commands import AdminCommandRouter
from src.delivery.formatter import (
    MAX_CALLBACK_BYTES,
    MAX_CAPTION_CHARS,
    FormattedTelegramMessage,
    decode_callback,
    encode_callback,
    format_p1_recommendation,
    format_p2_invalidation_alert,
)
from src.delivery.outbox_dispatcher import (
    AmbiguousDeliveryTimeoutError,
    InMemoryOutboxStateStore,
    MuteController,
    OutboxDispatcher,
    TelegramTransport,
)
from src.macro.models import MacroStateBoard
from src.macro.store import InMemoryMacroRepository
from src.storage.repositories import InMemoryTestRepository, OutboxItem

UTC = timezone.utc


class _MockTransport(TelegramTransport):
    def __init__(self, fail_plan: dict[int, Exception] | None = None):
        self.sent: list[tuple[int, FormattedTelegramMessage]] = []
        self._fail_plan = dict(fail_plan or {})
        self._call_idx = 0
        self._next_msg_id = 5000

    async def send_formatted(self, chat_id: int, message: FormattedTelegramMessage) -> int:
        self._call_idx += 1
        if self._call_idx in self._fail_plan:
            raise self._fail_plan[self._call_idx]
        self.sent.append((chat_id, message))
        mid = self._next_msg_id
        self._next_msg_id += 1
        return mid


def _sample_p1_payload(rec_id: int = 1042) -> dict:
    return {
        "rec_id": rec_id,
        "run_id": "20261126-RUN01",
        "symbol": "NVDA",
        "direction": "LONG",
        "execution_timeframe": "1H",
        "setup_name": "1D 50%PB + 1H H2 Bull Flag",
        "entry_zone_low": 132.10,
        "entry_zone_high": 132.60,
        "initial_invalidation_level": 130.40,
        "magnet_target_1": 137.20,
        "computed_net_rr": 2.45,
        "verdict": "APPROVE_FULL",
        "suggested_size_factor": 1.0,
        "macro_alignment": "ALIGNED",
        "macro_rationale_zh": "RISK_ON 宏观顺风共振，SPY 宽多头通道。",
        "cited_cards": [
            {"card_id": "CARD-22-07", "source_pages": "p.94-95"},
            {"card_id": "CARD-09-02", "source_pages": "p.10-11"},
        ],
        "da_reasons": [
            "距离周三美联储纪要仅剩 18 小时，盘中易出现双向洗盘。",
            "日线左侧 136.80 存在前突破口套牢阻力带，需防首次遇阻。",
        ],
        "chart_paths": {
            "1w_macro": "a.png",
            "1d_ctx": "b.png",
            "1d_micro": "c.png",
            "1h_drill": "d.png",
        },
    }


async def test_tc_f07_n01_p1_formatting_and_outbox_delivery_backfills_tg_msg_id() -> None:
    """TC-F07-N01: Render P1 with 4 photos, 4 buttons <=64B, caption <=950 chars, backfill tg_message_id."""
    t0 = datetime(2026, 11, 26, 15, 0, tzinfo=UTC)
    clock = SimulatedClock(t0)
    repo = InMemoryTestRepository()
    store = InMemoryOutboxStateStore(repo)
    transport = _MockTransport()

    oid = await repo.enqueue_outbox(
        OutboxItem(
            dedup_key="P1:NVDA:LONG:1H:2026-11-26T15:00:00+00:00",
            channel_priority="P1",
            delivery_semantics="AT_MOST_ONCE",
            severity="INFO",
            payload=_sample_p1_payload(1042),
        ),
        now_utc=t0,
    )
    assert oid == 1

    dispatcher = OutboxDispatcher(
        store=store, transport=transport, admin_chat_id=123456, clock=clock
    )
    stats = await dispatcher.dispatch_batch()
    assert stats["sent"] == 1
    assert len(transport.sent) == 1
    chat_id, msg = transport.sent[0]
    assert chat_id == 123456
    assert len(msg.photo_paths) == 4
    assert len(msg.caption_html) <= MAX_CAPTION_CHARS
    all_btns = [b for row in msg.buttons for b in row]
    assert len(all_btns) == 4
    for b in all_btns:
        assert len(b.callback_data.encode("utf-8")) <= MAX_CALLBACK_BYTES
        assert decode_callback(b.callback_data) is not None
    assert repo.outbox[1].status == "SENT"
    assert repo.outbox[1].tg_message_id == 5000
    assert store.backfilled_rec_msg_ids[1042] == 5000


async def test_tc_f07_n02_admin_entry_click_and_custom_price_reply() -> None:
    """TC-F07-N02: Admin clicks `[✅ 我已入场]` -> EV-009(ENTERED), then replies '132.45' -> parsed & forwarded."""
    t0 = datetime(2026, 11, 26, 15, 0, tzinfo=UTC)
    clock = SimulatedClock(t0)
    bus = InProcessEventBus()
    q_ev009 = bus.subscribe("user.action_feedback", "test")

    istore = InMemoryBotInteractionStore()
    istore.recommendations[42] = {
        "rec_id": 42,
        "symbol": "NVDA",
        "direction": "LONG",
        "entry_ref_price": 132.35,
        "user_feedback": "UNRESPONDED",
    }
    captured_prices: list[tuple[int, float]] = []

    async def _on_price(rec_id: int, price: float) -> str:
        captured_prices.append((rec_id, price))
        return f"✅ 已更新 #{rec_id} 实际成交价 {price:.2f}"

    auth = AdminAuthGuard(admin_chat_id=123456, clock=clock, event_bus=bus)
    cb = CallbackRouter(auth=auth, store=istore, event_bus=bus, clock=clock, on_custom_price=_on_price)

    res = await cb.handle_callback(chat_id=123456, callback_query_id="cbq-1", callback_data="rec:42:ENT")
    assert res.authorized and res.handled
    assert res.emitted_event is not None and res.emitted_event.action == "ENTERED"
    assert q_ev009.qsize() == 1
    assert res.prompt_kind == "CUSTOM_PRICE" and res.prompt_target_id == 42

    cb.register_reply_prompt(prompt_msg_id=9001, kind="CUSTOM_PRICE", target_id=42)

    # Invalid text reply -> ERR-F07-005 without corrupting record
    bad_rep = await cb.handle_reply_message(chat_id=123456, reply_to_msg_id=9001, text_body="abc")
    assert bad_rep.error_code == "ERR-F07-005"
    assert captured_prices == []

    # Valid float reply -> forwarded to F08 callback
    ok_rep = await cb.handle_reply_message(chat_id=123456, reply_to_msg_id=9001, text_body="132.45")
    assert ok_rep.parsed_price == pytest.approx(132.45)
    assert captured_prices == [(42, 132.45)]


async def test_tc_f07_n03_mute_suppresses_p1_and_yellow_while_red_pierces() -> None:
    """TC-F07-N03: Under `/mute 4h`, P1 & P2-YELLOW are suppressed, while P2-RED pierces with sound."""
    t0 = datetime(2026, 11, 26, 15, 0, tzinfo=UTC)
    clock = SimulatedClock(t0)
    repo = InMemoryTestRepository()
    store = InMemoryOutboxStateStore(repo)
    transport = _MockTransport()
    mute = MuteController(clock)
    mute.set_mute_hours(4)

    await repo.enqueue_outbox(
        OutboxItem(
            dedup_key="P1:NVDA:LONG:1H:t0",
            channel_priority="P1",
            delivery_semantics="AT_MOST_ONCE",
            severity="INFO",
            payload=_sample_p1_payload(1),
        ),
        now_utc=t0,
    )
    await repo.enqueue_outbox(
        OutboxItem(
            dedup_key="P2:10:INV-LONG-005:YELLOW:t0",
            channel_priority="P2",
            delivery_semantics="AT_LEAST_ONCE",
            severity="YELLOW",
            payload={
                "position_id": 10,
                "alert_id": 101,
                "symbol": "NVDA",
                "direction": "LONG",
                "severity": "YELLOW",
                "inv_rule_id": "INV-LONG-005",
                "evidence_zh": "缩体横盘衰减",
            },
        ),
        now_utc=t0,
    )
    await repo.enqueue_outbox(
        OutboxItem(
            dedup_key="P2:10:INV-LONG-001:RED:t0",
            channel_priority="P2",
            delivery_semantics="AT_LEAST_ONCE",
            severity="RED",
            payload={
                "position_id": 10,
                "alert_id": 102,
                "symbol": "NVDA",
                "direction": "LONG",
                "severity": "RED",
                "inv_rule_id": "INV-LONG-001",
                "evidence_zh": "有效跌破 MHL 131.80",
            },
        ),
        now_utc=t0,
    )

    dispatcher = OutboxDispatcher(
        store=store, transport=transport, admin_chat_id=123456, mute_controller=mute, clock=clock
    )
    stats = await dispatcher.dispatch_batch(limit=5)
    assert stats["suppressed_muted"] == 2
    assert stats["sent"] == 1
    assert repo.outbox[1].status == "SUPPRESSED_MUTED"
    assert repo.outbox[2].status == "SUPPRESSED_MUTED"
    assert repo.outbox[3].status == "SENT"
    assert len(transport.sent) == 1
    assert transport.sent[0][1].disable_notification is False
    assert "红警" in transport.sent[0][1].caption_html


async def test_tc_f07_a01_unauthorized_stranger_silently_dropped() -> None:
    """TC-F07-A01: Stranger chat_id=999999 sending /positions or rec:1:ENT gets zero reply & zero DB change."""
    t0 = datetime(2026, 11, 26, 15, 0, tzinfo=UTC)
    clock = SimulatedClock(t0)
    bus = InProcessEventBus()
    q_ev009 = bus.subscribe("user.action_feedback", "test")

    istore = InMemoryBotInteractionStore()
    istore.recommendations[1] = {
        "rec_id": 1,
        "symbol": "NVDA",
        "direction": "LONG",
        "entry_ref_price": 130.0,
        "user_feedback": "UNRESPONDED",
    }
    auth = AdminAuthGuard(admin_chat_id=123456, clock=clock, event_bus=bus)
    cb = CallbackRouter(auth=auth, store=istore, event_bus=bus, clock=clock)
    cmds = AdminCommandRouter(auth=auth, event_bus=bus, mute_controller=MuteController(clock), clock=clock)

    cmd_res = await cmds.dispatch(chat_id=999999, command="/positions", args=[])
    cb_res = await cb.handle_callback(chat_id=999999, callback_query_id="fake-1", callback_data="rec:1:ENT")

    assert cmd_res.authorized is False and cmd_res.text_html == ""
    assert cb_res.authorized is False and cb_res.handled is False
    assert istore.recommendations[1]["user_feedback"] == "UNRESPONDED"
    assert q_ev009.qsize() == 0
    assert auth.unauthorized_attempts == 2


async def test_tc_f07_a02_double_click_idempotency() -> None:
    """TC-F07-A02: Admin double-clicking `[✅ 我已入场]` emits EV-009 only once."""
    t0 = datetime(2026, 11, 26, 15, 0, tzinfo=UTC)
    clock = SimulatedClock(t0)
    bus = InProcessEventBus()
    q_ev009 = bus.subscribe("user.action_feedback", "test")

    istore = InMemoryBotInteractionStore()
    istore.recommendations[7] = {
        "rec_id": 7,
        "symbol": "AAPL",
        "direction": "LONG",
        "entry_ref_price": 220.0,
        "user_feedback": "UNRESPONDED",
    }
    auth = AdminAuthGuard(admin_chat_id=123456, clock=clock, event_bus=bus)
    cb = CallbackRouter(auth=auth, store=istore, event_bus=bus, clock=clock)

    r1 = await cb.handle_callback(chat_id=123456, callback_query_id="c1", callback_data="rec:7:ENT")
    r2 = await cb.handle_callback(chat_id=123456, callback_query_id="c2", callback_data="rec:7:ENT")
    assert r1.emitted_event is not None
    assert r2.emitted_event is None
    assert "无需重复点击" in r2.toast_text
    assert q_ev009.qsize() == 1


def test_tc_f07_b01_html_escaping_and_950_char_caption_splitting() -> None:
    """TC-F07-B01: `<script>`, `&`, `^VIX` safely escaped and >1300-char payload splits <=950 caption + continuation."""
    payload = _sample_p1_payload(99)
    payload["macro_rationale_zh"] = "包含 <script>alert(1)</script> & ^VIX > 25 的超长宏观风险描述。" + ("重要背景细节补充。" * 60)
    payload["da_reasons"] = [
        "反证1：<img src=x> & 高波动 ^VIX 跳升带来的假突破风险。" + ("细节补充说明。" * 35),
        "反证2：日线通道上轨套牢阻力压制导致首次突破回落风险。" + ("细节补充说明。" * 35),
    ]
    msg = format_p1_recommendation(payload)
    assert len(msg.caption_html) <= MAX_CAPTION_CHARS
    assert len(msg.continuation_htmls) >= 1
    combined = msg.caption_html + "\n".join(msg.continuation_htmls)
    assert "<script>" not in combined
    assert "&lt;script&gt;" in combined
    assert "&amp;" in combined
    assert "^VIX" in combined


async def test_tc_f07_b02_differentiated_read_timeout_p1_stops_vs_p2_retries_with_resend_tag() -> None:
    """TC-F07-B02: ReadTimeout stops P1 as AMBIGUOUS_TIMEOUT, while P2 retries with `（重发 #1）` until sent."""
    t0 = datetime(2026, 11, 26, 15, 0, tzinfo=UTC)
    clock = SimulatedClock(t0)
    repo = InMemoryTestRepository()
    store = InMemoryOutboxStateStore(repo)
    # Call 1 (P1) raises ReadTimeout; Call 2 (P2 first try) raises ReadTimeout; Call 3 (P2 retry #1) succeeds!
    transport = _MockTransport(
        fail_plan={
            1: AmbiguousDeliveryTimeoutError("ReadTimeout on P1"),
            2: AmbiguousDeliveryTimeoutError("ReadTimeout on P2 attempt 1"),
        }
    )

    await repo.enqueue_outbox(
        OutboxItem(
            dedup_key="P1:NVDA:LONG:1H:t0",
            channel_priority="P1",
            delivery_semantics="AT_MOST_ONCE",
            severity="INFO",
            payload=_sample_p1_payload(501),
        ),
        now_utc=t0,
    )
    await repo.enqueue_outbox(
        OutboxItem(
            dedup_key="P2:88:INV-LONG-001:RED:t0",
            channel_priority="P2",
            delivery_semantics="AT_LEAST_ONCE",
            severity="RED",
            payload={
                "position_id": 88,
                "alert_id": 301,
                "symbol": "NVDA",
                "direction": "LONG",
                "severity": "RED",
                "inv_rule_id": "INV-LONG-001",
                "initial_invalidation_level": 130.40,
                "current_major_swing_level": 131.80,
                "trigger_price": 131.25,
                "evidence_zh": "强实体阴线收破动态阶梯 MHL 131.80。",
            },
        ),
        now_utc=t0,
    )

    dispatcher = OutboxDispatcher(
        store=store, transport=transport, admin_chat_id=123456, clock=clock
    )
    s1 = await dispatcher.dispatch_batch(limit=5)
    assert s1["ambiguous_timeout"] == 1
    assert s1["requeued"] == 1
    assert repo.outbox[1].status == "AMBIGUOUS_TIMEOUT"  # P1 stopped permanently!
    assert repo.outbox[2].status == "PENDING"
    assert repo.outbox[2].retry_count == 1

    # Advance past 5s backoff -> P2 retries and succeeds WITH `（重发 #1）` prefix!
    clock.advance(seconds=6)
    s2 = await dispatcher.dispatch_batch(limit=5)
    assert s2["sent"] == 1
    assert repo.outbox[1].status == "AMBIGUOUS_TIMEOUT"  # P1 still NEVER re-sent
    assert repo.outbox[2].status == "SENT"
    assert len(transport.sent) == 1
    assert "（重发 #1）" in transport.sent[0][1].caption_html
    assert store.backfilled_alert_msg_ids[301] == 5000


async def test_tc_f07_b03_and_all_8_admin_commands() -> None:
    """TC-F07-B03 (dedup_key uniqueness) + verify all 8 admin commands (/macro../log)."""
    t0 = datetime(2026, 11, 26, 15, 0, tzinfo=UTC)
    clock = SimulatedClock(t0)
    bus = InProcessEventBus()
    q_ev013 = bus.subscribe("user.manual_analyze", "test")
    q_ev009 = bus.subscribe("user.action_feedback", "test")

    # B03: Duplicate dedup_key inserts only once
    repo = InMemoryTestRepository()
    it = OutboxItem(
        dedup_key="P1:SPY:LONG:1H:same",
        channel_priority="P1",
        delivery_semantics="AT_MOST_ONCE",
        payload=_sample_p1_payload(1),
    )
    assert await repo.enqueue_outbox(it, t0) == 1
    assert await repo.enqueue_outbox(it, t0) is None

    # All 8 commands
    macro_repo = InMemoryMacroRepository()
    await macro_repo.save_state_board(
        MacroStateBoard(
            board_scope="us_equity",
            snapshot_version=1,
            net_bias="RISK_OFF",
            dominant_narrative="通胀超预期压制科技股估值。",
            updated_at_utc=t0,
        )
    )
    istore = InMemoryBotInteractionStore()
    istore.recommendations[55] = {
        "rec_id": 55,
        "symbol": "NVDA",
        "direction": "LONG",
        "entry_ref_price": 135.0,
        "user_feedback": "UNRESPONDED",
    }
    auth = AdminAuthGuard(admin_chat_id=123456, clock=clock, event_bus=bus)
    router = AdminCommandRouter(
        auth=auth,
        event_bus=bus,
        mute_controller=MuteController(clock),
        clock=clock,
        macro_repo=macro_repo,
        interaction_store=istore,
        watchlist_symbols=["SPY", "NVDA"],
    )

    assert "RISK_OFF" in (await router.dispatch(123456, "/macro", [])).text_html
    assert "正在扫描" in (await router.dispatch(123456, "/analyze", ["NVDA", "--force"])).text_html
    assert q_ev013.qsize() == 1
    assert "正在扫描中" in (await router.dispatch(123456, "/analyze", ["NVDA"])).text_html
    # Friendly alias mapping: Amazon -> AMZN, nq -> NQ, sp500 -> ES
    amzn_res = await router.dispatch(123456, "/analyze", ["Amazon"])
    assert "AMZN" in amzn_res.text_html
    nq_res = await router.dispatch(123456, "/analyze", ["nq"])
    assert "NQ" in nq_res.text_html
    es_res = await router.dispatch(123456, "/analyze", ["sp500"])
    assert "ES" in es_res.text_html
    assert "无活跃监控持仓" in (await router.dispatch(123456, "/positions", [])).text_html
    assert "7D" in (await router.dispatch(123456, "/review", ["7d"])).text_html
    assert "P2-RED" in (await router.dispatch(123456, "/mute", ["4h"])).text_html
    assert "PostgreSQL" in (await router.dispatch(123456, "/health", [])).text_html
    assert "NVDA" in (await router.dispatch(123456, "/watchlist", [])).text_html
    log_res = await router.dispatch(123456, "/log", ["55", "entered", "135.20"])
    assert "ENTERED" in log_res.text_html and "135.20" in log_res.text_html
    assert q_ev009.qsize() == 1
    assert istore.recommendations[55]["user_feedback"] == "ENTERED"


async def test_live_ux_fixes_non_us_filter_sentence_trim_and_bot_url_redaction() -> None:
    """Regression guard for real Telegram test findings (Canada NFP, sentence cut, token URL scrub)."""
    from src.core.logging import redact_secrets
    from src.macro.extractor import DeterministicRuleMacroExtractor, smart_summarize_sentence

    ext = DeterministicRuleMacroExtractor()
    t0 = datetime(2026, 11, 26, 14, 0, tzinfo=UTC)

    # 1. Canada NFP & Brazil speech must NOT pollute US macro board as high-impact events
    ev_ca = await ext.extract("加拿大9月非农就业人数环比增加9700人。", "FinanceNewsDaily", t0, ["us_equity"])
    assert ev_ca.is_market_relevant is False
    ev_br = await ext.extract(
        "重要 11-26 21:13 巴西副总统阿尔克明:(就美国拟议关税表示)对于航空工业这一战略性行业不征收关税已成惯例。",
        "fnnew",
        t0,
        ["us_equity"],
    )
    assert ev_br.is_market_relevant is False

    # 2. Sentence-boundary summarizer never cuts mid-phrase
    long_news = "美国10月核心PCE同比上涨3.3%，高于市场预期的3.1%。美联储官员随后表示短期内将维持高利率以遏制粘性通胀。"
    trimmed = smart_summarize_sentence(long_news, max_len=45)
    assert trimmed.endswith("。")

    # 3. Bot URL `bot<id>:<token>` is fully scrubbed in JSON logs
    raw_url = "HTTP Request: POST https://api.telegram.org/bot1234567890:AAFakeTestTokenForRedactionCheck12345/getUpdates"
    scrubbed = redact_secrets(raw_url)
    assert "1234567890" not in scrubbed and "AAFake" not in scrubbed and "***REDACTED***" in scrubbed
