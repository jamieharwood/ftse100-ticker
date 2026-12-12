"""Lower-turnover FTSE strategies and the shared portfolio book.

Fills happen at the same day's close, matching simulator.py. A decision on a
bar uses only that bar and earlier ones. Money is pounds; bar prices are pence.

Cross-sectional momentum rebalances about once a month into the top-K names and
steps to cash when an equal-weight price index is below its trend average.
RSI/Bollinger and the ATR follower only open a limited number of slots, so a
signal does not resize every other holding and pay stamp duty to do it.
"""
import simulator
from indicators import atr, bollinger, ret_at, rsi, sma
from metrics import ResearchError, summarize

STRATEGY_NAMES = ("dip", "momentum", "rsi_pullback", "atr_trend")

DEFAULTS = {
    "momentum": {
        "top_k": 10,
        "rebalance_days": 21,
        "sma_trend": 200,
        "mom_short": 126,
        "mom_long": 252,
        "mom_skip": 21,
        "plan": "fixed",
        "stamp_duty": True,
    },
    "rsi_pullback": {
        "max_positions": 10,
        "sma_trend": 200,
        "rsi_n": 14,
        "rsi_buy": 30.0,
        "rsi_exit": 55.0,
        "bb_n": 20,
        "bb_k": 2.0,
        "min_hold": 10,
        "cooldown": 15,
        "plan": "fixed",
        "stamp_duty": True,
    },
    "atr_trend": {
        "max_positions": 10,
        "sma_trend": 200,
        "entry_days": 20,
        "atr_n": 14,
        "atr_mult": 3.0,
        "cooldown": 10,
        "plan": "fixed",
        "stamp_duty": True,
    },
    "dip": {
        **simulator.DEFAULT_PARAMS,
    },
}


def resolve(name, params=None):
    if name not in DEFAULTS:
        raise ResearchError(f"Unknown strategy {name}")
    merged = {**DEFAULTS[name], **(params or {})}
    if merged.get("plan") not in simulator.COMMISSION_PLANS:
        raise ResearchError("plan must be one of " + ", ".join(simulator.COMMISSION_PLANS))
    merged["stamp_duty"] = bool(merged.get("stamp_duty", True))
    return merged


class Book:
    """Cash, positions and fills. Costs come from simulator.buy_costs."""

    def __init__(self, cash, plan="fixed", stamp_duty=True):
        self.cash = round(float(cash), 2)
        self.plan = plan
        self.stamp_duty = stamp_duty
        self.positions = {}
        self.trades = []
        self.equity = []

    def buy(self, symbol, shares, price_pence, time, reason):
        if shares <= 0:
            return False
        price = price_pence / 100
        value, fee, duty = simulator.buy_costs(shares, price, self.plan, self.stamp_duty)
        cost = round(value + fee + duty, 2)
        if cost > self.cash + 1e-9:
            return False
        self.cash = round(self.cash - cost, 2)
        pos = self.positions.get(symbol)
        if pos:
            total = pos["shares"] + shares
            pos["price"] = (pos["price"] * pos["shares"] + price * shares) / total
            pos["shares"] = total
            pos["cost"] = round(pos["cost"] + cost, 2)
        else:
            self.positions[symbol] = {"shares": shares, "price": price, "cost": cost, "stop": None, "entry": time}
        self.trades.append({
            "time": time, "symbol": symbol, "side": "buy", "reason": reason,
            "shares": shares, "price": price_pence, "value": value,
            "commission": fee, "stamp_duty": duty, "pnl": None, "cash": self.cash,
        })
        return True

    def sell(self, symbol, shares, price_pence, time, reason):
        pos = self.positions.get(symbol)
        if not pos or shares <= 0 or shares > pos["shares"]:
            return False
        price = price_pence / 100
        proceeds, fee = simulator.sale_proceeds(shares, price, self.plan)
        if shares == pos["shares"]:
            cost_out = pos["cost"]
        else:
            cost_out = round(pos["cost"] * shares / pos["shares"], 2)
        pnl = round(proceeds - cost_out, 2)
        self.cash = round(self.cash + proceeds, 2)
        pos["shares"] -= shares
        pos["cost"] = round(pos["cost"] - cost_out, 2)
        if pos["shares"] == 0:
            del self.positions[symbol]
        self.trades.append({
            "time": time, "symbol": symbol, "side": "sell", "reason": reason,
            "shares": shares, "price": price_pence, "value": round(proceeds + fee, 2),
            "commission": fee, "stamp_duty": 0.0, "pnl": pnl, "cash": self.cash,
        })
        return True

    def sell_all(self, symbol, price_pence, time, reason):
        pos = self.positions.get(symbol)
        if not pos:
            return False
        return self.sell(symbol, pos["shares"], price_pence, time, reason)

    def gross(self, prices):
        total = self.cash
        for symbol, pos in self.positions.items():
            px = prices.get(symbol)
            if px:
                total += pos["shares"] * px / 100
        return total

    def mark(self, time, prices):
        total = self.cash
        for symbol, pos in self.positions.items():
            px = prices.get(symbol)
            if not px:
                continue
            proceeds, _ = simulator.sale_proceeds(pos["shares"], px / 100, self.plan)
            total += proceeds
        self.equity.append({"time": time, "equity": round(total, 2)})


