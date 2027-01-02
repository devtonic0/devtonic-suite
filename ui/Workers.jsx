import React, { useEffect, useRef, useState } from 'react';
import { ArrowUpRight, Check, Pause, Play, Plus, RotateCcw, Square, Workflow, X } from 'lucide-react';
import { useStudio } from './bridge.js';
import WorkerSteering, { workflowHelp } from './WorkerSteering.jsx';
import { queueLabel, statuses, WorkerChecklist } from './WorkerTasks.jsx';
import './workers.css';

export const activeWorker = run => !!run && !run.ended;
const stageLabel = run => run.queueUnselected ? queueLabel(run)
  : `Stage ${Math.min(run.labels.length, run.results.length + 1)} of ${run.labels.length}`;
const liveLabel = run => `${statuses[run.status]} · ${stageLabel(run)}${run.phase ? ` · ${run.phase}` : ''}`;

function recoveryRequest(run) {
  const progress = run.queueUnselected ? 'saved queue; no assignments selected' : `${run.results.length}/${run.labels.length} recorded`;
  return `Recover Suite run ${run.id} (${progress}). ` +
    'Check read_worker_status first. If a chain is active, report progress and do not launch. ' +
    'Compare read_progress, HANDOFF.md if present, and the original plan with current files and focused checks. ' +
    'Mark only verified work done via update_progress, including work finished after the last recorded stage. ' +
    'Do not redo completed work. If the remaining instructions are verified, request approval once with ' +
    'start_worker_chain for only unfinished stages. Use queue=true only for the original saved queue. ' +
    'Do not invent missing instructions. If blocked, explain what passed, what is missing and the next step.';
}

function ReviewRun({ run }) {
  const { openGitReview } = useStudio();
  return <button className="worker-link" onClick={() => openGitReview({ id: run, title: `Worker changes · ${run.slice(0, 8)}` })}>
    Review changes <ArrowUpRight size={13} /></button>;
}

export function WorkerMessage({ run, status, text }) {
  const { state: { workers }, openWorker } = useStudio();
  const receipt = status === 'starting';
  const match = receipt && !workers?.error && workers?.runs.find(row => row.id === run);
  const label = receipt ? (match ? statuses[match.status] : 'Status unavailable') : statuses[status];
  return <div className={`msg worker-message ${match?.status || status}`}>
    <div className="who">Worker chain · {label}
      <button className="worker-link" onClick={() => openWorker(run)}>Open report <ArrowUpRight size={13} /></button>
    </div>
    <div className="worker-text">{!receipt ? text : activeWorker(match)
      ? `${stageLabel(match)}${match.phase ? ` · ${match.phase}` : ''}` : `Launch receipt · ${run.slice(0, 8)}`}</div>
    {run && ['done', 'failed', 'interrupted', 'stopped'].includes(status) && <ReviewRun run={run} />}
  </div>;
}

export function WorkerSummary() {
  const { state: { workers }, openWorker } = useStudio();
  if (!workers) return null;
  const run = !workers.error && workers.runs[0];
  return <section className="agent-details">
    <div className="agent-line"><h2>Worker chains</h2>
      <button className="agent-progress" onClick={() => openWorker(run?.id)}>{run ? 'Open report' : 'Open Workers'}</button>
    </div>
    {run ? <div className="agent-phase" role="status">
      <span>{run.ended ? 'Last run · ' : ''}{statuses[run.status]} · {stageLabel(run)}</span>
      {!run.queueUnselected && <strong>{run.phase || `${run.results.length} of ${run.labels.length} completed`}</strong>}
    </div> : <p>{workers.error || 'No worker chains for this project yet.'}</p>}
  </section>;
}

