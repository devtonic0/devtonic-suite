import test from 'node:test';
import assert from 'node:assert/strict';
import { createSession, windowTitle } from '../session.mjs';

const snapshot = (id = 1, version = 4) => ({ project: 'Project', slot: 1, chat: { id, version, canSend: true } });
function setup(overrides = {}) {
  const calls = [], link = {
    close() {}, connected: true, host: 'relay.example', saved: true,
    async resume() { return snapshot(); },
    async request(name, args) { calls.push([name, args]); return snapshot(args?.target ?? 1); },
    ...overrides,
  };
  return { phone: createSession(link), calls, link };
}

// Two indistinguishable display labels, chat IDs and revisions, but different destinations.
const a = { id: 'a'.repeat(32), project: 'Project', slot: 1 };
const b = { ...a, id: 'b'.repeat(32) };
const work = { canPrompt: true, canStart: true, promptReason: '', startReason: '' };
const single = draftScope => ({ ...snapshot(), draftScope, work });
const routed = (window = a.id, windows = [a, b]) => ({ ...snapshot(), window, windows, work });
function windows() {
  const calls = [];
  return { ...setup({ resume: async () => routed(), async request(name, args) {
    calls.push([name, args]);
    return routed(args.window);
  } }), calls };
}

test('a refused refresh clears previously disclosed worker text without forgetting drafts or controls', async () => {
  const row = { id: 'a'.repeat(32), revision: 8, canStop: true, status: 'running', phase: 'Working…', count: 2, done: 1 };
  const checklist = { total: 3, done: 0, live: true };
  const data = { ...routed(), workerTitles: true, workers: [{ ...row, title: 'Private job', stageTitle: 'Private stage',
    checklist: { ...checklist, current: 'Private task' } }] };
  const { phone, link } = setup({ resume: async () => data, request: async () => {
    throw Object.assign(new Error('Refresh required.'), { code: 'desktop' });
  } });
  await phone.resume();
  phone.edit(data.chat, 'Keep draft');
  await phone.poll();
  assert.doesNotMatch(JSON.stringify(phone.read()), /Private/);
  assert.equal(phone.read().draft, 'Keep draft');
  assert.equal(phone.read().data.workers[0].canStop, true);
  link.request = async () => ({ ...routed(), workerTitles: false, workers: [{ ...row, checklist }] });
  await phone.poll();
  assert.equal(phone.read().data.workerTitles, false);
  assert.doesNotMatch(JSON.stringify(phone.read()), /Private/);
});

test('window titles work without a list and extend a colliding suffix only as needed', () => {
  const single = snapshot();
  assert.equal(windowTitle(single, { ...single, id: single.window }), 'Project · Window 1');
  const almost = { ...a, id: 'a'.repeat(31) + 'b' };
  const data = routed(a.id, [a, almost, b, { ...a, id: 'c'.repeat(32), slot: 2 }]);
  assert.equal(windowTitle(data, { ...data, id: data.window }), `Project · Window 1 · ${a.id}`);
  assert.equal(windowTitle(data, almost), `Project · Window 1 · ${almost.id}`);
  assert.equal(windowTitle(data, b), 'Project · Window 1 · bbbbbb');
  assert.equal(windowTitle(data, data.windows[3]), 'Project · Window 2');
});

test('window switching only reads; polls and writes use that ID, never the identical label or chat', async () => {
  const { phone, calls } = windows();
  await phone.resume();
  const first = phone.read().data.chat;
  phone.edit(first, 'A only');
  phone.edit(first, 'x'.repeat(8001));
  assert.equal(await phone.switchWindow({ ...b, id: 'c'.repeat(32) }), false);
  assert.equal(await phone.switchWindow(b), true);
  assert.equal(phone.read().draft, '');
  assert.equal(phone.read().notice, '');
  const second = phone.read().data.chat;
  phone.edit(second, 'B only');
  await phone.poll();
  phone.edit(first, 'held edit');
  assert.equal(phone.read().draft, 'B only');
  for (const name of ['new', 'select', 'send', 'work', 'workerQueue']) {
    assert.equal(await phone.act(name, first), false);
  }
  assert.equal(await phone.act('send', { ...second }), false, 'unbound copy');
  assert.equal(await phone.act('send', second), true, 'same-window poll must not invalidate identical revision');
  assert.equal(await phone.switchWindow(a), true);
  assert.equal(phone.read().draft, 'A only');
  assert.deepEqual(calls, [
    ['state', { window: b.id }], ['state', { window: b.id }],
    ['send', { id: 1, version: 4, window: b.id, text: 'B only' }], ['state', { window: a.id }],
  ]);
});

test('window fallback during a poll cancels held actions and never transplants drafts or warnings', async () => {
  for (const name of ['send', 'work', 'workerStart', 'workerQueue', 'new', 'select', 'stop', 'workerStop']) {
    const worker = { id: 'e'.repeat(32), canStop: true };
    const { phone, link, calls } = windows();
    await phone.resume();
    phone.edit(phone.read().data.chat, 'anchor');
    await phone.switchWindow(b);
    const { chat } = phone.read().data;
    chat.canStop = true;
    phone.read().data.workers = [worker];
    phone.edit(chat, 'other');
    const read = Promise.withResolvers();
    link.request = (op, args) => { calls.push([op, args]); return read.promise; };
    const poll = phone.poll();
    const target = { workerStart: ['check'], select: 2, workerStop: worker }[name];
    const action = phone.act(name, chat, target);
    const anchor = routed(a.id, [a]);
    anchor.chat.canStop = true;
    anchor.workers = [worker];
    read.resolve(anchor);
    await poll;
    assert.equal(await action, false);
    assert.equal(phone.read().data.window, a.id);
    assert.equal(phone.read().draft, 'anchor');
    assert.match(phone.read().notice, /window.*closed|no longer|workspace.*changed/i);
    assert.ok(!phone.read().action);
    assert.deepEqual(calls, [['state', { window: b.id }], ['state', { window: b.id }]]);
  }
});

