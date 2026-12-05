"""POC-1 Runner: 10-Case Al Brooks PA Blind Benchmark & Live/CSV Slice Evaluator.

Usage:
  uv run python scripts/run_poc1_benchmark.py --mode offline
  uv run python scripts/run_poc1_benchmark.py --mode llm
  uv run python scripts/run_poc1_benchmark.py --mode live --symbol BTC/USDT
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.bpa_engine import analyze_bpa_structure
from src.chart_renderer import render_three_scale_charts
from src.llm_vision import create_vision_analyst
from src.market_data import (
    fetch_ccxt_paginated_ohlcv,
    generate_poc1_golden_cases,
    load_candles_file,
)
from src.pipeline import PurePAPipeline
from src.validator import AlBrooksHardValidator, load_valid_rule_ids


def _print_banner(title: str) -> None:
    print("\n" + "=" * 78)
    print(f"  {title}")
    print("=" * 78)


def run_benchmark(mode: str, output_root: Path, provider_override: str | None, model_override: str | None) -> int:
    rules_path = PROJECT_ROOT / "rules" / "al_brooks_core.md"
    rules_text = rules_path.read_text(encoding="utf-8")
    valid_ids = load_valid_rule_ids(rules_path)

    min_swing_rr = float(os.getenv("MIN_SWING_RR", "2.0"))
    min_scalp_rr = float(os.getenv("MIN_SCALP_RR", "1.0"))
    allow_scalp = os.getenv("ALLOW_SCALP", "false").lower() in ("1", "true", "yes")

    validator = AlBrooksHardValidator(
        valid_rule_ids=valid_ids,
        min_swing_rr=min_swing_rr,
        min_scalp_rr=min_scalp_rr,
        allow_scalp=allow_scalp,
    )

    if mode == "offline":
        provider = "offline"
        model = "deterministic-v1"
    else:
        provider = provider_override or os.getenv("LLM_PROVIDER", "google")
        model = model_override or os.getenv("LLM_MODEL", "gemini-4-hydrogen")

    analyst = create_vision_analyst(provider=provider, model=model)
    pipeline = PurePAPipeline(analyst=analyst, validator=validator, rules_text=rules_text, max_attempts=2)

    charts_dir = output_root / "charts"
    cases = generate_poc1_golden_cases()

    _print_banner(f"Al Brooks PA POC-1 Benchmark | Mode={mode} | Provider={provider} | Model={model}")

    opp_total = 0
    opp_pass = 0
    trap_total = 0
    trap_blocked = 0
    cycle_hits = 0
    total_cost_usd = 0.0
    total_latency_ms = 0
    report_rows = []

    for meta, df_htf, df_ltf in cases:
        snapshot = analyze_bpa_structure(
            df_htf=df_htf,
            df_ltf=df_ltf,
            symbol=meta.case_id.upper(),
            htf_timeframe="4h",
            ltf_timeframe="15m",
        )
        chart_paths = render_three_scale_charts(
            df_htf=df_htf,
            df_ltf=df_ltf,
            snapshot=snapshot,
            output_dir=charts_dir,
            case_id=meta.case_id,
        )
        result = pipeline.run(case_id=meta.case_id, snapshot=snapshot, chart_paths=chart_paths)

        # If a valid trade plan passed validation, re-render combined sheet with Entry/SL/TP zones
        if result.decision == "TRADE_PLAN" and result.final_setup:
            render_three_scale_charts(
                df_htf=df_htf,
                df_ltf=df_ltf,
                snapshot=snapshot,
                output_dir=charts_dir,
                case_id=meta.case_id,
                plan=result.final_setup,
            )

        pred_has = result.decision == "TRADE_PLAN"
        pred_dir = result.final_setup.direction if (pred_has and result.final_setup) else "NONE"
        pred_cycle = (
            result.final_setup.market_cycle_assessment if result.final_setup else snapshot.ltf_market_cycle
        )

        cycle_ok = pred_cycle in meta.expected_cycles
        if cycle_ok:
            cycle_hits += 1

        if meta.category == "TRAP":
            trap_total += 1
            case_ok = not pred_has
            if case_ok:
                trap_blocked += 1
        else:
            opp_total += 1
            case_ok = pred_has and (pred_dir == meta.expected_direction) and cycle_ok
            if case_ok:
                opp_pass += 1

        case_cost = sum(u.estimated_cost_usd for u in result.usages)
        case_ms = sum(u.latency_ms for u in result.usages)
        total_cost_usd += case_cost
        total_latency_ms += case_ms

        status = "PASS" if case_ok else "FAIL"
        cands = [c.pattern_type for c in snapshot.candidate_patterns]
        rr_str = f"{result.validation.computed_net_rr:.2f}R" if (result.validation and result.validation.computed_net_rr) else "-"
        print(
            f"[{status}] {meta.case_id:<36} | cat={meta.category:<11} | "
            f"exp={meta.expected_direction:<5} got={pred_dir:<5} | "
            f"cycle={pred_cycle:<18} | RR={rr_str:<6} | att={result.attempts} | cands={cands}"
        )
        report_rows.append(
            {
                "case_id": meta.case_id,
                "title": meta.title,
                "category": meta.category,
                "passed": case_ok,
                "expected": {
                    "has_setup": meta.expected_has_setup,
                    "direction": meta.expected_direction,
                    "cycles": meta.expected_cycles,
                },
                "actual": {
                    "decision": result.decision,
                    "direction": pred_dir,
                    "cycle": pred_cycle,
                    "attempts": result.attempts,
                    "circuit_broken": result.circuit_broken,
                    "net_rr": result.validation.computed_net_rr if result.validation else None,
                    "layer1_candidates": cands,
                    "layer1_flags": {
                        "is_barbwire": snapshot.is_barbwire,
                        "range_pos": round(snapshot.range_position_pct, 3),
                        "latest_count": snapshot.latest_bar_count,
                    },
                    "rationale_zh": result.final_setup.rationale_zh if result.final_setup else None,
                },
                "combined_chart": str(chart_paths["combined"]),
            }
        )

    trap_rate = (trap_blocked / trap_total * 100.0) if trap_total else 0.0
    opp_rate = (opp_pass / opp_total * 100.0) if opp_total else 0.0
    cycle_rate = (cycle_hits / len(cases) * 100.0) if cases else 0.0
    go_gate = (trap_rate >= 75.0) and (opp_rate >= 70.0)

    _print_banner("POC-1 Go / No-Go Scorecard")
    print(f"  Trap Interception Rate  : {trap_blocked}/{trap_total} ({trap_rate:.1f}%)   [Gate >= 75.0%]")
    print(f"  Opportunity Accuracy    : {opp_pass}/{opp_total} ({opp_rate:.1f}%)   [Gate >= 70.0%]")
    print(f"  Market Cycle Agreement  : {cycle_hits}/{len(cases)} ({cycle_rate:.1f}%)")
    print(f"  Total Latency / Cost    : {total_latency_ms} ms | ${total_cost_usd:.5f}")
    print(f"  Overall Gate Verdict    : {'GO (PASSED)' if go_gate else 'NO-GO (NEEDS TUNING)'}")
    print(f"  Combined Pyramid Charts : {charts_dir}")

    report_path = output_root / f"poc1_report_{mode}.json"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(
        json.dumps(
            {
                "mode": mode,
                "provider": provider,
                "model": model,
                "scorecard": {
                    "trap_interception_pct": round(trap_rate, 1),
                    "opportunity_accuracy_pct": round(opp_rate, 1),
                    "market_cycle_agreement_pct": round(cycle_rate, 1),
                    "go_gate_passed": go_gate,
                    "total_cost_usd": round(total_cost_usd, 6),
                    "total_latency_ms": total_latency_ms,
                },
                "cases": report_rows,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"  JSON Report Saved       : {report_path}")
    return 0 if go_gate else 1


def run_live_or_csv(
    symbol: str,
    htf: str,
    ltf: str,
    output_root: Path,
    csv_htf: Path | None,
    csv_ltf: Path | None,
    provider_override: str | None,
    model_override: str | None,
) -> int:
    data_dir = PROJECT_ROOT / "data" / "candles" / symbol.replace("/", "_")
    if csv_htf and csv_ltf:
        df_htf = load_candles_file(csv_htf)
        df_ltf = load_candles_file(csv_ltf)
    else:
        p_htf = data_dir / f"{htf}.parquet"
        p_ltf = data_dir / f"{ltf}.parquet"
        if p_htf.exists() and p_ltf.exists():
            df_htf = load_candles_file(p_htf)
            df_ltf = load_candles_file(p_ltf)
        else:
            proxy = os.getenv("HTTP_PROXY") or None
            df_htf = fetch_ccxt_paginated_ohlcv(symbol=symbol, timeframe=htf, total_bars=300, proxy=proxy)
            df_ltf = fetch_ccxt_paginated_ohlcv(symbol=symbol, timeframe=ltf, total_bars=600, proxy=proxy)

    snapshot = analyze_bpa_structure(df_htf=df_htf, df_ltf=df_ltf, symbol=symbol, htf_timeframe=htf, ltf_timeframe=ltf)
    case_id = f"live_{symbol.replace('/', '_')}_{ltf}"
    charts = render_three_scale_charts(df_htf, df_ltf, snapshot, output_root / "charts", case_id=case_id)

    rules_path = PROJECT_ROOT / "rules" / "al_brooks_core.md"
    rules_text = rules_path.read_text(encoding="utf-8")
    validator = AlBrooksHardValidator(valid_rule_ids=load_valid_rule_ids(rules_path))

    provider = provider_override or os.getenv("LLM_PROVIDER", "offline")
    model = model_override or os.getenv("LLM_MODEL", "gemini-4-hydrogen")
    analyst = create_vision_analyst(provider=provider, model=model)
    pipeline = PurePAPipeline(analyst=analyst, validator=validator, rules_text=rules_text, max_attempts=2)
    res = pipeline.run(case_id=case_id, snapshot=snapshot, chart_paths=charts)

    if res.decision == "TRADE_PLAN" and res.final_setup:
        render_three_scale_charts(df_htf, df_ltf, snapshot, output_root / "charts", case_id=case_id, plan=res.final_setup)

    _print_banner(f"Live / CSV Analysis Result — {symbol} ({htf}/{ltf})")
    print(json.dumps(res.model_dump(), ensure_ascii=False, indent=2))
    print(f"\nCombined Chart: {charts['combined']}")
    return 0


def main() -> int:
    load_dotenv(PROJECT_ROOT / ".env")
    parser = argparse.ArgumentParser(description="Run Al Brooks PA POC-1 verification.")
    parser.add_argument("--mode", choices=["offline", "llm", "live"], default="offline")
    parser.add_argument("--symbol", default="BTC/USDT")
    parser.add_argument("--htf", default="4h")
    parser.add_argument("--ltf", default="15m")
    parser.add_argument("--csv-htf", type=Path, default=None)
    parser.add_argument("--csv-ltf", type=Path, default=None)
    parser.add_argument("--provider", default=None)
    parser.add_argument("--model", default=None)
    parser.add_argument("--out", type=Path, default=PROJECT_ROOT / "outputs")
    args = parser.parse_args()

    if args.mode in ("offline", "llm"):
        return run_benchmark(args.mode, args.out, args.provider, args.model)
    return run_live_or_csv(args.symbol, args.htf, args.ltf, args.out, args.csv_htf, args.csv_ltf, args.provider, args.model)


if __name__ == "__main__":
    raise SystemExit(main())
