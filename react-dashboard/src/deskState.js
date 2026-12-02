export function screenState(snapshot,{error=false,rows=[]}={}){
 if(rows.length)return {state:error||['error','unavailable','preparing'].includes(snapshot?.status)||snapshot?.client_saved_at?'saved':'ready'};
 if(error)return {state:'unavailable',message:'Inputs are unavailable. This is not a zero-signal result. Detailed diagnostics are in Admin.'};
 if(!snapshot||snapshot.status==='preparing'||snapshot.preparation_pending)return {state:'loading',message:'Preparing saved strategy data. Existing records will appear when available.'};
 if(error||['error','unavailable','not_started'].includes(snapshot.status)||snapshot.health?.error)return {state:'unavailable',message:'Inputs are unavailable. This is not a zero-signal result. Detailed diagnostics are in Admin.'};
 if(snapshot.status==='partial'||snapshot.health?.data_errors?.length)return {state:'partial',message:'Some inputs are still preparing. No matching records are available in this view.'};
 return {state:'empty',message:'No records match this view and its filters.'};
}
export function entryState(snapshot){
 if(snapshot?.collection_paused||snapshot?.settings?.enabled===false||snapshot?.settings?.kill_switch)return 'Entries paused';
 const readiness=snapshot?.entry_readiness||snapshot?.entry_health?.status;
 if(['enabled','ready'].includes(readiness))return 'Entries enabled · checks apply';
 if(['blocked','verification_required'].includes(readiness))return 'Entry checks blocked';
 return 'Entry readiness not verified';
}