test('window switching checks fresh membership, a mismatched reply, overlap and late completion', async () => {
  const { phone, link, calls } = windows();
  await phone.resume();
  phone.edit(phone.read().data.chat, 'anchor');
  const poll = phone.poll();
  const switching = phone.switchWindow(b);
  assert.equal(await phone.switchWindow(b), false);
  await poll;
  assert.equal(await switching, true);
  assert.deepEqual(calls, [['state', { window: a.id }], ['state', { window: b.id }]]);
  link.request = async () => routed(b.id, [b]);
  assert.equal(await phone.switchWindow(a), false);
  assert.equal(phone.read().data.window, b.id);
  assert.ok(phone.read().notice);
  link.request = async () => routed(b.id);
  await phone.poll();
  const reply = Promise.withResolvers();
  link.request = () => reply.promise;
  const late = phone.switchWindow(a);
  assert.equal(await phone.act('new', phone.read().data.chat), false);
  phone.pause();
  reply.resolve(routed());
  assert.equal(await late, false);
  assert.deepEqual(phone.read(), { status: 'paused' });
});

test('window reconnect restores only the selected live ID without exposing the anchor in between', async () => {
  const { phone, link, calls } = windows();
  await phone.resume();
  phone.edit(phone.read().data.chat, 'private anchor');
  await phone.switchWindow(b);
  phone.edit(phone.read().data.chat, 'private other');
  phone.pause();
  const shown = [];
  const off = phone.subscribe(() => { if (phone.read().data) shown.push(phone.read().data.window); });
  await phone.resume();
  off();
  assert.deepEqual(shown, [b.id]);
  assert.equal(phone.read().draft, 'private other');
  phone.pause();
  link.resume = async () => routed(a.id, [a]);
  await phone.resume();
  assert.equal(phone.read().draft, 'private anchor');
  assert.match(phone.read().notice, /closed|no longer/i);
  assert.deepEqual(calls, [['state', { window: b.id }], ['state', { window: b.id }]]);
});

test('window mismatch on a write is not success, never clears the draft or adopts the other window', async () => {
  const { phone, link } = windows();
  await phone.resume();
  const { chat } = phone.read().data;
  phone.edit(chat, 'only here');
  link.request = async () => routed(b.id);
  assert.equal(await phone.act('send', chat), false);
  assert.equal(phone.read().data.window, a.id);
  assert.equal(phone.read().draft, 'only here');
  assert.match(phone.read().notice, /unconfirmed/i);
});

test('a single-window restart during a poll cancels held writes even with the same chat and revision', async () => {
  const { phone, calls } = setup({ resume: async () => single(a.id),
    async request(...args) { calls.push(args); return single(b.id); } });
  await phone.resume();
  const old = phone.read().data.chat;
  phone.edit(old, 'old prompt');
  phone.editWorker(old, { steps: ['old stage'], queue: false });
  const poll = phone.poll(), write = phone.act('work', old);
  await poll;
  assert.deepEqual([phone.read().draft, phone.read().workerDraft], ['', null]);
  assert.equal(await write, false);
  assert.ok(!phone.read().action);
  assert.match(phone.read().notice, /closed|changed/i);
  for (const chat of [old, { ...old }]) {
    phone.edit(chat, 'held edit');
    phone.editWorker(chat, { steps: ['held'], queue: false });
    assert.equal(await phone.act('workerQueue', chat), false);
  }
  assert.equal(phone.read().draft, '');
  assert.equal(phone.read().workerDraft, null);
  assert.deepEqual(calls, [['state']]);
});

test('single-window write mismatches keep drafts and warnings only for the original live scope', async () => {
  let current = a.id, changed;
  const { phone, calls } = setup({ resume: async () => single(current), onChanged(fn) { changed = fn; },
    async request(...args) { calls.push(args); return single(b.id); } });
  await phone.resume();
  const { chat } = phone.read().data;
  const form = { steps: ['inspect'], queue: false };
  phone.edit(chat, 'private');
  phone.editWorker(chat, form);
  assert.equal(await phone.act('work', chat), false);
  assert.equal(await phone.act('workerStart', chat, form.steps), false);
  assert.equal(phone.read().data.draftScope, a.id);
  phone.pause();
  await phone.resume();
  assert.equal(phone.read().draft, 'private');
  assert.deepEqual(phone.read().workerDraft, form);
  assert.match(phone.read().notice, /unconfirmed.*conversation.*unconfirmed.*Workers/i);
  assert.equal(await phone.act('workerQueue', phone.read().data.chat), false);
  current = b.id;
  phone.pause();
  await phone.resume();
  assert.equal(phone.read().draft, '');
  assert.equal(phone.read().workerDraft, null);
  assert.match(phone.read().notice, /closed|changed/i);
  assert.doesNotMatch(phone.read().notice, /unconfirmed/i);
  const items = phone.read().unavailableDrafts;
  assert.deepEqual(items.map(row => row.text), ['private', 'Stage 1:\ninspect']);
  assert.ok(items.every(row => !row.label.includes(a.id)));
  assert.equal(await phone.act('workerQueue', phone.read().data.chat), true);
  const base = { id: 1, version: 4 };
  assert.deepEqual(calls, [['work', { ...base, text: 'private' }],
    ['workerStart', { ...base, steps: form.steps }], ['workerQueue', base]]);
  changed();
  assert.equal(phone.hasDrafts(), false);
});

