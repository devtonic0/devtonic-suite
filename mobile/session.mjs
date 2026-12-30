// One foreground owner. No request (including a periodic refresh) crosses an epoch.
const uncertain = 'Delivery is unconfirmed. Check the conversation before sending again.';
const uncertainLaunch = 'Delivery is unconfirmed. Check Workers before starting again.';
const closed = 'That workspace window closed or is no longer available. Review the current window before continuing.';
const offline = 'Check your connection and reopen the same linked workspace window in Suite. Your phone reconnects automatically. Only unlink here and scan again if Suite no longer lists this phone.';
const publicError = error => ['invitation', 'expired', 'pair', 'storage', 'desktop', 'invalid'].includes(error?.code)
  ? error.message : offline;
const windowKey = data => data.window ?? JSON.stringify([data.slot, data.project]);
const draftKey = data => JSON.stringify([windowKey(data), data.chat.id]);
const listed = (data, id) => data.windows?.some(row => row.id === id);
const isPrompt = name => name === 'send' || name === 'work';
const isLaunch = name => name === 'workerStart' || name === 'workerQueue';
const workerActions = { workerPause: 'canPause', workerResume: 'canResume', workerStop: 'canStop' };

// The link limits Unicode code points, not the UTF-16 units of maxLength.
const messageLimit = 8000;
const overflow = `Edit not applied. Messages are limited to ${messageLimit} characters.`;
function countCodePoints(text) {
  let count = 0;
  for (const _ of text) count++;
  return count;
}
// Keep the same limits at admission and on the wire. Desktop stages allow
// printable Unicode plus line feeds and tabs, with a shared UTF-8 byte budget.
export function validSteps(steps) {
  if (!Array.isArray(steps) || !steps.length || steps.length > 32) return false;
  const encoder = new TextEncoder();
  let bytes = 0;
  for (const step of steps) {
    if (typeof step !== 'string' || step.length > 8000 || !step.trim() ||
        /[^\p{L}\p{M}\p{N}\p{P}\p{S} \n\t]/u.test(step) || countCodePoints(step) > 4000) return false;
    bytes += encoder.encode(step).length;
    if (bytes > 100000) return false;
  }
  return true;
}
export function validMessage(text) {
  return typeof text === 'string' && text.length <= messageLimit * 2 && text.trim().length > 0 &&
    !/[\u0000\ud800-\udfff]/u.test(text) && countCodePoints(text) <= messageLimit;
}
export function draftLabel(draft, model) {
  const count = countCodePoints(draft);
  return count > messageLimit - 500 ? `${count}/${messageLimit}` : model;
}

// Distinguish namesakes without sending full project paths to the phone.
export function windowTitle({ windows }, row) {
  const duplicate = windows.some(item => item.id !== row.id && item.project === row.project && item.slot === row.slot);
  return `${row.project} · Window ${row.slot}${duplicate ? ' · ' + row.id.slice(0, 6) : ''}`;
}