function ChainPanel({ run, busy, error }) {
  const { state: { epoch, chat, review, workers }, access, call, notify, markDirty, openWorker, confirm, draft, setDraft, open } = useStudio();
  const full = chat.projectTools && access?.full === true;
  const queueAction = full ? 'Start saved queue' : 'Review saved queue';
  const { id, version, provider, model } = chat;
  const scope = JSON.stringify([id, version, provider, model]);
  const [bound, setBound] = useState('');
  const [steps, setSteps] = useState(['']);
  const [workflow, setWorkflow] = useState(false);
  const [steering, setSteering] = useState({});
  const [pending, setPending] = useState(false);
  const [origin, setOrigin] = useState(null);
  const first = useRef(null);
  const generation = useRef(0);
  const latest = workers.runs?.[0];
  const dirty = !!bound || workflow || !!steering.draft?.text;
  useEffect(() => { markDirty('workers', dirty); }, [markDirty, dirty]);
  const previous = run && run === latest && !run.results.length && workers.runs.find(row =>
    row.results.length && ['failed', 'interrupted'].includes(row.status));
  const recovery = workers.recovery;
  const original = recovery && chat.chats.find(c => c.id === recovery.chat);
  const offered = original && run && run === latest && recovery.run === run.id;
  const source = original && latest && recovery.run === latest.id && original.id === id &&
    latest.provider === provider && latest.model === model
    ? JSON.stringify([epoch, scope, latest.id, latest.revision, latest.status]) : '';
  const retired = !!origin && origin.source !== source;
  const stale = retired || (!!bound && bound !== scope);
  const reason = error || (busy ? 'One chain can run at a time in this project.'
    : chat.busy || chat.pending.length || review.locked ? 'Finish the current chat queue or review first.'
    : !chat.projectTools ? 'Enable project tools in Chat first.'
    : [provider, model].some(value => value?.toLowerCase() === 'auto') ? 'Choose a specific model in Chat to start a chain.'
    : chat.missing || !provider || !model ? 'Set up a chat model first.' : '');
  const disabled = !!reason || pending;
  const chatName = chat.chats.find(c => c.id === id)?.name;
  useEffect(() => {
    // A closed dock can still have a mounted portal when a reply arrives.
    function closed(event) { if (event.detail === 'workers') generation.current++; }
    window.addEventListener('studio:tab-closed', closed);
    return () => { window.removeEventListener('studio:tab-closed', closed); generation.current++; };
  }, [scope, source, run?.id, reason, bound]);
  useEffect(() => { if (origin) first.current?.focus(); }, [origin]);
  useEffect(() => { setWorkflow(false); }, [scope]);
  function edit(next) {
    const dirty = next.some(text => text.length > 0);
    if (!dirty) setOrigin(null);
    setBound(dirty ? bound || scope : '');
    setSteps(next);
  }
  async function recover() {
    if (disabled || bound || !offered || !source) return;
    const ticket = ++generation.current;
    setPending(true);
    try {
      const request = { id, version, provider, model, run: run.id, revision: run.revision, status: run.status };
      const remaining = await call('workers.recover', request);
      if (ticket !== generation.current) return;
      edit(remaining);
      setOrigin({ source, request });
    } catch (error) { if (ticket === generation.current) notify(error.message); }
    finally { setPending(false); }
  }
  async function reviewChain(queue) {
    if (disabled || (!queue && stale)) return;
    setPending(true);
    try {
      const destination = { ...(origin && !queue ? origin.request : { id, version, provider, model }),
        ...(workflow ? { workflow: true } : {}) };
      const launched = queue ? await call('workers.queue', destination)
        : await call(origin ? 'workers.startRecovered' : 'workers.start', {
          ...destination, steps: steps.map(text => text.trim()) });
      if (launched) {
        setWorkflow(false);
        if (!queue) edit(['']);
        openWorker(launched);
      }
    } catch (error) { notify(error.message); }
    finally { setPending(false); }
  }
  const editor = <WorkerSteering run={run} state={steering} update={setSteering} />;
  const report = run && <Report key={run.id} run={run}>
    {run === latest && editor}
    {!busy && ['failed', 'interrupted'].includes(run.status) && <>
      {previous && <button className="tb-btn" data-action="previous-progress" onClick={() => openWorker(previous.id)}>
        Previous progress · {previous.results.length}/{previous.labels.length} · {previous.id.slice(0, 8)}</button>}
      <p>Applied edits remain. Include any handoff a new chain needs; this report won’t be sent.</p>
      <button className="tb-btn" data-action="recover-in-chat" key={'chat-' + scope} disabled={disabled || !!draft || !!bound}
        onClick={() => {
          if (disabled || draft || bound) return;
          setDraft(current => current || recoveryRequest(run));
          open('chat');
        }}>Draft recovery in Chat <ArrowUpRight size={13} /></button>
      <p>{draft || bound ? 'Finish or clear your draft first. It won’t be overwritten.'
        : 'Review and send the draft to have the agent verify progress and propose next steps.'}</p>
      {run.queueUnselected ? <p>Check the saved queue before choosing {queueAction} again.</p> : offered ? <>
        <button className="tb-btn" data-action="recover-chain" key={scope + source}
          disabled={disabled || !!bound || !source} onClick={recover}>Review remaining stages</button>
        {!source ? <p>Return to {original.name} and choose {run.provider} / {run.model}.</p>
          : bound && origin?.source !== source ? <p>Clear your custom draft first. It won’t be overwritten.</p>
          : reason ? <p>{reason}</p>
          : <p>Review from stage {run.results.length + 1} in Custom stages below. Nothing starts yet.</p>}
      </> : <p>Original instructions unavailable here. Enter only the remaining custom stages after checking stage {run.results.length + 1}.
        Only if this project uses a saved queue, choose {queueAction} to start at the first unverified stage.</p>}
    </>}
  </Report>;
  return <>{report}{!run && (!latest || error) && editor}<section className="chain-launch">
    <h2>New chain</h2>
    <p>{chatName} · {provider || 'No provider'} / {model || 'No model'}</p>
    {reason && <p className="chain-warning" role={error ? 'alert' : undefined}>{reason}</p>}
    <div>
      <label className="chain-workflow"><input key={scope} type="checkbox" data-action="launch-workflow"
        aria-describedby="launch-workflow-help" checked={workflow} disabled={pending}
        onChange={event => setWorkflow(event.target.checked)} />Branch &amp; PR per stage</label>
      <p id="launch-workflow-help">{workflowHelp(full)}</p>
    </div>
    <div className="chain-source">
      <h3>Saved project queue</h3>
      <p>Requires <code>scripts/chain/queue.mjs</code>. Custom stages don’t need this file. Start at the first unverified stage, even if blocked. {full ? 'Full gates run without asking.' : 'Suite asks before running a full gate on this computer.'} Only a verified receipt unlocks the next stage.</p>
      <button key={'queue-' + scope + full} className="tb-btn" data-action="review-queue" disabled={disabled}
        onClick={() => reviewChain(true)}><Workflow size={14} /> {queueAction}</button>
    </div>
    <div className="chain-source">
      <h3>Custom stages</h3>
      {origin ? <p>New chain draft. Applied edits remain. Check the remaining work and add any needed context. The previous chain’s handoff is not included.</p>
        : <p>Give each worker a goal and a check. It gets the previous report, not your chat. Drafts stay in this tab.</p>}
      {retired ? <p className="chain-warning">This draft requires its original chat, model and latest report.{' '}
        <button className="tb-btn" disabled={pending} onClick={async () => {
          if (await confirm('Discard the remaining stages draft?')) edit(['']);
        }}>Discard draft</button></p> : steps.map((text, i) => <div className="chain-step" key={i}>
        <label>Stage {i + 1}<textarea aria-label={`Stage ${i + 1}`} ref={i === 0 ? first : null} value={text} rows={2} maxLength={4000}
          disabled={pending} placeholder="What should this worker do and verify?"
          onChange={e => edit(steps.map((step, j) => i === j ? e.target.value : step))} /></label>
        {steps.length > 1 && <button className="icon-action" aria-label={`Remove stage ${i + 1}`} disabled={pending}
          onClick={() => edit(steps.filter((_, j) => i !== j))}><X size={14} /></button>}
      </div>)}
      {stale && !retired && <p className="chain-warning">The chat or model changed. Check the destination above.{' '}
        <button key={'bind-' + scope} className="tb-btn" data-action="bind-chain" disabled={disabled}
          onClick={() => setBound(scope)}>Use this chat</button></p>}
      <div className="chain-actions">
        <button className="tb-btn" data-action="add-stage" disabled={retired || pending || steps.length >= 32}
          onClick={() => edit([...steps, ''])}><Plus size={14} /> Add stage</button>
        <button key={'review-' + scope + full + (origin?.source || '')} className="tb-btn active" data-action="review-chain"
          disabled={disabled || stale || steps.some(text => !text.trim())} onClick={() => reviewChain(false)}>{full ? 'Start chain' : 'Review chain'}</button>
      </div>
    </div>
    <p>{full ? 'Full access starts and changes chains without asking. Model charges may apply.' : 'Nothing starts until you approve the chain in Suite.'} Keep this tab open for edits and commands. Closing a tab does not stop a worker.</p>
  </section></>;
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
      onClick={() => control('resume')}><RotateCcw size={13} /> {run.steering?.phase === 'waiting' ? 'Recheck PR verification' : 'Recheck gate'}</button>}
    <button className="tb-btn chain-stop" data-action="stop-chain" disabled={pending || run.status === 'stopping'}
      onClick={() => control('stop')}><Square size={12} /> Stop chain</button>
  </div>;
}

