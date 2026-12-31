import React, { useEffect, useState } from 'react';
import { ArrowUpRight, Check, Pause, Play, Plus, RotateCcw, Square, Workflow, X } from 'lucide-react';
import { useStudio } from './bridge.js';
import { statuses, WorkerChecklist } from './WorkerTasks.jsx';
import './workers.css';

export const activeWorker = run => !!run && !run.ended;
const stageLabel = run => `Stage ${Math.min(run.labels.length, run.results.length + 1)} of ${run.labels.length}`;

function ReviewRun({ run }) {
  const { openGitReview } = useStudio();
  return <button className="worker-link" onClick={() => openGitReview({ id: run, title: `Worker changes · ${run.slice(0, 8)}` })}>
    Review changes <ArrowUpRight size={13} /></button>;
}

export function WorkerMessage({ run, status, text }) {
  const { openWorker } = useStudio();
  return <div className={`msg worker-message ${status}`}>
    <div className="who">Worker chain · {statuses[status]}
      <button className="worker-link" onClick={() => openWorker(run)}>Open report <ArrowUpRight size={13} /></button>
    </div>
    <div className="worker-text">{text}</div>
    {run && ['done', 'failed', 'interrupted', 'stopped'].includes(status) && <ReviewRun run={run} />}
  </div>;
}

export function WorkerSummary() {
  const { state: { workers }, openWorker } = useStudio();
  if (!workers) return null;
  const run = workers.runs[0];
  return <section className="agent-details">
    <div className="agent-line"><h2>Worker chains</h2>
      <button className="agent-progress" onClick={() => openWorker(run?.id)}>{run ? 'Open report' : 'Open Workers'}</button>
    </div>
    {run ? <div className="agent-phase" role="status">
      <span>{statuses[run.status]} · {stageLabel(run)}</span>
      <strong>{run.phase || `${run.results.length} of ${run.labels.length} completed`}</strong>
    </div> : <p>{workers.error || 'No worker chains for this project yet.'}</p>}
  </section>;
}

function Launch({ busy, error }) {
  const { state: { chat, review }, call, notify, markDirty, openWorker } = useStudio();
  const { id, version, provider, model } = chat;
  const scope = JSON.stringify([id, version, provider, model]);
  const [bound, setBound] = useState('');
  const [steps, setSteps] = useState(['']);
  const [pending, setPending] = useState(false);
  const stale = !!bound && bound !== scope;
  const reason = error || (busy ? 'One chain can run at a time in this project.'
    : chat.busy || chat.pending.length || review.locked ? 'Finish the current chat queue or review first.'
    : !chat.projectTools ? 'Enable project tools in Chat first.'
    : [provider, model].some(value => value?.toLowerCase() === 'auto') ? 'Choose a specific model in Chat to start a chain.'
    : chat.missing || !provider || !model ? 'Set up a chat model first.' : '');
  const disabled = !!reason || pending;
  const chatName = chat.chats.find(c => c.id === id)?.name;
  function edit(next) {
    const dirty = next.some(text => text.length > 0);
    markDirty('workers', dirty);
    setBound(dirty ? bound || scope : '');
    setSteps(next);
  }
  async function reviewChain(queue) {
    if (disabled || (!queue && stale)) return;
    setPending(true);
    try {
      const destination = { id, version, provider, model };
      const run = queue ? await call('workers.queue', destination)
        : await call('workers.start', { ...destination, steps: steps.map(text => text.trim()) });
      if (run) {
        if (!queue) edit(['']);
        openWorker(run);
      }
    } catch (error) { notify(error.message); }
    finally { setPending(false); }
  }
  return <section className="chain-launch">
    <h2>New chain</h2>
    <p>{chatName} · {provider || 'No provider'} / {model || 'No model'}</p>
    {reason && <p className="chain-warning" role={error ? 'alert' : undefined}>{reason}</p>}
    <div className="chain-source">
      <h3>Saved project queue</h3>
      <p>Start at the first unverified stage in <code>scripts/chain/queue.mjs</code>, even if blocked. Suite asks before running a full gate on this computer. Only a verified receipt unlocks the next stage.</p>
      <button key={'queue-' + scope} className="tb-btn" data-action="review-queue" disabled={disabled}
        onClick={() => reviewChain(true)}><Workflow size={14} /> Review saved queue</button>
    </div>
    <div className="chain-source">
      <h3>Custom stages</h3>
      <p>Give each worker a goal and a check. It gets the previous report, not your chat. Drafts stay in this tab.</p>
      {steps.map((text, i) => <div className="chain-step" key={i}>
        <label>Stage {i + 1}<textarea aria-label={`Stage ${i + 1}`} value={text} rows={2} maxLength={4000}
          disabled={pending} placeholder="What should this worker do and verify?"
          onChange={e => edit(steps.map((step, j) => i === j ? e.target.value : step))} /></label>
        {steps.length > 1 && <button className="icon-action" aria-label={`Remove stage ${i + 1}`} disabled={pending}
          onClick={() => edit(steps.filter((_, j) => i !== j))}><X size={14} /></button>}
      </div>)}
      {stale && <p className="chain-warning">The chat or model changed. Check the destination above.{' '}
        <button key={'bind-' + scope} className="tb-btn" data-action="bind-chain" disabled={disabled}
          onClick={() => setBound(scope)}>Use this chat</button></p>}
      <div className="chain-actions">
        <button className="tb-btn" data-action="add-stage" disabled={pending || steps.length >= 32}
          onClick={() => edit([...steps, ''])}><Plus size={14} /> Add stage</button>
        <button key={'review-' + scope} className="tb-btn active" data-action="review-chain"
          disabled={disabled || stale || steps.some(text => !text.trim())} onClick={() => reviewChain(false)}>Review chain</button>
      </div>
    </div>
    <p>Nothing starts until you approve the chain in Suite. Keep this window open for edits and commands. Closing a tab does not stop a worker.</p>
  </section>;
}

