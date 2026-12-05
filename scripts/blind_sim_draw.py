"""Phase 1 (STRICT ZERO LOOK-AHEAD): Randomly draw 5 Stage-1 + Stage-2 US equity setups.

Anti-cheating guarantees:
1. Uses OS cryptographic entropy (`secrets.randbelow`) to pick random (symbol, 1H cutoff) points
   between 2026-02-01 and 2026-10-15 (leaving >= 15 trading days ahead for honest settlement).
2. Strictly slices 1W / 1D / 1H at `bar_close_utc <= cutoff_utc` BEFORE any calculation or plotting.
3. NEVER accesses, logs, or saves a single bar after `cutoff_utc`.
4. Logs total random attempts vs filtered/skipped counts for full transparency.
"""

from __future__ import annotations

import asyncio
import json
import secrets
import sys
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.bpa_engine import analyze_bpa_structure
from src.chart_renderer import render_four_scale_charts
from src.core.config import load_app_config
from src.knowledge import ContextFingerprint, KnowledgeRouter
from src.market.parquet_store import ParquetCandleStore
from src.scanner import build_benchmark_context, evaluate_stage1, evaluate_stage2_drilldown

OUT_DIR = ROOT / "outputs" / "blind_live_sim"


def _slice_upto(df: pd.DataFrame, cutoff_utc: pd.Timestamp) -> pd.DataFrame:
    ts = pd.to_datetime(df["bar_close_utc"], utc=True)
    return df.loc[ts <= cutoff_utc].copy().reset_index(drop=True)


