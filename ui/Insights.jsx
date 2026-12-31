import React, { useEffect, useRef, useState } from 'react';
import { Check, ChevronRight, Database, FolderOpen, Pencil, RefreshCw, Save, Search, X } from 'lucide-react';
import { useStudio } from './bridge.js';
import { sharedFile } from './Mission.jsx';
import './insights.css';

const buckets = { input: 'Fresh input', output: 'Output', cache_read: 'Cache read', cache_write: 'Cache write' };
const periodLabel = days => days === 1 ? 'Today' : `Last ${days} days`;

function Breakdown({ stats }) {
  return <div className="du-breakdown">
    {Object.entries(buckets).map(([field, label]) => <span key={field}>{label} <b>{stats.buckets[field]}</b></span>)}
    <span>Aux calls <b>{stats.auxCalls}</b></span>
  </div>;
}

function AmountFields({ labels, values, listed, button, disabled, onApply }) {
  return <form className="du-fields" autoComplete="off" onSubmit={event => {
    event.preventDefault();
    if (!disabled) onApply(Object.fromEntries(new FormData(event.currentTarget)));
  }}>
    {Object.entries(labels).map(([key, label]) => <label key={key}>{label}{listed && ' ($/1M)'}
      <input name={key} aria-label={label} inputMode="decimal" defaultValue={values[key] ?? ''}
        placeholder={listed?.[key] ?? '—'} readOnly={disabled} />
      {listed?.[key] != null && <span>Listed: ${listed[key]}</span>}
    </label>)}
    <button disabled={disabled}>{button}</button>
  </form>;
}

function ModelUsage({ row, busy, request }) {
  const { model, provider, manual, listed } = row;
  const hasListed = Object.keys(listed).length > 0;
  return <article className="du-model">
    <div className="du-line"><strong>{model || 'Unknown model'}</strong><b>{row.cost}</b></div>
    <div className="du-note">{provider || 'Unknown provider'} · {row.calls} calls · {row.tokens} tokens</div>
    {row.equivalent && <div className="du-note">Included usage · API equivalent {row.equivalent}</div>}
    <Breakdown stats={row} />
    {row.needsRates ? <details>
      <summary>{Object.keys(manual).length ? 'Edit estimate' : hasListed ? 'View or override rates' : 'Set rates manually'}</summary>
      <p className="du-note">Enter prices in USD per million tokens, not token counts. Blank uses the listed rate. Recorded amounts take precedence.</p>
      <AmountFields key={JSON.stringify(manual)} labels={buckets} values={manual} listed={listed} button="Apply rates" disabled={busy}
        onApply={rates => request('usage.rates', { provider, model, rates })} />
      {Object.keys(manual).length > 0 && <button className="du-reset" disabled={busy}
        onClick={() => request('usage.rates', { provider, model, rates: {} })}>Reset manual rates</button>}
    </details> : hasListed && <details>
      <summary>Listed rates</summary>
      <div className="du-breakdown">USD per million tokens
        {Object.entries(listed).map(([key, value]) => <span key={key}>{buckets[key]} <b>${value}</b></span>)}
      </div>
    </details>}
  </article>;
}

function DailyTokens({ days, stale }) {
  return <>
    <h3>Daily tokens</h3>
    <div className="du-days">{days.map((row, i) => <details key={row.day}>
      <summary className="du-day" title={`${row.day} · ${row.calls} calls · ${row.tokens} tokens · ${row.cost}`}>
        <span><ChevronRight size={12} />{i || stale ? row.day.slice(5) : 'Today'}</span>
        <span className="du-track" aria-hidden="true"><i style={{ width: `${row.percent}%` }} /></span>
        <b>{row.tokens}</b><span>{row.cost}</span>
      </summary>
      <div className="du-detail">
        {row.day} · {row.calls} calls · {row.cost}{row.equivalent && ` · API equivalent ${row.equivalent}`}
        <Breakdown stats={row} />
      </div>
    </details>)}</div>
  </>;
}

