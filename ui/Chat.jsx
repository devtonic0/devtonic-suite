import React, { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { ArrowUp, ArrowUpRight, Bot, Check, ChevronDown, ChevronRight, Clock3, Copy,
  FileDiff, FolderOpen, MessageSquarePlus, Plus, RotateCcw, Sparkles, Square, UserRound, X } from 'lucide-react';
import { useStudio } from './bridge.js';
import { UpdateSettings } from './AppUpdates.jsx';
import { CatalogNotice, EndpointField, ModelField, ProviderField, modelDraft, openSetup, useCatalog } from './ModelFields.jsx';
import { connected, routeArgs, routeLocked, validModel, validProfile } from './model-options.mjs';
import Markdown from './Markdown.jsx';
import './chat.css';

const scope = ({ id, version }) => ({ id, version });
const destination = chat => ({ ...scope(chat), provider: chat.provider, model: chat.model });
const clock = seconds => [Math.floor(seconds / 60), seconds % 60].map(n => String(n).padStart(2, '0')).join(':');

function useChatReady() {
  const { state: { chat, setup } } = useStudio();
  const { entries } = useCatalog();
  return validModel(chat.model) && connected(entries.find(entry => entry.id === chat.provider), setup);
}

function ProfileButton({ compact = false, disabled = false }) {
  const { state, act, notify, writing } = useStudio();
  const { entries } = useCatalog();
  const [loading, setLoading] = useState(false);
  const { chat, setup } = state;
  const entry = entries.find(item => item.id === setup.provider);
  const ready = connected(entry, setup) && validModel(setup.model);
  async function load() {
    if (!ready) return openSetup(entry ? modelDraft(entry, setup, chat) : undefined);
    setLoading(true);
    if (await act('chat.profile', scope(chat))) {
      notify('Profile model loaded. Check the provider and model before sending.');
    }
    setLoading(false);
  }
  return <button type="button" className={compact ? 'chat-router' : 'tb-btn'} aria-label="Use profile model"
    title={chat.turn || chat.canRetry ? 'Start a new chat to use the profile model' : ready ? `Use ${setup.profile} · ${setup.model}` : 'Set up a profile model'}
    disabled={loading || disabled || routeLocked(state, writing) || !!chat.turn || chat.canRetry} onClick={load}>
    {loading ? 'Loading…' : compact ? 'Profile model' : 'Use profile model'}
  </button>;
}

function RouteForm({ onApplied, disabled, setSaving }) {
  const { state: { chat, setup }, act, call, notify } = useStudio();
  const { entries, error: catalogError } = useCatalog();
  const [draft, setDraft] = useState(() => ({ ...modelDraft(null, setup, chat),
    provider: chat.provider || setup.provider, model: chat.provider ? chat.model : setup.model }));
  const [error, setError] = useState('');
  const entry = entries.find(item => item.id === draft.provider);
  const ready = connected(entry, setup);
  const local = entry?.kind === 'local';
  const codex = entry?.kind === 'codex';
  const route = routeArgs(chat, setup, entry, draft);
  const save = routeArgs(chat, setup, entry, draft, true);
  const changed = draft.provider !== chat.provider || draft.model !== chat.model;
  const edit = next => { setError(''); setDraft(next); };
  async function apply(persist) {
    const args = persist ? save : route;
    if (disabled || !args) return;
    setSaving(true);
    setError('');
    try {
      if (persist) {
        if (await call('setup.save', args)) notify('Default saved and applied to this chat.');
      } else if (await act('chat.route', args)) {
        notify('Model applied to this chat only.');
        onApplied?.();
      }
    } catch (err) { setError(err.message); }
    finally { setSaving(false); }
  }
  if (!entries.length) return <CatalogNotice error={catalogError} disabled={disabled} />;
  return <div className="suite-route">
    <ProviderField entries={entries} value={draft.provider} disabled={disabled}
      onChange={id => edit(modelDraft(entries.find(item => item.id === id), setup, chat))} />
    {draft.provider && !entry && <span className="model-warning" role="alert">Provider unavailable. Choose another provider.</span>}
    <ModelField entry={entry} value={draft.model} disabled={disabled} onChange={model => edit({ ...draft, model })} />
    {local && !onApplied && <EndpointField value={draft.endpoint} disabled={disabled} onChange={endpoint => edit({ ...draft, endpoint })} />}
    {entry && <div className="route-connection">
      <span>{local ? onApplied && ready ? setup.endpoint : 'Local server' : codex ? ready ? 'Sign-in saved' : 'Sign-in needed'
        : ready ? 'Key saved · not verified' : 'API key needed'}</span>
      {(!onApplied || !ready) && <button className="tb-btn" data-action="configure" disabled={disabled}
        onClick={() => { onApplied?.(); openSetup(draft); }}>
        {local ? 'Local setup' : codex ? ready ? 'Reconnect' : 'Connect ChatGPT / Codex' : ready ? 'Replace API key' : 'Add API key'}
      </button>}
    </div>}
    {!!chat.turn && <p>Changing models starts a new session. The transcript stays here.</p>}
    {error && <span role="alert" className="model-warning">{error}</span>}
    <div className="route-actions">
      <button className="tb-btn" data-action="apply" disabled={disabled || !route || !changed} onClick={() => apply(false)}>Use for this chat</button>
      {!onApplied && <button className="tb-btn active" data-action="save" disabled={disabled || !save} onClick={() => apply(true)}>Save as default</button>}
    </div>
  </div>;
}

function Profiles({ disabled, setSaving }) {
  const { state: { setup }, call, notify } = useStudio();
  const [creating, setCreating] = useState(false);
  const [profile, setProfile] = useState(setup.profile);
  const [name, setName] = useState('');
  const [error, setError] = useState('');
  const exists = setup.profiles.includes(name);
  const valid = creating ? validProfile(name) && !exists : profile !== setup.profile && setup.profiles.includes(profile);
  async function launch(event) {
    event.preventDefault();
    if (disabled || !valid) return;
    setSaving(true);
    setError('');
    const target = creating ? name : profile;
    try {
      if (await call('setup.open', { profile: target, create: creating })) {
        setCreating(false);
        setName('');
        setProfile(setup.profile);
        notify(`Opened ${target} in a new window. This window still uses ${setup.profile}.`);
      }
    } catch (err) { setError(err.message); }
    finally { setSaving(false); }
  }
  return <form className="route-card profile-card" autoComplete="off" onSubmit={launch}>
    <h2><UserRound size={15} />Profile · {setup.profile}</h2>
    <p>Each profile has its own accounts and defaults. Opening one launches a new window and makes it the default for next time.</p>
    <div className="profile-row">
      {creating ? <input autoFocus aria-label="New profile name" placeholder="Profile name" value={name} disabled={disabled}
        autoCapitalize="none" spellCheck={false} onChange={e => { setName(e.target.value); setError(''); }} /> :
        <select aria-label="Devtonic profile" value={profile} disabled={disabled} onChange={e => { setProfile(e.target.value); setError(''); }}>
          {setup.profiles.map(id => <option key={id} value={id}>{id}</option>)}
        </select>}
      <button type="submit" className="tb-btn" data-action="open-profile" disabled={disabled || !valid}>
        {creating ? 'Create & open' : 'Open profile'} <ArrowUpRight size={13} />
      </button>
      <button type="button" className="tb-btn" data-action="new-profile" disabled={disabled} onClick={() => { setCreating(!creating); setError(''); }}>
        {creating ? 'Cancel' : <><Plus size={13} />New profile</>}
      </button>
    </div>
    {creating && <span className={name && !valid ? 'model-warning' : 'model-hint'}>{exists ? 'That name is taken.'
      : 'Start with a lowercase letter. Use 1–32 lowercase letters, digits, hyphens or underscores.'}</span>}
    {error && <span role="alert" className="model-warning">{error}</span>}
  </form>;
}

export function ModelSettings({ onApplied }) {
  const { state, open, writing } = useStudio();
  const { chat, setup } = state;
  const [saving, setSaving] = useState(false);
  const locked = routeLocked(state, writing);
  const disabled = locked || saving;
  const form = <RouteForm key={JSON.stringify([chat.id, chat.provider, chat.model, setup.provider, setup.model, setup.endpoint])}
    onApplied={onApplied} disabled={disabled} setSaving={setSaving} />;
  if (onApplied) return form;
  return <section className="panel-body suite-model-settings">
    <header className="studio-bar"><strong>Settings</strong>
      <button className="tb-btn" data-action="setup" disabled={disabled} onClick={() => openSetup()}>Set up chat</button>
      <button className="icon-action" onClick={() => open('chat')}>Open chat <ArrowUpRight /></button>
    </header>
    <div className="route-scroll">
      <UpdateSettings />
      {locked && <p role="status">Finish the current turn, queue, review or save before changing your profile or chat model.</p>}
      <Profiles disabled={disabled} setSaving={setSaving} />
      <div className="route-card">
        <h2>Chat model</h2>
        <p>Default: {setup.model ? `${setup.provider} · ${setup.model}` : 'Not set'}<br />
          Use a model for {chat.chats.find(item => item.id === chat.id)?.name} only, or save it as the profile default and apply it here.</p>
        {form}
        {!chat.turn && setup.model && <ProfileButton disabled={saving} />}
      </div>
    </div>
  </section>;
}

function ModelPicker() {
  const { state, writing } = useStudio();
  const { chat } = state;
  const [expanded, setExpanded] = useState(false);
  const toggle = useRef(null);
  const popup = useRef(null);
  const close = () => {
    setExpanded(false);
    toggle.current?.focus();
  };
  useEffect(() => {
    if (!expanded) return;
    popup.current?.querySelector('input')?.focus();
    const dismiss = e => {
      if (!popup.current?.contains(e.target) && !toggle.current?.contains(e.target)) setExpanded(false);
    };
    document.addEventListener('pointerdown', dismiss, true);
    document.addEventListener('focusin', dismiss);
    return () => {
      document.removeEventListener('pointerdown', dismiss, true);
      document.removeEventListener('focusin', dismiss);
    };
  }, [expanded]);
  const label = chat.model ? `${chat.provider} · ${chat.model}` : 'Choose model';
  return <>
    <button ref={toggle} className="chat-model" aria-label="Choose model" title={label} disabled={routeLocked(state, writing)}
      aria-expanded={expanded} aria-haspopup="dialog" onClick={() => setExpanded(!expanded)}>
      <span>{label}</span><ChevronDown size={12} />
    </button>
    {expanded && <div className="chat-route-pop" ref={popup} role="dialog" aria-label="Chat model"
      onKeyDown={e => { if (e.key === 'Escape') { e.stopPropagation(); close(); } }}>
      <div><strong>Chat model</strong>
        <button className="icon-action" aria-label="Close model selector" onClick={close}><X /></button>
      </div>
      <ModelSettings onApplied={close} />
    </div>}
    <ProfileButton compact />
  </>;
}

// Local webviews do not all expose the asynchronous Clipboard API on file pages.
async function copyText(text, button) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    if (!button.isConnected) return false;
    const field = document.createElement('textarea');
    field.readOnly = true;
    field.value = text;
    field.className = 'chat-copy-target';
    button.closest('.suite-chat').append(field);
    try {
      field.focus({ preventScroll: true });
      field.select();
      return document.execCommand('copy');
    } catch {
      return false;
    } finally {
      field.remove();
      button.focus({ preventScroll: true });
    }
  }
}

