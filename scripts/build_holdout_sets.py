"""Build strictly out-of-time (2022-2024) real historical Holdout Set A (20) & Sealed Set B (20).

SCIENTIFIC INTEGRITY RULES:
1. NEVER imports or calls `src.bpa_engine.analyze_bpa_structure` (zero peeking at Layer-1 output!).
2. All cutoff dates lie strictly in 2022-2024 (100% out-of-time vs 2025-2026 dev/tuning window).
3. Set A renders PURE BARE CHARTS (Candlesticks + EMA20 ONLY — zero segments, zero channels,
   zero TR boxes, zero double bottoms, zero gaps, zero MHL/MLH) for blind human labeling.
4. Set B saves raw Parquet slices ONLY in `data/holdout_v2/set_b_sealed/` — physically sealed
   (no charts rendered or viewed during Set A evaluation or dev fixes).

Usage:
    uv run python scripts/build_holdout_sets.py --artifact-dir /path/to/artifacts
"""

from __future__ import annotations

import argparse
import json
import sys
import warnings
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import yfinance as yf

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.chart_renderer import (
    BG_COLOR,
    EMA_COLOR,
    GRID_COLOR,
    SPINE_COLOR,
    TEXT_COLOR,
    _apply_time_xaxis,
    _draw_candlesticks,
    _draw_current_price_tag,
    _set_clean_ylim,
)

warnings.filterwarnings("ignore")


@dataclass(frozen=True)
class HoldoutSpec:
    sample_id: str
    batch: Literal["A", "B"]
    symbol: str
    timeframe: Literal["1D", "1H"]
    cutoff_date: str  # YYYY-MM-DD (inclusive end date of closed bars)
    calendar_note: str


SET_A_SPECS: list[HoldoutSpec] = [
    HoldoutSpec("A01", "A", "ES=F", "1D", "2022-06-24", "2022 H1 macro selloff"),
    HoldoutSpec("A02", "A", "ES=F", "1D", "2023-06-30", "2023 Q2 breakout rally"),
    HoldoutSpec("A03", "A", "ES=F", "1D", "2024-08-23", "2024 Aug shock & V-recovery"),
    HoldoutSpec("A04", "A", "NQ=F", "1D", "2022-11-04", "2022 Q3-Q4 bear bottoming chop"),
    HoldoutSpec("A05", "A", "NQ=F", "1D", "2024-03-22", "2024 Q1 steady bull trend"),
    HoldoutSpec("A06", "A", "ES=F", "1H", "2024-10-18", "2024 Oct ES 1H"),
    HoldoutSpec("A07", "A", "ES=F", "1H", "2024-11-15", "2024 Nov ES 1H post-election"),
    HoldoutSpec("A08", "A", "NQ=F", "1H", "2024-10-31", "2024 Oct NQ 1H earnings week"),
    HoldoutSpec("A09", "A", "NQ=F", "1H", "2024-11-26", "2024 Nov NQ 1H range"),
    HoldoutSpec("A10", "A", "NVDA", "1D", "2023-06-15", "2023 May-Jun post-gap trend"),
    HoldoutSpec("A11", "A", "NVDA", "1D", "2024-09-20", "2024 Q3 wide volatile range"),
    HoldoutSpec("A12", "A", "META", "1D", "2022-11-18", "2022 bear channel & gap down"),
    HoldoutSpec("A13", "A", "META", "1D", "2024-05-10", "2024 Apr earnings gap & consolidation"),
    HoldoutSpec("A14", "A", "AMZN", "1D", "2023-03-17", "2023 Q1 wide sideways chop"),
    HoldoutSpec("A15", "A", "MSFT", "1D", "2023-10-20", "2023 Q3 pullback / range"),
    HoldoutSpec("A16", "A", "AMD", "1D", "2024-04-26", "2024 Mar-Apr inverted-V reversal"),
    HoldoutSpec("A17", "A", "AAPL", "1D", "2024-04-19", "2024 Q1 sideways breakdown"),
    HoldoutSpec("A18", "A", "JPM", "1D", "2023-05-19", "2023 Mar-May bank shock & range"),
    HoldoutSpec("A19", "A", "IWM", "1D", "2023-09-29", "2023 multi-month broad range"),
    HoldoutSpec("A20", "A", "AVGO", "1D", "2024-07-19", "2024 Jun-Jul spike & sharp pullback"),
]

