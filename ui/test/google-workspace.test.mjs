import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { compileFunction } from 'node:vm';
import { fileURLToPath } from 'node:url';
import { buildSync } from 'esbuild';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createPanel, eventDraft, eventWhen, localDay } from '../google-workspace.mjs';

const connected = { connected: true, email: 'person@example.test', revision: 'a'.repeat(24) };
const signedOut = { connected: false, email: '', revision: '' };
const mail = { id: 'abc', from: 'Sender', subject: 'Test', snippet: 'Preview', unread: true };
const draft = { to: 'recipient@example.test', subject: 'Subject', body: 'Line one\nLine two' };
const event = { summary: 'Birthday', allDay: true, start: '2026-08-01', end: '2026-08-02',
  location: 'Park', description: 'Sunny', attendees: ['guest@example.test'] };

function fixture(kind = 'gmail') {
  const calls = [], dirty = [], writing = [];
  const handlers = { 'google.status': connected, 'google.gmail.list': { messages: [mail] },
    'google.calendar.list': { events: [event] }, 'google.gmail.open': { ...mail, body: 'Full text' },
    'google.gmail.send': { completed: false }, 'google.calendar.create': { completed: true } };
  const panel = createPanel(kind, {
    async call(name, args) {
      calls.push([name, args]);
      const answer = handlers[name];
      assert.notEqual(answer, undefined, name);
      return typeof answer === 'function' ? answer() : answer;
    },
    markDirty: (...args) => dirty.push(args), markWriting: (...args) => writing.push(args),
    confirm: async () => true,
  });
  return { panel, get: panel.getSnapshot, calls, dirty, writing, handlers };
}

function deferred() {
  let resolve;
  const pending = new Promise(done => { resolve = done; });
  return { pending, resolve };
}

test('Gmail sends exact fields once, respects declined or uncertain native decisions and guards its draft', async () => {
  const { panel, get, calls, dirty, writing, handlers } = fixture();
  await panel.reload();
  const revision = connected.revision;
  assert.deepEqual(calls, [['google.status', {}], ['google.gmail.list', { revision, query: '' }]]);
  await panel.reload({ query: 'is:unread' });
  assert.deepEqual(calls.at(-1), ['google.gmail.list', { revision, query: 'is:unread' }]);
  await panel.open(mail);
  assert.deepEqual(calls.at(-1), ['google.gmail.open', { revision, id: 'abc' }]);
  assert.equal(get().detail.body, 'Full text');
  panel.compose();
  panel.edit(draft);
  assert.deepEqual(dirty.at(-1), ['gmail', true]);
  await panel.submit();
  assert.deepEqual(calls.at(-1), ['google.gmail.send', { revision, ...draft }]);
  assert.deepEqual(get().draft.values, draft);
  assert.deepEqual(writing, [['gmail', true], ['gmail', false]]);
  handlers['google.gmail.send'] = () => { throw Error('Check Sent before trying again'); };
  await panel.submit();
  assert.match(get().error, /Check Sent/);
  assert.deepEqual(get().draft.values, draft);
  const { pending, resolve } = deferred();
  handlers['google.gmail.send'] = pending;
  const write = panel.submit();
  panel.edit({ body: 'should be blocked' });
  await panel.submit();
  assert.deepEqual(get().draft.values, draft);
  assert.equal(calls.filter(([name]) => name === 'google.gmail.send').length, 3);
  resolve({ completed: true });
  await write;
  assert.equal(get().draft, null);
  assert.deepEqual(dirty.at(-1), ['gmail', false]);
  assert.deepEqual(writing.at(-1), ['gmail', false]);
  assert.match(get().notice, /sent/i);
});

test('calendar keeps local dates, inclusive all-day ranges and distinct create controls', async () => {
  const { panel, get, calls, dirty, writing } = fixture('calendar');
  const now = new Date(2026, 7, 1, 23, 40);
  assert.equal(localDay(now), '2026-08-01');
  assert.match(eventDraft('2026-08-04', now).start, /^2026-08-04T/);
  assert.match(eventWhen(event), /All day/);
  assert.match(eventWhen(event), /2026-08-01.*2026-08-02/);
  await panel.reload();
  await panel.reload({ date: '2026-08-01', days: 1 });
  assert.deepEqual(calls.at(-1), ['google.calendar.list', { revision: connected.revision, date: '2026-08-01', days: 1 }]);
  await panel.open(event);
  assert.deepEqual(get().detail, event);
  panel.compose();
  panel.edit({ summary: event.summary, start: event.start + 'T15:25', end: event.start + 'T16:10' });
  panel.edit({ allDay: true });
  panel.edit({ allDay: false });
  assert.equal(get().draft.values.start, event.start + 'T15:25');
  assert.equal(get().draft.values.end, event.start + 'T16:10');
  panel.edit({ allDay: true });
  const values = { summary: event.summary, location: '', description: '', allDay: true, start: event.start, end: event.start };
  assert.deepEqual(get().draft.values, values);
  assert.deepEqual(dirty.at(-1), ['calendar', true]);
  await panel.submit();
  assert.deepEqual(calls.find(([name]) => name === 'google.calendar.create'),
    ['google.calendar.create', { revision: connected.revision, ...values }]);
  assert.deepEqual(writing, [['calendar', true], ['calendar', false]]);
  assert.equal(get().draft, null);
});

