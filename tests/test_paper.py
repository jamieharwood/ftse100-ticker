"""Paper portfolio, signal refresh, and the research HTTP routes. No live database."""
from datetime import datetime

import pytest

import paper
import simulator
import webapp
from tests.bars import series, walk
from tests.memdb import MemDB

SHORT = {
    "top_k": 1, "rebalance_days": 5, "sma_trend": 10,
    "mom_short": 8, "mom_long": 12, "mom_skip": 2, "max_positions": 2,
}


def build_db():
    db = MemDB()
    for symbol, company, drift in (("HSBA.L", "HSBC", 0.004), ("BARC.L", "Barclays", 0.0), ("BP.L", "BP", -0.001)):
        db.constituents.insert_one({"symbol": symbol, "company": company, "sector": "Test", "in_index": True})
        for bar in series(walk(40, 1000, drift, seed=len(symbol))):
            db.prices.insert_one({
                "symbol": symbol,
                "date": datetime.strptime(bar["time"], "%Y-%m-%d"),
                "open": bar["open"], "high": bar["high"], "low": bar["low"],
                "close": bar["close"], "adj_close": bar["close"], "volume": bar["volume"],
            })
    return db


def client(db=None):
    return webapp.create_app(db or build_db()).test_client()


def test_reset_buy_and_sell_use_stamp_duty_and_commission():
    db = build_db()
    http = client(db)
    reset = http.post("/api/paper/reset", json={"capital": 10000, "strategy": "momentum"})
    assert reset.status_code == 200
    assert reset.get_json()["portfolio"]["cash"] == 10000

    # 100 shares at the seeded last close. Force the price by trading through the library
    # after pinning the last bar at 100 pence so the arithmetic is obvious: £1 per share.
    last = [doc for doc in db.prices.docs if doc["symbol"] == "HSBA.L"][-1]
    last["close"] = 100.0
    bought = http.post("/api/paper/trade", json={"symbol": "HSBA.L", "side": "buy", "shares": 100})
    body = bought.get_json()
    assert bought.status_code == 200
    trade = body["trades"][0]
    assert trade["value"] == 100
    assert trade["stamp_duty"] == 0.50
    assert trade["commission"] == 3.00
    assert body["portfolio"]["cash"] == pytest.approx(10000 - 100 - 3 - 0.50)
    assert body["positions"][0]["shares"] == 100
    assert body["positions"][0]["unrealised_pnl"] is not None

    too_big = http.post("/api/paper/trade", json={"symbol": "HSBA.L", "side": "buy", "shares": 100000})
    assert too_big.status_code == 400

    sold = http.post("/api/paper/trade", json={"symbol": "HSBA.L", "side": "sell", "shares": 100})
    closed = sold.get_json()
    assert sold.status_code == 200
    sale = closed["trades"][-1]
    assert sale["side"] == "sell" and sale["stamp_duty"] == 0 and sale["commission"] == 3
    assert closed["positions"] == []
    # Round trip P&L is the only thing that moved the cash, and it matches the sale.
    assert closed["portfolio"]["cash"] == pytest.approx(10000 + sale["pnl"])
    value, fee, duty = simulator.buy_costs(100, 1.00, "fixed", True)
    assert fee == 3 and duty == 0.5 and value == 100

    cleared = http.post("/api/paper/reset", json={"capital": 5000})
    assert cleared.get_json()["trades"] == []
    assert cleared.get_json()["portfolio"]["cash"] == 5000


def test_refresh_stores_signals_snapshot_and_apply_executes():
    db = build_db()
    http = client(db)
    http.post("/api/paper/reset", json={"capital": 20000, "plan": "tiered"})
    refreshed = http.post("/api/signals/refresh", json={"strategy": "momentum", "params": SHORT, "apply": False})
    body = refreshed.get_json()
    assert refreshed.status_code == 200
    rows = body["signals"]["signals"]
    assert rows
    assert {row["signal"] for row in rows} <= {"BUY", "HOLD", "EXIT", "FLAT"}
    assert all("rsi" in row and "atr_stop" in row and "above_sma200" in row for row in rows)
    assert body["snapshots"] and body["snapshots"][-1]["benchmark"] is not None
    assert body["signals"]["as_of"]

    applied = http.post("/api/signals/refresh", json={"strategy": "momentum", "params": SHORT, "apply": True})
    assert applied.status_code == 200
    view = applied.get_json()
    buys = [trade for trade in view["trades"] if trade["side"] == "buy"]
    assert buys
    assert all(trade["stamp_duty"] > 0 for trade in buys)
    assert all(trade["stamp_duty"] == 0 for trade in view["trades"] if trade["side"] == "sell")
    assert view["equity"] is not None
    # Tiered minimum is £1, so a buy's commission is at least that.
    assert buys[0]["commission"] >= 1

    again = http.get("/api/paper")
    assert again.status_code == 200
    assert again.get_json()["positions"]


def test_signal_actions_match_holdings():
    db = build_db()
    paper.reset(db, 20000, strategy="momentum", plan="fixed", stamp_duty=True)
    first = paper.refresh(db, "momentum", SHORT, apply=True)
    held = {pos["symbol"] for pos in first["positions"]}
    assert held
    doc = paper.compute_signals(db, "momentum", SHORT)
    for row in doc["signals"]:
        if row["symbol"] in held and row["allocation"] > 0:
            assert row["signal"] == "HOLD"
        if row["symbol"] in held and row["allocation"] == 0:
            assert row["signal"] == "EXIT"


def test_backtest_and_walkforward_routes():
    http = client()
    params = {"top_k": 1, "rebalance_days": 5, "sma_trend": 10, "mom_short": 8, "mom_long": 12, "mom_skip": 2}
    back = http.post("/api/backtest", json={"strategy": "momentum", "balance": 20000, "params": params})
    assert back.status_code == 200
    payload = back.get_json()
    for key in ("return_pct", "cagr_pct", "sharpe", "max_drawdown_pct", "win_rate_pct",
                "trade_count", "commission", "stamp_duty", "buy_and_hold", "per_symbol"):
        assert key in payload
    assert payload["stamp_duty"] > 0

    walked = http.post("/api/walkforward", json={
        "strategy": "momentum", "balance": 20000, "params": params,
        "train": 15, "validation": 10, "test": 10, "mode": "expanding",
        "param_grid": {"top_k": [1]},
    })
    assert walked.status_code == 200
    folds = walked.get_json()["folds"]
    assert folds
    for fold in folds:
        assert fold["val_end"] < fold["test_start"]
        assert fold["train_end"] < fold["test_start"]

    rejected = http.post("/api/walkforward", json={"strategy": "momentum", "train": 30, "validation": 30, "test": 30})
    assert rejected.status_code == 400
    assert http.post("/api/backtest", json={"strategy": "nope"}).status_code == 400
    assert http.post("/api/paper/trade", json={"symbol": "nope", "side": "buy", "shares": 1}).status_code == 400


def test_atr_signal_exposes_a_stop_level():
    http = client()
    params = {"max_positions": 2, "sma_trend": 10, "entry_days": 5, "atr_n": 5, "atr_mult": 2}
    response = http.post("/api/signals/refresh", json={"strategy": "atr_trend", "params": params, "apply": False})
    assert response.status_code == 200
    rows = response.get_json()["signals"]["signals"]
    assert rows
    assert any(row["atr_stop"] is not None for row in rows)
    assert any(row["signal"] in {"BUY", "HOLD", "EXIT", "FLAT"} for row in rows)
