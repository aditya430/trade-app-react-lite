import {isValidElement,cloneElement} from 'react';
import {numeric} from './tableData.js';

export function isPnlColumn(label){
 const text=String(label||'').trim();
 return /p\s*(?:&|\/)\s*l|\bpnl\b|profit\s*(?:and|\/)\s*loss/i.test(text)||/^(?:gross|net|realized|unrealized)\s*(?:[₹(]|INR\b)/i.test(text);
}
function text(node){
 if(node==null||typeof node==='boolean')return '';
 if(Array.isArray(node))return node.map(text).join(' ');
 return isValidElement(node)?text(node.props.children):String(node);
}
function amount(value){
 if(value==null||typeof value==='boolean')return null;
 if(typeof value==='number')return Number.isFinite(value)?value:null;
 const valueText=String(value).trim().split(' · ')[0].replace(/^INR\s*/i,'');
 const parenthesized=valueText.match(/^\((.*)\)$/),parsed=numeric(parenthesized?parenthesized[1]:valueText);
 return parsed==null?null:parenthesized?-Math.abs(parsed):parsed;
}
// Read the displayed primary value without interpreting freshness notes as P&L.
export function pnlAmount(node){
 if(isValidElement(node)){
  const props=node.props;
  if(props['data-sort-value']!==undefined)return amount(props['data-sort-value']);
  if(props.summary&&Object.hasOwn(props.summary,'amount'))return amount(props.summary.amount);
  if(Object.hasOwn(props,'value'))return amount(props.value);
  return pnlAmount(props.children);
 }
 if(Array.isArray(node)){
  const combined=amount(text(node));if(combined!=null)return combined;
  const first=node.find(value=>value!=null&&typeof value!=='boolean'&&(isValidElement(value)||text(value).trim()!=='')&&!/^(?:₹|INR)$/i.test(text(value).trim()));
  return first===undefined?null:pnlAmount(first);
 }
 return amount(node);
}
export function emphasizePnlCells(cells,labels){
 let column=0;
 const fieldRow=(!labels.length||/^(?:field|metric|measure|item)$/i.test(labels[0]))&&isPnlColumn(text(cells[0]));
 return cells.map((cell,index)=>{
  if(!isValidElement(cell)||!['td','th'].includes(cell.type))return cell;
  const span=Math.max(1,Number(cell.props.colSpan)||1),headers=labels.slice(column,column+span);column+=span;
  if(!(fieldRow&&index>0)&&!(headers.length===span&&headers.every(isPnlColumn)))return cell;
  const value=pnlAmount(cell);
  return cloneElement(cell,{'data-pnl-tone':value==null?'unavailable':value<0?'negative':'positive'});
 });
}
