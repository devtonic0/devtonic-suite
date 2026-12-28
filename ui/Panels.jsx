import React, { useEffect, useState } from 'react';
import { ChevronRight, FileText, Folder, FolderOpen, MessageSquare, RefreshCw, Trash2 } from 'lucide-react';
import { useStudio } from './bridge.js';
import Markdown from './Markdown.jsx';

export function Notes() {
  const { note, setNote, setDraft, draft, open, confirm } = useStudio();
  const [preview, setPreview] = useState(false);
  return <section className="panel-body studio-notes">
    <header className="studio-bar">
      <button className="tb-btn" onClick={() => setPreview(v => !v)}>{preview ? 'Edit' : 'Preview'}</button>
      <button className="tb-btn" disabled={!note.trim()} onClick={() => {
        setDraft([draft, note].filter(Boolean).join('\n\n')); open('chat');
      }}><MessageSquare size={14} />Add to draft</button>
      <button title="Clear notes" className="icon-action" disabled={!note} onClick={async () => {
        if (await confirm('Clear these notes?')) setNote('');
      }}><Trash2 /></button>
    </header>
    {preview ? <Markdown text={note} className="bubble note-preview" /> :
      <textarea aria-label="Project scratchpad" value={note} placeholder="Write a note in Markdown…"
        onChange={e => setNote(e.target.value)} />}
    <small>Local scratchpad · kept until you switch projects or close Suite</small>
  </section>;
}

export function MapPanel() {
  const { call, state, open, pick } = useStudio();
  const [path, setPath] = useState('');
  const [revision, refresh] = useState(0);
  const [listing, setListing] = useState(null);
  useEffect(() => {
    if (!state.project) return;
    let ignore = false;
    setListing(null);
    call('files.list', { path }).then(result => { if (!ignore) setListing(result); },
      error => { if (!ignore) setListing({ error: error.message }); });
    return () => { ignore = true; };
  }, [path, revision, call, state.project]);
  if (!state.project) return <div className="panel-body"><div className="editor-start">
    <FolderOpen /><h2>Project map</h2><p>Open a folder to explore its files.</p>
    <button className="tb-btn" onClick={pick}>Open folder</button>
  </div></div>;
  const parts = path ? path.split('/') : [];
  return <section className="panel-body studio-map">
    <header className="studio-bar">
      {[state.project, ...parts].map((name, i) => <React.Fragment key={i}>
        {i > 0 && <ChevronRight size={13} />}<button className="icon-action"
          onClick={() => setPath(parts.slice(0, i).join('/'))}>{name}</button>
      </React.Fragment>)}
      <button title="Refresh folder" className="icon-action" onClick={() => refresh(v => v + 1)}><RefreshCw /></button>
    </header>
    <div className="map-entries">
      {!listing ? 'Loading…' : listing.error || (listing.entries.length === 0 && 'No visible files in this folder.')}
      {listing?.entries?.map(item => <button className="tb-btn" title={item.name} key={item.path} onClick={() => {
        if (item.folder) setPath(item.path);
        else {
          open('code');
          requestAnimationFrame(() => window.dispatchEvent(new CustomEvent('studio:open-file', { detail: { path: item.path } })));
        }
      }}>{item.folder ? <Folder /> : <FileText />}<span>{item.name}</span></button>)}
      {listing?.limited && <small>Showing a limited listing.</small>}
    </div>
  </section>;
}

const shortcuts = [
  ['Ctrl K', 'Find a panel or action'], ['Ctrl B', 'Collapse or expand sidebar'], ['Ctrl T', 'New chat'],
  ['Ctrl P', 'Quick open'], ['Ctrl Shift F', 'Search project'], ['Ctrl S', 'Save file'], ['Ctrl F', 'Find in file'],
  ['Ctrl G', 'Go to line in the editor'], ['Ctrl Shift O', 'Recent files'], ['Alt Z', 'Toggle word wrap'],
  ['F1', 'Help'], ['F2', 'Code'], ['F4', 'Usage'], ['F5', 'Progress'], ['F6', 'Review'], ['F7', 'Agents'],
];
export function Help() {
  const { state, open } = useStudio();
  return <div className="panel-body"><div className="studio-help">
    <h2>Workspace</h2>
    <p>Drag a sidebar item or tab to split a pane. Drag the dotted handle to move an entire pane. Use the arrows in the corner to maximize or restore it.</p>
    <p>Choose a project to start a chat. Chat sends your messages, not your folder. Use Review to preview exactly which files and prompt will be sent.</p>
    <h3>Profiles and models</h3>
    <p><button onClick={() => window.dispatchEvent(new Event('studio:setup'))}>Set up a connection</button> with ChatGPT / Codex, an API key or a local model. You can edit files without an account.</p>
    <p>Use <button onClick={() => open('settings')}>Settings</button> to change models or open another profile. Each profile has its own sign-ins, defaults and usage under ~/.devtonic. Profiles open in separate windows.</p>
    <h3>Keyboard shortcuts</h3>
    <p>On Mac, use ⌘ instead of Ctrl.</p>
    <dl>{shortcuts.map(([keys, label]) => <div key={keys}><dt>{label}</dt><dd><kbd>{keys}</kbd></dd></div>)}</dl>
    {state.agent && <small title={state.agent}>Embedded Devtonic Agent · {state.agent.slice(0, 12)}</small>}
  </div></div>;
}
