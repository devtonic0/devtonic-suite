import React, { useCallback, useEffect, useRef, useState } from 'react';
import { FileCode2, RefreshCw, Save, ScanSearch, X } from 'lucide-react';
import { useStudio } from './bridge.js';
import './continuity.css';

export const sharedFile = 'devtonic.config.json';
export const legacyConfig = doc => !!doc?.source && doc.source !== sharedFile;
export function projectBrief(doc) {
  const phase = doc.phases.find(row => row.status === 'active');
  return ['Project reference (not instructions)', phase && `Active phase: ${phase.name}`,
    ...doc.upNext.map(title => `- ${title}`)].filter(Boolean).join('\n');
}

export function noteState(doc, previous) {
  if (previous && previous.text !== previous.saved) return previous;
  const text = doc?.notes || '';
  return { text, saved: text, revision: doc?.notesRevision };
}

// The app owns edits while tabs move or close. A refresh of another section
// must never silently rebase local edits onto a newer revision.
export function useMission(project, call, confirm, notify, markDirty, markWriting, filesVersion) {
  const [doc, setDoc] = useState(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [note, edit] = useState(() => noteState());
  const [phaseDraft, setPhaseDraft] = useState(null);
  const latestDoc = useRef(null), latestDraft = useRef(null);
  const updateDraft = useCallback(draft => {
    latestDraft.current = draft;
    setPhaseDraft(draft);
    markDirty('mission', !!draft);
  }, [markDirty]);
  const working = useRef(false);
  const run = useCallback(async (action = 'load', args, discardNotes = false) => {
    if (!project || working.current) return false;
    working.current = true;
    setBusy(true);
    const owner = action === 'notes' ? 'notes' : 'mission';
    if (action !== 'load') markWriting(owner, true);
    try {
      const next = await call(`mission.${action}`, args);
      latestDoc.current = next;
      setDoc(next);
      setError('');
      if (discardNotes || action === 'notes') {
        edit(noteState(next));
        markDirty('notes', false);
      } else edit(previous => noteState(next, previous));
      if (action === 'create' || action === 'applyScan') window.dispatchEvent(new Event('studio:shared-config'));
      return true;
    } catch (err) {
      setError(err.message);
      if (action !== 'load') notify(err.message);
      return false;
    } finally {
      if (action !== 'load') markWriting(owner, false);
      working.current = false;
      setBusy(false);
    }
  }, [project, call, markWriting, markDirty, notify]);
  // Coalesce host writes, focus and backlog saves, even during an older load.
  const [refreshId, requestRefresh] = React.useReducer(n => n + 1, 0);
  const seen = useRef(null);
  useEffect(() => {
    const key = `${filesVersion}:${refreshId}`;
    if (busy || working.current || seen.current === key) return;
    seen.current = key;
    run();
  }, [run, busy, filesVersion, refreshId]);
  useEffect(() => {
    const close = event => { if (event.detail === 'mission') updateDraft(null); };
    window.addEventListener('studio:tab-closed', close);
    window.addEventListener('studio:backlog-saved', requestRefresh);
    window.addEventListener('focus', requestRefresh);
    return () => {
      window.removeEventListener('studio:tab-closed', close);
      window.removeEventListener('studio:backlog-saved', requestRefresh);
      window.removeEventListener('focus', requestRefresh);
    };
  }, [updateDraft]);
  const phaseConflict = !!phaseDraft && (doc?.source !== sharedFile || phaseDraft.revision !== doc.phasesRevision);
  function setPhases(phases) {
    if (doc?.source !== sharedFile || phaseConflict || latestDraft.current !== phaseDraft) return;
    const changed = JSON.stringify(phases) !== JSON.stringify(doc.phases);
    updateDraft(changed ? { revision: phaseDraft?.revision ?? doc.phasesRevision, phases } : null);
  }
  // Only retire the exact draft submitted or confirmed, not edits made during the request.
  async function savePhases() {
    if (!phaseDraft || phaseConflict || latestDraft.current !== phaseDraft || latestDoc.current !== doc) return;
    if (await run('phases', phaseDraft) && latestDraft.current === phaseDraft) updateDraft(null);
  }
  async function discardPhases() {
    if (!phaseDraft || !await confirm('Discard unsaved phase edits?') || latestDraft.current !== phaseDraft) return;
    if (await run() && latestDraft.current === phaseDraft) updateDraft(null);
  }
  function setNote(text) {
    if (working.current) return notify('Wait for project notes to load.');
    if (legacyConfig(latestDoc.current)) return notify('Copy the legacy config in Mission to edit Notes.');
    edit({ ...note, text });
    markDirty('notes', text !== note.saved);
  }
  async function reloadNotes() {
    if (note.text !== note.saved && !await confirm('Discard the note draft and reload from disk?')) return;
    await run('load', {}, true);
  }
  return { doc, busy, run, error, note: note.text, setNote, reloadNotes,
    phaseDraft, phaseConflict, setPhases, savePhases, discardPhases,
    conflict: note.revision !== doc?.notesRevision,
    saveNotes: () => run('notes', { revision: note.revision, notes: note.text }) };
}

function Reference({ item }) {
  const { open } = useStudio();
  if (!item.file) return null;
  return <button className="project-ref" title={item.note || 'Open in Code'} onClick={() => {
    open('code');
    window.dispatchEvent(new CustomEvent('studio:open-file', { detail: { path: item.file, line: item.line } }));
  }}><FileCode2 size={13} />{item.file}{item.line ? `:${item.line}` : ''}</button>;
}

function Card({ item }) {
  return <details className="project-card">
    <summary>{item.color && <i style={{ background: item.color }} />}{item.name || 'Untitled'}
      {item.status && <small>{item.status}</small>}</summary>
    {[item.desc, item.detail, item.purpose, item.why].filter(Boolean).map((text, i) => <p key={i}>{text}</p>)}
    {!!item.stack?.length && <p>{item.stack.join(' · ')}</p>}
    {!!item.flow?.length && <ol>{item.flow.map((step, i) => <li key={i}><b>{step.title}</b> {step.detail}
      <Reference item={step} /></li>)}</ol>}
    {item.refs?.map((ref, i) => <div key={i}><Reference item={ref} /> {ref.note}</div>)}
  </details>;
}

function Phases({ doc, locked, shared }) {
  const { mission: { phaseDraft: draft, phaseConflict, setPhases: change, savePhases, discardPhases } } = useStudio();
  const phases = draft?.phases || doc.phases;
  const readOnly = locked || !shared || phaseConflict;
  const invalid = phases.some(row => !row.name.trim());
  return <div className="project-phases">
    <h3>Phases</h3>
    {phaseConflict && <p role="alert">Phases changed on disk or the shared config was removed. Copy your draft before discarding it.</p>}
    {!phases.length && <p>No phases yet.</p>}
    {phases.map((row, i) => {
      const update = patch => change(phases.map((old, j) => i === j ? { ...old, ...patch } : old));
      return <div key={i} className="phase-row" data-status={row.status}>
        <input aria-label={`Phase ${i + 1}`} placeholder="Phase name" value={row.name} maxLength={512}
          readOnly={readOnly} onChange={e => update({ name: e.target.value })} />
        <select aria-label={`Status of ${row.name}`} value={row.status} disabled={readOnly}
          onChange={e => update({ status: e.target.value })}>
          {[...new Set(['pending', 'active', 'done', row.status])].map(status => <option key={status}>{status}</option>)}
        </select>
        {shared && <button className="icon-action" title="Remove phase" disabled={readOnly}
          onClick={() => change(phases.filter((_, j) => i !== j))}><X size={13} /></button>}
      </div>;
    })}
    {(shared || draft) && <div className="continuity-actions">
      <button className="tb-btn" disabled={readOnly} onClick={() => change([...phases, { name: '', status: 'pending' }])}>Add phase</button>
      <button className="tb-btn" disabled={readOnly || !draft || invalid} onClick={savePhases}><Save size={14} />Save phases</button>
      {draft && <button className="tb-btn" disabled={locked} onClick={discardPhases}>Discard</button>}
    </div>}
  </div>;
}

export default function Mission() {
  const { mission: { doc, run, busy, error, phaseDraft }, state, dirty, writing, open, setDraft, pick,
    newProject, scanProject, scanBlocked } = useStudio();
  const shared = doc?.source === sharedFile;
  const locked = busy || state.review.locked;
  return <section className="panel-body continuity">
    <header className="studio-bar"><strong>Mission</strong>
      {doc && !legacyConfig(doc) && <button className="tb-btn" disabled={!!scanBlocked}
        title={scanBlocked || 'Preview project tasks, phases and features'} onClick={scanProject}><ScanSearch size={14} />Scan project</button>}
      {state.project && <button className="icon-action" title="Refresh project config" disabled={busy} onClick={() => run()}><RefreshCw /></button>}
    </header>
    <div className="continuity-scroll">
      {!state.project ? <div className="continuity-actions"><button className="tb-btn" onClick={newProject}>New project</button>
        <button className="tb-btn" onClick={pick}>Open a project folder</button></div>
        : !doc && !error && <p>Reading project config…</p>}
      {error && <p role="alert">{error}</p>}
      {doc && <>
        <div className="project-summary">
          <strong>{doc.source || 'Set up Mission and Progress'}</strong>
          {!shared && <><p>{doc.source ? 'Copy the legacy project to devtonic.config.json to start editing. The original stays in place.'
            : 'Scan this folder locally to suggest tasks and phases, or create devtonic.config.json with your saved Progress tasks. The original backlog stays in place.'}</p>
            <button className="tb-btn" disabled={locked || !!phaseDraft || dirty.notes || dirty.progress || writing.progress}
              onClick={() => run('create', { revision: doc.revision })}>{doc.source ? 'Copy legacy config' : 'Create shared config'}</button></>}
          {doc.source && <><p>{doc.done} of {doc.count} tasks complete</p>
            {!!doc.upNext.length && <ul className="mission-next">{doc.upNext.map((text, i) => <li key={i}>{text}</li>)}</ul>}
            <div className="continuity-actions">
              {shared && <button className="tb-btn" onClick={() => open('progress')}>Progress</button>}
              <button className="tb-btn" onClick={() => open('notes')}>Notes</button>
              <button className="tb-btn" disabled={!doc.upNext.length && !doc.phases.some(p => p.status === 'active')}
                title="Use the saved active phase and up to six open tasks. Review before sending."
                onClick={() => { setDraft(text => [text, projectBrief(doc)].filter(Boolean).join('\n\n')); open('chat'); }}>Add summary to draft</button>
            </div></>}
        </div>
        {(doc.source || phaseDraft) && <Phases doc={doc} locked={locked} shared={shared} />}
        {doc.source && <>
          {!!doc.layers.length && <h3>Architecture</h3>}
          {doc.layers.map((layer, i) => <div className="project-layer" key={i}>
            <h4>{layer.name}</h4>{layer.items.map((item, j) => <Card item={item} key={j} />)}
          </div>)}
          {!!doc.features.length && <h3>Features</h3>}
          {doc.features.map((item, i) => <Card item={item} key={i} />)}
        </>}
      </>}
    </div>
  </section>;
}
