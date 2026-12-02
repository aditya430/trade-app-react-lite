import SmartTable from './SmartTable.jsx';
import React, {createContext, useContext, useEffect, useState} from 'react';
import {createNaming} from './displayNameLabels';
export {createNaming} from './displayNameLabels';
export const DisplayNamesContext = createContext(createNaming());
export const useDisplayNames = () => useContext(DisplayNamesContext);

export function DisplayNameSettings({apiFetch}) {
  const naming = useDisplayNames();
  const [history, setHistory] = useState([]), [message, setMessage] = useState(''), [busy, setBusy] = useState(false);
  const [revision, setRevision] = useState(null);
  const [workspaceId, setWorkspaceId] = useState('cash'), [scannerId, setScannerId] = useState('momentum15');
  const [workspaceDraft, setWorkspaceDraft] = useState(''), [scannerDraft, setScannerDraft] = useState('');
  useEffect(() => { setWorkspaceDraft(naming.workspace(workspaceId)); }, [workspaceId, naming.workspaces[workspaceId]]);
  useEffect(() => { setScannerDraft(naming.scanner(scannerId)); }, [scannerId, naming.scanners[scannerId]]);
  const reload = async () => {
    const response = await apiFetch('/admin/display-names');
    if (response.detail || response.status === 'error') throw Error(response.detail || response.message);
    naming.update?.(response); setRevision(response.revision); setHistory(response.history || []);
  };
  useEffect(() => { reload().catch(error => setMessage(error.message)); }, [apiFetch]);
  const save = async (kind, entity_id, name) => {
    setBusy(true); setMessage('');
    try {
      const response = await apiFetch('/admin/display-names', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({kind, entity_id, name, revision})});
      if (response.detail || response.status === 'error') throw Error(response.detail || response.message);
      naming.update?.(response); setRevision(response.revision);
      await reload(); setMessage('Display name saved across navigation, criteria and assistants.');
    } catch (error) { setMessage(error.message); }
    finally { setBusy(false); }
  };
  return <section className="panel displayNameSettings"><div className="panelHead"><div><p className="eyebrow">Display names</p><h3>Workspace and strategy names</h3><p className="muted">Choose the names users see. Saved trades stay linked to the same strategy.</p></div><button onClick={() => reload().catch(error => setMessage(error.message))} disabled={busy}>Reload names</button></div>
    <div className="displayNameGrid">
      <form onSubmit={event => { event.preventDefault(); save('workspaces', workspaceId, workspaceDraft); }}><label>Workspace<select value={workspaceId} onChange={event => setWorkspaceId(event.target.value)}>{Object.entries(naming.workspaces).map(([id, label]) => <option key={id} value={id}>{label}</option>)}</select></label><label>Display name<input required maxLength={80} value={workspaceDraft} onChange={event => setWorkspaceDraft(event.target.value)}/></label><div><button className="primary" disabled={busy || revision == null || !workspaceDraft.trim()}>Save workspace name</button><button type="button" disabled={busy || revision == null} onClick={() => save('workspaces', workspaceId, '')}>Reset to default</button></div></form>
      <form onSubmit={event => { event.preventDefault(); save('scanners', scannerId, scannerDraft); }}><label>Strategy<select value={scannerId} onChange={event => setScannerId(event.target.value)}>{Object.entries(naming.scanners).map(([id, label]) => <option key={id} value={id}>{label}</option>)}</select></label><label>Display name<input required maxLength={80} value={scannerDraft} onChange={event => setScannerDraft(event.target.value)}/></label><div><button className="primary" disabled={busy || revision == null || !scannerDraft.trim()}>Save strategy name</button><button type="button" disabled={busy || revision == null} onClick={() => save('scanners', scannerId, '')}>Reset to default</button></div></form>
    </div>{message && <p className="muted" role="status">{message}</p>}
    {!!history.length && <details className="displayNameHistory"><summary>Name change audit · {history.length} recent changes</summary><div className="tableWrap"><SmartTable tableId="displayNames:1"><thead><tr><th>Time (IST)</th><th>Changed by</th><th>Previous name</th><th>New name</th><th/></tr></thead><tbody>{history.map(item => <tr key={item.id}><td>{new Date(item.changed_at).toLocaleString('en-IN', {timeZone: 'Asia/Kolkata'})}</td><td>{item.actor}</td><td>{item.old_name}</td><td>{item.new_name}</td><td><button disabled={busy || naming[item.kind]?.[item.entity_id] !== item.new_name} onClick={() => save(item.kind, item.entity_id, item.old_name)}>Revert</button></td></tr>)}</tbody></SmartTable></div></details>}
  </section>;
}
