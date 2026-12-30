import test from 'node:test';
import assert from 'node:assert/strict';
import { createSession } from '../session.mjs';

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
const routed = (window = a.id, windows = [a, b]) => ({ ...snapshot(), window, windows, work });
function windows() {
  const calls = [];
  return { ...setup({ resume: async () => routed(), async request(name, args) {
    calls.push([name, args]);
    return routed(args.window);
  } }), calls };
}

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
    assert.equal(await phone.act(name, chat, name === 'workerStart' ? ['check'] : undefined), false);
    assert.equal(phone.read().status, 'offline');
    await phone.poll();
    assert.equal(phone.read().data.window, b.id);
    assert.equal(phone.read().draft, 'keep this');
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
  await phone.unlink();
  assert.equal(phone.read().status, 'welcome');
  await phone.resume();
  assert.equal(phone.read().draft, '');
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
  const sending = phone.act('send', chat);
  await unlinked(Promise.resolve(true));
  send.resolve(snapshot());
  assert.equal(await sending, false);
  assert.equal(phone.read().status, 'welcome');
  await phone.resume();
  assert.equal(phone.read().draft, '');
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
