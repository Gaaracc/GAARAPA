"""Fetch long-span real market candles via CCXT pagination and persist to Parquet."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.market_data import fetch_ccxt_paginated_ohlcv, save_candles_parquet


def main() -> int:
    load_dotenv(PROJECT_ROOT / ".env")
    parser = argparse.ArgumentParser(description="Backfill long-span OHLCV history into local Parquet.")
    parser.add_argument("--symbol", default="BTC/USDT")
    parser.add_argument("--exchange", default="binance")
    parser.add_argument("--bars-1d", type=int, default=800)
    parser.add_argument("--bars-4h", type=int, default=1500)
    parser.add_argument("--bars-15m", type=int, default=3000)
    args = parser.parse_args()

    proxy = os.getenv("HTTP_PROXY") or None
    out_dir = PROJECT_ROOT / "data" / "candles" / args.symbol.replace("/", "_")

    for tf, bars in [("1d", args.bars_1d), ("4h", args.bars_4h), ("15m", args.bars_15m)]:
        print(f"Fetching {args.symbol} {tf} ({bars} closed bars) from {args.exchange}...")
        df = fetch_ccxt_paginated_ohlcv(
            symbol=args.symbol,
            timeframe=tf,
            total_bars=bars,
            exchange_id=args.exchange,
            proxy=proxy,
        )
        out_path = out_dir / f"{tf}.parquet"
        save_candles_parquet(df, out_path)
        print(f"  Saved {len(df)} bars [{df.index[0]} .. {df.index[-1]}] -> {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
