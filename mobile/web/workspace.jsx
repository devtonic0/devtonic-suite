import { useLayoutEffect, useRef, useState } from 'react';
import { draftLabel } from '../session.mjs';
import { PhoneBuild } from './updates.jsx';
import { ArrowDown, ArrowUp, Bot, Check, ChevronRight, Circle, CircleCheck, CircleDot, Flag, Folder, History as Clock,
  Menu, MessageSquare, Search, Settings as Gear, ShieldCheck, Square, SquarePen, Unlink as Disconnect, X } from 'lucide-react';

const tabs = { Chat: MessageSquare, History: Clock, Agents: Bot, Mission: Flag, Settings: Gear };
const title = row => row?.name || 'Untitled chat';
const locked = chat => chat.busy || chat.queue > 0;

export function Unlink({ phone, disabled }) {
  const [confirm, setConfirm] = useState(false);
  if (!confirm) return <button className="secondary danger" disabled={disabled} onClick={() => setConfirm(true)}><Disconnect/>Unlink phone</button>;
  return <div className="surface stack"><h2>Remove this link?</h2>
    <p>Unsaved phone drafts will be lost. Your chats stay on the computer.</p>
    <button className="secondary danger" disabled={disabled} onClick={phone.unlink}>Confirm unlink</button>
    <button className="secondary" onClick={() => setConfirm(false)}>Cancel</button>
  </div>;
}

function Chat({ phone, state, visit }) {
  const { draft, action, data: { chat } } = state;
  const transcript = useRef(null), textarea = useRef(null);
  const [away, setAway] = useState(false);
  const sendable = chat.canSend && !locked(chat) && !action && draft.trim().length > 0;
  function latest() {
    const el = transcript.current;
    if (el) el.scrollTop = el.scrollHeight;
    setAway(false);
  }
  const last = chat.messages.at(-1)?.text;
  useLayoutEffect(() => { if (!away) latest(); }, [last, away, chat.messages.length]);
  useLayoutEffect(() => {
    // Keyboard, rotation and a growing draft can all shrink the log without a new message.
    if (away) return;
    const resize = new ResizeObserver(latest);
    resize.observe(transcript.current);
    return () => resize.disconnect();
  }, [away]);
  function fitDraft() {
    const el = textarea.current;
    el.style.height = 'auto';
    el.style.height = `${el.scrollHeight}px`;
  }
  useLayoutEffect(fitDraft, [draft]);
  useLayoutEffect(() => {
    window.addEventListener('resize', fitDraft);
    return () => window.removeEventListener('resize', fitDraft);
  }, []);
  async function send(event) {
    event.preventDefault();
    if (sendable && await phone.act('send', chat)) latest();
  }
  return <div className="conversation">
    <div ref={transcript} className="transcript" role="log" aria-label="Conversation"
      onScroll={({ currentTarget: el }) => setAway(el.scrollHeight - el.clientHeight - el.scrollTop > 140)}>
      {!chat.messages.length && <div className="empty"><MessageSquare/><h2>Start a conversation</h2>
        <p>Messages appear here and on your computer.</p></div>}
      {chat.messages.map(({ who, text }, i) => <article className={'message ' + who} key={i}>
        {who !== 'system' && <small>{who === 'user' ? 'You' : 'Devtonic'}</small>}<div dir="auto">{text}</div>
      </article>)}
    </div>
    {away && <button className="latest" onClick={latest}><ArrowDown/>Latest</button>}
    {(action || chat.busy || !chat.canSend || chat.queue > 0) && <button className="activity" onClick={() => visit('Agents')}>
      <span>{action === 'send' ? 'Sending…' : !chat.busy && chat.queue ? 'Finish queued prompts on your computer.'
        : chat.busy ? chat.status || 'Working…' : 'Check the active chat on your computer.'}</span><ChevronRight/>
    </button>}
    <form className="composer" onSubmit={send}>
      <div className="row"><textarea aria-label="Message" ref={textarea} placeholder="Message Devtonic" rows={1} dir="auto"
        autoCorrect="off" autoComplete="off" spellCheck={false} disabled={!!action}
        value={draft} onChange={e => phone.edit(chat, e.target.value)}/>
        {/* A held Stop press must never become Send when a poll finishes the turn. */}
        {chat.canStop ? <button key="stop" type="button" className="round danger" aria-label="Stop turn" disabled={!!action}
          onClick={() => phone.act('stop', chat)}><Square/></button>
          : <button key="send" type="submit" className="round" aria-label="Send message" disabled={!sendable}><ArrowUp/></button>}
      </div>
      <footer><ShieldCheck/>Chat only<span>{draftLabel(draft, chat.model)}</span></footer>
    </form>
  </div>;
}

