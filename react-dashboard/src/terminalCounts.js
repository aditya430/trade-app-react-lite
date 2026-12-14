// Derive chips from the displayed response, including hydrated/unchanged caches.
// No separate count state can race source loading or retain another filter's totals.
export function terminalSourceCounts(board){
 const counts={};
 for(const [id,value] of Object.entries(board?.counts||{}))if(Number.isInteger(value)&&value>=0)counts[id]=value;
 for(const card of board?.cards||[])if(card?.source?.id&&Number.isInteger(card.total)&&card.total>=0)counts[card.source.id]=card.total;
 return counts;
}
