// Calendar form values are local wall times. Never parse a date-only string as UTC.
const two = n => String(n).padStart(2, '0');
export const localDay = date => `${date.getFullYear()}-${two(date.getMonth() + 1)}-${two(date.getDate())}`;
const localMinute = date => `${localDay(date)}T${two(date.getHours())}:${two(date.getMinutes())}`;

export function eventDraft(day, now = new Date()) {
  const start = new Date(now);
  if (day) {
    const [year, month, date] = day.split('-').map(Number);
    start.setFullYear(year, month - 1, date);
    start.setHours(9, 0, 0, 0);
  } else {
    start.setMinutes(start.getMinutes() < 30 ? 30 : 60, 0, 0);
  }
  const end = new Date(start);
  end.setMinutes(start.getMinutes() + 30);
  return { summary: '', description: '', location: '', allDay: false, start: localMinute(start), end: localMinute(end) };
}

export function eventWhen({ allDay, start, end }) {
  if (allDay) return `All day · ${start}${start === end ? '' : ` – ${end}`}`;
  const same = start.slice(0, 10) === end.slice(0, 10);
  return `${start.slice(0, 10)} · ${start.slice(11, 16)} – ${same ? '' : end.slice(0, 10) + ' · '}${end.slice(11, 16)}`;
}

// Keep this in sync with native admission: malformed messages are dropped at the bridge.
const invalid = (text, limit, multi = false) => text.length > limit || (!multi && /[\n\t]/.test(text))
  || /[\x00-\x08\x0b-\x1f\x7f-\x9f\ud800-\udfff\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069]/u.test(text);

function invalidDraft(values) {
  if ('to' in values) return invalid(values.to, 1024) || invalid(values.subject, 256) || invalid(values.body, 64000, true);
  return invalid(values.summary, 256) || invalid(values.location, 512) || invalid(values.description, 8192, true)
    || invalid(values.start, 16) || invalid(values.end, 16);
}

// The host admits a single status worker. Two visible panes can mount/focus together.
const pendingStatus = new WeakMap();
function accountStatus(call) {
  if (!pendingStatus.has(call)) {
    const request = call('google.status', {}).finally(() => {
      if (pendingStatus.get(call) === request) pendingStatus.delete(call);
    });
    pendingStatus.set(call, request);
  }
  return pendingStatus.get(call);
}

