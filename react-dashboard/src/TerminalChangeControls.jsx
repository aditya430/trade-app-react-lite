import React from 'react';
export default function TerminalChangeControls({cards,selected,onChange,onClear}){
 const newSymbols=new Set(cards.flatMap(card=>card.changes?.new_symbols||[]));
 const droppedSymbols=new Set(cards.flatMap(card=>card.changes?.dropped_symbols||[]));
 const paused=cards.some(card=>card.status==='partial'||card.changes?.dropped_paused),known=cards.some(card=>card.changes);
 return <div className="scannerChangesControls scannerMetaLine terminalChangeFilters" role="group" aria-label="Filter watchlist changes">
  <button type="button" aria-pressed={!selected} onClick={onClear}>All matches</button>
  <button type="button" className="activityCount" disabled={!known} aria-pressed={selected==='new'} onClick={()=>onChange('new')}><span className="activityBadge">New</span><b>{newSymbols.size}</b></button>
  <button type="button" className="activityCount activityMatched--dropped" disabled={paused||!known} aria-pressed={selected==='dropped'} onClick={()=>onChange('dropped')}><span className="activityBadge">Dropped</span><b>{paused?'—':droppedSymbols.size}</b></button>
  <span>{paused?'Dropped comparison paused until coverage completes':known?'Filter this table by saved watchlist additions or removals':'Changes appear after a previous complete saved watchlist is available'}</span>
 </div>;
}
