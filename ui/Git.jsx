import React, { useEffect, useLayoutEffect, useState } from 'react';
import { CheckCircle2, FileDiff, FolderOpen, GitBranch, LockKeyhole, RefreshCw, X } from 'lucide-react';
import { useStudio } from './bridge.js';
import { useWorkspaceSettings } from './workspace-settings.mjs';
import './git.css';

const groups = {
  staged: ['Staged', 'HEAD → Index'],
  unstaged: ['Unstaged', 'Index → Saved file'],
  untracked: ['Untracked', 'New file on disk'],
};
const labels = { M: 'Modified', A: 'Added', D: 'Deleted', '?': 'Untracked' };
const messages = {
  empty: ['Open a project', 'Choose a local repository to inspect its changes.'],
  'no-repo': ['Not a Git repository', 'Open the folder containing .git. Parent folders are not searched.'],
  'missing-git': ['Git not found', 'This panel needs Git on your system path. Restart Suite after installing Git.'],
  unavailable: ['Repository unavailable', 'Open a standalone local checkout. Linked, shared or very large repositories may not be supported.'],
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

function Changes({ data, chosen, choose, reading }) {
  const { files, limited, skipped, snapshot } = data;
  return <div className={`git-content${chosen ? ' comparing' : ''}`}>
    <div className="git-scroll">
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
            return <button key={file.path} className="git-file" disabled={reading} title={`${labels[file.status]} · ${file.path}`}
              aria-label={`${label}: ${file.path}`} aria-pressed={file === chosen} onClick={() => choose(file)}>
              <b data-status={file.status}>{file.status}</b>
              <span>{file.path.slice(slash + 1)}</span>
              {slash !== -1 && <small>{file.path.slice(0, slash)}</small>}
            </button>;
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

function Repository({ project }) {
  const { call, pick, state, visible = [] } = useStudio();
  const seconds = useWorkspaceSettings('diffPollSec');
  const active = visible.includes('git');
  const busy = state.chat.busy && !state.chat.reviewing;
  const [data, setData] = useState(null);
  const [chosen, choose] = useState(null);
  const [reading, setReading] = useState(true);
  const [manual, setManual] = useState(false);
  const status = project ? data?.state : 'empty';
  useLayoutEffect(() => scheduleGitPoll({ manual, visible: active, busy, chosen, reading, status, seconds },
    () => setReading(true)), [manual, active, busy, chosen, reading, status, seconds]);
  useEffect(() => {
    const closed = event => { if (event.detail === 'git') setManual(false); };
    window.addEventListener('studio:tab-closed', closed);
    return () => window.removeEventListener('studio:tab-closed', closed);
  }, []);
  useEffect(() => {
    if (!project || !reading || chosen) return;
    let current = true;
    function receive(response) {
      if (!current) return;
      setData(response);
      setReading(false);
    }
    call('git.status').then(receive, () => receive({ state: 'failed' }));
    return () => { current = false; };
  }, [call, project, reading, chosen]);
  const message = messages[status];
  return <div className="panel-body studio-git">
    <div className="studio-bar git-head">
      <GitBranch size={16}/><strong className="git-branch" title={data?.branch}>{data?.branch || 'Git'}</strong>
      <small title="Read only · No network access"><LockKeyhole size={12}/>Read only</small>
      {project && <button className="icon-action" aria-label="Refresh Git" title="Refresh Git" disabled={reading}
        onClick={() => { choose(null); setManual(true); setReading(true); }}><RefreshCw/></button>}
    </div>
    {message ? <div className="editor-start"><h2>{message[0]}</h2><p>{message[1]}</p>
      {status !== 'missing-git' && <button className="tb-btn" onClick={pick}><FolderOpen size={15}/>Open project</button>}
    </div> : status === 'ready' ? <Changes data={data} chosen={chosen} choose={choose} reading={reading}/> :
      <div className="git-empty" role="status">Reading local changes…</div>}
    {status === 'ready' && <footer>Saved files only · Private and unsupported files excluded<br />
      {reading ? 'Refreshing…' : !manual ? 'Refresh Git to follow changes while Chat works.'
        : chosen ? 'Auto-refresh paused while viewing a diff.' : `Auto-refresh every ${seconds}s while Chat works.`}
    </footer>}
  </div>;
}

export default function Git() {
  const { state } = useStudio();
  return <Repository key={state.epoch} project={state.project}/>;
}
