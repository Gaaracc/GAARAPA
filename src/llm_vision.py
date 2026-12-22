"""Layer 2: Multimodal Vision LLM Gateway + Offline Deterministic Reference Analyst.

Supports:
- Google Gemini via current `google-genai` Interactions API (`client.interactions.create`)
- OpenAI via `openai` Chat Completions Structured Output
- Anthropic via `anthropic` Tool-Use Forced JSON Schema
- OfflineHeuristicAnalyst for zero-cost Layer-1 + Layer-3 verification without API keys
"""

from __future__ import annotations

import base64
import json
import os
import time
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Optional

from src.schemas import BPAStructureSnapshot, LLMUsageStats, PurePASetup


class VisionPAAnalyst(ABC):
    """Abstract interface for Layer-2 Al Brooks visual + contextual reasoning."""

    @abstractmethod
    def analyze(
        self,
        rules_text: str,
        snapshot: BPAStructureSnapshot,
        image_paths: list[Path],
        repair_feedback: Optional[str] = None,
        dead_ends: Optional[list[str]] = None,
    ) -> tuple[PurePASetup, LLMUsageStats]: ...


def build_pa_prompts(
    rules_text: str,
    snapshot: BPAStructureSnapshot,
    repair_feedback: Optional[str] = None,
    dead_ends: Optional[list[str]] = None,
) -> tuple[str, str]:
    """Assemble clean-room Al Brooks system & user prompts (strictly zero macro/news data)."""
    system_prompt = (
        "You are a senior institutional price action trader trained exclusively in "
        "Al Brooks Price Action (BPA).\n"
        "Strict rules:\n"
        "1. Rely ONLY on the provided 3-scale charts (Macro, Context, Micro), the deterministic "
        "Layer-1 snapshot JSON, and the Al Brooks Core Rules below.\n"
        "2. Context (Market Cycle & Always In) overrides isolated candle patterns. "
        "You may confirm OR reject Layer-1 candidate patterns if the visual context shows a trap.\n"
        "3. When uncertain or any NEVER rule applies (Barbwire, fading Tight Channel without TLB, "
        "mid-range TR chasing), set has_valid_setup=false and direction='NONE'.\n"
        "4. Every cited rule ID in matched_rule_ids MUST appear verbatim in the rules below.\n\n"
        "=== AL BROOKS CORE RULES ===\n"
        f"{rules_text}"
    )

    user_parts = [
        "Analyze the attached three-scale charts in order: [1/3 MACRO], [2/3 CONTEXT], [3/3 MICRO].",
        "Here is the deterministic Layer-1 BPA Structure Snapshot (zero look-ahead):",
        json.dumps(snapshot.to_compact_prompt_dict(), ensure_ascii=False, indent=2),
    ]

    if dead_ends:
        user_parts.append(
            "Previously attempted plans that FAILED deterministic checks (do NOT repeat):\n"
            + "\n".join(f"- {d}" for d in dead_ends)
        )
    if repair_feedback:
        user_parts.append(
            "=== VALIDATOR REPAIR FEEDBACK ===\n"
            f"{repair_feedback}\n"
            "Fix the geometric/rule violation cleanly if a genuine setup still exists; "
            "otherwise honestly return has_valid_setup=false."
        )

    return system_prompt, "\n\n".join(user_parts)


def _encode_image_b64(path: Path) -> str:
    return base64.b64encode(path.read_bytes()).decode("utf-8")