function UsageReport({ report, busy, request }) {
  const { total, period, days, models, stale, alert, updated } = report;
  const [limit, setLimit] = useState(50);
  return <>
    {stale && <p className="du-message">This snapshot is from a previous day. Refresh for current totals and alerts.</p>}
    {alert && <p className={`du-message ${alert === 'Limit' ? 'limit' : 'warn'}`} role="alert">
      Daily {alert.toLowerCase()} reached · {days[0].cost} today. Alerts don’t stop calls.
    </p>}
    {!models.length ? <p className="du-message">No recorded usage in this period. {period < 30
      ? 'Try a longer period or refresh after a call.' : 'Refresh after a call.'}</p> : <>
      <div className="du-metrics">
        <div><span>Total tokens</span><b>{total.tokens}</b></div>
        <div><span>API calls</span><b>{total.calls}</b></div>
        <div><span>Cost · USD</span><b>{total.cost}</b></div>
        {total.equivalent && <div><span>Included · API equivalent</span><b>{total.equivalent}</b></div>}
      </div>
      {report.canFind && <p className="du-note">{updated
        ? `models.dev · ${updated} · Base token prices, not historical or tiered rates.`
        : 'Find prices downloads the public models.dev catalog. Matching and calculations stay on this device.'}</p>}
      {total.equivalent && <p className="du-note">Subscription equivalents are excluded from costs and alerts.</p>}
      <Breakdown stats={total} />
      {total.unknown && <p className="du-note">Unknown amounts are excluded, not counted as free. {models.some(m => m.needsRates) && 'Find prices or set rates by model below.'}</p>}
      {total.estimated && <p className="du-note">≈ includes estimates, not a provider invoice.</p>}
      {total.incomplete && <p className="du-note">A + marks an incomplete count. A dash means the count is unavailable.</p>}
      {period > 1 && <DailyTokens days={days} stale={stale} />}
      <h3>By model · {period === 1 ? days[0].day : `${period} days`}</h3>
      {models.slice(0, limit).map(row => <ModelUsage key={JSON.stringify([row.provider, row.model])} row={row}
        busy={busy} request={request} />)}
      {limit < models.length && <button onClick={() => setLimit(limit + 50)}>Show more models ({models.length - limit} remaining)</button>}
    </>}
    <details className="du-budget">
      <summary>Daily alerts · {days[0].cost} {stale ? days[0].day : 'today'}</summary>
      <p className="du-note">Visual only, based on known USD costs. Blank or 0 disables a threshold. Rates and alerts last until you close Usage.</p>
      <AmountFields labels={{ warn: 'Warn at $', limit: 'Limit at $' }} values={report} button="Set alerts"
        disabled={busy} onApply={args => request('usage.alerts', args)} />
    </details>
  </>;
}

export function Usage() {
  const { call, notify } = useStudio();
  return <UsagePanel call={call} notify={notify} />;
}

// Cached tabs stay mounted. Typing in Chat shouldn't redraw a whole report.
const UsagePanel = React.memo(function UsagePanel({ call, notify }) {
  const [period, setPeriod] = useState(7);
  const [report, setReport] = useState(null);
  const [busy, setBusy] = useState(false);
  const [finding, setFinding] = useState(false);
  const [error, setError] = useState('');
  const generation = useRef(0);
  const started = useRef(false);

  useEffect(() => {
    // A cached dock portal may outlive its tab for a frame. Moving or hiding
    // the tab must not drop its snapshot; closing it must retire even a slow GET.
    function release() {
      generation.current++;
      if (!started.current) return;
      started.current = false;
      call('usage.close').catch(err => {
        if (err.message !== 'The project changed.') notify(err.message);
      });
    }
    function closed(event) {
      if (event.detail !== 'usage') return;
      release();
      setReport(null);
      setPeriod(7);
      setBusy(false);
      setFinding(false);
      setError('');
    }
    window.addEventListener('studio:tab-closed', closed);
    return () => { window.removeEventListener('studio:tab-closed', closed); release(); };
  }, []);

  function failed(err) {
    setError(err.message);
    notify(err.message);
  }

  async function request(name, args = {}) {
    if (name === 'usage.load') {
      started.current = true;
      generation.current++;
      setFinding(false);
    }
    const id = generation.current;
    setBusy(true);
    setError('');
    try {
      const data = await call(name, args);
      if (generation.current !== id) return;
      setReport(data);
      setPeriod(data.period);
      if (name === 'usage.rates') notify('Rates applied to unpriced usage.');
      if (name === 'usage.alerts') notify('Daily alerts updated.');
    } catch (err) {
      if (generation.current !== id) return;
      if (name === 'usage.load') setReport(null);
      failed(err);
    } finally {
      if (generation.current === id) setBusy(false);
    }
  }

  async function findPrices() {
    const id = generation.current;
    setFinding(true);
    setError('');
    try {
      await call('usage.prices');
      // Recompute against the latest period and overrides, not those at click time.
      if (generation.current === id) await request('usage.report');
    } catch (err) {
      if (generation.current === id) failed(err);
    } finally {
      if (generation.current === id) setFinding(false);
    }
  }

  return <div className="panel-body dt-usage">
    <div className="du-scroll">
      <div className="du-line">
        <h2>Profile usage</h2>
        <div className="du-actions">
          {report && <button className="du-find" disabled={finding || busy || !report.canFind} onClick={findPrices}
            title="Download the public models.dev catalog and recalculate locally. No usage data is sent.">
            {finding ? 'Finding prices…' : 'Find prices'}
          </button>}
          <select aria-label="Usage period" value={period} disabled={busy} onChange={event => {
            const next = Number(event.target.value);
            if (report) request('usage.report', { period: next });
            else setPeriod(next);
          }}>
            {[1, 7, 14, 30].map(days => <option key={days} value={days}>{periodLabel(days)}</option>)}
          </select>
          {report ? <button title="Refresh usage" aria-label="Refresh usage" disabled={busy}
            onClick={() => request('usage.load', { period })}><RefreshCw size={14} /></button>
            : <button className="du-find" disabled={busy} onClick={() => request('usage.load', { period })}>
              <Database size={14} />Load usage
            </button>}
        </div>
      </div>
      <div className="du-note" role="status">{busy ? 'Updating usage…' : report
        ? `usage.db · ${report.days.at(-1).day} – ${report.asOf} local` : 'Selected Devtonic profile'}</div>
      <div className="du-note">All projects · Local turn completion date</div>
      {error && <p className="du-message" role="alert">{error}</p>}
      {report ? <UsageReport report={report} busy={busy} request={request} />
        : !error && <p className="du-message">Load usage reads this profile’s local Chat and Review counters. No messages, credentials or project paths are stored in usage.db.</p>}
    </div>
  </div>;
});

