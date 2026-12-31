import React, { useCallback, useEffect, useState } from 'react';
import { AppWindow, FolderOpen, FolderPlus, Folders, History, RefreshCw, ScanSearch, X } from 'lucide-react';
import { useStudio } from './bridge.js';
import './workspaces.css';

export default function Workspaces() {
  const { state, call, act, pick, newProject, scanProject, scanBlocked, visible, writing } = useStudio();
  const { project, workspace, chat, review } = state;
  const [recent, setRecent] = useState(null);
  const [error, setError] = useState('');
  const [opening, setOpening] = useState(false);
  const selected = visible.includes('workspaces');
  const locked = chat.busy || chat.pending.length > 0 || review.locked || Object.values(writing).some(Boolean);
  const refresh = useCallback(async () => {
    setError('');
    try { setRecent(await call('workspace.recent')); }
    catch (e) { setError(e.message); }
  }, [call]);
  useEffect(() => { if (selected) refresh(); }, [selected, refresh]);
  async function newWindow() {
    setOpening(true);
    try { if (await act('workspace.new')) await refresh(); } finally { setOpening(false); }
  }
  async function forget(id) {
    if (await act('workspace.forget', { id })) refresh();
  }
  return <section className="panel-body studio-workspaces">
    <header className="studio-bar"><strong>Workspaces</strong>
      <button className="icon-action" aria-label="Refresh workspaces" onClick={refresh}><RefreshCw /></button>
    </header>
    <div className="ws-scroll">
      <div className="ws-current">
        <div><span>{state.setup.profile} · {workspace.slot ? `Window ${workspace.slot}` : 'Temporary'}</span>
          <h2>{project || 'Choose a project'}</h2></div>
        <p>{workspace.slot ? 'Your layout, open file, recent chats and drafts are saved locally. File edits still need Save.' : 'When opening a folder, choose Remember to resume it here next time.'}</p>
        <div className="ws-actions">
          <button className="tb-btn" disabled={locked} onClick={newProject}><FolderPlus size={14} />New project</button>
          <button className="tb-btn" disabled={locked} onClick={pick}><FolderOpen size={14} />Open folder</button>
          {project && <button className="tb-btn" disabled={!!scanBlocked} title={scanBlocked} onClick={scanProject}><ScanSearch size={14} />Scan project</button>}
          <button className="tb-btn" onClick={() => act('tabs.new')}><Folders size={14} />New project tab</button>
          <button className="tb-btn" disabled={opening} onClick={newWindow}><AppWindow size={14} />{opening ? 'Opening…' : 'New window'}</button>
          {project && <button className="tb-btn" disabled={locked} onClick={() => act('workspace.close')}>Close folder</button>}
        </div>
      </div>
      <p>Open a new tab or window to keep this project running. Each has its own chats, drafts and editor. Opening the same folder shares the files on disk.</p>
      {locked && <p role="status">Finish the current turn, queue, review or save before switching folders.</p>}
      {(workspace.warning || error) && <p role="alert">{workspace.warning || error}</p>}
      <h3><History size={15}/>Recent workspaces</h3>
      {!recent && !error && <p>Loading…</p>}
      {recent?.length === 0 && <p>No saved workspaces for this profile.</p>}
      {recent?.map(item => <div key={item.id} className="ws-entry">
        <div className="ws-choices">
          <button className="ws-open" disabled={locked} onClick={() => act('workspace.open', { id: item.id })}>
            <strong>{item.name}</strong><span title={item.path}>{item.path}</span>
          </button>
          {item.slots.length > 1 && <div className="ws-actions">
            {item.slots.map(slot => <button key={slot} disabled={locked} className="tb-btn"
              onClick={() => act('workspace.open', { id: item.id, slot })}>Window {slot}</button>)}
          </div>}
        </div>
        <button className="icon-action" aria-label={`Forget ${item.name}`} title="Forget saved workspace (close it in all windows first)"
          onClick={() => forget(item.id)}><X/></button>
      </div>)}
      <p>Close a folder in all tabs and windows before forgetting it. Forget removes saved workspace data, not your project files.</p>
    </div>
  </section>;
}