function Controls({ run }) {
  const { act, confirm } = useStudio();
  const [pending, setPending] = useState(false);
  async function control(action) {
    if (pending) return;
    setPending(true);
    try {
      if (action === 'stop' && !await confirm('Stop this chain and cancel all remaining stages? Completed changes cannot be undone.')) return;
      await act('workers.' + action, action === 'stop' ? { run: run.id } : { run: run.id, revision: run.revision });
    } finally { setPending(false); }
  }
  return <div className="chain-actions">
    {run.status === 'running' && run.results.length + 1 < run.labels.length &&
      <button className="tb-btn" data-action="pause-chain" disabled={pending} onClick={() => control('pause')}><Pause size={13} /> Pause after stage</button>}
    {['paused', 'pausing'].includes(run.status) && <button className="tb-btn" data-action="resume-chain" disabled={pending}
      onClick={() => control('resume')}><Play size={13} /> {run.status === 'paused' ? 'Resume' : 'Cancel pause'}</button>}
    {run.status === 'gate' && <button className="tb-btn active" data-action="recheck-chain" disabled={pending}
      onClick={() => control('resume')}><RotateCcw size={13} /> Recheck gate</button>}
    <button className="tb-btn chain-stop" data-action="stop-chain" disabled={pending || run.status === 'stopping'}
      onClick={() => control('stop')}><Square size={12} /> Stop chain</button>
  </div>;
}

function Report({ run }) {
  const { openGitReview } = useStudio();
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    if (run.ended) return;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [run.ended]);
  const elapsed = Math.max(0, (run.ended || Math.floor(now / 1000)) - run.started);
  return <article className="chain-report" aria-label="Worker report">
    <div className="chain-line" role="status"><h2>{statuses[run.status]} · {run.results.length}/{run.labels.length} completed</h2>
      <span>{Math.floor(elapsed / 60)}m {elapsed % 60}s</span></div>
    <progress value={run.results.length} max={run.labels.length} aria-label="Stages completed" />
    <p>{run.provider} / {run.model} · {run.id.slice(0, 8)}</p>
    {activeWorker(run) && <><p>{stageLabel(run)}{run.phase && ` · ${run.phase}`}</p>
      <Controls key={run.revision} run={run} /></>}
    {run.detail && <p className="chain-warning worker-text">{run.detail}</p>}
    <WorkerChecklist key={`stage-${run.results.length}`} run={run} index={run.results.length} />
    <ol className="chain-stages">{run.labels.map((label, i) => <li key={i} aria-current={activeWorker(run) && i === run.results.length ? 'step' : undefined}>
      {run.results[i] ? <details><summary><Check size={13} /> {label}</summary><div className="worker-text">{run.results[i]}</div></details> : label}
      {run.results[i] && <WorkerChecklist run={run} index={i} showLabel={false} />}
    </li>)}</ol>
    {run.ended > 0 && <ReviewRun run={run.id} />}
    {run.files.length > 0 && <details><summary>Files edited by Suite tools ({run.files.length})</summary>
      {run.files.map(path => <div key={path}><code>{path}</code></div>)}
      <p>Excludes command changes. Git shows the whole working tree.</p>
      <button className="tb-btn" onClick={() => openGitReview(null)}>Open Git <ArrowUpRight size={13} /></button>
    </details>}
  </article>;
}

export default function Workers() {
  const { state: { project, workers }, workerId, openWorker, pick, open } = useStudio();
  const runs = workers?.error ? [] : workers?.runs || [];
  const run = workerId ? runs.find(item => item.id === workerId) : runs[0];
  return <div className="panel-body suite-workers">
    <header className="chain-line"><h2>Worker chains</h2>
      <button className="icon-action" onClick={() => open('chat')}>Open chat <ArrowUpRight size={14} /></button></header>
    <div className="chain-scroll">
      {!project ? <button className="tb-btn" onClick={pick}>Open a trusted folder</button>
        : !workers ? <p role="alert">Workers unavailable in this build.</p> : <>
          {runs.length > 0 && <label className="chain-history">Recent chains
            <select value={run?.id || ''} onChange={e => openWorker(e.target.value)}>
              {!run && <option disabled value="">Report no longer available</option>}
              {runs.map(item => <option value={item.id} key={item.id}>{statuses[item.status]} · {item.labels[0]} · {item.id.slice(0, 8)}</option>)}
            </select></label>}
          {!workers.error && workerId && !run && <p>This report is no longer in the project’s recent history.</p>}
          {run && <Report key={run.id} run={run} />}
          <Launch busy={activeWorker(runs[0])} error={workers.error} />
        </>}
    </div>
  </div>;
}
