import React, { useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import { ArrowDown, ArrowUp, ArrowUpRight, BookOpenText, Bot, Check, ChevronDown, ChevronRight, Clock3, Copy,
  FileDiff, FolderOpen, FolderPlus, History, MessageSquarePlus, Pencil, Plus, RotateCcw, Search, ShieldAlert, ShieldCheck,
  Sparkles, Square, UserRound, X } from 'lucide-react';
import { useStudio } from './bridge.js';
import { preview, tiers } from './config-options.mjs';
import WorkspaceSettings from './WorkspaceSettings.jsx';
import { WorkerMessage, WorkerSummary } from './Workers.jsx';
import { HistorySettings } from './History.jsx';
import { AccessSettings } from './AccessSettings.jsx';
import { accessLabel } from './access-state.mjs';
import { matchingChats, nextChatIndex } from './chat-switcher.mjs';
import { createDraftSaver } from './chat-drafts.mjs';
import { UpdateSettings } from './AppUpdates.jsx';
import { CatalogNotice, EndpointField, ModelField, ProviderField, modelDraft, openSetup, useCatalog } from './ModelFields.jsx';
import { connected, routeArgs, routeLocked, validModel, validProfile } from './model-options.mjs';
import Markdown from './Markdown.jsx';
import './chat.css';

const scope = ({ id, version }) => ({ id, version });
const chatName = chat => chat.chats.find(item => item.id === chat.id)?.name;
const destination = chat => ({ ...scope(chat), provider: chat.provider, model: chat.model });
const clock = seconds => Number.isFinite(seconds)
  ? [Math.floor(seconds / 60), seconds % 60].map(n => String(n).padStart(2, '0')).join(':') : '';

function useChatReady() {
  const { state: { chat, setup } } = useStudio();
  const { entries } = useCatalog();
  return validModel(chat.model) && connected(entries.find(entry => entry.id === chat.provider), setup);
}

function ProfileButton({ disabled = false }) {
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
  return <button type="button" className="tb-btn" aria-label="Use profile model"
    title={chat.turn || chat.canRetry ? 'Start a new chat to use the profile model' : ready ? `Use ${setup.profile} · ${setup.model}` : 'Set up a profile model'}
    disabled={loading || disabled || routeLocked(state, writing) || !!chat.turn || chat.canRetry} onClick={load}>
    {loading ? 'Loading…' : 'Use profile model'}
  </button>;
}

function RouteForm({ onApplied, disabled, setSaving }) {
  const { state: { chat, setup, project, workspace }, call, notify } = useStudio();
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
  const pinned = !!chat.pins?.model;
  const profile = setup.model ? `${setup.provider} · ${setup.model}` : 'Not set';
  const current = pinned ? `${chat.pins.provider} · ${chat.pins.model}` : profile;
  const pinNotice = workspace?.slot ? 'Model pinned to this workspace.' : 'Model pinned until you leave this temporary workspace.';
  const edit = next => { setError(''); setDraft(next); };
  async function apply(action, args, message) {
    if (disabled || !args) return;
    setSaving(true);
    setError('');
    try {
      if (await call(action, args) === false) return;
      notify(message);
      onApplied?.();
    } catch (err) { setError(err.message); notify(err.message); }
    finally { setSaving(false); }
  }
  if (!entries.length) return <CatalogNotice error={catalogError} disabled={disabled} />;
  return <div className="suite-route">
    <div className="route-scope">
      <p>Profile default: {profile}</p>
      {project && <p>{pinned ? `Pinned to workspace: ${current}` : 'Workspace follows the profile default.'}</p>}
      {chat.ownRoute && <p>This chat uses its own model.</p>}
      {chat.ownRoute && <button className="tb-btn" data-action="follow-model" disabled={disabled}
        onClick={() => apply('chat.followModel', scope(chat), 'This chat now follows the workspace model.')}>Follow workspace</button>}
      {pinned && <button className="tb-btn" data-action="reset-model" disabled={disabled}
        onClick={() => apply('chat.resetModel', scope(chat), 'Workspace now follows the profile model.')}>Use profile default for workspace</button>}
    </div>
    <ProviderField entries={entries} value={draft.provider} disabled={disabled}
      onChange={id => edit(modelDraft(entries.find(item => item.id === id), setup, chat))} />
    {draft.provider && !entry && <span className="model-warning" role="alert">Provider unavailable. Choose another provider.</span>}
    <ModelField entry={entry} value={draft.model} disabled={disabled} onChange={model => edit({ ...draft, model })} />
    {local && !onApplied && <EndpointField value={draft.endpoint} disabled={disabled} onChange={endpoint => edit({ ...draft, endpoint })} />}
    {entry && <div className="route-connection">
      <span>{local ? onApplied && ready ? setup.endpoint : 'Local server' : codex ? ready ? 'Sign-in saved' : 'Sign-in needed'
        : ready ? 'Key saved · not verified' : 'API key needed'}</span>
      {(local || !onApplied || !ready) && <button className="tb-btn" data-action="configure" disabled={disabled}
        onClick={() => { onApplied?.(); openSetup(draft); }}>
        {local ? 'Browse local models' : codex ? ready ? 'Reconnect' : 'Connect ChatGPT / Codex' : ready ? 'Replace API key' : 'Add API key'}
      </button>}
    </div>}
    {project && <p>Pinning changes this chat and all chats following the workspace.
      {' '}{workspace?.slot ? 'Pins stay with this window when you reopen it.' : 'Temporary workspace: pins last until you leave.'}
      {' '}Changing models starts a fresh session without sending earlier messages.</p>}
    {error && <span role="alert" className="model-warning">{error}</span>}
    <div className="route-actions">
      {project && <>
        <button className="tb-btn" data-action="chat-only" disabled={disabled || !route || !changed}
          onClick={() => apply('chat.route', route, 'Model applied to this chat only.')}>Use for this chat</button>
        <button className="tb-btn active" data-action="apply" disabled={disabled || !route || (pinned && !chat.ownRoute && !changed)}
          onClick={() => apply('chat.pinModel', route, pinNotice)}>Pin to workspace</button>
      </>}
      {!onApplied && <button className="tb-btn" data-action="save" disabled={disabled || !save}
        onClick={() => apply('setup.save', save, 'Profile default saved. Workspace pins and chat overrides are unchanged.')}>Save as default</button>}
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
  const { state, open, writing, setConfigPage } = useStudio();
  const { chat, setup } = state;
  const [saving, setSaving] = useState(false);
  const locked = routeLocked(state, writing);
  const disabled = locked || saving;
  const form = <RouteForm key={JSON.stringify([chat.id, chat.provider, chat.model, chat.ownRoute, chat.pins?.model, setup.provider, setup.model, setup.endpoint])}
    onApplied={onApplied} disabled={disabled} setSaving={setSaving} />;
  if (onApplied) return form;
  return <section className="panel-body suite-model-settings">
    <header className="studio-bar"><strong>Settings</strong>
      <button className="tb-btn" data-action="setup" disabled={disabled} onClick={() => openSetup()}>Set up chat</button>
      <button className="tb-btn" onClick={() => { setConfigPage('chat'); open('config'); }}>Agent Config</button>
      <button className="icon-action" onClick={() => open('chat')}>Open chat <ArrowUpRight /></button>
    </header>
    <div className="route-scroll">
      <UpdateSettings />
      {locked && <p role="status">Finish the current turn, queue, review or save before changing your profile or chat model.</p>}
      <Profiles disabled={disabled} setSaving={setSaving} />
      <div className="route-card">
        <h2>Chat model</h2>
        <p>Save as default updates unpinned workspaces in this profile. Set the default reasoning effort in Agent Config.</p>
        {form}
        {!chat.turn && setup.model && !chat.pins?.model && !chat.ownRoute && <ProfileButton disabled={saving} />}
      </div>
      <WorkspaceSettings />
      <HistorySettings />
      <AccessSettings saving={saving} />
    </div>
  </section>;
}

function ModelPicker() {
  const { state, writing, open } = useStudio();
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
  const source = chat.ownRoute ? 'This chat only' : chat.pins?.model ? 'Pinned to workspace' : 'Profile default';
  return <>
    <button ref={toggle} className="chat-model" aria-label="Choose model" title={`${source}: ${label}`}
      data-pinned={!chat.ownRoute && !!chat.pins?.model} disabled={routeLocked(state, writing)}
      aria-expanded={expanded} aria-haspopup={state.project ? 'dialog' : undefined}
      onClick={() => state.project ? setExpanded(!expanded) : open('settings')}>
      <span>{chat.model && <span className="model-provider">{chat.provider} · </span>}{chat.model || label}</span><ChevronDown size={12} />
    </button>
    {expanded && <div className="chat-route-pop" ref={popup} role="dialog" aria-label="Chat model"
      onKeyDown={e => { if (e.key === 'Escape') { e.stopPropagation(); close(); } }}>
      <div><strong>Chat model</strong>
        <button className="icon-action" aria-label="Close model selector" onClick={close}><X /></button>
      </div>
      <ModelSettings onApplied={close} />
    </div>}
  </>;
}

const effortKey = 'agent.reasoning_effort';

// The profile supplies the choices and default, but only the active workspace
// owns this edit. Keep the in-flight guard above the keyed toolbar.
function useReasoningEffort(sending) {
  const { state, call, dirty, writing, markWriting, notify } = useStudio();
  const { chat, config, project, workspace } = state;
  const { effort: saving, ...otherWrites } = writing || {};
  const [choices, setChoices] = useState([]);
  const pending = useRef(false);
  const available = !!config?.revision && !config.error;
  useEffect(() => {
    if (!available) return;
    let live = true;
    call('config.schema').then(schema => {
      const options = schema?.live?.[effortKey];
      if (live && Array.isArray(options) && options.every(v => typeof v === 'string')) setChoices(options);
    }, error => { if (live) notify(error.message); });
    return () => { live = false; };
  }, [call, available, notify]);
  const pinned = Object.hasOwn(chat.pins || {}, 'effort');
  const value = pinned ? chat.effort : 'inherit';
  const reason = !project ? 'Open a folder to pin effort, or set the profile default in Config.'
    : !available || !choices.includes(chat.effort) ? 'Reasoning effort unavailable. Check Config.'
    : dirty?.config ? 'Save or discard your Config changes first.'
    : sending || routeLocked(state, otherWrites) ? 'Finish the turn, queue, review or save first.' : '';
  async function change(next) {
    if (reason || saving || pending.current || value === next || (next !== 'inherit' && !choices.includes(next))) return;
    pending.current = true;
    markWriting('effort', true);
    try {
      const effort = next === 'inherit' ? null : next;
      if (await call('chat.effort', { ...scope(chat), effort }) === false) return;
      notify(effort === null ? 'Workspace now follows the profile effort.'
        : `Effort pinned to this workspace${workspace?.slot ? '' : ' until you leave'}: ${effort || 'Default'}.`);
    } catch (error) { notify(error.message); }
    finally { pending.current = false; markWriting('effort', false); }
  }
  const title = saving ? 'Saving reasoning effort…' : reason || 'Effort';
  return <select className="chat-effort" aria-label="Reasoning effort" title={title} value={value} data-pinned={pinned}
    aria-description={reason || (pinned ? 'Pinned to this workspace' : 'Using profile default')}
    disabled={!!reason || !!saving} onChange={event => change(event.target.value)}>
    <optgroup label="Use profile default"><option value="inherit">{config?.[effortKey] || 'Default'}</option></optgroup>
    <optgroup label="Pin to workspace">
      {choices.map(option => <option key={option} value={option}>{option || 'Default'}</option>)}
    </optgroup>
  </select>;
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

const Message = React.memo(function Message({ who, remote, text, notify, model, tier, elapsed, stats, showStats, showCost,
  gitRun, openGitReview }) {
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
  const details = model && [tier ? `Auto · ${tiers[tier]} → ${model}` : model,
    showStats && clock(elapsed), showStats && stats?.tokens != null && `${stats.tokens.toLocaleString()} tokens`,
    showCost && stats?.cost].filter(Boolean).join(' · ');
  return <div className={`msg ${who}`}>
    <div className="who">{who === 'user' ? (remote ? 'You · Phone' : 'You') : 'Devtonic'}
      <button className="icon-action" aria-label="Copy message" title={copied ? 'Copied' : 'Copy message'} onClick={copy}>
        {copied ? <Check /> : <Copy />}
      </button>
    </div>
    <Markdown className="bubble" text={text} />
    {who === 'hermes' && gitRun && <button className="tb-btn" onClick={() => openGitReview({ id: gitRun, title: 'Chat changes' })}>
      <FileDiff size={13} /> Review changes</button>}
    {details && <small className="turn-details">{details}</small>}
  </div>;
});

function Welcome({ suggest }) {
  const { state: { project }, pick, newProject } = useStudio();
  return <div className="welcome">
    <Sparkles size={28} /><h1>What are we building?</h1>
    {project ? <>
      <p>Ask Devtonic about {project} or start with a suggestion.</p>
      {['Explain this project', 'Review my changes', 'What’s left before launch?'].map(prompt =>
        <button key={prompt} onClick={() => suggest(prompt)}>{prompt}</button>)}
    </> : <>
      <p>Start a project or open a trusted folder.</p>
      <button onClick={newProject}><FolderPlus size={15} />New project</button>
      <button onClick={pick}><FolderOpen size={15} />Open folder</button>
    </>}
  </div>;
}

function Activity({ chat }) {
  const [expanded, setExpanded] = useState(true);
  const { state: { config }, open } = useStudio();
  const current = chat.plan?.find(row => row.status === 'in_progress');
  return <div className="msg hermes">
    <div className="who">Devtonic</div>
    <div className="activity-box turn-feed">
      <button className="activity-head" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
        <ChevronRight size={13} /><span className="dot busy" />
        {chat.stopping ? 'Stopping' : chat.reviewing ? 'File review' : 'Working'} · Turn {chat.turn} · {clock(chat.elapsed)}
      </button>
      {expanded && <><div className="activity-body"><span className="dot busy" />{chat.status}
        {chat.tier && ` · Auto → ${chat.actualModel}`}
        {chat.received > 0 && ` · ${chat.received.toLocaleString()} characters received`}</div>
        {config?.['display.tool_progress'] && chat.activity?.slice(-4).map((line, i) =>
          <div className="activity-body" key={i}>{line}</div>)}
        {config?.['display.tool_progress'] && !!chat.plan?.length && <button type="button" className="activity-body plan-link"
          onClick={() => open('plan')}>{current?.content || 'View tasks'} <ArrowUpRight size={13}/></button>}</>}
    </div>
  </div>;
}

function Transcript({ suggest }) {
  const { state: { chat, review, config }, act, notify, open, openGitReview } = useStudio();
  const ready = useChatReady();
  const scroll = useRef(null);
  const content = useRef(null);
  const pinnedTop = useRef(0);
  const pausedTop = useRef(0);
  const [away, setAway] = useState(false);
  function latest() {
    const el = scroll.current;
    if (!el?.clientHeight) return;
    el.scrollTop = el.scrollHeight;
    pinnedTop.current = el.scrollTop;
    setAway(false);
  }
  function track(event) {
    const el = scroll.current;
    if (!el?.clientHeight) return;
    const top = el.scrollTop;
    if (pinnedTop.current === null) {
      // A resize can clamp scrollTop and fire scroll. Record the lower offset
      // without consuming a pending downward scroll before its event arrives.
      const previous = pausedTop.current;
      pausedTop.current = event ? top : Math.min(previous, top);
      if (!event || top <= previous) return;
    }
    // A previous pin's scroll event can arrive after the next message grows.
    // Only movement up, not the larger gap by itself, means the reader left.
    if (el.scrollHeight - top - el.clientHeight <= 24) {
      pinnedTop.current = top;
      setAway(false);
    } else if (pinnedTop.current !== null && top < pinnedTop.current) {
      pinnedTop.current = null;
      pausedTop.current = top;
      setAway(true);
    }
  }
  function follow() {
    track(); // Layout can also win the race with a real user scroll.
    if (pinnedTop.current !== null) latest();
  }
  useLayoutEffect(() => {
    // The dock can hide a mounted chat. Its viewport also stays the same
    // size while a message, tool feed or late font layout grows inside it.
    const observer = new ResizeObserver(follow);
    observer.observe(scroll.current);
    observer.observe(content.current);
    return () => observer.disconnect();
  }, []);
  useLayoutEffect(() => {
    pinnedTop.current = 0;
    setAway(false);
    latest();
  }, [chat.turn]);
  useLayoutEffect(follow, [chat.messages.length, chat.messages.at(-1)?.text, chat.busy, chat.canRetry,
    chat.status, chat.activity?.at(-1), chat.received]);
  return <><div className="chat-scroll" ref={scroll} onScroll={track}>
    <div className="chat-log" ref={content}>
      {!chat.messages.length && <Welcome suggest={suggest} />}
      {chat.messages.map((message, index) => message.who === 'worker'
        ? <WorkerMessage key={message.run + message.status} {...message} /> : <Message key={index} {...message} notify={notify}
        openGitReview={openGitReview} showCost={config?.['display.show_cost']} showStats={config?.['suite.show_stats']} />)}
      {!!chat.requests?.length && <button className="tb-btn env-hint" onClick={() => open('secrets')}>
        Open Secrets · {chat.requests.join(', ')} <ArrowUpRight size={13}/></button>}
      {chat.busy && <Activity key={chat.turn} chat={chat} />}
      {chat.canRetry && <button className="tb-btn chat-retry" disabled={review.locked || !ready}
        onClick={() => act('chat.retry', destination(chat))} title="Retry the last prompt without resuming the queue">
        <RotateCcw size={13} /> Retry
      </button>}
    </div>
  </div>
    {away && <div className="chat-jump"><button className="tb-btn" data-action="chat-latest"
      type="button" onClick={latest} title="Jump to the latest message"><ArrowDown size={14}/> Latest</button></div>}
  </>;
}

function PromptQueue({ submit, canSubmit, summary = false, editing, setEditing, inputRef }) {
  const { state: { chat, review, config }, act, notify } = useStudio();
  const ready = useChatReady();
  const { pending, paused, busy, stopping } = chat;
  const actions = busy && !summary && !review.locked;
  // Stop remains available during cancellation only for a pinned interrupt.
  const priority = stopping && chat.canStop;
  const [saving, setSaving] = useState(false);
  const queue = useRef(null);
  const stale = editing && editing.version !== chat.version;
  const canSave = editing && !stale && !review.locked && !saving && !!editing.text.trim();
  function focusRow(index) {
    // The entire queue can disappear on Cancel. Don't follow the shared ref
    // into another conversation if a switch wins the race with the next frame.
    const input = queue.current && inputRef?.current;
    requestAnimationFrame(() => {
      if (!input?.clientHeight || inputRef.current !== input) return;
      const button = queue.current?.querySelectorAll('.queue-edit')[index];
      (button && !button.disabled ? button : input).focus();
    });
  }
  function cancel() {
    setEditing(null);
    focusRow(editing.index);
  }
  async function save() {
    if (!canSave) return;
    setSaving(true);
    // Use the original version, not the current row: a turn can finish while typing.
    if (await act('chat.edit', editing)) cancel();
    setSaving(false);
  }
  async function move(index, target) {
    if (await act('chat.move', { ...scope(chat), index, target })) {
      focusRow(target);
      notify(`Moved queued prompt ${index + 1} to position ${target + 1}.`);
    }
  }
  if (!pending.length && !actions && !editing) return null;
  return <div className="prompt-queue" ref={queue}>
    {pending.length > 0 && <>
      <div className="queue-heading">
        <span role="status">{pending.length} queued{priority ? ' · Replacement next' : paused ? ' · Paused' : ''}
          {priority && paused && pending.length > 1 && ' · remaining paused'}</span>
        {paused && !busy && <button key={chat.version} className="queue-resume" disabled={review.locked || !ready}
          onClick={() => act('chat.resume', destination(chat))}>Resume queue</button>}
      </div>
      <ol aria-label="Queued prompts">
        {pending.map((text, index) => <li className="queue-row" key={`${chat.version}:${index}`} data-editing={!stale && editing?.index === index}>
          <span>{index + 1}.</span>
          <span title={summary ? undefined : text}>{summary ? `Chat prompt · ${[...text].length.toLocaleString()} characters` : text}</span>
          {!summary && <>
            <button className="queue-edit" title="Edit queued prompt" aria-label={`Edit queued prompt ${index + 1}`}
              disabled={review.locked || !!editing || (priority && index === 0)}
              onClick={() => setEditing({ ...scope(chat), index, text })}><Pencil size={13} /></button>
            <button className="queue-up" title="Move up" aria-label={`Move queued prompt ${index + 1} up`}
              disabled={review.locked || !!editing || index <= (priority ? 1 : 0)} onClick={() => move(index, index - 1)}><ArrowUp size={14} /></button>
            <button className="queue-down" title="Move down" aria-label={`Move queued prompt ${index + 1} down`}
              disabled={review.locked || !!editing || index === pending.length - 1 || (priority && index === 0)}
              onClick={() => move(index, index + 1)}><ArrowDown size={14} /></button>
          </>}
          <button title="Remove from queue" aria-label={`Remove queued prompt ${index + 1}`} disabled={review.locked}
            onClick={() => act('chat.remove', { ...scope(chat), index })}><X size={14} /></button>
        </li>)}
      </ol>
    </>}
    {editing && <div className="queue-editor" onKeyDown={e => {
      if (e.nativeEvent.isComposing || e.keyCode === 229 || saving) return;
      if (e.key === 'Escape' || (e.key === 'Enter' && (e.ctrlKey || e.metaKey))) {
        e.preventDefault();
        e.stopPropagation();
        if (!e.repeat) e.key === 'Escape' ? cancel() : save();
      }
    }}>
      <label>Editing queued prompt {editing.index + 1}
        <textarea autoFocus={!stale} rows={3} spellCheck={false} readOnly={saving || stale || review.locked}
          value={editing.text} onChange={e => setEditing({ ...editing, text: e.target.value })} />
      </label>
      <span role="status">{stale ? 'Queue changed. Copy your edits before closing.' : 'The original stays queued until you save.'}</span>
      <button disabled={saving} onClick={cancel}>Cancel</button>
      <button className="queue-save" disabled={!canSave} onClick={save} title="Save changes (Ctrl or Cmd + Enter)">Save</button>
    </div>}
    {actions && <div className="queue-actions" key={chat.version}>
      {stopping ? <span role="status">Stopping…</span> : <button className="queue-interrupt" disabled={!canSubmit}
        onClick={() => submit(true)} title="Stop this turn and run your prompt next (Ctrl or Cmd + Enter)">Interrupt &amp; send</button>}
      <button className="queue-add" disabled={!canSubmit} onClick={() => submit()}
        title={`Send after the current turn${config?.['display.busy_input_mode'] === 'interrupt' ? '' : ' (Enter)'}`}>Queue</button>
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

function ChatAccess({ disabled }) {
  const { state: { chat, config }, access, act, open } = useStudio();
  const enabled = !!chat.projectTools;
  const full = enabled && !!access?.full;
  const review = !!config?.['suite.review_tools'];
  const mode = accessLabel(enabled, access, review);
  const detail = access?.count === null ? 'Saved rules and Full access are unavailable.'
    : full ? 'Worker chains, their gates and Git actions run without asking.' : review ? 'Ask before sharing files, edits and output unless allowed.'
      : 'Reads, edits and checked output are automatic. Review commands that run project code or discard work.';
  const title = enabled ? `${mode}. ${detail} Desktop Chat can read and update shared tasks and phases. Switch to Chat only.`
    : `Chat only. Turn on project tools for this chat. ${access?.full ? 'Full access applies only to project-enabled chats in this tab.' : detail}`;
  const settings = access?.full ? 'Turn off Full access in Settings → Danger zone'
    : access?.count === null || access?.count ? 'Manage permissions in Settings → Agent permissions' : '';
  const phone = chat.busy && chat.remoteTurn;
  return <div className="chat-access" data-full={full}>
    <button type="button" aria-label="Project tools" aria-pressed={enabled} disabled={disabled} title={title}
      onClick={() => act('chat.access', { ...scope(chat), enabled: !enabled })}>
      {full ? <ShieldAlert size={14} aria-hidden /> : <ShieldCheck size={14} aria-hidden />}{mode}
    </button>
    {phone ? <span role="status">{chat.remoteWork ? 'Phone turn · project work' : 'Phone turn · chat only'}</span>
      : full ? <span>Tools run without asking</span>
      : access?.full ? <span>Full access off here</span>
      : enabled && !!access?.count && <span>Matches auto-approved</span>}
    {settings && <button type="button" className="access-settings" title={settings} aria-label={settings}
      onClick={() => open('settings')}>Settings</button>}
  </div>;
}

function ChatOptions({ ready, sending, predicted }) {
  const { state, act, open, writing } = useStudio();
  const { project, chat, review, workers } = state;
  const locked = routeLocked(state, writing) || sending;
  const pairs = chat.contextPairs;
  const reviewContext = `Review saved context · ${pairs} ${pairs === 1 ? 'exchange' : 'exchanges'} · not sent by default. `
    + `If approved, included on your next turn with ${chat.model} only.`;
  const different = predicted && predicted.model !== chat.model;
  const context = different ? `Saved context applies on your next turn with ${chat.model} only. Auto currently points to ${predicted.model}.`
    : `Saved context included on your next turn with ${chat.model} only.`;
  return <>
    {project && <ChatAccess disabled={locked} />}
    <div className="chat-links">
      {chat.missing && <button className="chat-hint" onClick={() => open('help')}>Agent not found · Setup help <ArrowUpRight size={13} /></button>}
      {!chat.missing && !ready && <button className="chat-hint" data-action="setup" disabled={locked}
        onClick={() => openSetup()}>Set up chat <ArrowUpRight size={13} /></button>}
      {review.locked && <button className="chat-hint" data-action="open-review" onClick={() => open('review')}>
        Open file review <ArrowUpRight size={13} /></button>}
      {!!pairs && <button type="button" className="chat-hint" title={reviewContext} aria-label={reviewContext} disabled={locked}
        onClick={() => act('chat.context', scope(chat))}>Review saved context <span>({pairs}) · Not sent</span></button>}
      {chat.contextReady && <span className="chat-context" role="status" title={context} aria-label={context}>
        <History size={14} aria-hidden />Saved context · {different ? 'Not included' : 'Next turn'}
      </span>}
      {project && workers && <button type="button" className="chat-workers" onClick={() => open('workers')}
        title="Manage background worker chains">Workers <ArrowUpRight size={13} /></button>}
      {project && <button type="button" className="chat-learning" onClick={() => open('learning')}
        aria-label="Skills & Tools" title="Learn skills, tools & memory"><BookOpenText size={14} aria-hidden /><span>Skills</span></button>}
    </div>
  </>;
}

function ChatSwitcher({ disabled, navigate }) {
  const { state: { chat }, act } = useStudio();
  const [mode, setMode] = useState('');
  const [text, setText] = useState('');
  const [index, setIndex] = useState(0);
  const [saving, setSaving] = useState(false);
  const id = useId();
  const popup = useRef(null);
  const trigger = useRef(null);
  const active = useRef(null);
  const rename = mode === 'rename';
  const results = matchingChats(chat.chats, text);
  const current = results[index];
  const title = chatName(chat);
  function toggle(event, next) {
    trigger.current = event.currentTarget;
    setText(next === 'rename' ? title : '');
    setIndex(0);
    setMode(mode === next ? '' : next);
  }
  function close() {
    setMode('');
    trigger.current?.focus();
  }
  useEffect(() => {
    if (!mode) return;
    if (disabled) { setMode(''); return; }
    const dismiss = event => {
      if (!popup.current?.contains(event.target) && !trigger.current?.contains(event.target)) setMode('');
    };
    document.addEventListener('pointerdown', dismiss, true);
    document.addEventListener('focusin', dismiss);
    return () => {
      document.removeEventListener('pointerdown', dismiss, true);
      document.removeEventListener('focusin', dismiss);
    };
  }, [mode, disabled]);
  useEffect(() => { active.current?.scrollIntoView({ block: 'nearest' }); }, [index, text, mode]);
  function select(target) {
    if (disabled) return;
    if (mode) close();
    if (target !== chat.id) navigate('chat.select', { target });
  }
  async function save(event) {
    event.preventDefault();
    if (saving || disabled || !text.trim()) return;
    setSaving(true);
    if (text.trim() === title || await act('chat.rename', { ...scope(chat), name: text.trim() })) close();
    setSaving(false);
  }
  function keyDown(e) {
    if (e.nativeEvent.isComposing || e.keyCode === 229) return;
    if (e.key === 'Escape') {
      e.preventDefault();
      e.stopPropagation();
      close();
    } else if (!rename && e.target.tagName === 'INPUT') {
      if (e.key === 'ArrowUp' || e.key === 'ArrowDown') {
        e.preventDefault();
        setIndex(nextChatIndex(e.key, index, results.length));
      } else if (e.key === 'Enter') {
        e.preventDefault();
        if (current && !e.repeat) select(current.id);
      }
    }
  }
  return <>
    <span className="session-picker">
      <select className="session-select" aria-label="Conversation" title={title} value={chat.id} disabled={disabled}
        onChange={e => select(Number(e.target.value))}>
        {chat.chats.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
      </select>
      <ChevronDown size={14} aria-hidden />
    </span>
    <button className="icon-action" aria-label="Search chats" title="Search chats" disabled={disabled}
      aria-haspopup="dialog" aria-expanded={mode === 'search'} onClick={e => toggle(e, 'search')}><Search /></button>
    <button className="icon-action" aria-label="Rename chat" title="Rename chat" disabled={disabled}
      aria-haspopup="dialog" aria-expanded={rename} onClick={e => toggle(e, 'rename')}><Pencil /></button>
    {mode && !disabled && <div ref={popup} className="chat-switcher" role="dialog" aria-label={rename ? 'Rename chat' : 'Search chats'} onKeyDown={keyDown}>
      <div><strong>{rename ? 'Rename chat' : 'Switch chat'}</strong>
        <button className="icon-action" aria-label="Close chat switcher" onClick={close}><X /></button>
      </div>
      {rename ? <form onSubmit={save}>
        <input autoFocus className="chat-name" aria-label="Chat name" maxLength={80} autoComplete="off" value={text}
          onFocus={e => e.target.select()} onChange={e => setText(e.target.value)} readOnly={saving} />
        <button className="tb-btn" type="submit" disabled={saving || !text.trim()}>Save</button>
      </form> : <>
        <input autoFocus className="chat-search" role="combobox" aria-label="Search chats" placeholder="Search by chat name"
          aria-controls={id} aria-expanded="true" aria-autocomplete="list" aria-activedescendant={current ? `${id}-${current.id}` : undefined}
          autoComplete="off" spellCheck={false} value={text} onChange={e => { setText(e.target.value); setIndex(0); }} />
        <div id={id} role="listbox" aria-label="Open chats">
          {results.map((item, i) => <div key={item.id} role="option" id={`${id}-${item.id}`} aria-selected={chat.id === item.id}
            ref={index === i ? active : null} data-active={index === i} onMouseDown={e => e.preventDefault()} onClick={() => select(item.id)}>
            <span>{item.name}</span>{item.id === chat.id && <Check size={14} aria-hidden />}
          </div>)}
        </div>
        {!results.length && <span role="status">No matching chats.</span>}
      </>}
    </div>}
  </>;
}

function ChatHeader({ hasDraft, navigate }) {
  const { state, confirm, open, writing } = useStudio();
  const { chat, project, review, setup } = state;
  const disabled = routeLocked(state, writing) || !project;
  const ready = useChatReady();
  const full = chat.chats.length >= 8;
  const status = chat.stopping ? 'Stopping…' : chat.busy ? 'Working…' : chat.pending.length ? 'Queue paused'
    : review.locked ? 'Review pending' : !project ? 'Open a folder' : !ready ? 'Set up chat' : 'Ready';
  async function close() {
    if (hasDraft || chat.turn || chat.messages.length || chat.pendingWorkers) {
      const workers = chat.pendingWorkers || chat.messages.some(message => message.who === 'worker');
      const warning = workers ? ' Closing this chat does not stop workers. Use Workers to stop a chain.' : '';
      if (!await confirm(`Discard this chat, its draft and review history?${warning}`)) return;
    }
    navigate('chat.close');
  }
  return <div className="chat-meta">
    <ChatSwitcher disabled={disabled} navigate={navigate} />
    <button className="icon-action" aria-label="New chat" disabled={disabled || full}
      title={full ? 'Close a chat first (eight open)' : 'New chat'} onClick={() => navigate('chat.new')}>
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

// Only the active draft goes to Review. Workspace saves go to the native
// profile, never browser storage, and are scoped to this mounted epoch.
function useDrafts() {
  const { state: { chat, workspace }, draft, setDraft, markDirty, saveView } = useStudio();
  const drafts = useRef(null);
  if (!drafts.current) drafts.current = new Map(Object.entries(workspace?.view.drafts || {}).map(([id, text]) => [Number(id), text]));
  const active = useRef(chat.id);
  const [saver] = useState(() => workspace?.slot ? createDraftSaver(
    () => saveView({ drafts: Object.fromEntries(drafts.current) }), value => markDirty('chat', value),
  ) : null);
  function remember(id, text) {
    if (text) drafts.current.set(id, text);
    else drafts.current.delete(id);
    if (saver) saver.schedule(text ? 350 : 0);
    else markDirty('chat', drafts.current.size > 0);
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
  useLayoutEffect(() => () => { saver?.dispose(); active.current = null; }, [saver]);
  return { input: active.current === chat.id ? draft : saved, edit, drafts, saver };
}

export default function Chat() {
  const { state, act, open, notify, markDirty, setConfigPage, writing } = useStudio();
  const { project, review, chat, config } = state;
  const { input, edit, drafts, saver } = useDrafts();
  const auto = config?.routes?.[chat.provider]?.enabled;
  const predicted = auto && preview(config, chat, input);
  const interruptOnEnter = chat.busy && !chat.stopping && config?.['display.busy_input_mode'] === 'interrupt';
  // An original prompt can start while the user is editing it. Keep the
  // unsent replacement with that conversation, never with a reused row.
  const [queueDrafts, setQueueDrafts] = useState(() => new Map());
  const editing = queueDrafts.get(chat.id);
  function setEditing(value) {
    setQueueDrafts(previous => {
      const next = new Map(previous);
      if (value) next.set(chat.id, value);
      else next.delete(chat.id);
      return next;
    });
  }
  useLayoutEffect(() => {
    const active = new Set(chat.chats.map(item => item.id));
    const retained = new Map([...queueDrafts].filter(([id]) => active.has(id)));
    if (retained.size !== queueDrafts.size) setQueueDrafts(retained);
    markDirty('queue', retained.size > 0);
  }, [chat.chats, queueDrafts, markDirty]);
  const composer = useRef(null);
  const [focusVersion, setFocusVersion] = useState(null);
  const inFlight = useRef(false);
  const [sending, setSending] = useState(false);
  const ready = useChatReady();
  const effort = useReasoningEffort(sending);
  const canSubmit = !sending && !writing?.effort && !writing?.config && !chat.missing && !review.locked && !!project && ready && !!input.trim();
  const queued = chat.busy || !!chat.pending.length;
  useEffect(() => {
    const focus = () => composer.current?.focus();
    window.addEventListener('studio:focus-chat', focus);
    return () => window.removeEventListener('studio:focus-chat', focus);
  }, []);
  async function navigate(name, args) {
    // A successful scoped action advances exactly one revision. Its reply and
    // React's commit can arrive in either order; never focus a later phone switch.
    if (await act(name, { ...scope(chat), ...args })) setFocusVersion(chat.version + 1);
  }
  useLayoutEffect(() => {
    if (focusVersion === chat.version && composer.current?.clientHeight) composer.current.focus();
  }, [focusVersion, chat.version]);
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
    saver?.pause();
    try {
      const sent = await act('chat.send', { ...destination(chat), text: input, interrupt: chat.busy && interrupt });
      // Keep rejected text and edits made while waiting for native admission. If the
      // user has already typed a follow-up, remove just the acknowledged prefix.
      const current = drafts.current.get(chat.id);
      if (sent && current?.startsWith(input)) edit(current.slice(input.length), chat.id);
    } finally {
      saver?.resume();
      inFlight.current = false;
      setSending(false);
    }
  }
  function keyDown(event) {
    if (event.nativeEvent.isComposing || event.keyCode === 229) return;
    if (event.key === 'Escape' && chat.canStop) {
      event.preventDefault();
      event.stopPropagation();
      if (!event.repeat) act('chat.stop', scope(chat));
    } else if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault();
      if (!event.repeat) submit(interruptOnEnter || event.ctrlKey || event.metaKey);
    }
  }
  // Retire held activations on a phone switch or revision, but keep the
  // composer focused while the same chat advances during typing.
  const actionKey = `${chat.id}:${chat.version}`;
  return <div className="panel-body conversation suite-chat">
    <ChatHeader key={actionKey} hasDraft={!!input || !!editing} navigate={navigate} />
    <Transcript key={chat.id} suggest={suggest} />
    <div key={`status-${chat.id}`} className="chat-status" role="group" aria-label="Chat status and actions">
      <ChatOptions key={chat.version} ready={ready} sending={sending} predicted={predicted} />
      {predicted && <div className="route-prediction" role="status">{tiers[predicted.tier]} → {predicted.model}
        {!!chat.turn && predicted.model !== chat.sessionModel && ' · fresh session'}</div>}
      <PromptQueue inputRef={composer} submit={submit} canSubmit={canSubmit} editing={editing} setEditing={setEditing} />
    </div>
    <div className="composer">
      <textarea key={chat.id} ref={composer} className="chat-input" rows={2} value={input} aria-label="Message Devtonic"
        placeholder={interruptOnEnter ? 'Enter interrupts & sends…' : queued && !review.locked ? 'Queue a follow-up…' : 'Message Devtonic…'} spellCheck={false} autoComplete="off"
        onChange={e => edit(e.target.value)} onKeyDown={keyDown} />
      <div key={`tools-${actionKey}`} className="compose-tools">
        <ModelPicker />
        {effort}
        <button type="button" className={`chat-router auto-mode${auto ? ' enabled' : ''}`} aria-label="Configure Auto routing"
          title={auto ? 'Auto routing enabled · Edit tiers' : 'Configure automatic model switching'}
          onClick={() => { setConfigPage('auto'); open('config'); }}>Auto{auto && ' on'}</button>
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
  const { state: { chat, agent, review }, open } = useStudio();
  const working = chat.busy && !chat.stopping;
  const last = !chat.busy && !!chat.turn && chat.status !== 'Ready';
  const phase = chat.stopping ? 'Stopping' : working ? 'Working' : chat.pending.length ? 'Queue paused'
    : review.locked ? 'Review pending' : 'Idle';
  const heading = chat.busy ? 'Current turn' : last ? 'Last turn' : 'No active turn';
  const details = chat.reviewing || chat.status === 'Review ready' ? ' · File review' : chat.busy ? ' · Chat' : '';
  return <div className="panel-body agents-panel suite-agents">
    <header><h2>Live activity</h2>
      <button className="icon-action" onClick={() => open('chat')}>Open chat <ArrowUpRight /></button>
    </header>
    <div className="agent-scroll">
      <div className="agent-card">
        <article className="agent-turn" aria-label={heading}>
          <div className="agent-line">
            <span className="agent-name"><Bot size={17} />Devtonic</span>
            <span className={`agent-status${working ? ' active' : ''}`} role="status">
              {working ? <span className="agent-bars" aria-hidden><i /><i /><i /></span> : <Clock3 size={12} aria-hidden />}
              {phase}
            </span>
            {(chat.busy || last) && <span className="agent-elapsed" role="timer" aria-label="Elapsed time" title="Elapsed time">{clock(chat.elapsed)}</span>}
          </div>
          <h3>{chatName(chat)}</h3>
          <div className="agent-phase" role="status" aria-atomic="true">
            <span>{heading}{(chat.busy || last) && ` ${chat.turn}${details}`}</span>
            <strong>{chat.busy || last ? chat.status : review.locked ? 'Review pending' : 'Start a turn in Chat'}</strong>
          </div>
          {working && <div className="agent-track" aria-hidden><div /></div>}
          <dl className="agent-route" aria-label="Selected route">
            <dt>Provider</dt><dd>{chat.provider || 'Not selected'}</dd>
            <dt>Model</dt><dd>{chat.actualModel || chat.model || 'Not selected'}{chat.tier && ` · Auto · ${tiers[chat.tier]}`}</dd>
          </dl>
          {chat.canRetry && <p>Retry available in chat.</p>}
        </article>
        <PromptQueue summary />
        {chat.busy && <footer><Stop /></footer>}
      </div>
      <WorkerSummary />
      <section className="agent-details">
        <h2>Embedded Agent</h2>
        <dl><dt>Agent SHA</dt><dd>{agent || 'Source / unknown'}</dd></dl>
        <ProfileButton />
        <p>Final replies appear in Chat. Saved project tasks live in <button className="agent-progress" onClick={() => open('progress')}>Progress</button>.</p>
        <p><button className="agent-progress" onClick={() => open('plan')}>Current tasks</button> shows the in-memory checklist.</p>
        <p>{chat.missing ? 'Agent adapter not found.' : 'One turn per window. Use Chat only to disable project tools.'} File reviews use a separate session. Stop cannot undo completed actions or recall data sent to a provider.</p>
      </section>
    </div>
  </div>;
}