def rebalance_to(book, time, weights, prices, reason):
    """Sell names that left the book, then fit the rest to target weights.

    `weights` is symbol -> fraction of gross equity. A sum above 1 is scaled
    down. Names with no price that day are left alone.
    """
    if weights is None:
        book.mark(time, prices)
        return
    total_w = sum(max(0.0, w) for w in weights.values())
    if total_w > 1:
        weights = {symbol: weight / total_w for symbol, weight in weights.items() if weight > 0}
    else:
        weights = {symbol: weight for symbol, weight in weights.items() if weight > 0}
    for symbol in list(book.positions):
        if symbol not in weights and prices.get(symbol):
            book.sell_all(symbol, prices[symbol], time, reason)
    equity = book.gross(prices)
    for symbol, weight in weights.items():
        px = prices.get(symbol)
        pos = book.positions.get(symbol)
        if not px or not pos:
            continue
        desired = equity * weight
        held = pos["shares"] * px / 100
        if held > desired + px / 100:
            extra = int((held - desired) / (px / 100))
            extra = min(pos["shares"], extra)
            if extra:
                book.sell(symbol, extra, px, time, reason)
    for symbol, weight in sorted(weights.items(), key=lambda item: -item[1]):
        px = prices.get(symbol)
        if not px:
            continue
        desired = equity * weight
        held = book.positions.get(symbol, {}).get("shares", 0) * px / 100
        if held >= desired - 0.01:
            continue
        budget = min(book.cash, max(0.0, desired - held))
        shares = simulator.affordable_shares(budget, px / 100, book.plan, book.stamp_duty)
        if shares:
            book.buy(symbol, shares, px, time, reason)
    book.mark(time, prices)


def buy_slot(book, symbol, price_pence, time, slot_value, reason, stop=None):
    budget = min(book.cash, max(0.0, slot_value))
    shares = simulator.affordable_shares(budget, price_pence / 100, book.plan, book.stamp_duty)
    if not shares:
        return False
    if not book.buy(symbol, shares, price_pence, time, reason):
        return False
    book.positions[symbol]["stop"] = stop
    return True


def _sorted(bars):
    return sorted(bars, key=lambda bar: bar["time"])


def prepare(bars, params):
    bars = _sorted(bars)
    closes = [bar["close"] for bar in bars]
    volumes = [bar.get("volume") or 0 for bar in bars]
    trend_n = int(params.get("sma_trend", 200))
    rsi_n = int(params.get("rsi_n", 14))
    bb_n = int(params.get("bb_n", 20))
    bb_k = float(params.get("bb_k", 2.0))
    atr_n = int(params.get("atr_n", 14))
    mid, lower, upper = bollinger(closes, bb_n, bb_k)
    base = closes[0] if closes and closes[0] else 1.0
    return {
        "bars": bars,
        "closes": closes,
        "volumes": volumes,
        "base": base,
        "by_time": {bar["time"]: i for i, bar in enumerate(bars)},
        "sma_trend": sma(closes, trend_n),
        "sma50": sma(closes, 50),
        "sma200": sma(closes, 200),
        "rsi": rsi(closes, rsi_n),
        "bb_mid": mid,
        "bb_low": lower,
        "bb_up": upper,
        "atr": atr(bars, atr_n),
    }


def prepare_all(bars_by_symbol, params):
    return {symbol: prepare(bars, params) for symbol, bars in bars_by_symbol.items() if bars}


def calendar(prepared):
    return sorted({bar["time"] for series in prepared.values() for bar in series["bars"]})


