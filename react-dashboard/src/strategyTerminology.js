export const strategyText=value=>typeof value==='string'?value.replace(/\bScanners\b/g,'Strategies').replace(/\bScanner\b/g,'Strategy').replace(/\bscanners\b/g,'strategies').replace(/\bscanner\b/g,'strategy'):value;

// Translate presentation fields from older API/state versions. Permission IDs,
// routes, model keys and saved trade identities retain their original values.
const COPY_FIELDS=new Set(['message','reason','detail','description','label','title','summary','note','rules','rule','answer','explanation','eligibility_reason','gate_reason','status_reason','unavailable_reason']);
export function strategyPresentation(value,key=''){
  if(typeof value==='string')return COPY_FIELDS.has(key)?strategyText(value):value;
  if(Array.isArray(value)){
    let result=value;
    value.forEach((item,index)=>{const next=strategyPresentation(item,key);if(next!==item){if(result===value)result=[...value];result[index]=next;}});
    return result;
  }
  if(value && typeof value==='object'){
    let result=value;
    for(const[name,item]of Object.entries(value)){const next=strategyPresentation(item,name);if(next!==item){if(result===value)result={...value};result[name]=next;}}
    return result;
  }
  return value;
}