function Report({ run, children }) {
  const { openGitReview } = useStudio();
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    if (run.ended) return;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [run.ended]);
  const elapsed = Math.max(0, (run.ended || Math.floor(now / 1000)) - run.started);
  const progress = run.queueUnselected ? stageLabel(run) : `${run.results.length}/${run.labels.length} completed`;
  return <article className="chain-report" aria-label="Worker report">
    <div className="chain-line" role="status"><h2>{statuses[run.status]} · {progress}</h2>
      <span>{Math.floor(elapsed / 60)}m {elapsed % 60}s</span></div>
    {!run.queueUnselected && <progress value={run.results.length} max={run.labels.length} aria-label="Stages completed" />}
    <p>{run.provider} / {run.model} · {run.id.slice(0, 8)}</p>
    {activeWorker(run) && <>
      {!run.queueUnselected && <p>{stageLabel(run)}{run.phase && ` · ${run.phase}`}</p>}
      <Controls key={run.revision} run={run} /></>}
    {run.detail && <p className="chain-warning worker-text">{run.detail}</p>}
    {children}
    <WorkerChecklist key={`stage-${run.results.length}`} run={run} index={run.results.length} />
    {!run.queueUnselected && <ol className="chain-stages">{run.labels.map((label, i) => <li key={i} aria-current={activeWorker(run) && i === run.results.length ? 'step' : undefined}>
      {run.results[i] ? <details><summary><Check size={13} /> {label}</summary><div className="worker-text">{run.results[i]}</div></details> : label}
      {run.results[i] && <WorkerChecklist run={run} index={i} showLabel={false} />}
    </li>)}</ol>}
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
  const live = activeWorker(runs[0]) ? runs[0] : null;
  const scroll = useRef(null);
  useEffect(() => { if (scroll.current) scroll.current.scrollTop = 0; }, [run?.id]);
  return <div className="panel-body suite-workers">
    <header className="chain-line"><h2>Worker chains</h2>
      <button className="icon-action" onClick={() => open('chat')}>Open chat <ArrowUpRight size={14} /></button></header>
    {project && workers && <div className="chain-current">
      <div role="status">{workers.error ? 'Status unavailable' : !live ? 'No active chain in this project' : <>
        <strong>Current chain · {live.id.slice(0, 8)}</strong>
        <span title={liveLabel(live)}>{liveLabel(live)}</span>
      </>}</div>
      {live && run !== live && <button className="tb-btn" data-action="view-current" onClick={() => openWorker()}>
        View current chain <ArrowUpRight size={13} /></button>}
    </div>}
    <div className="chain-scroll" ref={scroll}>
      {!project ? <button className="tb-btn" onClick={pick}>Open a trusted folder</button>
        : !workers ? <p role="alert">Workers unavailable in this build.</p> : <>
          {runs.length > 0 && <label className="chain-history">{run === live ? 'Recent chains' : 'Run history'}
            <select value={run?.id || ''} onChange={e => openWorker(e.target.value)}>
              {!run && <option disabled value="">Report no longer available</option>}
              {runs.map(item => <option value={item.id} key={item.id}>
                {statuses[item.status]} · {item.queueUnselected ? 'Saved queue' : item.labels[item === live ? item.results.length : 0]} · {item.id.slice(0, 8)}
              </option>)}
            </select></label>}
          {!workers.error && workerId && !run && <p>This report is no longer in the project’s recent history.</p>}
          <ChainPanel run={run} busy={!!live} error={workers.error} />
        </>}
    </div>
  </div>;
}
