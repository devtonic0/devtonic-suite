import { useLayoutEffect, useRef, useState } from 'react';
import { draftLabel, validSteps, windowTitle } from '../session.mjs';
import { PhoneBuild } from './updates.jsx';
import { ArrowDown, ArrowUp, Bot, Check, ChevronRight, Circle, CircleCheck, CircleDot, Flag, Folder, History as Clock,
  ListChecks, Menu, MessageSquare, Pause, Play, RotateCcw, Search, Settings as Gear, ShieldCheck, Square, SquarePen,
  Unlink as Disconnect, Workflow, X } from 'lucide-react';

const tabs = { Chat: MessageSquare, History: Clock, Agents: Bot, Workers: Workflow, Tasks: ListChecks, Mission: Flag, Settings: Gear };
const title = row => row?.name || 'Untitled chat';
const locked = chat => chat.busy || chat.queue > 0;
const olderLink = 'Update Suite and the phone app. If you paired before the update, copy your drafts, unlink and pair again to enable Workers and saved tasks.';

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
  const { draft, action, data: { chat, work } } = state;
  const transcript = useRef(null), content = useRef(null), textarea = useRef(null);
  const pinnedTop = useRef(0);
  const [away, setAway] = useState(false);
  const [selection, select] = useState(null);
  const target = JSON.stringify([chat.version, chat.provider, chat.model]);
  const available = work?.canPrompt && !locked(chat);
  const project = !!available && selection === target;
  useLayoutEffect(() => { if (!available || selection !== target) select(null); }, [available, selection, target]);
  const sendable = (project || chat.canSend) && !locked(chat) && !action && draft.trim().length > 0;
  const reason = chat.sendReason || (!chat.busy && chat.queue ? 'Finish queued prompts on your computer.'
    : chat.busy ? chat.status || 'Working…' : 'Check the active chat on your computer.');
  function latest() {
    const el = transcript.current;
    if (!el) return;
    el.scrollTop = el.scrollHeight;
    pinnedTop.current = el.scrollTop;
    setAway(false);
  }
  function trackPosition() {
    const el = transcript.current;
    if (!el) return;
    // A delayed scroll event from our last pin can arrive after another reflow.
    // A bigger gap alone is not a scroll up: the reader must have moved, too.
    if (el.scrollHeight - el.clientHeight - el.scrollTop <= 24) {
      pinnedTop.current = el.scrollTop;
      setAway(false);
    } else if (pinnedTop.current !== null && el.scrollTop < pinnedTop.current) {
      pinnedTop.current = null;
      setAway(true);
    }
  }
  function follow() {
    trackPosition(); // A poll may win the race with the user's scroll event.
    if (pinnedTop.current !== null) latest();
  }
  const last = chat.messages.at(-1)?.text;
  useLayoutEffect(follow, [last, chat.messages.length]);
  useLayoutEffect(() => {
    // The keyboard resizes the viewport; reflow and same-length snapshots resize its contents.
    const resize = new ResizeObserver(follow);
    resize.observe(transcript.current);
    resize.observe(content.current);
    return () => resize.disconnect();
  }, []);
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
    if (!sendable) return;
    select(null);
    if (await phone.act(project ? 'work' : 'send', chat)) latest();
  }
  return <div className="conversation">
    <div ref={transcript} className="transcript" role="log" aria-label="Conversation" onScroll={trackPosition}>
      {!chat.messages.length && <div className="empty"><MessageSquare/><h2>Start a conversation</h2>
        <p>Messages appear here and on your computer.</p></div>}
      <div ref={content}>{chat.messages.map(({ who, text }, i) => <article className={'message ' + who} key={i}>
        {who !== 'system' && <small>{who === 'user' ? 'You' : 'Devtonic'}</small>}<div dir="auto">{text}</div>
      </article>)}</div>
    </div>
    {away && <button className="latest" onClick={latest}><ArrowDown/>Latest</button>}
    {(action || locked(chat) || (!project && !chat.canSend)) && <button className="activity" onClick={() => visit('Agents')}>
      <span>{action === 'send' || action === 'work' ? 'Sending…' : reason}</span><ChevronRight/>
    </button>}
    <form className="composer" onSubmit={send}>
      <div className="row"><textarea aria-label="Message" ref={textarea} placeholder="Message Devtonic" rows={1} dir="auto"
        autoCorrect="off" autoComplete="off" spellCheck={false} disabled={!!action}
        value={draft} onChange={e => phone.edit(chat, e.target.value)}/>
        {/* A held press must not transfer to another turn or action after a poll. */}
        {chat.canStop ? <button key={'stop-' + chat.version} type="button" className="round danger" aria-label="Stop turn" disabled={!!action}
          onClick={() => phone.act('stop', chat)}><Square/></button>
          : <button key={`${project ? 'work' : 'send'}:${target}:${sendable}`} type="submit" className="round"
            aria-label={project ? 'Send project prompt' : 'Send message'} disabled={!sendable}><ArrowUp/></button>}
      </div>
      {work && <div key={target} className="choice" role="group" aria-label="Message access">
        <button type="button" aria-pressed={!project} disabled={!!action} onClick={() => select(null)}>Chat only</button>
        <button type="button" aria-pressed={project} disabled={!!action || !available} onClick={() => select(target)}>Project work</button>
      </div>}
      {project ? <p className="work-note">This turn can edit files and run commands under desktop permissions.</p>
        : work && !work.canPrompt && chat.canSend && <p className="work-note">{work.promptReason || 'Check project access on your computer.'}</p>}
      <footer>{!work && <><ShieldCheck/>Chat only</>}<span>{draftLabel(draft, chat.model)}</span></footer>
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
    <p>{chat.status}</p>{chat.sendReason && chat.sendReason !== chat.status && <p>{chat.sendReason}</p>}
    <Fields entries={{ Provider: chat.provider, Model: chat.model, Queued: chat.queue }}/>
    {chat.canStop && <button key={`${chat.id}:${chat.version}`} className="secondary danger" onClick={() => phone.act('stop', chat)} disabled={disabled}><Square/>Stop turn</button>}
  </section><Checklist chat={chat}/></>;
}
function Checklist({ chat }) {
  return <><small>Turn checklist</small><section className="surface stack">
    {chat.plan.length ? <><Progress done={chat.plan.filter(item => item.status === 'completed').length} count={chat.plan.length}/>
      {chat.plan.map((item, i) => <Item key={i} {...item} stopped={!chat.busy}/>)}</> : <p>No checklist reported for this turn.</p>}
  </section></>;
}
function Tasks({ chat, tasks }) {
  return <><Checklist chat={chat}/><small>Saved project progress</small><section className="surface stack">
    {tasks?.count ? <>
      <Progress done={tasks.done} count={tasks.count}/>
      {tasks.items.length < tasks.count && <p>Showing {tasks.items.length} of {tasks.count} tasks. See the full list in Progress on your computer.</p>}
      {tasks.items.map((item, i) => <Item key={i} {...item}/>)}
    </> : <p>{tasks === undefined ? olderLink
      : tasks === null ? 'Saved progress is unavailable. Check Progress on your computer.' : 'No saved tasks yet.'}</p>}
  </section></>;
}

