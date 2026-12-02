# Gap + Fibo — paper strategy

Independent Options strategy (`gapFiboOptions`), with Watchlist, Open Positions (default), Closed Positions and monthly research. It cannot submit broker or demo orders. Existing strategies are unchanged.

## First deployment

1. Apply the normal database migrations (`alembic upgrade head`). Revision `o4p5q6r7s8t9` adds `gap_fibo_signals`, `gap_fibo_trades`, `gap_fibo_fills` and the one-open-symbol constraint. The worker also creates only its own missing tables for existing local installations.
2. Start the app normally. The API starts the independent market-hours worker. It retries database/service outages and never loads candles in Home requests.
3. On the broker-connected laptop, open **Options → Gap + Fibo → Paper entry readiness and controls → Verify live inputs** during an exchange session, after opening candles exist. This runs an isolated synthetic correctness replay and verifies exact-contract candles, ATR and current bid/ask depth on a qualifying candidate. Missing inputs are explicit; no profitability is inferred.
4. Gap + Fibo is enabled by default. An explicitly saved Admin off setting remains off; it can be changed in **Admin → Strategy Settings Assistant** through the audited controls. Entry processing requires the verification fingerprint to match the current configuration. Toggling Enabled/Kill does not invalidate that fingerprint; other parameter edits require fresh verification. Verification is not required manually every day. All entry gates are checked again for each signal.
5. Assign the new strategy permission to users as appropriate. Admin can rename it through the existing naming controls.

Default planned capital ₹5 lakh plus realized P&L; 0.5% risk/trade including ₹150/lot round-trip cost; three shared slots; one entry per underlying/session; 09:30–14:30 IST entries; 15:15 square-off. Costs are booked per exited lot; open equity reserves the remaining lots' round-trip cost. A planned stop, cost assumption or daily-loss threshold is not an execution guarantee.

## Evidence and lifecycle

- Daily OHLC must belong to the exact previous exchange session. Opening candles must start at 09:15, and five-minute confirmations must be complete. Current-month monthly contracts use the latest expiry in that calendar month and the first strictly OTM listed strike; no next-month or farther-strike liquidity fallback.
- Spot/cash and option Fibonacci pivots are independent. For indices, spot establishes gaps/pivots, while the corresponding monthly future is compared to its own volume-weighted price. Zero/missing futures volume leaves VWAP unavailable.
- Frozen armed signals last one bar. Entry uses a subsequent observed premium break and actual fresh ask, subject to drift, tick, depth, funding and risk checks. The signal is consumed before capacity/admission decisions. Slot availability and restarts cannot queue/reopen it.
- Stops and targets use actual fresh bids. Whole-lot partial exits persist. A depth snapshot cannot be spent twice. Pending exits survive restarts and retain their reason until executable bids/depth return. R2 books half rounded up (or the full one-lot trade); remaining stop moves to entry and target becomes R3.
- Every trade stores settings and their fingerprint, rule/data version, source opening/confirmation candles, exact contract, both pivot sets, actual quotes, planned levels, lots and every fill. Existing positions keep their own parameters; the current kill switch and portfolio loss lock can always request exits.
- `AppRuntimeState` is the transactional live-state checkpoint. Dedicated signal/trade/fill tables retain the ledger. A PostgreSQL advisory lock plus row lock owns each transition; a unique partial index is the final one-open-symbol guard.
- Entry/partial/final events are persisted once in TradeEvent. The bell categorizes partial exits under Closed. A durable outbox routes them to the existing Option Buying Telegram channel with stable event IDs and persistent send deduplication. As with any external HTTP delivery, an acknowledgement lost during a crash is an uncertainty; no broker order is involved.

Scores use 15 gap + 20 underlying Fibonacci + 20 option Fibonacci + 15 VWAP + 15 reward/risk + 15 activity. Activity is 10 points for cumulative same-time volume versus 20 previous sessions and 5 for positive exact-contract OI change. Unavailable activity earns zero, without blocking. These are evidence rankings, not ML probabilities.

## Research

