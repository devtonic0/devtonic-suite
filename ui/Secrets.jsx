import React, { useRef, useState } from 'react';
import { ArrowUpRight, FolderOpen, KeyRound, LockKeyhole } from 'lucide-react';
import { useStudio } from './bridge.js';
import './secrets.css';

function ProjectSecrets({ initialTarget }) {
  const { state: { chat, project, review }, call, writing } = useStudio();
  const [target, setTarget] = useState(initialTarget);
  const [names, setNames] = useState(null);
  const [status, setStatus] = useState('');
  const [error, setError] = useState('');
  const [pending, setPending] = useState(false);
  const running = useRef(false);
  const locked = chat.busy || review.locked || Object.values(writing).some(Boolean);
  const disabled = locked || pending;
  const requested = chat.requests || [];

  function reset() {
    setNames(null);
    setError('');
    setStatus('');
  }
  async function run(key) {
    if (disabled || running.current) return;
    running.current = true;
    setPending(true);
    setError('');
    setStatus('');
    try {
      if (key) {
        // The user can change the destination in the private panel. Only a boolean comes back.
        const saved = await call('env.prompt', { id: chat.id, version: chat.version, key, target });
        if (saved) setNames(null);
        setStatus(saved ? `Saved ${key} in the file you confirmed.` : 'Canceled. Nothing was saved.');
      } else {
        setNames(await call('env.list', { target }));
      }
    } catch (err) { setError(err.message); }
    finally { running.current = false; setPending(false); }
  }
  function rows(keys) {
    return <ul>{keys.map(key => <li key={`${chat.version}:${key}`}>
      <code>{key}</code>
      <button className="tb-btn" data-action="env-prompt" disabled={disabled}
        aria-label={`Set value for ${key}`} onClick={() => run(key)}>Set value…</button>
    </li>)}</ul>;
  }
  return <div className="secrets-scroll">
    <div className="secrets-card">
      <h2><LockKeyhole size={16} aria-hidden />Project variables</h2>
      <p>Enter values only in the masked field in Suite. Suite saves them in a plain text file for your project, not in Chat or your profile. Values aren’t sent to the agent. Keep the file out of version control.</p>
      <label>File in <bdi>{project}</bdi>
        <select value={target} disabled={pending} onChange={e => { reset(); setTarget(e.target.value); }}>
          <option>.env.local</option><option>.env</option>
        </select>
      </label>
      <p>Switching projects clears these names and requests. Check the full path in the panel before saving.</p>
      {locked && <p role="status">Finish the current turn, review or save before editing variables.</p>}
      {status && <p role="status">{status}</p>}
      {error && <p role="alert">{error}</p>}
      <section>
        <h3><KeyRound size={14} aria-hidden />Requested in this chat</h3>
        {requested.length ? rows(requested) : <p>No requests in this chat.</p>}
      </section>
      <section>
        <div className="secrets-heading"><h3>Names in {target}</h3>
          <button className="tb-btn" data-action="env-list" disabled={pending || (!names && locked)}
            aria-expanded={!!names} onClick={() => names ? reset() : run()}>{names ? 'Hide names' : 'Show names'}</button>
        </div>
        {names && (names.length ? rows(names) : <p role="status">No editable names in this file.</p>)}
      </section>
    </div>
  </div>;
}

export default function Secrets() {
  const { state: { project, epoch, chat, config }, open, pick } = useStudio();
  const initialTarget = config?.['suite.env_target'] === '.env.local' ? '.env.local' : '.env';
  return <section className="panel-body suite-secrets">
    <header className="studio-bar"><strong>Secrets</strong>
      <button className="icon-action" onClick={() => open('chat')}>Open chat <ArrowUpRight /></button>
    </header>
    {project ? <ProjectSecrets key={`${epoch}:${chat.id}:${initialTarget}`} initialTarget={initialTarget} /> : <div className="editor-start">
      <p>Open a trusted project folder to manage its environment variables.</p>
      <button className="tb-btn" onClick={pick}><FolderOpen size={15} />Open folder</button>
    </div>}
  </section>;
}
