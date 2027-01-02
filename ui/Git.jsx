import React, { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { ArrowDown, ArrowUp, CheckCircle2, FileDiff, FolderOpen, GitBranch, Github, Minus, Plus, RefreshCw, X } from 'lucide-react';
import { useStudio } from './bridge.js';
import { useWorkspaceSettings } from './workspace-settings.mjs';
import { Branches, Commit, DraftRecovery, GitAction, RemoteActions } from './GitControls.jsx';
import GitHub, { PullLink } from './GitHub.jsx';
import { GitRunView } from './GitRunView.jsx';
import './git.css';

const groups = {
  staged: ['Staged', 'HEAD → Index'],
  unstaged: ['Unstaged', 'Index → Saved file'],
  untracked: ['Untracked', 'New file on disk'],
};
const labels = { M: 'Modified', A: 'Added', D: 'Deleted', '?': 'Untracked' };
const messages = {
  empty: ['Open a project', 'Choose a local repository to inspect its changes.'],
  'no-repo': ['Not a Git repository', 'Initialize this folder or open the root of a local checkout.'],
  'missing-git': ['Git not found', 'This panel needs Git on your system path. Restart Suite after installing Git.'],
  unavailable: ['Repository unavailable', 'Open the primary checkout with its own .git directory. Linked folders, shared object stores or very large repositories may not be supported.'],
  failed: ['Could not read changes', 'Refresh to take a new snapshot of this project.'],
};

function Diff({ file, snapshot, close }) {
  const { call } = useStudio();
  const [result, setResult] = useState(null);
  const { path, group } = file;
  useEffect(() => {
    let active = true;
    call('git.diff', { snapshot, group, path }).then(data => {
      if (active) setResult(data);
    }, () => { if (active) setResult({ failed: true }); });
    return () => { active = false; };
  }, [call, snapshot, group, path]);
  return <section className="git-preview" aria-label="Change preview">
    <header><FileDiff size={16}/><div><strong title={path}>{path}</strong>
      <small>{groups[group][1]}</small></div>
      <button className="icon-action" aria-label="Close diff" onClick={close}><X/></button>
    </header>
    {!result ? <p role="status">Loading diff…</p>
      : result.failed ? <p role="alert">This snapshot is no longer available. Refresh Git.</p>
        : <>
          {result.limited && <p role="status">Preview limited by file size or line count.</p>}
          {result.diff ? <pre className="git-diff" tabIndex={0} aria-label="Unified diff">
            {result.diff.slice(0, -1).split('\n').map((line, index) => {
              const kind = index < 2 || line.startsWith('@@') ? 'meta'
                : line.startsWith('+') ? 'add' : line.startsWith('-') ? 'del' : '';
              return <span className={kind} key={index}>{line}{'\n'}</span>;
            })}
          </pre> : !result.limited && <p>No text difference. The file may be empty or only its format or permissions changed.</p>}
        </>}
  </section>;
}

function Changes({ git, chosen, choose }) {
  const { data, waiting } = git;
  const { files, limited, skipped, snapshot } = data;
  const stagedCount = files.filter(file => file.group === 'staged').length;
  return <div className={`git-content${chosen ? ' comparing' : ''}`}>
    <div className="git-scroll">
      <RemoteActions git={git}/>
      <Commit git={git} staged={stagedCount}/>
      {(stagedCount > 1 || files.length - stagedCount > 1) && <div className="git-line git-batch">
        {files.length - stagedCount > 1 && <GitAction git={git} name="stageAll">Stage all visible</GitAction>}
        {stagedCount > 1 && <GitAction git={git} name="unstageAll">Unstage all visible</GitAction>}
      </div>}
      {data.initial && <p>No commits yet</p>}
      {limited && <p role="status">Scan limit reached. Some changes are not shown.</p>}
      {skipped && <p>Some files are private, linked or unsupported.</p>}
      {!files.length && <div className="git-empty" role="status">
        <CheckCircle2 size={20}/>{limited || skipped ? 'No changes to display' : 'No visible text changes'}
      </div>}
      {Object.entries(groups).map(([group, [label]]) => {
        const rows = files.filter(file => file.group === group);
        if (!rows.length) return null;
        return <section key={group} data-group={group} aria-label={label}>
          <h3>{label}<small>{rows.length}</small></h3>
          {rows.map(file => {
            const slash = file.path.lastIndexOf('/');
            const staged = group === 'staged';
            const action = staged ? 'Unstage' : 'Stage';
            return <div key={`${snapshot}:${file.path}`} className="git-row">
              <button className="git-file" disabled={waiting} title={`${labels[file.status]} · ${file.path}`}
                aria-label={`${label}: ${file.path}`} aria-pressed={file === chosen} onClick={() => choose(file)}>
                <b data-status={file.status}>{file.status}</b>
                <span>{file.path.slice(slash + 1)}</span>
                {slash !== -1 && <small>{file.path.slice(0, slash)}</small>}
              </button>
              <GitAction git={git} name={staged ? 'unstage' : 'stage'} className="icon-action" fields={{ group, path: file.path }}
                aria-label={`${action} ${file.path}`} title={`${action} ${file.path}`}>{staged ? <Minus/> : <Plus/>}</GitAction>
            </div>;
          })}
        </section>;
      })}
    </div>
    {chosen ? <Diff key={`${chosen.group}:${chosen.path}`} file={chosen} snapshot={snapshot} close={() => choose(null)}/>
      : files.length > 0 && <div className="git-hint"><FileDiff size={22}/>Select a file to view its diff</div>}
  </div>;
}

// git.status retires the previous snapshot on the host. Wait for each read to
// finish, and never start one while a preview owns that snapshot.
export function scheduleGitPoll({ manual, visible, busy, chosen, reading, status, seconds }, refresh) {
  if (!manual || !visible || !busy || chosen || reading || status !== 'ready') return;
  const timer = setTimeout(refresh, seconds * 1000);
  return () => clearTimeout(timer);
}

const start = { message: '', newBranch: '', target: '', pr: null, hub: null, source: {} };
const views = [['changes', 'Changes', FileDiff], ['branches', 'Branches', GitBranch], ['github', 'GitHub', Github]];
const local = new Set(['init', 'stage', 'unstage', 'stageAll', 'unstageAll', 'commit', 'createBranch', 'switchBranch',
  'fetch', 'pull', 'push', 'sync']);

function Repository({ project }) {
  const { call, act, pick, state, access, visible = [], dirty, writing, markDirty, markWriting, gitReview, openGitReview } = useStudio();
  const { chat, workers, review } = state;
  const seconds = useWorkspaceSettings('diffPollSec');
  const active = visible.includes('git') && !gitReview;
  const busy = chat.busy && !chat.reviewing;
  const [data, setData] = useState({});
  const [chosen, choose] = useState(null);
  const [reading, setReading] = useState(!!project);
  const [manual, setManual] = useState(false);
  const [view, setView] = useState('changes');
  const [panel, setPanel] = useState(start);
  const [archived, setArchived] = useState([]);
  const archiveId = useRef(0);
  const [feedback, setFeedback] = useState(null);
  const [pending, setPending] = useState('');
  const current = useRef(null);
  const inFlight = useRef(false);
  const filesVersion = useRef(chat.filesVersion);
  const status = project ? data.state : 'empty';
  const route = JSON.stringify([chat.id, chat.version, chat.provider, chat.model]);
  const waiting = !!pending || reading;
  const { pr, source } = panel;
  const prDirty = !!(pr && (pr.title || pr.body || pr.draft || pr.base !== pr.initialBase));
  const drafts = ['message', 'newBranch', 'pr'].filter(field => field === 'pr' ? prDirty : panel[field])
    .map(field => ({ field, value: panel[field], source }));
  const modified = !!(drafts.length || archived.length);
  // A failed read hides the form, not its draft. Only the original checkout
  // and verified login can make it editable again. Replaced targets stay inert.
  const unavailable = drafts.filter(({ field }) => status !== 'ready' || field === 'pr' && (!panel.hub || !data.head));
  const reason = data.unavailableReason || (dirty.code ? 'Save the editor before making changes in Git.'
    : chat.busy || chat.pending.length || review.locked ? 'Finish the current chat, queue or review to use Git actions.'
      : workers?.error || workers?.runs?.some(run => !run.ended) ? 'Check Workers and finish any active chain first.' : '');
  const locked = !!(reason || !active || waiting || Object.values(writing).some(Boolean));
  const update = fields => setPanel(previous => ({ ...previous, ...fields }));
  const canEdit = () => current.current === git && active && !waiting && !inFlight.current;
  const edit = fields => { if (canEdit()) update(fields); };
  const full = !!project && chat.projectTools === true && access?.full === true;
  const git = { data, panel, edit, waiting, route, chat, full, locked, prDirty, run, link: url => act('ui.link', { url }) };

  function archive(items) {
    if (!items.length) return;
    const id = ++archiveId.current;
    setArchived(previous => [...previous, ...items.map(item => ({ ...item, id }))]);
  }
  function discard(item) {
    if (!canEdit()) return;
    if (item.id) setArchived(previous => previous.filter(draft => draft !== item));
    else update({ [item.field]: start[item.field] });
  }

  // A saved comparison can cover the live UI without losing unsent text. Retire
  // controls from a previous render, including an old account or review target.
  useLayoutEffect(() => {
    current.current = git;
    return () => { current.current = null; };
  });
  useLayoutEffect(() => { markDirty('git', modified); }, [modified, markDirty]);
  useLayoutEffect(() => () => {
    if (inFlight.current) markWriting('git', false);
    markDirty('git', false);
  }, []);

  function refresh() {
    choose(null);
    setReading(true);
  }
  function manualRefresh() {
    if (!canEdit()) return;
    setFeedback(null);
    setManual(true);
    refresh();
  }
  useLayoutEffect(() => scheduleGitPoll({ manual, visible: active && view === 'changes', busy, chosen: chosen || modified,
    reading: waiting, status, seconds }, refresh), [manual, active, view, busy, chosen, modified, waiting, status, seconds]);
  useEffect(() => {
    if (!active || waiting || chosen || modified || filesVersion.current === chat.filesVersion) return;
    filesVersion.current = chat.filesVersion;
    refresh();
  }, [active, waiting, chosen, modified, chat.filesVersion]);
  useEffect(() => {
    const closed = event => { if (event.detail === 'git') setManual(false); };
    window.addEventListener('studio:tab-closed', closed);
    return () => window.removeEventListener('studio:tab-closed', closed);
  }, []);
  useEffect(() => {
    if (!project || !active || !reading || pending) return;
    let mounted = true;
    function receive(response) {
      if (!mounted) return;
      const { branch, github, remote, detached, draftScope } = response;
      const changed = !draftScope || draftScope !== source.draftScope || branch !== source.branch
        || detached !== source.detached || github !== source.github || remote !== source.remote;
      if (response.state === 'no-repo' || response.state === 'ready' && changed) {
        archive(drafts);
        setPanel({ ...start, source: { branch, github, remote, detached, draftScope } });
        setView('changes');
      } else update({ hub: null });
      setData(response);
      setReading(false);
    }
    call('git.status').then(receive, () => receive({ state: 'failed' }));
    return () => { mounted = false; };
  }, [call, project, active, reading, pending]);

  async function run(action, fields = {}) {
    if (current.current !== git || locked || inFlight.current) return;
    inFlight.current = true;
    setFeedback(null);
    setPending(action);
    try {
      // The host must admit the action before its own writing guard arrives.
      const promise = call('git.action', { action, snapshot: data.snapshot || '', ...fields });
      markWriting('git', true);
      const result = await promise;
      if (!current.current) return;
      if (result === false) {
        setFeedback({ message: 'Cancelled.' });
        return;
      }
      if (action === 'github') {
        const sameAccount = result.available && result.login && pr?.login === result.login;
        if (!sameAccount) archive(drafts.filter(item => item.field === 'pr'));
        update({ hub: result, pr: sameAccount ? pr : null });
        return;
      }
      if (action === 'draftPr') {
        if (current.current.route !== route) {
          setFeedback({ message: 'The chat changed. Request a new draft.' });
          return;
        }
        update({ pr: { ...pr, title: result.title, body: result.body, route,
          sourceBase: fields.base, snapshot: data.snapshot } });
      } else if (local.has(action)) {
        if (action === 'commit') update({ message: '' });
        if (action === 'createBranch' || action === 'switchBranch') setPanel(start);
        refresh();
      } else {
        update({ hub: null, ...(action === 'createPr' && { pr: null }) });
      }
      setFeedback({ message: result.message, url: result.url });
    } catch (error) {
      if (current.current) {
        setFeedback({ message: error.message, error: true });
        if (local.has(action)) refresh();
        else if (action !== 'draftPr') update({ hub: null });
      }
    } finally {
      inFlight.current = false;
      if (current.current) {
        markWriting('git', false);
        setPending('');
      }
    }
  }

  function select(next) {
    if (next !== view) setFeedback(null);
    setView(next);
    if (next === 'github' && !panel.hub) run('github');
  }
  const message = messages[status];
  return <>
    {gitReview && <GitRunView review={gitReview} close={() => openGitReview(null)}/>}
    <div className="panel-body studio-git" hidden={!!gitReview}>
    <div className="studio-bar git-head">
      <GitBranch size={16}/><strong className="git-branch" title={data.branch}>{data.branch || 'Git'}</strong>
      {full &&
        <span className="git-access" title="Git actions including push and merge run without asking. Account changes still require confirmation.">Full access</span>}
      {data.upstream && <div className="git-counts" title={`Compared with ${data.upstream}`}>
        <span aria-label={`${data.ahead} ahead`} title="Ahead"><ArrowUp size={12}/>{data.ahead}</span>
        <span aria-label={`${data.behind} behind`} title="Behind"><ArrowDown size={12}/>{data.behind}</span>
      </div>}
      {project && <button className="icon-action" aria-label="Refresh Git" title="Refresh Git" disabled={waiting}
        onClick={manualRefresh}><RefreshCw className={reading ? 'git-spinning' : ''}/></button>}
    </div>
    {status === 'ready' && <nav className="git-views" aria-label="Git views">
      {views.map(([id, label, Icon]) => <button key={id} data-view={id} disabled={waiting}
        aria-pressed={view === id} onClick={() => select(id)}><Icon size={14}/>{label}
        {id === 'changes' && <small>{new Set(data.files.map(f => f.path)).size}</small>}</button>)}
    </nav>}
    <DraftRecovery drafts={[...archived, ...unavailable]} waiting={waiting} discard={discard}/>
    {(pending || feedback || reason) && <div className="git-feedback" role={feedback?.error ? 'alert' : 'status'}>
      <span>{pending ? 'Working…' : feedback?.message || reason}</span>
      {feedback?.url && <PullLink git={git} url={feedback.url}/>}
      {feedback && <button className="icon-action" aria-label="Dismiss Git message" onClick={() => setFeedback(null)}><X/></button>}
    </div>}
    {message ? <div className="editor-start"><h2>{message[0]}</h2><p>{message[1]}</p>
      {status === 'no-repo' && <GitAction git={git} name="init"><GitBranch size={15}/>Initialize repository</GitAction>}
      {status !== 'missing-git' && <button className="tb-btn" disabled={waiting} onClick={pick}><FolderOpen size={15}/>Open project</button>}
    </div> : status === 'ready' ? view === 'branches' ? <Branches git={git}/> : view === 'github' ? <GitHub git={git}/>
      : <Changes git={git} chosen={chosen} choose={choose}/> :
      <div className="git-empty" role="status">Reading local changes…</div>}
    {status === 'ready' && view === 'changes' && <footer>Saved files only · Private and unsupported files excluded
      <span>{reading ? 'Refreshing…' : !manual ? 'Refresh Git to follow changes while Chat works.'
        : chosen || modified ? 'Auto-refresh paused for review.' : `Auto-refresh every ${seconds}s while Chat works.`}</span>
    </footer>}
    </div>
  </>;
}

export default function Git() {
  const { state } = useStudio();
  return <Repository key={state.epoch} project={state.project}/>;
}