test('desktop errors after submission keep the link usable, scope uncertainty and hold launches until dismissed', async () => {
  for (const name of ['send', 'work', 'workerStart', 'workerQueue']) {
    const calls = [];
    const { phone } = setup({ resume: async () => routed(), async request(op, args) {
      calls.push(op);
      if (op === name) throw Object.assign(new Error('Snapshot failed.'), { code: 'desktop' });
      return { ...routed(args.window), chat: snapshot(args.target).chat };
    } });
    await phone.resume();
    const { chat } = phone.read().data;
    phone.edit(chat, 'keep');
    const form = { steps: ['inspect'], queue: name === 'workerQueue' };
    phone.editWorker(chat, form);
    assert.equal(await phone.act(name, chat, name === 'workerStart' ? ['inspect'] : undefined), false);
    assert.equal(phone.read().status, 'online');
    assert.equal(phone.read().draft, 'keep');
    assert.deepEqual(phone.read().workerDraft, form);
    const launch = name.startsWith('worker');
    const warning = launch ? /unconfirmed.*Workers/i : /unconfirmed.*conversation/i;
    assert.match(phone.read().notice, warning);
    assert.match(phone.read().notice, /Snapshot failed/);
    await phone.poll();
    assert.match(phone.read().notice, warning);
    await phone.act('select', chat, 2);
    assert.equal(phone.read().workerDraft, null);
    if (launch) {
      assert.match(phone.read().notice, warning);
      assert.equal(await phone.act('workerQueue', phone.read().data.chat), false);
    } else assert.equal(phone.read().notice, '');
    await phone.switchWindow(b);
    assert.equal(phone.read().notice, '');
    await phone.switchWindow(a);
    assert.match(phone.read().notice, warning);
    assert.deepEqual(phone.read().workerDraft, form);
    if (launch) assert.equal(await phone.act('workerStart', phone.read().data.chat, ['again']), false);
    assert.deepEqual(calls, [name, 'state', 'select', 'state', 'state']);
    phone.dismiss();
    assert.equal(phone.read().notice, '');
    if (launch) {
      const other = name === 'workerStart' ? 'workerQueue' : 'workerStart';
      assert.equal(await phone.act(other, phone.read().data.chat, other === 'workerStart' ? ['checked'] : undefined), true);
    }
  }
});

test('project work is opt-in, takes the chat draft; launches copy explicit steps only and never take the draft', async () => {
  for (const multi of [false, true]) {
    const data = multi ? routed() : { ...snapshot(), work };
    data.chat.canSend = false; // Chat-only and project work have independent capabilities.
    const calls = [];
    const { phone } = setup({ resume: async () => data,
      async request(name, args) { calls.push([name, args]); return data; } });
    await phone.resume();
    const { chat } = phone.read().data;
    const base = { id: 1, version: 4, ...(multi ? { window: a.id } : {}) };
    const steps = ['Check', 'Report'];
    phone.edit(chat, '  change this  ');
    assert.equal(await phone.act('workerStart', chat, steps), true);
    assert.equal(await phone.act('workerQueue', chat), true);
    assert.equal(phone.read().draft, '  change this  ');
    assert.equal(await phone.act('send', chat), false);
    assert.equal(await phone.act('work', chat), true);
    assert.equal(phone.read().draft, '');
    assert.deepEqual(calls, [['workerStart', { ...base, steps }], ['workerQueue', base],
      ['work', { ...base, text: 'change this' }]]);
  }
});

test('project work refuses invalid stages, lost permissions, busy chats and queued prompts before dispatch', async () => {
  const data = { ...snapshot(), work };
  const { phone, calls, link } = setup({ resume: async () => data });
  await phone.resume();
  phone.edit(data.chat, 'keep');
  link.request = async op => { calls.push(op); return data; };
  assert.equal(await phone.act('workerStart', data.chat, ['check']), true);
  assert.deepEqual(calls.splice(0), ['workerStart']);
  for (const bad of [undefined, [], [' '], ['\0'], [1], ['x'.repeat(4001)], Array(33).fill('x'),
    Array(7).fill('🍏'.repeat(4000))]) assert.equal(await phone.act('workerStart', data.chat, bad), false);
  assert.equal(await phone.act('workerQueue', data.chat, ['not a queue']), false);
  for (const name of ['work', 'workerStart', 'workerQueue']) {
    for (const disabled of [{ ...data, work: undefined }, { ...data, work: { ...work, canPrompt: false, canStart: false } },
      { ...data, chat: { ...data.chat, busy: true } }, { ...data, chat: { ...data.chat, queue: 2 } }]) {
      link.request = async op => { calls.push(op); return op === 'state' ? disabled : data; };
      const polling = phone.poll();
      const pending = phone.act(name, data.chat, name === 'workerStart' ? ['check'] : undefined);
      await polling;
      assert.equal(await pending, false);
      assert.equal(await phone.act(name, data.chat, name === 'workerStart' ? ['check'] : undefined), false);
      assert.ok(!phone.read().action);
      assert.equal(phone.read().draft, 'keep');
      assert.deepEqual(calls.splice(0), ['state']);
      await phone.resume();
    }
  }
});

