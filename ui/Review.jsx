import React, { memo, useEffect, useRef, useState } from 'react';
import {
  Check, ChevronRight, Eye, FileCode2, FileDiff, Files, FolderOpen, History,
  MessageSquareText, Plus, RefreshCw, Send, Square, X,
} from 'lucide-react';
import { useStudio } from './bridge.js';
import './review.css';

function Counts({ file }) {
  return <span className="sr-counts"><b>+{file.added}</b> <b>−{file.removed}</b></span>;
}

// Keep the complete unified diff in the DOM. The gutters use CSS-generated
// numbers so copying or checking the patch never includes the line numbers.
const Patch = memo(function Patch({ diff, pane }) {
  const lines = diff.split('\n');
  const newline = diff.endsWith('\n');
  if (newline) lines.pop();
  let old = null, next = null;
  return <pre className="sr-patch" ref={pane} tabIndex={0} aria-label="Unified diff">{lines.map((line, i) => {
    const range = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/.exec(line);
    if (range) { old = Number(range[1]); next = Number(range[2]); }
    const meta = old === null || range || line.startsWith('\\');
    const add = !meta && line.startsWith('+'), del = !meta && line.startsWith('-');
    return <span key={i} className={`sr-line ${add ? 'sr-added' : del ? 'sr-removed' : meta ? 'sr-range' : ''}`}>
      <i aria-hidden="true" data-line={meta || add ? '' : old++}/><i aria-hidden="true" data-line={meta || del ? '' : next++}/>
      <code>{line}{i < lines.length - 1 || newline ? '\n' : ''}</code>
    </span>;
  })}</pre>;
});

function Selection({ run, busy }) {
  const { state: { review }, draft, dirty, file, open } = useStudio();
  const { files, limit, routeReady, blocked } = review;
  const unsaved = !!dirty.code;
  const included = files.some(f => f.path === file?.path);
  const full = files.length >= limit;
  const canPreview = files.length > 0 && draft.trim() && !unsaved && routeReady && !blocked;
  return <section className="sr-card">
    <div className="sr-title">
      <Files size={14}/><strong>Selected files</strong><span className="sr-dim">{files.length} of {limit}</span>
    </div>
    {files.map(({ path, bytes }) => <div key={path} className="sr-file">
      <span className="sr-path">{path}</span><small>{bytes.toLocaleString()} B</small>
      <button className="icon-action" disabled={busy} aria-label={`Remove ${path}`} title="Remove from review"
        onClick={() => run('remove', { path })}><X size={14}/></button>
    </div>)}
    {blocked ? <p className="sr-note" role="status">Finish the current turn and clear the chat queue before reviewing files.</p>
      : !routeReady ? <div className="sr-row">
        <span>Choose a provider and model for this chat before reviewing files.</span>
        <button className="tb-btn" onClick={() => open('settings')}>Settings</button>
      </div> : <>
        {!full && <div className="sr-row">
          {file && !included ? <>
            <FileCode2 size={14}/><span className="sr-path">{file.path}</span>
            <button className="tb-btn" disabled={busy || unsaved}
              onClick={() => run('add', { path:file.path, revision:file.revision, dirty:unsaved })}>
              <Plus size={14}/>Add open file
            </button>
          </> : <>
            <span>{included ? 'Open another file in Code to include it.' : 'Open a saved text file in Code to get started.'}</span>
            <button className="tb-btn" onClick={() => open('code')}><FileCode2 size={14}/>Open Code</button>
          </>}
        </div>}
        <div className="sr-row sr-bottom">
          <span className={unsaved ? 'sr-warning' : ''}>
            {unsaved ? 'Save or discard unsaved edits in Code first.' : !draft.trim() ? 'Write a draft in Chat. Leave it unsent.'
              : files.length ? 'Check the full message and destination before sending.' : 'Adding a file does not send it.'}
          </span>
          <button className="tb-btn" disabled={busy || !canPreview}
            onClick={() => run('preview', { draft, dirty:unsaved })}><Eye size={14}/>Preview prompt</button>
        </div>
      </>}
  </section>;
}

