"""CLI: Sync all configured US equities + benchmarks (1W/1D/1H Parquet + PG16 TBL-06/TBL-07)."""

from __future__ import annotations

import argparse
import asyncio
import sys
import warnings
from pathlib import Path

warnings.filterwarnings("ignore", message=".*inplace keyword.*", category=Warning)

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.core.config import load_app_config
from src.market.models import TimeframeV22
from src.market.parquet_store import ParquetCandleStore
from src.market.router import MarketDataRouter
from src.storage.database import DatabaseManager


async def run_sync(
    timeframes: list[TimeframeV22],
    sync_earnings: bool = True,
    cross_check_benchmarks: bool = True,
    force_full: bool = False,
    symbols_filter: set[str] | None = None,
) -> None:
    cfg = load_app_config()
    db = DatabaseManager(
        database_url=cfg.env.database_url,
        pool_size=cfg.env.db_pool_size,
        max_overflow=cfg.env.db_max_overflow,
    )
    store = ParquetCandleStore(cfg.env.data_dir)
    router = MarketDataRouter(config=cfg, store=store, session_factory=db.session_factory)

    try:
        # Step 1: Benchmarks strictly first (SPY, QQQ, ^VIX)
        ordered_symbols: list[tuple[str, bool]] = []
        seen: set[str] = set()
        for b in cfg.watchlist.benchmarks:
            if symbols_filter and b not in symbols_filter:
                continue
            ordered_symbols.append((b, True))
            seen.add(b)
        for item in cfg.watchlist.watchlist:
            if not item.enabled or item.symbol in seen:
                continue
            if symbols_filter and item.symbol not in symbols_filter:
                continue
            ordered_symbols.append((item.symbol, item.is_etf))
            seen.add(item.symbol)

        print(f"=== Syncing {len(ordered_symbols)} US symbols across {timeframes} ===")
        print(f"Providers active: {[p.name for p in router.providers]} | Store: {store.candles_root}")

        for sym, is_etf in ordered_symbols:
            parts = []
            for tf in timeframes:
                do_cc = cross_check_benchmarks and tf == "1D" and sym in ("SPY", "QQQ")
                res = await router.sync_symbol_timeframe(
                    symbol=sym,
                    timeframe=tf,
                    force_full_backfill=force_full,
                    run_cross_check=do_cc,
                    emit_event=False,
                )
                cc_note = ""
                if res.cross_check is not None:
                    cc_note = (
                        f" [CC:{'OK' if res.cross_check.passed else 'FAIL'} "
                        f"c={res.cross_check.close_diff_pct*100:.2f}%/hl={res.cross_check.hl_diff_pct*100:.2f}%]"
                    )
                parts.append(
                    f"{tf}={res.bars_total}({res.provider_used},{res.data_health}{cc_note})"
                )

            earn_note = ""
            if sync_earnings and not is_etf and not sym.startswith("^"):
                days = await router.sync_earnings_for_symbol(sym, is_etf=is_etf)
                earn_note = f" | days_to_earnings={days}"
            print(f"  {sym:<6} -> " + " | ".join(parts) + earn_note)
    finally:
        await router.close()
        await db.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description="Sync US Equity 1W/1D/1H OHLCV Parquet & Earnings")
    parser.add_argument("--timeframes", nargs="+", default=["1W", "1D", "1H"], choices=["1W", "1D", "1H"])
    parser.add_argument("--symbols", nargs="*", default=None, help="Optional subset of symbols")
    parser.add_argument("--no-earnings", action="store_true")
    parser.add_argument("--no-cross-check", action="store_true")
    parser.add_argument("--force-full", action="store_true", help="Force full 5y/1y historical SIP backfill")
    args = parser.parse_args()

    sym_set = {s.upper() for s in args.symbols} if args.symbols else None
    asyncio.run(
        run_sync(
            timeframes=args.timeframes,
            sync_earnings=not args.no_earnings,
            cross_check_benchmarks=not args.no_cross_check,
            force_full=args.force_full,
            symbols_filter=sym_set,
        )
    )


if __name__ == "__main__":
    main()
