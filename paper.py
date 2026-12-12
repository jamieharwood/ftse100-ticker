"""MongoDB paper portfolio: signals, fills, and daily mark-to-market.

Collections in the `stocks` database:

- paper_portfolio: one document (`_id` "default") with cash, positions and the
  fee-aware equal-weight buy-and-hold benchmark
- paper_trades: one document per fill
- paper_snapshots: one document per session, replaced if that date is refreshed
- paper_signals: the latest signal document (`_id` "latest") plus one history
  document per refresh

Prices are pence. Cash, costs and P&L are pounds. Buys pay IBKR commission and
0.5% UK stamp duty; sells pay commission only.
"""
import simulator
import strategies
from metrics import ResearchError
from ml_scorer import latest_scores, resolve as ml_resolve
from strategies import STRATEGY_NAMES

PORTFOLIO_ID = "default"
SIGNALS_ID = "latest"
PRICE_FIELDS = ("open", "high", "low", "close", "volume")


class PaperError(ValueError):
    pass


def _public(doc):
    if not doc:
        return None
    copy = dict(doc)
    copy.pop("_id", None)
    return copy


def _time_of(value):
    if hasattr(value, "strftime"):
        return value.strftime("%Y-%m-%d")
    return str(value)[:10]


def bar_from_doc(doc):
    close = doc["close"]
    return {
        "time": _time_of(doc["date"]),
        "open": doc.get("open", close),
        "high": doc.get("high", close),
        "low": doc.get("low", close),
        "close": close,
        "volume": doc.get("volume") or 0,
    }


def load_bars(db, symbols):
    wanted = list(symbols)
    by = {symbol: [] for symbol in wanted}
    if not wanted:
        return by
    projection = {"_id": 0, "symbol": 1, "date": 1, **{field: 1 for field in PRICE_FIELDS}}
    cursor = db.prices.find({"symbol": {"$in": wanted}}, projection)
    if hasattr(cursor, "sort"):
        cursor = cursor.sort("date", 1)
    for doc in cursor:
        symbol = doc.get("symbol")
        if symbol in by and "date" in doc and "close" in doc:
            by[symbol].append(bar_from_doc(doc))
    for symbol in by:
        by[symbol].sort(key=lambda bar: bar["time"])
    return by


def index_meta(db):
    cursor = db.constituents.find({"in_index": True}, {"_id": 0, "symbol": 1, "company": 1})
    if hasattr(cursor, "sort"):
        cursor = cursor.sort("company", 1)
    docs = [doc for doc in cursor if doc.get("symbol")]
    if docs:
        return docs
    seen = []
    for doc in db.prices.find({}, {"_id": 0, "symbol": 1}):
        symbol = doc.get("symbol")
        if symbol and symbol not in seen:
            seen.append(symbol)
    return [{"symbol": symbol, "company": symbol} for symbol in seen]


def get_portfolio(db):
    return db.paper_portfolio.find_one({"_id": PORTFOLIO_ID})


def _save(db, port):
    db.paper_portfolio.replace_one({"_id": PORTFOLIO_ID}, port, upsert=True)


def reset(db, capital, strategy="momentum", plan="fixed", stamp_duty=True):
    if strategy not in (*STRATEGY_NAMES, "ml"):
        raise PaperError("Unknown strategy")
    if plan not in simulator.COMMISSION_PLANS:
        raise PaperError("Unknown commission plan")
    if not isinstance(capital, (int, float)) or isinstance(capital, bool) or capital <= 0:
        raise PaperError("capital must be a positive number")
    db.paper_trades.delete_many({})
    db.paper_snapshots.delete_many({})
    db.paper_signals.delete_many({})
    port = {
        "_id": PORTFOLIO_ID,
        "cash": round(float(capital), 2),
        "starting_capital": round(float(capital), 2),
        "strategy": strategy,
        "plan": plan,
        "stamp_duty": bool(stamp_duty),
        "positions": [],
        "benchmark": None,
        "last_rebalance": None,
        "updated": None,
    }
    _save(db, port)
    return port


