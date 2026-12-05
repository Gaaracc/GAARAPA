"""Zero-API Blind Historical BTC/USDT Benchmark for Antigravity (POC-1 Real-Data Verification).

Strictly enforces blind evaluation with ZERO look-ahead and ZERO memorization bias:
1. `prepare`: Fetches real historical candles (4h HTF + 1h LTF) up to each target date's
   12:00 UTC cutoff, stores the next 72h of future candles in `sealed_truth/`, shuffles
   case order into `blind_01..blind_10`, and applies per-case linear price normalization
   (preserving all ratios, geometry, and R:R identically) so the agent cannot recognize
   historical dates or prices from memory.
2. `validate`: Runs Layer-3 AlBrooksHardValidator against the agent's submitted
   `agent_decisions.json` (emitting Expected-vs-Saw repair feedback if any fail).
3. `settle`: Unseals `sealed_truth/`, maps predictions back to real dates & real BTC
   prices, simulates conservative execution (SL-first on ambiguous bars, 10 bps friction),
   renders post-mortem outcome charts, and prints the final audited scorecard.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.bpa_engine import analyze_bpa_structure
from src.chart_renderer import render_three_scale_charts
from src.schemas import BPAStructureSnapshot, PurePASetup
from src.validator import AlBrooksHardValidator, format_expected_vs_saw, load_valid_rule_ids

TARGET_DATES = [
    "2026-05-04",
    "2025-12-05",
    "2025-08-09",
    "2026-10-23",
    "2024-01-24",
    "2023-03-12",
    "2026-06-12",
    "2026-08-30",
    "2017-04-26",
    "2022-01-17",
]

TF_MS = {
    "1h": 60 * 60 * 1000,
    "4h": 4 * 60 * 60 * 1000,
    "1d": 24 * 60 * 60 * 1000,
}


def _make_exchange(exchange_id: str, proxy: Optional[str]):
    import ccxt

    cls = getattr(ccxt, exchange_id)
    cfg: dict = {"enableRateLimit": True, "timeout": 20000}
    if proxy:
        cfg["proxies"] = {"http": proxy, "https": proxy}
    return cls(cfg)


def _fetch_window_from_exchange(
    exchange,
    symbol: str,
    timeframe: str,
    start_ms: int,
    end_ms: int,
) -> pd.DataFrame:
    tf_ms = TF_MS[timeframe]
    rows: list[list] = []
    cursor = start_ms
    # Exchange-specific safe batch sizes
    ex_id = exchange.id
    limit = 1000 if ex_id in ("binance", "bitfinex") else 300

    guard = 0
    while cursor < end_ms and guard < 25:
        guard += 1
        batch = exchange.fetch_ohlcv(symbol, timeframe=timeframe, since=cursor, limit=limit)
        if not batch:
            break
        valid = [r for r in batch if start_ms <= r[0] < end_ms]
        rows.extend(valid)
        last_ts = batch[-1][0]
        if last_ts >= end_ms or last_ts + tf_ms <= cursor:
            break
        cursor = last_ts + tf_ms
        time.sleep(0.18)

    if not rows:
        return pd.DataFrame(columns=["open", "high", "low", "close", "volume"])

    df = pd.DataFrame(rows, columns=["timestamp", "open", "high", "low", "close", "volume"])
    df = df.drop_duplicates(subset=["timestamp"]).sort_values("timestamp")
    df["timestamp"] = pd.to_datetime(df["timestamp"], unit="ms", utc=True)
    return df.set_index("timestamp")[["open", "high", "low", "close", "volume"]].astype(float)


def _fetch_historical_slice(date_str: str, proxy: Optional[str]) -> tuple[str, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Fetch (source_label, df_htf_4h, df_ltf_1h, df_future_1h) around date_str 12:00 UTC."""
    cutoff = datetime.fromisoformat(f"{date_str}T12:00:00+00:00")
    cutoff_ms = int(cutoff.timestamp() * 1000)

    # 130 bars of 4h (~22 days), 150 bars of 1h (~6.2 days), 72 bars of future 1h (3 days)
    htf_start_ms = cutoff_ms - 135 * TF_MS["4h"]
    ltf_start_ms = cutoff_ms - 155 * TF_MS["1h"]
    fut_end_ms = cutoff_ms + 73 * TF_MS["1h"]

    # Binance BTC/USDT started 2017-08-17; fallback to Bitfinex / Bitstamp for earlier dates
    candidates = [("binance", "BTC/USDT"), ("bitfinex", "BTC/USD"), ("bitstamp", "BTC/USD")]
    if cutoff < datetime(2017, 9, 15, tzinfo=timezone.utc):
        candidates = [("bitfinex", "BTC/USD"), ("bitstamp", "BTC/USD"), ("binance", "BTC/USDT")]

    last_err = None
    for ex_id, sym in candidates:
        try:
            ex = _make_exchange(ex_id, proxy)
            # Some exchanges (e.g. bitstamp) lack native 4h -> fetch 1h and resample cleanly
            df_ltf_all = _fetch_window_from_exchange(ex, sym, "1h", ltf_start_ms, fut_end_ms)
            df_ltf = df_ltf_all[df_ltf_all.index < cutoff].iloc[-140:]
            df_fut = df_ltf_all[df_ltf_all.index >= cutoff].iloc[:72]

            if len(df_ltf) < 110 or len(df_fut) < 24:
                continue

            if "4h" in (ex.timeframes or {}):
                df_htf_raw = _fetch_window_from_exchange(ex, sym, "4h", htf_start_ms, cutoff_ms)
                df_htf = df_htf_raw[df_htf_raw.index < cutoff].iloc[-120:]
            else:
                df_1h_long = _fetch_window_from_exchange(ex, sym, "1h", htf_start_ms, cutoff_ms)
                df_htf = (
                    df_1h_long.resample("4h")
                    .agg({"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"})
                    .dropna()
                    .iloc[-120:]
                )

            if len(df_htf) < 80:
                continue

            return f"{ex_id}:{sym}", df_htf, df_ltf, df_fut
        except Exception as exc:
            last_err = exc
            continue

    raise RuntimeError(f"Failed to fetch historical candles for {date_str}: {last_err}")


