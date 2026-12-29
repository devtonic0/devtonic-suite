import React, { createContext, useContext, useEffect, useMemo, useRef, useState } from 'react';
import { CircleArrowDown, RefreshCw, RotateCw } from 'lucide-react';
import { useStudio } from './bridge.js';
import './app-updates.css';

export const UpdateContext = createContext({});
const active = phase => phase === 'checking' || phase === 'downloading';

// One poller per window, independent of the dock's cached Settings tab. A late
// status reply must never undo the result of a more recent user action.
export function createUpdateMonitor(call, publish) {
  let status, timer, visible = false, pending = false, sequence = 0;
  async function run(action) {
    if (pending) return;
    clearTimeout(timer);
    const id = ++sequence;
    pending = action !== 'status';
    if (pending) publish({ status, pending });
    try {
      const next = await call('app.updates', { action });
      if (id !== sequence) return;
      if (typeof next?.current !== 'string' || typeof next.enabled !== 'boolean') throw Error();
      status = next;
    } catch {
      if (id !== sequence) return;
      status = { current: status?.current, enabled: status?.enabled, phase: 'error',
        message: action === 'status' ? 'Update status unavailable.' : 'Could not complete the update request. Try again.' };
    }
    pending = false;
    publish({ status, pending });
    const busy = active(status.phase);
    timer = setTimeout(() => run('status'), visible && busy ? 1000 : visible || busy ? 5000 : 30_000);
  }
  return {
    run,
    watch(open) { visible = open; return run('status'); },
    stop() { clearTimeout(timer); sequence++; pending = false; },
  };
}

// Survive project switches in this window, not a new version or app launch.
let snoozed = '';
const ready = status => status?.phase === 'ready' && status.enabled && !!status.version;

export function UpdateProvider({ settingsOpen, children }) {
  const { call, state, dirty, writing } = useStudio();
  const card = useRef(null);
  const [view, setView] = useState({});
  const [dismissed, setDismissed] = useState(snoozed);
  const [restarting, setRestarting] = useState(false);
  const [failure, setFailure] = useState('');
  const monitor = useMemo(() => createUpdateMonitor(call, setView), [call]);
  useEffect(() => () => monitor.stop(), [monitor]);
  useEffect(() => { monitor.watch(settingsOpen); }, [monitor, settingsOpen]);
  useEffect(() => { setFailure(''); }, [view.status?.version]);
  const blocker = state.chat.busy || state.chat.pending.length || state.review.locked
    ? 'Finish the chat, queue or review first.' : state.workspace.warning || Object.values(dirty).some(Boolean)
      || Object.values(writing).some(Boolean) ? 'Save your changes before restarting.' : '';
  function later() { snoozed = view.status.version; setDismissed(snoozed); }
  async function restart() {
    if (!ready(view.status) || view.pending || restarting || blocker) return;
    setRestarting(true);
    setFailure('');
    try { await call('app.restart', { version: view.status.version }); }
    catch (error) { setFailure(error.message); monitor.run('status'); }
    finally { setRestarting(false); }
  }
  return <UpdateContext.Provider value={{ ...view, card, run: monitor.run, dismissed, later, blocker,
    restart, restarting, failure }}>{children}<UpdateNotice /></UpdateContext.Provider>;
}

function RestartButton() {
  const { restart, restarting, pending, blocker } = useContext(UpdateContext);
  return <button type="button" className="update-restart" disabled={!!blocker || pending || restarting}
    onClick={restart}><RotateCw size={13} aria-hidden />{restarting ? 'Restarting…' : 'Restart'}</button>;
}

export function UpdateNotice() {
  const { status, dismissed, later, restarting, blocker, failure } = useContext(UpdateContext);
  if (!ready(status) || dismissed === status.version) return null;
  return <aside className="update-notice" aria-label="Downloaded update">
    <CircleArrowDown size={18} aria-hidden />
    <div role="status"><strong>Update downloaded</strong>
      <p>Restart to install version {status.version}.</p>
      {(blocker || failure) && <p className="update-reason">{blocker || failure}</p>}
    </div>
    <div className="update-buttons">
      <button type="button" className="update-later" disabled={restarting} onClick={later}>Later</button>
      <RestartButton />
    </div>
  </aside>;
}

function readyText({ version, enabled }) {
  const update = version ? `Version ${version}` : 'An update';
  return enabled ? `${update} is ready to install when you quit.`
    : `${update} is ready. Enable automatic updates to install it when you quit.`;
}

export function UpdateIndicator({ onOpen }) {
  const { status, card } = useContext(UpdateContext);
  if (status?.phase !== 'ready') return null;
  const label = `${readyText(status)} Open Settings.`;
  function reveal() {
    onOpen();
    requestAnimationFrame(() => card.current?.scrollIntoView({ block: 'start' }));
  }
  return <button type="button" className="update-ready" title={label} aria-label={label} onClick={reveal}>
    <CircleArrowDown aria-hidden /><span>Update ready<small>{status.enabled ? 'Installs on quit' : 'Enable to install'}</small></span>
  </button>;
}

const fallback = {
  idle: 'No pending update.', current: 'You’re up to date.', checking: 'Checking for updates…',
  downloading: 'Downloading update…', unsupported: 'Updates are not available in this build.', error: 'Update failed. Try again.',
};

function installHint({ enabled, phase, version }) {
  if (enabled == null || phase === 'unsupported' || phase === 'error') return '';
  if (phase === 'unpublished') return enabled ? 'Suite will check again automatically.' : 'Use Check now to retry.';
  if (phase === 'ready') return enabled && /Linux/i.test(globalThis.navigator?.platform)
    ? 'Linux may ask for system authorization.' : '';
  if (enabled) return 'Updates download in the background and install when you quit.';
  if (version && (phase === 'idle' || phase === 'current')) {
    return `Version ${version} is available. Enable automatic updates to install it when you quit.`;
  }
  return 'You can still check for updates. Nothing installs while automatic updates are off.';
}

export function UpdateSettings() {
  const { status, pending, card, run, restarting, blocker, failure } = useContext(UpdateContext);
  const { current, enabled, phase, message, progress } = status || {};
  const disabled = !status || pending || restarting || phase === 'unsupported';
  const percent = Math.round(progress || 0);
  const hint = status && installHint(status);
  return <section ref={card} className="route-card app-updates" aria-label="App updates">
    <div className="update-heading">
      <h2><CircleArrowDown size={15} aria-hidden />App updates</h2>
      <span>Installed: {current || '—'}</span>
    </div>
    <div className="update-controls">
      <button type="button" role="switch" aria-checked={!!enabled} disabled={disabled || enabled == null}
        onClick={() => run(enabled ? 'disable' : 'enable')}>Automatic updates</button>
      <button className="tb-btn" type="button" disabled={disabled || active(phase)} onClick={() => run('check')}>
        <RefreshCw size={13} aria-hidden />Check now
      </button>
    </div>
    <div className="update-status" data-phase={phase} role="status">
      {phase === 'ready' ? readyText(status) : message || fallback[phase] || 'Reading update status…'}
      {phase === 'downloading' && <div className="update-progress">
        <progress aria-label="Update download" max={100} value={percent} />{percent}%
      </div>}
    </div>
    {hint && <small>{hint}</small>}
    {ready(status) && <div className="update-controls"><small>{blocker || failure || 'Restart to apply this update now.'}</small>
      <RestartButton /></div>}
  </section>;
}