function Preview({ run, busy }) {
  const { state: { review, chat }, draft, dirty, notify, open } = useStudio();
  const { preview } = review;
  const [checked, setChecked] = useState(false);
  const body = useRef(null);
  const changed = draft !== preview.draft || !!dirty.code;
  const disabled = busy || changed || chat.missing || review.blocked;
  useEffect(() => { if (changed) setChecked(false); }, [changed]);
  function send() {
    if (disabled || !checked) return;
    setChecked(false);
    if (body.current?.textContent !== preview.message) return notify('Message changed. Preview the request again.');
    run('send', { draft, dirty:!!dirty.code, confirmed:checked });
  }
  return <section className="sr-card">
    <div className="sr-title">
      <Eye size={14}/><strong>Full message</strong>
      <button className="icon-action" disabled={busy} onClick={() => run('edit')}>Edit selection</button>
    </div>
    <div className="sr-route">
      <span>Provider <code>{preview.provider}</code></span><span>Model <code>{preview.model}</code></span>
    </div>
    <p className="sr-note">One new session, no chat history or tools. Check for private data. Your provider may retain this message.</p>
    <pre className="sr-message" ref={body} tabIndex={0} aria-label="Full message to Agent">{preview.message}</pre>
    {changed ? <div className="sr-row sr-bottom">
      <span className="sr-warning">{dirty.code ? 'Save or discard unsaved edits before previewing again.' : 'Chat draft changed. Check a fresh preview.'}</span>
      <button className="tb-btn" disabled={busy} onClick={() => run('edit')}>Back to files</button>
    </div> : chat.missing ? <div className="sr-row sr-bottom">
      <span className="sr-warning">The Agent is unavailable. This message cannot be sent.</span>
      <button className="tb-btn" onClick={() => open('help')}>Help</button>
    </div> : <div className="sr-row sr-bottom">
      <label><input type="checkbox" checked={checked} disabled={disabled} onChange={e => setChecked(e.target.checked)}/>
        I checked the full contents and destination
      </label>
      <button className="tb-btn sr-primary" disabled={disabled || !checked} onClick={send}><Send size={14}/>Send once</button>
    </div>}
  </section>;
}

function FileList({ run, busy }) {
  const { state: { review: { changes, history, view } } } = useStudio();
  const deciding = changes.length > 0;
  const title = deciding ? 'Proposed edits' : 'Verified saves';
  return <aside aria-label={title}>
    <div className="sr-list-title">{deciding ? <FileDiff size={14}/> : <History size={14}/>}{title}</div>
    {deciding ? changes.map(file => <button key={file.path} className="sr-choice" disabled={busy} title={`Show diff: ${file.path}`}
      aria-pressed={view?.path === file.path} onClick={() => run('show', { path:file.path })}>
      <span className="sr-path">{file.path}</span><Counts file={file}/>
    </button>) : history.map(({ turn, path }) => <button key={`${turn}:${path}`} className="sr-choice" disabled={busy}
      title={`Saved diff: Turn ${turn} · ${path}`}
      aria-pressed={view?.turn === turn && view.path === path} onClick={() => run('saved', { turn, path })}>
      <span className="sr-dim">Turn {turn}</span><span className="sr-path">{path}</span>
    </button>)}
  </aside>;
}

function Diff({ run, pending }) {
  const { state: { review }, dirty, notify } = useStudio();
  const { kind, path, turn, diff } = review.view;
  const proposal = kind === 'proposal', comparing = kind === 'compare';
  const pane = useRef(null);
  const status = proposal ? 'As sent → proposed edit' : comparing ? 'Verified save → disk snapshot (excludes unsaved edits)' : 'As sent → verified save';
  function decide(name) {
    if (pane.current?.textContent !== diff) return notify('Diff changed. Select this file again.');
    run(name, name === 'accept' ? { path, dirty:!!dirty.code } : { path });
  }
  return <section className="sr-card sr-diff">
    <div className="sr-title"><FileDiff size={14}/><span className="sr-path">{path}</span>
      {proposal && <Counts file={review.changes.find(c => c.path === path)}/>}
    </div>
    <div className="sr-row">
      <span>Turn {turn} · {status}</span>
      {!proposal && comparing && <button className="tb-btn" disabled={!!pending}
        onClick={() => run('saved', { turn, path })}>Saved diff</button>}
      {!proposal && <button className="tb-btn" disabled={!!pending} onClick={() => run('compare', { turn, path })}>
        <RefreshCw size={13}/>{pending === 'compare' ? 'Comparing…' : 'Compare now'}
      </button>}
    </div>
    <Patch diff={diff} pane={pane}/>
    {proposal && <div className="sr-row sr-bottom">
      <span>{!review.writable ? 'Saving is unavailable: file permissions cannot be verified here.' : dirty.code
        ? 'Save or discard unsaved edits in Code first.' : 'Accept replaces only this file.'}</span>
      <button className="tb-btn" disabled={!!pending} onClick={() => decide('reject')}><X size={14}/>Reject</button>
      {review.writable && <button className="tb-btn sr-primary" disabled={!!pending || !!dirty.code}
        onClick={() => decide('accept')}><Check size={14}/>{pending === 'accept' ? 'Verifying…' : 'Accept & save'}</button>}
    </div>}
  </section>;
}