def prices_on(prepared, day):
    prices = {}
    for symbol, series in prepared.items():
        index = series["by_time"].get(day)
        if index is not None:
            prices[symbol] = series["closes"][index]
    return prices


def equal_weight_level(prepared, dates):
    """Mean of each name's price rebased to its first close, so price level doesn't dominate."""
    levels = []
    for day in dates:
        values = []
        for series in prepared.values():
            index = series["by_time"].get(day)
            if index is None or not series["base"]:
                continue
            values.append(series["closes"][index] / series["base"])
        levels.append(sum(values) / len(values) if values else None)
    return levels


def _window(bars, trade_start):
    bars = _sorted(bars)
    if trade_start:
        return [bar for bar in bars if bar["time"] >= trade_start]
    return bars


def buy_and_hold_curve(bars, balance, plan, stamp_duty):
    if not bars:
        return []
    first = bars[0]["close"] / 100
    shares = simulator.affordable_shares(balance, first, plan, stamp_duty)
    if not shares:
        return [{"time": bar["time"], "equity": round(balance, 2)} for bar in bars]
    value, fee, duty = simulator.buy_costs(shares, first, plan, stamp_duty)
    cash = round(balance - value - fee - duty, 2)
    curve = []
    for bar in bars:
        proceeds, _ = simulator.sale_proceeds(shares, bar["close"] / 100, plan)
        curve.append({"time": bar["time"], "equity": round(cash + proceeds, 2)})
    return curve


def merge_curves(curves, start_balance):
    dates = sorted({point["time"] for curve in curves for point in curve})
    if not dates:
        return []
    index = [0] * len(curves)
    last = [None] * len(curves)
    each = start_balance / len(curves) if curves else start_balance
    merged = []
    for day in dates:
        total = 0.0
        for i, curve in enumerate(curves):
            while index[i] < len(curve) and curve[index[i]]["time"] <= day:
                last[i] = curve[index[i]]["equity"]
                index[i] += 1
            total += each if last[i] is None else last[i]
        merged.append({"time": day, "equity": round(total, 2)})
    return merged


def benchmark(bars_by_symbol, balance, params, trade_start=None):
    symbols = [symbol for symbol, bars in bars_by_symbol.items() if _window(bars, trade_start)]
    if not symbols:
        return None
    each = balance / len(symbols)
    plan, stamp = params["plan"], params["stamp_duty"]
    curves = [buy_and_hold_curve(_window(bars_by_symbol[symbol], trade_start), each, plan, stamp) for symbol in symbols]
    equity = merge_curves(curves, balance)
    summary = summarize(equity, [], balance)
    per = {}
    for symbol in symbols:
        curve = buy_and_hold_curve(_window(bars_by_symbol[symbol], trade_start), each, plan, stamp)
        per[symbol] = summarize(curve, [], each)
    return {"portfolio": summary, "per_symbol": per, "equity": equity}


def _position_views(book, prices):
    views = []
    for symbol, pos in book.positions.items():
        px = prices.get(symbol)
        proceeds = None
        if px:
            proceeds, _ = simulator.sale_proceeds(pos["shares"], px / 100, book.plan)
        views.append({
            "symbol": symbol,
            "shares": pos["shares"],
            "buy_price": round(pos["price"] * 100, 2),
            "last_price": px,
            "unrealised_pnl": round(proceeds - pos["cost"], 2) if proceeds is not None else None,
            "stop": None if pos.get("stop") is None else round(pos["stop"], 2),
            "entry": pos.get("entry"),
        })
    return views


def _per_symbol(trades, positions, bars_by_symbol, balance, params, trade_start):
    bench = benchmark(bars_by_symbol, balance, params, trade_start)
    out = {}
    for symbol in bars_by_symbol:
        symbol_trades = [trade for trade in trades if trade.get("symbol") == symbol]
        pnl = sum(trade["pnl"] or 0 for trade in symbol_trades if trade["side"] == "sell")
        for pos in positions:
            if pos["symbol"] == symbol and pos["unrealised_pnl"] is not None:
                pnl += pos["unrealised_pnl"]
        bh = None
        if bench and symbol in bench["per_symbol"]:
            item = bench["per_symbol"][symbol]
            bh = {"final_value": item["final_value"], "return_pct": item["return_pct"],
                  "cagr_pct": item["cagr_pct"], "sharpe": item["sharpe"],
                  "max_drawdown_pct": item["max_drawdown_pct"]}
        out[symbol] = {
            "pnl": round(pnl, 2),
            "commission": round(sum(trade["commission"] for trade in symbol_trades), 2),
            "stamp_duty": round(sum(trade["stamp_duty"] for trade in symbol_trades), 2),
            "trade_count": len(symbol_trades),
            "buy_and_hold": bh,
        }
    return out, bench


