import React from 'react';
import {
  ArrowDown, ArrowUp, ArrowRightLeft, CloudDownload, GitBranchPlus, GitCommitHorizontal, RefreshCw,
} from 'lucide-react';

// A held key or pointer must not activate a new target occupying the same row.
// Replace only the button, not the field being edited or the scroll container.
export function GitAction({ git, name, fields = {}, disabled, className = 'tb-btn', ...props }) {
  const blocked = !!(disabled || git.locked);
  const target = [git.data.snapshot, name, fields, blocked, git.full, name === 'draftPr' && git.route];
  return <button key={JSON.stringify(target)} type="button" className={className} {...props}
    data-action={name} disabled={blocked} onClick={() => { if (!blocked) git.run(name, fields); }} />;
}

export function RemoteActions({ git }) {
  const { remote, upstream, head, detached } = git.data;
  const canPush = remote && head && !detached;
  const canPull = canPush && upstream;
  const reason = !remote ? 'No origin remote' : detached ? 'Detached HEAD' : !head ? 'No commits yet'
    : !upstream ? 'No upstream' : '';
  return <section className="git-remote" aria-label="Remote actions">
    <div className="git-tracking" title={remote || reason}>
      <span>{reason || upstream}</span>{reason && remote && <small>{remote}</small>}
    </div>
    <div className="git-tools">
      <GitAction git={git} name="fetch" disabled={!remote} title="Fetch from origin"><CloudDownload size={14}/>Fetch</GitAction>
      <GitAction git={git} name="pull" disabled={!canPull} title="Pull · fast-forward only"><ArrowDown size={14}/>Pull</GitAction>
      <GitAction git={git} name="push" disabled={!canPush} title={upstream ? 'Push commits' : 'Publish branch and set its upstream'}>
        <ArrowUp size={14}/>{upstream ? 'Push' : 'Publish'}
      </GitAction>
      <GitAction git={git} name="sync" disabled={!canPull} title="Pull (fast-forward only), then push"><RefreshCw size={14}/>Sync</GitAction>
    </div>
  </section>;
}

export function DraftRecovery({ drafts, waiting, discard }) {
  if (!drafts.length) return null;
  return <details className="git-recovery">
    <summary>Unsent drafts ({drafts.length})<span> · Copy or discard</span></summary>
    {drafts.map(item => {
      const { id, field, value, source } = item;
      const pr = field === 'pr' ? value : null;
      const label = pr ? (pr.draft ? 'Draft PR' : 'Pull request') : field === 'message' ? 'Commit message' : 'Branch name';
      const name = pr ? 'PR' : label.toLowerCase();
      return <section key={`${id}:${field}`}>
        <div className="git-line">
          <strong>{label}</strong>
          <button type="button" className="tb-btn" aria-label={`Discard recovered ${name}`} disabled={waiting}
            onClick={() => discard(item)}>Discard</button>
        </div>
        <small>{[source.github || source.remote, source.branch, pr && `@${pr.login}`].filter(Boolean).join(' · ')}</small>
        {pr ? <>
          <label>Base<input readOnly aria-label="Recovered PR base" value={pr.base}/></label>
          <label>Title<input readOnly aria-label="Recovered PR title" value={pr.title}/></label>
          <label>Description<textarea readOnly rows={3} aria-label="Recovered PR body" value={pr.body}/></label>
        </> : <textarea readOnly rows={2} aria-label={`Recovered ${name}`} value={value}/>}
      </section>;
    })}
  </details>;
}

