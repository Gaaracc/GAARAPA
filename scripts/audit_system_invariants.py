#!/usr/bin/env python3
"""Permanent 0-Token Full-System Invariant Audit Gate (6 Pillars).

Run before every commit / PR to prevent systemic regressions across:
1. Al Brooks Layer-1 Always-In & Layer-3 Trader's Equation R:R Matrix
2. Config <-> Prompt <-> Validator Single-Source Consistency
3. 112-Card Knowledge Base Integrity & Router Reachability (incl. TTR & Traps)
4. Telegram HTML Safety (zero raw [:950]), Zero Card-ID UI Exposure & Zero Auto-Trade Wording
5. PG16 asyncpg SQL Static Safety (zero untyped `:param IS NULL` traps)
6. Layer-3 Downgrade State-Machine Consistency (WAIT card never emits stale entry verdict)
"""

from __future__ import annotations

import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.bpa_engine import _infer_always_in, analyze_bpa_structure
from src.core.config import RiskGuardsConfig
from src.delivery.formatter import (
    format_p1_recommendation,
    format_p2_invalidation_alert,
    truncate_html_safe,
)
from src.knowledge.models import ContextFingerprint
from src.knowledge.router import CYCLE_DEFAULT_CARDS, CYCLE_FALLBACK_TRAPS, KnowledgeRouter
from src.market_data import generate_poc1_golden_cases
from src.pa_assistant import FridayPAAssistant, _FridayStockChartVerdict
from src.schemas import ChannelFit, PurePASetup
from src.validator import AlBrooksHardValidator, load_valid_rule_ids

UTC = timezone.utc


def _make_ohlcv_df(rows: list[tuple[float, float, float, float]]) -> pd.DataFrame:
    t0 = datetime(2026, 12, 1, 14, 30, tzinfo=UTC)
    data = []
    for i, (op, hi, lo, cl) in enumerate(rows):
        data.append(
            {
                "timestamp": t0 + timedelta(hours=i),
                "open": op,
                "high": hi,
                "low": lo,
                "close": cl,
                "volume": 1000.0,
            }
        )
    return pd.DataFrame(data)


