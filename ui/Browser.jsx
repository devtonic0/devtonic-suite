import React, { useState } from 'react';
import { ArrowUpRight, Clock3, Globe, Monitor } from 'lucide-react';
import { useStudio } from './bridge.js';
import { address, remember } from './browser.mjs';
import './browser.css';

const ports = [3000, 5173, 8000, 8080];

export default function Browser() {
  const { call } = useStudio();
  const [bar, setBar] = useState('');
  const [recent, setRecent] = useState([]);
  const [opening, setOpening] = useState(false);
  const [error, setError] = useState('');

  async function open(raw) {
    if (opening) return;
    const url = address(raw);
    if (!url) return setError('Enter an HTTP or HTTPS address without a username or password.');
    setOpening(true);
    setError('');
    setBar(url);
    try {
      if (await call('browser.open', { url }) === false) return setError('Could not open the preview window.');
      setRecent(items => remember(items, url));
    } catch (reason) {
      setError(reason.message);
    } finally {
      setOpening(false);
    }
  }

  return <div className="panel-body studio-browser">
    <form className="browser-bar" onSubmit={event => { event.preventDefault(); open(bar); }}>
      <label><Globe size={15} />
        <input aria-label="Web address" placeholder="localhost:3000 or https://…" value={bar}
          autoComplete="off" autoCapitalize="off" spellCheck={false} inputMode="url" maxLength={2048}
          onChange={event => { setBar(event.target.value); setError(''); }} />
      </label>
      <button type="submit" className="send-btn" disabled={!bar.trim() || opening}>
        {opening ? 'Opening…' : 'Open'} <ArrowUpRight size={15} />
      </button>
    </form>
    {error && <div role="alert">{error}</div>}
    <p>Pages open in a separate preview window without access to the Suite bridge.</p>
    <h3><Monitor size={15} />Local servers</h3>
    <div className="browser-targets">{ports.map(port => <button key={port} className="tb-btn" disabled={opening}
      onClick={() => open(`http://localhost:${port}/`)}>localhost:{port}</button>)}</div>
    <h3><Clock3 size={15} />This session
      {recent.length > 0 && <button className="icon-action" onClick={() => setRecent([])}>Clear</button>}
    </h3>
    {!recent.length && <p>No addresses opened from this tab yet.</p>}
    {recent.map(url => <button key={url} className="icon-action browser-recent" disabled={opening}
      title={url} onClick={() => open(url)}><span>{url}</span><ArrowUpRight /></button>)}
  </div>;
}
