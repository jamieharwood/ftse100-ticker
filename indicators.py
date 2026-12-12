"""Backward-looking indicators on daily bars.

Every value at index i uses only bars[0:i+1]. Prices are in the same units as
the input (pence, as stored by ticker.py).
"""
import math


def sma(values, n):
    out = [None] * len(values)
    if n <= 0:
        return out
    total = 0.0
    for i, value in enumerate(values):
        total += value
        if i >= n:
            total -= values[i - n]
        if i >= n - 1:
            out[i] = total / n
    return out


def returns(closes, n):
    """close[i] / close[i-n] - 1. None until n bars of history exist."""
    out = [None] * len(closes)
    for i in range(n, len(closes)):
        base = closes[i - n]
        if base:
            out[i] = closes[i] / base - 1
    return out


def daily_returns(closes):
    out = [None]
    for i in range(1, len(closes)):
        base = closes[i - 1]
        out.append(closes[i] / base - 1 if base else None)
    return out


def realized_vol(closes, n):
    """Sample standard deviation of the last n daily simple returns."""
    out = [None] * len(closes)
    rets = daily_returns(closes)
    for i in range(n, len(closes)):
        window = rets[i - n + 1:i + 1]
        if any(value is None for value in window):
            continue
        mean = sum(window) / len(window)
        var = sum((value - mean) ** 2 for value in window) / (len(window) - 1)
        out[i] = math.sqrt(var)
    return out


def rsi(closes, n=14):
    """Wilder's RSI. None until n changes have been seen."""
    out = [None] * len(closes)
    if n <= 0 or len(closes) <= n:
        return out
    gain = 0.0
    loss = 0.0
    for i in range(1, n + 1):
        change = closes[i] - closes[i - 1]
        gain += max(change, 0.0)
        loss += max(-change, 0.0)
    avg_gain = gain / n
    avg_loss = loss / n

    def value(avg_g, avg_l):
        if avg_l == 0:
            return 100.0
        rs = avg_g / avg_l
        return 100.0 - 100.0 / (1.0 + rs)

    out[n] = value(avg_gain, avg_loss)
    for i in range(n + 1, len(closes)):
        change = closes[i] - closes[i - 1]
        avg_gain = (avg_gain * (n - 1) + max(change, 0.0)) / n
        avg_loss = (avg_loss * (n - 1) + max(-change, 0.0)) / n
        out[i] = value(avg_gain, avg_loss)
    return out


def bollinger(closes, n=20, k=2.0):
    """Population-std Bollinger bands. Returns (mid, lower, upper)."""
    mid = [None] * len(closes)
    lower = [None] * len(closes)
    upper = [None] * len(closes)
    for i in range(n - 1, len(closes)):
        window = closes[i + 1 - n:i + 1]
        mean = sum(window) / n
        var = sum((value - mean) ** 2 for value in window) / n
        sd = math.sqrt(var)
        mid[i] = mean
        lower[i] = mean - k * sd
        upper[i] = mean + k * sd
    return mid, lower, upper


def true_ranges(bars):
    out = []
    prev_close = None
    for bar in bars:
        high = bar.get("high", bar["close"])
        low = bar.get("low", bar["close"])
        if prev_close is None:
            out.append(high - low)
        else:
            out.append(max(high - low, abs(high - prev_close), abs(low - prev_close)))
        prev_close = bar["close"]
    return out


def atr(bars, n=14):
    """Wilder's average true range, in the same units as the bar prices."""
    ranges = true_ranges(bars)
    out = [None] * len(ranges)
    if n <= 0 or len(ranges) < n:
        return out
    value = sum(ranges[:n]) / n
    out[n - 1] = value
    for i in range(n, len(ranges)):
        value = (value * (n - 1) + ranges[i]) / n
        out[i] = value
    return out


def volume_ratio_zscore(volumes, n=20):
    """Today's volume versus the n-day window that includes today."""
    ratio = [None] * len(volumes)
    zscore = [None] * len(volumes)
    for i in range(n - 1, len(volumes)):
        window = volumes[i + 1 - n:i + 1]
        mean = sum(window) / n
        var = sum((value - mean) ** 2 for value in window) / n
        sd = math.sqrt(var)
        ratio[i] = volumes[i] / mean if mean else 0.0
        zscore[i] = 0.0 if sd == 0 else (volumes[i] - mean) / sd
    return ratio, zscore


def ret_at(closes, i, n):
    if i < n or n <= 0:
        return None
    base = closes[i - n]
    if not base:
        return None
    return closes[i] / base - 1