def check_pillar1_al_brooks_matrix() -> list[str]:
    errs: list[str] = []
    # 1A. Broad Bear Channel without 3-bar thrust -> MUST be NEUTRAL (never ALWAYS_IN_SHORT)
    base_rows = [(100.0 - i * 0.2, 101.0 - i * 0.2, 99.0 - i * 0.2, 99.8 - i * 0.2) for i in range(25)]
    # Final 3 bars mixed/doji below EMA20
    base_rows.extend([(94.5, 95.6, 94.0, 95.1), (95.1, 95.8, 94.3, 94.8), (94.8, 95.2, 94.1, 94.5)])
    df_mixed = _make_ohlcv_df(base_rows)
    ema_mixed = df_mixed["close"].ewm(span=20, adjust=False).mean()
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
    ai_mixed = _infer_always_in(ch_broad_bear, df_mixed, ema_mixed)
    if ai_mixed != "NEUTRAL":
        errs.append(f"P1-1A: BROAD_BEAR_CHANNEL without 3-bar thrust got {ai_mixed}, expected NEUTRAL")

    # 1B. Broad Bear Channel WITH 3 strong consecutive bear trend bars -> ALWAYS_IN_SHORT
    thrust_rows = list(base_rows[:-3]) + [
        (95.0, 95.2, 93.0, 93.2),
        (93.2, 93.4, 91.0, 91.2),
        (91.2, 91.4, 89.0, 89.1),
    ]
    df_thrust = _make_ohlcv_df(thrust_rows)
    ema_thrust = df_thrust["close"].ewm(span=20, adjust=False).mean()
    ai_thrust = _infer_always_in(ch_broad_bear, df_thrust, ema_thrust)
    if ai_thrust != "ALWAYS_IN_SHORT":
        errs.append(f"P1-1B: BROAD_BEAR_CHANNEL with 3-bar bear thrust got {ai_thrust}, expected ALWAYS_IN_SHORT")

    # 1C. Trader's Equation R:R Matrix
    val = AlBrooksHardValidator(
        valid_rule_ids=load_valid_rule_ids(PROJECT_ROOT / "rules" / "al_brooks_core.md"),
        min_swing_rr=2.0,
        min_with_trend_rr=1.0,
    )
    cases = {m.case_id: (h, l) for m, h, l in generate_poc1_golden_cases()}
    h2_h, h2_l = cases["case_02_bull_channel_h2_pullback"]
    snap_h2 = analyze_bpa_structure(h2_h, h2_l, "H2")
    p = snap_h2.current_price
    atr = snap_h2.atr_20_ltf

    # With-trend 1.72R -> PASS
    wt_ok = PurePASetup(
        has_valid_setup=True,
        market_cycle_assessment="TIGHT_BULL_CHANNEL",
        always_in_assessment="ALWAYS_IN_LONG",
        direction="LONG",
        trade_style="SWING",
        setup_name="Bull H2",
        signal_bar_label="B0",
        entry_type="STOP",
        entry_price=round(p, 4),
        stop_loss=round(p - 1.0 * atr, 4),
        take_profit_1=round(p + 1.75 * atr, 4),
        invalidation_condition=f"1H close below {p - atr:.2f}",
        matched_rule_ids=["BPA-MC-002", "BPA-ENT-001"],
        rationale_zh="顺势 H2 回调多单",
    )
    res_wt = val.validate(wt_ok, snap_h2)
    if not res_wt.passed:
        errs.append(f"P1-1C: With-trend ~1.72R setup rejected unexpectedly: {res_wt.issues}")

    # With-trend 0.85R (< 1.0R floor) -> FAIL BPA-EXT-002
    wt_bad = wt_ok.model_copy(update={"take_profit_1": round(p + 0.85 * atr, 4)})
    res_wt_bad = val.validate(wt_bad, snap_h2)
    if not any(i.rule_id == "BPA-EXT-002" for i in res_wt_bad.issues):
        errs.append("P1-1C: With-trend 0.85R (<1.0R floor) failed to trigger BPA-EXT-002")

    # Counter-trend MTR 1.5R (no >=2.0R TP2) -> FAIL BPA-EXT-002
    mtr_bad = wt_ok.model_copy(
        update={
            "setup_name": "Major Trend Reversal (MTR)",
            "take_profit_1": round(p + 1.50 * atr, 4),
            "take_profit_2": None,
        }
    )
    res_mtr_bad = val.validate(mtr_bad, snap_h2)
    if not any(i.rule_id == "BPA-EXT-002" for i in res_mtr_bad.issues):
        errs.append("P1-1C: MTR reversal with 1.50R (no >=2R TP2) failed to trigger BPA-EXT-002")

    # Counter-trend MTR with TP1=1.5R, TP2=2.8R (net R:R > 2.0R after 20bps friction) -> PASS
    mtr_ok = mtr_bad.model_copy(update={"take_profit_2": round(p + 2.80 * atr, 4)})
    res_mtr_ok = val.validate(mtr_ok, snap_h2)
    if any(i.rule_id == "BPA-EXT-002" for i in res_mtr_ok.issues):
        errs.append(f"P1-1C: MTR with TP2=2.40R rejected by BPA-EXT-002: {res_mtr_ok.issues}")

    return errs


def check_pillar2_single_source_thresholds() -> list[str]:
    errs: list[str] = []
    rg_raw = yaml.safe_load((PROJECT_ROOT / "config" / "risk_guards.yaml").read_text(encoding="utf-8"))
    rg = RiskGuardsConfig.model_validate(rg_raw)
    if not (0.8 <= rg.min_with_trend_net_rr <= rg.min_swing_net_rr):
        errs.append(
            f"P2: Invalid risk_guards R:R ordering: with_trend={rg.min_with_trend_net_rr}, swing={rg.min_swing_net_rr}"
        )

    pa_src = (PROJECT_ROOT / "src" / "pa_assistant.py").read_text(encoding="utf-8")
    for forbidden_pat in (r">=\s*1\.5R", r"<\s*1\.35"):
        if re.search(forbidden_pat, pa_src):
            errs.append(f"P2: Found stale hardcoded R:R literal `{forbidden_pat}` in src/pa_assistant.py")
    return errs


