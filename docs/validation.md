# Trade App Lite validation

Baseline validated locally on 2 December 2026. The source application remains at `de80f80e370dfc7462c57e93714be596b920f884`, with no tracked-file changes. The subsequent all-Cash/Futures Demo and Flag & Pole update is recorded in [3 December validation](demo-and-flag-pole.md); the measurements and test counts below describe this earlier baseline.

## Delivered scope

| Section | Included |
| --- | --- |
| Screeners | Index Details; Terminal with VCP and Momentum Leaders; complete Relative Strength; Divergence |
| Cash Research | Monthly 15; Weekly Cash; Weekly Cash 2.0; VCP |
| Futures Research | Monthly Momentum; Weekly Momentum 12M; Leader Pullback to 21 EMA |
| Options Research | Monthly Option Buying; Weekly Leadership Option Buying; NIFTY 9/21 EMA OTM; Price Action Options; NIFTY Supertrend |
| Admin | Users; Demo accounts; Upstox accounts |

The weekly option book retains its private leadership parent tracker. Momentum Leaders retains its existing seven-source analytical merge and Top 25 limit. Neither dependency creates another visible Research strategy. Monthly and weekly buying expose their unhedged books only. Removed strategies have no registered scanner endpoints or scheduled execution jobs. Shared pure helpers remain where the retained features need them.

## Automated checks

- **173 Python tests passed.** Coverage includes retained strategy rules, catalogue/access boundaries, saved Terminal reads, candle/history recovery, account isolation, account limits, verified OAuth identity, actual/partial/duplicate fills, uncertain submissions, restart reconciliation, pause races, account-specific option re-entry and ownership loss. Two dependency deprecation warnings remain in Starlette's test client.
- **260 JavaScript tests passed.** Coverage includes chart paging, incremental studies, corrected bars, layouts, table data, navigation and visibility polling.
- Production frontend build passed. New runtime/account modules pass Ruff checks.
- An independent empty PostgreSQL database initialized **48 tables**, created its first administrator and started/stopped the actual application lifespan. All twelve selected strategy snapshots and the analytical endpoints were checked without broker networking. Empty RS inputs return a clear 503 until their daily history exists; other empty views return their supported empty/unavailable states. No old users, account credentials or paper books were imported.
- All twelve Research views opened in headless Chrome. Classic, Positions Console, Compact Portfolio and Chart-first Desk passed at 1440px and 390px, with no page-level horizontal overflow. Terminal, popup research and account forms were checked in Dark, Cream and White. Shared colour/font tokens and the existing indicator defaults remain in use. Revoking the mock administrator/Research privileges removed those controls after the next API response.

The frontend role/layout checks use mocked responses. Backend authorization and order/fill checks use the separate test database. Real HTTP/browser order submission is blocked by `APP_TESTING=1`.

## Thirty-minute browser soak

A 1,800-second market-open fixture repeatedly navigated Terminal → stock chart → close → Index → Terminal. It completed 154 sample cycles with no JavaScript errors.

- JS heap ranged from **7.27 to 9.51 MiB**; the final sample was 9.03 MiB.
- DOM nodes remained between 2,024 and 2,051; document count remained two.
- No chart canvas remained mounted after closing the popup in any sample.
- A synthetic 35-second hidden-document check, with JavaScript still running, made **zero API requests**.
- 967 requests included deliberate repeated navigation and refreshes; this is not an idle polling rate.

The soak preceded the final layout/access and passive-RS corrections. Those changes received subsequent browser and backend checks. See [soak measurements](ui-soak.json) and [final browser checks](ui-final-checks.json).

## Measured comparison

Three isolated runs of each application used the same Python 3.14/PostgreSQL 18 environment and the same 100 warm, offline read requests. Workers and broker traffic were disabled for this comparison. Reported values are medians across runs.

| Measurement | Full application | Lite | Change |
| --- | ---: | ---: | ---: |
| Peak API-process RSS | 265.23 MiB | 188.41 MiB | 29.0% lower |
| CPU time for 100 reads | 0.4245 s | 0.2774 s | 34.7% lower |
| Median request latency | 3.039 ms | 2.610 ms | 14.1% lower |
| p95 request latency | 8.869 ms | 7.480 ms | 15.7% lower |
| Startup time | 2.670 s | 1.421 s | 46.8% lower |
| Registered API paths | 274 | 94 | 180 fewer |

Raw runs and workload limits are in [performance-baseline.json](performance-baseline.json). These figures apply to the tested API workload, not total server CPU/RAM or a live market session. PostgreSQL, initial history preparation, active accounts and an optional demo browser add separate costs. A 30-second startup/idle check with the real Lite scheduler, no configured account and all networking blocked consumed 0.453 CPU seconds and peaked at 198.34 MiB RSS; it shut down cleanly. This is an idle check, not a market-hours benchmark.

## Runtime and deployment limits

One application process owns the shared feed and bounded scheduler. Risk, preparation and account dispatch have separate bounded lanes; a slow historical preparation cannot queue an unlimited number of jobs. An ownership-connection failure terminates the owner rather than allowing it to continue beside a replacement. Shutdown retains ownership until active jobs drain. Browser contexts and account books are separate; a demo browser starts only when needed and closes after inactivity. UI polling pauses while hidden and ordinary overnight status/account polling is suppressed.

Daily history remains persistent. Intraday candles retain the existing 35-day policy and the short minute buffer needed for completed five-minute projection. No extra per-account history copy or market-feed subscription was added. RS uses stored/reference instrument mappings and saved benchmark candles; benchmark preparation shares the existing preparation lane, once per completed session.

**Broker connections remain paused until configured, verified and explicitly armed.** No funded Upstox orders or real demo orders were placed. End-to-end OAuth, broker-approved egress and real receipt/partial-fill behavior must be verified with the intended accounts before automatic live use. Demo support covers Monthly Momentum futures only. The Upstox futures adapter places the futures leg; Monthly Momentum's protective-put paper valuation does not create a broker hedge order.

Dockerfile and Compose configuration are supplied, but the Docker image was not built here because Docker is unavailable. Native startup, schema, API, UI and mock execution checks passed. The image uses Python 3.12 and PostgreSQL 17; local verification used Python 3.14 and PostgreSQL 18.
