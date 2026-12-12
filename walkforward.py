"""Strict out-of-sample walk-forward splits.

Each fold fits parameters on a validation window that ends where the test
window starts. The test run receives bars only up to the last test day, and
its decisions are restricted to the test dates via `trade_start`. Training
history before the test is visible as indicator warmup, which is past data,
not lookahead. Expanding mode grows the train window; rolling mode keeps it
a fixed length. Test windows tile the out-of-sample span without overlap.
"""
from metrics import ResearchError, summarize
from strategies import benchmark, resolve, run as run_strategy, score_key

MODES = ("expanding", "rolling")

DEFAULT_GRIDS = {
    "momentum": {"top_k": [5, 10]},
    "rsi_pullback": {"rsi_buy": [25.0, 35.0]},
    "atr_trend": {"atr_mult": [2.0, 3.0]},
    "dip": {"dip_pct": [2.0, 5.0]},
}


def folds(n, train, validation, test, mode):
    train, validation, test = int(train), int(validation), int(test)
    if mode not in MODES:
        raise ResearchError("mode must be expanding or rolling")
    if min(train, validation, test) < 1:
        raise ResearchError("train, validation and test windows must be at least 1 bar")
    origin = train
    out = []
    while origin + validation + test <= n:
        train_start = 0 if mode == "expanding" else origin - train
        out.append({
            "train": (train_start, origin),
            "val": (origin, origin + validation),
            "test": (origin + validation, origin + validation + test),
        })
        origin += test
    if not out:
        raise ResearchError("Not enough history for the walk-forward windows")
    return out


def expand_grid(grid):
    keys = list(grid)
    values = []
    for key in keys:
        value = grid[key]
        values.append(list(value) if isinstance(value, (list, tuple)) else [value])
    combos = [{}]
    for key, choices in zip(keys, values):
        combos = [{**combo, key: choice} for combo in combos for choice in choices]
    return combos


def _dates(bars_by_symbol):
    return sorted({bar["time"] for bars in bars_by_symbol.values() for bar in bars})


def slice_until(bars_by_symbol, end_exclusive):
    if end_exclusive is None:
        return {symbol: list(bars) for symbol, bars in bars_by_symbol.items()}
    return {
        symbol: [bar for bar in bars if bar["time"] < end_exclusive]
        for symbol, bars in bars_by_symbol.items()
    }


def run(name, bars_by_symbol, balance, params=None, train=504, validation=126, test=126,
        mode="expanding", param_grid=None):
    dates = _dates(bars_by_symbol)
    windows = folds(len(dates), train, validation, test, mode)
    base = resolve(name, params)
    grid = expand_grid(param_grid if param_grid is not None else DEFAULT_GRIDS[name])
    if len(grid) > 12:
        raise ResearchError("param_grid has too many combinations")
    capital = float(balance)
    stitched_equity = []
    stitched_trades = []
    fold_rows = []
    for window in windows:
        val_start = dates[window["val"][0]]
        test_start = dates[window["test"][0]]
        test_end_index = window["test"][1]
        test_end_exclusive = dates[test_end_index] if test_end_index < len(dates) else None
        best = None
        best_params = None
        for cand in grid:
            merged = {**base, **cand}
            # Validation cannot see the test window: the slice ends at test_start.
            val_bars = slice_until(bars_by_symbol, test_start)
            scored = run_strategy(name, val_bars, capital, merged, trade_start=val_start)
            rank = score_key(scored)
            if best is None or rank > best:
                best = rank
                best_params = merged
        test_bars = slice_until(bars_by_symbol, test_end_exclusive)
        oos = run_strategy(name, test_bars, capital, best_params, trade_start=test_start)
        stitched_equity.extend(oos["equity"])
        stitched_trades.extend(oos["trades"])
        capital = oos["final_value"]
        chosen = {key: best_params[key] for key in (param_grid if param_grid is not None else DEFAULT_GRIDS[name])}
        fold_rows.append({
            "train_start": dates[window["train"][0]],
            "train_end": dates[window["train"][1] - 1],
            "val_start": val_start,
            "val_end": dates[window["val"][1] - 1],
            "test_start": test_start,
            "test_end": dates[test_end_index - 1],
            "params": chosen,
            "return_pct": oos["return_pct"],
            "sharpe": oos["sharpe"],
            "max_drawdown_pct": oos["max_drawdown_pct"],
            "trade_count": oos["trade_count"],
            "final_value": oos["final_value"],
            "stamp_duty": oos["stamp_duty"],
            "commission": oos["commission"],
        })
    summary = summarize(stitched_equity, stitched_trades, balance)
    # Buy & hold across the stitched test span only, from the original balance.
    oos_start = fold_rows[0]["test_start"]
    oos_end = fold_rows[-1]["test_end"]
    held = {
        symbol: [bar for bar in bars if oos_start <= bar["time"] <= oos_end]
        for symbol, bars in bars_by_symbol.items()
    }
    bench = benchmark(held, balance, base, trade_start=None)
    bh = None
    if bench:
        portfolio = bench["portfolio"]
        bh = {"final_value": portfolio["final_value"], "return_pct": portfolio["return_pct"],
              "cagr_pct": portfolio["cagr_pct"], "sharpe": portfolio["sharpe"],
              "max_drawdown_pct": portfolio["max_drawdown_pct"]}
    summary.update({
        "strategy": name,
        "mode": mode,
        "params": base,
        "equity": stitched_equity,
        "trades": stitched_trades,
        "buy_and_hold": bh,
        "folds": fold_rows,
    })
    return summary