const Message = React.memo(function Message({ who, text, notify }) {
  const [copied, setCopied] = useState(false);
  const timer = useRef(null);
  useEffect(() => () => clearTimeout(timer.current), []);
  async function copy(event) {
    const button = event.currentTarget;
    const success = await copyText(text, button);
    if (!button.isConnected) return;
    if (!success) return notify('Clipboard unavailable. Select the message and copy it with the keyboard.');
    setCopied(true);
    clearTimeout(timer.current);
    timer.current = setTimeout(() => setCopied(false), 1500);
  }
  if (who === 'system') return <div className="msg-system">{text}</div>;
  return <div className={`msg ${who}`}>
    <div className="who">{who === 'user' ? 'You' : 'Devtonic'}
      <button className="icon-action" aria-label="Copy message" title={copied ? 'Copied' : 'Copy message'} onClick={copy}>
        {copied ? <Check /> : <Copy />}
      </button>
    </div>
    <Markdown className="bubble" text={text} />
  </div>;
});

function Welcome({ suggest }) {
  const { state: { project }, pick } = useStudio();
  return <div className="welcome">
    <Sparkles size={28} /><h1>What are we building?</h1>
    {project ? <>
      <p>Ask Devtonic about {project} or start with a suggestion.</p>
      {['Explain this project', 'Review my changes', 'What’s left before launch?'].map(prompt =>
        <button key={prompt} onClick={() => suggest(prompt)}>{prompt}</button>)}
    </> : <>
      <p>Open a trusted project folder to chat with Devtonic.</p>
      <button onClick={pick}><FolderOpen size={15} />Open folder</button>
    </>}
  </div>;
}

