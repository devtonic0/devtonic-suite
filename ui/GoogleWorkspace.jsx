import React, { useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import { ArrowLeft, CalendarDays, CalendarPlus, Mail, PenLine, RefreshCw, Search } from 'lucide-react';
import { useStudio } from './bridge.js';
import { createPanel, eventWhen, localDay } from './google-workspace.mjs';
import './google-workspace.css';

const messages = {
  load: 'Loading…', open: 'Opening message…', connect: 'Choose your file, then finish sign-in in your system browser.',
  disconnect: 'Waiting for disconnect confirmation…', 'gmail.send': 'Review the email in the native window…',
  'calendar.create': 'Review the event in the native window…',
};

function Setup({ panel, busy }) {
  return <section className="google-setup">
    <h2><Mail size={19} /> Connect Gmail and Calendar</h2>
    <p>One Google account is shared by both panels in this Suite profile.</p>
    <ol>
      <li>In Google Cloud Console, select a project. Under APIs &amp; Services, enable the <strong>Gmail API</strong> and <strong>Google Calendar API</strong>.</li>
      <li>Configure the Google Auth Platform consent screen. If the app is in testing, add your email under Audience → Test users.</li>
      <li>Under Clients, create an OAuth client for <strong>Desktop app</strong>. Download its JSON file and keep it private.</li>
      <li>Choose that file below. In your browser, allow reading and sending mail and managing events on calendars you own.</li>
    </ol>
    {busy === 'connect' ? <button type="button" className="tb-btn" onClick={panel.cancel}>Cancel sign-in</button>
      : <button type="button" className="tb-btn google-primary" disabled={!!busy} onClick={panel.connect}>Choose file &amp; sign in</button>}
    <small>Use only a client you trust. Suite saves the sign-in in this profile, not in the project. Sending mail or creating an event always requires your approval.</small>
  </section>;
}

function MailFilters({ state, panel }) {
  const [query, setQuery] = useState(state.filters.query);
  const busy = !!state.busy;
  return <form className="google-tools google-filters" onSubmit={e => { e.preventDefault(); panel.reload({ query }); }}>
    <input aria-label="Search Gmail" type="search" placeholder="Search Gmail · from: or is:unread" value={query}
      autoComplete="off" maxLength={512} disabled={busy} onChange={e => setQuery(e.target.value)} />
    <button className="tb-btn" type="submit" disabled={busy} title="Search Gmail" aria-label="Search"><Search size={15} /></button>
    <button className="tb-btn" type="button" disabled={busy} aria-pressed={!state.filters.query} onClick={() => {
      setQuery(''); panel.reload({ query: '' });
    }}>Inbox</button>
    <button className="tb-btn google-primary" type="button" disabled={busy} onClick={panel.compose}><PenLine size={14} /> Compose</button>
  </form>;
}

function CalendarFilters({ state, panel }) {
  const { days, date } = state.filters;
  const busy = !!state.busy;
  return <div className="google-tools google-filters">
    <button className="tb-btn" disabled={busy} aria-pressed={!date} onClick={() => panel.reload({ date: '', days: 7 })}>Upcoming</button>
    <button className="tb-btn" disabled={busy} onClick={() => panel.reload({ date: localDay(new Date()), days: 1 })}>Today</button>
    <input type="date" aria-label="Start date" value={date} min="1971-01-01" max="9998-12-31" disabled={busy}
      onChange={e => panel.reload({ date: e.target.value, days: e.target.value ? 1 : 7 })} />
    <select aria-label="Days to show" disabled={busy} value={days} onChange={e => panel.reload({ date, days: Number(e.target.value) })}>
      {[1, 3, 7, 14].map(n => <option key={n} value={n}>{n} {n === 1 ? 'day' : 'days'}</option>)}
    </select>
    <button className="tb-btn google-primary" disabled={busy} onClick={panel.compose}><CalendarPlus size={14} /> New event</button>
  </div>;
}

function Listing({ state, panel, mail }) {
  return <>
    {mail ? <MailFilters key={state.status.revision} panel={panel} state={state} /> : <CalendarFilters panel={panel} state={state} />}
    {!state.items.length && !state.busy && !state.error && <p className="google-status">
      {mail ? state.filters.query ? 'No matching messages.' : 'Your inbox is empty.' : 'No events in this range.'}
    </p>}
    {state.items.map((item, i) => <button className="google-list-row" key={mail ? item.id : i}
      data-unread={item.unread} disabled={!!state.busy} onClick={() => panel.open(item)}>
      <span className="google-row-meta">{mail ? <>
        <span className="google-clamp" dir="auto">{item.from || 'Unknown sender'}</span>
        {item.unread && <b>Unread</b>}
      </> : <b>{eventWhen(item)}</b>}</span>
      <span className="google-row-title google-clamp" dir="auto">{mail ? item.subject || '(No subject)' : item.summary || '(No title)'}</span>
      <small className="google-clamp" dir="auto">{mail ? item.snippet : item.location}</small>
      {mail && item.date && <small>{item.date}</small>}
    </button>)}
    {state.more && <p className="google-status">Showing the first {state.items.length}. {mail ? 'Narrow the search for older mail.' : 'Choose a shorter date range for more detail.'}</p>}
  </>;
}

function Detail({ item, panel, mail }) {
  return <article className="google-detail">
    <div className="google-tools">
      <button className="tb-btn" onClick={panel.back}><ArrowLeft size={14} /> Back to list</button>
      <button className="tb-btn" onClick={panel.compose}>{mail ? 'Compose' : 'New event'}</button>
    </div>
    <h2 dir="auto">{mail ? item.subject || '(No subject)' : item.summary || '(No title)'}</h2>
    {mail ? <>
      <p>From: <strong dir="auto">{item.from}</strong></p><p>To: {item.to}</p><p>{item.date}</p>
      <p>Text only · No images or attachments · Read status unchanged</p>
    </> : <>
      <p><strong>{eventWhen(item)}{!item.allDay && ' · Local time'}</strong></p>
      {item.location && <p>Location: {item.location}</p>}
      {item.organizer && <p>Organizer: {item.organizer}</p>}
      {!!item.attendees?.length && <p>Guests: {item.attendees.join(', ')}</p>}
    </>}
    <div className="google-body" dir="auto">{mail ? item.body : item.description || 'No description.'}</div>
  </article>;
}

function Compose({ state, panel, mail }) {
  const { values, owner } = state.draft;
  const stale = owner.revision !== state.status?.revision;
  const busy = !!state.busy;
  function field(key, maxLength) {
    return { value: values[key], maxLength, readOnly: stale || busy, autoComplete: 'off',
      onChange: e => panel.edit({ [key]: e.target.value }) };
  }
  const dateType = values.allDay ? 'date' : 'datetime-local';
  return <form className="google-compose" onSubmit={e => { e.preventDefault(); panel.submit(); }}>
    <h2>{mail ? 'New message' : 'New event'}</h2>
    <small>{mail ? 'From' : 'Primary calendar'}: {owner.email}</small>
    {stale && <div role="alert" className="google-status">The account changed. This draft cannot be submitted. Copy the text before discarding it.</div>}
    {mail ? <>
      <label>To (up to 10 addresses)<input type="email" multiple required {...field('to', 1024)} placeholder="Separate addresses with commas" /></label>
      <label>Subject<input {...field('subject', 256)} /></label>
      <label>Message · plain text<textarea rows={8} required {...field('body', 64000)} /></label>
    </> : <>
      <label>Title<input required {...field('summary', 256)} /></label>
      <label className="google-check"><input type="checkbox" checked={values.allDay} disabled={stale || busy}
        onChange={e => panel.edit({ allDay: e.target.checked })} /> All day</label>
      <div className="google-dates">
        <label>{values.allDay ? 'First day' : 'Start · local time'}<input type={dateType} required {...field('start')} /></label>
        <label>{values.allDay ? 'Last day (included)' : 'End · local time'}<input type={dateType} required {...field('end')} /></label>
      </div>
      <label>Location<input {...field('location', 512)} /></label>
      <label>Description<textarea rows={4} {...field('description', 8192)} /></label>
    </>}
    <small>Review the full {mail ? 'message' : 'event'} in a native confirmation window. Drafts stay in this tab.</small>
    <div className="google-tools">
      <button className="tb-btn google-primary" type="submit" disabled={busy || stale}>{mail ? 'Review & send' : 'Review & create'}</button>
      <button className="tb-btn" type="button" disabled={busy} onClick={panel.discard}>Discard</button>
    </div>
  </form>;
}

export function GoogleView({ kind, panel, state }) {
  const { status, busy, error, notice, draft, detail } = state;
  const mail = kind === 'gmail';
  const Icon = mail ? Mail : CalendarDays;
  const root = useRef(null);
  useEffect(() => { if (root.current) root.current.scrollTop = 0; }, [!!draft, detail, error, notice, status?.revision]);
  return <div className="google-workspace" ref={root} aria-label={mail ? 'Gmail' : 'Google Calendar'}>
    <header className="studio-bar">
      <span className="google-account"><Icon size={15} />{status?.email || (mail ? 'Gmail' : 'Calendar')}</span>
      <button className="tb-btn" aria-label="Reload" title="Reload" disabled={!!busy} onClick={() => panel.reload()}><RefreshCw size={14} /></button>
      {status?.connected && <button className="tb-btn" disabled={!!busy} onClick={panel.disconnect}>Disconnect</button>}
    </header>
    {error && <p className="google-status" role="alert">{error}</p>}
    {(busy || notice || (!status && !error)) && <p className="google-status" role="status" data-saved={!!notice}>
      {messages[busy] || notice || 'Checking Google sign-in…'}</p>}
    {draft ? <Compose panel={panel} state={state} mail={mail} /> : !status ? null : !status.connected ? <Setup panel={panel} busy={busy} />
      : detail ? <Detail item={detail} panel={panel} mail={mail} /> : <Listing state={state} panel={panel} mail={mail} />}
  </div>;
}

function GooglePanel({ kind }) {
  const { call, markDirty, markWriting, confirm, visible } = useStudio();
  const active = visible?.includes(kind) ?? true;
  const panel = useMemo(() => createPanel(kind, { call, markDirty, markWriting, confirm },
    source => window.dispatchEvent(new CustomEvent('studio:google-changed', { detail: source }))),
  [kind, call, markDirty, markWriting, confirm]);
  const state = useSyncExternalStore(panel.subscribe, panel.getSnapshot);
  useEffect(() => {
    function closed(e) { if (e.detail === kind) panel.close(); }
    function changed(e) { if (e.detail !== kind && panel.getSnapshot().status) panel.reload(); }
    window.addEventListener('studio:tab-closed', closed);
    window.addEventListener('studio:google-changed', changed);
    return () => {
      window.removeEventListener('studio:tab-closed', closed);
      window.removeEventListener('studio:google-changed', changed);
      panel.close();
    };
  }, [kind, panel]);
  useEffect(() => {
    if (!active) return;
    panel.check();
    window.addEventListener('focus', panel.check);
    return () => window.removeEventListener('focus', panel.check);
  }, [active, panel]);
  return <GoogleView state={state} panel={panel} kind={kind} />;
}

export function Gmail() { return <GooglePanel kind="gmail" />; }
export function Calendar() { return <GooglePanel kind="calendar" />; }
