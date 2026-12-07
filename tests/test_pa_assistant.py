"""Unit tests for Friday-style Deep Al Brooks PA Assistant & 112-Card Full-Text Retrieval."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from src.core.clock import SimulatedClock
from src.core.event_bus import InProcessEventBus
from src.delivery.callbacks import AdminAuthGuard
from src.delivery.commands import AdminCommandRouter
from src.delivery.outbox_dispatcher import MuteController
from src.knowledge.models import ContextFingerprint
from src.knowledge.router import KnowledgeRouter
from src.pa_assistant import (
    FridayPAAssistant,
    _CitedCardRef,
    _FridayConceptAnswer,
    _FridayConditionalPlan,
    _FridayScreenshotAnswer,
    _FridayStockChartVerdict,
    _FridayStockQuestionAnswer,
    _FridayStockSetupPlan,
    _VisualCardSelection,
    extract_symbol_from_question,
    pack_cards_for_prompt,
)
from src.schemas import BPAStructureSnapshot, BarFeature, ChannelFit
from src.validator import AlBrooksHardValidator, load_valid_rule_ids

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class _FakePARunner:
    """Deterministic fake Gemini structured runner capturing prompts & inputs for strict assertions."""

    def __init__(self, responses: dict[type, Any]):
        self.responses = responses
        self.calls: list[dict[str, Any]] = []

    async def run_structured(
        self,
        *,
        system_instruction: str,
        inputs: list[dict[str, Any]] | str,
        schema_cls: type,
        run_id: str | None = None,
    ):
        self.calls.append(
            {
                "system_instruction": system_instruction,
                "inputs": inputs,
                "schema_cls": schema_cls,
                "run_id": run_id,
            }
        )
        return self.responses[schema_cls], "gemini-3.5-flash-lite", 420


def _make_dummy_snapshot(is_barbwire: bool = False) -> BPAStructureSnapshot:
    b0 = BarFeature(
        bar_idx=100,
        label="B0",
        open=147.2,
        high=148.5,
        low=146.9,
        close=148.1,
        body_ratio=0.56,
        close_pos=0.75,
        rel_size_atr=0.80,
        overlap_prev=0.65,
        is_bull=True,
        is_doji=False,
    )
    ch = ChannelFit(
        window_bars=30,
        start_idx=70,
        end_idx=100,
        slope_per_bar=0.05,
        normalized_slope=0.025,
        upper_start=151.0,
        upper_end=152.0,
        lower_start=144.0,
        lower_end=145.0,
        width_in_atr=3.5,
        upper_touches=2,
        lower_touches=2,
        avg_overlap_ratio=0.6,
        pullback_depth_ratio=0.5,
        ema20_side_ratio=0.55,
        classification="TRADING_RANGE",
    )
    return BPAStructureSnapshot(
        symbol="NVDA",
        htf_timeframe="1D",
        ltf_timeframe="1H",
        as_of_iso="2026-11-24T21:00:00Z",
        current_price=148.1,
        atr_20_ltf=2.0,
        atr_20_htf=4.5,
        ema20_ltf=147.0,
        ema20_htf=138.2,
        htf_market_cycle="BROAD_BULL_CHANNEL",
        ltf_market_cycle="TRADING_RANGE",
        always_in="NEUTRAL",
        is_barbwire=is_barbwire,
        is_mag_20_gap_bar=False,
        has_trendline_break=True,
        range_high=152.0,
        range_low=145.0,
        range_position_pct=0.44,
        active_channel=ch,
        pb_50_price=148.41,
        major_hl_price=145.47,
        major_lh_price=166.18,
        recent_bars=[b0],
    )


def test_knowledge_router_fulltext_search_and_catalog():
    router = KnowledgeRouter(PROJECT_ROOT)
    catalog = router.build_compact_catalog_text()
    assert len(catalog.splitlines()) >= 100
    assert "CARD-08-01" in catalog
    assert "CARD-11-01" in catalog

    # Bilingual PA concept search: Close Gap / 收盘价缺口 -> must hit Chapter 11 Gaps cards
    gap_cards = router.search_by_query("请问PA里的收盘价缺口是什么？", max_cards=5)
    assert len(gap_cards) >= 3
    assert any(c.card_id.startswith("CARD-11-") for c in gap_cards)
    assert all(len(c.full_markdown) > 200 for c in gap_cards)

    # Anti-confirmation-bias auto-pairing when loading ENTRY card by ID
    paired = router.load_cards_by_ids(["CARD-08-01"], include_trap_pair=True, max_cards=4)
    assert len(paired) >= 2
    assert any(c.role in ("TRAP_WARNING", "DISCRIMINATOR") for c in paired)

    packed = pack_cards_for_prompt(paired, max_total_chars=12_000)
    assert "三不原则" in packed or "80-20" in packed or "1/3" in packed
    assert not packed.startswith("---")


def test_friday_stock_analysis_clean_room_and_layer3_downgrade(tmp_path: Path):
    router = KnowledgeRouter(PROJECT_ROOT)
    rules_file = PROJECT_ROOT / "rules" / "al_brooks_core.md"
    validator = AlBrooksHardValidator(valid_rule_ids=load_valid_rule_ids(rules_file))

    fake_png = tmp_path / "1h.png"
    fake_png.write_bytes(b"\x89PNG\r\n\x1a\nfake")

    snap = _make_dummy_snapshot(is_barbwire=True)  # Barbwire MUST force Layer-3 downgrade!
    fp = ContextFingerprint(
        operating_mode="STAGE2_1H_DRILLDOWN",
        market_cycle=snap.ltf_market_cycle,
        htf_market_cycle=snap.htf_market_cycle,
        candidate_patterns=["DOUBLE_BOTTOM"],
        active_flags=["EVAL_SIGNAL_BAR", "PRE_ENTRY_TRAP_CHECK"],
    )
    bundle = router.route(fp)

    # Fake Gemini tries to issue a LONG despite Barbwire -> Layer-3 must downgrade to WAIT!
    fake_verdict = _FridayStockChartVerdict(
        verdict_action="LONG",
        one_line_verdict_zh="日线宽多回调，1H 在 148 附近出现阳线，测试回踩企稳。",
        chart_facts_zh="左侧日线自 166.18 回落至 148.10 附近，1H 处于 145–152 震荡区间内整理，末端紧贴 EMA20。",
        brooks_breakdown=[
            "位置与 80-20 惯性：价格位于 TR 中部，按 80% 假突破统计规律不应盲目追多（p.8, p.199）。",
            "信号 K 与重叠度：末端阳线实体刚过 50% 但与前柱高度重叠，缺乏干净下影承接（p.3-4）。",
            "二次确认要求：需等待回踩 145.47 形成双底强阳再考虑第二入场点（p.8）。",
        ],
        setup_plan=_FridayStockSetupPlan(
            setup_name="H2 Pullback",
            entry_type="STOP",
            entry_price=148.6,
            entry_zone_low=148.4,
            entry_zone_high=148.8,
            stop_loss=145.4,
            take_profit_1=155.0,
            invalidation_condition_zh="1H 收盘跌破 145.40",
        ),
        bull_trigger_zh="等脱离铁丝网并收出强阳突破 152.00 后回踩守住。",
        bear_trigger_zh="冲高 152.00 假突破收长上影空 K 后做第二入场。",
        discipline_note_zh="铁丝网与区间中部不追单，止损按结构位反推。",
        matched_rule_ids=["BPA-CTX-001"],
        cited_cards=[_CitedCardRef(card_id="CARD-08-04", source_pages="p.8")],
    )
    runner = _FakePARunner({_FridayStockChartVerdict: fake_verdict})
    assistant = FridayPAAssistant(
        api_key="test-key",
        knowledge_router=router,
        validator=validator,
        runner=runner,  # type: ignore[arg-type]
    )

    secret_macro = "MACRO_SENTINEL_PCE_3.3_RISK_OFF"
    res = asyncio.run(
        assistant.analyze_stock_charts(
            symbol="NVDA",
            run_id="run-test-01",
            snapshot_1d=snap,
            snapshot_1h=snap,
            stage1_status="BLOCKED_TRAP",
            stage1_reason="Barbwire",
            forbidden_directions=[],
            chart_paths={"1h_drill": fake_png},
            knowledge_bundle=bundle,
            macro_overlay_line_zh=secret_macro,
        )
    )

    # 1. Clean-Room Node-B assertion: macro text NEVER leaked into Gemini prompt
    sent_sys = runner.calls[0]["system_instruction"]
    sent_txt = runner.calls[0]["inputs"][0]["text"]
    assert secret_macro not in sent_sys
    assert secret_macro not in sent_txt
    # Deep card Markdown WAS injected into Gemini prompt
    assert "笔记卡片 CARD-" in sent_sys

    # 2. Layer-3 Hard Validator downgraded Barbwire LONG -> WAIT
    assert res.verdict_action == "WAIT"
    assert res.validator_downgraded is True
    assert any("BPA-NEV-001" in msg for msg in res.validator_issues)

    # 3. Clean upright Friday-style card (macro appended only post-freeze, zero italics, zero boilerplate)
    assert "⏸️ 观望等待（WAIT）" in res.html_card
    assert secret_macro in res.html_card
    assert "<i>" not in res.html_card
    assert "深度分析" not in res.html_card
    assert "[机会]" not in res.html_card


def test_friday_screenshot_qa_and_text_qa_and_ask_command():
    router = KnowledgeRouter(PROJECT_ROOT)
    runner = _FakePARunner(
        {
            _VisualCardSelection: _VisualCardSelection(
                mode="targeted_question",
                detected_symbol_tf="NVDA 5m",
                visual_cycle_summary="上涨趋势回调回补收盘价缺口",
                selected_card_ids=["CARD-11-01", "CARD-11-02", "CARD-08-04"],
            ),
            _FridayScreenshotAnswer: _FridayScreenshotAnswer(
                mode="targeted_question",
                headline_zh="回补的是左侧箭头处向上跳空留下的多头收盘价缺口（Close Gap）。",
                chart_facts_zh="价格先向上跳空拉升，高位见顶回落后K线实体覆盖了前收与次开之间的缺口带，随后收出强阳止跌。",
                analysis_points=[
                    "缺口性质：强趋势中的顺势缺口回补后收在缺口上方，原阻力转化为支撑（p.14-16）。",
                    "反证提醒：若回补后实体直接收在缺口下方，缺口转为阻力、多头结构转弱（p.16）。",
                    "背景优先：震荡区间内约八成小缺口会被回补，不可机械拿缺口当止盈目标（p.8, p.14）。",
                ],
                action_or_triggers_zh="回补后收强阳且不破缺口下沿，等下一根顺势突破强阳高点或第二入场；若收破下沿则放弃做多。",
                discipline_zh="缺口不是独立入场信号，必须叠加信号 K 与跟随柱确认。",
                cited_pages_summary="p.8 / p.14-16",
            ),
            _FridayConceptAnswer: _FridayConceptAnswer(
                topic_zh="收盘价缺口（Close Gap）",
                definition_zh="前一根 K 线收盘价与后一根 K 线开盘价之间的无成交区间；如前收 100、次开 102，100–102 即为收盘价缺口。",
                identification_points=[
                    "结合 ATR 与近期波幅衡量缺口大小，不能只看绝对点数（p.14）。",
                    "观察缺口是否顺着大周期趋势方向，以及随后实体是否回补（p.15）。",
                ],
                scenario_logic=[
                    "震荡区间（TR）内小缺口大概率回补，多属噪声（p.14）。",
                    "强趋势顺势缺口不回补代表强动能延续；趋势末端大缺口常为衰竭陷阱（p.16）。",
                ],
                pitfalls_zh="切忌把缺口机械当成必补磁体或直接逆势挂单，缺口本身不是入场扳机（p.8, p.15）。",
                cited_pages_summary="p.8 / p.14-16",
            ),
        }
    )
    assistant = FridayPAAssistant(
        api_key="test-key",
        knowledge_router=router,
        runner=runner,  # type: ignore[arg-type]
    )

    photo_html = asyncio.run(
        assistant.analyze_uploaded_chart(
            image_bytes=b"\xff\xd8\xff\xe0fakejpg",
            mime_type="image/jpeg",
            user_caption="这个图中回补了哪个收盘价缺口",
        )
    )
    assert "🔍 看图精答" in photo_html
    assert "多头收盘价缺口" in photo_html
    assert "<i>" not in photo_html
    assert "AI 回答仅用于学习交流" not in photo_html
    # Verify Pass-2 received actual Chapter 11 full Markdown!
    assert "CARD-11-01" in runner.calls[1]["system_instruction"]

    qa_html = asyncio.run(assistant.answer_pa_question("请问PA里的收盘价缺口是什么？"))
    assert "收盘价缺口" in qa_html
    assert "识别重点" in qa_html
    assert "分场景逻辑" in qa_html
    assert "<blockquote><b>误区与陷阱</b>：" in qa_html
    assert "<i>" not in qa_html

    # Verify `/ask` command wiring + admin whitelist
    clock = SimulatedClock(datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc))
    auth = AdminAuthGuard(admin_chat_id=12345, clock=clock)
    cmd_router = AdminCommandRouter(
        auth=auth,
        event_bus=InProcessEventBus(),
        mute_controller=MuteController(clock),
        clock=clock,
        qa_handler=assistant.answer_pa_question,
    )
    blocked = asyncio.run(cmd_router.dispatch(99999, "/ask", ["什么是缺口"]))
    assert blocked.authorized is False

    ok = asyncio.run(cmd_router.dispatch(12345, "/ask", ["什么是收盘价缺口"]))
    assert ok.authorized is True
    assert ok.deferred_html_coro is not None
    deferred_res = asyncio.run(ok.deferred_html_coro())
    assert "收盘价缺口" in deferred_res


def test_stock_specific_pa_question_detection_and_grounded_answer(tmp_path: Path):
    import json

    assert extract_symbol_from_question("sndk上一个做多时机是什么时候", {"NVDA", "SNDK"}) == "SNDK"
    assert extract_symbol_from_question("英伟达现在算不算假突破？", {"NVDA"}) == "NVDA"
    assert extract_symbol_from_question("请问PA里的FBO和MTR有什么区别？", {"NVDA", "SNDK"}) is None
    assert extract_symbol_from_question("EMA20和TR中部为什么不能追？", {"NVDA"}) is None

    router = KnowledgeRouter(PROJECT_ROOT)
    runner = _FakePARunner(
        {
            _FridayStockQuestionAnswer: _FridayStockQuestionAnswer(
                direct_answer_zh="SNDK 目前处于 `Always In Short` 通道，上一个底部反转做多时机出现在 11月25日（下探 67.02 收 73.61）及 11月27日强阳跟随柱（收 85.36）。",
                evidence_points=[
                    "11-25 经历连续暴跌后收出长下影阳线，下影占整根 K 线超 1/2 且收在高位，属抛售高潮买入信号 K（p.4）。",
                    "11-27 跳空高开收光头大阳 85.36，未退化为十字星或内包线，完成有效跟随柱（FT）确认（p.3-4, p.8）。",
                ],
                current_takeaway_zh="截至 12-01 收盘 93.87 已逼近日线前阻 94.5–99.0，短线不追高，等回踩守住 85 一线再看第二入场点（p.8）。",
                cited_pages_summary="p.3-4 / p.8",
            )
        }
    )

    async def _fake_stock_ctx(sym: str):
        return {
            "header_meta_zh": "截至 2026-12-01 收盘 93.87 ｜ 日线EMA20 105.20",
            "bars_prompt_text": "2026-11-25 | 阳 O:71.32 H:73.77 L:67.02 C:73.61",
            "chart_paths": [],
            "routed_cards": [],
        }

    audit_file = tmp_path / "pa_card_audit.jsonl"
    assistant = FridayPAAssistant(
        api_key="test-key",
        knowledge_router=router,
        runner=runner,  # type: ignore[arg-type]
        stock_context_provider=_fake_stock_ctx,
        known_symbols_provider=lambda: {"SNDK", "NVDA"},
        audit_log_path=audit_file,
    )
    html = asyncio.run(assistant.answer_pa_question("sndk上一个做多时机是什么时候"))
    assert "🎯 <b>SNDK · 实盘 PA 精答</b>" in html
    assert "11月25日" in html
    assert "识别重点" not in html
    assert "分场景逻辑" not in html
    assert "<i>" not in html
    # Zero distracting page citations or raw backticks in Telegram output
    assert "p.4" not in html
    assert "p.3-4" not in html
    assert "p.8" not in html
    assert "笔记依据" not in html
    assert "`" not in html
    # Backend audit log records full routed cards & cited pages cleanly
    assert audit_file.exists()
    rec = json.loads(audit_file.read_text(encoding="utf-8").strip().splitlines()[0])
    assert rec["flow"] == "stock_qa"
    assert rec["symbol"] == "SNDK"
    assert len(rec["routed_cards"]) >= 2
    assert rec["cited_pages_summary"] == "p.3-4 / p.8"


def test_val005_not_blocking_repair_loop_conditional_tier_and_scan_intent(tmp_path: Path):
    """Verify VAL-005 no longer falsely downgrades valid setups, 1-round repair works, CONDITIONAL renders & /scan routes."""
    from src.main import TradingBotApplication

    router = KnowledgeRouter(PROJECT_ROOT)
    rules_file = PROJECT_ROOT / "rules" / "al_brooks_core.md"
    validator = AlBrooksHardValidator(valid_rule_ids=load_valid_rule_ids(rules_file))

    fake_png = tmp_path / "1h.png"
    fake_png.write_bytes(b"\x89PNG\r\n\x1a\nfake")
    snap = _make_dummy_snapshot(is_barbwire=False)
    # Place price near TR bottom (not mid-range) so a clean LONG setup passes Layer-3
    b0_ok = snap.recent_bars[0].model_copy(
        update={"open": 145.3, "high": 146.4, "low": 144.9, "close": 146.2}
    )
    snap = snap.model_copy(
        update={
            "current_price": 146.2,
            "range_position_pct": 0.17,
            "ltf_market_cycle": "BROAD_BULL_CHANNEL",
            "always_in": "ALWAYS_IN_LONG",
            "recent_bars": [b0_ok],
        }
    )
    bundle = router.route(
        ContextFingerprint(
            operating_mode="STAGE2_1H_DRILLDOWN",
            market_cycle="BROAD_BULL_CHANNEL",
            htf_market_cycle="BROAD_BULL_CHANNEL",
            candidate_patterns=["DOUBLE_BOTTOM"],
            active_flags=["EVAL_SIGNAL_BAR"],
        )
    )

    # Sequence runner: Attempt 1 fails net R:R (~1.1R) + has unknown rule IDs (VAL-005);
    # Attempt 2 repairs TP1 to a valid >1.8R magnet target and MUST PASS despite unknown rule IDs!
    class _SeqRunner:
        def __init__(self, seq):
            self.seq = list(seq)
            self.calls = []

        async def run_structured(self, *, system_instruction, inputs, schema_cls, run_id=None):
            self.calls.append(inputs[0]["text"] if isinstance(inputs, list) else inputs)
            return self.seq.pop(0), "gemini-3.5-flash-lite", 300

    attempt1 = _FridayStockChartVerdict(
        verdict_action="LONG",
        one_line_verdict_zh="日线多头回踩，1H双底做多。",
        chart_facts_zh="1D宽多通道回踩EMA20，1H底部企稳收阳。",
        brooks_breakdown=["双底结构清晰，下影承接充分。", "第二入场点胜率较高。"],
        setup_plan=_FridayStockSetupPlan(
            setup_name="DB H2",
            entry_type="STOP",
            entry_price=146.5,
            entry_zone_low=146.3,
            entry_zone_high=146.7,
            stop_loss=144.5,
            take_profit_1=148.6,  # Only ~1.05R -> triggers 1-round repair!
            invalidation_condition_zh="收盘跌破144.50",
        ),
        discipline_note_zh="按结构位设止损。",
        matched_rule_ids=["BPA-MADEUP-999"],  # VAL-005 typo must NOT block!
    )
    attempt2 = attempt1.model_copy(
        update={
            "setup_plan": _FridayStockSetupPlan(
                setup_name="DB H2",
                entry_type="STOP",
                entry_price=146.5,
                entry_zone_low=146.3,
                entry_zone_high=146.7,
                stop_loss=144.5,
                take_profit_1=151.0,  # ~2.2R -> passes cleanly!
                invalidation_condition_zh="收盘跌破144.50",
            )
        }
    )
    seq_runner = _SeqRunner([attempt1, attempt2])
    assistant = FridayPAAssistant(
        api_key="test-key",
        knowledge_router=router,
        validator=validator,
        runner=seq_runner,  # type: ignore[arg-type]
    )
    res = asyncio.run(
        assistant.analyze_stock_charts(
            symbol="AAPL",
            run_id="run-repair-01",
            snapshot_1d=snap,
            snapshot_1h=snap,
            stage1_status="CANDIDATE_ACTIVE",
            stage1_reason="EMA20_TOUCH",
            forbidden_directions=[],
            chart_paths={"1h_drill": fake_png},
            knowledge_bundle=bundle,
        )
    )
    assert len(seq_runner.calls) == 2
    assert "硬校验反馈" in seq_runner.calls[1]
    assert res.verdict_action == "LONG"
    assert res.validator_downgraded is False
    assert "🟢 顺势做多机会（LONG）" in res.html_card

    # Test CONDITIONAL tier rendering + valid geometry
    cond_verdict = _FridayStockChartVerdict(
        verdict_action="CONDITIONAL",
        one_line_verdict_zh="日线回踩EMA20构筑H3，等1H突破前高即触发条件埋伏做多。",
        chart_facts_zh="1D多头宽通道贴近EMA20，1H末端收内包小阳待突破。",
        brooks_breakdown=["价格回踩日线EMA20支撑带，具备顺势第二入场背景。", "等突破前高1 tick挂Stop Order可过滤十字星噪音。"],
        conditional_plan=_FridayConditionalPlan(
            direction="LONG",
            setup_name="H3 均线回踩埋伏",
            trigger_condition_zh="1H 强阳突破 147.20 上方 1 tick 触发",
            trigger_price=147.2,
            invalidation_level=145.0,
            target_1=151.8,
            target_2=154.0,
        ),
        discipline_note_zh="未触价绝不提前进场，按结构位反推止损。",
    )
    cond_assistant = FridayPAAssistant(
        api_key="test-key",
        knowledge_router=router,
        validator=validator,
        runner=_FakePARunner({_FridayStockChartVerdict: cond_verdict}),  # type: ignore[arg-type]
    )
    res_cond = asyncio.run(
        cond_assistant.analyze_stock_charts(
            symbol="AAPL",
            run_id="run-cond-01",
            snapshot_1d=snap,
            snapshot_1h=snap,
            stage1_status="CANDIDATE_ACTIVE",
            stage1_reason="EMA20_TOUCH",
            forbidden_directions=[],
            chart_paths={"1h_drill": fake_png},
            knowledge_bundle=bundle,
        )
    )
    assert res_cond.verdict_action == "CONDITIONAL"
    assert "⚡ 条件埋伏做多（待触发）" in res_cond.html_card
    assert "147.20" in res_cond.html_card

    # Test natural-language watchlist scan intent & /scan command routing
    assert TradingBotApplication._is_watchlist_scan_intent("我的观察list里没有能入场的吗") is True
    assert TradingBotApplication._is_watchlist_scan_intent("帮我扫描一下自选股有哪些机会") is True
    assert TradingBotApplication._is_watchlist_scan_intent("请问PA里的收盘价缺口是什么？") is False

    clock = SimulatedClock(datetime(2026, 12, 2, 8, 0, tzinfo=timezone.utc))
    cmd_router = AdminCommandRouter(
        auth=AdminAuthGuard(admin_chat_id=12345, clock=clock),
        event_bus=InProcessEventBus(),
        mute_controller=MuteController(clock),
        clock=clock,
        scan_handler=lambda: asyncio.sleep(0, result="📡 SCAN_OK"),
    )
    scan_resp = asyncio.run(cmd_router.dispatch(12345, "/scan", []))
    assert scan_resp.authorized is True
    assert scan_resp.deferred_html_coro is not None
    assert asyncio.run(scan_resp.deferred_html_coro()) == "📡 SCAN_OK"


def test_broad_channel_always_in_and_downgrade_consistency_and_audit_log(tmp_path: Path):
    """Verify D1 (Broad Channel NEUTRAL vs 3-bar thrust), D3 (downgrade WAIT prose), and D6/D7 (hidden CARD IDs & audit JSONL)."""
    import json
    from datetime import timedelta

    import pandas as pd

    from src.bpa_engine import _infer_always_in

    t0 = datetime(2026, 12, 1, 14, 30, tzinfo=timezone.utc)
    base_rows = [(100.0 - i * 0.2, 101.0 - i * 0.2, 99.0 - i * 0.2, 99.8 - i * 0.2) for i in range(25)]
    mixed_rows = base_rows + [(94.5, 95.6, 94.0, 95.1), (95.1, 95.8, 94.3, 94.8), (94.8, 95.2, 94.1, 94.5)]
    df_mixed = pd.DataFrame(
        [
            {"timestamp": t0 + timedelta(hours=i), "open": o, "high": h, "low": l, "close": c, "volume": 1000.0}
            for i, (o, h, l, c) in enumerate(mixed_rows)
        ]
    )
    ch_broad_bear = ChannelFit(
        window_bars=25,
        start_idx=0,
        end_idx=24,
        slope_per_bar=-0.2,
        normalized_slope=-0.05,
        upper_start=102.0,
        upper_end=97.0,
        lower_start=98.0,
        lower_end=93.0,
        width_in_atr=4.2,
        upper_touches=3,
        lower_touches=3,
        avg_overlap_ratio=0.45,
        pullback_depth_ratio=0.60,
        ema20_side_ratio=0.35,
        classification="BROAD_BEAR_CHANNEL",
    )
    # D1: Broad Bear Channel without 3-bar consecutive bear thrust -> NEUTRAL (not ALWAYS_IN_SHORT)
    assert _infer_always_in(ch_broad_bear, df_mixed, df_mixed["close"].ewm(span=20, adjust=False).mean()) == "NEUTRAL"

    # D1: Broad Bear Channel WITH 3 consecutive strong bear trend bars below EMA20 -> ALWAYS_IN_SHORT
    thrust_rows = base_rows + [(95.0, 95.2, 93.0, 93.2), (93.2, 93.4, 91.0, 91.2), (91.2, 91.4, 89.0, 89.1)]
    df_thrust = pd.DataFrame(
        [
            {"timestamp": t0 + timedelta(hours=i), "open": o, "high": h, "low": l, "close": c, "volume": 1000.0}
            for i, (o, h, l, c) in enumerate(thrust_rows)
        ]
    )
    assert (
        _infer_always_in(ch_broad_bear, df_thrust, df_thrust["close"].ewm(span=20, adjust=False).mean())
        == "ALWAYS_IN_SHORT"
    )

    # D3 + D6 + D7: Downgraded WAIT card must NOT keep stale "直接入场" prose, must NOT leak CARD-, and must write full backend audit JSONL
    router = KnowledgeRouter(PROJECT_ROOT)
    rules_file = PROJECT_ROOT / "rules" / "al_brooks_core.md"
    validator = AlBrooksHardValidator(valid_rule_ids=load_valid_rule_ids(rules_file))
    audit_file = tmp_path / "pa_card_audit.jsonl"
    fake_png = tmp_path / "1h.png"
    fake_png.write_bytes(b"\x89PNG\r\n\x1a\nfake")

    snap = _make_dummy_snapshot(is_barbwire=True)
    fp = ContextFingerprint(
        operating_mode="STAGE2_1H_DRILLDOWN",
        market_cycle="BROAD_BEAR_CHANNEL",
        htf_market_cycle="BROAD_BEAR_CHANNEL",
        active_flags=["NEAR_50PCT_PB"],
    )
    bundle = router.route(fp)
    stale_verdict = _FridayStockChartVerdict(
        verdict_action="SHORT",
        one_line_verdict_zh="1D宽熊通道配合L2反弹，契合顺势做空标准，直接入场主攻下行空间。",
        chart_facts_zh="1D 处于宽熊通道，1H 在区间中部铁丝网区域测试均线受阻。",
        brooks_breakdown=[
            "日线宽熊通道内双边博弈明显，不可混淆为持续 Always-In-Short。",
            "1H 末端形成铁丝网重叠结构，需严守红线等待突破。",
        ],
        setup_plan=_FridayStockSetupPlan(
            setup_name="L2 Bear Flag",
            entry_type="STOP",
            entry_price=147.8,
            entry_zone_low=147.6,
            entry_zone_high=148.0,
            stop_loss=150.5,
            take_profit_1=143.0,
            invalidation_condition_zh="1H 收盘站上 150.50",
        ),
        bull_trigger_zh="等强阳站上 152.00。",
        bear_trigger_zh="等脱离铁丝网有效跌破 145.00。",
        discipline_note_zh="铁丝网绝不强行追单。",
        matched_rule_ids=["BPA-CTX-001"],
        cited_cards=[
            _CitedCardRef(card_id="CARD-46-01", source_pages="p.174-176"),
            _CitedCardRef(card_id="CARD-99-99", source_pages="p.999"),
        ],
    )
    assistant = FridayPAAssistant(
        api_key="test-key",
        knowledge_router=router,
        validator=validator,
        runner=_FakePARunner({_FridayStockChartVerdict: stale_verdict}),  # type: ignore[arg-type]
        audit_log_path=audit_file,
    )
    res = asyncio.run(
        assistant.analyze_stock_charts(
            symbol="SPY",
            run_id="run-downgrade-01",
            snapshot_1d=snap,
            snapshot_1h=snap,
            stage1_status="BLOCKED_TRAP",
            stage1_reason="Barbwire",
            forbidden_directions=[],
            chart_paths={"1h_drill": fake_png},
            knowledge_bundle=bundle,
        )
    )
    assert res.verdict_action == "WAIT"
    assert res.validator_downgraded is True
    assert "直接入场" not in res.html_card
    assert "已强制降级为观望等待" in res.html_card
    assert "CARD-" not in res.html_card

    # Verify backend audit JSONL recorded rich traceability silently
    lines = audit_file.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    rec = json.loads(lines[0])
    assert rec["proposed_action"] == "SHORT"
    assert rec["verdict_action"] == "WAIT"
    assert rec["validator_downgraded"] is True
    assert "CARD-46-01" in rec["valid_cited_card_ids"]
    assert "CARD-99-99" in rec["invalid_cited_card_ids"]
    assert len(rec["routed_card_ids"]) >= 1