def _finish(name, params, book, balance, bars_by_symbol, trade_start, last_prices):
    positions = _position_views(book, last_prices)
    summary = summarize(book.equity, book.trades, balance)
    per, bench = _per_symbol(book.trades, positions, bars_by_symbol, balance, params, trade_start)
    bh = None
    if bench:
        portfolio = bench["portfolio"]
        bh = {"final_value": portfolio["final_value"], "return_pct": portfolio["return_pct"],
              "cagr_pct": portfolio["cagr_pct"], "sharpe": portfolio["sharpe"],
              "max_drawdown_pct": portfolio["max_drawdown_pct"]}
    summary.update({
        "strategy": name,
        "params": params,
        "trades": book.trades,
        "equity": book.equity,
        "positions": positions,
        "per_symbol": per,
        "buy_and_hold": bh,
    })
    return summary


def momentum_score(series, index, params):
    closes = series["closes"]
    parts = []
    short = ret_at(closes, index, int(params["mom_short"]))
    if short is not None:
        parts.append(short)
    long_n = int(params["mom_long"])
    skip = int(params["mom_skip"])
    if index >= long_n and closes[index - long_n]:
        skipped = closes[index - skip] if index >= skip else None
        if skipped:
            parts.append(skipped / closes[index - long_n] - 1)
    if not parts:
        return None
    return sum(parts) / len(parts)


def _trend_flags(prepared, params):
    dates = calendar(prepared)
    levels = equal_weight_level(prepared, dates)
    # sma() doesn't accept None; the level series has a value whenever anyone traded
    filled = [level if level is not None else 0.0 for level in levels]
    average = sma(filled, int(params["sma_trend"]))
    return dates, levels, average


def run_momentum(bars_by_symbol, balance, params, trade_start=None):
    prepared = prepare_all(bars_by_symbol, params)
    if not prepared:
        return _finish("momentum", params, Book(balance, params["plan"], params["stamp_duty"]), balance, {}, trade_start, {})
    dates, levels, average = _trend_flags(prepared, params)
    book = Book(balance, params["plan"], params["stamp_duty"])
    last_rebalance = None
    rebalance_days = int(params["rebalance_days"])
    top_k = int(params["top_k"])
    for index, day in enumerate(dates):
        if trade_start and day < trade_start:
            continue
        prices = prices_on(prepared, day)
        filter_on = average[index] is not None and levels[index] is not None and levels[index] >= average[index]
        if not filter_on:
            rebalance_to(book, day, {}, prices, "trend")
            # Anchor the clock so a one-day flicker doesn't buy straight back
            last_rebalance = index
            continue
        due = last_rebalance is None or index - last_rebalance >= rebalance_days
        if not due:
            book.mark(day, prices)
            continue
        ranked = []
        for symbol, series in prepared.items():
            bar_index = series["by_time"].get(day)
            if bar_index is None:
                continue
            score = momentum_score(series, bar_index, params)
            if score is not None:
                ranked.append((score, symbol))
        ranked.sort(reverse=True)
        chosen = [symbol for _, symbol in ranked[:top_k]]
        weights = {symbol: 1 / len(chosen) for symbol in chosen} if chosen else {}
        rebalance_to(book, day, weights, prices, "rebalance")
        last_rebalance = index
    last_day = dates[-1] if dates else None
    return _finish("momentum", params, book, balance, bars_by_symbol, trade_start, prices_on(prepared, last_day) if last_day else {})


def rsi_enter(series, index, params):
    trend = series["sma_trend"][index]
    if trend is None:
        return False
    close = series["closes"][index]
    if close <= trend:
        return False
    value = series["rsi"][index]
    lower = series["bb_low"][index]
    oversold = value is not None and value <= float(params["rsi_buy"])
    below_band = lower is not None and close < lower
    return oversold or below_band