async def main() -> None:
    cfg = load_app_config()
    store = ParquetCandleStore(cfg.env.data_dir)
    router = KnowledgeRouter(ROOT)
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    # Load symbols with full 1H history (>= 300 1H bars)
    eligible_items = []
    cache_1w: dict[str, pd.DataFrame] = {}
    cache_1d: dict[str, pd.DataFrame] = {}
    cache_1h: dict[str, pd.DataFrame] = {}

    for b in ("SPY", "QQQ", "^VIX"):
        cache_1w[b] = store.load(b, "1W")
        cache_1d[b] = store.load(b, "1D")

    for item in cfg.watchlist.watchlist:
        sym = item.symbol
        df_1w = store.load(sym, "1W")
        df_1d = store.load(sym, "1D")
        df_1h = store.load(sym, "1H")
        if len(df_1d) >= 100 and len(df_1h) >= 300:
            eligible_items.append(item)
            cache_1w[sym] = df_1w
            cache_1d[sym] = df_1d
            cache_1h[sym] = df_1h

    target_count = 5
    drawn: list[dict] = []
    used_symbols: set[str] = set()
    attempts = 0
    stats = {"IDLE": 0, "BLOCKED_TRAP": 0, "S2_NO_TRIGGER": 0, "SELECTED": 0}

    min_dt = pd.Timestamp("2026-02-01T00:00:00Z")
    max_dt = pd.Timestamp("2026-10-15T21:00:00Z")

    while len(drawn) < target_count and attempts < 400:
        attempts += 1
        item = eligible_items[secrets.randbelow(len(eligible_items))]
        sym = item.symbol
        if sym in used_symbols:
            continue

        df_1h_full = cache_1h[sym]
        ts_1h = pd.to_datetime(df_1h_full["bar_close_utc"], utc=True)
        valid_idxs = df_1h_full.index[(ts_1h >= min_dt) & (ts_1h <= max_dt)].tolist()
        if len(valid_idxs) < 20:
            continue

        pick_idx = valid_idxs[secrets.randbelow(len(valid_idxs))]
        cutoff = pd.Timestamp(ts_1h.iloc[pick_idx])

        # STRICT ZERO LOOK-AHEAD CUTOFF
        df_1w = _slice_upto(cache_1w[sym], cutoff)
        df_1d = _slice_upto(cache_1d[sym], cutoff)
        df_1h = _slice_upto(df_1h_full, cutoff)
        if len(df_1d) < 70 or len(df_1h) < 100:
            continue

        bctx = build_benchmark_context(
            _slice_upto(cache_1w["SPY"], cutoff),
            _slice_upto(cache_1d["SPY"], cutoff),
            _slice_upto(cache_1w["QQQ"], cutoff),
            _slice_upto(cache_1d["QQQ"], cutoff),
            _slice_upto(cache_1d["^VIX"], cutoff),
        )

        s1 = evaluate_stage1(sym, df_1w, df_1d, bctx, days_to_earnings=None, is_etf=item.is_etf)
        if s1.stage1_status != "CANDIDATE_ACTIVE":
            stats[s1.stage1_status] = stats.get(s1.stage1_status, 0) + 1
            continue

        slot_id = f"BLIND-{len(drawn) + 1:02d}"
        s2 = await evaluate_stage2_drilldown(
            symbol=sym,
            df_1w=df_1w,
            df_1d=df_1d,
            df_1h=df_1h,
            stage1_res=s1,
            output_dir=OUT_DIR / slot_id,
            trigger_source="SCHEDULE_1H",
        )
        if not s2.triggered or s2.snapshot_1h is None:
            stats["S2_NO_TRIGGER"] += 1
            continue

        # Also route F04 Al Brooks knowledge bundle (0-Token, strictly pre-cutoff)
        bundle = router.route(
            ContextFingerprint(
                operating_mode="STAGE2_1H_DRILLDOWN",
                market_cycle=s2.snapshot_1h.ltf_market_cycle,
                htf_market_cycle=s1.snapshot_1d.ltf_market_cycle,
                candidate_patterns=[c.pattern_type for c in s2.snapshot_1h.candidate_patterns],
                active_flags=s2.snapshot_1h.active_flags,
            )
        )

        used_symbols.add(sym)
        stats["SELECTED"] += 1
        drawn.append(
            {
                "slot_id": slot_id,
                "symbol": sym,
                "is_etf": item.is_etf,
                "cutoff_utc": cutoff.isoformat(),
                "stage1_reason": s1.reason,
                "stage2_reason": s2.reason,
                "snapshot_1d": s1.snapshot_1d.model_dump(mode="json"),
                "snapshot_1h": s2.snapshot_1h.model_dump(mode="json"),
                "compact_1h": s2.snapshot_1h.to_compact_prompt_dict(),
                "compact_1d": s1.snapshot_1d.to_compact_prompt_dict(),
                "routed_cards": [
                    {
                        "card_id": c.card_id,
                        "role": c.role,
                        "title": c.title,
                        "source_pages": c.source_pages,
                        "is_protected_trap": c.is_protected_trap,
                    }
                    for c in bundle.selected_cards
                ],
                "visual_cases": [
                    {"case_id": v.case_id, "polarity": v.polarity, "source_card_id": v.source_card_id}
                    for v in bundle.visual_cases
                ],
                "chart_paths": s2.chart_paths,
            }
        )

    manifest = {
        "drawn_at_utc": datetime.now(timezone.utc).isoformat(),
        "total_random_attempts": attempts,
        "filter_stats": stats,
        "setups": drawn,
    }
    manifest_path = OUT_DIR / "blind_draw_manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"=== BLIND RANDOM DRAW COMPLETE (attempts={attempts}, stats={stats}) ===")
    for d in drawn:
        s1h = d["compact_1h"]
        s1d = d["compact_1d"]
        b0 = s1h["recent_bars"][-1]
        print(
            f"\n[{d['slot_id']}] {d['symbol']} @ {d['cutoff_utc']} (price={s1h['current_price']}, ATR_1H={s1h['atr_20_ltf']})"
        )
        print(
            f"  1W={s1d['htf_market_cycle']} | 1D={s1d['ltf_market_cycle']} ({s1d['always_in']}) "
            f"| 1H={s1h['ltf_market_cycle']} ({s1h['always_in']}) | Count={s1h['latest_bar_count']}"
        )
        print(
            f"  1D Zones={s1h['htf_anchors']['candidate_zone_types']} | "
            f"Allowed={s1h['htf_anchors']['allowed_directions']} | Forbidden={s1h['htf_anchors']['forbidden_directions']}"
        )
        print(f"  1H Flags={s1h['active_flags']} | Cands={[c['type'] for c in s1h['candidate_patterns']]}")
        print(f"  1H B0: o={b0['o']} h={b0['h']} l={b0['l']} c={b0['c']} body={b0['body_pct']} close_pos={b0['close_pos']} tags={b0['tags']}")
        print(f"  Routed Cards={[(c['card_id'], c['role'], c['source_pages']) for c in d['routed_cards']]}")
        print(f"  Charts: 1D_ctx={d['chart_paths']['1d_ctx']} | 1H_drill={d['chart_paths']['1h_drill']}")


if __name__ == "__main__":
    asyncio.run(main())