def ensure(db, capital=10000, strategy="momentum"):
    port = get_portfolio(db)
    if port:
        return port
    return reset(db, capital, strategy)


def _whole_shares(shares):
    if isinstance(shares, float) and shares.is_integer():
        shares = int(shares)
    if isinstance(shares, bool) or not isinstance(shares, int) or shares <= 0:
        raise PaperError("shares must be a positive whole number")
    return shares


def execute(db, symbol, side, shares, price_pence, time, reason):
    port = get_portfolio(db)
    if not port:
        raise PaperError("Paper portfolio has not been initialised")
    shares = _whole_shares(shares)
    side = side.lower()
    if not price_pence or price_pence <= 0:
        raise PaperError("price must be positive")
    positions = {pos["symbol"]: pos for pos in port["positions"]}
    plan, stamp = port["plan"], port["stamp_duty"]
    price = price_pence / 100
    if side == "buy":
        value, fee, duty = simulator.buy_costs(shares, price, plan, stamp)
        cost = round(value + fee + duty, 2)
        if cost > port["cash"] + 1e-9:
            raise PaperError("Not enough cash for this buy")
        port["cash"] = round(port["cash"] - cost, 2)
        pos = positions.get(symbol)
        if pos:
            total = pos["shares"] + shares
            pos["avg_price"] = round((pos["avg_price"] * pos["shares"] + price_pence * shares) / total, 4)
            pos["shares"] = total
            pos["cost"] = round(pos["cost"] + cost, 2)
        else:
            positions[symbol] = {
                "symbol": symbol, "shares": shares, "avg_price": price_pence,
                "cost": cost, "stop": None, "entry": time,
            }
        trade = {
            "time": time, "symbol": symbol, "side": "buy", "reason": reason,
            "shares": shares, "price": price_pence, "value": value,
            "commission": fee, "stamp_duty": duty, "pnl": None, "cash": port["cash"],
        }
    elif side == "sell":
        pos = positions.get(symbol)
        if not pos or pos["shares"] < shares:
            raise PaperError("Not enough shares to sell")
        proceeds, fee = simulator.sale_proceeds(shares, price, plan)
        cost_out = pos["cost"] if shares == pos["shares"] else round(pos["cost"] * shares / pos["shares"], 2)
        pnl = round(proceeds - cost_out, 2)
        port["cash"] = round(port["cash"] + proceeds, 2)
        pos["shares"] -= shares
        pos["cost"] = round(pos["cost"] - cost_out, 2)
        if pos["shares"] == 0:
            del positions[symbol]
        trade = {
            "time": time, "symbol": symbol, "side": "sell", "reason": reason,
            "shares": shares, "price": price_pence, "value": round(proceeds + fee, 2),
            "commission": fee, "stamp_duty": 0.0, "pnl": pnl, "cash": port["cash"],
        }
    else:
        raise PaperError("side must be buy or sell")
    port["positions"] = list(positions.values())
    port["updated"] = time
    _save(db, port)
    db.paper_trades.insert_one(dict(trade))
    return trade


def _latest_closes(db, symbols):
    prices = {}
    for symbol in symbols:
        cursor = db.prices.find({"symbol": symbol}, {"_id": 0, "close": 1, "date": 1})
        if hasattr(cursor, "sort"):
            cursor = cursor.sort("date", -1)
        if hasattr(cursor, "limit"):
            cursor = cursor.limit(1)
        docs = list(cursor)
        if docs and "close" in docs[0]:
            prices[symbol] = docs[0]["close"]
    return prices


def init_benchmark(port, prices, time):
    symbols = sorted(symbol for symbol, price in prices.items() if price)
    if not symbols:
        return None
    index_px = (sum(prices[symbol] for symbol in symbols) / len(symbols)) / 100
    shares = simulator.affordable_shares(port["starting_capital"], index_px, port["plan"], port["stamp_duty"])
    if not shares:
        return {"cash": port["starting_capital"], "shares": 0, "index_price": index_px,
                "bases": {symbol: prices[symbol] for symbol in symbols}, "inception": time}
    value, fee, duty = simulator.buy_costs(shares, index_px, port["plan"], port["stamp_duty"])
    cash = round(port["starting_capital"] - value - fee - duty, 2)
    return {
        "cash": cash, "shares": shares, "index_price": index_px,
        "bases": {symbol: prices[symbol] for symbol in symbols}, "inception": time,
    }


