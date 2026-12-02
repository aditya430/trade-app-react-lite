export const DEFAULT_BUYING_VARIANT='unhedged';
export function optionBuyingBookLabel(row){
 if(!['weeklyOptionBuying','monthlyOptionBuying'].includes(row?._scannerId)||!row.book_variant)return '';
 return row.book_variant==='unhedged'?'Unhedged':row._scannerId==='monthlyOptionBuying'?'Hedged':'Existing rules';
}
export function optionBuyingVariant(data,variant=DEFAULT_BUYING_VARIANT){
 if(!data)return null;
 if(data.books)return data.books[variant]||null;
 if(variant==='original')return data;
 // Never label an older backend's spread ledger as the unhedged alternative.
 return {status:'not_started',holdings:[],open_positions:[],closed_trades:[],watchlist:[],rows:[],
  message:'The unhedged alternative is waiting for the updated backend.',health:{}};
}
