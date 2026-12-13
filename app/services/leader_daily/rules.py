from .engine import BOOKS

def rules(scanner):
    shared=[
      'Independent long-only current NSE stock F&O paper book, ₹25 lakh reference capital, exactly one official current-month futures lot per trade and five positions. The paper engine submits no orders; supported demo copies are configured separately.',
      'Use the existing app 1–99 RS percentile on the exact signal session, relative to its full installed reference universe. Default RS ≥85. Missing/stale RS blocks qualification; candidates are not reranked within this strategy.',
      'Completed cash-stock daily OHLC defines signals. Default close above SMA50 and SMA200, within 15% of the trailing 252-session high. Exact sessions required; no forward-fill of missing prices.',
      'Nifty 500 completed close must be above SMA50 on the signal session; final-minute entry requires the live index above its provisional SMA50. Equality and missing market history block new entries, not existing exits.',
      'Buy at a fresh observed ask in the immediately next exchange session’s entry minute, 15:14–15:15 IST. Freeze the exact futures identity and lot/tick while arming. Missing prices stay unfilled; a missed entry window expires without a late entry.',
      'Live quotes must be no older than 15 seconds, have the correct exact instrument, valid bid/ask and whole-lot displayed quantity. No past/future candle fills. Stops and targets trigger on current prices and fill at the observed executable price, which may be worse than the stop after a gap.',
      'Completed daily candles update chandelier ATR and highest-close levels chronologically, or confirm the holding-period exit. They supply levels and exit intents only. Missing quotes leave a pending exit and show the shared current-price review popup.',
      'Hold overnight. A rollover needs fresh executable quotes for both frozen old and successor contracts; translate the stop by the observed contract price difference and preserve original holding age. Missing quotes or history stay pending. Estimated margin defaults to 30% notional, capped at 90% marked equity; these are not verified broker margin figures.',
      '₹500 brokerage per one-lot round trip plus configurable STT, exchange, SEBI, stamp and GST. Costs are frozen per setup and charged once per contract segment. Simultaneous signals rank by RS descending, then symbol; capacity-blocked signals are consumed.',
      'Each book has separate PostgreSQL setups, positions, frozen checks and source candles, idempotent trade events and transaction locks. Admin parameter edits apply to new setups; existing positions retain their recorded rules. No profitability, backtested CAGR or ML probability is implied.'
    ]
    if scanner=='leaderPullback21':
        return [shared[0],shared[1],shared[2],
          'Stock SMA50 and SMA200 rising versus five sessions earlier; near-high uses the 252-session closing high. Keep the recent EMA21 touch window (±1%); include today’s touch or a prior close below EMA followed by a reclaim. No prior-high, prior-close gain, candle-colour or volume confirmation is required.',
          'Completed signal-session Nifty 500 close above EMA50. The same-day entry also requires the current index quote above its provisional EMA50. This is an entry gate only; there is no forced market EMA exit.',
          'Exactly one frozen monthly futures lot, filled at a fresh observed ask during 15:15–15:30 IST on the reclaim day. The fresh cash price must be strictly above its provisional daily EMA21; a red candle or doji is allowed. Daily stock selection and RS use the latest completed session. The final daily close is not known before 15:30; the signal is labelled provisional. Quote age ≤15 seconds, correct contract, valid bid/ask and whole-lot displayed quantity. No later-session, historical-candle or future-dated fills.',
          'Stock exit requires two consecutive completed post-entry closes below EMA21 after at least three sessions held. Equality resets the count. The exit fills at the next fresh tradable bid; a completed candle supplies the signal, never its execution price.',
          'New same-day entries freeze the qualifying cash candle low: today’s low observed at entry for a same-day touch or prior-close reclaim; otherwise the most recent qualifying touch candle in the previous two sessions. Exit only when a completed daily cash close is strictly below that frozen level, including the entry-day close. Intraday breaches and equality do not exit. No 6% backup applies to these new trades; existing trades retain their frozen protective stops.',
          'New same-day entries add a full-position cash ATR14 closing trail. Initial risk R is cash entry reference minus frozen candle low. A completed cash close at +2R activates it. After each completed session the next published stop is max(previous stop, cash entry reference, highest completed cash close since entry minus 2.5 × Wilder ATR14); it never moves lower. Check exits against the previously published level, never a retrospectively tightened stop. No partial profit booking. The existing EMA21 exit remains active, and actual fills use fresh held-futures bids. A cash entry reference stop does not guarantee net breakeven after costs, basis or gaps.',
          'Rollover needs simultaneous fresh old-contract bid and successor ask with whole-lot depth. Missing quotes leave an explicit pending action. Original trade rules and holding age remain frozen.',
          'Missing / stale executable prices create an attention popup. Admin may attest a current observed price and note during market hours, stored as a manual price with actor and timestamp. No backdated manual fill or late entry is accepted. Repair missing signal history through Admin Data Archive.',
          'The attached ten-year cash-data ledger is isolated research: EMA50 gate, two-close EMA21 exit, 6% stop, next-session close model, current F&O members/lots and modeled costs. The attached legacy confirmation / next-session backtest does not represent the new same-day reclaim entry or +2R ATR trail. Live provisional reclaim signals and next-tradable-bid exits differ from that historical approximation.',
          shared[8],shared[9]]
    if scanner=='tightBaseBreakout':
        return [shared[0],
          'Tight Base Breakout: trailing 252-session intraday high defines near-high distance. The prior 20 sessions (excluding trigger) must have (highest high / lowest low − 1) ×100 ≤10%.',
          'Completed signal close strictly above prior base high, volume ≥1.5× the preceding 50-session mean volume (excluding signal), and close-to-prior-close gain ≤12%. Missing volume fails the volume check.',
          'Exit at the 3×Wilder ATR14 chandelier under the highest exact-contract futures close since entry, or after 40 exchange sessions held. ATR uses actual futures OHLC; initial/trailing stop rounds down to tick and never loosens. Update it after the completed close for the next session.',*shared[1:]]
    return [shared[0],
       'Leader Pullback to 21 EMA: near high uses the trailing 252-session closing high. Both stock SMA50 and SMA200 must be rising versus five sessions earlier.',
       'At least one of the last three completed stock candles, including the trigger, trades within ±1% of its own EMA21. EMA starts from the first 21-close SMA, then uses alpha 2/22.',
       'Trigger close strictly above EMA21, prior day’s high and prior close. No volume gate is added to the pullback strategy.',
       'Exit on a completed cash close below EMA21 after at least three exchange sessions held; an 8% protective stop on the actual futures entry applies from the next session. No additional 40-day time exit is imposed on this book.',*shared[1:]]