def _scale_ohlcv(df: pd.DataFrame, factor: float) -> pd.DataFrame:
    out = df.copy()
    for col in ("open", "high", "low", "close"):
        out[col] = out[col] * factor
    return out


def _anonymize_index(df: pd.DataFrame, freq_minutes: int) -> pd.DataFrame:
    """Replace real timestamps with generic synthetic dates so charts/JSON leak zero dates."""
    out = df.copy()
    base = datetime(2000, 1, 1, 0, 0, tzinfo=timezone.utc)
    out.index = pd.DatetimeIndex([base + timedelta(minutes=freq_minutes * i) for i in range(len(out))], name="timestamp")
    return out


def cmd_prepare(out_dir: Path, seed: int) -> int:
    proxy = os.getenv("HTTP_PROXY") or os.getenv("HTTPS_PROXY") or None
    visible_dir = out_dir / "visible"
    charts_dir = visible_dir / "charts"
    sealed_dir = out_dir / "sealed_truth"
    visible_dir.mkdir(parents=True, exist_ok=True)
    charts_dir.mkdir(parents=True, exist_ok=True)
    sealed_dir.mkdir(parents=True, exist_ok=True)

    rng = random.Random(seed)
    shuffled_dates = list(TARGET_DATES)
    rng.shuffle(shuffled_dates)

    visible_packets: list[dict] = []
    sealed_manifest: dict[str, dict] = {}

    print(f"Preparing {len(shuffled_dates)} blind real-BTC historical cases (proxy={proxy})...")
    for idx, date_str in enumerate(shuffled_dates, start=1):
        blind_id = f"blind_{idx:02d}"
        print(f"  [{idx:02d}/10] Fetching & sealing {blind_id}...", flush=True)
        source_label, df_htf, df_ltf, df_fut = _fetch_historical_slice(date_str, proxy)

        real_close = float(df_ltf["close"].iloc[-1])
        target_anchor = rng.uniform(120.0, 480.0)
        scale_factor = target_anchor / real_close

        # Anonymized scaled frames for blind analysis
        htf_blind = _anonymize_index(_scale_ohlcv(df_htf, scale_factor), freq_minutes=240)
        ltf_blind = _anonymize_index(_scale_ohlcv(df_ltf, scale_factor), freq_minutes=60)

        snap = analyze_bpa_structure(
            df_htf=htf_blind,
            df_ltf=ltf_blind,
            symbol=blind_id.upper(),
            htf_timeframe="4h",
            ltf_timeframe="1h",
            context_bars=140,
            spread_estimate=float(target_anchor * 0.0002),  # 2 bps spread
            commission_bps=4.0,
        )
        charts = render_three_scale_charts(
            df_htf=htf_blind,
            df_ltf=ltf_blind,
            snapshot=snap,
            output_dir=charts_dir,
            case_id=blind_id,
            context_bars=140,
        )

        # Save visible snapshot (full Pydantic dump for validator + compact prompt dict)
        (visible_dir / f"{blind_id}_snapshot.json").write_text(
            snap.model_dump_json(indent=2), encoding="utf-8"
        )
        visible_packets.append(
            {
                "blind_id": blind_id,
                "combined_chart": str(charts["combined"]),
                "macro_chart": str(charts["macro"]),
                "context_chart": str(charts["context"]),
                "micro_chart": str(charts["micro"]),
                "compact_snapshot": snap.to_compact_prompt_dict(),
            }
        )

        # Seal ground truth (real date, scale factor, real future 72h candles)
        fut_path = sealed_dir / f"{blind_id}_future.parquet"
        df_fut.to_parquet(fut_path, index=True)
        ltf_real_path = sealed_dir / f"{blind_id}_ltf_real.parquet"
        df_ltf.to_parquet(ltf_real_path, index=True)

        sealed_manifest[blind_id] = {
            "real_date": date_str,
            "cutoff_utc": f"{date_str}T12:00:00+00:00",
            "source": source_label,
            "real_close_at_cutoff": real_close,
            "scale_factor": scale_factor,
            "future_bars": len(df_fut),
            "future_parquet": str(fut_path),
            "ltf_real_parquet": str(ltf_real_path),
        }

    (visible_dir / "blind_packets.json").write_text(
        json.dumps(visible_packets, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (sealed_dir / "manifest.json").write_text(
        json.dumps(sealed_manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"Done! Visible packets: {visible_dir / 'blind_packets.json'}")
    print(f"Sealed truth hidden in: {sealed_dir} (DO NOT READ until decisions are locked!)")
    return 0


def cmd_validate(out_dir: Path) -> int:
    visible_dir = out_dir / "visible"
    decisions_path = visible_dir / "agent_decisions.json"
    if not decisions_path.exists():
        print(f"Missing {decisions_path}")
        return 1

    rules_path = PROJECT_ROOT / "rules" / "al_brooks_core.md"
    validator = AlBrooksHardValidator(valid_rule_ids=load_valid_rule_ids(rules_path), min_swing_rr=2.0)

    raw_decisions = json.loads(decisions_path.read_text(encoding="utf-8"))
    all_passed = True

    print("=" * 78)
    print("  Layer-3 Deterministic Validation Check (Blind Agent Decisions)")
    print("=" * 78)
    for blind_id, payload in sorted(raw_decisions.items()):
        snap = BPAStructureSnapshot.model_validate_json(
            (visible_dir / f"{blind_id}_snapshot.json").read_text(encoding="utf-8")
        )
        setup = PurePASetup.model_validate(payload)
        res = validator.validate(setup, snap)
        rr_str = f"{res.computed_net_rr:.2f}R" if res.computed_net_rr is not None else "-"
        status = "PASS" if res.passed else "REJECT"
        print(f"[{status:<6}] {blind_id} | has_setup={str(setup.has_valid_setup):<5} | dir={setup.direction:<5} | RR={rr_str:<6} | setup={setup.setup_name}")
        if not res.passed:
            all_passed = False
            print(format_expected_vs_saw(res.issues))

    return 0 if all_passed else 2


def _simulate_conservative_trade(
    setup: PurePASetup,
    scale_factor: float,
    df_fut_real: pd.DataFrame,
    commission_bps: float = 4.0,
    spread_bps: float = 2.0,
) -> dict:
    """Strictly conservative forward settlement on real future 1h candles.

    Rules:
    - Converts scaled prices back to real BTC USD via `/ scale_factor`.
    - MARKET fills immediately at first future bar open (plus half spread).
    - STOP/LIMIT waits up to 24h (24 bars) to trigger; expires if unfilled, or cancels
      if price hits invalidation/SL or TP1 before filling.
    - Conservative SL-First: if a single 1h bar spans BOTH SL and TP1, assumes SL hit first.
    - Gap slippage: if bar opens beyond SL, fills at bar open.
    - Friction: deducts 2*commission_bps + spread_bps from R calculation.
    """
    if not setup.has_valid_setup or setup.direction not in ("LONG", "SHORT"):
        # Also compute what happened over next 72h for shadow reference
        start_p = float(df_fut_real["open"].iloc[0])
        end_p = float(df_fut_real["close"].iloc[-1])
        hi_p = float(df_fut_real["high"].max())
        lo_p = float(df_fut_real["low"].min())
        return {
            "outcome": "NO_TRADE",
            "realized_r": 0.0,
            "future_72h_return_pct": round((end_p / start_p - 1.0) * 100.0, 2),
            "future_72h_max_up_pct": round((hi_p / start_p - 1.0) * 100.0, 2),
            "future_72h_max_dn_pct": round((lo_p / start_p - 1.0) * 100.0, 2),
        }

    entry_plan = float(setup.entry_price) / scale_factor
    sl_real = float(setup.stop_loss) / scale_factor
    tp1_real = float(setup.take_profit_1) / scale_factor
    direction = setup.direction
    sign = 1.0 if direction == "LONG" else -1.0

    risk = abs(entry_plan - sl_real)
    friction_price = entry_plan * ((2.0 * commission_bps + spread_bps) / 10000.0)

    filled = False
    fill_price = entry_plan
    fill_bar_idx = -1
    max_wait_bars = 24  # pending orders expire after 24h

    for i in range(len(df_fut_real)):
        o = float(df_fut_real["open"].iloc[i])
        h = float(df_fut_real["high"].iloc[i])
        l = float(df_fut_real["low"].iloc[i])

        if not filled:
            if setup.entry_type == "MARKET":
                filled = True
                fill_price = o
                fill_bar_idx = i
            elif i >= max_wait_bars:
                return {
                    "outcome": "EXPIRED_UNFILLED",
                    "realized_r": 0.0,
                    "entry_real": round(entry_plan, 2),
                    "sl_real": round(sl_real, 2),
                    "tp1_real": round(tp1_real, 2),
                }
            else:
                # Front-run invalidation check before fill
                if direction == "LONG" and (l <= sl_real or h >= tp1_real):
                    if setup.entry_type == "LIMIT" and l <= entry_plan:
                        pass  # may have filled first
                    elif setup.entry_type == "STOP" and h >= entry_plan:
                        pass
                    else:
                        return {
                            "outcome": "CANCELLED_FRONTRUN",
                            "realized_r": 0.0,
                            "entry_real": round(entry_plan, 2),
                            "sl_real": round(sl_real, 2),
                            "tp1_real": round(tp1_real, 2),
                        }

                if setup.entry_type == "LIMIT":
                    if (direction == "LONG" and l <= entry_plan) or (direction == "SHORT" and h >= entry_plan):
                        filled = True
                        fill_price = min(o, entry_plan) if direction == "LONG" else max(o, entry_plan)
                        fill_bar_idx = i
                elif setup.entry_type == "STOP":
                    if (direction == "LONG" and h >= entry_plan) or (direction == "SHORT" and l <= entry_plan):
                        filled = True
                        fill_price = max(o, entry_plan) if direction == "LONG" else min(o, entry_plan)
                        fill_bar_idx = i

            if not filled:
                continue

        # Once filled, evaluate SL / TP1 on this and subsequent bars (Conservative SL-First!)
        hit_sl = (l <= sl_real) if direction == "LONG" else (h >= sl_real)
        hit_tp = (h >= tp1_real) if direction == "LONG" else (l <= tp1_real)

        if hit_sl:
            # Check gap-through slippage on open (skip gap check on same fill bar unless MARKET)
            if i > fill_bar_idx and ((direction == "LONG" and o < sl_real) or (direction == "SHORT" and o > sl_real)):
                exit_price = o
            else:
                exit_price = sl_real
            net_r = (sign * (exit_price - fill_price) - friction_price) / risk
            return {
                "outcome": "CLOSED_SL",
                "realized_r": round(net_r, 3),
                "bars_held": i - fill_bar_idx + 1,
                "entry_real": round(fill_price, 2),
                "sl_real": round(sl_real, 2),
                "tp1_real": round(tp1_real, 2),
                "exit_real": round(exit_price, 2),
            }

        if hit_tp:
            exit_price = tp1_real
            net_r = (sign * (exit_price - fill_price) - friction_price) / risk
            return {
                "outcome": "CLOSED_TP1",
                "realized_r": round(net_r, 3),
                "bars_held": i - fill_bar_idx + 1,
                "entry_real": round(fill_price, 2),
                "sl_real": round(sl_real, 2),
                "tp1_real": round(tp1_real, 2),
                "exit_real": round(exit_price, 2),
            }

    # Still open at end of 72h window -> Mark-to-Market settlement
    if filled:
        exit_price = float(df_fut_real["close"].iloc[-1])
        net_r = (sign * (exit_price - fill_price) - friction_price) / risk
        return {
            "outcome": "OPEN_72H_MTM",
            "realized_r": round(net_r, 3),
            "bars_held": len(df_fut_real) - fill_bar_idx,
            "entry_real": round(fill_price, 2),
            "sl_real": round(sl_real, 2),
            "tp1_real": round(tp1_real, 2),
            "exit_real": round(exit_price, 2),
        }

    return {
        "outcome": "EXPIRED_UNFILLED",
        "realized_r": 0.0,
        "entry_real": round(entry_plan, 2),
        "sl_real": round(sl_real, 2),
        "tp1_real": round(tp1_real, 2),
    }


def _render_postmortem_chart(
    blind_id: str,
    real_date: str,
    df_ltf_real: pd.DataFrame,
    df_fut_real: pd.DataFrame,
    setup: PurePASetup,
    scale_factor: float,
    settlement: dict,
    out_path: Path,
) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from src.chart_renderer import BG_COLOR, _draw_candlesticks, _style_axis
    from src.bpa_engine import compute_ema

    pre = df_ltf_real.iloc[-48:].copy()
    full = pd.concat([pre, df_fut_real]).reset_index(drop=True)
    ema = compute_ema(full["close"], 20).to_numpy(dtype=float)
    split_x = len(pre) - 0.5

    fig, ax = plt.subplots(figsize=(13, 5.2), dpi=125, facecolor=BG_COLOR)
    _draw_candlesticks(ax, full)
    ax.plot(np.arange(len(full)), ema, color="#2563EB", linewidth=1.3, label="EMA20", zorder=4)
    ax.axvline(split_x, color="#111827", linestyle="--", linewidth=1.4, label="Blind Cutoff (12:00 UTC)", zorder=5)
    ax.axvspan(split_x, len(full) - 0.5, color="#F3F4F6", alpha=0.45, zorder=1)

    if setup.has_valid_setup and setup.entry_price and setup.stop_loss and setup.take_profit_1:
        ep = setup.entry_price / scale_factor
        sl = setup.stop_loss / scale_factor
        tp = setup.take_profit_1 / scale_factor
        ax.hlines(ep, split_x, len(full) - 1, colors="#2563EB", linestyles="-", linewidth=1.3, label=f"Entry {ep:.1f}")
        ax.hlines(sl, split_x, len(full) - 1, colors="#DC2626", linestyles="--", linewidth=1.3, label=f"SL {sl:.1f}")
        ax.hlines(tp, split_x, len(full) - 1, colors="#059669", linestyles="--", linewidth=1.3, label=f"TP1 {tp:.1f}")

    outcome = settlement["outcome"]
    r_val = settlement["realized_r"]
    _style_axis(
        ax,
        f"[POSTMORTEM] {blind_id} -> Real Date: {real_date} (BTC) | Decision: {setup.direction} ({setup.setup_name}) | Result: {outcome} ({r_val:+.2f}R)",
    )
    ax.set_xlim(-1, len(full) + 1)
    ax.legend(loc="upper left", fontsize=8, frameon=True, ncol=2)
    fig.tight_layout()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, facecolor=BG_COLOR)
    plt.close(fig)


def cmd_settle(out_dir: Path) -> int:
    visible_dir = out_dir / "visible"
    sealed_dir = out_dir / "sealed_truth"
    pm_dir = out_dir / "postmortem_charts"

    decisions_path = visible_dir / "agent_decisions.json"
    manifest_path = sealed_dir / "manifest.json"
    if not decisions_path.exists() or not manifest_path.exists():
        print("Missing agent_decisions.json or sealed manifest.")
        return 1

    # Re-run Layer-3 validator first to guarantee only validated plans are settled
    if cmd_validate(out_dir) != 0:
        print("\nERROR: Cannot settle until all decisions pass Layer-3 Hard Validator!")
        return 2

    raw_decisions = json.loads(decisions_path.read_text(encoding="utf-8"))
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    rows = []
    total_r = 0.0
    filled_trades = 0
    wins = 0
    losses = 0

    print("\n" + "=" * 96)
    print("  UNSEALING GROUND TRUTH — REAL HISTORICAL BTC/USDT BLIND TEST SETTLEMENT (72H FORWARD)")
    print("=" * 96)

    for blind_id in sorted(manifest.keys()):
        meta = manifest[blind_id]
        setup = PurePASetup.model_validate(raw_decisions[blind_id])
        df_fut = pd.read_parquet(meta["future_parquet"])
        df_ltf_real = pd.read_parquet(meta["ltf_real_parquet"])

        settlement = _simulate_conservative_trade(setup, meta["scale_factor"], df_fut)
        chart_out = pm_dir / f"{blind_id}_{meta['real_date']}_postmortem.png"
        _render_postmortem_chart(
            blind_id, meta["real_date"], df_ltf_real, df_fut, setup, meta["scale_factor"], settlement, chart_out
        )

        outcome = settlement["outcome"]
        r_val = float(settlement["realized_r"])
        if outcome in ("CLOSED_TP1", "CLOSED_SL", "OPEN_72H_MTM"):
            filled_trades += 1
            total_r += r_val
            if r_val > 0:
                wins += 1
            elif r_val < 0:
                losses += 1

        print(
            f"{blind_id} | Date={meta['real_date']} | BTC={meta['real_close_at_cutoff']:>9.2f} | "
            f"Dir={setup.direction:<5} | Type={setup.entry_type:<6} | Outcome={outcome:<18} | "
            f"NetR={r_val:>+6.2f}R | {setup.setup_name}"
        )
        rows.append(
            {
                "blind_id": blind_id,
                "real_date": meta["real_date"],
                "source": meta["source"],
                "real_btc_price": round(meta["real_close_at_cutoff"], 2),
                "setup": setup.model_dump(),
                "settlement": settlement,
                "postmortem_chart": str(chart_out),
            }
        )

    win_rate = (wins / filled_trades * 100.0) if filled_trades else 0.0
    expectancy = (total_r / filled_trades) if filled_trades else 0.0

    print("=" * 96)
    print(f"  Total Cases Evaluated : {len(rows)}")
    print(f"  Signals Triggered     : {sum(1 for r in rows if r['setup']['has_valid_setup'])} (Filled: {filled_trades})")
    print(f"  Wins / Losses         : {wins}W / {losses}L  (Win Rate: {win_rate:.1f}%)")
    print(f"  Cumulative Net R      : {total_r:+.2f}R  (Avg Expectancy: {expectancy:+.2f}R / filled trade)")
    print(f"  Postmortem Charts Dir : {pm_dir}")
    print("=" * 96)

    report_path = out_dir / "blind_btc_final_report.json"
    report_path.write_text(
        json.dumps(
            {
                "summary": {
                    "total_cases": len(rows),
                    "signals_emitted": sum(1 for r in rows if r["setup"]["has_valid_setup"]),
                    "filled_trades": filled_trades,
                    "wins": wins,
                    "losses": losses,
                    "win_rate_pct": round(win_rate, 1),
                    "cumulative_net_r": round(total_r, 3),
                    "expectancy_r": round(expectancy, 3),
                },
                "results": rows,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"  Audited Report Saved  : {report_path}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Zero-API Real Historical BTC Blind Test.")
    parser.add_argument("command", choices=["prepare", "validate", "settle"])
    parser.add_argument("--out", type=Path, default=PROJECT_ROOT / "outputs" / "blind_btc_10")
    parser.add_argument("--seed", type=int, default=20261122)
    args = parser.parse_args()

    if args.command == "prepare":
        return cmd_prepare(args.out, args.seed)
    if args.command == "validate":
        return cmd_validate(args.out)
    return cmd_settle(args.out)


if __name__ == "__main__":
    raise SystemExit(main())
