// A cheap local gate prevents overnight status polling. The server remains
// authoritative about exchange holidays and special sessions on opening.
const clock = new Intl.DateTimeFormat('en-GB', {
  timeZone: 'Asia/Kolkata', year: 'numeric', month: '2-digit', day: '2-digit',
  weekday: 'short', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
});
function sessionTime(now) {
  const p = Object.fromEntries(clock.formatToParts(now).map(x => [x.type, x.value]));
  return {day: `${p.year}-${p.month}-${p.day}`, weekday: p.weekday,
    minute: Number(p.hour) * 60 + Number(p.minute)};
}
export function marketProbeNeeded(previous, now = Date.now()) {
  if (!previous) return true;
  // Probe once more when an open session ends so all visible views stop too.
  // This also respects an exchange-announced special session.
  if (previous.open) return true;
  const time = sessionTime(now);
  if (['Sat', 'Sun'].includes(time.weekday) || time.minute < 555 || time.minute > 930) return false;
  const prior = sessionTime(previous.at);
  return prior.day !== time.day || prior.minute < 555;
}
