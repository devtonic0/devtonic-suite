// One foreground owner. No request (including a periodic refresh) crosses an epoch.
const uncertain = 'Delivery is unconfirmed. Check the conversation before sending again.';
const uncertainLaunch = 'Delivery is unconfirmed. Check Workers before starting again.';
const closed = 'That workspace window closed or is no longer available. Review the current window before continuing.';
const offline = 'Check your connection and reopen the same linked workspace window in Suite. Your phone reconnects automatically. Only unlink here and scan again if Suite no longer lists this phone.';
const publicError = error => ['invitation', 'expired', 'pair', 'storage', 'desktop', 'invalid'].includes(error?.code)
  ? error.message : offline;
// Only data.window is routable. Keep single-window identities outside the
// namespace of window IDs, and use display metadata only for legacy snapshots.
const liveKey = data => data.window ?? (data.draftScope && `single:${data.draftScope}`);
const windowKey = data => liveKey(data) ?? JSON.stringify([data.slot, data.project]);
const draftKey = data => JSON.stringify([windowKey(data), data.chat.id]);
const listed = (data, id) => data.windows?.some(row => row.id === id);
const isPrompt = name => name === 'send' || name === 'work';
const isLaunch = name => name === 'workerStart' || name === 'workerQueue';
const workerActions = { workerPause: 'canPause', workerResume: 'canResume', workerStop: 'canStop' };

// The link limits Unicode code points, not the UTF-16 units of maxLength.
const messageLimit = 8000;
const overflow = `Edit not applied. Messages are limited to ${messageLimit} characters.`;
const workerOverflow = 'Edit not applied. Use up to 32 text stages and reduce the size of the worker draft.';
const hasWorkerDraft = form => form && (form.queue || form.steps.some(Boolean));

// Keep invalid stages editable. Bound retained text in UTF-16 units without
// encoding a large paste or trimming it to the stricter launch limits.
function editableWorker(form) {
  if (!Array.isArray(form?.steps) || form.steps.length > 32 || typeof form.queue !== 'boolean') return false;
  let units = 0;
  for (const step of form.steps) {
    if (typeof step !== 'string') return false;
    units += step.length;
  }
  return units <= 200000;
}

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

// The link determines the action, not temporary availability. A blocked
// project prompt must keep its draft rather than become a tool-free send.
export function messageAction({ chat, work }) {
  const ready = !chat.busy && !chat.queue && (work ? work.canPrompt : chat.canSend);
  const reason = ready ? '' : work?.promptReason || chat.sendReason || (
    chat.busy ? chat.status || 'Working…'
      : chat.queue ? 'Finish or remove queued prompts on your computer.'
        : work ? 'Check project access on your computer.' : 'Check the active chat on your computer.');
  return { name: work ? 'work' : 'send', label: work ? 'Send project prompt' : 'Send message', reason };
}

const workerStatus = { starting: 'Starting', running: 'Running', pausing: 'Pausing after stage', paused: 'Paused',
  gate: 'Waiting for gate', stopping: 'Stopping', stopped: 'Stopped', failed: 'Failed', done: 'Completed', interrupted: 'Interrupted' };

export function workerNotice(shared) {
  if (shared === true) return '';
  return shared === false ? 'For titles, open Settings → Mobile companion → Share worker titles in the linked window on your computer.'
    : 'This desktop shares basic status only. Update Suite on your computer for worker details.';
}