HELP={
 'same_day_reclaim':'Enter on a live daily-EMA reclaim during 15:15–15:30 IST, using prepared completed-session selection. Existing positions keep their frozen exits.',
 'market_ema':'Nifty 500 EMA period for the completed signal gate and provisional final-minute entry gate.',
 'ema_exit_closes':'Consecutive completed stock closes below EMA21; evaluated after the minimum holding age.',
 'quote_max_age_seconds':'Maximum provider quote age; receipt time and historical candles cannot substitute.',
 'entry_window_seconds':'Legacy next-session entry window only. Same-day reclaim entries use 15:15–15:30 IST; no late fills.',
 'hard_stop_pct':'Legacy futures protective stop only. New same-day entries use the frozen qualifying cash candle low on a completed-close basis.',
 'rs_floor':'Existing app percentile RS floor on the exact completed session, not a Nifty RS ratio.',
 'base_sessions':'Prior N cash sessions, excluding the breakout candle.',
 'base_range_pct':'100 × (prior base high / prior base low − 1).',
 'volume_multiple':'Signal volume divided by the mean of preceding completed sessions; signal excluded.',
 'near_high_pct':'Maximum percentage below trailing high: intraday high for base breakout, closing high for pullback.',
 'sma_rise_sessions':'Pullback requires both SMAs above their values this many completed sessions earlier.',
 'touch_sessions':'Recent sessions including trigger; compare each candle with its own EMA.',
 'estimated_margin_pct':'Estimated one-lot futures margin; not a broker-verified margin quote.',
 'brokerage_per_lot':'₹500 round-trip brokerage per one-lot contract segment; statutory fees additional.',
 'enabled':'Allow new prospective paper signals. Existing position monitoring and pending exits continue.',
 'kill_switch':'Block new entries and request closure under the recorded execution model; the live pullback book waits for fresh executable bids.'
}
