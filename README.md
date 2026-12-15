# FTSE 100 Ticker

Downloads daily price history for the current FTSE 100 constituents from Yahoo Finance (via [`yfinance`](https://pypi.org/project/yfinance/)) and stores it in MongoDB. A web UI charts the stored prices as candlesticks and includes a trading simulator that backtests a commission-aware strategy against UK broker fees. A command-line option prints current prices.

![Web UI on the Stock graphs tab with candlestick charts for HSBC, BT Group and AstraZeneca](docs/screenshots/desktop.png)

## Contents

- [Features](#features)
- [How the loader works](#how-the-loader-works)
- [Requirements](#requirements)
- [Installation](#installation)
- [Configuration](#configuration)
- [Usage](#usage)
- [Web UI](#web-ui)
- [Trading simulator](#trading-simulator)
- [Scheduling](#scheduling)
- [Data model](#data-model)
- [Testing](#testing)
- [Project structure](#project-structure)
- [Troubleshooting](#troubleshooting)
- [Limitations](#limitations)
- [Contributing](#contributing)
- [License](#license)

## Features

- Loads daily open/high/low/close/adjusted close/volume for all FTSE 100 constituents in one batch download.
- Backfills full history (back to 1968 for the oldest constituents) with `--period max`.
- Idempotent: re-running never creates duplicate rows; existing days are updated in place.
- Keeps the constituent list current from Wikipedia and flags companies that leave the index.
- Keeps working if Wikipedia is unavailable by falling back to the last stored constituent list.
- Prints current (≈15 minute delayed) prices with `--quote`.
- Web UI with interactive candlestick charts for any selection of stocks.
- Trading simulator that backtests a commission-aware strategy on the stored prices, with UK commission and stamp duty.
- Lower-turnover books (cross-sectional momentum, uptrend RSI/Bollinger pullback, ATR trailing stop) with the same fees, plus a strict walk-forward test and a purged walk-forward ML scorer.
- A Signals tab and a MongoDB paper portfolio that can be refreshed after the London close.
- Timestamped logging and a non-zero exit code on failure, suitable for cron.

## How the loader works

1. Reads the current constituent list from the [FTSE 100 Wikipedia page](https://en.wikipedia.org/wiki/FTSE_100_Index). If the scrape fails or returns too few rows (fewer than 90), it uses the previously stored current constituents; if none are stored, the load fails.
2. Converts each EPIC to Yahoo Finance format (for example, `BT.A` becomes `BT-A.L`).
3. Downloads OHLCV history using `yfinance` and upserts constituent and price documents into MongoDB.

The constituent list is refreshed on every successful scrape. Companies leaving the index remain in the database with `in_index: false`. Price writes are idempotent: a rerun updates an existing symbol/date record, including the current day's bar.

## Requirements

- Python 3 (developed on 3.12)
- A reachable MongoDB instance (developed against MongoDB 8)
- Internet access to Wikipedia and Yahoo Finance
- Packages pinned in `requirements.txt`: `yfinance`, `pymongo`, `pandas`, `lxml`, `requests`, `flask` (web UI), `scikit-learn` (the ML scorer), and `pytest` for tests

## Installation

```bash
git clone https://github.com/jamieharwood/ftse100-ticker.git
cd ftse100-ticker
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

The MongoDB database (`stocks`) and its collections and indexes are created automatically on the first run.

## Configuration

| Setting | Default | How to change |
|---|---|---|
| MongoDB connection | `mongodb://storenator.bluelarma.com:27017` | `MONGO_URI` environment variable |
| Database name | `stocks` | `DB_NAME` constant in `ticker.py` |
| History period | `5d` | `ticker.py --period` option |
| Web UI address | `127.0.0.1:5000` | `webapp.py --host` and `--port` options |
| Commission rates and stamp duty | IBKR UK fixed/tiered, 0.5% | `COMMISSION_PLANS` and `STAMP_DUTY_RATE` in `simulator.py` |

```bash
MONGO_URI=mongodb://localhost:27017 .venv/bin/python ticker.py
```

`MONGO_URI` applies to both `ticker.py` and `webapp.py`, and accepts any standard [MongoDB connection string](https://www.mongodb.com/docs/manual/reference/connection-string/), including credentials if your server requires them.

## Usage

Load the last five days (the default):

```bash
.venv/bin/python ticker.py
```

```text
2026-10-30 08:39:27,960 INFO 100 symbols, 500 rows: 100 inserted, 100 updated
```

Choose a different [yfinance period](https://ranaroussi.github.io/yfinance/reference/api/yfinance.download.html), for example to backfill full history:

```bash
.venv/bin/python ticker.py --period 1mo
.venv/bin/python ticker.py --period max
```

Print current prices without writing price history:

```bash
.venv/bin/python ticker.py --quote HSBA BT.A
.venv/bin/python ticker.py --quote
```

```text
HSBA.L      1283.40p  2026-10-30 08:24
BT-A.L       224.40p  2026-10-30 08:17
```

Provide EPICs (`BT.A`) or Yahoo symbols (`BT-A.L`), in any case. With no symbols, `--quote` uses the stored current constituents, so a MongoDB connection is still required. It shows the latest available one-minute price bar and its time; this is typically delayed by about 15 minutes, and outside trading hours it is the last close.

Run `.venv/bin/python ticker.py --help` for all options.

## Web UI

`webapp.py` serves a page of daily candlestick charts and the [trading simulator](#trading-simulator), using the data in MongoDB. Run `ticker.py` first to load prices:

```bash
.venv/bin/python webapp.py                  # http://127.0.0.1:5000
.venv/bin/python webapp.py --host 0.0.0.0   # also reachable from other machines on the LAN
```

- Tick stocks in the sidebar (searchable by company, symbol or sector) to add a chart for each; untick or press × to remove one.
- Choose a date range: 1M, 3M, 6M, 1Y, 5Y or Max.
- Each chart shows candles, volume, the latest close and its change from the previous day. Hover to see a day's open, high, low, close and volume.
- Scrolling or zooming one chart moves all the others to the same dates.
- **Refresh full history** in the header does the same as `ticker.py --period max`: it downloads every stock's prices as far back as Yahoo has them and updates MongoDB. This can take a few minutes. It keeps running if you close the page, and the charts reload when it finishes. Simulator, walk-forward and ML results are cleared because the prices may have changed.
- A **back to top** button appears in the bottom-right corner of the Stock graphs tab once you scroll down.
- The main area has five tabs: **Stock graphs**, **Simulator**, **Walk-forward**, **ML scorer** and **Signals**. The left arrow and right arrow keys also switch between them.
- The selection, range and open tab are kept in the URL, so you can bookmark a view, e.g. `/?symbols=HSBA.L,BT-A.L&range=6m&view=sim`. Other views are `walk`, `ml` and `signals`.

Stocks are shown as separate charts rather than overlaid because their prices differ by orders of magnitude. Charts are drawn with [TradingView Lightweight Charts](https://github.com/tradingview/lightweight-charts) 4.2.0, loaded from unpkg, so the browser needs internet access.

The page uses these JSON endpoints:

| Endpoint | Returns |
|---|---|
| `GET /api/stocks` | Current constituents: `symbol`, `company`, `sector`, sorted by company |
| `GET /api/prices/<symbol>?start=YYYY-MM-DD` | Daily bars `time`, `open`, `high`, `low`, `close`, `volume` in date order; `start` is optional |
| `POST /api/simulate` | Runs the dip-buyer; body `{"balances": {"HSBA.L": 1000}, "start": "YYYY-MM-DD", "params": {...}}` |
| `POST /api/backtest` | Portfolio backtest. Body `{"strategy": "momentum"\|"rsi_pullback"\|"atr_trend"\|"dip", "symbols": ["HSBA.L"], "balance": 10000, "start": "YYYY-MM-DD", "params": {...}}`. Omit `symbols` to use every current constituent |
| `POST /api/walkforward` | Out-of-sample walk-forward. Adds `mode` (`expanding` or `rolling`), `train`, `validation`, `test` (trading days) and an optional `param_grid` |
| `POST /api/ml/backtest` | Purged walk-forward ML scorer. `params.horizon` is 20 or 60; the embargo defaults to that horizon |
| `GET /api/signals?strategy=` | Latest post-close BUY / HOLD / EXIT ranks (read-only) |
| `POST /api/signals/refresh` | Recompute signals, store them, and mark the paper book to market. `{"strategy", "apply": true}` also executes the orders |
| `GET /api/paper` | Cash, open positions, unrealised P&L, trades, equity snapshots and the fee-aware equal-weight buy & hold |
| `POST /api/paper/reset` | `{"capital": 10000}` clears the book |
| `POST /api/paper/trade` | Manual fill at the latest close: `{"symbol", "side": "buy"\|"sell", "shares"}` |
| `POST /api/paper/apply` | Recompute and execute the current strategy's signals |
| `POST /api/refresh-history` | Starts a full-history download in the background, or joins the one already running; returns `202` and `{"status": "running"}` |
| `GET /api/refresh-history` | Status of the latest refresh since the server started: `idle`, `running`, `done` (with `symbols`, `rows`, `inserted`, `updated`, `missing`) or `failed` (with `error`) |

The page follows the system light or dark theme and stacks the stock list above the charts on narrow screens:

<p>
  <img src="docs/screenshots/desktop-dark.png" alt="Dark theme: five years of Barclays and Lloyds Banking Group" width="72%">
  &nbsp;
  <img src="docs/screenshots/mobile.png" alt="Phone layout with the stock list above the charts" width="24%">
</p>

This uses Flask's built-in server, which is fine for personal use on a home network. Don't expose it to the internet.

## Docker

`Dockerfile` packages the web UI, the research books and `signals.py` on `python:3.12-slim`. `compose.yaml` builds the image; `compose.ugreen.yaml` pulls the published image and serves it on port 8082. Both name the image `${DOCKERHUB_USERNAME}/ftse100-ticker`, so set that variable before you build or pull.

```bash
docker compose build
docker compose up
docker compose run --rm web python ticker.py --period max   # full history load
docker compose run --rm web python signals.py               # post-close signals, no orders
```

The image installs `requirements.txt` and copies the runtime modules plus `static/`. Schema files stay in the repo; the app does not read them.

## Trading simulator

The **Trading simulator** tab backtests a trading strategy on the stored daily prices of the selected stocks, over the selected date range. Each stock trades separately from its own starting balance, set in the **Starting balances** list on that tab. Stocks use the default balance until you change theirs.

![Trading simulator tab with settings, per-stock starting balances and results grouped into Profit, Loss and Flat tabs](docs/screenshots/simulator.png)

### Strategy

On each trading day the simulator looks at the closing price, the "current price" for that day, and decides:

- **Buy** when the stock holds no position and the close is at least *Buy when below average by* % below its *Moving average* of closing prices. It buys as many whole shares as the cash (or *Max per trade*) covers after commission and stamp duty.
- **Sell (target)** when selling at the close would return the full cost of the position, including the purchase commission, stamp duty and the sell commission, plus the *Profit target*. A target sale therefore never loses money after fees.
- **Sell (stop)** when the close falls *Stop loss* % below the purchase price (0 turns this off).
- Otherwise **hold**.

Trades fill at the day's closing price. Bars just before the range seed the moving average, so trading can start on the first day of the range. A position still open at the end is valued at what selling it on the last day would raise.

### Costs

Commission follows the [Interactive Brokers UK (GBP) rates](https://www.interactivebrokers.co.uk/en/pricing/commissions-stocks.php?region=europe) for IB SmartRouting:

| Plan | Commission per order |
|---|---|
| Fixed (default) | 0.05% of trade value, minimum £3 |
| Tiered | 0.05% of trade value, minimum £1 (for monthly volume up to £40M); exchange and clearing fees are charged on top and aren't modelled |

UK stamp duty of 0.5% is added to every purchase (it can be switched off, for example for the few FTSE 100 shares registered outside the UK that are exempt). The rates are in `COMMISSION_PLANS` and `STAMP_DUTY_RATE` in `simulator.py`.

### Results

On the **Stock graphs** tab, each stock's chart shows buy (B), sell (S) and stop-loss (Stop) markers, the simulated end value, return, trade count with wins and losses, commission and stamp duty paid, any position still held, and a table of every trade. The simulator tab groups the stocks into three tabs, **Profit**, **Loss** and **Flat** (no gain or loss, usually because no trades were made), each showing its stock count. Each tab's table starts sorted by stock name (A–Z). Click any column heading to sort by it, and click again to reverse. Numeric columns sort highest first on the first click. The column headings, the total for all stocks and the total for the open tab stay pinned at the top of the table while its stocks scroll, and sorting never moves the two total rows.

Click a stock in the results to open its trades in a popup. Each buy is paired with the sell that closed it, showing the dates, prices, shares, days held, amount invested, fees on both sides, profit after fees and return. A position still open at the end appears as **Still held**, valued at the last close. The popup's total adds up exactly to the stock's profit in the table, because every trade settles in whole pence. **View on chart** jumps to the stock's chart with the same trades marked. Every result is compared with **buy & hold**: buying on the first day with the same balance and fees and holding to the end.

With small balances the fees dominate. Every round trip costs about 0.6% (0.5% stamp duty plus commission) before minimums, and a £3 minimum is 0.3% of a £1,000 trade each way. Over most stocks and periods tested so far the strategy has trailed buy & hold. Use the simulator to explore how balance, thresholds and fees change that, but treat it as a model: it trades at closing prices with no slippage, spread or dividends.

### Lower-turnover books

The strategy menu on the Simulator tab also runs three books built to survive that 0.5% stamp duty. They share one balance (the starting balance), not a separate pot per stock, and they report total return, CAGR, Sharpe, max drawdown, win rate, trade count, commission, stamp duty, and an equal-weight buy & hold of the same names.

- **Cross-sectional momentum** rebalances about every 21 sessions into the top 10 names by the average of the 6-month return and the 12-month return skipping the last month. If an equal-weight basket of the selected names is below its 200-day average, the book goes to cash and waits until the next rebalance to buy again.
- **Uptrend RSI / Bollinger** buys a slot only when the close is above the 200-day average and either RSI is oversold or the close is under the lower Bollinger band. It will not resize the other holdings to make room. It exits after a minimum hold once RSI recovers or price is back through the middle band, and immediately if the close loses the 200-day average.
- **ATR trailing stop** buys a close through the prior 20-day high, again only above the 200-day average, and trails a stop 3 ATRs under the close. The stop only ratchets up.

The **Walk-forward** tab repeats the test in blocks. Parameters are chosen on a validation window that ends where the test window starts; the stitched result is only those test blocks. Expanding mode grows the train window; rolling mode keeps it a fixed length. The **ML scorer** tab fits a histogram gradient booster on backward-looking features (multi-horizon returns, 20- and 60-day volatility, volume ratio and z-score, RSI, distance from the 50- and 200-day averages, and strength versus the cross-sectional median and the equal-weight basket). The label is whether the next 20 or 60 sessions beat the cross-sectional median. A training row is used only when that label ends at least one horizon before the test, so the fit cannot see the period it is scored on. The book then holds the highest probabilities and pays the same fees.

### Signals and the paper portfolio

The **Signals** tab ranks the stored constituents from the latest close: BUY, HOLD or EXIT, plus rank, score, outperformance probability when a model can be fit, the 200-day trend, both momentum windows, RSI, the ATR stop and a suggested weight. **Refresh signals** writes that list and a mark-to-market snapshot. **Apply to paper book** turns BUY and EXIT into fills. **Reset capital** starts the book again (default £10,000). Buys pay stamp duty and commission; sells pay commission only. Open positions show unrealised P&L net of a hypothetical sale commission, and the ATR stop when the ATR strategy is running. The equity curve is the paper book against a fee-aware equal-weight buy & hold taken at the first mark.

The same refresh from the shell, after `ticker.py` has stored the session:

```bash
.venv/bin/python signals.py                         # signals + mark to market, no orders
.venv/bin/python signals.py --strategy ml --top-k 10
.venv/bin/python signals.py --reset 10000 --apply   # new book, then execute today's signals
```

## Scheduling

To load prices every weekday after the London Stock Exchange closes (16:30 UK time), add a crontab entry with `crontab -e`:

```cron
30 17 * * 1-5 cd /path/to/ftse100-ticker && .venv/bin/python ticker.py >> ticker.log 2>&1
45 17 * * 1-5 cd /path/to/ftse100-ticker && .venv/bin/python signals.py --apply >> ticker.log 2>&1
```

The second line recomputes post-close signals and executes them in the paper portfolio. Drop `--apply` to refresh the ranks and the equity snapshot without trading. The time is in the machine's timezone, so this assumes `Europe/London`. Cron only runs while the machine is on; the default five-day window fills in up to four missed trading days, and anything older needs a manual `--period 1mo` run.

Each run logs timestamped lines. Search the log for `WARNING` (constituent fallback, symbols with no data) or `ERROR` (failed run):

```bash
grep -E 'WARNING|ERROR' ticker.log
```

## Data model

`constituents` stores one document per symbol, uniquely indexed by `symbol`. Current members have `in_index: true`; former members remain with `in_index: false`:

```text
symbol, epic, company, isin, sector, in_index
```

`prices` stores one document per symbol and trading date, uniquely indexed by `(symbol, date)`. Dates are stored as naive midnight timestamps in the exchange-local day, so reruns update the same daily record:

```text
symbol, date, open, high, low, close, adj_close, volume
```

The paper book uses four more collections, written by `paper.py` and `signals.py`:

- `paper_portfolio` — one document (`_id` `"default"`): cash, starting capital, strategy, open positions and the buy-and-hold benchmark
- `paper_trades` — one fill, with commission and stamp duty
- `paper_snapshots` — one mark-to-market per session (replaced if that date is refreshed)
- `paper_signals` — the latest signal document (`_id` `"latest"`) and one history document per refresh

The full schemas, as MongoDB `$jsonSchema` validators plus index definitions, are in [`schema/`](schema). The live collections don't enforce them. To turn on validation for a collection, apply its validator in `mongosh`:

```js
use stocks
db.runCommand({ collMod: "prices", validator: <the "validator" object from schema/prices.json>, validationLevel: "strict" })
```

Example query in `mongosh`:

```js
use stocks
db.prices.find({ symbol: "HSBA.L" }).sort({ date: -1 }).limit(5)
```

## Testing

The tests run offline and need no MongoDB or internet access:

```bash
.venv/bin/python -m pytest tests                # all tests
.venv/bin/python -m pytest tests -k price_docs  # tests matching a name
```

They cover symbol conversion, date normalisation (which the duplicate protection depends on), skipping days without prices, the constituent fallback, the web API, the simulator's fees, the lower-turnover books, walk-forward window boundaries (the validation slice ends before the test), purged ML labels, and paper-portfolio fills. Nothing in the suite opens a network connection or a real database.

## Project structure

```text
ticker.py            # loader and --quote command
webapp.py            # Flask web UI and JSON API
simulator.py         # dip-buyer backtest and the UK fee model shared by every book
indicators.py        # backward-looking SMA, RSI, Bollinger, ATR, returns, volatility
metrics.py           # return, CAGR, Sharpe, drawdown, win rate, fees
strategies.py        # momentum, RSI/Bollinger and ATR books, plus signal rows
walkforward.py       # expanding and rolling out-of-sample splits
ml_scorer.py         # purged walk-forward gradient-boosting scorer
paper.py             # paper portfolio, signals and mark-to-market
signals.py           # post-close CLI (`python signals.py`)
static/index.html    # candlestick chart page
Dockerfile           # web UI image on python:3.12-slim
compose.yaml         # build and run the image
compose.ugreen.yaml  # pull the published image on the NAS
.dockerignore        # allowlist of files copied into the image
docs/screenshots/    # README images
tests/               # offline unit tests
requirements.txt     # pinned dependencies
schema/              # MongoDB $jsonSchema and indexes for each collection
CLAUDE.md            # notes for Claude Code
```

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `ERROR Failed` with a `ServerSelectionTimeoutError` | MongoDB isn't reachable. Check the host is up and `MONGO_URI` is correct. |
| `WARNING Constituent scrape failed ...` | Wikipedia was unreachable or its table layout changed. The load still ran using the stored list. If it persists, update `get_ftse100_constituents()`. |
| `WARNING No data for: ...` | Yahoo returned nothing for those symbols, usually a temporary Yahoo problem or a symbol format Yahoo doesn't recognise. |
| `ERROR ... No price data returned for any of 100 symbols` | Yahoo is unreachable or rate-limiting. Try again later. |
| A date is missing for every stock | Yahoo hasn't published that day yet. A later run with the default period fills it in. |
| `ModuleNotFoundError` | Run with `.venv/bin/python`, or install the requirements into the virtual environment. |
| Web UI shows "Couldn't load the stock list" | `webapp.py` can't reach MongoDB, or `constituents` is empty. Check `MONGO_URI` and run `ticker.py` once. |
| "Simulation failed: ... Not Found" | The running `webapp.py` predates the simulator. Restart it after pulling changes; Flask's server doesn't reload code. |
| A stock shows "No price data for this range" | Nothing is stored for that period, e.g. the company listed recently. Choose a longer range or backfill with `--period max`. |

## Limitations

- Prices from the London Stock Exchange are in pence (GBp), not pounds.
- Yahoo Finance data is unofficial, delayed, and may contain gaps; `yfinance` is not affiliated with Yahoo.
- History covers today's constituents only. Companies that left the index before they were first recorded aren't included, so historical index membership can't be reconstructed from this data.
- `yfinance` changes often; versions are pinned, so upgrade deliberately and re-run the tests.
- The trading simulator is a backtest on daily closing prices. It makes at most one decision per stock per day and ignores the bid-ask spread, slippage and dividends, so real trading would do somewhat worse. Past results don't predict future returns.
- The web UI has no login and uses Flask's development server; keep it on a trusted network.

## Contributing

1. Create a branch from `main`.
2. Make your change and add or update tests in `tests/`.
3. Run `.venv/bin/python -m pytest tests`.
4. Open a pull request.

## License

No license has been chosen yet. Until one is added, all rights are reserved.