test('late mail and old-account searches cannot cross a disconnect or a fresh sign-in; retain an unsent draft only', async () => {
  const { panel, handlers, calls, get, dirty } = fixture();
  await panel.reload();
  await panel.reload({ query: 'from:private' });
  const { pending, resolve } = deferred();
  handlers['google.gmail.open'] = pending;
  const read = panel.open(mail);
  handlers['google.status'] = signedOut;
  await panel.reload();
  resolve({ ...mail, body: 'Old mail' });
  await read;
  assert.equal(get().detail, null);
  assert.deepEqual(get().items, []);
  handlers['google.status'] = connected;
  await panel.reload();
  assert.equal(calls.at(-1)[1].query, '');
  panel.compose();
  panel.edit(draft);
  handlers['google.status'] = { ...connected, revision: 'b'.repeat(24) };
  await panel.reload();
  await panel.submit();
  assert.deepEqual(get().draft.values, draft);
  assert.equal(calls.some(([name]) => name === 'google.gmail.send'), false);
  await panel.discard();
  assert.equal(get().draft, null);
  assert.deepEqual(dirty.at(-1), ['gmail', false]);
});

test('two docked tabs share only an in-flight status read in the same window', async () => {
  const { pending, resolve } = deferred();
  let checks = 0;
  const bridge = { call: async name => {
    if (name === 'google.status') { checks++; return pending; }
    return name === 'google.gmail.list' ? { messages: [mail] } : { events: [event] };
  } };
  const inbox = createPanel('gmail', bridge);
  const agenda = createPanel('calendar', bridge);
  const both = Promise.all([inbox.check(), agenda.check()]);
  resolve(connected);
  await both;
  assert.equal(checks, 1);
  assert.deepEqual(inbox.getSnapshot().items, [mail]);
  assert.deepEqual(agenda.getSnapshot().items, [event]);
  await agenda.check();
  assert.equal(checks, 2);
});

test('sign-in, cancellation and disconnect never use browser-side credentials or URLs', async () => {
  const { panel, calls, handlers, get } = fixture();
  handlers['google.status'] = signedOut;
  await panel.reload();
  assert.equal(calls.length, 1);
  const { pending, resolve } = deferred();
  handlers['google.connect'] = pending;
  handlers['google.cancel'] = true;
  const waiting = panel.connect();
  assert.deepEqual(calls.at(-1), ['google.connect', {}]);
  await panel.cancel();
  assert.deepEqual(calls.at(-1), ['google.cancel', {}]);
  resolve(signedOut);
  await waiting;
  assert.deepEqual(get().status, signedOut);
  handlers['google.connect'] = handlers['google.status'] = connected;
  await panel.connect();
  handlers['google.disconnect'] = handlers['google.status'] = signedOut;
  await panel.disconnect();
  assert.deepEqual(calls.find(([name]) => name === 'google.disconnect'), ['google.disconnect', { revision: connected.revision }]);
  assert.equal(get().status.connected, false);
  assert.deepEqual(get().items, []);
});

test('closed panes ignore pending reads, malformed fields never leave the renderer', async () => {
  const { panel, handlers, get, calls } = fixture();
  await panel.reload();
  panel.compose();
  panel.edit({ ...draft, body: 'bad\u202evalue' });
  await panel.submit();
  assert.ok(get().error);
  assert.equal(calls.some(([name]) => name === 'google.gmail.send'), false);
  await panel.discard();
  const { pending, resolve } = deferred();
  handlers['google.gmail.open'] = pending;
  const read = panel.open(mail);
  panel.close();
  resolve({ ...mail, body: 'After close' });
  await read;
  assert.equal(get().detail, null);
  assert.deepEqual(get().items, []);
});

test('both panels render setup, plain text and native-review controls without active remote content', async () => {
  const entry = fileURLToPath(new URL('../GoogleWorkspace.jsx', import.meta.url));
  const bundle = buildSync({ entryPoints: [entry], bundle: true, platform: 'node', packages: 'external',
    loader: { '.css': 'empty' }, write: false, logLevel: 'silent' });
  const mod = {};
  compileFunction(bundle.outputFiles[0].text, ['module', 'require'])(mod, createRequire(entry));
  const { Gmail, Calendar, GoogleView } = mod.exports;
  for (const kind of ['gmail', 'calendar']) {
    assert.equal(typeof (kind === 'gmail' ? Gmail : Calendar), 'function');
    const { panel, get, handlers } = fixture(kind);
    const show = () => renderToStaticMarkup(createElement(GoogleView, { kind, panel, state: get() }));
    handlers['google.status'] = signedOut;
    await panel.reload();
    assert.match(show(), /Desktop app/);
    assert.match(show(), /Gmail API/);
    assert.match(show(), /Calendar API/);
    assert.doesNotMatch(show().replaceAll('http://www.w3.org/2000/svg', ''), /type="(?:password|file)"|https?:\/\//);
    handlers['google.status'] = connected;
    await panel.reload();
    assert.match(show(), /Disconnect/);
    const hostile = '<img src="https://invalid.test/"><script>unsafe()</script>';
    handlers['google.gmail.open'] = { ...mail, body: hostile };
    await panel.open(kind === 'gmail' ? mail : { ...event, description: hostile });
    assert.match(show(), /&lt;img/);
    assert.doesNotMatch(show(), /<(?:img|a |iframe|script)/);
    panel.compose();
    assert.match(show(), /Review/);
    assert.match(show(), /Discard/);
  }
});
