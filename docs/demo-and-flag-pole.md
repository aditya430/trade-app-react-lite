# Demo execution and Flag & Pole update

Validated locally on 3 December 2026. This update changes account adapters and adds an analytical screener. The twelve selected Research strategies, their signal/exit rules, existing books, fonts, themes and four workspace layouts remain in place.

## Demo coverage

| Segment | Strategies | Sizing |
| --- | --- | --- |
| Cash | Monthly 15, Weekly Cash, Weekly Cash 2.0, VCP | Whole EQUITY shares within each strategy's rupee amount |
| Futures | Monthly Momentum, Weekly Momentum 12M, Leader Pullback to 21 EMA | Whole lots of the exact frozen NSE futures contract |

Options are not enabled on Demo. The existing Upstox coverage is unchanged. Monthly Momentum executes the futures leg; its Research protective-put valuation does not create a broker hedge order.

Admin → Demo accounts presents all seven supported strategies. Each individual Demo username has its own enabled strategies, approval/automatic settings, capital allocation, daily loss limit, account position limit, strategy position limits, intents and actual fills. Saving settings pauses new entries. Existing accounts are not automatically enabled or armed by this update. Each connection still requires identity verification and explicit arming.

Overlapping strategies can own separate allocations of the same stock or futures contract. Before submitting, the adapter compares the signed broker net quantity with the sum of that account's recorded allocations. An exit can close only the quantity owned by its strategy position. Other accounts have independent books. Pending and uncertain entries reserve capital before their fills arrive.

The adapter verifies the individual user profile, exact market, symbol/dated contract, side, whole quantity, fresh shared quote and account limits before clicking. Cash uses the Demo site's EQUITY market, without an expiry. An unavailable symbol or market permission is reported; it is never replaced with a future. Public Demo templates and scripts were inspected to confirm these fields; account login and order submission were not performed during development.

The pre-click receipt boundary and instrument are durable. After a timeout, an unknown submission is reconciled against a unique executed receipt rather than clicked again. A manual-holding mismatch, incomplete report or missing receipt leaves the order pending for attention. A proven pre-click failure can retry with a bounded delay while the signal is still current. Receipt IDs and position ownership are checked against the specific account.

## Flag & Pole

The third Terminal scanner is available to users permitted to view Terminal, alongside VCP and Momentum Leaders. It has no execution route or account strategy selection.

- Find the starting low in the **20 completed sessions strictly before the high**.
- The run-up from that low to the high must be **at least 25%**.
- The most recent high must be **4–20 completed sessions old**, inclusive. A later equal/higher high resets its age.
- Every subsequent low must stay within **12% of the high**. A deeper dip followed by recovery does not pass.
- The current saved **RS rating must be at least 60**. Index selection and the optional higher RS filter still apply.

The card shows RS, cash close, pole gain, pullback, high age, flag high/low and high date. Its popup also exposes the recorded pole low/start and data-through date, alongside the existing stock research/chart controls. No volume requirement was added to the rules. Missing or insufficient saved candles cannot qualify.

## Resource bounds

No new worker, market-data connection, per-account candle copy or broker download was added. Demo shares one lazy browser, at most three isolated account contexts and one serialized browser executor. Receipt data is reused within an account dispatch, and the browser closes after inactivity. Dispatch rechecks current time and uses the existing shared quote store after slow reconciliation.

Flag preparation runs in the existing saved-view preparation lane. It reads at most 100 symbols × 42 existing daily bars per batch, after 6:00 PM IST, with a completed-session checkpoint and at most 15-minute retries for incomplete inputs. Its internal unchanged-input guard remains in place. Only compact matches are published. Terminal GET requests read those saved matches and never invoke the pattern scan or broker history API. The existing single-chart and hidden-view polling behavior is retained.

The CPU/RAM measurements in [baseline validation](validation.md) predate this update. They are not a measured total for seven active Demo strategies or the optional browser. No new market-hours resource-savings percentage is claimed.

## Verification

- **214 Python tests passed**, including all seven Demo entries/exits, overlapping holdings, independent account sizing/caps, paused protective exits, pending-capital reservation, unknown-submit restart recovery, foreign receipt rejection and fresh quotes after slow reconciliation.
- Headless Chrome DOM fixtures test EQUITY discovery without expiry, exact NSE futures tickets, signed position reports with cleared filters, strict individual username verification and market-specific receipts. Every external URL is intercepted; no real Demo login or order is sent.
- Flag tests cover the exact 25%/12%/RS60 thresholds, the 20-session boundary, high ages 3/4/20/21, deep pullback recovery, later highs, invalid/warm-up data, missing-history backoff and saved PostgreSQL publication. Terminal reads are checked with broker downloads and interactive evaluation forbidden; low current RS is excluded before the next background preparation.
- **263 JavaScript tests passed** and the production frontend build passed. Updated account/runtime modules pass Ruff checks.
- The built UI was checked at 1440px and 390px in Dark, Cream and White. All seven Demo controls, segment-appropriate sizing, independent account editor state and Flag & Pole values/popup passed. Only one chart mounted; it unmounted on close. No JavaScript errors, external requests or page-level horizontal overflow occurred. See [browser checks](ui-demo-checks.json).

These are isolated database, simulated execution and local browser checks. No real Demo trades or funded Upstox trades were placed. Account-specific EQUITY permissions, successful authenticated Demo submissions and the site's actual receipt behavior remain to be verified with the intended accounts. Existing connections remain paused unless an administrator configures, verifies and arms them.


The subsequent near-high tags, incomplete daily-refresh protection and confirmed flag-breakout state are documented in [Flag & Pole refresh](flag-pole-refresh.md) and [high-screen rules](high-breakout-screeners.md).


Pole lookback is now 20 completed sessions before the peak. The ≥25% rise, 4–20-session forming-flag age, ≤12% pullback, RS ≥60 and daily-close breakout confirmation are unchanged. The existing saved-candle read is bounded to 42 bars; results prepared under the earlier 40-session rule are not retained as 20-session candidates during an incomplete refresh.