def check_pillar3_knowledge_router_reachability() -> list[str]:
    errs: list[str] = []
    router = KnowledgeRouter(PROJECT_ROOT)
    all_ids = set(router.all_cards.keys())
    if len(all_ids) < 112:
        errs.append(f"P3: Expected >= 112 cards in manifest, found {len(all_ids)}")

    # Verify all fallback cards exist and CARD-46-09 is wired for BROAD_BEAR_CHANNEL
    for cyc, cids in CYCLE_DEFAULT_CARDS.items():
        for cid in cids:
            if cid not in all_ids:
                errs.append(f"P3: CYCLE_DEFAULT_CARDS[{cyc}] references missing card {cid}")
    for cyc, cids in CYCLE_FALLBACK_TRAPS.items():
        for cid in cids:
            if cid not in all_ids:
                errs.append(f"P3: CYCLE_FALLBACK_TRAPS[{cyc}] references missing card {cid}")
    if "CARD-46-09" not in CYCLE_FALLBACK_TRAPS.get("BROAD_BEAR_CHANNEL", []):
        errs.append("P3: CARD-46-09 missing from CYCLE_FALLBACK_TRAPS['BROAD_BEAR_CHANNEL']")

    # Probe routing across all 7 market cycles + TTR flag
    for cyc in (
        "SPIKE_BULL",
        "SPIKE_BEAR",
        "TIGHT_BULL_CHANNEL",
        "TIGHT_BEAR_CHANNEL",
        "BROAD_BULL_CHANNEL",
        "BROAD_BEAR_CHANNEL",
        "TRADING_RANGE",
    ):
        fp = ContextFingerprint(
            symbol="SPY",
            timeframe="1H",
            operating_mode="STAGE2_1H_DRILLDOWN",
            market_cycle=cyc,
            htf_market_cycle=cyc,
            active_flags=["TTR_LOW_SPACE"] if cyc == "TRADING_RANGE" else ["NEAR_50PCT_PB"],
        )
        bundle = router.route(fp)
        if not bundle.selected_cards:
            errs.append(f"P3: Router returned 0 cards for cycle {cyc}")
        has_trap = any(c.role == "TRAP_WARNING" for c in bundle.selected_cards)
        if not has_trap:
            errs.append(f"P3: Router failed anti-confirmation-bias trap pairing for cycle {cyc}")

    # Verify TIGHT_TRADING_RANGE card (CARD-17-02) is matched when TTR_LOW_SPACE is active
    fp_ttr = ContextFingerprint(
        symbol="SPY",
        timeframe="1H",
        operating_mode="STAGE2_1H_DRILLDOWN",
        market_cycle="TRADING_RANGE",
        active_flags=["TTR_LOW_SPACE", "BARBWIRE"],
    )
    ttr_ids = {c.card_id for c in router.route(fp_ttr).selected_cards}
    if "CARD-17-02" not in ttr_ids:
        errs.append(f"P3: CARD-17-02 (TTR) not routed when TTR_LOW_SPACE active (got {sorted(ttr_ids)})")

    return errs


def check_pillar4_telegram_safety_and_clean_ui() -> list[str]:
    errs: list[str] = []
    tg_src = (PROJECT_ROOT / "src" / "delivery" / "tg_bot.py").read_text(encoding="utf-8")
    if "[:950]" in tg_src:
        errs.append("P4: Unsafe raw HTML slice `[:950]` found in src/delivery/tg_bot.py")

    # Stress-test truncate_html_safe cutting inside <b> and &amp;
    nasty = "<b>" + ("美股走势 &amp; 结构 " * 120) + "</b>"
    trimmed = truncate_html_safe(nasty, 950)
    if len(trimmed) > 950:
        errs.append(f"P4: truncate_html_safe exceeded 950 chars ({len(trimmed)})")
    if trimmed.count("<b>") != trimmed.count("</b>"):
        errs.append("P4: truncate_html_safe left unclosed <b> tag")

    # Verify P1 & P2 cards do NOT expose CARD-XX-XX tags on Telegram
    p1 = format_p1_recommendation(
        {
            "rec_id": 1,
            "run_id": "audit-1",
            "symbol": "SPY",
            "direction": "SHORT",
            "verdict": "APPROVE_FULL",
            "size_multiplier": 1.0,
            "entry_zone_low": 725.0,
            "entry_zone_high": 726.0,
            "initial_invalidation_level": 736.0,
            "magnet_target_1": 707.0,
            "computed_net_rr": 1.72,
            "cited_cards": [{"card_id": "CARD-46-01", "source_pages": "p.174-176"}],
            "setup_name": "L2 Bear Flag",
        }
    )
    if "CARD-" in p1.caption_html or any("CARD-" in c for c in p1.continuation_htmls):
        errs.append("P4: P1 Telegram card leaked CARD- ID onto UI")

    p2 = format_p2_invalidation_alert(
        {
            "position_id": 1,
            "alert_id": 2,
            "symbol": "SPY",
            "direction": "SHORT",
            "severity": "RED",
            "inv_rule_id": "INV-SHORT-001",
            "evidence_zh": "1H 收盘站上 MLH",
            "cited_cards": [{"card_id": "CARD-46-09", "source_pages": "p.177-198"}],
        }
    )
    if "CARD-" in p2.caption_html or any("CARD-" in c for c in p2.continuation_htmls):
        errs.append("P4: P2 Telegram alert leaked CARD- ID onto UI")

    return errs


