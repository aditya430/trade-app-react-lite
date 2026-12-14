const WINDOW_MS=48*60*60*1000;
export function notificationExpiry(event){
 const explicit=Date.parse(event.expires_at);
 if(Number.isFinite(explicit))return explicit;
 const detected=Date.parse(event.detected_at||event.observed_at);
 return Number.isFinite(detected)?detected+WINDOW_MS:NaN;
}
export const activeNotifications=(events,now=Date.now())=>(events||[]).filter(event=>{
 const expires=notificationExpiry(event),detected=Date.parse(event.detected_at||event.observed_at);
 return Number.isFinite(expires)&&expires>now&&(!Number.isFinite(detected)||detected<=now);
});
export function mergeNotifications(previous,rows,now=Date.now()){
 return activeNotifications([...new Map([...previous,...rows].map(event=>[event.id,event])).values()],now)
  .sort((a,b)=>String(b.detected_at).localeCompare(String(a.detected_at))||a.id.localeCompare(b.id));
}
export const notificationNow=(anchor,elapsed=performance.now(),fallback=Date.now())=>anchor?anchor.time+Math.max(0,elapsed-anchor.observed):fallback;
export function serverClock(serverTime,previous,elapsed=performance.now()){
 const time=Date.parse(serverTime);
 return Number.isFinite(time)?{time:previous?Math.max(time,notificationNow(previous,elapsed)):time,observed:elapsed}:previous;
}
export const notificationCountsCurrent=(meta,now)=>!meta.next_expiry_at||Date.parse(meta.next_expiry_at)>now;
