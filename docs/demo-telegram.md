# Lite demo controls and Telegram receipts

The existing monthly Momentum, Weekly Momentum 12M and Leader Pullback to 21 EMA demo strategies can be configured in Admin → Demo accounts. Each research page also has a lazy account-specific shortcut. Opening a strategy does not start a browser or place a trade.

Sizing options are fixed futures notional (₹50,000 / current executable futures price), whole exchange lots (2 × lot size) or a lot fraction (0.25 × lot size). Round down to whole demo units and skip an entry that cannot fund one unit. Live Upstox derivatives still use whole exchange lots. Actual fills freeze their sizing; previous positions retain their original costs. Newly sized fractional demo fills charge the configured per-lot cost in proportion to executed units.

Each demo account has toggles to block the same stock across the three futures strategies (default On), and to take only new entries while skipping recorded rollover replacements (default Off). Reservation is serialized by account before duplicate admission. Accounts remain independent, and source strategy exits continue. These preferences do not alter research rules or the source paper portfolios.

Saving account settings pauses new entries. Verify the account and explicitly arm its selected strategies afterward. Existing fills continue monitoring. Server-owned activation timestamps are never submitted by the form.

## Telegram setup

Use Admin → Telegram. Configure the destination ID and bot token, or reuse the existing server environment `TELEGRAM_BOT_TOKEN` and `TELEGRAM_INSIDE_BAR_PRO_CHAT_ID` for TA - Inside Bar Pro Alerts. Add the bot with permission to post. Save the reader application ID/hash and sign in using the private phone/code/two-step-password controls. Set the owner's numeric user ID; sign-in uses the connected user by default. For broadcast-channel comments, provide the linked discussion-group ID. All setup and account APIs are admin-only.

Enable notifications after setup. Outgoing receipts always say **Trade App Lite**, followed by account, stock, side, strategy, exact expiry, units, actual fill or attempted limit, recorded IST time and retry status. Rejected entries do not retry automatically; deferred entries retain their original freshness window. Uncertain submissions never trigger a blind replacement. Rejected/deferred exits retain their existing monitoring and cooldowns. Alerts are queued with the accounting transaction, deduplicated, and delivered by one bounded task with backoff; they do not block the order click.

Reply exactly **Manually entered** or **Manually exited** to the matching Lite alert as the configured owner. Channel comments must link through the genuine forwarded alert root. New replies are accepted; edited messages are not used as commands. Replies pause retries and reserve that stock while verification waits. They never create fill evidence or place an order.

Verification uses the already authenticated account's Demo browser and genuine receipts: exact market/contract, side, whole units, timestamp after the original attempt, unused receipt identity, and matching net account position. Missing, ambiguous, old or cross-account evidence remains pending, checked at most once per 30 seconds. Verified fills go through the existing fill accounting once and resume ordinary exit monitoring. Review pending confirmations in the account activity panel. Reader reconnection uses bounded channel pages and saved cursors; it does not launch Main's Telegram call parser, OCR or trading workers.

The reader is started only when enabled and a session exists. Disabled setup makes no Telegram requests. Sent/failed outbox records are pruned after 35 days; fill/account audit evidence remains durable. A first reader connection inspects only recent messages; subsequent recovery follows saved cursors. Codes and two-step passwords are never stored or logged. The encrypted session is stored to reconnect.

## Verification

All broker/browser/Telegram tests use synthetic data. No real trade or Telegram test message is sent during implementation. Complete Lite regression: 355 passing tests; Main market-data regression: 86 passing tests. Credentials and real channel permissions must be configured privately on each deployed application.