function Activity({ chat }) {
  const [expanded, setExpanded] = useState(true);
  return <div className="msg hermes">
    <div className="who">Devtonic</div>
    <div className="activity-box turn-feed">
      <button className="activity-head" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
        <ChevronRight size={13} /><span className="dot busy" />
        {chat.stopping ? 'Stopping' : chat.reviewing ? 'File review' : 'Working'} · Turn {chat.turn} · {clock(chat.elapsed)}
      </button>
      {expanded && <div className="activity-body"><span className="dot busy" />{chat.status}</div>}
    </div>
  </div>;
}

function Transcript({ suggest }) {
  const { state: { chat, review }, act, notify } = useStudio();
  const ready = useChatReady();
  const scroll = useRef(null);
  const follow = useRef(true);
  const pin = () => {
    const el = scroll.current;
    if (follow.current && el?.clientHeight) el.scrollTop = el.scrollHeight;
  };
  useLayoutEffect(() => {
    // rc-dock may hide a mounted pane while a turn completes.
    const observer = new ResizeObserver(pin);
    observer.observe(scroll.current);
    return () => observer.disconnect();
  }, []);
  useLayoutEffect(() => { follow.current = true; }, [chat.turn]);
  useLayoutEffect(pin, [chat.messages.length, chat.busy, chat.canRetry]);
  return <div className="chat-scroll" ref={scroll} onScroll={({ currentTarget: el }) => {
    if (el.clientHeight) follow.current = el.scrollHeight - el.scrollTop - el.clientHeight < 60;
  }}>
    {!chat.messages.length && <Welcome suggest={suggest} />}
    {chat.messages.map((message, index) => <Message key={index} {...message} notify={notify} />)}
    {chat.busy && <Activity key={chat.turn} chat={chat} />}
    {chat.canRetry && <button className="tb-btn chat-retry" disabled={review.locked || !ready}
      onClick={() => act('chat.retry', destination(chat))} title="Retry the last prompt without resuming the queue">
      <RotateCcw size={13} /> Retry
    </button>}
  </div>;
}