export function Commit({ git, staged }) {
  const { data, panel, edit, waiting } = git;
  const { message, commitSnapshot } = panel;
  const stale = !!message && commitSnapshot !== data.snapshot;
  const reason = data.detached ? 'Switch to a branch to commit.' : !staged ? 'Stage a file first.'
    : data.stagedSafe !== true ? 'Not all staged files can be reviewed. Check the index in Git.' : '';
  return <section className="git-commit" aria-label="Commit staged changes">
    <textarea rows={2} aria-label="Commit message" placeholder="Commit message" maxLength={8192} value={message} readOnly={waiting}
      onChange={e => edit({ message: e.target.value, commitSnapshot: stale && e.target.value ? commitSnapshot : data.snapshot })} />
    {stale && <div className="git-warning">Snapshot changed. Review the staged files again.
      <button className="icon-action" aria-label="Keep commit message" disabled={waiting}
        onClick={() => edit({ commitSnapshot: data.snapshot })}>Keep message</button>
    </div>}
    <div className="git-line">
      <span>{reason || `${staged} staged`}</span>
      <GitAction git={git} name="commit" className="tb-btn git-primary" fields={{ message: message.trim() }}
        disabled={!!reason || stale || !message.trim()} title="Commit only the staged changes">
        <GitCommitHorizontal size={15}/>Commit staged
      </GitAction>
    </div>
  </section>;
}

export function Branches({ git }) {
  const { data, panel, edit, waiting, prDirty } = git;
  const { branches = [], branch, head, detached, upstream, remote, log = [] } = data;
  const { target, newBranch } = panel;
  const name = newBranch.trim();
  const other = branches.filter(item => detached || item !== branch);
  const reason = !head ? 'Make your first commit to create or switch branches.'
    : panel.message || prDirty ? 'Finish or clear the commit or pull request draft before changing branches.' : '';
  return <div className="git-scroll git-branches">
    <section className="git-box">
      <h3>{detached ? 'Detached HEAD' : 'Current branch'}</h3>
      <strong>{branch}</strong>
      <dl>
        <dt>HEAD</dt><dd title={head}>{head?.slice(0, 12) || 'No commits yet'}</dd>
        <dt>Origin</dt><dd>{remote || 'Not configured'}</dd>
        <dt>Upstream</dt><dd>{upstream || 'Not set'}</dd>
      </dl>
      {reason && <p className="git-warning">{reason}</p>}
      {head && <p>Create from HEAD keeps staged, unstaged and untracked changes. Switching to an existing branch requires a clean checkout.</p>}
      <label>Switch branch</label>
      <div className="git-line">
        <select aria-label="Switch to branch" value={target} disabled={waiting || !other.length}
          onChange={e => edit({ target: e.target.value })}>
          <option value="">{other.length ? 'Choose a branch' : 'No other local branches'}</option>
          {other.map(item => <option key={item} value={item}>{item}</option>)}
        </select>
        <GitAction git={git} name="switchBranch" fields={{ branch: target }} disabled={!!reason || !other.includes(target) || !!newBranch}
          title={newBranch ? 'Clear the new branch name before switching' : 'Switch to the selected branch'}>
          <ArrowRightLeft size={14}/>Switch
        </GitAction>
      </div>
      <label>Create from HEAD</label>
      <div className="git-line">
        <input aria-label="New branch name" placeholder="New branch name" maxLength={200} autoComplete="off" spellCheck={false}
          value={newBranch} readOnly={waiting} onChange={e => edit({ newBranch: e.target.value })} />
        <GitAction git={git} name="createBranch" fields={{ branch: name }} disabled={!!reason || !name || branches.includes(name)}
          title="Create and switch to the new branch"><GitBranchPlus size={14}/>Create</GitAction>
      </div>
      {name && branches.includes(name) && <p className="git-warning">This branch already exists.</p>}
    </section>
    <section className="git-log" aria-label="Recent commits">
      <h3>Recent commits</h3>
      {!log.length && <p>{data.initial ? 'No commits yet' : 'No recent commits available.'}</p>}
      {log.map(({ oid, subject }) => <div key={oid}><GitCommitHorizontal size={15}/>
        <code title={oid}>{oid.slice(0, 8)}</code><span>{subject || '(no subject)'}</span>
      </div>)}
    </section>
  </div>;
}
