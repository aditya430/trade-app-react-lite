# Optional market data connection

Upstox remains the default. Admin → Market data (Lite) or Admin → Connection & Access (Main) now offers DefineEdge for quotes, candles and the existing shared stream. Execution accounts, exchange lots for live orders, research conditions and stored trades do not change.

## Setup

1. Keep the existing Upstox connection. Its option-chain analytics/Greeks and exchange calendar remain in use.
2. Save the DefineEdge API token and secret in the private Admin panel. Request an OTP and finish login there. Alternatively save an existing data session, WebSocket session and user ID.
3. Refresh exact instrument mappings in Admin, then select DefineEdge and save. Repeat the mapping refresh after contract changes. No master download runs on a chart request or automatically at app startup.
4. Revert to Upstox with the same selector when desired. Switching a provider never arms an execution account.

Credential values are encrypted in the existing runtime settings table and omitted from API responses. OTPs are not stored; the short-lived OTP token is stored encrypted for completing login. Changing the API identity clears its old session. Registered-IP/session failures remain visible instead of being treated as fresh observations.

## Identity and data

Cash mappings use exchange plus ISIN. Derivatives use exchange, underlying, exact expiry, instrument kind and option strike. Common spot-index exchange names have a small explicit alias map. Ambiguous or unavailable mappings remain unavailable; there is no fuzzy symbol substitution or quiet fallback for those instruments. Refreshing replaces one indexed mapping file with a bounded 2,048-entry lookup cache. Existing canonical instrument keys and candle retention are preserved.

Data is normalized at the transport boundary. Saved candles are reused; provider requests retain the shared coordinator, budgets and cooldowns. Minute-derived display bars remain anchored to 09:15 IST. Empty/malformed responses do not generate synthetic candles. REST quotes with only a time-of-day last trade have no invented executable timestamp or depth. Executable prices require real timestamped stream depth, and partial feed updates never refresh old depth fields.

The stream uses the current lease, priorities and demand registry. It replaces the Upstox socket, with the documented DefineEdge limit of 500 instruments. There are no extra market-data workers, account-specific feed subscriptions or bulk backfills introduced here. Requests for unsupported analytics continue explicitly through the saved Upstox connection; a DefineEdge session is never sent to Upstox.

API shapes, authentication, CSV master/history and stream messages follow the [official DefineEdge documentation](https://www.definedgesecurities.com/api-documentation/). Live DefineEdge credentials and exchange delivery still need to be verified on the deployment machine; automated verification uses mocked transport.

## Deployment

Main uses the existing `app_runtime_state` table; no destructive migration or data rewrite is required. Rebuild `react-dashboard` and restart Main. Lite additionally needs the updated requirements (Telethon for the optional Telegram reader), `python -m app.lite_schema`, a frontend rebuild and a restart. Neither update enables DefineEdge or trading automatically.