// Both companions display the current poll, never the last nonempty title or
// checklist. Only completed stages count toward chain progress, even at a gate.
export function workerView(row, shared) {
  const { status, count, done, checklist } = row;
  const live = status === 'running' || status === 'pausing';
  const tone = status === 'done' ? 'green' : status === 'failed' ? 'red' : live || status === 'starting' ? 'accent' : 'amber';
  const note = {
    gate: 'Verify on your computer, then recheck the gate. This stage hasn’t passed yet.',
    failed: 'Check Workers on your computer for the failure details.',
    interrupted: 'Check Workers on your computer before restarting.',
    stopping: 'Waiting for the worker to stop.',
  }[status];
  // The positive count on a v1 reservation is not a selected stage.
  if (row.queueUnselected === true) {
    return { status: workerStatus[status], tone, note,
      title: live || status === 'starting' ? 'Reading saved queue…' : 'No assignments selected' };
  }
  const stage = `Stage ${Math.min(done + 1, count)} of ${count}`;
  const title = shared === true && row.title;
  const active = live && checklist?.live;
  const current = active && shared === true && checklist.current;
  return {
    status: workerStatus[status],
    tone,
    title: title || (shared === true ? 'Title unavailable' : count === 1 ? 'Single worker' : `${count}-stage chain`),
    stage: status === 'paused' ? `Next · ${stage}` : stage,
    stageTitle: shared === true && row.stageTitle !== title && row.stageTitle,
    note: note || (live && !(current && row.phase === 'Working…') && row.phase),
    checklist: checklist ? `${active ? 'Checklist' : 'Last checklist'} · ${checklist.done} of ${checklist.total}`
      : live && shared !== undefined ? 'No checklist reported for this stage.' : '',
    current,
  };
}

