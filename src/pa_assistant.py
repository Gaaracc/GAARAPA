"""Friday-Style Deep Al Brooks PA Multimodal & Note-Card Reasoning Engine.

Unifies all three Telegram PA experiences on top of the user's 112 lossless
Al Brooks atomic cards (`knowledge/cards/`) and Gemini Interactions API:
1. `/analyze <SYM>` — Clean-Room Node-B 4-scale chart vision + routed full card
   bodies + deterministic Layer-3 hard validation + post-freeze Node-C macro note.
2. Direct Chart Screenshot Upload (Photo + optional caption) — 2-stage vision
   card-catalog selection over all 112 cards -> deep Friday-style chart breakdown
   or completed-trade postmortem review.
3. Direct PA Concept / Strategy Text Q&A — 0-Token bilingual full-text retrieval
   over all 112 cards -> crisp Friday-style concept explanation grounded strictly
   in the user's 228-page study notes with page citations.

Design invariants:
- Clean-Room Node-B: zero Telegram/macro text ever enters stock PA vision calls.
- Write It Twice: actionable LONG/SHORT setups from `/analyze` MUST pass
  `AlBrooksHardValidator`; any violation auto-downgrades to WAIT with reason.
- Zero boilerplate, zero truncated card-title dumps, zero `<i>` italic Chinese.
- Human Gatekeeper: NEVER outputs auto-order / auto-SL / auto-TP phrasing.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Literal, Optional

from pydantic import BaseModel, Field

from src.annotation_cache import (
    AnnotationAuditLogger,
    AnnotationStageCache,
    compute_pass1_cache_key,
    compute_pass2_cache_key,
    compute_selected_cards_hash,
    compute_verifier_cache_key,
)
from src.chart_protocol import (
    AnnotationProposalBatch,
    ClaimedPatternRef,
    StandardizedBarWindow,
    VerifiedAnnotation,
    VerifiedStructureRegistry,
)
from src.core.budget import BudgetExceededError, BudgetGuard
from src.core.clock import Clock, SystemClock
from src.delivery.formatter import escape_html
from src.knowledge.models import KnowledgeBundle, LoadedCard
from src.knowledge.router import KnowledgeRouter
from src.schemas import (
    BPAStructureSnapshot,
    CardCitation,
    FrozenPurePASetup,
    PurePASetup,
    PurePASetupV22,
    compute_frozen_pa_sha256,
)
from src.storage.repositories import LLMUsageEntry, TradingRepository
from src.structure_verifier import (
    VERIFIER_RULES_VERSION,
    VerificationBatchResult,
    VerifierRuleConfig,
    enforce_direction_consistency,
    verify_proposal_batch,
)
from src.validator import AlBrooksHardValidator, format_expected_vs_saw

logger = logging.getLogger(__name__)

_CYCLE_ZH: dict[str, str] = {
    "SPIKE_BULL": "多头强突破",
    "TIGHT_BULL_CHANNEL": "多头窄通道",
    "BROAD_BULL_CHANNEL": "多头宽通道",
    "TRADING_RANGE": "震荡区间",
    "BROAD_BEAR_CHANNEL": "空头宽通道",
    "TIGHT_BEAR_CHANNEL": "空头窄通道",
    "SPIKE_BEAR": "空头强突破",
    "UNCERTAIN": "结构未定",
}


def _cycle_zh(code: str) -> str:
    return _CYCLE_ZH.get(code, code)


# ---------------------------------------------------------------------------
# Structured Output Schemas (Gemini Interactions API strict JSON)
# ---------------------------------------------------------------------------


class _CitedCardRef(BaseModel):
    card_id: str = Field(..., min_length=4, max_length=32)
    source_pages: str = Field(..., min_length=1, max_length=24)


class _FridayStockSetupPlan(BaseModel):
    setup_name: str = Field(..., min_length=2, max_length=80)
    entry_type: Literal["STOP", "LIMIT", "MARKET"] = "STOP"
    entry_price: float = Field(..., gt=0)
    entry_zone_low: float = Field(..., gt=0)
    entry_zone_high: float = Field(..., gt=0)
    stop_loss: float = Field(..., gt=0)
    take_profit_1: float = Field(..., gt=0)
    take_profit_2: Optional[float] = Field(default=None, gt=0)
    invalidation_condition_zh: str = Field(..., min_length=4, max_length=140)


class _FridayConditionalPlan(BaseModel):
    """Actionable stop-order ambush plan when price is in a key HTF zone awaiting 1 trigger bar."""

    direction: Literal["LONG", "SHORT"]
    setup_name: str = Field(..., min_length=2, max_length=80)
    trigger_condition_zh: str = Field(
        ...,
        min_length=6,
        max_length=180,
        description="精确触发条件，例如：1H 强阳突破前高 352.40 上方 1 tick 触发，或收破 156.00 强阴确认。",
    )
    trigger_price: float = Field(..., gt=0)
    invalidation_level: float = Field(..., gt=0)
    target_1: float = Field(..., gt=0)
    target_2: Optional[float] = Field(default=None, gt=0)


class _FridayStockChartVerdict(BaseModel):
    """Structured Friday-style Pure-PA verdict for US equity `/analyze`."""

    verdict_action: Literal["LONG", "SHORT", "CONDITIONAL", "WAIT"]
    one_line_verdict_zh: str = Field(
        ...,
        min_length=6,
        max_length=260,
        description="一句话定性当前周期与结论（建议40-80字），例如：日线多头回踩EMA20构筑H3，等1H突破前高即构成条件埋伏做多。",
    )
    chart_facts_zh: str = Field(
        ...,
        min_length=12,
        max_length=600,
        description="2~3句极简客观描述1D到1H图中已发生的事实：按左→中→右状态切换还原趋势/区间/突破/推数/磁体与末端K线状态。",
    )
    brooks_breakdown: list[str] = Field(
        ...,
        min_length=2,
        max_length=5,
        description=(
            "3~4条硬核阿布笔记实战拆解。每条必须把召回卡片中的具体细则/比例/统计概率/反证陷阱直接套用到当前K线和价位。"
            "严禁照搬卡片标题目录或写空泛鸡汤，也不要在正文插入页码括号。"
        ),
    )
    setup_plan: Optional[_FridayStockSetupPlan] = Field(
        default=None,
        description="仅当 verdict_action 为 LONG 或 SHORT 且明确满足入场与风控条件时填写，否则为 null。",
    )
    conditional_plan: Optional[_FridayConditionalPlan] = Field(
        default=None,
        description="仅当 verdict_action 为 CONDITIONAL（已入日线高价值战区、只差明确扳机价位突破/跌破即可挂条件单）时填写，否则为 null。",
    )
    bull_trigger_zh: str = Field(
        default="",
        max_length=300,
        description="多头确认条件（1句话说明多头需看到什么突破/回踩/第二入场才动手）。",
    )
    bear_trigger_zh: str = Field(
        default="",
        max_length=300,
        description="空头确认条件（1句话说明空头需看到什么FBO/跌破/跟随柱才动手）。",
    )
    discipline_note_zh: str = Field(
        ...,
        min_length=6,
        max_length=300,
        description="1句极简风控与纪律提醒（如区间中部不追、止损按结构位反推、仓位由固定账户风险定）。",
    )
    matched_rule_ids: list[str] = Field(
        default_factory=list,
        max_length=8,
        description="命中的核心规则编号（如 BPA-CTX-001, BPA-NEV-003 等）。",
    )
    cited_cards: list[_CitedCardRef] = Field(
        default_factory=list,
        max_length=8,
    )
    claimed_patterns: list[ClaimedPatternRef] = Field(
        default_factory=list,
        max_length=6,
        description="仅当引用 Verified Structure Registry 中已通过 Python 验真的形态时填写对应 annotation_id 与 type，否则留空 []。",
    )


class _VisualCardSelection(BaseModel):
    """Pass-1 fast selector picking exact cards from the 112-card catalog for an arbitrary screenshot."""

    mode: Literal["chart_analysis", "trade_review", "targeted_question"] = "chart_analysis"
    detected_symbol_tf: str = Field(
        default="",
        max_length=120,
        description="仅当图上清晰可见具体品种或周期（如 NVDA 1H、MNQ 5m、XAU/USD 5m）时填写，看不出则必须留空字符串 ''。",
    )
    visual_cycle_summary: str = Field(..., min_length=4, max_length=400)
    selected_card_ids: list[str] = Field(
        ...,
        min_length=2,
        max_length=6,
        description="从112张目录中精确挑选最切合该图形态与问题的 card_id（至少包含1张 TRAP 或 DISC 反证卡）。",
    )


class _FridayScreenshotAnswer(BaseModel):
    """Structured Friday-style answer for any user-uploaded K-line screenshot."""

    mode: Literal["chart_analysis", "trade_review", "targeted_question"]
    headline_zh: str = Field(
        ...,
        min_length=6,
        max_length=260,
        description="直击核心的一句话结论（回答用户问题，或定性当前结构/交易复盘核心评语）。",
    )
    chart_facts_zh: str = Field(
        ...,
        min_length=12,
        max_length=600,
        description="客观还原图中已发生的事实：左侧背景、TR/通道/均线关系、关键K线特征与末端未解决状态。",
    )
    analysis_points: list[str] = Field(
        ...,
        min_length=2,
        max_length=6,
        description=(
            "3~5条紧扣笔记卡片细则的拆解要点（若是复盘则按：背景→结构/信号K→原逻辑检视→执行改进点展开）；"
            "每条把卡片具体量化标准/概率/陷阱落实到图上K线，末尾用括号标原书页码如（p.8）。严禁贴目录标题。"
        ),
    )
    action_or_triggers_zh: str = Field(
        ...,
        min_length=8,
        max_length=400,
        description="若是看图则写清多空各自的确认条件/入场观察与失效参考；若是复盘则写清下次同类场景的明确动作改进。",
    )
    discipline_zh: str = Field(
        ...,
        min_length=6,
        max_length=300,
        description="1句精炼纪律底线（绝不写空泛免责套话）。",
    )
    cited_pages_summary: str = Field(
        default="",
        max_length=160,
        description="本次实际引用的原书页码汇总，例如 p.3-4 / p.8 / p.199。",
    )


class _FridayStockQuestionAnswer(BaseModel):
    """Natural, chart-grounded direct answer for stock-specific PA questions (e.g., `/ask sndk上一个做多时机`)."""

    direct_answer_zh: str = Field(
        ...,
        min_length=12,
        max_length=320,
        description=(
            "第一句话直接、正面回答用户的具体问题（必须给出真实的 K 线日期/时间与具体价位，绝不拐弯抹角或背教科书定义）。"
        ),
    )
    evidence_points: list[str] = Field(
        ...,
        min_length=2,
        max_length=5,
        description=(
            "2~4条紧扣真实 K 线日期、OHLC/EMA20 价位、影线比例、跟随柱(FT)表现与对应阿布笔记细则（末尾附页码如（p.4, p.8））的实盘证据。"
            "用真人交易员口吻直接讲盘面，禁止套用“识别重点/分场景逻辑”这种机械模板。"
        ),
    )
    current_takeaway_zh: str = Field(
        ...,
        min_length=10,
        max_length=260,
        description="1~2句自然衔接当前最新收盘位置、接下来盯什么关键位/确认条件或风控提醒（无废话无免责声明）。",
    )
    cited_pages_summary: str = Field(default="", max_length=120)


_ZH_COMPANY_SYMBOL_ALIASES: dict[str, str] = {
    "英伟达": "NVDA",
    "闪迪": "SNDK",
    "亚马逊": "AMZN",
    "特斯拉": "TSLA",
    "苹果": "AAPL",
    "谷歌": "GOOGL",
    "微软": "MSFT",
    "甲骨文": "ORCL",
    "博通": "AVGO",
    "超威": "AMD",
    "帕兰提尔": "PLTR",
    "标普": "ES",
    "标普期货": "ES",
    "纳指": "NQ",
    "纳指期货": "NQ",
    "半导体etf": "SMH",
    "台积电": "TSM",
    "美光": "MU",
    "阿斯麦": "ASML",
    "奈飞": "NFLX",
    "脸书": "META",
    "高通": "QCOM",
    "英特尔": "INTC",
}

_PA_ACRONYM_STOPSET: frozenset[str] = frozenset(
    {
        "PA", "TR", "BO", "PB", "FT", "MM", "SL", "TP", "HL", "LH", "HH", "LL",
        "DT", "DB", "FF", "OB", "IB", "II", "IOI", "III", "MTR", "FBO", "BOM",
        "TTR", "MAG", "EMA", "EMA20", "ATR", "AIL", "AIS", "H1", "H2", "H3",
        "L1", "L2", "L3", "LTF", "HTF", "RTH", "ETH", "BTC", "USD", "CPI", "PCE",
        "GDP", "NFP", "VIX", "FOMC", "SPBBT", "BLSHS", "FDT", "FDB", "HST", "HSB",
        "ASK", "ETF", "AI", "GPU", "CAPEX", "ROI", "EPS", "PE", "MACD", "RSI",
        "VWAP", "OHLC", "GAP", "LONG", "SHORT", "WAIT", "BUY", "SELL", "STOP",
        "LIMIT", "BAR", "BARS", "TICK", "SWING", "SCALP", "RANGE", "TREND",
        "WEDGE", "FLAG", "TOP", "BOTTOM", "CHART", "DAILY", "WEEKLY", "MIN",
        "MAX", "NEW", "OLD", "WHY", "HOW", "WHAT", "WHEN", "WHERE", "WHO",
        "THE", "AND", "FOR", "NOT", "CAN", "WILL", "ARE", "WAS", "YOU", "YOUR",
        "THIS", "THAT", "WITH", "FROM", "INTO", "ABOUT", "NEWS", "MACRO",
        "SPX", "NDX", "DXY", "US10Y", "US2Y", "FED", "SEC", "BIS",
    }
)


def extract_symbol_from_question(
    question_text: str,
    known_symbols: Optional[set[str]] = None,
) -> Optional[str]:
    """Detect whether a user question asks about a specific US equity ticker."""
    raw = (question_text or "").strip()
    if not raw:
        return None
    low = raw.lower()
    for alias, sym in _ZH_COMPANY_SYMBOL_ALIASES.items():
        if alias in low:
            return sym

    known = {s.upper() for s in (known_symbols or set()) if s and not s.startswith("^")}
    # Extract ASCII alphabetic tokens (2-5 chars) cleanly separated from other ASCII letters
    tokens = re.findall(r"(?<![A-Za-z0-9])[A-Za-z]{2,5}(?![A-Za-z0-9])", raw)
    # Pass 1: exact match against known watchlist / cached Parquet symbols
    for tok in tokens:
        up = tok.upper()
        if up in known:
            return up
    # Pass 2: explicit ticker-like token not in PA acronym stopset when question asks about market/chart action
    action_hints = (
        "做多", "做空", "买点", "卖点", "入场", "进场", "时机", "走势", "盘面", "回调",
        "反转", "支撑", "阻力", "突破", "趋势", "均线", "止损", "目标", "抄底", "摸顶",
        "怎么看", "能买", "能空", "上次", "上一个", "最近", "今天", "昨天", "本周", "目前", "现在",
    )
    if any(h in raw for h in action_hints):
        for tok in tokens:
            up = tok.upper()
            if up not in _PA_ACRONYM_STOPSET and 2 <= len(up) <= 5:
                return up
    return None


class _FridayConceptAnswer(BaseModel):
    """Structured Friday-style answer for PA text concept/strategy Q&A."""

    topic_zh: str = Field(..., min_length=2, max_length=120)
    definition_zh: str = Field(
        ...,
        min_length=10,
        max_length=400,
        description="1~2句直击本质的定义（含1个最直观的价格/K线小例子）。",
    )
    identification_points: list[str] = Field(
        ...,
        min_length=2,
        max_length=5,
        description="2~4条识别与判定硬标准（把卡片中的精确比例、位置条件、确认方式写实，附页码如（p.14））。",
    )
    scenario_logic: list[str] = Field(
        ...,
        min_length=2,
        max_length=5,
        description="2~4条分场景实战逻辑（如强趋势中 / 震荡区间TR中 / 趋势末端分别怎么应对，附页码）。",
    )
    pitfalls_zh: str = Field(
        ...,
        min_length=8,
        max_length=400,
        description="1~2句点破最高发误区、假信号陷阱与对手盘心理（直接取自卡片反证红线，附页码）。",
    )
    cited_pages_summary: str = Field(default="", max_length=160)


# ---------------------------------------------------------------------------
# Public Return Dataclass for `/analyze`
# ---------------------------------------------------------------------------


@dataclass
class StockPAAnalysisResult:
    symbol: str
    verdict_action: Literal["LONG", "SHORT", "CONDITIONAL", "WAIT"]
    html_card: str
    model_used: str
    latency_ms: int
    validator_downgraded: bool = False
    validator_issues: list[str] = field(default_factory=list)
    cited_cards: list[dict[str, str]] = field(default_factory=list)
    pure_pa_html_card: str = ""
    frozen_setup: Optional[FrozenPurePASetup] = None
    computed_net_rr: Optional[float] = None
    attempts_log: list[dict[str, Any]] = field(default_factory=list)
    conditional_direction: Optional[Literal["LONG", "SHORT"]] = None
    conditional_trigger_price: Optional[float] = None
    conditional_invalidation_level: Optional[float] = None
    conditional_target_1: Optional[float] = None
    conditional_target_2: Optional[float] = None
    verified_annotations: list[VerifiedAnnotation] = field(default_factory=list)
    registry_violations: list[str] = field(default_factory=list)
    direction_conflicts: list[str] = field(default_factory=list)
    pass1_cache_hit: bool = False
    pass2_cache_hit: bool = False
    pass1_fallback_error: Optional[str] = None


# ---------------------------------------------------------------------------
# Card Body Packer (strips YAML frontmatter, preserves lossless rules/traps)
# ---------------------------------------------------------------------------


def pack_cards_for_prompt(cards: list[LoadedCard], max_total_chars: int = 24_000) -> str:
    """Pack full Markdown bodies of routed Al Brooks cards cleanly within prompt budget."""
    if not cards:
        return "（未命中专项卡片，请依据 Al Brooks 核心原则分析。）"

    per_card_cap = max(2400, max_total_chars // max(1, len(cards)))
    blocks: list[str] = []
    total = 0

    for c in cards:
        body = c.full_markdown.strip()
        # Strip YAML frontmatter block (`--- ... ---`) to save tokens for actual rules
        if body.startswith("---"):
            parts = body.split("---", 2)
            if len(parts) == 3:
                body = parts[2].strip()

        if len(body) > per_card_cap:
            # Prefer keeping sections 1, 2, 3, 4, 6 over verbose historical chart narrations if trimming is needed
            sec6_idx = body.find("## 6.")
            sec5_idx = body.find("## 5.")
            if sec5_idx > 0 and sec6_idx > sec5_idx:
                compact = body[:sec5_idx].rstrip() + "\n\n" + body[sec6_idx:].lstrip()
                if len(compact) <= per_card_cap:
                    body = compact
                else:
                    body = compact[: per_card_cap - 12].rstrip() + "\n...(略)"
            else:
                body = body[: per_card_cap - 12].rstrip() + "\n...(略)"

        header = f"=== 笔记卡片 {c.card_id} | 类型:{c.role} | 原书:{c.source_pages} | 主题:{c.title} ==="
        chunk = f"{header}\n{body}"
        if total + len(chunk) > max_total_chars and blocks:
            break
        blocks.append(chunk)
        total += len(chunk)

    return "\n\n".join(blocks)


def _trim_html_safe(text: str, limit: int = 3900) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 20].rstrip() + "\n…（内容过长已截断）"


_INLINE_PAGE_CITE_RE = re.compile(
    r"\s*[（(\[]\s*(?:原书|原笔记|笔记)?\s*(?:p\.?|P\.?)\s*\d+(?:\s*[-–—,，/、\s]+(?:p\.?|P\.?)?\s*\d+)*\s*[）)\]]"
)


def _clean_display_prose(text: str) -> str:
    """Strip distracting inline page numbers and raw Markdown backticks from user-facing prose."""
    cleaned = _INLINE_PAGE_CITE_RE.sub("", text or "")
    cleaned = cleaned.replace("`", "")
    cleaned = re.sub(r"\s+([，。；：、！？])", r"\1", cleaned)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    return cleaned.strip()


def _strip_empty_or_boilerplate(line: str) -> str:
    cleaned = line.strip().lstrip("•-·* ").strip()
    cleaned = re.sub(r"^(?:\d+[.、）)]\s*)", "", cleaned)
    return _clean_display_prose(cleaned)


# ---------------------------------------------------------------------------
# Gemini Interactions Multimodal Structured Runner
# ---------------------------------------------------------------------------


class _GeminiPARunner:
    """Thread-safe `google-genai >= 3.2.0` Interactions API runner with fallback + ledger."""

    def __init__(
        self,
        api_key: str,
        primary_model: str = "gemini-3.5-flash-lite",
        fallback_models: tuple[str, ...] = ("gemini-3.1-flash-lite", "gemini-4-hydrogen"),
        repo: Optional[TradingRepository] = None,
        budget_guard: Optional[BudgetGuard] = None,
        clock: Optional[Clock] = None,
        min_call_interval_sec: float = 1.2,
    ):
        self._api_key = api_key
        # Attempt plan: primary -> fresh-socket primary retry -> fast fallback(s)
        chain: list[str] = [primary_model, primary_model]
        for m in fallback_models:
            if m and m != primary_model and m not in chain:
                chain.append(m)
        self._attempt_models: tuple[str, ...] = tuple(chain)
        self._repo = repo
        self._budget = budget_guard
        self._clock = clock or SystemClock()
        self._min_interval_sec = min_call_interval_sec
        self._pace_lock = asyncio.Lock()
        self._last_call_mono = 0.0

    def _call_sync(
        self,
        model: str,
        system_instruction: str,
        inputs: list[dict[str, Any]] | str,
        schema: dict[str, Any],
        timeout_sec: float = 22.0,
    ) -> tuple[str, int, int, int]:
        from google import genai
        from google.genai import types

        # Fresh short-lived client per request eliminates stale/half-closed keep-alive sockets
        # across idle windows and disables hidden SDK 60s+ retry stalls.
        client = genai.Client(
            api_key=self._api_key,
            http_options=types.HttpOptions(
                timeout=int(timeout_sec * 1000),
                retry_options=types.HttpRetryOptions(attempts=1),
            ),
        )
        t0 = time.perf_counter()
        try:
            interaction = client.interactions.create(
                model=model,
                system_instruction=system_instruction,
                input=inputs,
                response_format={
                    "type": "text",
                    "mime_type": "application/json",
                    "schema": schema,
                },
                timeout=timeout_sec,
                store=False,
            )
        finally:
            try:
                client.close()
            except Exception:
                pass
        latency_ms = int((time.perf_counter() - t0) * 1000)
        usage = getattr(interaction, "usage", None)
        in_tok = int(
            getattr(usage, "total_input_tokens", 0) or getattr(usage, "input_tokens", 0) or 0
        )
        out_tok = int(
            getattr(usage, "total_output_tokens", 0) or getattr(usage, "output_tokens", 0) or 0
        )
        text = str(getattr(interaction, "output_text", "") or "").strip()
        if not text:
            raise ValueError(f"Empty output_text from Gemini model {model}")
        return text, in_tok, out_tok, latency_ms

    async def run_structured(
        self,
        *,
        system_instruction: str,
        inputs: list[dict[str, Any]] | str,
        schema_cls: type[BaseModel],
        run_id: Optional[str] = None,
    ) -> tuple[BaseModel, str, int]:
        if self._budget is not None:
            await self._budget.check_external_call_allowed("google")

        schema = schema_cls.model_json_schema()
        last_exc: Optional[Exception] = None

        for idx, model in enumerate(self._attempt_models):
            timeout_sec = 22.0 if idx == 0 else 25.0
            try:
                async with self._pace_lock:
                    now_m = time.monotonic()
                    wait_s = self._min_interval_sec - (now_m - self._last_call_mono)
                    if wait_s > 0:
                        await asyncio.sleep(wait_s)
                    self._last_call_mono = time.monotonic()

                raw_text, in_tok, out_tok, latency_ms = await asyncio.wait_for(
                    asyncio.to_thread(
                        self._call_sync,
                        model,
                        system_instruction,
                        inputs,
                        schema,
                        timeout_sec,
                    ),
                    timeout=timeout_sec + 4.0,
                )
                parsed = schema_cls.model_validate_json(raw_text)
                if self._repo is not None:
                    est_cost = (in_tok * 0.25 + out_tok * 1.0) / 1_000_000.0
                    try:
                        await self._repo.record_llm_usage(
                            LLMUsageEntry(
                                utc_date=self._clock.today_utc(),
                                run_id=None,
                                provider="google",
                                model=model,
                                role="vision_pa",
                                input_tokens=in_tok,
                                output_tokens=out_tok,
                                estimated_cost_usd=round(est_cost, 6),
                                latency_ms=latency_ms,
                                created_at_utc=self._clock.now_utc(),
                            )
                        )
                    except Exception as log_exc:
                        logger.warning("Non-fatal PA LLM usage log error: %s", log_exc)
                return parsed, model, latency_ms
            except BudgetExceededError:
                raise
            except Exception as exc:
                last_exc = exc
                err_desc = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
                logger.warning(
                    "Gemini PA vision attempt %d/%d (%s) failed [%s], retrying with fresh connection",
                    idx + 1,
                    len(self._attempt_models),
                    model,
                    err_desc,
                    extra={"service": "pa_assistant"},
                )
                if idx + 1 < len(self._attempt_models):
                    await asyncio.sleep(1.5)

        err_final = f"{type(last_exc).__name__}: {last_exc}" if last_exc else "unknown"
        raise RuntimeError(f"All Gemini PA models failed: {err_final}")


# ---------------------------------------------------------------------------
# Main Friday-Style Deep Al Brooks PA Assistant
# ---------------------------------------------------------------------------


class FridayPAAssistant:
    """Deep Al Brooks PA multimodal analyst & 228-page note Q&A assistant."""

    def __init__(
        self,
        *,
        api_key: str,
        knowledge_router: KnowledgeRouter,
        validator: Optional[AlBrooksHardValidator] = None,
        primary_model: str = "gemini-3.5-flash-lite",
        fallback_models: tuple[str, ...] = ("gemini-4-hydrogen", "gemini-3.1-flash-lite"),
        repo: Optional[TradingRepository] = None,
        budget_guard: Optional[BudgetGuard] = None,
        clock: Optional[Clock] = None,
        runner: Optional[_GeminiPARunner] = None,
        stock_context_provider: Optional[Callable[[str], Awaitable[Optional[dict[str, Any]]]]] = None,
        known_symbols_provider: Optional[Callable[[], set[str]]] = None,
        audit_log_path: Optional[Path] = None,
        v3_annotation_mode: Literal["off", "manual_only"] = "manual_only",
        pass2_vision_mode: Literal["data_only", "verified_chart"] = "data_only",
        stage_cache: Optional[AnnotationStageCache] = None,
        annotation_audit_logger: Optional[AnnotationAuditLogger] = None,
        verifier_config: Optional[VerifierRuleConfig] = None,
    ):
        self.knowledge_router = knowledge_router
        self.validator = validator
        self._clock = clock or SystemClock()
        self._primary_model = primary_model
        self._stock_context_provider = stock_context_provider
        self._known_symbols_provider = known_symbols_provider
        self._audit_log_path = Path(audit_log_path) if audit_log_path is not None else None
        self.v3_annotation_mode = v3_annotation_mode
        self.pass2_vision_mode = pass2_vision_mode
        self._stage_cache = stage_cache or AnnotationStageCache()
        self._annotation_audit_logger = annotation_audit_logger or AnnotationAuditLogger(
            log_path=(self._audit_log_path.parent / "pa_annotation_audit.jsonl")
            if self._audit_log_path is not None
            else None
        )
        self._verifier_config = verifier_config or VerifierRuleConfig()
        self._runner = runner or _GeminiPARunner(
            api_key=api_key,
            primary_model=primary_model,
            fallback_models=fallback_models,
            repo=repo,
            budget_guard=budget_guard,
            clock=self._clock,
        )

    async def run_pass1_structure_detective(
        self,
        *,
        symbol: str,
        run_id: str,
        bar_window_1h: StandardizedBarWindow,
        knowledge_bundle: KnowledgeBundle,
        objective_facts_text: Optional[str] = None,
        clean_chart_path: Optional[Path] = None,
        fresh_rerun: bool = False,
        objective_facts_version: str = "v3.1-m2",
    ) -> tuple[AnnotationProposalBatch, bool, Optional[str]]:
        """V3.1 Pass-1 (Detective): strictly zero-price `pa_annotation_v1` hypothesis extractor.

        Returns `(proposal_batch, cache_hit, fallback_error)`. Never raises on timeout/503/invalid
        schema; returns empty batch so caller degrades cleanly to Layer 1A+1B deterministic chart.
        """
        selected_ids = [c.card_id for c in knowledge_bundle.selected_cards]
        cards_hash = compute_selected_cards_hash(selected_ids)
        p1_key = compute_pass1_cache_key(
            symbol=symbol,
            timeframe=bar_window_1h.timeframe,
            session_mode=bar_window_1h.session_mode,
            closed_bar_data_hash=bar_window_1h.closed_bar_data_hash,
            selected_cards_hash=cards_hash,
            objective_facts_version=objective_facts_version,
            data_normalization_version=bar_window_1h.data_normalization_version,
            model_version=self._primary_model,
        )
        cached = self._stage_cache.get("pass1", p1_key, fresh=fresh_rerun)
        if cached is not None:
            try:
                return AnnotationProposalBatch.model_validate(cached), True, None
            except Exception:
                pass

        packed_cards = pack_cards_for_prompt(knowledge_bundle.selected_cards, max_total_chars=14_000)
        enabled_str = ", ".join(self._verifier_config.enabled_types)
        p1_system = (
            "你是 Al Brooks Price Action 形态侦探（Pass-1），只负责从干净图和 B-40..B0 OHLC 编号表中提出候选结构假设，"
            "不做交易建议、不给价格。\n"
            "【铁律】\n"
            "1. 严禁输出任何价格、像素坐标或百分比置信度；每个 anchor 只能报 bar_id（如 'B-8'、'B0'）、field（open/high/low/close）和 role。\n"
            f"2. 当前白名单可验证形态：{enabled_str}。其它无法归类但明显异常的结构可输出 type='unknown_structure', grade='UNCERTAIN'。\n"
            "3. 离散证据等级只能选 CLEAR / BORDERLINE / UNCERTAIN；同时必须写清 evidence（支持依据）和 counter_evidence（反对依据）。\n"
            "4. 宁缺毋滥：若盘面没有清晰形态证据，直接输出空列表 annotations: []；严禁为了匹配参考卡片硬凑形态！\n\n"
            f"=== 参考卡片（仅作辅助，不代表图上必然存在）===\n{packed_cards}"
        )
        facts_sec = f"\n\n{objective_facts_text.strip()}" if objective_facts_text else ""
        p1_user = (
            f"请检查 {symbol} {bar_window_1h.timeframe} 最新已收盘窗口，按 pa_annotation_v1 协议输出候选结构假设。\n"
            f"=== B-40..B0 OHLC 编号数据表 ===\n{bar_window_1h.to_ohlc_table_text(41)}"
            f"{facts_sec}"
        )
        p1_inputs: list[dict[str, Any]] = [{"type": "text", "text": p1_user}]
        if clean_chart_path is not None and clean_chart_path.exists():
            b64 = base64.b64encode(clean_chart_path.read_bytes()).decode("utf-8")
            p1_inputs.append({"type": "image", "data": b64, "mime_type": "image/png"})

        try:
            batch_obj, _, _ = await self._runner.run_structured(
                system_instruction=p1_system,
                inputs=p1_inputs,
                schema_cls=AnnotationProposalBatch,
                run_id=f"{run_id}:p1",
            )
            if not isinstance(batch_obj, AnnotationProposalBatch):
                raise TypeError(f"Expected AnnotationProposalBatch, got {type(batch_obj).__name__}")
            self._stage_cache.put(
                "pass1",
                p1_key,
                batch_obj.model_dump(mode="json"),
                fresh_rerun=fresh_rerun,
            )
            return batch_obj, False, None
        except Exception as exc:
            err_msg = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
            logger.warning("V3.1 Pass-1 detective degraded cleanly for %s: %s", symbol, err_msg)
            return AnnotationProposalBatch(annotations=[]), False, err_msg

    def _record_card_audit(
        self,
        *,
        flow: str,
        routed_cards: list[LoadedCard],
        model_used: str,
        latency_ms: int,
        symbol: str = "",
        run_id: str = "",
        question_preview: str = "",
        proposed_action: str = "",
        verdict_action: str = "",
        validator_downgraded: bool = False,
        validator_issues: Optional[list[str]] = None,
        cited_cards: Optional[list[dict[str, str]]] = None,
        cited_pages_summary: str = "",
    ) -> None:
        """Persist full knowledge-card usage telemetry in backend logs & JSONL audit trail (hidden from Telegram UI)."""
        known_ids = set(self.knowledge_router.all_cards.keys())
        routed_ids = [c.card_id for c in routed_cards]
        raw_cited = cited_cards or []
        valid_cited_ids: list[str] = []
        invalid_cited_ids: list[str] = []
        for item in raw_cited:
            cid = str(item.get("card_id", "")).strip()
            if not cid:
                continue
            if cid in known_ids:
                if cid not in valid_cited_ids:
                    valid_cited_ids.append(cid)
            else:
                if cid not in invalid_cited_ids:
                    invalid_cited_ids.append(cid)

        record = {
            "ts_utc": self._clock.now_utc().isoformat(),
            "flow": flow,
            "symbol": symbol,
            "run_id": run_id,
            "question_preview": question_preview[:120],
            "model": model_used,
            "latency_ms": latency_ms,
            "proposed_action": proposed_action or verdict_action,
            "verdict_action": verdict_action,
            "validator_downgraded": bool(validator_downgraded),
            "validator_issues": list(validator_issues or []),
            "routed_card_ids": routed_ids,
            "routed_cards": [
                {
                    "card_id": c.card_id,
                    "role": c.role,
                    "title": c.title,
                    "source_pages": c.source_pages,
                    "match_reasons": list(c.match_reasons),
                }
                for c in routed_cards
            ],
            "cited_cards": raw_cited,
            "valid_cited_card_ids": valid_cited_ids,
            "invalid_cited_card_ids": invalid_cited_ids,
            "cited_pages_summary": cited_pages_summary,
        }
        logger.info(
            "PA card audit [%s %s]: routed=%s cited=%s downgraded=%s model=%s latency=%dms",
            flow,
            symbol or "-",
            ",".join(routed_ids),
            ",".join(valid_cited_ids) or "-",
            validator_downgraded,
            model_used,
            latency_ms,
            extra={"service": "pa_card_audit", "run_id": run_id or None},
        )
        if self._audit_log_path is not None:
            try:
                self._audit_log_path.parent.mkdir(parents=True, exist_ok=True)
                with self._audit_log_path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            except OSError as exc:
                logger.debug("Ignoring PA card audit file write error: %s", exc)

    # ------------------------------------------------------------------
    # Flow 1: `/analyze <SYM>` — Clean-Room Stock 1W/1D/1H Deep PA Analysis
    # ------------------------------------------------------------------
    async def analyze_stock_charts(
        self,
        *,
        symbol: str,
        run_id: str,
        snapshot_1d: Optional[BPAStructureSnapshot],
        snapshot_1h: BPAStructureSnapshot,
        stage1_status: str,
        stage1_reason: str,
        forbidden_directions: list[str],
        chart_paths: dict[str, Path],
        knowledge_bundle: KnowledgeBundle,
        macro_overlay_line_zh: Optional[str] = None,
        objective_facts_text: Optional[str] = None,
        bar_window_1h: Optional[StandardizedBarWindow] = None,
        enable_v3_two_stage: bool = False,
        fresh_rerun: bool = False,
        clean_chart_path: Optional[Path] = None,
        pass2_vision_mode_override: Optional[Literal["data_only", "verified_chart"]] = None,
    ) -> StockPAAnalysisResult:
        """Run Clean-Room Node-B PA analysis (V3.1 two-stage isolated when enabled) + Layer-3 check."""
        # STRICT CLEAN-ROOM: `macro_overlay_line_zh` is NEVER passed into any Gemini prompt!
        from src.chart_renderer import should_plot_pb50

        v3_active = (
            enable_v3_two_stage
            and self.v3_annotation_mode != "off"
            and bar_window_1h is not None
        )
        effective_vision_mode = pass2_vision_mode_override or self.pass2_vision_mode

        # V3.1 Stage 1: Pass-1 Detective -> Independent Python Verifier
        pass1_batch: Optional[AnnotationProposalBatch] = None
        pass1_cache_hit = False
        pass1_fallback_error: Optional[str] = None
        verif_res: Optional[VerificationBatchResult] = None
        registry: Optional[VerifiedStructureRegistry] = None
        drawable_annotations: list[VerifiedAnnotation] = []

        if v3_active and bar_window_1h is not None:
            p1_clean = clean_chart_path or chart_paths.get("clean_1h") or chart_paths.get("1h_drill")
            pass1_batch, pass1_cache_hit, pass1_fallback_error = await self.run_pass1_structure_detective(
                symbol=symbol,
                run_id=run_id,
                bar_window_1h=bar_window_1h,
                knowledge_bundle=knowledge_bundle,
                objective_facts_text=objective_facts_text,
                clean_chart_path=p1_clean,
                fresh_rerun=fresh_rerun,
            )
            v_key = compute_verifier_cache_key(
                closed_bar_data_hash=bar_window_1h.closed_bar_data_hash,
                pass1_batch=pass1_batch,
                verifier_rules_version=self._verifier_config.rules_version,
            )
            v_cached = self._stage_cache.get("verifier", v_key, fresh=fresh_rerun)
            if v_cached is not None:
                try:
                    verif_res = VerificationBatchResult.model_validate(v_cached)
                except Exception:
                    verif_res = None
            if verif_res is None:
                verif_res = verify_proposal_batch(
                    bar_window_1h,
                    pass1_batch,
                    cfg=self._verifier_config,
                )
                self._stage_cache.put(
                    "verifier",
                    v_key,
                    verif_res.model_dump(mode="json"),
                    fresh_rerun=fresh_rerun,
                )
            registry = verif_res.registry
            drawable_annotations = list(verif_res.drawable_annotations)

        packed_cards = pack_cards_for_prompt(knowledge_bundle.selected_cards, max_total_chars=22_000)
        min_wt_rr = float(self.validator.min_with_trend_rr) if self.validator is not None else 1.0
        min_rev_rr = float(self.validator.min_swing_rr) if self.validator is not None else 2.0

        registry_rule_clause = (
            "\n8. 【Verified Structure Registry 防复活铁律】你只能引用下方 `Verified Structure Registry` 中明确列出的已验真结构，"
            "并在 claimed_patterns 中填入对应的 annotation_id 和 type；若 Registry 为空，严禁在正文中宣称图上存在微双顶、微双底或已验趋势线，"
            "claimed_patterns 必须为空列表 []。仍须基于整体价格位置和周期独立判断大势。"
            if registry is not None
            else ""
        )

        system_prompt = (
            "你是精通 Al Brooks Price Action（阿布价格行为学）的资深机构交易员，你的分析风格对标顶级 PA 助手 Friday：\n"
            "【核心写作铁律】\n"
            "1. 极简、克制、零废话、直击 K 线事实与交易逻辑，一眼能扫完；绝不写客套话、鸡汤或“AI 回答不构成投资建议”。\n"
            "2. 【反机械读图铁律】必须先从左到右读出真实的状态切换故事线（如：急速突破 → 回调通道/楔形三推 → 交易区间测试 / 高潮耗尽），"
            "明确当前控制权归属与对手盘被套位置；**严禁动辄套用“宽通道 + 50% 回调”模板**——处于交易区间就聚焦上下沿/中轴/失败突破，处于突破就聚焦突破点/回测/等距运动，只有真实处于回调且临近 50% 位时才讨论 50% 回调。\n"
            "3. 必须深度运用下方提供的《Price Action 笔记》无损卡片正文里的具体量化标准（例如：信号 K 实体≥50%、下/上影占 1/3-1/2、"
            "与前 K 重叠度、跟随柱 FT 质量、80-20 惯性、TR 中部不追、三不原则、第二入场点 DT/DB、MTR 二次测试、未破 EMA20 不逆势摸顶抄底、"
            "20 均线缺口、Final Flag、等距目标 AB=CD 等），直接把细则落到图上的具体价位和末端 K 线上。正文中不要插入页码括号（如 (p.4)）或 Markdown 反引号，实际引用的卡片仅写入 cited_cards 字段供后台留痕。\n"
            "4. 严禁把卡片标题当目录罗列（禁止出现“[机会] K线角色分类...”这种生硬目录），必须把卡片知识化为实盘研判语言！\n"
            "5. 严格区分周期术语（对齐 CARD-13-01 / CARD-46-01）：Always-In（AIL / AIS）仅用于强突破模式、窄通道或连续 3 根实体强趋势柱的局部单边腿；"
            "当快照中 cycle 为 BROAD_BEAR_CHANNEL / BROAD_BULL_CHANNEL 且 always_in 为 NEUTRAL 时，严禁写成“Always-In-Short/Long 持续压制”，"
            "须准确表述为宽通道（90% 时间呈震荡区间特征，逢高位反弹空 / 低位回调多或等明确突破）。\n"
            "6. 严格尊重大周期背景、Al Brooks 交易者方程（先找真实结构机会与真实 SL/TP1/TP2，保证止损与目标逻辑自洽：宽损配远目标 AB=CD、窄损配原极值测试；左侧通道/磁体反转按低胜率~40% 搏 ≥2R，右侧突破回调按高胜率~60% 搏 ≥1R，绝不为了凑盈亏比编造虚假目标）与三档清晰分级：\n"
            f"   - 【LONG / SHORT】：最新闭合 1H K 线已经走出合格强信号 K + 结构确认、不违背 forbidden_directions，按真实结构标出入场位、结构失效位（SL）与第一/第二磁体目标位（TP1/TP2）；顺势高胜率机会净空间 >= {min_wt_rr:.1f}R 即成立，逆势低胜率反转（MTR/楔形反转，胜率约 40%）须至少有合理磁体目标（TP1 或 TP2）>= {min_rev_rr:.1f}R。\n"
            f"   - 【CONDITIONAL（条件埋伏·待触发）】：大周期已经进入高价值战区（如回踩 1D EMA20、通道/区间极值、突破回测点、双顶/双底/楔形/MTR 测试、未补缺口磁体），方向符合大周期纪律，只差明确突破/跌破某关键 K 线价位即可挂 Stop Order 触发时，果断选 CONDITIONAL 并填写 conditional_plan（给出精确触发价、预估结构失效位、真实磁体目标位，确保几何顺序合理且预估空间 >= {min_wt_rr:.1f}R）。\n"
            "   - 【WAIT】：处于 TR 中部、Barbwire/TTR 铁丝网、空间不足 1:1 负期望或方向完全混乱时，输出 WAIT 并在 bull_trigger_zh / bear_trigger_zh 写清等待条件。\n"
            "   - 若 forbidden_directions 禁止了某方向，无论 LONG/SHORT 还是 CONDITIONAL 都严禁给出该方向计划。\n"
            "   - 人工门禁：所有价位仅作结构参考，严禁使用“自动下单/自动止损/自动平仓”等措辞。\n"
            "7. 【反确认偏误铁律】下方召回的参考卡片仅作为核对清单，绝不代表当前图表必然存在对应形态；若图上没有清晰客观证据，直接忽略无关卡片，严禁为了匹配卡片硬凑或脑补不存在的形态！"
            f"{registry_rule_clause}\n\n"
            "=== 本次精准路由的《Price Action 笔记》无损卡片正文 ===\n"
            f"{packed_cards}"
        )

        # Build compact factual Layer-1 context (strictly zero macro/TG text)
        facts_payload: dict[str, Any] = {
            "symbol": symbol,
            "stage1_status": stage1_status,
            "stage1_note": stage1_reason,
            "forbidden_directions": forbidden_directions,
            "1h_snapshot": snapshot_1h.to_compact_prompt_dict(),
        }
        if snapshot_1d is not None:
            d1_dict: dict[str, Any] = {
                "close": round(snapshot_1d.current_price, 2),
                "cycle": "UNCERTAIN" if snapshot_1d.cycle_uncertain else snapshot_1d.ltf_market_cycle,
                "cycle_uncertain": snapshot_1d.cycle_uncertain,
                "atr_warmup": snapshot_1d.atr_warmup,
                "always_in": snapshot_1d.always_in,
                "ema20": round(snapshot_1d.ema20_ltf, 2),
                "has_valid_tr_range": snapshot_1d.has_valid_tr_range,
                "is_barbwire": snapshot_1d.is_barbwire,
                "active_flags": list(snapshot_1d.active_flags),
            }
            if snapshot_1d.has_valid_tr_range:
                d1_dict["range_high"] = round(snapshot_1d.range_high, 2)
                d1_dict["range_low"] = round(snapshot_1d.range_low, 2)
            if should_plot_pb50(snapshot_1d) and snapshot_1d.pb_50_price is not None:
                d1_dict["pb_50_price"] = round(snapshot_1d.pb_50_price, 2)
            if snapshot_1d.major_hl_price is not None:
                d1_dict["major_hl"] = round(snapshot_1d.major_hl_price, 2)
            if snapshot_1d.major_lh_price is not None:
                d1_dict["major_lh"] = round(snapshot_1d.major_lh_price, 2)
            if snapshot_1d.segments:
                d1_dict["segments"] = [s.label_zh for s in snapshot_1d.segments]
            if snapshot_1d.open_gap_edges:
                d1_dict["open_gap_edges"] = [round(g, 2) for g in snapshot_1d.open_gap_edges[-2:]]
            if snapshot_1d.active_measured_moves:
                d1_dict["measured_moves"] = [
                    {"name": m.name, "price": round(m.price, 2), "status": m.status}
                    for m in snapshot_1d.active_measured_moves[:2]
                ]
            facts_payload["1d_anchors"] = d1_dict

        layer1a_block = (
            f"\n\n=== Layer 1A 确定性计算事实（请直接引用下方精确数值，勿凭空估算或重画）===\n{objective_facts_text.strip()}"
            if objective_facts_text and objective_facts_text.strip()
            else ""
        )
        # STRICT ISOLATION: Pass-2 receives ONLY verified PASS structures (NEVER rejected Pass-1 proposals!)
        registry_block = (
            f"\n\n=== Layer 3 独立验真白名单（仅允许引用下方 PASS 结构）===\n{registry.to_pass2_prompt_text()}"
            if registry is not None
            else ""
        )
        ohlc_tail_block = (
            f"\n\n=== 最近已收盘 1H K 线数据表 ===\n{bar_window_1h.to_ohlc_table_text(20)}"
            if (v3_active and bar_window_1h is not None and effective_vision_mode == "data_only")
            else ""
        )
        user_text = (
            f"请结合 {symbol} 的零未来函数结构数据"
            + ("（纯结构化数据模式，严格遵守 Verified Structure Registry）" if (v3_active and effective_vision_mode == "data_only") else "与附带的多尺度图表")
            + "，先完成左→中→右真实状态分段，再按 Friday 极简实战风格完成深度 Al Brooks 价格行为研判。\n"
            "数据快照：\n"
            f"{json.dumps(facts_payload, ensure_ascii=False, indent=2)}"
            f"{layer1a_block}"
            f"{registry_block}"
            f"{ohlc_tail_block}"
        )

        # V3.1 §5.2: In `data_only` mode, Pass-2 does NOT receive raw candlestick images (blocks pixel resurrection)
        inputs: list[dict[str, Any]] = [{"type": "text", "text": user_text}]
        attach_images = (not v3_active) or (effective_vision_mode == "verified_chart")
        if attach_images:
            preferred_keys = ("1w_macro", "1d_ctx", "1d_micro", "1h_drill", "macro", "context", "micro")
            for key in preferred_keys:
                p = chart_paths.get(key)
                if p is not None and p.exists():
                    b64 = base64.b64encode(p.read_bytes()).decode("utf-8")
                    inputs.append({"type": "image", "data": b64, "mime_type": "image/png"})

        def _check_registry(v: _FridayStockChartVerdict) -> list[str]:
            if registry is None or bar_window_1h is None:
                return []
            prose = " ".join(
                [v.one_line_verdict_zh, v.chart_facts_zh] + list(v.brooks_breakdown)
            )
            chk = registry.validate_claimed_patterns(
                v.claimed_patterns,
                prose_text=prose,
                expected_snapshot_hash=bar_window_1h.closed_bar_data_hash,
            )
            return list(chk.violations)

        def _validate_verdict(
            v: _FridayStockChartVerdict,
        ) -> tuple[Literal["LONG", "SHORT", "CONDITIONAL", "WAIT"], list[str], str, Optional[float]]:
            """Deterministic Layer-3 validation (excludes optional VAL-005/VAL-007 rule-ID typos)."""
            act: Literal["LONG", "SHORT", "CONDITIONAL", "WAIT"] = v.verdict_action
            if act == "WAIT":
                return "WAIT", [], "", None

            if act == "CONDITIONAL":
                cp = v.conditional_plan
                if cp is None:
                    return "WAIT", ["缺少条件埋伏计划价位"], "Expected conditional_plan when verdict_action=CONDITIONAL", None
                if snapshot_1h.is_barbwire:
                    return "WAIT", ["BPA-NEV-001: Barbwire 铁丝网禁区禁止埋伏"], "Barbwire active: MUST return WAIT", None
                if cp.direction in forbidden_directions:
                    return (
                        "WAIT",
                        [f"大周期纪律禁止逆势 {cp.direction}"],
                        f"forbidden_directions={forbidden_directions}: do NOT suggest {cp.direction}",
                        None,
                    )
                if cp.direction == "LONG":
                    if not (cp.invalidation_level < cp.trigger_price < cp.target_1):
                        return (
                            "WAIT",
                            ["条件埋伏多单几何顺序非法（需 失效位 < 触发价 < 目标1）"],
                            f"LONG geometry requires invalidation({cp.invalidation_level}) < trigger({cp.trigger_price}) < target_1({cp.target_1})",
                            None,
                        )
                    risk = cp.trigger_price - cp.invalidation_level
                    reward = cp.target_1 - cp.trigger_price
                else:
                    if not (cp.target_1 < cp.trigger_price < cp.invalidation_level):
                        return (
                            "WAIT",
                            ["条件埋伏空单几何顺序非法（需 目标1 < 触发价 < 失效位）"],
                            f"SHORT geometry requires target_1({cp.target_1}) < trigger({cp.trigger_price}) < invalidation({cp.invalidation_level})",
                            None,
                        )
                    risk = cp.invalidation_level - cp.trigger_price
                    reward = cp.trigger_price - cp.target_1
                rr_est = reward / max(risk, 1e-6)
                if rr_est + 1e-9 < min_wt_rr:
                    return (
                        "WAIT",
                        [f"条件埋伏预估空间不足 1:1 ({rr_est:.2f}R < {min_wt_rr:.1f}R)"],
                        f"Conditional R:R={rr_est:.2f}R is below Trader's Equation floor ({min_wt_rr:.1f}R); wait for better structure or return WAIT",
                        round(rr_est, 2),
                    )
                return "CONDITIONAL", [], "", round(rr_est, 2)

            # LONG / SHORT immediate setup validation
            if act in forbidden_directions:
                return (
                    "WAIT",
                    [f"大周期纪律禁止逆势 {act}"],
                    f"forbidden_directions={forbidden_directions}: cannot open {act}",
                    None,
                )
            if v.setup_plan is None:
                return "WAIT", ["缺少完整结构参考价位"], "Expected setup_plan when verdict_action is LONG/SHORT", None

            plan = v.setup_plan
            ez_lo = round(min(plan.entry_zone_low, plan.entry_zone_high), 6)
            ez_hi = round(max(plan.entry_zone_low, plan.entry_zone_high), 6)
            entry_ref = round(0.5 * (ez_lo + ez_hi), 6)
            if self.validator is None:
                risk = abs(entry_ref - plan.stop_loss)
                reward = abs(plan.take_profit_1 - entry_ref)
                rr_fallback = round(reward / max(risk, 1e-6), 2) if risk > 1e-9 else None
                return act, [], "", rr_fallback

            pseudo_setup = PurePASetup(
                has_valid_setup=True,
                market_cycle_assessment=snapshot_1h.ltf_market_cycle,
                always_in_assessment=snapshot_1h.always_in,
                direction=act,
                trade_style="SWING",
                setup_name=plan.setup_name,
                entry_type=plan.entry_type,
                entry_price=plan.entry_price,
                entry_zone_low=ez_lo,
                entry_zone_high=ez_hi,
                stop_loss=plan.stop_loss,
                take_profit_1=plan.take_profit_1,
                take_profit_2=plan.take_profit_2,
                invalidation_condition=plan.invalidation_condition_zh,
                matched_rule_ids=["BPA-CTX-001"],
                rationale_zh=v.one_line_verdict_zh,
            )
            val_res = self.validator.validate(
                pseudo_setup,
                snapshot_1h,
                knowledge_bundle=None,
                strict_v22_citations=False,
            )
            # Ignore schema-adapter-only citation/V22-field checks (VAL-005/007/010);
            # strictly enforce ALL Al Brooks hard red lines (Barbwire, Tight Channel, TR mid,
            # geometry, SL ATR bounds & Trader's Equation R:R).
            blocking_issues = [
                iss for iss in val_res.issues if iss.rule_id not in ("VAL-005", "VAL-007", "VAL-010")
            ]
            if blocking_issues:
                msgs = [f"{iss.rule_id}: {iss.saw}" for iss in blocking_issues[:3]]
                fb = format_expected_vs_saw(blocking_issues)
                return "WAIT", msgs, fb, val_res.computed_net_rr
            return act, [], "", val_res.computed_net_rr

        def _validate_with_registry(
            v: _FridayStockChartVerdict,
        ) -> tuple[Literal["LONG", "SHORT", "CONDITIONAL", "WAIT"], list[str], str, Optional[float], list[str]]:
            reg_viols = _check_registry(v)
            if reg_viols:
                fb_reg = (
                    "VerifiedStructureRegistry 反复活拦截：\n"
                    + "\n".join(f"- {rv}" for rv in reg_viols)
                    + f"\n允许引用的 annotation_id 仅限：{registry.allowed_structure_ids if registry else []}。"
                )
                return "WAIT", list(reg_viols[:3]), fb_reg, None, reg_viols
            act_v, msgs_v, fb_v, rr_v = _validate_verdict(v)
            return act_v, msgs_v, fb_v, rr_v, []

        # V3.1 Stage 2: Pass-2 cache lookup + Bounded 2-attempt loop
        pass2_cache_hit = False
        p2_cache_key: Optional[str] = None
        verdict_obj: Optional[_FridayStockChartVerdict] = None
        model_used = self._primary_model
        latency_ms = 0

        if v3_active and bar_window_1h is not None and registry is not None and pass1_fallback_error is None:
            p2_cache_key = compute_pass2_cache_key(
                symbol=symbol,
                timeframe=bar_window_1h.timeframe,
                session_mode=bar_window_1h.session_mode,
                closed_bar_data_hash=bar_window_1h.closed_bar_data_hash,
                verified_registry_hash=registry.registry_hash(),
                selected_cards_hash=compute_selected_cards_hash(
                    [c.card_id for c in knowledge_bundle.selected_cards]
                ),
                objective_facts_version="v3.1-m2",
                model_version=self._primary_model,
                vision_mode=effective_vision_mode,
            )
            cached_p2 = self._stage_cache.get("pass2", p2_cache_key, fresh=fresh_rerun)
            if cached_p2 is not None:
                try:
                    verdict_obj = _FridayStockChartVerdict.model_validate(cached_p2["verdict"])
                    model_used = str(cached_p2.get("model_used", self._primary_model))
                    latency_ms = 0
                    pass2_cache_hit = True
                except Exception:
                    verdict_obj = None

        if verdict_obj is None:
            verdict_obj, model_used, latency_ms = await self._runner.run_structured(
                system_instruction=system_prompt,
                inputs=inputs,
                schema_cls=_FridayStockChartVerdict,
                run_id=run_id,
            )
            assert isinstance(verdict_obj, _FridayStockChartVerdict)

        initial_proposed_action = verdict_obj.verdict_action
        final_action, val_issue_msgs, repair_fb, computed_rr, reg_violations = _validate_with_registry(verdict_obj)
        downgraded = bool(val_issue_msgs)
        attempts_log: list[dict[str, Any]] = [
            {
                "attempt": 1,
                "model": model_used,
                "latency_ms": latency_ms,
                "proposed_action": verdict_obj.verdict_action,
                "validated_action": final_action,
                "computed_net_rr": computed_rr,
                "issues": list(val_issue_msgs),
                "registry_violations": list(reg_violations),
                "pass2_cache_hit": pass2_cache_hit,
            }
        ]

        # Single targeted repair pass if Attempt 1 failed geometric / R:R / Registry anti-resurrection check
        is_hard_unrepairable = (not reg_violations) and (
            snapshot_1h.is_barbwire
            or any("BPA-NEV-001" in m or "大周期纪律禁止" in m for m in val_issue_msgs)
        )
        if downgraded and repair_fb and not is_hard_unrepairable and not pass2_cache_hit:
            repair_inputs = list(inputs)
            repair_inputs[0] = {
                "type": "text",
                "text": (
                    user_text
                    + "\n\n=== 硬校验反馈（请做 1 次定向复核修正）===\n"
                    + repair_fb
                    + f"\n请严格按交易者方程复核真实结构位（顺势净空间 >= {min_wt_rr:.1f}R，逆势反转/MTR 目标空间 >= {min_rev_rr:.1f}R），"
                    "并严格只引用 Verified Structure Registry 内已通过 Python 验真的形态 ID；"
                    "若存在更合理的真实触发价/磁体目标请修正（或改用 CONDITIONAL 条件埋伏）；"
                    "若真实盘面空间确实不足或违背纪律，请诚实返回 verdict_action='WAIT'，并同步把 one_line_verdict_zh 改写为观望等待结论。"
                ),
            }
            try:
                repaired_obj, model_used2, latency_ms2 = await self._runner.run_structured(
                    system_instruction=system_prompt,
                    inputs=repair_inputs,
                    schema_cls=_FridayStockChartVerdict,
                    run_id=run_id,
                )
                assert isinstance(repaired_obj, _FridayStockChartVerdict)
                verdict_obj = repaired_obj
                model_used = model_used2
                latency_ms += latency_ms2
                final_action, val_issue_msgs, _, computed_rr, reg_violations = _validate_with_registry(verdict_obj)
                downgraded = bool(val_issue_msgs)
                attempts_log.append(
                    {
                        "attempt": 2,
                        "model": model_used2,
                        "latency_ms": latency_ms2,
                        "proposed_action": verdict_obj.verdict_action,
                        "validated_action": final_action,
                        "computed_net_rr": computed_rr,
                        "issues": list(val_issue_msgs),
                        "registry_violations": list(reg_violations),
                    }
                )
            except Exception as exc:
                logger.debug("Optional PA repair pass failed cleanly, keeping downgraded WAIT: %s", exc)

        # Persist verified Pass-2 output into independent Pass-2 stage cache
        if p2_cache_key is not None and not pass2_cache_hit:
            self._stage_cache.put(
                "pass2",
                p2_cache_key,
                {
                    "verdict": verdict_obj.model_dump(mode="json"),
                    "model_used": model_used,
                },
                fresh_rerun=fresh_rerun,
            )

        # Chart-vs-Verdict Direction Consistency Arbitration (risk validator wins conflicts)
        cond_plan = verdict_obj.conditional_plan if final_action == "CONDITIONAL" else None
        cond_dir = cond_plan.direction if cond_plan is not None else None
        final_drawable, direction_conflicts = enforce_direction_consistency(
            drawable_annotations,
            final_action,
            conditional_direction=cond_dir,
        )
        if direction_conflicts:
            conflict_tail = " ".join(direction_conflicts)
            verdict_obj = verdict_obj.model_copy(
                update={
                    "discipline_note_zh": f"{verdict_obj.discipline_note_zh.rstrip('。')}。{conflict_tail}"[:300]
                }
            )

        # Full append-only V3.1 JSONL audit (CLEAR_PASS/CLEAR_REJECT/BORDERLINE/INCONCLUSIVE/UNKNOWN/FALLBACK)
        if v3_active and bar_window_1h is not None:
            self._annotation_audit_logger.log_run(
                run_id=run_id,
                symbol=symbol,
                timeframe=bar_window_1h.timeframe,
                session_mode=bar_window_1h.session_mode,
                closed_bar_data_hash=bar_window_1h.closed_bar_data_hash,
                verifier_rules_version=self._verifier_config.rules_version,
                vision_mode=effective_vision_mode,
                pass1_cache_hit=pass1_cache_hit,
                pass1_fallback_error=pass1_fallback_error,
                fresh_rerun=fresh_rerun,
                raw_proposals=pass1_batch,
                verified_results=verif_res.all_results if verif_res is not None else [],
                selected_cards=[c.card_id for c in knowledge_bundle.selected_cards],
                omitted_cards=list(knowledge_bundle.omitted_cards),
                coverage_status=knowledge_bundle.coverage_status,
                registry_violations=reg_violations,
                direction_conflicts=direction_conflicts,
            )

        # Render crisp, upright Friday-style Telegram HTML card
        pure_pa_html_card = self._render_stock_card_html(
            symbol=symbol,
            snapshot_1d=snapshot_1d,
            snapshot_1h=snapshot_1h,
            verdict=verdict_obj,
            final_action=final_action,
            computed_rr=computed_rr,
            downgraded=downgraded,
            val_issue_msgs=val_issue_msgs,
            macro_overlay_line_zh=None,
        )
        html_card = (
            self._render_stock_card_html(
                symbol=symbol,
                snapshot_1d=snapshot_1d,
                snapshot_1h=snapshot_1h,
                verdict=verdict_obj,
                final_action=final_action,
                computed_rr=computed_rr,
                downgraded=downgraded,
                val_issue_msgs=val_issue_msgs,
                macro_overlay_line_zh=macro_overlay_line_zh,
            )
            if (macro_overlay_line_zh and macro_overlay_line_zh.strip())
            else pure_pa_html_card
        )

        cited = [
            {"card_id": c.card_id, "source_pages": c.source_pages}
            for c in (verdict_obj.cited_cards or [])
        ]
        if not cited:
            cited = [
                {"card_id": c.card_id, "source_pages": c.source_pages}
                for c in knowledge_bundle.selected_cards[:4]
            ]

        frozen_setup: Optional[FrozenPurePASetup] = None
        if final_action in ("LONG", "SHORT") and verdict_obj.setup_plan is not None:
            plan = verdict_obj.setup_plan
            ez_lo = round(min(plan.entry_zone_low, plan.entry_zone_high), 6)
            ez_hi = round(max(plan.entry_zone_low, plan.entry_zone_high), 6)
            entry_ref = round(0.5 * (ez_lo + ez_hi), 6)
            risk = abs(entry_ref - plan.stop_loss)
            reward = abs(plan.take_profit_1 - entry_ref)
            effective_rr = (
                round(float(computed_rr), 4)
                if computed_rr is not None
                else round(reward / max(risk, 1e-6), 4)
            )
            exec_tf: Literal["1D", "1H"] = "1D" if snapshot_1h.ltf_timeframe == "1D" else "1H"
            sig_label = snapshot_1h.recent_bars[-1].label if snapshot_1h.recent_bars else "B0"
            opp_trigger = (
                verdict_obj.bear_trigger_zh if final_action == "LONG" else verdict_obj.bull_trigger_zh
            ).strip()
            tech_counters: list[str] = []
            for raw_note in (
                opp_trigger,
                verdict_obj.discipline_note_zh,
                f"若收盘跌破/突破初始结构失效位 {plan.stop_loss:.2f}（{plan.invalidation_condition_zh}），原纯 PA 结构立即失效。",
            ):
                cleaned_note = _clean_display_prose(raw_note)
                if len(cleaned_note) >= 12 and cleaned_note not in tech_counters:
                    tech_counters.append(cleaned_note)

            setup_v22 = PurePASetupV22(
                has_valid_setup=True,
                execution_timeframe=exec_tf,
                market_cycle_assessment=snapshot_1h.ltf_market_cycle,
                always_in_assessment=snapshot_1h.always_in,
                direction=final_action,
                trade_style="SWING",
                setup_name=_clean_display_prose(plan.setup_name) or plan.setup_name,
                signal_bar_label=sig_label,
                entry_type=plan.entry_type,
                entry_zone_low=ez_lo,
                entry_zone_high=ez_hi,
                initial_invalidation_level=round(plan.stop_loss, 6),
                magnet_target_1=round(plan.take_profit_1, 6),
                magnet_target_2=(
                    round(plan.take_profit_2, 6) if plan.take_profit_2 is not None else None
                ),
                invalidation_condition_zh=_clean_display_prose(plan.invalidation_condition_zh)
                or plan.invalidation_condition_zh,
                matched_rule_ids=list(verdict_obj.matched_rule_ids or ["BPA-CTX-001"]),
                cited_cards=[
                    CardCitation(card_id=c["card_id"], source_pages=c["source_pages"])
                    for c in cited
                ],
                technical_counter_arguments=tech_counters[:4],
                rationale_zh=_clean_display_prose(verdict_obj.one_line_verdict_zh)
                or verdict_obj.one_line_verdict_zh,
            )
            frozen_sha = compute_frozen_pa_sha256(symbol, setup_v22)
            frozen_setup = FrozenPurePASetup(
                run_id=run_id,
                symbol=symbol,
                setup=setup_v22,
                computed_net_rr=effective_rr,
                immutable_payload_sha256=frozen_sha,
            )
            computed_rr = effective_rr

        self._record_card_audit(
            flow="analyze_stock",
            routed_cards=list(knowledge_bundle.selected_cards),
            model_used=model_used,
            latency_ms=latency_ms,
            symbol=symbol,
            run_id=run_id,
            proposed_action=initial_proposed_action,
            verdict_action=final_action,
            validator_downgraded=downgraded,
            validator_issues=val_issue_msgs,
            cited_cards=cited,
        )

        cond_trigger = float(cond_plan.trigger_price) if cond_plan is not None else None
        cond_inv = float(cond_plan.invalidation_level) if cond_plan is not None else None
        cond_tp1 = float(cond_plan.target_1) if cond_plan is not None else None
        cond_tp2 = float(cond_plan.target_2) if (cond_plan is not None and cond_plan.target_2 is not None) else None

        return StockPAAnalysisResult(
            symbol=symbol,
            verdict_action=final_action,
            html_card=html_card,
            model_used=model_used,
            latency_ms=latency_ms,
            validator_downgraded=downgraded,
            validator_issues=val_issue_msgs,
            cited_cards=cited,
            pure_pa_html_card=pure_pa_html_card,
            frozen_setup=frozen_setup,
            computed_net_rr=computed_rr,
            attempts_log=attempts_log,
            conditional_direction=cond_dir,
            conditional_trigger_price=cond_trigger,
            conditional_invalidation_level=cond_inv,
            conditional_target_1=cond_tp1,
            conditional_target_2=cond_tp2,
            verified_annotations=final_drawable,
            registry_violations=reg_violations,
            direction_conflicts=direction_conflicts,
            pass1_cache_hit=pass1_cache_hit,
            pass2_cache_hit=pass2_cache_hit,
            pass1_fallback_error=pass1_fallback_error,
        )

    def _render_stock_card_html(
        self,
        *,
        symbol: str,
        snapshot_1d: Optional[BPAStructureSnapshot],
        snapshot_1h: BPAStructureSnapshot,
        verdict: _FridayStockChartVerdict,
        final_action: Literal["LONG", "SHORT", "CONDITIONAL", "WAIT"],
        computed_rr: Optional[float],
        downgraded: bool,
        val_issue_msgs: list[str],
        macro_overlay_line_zh: Optional[str],
    ) -> str:
        from src.chart_renderer import should_plot_pb50

        if final_action == "CONDITIONAL" and verdict.conditional_plan is not None:
            cdir_zh = "做多" if verdict.conditional_plan.direction == "LONG" else "做空"
            badge = f"⚡ 条件埋伏{cdir_zh}（待触发）"
        else:
            badge = {
                "LONG": "🟢 顺势做多机会（LONG）",
                "SHORT": "🔴 顺势做空机会（SHORT）",
                "CONDITIONAL": "⚡ 条件埋伏（待触发）",
                "WAIT": "⏸️ 观望等待（WAIT）",
            }[final_action]

        # Dynamic cycle-aware key-level header strip (no more hardcoded 50%PB on every chart!)
        anchor_bits = [f"收盘 {snapshot_1h.current_price:.2f}"]
        if snapshot_1d is not None:
            anchor_bits.append(f"日线EMA20 {snapshot_1d.ema20_ltf:.2f}")
        dynamic_added = 0
        if snapshot_1h.htf_anchors is not None and snapshot_1h.htf_anchors.anchor_lines:
            for anc in snapshot_1h.htf_anchors.anchor_lines:
                if anc.kind == "1D_EMA20":
                    continue
                lbl_clean = anc.label.replace("1D ", "", 1)
                anchor_bits.append(lbl_clean)
                dynamic_added += 1
                if dynamic_added >= 3:
                    break
        elif snapshot_1d is not None:
            if snapshot_1d.ltf_market_cycle == "TRADING_RANGE" or snapshot_1d.cycle_uncertain:
                anchor_bits.append(f"区间 {snapshot_1d.range_low:.2f}~{snapshot_1d.range_high:.2f}")
            else:
                if should_plot_pb50(snapshot_1d) and snapshot_1d.pb_50_price is not None:
                    anchor_bits.append(f"50%回调 {snapshot_1d.pb_50_price:.2f}")
                if snapshot_1d.major_hl_price is not None:
                    anchor_bits.append(f"MHL主支撑 {snapshot_1d.major_hl_price:.2f}")
                if snapshot_1d.major_lh_price is not None:
                    anchor_bits.append(f"MLH主压力 {snapshot_1d.major_lh_price:.2f}")

        # State-machine invariant: when Layer-3 forces a downgrade to WAIT, NEVER emit
        # the stale rejected LONG/SHORT/CONDITIONAL entry verdict as the headline conclusion.
        if downgraded and final_action == "WAIT" and verdict.verdict_action != "WAIT":
            orig_zh = {"LONG": "做多", "SHORT": "做空", "CONDITIONAL": "条件埋伏"}.get(
                verdict.verdict_action, verdict.verdict_action
            )
            reason_summary = "；".join(val_issue_msgs[:2]) if val_issue_msgs else "未满足硬校验规则"
            conclusion_text = (
                f"原拟{orig_zh}结构未通过 Layer-3 硬校验（{reason_summary}），已强制降级为观望等待，暂不入场。"
            )
        else:
            conclusion_text = _clean_display_prose(verdict.one_line_verdict_zh)

        d1_cycle_code = (
            "UNCERTAIN"
            if (snapshot_1d is not None and snapshot_1d.cycle_uncertain)
            else snapshot_1h.htf_market_cycle
        )
        h1_cycle_code = "UNCERTAIN" if snapshot_1h.cycle_uncertain else snapshot_1h.ltf_market_cycle

        lines: list[str] = [
            f"📐 <b>{escape_html(symbol)} · {badge}</b>",
            f"日线 {_cycle_zh(d1_cycle_code)} → 1H {_cycle_zh(h1_cycle_code)}",
            f"📍 {' ｜ '.join(anchor_bits)}",
            "━━━━━━━━━━━━━━━━━━",
            f"<b>结论</b>：{escape_html(conclusion_text)}",
            "",
            f"<b>图中事实</b>\n{escape_html(_clean_display_prose(verdict.chart_facts_zh))}",
            "",
            "<b>阿布笔记拆解</b>",
        ]
        for pt in verdict.brooks_breakdown[:4]:
            clean_pt = _strip_empty_or_boilerplate(pt)
            if clean_pt:
                lines.append(f"• {escape_html(clean_pt)}")

        if final_action in ("LONG", "SHORT") and verdict.setup_plan is not None:
            p = verdict.setup_plan
            rr_str = f" ｜ 净空间 {computed_rr:.2f}R" if computed_rr is not None else ""
            tp_str = f"{p.take_profit_1:.2f}" + (
                f" / {p.take_profit_2:.2f}" if p.take_profit_2 is not None else ""
            )
            lines.extend(
                [
                    "",
                    f"<b>结构参考位（{escape_html(_clean_display_prose(p.setup_name))}{rr_str}）</b>",
                    f"• 入场参考区：{p.entry_zone_low:.2f} ~ {p.entry_zone_high:.2f}（{p.entry_type}）",
                    f"• 初始结构失效位：{p.stop_loss:.2f}",
                    f"• 潜在磁体目标：{tp_str}",
                    f"• 失效条件：{escape_html(_clean_display_prose(p.invalidation_condition_zh))}",
                ]
            )
        elif final_action == "CONDITIONAL" and verdict.conditional_plan is not None:
            cp = verdict.conditional_plan
            rr_str = f" ｜ 预估空间 {computed_rr:.2f}R" if computed_rr is not None else ""
            tp_str = f"{cp.target_1:.2f}" + (
                f" / {cp.target_2:.2f}" if cp.target_2 is not None else ""
            )
            lines.extend(
                [
                    "",
                    f"<b>⚡ 条件埋伏计划（{escape_html(_clean_display_prose(cp.setup_name))}{rr_str} · 未触价不提前进）</b>",
                    f"• 触发条件：{escape_html(_clean_display_prose(cp.trigger_condition_zh))}",
                    f"• 触发参考价：{cp.trigger_price:.2f}（Stop Order 思路）",
                    f"• 预估结构失效位：{cp.invalidation_level:.2f}",
                    f"• 潜在磁体目标：{tp_str}",
                ]
            )
        else:
            trig_block: list[str] = ["", "<b>观察与触发条件</b>"]
            if verdict.bull_trigger_zh.strip():
                trig_block.append(f"• 多头条件：{escape_html(_clean_display_prose(verdict.bull_trigger_zh))}")
            if verdict.bear_trigger_zh.strip():
                trig_block.append(f"• 空头条件：{escape_html(_clean_display_prose(verdict.bear_trigger_zh))}")
            if downgraded and val_issue_msgs:
                trig_block.append(
                    f"• 硬校验降级：{escape_html('；'.join(val_issue_msgs[:2]))}"
                )
            lines.extend(trig_block)

        lines.append(f"\n<b>纪律</b>：{escape_html(_clean_display_prose(verdict.discipline_note_zh))}")

        if macro_overlay_line_zh and macro_overlay_line_zh.strip():
            lines.append(f"<blockquote><b>宏观叠加</b>：{escape_html(macro_overlay_line_zh.strip())}</blockquote>")

        return _trim_html_safe("\n".join(lines), limit=3900)

    # ------------------------------------------------------------------
    # Flow 2: Direct Uploaded Chart Screenshot (Friday `#助手问答` clone+)
    # ------------------------------------------------------------------
    async def analyze_uploaded_chart(
        self,
        *,
        image_bytes: bytes,
        mime_type: str = "image/jpeg",
        user_caption: str = "",
    ) -> str:
        """Two-stage multimodal vision + all-112-card deep retrieval for any K-line screenshot."""
        b64_img = base64.b64encode(image_bytes).decode("utf-8")
        caption = (user_caption or "").strip()

        # Pass 1: Fast visual scan + exact selection from the compact 112-card catalog
        catalog_text = self.knowledge_router.build_compact_catalog_text()
        pass1_sys = (
            "你是 Al Brooks 价格行为（PA）知识库路由专家。"
            "看懂用户上传的 K 线截图及附带问题，从下方 112 张《Price Action 笔记》卡片目录中精确挑选 4~6 张最切题的 card_id：\n"
            "- 必须至少包含 1 张 TRAP 或 DISC 反证卡以防止确认偏误；\n"
            "- 若用户提到已成交价格/止损/盈亏/复盘，设 mode='trade_review'；\n"
            "- 若用户问某个具体结构问题（如“回补了哪个缺口”“这是不是双底”），设 mode='targeted_question'；\n"
            "- 否则设 mode='chart_analysis'。\n\n"
            "=== 112 张《Price Action 笔记》目录 ===\n"
            f"{catalog_text}"
        )
        pass1_inputs: list[dict[str, Any]] = [
            {
                "type": "text",
                "text": (
                    f"用户附带文字：{caption or '（无文字，请直接分析这张K线图）'}\n"
                    "请识别图中走势周期、核心形态，并挑选 4~6 张最相关的 card_id。"
                ),
            },
            {"type": "image", "data": b64_img, "mime_type": mime_type},
        ]

        selected_cards: list[LoadedCard] = []
        detected_mode: Literal["chart_analysis", "trade_review", "targeted_question"] = "chart_analysis"
        detected_sym_tf = ""

        try:
            sel_obj, _, _ = await self._runner.run_structured(
                system_instruction=pass1_sys,
                inputs=pass1_inputs,
                schema_cls=_VisualCardSelection,
            )
            assert isinstance(sel_obj, _VisualCardSelection)
            detected_mode = sel_obj.mode
            detected_sym_tf = sel_obj.detected_symbol_tf.strip()
            selected_cards = self.knowledge_router.load_cards_by_ids(
                sel_obj.selected_card_ids, include_trap_pair=True, max_cards=6
            )
        except Exception as exc:
            logger.warning("Pass-1 visual card selector fallback to lexical search: %s", exc)

        # Merge/fallback with 0-Token lexical matches if user caption contains explicit PA terms
        if caption:
            lex_cards = self.knowledge_router.search_by_query(caption, max_cards=4, include_trap_pair=True)
            existing_ids = {c.card_id for c in selected_cards}
            for lc in lex_cards:
                if lc.card_id not in existing_ids and len(selected_cards) < 6:
                    selected_cards.append(lc)
                    existing_ids.add(lc.card_id)
        if not selected_cards:
            selected_cards = self.knowledge_router.load_cards_by_ids(
                ["CARD-08-01", "CARD-08-04", "CARD-12-01", "CARD-19-02"],
                include_trap_pair=True,
                max_cards=5,
            )

        # Pass 2: Deep Friday-style visual analysis grounded in the FULL Markdown bodies of selected cards
        packed_cards = pack_cards_for_prompt(selected_cards, max_total_chars=22_000)
        mode_guidance = {
            "trade_review": (
                "当前为【历史交易复盘】模式：analysis_points 必须严格按「① 当时背景 → ② 结构与信号K质量 → ③ 原交易逻辑检视 → ④ 执行问题与改进点」展开，"
                "把卡片细则直接套用到用户这笔单子的进出场位置上。"
            ),
            "targeted_question": (
                "当前为【指定问题看图】模式：headline_zh 第一句话就直接、明确回答用户的具体问题（绝不绕弯），"
                "再用 chart_facts_zh 还原图上证据，用 analysis_points 给出笔记里的判定标准与反向提醒。"
            ),
            "chart_analysis": (
                "当前为【实战看图拆解】模式：先定性当前周期与是否可做（TR中部/单根K未确认则明确观望），"
                "chart_facts_zh 客观拆解已发生走势，analysis_points 把卡片细则套进具体K线与均线/区间位置，"
                "action_or_triggers_zh 写清多空各自等什么确认条件再进场以及结构失效参考。"
            ),
        }[detected_mode]

        pass2_sys = (
            "你是用户的私人 Al Brooks 价格行为（PA）实战教练，回答风格严格学习 Friday：极简、直击要害、客观克制、零废话。\n"
            f"{mode_guidance}\n"
            "【硬约束】\n"
            "1. 必须深度应用下方《Price Action 笔记》卡片正文中的具体细则、比例、统计概率与反证陷阱。正文中不要写页码括号（如 (p.4)）或 Markdown 反引号，页码仅填入 cited_pages_summary 供后台留痕。\n"
            "2. 严禁罗列卡片标题目录，严禁写“AI 回答仅用于学习交流，不构成投资建议”等废话，严禁臆造图上看不清的价格数字。\n"
            "3. 私人自用场景：若图上结构清晰且有明确刻度，可给客观结构参考位与多空触发条件；若在 TR 中部或方向未明，果断提示不追并给等待条件。\n\n"
            "=== 本次召回的《Price Action 笔记》无损卡片正文 ===\n"
            f"{packed_cards}"
        )
        pass2_inputs: list[dict[str, Any]] = [
            {
                "type": "text",
                "text": (
                    f"用户问题：{caption or '请按 Al Brooks PA 分析图中已发生的事实、核心结构与接下来的观察/入场条件。'}\n"
                    "请结合附带 K 线图与上面的完整笔记卡片作答。"
                ),
            },
            {"type": "image", "data": b64_img, "mime_type": mime_type},
        ]

        ans_obj, used_model, latency_ms = await self._runner.run_structured(
            system_instruction=pass2_sys,
            inputs=pass2_inputs,
            schema_cls=_FridayScreenshotAnswer,
        )
        assert isinstance(ans_obj, _FridayScreenshotAnswer)

        self._record_card_audit(
            flow="screenshot_qa",
            routed_cards=selected_cards,
            model_used=used_model,
            latency_ms=latency_ms,
            symbol=detected_sym_tf,
            question_preview=caption or "(image)",
            cited_pages_summary=ans_obj.cited_pages_summary,
        )

        mode_title = {
            "trade_review": "📝 交易复盘拆解",
            "targeted_question": "🔍 看图精答",
            "chart_analysis": "📐 K 线结构研判",
        }[ans_obj.mode]
        header_suffix = f" · {escape_html(detected_sym_tf)}" if detected_sym_tf else ""

        lines: list[str] = [
            f"<b>{mode_title}{header_suffix}</b>",
            "━━━━━━━━━━━━━━━━━━",
            f"<b>结论</b>：{escape_html(_clean_display_prose(ans_obj.headline_zh))}",
            "",
            f"<b>图中事实</b>\n{escape_html(_clean_display_prose(ans_obj.chart_facts_zh))}",
            "",
            "<b>阿布笔记拆解</b>",
        ]
        for pt in ans_obj.analysis_points[:5]:
            clean_pt = _strip_empty_or_boilerplate(pt)
            if clean_pt:
                lines.append(f"• {escape_html(clean_pt)}")

        action_label = "改进动作" if ans_obj.mode == "trade_review" else "观察与执行条件"
        lines.extend(
            [
                "",
                f"<b>{action_label}</b>\n{escape_html(_clean_display_prose(ans_obj.action_or_triggers_zh))}",
                f"\n<b>纪律</b>：{escape_html(_clean_display_prose(ans_obj.discipline_zh))}",
            ]
        )

        return _trim_html_safe("\n".join(lines), limit=3900)

    # ------------------------------------------------------------------
    # Flow 3: Direct Text PA Q&A (Ticker-Aware Real Charts + All 112 Cards)
    # ------------------------------------------------------------------
    async def answer_pa_question(self, question_text: str) -> str:
        """Answer stock-specific PA questions using real candles/charts OR theory questions from 112 cards."""
        q = (question_text or "").strip()
        if not q:
            return "直接发送你的 PA 问题、个股追问或 K 线截图即可，我会结合真实盘面与你的 112 张阿布笔记拆解。"

        # 1. Detect if the user is asking about a specific US equity (e.g. "sndk上一个做多时机是什么时候")
        known_syms = self._known_symbols_provider() if self._known_symbols_provider else set()
        sym = extract_symbol_from_question(q, known_symbols=known_syms)
        if sym and self._stock_context_provider is not None:
            stock_ctx = await self._stock_context_provider(sym)
            if stock_ctx is not None:
                return await self._answer_stock_specific_question(sym, q, stock_ctx)

        # 2. Pure Al Brooks PA theory / playbook Q&A from all 112 lossless cards
        cards = self.knowledge_router.search_by_query(q, max_cards=6, include_trap_pair=True)
        packed_cards = pack_cards_for_prompt(cards, max_total_chars=22_000)

        sys_prompt = (
            "你是用户的私人 Al Brooks 价格行为（PA）导师，回答风格像真人资深交易员 Friday：直击重点、口语自然但专业克制、零废话。\n"
            "【硬约束】\n"
            "1. 直接围绕用户问的点作答，所有量化标准、比例、统计概率与反证误区必须忠于下方用户的《Price Action 笔记》无损卡片正文。\n"
            "2. 正文中不要插入任何页码括号（如 (p.14)）或 Markdown 反引号；将参考页码仅填写在 JSON 的 cited_pages_summary 供后台审计。\n"
            "3. 严禁罗列卡片目录标题，严禁机械背书或堆砌套话/免责声明。\n\n"
            "=== 精准检索的《Price Action 笔记》无损卡片正文 ===\n"
            f"{packed_cards}"
        )

        ans_obj, used_model, latency_ms = await self._runner.run_structured(
            system_instruction=sys_prompt,
            inputs=f"用户提问：{q}\n请依据上述笔记卡片正文直接、清晰作答。",
            schema_cls=_FridayConceptAnswer,
        )
        assert isinstance(ans_obj, _FridayConceptAnswer)

        self._record_card_audit(
            flow="concept_qa",
            routed_cards=cards,
            model_used=used_model,
            latency_ms=latency_ms,
            question_preview=q,
            cited_pages_summary=ans_obj.cited_pages_summary,
        )

        lines: list[str] = [
            f"📖 <b>{escape_html(_clean_display_prose(ans_obj.topic_zh))}</b>",
            "━━━━━━━━━━━━━━━━━━",
            f"{escape_html(_clean_display_prose(ans_obj.definition_zh))}",
            "",
            "<b>识别重点</b>",
        ]
        for pt in ans_obj.identification_points[:4]:
            clean_pt = _strip_empty_or_boilerplate(pt)
            if clean_pt:
                lines.append(f"• {escape_html(clean_pt)}")

        lines.extend(["", "<b>分场景逻辑</b>"])
        for pt in ans_obj.scenario_logic[:4]:
            clean_pt = _strip_empty_or_boilerplate(pt)
            if clean_pt:
                lines.append(f"• {escape_html(clean_pt)}")

        lines.append(f"\n<blockquote><b>误区与陷阱</b>：{escape_html(_clean_display_prose(ans_obj.pitfalls_zh))}</blockquote>")

        return _trim_html_safe("\n".join(lines), limit=3900)

    async def _answer_stock_specific_question(
        self,
        symbol: str,
        question_text: str,
        stock_ctx: dict[str, Any],
    ) -> str:
        """Answer a concrete question about a real US stock using its dated 1D/1H OHLCV + charts + 112 cards."""
        # Combine query-matched cards + chart-structure routed cards for deep domain grounding
        cards = self.knowledge_router.search_by_query(question_text, max_cards=4, include_trap_pair=True)
        seen_ids = {c.card_id for c in cards}
        routed_cards = stock_ctx.get("routed_cards") or []
        for rc in routed_cards:
            if rc.card_id not in seen_ids and len(cards) < 6:
                cards.append(rc)
                seen_ids.add(rc.card_id)
        packed_cards = pack_cards_for_prompt(cards, max_total_chars=18_000)

        sys_prompt = (
            f"你是精通 Al Brooks 价格行为学（PA）的私人美股实战交易员，现在用户正在问关于真实美股 {symbol} 的具体盘面问题。\n"
            "【核心要求——像真人看盘一样直接回答，绝不机械背教科书！】\n"
            "1. 你面前有该股真实带日期的 1D/1H OHLCV + EMA20 明细表，以及附带的真实 K 线图。必须仔细核对每一天/每一小时的具体日期、高低收、影线与跟随柱（FT）。\n"
            "2. direct_answer_zh 第一句话就直接、明确给出答案（例如问“上一个做多时机是什么时候”，就直接点出精确日期、价位、形态类型；如果近一段根本没有合格高胜率时机，就坦白说没有并指出最近一次勉强候选及为何不合格）。\n"
            "3. evidence_points 用 2~4 条具体盘面证据把真实 K 线日期/价位与下方《Price Action 笔记》无损卡片里的细则自然融合起来讲。\n"
            "4. 正文里不要写任何页码括号（如 (p.4, p.8)）和 Markdown 反引号（如 `AIS`），保持纯中文流畅阅读；参考页码仅填在 JSON 的 cited_pages_summary 字段供后台记录。\n"
            "5. 严禁套用“识别重点 / 分场景逻辑”这种僵硬教科书腔，严禁复述卡片目录标题，严禁编造表里不存在的日期或价格，严禁输出免责声明。\n\n"
            "=== 相关《Price Action 笔记》无损卡片正文 ===\n"
            f"{packed_cards}"
        )

        bars_text = str(stock_ctx.get("bars_prompt_text") or "")
        inputs: list[dict[str, Any]] = [
            {
                "type": "text",
                "text": (
                    f"用户针对 {symbol} 的提问：{question_text}\n\n"
                    f"{bars_text}\n\n"
                    "请结合上面的真实带日期 K 线明细与附带图表，直接回答用户的具体问题。"
                ),
            }
        ]
        for p in (stock_ctx.get("chart_paths") or [])[:3]:
            path_obj = Path(p)
            if path_obj.exists():
                inputs.append(
                    {
                        "type": "image",
                        "data": base64.b64encode(path_obj.read_bytes()).decode("utf-8"),
                        "mime_type": "image/png",
                    }
                )

        ans_obj, used_model, latency_ms = await self._runner.run_structured(
            system_instruction=sys_prompt,
            inputs=inputs,
            schema_cls=_FridayStockQuestionAnswer,
        )
        assert isinstance(ans_obj, _FridayStockQuestionAnswer)

        self._record_card_audit(
            flow="stock_qa",
            routed_cards=cards,
            model_used=used_model,
            latency_ms=latency_ms,
            symbol=symbol,
            question_preview=question_text,
            cited_pages_summary=ans_obj.cited_pages_summary,
        )

        header_meta = str(stock_ctx.get("header_meta_zh") or "").strip()
        lines: list[str] = [f"🎯 <b>{escape_html(symbol)} · 实盘 PA 精答</b>"]
        if header_meta:
            lines.append(escape_html(header_meta))
        lines.append("━━━━━━━━━━━━━━━━━━")
        lines.append(escape_html(_clean_display_prose(ans_obj.direct_answer_zh)))
        lines.append("")
        lines.append("<b>盘面与 K 线依据</b>")
        for pt in ans_obj.evidence_points[:4]:
            clean_pt = _strip_empty_or_boilerplate(pt)
            if clean_pt:
                lines.append(f"• {escape_html(clean_pt)}")

        lines.append(f"\n<blockquote><b>当前位置与观察</b>：{escape_html(_clean_display_prose(ans_obj.current_takeaway_zh))}</blockquote>")

        return _trim_html_safe("\n".join(lines), limit=3900)
