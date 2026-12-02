# Trade App Lite

A separate private deployment of the trading app, based on `de80f80`. The original application is unchanged. Lite starts with its own empty database, users, encrypted broker credentials and paper/account books.

Screeners contains **Index, Terminal (VCP / Momentum Leaders), complete Relative Strength and Divergence**. Research contains Monthly 15, Weekly Cash, Weekly Cash 2.0 and VCP; Monthly Momentum, Weekly Momentum 12M and Leader Pullback to 21 EMA; Monthly Option Buying, Weekly Leadership Option Buying, NIFTY 9/21 EMA OTM, Price Action Options and NIFTY Supertrend. Admin contains **Users, Demo accounts and Upstox accounts**. Research requires a separate read-access grant; connection and execution controls are admin-only.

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

Demo execution retains **Monthly Momentum futures only**. Other demo strategies are unavailable. Install its optional browser support when needed:

```sh
pip install -r requirements-demo.txt
python -m playwright install --with-deps chromium
```

One browser is started lazily, uses separate account contexts, serializes order flows and closes after inactivity. No browser runs for an Upstox-only deployment. Development verification uses mocks; funded trades are not part of the test suite.

## Resource behavior

Only retained strategy jobs run. Removed features have no registered endpoints or worker startup. Weekly option buying keeps a private leadership parent tracker; Momentum Leaders retains its seven-source ranking merge. These dependencies are not extra visible trading workspaces.

Screeners read saved results. RS benchmark candles prepare once per completed session in the existing preparation lane; page reads use stored/reference instruments and candles. Terminal mounts one chart on selection and keeps at most three candle datasets. Hidden views stop polling; enabled chart studies use the existing incremental calculations. Saved daily history is reused and only missing requested cash ranges enter the shared downloader. Daily candles are retained, intraday retention remains 35 days, and the short minute buffer remains available for safe five-minute projection.

Frozen Cash backtest summaries/curves and existing retained research attachments are included. Missing saved VCP/Monthly 15 backtests are not generated automatically or replaced by another strategy’s results.

See [validation](docs/validation.md) for measured scope and limitations. Production CPU/RAM depends on universe size, historical preparation, open positions and whether the optional demo browser is in use.

## Tests

Use a separate database ending in `_test`; the test suite refuses other names.

```sh
pip install -r requirements-dev.txt
DATABASE_URL=postgresql+psycopg://localhost:5432/trade_app_lite_test pytest -q
cd react-dashboard
node --test src/*.test.js
npm run build
```