// Distinguish namesakes without sending full project paths to the phone.
export function windowTitle({ windows = [] }, row) {
  const title = `${row.project} · Window ${row.slot}`;
  const peers = windows.filter(item => item.id !== row.id && item.project === row.project && item.slot === row.slot);
  if (!peers.length) return title;
  let length = 6;
  while (length < row.id.length && peers.some(item => item.id.startsWith(row.id.slice(0, length)))) length++;
  return `${title} · ${row.id.slice(0, length)}`;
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
      (!scope.key && !origins.has(chat))); // legacy callers may pass a chat by value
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
    if (scope.key) scope = { key: scope.key }; // same selection, new control owner
  }
  function forget() {
    drafts.clear();
    prompts.clear();
    launches.clear();
    selected = undefined;
    scope = {};
  }
  function remember(data, draft, workerDraft) {
    const key = draftKey(data);
    if (!draft && !workerDraft) return drafts.delete(key);
    const { project, slot, window, chat } = data;
    const name = chat.chats?.find(row => row.id === chat.id)?.name;
    const label = `${project} · Window ${slot}${window ? ' · ' + window : ''} · Chat ${chat.id}${name ? ' · ' + name : ''}`;
    drafts.set(key, { window: windowKey(data), chat: chat.id, label, draft, workerDraft });
  }
  function unavailable(data) {
    // Only the selected window supplies a chat list. An absent or incomplete
    // list is not evidence that a chat was closed.
    const current = windowKey(data), ids = new Set(data.chat.chats?.map(row => row.id));
    return [...drafts].filter(([, entry]) => entry.window === current
      ? ids.has(data.chat.id) && !ids.has(entry.chat) : !listed(data, entry.window));
  }
  function recovery(data) {
    const items = [];
    for (const [key, { label, draft, workerDraft }] of unavailable(data)) {
      if (draft) items.push(Object.freeze({ key: `${key}:chat`, label, text: draft }));
      if (hasWorkerDraft(workerDraft)) {
        const { steps, queue } = workerDraft;
        const parts = queue ? ['Project queue'] : [];
        if (steps.some(Boolean)) steps.forEach((step, i) => parts.push(`Stage ${i + 1}:\n${step}`));
        items.push(Object.freeze({ key: `${key}:worker`, label: `${label} · Worker`, text: parts.join('\n\n') }));
      }
    }
    return Object.freeze(items);
  }
  async function discardUnavailable() {
    if (state.status !== 'online' || state.action) return;
    const reviewed = unavailable(state.data);
    if (refreshing) {
      // A poll can restore a draft or replace the entire list mid-confirmation.
      const owner = token;
      try { await refreshing; } catch { return; }
      if (owner !== token || state.status !== 'online' || state.action) return;
      const current = new Map(unavailable(state.data));
      if (current.size !== reviewed.length || reviewed.some(([key, entry]) => current.get(key) !== entry)) return;
    }
    for (const [key] of reviewed) drafts.delete(key);
    show({ ...state, unavailableDrafts: [] });
  }
  function welcome(notice = unlinkNotice) {
    forget();
    show({ status: 'welcome', notice });
  }
  function online(data, notice = warning(data), action) {
    unlinkNotice = '';
    const key = liveKey(data);
    if (key !== scope.key) scope = { key };
    selected = data.window;
    if (origins.has(data.chat) && origins.get(data.chat) !== scope) data = { ...data, chat: { ...data.chat } };
    origins.set(data.chat, scope);
    const { draft = '', workerDraft = null } = drafts.get(draftKey(data)) ?? {};
    show({ status: 'online', data, host: link.host, draft, workerDraft, unavailableDrafts: recovery(data), notice, action });
  }
  function refused(message) {
    // Keep the delivery warning, not a history of previous refusals.
    let { data } = state;
    if (data.workerTitles === true && data.workers) {
      // A native dialog can defer a refresh during revocation. Keep the
      // control tickets, but don't leave old titles or tasks on screen.
      data = { ...data, workers: data.workers.map(({ title, stageTitle, checklist, ...row }) => row) };
    }
    show({ ...state, data, action: null, notice: warning(data, message) });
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
      if (!scope.key || scope.key === liveKey(anchor)) return online(anchor);
      // The handshake reads the anchor. Never expose it briefly, or replay a
      // write, while restoring a different selection on the same pairing.
      const data = selected && listed(anchor, selected) ? await link.request('state', { window: selected }) : anchor;
      if (owner !== token) return;
      if (liveKey(data) === scope.key) return online(data);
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
      if (liveKey(data) !== scope.key) return online(data, warning(data, closed));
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
    if (state.status !== 'online' || state.action || !selected || !listed(state.data, id)) return false;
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
    remember(state.data, text, state.workerDraft);
    show({ ...state, draft: text, notice: state.notice === overflow ? '' : state.notice });
  }
  function editWorker(chat, form) {
    if (!belongs(chat) || state.data.chat.id !== chat.id || state.action) return;
    if (form !== null && !editableWorker(form)) {
      show({ ...state, notice: state.notice || workerOverflow });
      return;
    }
    // Review and confirmation belong to the current UI only, not the draft.
    const workerDraft = form && Object.freeze({ steps: Object.freeze([...form.steps]), queue: form.queue });
    remember(state.data, state.draft, workerDraft);
    show({ ...state, workerDraft, notice: state.notice === workerOverflow ? '' : state.notice });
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
      if (liveKey(data) !== origin.key) {
        unconfirmed();
        return refused('The workspace window changed. Check the desktop before continuing.');
      }
      const saved = drafts.get(key);
      if (isPrompt(name)) {
        if (saved?.draft.trim() === args.text) remember(state.data, '', saved.workerDraft);
        prompts.delete(key);
      } else if (isLaunch(name) && saved?.workerDraft) {
        const { steps, queue } = saved.workerDraft;
        if (name === 'workerQueue' && queue) {
          remember(state.data, saved.draft, steps.some(Boolean) ? Object.freeze({ steps, queue: false }) : null);
        } else if (name === 'workerStart' && !queue && steps.length === args.steps.length &&
            steps.every((step, i) => step === args.steps[i])) {
          remember(state.data, saved.draft, null);
        }
      }
      online(data);
      return true;
    } catch (error) {
      if (owner !== token) return false;
      // A desktop error can come from the snapshot *after* admission. Only
      // an explicit validation refusal rules out dispatch.
      if (error?.code !== 'invalid') unconfirmed();
      if (error?.code === 'desktop' || error?.code === 'invalid') {
        refused(publicError(error));
      } else {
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
    pause, resume, review, confirm, cancel, poll, switchWindow, edit, editWorker, discardUnavailable, act, unlink,
    hasDrafts: () => [...drafts.values()].some(({ draft, workerDraft }) => draft || hasWorkerDraft(workerDraft)),
    dismiss() {
      if (state.data) {
        prompts.delete(draftKey(state.data));
        launches.delete(windowKey(state.data));
      }
      unlinkNotice = '';
      show({ ...state, notice: '' });
    } };
}