export function createSession(link) {
  let state = { status: 'paused' }, token = 0, invitation, refreshing, selected;
  let unlinkNotice = '';
  const listeners = new Set(), drafts = new Map();
  const prompts = new Set(), launches = new Set();
  // Retain the provenance of held controls across same-window polls, but not
  // across switches (even A -> B -> A) or a replacement pairing.
  const origins = new WeakMap();
  let scope = {};
  function belongs(chat) {
    return state.status === 'online' && chat && (origins.get(chat) === scope ||
      (!state.data.window && !origins.has(chat))); // legacy callers may pass a chat by value
  }
  function warning(data, message = '') {
    return [prompts.has(draftKey(data)) && uncertain, launches.has(windowKey(data)) && uncertainLaunch,
      message].filter(Boolean).join(' ');
  }
  function unconfirmed() {
    if (isPrompt(state.action)) prompts.add(draftKey(state.data));
    if (isLaunch(state.action)) launches.add(windowKey(state.data));
  }
  function show(next) {
    state = next;
    for (const notify of listeners) notify();
  }
  function reset() {
    token++;
    invitation = refreshing = undefined;
    unconfirmed();
    if (selected) scope = {};
  }
  function forget() {
    drafts.clear();
    prompts.clear();
    launches.clear();
    selected = undefined;
    scope = {};
  }
  function welcome(notice = unlinkNotice) {
    forget();
    show({ status: 'welcome', notice });
  }
  function online(data, notice = warning(data), action) {
    unlinkNotice = '';
    if (data.window !== selected) scope = {};
    selected = data.window;
    if (origins.has(data.chat) && origins.get(data.chat) !== scope) data = { ...data, chat: { ...data.chat } };
    origins.set(data.chat, scope);
    show({ status: 'online', data, host: link.host, draft: drafts.get(draftKey(data)) ?? '', notice, action });
  }
  function refused(message) {
    // Keep the delivery warning, not a history of previous refusals.
    show({ ...state, action: null, notice: warning(state.data, message) });
    return false;
  }
  function disconnected(error) {
    link.close();
    show({ status: 'offline', notice: publicError(error) });
  }
  function pause() {
    reset();
    link.close();
    show({ status: 'paused' });
  }
  async function resume() {
    if (state.retrying) return;
    reset();
    const owner = token;
    show(state.status === 'offline' ? { ...state, retrying: true } : { status: 'connecting' });
    try {
      const anchor = await link.resume();
      if (owner !== token) return;
      if (!anchor) return welcome();
      if (!selected || selected === anchor.window) return online(anchor);
      // The handshake reads the anchor. Never expose it briefly, or replay a
      // write, while restoring a different selection on the same pairing.
      const data = listed(anchor, selected) ? await link.request('state', { window: selected }) : anchor;
      if (owner !== token) return;
      if (data.window === selected) return online(data);
      const fallback = data.window === anchor.window ? data : anchor;
      online(fallback, warning(fallback, closed));
    } catch (error) { if (owner === token) disconnected(error); }
  }
  function review(raw) {
    if (state.status !== 'welcome') return;
    try {
      const meta = link.inspect(raw);
      invitation = raw;
      show({ status: 'review', ...meta });
    } catch (error) { welcome(publicError(error)); }
  }
  async function confirm() {
    if (state.status !== 'review') return;
    const owner = token;
    show({ ...state, status: 'pairing' });
    try {
      const pending = link.pair(invitation, code => {
        if (owner === token) show({ ...state, code });
      }, () => {
        if (owner === token) show({ status: 'connecting' });
      });
      invitation = undefined;
      const data = await pending;
      if (owner === token) online(data);
    } catch (error) {
      if (owner !== token) return;
      if (link.saved) disconnected(error);
      else welcome(publicError(error));
    }
  }
  function cancel() {
    if (!['review', 'pairing'].includes(state.status)) return;
    reset();
    link.close();
    welcome();
  }
  async function poll() {
    if (state.status === 'offline') return resume();
    if (state.status !== 'online' || state.action || refreshing) return;
    const owner = token;
    try {
      refreshing = selected ? link.request('state', { window: selected }) : link.request('state');
      const data = await refreshing;
      if (owner !== token) return;
      if (data.window !== selected) return online(data, warning(data, closed));
      const notice = draftKey(data) === draftKey(state.data) ? state.notice : warning(data);
      online(data, notice, state.action);
    } catch (error) {
      if (owner !== token) return;
      // A native dialog can refuse one read. The authenticated connection and
      // draft are still valid; don't replace the composer with a reconnect page.
      if (error?.code === 'desktop') refused(publicError(error));
      else disconnected(error);
    } finally { if (owner === token) refreshing = undefined; }
  }
  // One request at a time. A poll may revoke a capability, drop a window or
  // advance the chat revision, so recheck the captured target after it settles.
  function waitForPoll() {
    const pending = refreshing;
    show({ ...state, action: 'waiting' });
    return pending;
  }
  async function switchWindow(row) {
    const id = row?.id;
    if (state.status !== 'online' || state.action || !listed(state.data, id)) return false;
    const owner = token, origin = scope;
    if (refreshing) {
      try { await waitForPoll(); } catch { return false; }
      if (owner !== token || origin !== scope || state.status !== 'online') return false;
      if (!listed(state.data, id)) return refused(closed);
    }
    show({ ...state, action: 'switchWindow' });
    if (owner !== token) return false;
    try {
      const data = await link.request('state', { window: id });
      if (owner !== token) return false;
      if (data.window !== id) {
        if (data.window === selected) online(data, warning(data, closed));
        else refused(closed);
        return false;
      }
      online(data);
      return true;
    } catch (error) {
      if (owner !== token) return false;
      if (error?.code === 'desktop' || error?.code === 'invalid') return refused(publicError(error));
      disconnected(error);
      return false;
    }
  }
  function edit(chat, text) {
    if (!belongs(chat) || state.data.chat.id !== chat.id || isPrompt(state.action) || typeof text !== 'string') return;
    // Each code point uses at most two units, so large pastes need no scan.
    if (text.length > messageLimit * 2 || (text.length > messageLimit && countCodePoints(text) > messageLimit)) {
      show({ ...state, notice: state.notice || overflow });
      return;
    }
    const key = draftKey(state.data);
    if (text) drafts.set(key, text); else drafts.delete(key);
    show({ ...state, draft: text, notice: state.notice === overflow ? '' : state.notice });
  }
  async function act(name, chat, target) {
    if (!belongs(chat) || state.action) return false;
    const worker = Object.hasOwn(workerActions, name);
    if (!worker && !isLaunch(name) && !isPrompt(name) && !['new', 'select', 'stop'].includes(name)) return false;
    const owner = token, origin = scope;
    const { id, version } = chat;
    const args = { id, version };
    if (selected) args.window = selected;
    if (name === 'select') args.target = target;
    if (isPrompt(name)) {
      args.text = state.draft.trim();
      if (!validMessage(args.text)) return false;
    }
    if (name === 'workerStart') {
      if (!validSteps(target)) return refused('Use 1–32 plain text steps, up to 4,000 characters each and 100 KB total.');
      args.steps = [...target];
    }
    if (name === 'workerQueue' && target !== undefined) return false;
    if (worker) {
      args.run = target?.id;
      if (name !== 'workerStop') args.revision = target?.revision;
    }
    function allowed({ chat, work }) {
      if (worker) return true;
      if (name === 'stop') return chat.canStop;
      if (chat.busy || chat.queue > 0) return false;
      if (name === 'send') return chat.canSend;
      if (name === 'work') return work?.canPrompt === true;
      return !isLaunch(name) || (work?.canStart === true && !launches.has(windowKey(state.data)));
    }
    if (!allowed(state.data)) return false;
    // If a poll is already in flight, check the revision again before sending.
    if (refreshing) {
      try { await waitForPoll(); } catch { return false; }
    }
    if (owner !== token || origin !== scope || state.status !== 'online') return false;
    const active = state.data.chat;
    if (active.id !== id || active.version !== version) {
      return refused('The chat changed on your computer. Review it before continuing.');
    }
    if (!allowed(state.data)) return refused('The action is no longer available. Review the current status.');
    if (worker) {
      const current = state.data.workers?.find(row => row.id === args.run);
      if (!current?.[workerActions[name]] || (name !== 'workerStop' && current.revision !== args.revision)) {
        return refused('Worker changed. Check its status before trying again.');
      }
    }
    const key = draftKey(state.data);
    show({ ...state, action: name, notice: warning(state.data) });
    if (owner !== token) return false;
    try {
      const data = await link.request(name, args);
      if (owner !== token) return false;
      if (data.window !== args.window) {
        unconfirmed();
        return refused('The workspace window changed. Check the desktop before continuing.');
      }
      if (isPrompt(name)) {
        if (drafts.get(key)?.trim() === args.text) drafts.delete(key);
        prompts.delete(key);
      }
      online(data);
      return true;
    } catch (error) {
      if (owner !== token) return false;
      if (error?.code === 'desktop' || error?.code === 'invalid') {
        refused(publicError(error));
      } else {
        unconfirmed();
        disconnected(error);
      }
      return false;
    }
  }
  async function unlink() {
    if (!['online', 'offline'].includes(state.status)) return;
    return finishUnlink();
  }
  async function finishUnlink(desktopDeletion) {
    reset();
    const owner = token;
    forget();
    show({ status: 'unlinking' });
    try {
      const confirmed = await (desktopDeletion ?? link.unlink());
      // A foreground read queues behind this deletion. Keep its result across pauses,
      // but let only the current foreground owner show the welcome screen.
      unlinkNotice = desktopDeletion ? 'This phone was unlinked on your computer.' :
        confirmed ? '' : 'Removed from this phone. Also unlink in Suite on your computer.';
      if (owner === token) welcome();
    } catch (error) { if (owner === token) disconnected(error); }
  }
  link.onUnlinked?.(finishUnlink);
  link.onChanged?.(() => {
    reset();
    forget();
    unlinkNotice = 'The saved link changed in another window. Reopen this app to use the current link.';
    if (state.status !== 'paused') welcome();
  });
  return { read: () => state, subscribe(fn) { listeners.add(fn); return () => listeners.delete(fn); },
    pause, resume, review, confirm, cancel, poll, switchWindow, edit, act, unlink, hasDrafts: () => drafts.size > 0,
    dismiss() {
      if (state.data) {
        prompts.delete(draftKey(state.data));
        launches.delete(windowKey(state.data));
      }
      unlinkNotice = '';
      show({ ...state, notice: '' });
    } };
}