def value_benchmark(bench, prices, plan):
    if not bench:
        return None
    ratios = []
    for symbol, base in bench.get("bases", {}).items():
        if symbol in prices and base:
            ratios.append(prices[symbol] / base)
    if not ratios or not bench.get("shares"):
        return round(bench.get("cash", 0), 2)
    level = sum(ratios) / len(ratios)
    proceeds, _ = simulator.sale_proceeds(bench["shares"], bench["index_price"] * level, plan)
    return round(bench["cash"] + proceeds, 2)


def mark_to_market(db, prices, time):
    port = get_portfolio(db)
    if not port or not time:
        return None
    if port.get("benchmark") is None and prices:
        port["benchmark"] = init_benchmark(port, prices, time)
        _save(db, port)
    pos_value = 0.0
    for pos in port["positions"]:
        px = prices.get(pos["symbol"])
        if not px:
            continue
        proceeds, _ = simulator.sale_proceeds(pos["shares"], px / 100, port["plan"])
        pos_value += proceeds
    equity = round(port["cash"] + pos_value, 2)
    bench = value_benchmark(port.get("benchmark"), prices, port["plan"])
    snap = {
        "date": time,
        "equity": equity,
        "cash": port["cash"],
        "positions_value": round(pos_value, 2),
        "benchmark": bench,
    }
    db.paper_snapshots.replace_one({"date": time}, snap, upsert=True)
    return snap


def _names(meta):
    return {doc["symbol"]: doc.get("company") or doc["symbol"] for doc in meta}


def _annotate(rows, meta):
    names = _names(meta)
    for row in rows:
        row["company"] = names.get(row["symbol"], row["symbol"])
    return rows


def _ml_overlay(bars, rows, params):
    """Attach out-of-sample-style probabilities when the history can support a fit."""
    ml_params = {
        "horizon": (params or {}).get("horizon", 20),
        "embargo": (params or {}).get("embargo"),
        "max_iter": (params or {}).get("max_iter", 30),
        "train_days": (params or {}).get("train_days", 252),
    }
    try:
        scores, importance = latest_scores(bars, ml_params)
    except ResearchError:
        return []
    by_symbol = {item["symbol"]: item["probability"] for item in scores}
    for row in rows:
        if row["symbol"] in by_symbol:
            row["outperformance_probability"] = by_symbol[row["symbol"]]
    return importance


def _ml_signals(bars, params, positions, last_rebalance, meta):
    spec = ml_resolve(params)
    scores, importance = latest_scores(bars, spec)
    prepared = strategies.prepare_all(bars, {"sma_trend": int((params or {}).get("sma_trend", 200))})
    day = strategies.latest_day(prepared)
    if day is None:
        return {"strategy": "ml", "as_of": None, "signals": [], "trend_filter": None,
                "rebalance_due": False, "feature_importances": importance, "params": spec}
    dates = strategies.calendar(prepared)
    held = {pos["symbol"] for pos in positions}
    due = last_rebalance is None or strategies._sessions_since(dates, last_rebalance, day) >= int(spec["rebalance_days"])
    probabilities = {item["symbol"]: item["probability"] for item in scores}
    if due:
        chosen = [item["symbol"] for item in scores if item["probability"] >= float(spec["min_probability"])][:int(spec["top_k"])]
        weights = {symbol: 1 / len(chosen) for symbol in chosen} if chosen else {}
    else:
        names = [symbol for symbol in held if symbol in prepared]
        weights = {symbol: 1 / len(names) for symbol in names} if names else {}
    rows = strategies._rows_from_targets(prepared, day, weights, probabilities, held, {"atr_mult": 3.0})
    for row in rows:
        row["outperformance_probability"] = probabilities.get(row["symbol"])
        if row["symbol"] in probabilities:
            row["score"] = probabilities[row["symbol"]]
    rows.sort(key=lambda row: (-(row["score"] if row["score"] is not None else -1), row["symbol"]))
    for rank, row in enumerate(rows, start=1):
        row["rank"] = rank
    _annotate(rows, meta)
    return {
        "strategy": "ml",
        "as_of": day,
        "signals": rows,
        "trend_filter": "risk_on" if weights else "cash",
        "rebalance_due": due,
        "feature_importances": importance,
        "params": spec,
        "stops": {},
    }


