"""Costs, metrics, lower-turnover strategies, and walk-forward information boundaries."""
from copy import deepcopy

import pytest

import simulator
import strategies
import walkforward
from metrics import summarize
from strategies import Book
from tests.bars import market, series, times, walk


def test_metrics_on_a_known_curve():
    equity = [
        {"time": "2024-01-02", "equity": 100},
        {"time": "2024-01-03", "equity": 110},
        {"time": "2024-01-04", "equity": 99},
        {"time": "2024-01-05", "equity": 120},
    ]
    trades = [
        {"side": "sell", "pnl": 5, "commission": 3, "stamp_duty": 0},
        {"side": "sell", "pnl": -2, "commission": 3, "stamp_duty": 0},
        {"side": "buy", "pnl": None, "commission": 3, "stamp_duty": 1.5},
    ]
    stats = summarize(equity, trades, 100)
    assert stats["return_pct"] == 20
    assert stats["final_value"] == 120
    assert stats["max_drawdown_pct"] == pytest.approx(10, abs=0.05)  # 110 -> 99
    assert stats["win_rate_pct"] == 50
    assert stats["trade_count"] == 3
    assert stats["fees"] == pytest.approx(10.5)
    assert stats["cagr_pct"] > 0
    assert stats["sharpe"] != 0


def test_book_charges_stamp_duty_on_buys_and_minimum_commission():
    book = Book(1000, "fixed", True)
    assert book.buy("HSBA.L", 100, 200, "2024-01-02", "test")  # £2 x 100 = £200
    buy = book.trades[0]
    assert buy["value"] == 200
    assert buy["stamp_duty"] == 1.00  # 0.5% of £200
    assert buy["commission"] == 3.00  # 0.05% is £0.10, under the £3 minimum
    assert book.cash == pytest.approx(1000 - 200 - 3 - 1)
    assert book.sell("HSBA.L", 100, 220, "2024-01-03", "test")
    sell = book.trades[1]
    assert sell["stamp_duty"] == 0
    assert sell["commission"] == 3.00
    assert sell["pnl"] == pytest.approx(book.cash - 1000)
    assert book.buy("HSBA.L", 10000, 200, "2024-01-04", "test") is False


def test_momentum_prefers_the_leader_and_trades_infrequently():
    params = {
        "top_k": 1, "rebalance_days": 8, "sma_trend": 20,
        "mom_short": 15, "mom_long": 30, "mom_skip": 5,
    }
    n = 90
    bars = market({
        "AAA.L": walk(n, 1000, 0.004, seed=1),
        "BBB.L": walk(n, 1000, 0.0, seed=2),
        "CCC.L": walk(n, 1000, -0.001, seed=3),
    })
    result = strategies.run("momentum", bars, 50_000, params)
    buys = [trade for trade in result["trades"] if trade["side"] == "buy"]
    assert buys and all(trade["symbol"] == "AAA.L" for trade in buys)
    assert result["stamp_duty"] > 0
    assert all(trade["stamp_duty"] == 0 for trade in result["trades"] if trade["side"] == "sell")
    assert all(trade["stamp_duty"] == pytest.approx(round(trade["value"] * 0.005, 2)) for trade in buys)
    assert result["trade_count"] < n / 4
    assert result["buy_and_hold"]["return_pct"] != result["return_pct"] or result["trades"]
    for key in ("cagr_pct", "sharpe", "max_drawdown_pct", "win_rate_pct", "fees"):
        assert key in result
    assert "AAA.L" in result["per_symbol"]
    assert result["per_symbol"]["AAA.L"]["buy_and_hold"]["final_value"] > 0


def test_momentum_steps_to_cash_when_the_index_breaks_its_average():
    params = {"top_k": 1, "rebalance_days": 5, "sma_trend": 10, "mom_short": 8, "mom_long": 12, "mom_skip": 2}
    up = walk(25, 1000, 0.006, seed=1)
    last = up[-1]
    down = []
    price = last
    for _ in range(20):
        price *= 0.97
        down.append(round(price, 2))
    flat = [1000] * 45
    bars = market({"AAA.L": up + down, "BBB.L": flat})
    result = strategies.run("momentum", bars, 50_000, params)
    assert any(trade["side"] == "buy" for trade in result["trades"])
    assert any(trade["reason"] == "trend" for trade in result["trades"])
    assert result["positions"] == []
    assert result["stamp_duty"] > 0


def test_momentum_ignores_prices_after_the_decision():
    params = {"top_k": 1, "rebalance_days": 5, "sma_trend": 15, "mom_short": 10, "mom_long": 20, "mom_skip": 3}
    bars = market({"AAA.L": walk(70, 1000, 0.003, seed=4), "BBB.L": walk(70, 800, 0.0, seed=5)})
    cutoff = times(70)[50]
    original = strategies.run("momentum", bars, 40_000, params)
    corrupted = deepcopy(bars)
    for series_bars in corrupted.values():
        for bar in series_bars:
            if bar["time"] > cutoff:
                bar["close"] = 1
                bar["high"] = 1
                bar["low"] = 1
                bar["open"] = 1
    changed = strategies.run("momentum", corrupted, 40_000, params)
    before = [trade for trade in original["trades"] if trade["time"] <= cutoff]
    after = [trade for trade in changed["trades"] if trade["time"] <= cutoff]
    assert before == after
    assert before  # the window really did trade, so the comparison is meaningful


