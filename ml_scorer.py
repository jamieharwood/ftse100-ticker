"""Walk-forward probability that a stock beats the cross-sectional median.

Features at date t use only prices and volume on or before t. The label is
whether the next `horizon` trading days outperform the cross-sectional median,
so it looks forward of t. A training row is kept for a test window only when
its label ends at least `embargo` trading days before the test starts (the
embargo defaults to the horizon). That purges overlapping labels and leaves
a gap, so the fit cannot see the test period.

The book built from the scores rebalances into the top-K names whose
out-of-sample probability clears `min_probability`, and pays the same IBKR
commission and stamp duty as the other strategies.
"""
import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier

import indicators
from metrics import ResearchError, summarize
from strategies import Book, benchmark, prepare_all, prices_on, rebalance_to

FEATURES = (
    "ret_5", "ret_20", "ret_60", "ret_120",
    "vol_20", "vol_60",
    "volume_ratio", "volume_zscore",
    "rsi_14",
    "dist_sma50", "dist_sma200",
    "rs_median_20", "rs_index_20",
)

DEFAULTS = {
    "horizon": 20,
    "embargo": None,
    "top_k": 10,
    "rebalance_days": 20,
    "min_probability": 0.5,
    "train_days": 252,
    "test_days": 63,
    "max_iter": 40,
    "plan": "fixed",
    "stamp_duty": True,
}


def resolve(params=None):
    merged = {**DEFAULTS, **(params or {})}
    merged["horizon"] = int(merged["horizon"])
    if merged["embargo"] is None:
        merged["embargo"] = merged["horizon"]
    else:
        merged["embargo"] = int(merged["embargo"])
    if merged["horizon"] < 1 or merged["embargo"] < 0:
        raise ResearchError("horizon must be >= 1 and embargo >= 0")
    return merged


def iter_splits(n_dates, train_days, test_days, horizon, embargo):
    """Test windows on a common calendar. Training cutoff is implied, not stored.

    A row with label_end_index is trainable when
    `label_end_index <= test_start - embargo - 1`.
    """
    train_days = int(train_days)
    test_days = int(test_days)
    if train_days < 1 or test_days < 1:
        raise ResearchError("train_days and test_days must be at least 1")
    start = train_days
    splits = []
    while start < n_dates:
        end = min(start + test_days, n_dates)
        if end <= start:
            break
        splits.append({"test_start": start, "test_end": end, "horizon": int(horizon), "embargo": int(embargo)})
        start = end
    if not splits:
        raise ResearchError("Not enough history for the ML walk-forward windows")
    return splits


def row_trainable(row, test_start, embargo):
    """True when the label is known and ends embargo days before the test."""
    if row.get("label") is None or row.get("label_end_index") is None:
        return False
    return row["label_end_index"] <= test_start - int(embargo) - 1


def _calendar(bars_by_symbol):
    return sorted({bar["time"] for bars in bars_by_symbol.values() for bar in bars})


def build_frame(bars_by_symbol, horizon):
    """One row per symbol per date. `label` is None when the forward window is unknown.

    `features` is None until every backward-looking input exists (the 200-day
    average is the longest). Cross-sectional fields use only that date's
    already-known 20-day returns.
    """
    horizon = int(horizon)
    prepared = prepare_all(bars_by_symbol, {"sma_trend": 200, "rsi_n": 14, "atr_n": 14})
    dates = _calendar(bars_by_symbol)
    date_index = {day: i for i, day in enumerate(dates)}
    per_symbol = {}
    for symbol, bars in bars_by_symbol.items():
        if symbol not in prepared:
            continue
        series = prepared[symbol]
        closes = series["closes"]
        volumes = series["volumes"]
        ratio, zscore = indicators.volume_ratio_zscore(volumes, 20)
        per_symbol[symbol] = {
            "series": series,
            "ret_5": indicators.returns(closes, 5),
            "ret_20": indicators.returns(closes, 20),
            "ret_60": indicators.returns(closes, 60),
            "ret_120": indicators.returns(closes, 120),
            "vol_20": indicators.realized_vol(closes, 20),
            "vol_60": indicators.realized_vol(closes, 60),
            "volume_ratio": ratio,
            "volume_zscore": zscore,
        }

    ret20_by_date = {day: [] for day in dates}
    for symbol, pack in per_symbol.items():
        series = pack["series"]
        for bar_i, bar in enumerate(series["bars"]):
            value = pack["ret_20"][bar_i]
            if value is not None:
                ret20_by_date[bar["time"]].append(value)
    median20 = {}
    mean20 = {}
    for day, values in ret20_by_date.items():
        if not values:
            median20[day] = None
            mean20[day] = None
            continue
        ordered = sorted(values)
        mid = len(ordered) // 2
        if len(ordered) % 2:
            median20[day] = ordered[mid]
        else:
            median20[day] = (ordered[mid - 1] + ordered[mid]) / 2
        mean20[day] = sum(values) / len(values)

    rows = []
    forward_by_date = {day: [] for day in dates}
    partial = []
    for symbol, pack in per_symbol.items():
        series = pack["series"]
        closes = series["closes"]
        for bar_i, bar in enumerate(series["bars"]):
            day = bar["time"]
            features = _feature_vector(pack, series, bar_i, day, median20, mean20)
            label = None
            label_end = None
            label_end_index = None
            if bar_i + horizon < len(closes) and closes[bar_i]:
                forward = closes[bar_i + horizon] / closes[bar_i] - 1
                label_end = series["bars"][bar_i + horizon]["time"]
                label_end_index = date_index[label_end]
                forward_by_date[day].append((symbol, forward))
            partial.append({
                "symbol": symbol,
                "time": day,
                "date_index": date_index[day],
                "features": features,
                "forward": None if label_end is None else closes[bar_i + horizon] / closes[bar_i] - 1,
                "label": label,
                "label_end": label_end,
                "label_end_index": label_end_index,
            })

    median_forward = {}
    for day, pairs in forward_by_date.items():
        if not pairs:
            median_forward[day] = None
            continue
        ordered = sorted(value for _, value in pairs)
        mid = len(ordered) // 2
        if len(ordered) % 2:
            median_forward[day] = ordered[mid]
        else:
            median_forward[day] = (ordered[mid - 1] + ordered[mid]) / 2
    for row in partial:
        if row["forward"] is not None and median_forward[row["time"]] is not None:
            row["label"] = 1 if row["forward"] > median_forward[row["time"]] else 0
        row.pop("forward", None)
        rows.append(row)
    return {"rows": rows, "calendar": dates, "prepared": prepared}