// Map to source indices before filtering. Identical titles are distinct tasks;
// neither sorting nor searching may change the order sent to Backlog.save.
function taskView(items, order, hideDone, search) {
  const query = search.trim().toLowerCase();
  const done = items.filter(item => item.done).length;
  const rows = items.map((item, index) => ({ item, index }))
    .filter(({ item }) => !(hideDone && item.done) && item.title.toLowerCase().includes(query));
  if (order !== 'original') {
    const direction = order === 'open' ? 1 : -1;
    rows.sort((a, b) => direction * (Number(a.item.done) - Number(b.item.done)));
  }
  return { rows, done, percent: items.length ? Math.round(done * 100 / items.length) : 0 };
}

function hasChanges(saved, { items, title, edit }) {
  return !!saved && (!!title || (edit !== null && items[edit.index].title !== edit.title) ||
    items.length !== saved.items.length || items.some((item, i) =>
      item.title !== saved.items[i].title || item.done !== saved.items[i].done || item.index !== saved.items[i].index));
}

export function progressChanged(saved, revision, observed) {
  if (saved?.hasSuite && saved.source !== sharedFile) return false;
  return observed !== revision && saved?.revision !== revision && (!!revision || saved?.source === sharedFile);
}

export function Progress() {
  const { state, call, notify, confirm, pick, markDirty, markWriting, mission } = useStudio();
  const [session, setSession] = useState(0);
  const operation = useRef(null);
  useEffect(() => {
    function closed(event) {
      if (event.detail !== 'progress') return;
      operation.current = null;
      // Do not revive a discarded draft if rc-dock reuses this portal.
      setSession(previous => previous + 1);
    }
    window.addEventListener('studio:tab-closed', closed);
    return () => window.removeEventListener('studio:tab-closed', closed);
  }, []);
  return <ProgressPanel key={session} operation={operation} project={state.project} locked={state.review.locked}
    tasksRevision={mission.doc?.source === sharedFile ? mission.doc.tasksRevision : null}
    call={call} notify={notify} confirm={confirm} pick={pick} markDirty={markDirty} markWriting={markWriting} />;
}

