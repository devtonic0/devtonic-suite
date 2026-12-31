import React, { useEffect, useState } from 'react';
import { ArrowLeft, FileDiff, Search } from 'lucide-react';
import { useStudio } from './bridge.js';
import './run-review.css';

function Patch({ file }) {
  return <details open>
    <summary><b>{file.status}</b>{file.path}</summary>
    {file.limited && <p>Only part of this change can be displayed.</p>}
    {file.diff ? <pre tabIndex={0} aria-label={`Changes to ${file.path}`}>{file.diff.split('\n').map((line, i) => {
      const kind = i < 2 || line.startsWith('@@') ? 'meta' : line[0] === '+' ? 'add' : line[0] === '-' ? 'del' : '';
      return <span key={i} className={kind}>{line}{'\n'}</span>;
    })}</pre> : <p>No text preview available.</p>}
  </details>;
}

function Snapshot({ run }) {
  const { call } = useStudio();
  const [data, setData] = useState(null);
  const [filter, setFilter] = useState('');
  const [selected, setSelected] = useState('');
  useEffect(() => {
    let active = true;
    call('git.review', { run }).then(result => {
      if (active) setData(result);
    }, () => { if (active) setData({ missing: true }); });
    return () => { active = false; };
  }, [call, run]);
  if (!data) return <p role="status">Reading saved changes…</p>;
  if (data.missing) return <p role="alert">No saved comparison for this run. The working tree may have changed since then.</p>;
  const visible = data.files.filter(f => f.path.toLowerCase().includes(filter.trim().toLowerCase()));
  return <>
    <p>Saved before and after this run · {data.files.length} {data.files.length === 1 ? 'file' : 'files'}. Other edits made at the same time may be included.</p>
    {data.limited && <p role="status">Partial snapshot. Some files or lines were omitted.</p>}
    {!data.files.length ? <p>No visible text changes recorded.</p> : <div className="run-columns">
      <aside aria-label="Files in this run">
        <label><Search size={14}/><input type="search" value={filter} onChange={e => { setFilter(e.target.value); setSelected(''); }}
          aria-label="Filter changed files" placeholder="Filter files" /></label>
        <button aria-pressed={!selected} onClick={() => setSelected('')}>All changes · {visible.length}</button>
        {visible.map(f => <button key={f.path} aria-pressed={selected === f.path} title={f.path}
          onClick={() => setSelected(f.path)}><b>{f.status}</b>{f.path}</button>)}
      </aside>
      <section key={selected} aria-label="Recorded diffs">
        {!visible.length && <p>No matching files.</p>}
        {visible.filter(f => !selected || f.path === selected).map(f => <Patch key={f.path} file={f} />)}
      </section>
    </div>}
  </>;
}

export function GitRunView({ review, close }) {
  return <div className="panel-body run-review">
    <div className="studio-bar"><FileDiff size={16}/><strong>{review.title}</strong>
      <button className="tb-btn" aria-label="Return to working tree" onClick={close}><ArrowLeft size={14}/>Working tree</button>
    </div>
    <Snapshot key={review.id} run={review.id}/>
  </div>;
}
