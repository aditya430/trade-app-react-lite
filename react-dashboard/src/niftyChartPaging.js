import {mergeChartPages} from './chartIncremental.js';
import {mergeChartHistory} from './chartHistoryPaging.js';

export function mergeNiftyChart(current,value,older=false,cursor=null){
 const sameUnderlying=!current||current.underlying_instrument_key===value.underlying_instrument_key;
 const sameOption=!current||current.option?.instrument_key===value.option?.instrument_key;
 // Live rollover/selection can change the exact key. Never join two contracts.
 if(older&&(!sameUnderlying||!sameOption))return current;
 const previous=sameUnderlying?current:null;
 const latest=older?current:value;
 return {...latest,
  candles:older?mergeChartPages(value.candles,previous?.candles):mergeChartPages(previous?.candles,value.candles),
  option:{...latest.option,candles:older?mergeChartPages(value.option?.candles,current?.option?.candles):mergeChartPages(sameOption?current?.option?.candles:[],value.option?.candles)},
  history:mergeChartHistory(previous?.history,value.history,older,cursor),
 };
}