test('project work pins the reviewed stages while an earlier poll completes', async () => {
  const { phone, calls } = windows();
  await phone.resume();
  const stages = ['original'];
  const polling = phone.poll();
  const launched = phone.act('workerStart', phone.read().data.chat, stages);
  stages[0] = 'replacement';
  await polling;
  assert.equal(await launched, true);
  assert.deepEqual(calls.at(-1), ['workerStart', { id: 1, version: 4, window: a.id, steps: ['original'] }]);
});

test('worker forms keep exact editable stages, separate from stricter launch limits and review state', async () => {
  const { phone, calls } = windows();
  await phone.resume();
  const { chat } = phone.read().data;
  assert.equal(phone.read().workerDraft, null);
  phone.editWorker(chat, { steps: ['', ''], queue: false });
  await phone.poll();
  assert.deepEqual(phone.read().workerDraft, { steps: ['', ''], queue: false });
  assert.equal(phone.hasDrafts(), false);
  const steps = ['first', 'second'];
  phone.editWorker(chat, { steps, queue: false, review: true, confirm: true });
  steps[0] = 'changed outside the session';
  assert.deepEqual(phone.read().workerDraft, { steps: ['first', 'second'], queue: false });
  assert.equal(phone.hasDrafts(), true);
  for (const invalid of [['🍏'.repeat(4001)], [...Array(6).fill('🍏'.repeat(4000)), 'x'.repeat(4000), '!']]) {
    phone.editWorker(chat, { steps: invalid, queue: false });
    assert.equal(await phone.act('workerStart', chat, invalid), false);
    assert.deepEqual(phone.read().workerDraft.steps, invalid);
    phone.dismiss();
  }
  const prior = phone.read().workerDraft;
  for (const bad of [['x'.repeat(1000000)], Array(33).fill('x'), Array(2), [1]]) {
    phone.editWorker(chat, { steps: bad, queue: false });
    assert.deepEqual(phone.read().workerDraft, prior);
    assert.match(phone.read().notice, /edit not applied/i);
    phone.dismiss();
  }
  phone.editWorker(chat, null);
  assert.equal(phone.read().workerDraft, null);
  assert.equal(phone.hasDrafts(), false);
  assert.deepEqual(calls, [['state', { window: a.id }]]);
});

test('worker drafts survive window changes, pause and reconnect but not stale owners or a replacement link', async () => {
  let replace;
  const { phone, calls } = setup({ resume: async () => routed(), onChanged(fn) { replace = fn; },
    async request(op, args) { calls.push(op); return routed(args.window); } });
  await phone.resume();
  const first = phone.read().data.chat;
  const custom = { steps: ['anchor'], queue: false }, queue = { steps: ['other'], queue: true };
  phone.editWorker(first, custom);
  await phone.switchWindow(b);
  const second = phone.read().data.chat;
  assert.equal(phone.read().workerDraft, null);
  phone.editWorker(second, queue);
  phone.editWorker(first, null);
  phone.editWorker({ ...second }, null);
  assert.deepEqual(phone.read().workerDraft, queue);
  phone.pause();
  assert.deepEqual(phone.read(), { status: 'paused' });
  assert.equal(phone.hasDrafts(), true);
  await phone.resume();
  phone.editWorker(second, null);
  assert.deepEqual(phone.read().workerDraft, queue);
  await phone.switchWindow(a);
  phone.editWorker(first, null);
  assert.deepEqual(phone.read().workerDraft, custom);
  const stale = phone.read().data.chat;
  replace();
  assert.equal(phone.hasDrafts(), false);
  await phone.resume();
  phone.editWorker(stale, custom);
  assert.equal(phone.read().workerDraft, null);
  await phone.switchWindow(b);
  assert.equal(phone.read().workerDraft, null);
  assert.deepEqual(calls, ['state', 'state', 'state', 'state']);
});

test('non-dispatched stage refusal keeps the draft, accepts a correction and adds no delivery hold', async () => {
  const { phone, link, calls } = windows();
  await phone.resume();
  const { chat } = phone.read().data;
  const form = { steps: ['inspect'], queue: false };
  phone.editWorker(chat, form);
  const request = link.request, pending = Promise.withResolvers();
  link.request = () => pending.promise;
  const starting = phone.act('workerStart', chat, form.steps);
  phone.editWorker(chat, null);
  assert.deepEqual(phone.read().workerDraft, form);
  const message = 'Edit the worker stage to meet desktop policy.';
  pending.reject(Object.assign(new Error(message), { code: 'invalid' }));
  assert.equal(await starting, false);
  assert.equal(phone.read().status, 'online');
  assert.equal(phone.read().notice, message);
  assert.deepEqual(phone.read().workerDraft, form);
  link.request = request;
  phone.editWorker(chat, { steps: ['check'], queue: false });
  assert.equal(await phone.act('workerStart', chat, ['check']), true);
  assert.equal(phone.read().workerDraft, null);
  assert.equal(phone.hasDrafts(), false);
  assert.deepEqual(calls.map(([op]) => op), ['workerStart']);
});

