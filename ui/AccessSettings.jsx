import React, { useCallback, useEffect, useRef, useState } from 'react';
import { ShieldCheck, Smartphone, TriangleAlert } from 'lucide-react';
import { canUnlink, changeAccess, initialAccess, linkLabel } from './access-state.mjs';
import { useStudio } from './bridge.js';
import './access-settings.css';

// One controller per workspace, not per cached Settings tab. No grant creation,
// relay URLs, QR codes or pairing secrets pass through this UI.
export function useAccess(call, project, version, visible, notify) {
  const [status, setStatus] = useState(initialAccess);
  const [pending, setPending] = useState(false);
  const sequence = useRef(0);
  const changing = useRef(false);
  const run = useCallback(async (name, args = {}) => {
    if (changing.current || !project) return;
    const ticket = ++sequence.current;
    const write = name !== 'access.status';
    if (write) { changing.current = true; setPending(true); }
    try {
      const next = await call(name, args);
      if (ticket === sequence.current) setStatus(changeAccess(next));
    } catch (e) {
      if (write && ticket === sequence.current) notify(e.message);
    } finally {
      if (write) { changing.current = false; setPending(false); }
    }
  }, [call, notify, project]);
  useEffect(() => {
    setStatus(initialAccess);
    return () => { sequence.current++; };
  }, [call]);
  useEffect(() => {
    if (!project) return;
    const refresh = () => run('access.status');
    refresh();
    const timer = visible || status.phone !== 'closed' ? setInterval(refresh, 4000) : undefined;
    window.addEventListener('focus', refresh);
    return () => { clearInterval(timer); window.removeEventListener('focus', refresh); };
  }, [project, version, visible, run, status.phone]);
  return { ...status, pending, run };
}

export function AccessSettings({ disabled }) {
  const { state: { project }, access } = useStudio();
  const { full, count, phone, run, pending } = access;
  const unavailable = count === null;
  const linked = canUnlink(phone);
  return <>
    <section className="route-card access-card" aria-label="Agent permissions">
      <h2><ShieldCheck size={16} /> Agent permissions</h2>
      {!project ? <p>Open a project to manage its permissions.</p>
        : unavailable ? <p role="status">Permissions unavailable. Saved rules and Full access cannot be verified.</p>
          : <p>Choose <strong>Always allow</strong> in a desktop prompt to remember that type of access for this folder, profile and model. Command rules match the exact arguments.</p>}
      {project && !unavailable && <div className="access-row">
        <span>{count} saved {count === 1 ? 'rule' : 'rules'} · {project}</span>
        <button className="tb-btn" disabled={pending || !count} onClick={() => run('access.clear')}>Forget rules</button>
      </div>}
    </section>
    <section className="route-card access-card" aria-label="Link a phone">
      <h2><Smartphone size={16} /> Mobile companion</h2>
      <p>Scan a private QR code to follow this window from your phone. Keep Suite open and the computer awake. Requires a secure WebSocket relay.</p>
      <div className="access-row">
        <span role="status">{linkLabel(phone)}</span>
        {linked ? <button className="tb-btn" disabled={pending} onClick={() => run('phone.unlink')}>Unlink phone</button>
          : <button className="tb-btn" disabled={!project || pending || disabled} onClick={() => run('phone.pair')}>Link a phone</button>}
      </div>
      {linked && <p>The phone can read chats and Mission, send chat-only prompts and stop a turn. It cannot approve tools.</p>}
    </section>
    <section className="route-card access-card danger-card" aria-label="Danger zone">
      <h2><TriangleAlert size={16} /> Danger zone</h2>
      <div className="update-controls">
        <button role="switch" type="button" aria-checked={full} disabled={!project || unavailable || pending || (disabled && !full)}
          onClick={() => run('access.full', { enabled: !full })}>Full access</button>
        <strong>{unavailable ? 'Unavailable' : full ? 'On · this window' : 'Off'}</strong>
      </div>
      <p>Auto-approve all supported agent tools for this project, including file edits, running commands and sharing output. Commands run as you and can change files outside the project.</p>
      <p>Switching workspaces or closing the window turns this off. Saved rules remain until you forget them. Chat only stays off-limits.</p>
    </section>
  </>;
}
