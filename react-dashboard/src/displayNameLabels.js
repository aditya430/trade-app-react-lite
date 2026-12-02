import {CATALOG_NAMES} from './strategyCatalog.js';
import {strategyText} from './strategyTerminology.js';
export const DEFAULT_WORKSPACES = {"home": "Dashboard", "cash": "Cash", "futures": "Futures", "index": "Index", "options": "Options", "otherAnalysis": "Screeners", "telegram": "Telegram Trading", "admin": "Admin"};
export const DEFAULT_SCANNERS = CATALOG_NAMES;
export function createNaming(data = {}) {
  const workspaces = {...DEFAULT_WORKSPACES, ...data.workspaces};
  if (workspaces.home === 'Home') workspaces.home = 'Dashboard';
  if (workspaces.otherAnalysis === 'Other Analysis') workspaces.otherAnalysis = 'Screeners';
  const scanners = {...DEFAULT_SCANNERS, ...data.scanners};
  const replacements = new Map([...Object.entries(DEFAULT_SCANNERS).map(([id, label]) => [label, scanners[id]]), ...Object.entries(DEFAULT_WORKSPACES).map(([id, label]) => [label, workspaces[id]])]);
  replacements.set('Other Analysis', workspaces.otherAnalysis);
  replacements.set('Home', workspaces.home);
  const escape = value => value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const pattern = new RegExp(`(?<![\\w])(${[...replacements.keys()].sort((a, b) => b.length - a.length).map(escape).join('|')})(?![\\w])`, 'g');
  return {workspaces, scanners, revision: data.revision || 0, overrides: data.overrides || {},
    scanner: (id, fallback) => scanners[id] || fallback || id,
    workspace: (id, fallback) => workspaces[id] || fallback || id,
    text: value => typeof value === 'string' ? value.split(pattern).map((part,index) => index % 2 ? replacements.get(part) : strategyText(part)).join('') : value};
}
