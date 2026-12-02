// These explanations describe the implemented RS model, not external platform formulas.

function peerTopic(dimension){
  const label=dimension==='sector'?'Sector':'Industry';
  return {id:`vs_${dimension}`,title:`Stock vs ${label}`,intro:`Compare a stock with its own ${dimension} peers, rather than only with the market index.`,blocks:[
    {title:'Without selecting a group: stock versus its other peers',paragraphs:[`Each stock is compared with other stocks in the selected universe and the same ${dimension}. The stock itself is excluded from its peer basket. This prevents a large move in that stock from lifting its own comparison baseline.`],rows:[
      ['Other peers / Industry peers','Number of other stocks with valid closes on both selected comparison dates. Missing-price stocks are excluded.'],
      ['Median peer return %','The middle return of those other stocks. For an even number of peers, the two middle values are averaged.'],
      [`RS vs ${label} / RS / ${label}`,`Stock growth factor divided by the median growth factor of its other ${dimension} peers. Above 1 = outperforming peers; below 1 = underperforming. This is not a 1–99 rating.`],
      ['RS vs Nifty 50 / Stock return','Retained alongside the peer comparison. A stock can lead its peers while still lagging the wider market, or vice versa.'],
      ['Peer data / —','Explains missing mapping, comparison prices or other peers. A single-stock group has no other peer; it is unavailable, not automatically neutral at 1.000.'],
    ],example:{title:'Example: leading peers while lagging the index',lines:['Stock +10%; median of other peers +5%; Nifty 50 +15%.','Peer RS = 1.10 / 1.05 = 1.048: the stock outperformed its peers by about 4.76%.','Nifty RS = 1.10 / 1.15 = 0.957: the same stock underperformed Nifty by about 4.35%. Both statements can be true.']}},
    {title:'After choosing a group: the comparison matrix',paragraphs:[`Choose a ${dimension} from the dropdown, or select its name in the ${label} RS tab, to open a stock-by-stock matrix.`],rows:[
      ['Row stock / column stock','Each cell = row stock growth ÷ column stock growth over the same dates. It compares those two stocks directly, not the group median.'],
      ['Green / red / 1.000','Green above 1 means the row stock beat that column stock. Red below 1 means it lagged. A value of 1 means equal performance. The diagonal is blank because self-comparison adds no information.'],
      ['Peers beaten','Count of valid non-self comparisons above 1. Ties are not wins. Use the displayed denominator; this is a count, not a win rate for trades.'],
      ...(dimension==='sector'?[['Optional sector-index column','Where matching official sector-index closes exist, the matrix includes that index as an extra comparison. Its column is included in “Peers beaten”, labelled “incl. index”. The remaining columns are individual stocks.']]:[]),
      ['Search and group controls','Search narrows the stocks shown as rows. It does not create a new peer universe or recalculate the original returns. Choose another group to change the peer set.'],
    ]},
  ]};
}