SET_B_SPECS: list[HoldoutSpec] = [
    HoldoutSpec("B01", "B", "ES=F", "1D", "2022-10-21", "Sealed out-of-time sample"),
    HoldoutSpec("B02", "B", "ES=F", "1D", "2023-10-27", "Sealed out-of-time sample"),
    HoldoutSpec("B03", "B", "ES=F", "1D", "2024-05-31", "Sealed out-of-time sample"),
    HoldoutSpec("B04", "B", "ES=F", "1H", "2024-12-06", "Sealed out-of-time sample"),
    HoldoutSpec("B05", "B", "ES=F", "1H", "2024-12-19", "Sealed out-of-time sample"),
    HoldoutSpec("B06", "B", "NQ=F", "1D", "2023-05-26", "Sealed out-of-time sample"),
    HoldoutSpec("B07", "B", "NQ=F", "1D", "2024-08-16", "Sealed out-of-time sample"),
    HoldoutSpec("B08", "B", "NQ=F", "1H", "2024-12-12", "Sealed out-of-time sample"),
    HoldoutSpec("B09", "B", "NQ=F", "1H", "2024-12-24", "Sealed out-of-time sample"),
    HoldoutSpec("B10", "B", "GOOGL", "1D", "2023-08-25", "Sealed out-of-time sample"),
    HoldoutSpec("B11", "B", "NFLX", "1D", "2022-07-22", "Sealed out-of-time sample"),
    HoldoutSpec("B12", "B", "GS", "1D", "2023-11-10", "Sealed out-of-time sample"),
    HoldoutSpec("B13", "B", "CAT", "1D", "2024-02-23", "Sealed out-of-time sample"),
    HoldoutSpec("B14", "B", "XOM", "1D", "2023-06-23", "Sealed out-of-time sample"),
    HoldoutSpec("B15", "B", "LLY", "1D", "2024-03-08", "Sealed out-of-time sample"),
    HoldoutSpec("B16", "B", "SMH", "1D", "2024-08-09", "Sealed out-of-time sample"),
    HoldoutSpec("B17", "B", "UNH", "1D", "2023-07-21", "Sealed out-of-time sample"),
    HoldoutSpec("B18", "B", "COST", "1D", "2024-06-14", "Sealed out-of-time sample"),
    HoldoutSpec("B19", "B", "BA", "1D", "2024-02-09", "Sealed out-of-time sample"),
    HoldoutSpec("B20", "B", "CRM", "1D", "2024-06-21", "Sealed out-of-time sample"),
]


def _normalize_yf_df(raw: pd.DataFrame) -> pd.DataFrame:
    if raw is None or raw.empty:
        raise ValueError("Empty Yahoo Finance download")
    df = raw.copy()
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = [c[0] for c in df.columns]
    df = df.reset_index()
    ts_col = "Datetime" if "Datetime" in df.columns else ("Date" if "Date" in df.columns else df.columns[0])
    df = df.rename(
        columns={
            ts_col: "bar_close_utc",
            "Open": "open",
            "High": "high",
            "Low": "low",
            "Close": "close",
            "Volume": "volume",
        }
    )
    ts = pd.to_datetime(df["bar_close_utc"], utc=True)
    df["bar_close_utc"] = ts
    for col in ("open", "high", "low", "close"):
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df["volume"] = pd.to_numeric(df.get("volume", 0), errors="coerce").fillna(0.0)
    df = df.dropna(subset=["open", "high", "low", "close"]).sort_values("bar_close_utc").reset_index(drop=True)
    return df[["bar_close_utc", "open", "high", "low", "close", "volume"]]


def _download_cache(specs: list[HoldoutSpec]) -> dict[tuple[str, str], pd.DataFrame]:
    cache: dict[tuple[str, str], pd.DataFrame] = {}
    pairs = sorted({(s.symbol, s.timeframe) for s in specs})
    for sym, tf in pairs:
        if tf == "1D":
            raw = yf.download(sym, start="2020-06-01", end="2025-01-05", interval="1d", progress=False, auto_adjust=False)
        else:
            raw = yf.download(sym, period="720d", interval="1h", progress=False, auto_adjust=False)
        cache[(sym, tf)] = _normalize_yf_df(raw)
    return cache


def _slice_at_cutoff(df_full: pd.DataFrame, cutoff_date: str, keep_bars: int = 340) -> pd.DataFrame:
    cutoff_ts = pd.Timestamp(cutoff_date + " 23:59:59", tz="UTC")
    sub = df_full[df_full["bar_close_utc"] <= cutoff_ts].copy()
    if len(sub) < 150:
        raise ValueError(f"Insufficient bars ({len(sub)}) before cutoff {cutoff_date}")
    return sub.iloc[-keep_bars:].reset_index(drop=True)


