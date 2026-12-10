# Lite Terminal UI parity — 10 December 2026

Ports Main's combined Terminal presentation while keeping Lite's six existing scanners: VCP, Momentum Leaders, Leader Pullback to 21 EMA, Flag & Pole, 52-week High Breakout and ATH Breakout. Neither catalogue nor strategy execution is expanded.

- Default combined table, one stock per row and one filled-colour Setup column; native scanner columns/cards remain available.
- Gold New badges, unchanged red Dropped badges, and ★ for F&O stocks. No Stock type column.
- RSI 14, 20-day average daily share volume, 10-day average volume, latest-day RVOL versus the previous 20 sessions, and daily EMA 20/50.
- Index, Cash/F&O, RS and symbol filters; bounded 20/50/100-stock pages; latest-saved ordering and shared header sorting/filtering.
- New/Dropped filter the normal table. Complete saved memberships drive comparisons, independently of the loaded page. Missing prior setup evidence is labelled, never manufactured. Existing Lite last-complete-list behaviour during partial refresh is preserved and Dropped remains paused.
- A single lazy chart popup offers matching setup tabs, saved trend checklist, performance and source facts. Existing Lite chart controls and strategy defaults remain; cash datasets are shared across matching scanners. Crosshair readout updates are coalesced by animation frame, without polling.

## Resource boundaries

The read-only board API accepts optional combined paging and `detail_symbols` (at most 100 configured, permitted symbols). Full source memberships stay intact; wide rows and metrics load only for the visible page. The added studies use one indexed saved-candle query with up to 251 completed daily bars per visible symbol. Native small-metric reads keep 70 bars. Scalar metrics are cached for 60 seconds within the existing 256-entry bound. EMA 20 needs 101 sessions, EMA 50 needs 251, RSI 14 needs 71; missing warm-up/volume is unavailable.

No strategy evaluation, broker request, archive import, retention expansion, worker or subscription was added. Existing Lite refresh timing remains: selected source version checks through the existing minute timer/15-minute due guard and the existing 30-second visible chart check. Hidden views issue no automatic refresh requests; closing the popup removes its chart interval. At most three bounded cash datasets are held. No calculated study arrays are persisted.

The workspace now supplies the existing saved-analysis/comparison helper with the authenticated access scope. Scope changes invalidate in-memory analytical data and remount the view; account/role data cannot leak through old comparison caches. Shared SmartTable adds an optional default sort; callers without it retain their behaviour. Large-font mobile header controls wrap instead of overflowing.

## Validation

- 119 isolated PostgreSQL tests: Terminal projection, permissions, bounded metric lookups/cache, market/universe filters and unchanged Flag & Pole/high-breakout/Leader Pullback conditions.
- All 287 frontend tests pass; production build, critical Ruff checks and whitespace checks pass.
- 13 Chrome theme/viewport cases, five setup/metrics/New-Dropped cases and six special-state checks pass using synthetic APIs. Actual Lite themes were asserted: Dark, Charcoal, Ocean, Sage, Lavender, White and Cream, with mobile Rose as well.
- Evidence: `outputs/terminal_ui_20261210/`; visual review: root `design-qa.md`. No live broker/order was contacted. No production CPU/RAM benchmark or 30-minute worker soak is claimed.

No database migration or strategy setting change is required for this UI/read-path port. Use the normal Lite frontend build and API restart on deployment.

The complete updated Lite backend suite passes 355 tests. Additional setup and deployment instructions are in [market data](market-data-provider.md) and [demo/Telegram controls](demo-telegram.md).
