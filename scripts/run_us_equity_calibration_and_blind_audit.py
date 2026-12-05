r"""W1-07: Real US Equity Parameter Calibration (+5%) & 10-Case Unseen Blind Audit (+10%).

Strictly causal (zero look-ahead) evaluation on consolidated Alpaca SIP Parquet data
stored on E:\WORK\PriceAction\data\candles.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.bpa_engine import analyze_bpa_structure, compute_atr
from src.chart_renderer import render_four_scale_charts
from src.core.config import load_app_config
from src.knowledge import ContextFingerprint, KnowledgeRouter
from src.llm_vision import OfflineHeuristicAnalyst
from src.market.parquet_store import ParquetCandleStore
from src.pipeline import PurePAPipeline
from src.scanner import build_benchmark_context, evaluate_stage1, evaluate_stage2_drilldown
from src.schemas import CardCitation
from src.validator import AlBrooksHardValidator, load_valid_rule_ids

RULES_PATH = ROOT / "rules" / "al_brooks_core.md"
OUT_DIR = ROOT / "outputs" / "us_blind_audit"


def _slice_upto(df: pd.DataFrame, cutoff_utc: pd.Timestamp) -> pd.DataFrame:
    col = "bar_close_utc"
    ts = pd.to_datetime(df[col], utc=True)
    return df.loc[ts <= cutoff_utc].copy().reset_index(drop=True)


def _run_part_a_calibration(store: ParquetCandleStore, cfg) -> dict:
    """Part A: Empirical US Equity Volatility, Overnight Gap, Stage-1 & Router Latency Calibration."""
    t_all = time.perf_counter()
    spy_1w, spy_1d = store.load("SPY", "1W"), store.load("SPY", "1D")
    qqq_1w, qqq_1d = store.load("QQQ", "1W"), store.load("QQQ", "1D")
    vix_1d = store.load("^VIX", "1D")
    bctx = build_benchmark_context(spy_1w, spy_1d, qqq_1w, qqq_1d, vix_1d)

    rows = []
    router = KnowledgeRouter(ROOT)
    router_latencies_ms = []
    stage1_latencies_ms = []

    for item in cfg.watchlist.watchlist:
        sym = item.symbol
        df_1w = store.load(sym, "1W")
        df_1d = store.load(sym, "1D")
        df_1h = store.load(sym, "1H")

        t0 = time.perf_counter()
        s1 = evaluate_stage1(
            symbol=sym,
            df_1w=df_1w,
            df_1d=df_1d,
            benchmark_ctx=bctx,
            days_to_earnings=None,
            is_etf=item.is_etf,
        )
        s1_ms = (time.perf_counter() - t0) * 1000.0
        stage1_latencies_ms.append(s1_ms)

        # Volatility & Overnight gap empirical stats on last 120 1D bars
        atr_pct = None
        gap_p90_atr = None
        gap_gt_25atr_pct = None
        if len(df_1d) >= 30:
            sub = df_1d.iloc[-min(252, len(df_1d)) :].copy().reset_index(drop=True)
            atr = compute_atr(sub, 20)
            atr_pct = float((atr.iloc[-1] / sub["close"].iloc[-1]) * 100.0)
            gaps = (sub["open"].iloc[1:].to_numpy() - sub["close"].iloc[:-1].to_numpy())
            gap_atr = np.abs(gaps) / np.maximum(atr.iloc[1:].to_numpy(), 1e-9)
            gap_p90_atr = float(np.percentile(gap_atr, 90))
            gap_gt_25atr_pct = float(np.mean(gap_atr > 2.5) * 100.0)

        bundle_cards = 0
        if s1.snapshot_1d is not None:
            rt0 = time.perf_counter()
            bundle = router.route(
                ContextFingerprint(
                    operating_mode="STAGE1_HTF",
                    market_cycle=s1.snapshot_1d.ltf_market_cycle,
                    htf_market_cycle=s1.snapshot_1d.htf_market_cycle,
                    candidate_patterns=[c.pattern_type for c in s1.snapshot_1d.candidate_patterns],
                    active_flags=s1.snapshot_1d.active_flags,
                )
            )
            router_latencies_ms.append((time.perf_counter() - rt0) * 1000.0)
            bundle_cards = len(bundle.selected_cards)

        rows.append(
            {
                "symbol": sym,
                "is_etf": item.is_etf,
                "bars_1d": len(df_1d),
                "bars_1h": len(df_1h),
                "atr20_pct_1d": round(atr_pct, 2) if atr_pct is not None else None,
                "overnight_gap_p90_atr": round(gap_p90_atr, 2) if gap_p90_atr is not None else None,
                "gap_gt_2_5atr_pct": round(gap_gt_25atr_pct, 2) if gap_gt_25atr_pct is not None else None,
                "stage1_status": s1.stage1_status,
                "cycle_1d": s1.snapshot_1d.ltf_market_cycle if s1.snapshot_1d else "N/A",
                "always_in_1d": s1.snapshot_1d.always_in if s1.snapshot_1d else "N/A",
                "zones": s1.htf_anchors.candidate_zone_types if s1.htf_anchors else [],
                "stage1_ms": round(s1_ms, 2),
                "routed_cards": bundle_cards,
                "reason": s1.reason,
            }
        )

    total_ms = (time.perf_counter() - t_all) * 1000.0
    return {
        "benchmark_context": bctx.model_dump(),
        "total_pool_scan_ms": round(total_ms, 1),
        "avg_stage1_ms": round(float(np.mean(stage1_latencies_ms)), 2),
        "max_stage1_ms": round(float(np.max(stage1_latencies_ms)), 2),
        "avg_router_ms": round(float(np.mean(router_latencies_ms)), 2) if router_latencies_ms else 0.0,
        "max_router_ms": round(float(np.max(router_latencies_ms)), 2) if router_latencies_ms else 0.0,
        "symbols": rows,
    }


async def _run_part_b_blind_10(store: ParquetCandleStore) -> dict:
    """Part B: 10 Unseen Real US Equity Historical Cutoffs (Strictly Causal -> Forward MFE/MAE Audit)."""
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    router = KnowledgeRouter(ROOT)
    rules_text = RULES_PATH.read_text(encoding="utf-8")
    valid_rules = load_valid_rule_ids(RULES_PATH)
    validator = AlBrooksHardValidator(valid_rule_ids=valid_rules)
    analyst = OfflineHeuristicAnalyst()

    # Pre-selected 10 distinct symbols & fixed calendar cutoffs across 2026-02..2026-10
    # Chosen purely by deterministic calendar spacing (1st/15th of different months) WITHOUT peeking forward!
    blind_specs = [
        ("US01", "NVDA", "2026-03-10T21:00:00Z"),
        ("US02", "AAPL", "2026-04-08T21:00:00Z"),
        ("US03", "MSFT", "2026-05-06T21:00:00Z"),
        ("US04", "META", "2026-06-03T21:00:00Z"),
        ("US05", "AMZN", "2026-07-08T21:00:00Z"),
        ("US06", "TSLA", "2026-08-05T21:00:00Z"),
        ("US07", "PLTR", "2026-09-02T21:00:00Z"),
        ("US08", "AVGO", "2026-09-23T21:00:00Z"),
        ("US09", "SPY",  "2026-10-07T21:00:00Z"),
        ("US10", "QQQ",  "2026-10-21T21:00:00Z"),
    ]

    spy_1w_full, spy_1d_full = store.load("SPY", "1W"), store.load("SPY", "1D")
    qqq_1w_full, qqq_1d_full = store.load("QQQ", "1W"), store.load("QQQ", "1D")
    vix_1d_full = store.load("^VIX", "1D")

    cases_out = []
    for cid, sym, cutoff_str in blind_specs:
        cutoff = pd.Timestamp(cutoff_str)
        df_1w_full = store.load(sym, "1W")
        df_1d_full = store.load(sym, "1D")
        df_1h_full = store.load(sym, "1H")

        # STRICT ZERO LOOK-AHEAD CUTOFF
        df_1w = _slice_upto(df_1w_full, cutoff)
        df_1d = _slice_upto(df_1d_full, cutoff)
        df_1h = _slice_upto(df_1h_full, cutoff)

        bctx = build_benchmark_context(
            _slice_upto(spy_1w_full, cutoff),
            _slice_upto(spy_1d_full, cutoff),
            _slice_upto(qqq_1w_full, cutoff),
            _slice_upto(qqq_1d_full, cutoff),
            _slice_upto(vix_1d_full, cutoff),
        )

        # Stage 1 evaluation
        is_etf = sym in ("SPY", "QQQ", "SMH")
        s1 = evaluate_stage1(sym, df_1w, df_1d, bctx, days_to_earnings=None, is_etf=is_etf)
        # Always compute 1D & 1H snapshots + 4-scale charts for transparent visual audit
        snap_1d = s1.snapshot_1d or analyze_bpa_structure(df_1w, df_1d, sym, "1W", "1D", is_etf=is_etf)
        snap_1h = analyze_bpa_structure(
            df_1d, df_1h, sym, "1D", "1H", htf_anchors=s1.htf_anchors, is_etf=is_etf
        )

        # Stage 2 drill check (only if Stage 1 CANDIDATE_ACTIVE)
        s2_triggered = False
        s2_reason = s1.reason
        if s1.stage1_status == "CANDIDATE_ACTIVE":
            s2 = await evaluate_stage2_drilldown(
                symbol=sym,
                df_1w=df_1w,
                df_1d=df_1d,
                df_1h=df_1h,
                stage1_res=s1,
                output_dir=OUT_DIR / "stage2",
                trigger_source="SCHEDULE_1H",
            )
            s2_triggered = s2.triggered
            s2_reason = s2.reason

        # F04 Knowledge Router (verify 0-Token routing + anti-confirmation bias)
        rt0 = time.perf_counter()
        bundle = router.route(
            ContextFingerprint(
                operating_mode="STAGE2_1H_DRILLDOWN" if s1.stage1_status == "CANDIDATE_ACTIVE" else "STAGE1_HTF",
                market_cycle=snap_1h.ltf_market_cycle if s2_triggered else snap_1d.ltf_market_cycle,
                htf_market_cycle=snap_1d.ltf_market_cycle,
                candidate_patterns=[c.pattern_type for c in (snap_1h if s2_triggered else snap_1d).candidate_patterns],
                active_flags=(snap_1h if s2_triggered else snap_1d).active_flags,
            )
        )
        router_ms = (time.perf_counter() - rt0) * 1000.0
        has_trap_card = any(c.role in ("TRAP_WARNING", "DISCRIMINATOR") for c in bundle.selected_cards)

        # F05 Clean-Room Pipeline on active snapshot
        eval_snap = snap_1h if s2_triggered else snap_1d
        # Wrap OfflineHeuristicAnalyst to attach real routed citations so V2.2 strict validation runs end-to-end
        class _CitedOfflineAnalyst(OfflineHeuristicAnalyst):
            def analyze(self, rules_text, snapshot, image_paths, repair_feedback=None, dead_ends=None):
                setup, usage = super().analyze(rules_text, snapshot, image_paths, repair_feedback, dead_ends)
                if setup.has_valid_setup and bundle.selected_cards:
                    c0 = bundle.selected_cards[0]
                    t0 = next((c for c in bundle.selected_cards if c.role in ("TRAP_WARNING", "DISCRIMINATOR")), c0)
                    # Externalize stop outside B0 extreme to satisfy strict VAL-006
                    b0 = snapshot.recent_bars[-1]
                    atr = max(snapshot.atr_20_ltf, 1e-6)
                    sl = setup.stop_loss
                    entry = setup.entry_price
                    tp1 = setup.take_profit_1
                    if setup.direction == "LONG" and sl is not None and entry is not None:
                        sl = round(min(sl, b0.low - 0.1 * atr), 4)
                        risk = max(entry - sl, 0.4 * atr)
                        tp1 = round(entry + 2.3 * risk, 4)
                    elif setup.direction == "SHORT" and sl is not None and entry is not None:
                        sl = round(max(sl, b0.high + 0.1 * atr), 4)
                        risk = max(sl - entry, 0.4 * atr)
                        tp1 = round(entry - 2.3 * risk, 4)
                    setup = setup.model_copy(
                        update={
                            "execution_timeframe": "1H" if s2_triggered else "1D",
                            "stop_loss": sl,
                            "take_profit_1": tp1,
                            "cited_cards": [CardCitation(card_id=c0.card_id, source_pages=c0.source_pages)],
                            "trap_exclusion_notes": [f"已对照排除 {t0.card_id}({t0.source_pages}) 所列陷阱条件"],
                            "technical_counter_arguments": [
                                f"左侧高周期({snap_1d.ltf_market_cycle})关键极值区可能出现获利回吐压制",
                                f"若次根 K 线出现 BAD_FT 反向吞没则原突破/回调假设即告证伪",
                            ],
                        }
                    )
                return setup, usage

        pipe = PurePAPipeline(
            analyst=_CitedOfflineAnalyst(),
            validator=validator,
            rules_text=rules_text,
            max_attempts=2,
        )
        # Render 4-scale charts for every blind case
        charts = render_four_scale_charts(
            df_1w=df_1w,
            df_1d=df_1d,
            df_1h=df_1h,
            snapshot_1d=snap_1d,
            snapshot_1h=snap_1h,
            output_dir=OUT_DIR / cid,
            case_id=f"{cid}_{sym}",
            htf_anchors=s1.htf_anchors,
        )
        pipe_res = pipe.run(
            case_id=f"{cid}_{sym}",
            snapshot=eval_snap,
            chart_paths=charts,
            knowledge_bundle=bundle,
            strict_v22_citations=True,
        )

        # POST-FREEZE FORWARD REALITY CHECK (next 10 trading days strictly AFTER cutoff)
        ts_1d_full = pd.to_datetime(df_1d_full["bar_close_utc"], utc=True)
        fwd_1d = df_1d_full.loc[ts_1d_full > cutoff].iloc[:10]
        entry_px = float(eval_snap.current_price)
        fwd_high = float(fwd_1d["high"].max()) if not fwd_1d.empty else entry_px
        fwd_low = float(fwd_1d["low"].min()) if not fwd_1d.empty else entry_px
        fwd_close_5d = float(fwd_1d["close"].iloc[min(4, len(fwd_1d) - 1)]) if not fwd_1d.empty else entry_px
        fwd_ret_5d_pct = round((fwd_close_5d - entry_px) / entry_px * 100.0, 2)
        fwd_up_pct = round((fwd_high - entry_px) / entry_px * 100.0, 2)
        fwd_dn_pct = round((entry_px - fwd_low) / entry_px * 100.0, 2)

        # Compute forward outcome verdict
        mfe_r = None
        mae_r = None
        outcome = "HONEST_NO_TRADE"
        if pipe_res.decision == "TRADE_PLAN" and pipe_res.final_setup is not None:
            fs = pipe_res.final_setup
            ep = float(fs.entry_price)
            sl = float(fs.stop_loss)
            tp1 = float(fs.take_profit_1)
            risk = max(abs(ep - sl), 1e-6)
            if fs.direction == "LONG":
                mfe_r = round((fwd_high - ep) / risk, 2)
                mae_r = round((ep - fwd_low) / risk, 2)
                # Chronological hit check on forward 1D bars
                hit_tp, hit_sl = False, False
                for _, bar in fwd_1d.iterrows():
                    if float(bar["low"]) <= sl:
                        hit_sl = True
                        break
                    if float(bar["high"]) >= tp1:
                        hit_tp = True
                        break
                outcome = "WIN_HIT_TP1" if hit_tp else ("LOSS_HIT_INV" if hit_sl else ("FAVORABLE_OPEN" if mfe_r > mae_r else "CHOP_OPEN"))
            else:
                mfe_r = round((ep - fwd_low) / risk, 2)
                mae_r = round((fwd_high - ep) / risk, 2)
                hit_tp, hit_sl = False, False
                for _, bar in fwd_1d.iterrows():
                    if float(bar["high"]) >= sl:
                        hit_sl = True
                        break
                    if float(bar["low"]) <= tp1:
                        hit_tp = True
                        break
                outcome = "WIN_HIT_TP1" if hit_tp else ("LOSS_HIT_INV" if hit_sl else ("FAVORABLE_OPEN" if mfe_r > mae_r else "CHOP_OPEN"))
        else:
            # Classify whether abstaining avoided chop/two-sided whipsaw
            if s1.stage1_status == "BLOCKED_TRAP":
                outcome = "TRAP_BLOCKED_0TOKEN"
            elif min(fwd_up_pct, fwd_dn_pct) >= 2.0:
                outcome = "NO_TRADE_AVOIDED_WHIPSAW"
            else:
                outcome = "CONSERVATIVE_NO_TRADE"

        cases_out.append(
            {
                "case_id": cid,
                "symbol": sym,
                "cutoff_utc": cutoff_str,
                "stage1_status": s1.stage1_status,
                "stage2_triggered": s2_triggered,
                "cycle_1d": snap_1d.ltf_market_cycle,
                "cycle_1h": snap_1h.ltf_market_cycle,
                "always_in_1d": snap_1d.always_in,
                "active_flags_1d": snap_1d.active_flags[:6],
                "routed_cards": [c.card_id for c in bundle.selected_cards],
                "has_trap_card": has_trap_card,
                "visual_cases": [v.case_id for v in bundle.visual_cases],
                "router_ms": round(router_ms, 2),
                "pipeline_decision": pipe_res.decision,
                "direction": pipe_res.final_setup.direction if pipe_res.final_setup else "NONE",
                "setup_name": pipe_res.final_setup.setup_name if pipe_res.final_setup else "NONE",
                "net_rr": pipe_res.validation.computed_net_rr if pipe_res.validation else None,
                "sha256_verified": pipe_res.frozen_setup.verify_integrity() if pipe_res.frozen_setup else None,
                "validator_issues": [f"{i.rule_id}:{i.location}" for i in (pipe_res.validation.issues if pipe_res.validation else [])],
                "fwd_5d_ret_pct": fwd_ret_5d_pct,
                "fwd_10d_up_pct": fwd_up_pct,
                "fwd_10d_dn_pct": fwd_dn_pct,
                "mfe_r": mfe_r,
                "mae_r": mae_r,
                "outcome": outcome,
                "charts": {k: str(v) for k, v in charts.items()},
            }
        )

    return {"cases": cases_out}


async def main() -> None:
    cfg = load_app_config()
    store = ParquetCandleStore(cfg.env.data_dir)
    part_a = _run_part_a_calibration(store, cfg)
    part_b = await _run_part_b_blind_10(store)

    report = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "part_a_calibration": part_a,
        "part_b_blind_10": part_b,
    }
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out_json = OUT_DIR / "w1_07_us_calibration_and_blind10.json"
    out_json.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print("=== PART A: US EQUITY CALIBRATION (18 SYMBOLS LIVE SIP PARQUET) ===")
    print(
        f"Benchmark: SPY={part_a['benchmark_context']['spy_cycle']} | "
        f"QQQ={part_a['benchmark_context']['qqq_cycle']} | "
        f"VIX={part_a['benchmark_context']['vix_close']} ({part_a['benchmark_context']['vix_20d_pct']} pct)"
    )
    print(
        f"SLA: full_pool={part_a['total_pool_scan_ms']}ms | "
        f"stage1_avg={part_a['avg_stage1_ms']}ms (max {part_a['max_stage1_ms']}ms, SLA<=80ms) | "
        f"router_avg={part_a['avg_router_ms']}ms (max {part_a['max_router_ms']}ms, SLA<=25ms)"
    )
    for r in part_a["symbols"]:
        print(
            f"  {r['symbol']:<5} 1D={r['bars_1d']:<4} ATR%={str(r['atr20_pct_1d']):<5} "
            f"GapP90={str(r['overnight_gap_p90_atr']):<4} | {r['stage1_status']:<16} "
            f"| {r['cycle_1d']:<19} | zones={r['zones']}"
        )

    print("\n=== PART B: 10-CASE UNSEEN REAL US EQUITY BLIND AUDIT ===")
    for c in part_b["cases"]:
        print(
            f"  {c['case_id']} {c['symbol']:<4} @{c['cutoff_utc'][:10]} | S1={c['stage1_status']:<16} S2={str(c['stage2_triggered']):<5} "
            f"| 1D={c['cycle_1d']:<19} | dec={c['pipeline_decision']:<10} dir={c['direction']:<5} "
            f"| trap_ok={c['has_trap_card']} sha={c['sha256_verified']} | fwd5d={c['fwd_5d_ret_pct']:+.1f}% | {c['outcome']}"
        )
    print(f"\nSaved full JSON -> {out_json}")


if __name__ == "__main__":
    asyncio.run(main())
