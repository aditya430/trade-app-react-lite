# Trade App Lite

A separate private deployment of the trading app, based on `de80f80`. The original application is unchanged. Lite starts with its own empty database, users, encrypted broker credentials and paper/account books.

Screeners contains **Index, Terminal (VCP / Momentum Leaders / EMA Near & Bounce / Flag & Pole / 52-week High Breakout / ATH Breakout), complete Relative Strength and Divergence**. Research contains Monthly 15, Weekly Cash, Weekly Cash 2.0 and VCP; Monthly Momentum, Weekly Momentum 12M and Leader Pullback to 21 EMA; Monthly Option Buying, Weekly Leadership Option Buying, NIFTY 9/21 EMA OTM, Price Action Options and NIFTY Supertrend. Admin contains **Users, Demo accounts and Upstox accounts**. Research requires a separate read-access grant; connection and execution controls are admin-only.

## Start locally

Use Python 3.12+ and Node 22. Create a new PostgreSQL database whose name contains `lite`.

```sh
cd trade-app-lite
python -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# Edit DATABASE_URL and replace APP_AUTH_SECRET with a long random secret.
cd react-dashboard
npm ci
npm run build
cd ..
./scripts/run_service.sh
```

Open `http://127.0.0.1:8001`. Create the first administrator, then connect an Upstox account and mark it as the **shared market data account**. Verify that its UCC matches. Initial market history and prepared rankings need to populate before fresh screeners and research books can show data. Missing history remains explicitly unavailable; the app does not manufacture trades or prices.

Keep the database and `state/` directory persistent. The authentication/encryption secret must survive restarts. Losing it loses access to stored encrypted credentials. Do not copy the full app’s `.env`, token files, users or runtime state into Lite.

## Deploy with Docker Compose

In `.env`, set a URL-safe random `LITE_POSTGRES_PASSWORD`, a long random `APP_AUTH_SECRET`, and optionally `INSTALL_DEMO=1`. Then run:

```sh
docker compose up --build -d
```

This runs one application process and PostgreSQL, with separate named volumes and port 8001 bound to localhost. Put the app behind your existing private HTTPS reverse proxy. Register the exact HTTPS `/api/integrations/upstox/callback` URL in each Upstox application.

Do not start a separate collector or multiple Uvicorn workers. Lite owns its shared feed, bounded scheduler, archive and history queue in the application process. Duplicate runtime owners are rejected.

## Accounts

Configure up to **three active accounts total**. Each has its own strategy selection, sizing, capital/loss limits, approval/automatic mode, fills, positions, order intents and audit trail. All share prepared signals, candles and one selected data feed. New entries start paused. Saving settings pauses entries; existing positions keep their exit monitoring.

Upstox connections use account-bound OAuth and verified UCCs. Configure registered static egress routing per account through `LITE_EGRESS_ROUTES_JSON`; confirm the selected route in Admin before arming. Order submissions are durable before HTTP, acknowledgements never count as fills, and unknown outcomes are reconciled rather than blindly resubmitted. A missing token or quote pauses execution for that account.

The futures adapter executes the frozen **futures leg**. The Monthly Momentum paper book also retains its original protective-put valuation for Research; that paper valuation is not a broker hedge order. The five option buying strategies execute their exact single long option. No selling/spread adapters are enabled.

Monthly and weekly option buying are **unhedged only**, with their existing two-entry premium rules, profit locks and 10/5 position limits. Account re-entries depend on that account’s actual target fill; no third entry is allowed.

Demo execution supports **all four selected Cash and all three Futures strategies**. Each account can enable its own strategies in approval or automatic mode. Cash sizing uses whole EQUITY shares within the configured rupee amount; Futures sizing uses whole exchange lots of the source's exact dated contract. A missing cash-market permission, symbol or contract leaves that entry unavailable. No segment or expiry is substituted. Options remain unavailable on Demo. Install its optional browser support when needed:

```sh
pip install -r requirements-demo.txt
python -m playwright install --with-deps chromium
```

One browser is started lazily, uses separate account contexts, serializes order flows and closes after inactivity. Use individual Demo user accounts, each with a different verified username. Positions, pending capital, strategy limits and account limits are kept separately. Overlapping strategies can hold the same stock; each exits only its own recorded allocation. A broker-net mismatch or uncertain receipt blocks further orders for that instrument until reconciled. No browser runs for an Upstox-only deployment. See [Demo execution and screener validation](docs/demo-and-flag-pole.md) for tested behavior and remaining account verification.

## Resource behavior

Only retained strategy jobs run. Removed features have no registered endpoints or worker startup. Weekly option buying keeps a private leadership parent tracker; Momentum Leaders retains its seven-source ranking merge. These dependencies are not extra visible trading workspaces.

Screeners read saved results. RS benchmark candles prepare once per completed session in the existing preparation lane; page reads use stored/reference instruments and candles. Terminal mounts one chart on selection and keeps at most three candle datasets. Hidden views stop polling; enabled chart studies use the existing incremental calculations. Saved daily history is reused and only missing requested cash ranges enter the shared downloader. Daily candles are retained, intraday retention remains 35 days, and the short minute buffer remains available for safe five-minute projection.

EMA Near & Bounce uses Main's daily cash EMA 10/20/50 rules and chart calculations. The existing read-model job checks provisional quotes at most every 30 minutes during market hours and completed saved candles after 6 PM IST. It adds no worker, continuous subscription or trading book. Charts reuse up to 251 saved warm-up sessions, distinguish the signal snapshot from later candles, and show Above/Below readings. Missing history stays unavailable; repaired recent candles invalidate preparation through one compact revision token. EMA period, Near/Bounce, Cash/F&O and RS filters are applied before pagination.

Flag & Pole uses a low in the **20 sessions before the high**, a run-up of **at least 25%**, a high **4–20 completed sessions old**, a subsequent pullback of **at most 12%**, and **RS ≥ 60**. A later equal or higher high resets the high's age. The entire pullback must stay within 12%, including intraday lows. The existing preparation lane checks saved daily candles in bounded batches at most once per five minutes unless its inputs change. Terminal reads the saved result; it never starts a scan or downloads history. Flag & Pole creates no Research strategy or trade.

Frozen Cash backtest summaries/curves and existing retained research attachments are included. Missing saved VCP/Monthly 15 backtests are not generated automatically or replaced by another strategy’s results.

See [validation](docs/validation.md) for measured scope and limitations. Production CPU/RAM depends on universe size, historical preparation, open positions and whether the optional demo browser is in use.

52-week High Breakout requires a confirmed completed close above the previous 52-calendar-week high and complete saved session coverage. ATH Breakout uses the highest high across all saved daily history, with the history start/count visible and lifetime coverage explicitly unverified. Both reuse one cached preparation pass; no new worker, subscription, history copy or download is added. See [high-breakout implementation and checks](docs/high-breakout-screeners.md).

## Tests

Use a separate database ending in `_test`; the test suite refuses other names.

```sh
pip install -r requirements-dev.txt
DATABASE_URL=postgresql+psycopg://localhost:5432/trade_app_lite_test pytest -q
cd react-dashboard
node --test src/*.test.js
npm run build
```

### Data, demo and notifications

Terminal now shares Main's compact setup badges, metrics and in-table New/Dropped filters. Optional DefineEdge data configuration is in Admin → Market data, with Upstox as default. Monthly, weekly and Leader 21 demo controls support account-scoped sizing, duplicate protection and rollover skipping. Admin → Telegram configures Lite-labelled receipts and verified manual replies. See [data setup](docs/market-data-provider.md) and [demo/Telegram setup](docs/demo-telegram.md). Install updated requirements, initialize the Lite schema, rebuild the frontend and restart before configuring these optional connections.