def compute_signals(db, strategy, params=None):
    if strategy not in (*STRATEGY_NAMES, "ml"):
        raise PaperError("Unknown strategy")
    port = get_portfolio(db)
    positions = port["positions"] if port else []
    last = port.get("last_rebalance") if port else None
    meta = index_meta(db)
    bars = load_bars(db, [doc["symbol"] for doc in meta])
    bars = {symbol: series for symbol, series in bars.items() if series}
    if strategy == "ml":
        return _ml_signals(bars, params, positions, last, meta)
    try:
        doc = strategies.generate_signals(strategy, bars, params, positions, last)
    except ResearchError as exc:
        raise PaperError(str(exc)) from exc
    _annotate(doc["signals"], meta)
    doc["feature_importances"] = _ml_overlay(bars, doc["signals"], params)
    return doc


def _apply(db, doc, prices):
    targets = {
        row["symbol"]: row["allocation"]
        for row in doc.get("signals", [])
        if row.get("allocation", 0) > 0 and row.get("signal") in ("BUY", "HOLD")
    }
    day = doc.get("as_of")
    port = get_portfolio(db)
    for pos in list(port["positions"]):
        if targets.get(pos["symbol"], 0) <= 0 and prices.get(pos["symbol"]):
            execute(db, pos["symbol"], "sell", pos["shares"], prices[pos["symbol"]], day, "signal")
    port = get_portfolio(db)
    equity = port["cash"]
    for pos in port["positions"]:
        px = prices.get(pos["symbol"])
        if px:
            equity += pos["shares"] * px / 100
    for symbol, weight in sorted(targets.items(), key=lambda item: -item[1]):
        px = prices.get(symbol)
        if not px:
            continue
        port = get_portfolio(db)
        pos = next((item for item in port["positions"] if item["symbol"] == symbol), None)
        held = 0 if pos is None else pos["shares"] * px / 100
        desired = equity * weight
        if pos and held > desired + px / 100:
            extra = min(pos["shares"], int((held - desired) / (px / 100)))
            if extra:
                execute(db, symbol, "sell", extra, px, day, "signal")
        elif desired - held > 0.01:
            budget = min(port["cash"], desired - held)
            shares = simulator.affordable_shares(budget, px / 100, port["plan"], port["stamp_duty"])
            if shares:
                execute(db, symbol, "buy", shares, px, day, "signal")
    _store_stops(db, doc)


def _store_stops(db, doc):
    port = get_portfolio(db)
    stops = doc.get("stops") or {}
    by_row = {row["symbol"]: row for row in doc.get("signals", [])}
    changed = False
    for pos in port["positions"]:
        symbol = pos["symbol"]
        if not pos.get("entry"):
            pos["entry"] = doc.get("as_of")
            changed = True
        stop = stops.get(symbol)
        if stop is None and symbol in by_row:
            stop = by_row[symbol].get("atr_stop")
        if stop is None or doc.get("strategy") != "atr_trend":
            continue
        prev = pos.get("stop")
        pos["stop"] = stop if prev is None else max(prev, stop)
        changed = True
    if changed:
        _save(db, port)


def _store_signals(db, doc):
    stored = dict(doc)
    stored["_id"] = SIGNALS_ID
    db.paper_signals.replace_one({"_id": SIGNALS_ID}, stored, upsert=True)
    history = {key: value for key, value in doc.items() if key != "_id"}
    db.paper_signals.insert_one(history)


