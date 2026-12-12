"""Performance statistics for a daily equity curve.

Money is pounds. `max_drawdown_pct` is the worst peak-to-trough decline as a
positive percentage (12.5 means the equity fell 12.5% from a peak). Sharpe is
the mean daily simple return divided by its sample standard deviation, times
sqrt(252), with a zero risk-free rate. CAGR uses the calendar span between the
first and last curve dates and a 365.25-day year.
"""
import math
from datetime import datetime


def _stdev(values):
    n = len(values)
    if n < 2:
        return 0.0
    mean = sum(values) / n
    var = sum((value - mean) ** 2 for value in values) / (n - 1)
    return math.sqrt(var)


def _parse(day):
    return datetime.strptime(day, "%Y-%m-%d")


def cagr(start_value, end_value, start_day, end_day):
    if start_value <= 0 or end_value <= 0:
        return 0.0
    days = (_parse(end_day) - _parse(start_day)).days
    if days <= 0:
        return end_value / start_value - 1
    years = days / 365.25
    return (end_value / start_value) ** (1 / years) - 1


def max_drawdown(start_value, equity):
    peak = start_value
    worst = 0.0
    for point in equity:
        value = point["equity"]
        if value > peak:
            peak = value
        if peak > 0:
            worst = max(worst, (peak - value) / peak)
    return worst


def sharpe(start_value, equity):
    previous = start_value
    returns = []
    for point in equity:
        value = point["equity"]
        if previous > 0:
            returns.append(value / previous - 1)
        previous = value
    deviation = _stdev(returns)
    if deviation == 0:
        return 0.0
    return (sum(returns) / len(returns)) / deviation * math.sqrt(252)


def summarize(equity, trades, start_balance):
    """Curve metrics plus fee, win-rate and trade-count figures."""
    start = round(float(start_balance), 2)
    if not equity or start <= 0:
        end = start
        curve_return = 0.0
        growth = 0.0
        ratio = 0.0
        drawdown = 0.0
    else:
        end = round(equity[-1]["equity"], 2)
        curve_return = end / start - 1
        growth = cagr(start, end, equity[0]["time"], equity[-1]["time"])
        ratio = sharpe(start, equity)
        drawdown = max_drawdown(start, equity)
    sells = [trade for trade in trades if trade["side"] == "sell"]
    wins = sum(1 for trade in sells if (trade.get("pnl") or 0) > 0)
    losses = len(sells) - wins
    commission = round(sum(trade.get("commission") or 0 for trade in trades), 2)
    stamp = round(sum(trade.get("stamp_duty") or 0 for trade in trades), 2)
    return {
        "start_balance": start,
        "final_value": end,
        "profit": round(end - start, 2),
        "return_pct": round(curve_return * 100, 2),
        "cagr_pct": round(growth * 100, 2),
        "sharpe": round(ratio, 4),
        "max_drawdown_pct": round(drawdown * 100, 2),
        "win_rate_pct": round(100 * wins / len(sells), 2) if sells else 0.0,
        "wins": wins,
        "losses": losses,
        "trade_count": len(trades),
        "round_trips": len(sells),
        "commission": commission,
        "stamp_duty": stamp,
        "fees": round(commission + stamp, 2),
    }


class ResearchError(ValueError):
    """A caller-facing problem with strategy inputs or window sizes."""