def test_rsi_buys_a_pullback_only_in_an_uptrend():
    # The trend average is much slower than the Bollinger window, so a pullback
    # can tag the band without breaking the uptrend. Defaults use 200 vs 20.
    params = {
        "max_positions": 1, "sma_trend": 80, "rsi_buy": 40, "rsi_exit": 60,
        "min_hold": 2, "cooldown": 5, "bb_n": 20, "bb_k": 2,
    }
    rise = walk(120, 800, 0.003, seed=1)
    price = rise[-1]
    dip = []
    for _ in range(6):
        price *= 0.985
        dip.append(round(price, 2))
    rebound = []
    for _ in range(15):
        price *= 1.006
        rebound.append(round(price, 2))
    up = market({"AAA.L": rise + dip + rebound})
    result = strategies.run("rsi_pullback", up, 30_000, params)
    assert any(trade["side"] == "buy" for trade in result["trades"])
    assert result["stamp_duty"] > 0
    assert result["trade_count"] < len(rise) / 3

    down = market({"AAA.L": walk(80, 1000, -0.004, seed=2)})
    assert strategies.run("rsi_pullback", down, 30_000, params)["trades"] == []


def test_atr_enters_on_a_breakout_and_exits_on_the_trail():
    params = {"max_positions": 1, "sma_trend": 20, "entry_days": 10, "atr_n": 14, "atr_mult": 2.5, "cooldown": 5}
    flat = [1000] * 40
    price = 1000
    trend = []
    for _ in range(25):
        price *= 1.01
        trend.append(round(price, 2))
    for _ in range(12):
        price *= 0.97
        trend.append(round(price, 2))
    bars = market({"AAA.L": flat + trend})
    # Keep the flat section from looking like a breakout: highs sit above the close.
    for bar in bars["AAA.L"][:40]:
        bar["high"] = round(bar["close"] * 1.01, 2)
        bar["low"] = round(bar["close"] * 0.99, 2)
    result = strategies.run("atr_trend", bars, 30_000, params)
    assert any(trade["reason"] == "atr_entry" for trade in result["trades"])
    assert any(trade["reason"] == "atr_stop" for trade in result["trades"])
    assert result["stamp_duty"] > 0
    assert result["trade_count"] < 20


def test_walk_forward_windows_do_not_overlap_and_rolling_train_moves():
    expanding = walkforward.folds(300, 100, 50, 50, "expanding")
    assert expanding[0]["train"] == (0, 100)
    assert expanding[0]["val"] == (100, 150)
    assert expanding[0]["test"] == (150, 200)
    assert expanding[1]["train"] == (0, 150)
    assert expanding[1]["test"] == (200, 250)
    rolling = walkforward.folds(300, 100, 50, 50, "rolling")
    assert rolling[1]["train"] == (50, 150)
    previous = None
    for window in expanding:
        assert window["train"][1] <= window["val"][0] <= window["val"][1] <= window["test"][0]
        if previous:
            assert previous["test"][1] <= window["test"][0]
        previous = window
    with pytest.raises(walkforward.ResearchError):
        walkforward.folds(30, 20, 20, 20, "expanding")


def test_walk_forward_selection_never_sees_the_test_window(monkeypatch):
    seen = []

    def fake(name, bars, balance, params, trade_start=None):
        del name, balance
        stamps = sorted(bar["time"] for series_bars in bars.values() for bar in series_bars)
        seen.append({"trade_start": trade_start, "last": stamps[-1] if stamps else None, "top_k": params.get("top_k")})
        score = 3 if params.get("top_k") == 1 else 1
        return {
            "sharpe": score, "return_pct": score, "trade_count": 1, "final_value": 10_000,
            "equity": [{"time": trade_start or stamps[0], "equity": 10_000}],
            "trades": [], "stamp_duty": 0, "commission": 0, "max_drawdown_pct": 0,
        }

    monkeypatch.setattr(walkforward, "run_strategy", fake)
    bars = market({"AAA.L": walk(80, 1000, 0.001, seed=1), "BBB.L": walk(80, 1000, 0.0, seed=2)})
    result = walkforward.run(
        "momentum", bars, 10_000, {"sma_trend": 10, "mom_short": 5, "mom_long": 10, "mom_skip": 2},
        train=30, validation=15, test=15, mode="expanding", param_grid={"top_k": [1, 3]},
    )
    assert result["folds"]
    assert all(fold["params"]["top_k"] == 1 for fold in result["folds"])
    for fold in result["folds"]:
        validation_calls = [call for call in seen if call["trade_start"] == fold["val_start"]]
        assert validation_calls
        assert all(call["last"] < fold["test_start"] for call in validation_calls)


def test_out_of_sample_trades_stay_inside_test_windows():
    params = {"top_k": 1, "rebalance_days": 5, "sma_trend": 8, "mom_short": 5, "mom_long": 10, "mom_skip": 2}
    bars = market({
        "AAA.L": walk(80, 1000, 0.004, seed=1),
        "BBB.L": walk(80, 1000, -0.001, seed=2),
    })
    result = walkforward.run(
        "momentum", bars, 40_000, params, train=25, validation=15, test=15,
        mode="rolling", param_grid={"top_k": [1]},
    )
    windows = [(fold["test_start"], fold["test_end"]) for fold in result["folds"]]
    assert windows
    for trade in result["trades"]:
        assert any(start <= trade["time"] <= end for start, end in windows)
    assert result["buy_and_hold"] is not None
    assert "sharpe" in result and "max_drawdown_pct" in result