export default function Review() {
  const { state: { review, project, chat }, act, markWriting, open, pick, notify, setDraft } = useStudio();
  const [pending, setPending] = useState('');
  const sending = useRef(false);
  const { running, stopping, locked, files, changes, view, reply, preview, history, version } = review;
  const deciding = changes.length > 0;
  const cancellable = locked || files.length > 0;
  const busy = !!pending;

  // rc-dock can retain a detached portal. A real tab removal, unlike switching
  // tabs, must retire the preview and any undecided proposals.
  useEffect(() => {
    function closed(event) {
      if (event.detail === 'review' && (cancellable || view || sending.current)) {
        act('review.close', { id:chat.id });
      }
    }
    window.addEventListener('studio:tab-closed', closed);
    return () => window.removeEventListener('studio:tab-closed', closed);
  }, [act, chat.id, cancellable, view]);

  async function run(name, args = {}) {
    if (sending.current) return;
    sending.current = true;
    setPending(name);
    const writing = name === 'accept';
    if (writing) markWriting('review', true);
    try {
      const ok = await act(`review.${name}`, { ...args, version });
      if (ok && writing) {
        const { path } = args;
        window.dispatchEvent(new CustomEvent('studio:reload-file', { detail:{ path } }));
        notify(`Verified save: ${path}`);
      } else if (ok && name === 'send') {
        setDraft(current => current === args.draft ? '' : current);
      } else if (ok && name === 'reject') notify(`Rejected: ${args.path}`);
    } finally {
      if (writing) markWriting('review', false);
      sending.current = false;
      setPending('');
    }
  }
  function escape(event) {
    if (event.key !== 'Escape' || !cancellable || busy || stopping) return;
    event.stopPropagation();
    run('cancel');
  }

  return <div className="panel-body suite-review" onKeyDown={escape}>
    <header>
      <strong>File review</strong>
      <span className="sr-project">{deciding ? `${changes.length} pending` : project}</span>
      {project && !locked && <button className="icon-action" onClick={() => open('code')}><FileCode2 size={14}/>Code</button>}
      {project && <button className="icon-action" onClick={() => open('chat')}><MessageSquareText size={14}/>Chat</button>}
      {cancellable && <button className="icon-action" disabled={busy || stopping} onClick={() => run('cancel')}
        title={deciding ? 'Discard all remaining proposals' : running ? 'Stop and discard the reply' : 'Clear this selection'}>
        {running ? <Square size={14}/> : <X size={14}/>}{running ? 'Stop review' : 'Cancel'}
      </button>}
    </header>
    {!project ? <div className="sr-empty"><FileDiff size={24}/><strong>Review a project file</strong>
      <span>Choose a trusted folder, then open a saved file in Code.</span>
      <button className="tb-btn" onClick={() => pick()}><FolderOpen size={14}/>Open folder</button>
    </div> : running ? <div className="sr-empty" role="status">
      <FileDiff size={24}/><strong>Turn {review.turn} · {stopping ? 'Stopping review…' : 'Reviewing files'}</strong>
      <span>{chat.status}</span><span>Stopping discards the reply but cannot recall a sent message.</span>
    </div> : <div className="sr-columns">
      {(deciding || (!files.length && history.length > 0)) && <FileList run={run} busy={busy}/>}
      <div className="sr-content" key={version}>
        {preview ? <Preview run={run} busy={busy}/> : <>
          {reply && !files.length && <details className="sr-card sr-answer" open={!view}>
            <summary className="sr-title"><ChevronRight size={14}/><strong>Model answer</strong>
              <span className="sr-dim">Turn {reply.turn}</span>
            </summary>
            <div className="sr-text">{reply.answer || 'No answer text.'}</div>
            {!view && <p className="sr-note">{deciding ? 'Select a file to review its diff. Nothing is saved automatically.' : 'No pending edits.'}</p>}
          </details>}
          {view && <Diff run={run} pending={pending}/>}
          {!deciding && <Selection run={run} busy={busy}/>}
        </>}
      </div>
    </div>}
  </div>;
}
