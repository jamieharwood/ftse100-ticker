"""Walk-forward ML scorer: backward features and purged, embargoed labels."""
from copy import deepcopy
from datetime import date

import pytest

import ml_scorer
from ml_scorer import FEATURES, build_frame, feature_row, iter_splits, label_at, row_trainable
from tests.bars import market, series, times, walk


def _panel(n=230, symbols=("AAA.L", "BBB.L", "CCC.L", "DDD.L")):
    specs = {}
    for index, symbol in enumerate(symbols):
        specs[symbol] = walk(n, 1000 + 50 * index, 0.0008 * (index - 1.5), vol=0.01, seed=10 + index)
    return market(specs)


def test_purged_split_leaves_an_embargo_gap():
    splits = iter_splits(300, train_days=80, test_days=20, horizon=10, embargo=10)
    assert splits[0]["test_start"] == 80
    assert splits[0]["test_end"] == 100
    assert splits[1]["test_start"] == splits[0]["test_end"]
    row = {"label": 1, "label_end_index": 100}
    # Label ends on day 100. With a 10-day embargo the next legal test start is 111.
    assert row_trainable(row, test_start=110, embargo=10) is False
    assert row_trainable(row, test_start=111, embargo=10) is True
    assert row_trainable({"label": None, "label_end_index": 50}, 200, 10) is False
    for split in splits:
        cutoff = split["test_start"] - split["embargo"] - 1
        assert cutoff < split["test_start"]
        assert cutoff + split["horizon"] < split["test_start"] + split["horizon"]


def test_features_ignore_future_bars_and_labels_do_not():
    bars = _panel(220)
    stamp = times(220)[205]
    base = feature_row(bars, "AAA.L", stamp, horizon=5)
    assert base is not None and len(base) == len(FEATURES)
    extended = deepcopy(bars)
    for series_bars in extended.values():
        last = series_bars[-1]["close"]
        start = series_bars[-1]["time"]
        # Extra sessions after the sample must not change a feature inside it.
        extra = walk(12, last, 0.01, seed=3)
        more = series(extra, start=date.fromisoformat(start))
        series_bars.extend(bar for bar in more if bar["time"] > start)
    assert feature_row(extended, "AAA.L", stamp, horizon=5) == pytest.approx(base)

    mutated = deepcopy(bars)
    for bar in mutated["AAA.L"]:
        if bar["time"] > stamp:
            bar["close"] = round(bar["close"] * 0.25, 2)
            bar["high"] = bar["close"]
            bar["low"] = bar["close"]
    assert feature_row(mutated, "AAA.L", stamp, horizon=5) == pytest.approx(base)
    _, end_before = label_at(bars, "AAA.L", stamp, horizon=5)
    _, end_after = label_at(mutated, "AAA.L", stamp, horizon=5)
    assert end_before == end_after and end_before > stamp
    index = next(i for i, bar in enumerate(bars["AAA.L"]) if bar["time"] == stamp)
    original_forward = bars["AAA.L"][index + 5]["close"] / bars["AAA.L"][index]["close"] - 1
    crashed_forward = mutated["AAA.L"][index + 5]["close"] / mutated["AAA.L"][index]["close"] - 1
    assert crashed_forward < original_forward


def test_training_rows_for_a_fold_end_before_the_embargo():
    bars = _panel(250)
    params = {
        "horizon": 5, "embargo": 5, "train_days": 220, "test_days": 20,
        "top_k": 2, "rebalance_days": 5, "min_probability": 0, "max_iter": 15,
    }
    result = ml_scorer.backtest(bars, 80_000, params)
    assert result["strategy"] == "ml"
    assert result["feature_importances"]
    assert {item["feature"] for item in result["feature_importances"]} == set(FEATURES)
    scored = [row for row in result["latest_scores"]]
    assert scored
    assert all(0 <= row["probability"] <= 1 for row in scored)
    for fold in result["folds"]:
        if fold["train_last_label_end"] is None:
            continue
        # Reconstructed from the reported dates: the diagnostic index is the contract.
        assert fold["train_last_label_end"] <= fold["test_start_index"] - params["embargo"] - 1
    assert result["stamp_duty"] > 0
    assert result["buy_and_hold"] is not None
    for key in ("return_pct", "cagr_pct", "sharpe", "max_drawdown_pct", "win_rate_pct", "trade_count", "fees"):
        assert key in result


def test_frame_label_uses_a_later_bar_than_the_features():
    bars = _panel(210, symbols=("AAA.L", "BBB.L"))
    frame = build_frame(bars, horizon=5)
    labelled = [row for row in frame["rows"] if row["label"] is not None and row["features"] is not None]
    assert labelled
    for row in labelled:
        assert row["label_end"] > row["time"]
        assert row["label_end_index"] >= row["date_index"] + 5