def refresh(db, strategy="momentum", params=None, apply=False):
    if strategy not in (*STRATEGY_NAMES, "ml"):
        raise PaperError("Unknown strategy")
    port = ensure(db, strategy=strategy)
    if port.get("strategy") != strategy:
        port["strategy"] = strategy
        port["last_rebalance"] = None
        _save(db, port)
    doc = compute_signals(db, strategy, params)
    _store_signals(db, doc)
    meta = index_meta(db)
    bars = load_bars(db, [item["symbol"] for item in meta])
    prices = {symbol: series[-1]["close"] for symbol, series in bars.items() if series}
    if apply and doc.get("as_of"):
        _apply(db, doc, prices)
        if strategy in ("momentum", "ml") and doc.get("rebalance_due"):
            port = get_portfolio(db)
            port["last_rebalance"] = doc["as_of"]
            port["strategy"] = strategy
            _save(db, port)
    if doc.get("as_of"):
        mark_to_market(db, prices, doc["as_of"])
    return view(db)


def trade(db, symbol, side, shares, price_pence=None, time=None, reason="manual"):
    bars = load_bars(db, [symbol]).get(symbol) or []
    if price_pence is None or time is None:
        if not bars:
            raise PaperError(f"No price for {symbol}")
        price_pence = bars[-1]["close"] if price_pence is None else price_pence
        time = bars[-1]["time"] if time is None else time
    result = execute(db, symbol, side, shares, price_pence, time, reason)
    port = get_portfolio(db)
    symbols = [pos["symbol"] for pos in port["positions"]]
    if port.get("benchmark"):
        symbols.extend(port["benchmark"].get("bases", {}))
    symbols.append(symbol)
    prices = _latest_closes(db, symbols)
    prices[symbol] = price_pence
    mark_to_market(db, prices, time)
    return result


def view(db):
    port = get_portfolio(db)
    trades = []
    cursor = db.paper_trades.find({})
    if hasattr(cursor, "sort"):
        cursor = cursor.sort("time", 1)
    for doc in cursor:
        trades.append(_public(doc))
    snapshots = []
    cursor = db.paper_snapshots.find({})
    if hasattr(cursor, "sort"):
        cursor = cursor.sort("date", 1)
    for doc in cursor:
        snapshots.append(_public(doc))
    signal = _public(db.paper_signals.find_one({"_id": SIGNALS_ID}))
    if not port:
        return {"portfolio": None, "equity": None, "positions": [], "trades": trades,
                "snapshots": snapshots, "signals": signal, "benchmark": None}
    symbols = [pos["symbol"] for pos in port["positions"]]
    if port.get("benchmark"):
        symbols.extend(port["benchmark"].get("bases", {}))
    prices = _latest_closes(db, symbols)
    positions = []
    pos_value = 0.0
    for pos in port["positions"]:
        px = prices.get(pos["symbol"])
        market = None
        unreal = None
        if px:
            proceeds, _ = simulator.sale_proceeds(pos["shares"], px / 100, port["plan"])
            market = round(proceeds, 2)
            unreal = round(proceeds - pos["cost"], 2)
            pos_value += proceeds
        positions.append({
            "symbol": pos["symbol"], "shares": pos["shares"], "avg_price": pos["avg_price"],
            "cost": pos["cost"], "stop": pos.get("stop"), "entry": pos.get("entry"),
            "last": px, "market_value": market, "unrealised_pnl": unreal,
        })
    equity = round(port["cash"] + pos_value, 2)
    bench_equity = value_benchmark(port.get("benchmark"), prices, port["plan"])
    benchmark_view = None
    if bench_equity is not None and port["starting_capital"]:
        benchmark_view = {
            "equity": bench_equity,
            "return_pct": round((bench_equity / port["starting_capital"] - 1) * 100, 2),
        }
    kept = ("cash", "starting_capital", "strategy", "plan", "stamp_duty", "last_rebalance", "updated")
    return {
        "portfolio": {key: port.get(key) for key in kept},
        "equity": equity,
        "positions": positions,
        "trades": trades,
        "snapshots": snapshots,
        "signals": signal,
        "benchmark": benchmark_view,
    }
