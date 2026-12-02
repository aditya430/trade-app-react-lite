# EMA21 pullback research attachment

Selected historical case: **E50__EMA21_2_S6**. Nifty 500 above EMA50, two consecutive stock closes below EMA21 after at least three held sessions, 6% protective stop. There is no forced market exit in this variant.

Period: 21 November 2016–19 November 2026. Current F&O membership and lot sizes, ₹25 lakh, at most five positions and one lot per trade. After modeled fees, 0.05% per-side slippage, tick rounding and monthly roll friction: 471 trades, 10.15% CAGR, 17.96% daily-close maximum drawdown.

Files: `trades.csv` contains logical positions, `executions.csv` all entry/roll/exit fills, `equity.csv` the daily account curve, and `annual.csv` year-wise marked returns. `metadata.json` freezes parameters, metrics, limitations and file checksums. `source_manifest.json` identifies the original source hashes and research plan.

This is a historical cash-price futures proxy with next-session closing-price entries and daily-candle stop approximations. Current-constituent and lot-size bias remain. Actual historical futures basis, carry, margins and depth have not been reconstructed. Gross P&L already includes slippage; net P&L subtracts explicit fees once. All roll executions must be included when reconciling a logical trade.

The deployed paper book uses fresh asks in the next regular session’s final minute (15:29–15:30 IST), with a provisional live Nifty 500 gate. Stops and pending exits fill at fresh executable bids. These timings differ from the historical close model. No research trades are imported into the live ledger.

The selected settings and paper tracking are enabled by a one-time audited upgrade. Existing positions keep their recorded rule parameters. Later Admin pauses/settings changes are respected. Missing live quotes leave positions or entries unresolved and show an attention popup. Admin manual updates attest a current observed price and are recorded separately with actor, note and server timestamp; the system accepts no backdated or future automatic fills and no late entries.