def _feature_vector(pack, series, bar_i, day, median20, mean20):
    wanted = (
        pack["ret_5"][bar_i], pack["ret_20"][bar_i], pack["ret_60"][bar_i], pack["ret_120"][bar_i],
        pack["vol_20"][bar_i], pack["vol_60"][bar_i],
        pack["volume_ratio"][bar_i], pack["volume_zscore"][bar_i],
        series["rsi"][bar_i],
    )
    if any(value is None for value in wanted):
        return None
    sma50 = series["sma50"][bar_i]
    sma200 = series["sma200"][bar_i]
    if not sma50 or not sma200:
        return None
    close = series["closes"][bar_i]
    ret20 = pack["ret_20"][bar_i]
    if median20.get(day) is None or mean20.get(day) is None:
        return None
    return [
        *wanted,
        close / sma50 - 1,
        close / sma200 - 1,
        ret20 - median20[day],
        ret20 - mean20[day],
    ]


def feature_row(bars_by_symbol, symbol, time, horizon=20):
    """Public helper for leakage tests: the feature vector at one bar, or None."""
    frame = build_frame(bars_by_symbol, horizon)
    for row in frame["rows"]:
        if row["symbol"] == symbol and row["time"] == time:
            return None if row["features"] is None else list(row["features"])
    return None


def label_at(bars_by_symbol, symbol, time, horizon=20):
    frame = build_frame(bars_by_symbol, horizon)
    for row in frame["rows"]:
        if row["symbol"] == symbol and row["time"] == time:
            return row["label"], row["label_end"]
    return None, None


def _fit(rows, max_iter):
    usable = [row for row in rows if row["features"] is not None and row["label"] is not None]
    if len(usable) < 30:
        return None, []
    labels = [row["label"] for row in usable]
    if len(set(labels)) < 2:
        return None, []
    if len(usable) > 2000:
        usable = usable[-2000:]
        labels = [row["label"] for row in usable]
    matrix = np.asarray([row["features"] for row in usable], dtype=float)
    target = np.asarray(labels)
    model = HistGradientBoostingClassifier(
        max_iter=int(max_iter), max_depth=3, learning_rate=0.1,
        min_samples_leaf=5, early_stopping=False, random_state=0,
    )
    model.fit(matrix, target)
    return model, _permutation(model, matrix, target)


def _permutation(model, matrix, target):
    base = float(model.score(matrix, target))
    rng = np.random.default_rng(0)
    scores = []
    for index, name in enumerate(FEATURES):
        shuffled = np.array(matrix, copy=True)
        rng.shuffle(shuffled[:, index])
        scores.append({"feature": name, "importance": round(base - float(model.score(shuffled, target)), 6)})
    scores.sort(key=lambda item: -item["importance"])
    return scores


def _positive_proba(model, rows):
    matrix = np.asarray([row["features"] for row in rows], dtype=float)
    probabilities = model.predict_proba(matrix)
    classes = list(model.classes_)
    column = classes.index(1) if 1 in classes else classes.index(1.0)
    return [float(value) for value in probabilities[:, column]]


def _average_importances(folds):
    totals = {name: [] for name in FEATURES}
    for fold in folds:
        for item in fold:
            totals[item["feature"]].append(item["importance"])
    averaged = []
    for name, values in totals.items():
        if values:
            averaged.append({"feature": name, "importance": round(sum(values) / len(values), 6)})
    averaged.sort(key=lambda item: -item["importance"])
    return averaged