class GeminiInteractionsAnalyst(VisionPAAnalyst):
    """Google Gemini multimodal structured analyst using `google-genai` Interactions API."""

    def __init__(self, model: str = "gemini-4-hydrogen", api_key: Optional[str] = None):
        from google import genai

        self.model = model
        key = api_key or os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
        if not key:
            raise ValueError("Missing GEMINI_API_KEY (or GOOGLE_API_KEY) for Gemini provider.")
        self.client = genai.Client(api_key=key)

    def analyze(
        self,
        rules_text: str,
        snapshot: BPAStructureSnapshot,
        image_paths: list[Path],
        repair_feedback: Optional[str] = None,
        dead_ends: Optional[list[str]] = None,
    ) -> tuple[PurePASetup, LLMUsageStats]:
        system_prompt, user_prompt = build_pa_prompts(rules_text, snapshot, repair_feedback, dead_ends)
        inputs: list[dict] = [{"type": "text", "text": user_prompt}]
        for p in image_paths:
            inputs.append(
                {
                    "type": "image",
                    "data": _encode_image_b64(p),
                    "mime_type": "image/png",
                }
            )

        t0 = time.perf_counter()
        interaction = self.client.interactions.create(
            model=self.model,
            system_instruction=system_prompt,
            input=inputs,
            response_format={
                "type": "text",
                "mime_type": "application/json",
                "schema": PurePASetup.model_json_schema(),
            },
            store=False,
        )
        latency_ms = int((time.perf_counter() - t0) * 1000)

        parsed = PurePASetup.model_validate_json(interaction.output_text)
        usage_obj = getattr(interaction, "usage", None)
        in_tok = int(getattr(usage_obj, "total_input_tokens", 0) or getattr(usage_obj, "input_tokens", 0) or 0)
        out_tok = int(getattr(usage_obj, "total_output_tokens", 0) or getattr(usage_obj, "output_tokens", 0) or 0)
        est_cost = (in_tok * 0.5 + out_tok * 2.0) / 1_000_000.0
        return parsed, LLMUsageStats(
            provider="google",
            model=self.model,
            input_tokens=in_tok,
            output_tokens=out_tok,
            latency_ms=latency_ms,
            estimated_cost_usd=round(est_cost, 6),
        )


class OpenAIVisionAnalyst(VisionPAAnalyst):
    """OpenAI multimodal structured analyst."""

    def __init__(
        self,
        model: str = "gpt-4o",
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
    ):
        from openai import OpenAI

        self.model = model
        key = api_key or os.getenv("OPENAI_API_KEY")
        if not key:
            raise ValueError("Missing OPENAI_API_KEY for OpenAI provider.")
        self.client = OpenAI(api_key=key, base_url=base_url or os.getenv("OPENAI_BASE_URL") or None)

    def analyze(
        self,
        rules_text: str,
        snapshot: BPAStructureSnapshot,
        image_paths: list[Path],
        repair_feedback: Optional[str] = None,
        dead_ends: Optional[list[str]] = None,
    ) -> tuple[PurePASetup, LLMUsageStats]:
        system_prompt, user_prompt = build_pa_prompts(rules_text, snapshot, repair_feedback, dead_ends)
        content: list[dict] = [{"type": "text", "text": user_prompt}]
        for p in image_paths:
            content.append(
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:image/png;base64,{_encode_image_b64(p)}"},
                }
            )

        t0 = time.perf_counter()
        resp = self.client.beta.chat.completions.parse(
            model=self.model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": content},
            ],
            response_format=PurePASetup,
            temperature=0.1,
        )
        latency_ms = int((time.perf_counter() - t0) * 1000)
        parsed = resp.choices[0].message.parsed
        usage = resp.usage
        in_tok = int(usage.prompt_tokens) if usage else 0
        out_tok = int(usage.completion_tokens) if usage else 0
        est_cost = (in_tok * 2.5 + out_tok * 10.0) / 1_000_000.0
        return parsed, LLMUsageStats(
            provider="openai",
            model=self.model,
            input_tokens=in_tok,
            output_tokens=out_tok,
            latency_ms=latency_ms,
            estimated_cost_usd=round(est_cost, 6),
        )