function PromptQueue({ submit, canSubmit, summary = false }) {
  const { state: { chat, review }, act } = useStudio();
  const ready = useChatReady();
  const { pending, paused, busy, stopping } = chat;
  const actions = busy && !summary && !review.locked;
  if (!pending.length && !actions) return null;
  return <div className="prompt-queue">
    {pending.length > 0 && <>
      <div className="queue-heading">
        <span role="status">{pending.length} queued{paused && ' · Paused'}</span>
        {paused && !busy && <button className="queue-resume" disabled={review.locked || !ready}
          onClick={() => act('chat.resume', destination(chat))}>Resume queue</button>}
      </div>
      <ol aria-label="Queued prompts">
        {pending.map((text, index) => <li className="queue-row" key={index}>
          <span>{index + 1}.</span>
          <span title={summary ? undefined : text}>{summary ? `Chat prompt · ${[...text].length.toLocaleString()} characters` : text}</span>
          <button title="Remove from queue" aria-label={`Remove queued prompt ${index + 1}`} disabled={review.locked}
            onClick={() => act('chat.remove', { ...scope(chat), index })}><X size={14} /></button>
        </li>)}
      </ol>
    </>}
    {actions && <div className="queue-actions">
      {stopping ? <span role="status">Stopping…</span> : <button className="queue-interrupt" disabled={!canSubmit}
        onClick={() => submit(true)} title="Stop this turn and run your prompt next (Ctrl or Cmd + Enter)">Interrupt &amp; send</button>}
      <button className="queue-add" disabled={!canSubmit} onClick={() => submit()} title="Send after the current turn (Enter)">Queue</button>
    </div>}
  </div>;
}

function Stop({ compact = false }) {
  const { state: { chat }, act } = useStudio();
  return <button className={compact ? 'send-btn stop-turn' : 'tb-btn agent-stop'} disabled={!chat.canStop}
    title="Stop (Esc)" aria-label="Stop turn and pause queue" onClick={() => act('chat.stop', scope(chat))}>
    <Square size={14} />{!compact && 'Stop'}
  </button>;
}

