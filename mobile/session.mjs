// One foreground owner. No request (including a periodic refresh) crosses an epoch.
const uncertain = 'Delivery is unconfirmed. Check the conversation before sending again.';
const offline = 'Check your connection and reopen the same linked workspace window in Suite. Your phone reconnects automatically. Only unlink here and scan again if Suite no longer lists this phone.';
const publicError = error => ['invitation', 'expired', 'pair', 'storage', 'desktop', 'invalid'].includes(error?.code)
  ? error.message : offline;
const draftKey = data => JSON.stringify([data.slot, data.project, data.chat.id]);
const workerActions = { workerPause: 'canPause', workerResume: 'canResume', workerStop: 'canStop' };

// The link limits Unicode code points, not the UTF-16 units of maxLength.
const messageLimit = 8000;
const overflow = `Edit not applied. Messages are limited to ${messageLimit} characters.`;
function countCodePoints(text) {
  let count = 0;
  for (const _ of text) count++;
  return count;
}
export function draftLabel(draft, model) {
  const count = countCodePoints(draft);
  return count > messageLimit - 500 ? `${count}/${messageLimit}` : model;
}

export function createSession(link) {
  let state = { status: 'paused' }, token = 0, invitation, refreshing, warning = '';
  let unlinkNotice = '';
  const listeners = new Set(), drafts = new Map();
  function show(next) {
    state = next;
    for (const notify of listeners) notify();
  }
  function reset() {
    token++;
    invitation = refreshing = undefined;
    if (state.action === 'send') warning = uncertain;
  }
  function welcome(notice = unlinkNotice) {
    drafts.clear();
    warning = '';
    show({ status: 'welcome', notice });
  }
  function online(data, notice = warning) {
    unlinkNotice = '';
    show({ status: 'online', data, host: link.host, draft: drafts.get(draftKey(data)) ?? '', notice });
  }
  function refused(message) {
    // Keep the delivery warning, not a history of previous refusals.
    show({ ...state, action: null, notice: warning ? `${warning} ${message}` : message });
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
      const data = await link.resume();
      if (owner === token) data ? online(data) : welcome();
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
    refreshing = link.request('state');
    try {
      const data = await refreshing;
      if (owner === token) online(data, state.notice);
    } catch (error) {
      if (owner !== token) return;
      // A native dialog can refuse one read. The authenticated connection and
      // draft are still valid; don't replace the composer with a reconnect page.
      if (error?.code === 'desktop') refused(publicError(error));
      else disconnected(error);
    } finally { if (owner === token) refreshing = undefined; }
  }
  function edit(chat, text) {
    if (state.data?.chat.id !== chat.id || state.action === 'send') return;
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
    if (state.status !== 'online' || state.action) return false;
    const worker = Object.hasOwn(workerActions, name);
    if (!worker && !['new', 'select', 'send', 'stop'].includes(name)) return false;
    const owner = token;
    const { id, version } = chat;
    const args = { id, version };
    if (name === 'select') args.target = target;
    if (name === 'send') args.text = state.draft.trim();
    // If a poll is already in flight, check the revision again before sending.
    if (refreshing) {
      show({ ...state, action: 'waiting' });
      try { await refreshing; } catch { return false; }
    }
    if (owner !== token || state.status !== 'online') return false;
    const active = state.data.chat;
    if (active.id !== id || active.version !== version) {
      refused('The chat changed on your computer. Review it before continuing.');
      return false;
    }
    if (worker) {
      const current = state.data.workers?.find(row => row.id === target?.id);
      if (!current?.[workerActions[name]] || (name !== 'workerStop' && current.revision !== target.revision)) {
        refused('Worker changed. Check its status before trying again.');
        return false;
      }
      args.run = current.id;
      if (name !== 'workerStop') args.revision = current.revision;
    }
    if (name === 'send' && (!args.text || !active.canSend || active.busy || active.queue > 0)) return false;
    if (name === 'stop' && !active.canStop) return false;
    if (['new', 'select'].includes(name) && (active.busy || active.queue > 0)) return false;
    const key = draftKey(state.data);
    show({ ...state, action: name, notice: worker ? warning : '' });
    try {
      const data = await link.request(name, args);
      if (owner !== token) return false;
      if (name === 'send' && drafts.get(key)?.trim() === args.text) drafts.delete(key);
      if (!worker) warning = '';
      online(data);
      return true;
    } catch (error) {
      if (owner !== token) return false;
      if (error?.code === 'desktop' || error?.code === 'invalid') {
        refused(publicError(error));
      } else {
        if (name === 'send') warning = uncertain;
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
    show({ status: 'unlinking' });
    drafts.clear();
    if (desktopDeletion) warning = '';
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
    drafts.clear();
    warning = '';
    unlinkNotice = 'The saved link changed in another window. Reopen this app to use the current link.';
    if (state.status !== 'paused') welcome();
  });
  return { read: () => state, subscribe(fn) { listeners.add(fn); return () => listeners.delete(fn); },
    pause, resume, review, confirm, cancel, poll, edit, act, unlink, hasDrafts: () => drafts.size > 0,
    dismiss() { warning = unlinkNotice = ''; show({ ...state, notice: '' }); } };
}