class AnthropicVisionAnalyst(VisionPAAnalyst):
    """Anthropic Claude multimodal structured analyst using forced tool schema."""

    def __init__(self, model: str = "claude-sonnet-4-5", api_key: Optional[str] = None):
        from anthropic import Anthropic

        self.model = model
        key = api_key or os.getenv("ANTHROPIC_API_KEY")
        if not key:
            raise ValueError("Missing ANTHROPIC_API_KEY for Anthropic provider.")
        self.client = Anthropic(api_key=key)

    def analyze(
        self,
        rules_text: str,
        snapshot: BPAStructureSnapshot,
        image_paths: list[Path],
        repair_feedback: Optional[str] = None,
        dead_ends: Optional[list[str]] = None,
    ) -> tuple[PurePASetup, LLMUsageStats]:
        system_prompt, user_prompt = build_pa_prompts(rules_text, snapshot, repair_feedback, dead_ends)
        content: list[dict] = []
        for p in image_paths:
            content.append(
                {
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": "image/png",
                        "data": _encode_image_b64(p),
                    },
                }
            )
        content.append({"type": "text", "text": user_prompt})

        t0 = time.perf_counter()
        resp = self.client.messages.create(
            model=self.model,
            max_tokens=1600,
            temperature=0.1,
            system=system_prompt,
            messages=[{"role": "user", "content": content}],
            tools=[
                {
                    "name": "submit_pa_setup",
                    "description": "Submit the structured Al Brooks Price Action assessment.",
                    "input_schema": PurePASetup.model_json_schema(),
                }
            ],
            tool_choice={"type": "tool", "name": "submit_pa_setup"},
        )
        latency_ms = int((time.perf_counter() - t0) * 1000)

        tool_block = next(b for b in resp.content if b.type == "tool_use")
        parsed = PurePASetup.model_validate(tool_block.input)
        in_tok = int(resp.usage.input_tokens)
        out_tok = int(resp.usage.output_tokens)
        est_cost = (in_tok * 3.0 + out_tok * 15.0) / 1_000_000.0
        return parsed, LLMUsageStats(
            provider="anthropic",
            model=self.model,
            input_tokens=in_tok,
            output_tokens=out_tok,
            latency_ms=latency_ms,
            estimated_cost_usd=round(est_cost, 6),
        )