function ChatHeader({ hasDraft }) {
  const { state, act, confirm, open, writing } = useStudio();
  const { chat, project, review, setup } = state;
  const disabled = routeLocked(state, writing) || !project;
  const ready = useChatReady();
  const full = chat.chats.length >= 8;
  const status = chat.stopping ? 'Stopping…' : chat.busy ? 'Working…' : chat.pending.length ? 'Queue paused'
    : review.locked ? 'Review pending' : !project ? 'Open a folder' : !ready ? 'Set up chat' : 'Ready';
  async function close() {
    if ((hasDraft || chat.turn) && !await confirm('Discard this chat, its draft and review history?')) return;
    act('chat.close', scope(chat));
  }
  return <div className="chat-meta">
    <span className="session-picker">
      <select className="session-select" aria-label="Conversation" value={chat.id} disabled={disabled}
        onChange={e => act('chat.select', { ...scope(chat), target: Number(e.target.value) })}>
        {chat.chats.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
      </select>
      <ChevronDown size={14} aria-hidden />
    </span>
    <button className="icon-action" aria-label="New chat" disabled={disabled || full}
      title={full ? 'Close a chat first (eight open)' : 'New chat'} onClick={() => act('chat.new', scope(chat))}>
      <MessageSquarePlus />
    </button>
    <button className="icon-action" aria-label="Close chat" title="Close chat" disabled={disabled} onClick={close}><X /></button>
    <button className="icon-action chat-profile" aria-label={`Profile: ${setup.profile}. Open settings`}
      title={`Profile: ${setup.profile} · Open settings`} onClick={() => open('settings')}>
      <UserRound /><span>{setup.profile}</span>
    </button>
    <span className="turn-status" role="status" title={chat.busy ? chat.status : status}>
      <span className={`dot${chat.busy ? ' busy' : status !== 'Ready' ? ' attention' : ''}`} />{status}
    </span>
  </div>;
}

// The parent gets only the active text for Review. Inactive buffers and their dirty
// guard stay in this mounted renderer, keyed by a non-reused conversation ID.
function useDrafts() {
  const { state: { chat }, draft, setDraft, markDirty } = useStudio();
  const drafts = useRef(new Map());
  const active = useRef(chat.id);
  function remember(id, text) {
    if (text) drafts.current.set(id, text);
    else drafts.current.delete(id);
    markDirty('chat', drafts.current.size > 0);
  }
  function edit(text, id = chat.id) {
    if (active.current === null) return;
    remember(id, text);
    if (active.current === id) setDraft(text);
  }
  const saved = drafts.current.get(chat.id) || '';
  useLayoutEffect(() => {
    if (active.current !== chat.id) {
      active.current = chat.id;
      for (const id of drafts.current.keys()) {
        if (!chat.chats.some(item => item.id === id)) drafts.current.delete(id);
      }
      edit(saved);
    } else if (saved !== draft) {
      remember(chat.id, draft);
    }
  }, [chat.id, draft]);
  useLayoutEffect(() => () => { active.current = null; }, []);
  return { input: active.current === chat.id ? draft : saved, edit, drafts };
}

export default function Chat() {
  const { state, act, open, notify, writing } = useStudio();
  const { project, review, chat } = state;
  const { input, edit, drafts } = useDrafts();
  const composer = useRef(null);
  const previous = useRef(chat.id);
  const inFlight = useRef(false);
  const [sending, setSending] = useState(false);
  const ready = useChatReady();
  const canSubmit = !sending && !chat.missing && !review.locked && !!project && ready && !!input.trim();
  const queued = chat.busy || !!chat.pending.length;
  useEffect(() => {
    const focus = () => composer.current?.focus();
    window.addEventListener('studio:focus-chat', focus);
    return () => window.removeEventListener('studio:focus-chat', focus);
  }, []);
  useLayoutEffect(() => {
    if (previous.current !== chat.id && composer.current?.clientHeight) composer.current.focus();
    previous.current = chat.id;
  }, [chat.id]);
  useLayoutEffect(() => {
    const el = composer.current;
    if (el && !CSS.supports('field-sizing', 'content')) {
      el.style.height = 'auto';
      el.style.height = `${el.scrollHeight}px`;
    }
  }, [input, chat.id]);
  function suggest(text) {
    edit(input ? `${input}\n\n${text}` : text);
    composer.current?.focus();
  }
  async function submit(interrupt = false) {
    if (inFlight.current || !input.trim()) return;
    if (review.locked) return notify('Finish or cancel the file review before sending.');
    if (!project) return notify('Open a trusted project folder first.');
    if (chat.missing) return notify('Agent adapter not found. Check Agent setup.');
    if (!ready) return notify('Set up a provider and model before sending.');
    if (!canSubmit || (interrupt && chat.stopping)) return;
    inFlight.current = true;
    setSending(true);
    composer.current?.focus();
    const sent = await act('chat.send', { ...destination(chat), text: input, interrupt: chat.busy && interrupt });
    // Keep rejected text and edits made while waiting for native admission. If the
    // user has already typed a follow-up, remove just the acknowledged prefix.
    const current = drafts.current.get(chat.id);
    if (sent && current?.startsWith(input)) edit(current.slice(input.length), chat.id);
    inFlight.current = false;
    setSending(false);
  }
  function keyDown(event) {
    if (event.nativeEvent.isComposing || event.keyCode === 229) return;
    if (event.key === 'Escape' && chat.canStop) {
      event.preventDefault();
      event.stopPropagation();
      if (!event.repeat) act('chat.stop', scope(chat));
    } else if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault();
      if (!event.repeat) submit(event.ctrlKey || event.metaKey);
    }
  }
  return <div className="panel-body conversation suite-chat">
    <ChatHeader hasDraft={!!input} />
    <Transcript key={chat.id} suggest={suggest} />
    <div className="composer">
      {chat.missing && <button className="chat-hint" onClick={() => open('help')}>Agent not found · Open setup help <ArrowUpRight size={13} /></button>}
      {!chat.missing && !ready && <button className="chat-hint" data-action="setup" disabled={routeLocked(state, writing)}
        onClick={() => openSetup()}>Set up chat <ArrowUpRight size={13} /></button>}
      {review.locked && <button className="chat-hint" onClick={() => open('review')}>File review · Open review <ArrowUpRight size={13} /></button>}
      <PromptQueue submit={submit} canSubmit={canSubmit} />
      <textarea key={chat.id} ref={composer} className="chat-input" rows={2} value={input} aria-label="Message Devtonic"
        placeholder={queued && !review.locked ? 'Queue a follow-up…' : 'Message Devtonic…'} spellCheck={false} autoComplete="off"
        onChange={e => edit(e.target.value)} onKeyDown={keyDown} />
      <div className="compose-tools">
        <ModelPicker key={chat.id} />
        <button className="icon-action chat-review" aria-label="Review files" disabled={!project}
          title="Review files · Preview selected files with this draft" onClick={() => open('review')}>
          <FileDiff /><span>Review files</span>
        </button>
        {chat.busy ? <Stop compact /> : <button className="send-btn" disabled={!canSubmit}
          aria-label={queued ? 'Add to paused queue' : 'Send'} onClick={() => submit()}
          title={queued ? 'Add to paused queue' : 'Send (Enter) · Shift+Enter for a new line'}><ArrowUp size={18} /></button>}
      </div>
    </div>
  </div>;
}