export const RS_GUIDE_TOPICS=[
  {id:'shortlist',title:'Trading shortlist · Live',intro:'Combine completed RS ratings with live stock and group direction, session VWAP and a completed opening-range breakout.',blocks:[
    {title:'Long and Short eligibility',rows:[
      ['Long','Previous completed-session RS ≥85; stock, sector and industry rising today and outperforming the chosen benchmark.'],
      ['Short','Previous completed-session RS ≤15; stock, sector and industry falling today and underperforming the chosen benchmark.'],
      ['Group evidence','Each sector / industry needs at least three currently available members and 70% quote coverage. These are constituent medians, not official index returns.'],
      ['Shortlist coverage','At most 160 matching candidates receive candle evaluation, ordered by absolute live excess. Overflow remains visible with an explicit coverage reason; selecting a smaller universe can bring it into scope.'],
      ['Breakout + VWAP','The 09:15–09:30 IST range is frozen. A later completed 15-minute candle must close beyond the range and above session VWAP for Long, below it for Short. Earliest confirmation: 09:45. Session VWAP uses one-minute typical price × volume; incomplete minute coverage blocks the calculation.'],
      ['Entry / stop / risk','Entry is the current indicative cash LTP only when eligible. Stop is the low of the confirmation candle for Long, high for Short. Risk % is the distance from that indicative entry to the stop. No guaranteed exit or option/futures fill is implied.'],
    ]},
    {title:'Reading the states',rows:[
      ['Eligible','All current checks pass. The first confirmation is less than 15 minutes old and current price retains range / VWAP / stop alignment. Source quotes must be no older than 90 seconds.'],
      ['Watching','Ratings and live group checks pass, but no completed range + VWAP confirmation exists yet.'],
      ['Blocked','A required input or gate is unavailable or not passed. Select the row for all checks, source times and minute coverage. Missing data is not zero.'],
      ['Invalidated / Expired','Price has lost the required alignment, or the one-candle validity window has ended. A closed session is not actionable. The first confirmation is not replaced with a later candle to manufacture a fresh setup.'],
      ['Using the shortlist','Prioritize research or existing strategy signals; check actual contract liquidity and risk separately. No orders or paper entries are created, and profitability has not been demonstrated. The view reuses shared quotes and stored candles without launching broker history downloads.'],
    ]},
  ]},
  {id:'today',title:'Today · Live',intro:'Observe current-session stock and group performance separately from completed-session analysis.',blocks:[
    {title:'Today performance',rows:[
      ['Stock Today %','Latest provider-timestamped cash price divided by the previous-session close, minus one. This includes the current session only and is unconfirmed.'],
      ['Sectors / Industries / Themes','Median constituent Today return within the selected universe. At least 70% current quote coverage is required. Groups differ from official index weighting; themes overlap. Select a group for its stocks.'],
      ['Excess vs benchmark · pp','Stock/group Today return minus the selected benchmark Today return, in percentage points. Positive means outperforming today; it does not create a 1–99 rating.'],
      ['Freshness / unavailable','During regular trading, quotes older than 90 seconds, quotes from another date and prices lacking the previous-session close are excluded. A dash is unavailable, not zero. After the close the view shows explicitly labelled last observations.'],
      ['Completed sessions','Return to the existing daily-close views for confirmed ratings and rotation. Live Today does not overwrite daily history, emit rotation alerts or open trades.'],
    ]},
    {title:'Why Auto can rise today while rotation says Weakening',paragraphs:['Weakening means the group still beats the benchmark over 20 completed sessions, while that relative advantage has decreased compared with five sessions ago. Today’s gain is a separate observation. The 1/5/20-session selector changes return and endpoint comparisons, not the rotation model. Leading is above-1 RS with positive momentum; Improving is below-1 RS with positive momentum; Lagging is below-1 RS with negative momentum. Neutral means equality or flat momentum.'],example:{title:'Different time windows',lines:['Auto is up 2% today, versus Nifty 500 up 1%: excess is +1 percentage point today.','Its completed-session 20D RS fell from 1.08 five sessions ago to 1.04: it is still outperforming, with weakening relative momentum. Both observations can be correct.']}},
  ]},
  {id:'overview',title:'Overview',intro:'The RS landing view summarizes leadership without changing existing ratings or comparison formulas.',blocks:[
    {title:'Top groups and strong stocks',rows:[
      ['Top 5 / Bottom 5 sectors, industries and themes','Sorted by existing 1–99 group rating, with strength rank as a tie-breaker. This is not the top five one-day returns. Each group needs three stocks, 70% coverage and 253 completed sessions. Lists may overlap when few groups qualify or ratings tie.'],
      ['RS rating >85','Strictly 86–99. Stocks retain the fixed Nifty 750 reference even when the displayed universe is smaller. Missing ratings are excluded, not treated as zero.'],
      ['Trend health 5/5','All five existing trend-health checks passed. This describes historical price structure, not an expected win rate.'],
    ]},
    {title:'Stock leadership changes',rows:[
      ['Rotation benchmark','Choose Nifty 50 or Nifty 500. A stock’s 20-session growth divided by index growth gives RS; its percentage change over five sessions gives RS momentum.'],
      ['Leading / Improving / Weakening / Lagging','Leading = RS >1 with rising momentum. Improving = RS <1 with rising momentum. Weakening = RS >1 with falling momentum. Lagging = RS <1 with falling momentum. These short-term states differ from long-term ratings and Advancing/Basing/Topping/Declining stages.'],
      ['1 / 5 / 20 sessions','Five sessions is the default review. The selector changes group/stock return columns and endpoint leadership changes, not the long-term rating formula or the 20-session RS / five-session momentum model. These are exact completed benchmark sessions, not calendar days. A five-session card compares the two endpoints, not every intermediate move. Current constituent membership is used.'],
      ['Leading → Lagging / Lagging → Leading','Direct end-state changes for comparable stocks. Newly Leading includes any prior non-Leading state; Lost leadership includes any valid exit from Leading. These counts overlap, so do not add them.'],
      ['Unavailable / —','Missing exact prices suppress that comparison. The denominator shows comparable stocks; when none are available the count is a dash, not a zero.'],
    ]},
    {title:'Group rotation and drill-down',paragraphs:[
      'The sector, industry and theme cards show current Leading/Improving groups and breakout confirmations using the existing Rotation Monitor checks. New leaders, newly qualified early-recovery groups and new breakouts compare the selected 1/5/20-session endpoints. Changes in a group’s eligible member cohort suppress its comparison.',
      'Select a stock metric or transition card to filter the stock table. Open a stock for its existing detail/chart, or open the visible subset in Stocks & Strength. Select a group to compare members over the rotation window. CSV preserves the as-of date, benchmark and selected comparison state.',
      'Themes overlap. Group counts cannot be summed into a unique stock count. Incomplete/historical snapshots retain their warning; daily RS uses completed candles rather than live intraday marks.',
    ]},
    {title:'Download PDF',paragraphs:[
      'Download PDF exports the exact loaded snapshot and selected review window, with all top-five and bottom-five sector/industry/theme lists, fully expanded Improving and Leading groups, every stock rated above 85, and complete stock leadership-transition lists. Search filters, collapsed groups and the initial 20-row screen limit do not limit the report.',
      'The report includes a 1/5/20-session transition summary, coverage, benchmark, comparison dates and unavailable-data warnings. If the saved snapshot has expired, refresh the overview before downloading. A missing comparison remains unavailable rather than a zero.',
    ]},
  ]},
  {id:'basics',title:'Start here',intro:'Relative Strength answers “what is performing better than what?” It is a research view, not an order-entry strategy.',blocks:[
    {title:'Four numbers that should not be confused',rows:[
      ['Return %','The actual price change over a period. A +10% return means ₹100 became ₹110, before costs and dividends.'],
      ['RS ratio, around 1','A stock or basket’s growth divided by a benchmark’s growth. 1.05 means its growth factor was 5% stronger; 0.95 means 5% weaker. It does not mean a 5% absolute price gain or loss.'],
      ['RS rating, 1–99','A percentile-like ranking of weighted past returns. Higher is stronger. 99 is near the top of the reference distribution; it does not mean 99% expected profit, 99% success probability or RSI 99.'],
      ['Rank, 1 / N','An ordinal place among eligible groups. Rank 1 is strongest. A falling rank number is improvement; a rising 1–99 rating is improvement.'],
      ['RSI','A separate momentum indicator. The RS ratings and benchmark comparisons in this section are not RSI.'],
    ]},
    {title:'What each tab is for',rows:[
      ['Overview · default','Top-five sectors, industries and themes by 1–99 rating; stocks rated above 85; short-term stock leadership transitions; group Leading/Improving and breakout cards.'],
      ['Group Performance','Compare 1-day, 1-week and 1-month group returns, then inspect long-term 1–99 ratings and daily/weekly rank changes. Switch between Industries, Sectors and Themes.'],
      ['Rotation Monitor','See whether group strength is leading, improving, weakening or lagging; inspect breadth and breakout confirmation.'],
      ['Stocks & Strength','Combine individual stock ratings, changes, trend health, charts and selected-date benchmark/peer comparisons.'],
      ['Sector RS / Industry RS','Compare each group’s median stock growth with Nifty 50 and Nifty 500 over your selected dates.'],
      ['Stock vs Sector / Stock vs Industry','Compare a stock with its other peers or open a stock-by-stock matrix.'],
    ]},
    {title:'Choose dates and universe first',rows:[
      ['Universe','F&O stocks, Nifty 50, Nifty 500 or Nifty Total Market 750 determines which stocks are displayed and which stocks contribute to group baskets. Current constituent lists are used.'],
      ['As of','Overview, Group Performance and Rotation Monitor use the selected end date, with their own fixed lookbacks. They do not use the From date.'],
      ['From / To + Calculate','Benchmark and peer comparisons use the displayed start/end close pair. Select the range and Calculate. The normal initial comparison range is about three months. Actual completed session dates are displayed.'],
      ['Mixed lookbacks in Stocks & Strength','The 1–99 rating always uses its longer-term weighted windows. From/To changes the benchmark and peer columns, not those rating windows. Changing To also selects the rating’s as-of date.'],
      ['Trading sessions','1D = one completed trading session; 1W = five; 1M = 21. Weekends and exchange holidays do not count as trading sessions.'],
      ['Refresh view / Latest candles','Refresh requests the latest stored view and may request a history catch-up. Latest candles resets the end date to today. Both still use completed daily closes; an unfinished daily candle is not a completed daily RS observation.'],
    ]},
    {title:'A first-time review sequence',steps:[
      'Start with Overview to identify high-rated groups and stocks, then open Group Performance. Compare a group across 1D, 1W and 1M instead of assuming a single green day is a trend.',
      'Check its rating, rank changes and coverage. A high rating describes past leadership; a positive rank change describes recent improvement.',
      'Open Rotation Monitor. Inspect participation and the passed/failed checks, not just the colored quadrant.',
      'Select the group to compare its stocks. In Stocks & Strength, inspect rating, trend health, selected-date RS and the price chart together.',
      'Use the peer tabs to check whether the stock is leading its own group. Verify dates and data warnings before comparing values.',
    ]},
  ]},
  {id:'groups',title:'Group Performance',intro:'This is the default view. The three return columns and the ratings table answer different questions.',blocks:[
    {title:'Sectors, industries and themes',rows:[
      ['Sector','A broad business classification, such as Financial Services. Sector and industry are stored separately; a broad sector is not treated as the narrow industry.'],
      ['Industry','A narrower business peer group, such as Capital Markets within Financial Services. Exchange, data-platform or other basic-industry descriptions may be more specific again.'],
      ['Theme','A cross-sector business exposure based on dated NSE thematic constituent snapshots. Initial themes include Defence, EV & New Age Automotive, Railways PSU, Digital India, Travel & Tourism, Manufacturing, Capital Markets, and Transportation & Logistics.'],
      ['Overlapping themes','A stock can belong to several themes. Theme returns cannot be added together as independent portfolio returns. Membership is not a measured percentage of company revenue exposed to that theme.'],
      ['Membership date / source','The source links and snapshot date appear under Rating method and theme sources. Historical previews use current classifications and memberships, not reconstructed historical constituent lists.'],
    ]},
    {title:'Read the 1 DAY / 1 WEEK / 1 MONTH columns',rows:[
      ['Median return','Calculate each eligible stock’s price return between the column’s exact dates; sort those returns and take the middle value. This reduces the influence of one exceptional stock. It is not the sum of returns or an official index return.'],
      ['Stocks: available / total','For example, 8/10 means eight classified stocks in this universe have both required closes; two are missing an endpoint. The median uses the eight available stocks. Amber counts flag partial coverage.'],
      ['Green / red / zero','Green means positive absolute return, red negative, and zero means flat at the displayed precision. This does not by itself say whether the group beat Nifty.'],
      ['Horizontal bar','Shows the sign and size of the median return. Each period has its own scale: equal bar widths in 1D and 1M do not mean equal returns.'],
      ['Sorting / Show more','Returns are sorted strongest to weakest within each period. Large lists show leaders and laggards first; Show more reveals the middle groups. Search narrows the displayed groups.'],
      ['Click a group','Opens its member-stock comparison over that column’s exact dates. Theme selections open Stocks & Strength filtered to that theme.'],
      ['Download group returns','Exports period, exact dates, group, universe, stock count, coverage and median return. It is distinct from the ratings export.'],
    ],example:{title:'Example: median is not the group’s best stock',lines:['Three stock returns are −2%, +4% and +20%. The group median is +4%.','If one of those stocks lacks the end close, only two stocks contribute; their middle pair is averaged. Always read the count beside the return.']}},
    {title:'How the group 1–99 rating is built',paragraphs:[
      'For each observation, eligible stocks are equally weighted in a synthetic price basket, rebalanced daily. Each day every member starts with the same weight; that day’s basket return is the average of its members’ daily returns, compounded along the price path. The eligible members are held constant across the four lookbacks for that observation. High-priced or large-cap stocks do not automatically get more weight.',
      'Weighted score = 40% × 63-session basket return + 20% × 126-session return + 20% × 189-session return + 20% × 252-session return. These are overlapping cumulative windows, approximately 3, 6, 9 and 12 months.',
      'Scores are ranked separately among sectors, among industries and among themes in the selected universe. Equal scores receive equal midrank ratings. The lowest eligible score maps to 1 and the highest to 99 when there are at least two eligible groups.',
      'The rating basket is not the median-return calculation used in the three columns above. Different weightings and lookbacks can produce different orderings without an error.',
    ],rows:[
      ['History and minimum coverage','A rating requires at least three stocks and 70% group coverage, with complete closes across the 253-session price window. Missing internal sessions are not forward-filled. Short-history substitution is not used for group ratings.'],
      ['Few groups','With only a few eligible groups, ratings are coarse: three distinct group scores may become 1, 50 and 99. Read “Rank / eligible groups” alongside the rating. A sole eligible group can have rank 1 but no meaningful 1–99 rating.'],
      ['Coverage differs from return columns','Short-period returns need just the two period endpoints. Ratings need the full history window, so the ratings table can show fewer eligible stocks than the 1D/1W/1M columns.'],
    ]},
    {title:'Daily and weekly changes: places versus rating points',rows:[
      ['Rank','Rank 1 is strongest. Ties share the same rank and can leave gaps in ordinal places. The denominator is the number of eligible groups.'],
      ['Δ Rank 1D / 1W','Previous rank minus current rank, comparing one or five completed sessions earlier. Positive/green means places gained; negative/red means places lost.'],
      ['Δ Rating 1D / 1W','Current 1–99 rating minus the earlier rating. These are rating points, not return percentages and not places.'],
      ['— instead of a change','Current/prior ratings may be unavailable. Changes are also suppressed when any eligible group or its eligible member cohort changes, because the two ranking distributions are then not comparable. The row details explain why.'],
      ['Rating details / members','Select a group row to see its weighted score, four basket returns, eligible members, comparison dates and missing-data reasons.'],
      ['Download group ratings','Exports the displayed ratings and rank changes plus dates, coverage, members, cohort identifier, model/classification versions and unavailable-data reasons. Search/sorting do not recalculate ratings.'],
    ],example:{title:'Example: two different kinds of improvement',lines:['A group moves from rank 6 to rank 3: Δ Rank = +3, shown as ↑ 3.','Its rating moves from 65 to 78: Δ Rating = +13 points. That does not mean its stocks returned 13%.']}},
  ]},
  {id:'rotation',title:'Rotation Monitor',intro:'Rotation combines relative performance and its recent momentum. It is a transparent custom model, not the proprietary JdK RRG calculation.',blocks:[
    {title:'Understand the map and four states',paragraphs:[
      'The horizontal axis is 20-session outperformance: (group basket growth ÷ selected benchmark growth − 1) × 100. The vertical axis is the percentage change in that 20-session RS ratio over five sessions.',
      'Select a dot or a table row to highlight its tail. The tail shows six completed observations, helping distinguish a recent turn from a single static reading. It is a record of the path already taken, not a projected future path.',
    ],rows:[
      ['Leading · upper right','20-session RS is above 1 and its five-session momentum is positive. The group has outperformed and that relative strength is increasing.'],
      ['Weakening · lower right','RS is above 1 but momentum is negative. The group still leads over 20 sessions, while that advantage is reducing.'],
      ['Improving · upper left','RS is below 1 but momentum is positive. It is recovering relative to the benchmark; it has not necessarily become a leader.'],
      ['Lagging · lower left','RS is below 1 and momentum is negative. Relative performance is weak and deteriorating.'],
      ['Neutral / Unavailable','Neutral means RS is at 1 or momentum is flat within the model’s tolerance. Unavailable means there is insufficient group coverage or history; it is not the same as neutral.'],
    ]},
    {title:'What the table columns measure',rows:[
      ['State / signal','The quadrant and, separately, whether Early recovery or Breakout confirmed rules passed. A Leading state alone is not breakout confirmation. “New” marks a newly qualifying transition.'],
      ['20D rank (Δ 5d)','Ranks eligible groups by their 20-session benchmark RS. Its change compares five sessions earlier when the group’s member cohort is comparable. This is different from the long-term strength rank.'],
      ['RS rating / Strength rank / Δ Rank 1D, 1W','The longer-term 1–99 basket rating and its ordinal rank changes, calculated as in Group Performance. These do not replace the 20D rank or the quadrant.'],
      ['RS 5d / 20d / 60d','Basket growth divided by selected benchmark growth over 5, 20 or 60 completed sessions. Above 1 is outperformance.'],
      ['RS momentum %','(Current 20-session RS ÷ 20-session RS from five sessions earlier − 1) × 100. This is relative acceleration, not the group’s actual five-day return.'],
      ['Above EMA-50 / breadth','Percentage of eligible members above their own daily EMA-50. This measures participation; it does not compare the group index with a moving average.'],
      ['Breadth Δ (pp)','Current EMA-50 participation minus participation five sessions ago, in percentage points. A move from 40% to 55% is +15 pp.'],
      ['Coverage','Eligible stocks / classified stocks in this universe. Rotation needs at least three stocks and 70% complete coverage of its 61-close window. Its history requirement differs from the long-term rating’s 253-close window.'],
      ['Basket return / Breakout distance','Absolute basket return and distance from its prior 20-session basket closing high appear in group details. A basket closing breakout is not an official index intraday-high breakout.'],
    ]},
    {title:'Early recovery and breakout confirmation',paragraphs:['The group detail panel lists every required check side by side. All checks for the chosen signal must pass.'],rows:[
      ['Early recovery','Improving state; 5-session RS above 1; and EMA-50 breadth higher than five sessions ago. This looks for early relative recovery, not a completed long-term uptrend.'],
      ['Breakout confirmed','Basket close above its prior 20 closing values; both 5D and 20D RS above 1; positive absolute 5D basket return; at least 50% of members above EMA-50; and at least 30% of members, with a minimum of two stocks, above their own prior 20-session closing highs.'],
      ['Members and history','Inspect each member’s five-session return, 20D RS, EMA-50 participation and closing breakout. Recent state history shows whether the reading has persisted or just changed.'],
      ['Changed membership','Changes in eligible members suppress new-transition alerts rather than treating a different basket as a genuine state change. Rating-change comparisons apply their separate full-distribution comparability rule.'],
    ]},
    {title:'Controls and saved bell alerts',paragraphs:[
      'Switch sector / industry / theme, choose Nifty 50 or Nifty 500, filter by state or qualification and sort by a metric. Compare member stocks opens the monitor’s exact 20-session dates. The CSV includes the visible table and calculation context.',
      'Automatic rotation alerts monitor Nifty Total Market 750 versus Nifty 500. Other universes, benchmarks and historical dates are previews. New qualifications are stored in the bell’s RS category; every refresh does not create another alert.',
      'The snapshot must match the latest completed session with at least 95% current stock coverage before new rotation alerts are emitted. A high rating or an ordinary rating-point change does not by itself guarantee a bell alert.',
    ],example:{title:'Relative improvement can happen during a fall',lines:['A group falls 2% while the benchmark falls 8%. Relative growth = 0.98 / 0.92 = 1.065, about +6.52% outperformance.','That relative strength is positive, but the group still lost money in absolute price terms. Check absolute return and participation as well.']}},
  ]},
  {id:'stocks',title:'Stocks & Strength',intro:'This combines individual stock rankings with selected-range market and peer comparisons. Select a stock row for its detailed chart and checklist.',blocks:[
    {title:'Stock ratings and changes',paragraphs:[
      'The stock weighted score uses 40% of its 63-session return and 20% each of its 126-, 189- and 252-session returns. Scores are assigned 1–99 ratings against the installed Nifty Total Market 750 reference list, using equal midranks for ties.',
      'Selecting F&O, a sector, an industry or a theme filters the table; it does not rerank stocks against just that smaller selection. This differs from group ratings, whose comparison population is the selected universe and group type.',
    ],rows:[
      ['RS rating','Higher is stronger past relative performance. A rating of 80 is roughly near the stronger fifth of the eligible reference distribution, with rounding and ties. It is not an 80% predicted success rate.'],
      ['Δ 1W / Δ 1M','Changes in rating points over five or 21 completed sessions. These stock columns are not daily rank places; group rank changes use different columns.'],
      ['Recorded snapshot / Reconstructed','Detail history identifies whether an earlier rating was actually archived or recomputed with current membership. Reconstructed history is not a point-in-time or survivorship-free backtest.'],
      ['History: Full / Short / Unavailable','Full history supports all four exact return endpoints. A newer listing may use its six-month return for absent nine/twelve-month listing history, explicitly flagged. At least a six-month comparison window is required. Missing endpoint prices in an established series are not treated as an IPO substitution.'],
      ['Weighted score','The blended historical return before percentile ranking. It can be negative even when a stock ranks relatively well in a weak market.'],
    ]},
    {title:'Trend health: five independent checks',paragraphs:['The score counts the following five checks. If an input is missing, the overall score is unavailable rather than assuming that check passed or failed. Individual available checks still appear in stock details.'],rows:[
      ['1 · Price above SMA 150','Latest completed close is above the 150-session simple moving average.'],
      ['2 · SMA 150 rising','SMA 150 is above its value 20 sessions earlier. This check requires a rise, not the greater-than-1% threshold used for the Advancing stage label.'],
      ['3 · SMA 50 above SMA 150','The shorter daily average is above the longer daily average.'],
      ['4 · Price above SMA 50','Latest completed close is above the 50-session average.'],
      ['5 · RS rating at least 70','The stock’s 1–99 rating is 70 or more.'],
      ['5/5 does not guarantee a good entry','It describes trend conditions already present. A strong stock can be extended, face resistance or reverse.'],
    ]},
    {title:'Stage labels and stage history',paragraphs:['The app uses the following explicit daily-close rules. SMA 50 and SMA 150 approximate 10 and 30 trading weeks; they are not EMAs or moving averages of completed weekly candles. The SMA-150 slope is its percentage change over 20 sessions.'],rows:[
      ['Advancing','Price above SMA 150 and the SMA-150 slope greater than +1%.'],
      ['Declining','Price below SMA 150 and the slope less than −1%.'],
      ['Topping','Price below SMA 150 and the slope at least −1%.'],
      ['Basing','All remaining cases with the required inputs available. It is a model classification, not a guarantee that a chart has completed a base.'],
      ['Since / stage history','Shows when the current consecutive stage began and the recent stage transitions. Missing inputs produce no stage label.'],
    ]},
    {title:'Stock table and detail fields',rows:[
      ['Return % / Start close / End close','Actual stock price return and endpoint prices for your selected From/To range. These need matching comparison dates.'],
      ['RS / Nifty 50 and RS / Nifty 500','Growth ratios over the selected comparison dates, with 1 as the neutral baseline. The Nifty 50 excess % and Nifty 500 excess % columns express (ratio − 1) × 100, not a simple subtraction of return percentages.'],
      ['Index comparisons','Choose Columns → Index comparisons to see every stock against Nifty 500 (CNX 500), Bank Nifty, Nifty Midcap 100 (CNX Midcap) and Nifty Smallcap 100 (CNX Smallcap), using the same selected dates. Above 1 is outperformance; below 1 is underperformance. Missing index endpoints leave only that comparison unavailable. These are growth ratios, not additional 1–99 ratings. Comparing a non-bank stock with Bank Nifty does not mean it belongs to the banking sector.'],
      ['RS / Sector and RS / Industry','Growth compared with the median growth of other stocks in the same group and selected universe. Self is excluded. Industry peers is the usable other-peer count.'],
      ['Extension / SMA150','(Latest close ÷ SMA 150 − 1) × 100. Positive means above that average; a large positive number means farther from it, not automatically a better entry.'],
      ['From closing high','(Latest close ÷ highest close in the last 252 sessions − 1) × 100. Zero means at that closing high; a negative value is the distance below it.'],
      ['252-session closing range','Lowest to highest completed close in that window. It is not the intraday 52-week high/low shown by some broker apps.'],
      ['Classification / Price data / History','Separate whether the company is mapped, comparison closes are present and rating history is adequate. These can differ for the same stock.'],
      ['Columns / Search / Sort / Minimum rating','Use Compact, Index comparisons or All details, search, group filters and rating/stage thresholds. Filters affect the visible list, not the reference ratings. Download visible list exports the filtered stocks and calculation fields.'],
    ]},
    {title:'Read the stock chart',paragraphs:[
      'The chart shows up to 252 benchmark sessions of closing prices with SMA 50 and SMA 150. It uses closing prices, not a candlestick execution simulation. Drag to pan, wheel/pinch to zoom, drag the scale to adjust and use Fit chart to restore the view.',
      'The RS line is the stock/index price ratio rebased to 100 on the first valid matching visible close. Select Nifty 50, Nifty 500, Bank Nifty, Nifty Midcap 100 or Nifty Smallcap 100 for that line. Each line shows its recorded baseline date; missing index dates remain gaps. The 63-session stock-detail comparison table uses fixed 3-month endpoints, which can differ from the main table’s chosen From/To dates. Above 100 means cumulative outperformance since that chart baseline; it is not the 1–99 rating.',
      'The chart’s 100 baseline, the table’s ratio baseline of 1, and the rating’s 1–99 scale are different presentations. A chart line of 110 and a stock rating of 80 are not contradictory.',
      'If the comparison end date differs from the rating’s as-of date, the app leaves the comparison fields unavailable. Recalculate matching dates instead of comparing stale ratios with a newer rating.',
    ]},
  ]},
  {id:'sector',title:'Sector RS',intro:'Compare broad sectors with the market over the selected From/To dates.',blocks:[
    {title:'Read each sector row',rows:[
      ['Sector','Broad business group. The group includes stocks in the selected universe with closes at both comparison endpoints.'],
      ['Status: Leading / Lagging / Neutral','Leading means the median sector-stock growth beat Nifty 50; Lagging means it did worse; Neutral means equal. This label has no momentum condition and is not the Rotation Monitor quadrant.'],
      ['Stocks','Number of sector stocks with comparison prices. It is not a number of trades.'],
      ['Above RS 1','Count of those stocks whose individual growth beat Nifty 50. This is market-outperformance participation, not EMA breadth.'],
      ['Median return %','Median actual stock return of that sector. Group summaries include each stock; self-exclusion applies only when comparing an individual stock with its peers.'],
      ['RS vs Nifty 50','Median sector-stock growth ÷ Nifty 50 growth over the same dates. Above 1 is outperformance.'],
      ['RS vs Nifty 50 % / Nifty 500 %','(Median stock growth ÷ selected index growth − 1) × 100. Different benchmarks can give different answers.'],
    ],example:{title:'Example: sector relative strength versus actual return',lines:['Median sector-stock return +10%; Nifty 50 +5%. Sector RS = 1.10 / 1.05 = 1.048; RS% ≈ +4.76%.','The simple return difference is +5 percentage points. That is not the same formula as the displayed RS%.']}},
    {title:'Controls and drilldown',paragraphs:[
      'Choose From/To and Calculate, search sector names and sort by median RS, Nifty 500 RS, median return or stock count. The overview chips can filter leading or lagging groups; Clear restores all groups.',
      'Select a sector name to open Stock vs Sector for the same comparison. That matrix may also show an official sector index if matching index prices are available. The sector summary itself remains a median-stock peer basket, not that official index.',
      'Download sector CSV exports the comparison summary. Check the displayed actual start/end dates and classification source when comparing it with a broker index chart.',
    ]},
  ]},
  {id:'industry',title:'Industry RS',intro:'Find leadership within narrower business peer groups; a strong parent sector does not imply every industry is strong.',blocks:[
    {title:'Read an industry row',rows:[
      ['Industry / Sector','The narrower group and its broad parent. For example, Capital Markets belongs to Financial Services, while Banks is a different industry within that broad sector.'],
      ['Status / Stocks / Above RS 1','Status compares the median industry-stock growth with Nifty 50. Stocks is the number of valid members; Above RS 1 counts members individually outperforming Nifty 50.'],
      ['Median return / RS ratios / RS%','Use the same formulas as Sector RS, but with industry members. The benchmark dates stay identical. Groups include all their valid members; individual peer comparisons exclude self.'],
      ['Small groups and missing mapping','A median may exist with only one stock. That does not mean its peer comparison or long-term group percentile is valid. Group ratings separately require three stocks and 70% full-history coverage. Unclassified industries do not become a fabricated peer group.'],
    ]},
    {title:'Controls and drilldown',paragraphs:[
      'Use the Sector filter to compare industries inside one broad sector, or leave it blank for all industries. Search and sort do not change the original calculated returns.',
      'Select an industry name to open Stock vs Industry. The matrix compares its stocks with one another; a broad Financial Services index is not substituted as an official Capital Markets industry index.',
      'Download industry CSV exports the selected-date summary. The classification details disclose mapping coverage and sources separately from price-data coverage.',
    ],example:{title:'Example: different leaders inside one sector',lines:['A Financial Services sector can be positive overall while Banks lags and Capital Markets leads.','Industry RS helps expose that difference; Stock vs Industry then shows which members are actually leading their own business peers.']}},
  ]},
  peerTopic('sector'),
  peerTopic('industry'),
  {id:'data',title:'Data, colors & common questions',intro:'Use the dates, coverage and calculation context to understand differences before treating them as errors.',blocks:[
    {title:'Colors, symbols and missing values',rows:[
      ['Green / red in return columns','Positive / negative actual price return. In RS% columns they mean outperformance / underperformance; the stock may still have fallen in absolute terms.'],
      ['↑ / ↓ in group rank changes','Places gained / lost. A positive rank change is improvement because the rank number itself becomes smaller. Stock Δ 1W/1M columns instead show rating-point changes.'],
      ['Amber','Partial coverage, warnings or weakening rotation state, depending on the labelled field. Read the word/column label as well as its color.'],
      ['✓ / ✕ / — in trend health','Passed / failed / unavailable. Missing data is not automatically a failed investment case.'],
      ['— in tables','Unavailable or non-comparable, not zero. Hover the field where a reason is available or open the group/stock details. Self-comparisons also use a blank diagonal.'],
      ['Rounding','Values are calculated at full precision and rounded for display. A displayed 1.000 or 0.00 can hide a tiny positive/negative difference.'],
    ]},
    {title:'Why data may be unavailable or seem inconsistent',rows:[
      ['No new daily value during trading','These studies use completed daily closes. Intraday LTP can move while the daily RS reading still represents the previous completed session.'],
      ['Stale / incomplete snapshot','The displayed As of date is the calculation date; Latest completed session is the expected date. A file update time is not proof every stock has the latest close. Group Performance, rotation and rating freshness checks require at least 95% current stock coverage in their checked universe.'],
      ['Refresh does not fetch new data','The connected installation needs market-data access. Automatic catch-up respects collector hours; a manual refresh may request an outside-hours catch-up. Existing data stays visible with a warning while the provider catches up.'],
      ['High rating but a red recent return','A 1–99 rating blends several months. A leader can fall over one day or one week. Check both the long-term rating and the current selected-range comparison.'],
      ['Leading here, Weakening there','Sector/Industry RS’s Leading means selected-date outperformance. Rotation’s Weakening means 20D outperformance whose relative momentum is falling. Different windows and conditions can both be correct.'],
      ['Green group but unavailable rating','Short-period medians need endpoint pairs; long-term group ratings need a complete 253-session window, three stocks and 70% coverage.'],
      ['Changing universe changes a group rating','The stocks in that basket and eligible group distribution can change. Stock ratings remain anchored to their fixed Nifty 750 reference; group ratings do not use that same fixed stock distribution.'],
      ['No rating change shown','An older observation or adequate history may be missing. Group changes are also suppressed when eligible group/member distributions change. Stock details distinguish recorded and reconstructed comparison history.'],
      ['Broker chart or another website differs','Check instrument, universe, dates, dividend/split adjustments, SMA versus EMA, daily versus weekly averages, weighting, return windows and percentile reference. Similar names need not mean identical formulas.'],
    ]},
    {title:'Data scope and limitations',paragraphs:[
      'All RS calculations here use price returns. Dividends, brokerage and trading costs are not included. The provider’s corporate-action adjustment is unverified; splits or bonuses can distort price-based returns and ratings.',
      'Current universe/classifications and dated theme snapshots are used for historical previews. This is not a survivorship-free backtest. An observed archived stock rating is identified separately from reconstructed history.',
      'Group Performance has no liquidity filter. Rotation does not use volume confirmation because the shared history stores daily closes. Missing prices are excluded or invalidate a study according to its stated coverage rules; old prices are not silently carried forward to fill a missing session.',
      'RS does not open or close trades, change strategy entry rules or provide a learned probability. Leading, Improving, high ratings and breakout confirmations describe observed conditions; they do not guarantee the next price move.',
    ]},
    {title:'Downloads, details and bell history',paragraphs:[
      'Group returns and group ratings have separate CSV downloads. Rotation CSV exports the visible groups and their benchmark/model context. Stocks & Strength exports the visible filtered stock list. Sector/Industry comparison downloads use their selected date range.',
      'Keep As of date, universe, classification/model version and the comparison dates with any exported figures. A weekly rank change uses five trading sessions, not necessarily the previous calendar Friday.',
      'The bell’s RS history stores qualifying benchmark-status crossings and new rotation qualifications. Read each event’s universe, benchmark, dates and lookback. A watchlist, rating change, return change and saved alert are different records.',
    ]},
  ]},
];

export function guideTopics(query='',active='basics'){
  const words=query.trim().toLowerCase().split(/\s+/).filter(Boolean);
  if(!words.length)return RS_GUIDE_TOPICS.filter(topic=>active==='all'||topic.id===active);
  return RS_GUIDE_TOPICS.filter(topic=>{const text=JSON.stringify(topic).toLowerCase();return words.every(word=>text.includes(word));});
}