def rsi_exit(series, index, entry_index, params):
    close = series["closes"][index]
    trend = series["sma_trend"][index]
    if trend is not None and close < trend:
        return True
    held = params["min_hold"] if entry_index is None else index - entry_index
    if held < int(params["min_hold"]):
        return False
    value = series["rsi"][index]
    mid = series["bb_mid"][index]
    if value is not None and value >= float(params["rsi_exit"]):
        return True
    if mid is not None and close >= mid:
        return True
    return False


def run_rsi(bars_by_symbol, balance, params, trade_start=None):
    prepared = prepare_all(bars_by_symbol, params)
    book = Book(balance, params["plan"], params["stamp_duty"])
    dates = calendar(prepared)
    cooldown = {}
    entry_at = {}
    slots = int(params["max_positions"])
    for day in dates:
        if trade_start and day < trade_start:
            continue
        prices = prices_on(prepared, day)
        for symbol in list(book.positions):
            series = prepared.get(symbol)
            if not series:
                continue
            index = series["by_time"].get(day)
            if index is None or not prices.get(symbol):
                continue
            if rsi_exit(series, index, entry_at.get(symbol), params):
                book.sell_all(symbol, prices[symbol], day, "rsi_exit")
                cooldown[symbol] = index + int(params["cooldown"])
                entry_at.pop(symbol, None)
        free = slots - len(book.positions)
        if free > 0:
            candidates = []
            for symbol, series in prepared.items():
                if symbol in book.positions:
                    continue
                index = series["by_time"].get(day)
                if index is None or index < cooldown.get(symbol, -1):
                    continue
                if not rsi_enter(series, index, params):
                    continue
                score = series["rsi"][index] if series["rsi"][index] is not None else 0.0
                candidates.append((score, symbol, index))
            candidates.sort()
            equity = book.gross(prices)
            slot_value = equity / slots if slots else 0
            for _, symbol, index in candidates[:free]:
                if prices.get(symbol) and buy_slot(book, symbol, prices[symbol], day, slot_value, "rsi_entry"):
                    entry_at[symbol] = index
        book.mark(day, prices)
    last_day = dates[-1] if dates else None
    return _finish("rsi_pullback", params, book, balance, bars_by_symbol, trade_start, prices_on(prepared, last_day) if last_day else {})


def atr_breakout(series, index, params):
    entry_days = int(params["entry_days"])
    if index < entry_days or series["atr"][index] is None:
        return False
    trend = series["sma_trend"][index]
    close = series["closes"][index]
    if trend is None or close <= trend:
        return False
    prior = max(bar.get("high", bar["close"]) for bar in series["bars"][index - entry_days:index])
    return close > prior


def run_atr(bars_by_symbol, balance, params, trade_start=None):
    prepared = prepare_all(bars_by_symbol, params)
    book = Book(balance, params["plan"], params["stamp_duty"])
    dates = calendar(prepared)
    cooldown = {}
    slots = int(params["max_positions"])
    mult = float(params["atr_mult"])
    for day in dates:
        if trade_start and day < trade_start:
            continue
        prices = prices_on(prepared, day)
        for symbol in list(book.positions):
            series = prepared.get(symbol)
            if not series:
                continue
            index = series["by_time"].get(day)
            px = prices.get(symbol)
            if index is None or not px or series["atr"][index] is None:
                continue
            trail = px - mult * series["atr"][index]
            current = book.positions[symbol].get("stop")
            book.positions[symbol]["stop"] = trail if current is None else max(current, trail)
            if px < book.positions[symbol]["stop"]:
                book.sell_all(symbol, px, day, "atr_stop")
                cooldown[symbol] = index + int(params["cooldown"])
        free = slots - len(book.positions)
        if free > 0:
            candidates = []
            for symbol, series in prepared.items():
                if symbol in book.positions:
                    continue
                index = series["by_time"].get(day)
                if index is None or index < cooldown.get(symbol, -1):
                    continue
                if not atr_breakout(series, index, params):
                    continue
                prior = max(bar.get("high", bar["close"]) for bar in series["bars"][index - int(params["entry_days"]):index])
                strength = series["closes"][index] / prior - 1 if prior else 0
                candidates.append((strength, symbol, index))
            candidates.sort(reverse=True)
            equity = book.gross(prices)
            slot_value = equity / slots if slots else 0
            for _, symbol, index in candidates[:free]:
                px = prices.get(symbol)
                if not px:
                    continue
                width = series_atr(prepared[symbol], index)
                stop = None if width is None else px - mult * width
                buy_slot(book, symbol, px, day, slot_value, "atr_entry", stop)
        book.mark(day, prices)
    last_day = dates[-1] if dates else None
    return _finish("atr_trend", params, book, balance, bars_by_symbol, trade_start, prices_on(prepared, last_day) if last_day else {})