def walk_forward_scores(bars_by_symbol, params=None):
    """Out-of-sample probabilities keyed by (symbol, time), plus fold diagnostics."""
    resolved = resolve(params)
    frame = build_frame(bars_by_symbol, resolved["horizon"])
    dates = frame["calendar"]
    splits = iter_splits(len(dates), resolved["train_days"], resolved["test_days"], resolved["horizon"], resolved["embargo"])
    predictions = {}
    fold_info = []
    importance_folds = []
    for split in splits:
        train_rows = [row for row in frame["rows"] if row_trainable(row, split["test_start"], resolved["embargo"])]
        test_rows = [
            row for row in frame["rows"]
            if split["test_start"] <= row["date_index"] < split["test_end"] and row["features"] is not None
        ]
        model, importance = _fit(train_rows, resolved["max_iter"])
        info = {
            "test_start": dates[split["test_start"]],
            "test_end": dates[split["test_end"] - 1],
            "test_start_index": split["test_start"],
            "n_train": len(train_rows),
            "train_last_label_end": max((row["label_end_index"] for row in train_rows), default=None),
            "skipped": model is None,
        }
        if model is not None and test_rows:
            for row, probability in zip(test_rows, _positive_proba(model, test_rows)):
                predictions[(row["symbol"], row["time"])] = probability
            importance_folds.append(importance)
        fold_info.append(info)
    return {
        "predictions": predictions,
        "folds": fold_info,
        "feature_importances": _average_importances(importance_folds),
        "frame": frame,
        "params": resolved,
    }


def latest_scores(bars_by_symbol, params=None):
    """Fit on every row whose label clears the embargo before the last date, score that date."""
    resolved = resolve(params)
    frame = build_frame(bars_by_symbol, resolved["horizon"])
    if not frame["calendar"]:
        return [], []
    last_index = len(frame["calendar"]) - 1
    train_rows = [row for row in frame["rows"] if row_trainable(row, last_index, resolved["embargo"])]
    test_rows = [row for row in frame["rows"] if row["date_index"] == last_index and row["features"] is not None]
    model, importance = _fit(train_rows, resolved["max_iter"])
    if model is None or not test_rows:
        return [], importance
    scored = []
    for row, probability in zip(test_rows, _positive_proba(model, test_rows)):
        scored.append({"symbol": row["symbol"], "time": row["time"], "probability": round(probability, 4)})
    scored.sort(key=lambda item: -item["probability"])
    for rank, item in enumerate(scored, start=1):
        item["rank"] = rank
    return scored, importance


def backtest(bars_by_symbol, balance, params=None, trade_start=None):
    resolved = resolve(params)
    if balance <= 0:
        raise ResearchError("balance must be positive")
    scored = walk_forward_scores(bars_by_symbol, resolved)
    predictions = scored["predictions"]
    prepared = scored["frame"]["prepared"]
    dates = scored["frame"]["calendar"]
    book = Book(balance, resolved["plan"], resolved["stamp_duty"])
    last_rebalance = None
    top_k = int(resolved["top_k"])
    every = int(resolved["rebalance_days"])
    threshold = float(resolved["min_probability"])
    started = False
    for index, day in enumerate(dates):
        if trade_start and day < trade_start:
            continue
        prices = prices_on(prepared, day)
        day_scores = {symbol: predictions[(symbol, day)] for symbol in prepared if (symbol, day) in predictions}
        if not day_scores and not started:
            continue
        started = True
        due = last_rebalance is None or index - last_rebalance >= every
        if not due or not day_scores:
            book.mark(day, prices)
            continue
        ranked = sorted(day_scores, key=lambda symbol: -day_scores[symbol])
        chosen = [symbol for symbol in ranked if day_scores[symbol] >= threshold][:top_k]
        weights = {symbol: 1 / len(chosen) for symbol in chosen} if chosen else {}
        rebalance_to(book, day, weights, prices, "ml")
        last_rebalance = index
    summary = summarize(book.equity, book.trades, balance)
    bench = benchmark(bars_by_symbol, balance, resolved, trade_start=book.equity[0]["time"] if book.equity else trade_start)
    bh = None
    if bench:
        portfolio = bench["portfolio"]
        bh = {"final_value": portfolio["final_value"], "return_pct": portfolio["return_pct"],
              "cagr_pct": portfolio["cagr_pct"], "sharpe": portfolio["sharpe"],
              "max_drawdown_pct": portfolio["max_drawdown_pct"]}
    latest = []
    if dates:
        last = dates[-1]
        for symbol in prepared:
            if (symbol, last) in predictions:
                latest.append({"symbol": symbol, "probability": round(predictions[(symbol, last)], 4)})
        latest.sort(key=lambda item: -item["probability"])
        for rank, item in enumerate(latest, start=1):
            item["rank"] = rank
    summary.update({
        "strategy": "ml",
        "params": {key: value for key, value in resolved.items()},
        "trades": book.trades,
        "equity": book.equity,
        "positions": [
            {"symbol": symbol, "shares": pos["shares"], "stop": pos.get("stop")}
            for symbol, pos in book.positions.items()
        ],
        "buy_and_hold": bh,
        "folds": [{key: value for key, value in fold.items()} for fold in scored["folds"]],
        "feature_importances": scored["feature_importances"],
        "latest_scores": latest,
    })
    return summary