// One model per dock pane. Reads can be superseded, writes cannot be queued or replayed.
export function createPanel(kind, { call, markDirty, markWriting, confirm }, changed = () => {}) {
  const mail = kind === 'gmail';
  const defaults = mail ? { query: '' } : { date: '', days: 7 };
  const initial = { status: null, filters: defaults, items: [], more: false, detail: null,
    draft: null, busy: '', error: '', notice: '' };
  const listeners = new Set();
  let state = initial;
  let generation = 0;
  let writing = false;
  function update(patch) {
    state = { ...state, ...patch };
    for (const notify of listeners) notify();
  }

  function apply(status) {
    const reset = state.status?.revision !== status.revision;
    update(reset ? { status, items: [], more: false, filters: defaults, detail: null, notice: '' } : { status });
    return reset;
  }

  async function reload(filters = state.filters, checkOnly = false) {
    if (writing) return;
    const id = ++generation;
    if (!checkOnly) update({ busy: 'load', error: '', notice: '', detail: null });
    try {
      const status = await accountStatus(call);
      if (id !== generation) return;
      const different = apply(status);
      if (!status.connected || state.draft || (checkOnly && !different)) return;
      if (different) filters = defaults; // Never search a new account for an old account's terms.
      if (mail ? invalid(filters.query, 512) : invalid(filters.date, 10)) {
        update({ error: 'Check the length and characters in your search or date.' });
        return;
      }
      update({ filters, busy: 'load', items: [], more: false, error: '' });
      const result = await call(`google.${kind}.list`, { ...filters, revision: status.revision });
      if (id === generation) update({ items: mail ? result.messages : result.events, more: result.more });
    } catch (error) {
      if (id === generation) update({ items: [], detail: null, error: error.message });
    } finally {
      if (id === generation) update({ busy: '' });
    }
  }

  async function open(item) {
    if (writing || state.draft || !state.status?.connected || state.busy) return;
    if (!mail) return update({ detail: item, notice: '', error: '' });
    const id = ++generation;
    update({ busy: 'open', notice: '', error: '' });
    try {
      const detail = await call('google.gmail.open', { revision: state.status.revision, id: item.id });
      if (id === generation) update({ detail });
    } catch (error) {
      if (id === generation) update({ error: error.message });
    } finally {
      if (id === generation) update({ busy: '' });
    }
  }

  function compose() {
    if (writing || state.draft || !state.status?.connected) return;
    const values = mail ? { to: '', subject: '', body: '' } : eventDraft(state.filters.date);
    update({ draft: { values, owner: state.status, edited: false }, detail: null, notice: '', error: '' });
  }

  function edit(fields) {
    const draft = state.draft;
    if (writing || !draft || draft.owner.revision !== state.status?.revision) return;
    const values = { ...draft.values, ...fields };
    let times = draft.times;
    if ('allDay' in fields && fields.allDay !== draft.values.allDay) {
      if (values.allDay) times = { start: values.start.slice(10), end: values.end.slice(10) };
      for (const key of ['start', 'end']) {
        if (values[key]) values[key] = values[key].slice(0, 10) + (values.allDay ? '' : times[key]);
      }
    }
    markDirty(kind, true);
    update({ draft: { ...draft, values, times, edited: true }, error: '', notice: '' });
  }

  async function discard() {
    const draft = state.draft;
    if (!draft || writing || (draft.edited && !await confirm(`Discard this ${mail ? 'message' : 'event'} draft?`))) return;
    if (writing || state.draft !== draft) return;
    markDirty(kind, false);
    update({ draft: null, error: '', notice: '' });
    if (draft.owner.revision !== state.status?.revision) await reload();
  }

  async function write(action, args) {
    if (writing) return;
    writing = true;
    const id = ++generation;
    markWriting(kind, true);
    update({ busy: action, error: '', notice: '' });
    let refresh = false, notice = '';
    try {
      const result = await call('google.' + action, args);
      if (id !== generation) return;
      if (action === 'connect' || action === 'disconnect') {
        if (apply(result)) {
          pendingStatus.delete(call);
          changed(kind);
          refresh = result.connected;
        }
      } else if (result?.completed === true) {
        markDirty(kind, false);
        update({ draft: null });
        notice = mail ? 'Message sent.' : 'Event created.';
        refresh = !mail;
      } else if (result?.completed === false) {
        notice = mail ? 'Not sent. Draft kept.' : 'Not created. Draft kept.';
      } else {
        update({ error: 'Result unknown. Check Google before trying again.' });
      }
    } catch (error) {
      if (id === generation) update({ error: error.message });
    } finally {
      writing = false;
      markWriting(kind, false);
      if (id === generation) update({ busy: '', notice });
    }
    if (refresh) {
      const next = generation + 1;
      await reload();
      if (notice && generation === next && state.status?.revision === args.revision) update({ notice });
    }
  }

  return {
    subscribe(listener) { listeners.add(listener); return () => listeners.delete(listener); },
    getSnapshot: () => state,
    reload, open, compose, edit, discard,
    check() { if (!state.busy) return reload(state.filters, true); },
    back() { if (!state.busy) update({ detail: null, error: '' }); },
    connect() { if (!state.status?.connected) return write('connect', {}); },
    disconnect() { if (state.status?.connected) return write('disconnect', { revision: state.status.revision }); },
    async cancel() {
      if (state.busy !== 'connect') return;
      try { await call('google.cancel', {}); }
      catch (error) { update({ error: error.message }); }
    },
    submit() {
      const draft = state.draft;
      if (writing || !draft || draft.owner.revision !== state.status?.revision) return;
      if (invalidDraft(draft.values)) return update({ error: 'Shorten the draft or remove control characters.' });
      return write(mail ? 'gmail.send' : 'calendar.create', { revision: draft.owner.revision, ...draft.values });
    },
    close() { generation++; update(initial); },
  };
}
