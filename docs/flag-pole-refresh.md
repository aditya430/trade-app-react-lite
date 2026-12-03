# Flag & Pole refresh and breakout states

## Completed-session refresh correction and breakout state

The reported Main comparison was against 3 December 11:55 AM, followed by a saved refresh at 5:23 PM. That crosses the close and changes the required latest completed candle. The hosted database was not accessible from this checkout, so the exact exclusion of each reported ticker was not verified. Two independent defects were reproduced with isolated synthetic data: midnight/open duplicates caused an otherwise valid stock to disappear, and a partially refreshed daily universe replaced the previous full watchlist and generated false drops.

Preparation now resolves one candle per exchange date using newest observation/receipt/event precedence before applying the bounded limit. It uses the local analytical exchange calendar, rejects actual session gaps/invalid OHLC, and checks the completed RS snapshot date. A partial refresh retains the prior saved list, explicitly labels that list as retained, and pauses New/Dropped comparison. The summary stores only counts and at most five pending symbols; it adds no raw candle retention. Once data is complete, normal membership comparison resumes. The original pattern thresholds remain unchanged.

On request, the list now includes two states:

- **Forming flag:** the current completed-session price pattern meets the existing 20-session pole, ≥25% rise, 4–20-session peak age, ≤12% pullback and current RS ≥60 checks.
- **Flag breakout:** the previous completed session's price pattern met the flag checks and the latest completed close finishes strictly above that flag high. The current saved RS must still be ≥60. The high age shown advances by one on the breakout day. This is the first completed breakout session, not an indefinitely retained signal. A wick-only break, equal close, or a previous price pattern with excessive pullback fails.

The scanner tests numerical conditions; it does not verify a classic visual flag, a channel slope or volume contraction. Thus a rule-based candidate such as the questioned AIIL cannot be called a visually confirmed pattern from these rules alone. No extra shape filter was silently added. These are analytical states only; Research rules, positions and trade execution remain unchanged. API reads never run either detector.


Pole lookback is now 20 completed sessions before the peak. The ≥25% rise, 4–20-session forming-flag age, ≤12% pullback, RS ≥60 and daily-close breakout confirmation are unchanged. The existing saved-candle read is bounded to 42 bars; results prepared under the earlier 40-session rule are not retained as 20-session candidates during an incomplete refresh.


The preparation schedule is now after 6:00 PM IST with bounded 15-minute retries in the existing worker. See [day-end and stock-type behavior](terminal-day-end-and-stock-type.md).