The monthly job is isolated from the paper state, alerts and capacity. It compares underlying-only, option-only, combined and combined + VWAP entries, with the same execution/risk/exit rules. Direction still follows the underlying gap sign; the option-only variant removes the underlying gap magnitude/Fibonacci/VWAP entry gates. A separate combined + VWAP retest experiment requires the first R1 confirmation, a retest within the next three bars and 0.1 ATR, a bullish close and a subsequent high break. It does not change live entries.

**Recorded quotes/depth** replays the compressed append-only local observation journal. A run seals its own copies before hashing/replaying, so newly arriving observations cannot alter it. Only actually recorded symbols/contracts/intervals are covered; the journal is not an exhaustive option-only universe. Missing recorded BBO produces an unavailable-data result rather than a zero-return claim.

The research panel checks the selected month's local archive inventory before
launching a recorded replay. If no session files exist, the recorded replay
button is disabled and **Use candle approximation** exposes the alternative and
its assumptions. Selecting it does not start a job: **Run candle approximation**
is the explicit execution request. **Recheck recorded sessions** refreshes the
inventory after new live data arrives. File presence is not proof of full-session
coverage or executable quotes; the replay validates those separately.

Recorded mode never silently falls back to candle data. A missing archive or a
sealed archive without executable BBO is stored as `data_required`, with a
structured alternative-mode hint and no performance result. Older saved failures
receive the same recovery action in the UI. Missing-archive requests do not create
empty replay directories. Broker-access and candle-history failures remain
distinct errors. Live observations can accumulate with paper entries disabled,
as long as the connected API worker runs during market hours; recording cannot
retroactively recover earlier bid/ask/depth.

**Candle approximation** is explicitly selected. It downloads exact underlying/current or expired option histories and historical contract lot/tick sizes using bounded requests and sealed caches. Entry is a next-minute-open ask assumption with configured spread/slippage/depth; stops are handled first on ambiguous candles, with conservative stop/gap pricing. These assumptions cannot prove the live spread/depth gate passed. Current F&O membership also introduces survivorship bias. Unresolved positions remain visible at their last marks.

Each run has a unique directory and settings/data fingerprint under `data/gap_fibo/runs/`; no prior run is deleted. It exports trades, fills, monthly/CE-PE/stock-index summaries, equity history and execution diagnostics. Large evidence is downloaded only on request; Home and the default research response do not carry candle histories or full equity/audit arrays.

Returns include marked unresolved positions; realized P&L and costs are separate. Win rate, PF and expectancy use closed trades after costs. PF is unavailable when there are no losing trades. Monthly net P&L books fills in their actual exit month, while closed-trade statistics use trade closure. Exposure is the share of recorded replay observations with an open position; unobserved intervals are not proven flat. No CAGR/profitability claim is made by a correctness replay.

## Endpoints

Authenticated, permission-filtered prefix `/api/scanners/gap-fibo`:

- GET snapshot; GET `signals/{id}`; GET `trades/{id}`; GET `charts/{symbol}?session=YYYY-MM-DD&signal_key=...` (synchronized underlying/option data).
- GET `ledger.csv` (optionally `as_json=true` for authenticated UI download).
- Admin POST `verify`; Admin POST `research` (month, symbols, execution mode and assumptions).
- GET `research/availability?month=YYYY-MM` reads local archive metadata only; no broker history is fetched.
- GET `research/{job}/result`, job status, and `research/{job}/export/{variant}/{kind}`.

Closed snapshot rows are compact summaries; selecting a trade fetches its full fill/evidence record. Charts share a union of real candle/fill timestamps with whitespace for missing bars. A fill before candle completion is marked at its actual recorded price, never with a fabricated OHLC candle. Indicator controls and all tables use the shared app presentation and themes.


Contract-field references checked against the provider's [instrument documentation](https://upstox.com/developer/api-documentation/instruments/) and [expired option contract schema](https://upstox.com/developer/api-documentation/get-expired-option-contracts/). Monthly options are matched to the actual monthly futures expiry and weekly contracts are excluded; exact response expiry, lot size, tick size and expiry-qualified keys are retained.
