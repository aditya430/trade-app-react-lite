# Lite Terminal presentation QA

final result: passed

## Scope and visual truth

This report covers the approved Main Terminal port and the clarified Lite controls: DefineEdge for data only, account-specific demo sizing/admission, and Telegram receipts plus verified owner replies. Upstox remains the default. No real broker or Telegram operation was performed during QA.

Source visual truth: Main's approved Terminal refinement, `../github-downloads/trade-app-react-latest/outputs/terminal_refinements_20261210/combined-desktop.png`, plus the user's request to apply the same UI to Lite. Implementation is actual Lite production-build React at `http://127.0.0.1:5231/` with synthetic APIs, no broker and no order routes. The existing user-approved local Chrome/Playwright fallback was used in isolated browser contexts.

Main reference capture is 1440×1397 pixels; Lite desktop CSS viewport is 1440×1050 at deviceScaleFactor 1. Mobile CSS viewport is 390×1050, and the largest Admin-font case is 320×1050, also density 1. Full-page screenshots extend below those viewport heights. PNGs retain their actual dimensions; combined boards uniformly fit each capture into equal-width panels. Main Midnight and Lite Dark differ intentionally because Lite's own themes are preserved. This is UI parity, not a pixel clone of Main's navigation shell.

## Combined and focused evidence

- [Main/Lite comparison](outputs/terminal_ui_20261210/main-lite-comparison.png) puts reference and implementation in the same image, and was opened and reviewed.
- [Desktop](outputs/terminal_ui_20261210/combined-desktop.png), [mobile](outputs/terminal_ui_20261210/combined-mobile.png), [chart](outputs/terminal_ui_20261210/chart-desktop.png) and [Dropped in the same table](outputs/terminal_ui_20261210/dropped-same-table.png) were inspected for readable setup fills, numeric alignment, F&O stars, gold/red activity badges, chart/checklist proportions and absence of a duplicated activity table.
- [Mobile header iteration](outputs/terminal_ui_20261210/mobile-header-fix.png) compares the pre-fix and post-fix 320px/14px Admin-font state in one input.

## Findings and comparison history

1. **P2, resolved: header controls overflowed at 320px with the largest Admin font.** Before the fix, Sign out extended to about 351px. Added flex wrapping and `min-width:0` to Lite's existing header-action container. After the fix, document-width assertions pass at 320/390/1440px with font 14. Evidence is the combined mobile header board and `large-font-320.png`.

2. **P2, resolved: default Lite Dark lacked some Main theme tokens.** Filters, summary cells and chart-sidebar borders lost their intended definition. Local token fallbacks now retain the existing Lite palette and restore contrast. See `dark-controls-fix.png`.
3. **P2, resolved: new connection fields initially used browser-default input styling.** The shared connection form now inherits app typography, themed surfaces/borders and focus outlines. The final Main/Lite data board and mobile Admin board were inspected.

No actionable P0/P1/P2 visual findings remain. A browser run that overlapped a build was discarded and rerun against the stable build; that troubleshooting is not counted as a visual-QA iteration. Actual Lite theme IDs are asserted in the final browser run.

## Required surfaces

- **Fonts/typography:** Existing Lite/app font, density and Admin size are retained. Stock names are bold; numeric columns use the shared tabular alignment. Date display uses IST. Header sorting uses saved user choices with Latest saved as the combined default.
- **Spacing/layout:** Main's compact results/filter composition is adapted to Lite's smaller navigation. Only six existing scanners appear. Horizontal scrolling stays within the table and Stock remains sticky. New/Dropped replace its rows; the chart stays a single instance and its checklist stacks on mobile.
- **Colours/tokens:** Filled setup backgrounds use readable dark labels; New is gold and Dropped keeps the shared red treatment. Colours have text labels. Lite's existing Dark/Charcoal and light themes remain available; no new theme system was imported.
- **Assets:** Existing official icons and Lite branding remain. No marketing raster, new icon library, custom illustration or replacement logo was added. Candles and studies remain interactive chart output, not screenshots.
- **Content:** Metric units, volume denominators, daily basis and warm-up are explicit. Previous setup data that was not saved remains unavailable. Partial-refresh coverage and last-complete-list wording remain truthful to Lite's existing publisher. No fills, targets, pattern matches or live states are invented.

## Checks and limits

All 355 Lite backend tests and 287 frontend tests passed, along with the production build, critical Ruff and whitespace checks. Main shared-feed regressions passed 86 tests, the final provider subset passed 16 tests (including both login formats), and Main frontend tests passed 400 tests. Focused provider and manual-reconciliation checks were repeated after their final changes. Browser evidence includes 13 theme/responsive cases, five focused refinement cases and six special-state checks. New/Dropped comparisons use full saved memberships; filtered page requests are bounded. Tests cover cold retry, late profile responses, hidden polling, one chart instance, chart timer cleanup, native scanner fields, setup selection, large fonts and partial Dropped pause.

No strategy worker or trading rule was changed by this port. Added studies use bounded saved history for visible rows and a scalar cache; no background polling/retention or provider download was added. A production CPU/RAM benchmark, live account verification and 30-minute worker soak were not performed. See [implementation notes](docs/terminal-ui.md) for exact boundaries.

## Admin and integration controls

Seven synthetic desktop/mobile Admin scenarios covered Main and Lite data selection, save/retry controls, Lite Telegram setup and account sizing at 320/390/1440px in Dark, Cream and White. Fields wrap without document overflow, and the fractional sizing input remains inside the table's own horizontal scroller. Save payloads omit server-owned activation timestamps. See [Admin controls](outputs/terminal_ui_20261210/admin-connections.png), [Main/Lite data forms](outputs/terminal_ui_20261210/main-lite-data.png) and the connection report.

The Main/Lite reference board and focused Dark/mobile boards were opened together and reviewed at final capture sizes. Existing Lite themes, source-specific columns and required strategy chart overlays remain. Only the six existing Lite Terminal sources are exposed. New controls are lazy modules; neither inactive data providers nor disabled Telegram setup start network connections.

Security checks cover admin-only settings, encrypted and redacted credentials, exact contracts, cross-account isolation, idempotent replies, missing/ambiguous receipts, and real net-position verification. These functional checks use mocked providers and a synthetic Demo browser, so live DefineEdge login, Telegram channel permissions and real Demo ticket behaviour still need deployment-machine validation.
