import React, { useCallback, useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import { BookOpenText, ChevronDown, Copy, Folder, FolderOpen, Pencil, Plus, RefreshCw, Search, SquareTerminal, StickyNote, Trash2 } from 'lucide-react';
import { useStudio } from './bridge.js';
import './learning.css';

const types = {
  skill: { label: 'Skill', icon: BookOpenText, limit: 16000, hint: 'Plain Markdown body. Include when to use this skill, steps and checks.' },
  memory: { label: 'Memory', icon: StickyNote, limit: 1000, hint: 'A lasting preference or convention, not a task log.' },
  tool: { label: 'Tool', icon: SquareTerminal, limit: 4096, hint: 'An exact terminal command can call a script kept in this project. The agent uses normal project permissions. Saving never runs it.' },
};
const scopes = { project: 'Project', global: 'Global' };
const origins = { user: 'You', agent: 'Agent', review: 'Auto review' };
const options = [
  ['enabled', 'Enable learning', 'Project Chat and desktop-launched workers can learn here. Enabled project entries go to the models you select for this folder.'],
  ['globalEnabled', 'Share global entries', 'Also share enabled global entries across opted-in projects in this profile.'],
  ['autoReview', 'Automatic review', 'When learning is on, saving lessons from complex work may use one extra billed model call.'],
];
const blank = { kind: 'skill', scope: 'project', name: '', description: '', content: '', enabled: true };
const keyOf = ({ scope, kind, name }) => `${scope}:${kind}:${name}`;
const fields = ({ scope, kind, name, description, content, enabled }) => ({ scope, kind, name, description, content, enabled });
const matches = (row, values) => !!row && Object.keys(values).every(key => row[key] === values[key]);
const complete = data => typeof data?.revision === 'string' && Array.isArray(data.entries)
  && options.every(([key]) => typeof data[key] === 'boolean');
const count = text => Array.from(text).length;
const hidden = /[\x00-\x08\x0b-\x1f\x7f-\x9f\ud800-\udfff\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069]/u;

function validate({ name, description, content, kind }, duplicate) {
  if (!/^[a-z0-9][a-z0-9_-]{0,63}$/.test(name)) return 'Use 1–64 lowercase letters, digits, - or _. Start with a letter or digit.';
  if (duplicate) return 'This name already exists for this kind and scope.';
  if (!description.trim() || /[\n\t]/.test(description) || hidden.test(description) || count(description) > 160)
    return 'Enter a single-line description of up to 160 characters.';
  if (!content.trim() || hidden.test(content) || count(content) > types[kind].limit)
    return `Enter plain text of up to ${types[kind].limit} characters. Line breaks and tabs are allowed.`;
  return '';
}

function LearningOption({ label, hint, checked, disabled, toggle }) {
  const id = useId();
  return <div className="learn-option">
    <div><strong>{label}</strong><p id={id}>{hint}</p></div>
    <button type="button" role="switch" aria-checked={checked} aria-label={label} aria-describedby={id}
      disabled={disabled} onClick={toggle}><span/>{checked ? 'On' : 'Off'}</button>
  </div>;
}

function Entry({ row, expanded, toggle, taken, edit, write, locked }) {
  const id = useId();
  const { kind, name, scope, enabled, description, content, origin, updated } = row;
  const { icon: Icon, label, hint } = types[kind];
  const other = scope === 'project' ? 'global' : 'project';
  const time = new Date(updated * 1000);
  const action = enabled ? 'Disable' : 'Enable';
  const global = scope === 'global';
  const warning = 'Global changes affect all opted-in projects in this profile.';
  return <article className="learn-item">
    <button className="learn-summary" aria-expanded={expanded} aria-label={`${scopes[scope]} ${kind} ${name}`}
      aria-describedby={`${id}-description ${id}-meta ${id}-status`} onClick={toggle}>
      <Icon size={16} aria-hidden />
      <span><strong>{name}</strong><span id={`${id}-description`} className="learn-desc">{description}</span>
        <span id={`${id}-meta`} className="learn-meta">{label} · {scopes[scope]} · {origins[origin]} · <time title={time.toLocaleString()}>Updated {time.toLocaleDateString()}</time></span>
      </span>
      <span id={`${id}-status`} className="learn-enabled" data-enabled={enabled}>{enabled ? 'Enabled' : 'Disabled'}</span>
      <ChevronDown size={14} aria-hidden />
    </button>
    {expanded && <div className="learn-detail">
      <pre tabIndex={0}>{content}</pre>
      {kind === 'tool' && <p>{hint}</p>}
      {global && <p>{warning}</p>}
      <div className="learn-actions">
        <button className="tb-btn" aria-label="Edit" disabled={locked} onClick={edit}><Pencil size={13} />Edit</button>
        <button className="tb-btn" aria-label={action} disabled={locked}
          onClick={() => write('save', { ...fields(row), enabled: !enabled })}>{action}</button>
        <button className="tb-btn" aria-label={`Copy to ${other}`} disabled={locked || taken}
          onClick={() => !taken && write('save', { ...fields(row), scope: other },
            !global && `Copy ${kind} “${name}” to global? ${warning}`)}><Copy size={13} />Copy to {other}</button>
        <button className="tb-btn learn-delete" aria-label="Delete" disabled={locked}
          onClick={() => write('remove', { kind, scope, name }, `Delete ${scope} ${kind} “${name}”? ${global ? warning : 'This cannot be undone.'}`)}>
          <Trash2 size={13} />Delete</button>
      </div>
      {taken && <p>A {kind} with this name already exists in {other}. Copy won’t overwrite it.</p>}
    </div>}
  </article>;
}

function EntryEditor({ draft, update, snapshot, saving, locked, cancel, write, dirty }) {
  const { base, values, editing, revision } = draft;
  const { kind, scope, name, description, content, enabled } = values;
  const { hint, limit } = types[kind];
  const existing = snapshot.entries.find(row => keyOf(row) === keyOf(values));
  const conflict = revision !== snapshot.revision;
  const changed = editing && !matches(existing, base);
  const error = validate(values, !editing && existing);
  const disabled = locked || conflict || !!error || !dirty;
  const edit = patch => update({ ...draft, values: { ...values, ...patch } });
  function save(event) {
    event.preventDefault();
    if (!disabled) write('save', fields(values));
  }
  return <form className="learn-editor" aria-label="Entry editor" autoComplete="off" onSubmit={save}>
    {conflict && <div className="learn-conflict" role="alert">
      <p>The library changed. Your draft is intact. {changed && 'This entry changed or was removed. Use a new name to avoid overwriting it.'}</p>
      <button className="tb-btn" type="button" disabled={saving} onClick={() => update({ ...draft, revision: snapshot.revision,
        ...(changed && { editing: false, base: blank }) })}>{changed ? 'Keep as new entry' : 'Continue editing'}</button>
    </div>}
    <div className="learn-pair">
      <label>Kind<select aria-label="Kind" value={kind} disabled={editing || saving} onChange={e => edit({ kind: e.target.value })}>
        {Object.entries(types).map(([key, type]) => <option key={key} value={key}>{type.label}</option>)}
      </select></label>
      <label>Scope<select aria-label="Scope" value={scope} disabled={editing || saving} onChange={e => edit({ scope: e.target.value })}>
        {Object.entries(scopes).map(([key, text]) => <option key={key} value={key}>{text}</option>)}
      </select></label>
    </div>
    {scope === 'global' && <p>Global changes affect all opted-in projects in this profile.</p>}
    <label>Name<input aria-label="Name" value={name} readOnly={editing || saving} autoFocus={!editing} required spellCheck={false}
      placeholder="e.g. release-check" onChange={e => edit({ name: e.target.value })} /></label>
    <label><span>Description<small>{count(description)} / 160</small></span>
      <input aria-label="Description" value={description} readOnly={saving} autoFocus={editing} required
        placeholder="What is this for?" onChange={e => edit({ description: e.target.value })} /></label>
    <label><span>Content<small>{count(content)} / {limit}</small></span>
      <textarea aria-label="Content" aria-describedby="learn-content-hint" rows={kind === 'skill' ? 10 : 5} value={content}
        readOnly={saving} spellCheck={false} required onChange={e => edit({ content: e.target.value })} />
      <small id="learn-content-hint">{hint}</small>
    </label>
    <label className="learn-check"><input type="checkbox" checked={enabled} disabled={saving}
      onChange={e => edit({ enabled: e.target.checked })} />Enabled for learning</label>
    {error && <p role="status" className="learn-validation">{error}</p>}
    <div className="learn-actions">
      <button className="tb-btn" aria-label="Cancel" type="button" disabled={saving} onClick={cancel}>Cancel</button>
      <button className="tb-btn active" aria-label="Save entry" type="submit" disabled={disabled}>{saving ? 'Saving…' : 'Save entry'}</button>
    </div>
  </form>;
}

// Avoid refiltering a whole library for every keystroke in Chat.
const Library = React.memo(function Library({ project, active, activity, call, markDirty, markWriting, confirm, reviewing, writing }) {
  const [snapshot, setSnapshot] = useState(null);
  const [draft, setDraft] = useState(null);
  const [expanded, expand] = useState('');
  const [query, search] = useState('');
  const [kind, setKind] = useState('');
  const [scope, setScope] = useState('');
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [saving, setSaving] = useState(false);
  const [reading, setReading] = useState(false);
  const ticket = useRef(0);
  const inFlight = useRef(false);
  const refreshPending = useRef(false);
  const current = useRef(null);
  const dirty = !!draft && !matches(draft.values, draft.base);
  const reason = reviewing ? 'Finish or cancel the file review before saving.'
    : !saving && writing ? 'Wait for the current save to finish.' : '';
  const locked = !active || saving || !!reason;
  useEffect(() => {
    if (!notice) return;
    const timeout = setTimeout(() => setNotice(''), 4000);
    return () => clearTimeout(timeout);
  }, [notice]);
  useLayoutEffect(() => { markDirty('learning', dirty); }, [dirty, markDirty]);
  useLayoutEffect(() => {
    current.current = { active, snapshot, draft, locked };
    return () => { current.current = null; };
  });
  function valid() {
    const now = current.current;
    return now?.active && now.snapshot === snapshot && now.draft === draft && !inFlight.current;
  }
  function resetFilters() { search(''); setKind(''); setScope(''); }
  useLayoutEffect(() => {
    // rc-dock can keep a detached portal alive after removal. Hiding or
    // moving the tab, unlike closing it, must preserve the draft.
    function retire() {
      ticket.current++;
      refreshPending.current = false;
      if (inFlight.current) markWriting('learning', false);
      inFlight.current = false;
    }
    function close(event) {
      if (event.detail !== 'learning') return;
      current.current = null;
      retire();
      setSnapshot(null); setDraft(null); setError(''); setNotice(''); setSaving(false); setReading(false);
      expand(''); resetFilters();
    }
    window.addEventListener('studio:tab-closed', close);
    return () => { window.removeEventListener('studio:tab-closed', close); retire(); };
  }, [markWriting]);

  // Only the latest visible read can populate this panel. A write supersedes
  // reads, and no read ever advances a draft's original combined revision.
  const refresh = useCallback(async (keepError = false) => {
    if (!current.current?.active) return;
    if (inFlight.current) { refreshPending.current = true; return; }
    const id = ++ticket.current;
    setReading(true);
    try {
      const next = await call('library.read', {});
      if (ticket.current !== id || !current.current?.active) return;
      if (!complete(next)) throw Error('Could not verify the library. Refresh to try again.');
      setSnapshot(next);
      if (!keepError) setError('');
    } catch (e) { if (ticket.current === id && current.current?.active) setError(e.message); }
    finally { if (ticket.current === id) setReading(false); }
  }, [call]);
  useEffect(() => {
    if (active) refresh();
  }, [active, refresh, activity]);

  async function write(action, args, question) {
    if (!valid() || locked || current.current.locked) return;
    if (question && (!await confirm(question) || !valid() || current.current.locked)) return;
    const id = ++ticket.current;
    inFlight.current = true;
    setSaving(true); setReading(false); setError(''); setNotice(''); markWriting('learning', true);
    try {
      const next = await call(`library.${action}`, { revision: snapshot.revision, ...args });
      if (ticket.current !== id) return;
      const saved = action === 'configure' ? next : next?.entries?.find(row => keyOf(row) === keyOf(args));
      if (!complete(next) || (action === 'remove' ? saved : !matches(saved, args)))
        throw Error('Could not verify the change. Refresh the library before trying again.');
      setSnapshot(next);
      if (draft) {
        setDraft(null); resetFilters(); setNotice(`Saved “${args.name}”.`);
      } else if (action === 'remove') setNotice(`Deleted “${args.name}”.`);
      else if (action === 'save' && !keys.has(keyOf(args))) {
        setScope(''); setNotice(`Copied “${args.name}” to ${args.scope}.`);
      }
      if (action !== 'configure') expand(action === 'remove' ? '' : keyOf(args));
    } catch (e) { if (ticket.current === id) setError(e.message); }
    finally {
      if (ticket.current === id) {
        inFlight.current = false;
        setSaving(false); markWriting('learning', false);
        if (refreshPending.current) { refreshPending.current = false; refresh(true); }
      }
    }
  }
  function start(row) {
    if (!valid() || draft) return;
    const base = row ? fields(row) : { ...blank, kind: kind || 'skill', scope: scope || 'project' };
    setDraft({ base, values: base, editing: !!row, revision: snapshot.revision });
    setError(''); setNotice('');
  }
  async function cancel() {
    if (!valid() || (dirty && !await confirm('Discard unsaved entry changes?')) || !valid()) return;
    setDraft(null); setError('');
  }
  function configure(key) {
    const { enabled, globalEnabled, autoReview } = snapshot;
    write('configure', { enabled, globalEnabled, autoReview, [key]: !snapshot[key] });
  }
  const term = query.trim().toLowerCase();
  const entries = snapshot?.entries.filter(row => (!kind || kind === row.kind) && (!scope || scope === row.scope)
    && (!term || [row.name, row.description, row.content].some(value => value.toLowerCase().includes(term))));
  const keys = new Set(snapshot?.entries.map(keyOf));
  return <section className="panel-body suite-learning" aria-label="Skills & Tools">
    <header className="studio-bar">
      <Folder size={15} aria-hidden /><strong title={project}>{draft ? draft.editing ? 'Edit entry' : 'New entry' : project}</strong>
      <button className="icon-action" title="Refresh library" aria-label="Refresh library" disabled={reading || saving} onClick={() => refresh()}><RefreshCw /></button>
      {!draft && snapshot && <button className="tb-btn active" aria-label="New entry" disabled={saving} onClick={() => start()}><Plus size={14} />New entry</button>}
    </header>
    {(error || reason || notice) && <p className="learn-feedback" role={error ? 'alert' : 'status'}
      data-saved={!!notice && !error && !reason}>{error || reason || notice}</p>}
    <div className="learn-scroll" key={draft ? 'editor' : 'list'}>
      {!snapshot ? !error && <p role="status">Loading library…</p> : draft ?
        <EntryEditor {...{ draft, snapshot, saving, locked, cancel, write, dirty }} update={next => { if (valid()) setDraft(next); }} /> : <>
        <section className="learn-settings" aria-label="Learning for this project">
          {options.map(([key, label, hint]) => <LearningOption key={key} label={label} hint={hint} checked={snapshot[key]}
            disabled={locked} toggle={() => configure(key)} />)}
        </section>
        <div className="learn-toolbar">
          <div role="group" aria-label="Filter by kind">{Object.entries({ '': 'All', skill: 'Skills', memory: 'Memory', tool: 'Tools' }).map(([key, label]) =>
            <button key={key} aria-label={label} aria-pressed={kind === key} onClick={() => setKind(key)}>{label}</button>)}</div>
          <span role="status">{entries.length} {entries.length === 1 ? 'entry' : 'entries'}</span>
        </div>
        <div className="learn-search">
          <label><Search size={14} aria-hidden /><input type="search" value={query} autoComplete="off" aria-label="Search entries"
            placeholder="Search entries" onChange={e => search(e.target.value)} /></label>
          <select aria-label="Filter by scope" value={scope} onChange={e => setScope(e.target.value)}>
            <option value="">All scopes</option><option value="project">Project</option><option value="global">Global</option>
          </select>
        </div>
        {entries.map(row => {
          const key = keyOf(row);
          const taken = keys.has(keyOf({ ...row, scope: row.scope === 'project' ? 'global' : 'project' }));
          return <Entry key={key} row={row} expanded={expanded === key} toggle={() => expand(expanded === key ? '' : key)}
            taken={taken} edit={() => start(row)} write={write} locked={locked} />;
        })}
        {!entries.length && <div className="learn-empty">{snapshot.entries.length ? <>
          <strong>No matching entries</strong><button className="tb-btn" onClick={resetFilters}>Clear filters</button>
        </> : <>
          <strong>No entries yet</strong><p>Choose New entry to save a skill, a memory or a tool. You can manage entries even when learning is off.</p>
        </>}</div>}
      </>}
    </div>
  </section>;
});

export default function Learning() {
  const { state: { project, epoch, chat, workers, review }, pick, visible, call, markDirty, markWriting, confirm, writing } = useStudio();
  if (!project) return <div className="panel-body suite-learning"><div className="editor-start">
    <BookOpenText size={24} aria-hidden /><h2>Skills & Tools</h2>
    <p>Open a project folder to manage reusable skills, tools and memory. Learning starts off for each project.</p>
    <button className="tb-btn" aria-label="Open folder" onClick={pick}><FolderOpen size={14} />Open folder</button>
  </div></div>;
  const worker = workers?.runs?.[0];
  const activity = [chat.busy, chat.turn, worker?.id, worker?.status, worker?.ended, worker?.results?.length].join(':');
  return <Library key={`${epoch}:${project}`} {...{ project, call, markDirty, markWriting, confirm, activity }}
    active={visible.includes('learning')} reviewing={review.locked} writing={Object.values(writing).some(Boolean)} />;
}