def series_atr(series, index):
    return series["atr"][index]


def run_dip(bars_by_symbol, balance, params, trade_start=None):
    symbols = list(bars_by_symbol)
    book_equity = []
    trades = []
    sleeves = {}
    if not symbols:
        empty = Book(balance, params["plan"], params["stamp_duty"])
        return _finish("dip", params, empty, balance, {}, trade_start, {})
    each = balance / len(symbols)
    sma_days = int(params["sma_days"])
    for symbol in symbols:
        bars = _sorted(bars_by_symbol[symbol])
        if trade_start:
            warmup = [bar for bar in bars if bar["time"] < trade_start][-sma_days:]
            live = [bar for bar in bars if bar["time"] >= trade_start]
        else:
            warmup, live = [], bars
        if not live:
            sleeves[symbol] = {"equity": [], "start_balance": each, "trades": []}
            continue
        result = simulator.simulate(live, each, params, warmup)
        result["trades"] = [{**trade, "symbol": symbol} for trade in result["trades"]]
        sleeves[symbol] = result
        trades.extend(result["trades"])
    curves = [sleeve.get("equity") or [] for sleeve in sleeves.values()]
    # Sleeves with no bars contribute their cash on the dates the others traded
    present = [curve for curve in curves if curve]
    if present:
        book_equity = merge_curves(curves, balance)
    summary = summarize(book_equity, trades, balance)
    last_prices = {}
    positions = []
    for symbol, sleeve in sleeves.items():
        op = sleeve.get("open_position") if isinstance(sleeve, dict) else None
        if op:
            last_prices[symbol] = op["last_price"]
            positions.append({
                "symbol": symbol,
                "shares": op["shares"],
                "buy_price": op["buy_price"],
                "last_price": op["last_price"],
                "unrealised_pnl": op["unrealised_pnl"],
                "stop": None,
                "entry": None,
            })
    per, bench = _per_symbol(trades, positions, bars_by_symbol, balance, params, trade_start)
    bh = None
    if bench:
        portfolio = bench["portfolio"]
        bh = {"final_value": portfolio["final_value"], "return_pct": portfolio["return_pct"],
              "cagr_pct": portfolio["cagr_pct"], "sharpe": portfolio["sharpe"],
              "max_drawdown_pct": portfolio["max_drawdown_pct"]}
    summary.update({
        "strategy": "dip",
        "params": params,
        "trades": trades,
        "equity": book_equity,
        "positions": positions,
        "per_symbol": per,
        "buy_and_hold": bh,
    })
    return summary


RUNNERS = {
    "dip": run_dip,
    "momentum": run_momentum,
    "rsi_pullback": run_rsi,
    "atr_trend": run_atr,
}


def run(name, bars_by_symbol, balance, params=None, trade_start=None):
    resolved = resolve(name, params)
    if balance <= 0:
        raise ResearchError("balance must be positive")
    return RUNNERS[name](bars_by_symbol, balance, resolved, trade_start)


def _indicator_snapshot(series, index, params):
    closes = series["closes"]
    close = closes[index]
    sma200 = series["sma200"][index]
    atr_value = series["atr"][index]
    mult = float(params.get("atr_mult", DEFAULTS["atr_trend"]["atr_mult"]))
    stop = None if atr_value is None else round(close - mult * atr_value, 2)
    mom6 = ret_at(closes, index, 126)
    mom12 = None
    if index >= 252 and closes[index - 252]:
        mom12 = closes[index - 21] / closes[index - 252] - 1
    return {
        "close": close,
        "above_sma200": None if sma200 is None else bool(close > sma200),
        "momentum_6m": None if mom6 is None else round(mom6, 4),
        "momentum_12_1": None if mom12 is None else round(mom12, 4),
        "rsi": None if series["rsi"][index] is None else round(series["rsi"][index], 2),
        "atr_stop": stop,
    }


