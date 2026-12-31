import React, { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { Check, Circle, FolderPlus, ScanSearch, X } from 'lucide-react';
import { useStudio } from './bridge.js';
import { legacyConfig, sharedFile } from './Mission.jsx';
import './project-setup.css';

export function scanBlock(mission, dirty, busy) {
  if (busy || mission.busy) return 'Finish the current turn, review or save first.';
  if (!mission.doc || mission.error) return 'Reload the project config in Mission first.';
  if (dirty.progress || dirty.mission || dirty.notes) return 'Save or discard your Progress, Mission and Notes edits first.';
  return '';
}

export function ProjectOffer({ doc, project, blocked, onScan, onCreate }) {
  const [dismissed, dismiss] = useState(false);
  if (!project || !doc || dismissed || doc.source === sharedFile) return null;
  const legacy = legacyConfig(doc);
  return <section className="project-offer" aria-label="Set up project">
    <div><strong>{legacy ? 'Legacy tracker found' : 'Set up Mission and Progress'}</strong>
      <span>{blocked || (legacy ? 'Copy your original without changing it.' : 'Preview tasks and phases from this folder. The scan runs locally.')}</span></div>
    {!legacy && <button className="tb-btn active" onClick={onScan} disabled={!!blocked}><ScanSearch size={14} />Scan project</button>}
    <button className="tb-btn" onClick={onCreate} disabled={!!blocked} title="Save devtonic.config.json in this folder">
      {legacy ? 'Copy legacy config' : 'Create without scanning'}</button>
    <button className="icon-action" aria-label="Not now" title="Not now · Set up later in Mission" onClick={() => dismiss(true)}><X /></button>
  </section>;
}

export function projectNameError(name) {
  return !name.trim() || name !== name.trim() || /^[.]|[.]$|[\\/:*?"<>|\x00-\x1f]/.test(name)
    ? 'Enter one folder name, not a path. Don’t start or end it with a dot or space.' : '';
}

function NewProject({ close, busy, picking, setPicking }) {
  const { call } = useStudio();
  const [name, setName] = useState('');
  const [error, setError] = useState('');
  const issue = name && projectNameError(name);
  async function submit(event) {
    event.preventDefault();
    if (picking || busy || projectNameError(name)) return;
    setPicking(true);
    setError('');
    try {
      // Only the native folder picker can supply the parent. A successful
      // switch remounts the entire workspace; cancellation keeps the name.
      await call('project.create', { name });
    } catch (err) { setError(err.message); }
    finally { setPicking(false); }
  }
  return <form onSubmit={submit}>
    <header><FolderPlus size={19} /><h2 id="project-title">New project</h2></header>
    <div className="project-body">
      <label htmlFor="project-name">Project name</label>
      <input id="project-name" value={name} maxLength={100} readOnly={picking} autoComplete="off" spellCheck={false}
        placeholder="My project" aria-describedby="project-destination" onChange={e => { setName(e.target.value); setError(''); }} />
      <p id="project-destination">Choose where to create the folder next. Suite will add <code>{sharedFile}</code> and open the project.</p>
      {(issue || error) && <p role="alert">{issue || error}</p>}
    </div>
    <footer><button type="button" className="tb-btn" disabled={picking} onClick={close}>Cancel</button>
      <button type="submit" className="send-btn" disabled={busy || picking || !name || !!issue}>
        {picking ? 'Choosing location…' : 'Choose location…'}</button></footer>
  </form>;
}

export function ScanPreview({ preview }) {
  if (!preview.changed) return <p role="status">No new items found. Your project config is unchanged.</p>;
  const { phases, tasks, copied, notes, layers, features, folders } = preview;
  return <>
    <p>{preview.updating ? 'Only these additions will be saved. Existing entries and completion states stay as they are.'
      : 'Review the suggestions before creating devtonic.config.json. You can edit tasks and phases afterward.'}</p>
    {!!phases.length && <><h3>Mission phases</h3><div className="scan-phases">{phases.map((phase, i) =>
      <span data-status={phase.status} key={i}>{phase.name} · {phase.status}</span>)}</div></>}
    {!!tasks.length && <><h3>Progress · {tasks.length}</h3>
      {!!copied && <p>Includes {copied} from your Suite backlog. The original stays in place.</p>}
      <ul>{tasks.map((item, i) => <li key={i}>{item.done ? <Check aria-label="Completed" /> : <Circle aria-label="Open" />}{item.title}</li>)}</ul></>}
    {notes && <><h3>Notes</h3><p className="scan-notes">{notes}</p></>}
    {!!features.length && <><h3>Features</h3>{features.map((item, i) =>
      <p key={i}><strong>{item.name}</strong> · {item.status} {item.desc} {item.stack?.join(' · ')}</p>)}</>}
    {!!layers.length && <><h3>Architecture</h3>{layers.map((layer, i) => <div key={i}><strong>{layer.name}</strong>
      {layer.items.map((item, j) => <p key={j}>{item.name} · {item.detail}</p>)}</div>)}</>}
    {!!Object.keys(folders).length && <details><summary>Folder labels · {Object.keys(folders).length}</summary>
      {Object.entries(folders).map(([name, label]) => <p key={name}><strong>{name}</strong> · {label.clusterShort} {label.clusterInfo}</p>)}
    </details>}
  </>;
}

function ScanProject({ close, revision, saving, setSaving }) {
  const { call, state, mission, scanBlocked } = useStudio();
  const [preview, setPreview] = useState(null);
  const [error, setError] = useState('');
  useEffect(() => {
    let current = true;
    call('mission.scan', { revision }).then(data => { if (current) setPreview(data); },
      err => { if (current) setError(err.message); });
    return () => { current = false; };
  }, [call, revision]);
  async function save() {
    if (saving || !preview?.changed || error || scanBlocked) return;
    setSaving(true);
    const saved = await mission.run('applyScan', { preview: preview.preview });
    setSaving(false);
    if (saved) close();
    else setError('Could not save the preview. Check Mission and scan again.');
  }
  return <>
    <header><ScanSearch size={19} /><h2 id="project-title">Scan project · {state.project}</h2></header>
    <div className="project-body" tabIndex={0}>
      {!error && !preview && <p role="status">Scanning this folder locally…</p>}
      {preview && <ScanPreview preview={preview} />}
      {(error || (!saving && scanBlocked)) && <p role="alert">{mission.error || error || scanBlocked}</p>}
    </div>
    <footer><button className="tb-btn" disabled={saving} onClick={close}>{error || preview?.changed === false ? 'Close' : 'Cancel'}</button>
      {preview?.changed && !error && <button className="send-btn" disabled={saving || !!scanBlocked} onClick={save}>
        {saving ? 'Saving…' : preview.updating ? 'Save additions' : 'Create project config'}</button>}</footer>
  </>;
}

export default function ProjectDialog({ request, busy, close }) {
  const dialog = useRef(null);
  const [pending, setPending] = useState(false);
  useLayoutEffect(() => {
    const node = dialog.current;
    node.showModal();
    return () => node.close();
  }, []);
  return <dialog ref={dialog} className="project-dialog" aria-labelledby="project-title" data-mode={request.mode}
    onKeyDown={e => e.stopPropagation()} onCancel={e => {
      e.preventDefault();
      if (!pending) close();
    }}>
    {request.mode === 'new'
      ? <NewProject close={close} busy={busy} picking={pending} setPicking={setPending} />
      : <ScanProject close={close} revision={request.revision} saving={pending} setSaving={setPending} />}
  </dialog>;
}
