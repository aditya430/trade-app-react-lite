# Saved high breakout screeners

Implemented in Main and Lite on 3 December 2026. These are analytical Terminal sources only. Existing Research strategies, signal/exit rules, positions, Demo/Upstox execution, fonts, themes and four layouts are unchanged.

## Rules

Both use the **latest completed daily cash close**. A **Breakout** requires that close strictly above the prior high, excluding the latest candle from that prior level. They also include **Near 52W** / **Near ATH** when the close is 0–3% below the saved high, inclusive. The near reference includes the latest completed candle's high, so a large intraday wick cannot manufacture proximity. Equal closes are near-high candidates, not breakouts. A missing/stale latest completed candle cannot qualify. No extra RS threshold or volume rule is imposed; existing index membership and optional RS filters still apply before counts and pagination.

**52-week High Breakout** uses the previous 52 calendar weeks. Every expected session in that window must have a valid saved candle, using the saved exchange holidays plus the bundled NSE 2025/2026 calendar reference (including Budget and Muhurat sessions and the January 2026 election holiday). A current-year broker calendar cannot make a prior-year holiday look like a data gap. Short histories, real gaps and unknown calendar years remain explicitly unavailable; no synthetic candles are created.

**ATH Breakout** uses the maximum high from **all saved daily history**, with no one-, five- or ten-year truncation. This is a saved-history record, not a claim of verified history from listing. Its card visibly labels lifetime coverage as unverified, and displays history start and session count for every row. A minimum of two valid saved sessions is required; invalid historical OHLC blocks this result until corrected. Corporate-action adjustment remains the same as the saved provider data.

Cards show RS, a state badge, cash close, reference high, percentage from it, high date and scan date. Prior-high and actual breakout-date evidence remain in the popup. ATH also shows coverage start/count; the popup retains coverage/window details and the existing research/chart controls. Symbol cells remain bold. Main's M-selling open and closed tables now combine the bold symbol and its exact saved sell contract in one cell; other financial columns and sorting values are retained. Lite has no M-selling strategy.

## Resource bounds and correctness

- Both new sources share one preparation pass in the existing worker; there is no additional thread, process or market-data subscription.
- One database advisory lock and a persistent five-minute checkpoint avoid concurrent/duplicate preparation across API processes. A completed-session or saved-calendar change invalidates the checkpoint.
- Candle revision/latest-bar probes use the existing instrument/interval/revision and candle primary-key indexes, in batches of at most 100 instruments. Unchanged instruments do not reaggregate history.
- Initial ATH preparation aggregates all saved history in PostgreSQL. Only compact highs/counts/dates cross into Python. New sessions update ATH incrementally and revisit only the annual window plus appended bars. Corrections and older backfills rebuild only the affected instrument.
- The cache is bounded by current Nifty 500 membership and pruned to current instrument keys. It stores compact summaries, never raw candle arrays. An unchanged refresh updates only the checkpoint timestamp, not the summary JSON or unchanged watchlists.
- Midnight/open duplicate daily stamps use the newest observation/receipt/event revision. Invalid OHLC, future candles and incomplete current sessions are excluded from qualifying results.
- Terminal GETs only read saved results. They never call the detector, history downloader, provider, trade writer or account executor. The existing single-chart, pagination, version-check and hidden-view behavior is retained.

## Validation

Lite: **230 Python tests** (complete suite) and **264 frontend tests** passed; production build passed. Two existing Starlette test-client deprecation warnings remain.

The detector and tests are identical in both repositories. Tests cover strict closes, old multi-year highs, missing/short history, unfinished/future candles, duplicate timestamps, restart backoff, unchanged refreshes, incremental new sessions, historical corrections/backfills, holiday-calendar updates, invalid OHLC and stale latest candles. API checks forbid provider calls or interactive aggregation and verify that these sources never become Research/account strategies or trading routes.

Browser checks use synthetic API responses, not real broker connections. They cover both new cards, visible ATH coverage, keyboard popup opening/closing, a single mounted chart, Dark/Cream/White at desktop/mobile widths, zero Terminal requests while hidden, bold Cash symbols, and Main's combined M-selling identity in open/closed positions. See [browser checks](high-breakout-browser-checks.json).

No new total CPU/RAM saving is claimed: initial history size and the number of corrected instruments affect preparation cost. No broker history was downloaded and no trade was placed. Deploy backend and frontend together and restart the existing runtime. No schema migration is added; the existing completed-candle tables and indexes are reused.


## Empty-scanner correction

The first implementation could mistake a previous-year exchange holiday for a missing candle when the broker supplied only current-year holidays. The local analytical calendar fixes that cross-year case and uses actual special-session closing times. It is isolated from strategy/collector market gates. Calendar sources are listed in `app/data/nse_cash_calendar.json`; maintain this small reference as new exchange calendars are published. Saved broker dates continue to augment it. Compact cache format 2 replaces the old format on the next existing-worker pass without waiting for its old five-minute checkpoint.

Cards now show the completed session and saved-data coverage counts. An exact ticker search gives its saved close/prior high or a specific reason: universe exclusion, missing latest candle, incomplete/invalid history or the RS filter. Only one compact cached symbol summary is projected; no GET scans candles, imports history or reads execution data. An unchanged version check still returns before diagnostic/summary projection. Summary metadata hashes invalidate the response when coverage changes even if the result remains empty.

Local universe evidence (not a claim about today's official membership): `DIVISLAB`, `HCLTECH`, `HAL`, `SONACOMS`, `AUROPHARMA` and `GLENMARK` are in the saved Nifty 500 list; `ICIL` is absent. The hosted database was unavailable to this investigation, so actual current candle eligibility for those examples was not verified. Saved histories must genuinely cover each required session before the 52-week scanner can qualify them. No broker downloads are added.

Correction verification: 239 full-suite Python checks and 264 frontend checks passed, with a successful production build. Synthetic browser checks confirmed coverage/exclusion text in Dark/Cream/White at 1440/390 pixels and zero Terminal requests during 35 seconds hidden. See [coverage checks](high-breakout-coverage-checks.json). The Main full Python suite was not run.


## Near-high update and Flag & Pole refresh audit

The 3% band was explicitly requested after confirmed-close-only scans were too restrictive for the intended watchlist. Breakout confirmation remains strict. Missing, invalid, stale or insufficient candle coverage still does not qualify. ATH continues to mean all saved history with lifetime coverage unverified. No stopped liquidity, ATR or market-cap filter is enabled.

The existing compact cache is reused on the rule upgrade; no full historical rebuild is required solely to add near-high candidates. The existing bounded revision query also projects the latest completed day's high through its instrument/day index. No raw arrays, new workers, subscriptions or broker/history downloads are added. Every row and count is still filtered by the selected index and optional RS filter before pagination. Tests cover the inclusive 3% boundary, equal highs, large wicks, old highs, missing history, corrections, warm-up and cache reuse.

Latest verification: 258 full-suite Python tests, 264 frontend tests, production build, and desktop/mobile Dark/Cream/White badge/partial-refresh checks passed. The existing polling path made zero Terminal requests during a 70-second hidden-view check. Final tag rendering was also rechecked after adding Flag breakout. See [verification](near-high-flag-refresh-checks.json).

After the full-suite run, the final non-finite-high cache safeguard passed all 33 high-screen checks; the rest of the full suite was not repeated for that isolated guard.


The preparation schedule is now after 6:00 PM IST with bounded 15-minute retries in the existing worker. See [day-end and stock-type behavior](terminal-day-end-and-stock-type.md).
