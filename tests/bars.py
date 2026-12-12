"""Synthetic weekday OHLCV bars. Prices are pence, like the prices collection."""
import random
from datetime import date, timedelta


def times(n, start=date(2019, 1, 2)):
    day = start
    out = []
    while len(out) < n:
        if day.weekday() < 5:
            out.append(day.isoformat())
        day += timedelta(days=1)
    return out


def series(closes, start=date(2019, 1, 2), volume=1_000_000):
    stamps = times(len(closes), start)
    bars = []
    previous = closes[0]
    for stamp, close in zip(stamps, closes):
        open_ = previous
        bars.append({
            "time": stamp,
            "open": round(open_, 2),
            "high": round(max(open_, close) * 1.002, 2),
            "low": round(min(open_, close) * 0.998, 2),
            "close": round(close, 2),
            "volume": volume,
        })
        previous = close
    return bars


def walk(n, start, drift, vol=0.0, seed=1):
    rng = random.Random(seed)
    price = float(start)
    closes = []
    for _ in range(n):
        shock = rng.gauss(0, vol) if vol else 0.0
        price = max(1.0, price * (1 + drift + shock))
        closes.append(round(price, 2))
    return closes


def market(specs, start=date(2019, 1, 2)):
    return {symbol: series(closes, start) for symbol, closes in specs.items()}