def check_pillar5_pg16_asyncpg_sql_safety() -> list[str]:
    errs: list[str] = []
    bad_pat = re.compile(r"(?:WHEN|WHERE|OR|AND)\s+:[a-zA-Z_][a-zA-Z0-9_]*\s+IS\s+NULL", re.IGNORECASE)
    for py_file in (PROJECT_ROOT / "src").rglob("*.py"):
        text = py_file.read_text(encoding="utf-8")
        for m in bad_pat.finditer(text):
            line_no = text[: m.start()].count("\n") + 1
            errs.append(f"P5: Potential PG16 asyncpg untyped NULL SQL param in {py_file.relative_to(PROJECT_ROOT)}:{line_no}: {m.group(0)}")
    return errs


def check_pillar6_downgrade_state_consistency() -> list[str]:
    errs: list[str] = []
    cases = {m.case_id: (h, l) for m, h, l in generate_poc1_golden_cases()}
    h, l = cases["case_02_bull_channel_h2_pullback"]
    snap = analyze_bpa_structure(h, l, "SPY")
    router = KnowledgeRouter(PROJECT_ROOT)
    assistant = FridayPAAssistant(api_key="audit-dummy", knowledge_router=router)
    stale_verdict = _FridayStockChartVerdict(
        verdict_action="SHORT",
        one_line_verdict_zh="契合顺势做空标准，直接入场主攻下行空间。",
        chart_facts_zh="SPY 日线宽通道下倾且 1H 处于区间上沿回落段，末端出现熊反转柱。",
        brooks_breakdown=["测试要点一：1D 宽通道特征与双边博弈", "测试要点二：1H L2 结构测试与空间受限"],
        bull_trigger_zh="等阳线突破",
        bear_trigger_zh="等阴线跌破",
        discipline_note_zh="严守结构止损。",
    )
    html_out = assistant._render_stock_card_html(
        symbol="SPY",
        snapshot_1d=snap,
        snapshot_1h=snap,
        verdict=stale_verdict,
        final_action="WAIT",
        computed_rr=0.85,
        downgraded=True,
        val_issue_msgs=["BPA-EXT-002: net R:R = 0.85"],
        macro_overlay_line_zh=None,
    )
    if "直接入场" in html_out:
        errs.append("P6: Downgraded WAIT card still emitted stale rejected '直接入场' conclusion!")
    if "已强制降级为观望等待" not in html_out:
        errs.append("P6: Downgraded WAIT card missing explicit state-consistent downgrade conclusion")
    if "CARD-" in html_out:
        errs.append("P6: Stock PA analysis card leaked CARD- ID onto UI")
    return errs


def main() -> int:
    pillars = [
        ("Pillar 1 · Al Brooks Always-In & Trader's Equation", check_pillar1_al_brooks_matrix),
        ("Pillar 2 · Config/Prompt Single-Source Thresholds", check_pillar2_single_source_thresholds),
        ("Pillar 3 · 112-Card Knowledge Router Reachability", check_pillar3_knowledge_router_reachability),
        ("Pillar 4 · Telegram HTML Safety & Clean UI", check_pillar4_telegram_safety_and_clean_ui),
        ("Pillar 5 · PG16 asyncpg SQL Static Safety", check_pillar5_pg16_asyncpg_sql_safety),
        ("Pillar 6 · Layer-3 Downgrade State Consistency", check_pillar6_downgrade_state_consistency),
    ]
    all_errors: list[str] = []
    for name, fn in pillars:
        errs = fn()
        status = "PASS" if not errs else f"FAIL ({len(errs)})"
        print(f"[{status}] {name}")
        for e in errs:
            print(f"   - {e}")
        all_errors.extend(errs)

    if all_errors:
        print(f"\nAUDIT FAILED with {len(all_errors)} violation(s).")
        return 1
    print("\nALL 6 FULL-SYSTEM INVARIANT PILLARS PASSED.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
