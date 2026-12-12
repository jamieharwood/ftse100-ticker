"""Recompute post-close signals and mark the paper portfolio to market.

Designed to run after the London close (16:30 UK) and after ticker.py has
stored that session's bars:

    .venv/bin/python signals.py
    .venv/bin/python signals.py --strategy ml --top-k 10
    .venv/bin/python signals.py --reset 10000 --strategy momentum --apply

The default refresh writes signals and a mark-to-market snapshot. Pass --apply
to execute the BUY and EXIT signals in the paper portfolio (stamp duty and
IBKR commission included). A weekday cron entry, 15 minutes after the price
load, in Europe/London:

    45 17 * * 1-5 cd /path/to/ftse100-ticker && .venv/bin/python signals.py --apply >> ticker.log 2>&1
"""
import argparse
import logging

from pymongo import MongoClient

import paper
from ticker import DB_NAME, MONGO_URI

log = logging.getLogger("signals")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Post-close FTSE 100 signals and paper portfolio")
    parser.add_argument("--strategy", default="momentum",
                        choices=["momentum", "rsi_pullback", "atr_trend", "dip", "ml"])
    parser.add_argument("--apply", action="store_true",
                        help="execute BUY and EXIT signals in the paper portfolio")
    parser.add_argument("--reset", type=float, metavar="CAPITAL",
                        help="reset the paper portfolio to this starting capital in pounds first")
    parser.add_argument("--top-k", type=int, default=None, help="names to hold (momentum and ML)")
    parser.add_argument("--horizon", type=int, default=None, help="ML forward horizon in trading days")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    params = {}
    if args.top_k:
        params["top_k"] = args.top_k
        params["max_positions"] = args.top_k
    if args.horizon:
        params["horizon"] = args.horizon

    db = MongoClient(MONGO_URI)[DB_NAME]
    if args.reset is not None:
        paper.reset(db, args.reset, strategy=args.strategy)
        log.info("Paper portfolio reset to £%.2f", args.reset)
    view = paper.refresh(db, args.strategy, params or None, apply=args.apply)
    signals = (view.get("signals") or {}).get("signals") or []
    counts = {name: sum(1 for row in signals if row["signal"] == name) for name in ("BUY", "HOLD", "EXIT")}
    log.info(
        "%s as of %s: %d BUY, %d HOLD, %d EXIT; equity %s",
        args.strategy,
        (view.get("signals") or {}).get("as_of"),
        counts["BUY"], counts["HOLD"], counts["EXIT"],
        view.get("equity"),
    )
    return view


if __name__ == "__main__":
    main()