const workerStatus = { starting: 'Starting', running: 'Running', pausing: 'Pausing after stage', paused: 'Paused',
  gate: 'Waiting for gate', stopping: 'Stopping', stopped: 'Stopped', failed: 'Failed', done: 'Completed', interrupted: 'Interrupted' };

function Worker({ row, chat, phone, disabled }) {
  const [confirm, setConfirm] = useState(false);
  const gate = row.status === 'gate';
  async function control(name) {
    setConfirm(false);
    await phone.act(name, chat, row);
  }
  return <section className="surface stack" aria-label={'Worker run ' + row.id}>
    <div className="row"><Workflow className="accent"/><h2>{workerStatus[row.status]}</h2><small className="run-id">Run {row.id.slice(0, 8)}</small></div>
    <Progress done={row.done} count={row.count}/>
    {row.phase && <p>{row.phase}</p>}
    {row.canResume && !confirm && <p>Continuing this chain may incur model charges.</p>}
    {confirm && row.canStop ? <>
      <p>Stop this chain?<bdi className="run-id">{row.id}</bdi>Remaining stages will be canceled. Completed changes will not be undone.</p>
      <div className="worker-actions" key="confirm">
        <button className="secondary" onClick={() => setConfirm(false)}>Cancel</button>
        <button className="secondary danger" disabled={disabled} onClick={() => control('workerStop')}>Confirm stop</button>
      </div>
    </> : (row.canStop || row.canPause || row.canResume) && <div className="worker-actions" key="controls">
      {row.canPause && <button className="secondary" disabled={disabled} onClick={() => control('workerPause')}><Pause/>Pause after stage</button>}
      {row.canResume && <button className="secondary" disabled={disabled} onClick={() => control('workerResume')}>
        {gate ? <RotateCcw/> : <Play/>}{gate ? 'Recheck gate' : row.status === 'pausing' ? 'Cancel pause' : 'Resume'}
      </button>}
      {row.canStop && <button className="secondary danger" disabled={disabled} onClick={() => setConfirm(true)}><Square/>Stop chain</button>}
    </div>}
  </section>;
}
function Launch({ state, currentWindow, phone, disabled }) {
  const { chat, work } = state.data;
  const { steps, queue } = state.workerDraft ?? {};
  const [review, setReview] = useState(null);
  const heading = useRef(null);
  const name = title(chat.chats.find(row => row.id === chat.id));
  const target = JSON.stringify([state.data.window, currentWindow, chat.id, chat.version, name, chat.provider, chat.model, queue]);
  const ready = work.canStart && !locked(chat) && !disabled;
  const reviewing = ready && !!steps && review?.target === target && review.steps.length === steps.length &&
    steps.every((step, i) => step === review.steps[i]);
  useLayoutEffect(() => {
    if (!reviewing) setReview(null);
    if (reviewing) heading.current.focus();
  }, [reviewing]);
  const reason = !work.canStart || locked(chat) ? <p>{work.startReason || 'Finish the current turn and queued prompts first.'}</p> : null;
  if (!steps) return <><button className="primary" disabled={!ready} onClick={() => phone.editWorker(chat, { steps: [''], queue: false })}>
    <Workflow/>New worker</button>{reason}</>;
  const setSteps = steps => phone.editWorker(chat, { steps, queue });
  function start() {
    if (!reviewing) return;
    setReview(null);
    return queue ? phone.act('workerQueue', chat) : phone.act('workerStart', chat, steps);
  }
  const description = 'Runs scripts/chain/queue.mjs on your computer to choose up to 32 stages. Only use a project queue you trust.';
  if (reviewing) return <section className="surface stack launch" key="review">
    <h2 tabIndex={-1} ref={heading}>Review worker launch</h2>
    <Fields entries={{ Project: currentWindow, Chat: name, Provider: chat.provider, Model: chat.model }}/>
    {queue ? <p>{description}</p> : steps.map((step, i) => <div key={i}>
      <small>Stage {i + 1} of {steps.length}</small><div className="stage-text" dir="auto">{step}</div>
    </div>)}
    <p>Each stage can incur model charges, share project files, edit files and run commands under desktop permissions. Workers may continue after you disconnect.</p>
    <button className="secondary" onClick={() => setReview(null)}>Edit request</button>
    <button className="primary" onClick={start}>Confirm start</button>
  </section>;
  const valid = queue || validSteps(steps);
  return <section className="surface stack launch" key="edit">
    <h2>New worker</h2>
    <div className="choice" role="group" aria-label="Worker source">
      <button aria-pressed={!queue} disabled={disabled} onClick={() => phone.editWorker(chat, { steps, queue: false })}>Custom stages</button>
      <button aria-pressed={queue} disabled={disabled} onClick={() => phone.editWorker(chat, { steps, queue: true })}>Project queue</button>
    </div>
    {queue ? <p>{description}</p> : <>
      <p>Write one prompt for a single worker. Add stages to run a chain in order.</p>
      {steps.map((step, i) => <div key={i}>
        <div className="row"><small>Stage {i + 1}</small>
          {steps.length > 1 && <button key={steps.length} className="danger" aria-label={`Remove stage ${i + 1}`} disabled={disabled}
            onClick={() => setSteps(steps.filter((_, n) => n !== i))}><X/></button>}</div>
        <textarea aria-label={`Stage ${i + 1}`} rows={3} dir="auto" disabled={disabled} value={step}
          placeholder="What should the worker do?" autoComplete="off" autoCorrect="off" spellCheck={false}
          onChange={e => setSteps(steps.map((old, n) => i === n ? e.target.value : old))}/>
      </div>)}
      <p className={!valid && steps.every(Boolean) ? 'limit' : ''}>Use 1–32 nonempty plain text stages, up to 4,000 characters each and 100,000 UTF-8 bytes total.</p>
      <button className="secondary" disabled={disabled || steps.length >= 32} onClick={() => setSteps([...steps, ''])}>Add stage</button>
    </>}
    {reason}
    <button key={target} className="primary" disabled={!ready || !valid} onClick={() => setReview({ target, steps })}>Review launch</button>
    <button disabled={disabled} onClick={() => phone.editWorker(chat, null)}>Cancel</button>
  </section>;
}
function Workers({ state, currentWindow, phone, disabled }) {
  const { chat, work, workers } = state.data;
  return <>
    {work ? <Launch key={`${state.data.window}:${chat.id}`} {...{ state, currentWindow, phone, disabled }}/> :
      <p>To start workers, save drafts, update Suite, unlink and pair again with Allow project work on your computer.</p>}
    {workers?.length ? <><p>Stopping a chain does not stop the chat.</p>
      {workers.map(row => <Worker key={`${state.data.window}:${row.id}:${row.revision}`} {...{ row, chat, phone, disabled }}/>)}</> :
      <section className="surface"><p>{workers === undefined ? olderLink
        : workers === null ? 'Worker status is unavailable. Check Workers on your computer.' : 'No worker runs yet.'}</p></section>}
  </>;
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
function UnavailableDrafts({ drafts, phone, disabled }) {
  const [review, setReview] = useState(null);
  // Polls can recreate the same list, or replace it with different drafts of the same count.
  const matches = list => !!review && list?.length === review.drafts.length && review.drafts.every(({ key, label, text }, i) =>
    list[i].key === key && list[i].label === label && list[i].text === text);
  const open = matches(drafts);
  useLayoutEffect(() => { if (!open) setReview(null); }, [open]);
  function discard() {
    const latest = phone.read();
    if (!latest.action && matches(latest.unavailableDrafts)) return phone.discardUnavailable();
  }
  if (!open) return <button className="secondary" onClick={() => setReview({ drafts })}>Review unavailable drafts</button>;
  return <section className="surface stack recovery">
    <h2>Unavailable drafts</h2>
    <p>These drafts belong to windows or chats you can’t open. Select any text you want to copy. Nothing will be sent.</p>
    {drafts.map(({ key, label, text }) => <label key={key}>
      <bdi>{label}</bdi>
      <textarea readOnly value={text} rows={3} dir="auto" autoComplete="off" autoCorrect="off" spellCheck={false}/>
    </label>)}
    {review.confirm ? <>
      <p>Discard all drafts shown here? This can’t be undone.</p>
      <button key="keep" className="secondary" onClick={() => setReview({ drafts })}>Keep drafts</button>
      <button key="confirm" className="secondary danger" disabled={disabled} onClick={discard}>Confirm discard</button>
    </> : <>
      <button key="hide" className="secondary" onClick={() => setReview(null)}>Hide drafts</button>
      <button key="discard" className="secondary danger" disabled={disabled} onClick={() => setReview({ drafts, confirm: true })}>Discard unavailable drafts</button>
    </>}
  </section>;
}
function Settings({ state, currentWindow, phone, light, setLight, large, setLarge }) {
  const { chat } = state.data;
  return <><small>Linked workspace</small><section className="surface"><Fields entries={{ Workspace: currentWindow,
    Relay: state.host, Provider: chat.provider, Model: chat.model }}/></section>
    <p>{state.data.work ? 'Project work and worker launches use desktop permissions and may incur charges.'
      : 'Messages use Chat only. To start work, pair again with Allow project work.'} Tool approvals stay on the computer.</p>
    <p>{state.data.windows ? 'Switch open workspaces in the menu. Keep the originally linked window open.'
      : 'To switch windows, pair again with Share open workspaces.'}</p>
    {!!state.unavailableDrafts?.length && <UnavailableDrafts drafts={state.unavailableDrafts} phone={phone} disabled={!!state.action}/>}
    <small>Display</small><section className="surface list">
      {[['Dark mode', !light, () => setLight(!light)], ['Larger messages', large, () => setLarge(!large)]].map(([text, checked, toggle]) =>
        <button role="switch" aria-checked={checked} key={text} onClick={toggle}>{text}<i/></button>)}
    </section>
    <Unlink phone={phone} disabled={!!state.action}/>
    <p>This device reconnects automatically when you reopen the same Suite workspace window. Clearing site data removes the link from this device.</p>
    <PhoneBuild phone={phone} busy={!!state.action}/>
  </>;
}

function Navigation({ open, setOpen, trigger, tab, visit, data, workspace, windowLabel, phone, disabled }) {
  const { chat, windows } = data;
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
        <div><small>Workspace{windowLabel}</small><h2><bdi>{workspace}</bdi></h2></div>
        <button aria-label="Close navigation" onClick={() => setOpen(false)}><X/></button>
      </div>
      <nav aria-label="Workspace">
        {windows && <div className="windows">
          <small>Open workspaces</small>
          {windows.map(row => {
            const current = row.id === data.window;
            return <button key={row.id} aria-current={current || undefined} disabled={disabled || current}
              onClick={async () => { if (await phone.switchWindow(row)) { visit('Chat'); setOpen(false); } }}>
              <bdi>{windowTitle(data, row)}</bdi>{current ? <Check/> : <ChevronRight/>}
            </button>;
          })}
        </div>}
        {Object.entries(tabs).map(([name, Icon]) => <button key={name}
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
  const { project, slot, chat, mission, tasks } = state.data;
  const workspace = project || 'Linked workspace';
  const currentWindow = windowTitle(state.data, { id: state.data.window, project: workspace, slot });
  const windowLabel = currentWindow.slice(workspace.length);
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
    <main key={state.data.window ?? state.data.draftScope} inert={open} className={'workspace' + (large ? ' large' : '')}>
      <header className="topbar">
        <button aria-label="Open navigation" aria-haspopup="dialog" aria-expanded={open} aria-controls="navigation"
          onClick={event => { trigger.current = event.currentTarget; setOpen(true); }}><Menu/></button>
        <div><h1>{tab === 'Chat' ? title(active) : tab}</h1>
          <span><i className="dot"/><bdi>{workspace}</bdi><bdi className="window-label">{windowLabel}</bdi></span></div>
        {['Chat', 'History'].includes(tab) && <button className="accent" aria-label="New chat" onClick={() => choose()}
          disabled={disabled || locked(chat)}><SquarePen/></button>}
      </header>
      {state.notice && <div role="alert" className="notice">{state.notice}<button aria-label="Dismiss" onClick={phone.dismiss}><X/></button></div>}
      {tab === 'Chat' ? <Chat key={chat.id} {...{ state, phone, visit }}/> : <div className="page" key={tab}>
        {tab === 'History' && <History {...{ chat, choose, disabled }}/>}
        {tab === 'Agents' && <Agents {...{ chat, phone, disabled }}/>}
        {tab === 'Workers' && <Workers {...{ state, currentWindow, phone, disabled }}/>}
        {tab === 'Tasks' && <Tasks {...{ chat, tasks }}/>}
        {tab === 'Mission' && <Mission mission={mission}/>}
        {tab === 'Settings' && <Settings {...props} currentWindow={currentWindow}/>}
      </div>}
    </main>
    <Navigation {...{ open, setOpen, trigger, tab, visit, workspace, windowLabel, phone, disabled }} data={state.data}/>
  </div>;
}