def _rows_from_targets(prepared, day, targets, scores, held, params):
    rows = []
    symbols = set(prepared) | set(held)
    for symbol in symbols:
        series = prepared.get(symbol)
        index = None if series is None else series["by_time"].get(day)
        if index is None:
            continue
        snap = _indicator_snapshot(series, index, params)
        allocation = float(targets.get(symbol, 0.0))
        is_held = symbol in held
        if allocation > 0 and is_held:
            signal = "HOLD"
        elif allocation > 0:
            signal = "BUY"
        elif is_held:
            signal = "EXIT"
        else:
            signal = "FLAT"
        score = scores.get(symbol)
        rows.append({
            "symbol": symbol,
            "signal": signal,
            "score": None if score is None else round(float(score), 4),
            "allocation": round(allocation, 4),
            "outperformance_probability": None,
            **snap,
        })
    rows.sort(key=lambda row: (-(row["score"] if row["score"] is not None else -1e9), row["symbol"]))
    for rank, row in enumerate(rows, start=1):
        row["rank"] = rank
    return rows


def momentum_targets(prepared, params, day, held, last_rebalance):
    dates, levels, average = _trend_flags(prepared, params)
    if day not in dates:
        return {}, {}, False, None
    index = dates.index(day)
    filter_on = average[index] is not None and levels[index] is not None and levels[index] >= average[index]
    if not filter_on:
        return {}, {}, True, "cash"
    due = last_rebalance is None or _sessions_since(dates, last_rebalance, day) >= int(params["rebalance_days"])
    scores = {}
    for symbol, series in prepared.items():
        bar_index = series["by_time"].get(day)
        if bar_index is None:
            continue
        scores[symbol] = momentum_score(series, bar_index, params)
    if not due:
        names = [symbol for symbol in held if symbol in prepared]
        weights = {symbol: 1 / len(names) for symbol in names} if names else {}
        return weights, scores, False, "risk_on"
    ranked = sorted(((score, symbol) for symbol, score in scores.items() if score is not None), reverse=True)
    chosen = [symbol for _, symbol in ranked[:int(params["top_k"])]]
    weights = {symbol: 1 / len(chosen) for symbol in chosen} if chosen else {}
    return weights, scores, True, "risk_on"


def _sessions_since(dates, last, today):
    if last is None or last not in dates or today not in dates:
        return int(1e9)
    return dates.index(today) - dates.index(last)


def rsi_targets(prepared, params, day, held_entries):
    """held_entries: symbol -> entry time (or None)."""
    weights = {}
    scores = {}
    slots = int(params["max_positions"])
    slot = 1 / slots if slots else 0
    exiting = set()
    for symbol, entry in held_entries.items():
        series = prepared.get(symbol)
        if not series or day not in series["by_time"]:
            continue
        index = series["by_time"][day]
        entry_index = series["by_time"].get(entry) if entry else None
        scores[symbol] = None if series["rsi"][index] is None else -series["rsi"][index]
        if rsi_exit(series, index, entry_index, params):
            exiting.add(symbol)
        else:
            weights[symbol] = slot
    candidates = []
    for symbol, series in prepared.items():
        if symbol in held_entries or day not in series["by_time"]:
            continue
        index = series["by_time"][day]
        if not rsi_enter(series, index, params):
            continue
        value = series["rsi"][index] if series["rsi"][index] is not None else 100
        scores[symbol] = -value
        candidates.append((value, symbol))
    candidates.sort()
    free = max(0, slots - len(weights))
    for _, symbol in candidates[:free]:
        weights[symbol] = slot
    return weights, scores, bool(exiting) or free > 0 and bool(candidates[:free])


def atr_targets(prepared, params, day, held_stops):
    """held_stops: symbol -> current ratchet stop in pence (or None)."""
    weights = {}
    scores = {}
    stops = {}
    slots = int(params["max_positions"])
    slot = 1 / slots if slots else 0
    mult = float(params["atr_mult"])
    changed = False
    for symbol, stop in list(held_stops.items()):
        series = prepared.get(symbol)
        if not series or day not in series["by_time"]:
            continue
        index = series["by_time"][day]
        close = series["closes"][index]
        width = series["atr"][index]
        trail = None if width is None else close - mult * width
        ratchet = trail if stop is None else (trail if trail is None else max(stop, trail))
        stops[symbol] = ratchet
        if ratchet is not None and close < ratchet:
            changed = True
            continue
        weights[symbol] = slot
        scores[symbol] = 0.0
    candidates = []
    for symbol, series in prepared.items():
        if symbol in held_stops or day not in series["by_time"]:
            continue
        index = series["by_time"][day]
        if not atr_breakout(series, index, params):
            continue
        prior_n = int(params["entry_days"])
        prior = max(bar.get("high", bar["close"]) for bar in series["bars"][index - prior_n:index])
        strength = series["closes"][index] / prior - 1 if prior else 0
        width = series["atr"][index]
        stops[symbol] = None if width is None else series["closes"][index] - mult * width
        scores[symbol] = strength
        candidates.append((strength, symbol))
    candidates.sort(reverse=True)
    free = max(0, slots - len(weights))
    for _, symbol in candidates[:free]:
        weights[symbol] = slot
        changed = True
    return weights, scores, stops, changed


