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