test('only the matching successful launch consumes a worker draft; queue never consumes unsent stages', async () => {
  const { phone, calls } = windows();
  await phone.resume();
  const { chat } = phone.read().data;
  const form = { queue: false, steps: ['inspect', 'report'] };
  phone.editWorker(chat, { queue: true, steps: [''] });
  assert.equal(phone.hasDrafts(), true);
  assert.equal(await phone.act('workerQueue', chat), true);
  assert.equal(phone.read().workerDraft, null);
  assert.equal(phone.hasDrafts(), false);
  phone.editWorker(chat, { ...form, queue: true });
  assert.equal(await phone.act('workerQueue', chat), true);
  assert.deepEqual(phone.read().workerDraft, form);
  assert.equal(phone.hasDrafts(), true);
  assert.equal(await phone.act('workerStart', chat, ['inspect']), true);
  assert.deepEqual(phone.read().workerDraft, form);
  phone.edit(chat, 'chat only');
  assert.equal(await phone.act('workerStart', chat, [...form.steps]), true);
  assert.equal(phone.read().workerDraft, null);
  assert.equal(phone.read().draft, 'chat only');
  assert.deepEqual(calls[1], ['workerQueue', { id: 1, version: 4, window: a.id }]);
});

test('project work warns only in the originating window, never replays and forgets drafts on revocation', async () => {
  for (const name of ['work', 'workerStart', 'workerQueue']) {
    let changed;
    const calls = [];
    const { phone } = setup({ resume: async () => routed(), onChanged(fn) { changed = fn; },
      async request(op, args) {
        calls.push(op);
        if (op !== 'state') throw Error('private');
        return routed(args.window);
      } });
    await phone.resume();
    await phone.switchWindow(b);
    const { chat } = phone.read().data;
    phone.edit(chat, 'keep this');
    const form = { steps: ['check'], queue: name === 'workerQueue' };
    phone.editWorker(chat, form);
    assert.equal(await phone.act(name, chat, name === 'workerStart' ? ['check'] : undefined), false);
    assert.equal(phone.read().status, 'offline');
    assert.equal(phone.read().workerDraft, undefined);
    await phone.poll();
    assert.equal(phone.read().data.window, b.id);
    assert.equal(phone.read().draft, 'keep this');
    assert.deepEqual(phone.read().workerDraft, form);
    const warning = phone.read().notice;
    assert.match(warning, name === 'work' ? /unconfirmed.*conversation/i : /unconfirmed.*Workers.*starting again/i);
    if (name !== 'work') assert.equal(await phone.act('workerQueue', phone.read().data.chat), false);
    assert.equal(await phone.switchWindow(a), true);
    assert.equal(phone.read().notice, '');
    assert.equal(phone.read().draft, '');
    assert.equal(await phone.switchWindow(b), true);
    assert.equal(phone.read().notice, warning);
    assert.deepEqual(calls, ['state', name, 'state', 'state', 'state']);
    changed();
    assert.equal(phone.hasDrafts(), false);
    assert.equal(phone.read().data, undefined);
    await phone.resume();
    assert.equal(phone.read().data.window, a.id);
    await phone.switchWindow(b);
    assert.equal(phone.read().draft, '');
    assert.equal(phone.read().notice, '');
  }
});

function assertEditsKeepWarning(phone) {
  const { data: { chat }, draft, notice } = phone.read();
  phone.edit(chat, 'x'.repeat(8001));
  assert.equal(phone.read().draft, draft);
  assert.equal(phone.read().notice, notice);
  phone.edit(chat, 'revised');
  assert.equal(phone.read().draft, 'revised');
  assert.equal(phone.read().notice, notice);
}

test('QR stays out of public state, approval precedes pair, and background cancels the attempt', async () => {
  let done, attempts = 0;
  const { phone } = setup({ resume: async () => null, saved: false,
    inspect() { return { host: 'relay.example', expires: 100 }; },
    pair(raw, notify) { attempts++; notify('000001'); return new Promise(resolve => { done = resolve; }); },
  });
  await phone.resume();
  phone.review('private');
  assert.equal(attempts, 0);
  assert.equal(phone.read().host, 'relay.example');
  assert.ok(!JSON.stringify(phone.read()).includes('private'));
  const pairing = phone.confirm();
  assert.ok(phone.read().code && attempts === 1);
  phone.pause();
  done(snapshot());
  await pairing;
  assert.deepEqual(phone.read(), { status: 'paused' });
  await phone.resume();
  assert.equal(phone.read().status, 'welcome');
  await phone.confirm();
  assert.equal(attempts, 1);
});