def _render_bare_chart(df_slice: pd.DataFrame, spec: HoldoutSpec, out_path: Path, show_bars: int = 100) -> dict[str, str]:
    """Render PURE BARE K + EMA20 chart ONLY (zero Layer-1 overlays, zero bias!)."""
    full_ema = df_slice["close"].astype(float).ewm(span=20, adjust=False).mean().to_numpy(dtype=float)
    n_total = len(df_slice)
    start_shift = max(0, n_total - show_bars)
    vis = df_slice.iloc[start_shift:].copy().reset_index(drop=True)
    ema = full_ema[start_shift:]
    n = len(vis)

    fig, ax = plt.subplots(figsize=(12.2, 5.2), dpi=130, facecolor=BG_COLOR)
    ax.set_facecolor(BG_COLOR)

    _draw_candlesticks(ax, vis)
    ax.plot(np.arange(n), ema, color=EMA_COLOR, linewidth=1.45, alpha=0.90, zorder=4)

    _set_clean_ylim(ax, vis, ema)
    x_right = n + 8.5
    ax.set_xlim(-1.2, x_right)
    _draw_current_price_tag(ax, vis, n, x_right)
    _apply_time_xaxis(ax, vis, spec.timeframe)

    # Subtle bar-index reference numbers along top margin (every 10 bars, matching 140-bar snapshot idx 40..139)
    snap_offset = max(0, min(140, n_total) - n)
    ylim_lo, ylim_hi = ax.get_ylim()
    for lx in range(0, n, 10):
        ax.axvline(lx, color=GRID_COLOR, linewidth=0.5, alpha=0.35, zorder=0)
        ax.text(
            lx,
            ylim_hi - 0.015 * (ylim_hi - ylim_lo),
            f"#{snap_offset + lx}",
            fontsize=6.8,
            color="#64748B",
            ha="center",
            va="top",
            alpha=0.85,
            zorder=5,
        )

    last_close = float(vis["close"].iloc[-1])
    last_ema = float(ema[-1])
    start_str = pd.Timestamp(vis["bar_close_utc"].iloc[0]).strftime("%Y-%m-%d")
    end_str = pd.Timestamp(vis["bar_close_utc"].iloc[-1]).strftime("%Y-%m-%d")

    ax.yaxis.tick_right()
    ax.yaxis.set_label_position("right")
    ax.grid(True, axis="y", color=GRID_COLOR, linewidth=0.65, alpha=0.75)
    ax.tick_params(axis="both", colors="#475569", labelsize=8.5)
    for sp in ("top", "left"):
        ax.spines[sp].set_visible(False)
    for sp in ("bottom", "right"):
        ax.spines[sp].set_color(SPINE_COLOR)
        ax.spines[sp].set_linewidth(0.8)

    ax.set_title(
        f"[{spec.sample_id}]  {spec.symbol} · {spec.timeframe}  |  收盘 {last_close:.2f}  |  {start_str} ~ {end_str}  (纯裸K + EMA20 盲标图)",
        loc="left",
        fontsize=11.0,
        fontweight="bold",
        color=TEXT_COLOR,
        pad=10,
    )
    ax.text(
        1.0,
        1.02,
        f"EMA20 {last_ema:.2f}  ·  可见 {n} 根 (#{snap_offset}..#{snap_offset + n - 1})",
        transform=ax.transAxes,
        ha="right",
        va="bottom",
        fontsize=8.5,
        color="#475569",
    )

    fig.subplots_adjust(top=0.90, bottom=0.11, left=0.025, right=0.925)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, facecolor=BG_COLOR)
    plt.close(fig)
    return {
        "vis_start_date": start_str,
        "vis_end_date": end_str,
        "last_close": f"{last_close:.2f}",
        "last_ema20": f"{last_ema:.2f}",
        "total_bars_saved": str(n_total),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Build Out-of-Time Holdout Set A (bare charts) & Sealed Set B (parquet only).")
    parser.add_argument("--out-dir", default=str(PROJECT_ROOT / "data" / "holdout_v2"))
    parser.add_argument("--artifact-dir", default="", help="Optional artifact directory to copy Set A bare PNGs and generate review MD.")
    args = parser.parse_args()

    out_root = Path(args.out_dir)
    set_a_data = out_root / "set_a_data"
    set_a_charts = out_root / "set_a_bare_charts"
    set_b_sealed = out_root / "set_b_sealed"
    for d in (set_a_data, set_a_charts, set_b_sealed):
        d.mkdir(parents=True, exist_ok=True)

    all_specs = SET_A_SPECS + SET_B_SPECS
    print(f"Downloading out-of-time (2020-2024) Yahoo Finance OHLCV for {len({(s.symbol, s.timeframe) for s in all_specs})} symbol-timeframe pairs...")
    cache = _download_cache(all_specs)

    manifest_a: list[dict] = []
    manifest_b: list[dict] = []

    artifact_dir = Path(args.artifact_dir) if args.artifact_dir else None
    if artifact_dir:
        artifact_dir.mkdir(parents=True, exist_ok=True)

    # Build Set A (data + PURE BARE charts)
    for spec in SET_A_SPECS:
        df_slice = _slice_at_cutoff(cache[(spec.symbol, spec.timeframe)], spec.cutoff_date, keep_bars=340)
        pq_path = set_a_data / f"{spec.sample_id}_{spec.symbol.replace('=','_')}_{spec.timeframe}_{spec.cutoff_date}.parquet"
        df_slice.to_parquet(pq_path, index=False)

        png_name = f"holdout_bare_{spec.sample_id}.png"
        png_path = set_a_charts / png_name
        meta = _render_bare_chart(df_slice, spec, png_path)
        if artifact_dir:
            art_png = artifact_dir / png_name
            art_png.write_bytes(png_path.read_bytes())

        manifest_a.append(
            {
                **asdict(spec),
                "parquet_relpath": str(pq_path.relative_to(out_root)),
                "bare_chart_relpath": str(png_path.relative_to(out_root)),
                **meta,
            }
        )
        print(f"  [Set A] {spec.sample_id} {spec.symbol:5s} {spec.timeframe} <= {spec.cutoff_date} | saved {meta['total_bars_saved']} bars -> {png_name}")

    # Build Set B (PHYSICALLY SEALED: raw parquet ONLY, zero charts rendered!)
    for spec in SET_B_SPECS:
        df_slice = _slice_at_cutoff(cache[(spec.symbol, spec.timeframe)], spec.cutoff_date, keep_bars=340)
        pq_path = set_b_sealed / f"{spec.sample_id}_{spec.symbol.replace('=','_')}_{spec.timeframe}_{spec.cutoff_date}.parquet"
        df_slice.to_parquet(pq_path, index=False)
        manifest_b.append(
            {
                **asdict(spec),
                "parquet_relpath": str(pq_path.relative_to(out_root)),
                "total_bars_saved": len(df_slice),
                "sealed": True,
            }
        )
    print(f"  [Set B SEALED] {len(manifest_b)} raw parquet slices saved to {set_b_sealed} (0 charts rendered, 0 Layer-1 calls).")

    (out_root / "set_a_manifest.json").write_text(json.dumps(manifest_a, indent=2, ensure_ascii=False), encoding="utf-8")
    (out_root / "set_b_sealed_manifest.json").write_text(json.dumps(manifest_b, indent=2, ensure_ascii=False), encoding="utf-8")

    # Generate blind-labeling YAML template for Set A
    yaml_lines = [
        "# Layer-1 Holdout Set A (20 Out-of-Time Real Charts, 2022-2024) — Human Blind Labels",
        "# 填写说明：",
        "#   acceptable_cycles: 从以下集合中选 1~2 个你认可的右侧当前主周期（允许含 UNCERTAIN）:",
        "#     [SPIKE_BULL, TIGHT_BULL_CHANNEL, BROAD_BULL_CHANNEL, TRADING_RANGE, BROAD_BEAR_CHANNEL, TIGHT_BEAR_CHANNEL, SPIKE_BEAR, UNCERTAIN]",
        "#   human_turning_points: 图上清晰可见的主要结构拐点编号（看图顶部的 #40..#139 编号，写 0~2 个整数；无明显分段拐点写 []）",
        "#   must_appear: 你认为图上必须标出的核心确定性对象（可选标签: TR_BOUNDS, MAJOR_HL, MAJOR_LH, OPEN_GAP）",
        "#   must_not_appear: 你认为绝对不能出现的误导对象（可选标签: BULLISH_DB_AT_TR_TOP, BEARISH_DT_AT_TR_BOTTOM, BROKEN_MLH_MHL, FALSE_TR_ON_V_REVERSAL, FALSE_TIGHT_CHANNEL）",
        "#   notes: 一句话备注（可选）",
        "",
        "samples:",
    ]
    for item in manifest_a:
        yaml_lines.extend(
            [
                f"  {item['sample_id']}:  # {item['symbol']} {item['timeframe']} ({item['vis_start_date']} ~ {item['vis_end_date']}, close={item['last_close']})",
                "    acceptable_cycles: []",
                "    human_turning_points: []",
                "    must_appear: []",
                "    must_not_appear: []",
                '    notes: ""',
            ]
        )
    tpl_path = out_root / "set_a_human_labels_template.yaml"
    tpl_path.write_text("\n".join(yaml_lines) + "\n", encoding="utf-8")
    print(f"Blind-labeling template written to: {tpl_path}")


if __name__ == "__main__":
    main()
