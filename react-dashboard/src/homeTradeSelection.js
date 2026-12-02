import {panchakSelection} from './panchakPresentation.js';
import {firstField} from './workspaceViews.js';

export function homeTradeSelection(row){
  if(!row)return null;
  if(row._scannerId==='panchak')return panchakSelection(row);
  if(['tightBaseBreakout','leaderPullback21'].includes(row._scannerId))row={...row,setup_id:row.trade_id||row.setup_id};
  const weeklyCall=row._scannerId==='weeklyOptionBuying'&&row.cash_entry!=null;
  const option=weeklyCall||['priceActionOptions','niftySupertrend','stockOptionIntraBuy','ema921Refinement','stockOptionIntradayV2','positionalOptionBuying','niftyEmaOtm','gapFiboOptions'].includes(row._scannerId);
  const legsOnly=!weeklyCall&&['weeklyOptionBuying','weeklyOptionSelling','monthlyOptionBuying','monthlyOptionSelling','optionsSelling'].includes(row._scannerId);
  const side=firstField(row,['side','signal']);
  return {...row,symbol:firstField(row,['symbol','Symbol','ticker','stock']),
    timeframe:option?'5m':'daily',
    entryDate:firstField(row,['entry_at','entry_time','entry_date','date']),exitDate:firstField(row,['exit_at','exit_time','exit_date']),
    entryPrice:legsOnly?null:firstField(row,option?['cash_entry','cash_entry_price','cash_signal_close']:['entry_price','futures_entry_price','cash_entry_price','Price']),
    exitPrice:legsOnly?null:firstField(row,option?['cash_exit','cash_exit_price']:['exit_price','futures_exit_price']),
    stopPrice:legsOnly?null:firstField(row,option?['cash_stop','index_stop']:['stop_price','futures_stop_price','futures_stop']),
    targetPrice:legsOnly?null:firstField(row,option?['cash_target']:['target_1','target_2r','target_price','futures_target_2']),
    motherHigh:row.mother_high,motherLow:row.mother_low,motherDate:row.mother_date,setupDate:row.inside_date||row.setup_date,
    insideDates:row.inside_dates||[],nestedCount:row.compression_count,
    side:side==='PE'?'SHORT':side==='CE'?'LONG':side,
    optionCandidate:row,
  };
}