test('drafts stay with chat IDs; actions carry exactly the active revision; unlink discards drafts', async () => {
  const { phone, calls } = setup({ unlink: async () => true });
  await phone.resume();
  const first = phone.read().data.chat;
  phone.edit(first, 'draft');
  await phone.act('select', first, 2);
  assert.equal(phone.read().draft, '');
  await phone.act('send', first);
  assert.equal(calls.length, 1);
  await phone.act('select', phone.read().data.chat, 1);
  assert.equal(phone.read().draft, 'draft');
  await phone.act('send', first);
  assert.deepEqual(calls.at(-1), ['send', { id: 1, version: 4, text: 'draft' }]);
  assert.equal(phone.read().draft, '');
  phone.edit(first, 'local only');
  phone.editWorker(first, { steps: ['private'], queue: false });
  await phone.unlink();
  assert.equal(phone.read().status, 'welcome');
  assert.equal(phone.hasDrafts(), false);
  await phone.resume();
  assert.equal(phone.read().draft, '');
  assert.equal(phone.read().workerDraft, null);
});

test('a replacement window never inherits closed-window drafts; recovery and discard exclude live windows', async () => {
  const { phone, link } = windows();
  await phone.resume();
  const first = phone.read().data.chat;
  assert.deepEqual(phone.read().unavailableDrafts, []);
  phone.edit(first, 'live anchor');
  await phone.switchWindow(b);
  const other = phone.read().data.chat;
  phone.edit(other, 'keep the original chat text\n');
  phone.editWorker(other, { steps: ['inspect\ncarefully', 'report'], queue: true });
  const replacement = { ...b, id: 'b'.repeat(31) + 'c' };
  link.request = async (op, args) => routed(args.window === b.id ? a.id : args.window, [a, replacement]);
  await phone.poll();
  assert.equal(phone.read().draft, 'live anchor');
  await phone.switchWindow(replacement);
  assert.equal(phone.read().draft, '');
  assert.equal(phone.read().workerDraft, null);
  const items = phone.read().unavailableDrafts;
  assert.equal(items.length, 2);
  assert.equal(new Set(items.map(row => row.key)).size, 2);
  for (const row of items) {
    assert.deepEqual(Object.keys(row).sort(), ['key', 'label', 'text']);
    assert.equal(typeof row.key, 'string');
    assert.match(row.label, /Project.*Window 1.*Chat 1/i);
  }
  assert.ok(items.some(row => row.text === 'keep the original chat text\n'));
  const worker = items.find(row => /worker/i.test(row.label));
  assert.match(worker.text, /project queue/i);
  assert.match(worker.text, /Stage 1.*inspect\ncarefully.*Stage 2.*report/is);
  const active = { steps: ['new window'], queue: false };
  phone.editWorker(phone.read().data.chat, active);
  phone.discardUnavailable();
  assert.deepEqual(phone.read().unavailableDrafts, []);
  assert.deepEqual(phone.read().workerDraft, active);
  phone.editWorker(phone.read().data.chat, null);
  await phone.switchWindow(a);
  assert.equal(phone.read().draft, 'live anchor');
  phone.edit(phone.read().data.chat, '');
  assert.equal(phone.hasDrafts(), false);
});

test('chat recovery requires a known missing ID and rechecks availability before discard', async () => {
  const { phone, link } = setup();
  await phone.resume();
  const first = phone.read().data.chat;
  const form = { steps: ['check'], queue: false };
  phone.editWorker(first, form);
  await phone.act('select', first, 2);
  phone.editWorker(first, null);
  assert.equal(phone.read().workerDraft, null);
  assert.deepEqual(phone.read().unavailableDrafts, [], 'no chat list in this snapshot');
  let ids = [2];
  link.request = async (op, args) => {
    const data = snapshot(args?.target ?? 2);
    data.chat.chats = ids.map(id => ({ id, name: `Thread ${id}` }));
    return data;
  };
  await phone.poll();
  assert.equal(phone.read().unavailableDrafts.length, 1);
  assert.equal(phone.hasDrafts(), true);
  ids = [1, 2];
  await phone.poll();
  phone.discardUnavailable();
  await phone.act('select', phone.read().data.chat, 1);
  assert.deepEqual(phone.read().workerDraft, form);
  phone.edit(phone.read().data.chat, 'old chat');
  ids = [2];
  await phone.poll();
  assert.equal(phone.read().unavailableDrafts.length, 2);
  phone.pause();
  phone.discardUnavailable();
  assert.equal(phone.read().unavailableDrafts, undefined);
  assert.equal(phone.hasDrafts(), true);
  link.resume = link.request;
  await phone.resume();
  assert.equal(phone.read().unavailableDrafts.length, 2);
  phone.discardUnavailable();
  assert.equal(phone.hasDrafts(), false);
  assert.deepEqual(phone.read().unavailableDrafts, []);
});

test('a pending poll cannot redirect discard to an active or newly unavailable draft', async () => {
  const only = id => ({ ...snapshot(), chat: { ...snapshot(id).chat, chats: [{ id }] } });
  const { phone, link } = setup({ request: async () => only(2) });
  await phone.resume();
  phone.edit(phone.read().data.chat, 'returns during confirmation');
  await phone.act('select', phone.read().data.chat, 2);
  phone.editWorker(phone.read().data.chat, { steps: ['not reviewed'], queue: false });
  assert.equal(phone.read().unavailableDrafts.length, 1);
  const reply = Promise.withResolvers();
  link.request = () => reply.promise;
  const poll = phone.poll(), discarding = phone.discardUnavailable();
  reply.resolve(only(1));
  await Promise.all([poll, discarding]);
  assert.equal(phone.read().draft, 'returns during confirmation');
  assert.equal(phone.read().unavailableDrafts.length, 1);
  assert.match(phone.read().unavailableDrafts[0].text, /not reviewed/);
});

