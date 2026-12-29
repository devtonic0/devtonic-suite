import React, { createContext, useContext, useEffect, useMemo, useRef, useState } from 'react';
import { CircleArrowDown, RefreshCw } from 'lucide-react';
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

export function UpdateProvider({ settingsOpen, children }) {
  const { call } = useStudio();
  const card = useRef(null);
  const [view, setView] = useState({});
  const monitor = useMemo(() => createUpdateMonitor(call, setView), [call]);
  useEffect(() => () => monitor.stop(), [monitor]);
  useEffect(() => { monitor.watch(settingsOpen); }, [monitor, settingsOpen]);
  return <UpdateContext.Provider value={{ ...view, card, run: monitor.run }}>{children}</UpdateContext.Provider>;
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
  const { status, pending, card, run } = useContext(UpdateContext);
  const { current, enabled, phase, message, progress } = status || {};
  const disabled = !status || pending || phase === 'unsupported';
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
  </section>;
}
