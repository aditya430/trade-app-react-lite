import React from 'react';

let reporter = null;
const recent = new Map();
export function setErrorReporter(value) { reporter = value; }
export function reportError(source, failure) {
  const detail = String(failure?.message || failure || 'Unavailable').slice(0, 1000);
  const key = `${source}:${detail}`;
  const now = Date.now();
  if (now - (recent.get(key) || 0) < 30000) return;
  if (recent.size >= 100) recent.delete(recent.keys().next().value);
  recent.set(key, now);
  try { Promise.resolve(reporter?.({source, kind: failure?.name || 'Error', detail})).catch(() => {}); } catch {}
}

// After a rebuild, an open tab asks for old chunk names that no longer exist.
// Reload once to pick up the new build; the guard prevents a reload loop.
const STALE_CHUNK=/dynamically imported module|Importing a module script failed|error loading dynamically imported module/i;
export function reloadForStaleBuild(error){
  if(!STALE_CHUNK.test(String(error?.message||error||'')))return false;
  try{const last=Number(sessionStorage.getItem('staleBuildReload')||0);if(Date.now()-last<60000)return false;sessionStorage.setItem('staleBuildReload',String(Date.now()));}catch{return false;}
  window.location.reload();return true;
}
if(typeof window!=='undefined')window.addEventListener('vite:preloadError',event=>{if(reloadForStaleBuild(event.payload||'dynamically imported module'))event.preventDefault();});

export default class OperationsBoundary extends React.Component {
  state = {failed: false, attempt: 0};
  static getDerivedStateFromError() { return {failed: true}; }
  componentDidCatch(error) { if (reloadForStaleBuild(error)) return; reportError(this.props.source || 'workspace', error); }
  retry = () => {
    this.setState(state => ({failed: false, attempt: state.attempt + 1}));
    this.props.onRetry?.();
  };
  render() {
    if (this.state.failed) return <div className="emptyState" role="status">{this.props.label || 'This section'} unavailable. <button onClick={this.retry}>Retry</button></div>;
    return <React.Fragment key={this.state.attempt}>{this.props.children}</React.Fragment>;
  }
}

export function FreshnessIndicator({data}) {
  if (!data) return null;
  const state = data.state || 'saved';
  const label = {current:'Current', saved:'Saved', unavailable:'Unavailable', paused:'Paused'}[state] || 'Saved';
  return <span className={`pnlChip ${state==='current'?'pos':''}`} role="status" title="Source freshness; detailed diagnostics are available in Admin">{label}</span>;
}
