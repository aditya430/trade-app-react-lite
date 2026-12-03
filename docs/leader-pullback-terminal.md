# Leader Pullback to 21 EMA — Terminal scanner

Screeners → Terminal includes a dedicated **Leader Pullback to 21 EMA** card, after Momentum Leaders. It uses the existing strategy’s prepared watchlist and completed cash-stock signal evidence. The Research strategy, settings, paper positions, Demo/Upstox account selections and execution rules are unchanged. Momentum Leaders retains its existing seven-source merge and Top 25 behavior.

The scanner is available to admins and users granted the existing `leaderPullback21` analysis permission; it does not require Research/paper-book access. It opens the existing cash-chart/research popup with shared indicators, historical controls, previous/next navigation and one mounted chart. No new strategy or execution endpoint is created.

## Qualification and columns

A stock must have all recorded signal checks present and exactly `passed: true`: history, signal-session RS, market gate, trend, near high, rising averages, touch and reclaim. Any additional recorded failing check also excludes it. Filtering happens in PostgreSQL before counts, symbol deduplication and pagination. Missing prepared results remain unavailable.

These checks come from the existing strategy evaluator and its saved parameters. Defaults are signal-session RS ≥85, close above SMA50/SMA200, both averages rising, within 15% of the 252-session closing high, a touch within ±1% of the candle’s own EMA21 in the last three sessions, and a close above EMA21, the prior high and prior close, with the Nifty 500 EMA50 market gate. No volume condition is added. The existing strategy stock universe is retained; adding a cash-chart scanner does not widen that universe.

Paper status, entry quotes, account capacity, enabled/disabled trading, fills and exits do not determine inclusion. For example, a qualifying recorded signal can appear even when its paper setup is rejected because the book is full. Rows show RS, signal date/close, EMA21, prior high, distance from the 52-week closing high, SMA50/SMA200 and recorded touch dates. The high itself remains in popup details. Levels are dated signal evidence, not executed entries. Portfolio values, paper statuses and trade/fill details are excluded.

## Resource behavior

No new worker, scheduled job, provider request, candle scan, subscription or raw-data copy is added. The existing saved-view publisher already prepares this source; Terminal reads only its compact projected fields. It uses existing index/F&O/RS filters, pagination, caching, version checks and day-end browser freshness behavior. Reading the scanner cannot evaluate the strategy, fill trades or change its books. Automatic preparation of other direct pattern scanners remains on the existing 6 PM IST schedule; this card follows the retained strategy’s saved-watchlist publication.

## Verification

299 Python tests (full Lite Python suite), 267 frontend tests and the production build passed. Tests reuse a real evaluation from the unchanged strategy, reject every missing/false/string-valued check before counts/paging, allow analysis without Research access, exclude paper data and verify no strategy evaluation/provider calls or SQL writes on scanner reads. Existing strategy tests cover their retained paper-entry/exit behavior. Built-browser checks cover the scanner, keyboard popup opening, next-stock navigation, one chart, all three themes and 1440/390px layouts. No trade requests or JavaScript errors occurred. These are isolated test fixtures, not validation of hosted history or a production CPU/RAM measurement. See [checks](leader-pullback-terminal-checks.json).