class OfflineHeuristicAnalyst(VisionPAAnalyst):
    """Zero-cost deterministic stand-in for offline POC-1 harness & geometry verification."""

    def analyze(
        self,
        rules_text: str,
        snapshot: BPAStructureSnapshot,
        image_paths: list[Path],
        repair_feedback: Optional[str] = None,
        dead_ends: Optional[list[str]] = None,
    ) -> tuple[PurePASetup, LLMUsageStats]:
        t0 = time.perf_counter()
        atr = max(snapshot.atr_20_ltf, 1e-6)
        b0 = snapshot.recent_bars[-1]

        def _no_trade(reason: str, rule_id: str) -> tuple[PurePASetup, LLMUsageStats]:
            setup = PurePASetup(
                has_valid_setup=False,
                market_cycle_assessment=snapshot.ltf_market_cycle,
                always_in_assessment=snapshot.always_in,
                direction="NONE",
                trade_style="NONE",
                setup_name="NONE",
                entry_type="NONE",
                invalidation_condition="N/A",
                matched_rule_ids=[rule_id],
                rejected_candidates=[c.pattern_type for c in snapshot.candidate_patterns],
                rationale_zh=reason,
            )
            return setup, LLMUsageStats(
                provider="offline_heuristic",
                model="deterministic-v1",
                latency_ms=int((time.perf_counter() - t0) * 1000),
            )

        # 1. Hard NEVER guard: Barbwire
        if snapshot.is_barbwire:
            return _no_trade("检测到铁丝网(Barbwire)重叠十字星紧贴走平EMA20，禁止交易。", "BPA-NEV-001")

        tr_span = max(snapshot.range_high - snapshot.range_low, 1e-9)

        # 2. Pick highest-priority aligned candidate or pullback H2/L2 setup
        chosen_dir: Optional[str] = None
        setup_name = "NONE"
        rules: list[str] = []
        confirmed: list[str] = []

        priority_order = [
            "HEAD_AND_SHOULDERS_TOP",
            "HEAD_AND_SHOULDERS_BOTTOM",
            "WEDGE_BOTTOM",
            "WEDGE_TOP",
            "DOUBLE_BOTTOM",
            "DOUBLE_TOP",
            "TRADING_RANGE_FAILED_BO_BULL",
            "TRADING_RANGE_FAILED_BO_BEAR",
            "BREAKOUT_BULL",
            "BREAKOUT_BEAR",
        ]
        cand_by_type = {c.pattern_type: c for c in snapshot.candidate_patterns}

        for ptype in priority_order:
            cand = cand_by_type.get(ptype)
            if cand is None or cand.direction_hint not in ("BULLISH", "BEARISH"):
                continue
            cand_dir = "LONG" if cand.direction_hint == "BULLISH" else "SHORT"

            # Never fade a tight channel without TLB
            if snapshot.ltf_market_cycle in ("SPIKE_BULL", "TIGHT_BULL_CHANNEL") and cand_dir == "SHORT" and not snapshot.has_trendline_break:
                continue
            if snapshot.ltf_market_cycle in ("SPIKE_BEAR", "TIGHT_BEAR_CHANNEL") and cand_dir == "LONG" and not snapshot.has_trendline_break:
                continue

            # Require a decisive directional signal bar (reject doji hesitation bars on reversals)
            if cand_dir == "LONG" and (b0.is_doji or b0.close_pos < 0.55):
                continue
            if cand_dir == "SHORT" and (b0.is_doji or b0.close_pos > 0.45):
                continue

            # Trading Range BLSHS anchor check: verify pattern originated from the proper TR extreme
            if snapshot.ltf_market_cycle == "TRADING_RANGE":
                anchor_price = cand.key_points[-1][1] if cand.key_points else snapshot.current_price
                anchor_pos = (anchor_price - snapshot.range_low) / tr_span
                if ptype == "HEAD_AND_SHOULDERS_TOP":
                    if anchor_pos < 0.50:
                        continue
                elif ptype == "HEAD_AND_SHOULDERS_BOTTOM":
                    if anchor_pos > 0.50:
                        continue
                elif cand_dir == "LONG":
                    is_tr_bo_up = (
                        "BREAKOUT" in ptype
                        and snapshot.tr_breakout_state in ("BO_ATTEMPT", "BREAKOUT_CONFIRMED")
                        and snapshot.tr_breakout_direction == "UP"
                    )
                    if (not is_tr_bo_up) and (anchor_pos > 0.35 or snapshot.range_position_pct > 0.65):
                        continue
                elif cand_dir == "SHORT":
                    is_tr_bo_dn = (
                        "BREAKOUT" in ptype
                        and snapshot.tr_breakout_state in ("BO_ATTEMPT", "BREAKOUT_CONFIRMED")
                        and snapshot.tr_breakout_direction == "DOWN"
                    )
                    if (not is_tr_bo_dn) and (anchor_pos < 0.65 or snapshot.range_position_pct < 0.35):
                        continue

            chosen_dir = cand_dir
            setup_name = ptype
            confirmed = [ptype]
            if "BREAKOUT" in ptype:
                rules = ["BPA-MC-001", "BPA-ENT-002", "BPA-EXT-001", "BPA-EXT-002"]
            elif "WEDGE" in ptype:
                rules = ["BPA-ENT-003", "BPA-EXT-001", "BPA-EXT-002"]
            elif "HEAD_AND_SHOULDERS" in ptype or "DOUBLE" in ptype:
                rules = ["BPA-ENT-004", "BPA-EXT-001", "BPA-EXT-002"]
            else:
                rules = ["BPA-MC-004", "BPA-ENT-005", "BPA-EXT-001", "BPA-EXT-002"]
            break

        # Reject dead-center TR chop when no extreme-origin structural MTR exists
        if chosen_dir is None and snapshot.ltf_market_cycle == "TRADING_RANGE" and 0.35 <= snapshot.range_position_pct <= 0.65:
            return _no_trade("交易区间中轴(35%-65%)多空拉锯，遵循BLSHS严禁追单。", "BPA-NEV-003")

        # Fallback: clean trend pullback H2 / L2 or MAG-20
        if chosen_dir is None:
            recent_tags = [b.bar_count_tag for b in snapshot.recent_bars[-3:] if b.bar_count_tag]
            if snapshot.ltf_market_cycle in ("TIGHT_BULL_CHANNEL", "BROAD_BULL_CHANNEL") and (
                any(t in ("H1", "H2", "H3") for t in recent_tags) or snapshot.is_mag_20_gap_bar
            ) and b0.close_pos >= 0.55 and not b0.is_doji:
                chosen_dir = "LONG"
                setup_name = f"Bull Pullback {recent_tags[-1] if recent_tags else 'MAG20'}"
                rules = ["BPA-MC-002", "BPA-ENT-001", "BPA-EXT-001", "BPA-EXT-002"]
            elif snapshot.ltf_market_cycle in ("TIGHT_BEAR_CHANNEL", "BROAD_BEAR_CHANNEL") and (
                any(t in ("L1", "L2", "L3") for t in recent_tags) or snapshot.is_mag_20_gap_bar
            ) and b0.close_pos <= 0.45 and not b0.is_doji:
                chosen_dir = "SHORT"
                setup_name = f"Bear Pullback {recent_tags[-1] if recent_tags else 'MAG20'}"
                rules = ["BPA-MC-002", "BPA-ENT-001", "BPA-EXT-001", "BPA-EXT-002"]

        if chosen_dir is None:
            return _no_trade("当前语境下无满足 Al Brooks 高胜率条件的清晰入场结构，观望。", "BPA-NEV-005")

        # Build clean structural Entry / SL / TP1 / TP2
        # For Breakout Spikes, anchor stop under the last 2 breakout bars (avoid over-wide pre-BO low)
        sl_bars = snapshot.recent_bars[-2:] if snapshot.ltf_market_cycle in ("SPIKE_BULL", "SPIKE_BEAR") else snapshot.recent_bars[-4:]
        recent_low = min(b.low for b in sl_bars)
        recent_high = max(b.high for b in sl_bars)

        if chosen_dir == "LONG":
            entry = round(snapshot.current_price, 4)
            raw_sl = min(recent_low - 0.25 * atr, entry - 0.9 * atr)
            sl = round(max(raw_sl, entry - 3.4 * atr), 4)
            risk = max(entry - sl, 0.5 * atr)
            tp1 = round(entry + 2.3 * risk, 4)
            tp2 = round(entry + 3.4 * risk, 4)
            inv = f"15m 实体跌破结构低点 {sl:.4f} 失效"
        else:
            entry = round(snapshot.current_price, 4)
            raw_sl = max(recent_high + 0.25 * atr, entry + 0.9 * atr)
            sl = round(min(raw_sl, entry + 3.4 * atr), 4)
            risk = max(sl - entry, 0.5 * atr)
            tp1 = round(entry - 2.3 * risk, 4)
            tp2 = round(entry - 3.4 * risk, 4)
            inv = f"15m 实体突破结构高点 {sl:.4f} 失效"

        setup = PurePASetup(
            has_valid_setup=True,
            market_cycle_assessment=snapshot.ltf_market_cycle,
            always_in_assessment=snapshot.always_in,
            direction=chosen_dir,
            trade_style="SWING",
            setup_name=setup_name,
            signal_bar_label=b0.label,
            entry_type="STOP" if (chosen_dir == "LONG" and b0.close_pos >= 0.35) or (chosen_dir == "SHORT" and b0.close_pos <= 0.65) else "LIMIT",
            entry_price=entry,
            stop_loss=sl,
            take_profit_1=tp1,
            take_profit_2=tp2,
            invalidation_condition=inv,
            matched_rule_ids=rules,
            confirmed_patterns=confirmed,
            rationale_zh=f"Layer-1 检测到 {setup_name}，处于 {snapshot.ltf_market_cycle} 语境，满足阿布结构止损与>=2R 交易者方程。",
        )
        return setup, LLMUsageStats(
            provider="offline_heuristic",
            model="deterministic-v1",
            latency_ms=int((time.perf_counter() - t0) * 1000),
        )


def create_vision_analyst(provider: str, model: str) -> VisionPAAnalyst:
    p = provider.strip().lower()
    if p == "offline":
        return OfflineHeuristicAnalyst()
    if p == "google":
        return GeminiInteractionsAnalyst(model=model)
    if p == "openai":
        return OpenAIVisionAnalyst(model=model)
    if p == "anthropic":
        return AnthropicVisionAnalyst(model=model)
    raise ValueError(f"Unsupported LLM_PROVIDER: {provider}. Choose from google, openai, anthropic, offline.")