test('a full draft survives rejected edits at the beginning, middle and end and a chat switch', async () => {
  const { phone } = setup();
  await phone.resume();
  const chat = phone.read().data.chat;
  const message = 'a'.repeat(7999) + '🍏';
  phone.edit(chat, message);
  assert.equal(phone.read().draft, message);
  for (const offset of [0, 4000, message.length]) {
    phone.edit(chat, message.slice(0, offset) + 'private paste' + message.slice(offset));
    assert.ok(phone.read().draft === message, `draft changed after insertion at ${offset}`);
    assert.match(phone.read().notice, /edit not applied.*8000 characters/i);
    assert.doesNotMatch(phone.read().notice, /private paste/);
    phone.dismiss();
  }
  await phone.act('select', chat, 2);
  assert.equal(phone.read().draft, '');
  await phone.act('select', phone.read().data.chat, chat.id);
  assert.equal(phone.read().draft, message);
});

test('an oversized paste is rejected in full and the next edit can use all 8000 emoji', async () => {
  const { phone } = setup();
  await phone.resume();
  const chat = phone.read().data.chat;
  const message = '🍏'.repeat(8000);
  phone.edit(chat, message + '!');
  assert.match(phone.read().notice, /8000 characters/);
  assert.equal(phone.read().draft, '');
  phone.edit(chat, message);
  assert.equal(phone.read().draft, message);
  assert.equal(phone.read().notice, '');
});

test('a temporary desktop refusal during polling does not kill the chat or consume the draft', async () => {
  const { phone, link, calls } = setup();
  const request = link.request;
  await phone.resume();
  const chat = phone.read().data.chat;
  phone.edit(chat, 'from my phone');
  link.request = async () => { throw Object.assign(new Error('Finish the desktop action.'), { code: 'desktop' }); };
  const poll = phone.poll();
  assert.equal(await phone.act('send', chat), false);
  await poll;
  assert.equal(phone.read().status, 'online');
  assert.ok(!phone.read().action);
  assert.equal(phone.read().draft, 'from my phone');
  assert.match(phone.read().notice, /desktop action/);
  link.request = request;
  assert.equal(await phone.act('send', chat), true);
  assert.deepEqual(calls, [['send', { id: 1, version: 4, text: 'from my phone' }]]);
});

test('worker controls are pinned to the observed run and never send a draft or start work', async () => {
  const worker = { id: 'ab'.repeat(16), revision: 1, canStop: true, canPause: true, canResume: false };
  const data = { ...snapshot(), workers: [worker] };
  const { phone, link, calls } = setup({ resume: async () => data });
  await phone.resume();
  phone.edit(data.chat, 'keep this');
  assert.equal(await phone.act('workerResume', data.chat, worker), false);
  assert.equal(await phone.act('workerPause', data.chat, { ...worker, revision: 0 }), false);
  assert.equal(await phone.act('workerStop', data.chat, { ...worker, id: 'cd'.repeat(16) }), false);
  assert.equal(await phone.act('workerStart', data.chat, worker), false);
  assert.deepEqual(calls, []);
  const request = link.request;
  link.request = async (...args) => { await request(...args); return data; };
  assert.equal(await phone.act('workerPause', data.chat, worker), true);
  assert.equal(await phone.act('workerStop', data.chat, worker), true);
  assert.deepEqual(calls, [
    ['workerPause', { id: 1, version: 4, run: worker.id, revision: 1 }],
    ['workerStop', { id: 1, version: 4, run: worker.id }],
  ]);
  assert.equal(phone.read().draft, 'keep this');
  const reply = Promise.withResolvers();
  link.request = name => { assert.equal(name, 'state'); return reply.promise; };
  const poll = phone.poll();
  const stop = phone.act('workerStop', data.chat, worker);
  reply.resolve({ ...data, workers: [{ ...worker, id: 'cd'.repeat(16) }] });
  await poll;
  assert.equal(await stop, false);
  assert.match(phone.read().notice, /worker/i);
});

test('rejected worker controls keep the unconfirmed send warning through polls', async () => {
  const worker = { id: 'ab'.repeat(16), revision: 1, canPause: true };
  const data = { ...snapshot(), workers: [worker] };
  const requests = [];
  let refusePoll = false;
  let refusal = Object.assign(new Error('Finish the desktop action.'), { code: 'desktop' });
  const { phone } = setup({ resume: async () => data, async request(name) {
    requests.push(name);
    if (name === 'send') throw new Error('connection lost');
    if (name === 'state' && !refusePoll) return data;
    throw refusal;
  } });
  await phone.resume();
  phone.edit(data.chat, 'send only once');
  assert.equal(await phone.act('send', data.chat), false);
  await phone.poll();
  const warning = phone.read().notice;
  assert.match(warning, /delivery is unconfirmed/i);

  assert.equal(await phone.act('workerPause', data.chat, worker), false);
  assert.equal(phone.read().notice, `${warning} ${refusal.message}`);
  await phone.poll();
  assert.equal(phone.read().notice, `${warning} ${refusal.message}`);
  refusePoll = true;
  await phone.poll();
  assert.equal(phone.read().notice, `${warning} ${refusal.message}`);
  refusePoll = false;
  refusal = Object.assign(new Error('Invalid chat action. Refresh and try again.'), { code: 'invalid' });
  assert.equal(await phone.act('workerPause', data.chat, worker), false);
  assert.equal(phone.read().notice, `${warning} ${refusal.message}`);
  assert.equal(await phone.act('workerPause', data.chat, { ...worker, revision: 0 }), false);
  assert.match(phone.read().notice, /delivery is unconfirmed.*worker changed/i);
  assert.equal(await phone.act('workerPause', snapshot(1, 3).chat, worker), false);
  assert.match(phone.read().notice, /delivery is unconfirmed.*chat changed/i);
  await phone.poll();
  assert.match(phone.read().notice, /delivery is unconfirmed.*chat changed/i);
  assert.equal(phone.read().draft, 'send only once');
  assert.deepEqual(requests, ['send', 'workerPause', 'state', 'state', 'workerPause', 'state']);

  phone.dismiss();
  assert.equal(await phone.act('workerPause', data.chat, worker), false);
  assert.equal(phone.read().notice, refusal.message);
});

