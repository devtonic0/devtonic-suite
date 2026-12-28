import React, { useEffect, useState } from 'react';
import { CheckCircle2, FileDiff, FolderOpen, GitBranch, LockKeyhole, RefreshCw, X } from 'lucide-react';
import { useStudio } from './bridge.js';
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

function Changes({ data }) {
  const [chosen, choose] = useState(null);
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
            return <button key={file.path} className="git-file" title={`${labels[file.status]} · ${file.path}`}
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

function Repository({ project }) {
  const { call, pick } = useStudio();
  const [data, setData] = useState(null);
  const [version, refresh] = useState(0);
  useEffect(() => {
    if (!project) return;
    let active = true;
    call('git.status').then(response => { if (active) setData(response); },
      () => { if (active) setData({ state: 'failed' }); });
    return () => { active = false; };
  }, [call, project, version]);
  const status = project ? data?.state : 'empty';
  const message = messages[status];
  return <div className="panel-body studio-git">
    <div className="studio-bar git-head">
      <GitBranch size={16}/><strong className="git-branch" title={data?.branch}>{data?.branch || 'Git'}</strong>
      <small title="Read only · No network access"><LockKeyhole size={12}/>Read only</small>
      {project && <button className="icon-action" aria-label="Refresh Git" title="Refresh Git" disabled={!data}
        onClick={() => { setData(null); refresh(v => v + 1); }}><RefreshCw/></button>}
    </div>
    {message ? <div className="editor-start"><h2>{message[0]}</h2><p>{message[1]}</p>
      {status !== 'missing-git' && <button className="tb-btn" onClick={pick}><FolderOpen size={15}/>Open project</button>}
    </div> : status === 'ready' ? <Changes data={data}/> : <div className="git-empty" role="status">Reading local changes…</div>}
    {status === 'ready' && <footer>Saved files only · Private and unsupported files excluded</footer>}
  </div>;
}

export default function Git() {
  const { state } = useStudio();
  return <Repository key={state.epoch} project={state.project}/>;
}