function History({ chat, choose, disabled }) {
  const [query, setQuery] = useState('');
  const results = chat.chats.filter(item => title(item).toLowerCase().includes(query.trim().toLowerCase()));
  return <>
    <label className="search"><Search/><input type="search" aria-label="Search chats" value={query} placeholder="Search chats"
      autoComplete="off" autoCorrect="off" onChange={e => setQuery(e.target.value)}/></label>
    <p>{locked(chat) ? 'Finish the turn and queued prompts on your computer before switching chats.' : 'Switching chats here also switches chats on your computer.'}</p>
    <section className="surface list">
      {!results.length && <p>No matching chats.</p>}
      {results.map(item => <button className="history-item" key={item.id} onClick={() => choose(item.id)}
        disabled={item.id !== chat.id && (disabled || locked(chat))} aria-current={item.id === chat.id}>
        <MessageSquare/><bdi>{title(item)}</bdi>{item.id === chat.id ? <Check/> : <ChevronRight/>}
      </button>)}
    </section>
  </>;
}

function Progress({ done, count }) {
  return <div className="progress"><div className="row"><h2>{done} of {count} complete</h2><strong>{Math.round(done * 100 / count)}%</strong></div>
    <progress aria-label="Progress" max={count} value={done}/></div>;
}
function Item({ text, status, stopped }) {
  const done = ['completed', 'done', 'complete'].includes(status);
  const current = ['in_progress', 'active'].includes(status);
  const Icon = done ? CircleCheck : current ? CircleDot : Circle;
  return <div className="item"><Icon className={done ? 'success' : current && !stopped ? 'accent' : ''}/>
    <div><bdi>{text}</bdi>{status && <p>{current && stopped ? 'Unfinished' : status.replaceAll('_', ' ')}</p>}</div></div>;
}
function Fields({ entries }) {
  return <dl>{Object.entries(entries).map(([name, value]) => <div key={name}>
    <dt>{name}</dt><dd><bdi>{value || value === 0 ? value : 'Not set'}</bdi></dd>
  </div>)}</dl>;
}
function Agents({ chat, phone, disabled }) {
  return <><small>Active conversation</small><section className="surface stack">
    <div className="row"><Bot className="accent"/><h2>{chat.busy ? 'Turn in progress' : 'No active turn'}</h2></div>
    <p>{chat.status}</p><Fields entries={{ Provider: chat.provider, Model: chat.model, Queued: chat.queue }}/>
    {chat.canStop && <button className="secondary danger" onClick={() => phone.act('stop', chat)} disabled={disabled}><Square/>Stop turn</button>}
  </section><small>Turn checklist</small><section className="surface stack">
    {chat.plan.length ? <><Progress done={chat.plan.filter(item => item.status === 'completed').length} count={chat.plan.length}/>
      {chat.plan.map((item, i) => <Item key={i} {...item} stopped={!chat.busy}/>)}</> : <p>No checklist reported for this turn.</p>}
  </section></>;
}
function Mission({ mission }) {
  if (!mission) return <div className="empty"><Flag/><h2>No mission yet</h2><p>Set up Mission in Suite to see progress here.</p></div>;
  return <><small>Workspace progress</small><section className="surface">
    {mission.count ? <Progress {...mission}/> : <p>No saved tasks yet.</p>}</section>
    <small>Up next</small><section className="surface stack">
      {mission.upNext.length ? mission.upNext.map((text, i) => <Item text={text} key={i}/>) : <p>No upcoming tasks.</p>}
    </section><small>Phases</small><section className="surface stack">
      {mission.phases.length ? mission.phases.map((phase, i) => <Item key={i} text={phase.title} status={phase.status}/>) : <p>No phases saved.</p>}
    </section><p>Read only. Edit this mission on your computer.</p></>;
}
function Settings({ state, phone, light, setLight, large, setLarge }) {
  const { project, slot, chat } = state.data;
  return <><small>Linked workspace</small><section className="surface"><Fields entries={{ Workspace: project,
    Window: slot || 'Temporary', Relay: state.host, Provider: chat.provider, Model: chat.model }}/></section>
    <p>Phone messages are chat only. Files, tools and approvals stay on your computer.</p>
    <small>Display</small><section className="surface list">
      {[['Dark mode', !light, () => setLight(!light)], ['Larger messages', large, () => setLarge(!large)]].map(([text, checked, toggle]) =>
        <button role="switch" aria-checked={checked} key={text} onClick={toggle}>{text}<i/></button>)}
    </section>
    <Unlink phone={phone} disabled={!!state.action}/>
    <p>This device reconnects automatically when you reopen the same Suite workspace window. Clearing site data removes the link from this device.</p>
    <PhoneBuild phone={phone} busy={!!state.action}/>
  </>;
}