test('a queued desktop prompt blocks sending and switching without discarding the draft', async () => {
  const data = snapshot();
  data.chat.queue = 1;
  const { phone, calls } = setup({ resume: async () => data });
  await phone.resume();
  phone.edit(data.chat, 'draft');
  for (const name of ['send', 'new', 'select']) assert.equal(await phone.act(name, data.chat, 2), false);
  assert.equal(calls.length, 0);
  assert.equal(phone.read().draft, 'draft');
});

test('a poll never races a write, changed chat blocks the old action, and a late poll cannot restore a paused screen', async () => {
  let complete;
  const { phone, link } = setup();
  await phone.resume();
  let calls = 0;
  link.request = () => { calls++; return new Promise(resolve => { complete = resolve; }); };
  const chat = phone.read().data.chat;
  phone.edit(chat, 'do not send to a different chat');
  const check = phone.poll();
  const send = phone.act('send', chat);
  await phone.poll();
  complete(snapshot(2));
  await Promise.all([check, send]);
  assert.equal(calls, 1);
  assert.equal(phone.read().data.chat.id, 2);
  assert.equal(phone.read().draft, '');
  assert.match(phone.read().notice, /chat changed/i);
  assertEditsKeepWarning(phone);
  const stale = phone.poll();
  phone.pause();
  complete(snapshot(3));
  await stale;
  assert.deepEqual(phone.read(), { status: 'paused' });
});

test('a duplicate unlink cannot interrupt desktop revocation or restart polling', async () => {
  const reply = Promise.withResolvers();
  let attempts = 0;
  const { phone, calls } = setup({ unlink() { attempts++; return reply.promise; } });
  await phone.resume();
  const first = phone.unlink();
  const second = phone.unlink();
  await phone.poll();
  assert.equal(attempts, 1);
  assert.equal(calls.length, 0);
  reply.resolve(true);
  await Promise.all([first, second]);
  assert.equal(phone.read().status, 'welcome');
});

test('desktop unlink beats a late send result and discards drafts even for a matching future chat', async () => {
  const send = Promise.withResolvers();
  let unlinked;
  const { phone } = setup({ onUnlinked(fn) { unlinked = fn; }, request: () => send.promise });
  await phone.resume();
  const chat = phone.read().data.chat;
  phone.edit(chat, 'private');
  phone.editWorker(chat, { steps: ['do not replay'], queue: true });
  const sending = phone.act('send', chat);
  await unlinked(Promise.resolve(true));
  send.resolve(snapshot());
  assert.equal(await sending, false);
  assert.equal(phone.read().status, 'welcome');
  await phone.resume();
  assert.equal(phone.read().draft, '');
  assert.equal(phone.read().workerDraft, null);
  assert.equal(phone.hasDrafts(), false);
  assert.equal(phone.read().notice, '');
});

test('offline retry keeps unlink accessible and does not overlap a second retry', async () => {
  let attempts = 0, finish;
  const { phone } = setup({ resume: async () => {
    attempts++;
    if (attempts === 1) throw new Error();
    return new Promise(resolve => { finish = resolve; });
  }, unlink: async () => false });
  await phone.resume();
  const reconnect = phone.poll();
  assert.equal(phone.read().status, 'offline');
  assert.equal(phone.read().retrying, true);
  assert.match(phone.read().notice, /same linked workspace/i);
  assert.match(phone.read().notice, /automatically/i);
  assert.match(phone.read().notice, /only.*no longer lists/i);
  await phone.poll();
  assert.equal(attempts, 2);
  await phone.unlink();
  finish(snapshot());
  await reconnect;
  assert.equal(phone.read().status, 'welcome');
});

test('uncertain delivery warns, keeps draft, and reconnects with fresh state, not another send', async () => {
  let sends = 0;
  const { phone } = setup({ async request() { sends++; throw new Error('private diagnostic'); } });
  await phone.resume();
  const chat = phone.read().data.chat;
  phone.edit(chat, 'a message');
  assert.ok(phone.hasDrafts());
  await phone.act('send', chat);
  assert.equal(phone.read().status, 'offline');
  assert.ok(!JSON.stringify(phone.read()).includes('private diagnostic'));
  await phone.poll();
  assert.equal(sends, 1);
  assert.equal(phone.read().status, 'online');
  assert.equal(phone.read().draft, 'a message');
  assert.match(phone.read().notice, /check|confirm/i);
  assertEditsKeepWarning(phone);
});
