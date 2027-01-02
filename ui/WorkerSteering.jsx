import React, { useEffect, useRef, useState } from 'react';
import { useStudio } from './bridge.js';

export const workflowHelp = full => 'Start from clean main. ' +
  (full ? 'Full access lets Suite publish a branch and PR for each stage without asking. '
    : 'With your approval, Suite publishes a branch and PR for each stage. ') +
  'Suite merges only after diff review, required checks and approvals, then verifies main before continuing. No automatic overrides.';

const modes = { append: 'Add instruction', remaining: 'All remaining stages', replace: 'Replace stage' };

// Only the selected journal head gets this editor. Keep the draft and the request
// in ChainPanel, which survives a change of report, revision or availability.
export default function WorkerSteering({ run, state, update }) {
  const { call, state: { chat, review }, access } = useStudio();
  const { draft, reply } = state;
  const { id, revision, steering, status } = run || {};
  const [open, setOpen] = useState(!!draft?.text);
  const active = useRef(null);
  const current = (run?.results.length || 0) + 1;
  const last = run?.labels.length || 0;
  const next = steering?.nextStage ?? (status === 'paused' ? current : current + 1);
  const first = status !== 'gate' && steering?.accepting === true ? current : current + 1;
  const supported = run && !run.ended && !run.queueUnselected && steering &&
    ['running', 'pausing', 'paused', 'gate'].includes(status) && Number.isSafeInteger(revision) && revision >= 0;
  const canReplace = stage => steering?.queue === false && stage >= next;
  const valid = (stage, mode) => supported && Number.isInteger(stage) && stage >= first && stage <= last &&
    Object.hasOwn(modes, mode) && (mode !== 'replace' || canReplace(stage));
  const same = draft && draft.run === id && valid(draft.stage, draft.mode);
  const bound = same && draft.revision === revision;
  // Even before the first keystroke, a chosen future stage must not silently
  // turn into an instruction for a different stage when the worker advances.
  const stale = draft && !bound && (draft.text || (supported && draft.run === id));
  const { stage, mode, text } = bound ? draft : { stage: first, mode: 'append', text: '' };
  const count = Array.from(text).length;
  const invalid = count > 4000 || /[\p{C}\p{Z}]/u.test(text.replace(/[ \n\t]/g, ''));
  const notice = reply?.run === id ? reply : null;
  const waiting = notice?.ok && notice.revision > revision;
  const locked = !!(reply?.pending || waiting);
  const reason = review.locked ? 'Finish the current review before sending changes.'
    : !chat.projectTools ? 'Enable project tools in Chat before sending changes.' : '';
  const blocked = locked || stale || !!reason || !valid(stage, mode) || invalid || !text.trim();
  const workflowBlocked = locked || stale || !!reason || !supported || next < first || next > last || !!steering.phase;

  // Invalidate retained callbacks as well as remounting the DOM action for a
  // different target. Claim this render synchronously, before awaiting the host.
  useEffect(() => {
    active.current = send;
    function closed(event) { if (event.detail === 'workers') active.current = null; }
    window.addEventListener('studio:tab-closed', closed);
    return () => { window.removeEventListener('studio:tab-closed', closed); active.current = null; };
  });
  function edit(changes) {
    if (active.current !== send || locked) return;
    const value = changes && { run: id, revision, stage, mode, text, ...changes };
    const cleared = value && !value.text && value.stage === first && value.mode === 'append';
    update({ reply: reply?.ok ? reply : null, draft: cleared ? null : value });
  }
  async function send(workflow) {
    if (active.current !== send || (workflow ? workflowBlocked : blocked)) return;
    active.current = null;
    const args = { run: id, revision, stage: workflow ? next : stage, mode: workflow ? 'workflow' : mode,
      text: workflow ? '' : text, enabled: workflow ? !steering.workflow : false };
    const request = { run: id, pending: true };
    update({ draft, reply: request });
    let result;
    try {
      const receipt = await call('workers.steer', args);
      if (receipt?.ok === false && receipt.message) throw new Error(receipt.message);
      if (receipt?.ok !== true || receipt.mode !== args.mode || receipt.stage !== args.stage ||
          !Number.isSafeInteger(receipt.revision) || receipt.revision <= revision || typeof receipt.message !== 'string' ||
          !receipt.message.trim()) throw new Error('Change not confirmed. Check the current chain.');
      result = { run: id, ok: true, stage: receipt.stage, revision: receipt.revision, message: receipt.message };
    } catch (error) { result = { run: id, ok: false, message: error?.message || 'Change not confirmed. Check the current chain.' }; }
    update(previous => previous.reply !== request ? previous : {
      reply: result, draft: result.ok && !workflow && previous.draft === draft ? null : previous.draft,
    });
  }

  const discard = <button className="tb-btn" data-action="steer-discard" disabled={locked}
    onClick={() => edit(null)}>Discard edit</button>;
  return <>
    {notice && <p className={notice.ok || notice.pending ? 'chain-receipt' : 'chain-warning'} role={notice.ok === false ? 'alert' : 'status'}>
      {notice.pending ? 'Sending change…' : <>{notice.ok && `Stage ${notice.stage} · `}{notice.message}
        {waiting && ' Waiting for updated status…'}</>}</p>}
    {supported && <div className="chain-edit-status" role="status">
      <p>{steering.pending} pending · {steering.delivered} delivered · Branch &amp; PR per stage: {steering.workflow ? `from stage ${steering.workflowFrom}` : 'off'}
        {steering.phase && ` · Git: ${steering.phase}`}</p>
      {steering.pr && <p>PR: <code><bdi>{steering.pr}</bdi></code></p>}
    </div>}
    {stale ? <div className="chain-edit">
      <p role="alert" className="chain-warning">Stale draft · {draft.run.slice(0, 8)} · Stage {draft.stage} · {modes[draft.mode]}.
        {same ? ' The chain changed. Review the stage before rebinding.' : ' This target is no longer available.'}</p>
      {same && <p>Stage {draft.stage} now: <bdi>{run.labels[draft.stage - 1]}</bdi></p>}
      {draft.text && <textarea aria-label="Stale instruction" data-action="steer-text" value={draft.text} readOnly rows={2} />}
      <div className="chain-actions">
        {same && <button key={revision} className="tb-btn" data-action="steer-rebind" disabled={locked}
          onClick={() => { edit({ ...draft, revision }); setOpen(true); }}>Rebind to stage {draft.stage}</button>}
        {discard}
      </div>
    </div> : supported && first <= last ? <details className="chain-steering" open={open} onToggle={event => setOpen(event.currentTarget.open)}>
      <summary>Edit chain{draft?.text ? ' · Unsaved instruction' : ''}</summary>
      <div className="chain-edit" key={revision}>
        {reason && <p className="chain-warning">{reason}</p>}
        <div className="chain-fields">
          <label>Target stage<select data-action="steer-stage" value={stage} disabled={locked}
            onChange={event => edit({ stage: Number(event.target.value) })}>
            {run.labels.map((label, i) => i + 1 >= current && <option key={i} value={i + 1} disabled={!valid(i + 1, mode)}>
              {i + 1}{i + 1 < next ? ' (current)' : ''} · {label}</option>)}
          </select></label>
          <label>Change<select data-action="steer-mode" value={mode} disabled={locked}
            onChange={event => edit({ mode: event.target.value })}>
            {Object.entries(modes).map(([value, name]) => <option key={value} value={value}
              disabled={!valid(stage, value) || (value === 'replace' && mode !== value && !!text)}>{name}</option>)}
          </select></label>
        </div>
        <label>{mode === 'replace' ? 'Complete replacement' : 'Additional instruction'}
          <textarea data-action="steer-text" rows={2} disabled={locked} value={text} aria-describedby="chain-edit-help chain-edit-count"
            aria-invalid={invalid} onChange={event => edit({ text: event.target.value })} /></label>
        <p id="chain-edit-help">{mode === 'replace' ? 'Type the full stage, not just a change. The title may be shortened.'
          : <>{mode === 'remaining' && `Adds this to every stage from stage ${stage} onward. `}
            This won’t interrupt work in progress. Delivery is at the next safe checkpoint or next turn, never retroactively.
            {steering.queue ? ' Queue assignments cannot be replaced.' : ' Only unstarted custom stages can be replaced.'}</>}</p>
        <div className="chain-actions">
          <button className="tb-btn active" data-action="steer-submit" key={`${mode}-${stage}`} disabled={blocked}
            onClick={() => send(false)}>{mode === 'replace' ? 'Replace stage' : mode === 'remaining' ? 'Apply from stage' : 'Add to stage'} {stage}</button>
          {text && discard}
          <p id="chain-edit-count" className={invalid ? 'chain-warning' : ''}>{count}/4000{invalid && ' · Use up to 4,000 plain text characters.'}</p>
        </div>
        <div className="chain-workflow-edit">
          <h3>Branch &amp; PR per stage</h3>
          <p id="chain-workflow-help">{steering.phase ? 'Wait for the current Git step to finish before changing the workflow.'
            : next > last ? 'No unstarted stages left.' : next < first ? 'The next stage is closed for edits.' : workflowHelp(chat.projectTools && access?.full)}</p>
          <button className="tb-btn" data-action="steer-workflow" aria-describedby="chain-workflow-help"
            key={`${next}-${steering.workflow}`} disabled={workflowBlocked} onClick={() => send(true)}>
            {steering.workflow ? 'Disable' : 'Enable'}{next <= last ? ` from stage ${next}` : ' workflow'}</button>
        </div>
      </div>
    </details> : supported ? <p>No stages are open for edits.</p>
      : run && !run.ended && !steering && <p>Live edits are unavailable for this chain.</p>}
  </>;
}
