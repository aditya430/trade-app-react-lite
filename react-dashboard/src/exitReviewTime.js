// Preserve the recorded instant when only the premium changes, including
// sub-millisecond precision. Browser datetime-local values have no timezone.
export function istInput(value){
 if(!value)return '';
 const text=String(value),zoned=/(?:Z|[+-]\d{2}:?\d{2})$/i.test(text)?text:text+'+05:30';
 const stamp=Date.parse(zoned);
 return Number.isFinite(stamp)?new Date(stamp+19800000).toISOString().slice(0,23):'';
}

export function exitTimeForSave(input,recorded){
 if(!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d{1,3})?)?$/.test(input))throw Error('Enter a valid exit date and time in IST');
 return input===istInput(recorded)?recorded:input+'+05:30';
}
