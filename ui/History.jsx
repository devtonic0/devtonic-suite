import React, { useCallback, useEffect, useRef, useState } from 'react';
import { RefreshCw } from 'lucide-react';
import { useStudio } from './bridge.js';
import './continuity.css';

const empty = { enabled: false, sessions: [] };
export function useElectronHistory(call) {
  const [listing, setListing] = useState(empty);
  const [loading, setLoading] = useState(false);
  const generation = useRef(0);
  const refresh = useCallback(async (action = 'list') => {
    const id = ++generation.current;
    setLoading(true);
    if (action === 'disable') setListing(empty);
    try {
      const result = await call(`history.${action}`);
      if (id === generation.current) setListing(result);
    } catch (error) {
      if (id === generation.current) setListing({ ...empty, error: error.message });
    } finally {
      if (id === generation.current) setLoading(false);
    }
  }, [call]);
  useEffect(() => { refresh(); return () => { generation.current++; }; }, [refresh]);
  return { ...listing, loading, refresh };
}

function LinkActions() {
  const { history: { enabled, error, refresh, loading } } = useStudio();
  return <>
    {error && <p role="alert">{error}</p>}
    <div className="continuity-actions">
      {!enabled && !error && <button className="tb-btn" disabled={loading} onClick={() => refresh('enable')}>Link Electron history</button>}
      {(enabled || error) && <button className="tb-btn" disabled={loading} onClick={() => refresh('disable')}>Disconnect</button>}
      {error && <button className="tb-btn" disabled={loading} onClick={() => refresh()}>Retry</button>}
    </div>
  </>;
}

export function HistorySettings() {
  const { history, open } = useStudio();
  return <div className="route-card"><h2>Electron history</h2>
    <p>{history.enabled ? 'Linked for this profile. Conversations appear automatically for each matching local folder.'
      : 'Show saved chats from Devtonic Desktop on this computer. No account settings or sign-ins are imported.'}</p>
    {history.enabled && <button className="tb-btn" onClick={() => open('history')}>Open history</button>}
    <LinkActions />
  </div>;
}

export function HistoryMessages({ messages, query }) {
  const { open, setDraft } = useStudio();
  const filter = query.trim().toLowerCase();
  const matching = filter ? messages.filter(m => m.text.toLowerCase().includes(filter)) : messages;
  return matching.length ? matching.map(({ who, text }, i) => <article className="history-entry" key={i}>
    <div className="continuity-actions"><strong>{who === 'user' ? 'You' : 'Devtonic'}</strong>
      <button className="tb-btn" onClick={() => {
        setDraft(previous => [previous, `From Electron (${who === 'user' ? 'user' : 'assistant'}):\n${text}`].filter(Boolean).join('\n\n'));
        open('chat');
      }}>Add to draft</button></div>
    <div className="history-text" dir="auto">{text}</div>
  </article>) : <p>{filter ? 'No matches in the loaded messages.' : 'No readable messages in this conversation.'}</p>;
}

function Transcript({ session }) {
  const { call } = useStudio();
  const [page, setPage] = useState(null);
  const [query, setQuery] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const list = useRef(null);
  const read = useCallback(async before => {
    setBusy(true);
    try {
      const next = await call('history.open', before ? { session, before } : { session });
      const el = list.current;
      if (!el) return;
      const offset = el.scrollHeight - el.scrollTop;
      setPage(previous => before ? { ...next, messages: [...next.messages, ...previous.messages],
        omitted: next.omitted + previous.omitted } : next);
      requestAnimationFrame(() => {
        if (list.current === el) el.scrollTop = el.scrollHeight - (before ? offset : 0);
      });
    } catch (err) { setError(err.message); setPage(null); }
    finally { setBusy(false); }
  }, [call, session]);
  useEffect(() => { read(); }, [read]);
  return <>
    <input type="search" className="history-search" aria-label="Search loaded messages" placeholder="Search loaded messages…"
      value={query} onChange={event => setQuery(event.target.value)} />
    <div className="continuity-scroll" ref={list}>
      {error && <p role="alert">{error}</p>}
      {busy && <p role="status">Loading messages…</p>}
      {page && <>
        {!!page.before && <button className="tb-btn" disabled={busy} onClick={() => read(page.before)}>Load earlier messages</button>}
        {!!page.omitted && <p>Skipped {page.omitted} non-chat, private or oversized entries.</p>}
        <HistoryMessages messages={page.messages} query={query} />
      </>}
    </div>
  </>;
}

export default function History() {
  const { state, history: { enabled, sessions, loading, refresh, available, error }, pick } = useStudio();
  const [name, setName] = useState('');
  const current = sessions.find(row => row.name === name) || sessions[0];
  return <section className="panel-body continuity">
    <header className="studio-bar"><strong>Electron history</strong>
      <button className="icon-action" title="Refresh history" disabled={loading} onClick={() => refresh()}><RefreshCw /></button>
    </header>
    <div className="history-info">
      <p>{enabled ? 'Read-only · Nothing goes to a model unless you add it to a draft and send it.'
        : 'Link once for this profile to automatically show conversations from the same project folder on this computer. Electron keeps the originals.'}</p>
      <LinkActions />
      {!error && enabled && !state.project && <button className="tb-btn" onClick={pick}>Open a project folder</button>}
      {!error && enabled && state.project && !current && <p>{available ? 'No Electron conversations for this folder.' : 'Electron history was not found on this computer.'}</p>}
      {current && <select aria-label="Electron conversation" value={current.name} onChange={event => setName(event.target.value)}>
        {sessions.map(row => <option key={row.id} value={row.name}>{row.name}{row.active ? ' · Last active' : ''}</option>)}
      </select>}
    </div>
    {current && <Transcript key={current.id} session={current.id} />}
  </section>;
}