def latest_day(prepared):
    dates = calendar(prepared)
    return dates[-1] if dates else None


def generate_signals(name, bars_by_symbol, params=None, positions=None, last_rebalance=None):
    """Point-in-time signals on the last bar of `bars_by_symbol`.

    `positions` is a list of `{symbol, stop, entry}`. Nothing after the last
    bar is read because there is nothing after it; callers that want a past
    as-of date should slice the bars first.
    """
    resolved = resolve(name, params)
    prepared = prepare_all(bars_by_symbol, resolved)
    day = latest_day(prepared)
    if day is None:
        return {"strategy": name, "as_of": None, "signals": [], "trend_filter": None, "rebalance_due": False, "stops": {}}
    positions = positions or []
    held = {pos["symbol"] for pos in positions}
    stops = {}
    if name == "momentum":
        targets, scores, due, trend = momentum_targets(prepared, resolved, day, held, last_rebalance)
    elif name == "rsi_pullback":
        entries = {pos["symbol"]: pos.get("entry") for pos in positions}
        targets, scores, due = rsi_targets(prepared, resolved, day, entries)
        trend = "risk_on" if any(series["sma_trend"][series["by_time"][day]] is not None and series["closes"][series["by_time"][day]] > series["sma_trend"][series["by_time"][day]]
                                 for series in prepared.values() if day in series["by_time"] and series["sma_trend"][series["by_time"][day]] is not None) else "cash"
    elif name == "atr_trend":
        held_stops = {pos["symbol"]: pos.get("stop") for pos in positions}
        targets, scores, stops, due = atr_targets(prepared, resolved, day, held_stops)
        trend = "risk_on"
    elif name == "dip":
        targets, scores, due, trend = _dip_targets(prepared, resolved, day, held)
    else:
        raise ResearchError(f"Unknown strategy {name}")
    rows = _rows_from_targets(prepared, day, targets, scores, held, resolved)
    for row in rows:
        if row["symbol"] in stops and stops[row["symbol"]] is not None:
            row["atr_stop"] = round(stops[row["symbol"]], 2)
    return {
        "strategy": name,
        "as_of": day,
        "signals": rows,
        "trend_filter": trend,
        "rebalance_due": bool(due),
        "stops": {symbol: (None if value is None else round(value, 2)) for symbol, value in stops.items()},
        "params": resolved,
    }


def _dip_targets(prepared, params, day, held):
    scores = {}
    slots = int(params.get("max_positions", 10))
    slot = 1 / slots if slots else 0
    weights = {}
    for symbol in list(held):
        series = prepared.get(symbol)
        if not series or day not in series["by_time"]:
            continue
        # Keep the holding unless this sleeve's own simulator would be flat.
        # The portfolio view only needs today's action, so a held name stays
        # until the shared dip rule says it is no longer below the average
        # by enough to be a fresh buy and it has no dedicated exit here.
        weights[symbol] = slot
    candidates = []
    for symbol, series in prepared.items():
        if day not in series["by_time"]:
            continue
        index = series["by_time"][day]
        window = int(params["sma_days"])
        if index + 1 < window:
            continue
        average = sum(series["closes"][index + 1 - window:index + 1]) / window
        close = series["closes"][index]
        if not average:
            continue
        gap = 1 - close / average
        scores[symbol] = gap
        if symbol in held:
            continue
        if gap >= float(params["dip_pct"]) / 100:
            candidates.append((gap, symbol))
    candidates.sort(reverse=True)
    free = max(0, slots - len(weights))
    for _, symbol in candidates[:free]:
        weights[symbol] = slot
    return weights, scores, bool(candidates[:free]), "risk_on"


def score_key(result):
    """Validation ranking: higher Sharpe, then return, then fewer fills."""
    return (result.get("sharpe") or 0, result.get("return_pct") or 0, -(result.get("trade_count") or 0))