export function Agents() {
  const { state: { chat, agent }, open } = useStudio();
  const working = chat.busy && !chat.stopping;
  return <div className="panel-body agents-panel suite-agents">
    <header><h2>Live activity</h2>
      <button className="icon-action" onClick={() => open('chat')}>Open chat <ArrowUpRight /></button>
    </header>
    <div className="agent-scroll">
      <div className="agent-card">
        <article className="agent-turn">
          <div className="agent-line">
            <span className="agent-name"><Bot size={17} />Devtonic</span>
            <span className={`agent-status${working ? ' active' : ''}`} role="status">
              {working ? <span className="agent-bars" aria-hidden><i /><i /><i /></span> : <Clock3 size={12} />}
              {chat.busy ? chat.stopping ? 'Stopping' : 'Working' : chat.pending.length ? 'Queue paused' : 'Idle'}
            </span>
            {!!chat.turn && <span className="agent-elapsed" title="Elapsed time">{clock(chat.elapsed)}</span>}
          </div>
          <h3>{chat.turn ? `${chat.reviewing ? 'File review · ' : ''}Turn ${chat.turn} · ${chat.status}` : 'No active turn'}</h3>
          {working && <div className="agent-track" aria-hidden><div /></div>}
          {chat.canRetry && <p>Retry available in chat.</p>}
        </article>
        <PromptQueue summary />
        {chat.busy && <footer><Stop /></footer>}
      </div>
      <section className="agent-details">
        <h2>Embedded Agent</h2>
        <dl>
          <dt>Provider</dt><dd>{chat.provider || 'Not selected'}</dd>
          <dt>Model</dt><dd>{chat.model || 'Not selected'}</dd>
          <dt>Agent SHA</dt><dd>{agent || 'Source / unknown'}</dd>
        </dl>
        <ProfileButton />
        <p>{chat.missing ? 'Agent adapter not found.' : 'One turn at a time. Text only, no tools or remote workers.'} File reviews use a separate session. Stop cannot recall data already sent to a provider.</p>
      </section>
    </div>
  </div>;
}