function Navigation({ open, setOpen, trigger, tab, visit, data: { project, slot, chat } }) {
  const drawer = useRef(null);
  useLayoutEffect(() => {
    // The trigger is recorded on open, so mounting Chat never steals focus.
    if (!open) {
      trigger.current?.focus({ preventScroll: true });
      return;
    }
    const buttons = drawer.current.querySelectorAll('button');
    const first = buttons[0], last = buttons[buttons.length - 1];
    first.focus({ preventScroll: true });
    function keydown(event) {
      if (event.key === 'Escape') setOpen(false);
      if (event.key !== 'Tab') return;
      const edge = event.shiftKey ? first : last;
      if (document.activeElement === edge || !drawer.current.contains(document.activeElement)) {
        event.preventDefault();
        (event.shiftKey ? last : first).focus();
      }
    }
    document.addEventListener('keydown', keydown);
    return () => document.removeEventListener('keydown', keydown);
  }, [open, setOpen, trigger]);
  return <div className="scrim" inert={!open} onClick={event => { if (event.target === event.currentTarget) setOpen(false); }}>
    <section className="drawer" ref={drawer} id="navigation" role="dialog" aria-modal="true" aria-label="Navigation">
      <div className="drawer-title row"><Folder className="accent"/>
        <div><small>Workspace{slot > 1 && ` · Window ${slot}`}</small><h2><bdi>{project}</bdi></h2></div>
        <button aria-label="Close navigation" onClick={() => setOpen(false)}><X/></button>
      </div>
      <nav aria-label="Workspace">{Object.entries(tabs).map(([name, Icon]) => <button key={name}
        onClick={() => { visit(name); setOpen(false); }} aria-current={name === tab ? 'page' : undefined}>
        <Icon/>{name}{name === 'Agents' && chat.busy && <i className="dot"/>}
      </button>)}</nav>
    </section>
  </div>;
}

function useWorkspaceViewport() {
  const shell = useRef(null);
  useLayoutEffect(() => {
    const el = shell.current, viewport = window.visualViewport;
    // Safari moves the visual viewport above the keyboard without changing 100dvh.
    // Leave the layout alone while the user is zooming or panning a zoomed page.
    function size() {
      if (!viewport || viewport.scale !== 1 || !viewport.height) return;
      el.style.height = `${viewport.height}px`;
      el.style.top = `${Math.max(0, viewport.offsetTop)}px`;
    }
    // iOS can still rubber-band a fixed page at a scroll boundary. Cancel only
    // a one-finger vertical drag that no workspace scroller can consume.
    let previous;
    function start({ touches }) {
      previous = touches.length === 1 ? touches[0] : null;
    }
    function move(event) {
      if (!previous || !event.cancelable || event.touches.length !== 1 || (viewport && viewport.scale !== 1)) return;
      const point = event.touches[0];
      const dy = point.clientY - previous.clientY, dx = point.clientX - previous.clientX;
      previous = point;
      if (Math.abs(dy) <= Math.abs(dx)) return;
      const area = event.target.closest('.transcript, .page, .notice, nav, textarea');
      if (!area || (dy > 0 ? area.scrollTop <= 0 : area.scrollHeight - area.clientHeight - area.scrollTop <= 1)) {
        event.preventDefault();
      }
    }
    size();
    viewport?.addEventListener('resize', size);
    viewport?.addEventListener('scroll', size);
    window.addEventListener('resize', size);
    el.addEventListener('touchstart', start, { passive: true });
    el.addEventListener('touchmove', move, { passive: false });
    return () => {
      viewport?.removeEventListener('resize', size);
      viewport?.removeEventListener('scroll', size);
      window.removeEventListener('resize', size);
      el.removeEventListener('touchstart', start);
      el.removeEventListener('touchmove', move);
    };
  }, []);
  return shell;
}

export function Workspace(props) {
  const { state, phone, large } = props;
  const { project, slot, chat, mission } = state.data;
  const [tab, visit] = useState('Chat');
  const [open, setOpen] = useState(false);
  const trigger = useRef(null);
  const shell = useWorkspaceViewport();
  const disabled = !!state.action;
  const active = chat.chats.find(item => item.id === chat.id);
  async function choose(id) {
    if (id === chat.id || await phone.act(id == null ? 'new' : 'select', chat, id)) visit('Chat');
  }
  return <div className="phone-shell" ref={shell}>
    <main inert={open} className={'workspace' + (large ? ' large' : '')}>
      <header className="topbar">
        <button aria-label="Open navigation" aria-haspopup="dialog" aria-expanded={open} aria-controls="navigation"
          onClick={event => { trigger.current = event.currentTarget; setOpen(true); }}><Menu/></button>
        <div><h1>{tab === 'Chat' ? title(active) : tab}</h1>
          <span><i className="dot"/><bdi>{project}</bdi>{slot > 1 && ` · Window ${slot}`}</span></div>
        {['Chat', 'History'].includes(tab) && <button className="accent" aria-label="New chat" onClick={() => choose()}
          disabled={disabled || locked(chat)}><SquarePen/></button>}
      </header>
      {state.notice && <div role="alert" className="notice">{state.notice}<button aria-label="Dismiss" onClick={phone.dismiss}><X/></button></div>}
      {tab === 'Chat' ? <Chat key={chat.id} {...{ state, phone, visit }}/> : <div className="page" key={tab}>
        {tab === 'History' && <History {...{ chat, choose, disabled }}/>}
        {tab === 'Agents' && <Agents {...{ chat, phone, disabled }}/>}
        {tab === 'Mission' && <Mission mission={mission}/>}
        {tab === 'Settings' && <Settings {...props}/>}
      </div>}
    </main>
    <Navigation {...{ open, setOpen, trigger, tab, visit }} data={state.data}/>
  </div>;
}