const ProgressPanel = React.memo(function ProgressPanel({
  operation, project, locked, tasksRevision, call, notify, confirm, pick, markDirty, markWriting,
}) {
  const [saved, setSaved] = useState(null);
  const [draft, setDraft] = useState({ items: [], title: '', edit: null });
  const [order, setOrder] = useState('original');
  const [hideDone, setHideDone] = useState(false);
  const [search, setSearch] = useState('');
  const [pending, setPending] = useState('');
  const [error, setError] = useState('');
  const panel = useRef(null);
  const addInput = useRef(null);
  const { items, title, edit } = draft;
  const changed = hasChanges(saved, draft);
  const busy = !!pending;
  const editing = edit !== null;
  const suite = saved?.hasSuite && saved.source !== sharedFile;
  const createShared = saved?.createShared === true;
  const observed = useRef(tasksRevision);
  const failedLoad = useRef();
  const needsReload = progressChanged(saved, tasksRevision, observed.current);
  const { rows, done, percent } = taskView(items, order, hideDone, search);

  useEffect(() => {
    if (!project) return;
    const frame = requestAnimationFrame(() => {
      if (panel.current?.isConnected) reload();
    });
    return () => { cancelAnimationFrame(frame); operation.current = null; };
  }, [project]);

  useEffect(() => {
    if (!project || changed || editing || busy) return;
    const refresh = () => reload();
    window.addEventListener('focus', refresh);
    return () => window.removeEventListener('focus', refresh);
  }, [project, changed, editing, busy, saved, tasksRevision]);

  // A scan or Agent edit can land while the panel is loading or being edited.
  // Never replace a draft or switch away from an explicitly opened Suite backlog.
  useEffect(() => {
    // Mission can catch up with a manual Progress save after it is installed.
    // Remember that match so an external revert to the old revision is visible.
    if (tasksRevision && saved?.revision === tasksRevision) observed.current = tasksRevision;
    if (failedLoad.current !== tasksRevision) failedLoad.current = undefined;
    if (!needsReload || busy || editing || changed || failedLoad.current === tasksRevision) return;
    reload(false);
  }, [tasksRevision, saved, needsReload, busy, editing, changed]);

  function change(patch) {
    const next = { ...draft, ...patch };
    markDirty('progress', hasChanges(saved, next));
    setDraft(next);
    setError('');
  }

  async function run(name, args, accept, question) {
    if (operation.current || !project) return;
    const ticket = operation.current = {};
    setPending(name || 'confirm');
    if (name === 'progress.save') markWriting('progress', true);
    try {
      if (question && !await confirm(question)) return;
      if (operation.current !== ticket) return;
      const result = name ? await call(name, args) : null;
      if (operation.current === ticket) accept(result);
    } catch (err) {
      if (operation.current !== ticket) return;
      // Don't loop on a bad file. Focus, manual reload or the next revision can retry.
      if (name === 'progress.load') failedLoad.current = tasksRevision;
      setError(err.message);
      notify(err.message);
    } finally {
      if (name === 'progress.save') markWriting('progress', false);
      if (operation.current === ticket) {
        operation.current = null;
        setPending('');
      }
    }
  }

  function install(result) {
    observed.current = tasksRevision;
    failedLoad.current = undefined;
    setSaved(result);
    setDraft({ items: result.items, title: '', edit: null });
    setError('');
    markDirty('progress', false);
  }

  function reload(standalone = suite) {
    run('progress.load', standalone ? { source: 'suite' } : {}, install,
      changed && 'Discard unsaved progress and pending titles, then reload from disk?');
  }

  function save() {
    if (!changed || busy) return;
    if (locked) return notify('Finish or cancel the current review before saving.');
    if (title || editing) {
      notify('Finish editing or clear the pending title before saving.');
      return;
    }
    run('progress.save', { revision: saved.revision, items, ...(createShared && { createShared }) }, result => {
      install(result);
      if (result.source === sharedFile) window.dispatchEvent(new Event('studio:backlog-saved'));
      else window.dispatchEvent(new CustomEvent('studio:reload-file', { detail: { path: result.source } }));
    });
  }

  function submitTitle(event) {
    event.preventDefault();
    const text = (editing ? edit.title : title).trim();
    if (!text || busy) return;
    if (!editing && items.length >= saved.maxItems) {
      notify('Progress supports up to 1,000 tasks.');
      return;
    }
    run('progress.title', { title: text }, result => {
      if (editing) {
        change({ items: items.map((row, i) => i === edit.index ? { ...row, title: result.title } : row), edit: null });
      } else {
        change({ items: [...items, { title: result.title, done: false }], title: '' });
        addInput.current?.focus();
      }
    });
  }

  function remove(index) {
    run(null, null, () => change({ items: items.filter((_, i) => i !== index) }), 'Remove this task from project progress?');
  }

  if (!project) return <div className="panel-body dt-progress">
    <div className="prog-start">
      <p>Open a project folder to track tasks.</p>
      <button className="tb-btn" onClick={pick}><FolderOpen size={14} />Open folder</button>
    </div>
  </div>;

  return <div className="panel-body dt-progress" ref={panel} onKeyDown={event => {
    if (event.defaultPrevented || event.altKey || event.nativeEvent.isComposing) return;
    if ((event.ctrlKey || event.metaKey) && !event.shiftKey && event.key.toLowerCase() === 's') {
      event.preventDefault();
      event.stopPropagation();
      save();
    }
  }}>
    <div className="prog-wrap">
      <div className="prog-head">
        <span role="status">{pending === 'progress.save' ? 'Saving…' : pending === 'progress.load' ? 'Loading tasks…'
          : changed ? 'Unsaved changes' : saved?.exists ? 'Saved' : 'Project progress'}</span>
        <button className="icon-action" title="Reload progress" aria-label="Reload progress" disabled={busy} onClick={() => reload()}><RefreshCw size={14} /></button>
        <button className="tb-btn" onClick={save} disabled={busy || !changed || !!title || editing || locked}
          title={locked ? 'Finish the current review first' : title || editing
            ? 'Finish or clear the pending title first' : `Save ${createShared ? sharedFile : saved?.source || 'progress'}`}><Save size={14} />Save</button>
      </div>
      {error && <div role="alert">{error}</div>}
      {changed && needsReload
        && <div role="alert">Progress changed on disk. Copy your edits before reloading.</div>}
      {saved && <>
        <div className="prog-bar-outer" role="progressbar" aria-label="Completed tasks" aria-valuenow={percent}>
          <div className="prog-bar-inner" style={{ width: `${percent}%` }} />
        </div>
        <div className="prog-label" aria-live="polite">{done}/{items.length} complete · {percent}%
          {rows.length < items.length && ` · ${items.length - rows.length} hidden`}</div>
        <div className="task-controls">
          <label className="task-search"><Search size={14} />
            <input type="search" placeholder="Search tasks…" aria-label="Search tasks" value={search}
              disabled={editing} onChange={event => setSearch(event.target.value)} />
          </label>
          <label><input type="checkbox" checked={hideDone} disabled={editing}
            onChange={event => setHideDone(event.target.checked)} />Hide completed</label>
          <select aria-label="Sort tasks" value={order} onChange={event => setOrder(event.target.value)}>
            <option value="original">Original order</option>
            <option value="open">Unfinished first</option>
            <option value="done">Completed first</option>
          </select>
        </div>
        <div className="prog-list">
          {!rows.length && <div className="task-empty">{!items.length ? 'No tasks yet. Add the first one below.'
            : search.trim() ? 'No tasks match the current filters.' : 'All tasks complete. Uncheck Hide completed to see them.'}</div>}
          {rows.map(({ item, index }) => edit?.index === index
            ? <form key={index} className="todo-row todo-edit" onSubmit={submitTitle}>
              <input aria-label="Edit task" autoFocus value={edit.title} readOnly={busy} autoComplete="off"
                onChange={event => change({ edit: { index, title: event.target.value } })}
                onKeyDown={event => { if (event.key === 'Escape' && !busy) change({ edit: null }); }} />
              <button className="icon-action" aria-label="Apply title" title="Apply title" disabled={busy || !edit.title.trim()}><Check size={14} /></button>
              <button className="icon-action" type="button" aria-label="Cancel edit" title="Cancel edit" disabled={busy}
                onClick={() => change({ edit: null })}><X size={14} /></button>
            </form>
            : <div key={index} className={`todo-row ${item.done ? 'done' : ''}`}>
              <button className="todo-check" role="checkbox" aria-checked={item.done} aria-label={item.title} disabled={busy || editing}
                onClick={() => change({ items: items.map((row, i) => i === index ? { ...row, done: !row.done } : row) })}>
                {item.done && <Check size={13} strokeWidth={3} />}
              </button>
              <span className="todo-text">{item.title}</span>
              <button className="icon-action" title="Edit task" aria-label={`Edit ${item.title}`} disabled={busy || editing}
                onClick={() => change({ edit: { index, title: item.title } })}><Pencil size={14} /></button>
              <button className="icon-action todo-del" title="Remove task" aria-label={`Remove ${item.title}`} disabled={busy || editing}
                onClick={() => remove(index)}><X size={14} /></button>
            </div>)}
        </div>
        <form className="todo-add" onSubmit={submitTitle}>
          <input ref={addInput} aria-label="New task" value={title} readOnly={busy || editing} autoComplete="off"
            placeholder="Add task…" onChange={event => change({ title: event.target.value })} />
          <button className="send-btn" disabled={busy || editing || !title.trim()}>Add</button>
        </form>
        <div className="prog-file">{createShared ? `Save creates ${sharedFile} in this folder` : `${saved.source} · Save writes to this project only`}
          {saved.hasSuite && <button className="tb-btn" disabled={busy} onClick={() => reload(!suite)}>
            {suite ? 'Open shared tasks' : 'Open Suite-only tasks'}
          </button>}
        </div>
      </>}
    </div>
  </div>;
});
