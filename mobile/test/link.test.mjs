import test from 'node:test';
import assert from 'node:assert/strict';
import { createCipheriv, createDecipheriv, randomBytes } from 'node:crypto';
import { setImmediate as tick } from 'node:timers/promises';
import { createLink } from '../link.mjs';
import { createSession } from '../session.mjs';

const hex = n => randomBytes(n).toString('hex');
const snapshot = {
  project: 'Workspace', slot: 2, mission: null,
  chat: { id: 4, version: 13, chats: [{ id: 4, name: 'A' }, { id: 7, name: 'B' }],
    messages: [{ who: 'hermes', text: 'Hello, 世界 🌱' }], provider: '', model: '',
    status: 'Ready', busy: false, canStop: false, canSend: true, queue: 0, plan: [] },
};

// A separate implementation of the desktop end. Do not use the phone codec here.
function harness(options = {}) {
  const room = hex(16), secret = hex(32), key = hex(32);
  const url = `wss://relay.example:8443/v1/${room}`;
  let time = Math.floor(Date.now() / 1000), stored = null;
  const invite = { v: 1, url, secret, expires: time + 120 };
  const sockets = [], ids = new Set(), nonces = new Set();
  const aad = side => Buffer.from(`devtonic:1:${room}:${side}`);
  class Socket {
    constructor(address) {
      this.url = address;
      this.sent = [];
      sockets.push(this);
      this.readyState = 0;
      if (!options.manualOpen) queueMicrotask(() => this.open());
    }
    open() { this.readyState = 1; this.onopen?.(); }
    close() {
      // Android cannot close a socket until the native onOpen registers it.
      if (this.readyState === 1) this.closed = true;
      this.readyState = 2;
    }
    send(text) { this.sent.push(text); }
    read(pair = false) {
      const frame = this.sent.shift();
      assert.ok(typeof frame === 'string' && /^[0-9a-f]+$/.test(frame) && frame.length <= 524288);
      const bytes = Buffer.from(frame, 'hex'), nonce = bytes.subarray(0, 12);
      assert.ok(!nonces.has(frame.slice(0, 24)));
      nonces.add(frame.slice(0, 24));
      const decipher = createDecipheriv('aes-256-gcm', Buffer.from(pair ? secret : key, 'hex'), nonce);
      decipher.setAAD(aad('phone'));
      decipher.setAuthTag(bytes.subarray(-16));
      const raw = Buffer.concat([decipher.update(bytes.subarray(12, -16)), decipher.final()]).toString();
      const obj = JSON.parse(raw);
      assert.ok(JSON.stringify(obj) === raw && obj.at === time);
      assert.match(obj.id, /^[a-f0-9]{32}$/);
      assert.ok(!ids.has(obj.id));
      ids.add(obj.id);
      assert.equal(obj.type, pair ? 'pair' : 'request');
      return obj;
    }
    frame(data, side = 'desktop', encryptionKey = data.type === 'linked' ? secret : key) {
      const nonce = randomBytes(12);
      const cipher = createCipheriv('aes-256-gcm', Buffer.from(encryptionKey, 'hex'), nonce);
      cipher.setAAD(aad(side));
      const raw = Buffer.from(JSON.stringify({ at: time, ...data }));
      return Buffer.concat([nonce, cipher.update(raw), cipher.final(), cipher.getAuthTag()]).toString('hex');
    }
    receive(data) { this.onmessage?.({ data }); }
    reply(id, data = snapshot) { this.receive(this.frame({ type: 'reply', id, data })); }
  }
  const storage = {
    async getItemAsync() { return stored; },
    async setItemAsync(_, value) { stored = value; },
    async deleteItemAsync() { stored = null; },
  };
  const restart = () => createLink({ randomBytes, WebSocket: Socket, storage, now: () => time, ...options });
  const link = restart();
  const qr = JSON.stringify(invite);
  async function resume() {
    stored = JSON.stringify({ url, key });
    const promise = link.resume();
    await tick();
    const s = sockets.at(-1), request = s.read();
    assert.equal(request.name, 'state');
    assert.deepEqual(request.args, {});
    s.reply(request.id);
    assert.deepEqual(await promise, snapshot);
    return s;
  }
  return { link, invite, qr, sockets, key, resume, restart, storage, get stored() { return stored; },
    advance(seconds) { time += seconds; } };
}

test('inspect reveals host, not the room or key; a QR cannot enable insecure transport', () => {
  const { link, qr, invite, sockets } = harness();
  assert.deepEqual(link.inspect(qr), { host: 'relay.example:8443', expires: invite.expires });
  const path = new URL(invite.url).pathname;
  for (const bad of ['abc', '{}', 'null', JSON.stringify({ ...invite, secret: 'G'.repeat(64) }),
    JSON.stringify({ ...invite, v: 2 }), JSON.stringify({ ...invite, expires: invite.expires - 120 }),
    JSON.stringify({ ...invite, allowLoopback: true }),
    ...['ws://127.0.0.1:9012' + path, 'ws://relay.example' + path, 'wss://relay.example/../x' + path,
      'wss://u@relay.example' + path, 'wss://@relay.example' + path, invite.url + '?', invite.url + '#',
      invite.url + '/extra', invite.url + '\n', 'wss://relay.example:0' + path, 'https://relay.example' + path,
      'wss://relay.example:65536' + path, 'wss://relay.example:443/x/..' + path,
    ].map(url => JSON.stringify({ ...invite, url }))]) {
    assert.throws(() => link.inspect(bad), /QR|invitation/i);
  }
  for (const hostname of ['a..b', '-relay.example', 'test-.example', 'a'.repeat(64) + '.example', '127.1']) {
    assert.throws(() => link.inspect(JSON.stringify({ ...invite, url: 'wss://' + hostname + path })));
  }
  const testLink = harness({ allowLoopback: true }).link;
  assert.equal(testLink.inspect(JSON.stringify({ ...invite, url: 'ws://127.0.0.1:9012' + path })).host, '127.0.0.1:9012');
  assert.throws(() => testLink.inspect(JSON.stringify({ ...invite, url: 'ws://localhost:9012' + path })));
  assert.equal(sockets.length, 0);
});

test('pair and resume pass a canonical origin to Android even for an explicit default port', async () => {
  const h = harness();
  const url = h.invite.url.replace('relay.example:8443', 'RELAY.example:443');
  const pairing = h.link.pair(JSON.stringify({ ...h.invite, url }), () => {});
  await tick();
  const peer = h.sockets[0];
  peer.receive(peer.frame({ type: 'linked', id: peer.read(true).id, key: h.key }));
  await tick();
  peer.reply(peer.read().id);
  await pairing;
  h.link.close();
  // Also exercise a record saved by a previous build, not just a fresh pairing.
  await h.storage.setItemAsync(null, JSON.stringify({ url, key: h.key }));
  const resume = h.link.resume();
  await tick();
  const next = h.sockets[1];
  next.reply(next.read().id);
  await resume;
  h.link.close();
  assert.ok([peer, next].every(s => s.url === new URL(url).href));
});

test('pair displays the exact six digits, rotates secrets, persists only {url,key}, then fetches state', async () => {
  const h = harness();
  assert.equal(await h.link.resume(), null);
  let code;
  const paired = h.link.pair(h.qr, value => { code = value; });
  await tick();
  const s = h.sockets[0], req = s.read(true);
  assert.deepEqual(Object.keys(req).sort(), ['at', 'code', 'id', 'type']);
  assert.match(code, /^\d{6}$/);
  assert.ok(req.code === code && h.stored === null && s.url === h.invite.url);
  s.receive(s.frame({ type: 'linked', id: hex(16), key: h.key }));
  assert.equal(h.stored, null);
  s.receive(s.frame({ type: 'linked', id: req.id, key: h.key }));
  await tick();
  const stored = JSON.parse(h.stored);
  assert.deepEqual(Object.keys(stored).sort(), ['key', 'url']);
  assert.ok(stored.url === h.invite.url && stored.key === h.key);
  const state = s.read();
  assert.equal(state.name, 'state');
  s.reply(state.id);
  assert.deepEqual(await paired, snapshot);
  h.link.close();
  assert.ok(s.closed && h.stored);
});

for (const interrupt of ['cancel', 'pause']) {
  test(`${interrupt} while connecting closes a late Android socket without touching its replacement`, async () => {
    const h = harness({ manualOpen: true });
    const phone = createSession(h.link);
    await phone.resume();
    phone.review(h.qr);
    const first = phone.confirm();
    const old = h.sockets[0];
    phone[interrupt]();
    await first;
    assert.equal(old.readyState, 2);
    if (interrupt === 'pause') await phone.resume();
    phone.review(h.qr);
    const second = phone.confirm();
    const active = h.sockets[1];
    active.open();
    await tick();
    old.open();
    await tick();
    assert.ok(!active.closed && active.sent.length === 1);
    phone.cancel();
    await second;
    assert.ok(old.closed && !old.onopen && !old.sent.length);
    assert.equal(phone.read().status, 'welcome');
  });
}

test('Cancel beats queued approval; a new pairing ends cancellation before storage and first snapshot', async () => {
  const h = harness();
  const phone = createSession(h.link);
  await phone.resume();
  async function start() {
    phone.review(h.qr);
    const pairing = phone.confirm();
    await tick();
    const peer = h.sockets.at(-1);
    assert.equal(phone.read().status, 'pairing');
    return { pairing, peer, approve() {
      peer.receive(peer.frame({ type: 'linked', id: peer.read(true).id, key: h.key }));
    } };
  }
  const first = await start();
  first.approve();
  phone.cancel();
  await first.pairing;
  assert.ok(!h.stored && !h.link.saved);
  const write = Promise.withResolvers();
  const save = h.storage.setItemAsync;
  let atSave;
  h.storage.setItemAsync = async (...args) => {
    atSave = phone.read().status;
    await write.promise;
    await save(...args);
  };
  const second = await start();
  second.approve();
  await tick();
  assert.equal(atSave, 'connecting');
  assert.equal(h.link.connected, false);
  phone.cancel(); // A stale press must not show welcome while the key is being saved.
  assert.equal(phone.read().status, 'connecting');
  write.resolve();
  await tick();
  const state = second.peer.read();
  assert.equal(state.name, 'state');
  phone.cancel();
  assert.equal(phone.read().status, 'connecting');
  second.peer.reply(state.id);
  await second.pairing;
  assert.equal(phone.read().status, 'online');
  assert.ok(h.stored && h.link.saved);
  phone.pause();
});

test('pairing expiry while waiting for approval and socket loss both fail closed without retry', async () => {
  for (const expired of [true, false]) {
    const h = harness();
    const result = h.link.pair(h.qr, () => {});
    await tick();
    const s = h.sockets[0], { id } = s.read(true);
    if (expired) {
      h.advance(120);
      s.receive(s.frame({ id, type: 'linked', key: h.key }));
    } else s.onerror({ message: h.invite.secret });
    await assert.rejects(result, error => !error.message.includes(h.invite.secret));
    assert.ok(s.closed && !h.stored);
    assert.equal(h.sockets.length, 1);
  }
});

test('only v1 operations and exact typed arguments; desktop public errors are not snapshots', async () => {
  const { link, resume } = harness();
  const s = await resume();
  const base = { id: 4, version: 13 };
  for (const [name, args] of [['run', {}], ['send', base], ['send', { ...base, text: ' ' }],
    ['send', { ...base, text: 'a'.repeat(8001) }], ['stop', { ...base, extra: 0 }],
    ['send', { ...base, text: 'a\u0000b' }], ['send', { ...base, text: '\ud800' }], ['stop', { ...base, id: -1 }],
    ['select', { ...base, target: '4' }], ['new', { id: 4, version: NaN }], ['state', base]]) {
    await assert.rejects(link.request(name, args));
  }
  assert.equal(s.sent.length, 0);
  for (const [name, args] of [['send', { ...base, text: 'hello 世界' }], ['stop', base], ['new', base], ['select', { ...base, target: 7 }]]) {
    const promise = link.request(name, args);
    const req = s.read();
    assert.equal(req.name, name);
    assert.deepEqual(req.args, args);
    s.reply(req.id);
    assert.deepEqual(await promise, snapshot);
  }
  const bad = link.request('stop', base);
  s.receive(s.frame({ type: 'reply', id: s.read().id, error: 'Chat changed.' }));
  await assert.rejects(bad, /Chat changed/);
  link.close();
});

test('worker controls bind to the displayed chain only and malformed task or worker snapshots are ignored', async () => {
  const { link, resume } = harness();
  const s = await resume();
  const base = { id: 4, version: 13, run: 'ab'.repeat(16) };
  const row = { id: base.run, revision: 7, count: 29, done: 0, status: 'running', phase: 'Working…',
    canStop: true, canPause: true, canResume: false };
  const data = { ...snapshot, workers: [row], tasks: { count: 2, done: 1, items: [{ text: 'Check', status: 'pending' }] } };
  for (const name of ['workerStop', 'workerPause', 'workerResume']) {
    const args = name === 'workerStop' ? base : { ...base, revision: 7 };
    for (const bad of [{ ...args, run: 'xx' }, { ...args, revision: true }, { ...args, full: true }]) {
      await assert.rejects(link.request(name, bad), /Invalid/);
    }
    const pending = link.request(name, args);
    const req = s.read();
    assert.equal(req.name, name);
    assert.deepEqual(req.args, args);
    s.reply(req.id, { ...data, workers: [{ ...row, canStop: 'yes' }] });
    s.reply(req.id, { ...data, tasks: { count: 0, done: 2, items: [] } });
    s.reply(req.id, data);
    assert.deepEqual(await pending, data);
  }
  await assert.rejects(link.request('workerStart', base));
  link.close();
});

test('only an unassigned queue can suppress the displayed stage count', async () => {
  const { link, resume } = harness();
  const s = await resume();
  const row = { id: hex(16), revision: 1, done: 0, count: 1, phase: '', status: 'running',
    canPause: false, canResume: false, canStop: true, queueUnselected: true };
  const state = fields => ({ ...snapshot, workerTitles: true, workers: [{ ...row, ...fields }] });
  const pending = link.request('state', {});
  const { id } = s.read();
  for (const bad of [{ queueUnselected: 1 }, { count: 2 }, { done: 1 }, { status: 'done' },
    { canPause: true }, { canResume: true }, { title: 'Stage title' }, { stageTitle: 'First' },
    { checklist: { done: 0, total: 1, live: true } }]) s.reply(id, state(bad));
  s.reply(id, state({}));
  assert.deepEqual(await pending, state({}));
  link.close();
});

test('worker progress is response-only, checked and optional even on a shared window', async () => {
  const { link, resume } = harness();
  const s = await resume();
  const window = hex(16), windows = [{ id: window, project: snapshot.project, slot: snapshot.slot }];
  const row = { id: hex(16), revision: 5, count: 3, done: 1, status: 'running', phase: 'Working…',
    canStop: true, canPause: true, canResume: false };
  const counts = { done: 2, total: 3, live: true };
  const details = { title: '🦉'.repeat(64), stageTitle: 'Review', checklist: { ...counts, current: 'Check layout' } };
  const state = (workerTitles, fields) => ({ ...snapshot, window, windows, workers: [{ ...row, ...fields }],
    ...(workerTitles === undefined ? {} : { workerTitles }) });
  await assert.rejects(link.request('state', { window, workerTitles: true }), /Invalid/);
  await assert.rejects(link.request('phone.shareWorkerTitles', {}), /Invalid/);
  for (const valid of [state(undefined, {}), state(false, { checklist: counts }), state(true, details)]) {
    const pending = link.request('state', { window });
    const { id } = s.read();
    for (const bad of [state(1, {}), state(undefined, details), state(false, details),
      state(true, { title: 'a'.repeat(65) }), state(true, { title: 'a\nb' }), state(true, { stageTitle: 'bad\u202e' }),
      state(true, { checklist: { ...counts, total: 1 } }), state(true, { checklist: { ...counts, rows: [] } }),
      state(true, { checklist: { ...counts, current: 'stale', live: false } }),
      state(true, { status: 'gate', checklist: counts }), state(true, { checklist: { ...counts, current: 'x\r' } })]) {
      s.reply(id, bad);
    }
    s.reply(id, valid);
    assert.deepEqual(await pending, valid);
  }
  link.close();
});

test('window and work extensions are independently optional, complete and bounded', async () => {
  const { link, resume } = harness();
  const s = await resume();
  const row = { id: hex(16), project: snapshot.project, slot: snapshot.slot };
  const windows = Array.from({ length: 32 }, () => ({ ...row, id: hex(16) }));
  windows[31] = row;
  const routed = { window: row.id, windows };
  const work = { canPrompt: true, canStart: false, promptReason: '', startReason: 'Busy' };
  const draftScope = hex(16);
  for (const fields of [{}, { draftScope }, { draftScope, work }, routed, { work }, { ...routed, work }]) {
    const pending = link.request('state');
    const { id } = s.read();
    const data = { ...snapshot, ...fields };
    for (const bad of [{ window: row.id }, { windows }, { ...routed, windows: [] },
      { ...routed, draftScope }, { draftScope: null }, { draftScope: 1 },
      { draftScope: 'A'.repeat(32) }, { draftScope: hex(15) },
      { ...routed, windows: windows.slice(0, -1) }, { ...routed, windows: [row, row] },
      { ...routed, windows: [...windows, { ...row, id: hex(16) }] },
      ...[{ id: 'A'.repeat(32) }, { id: 3 }, { project: false }, { slot: 0 }, { slot: 1.5 }]
        .map(change => ({ ...routed, windows: [row, { ...windows[0], ...change }] })),
      { work: null }, ...[{ canPrompt: 1 }, { canStart: 'yes' }, { promptReason: null }, { startReason: undefined }]
        .map(change => ({ work: { ...work, ...change } }))]) s.reply(id, { ...snapshot, ...bad });
    s.reply(id, data);
    assert.deepEqual(await pending, data);
  }
  link.close();
});

test('state and all writes accept an exact window ID except unlink; work never accepts launch arguments', async () => {
  const { link, resume } = harness();
  const s = await resume();
  const base = { id: 4, version: 13 }, run = hex(16), window = hex(16);
  const data = { ...snapshot, window, windows: [{ id: window, project: snapshot.project, slot: snapshot.slot }] };
  const text = '🍏'.repeat(8000);
  for (const [name, args] of [['state', {}], ['stop', base], ['new', base], ['select', { ...base, target: 7 }],
    ['workerPause', { ...base, run, revision: 7 }], ['workerResume', { ...base, run, revision: 7 }],
    ['workerStop', { ...base, run }], ['send', { ...base, text: 'message' }], ['work', { ...base, text }],
    ['workerStart', { ...base, steps: ['check\nthis', '\tthen that'] }], ['workerQueue', base]]) {
    for (const route of [{ window }, {}]) {
      const expected = { ...args, ...route };
      const pending = link.request(name, expected);
      if (!s.sent.length) await pending;
      const req = s.read();
      assert.equal(req.name, name);
      assert.deepEqual(req.args, expected);
      const reply = route.window ? data : snapshot;
      s.reply(req.id, reply);
      assert.deepEqual(await pending, reply);
    }
    for (const bad of [null, 1, [window], 'A'.repeat(32), 'a'.repeat(31), undefined]) {
      await assert.rejects(link.request(name, { ...args, window: bad }), { code: 'invalid' });
    }
    await assert.rejects(link.request(name, { ...args, draftScope: window }), { code: 'invalid' });
  }
  await assert.rejects(link.request('unlink', { window }), { code: 'invalid' });
  for (const bad of [' ', 3, 'bad\0text', '\ud800', text + 'x']) {
    await assert.rejects(link.request('work', { ...base, text: bad }), { code: 'invalid' });
  }
  await assert.rejects(link.request('work', { ...base, text, steps: ['other'] }), { code: 'invalid' });
  await assert.rejects(link.request('workerQueue', { ...base, steps: [] }), { code: 'invalid' });
  assert.equal(s.sent.length, 0);
  link.close();
});

test('only a matching, explicit stage refusal confirms a worker was not dispatched', async () => {
  const { link, resume } = harness();
  const peer = await resume();
  const scope = { id: 4, version: 13, window: hex(16) };
  const args = { ...scope, steps: ['Check the sample'] };
  const first = link.request('workerStart', args);
  const id = peer.read().id;
  const rejected = { type: 'reply', id, rejected: true, error: 'Review the worker stages.' };
  for (const change of [{ id: hex(16) }, { rejected: 1 }, { rejected: false }, { error: 1 }, { data: snapshot }]) {
    peer.receive(peer.frame({ ...rejected, error: 'Malformed', ...change }));
  }
  peer.receive(peer.frame(rejected));
  // A later generic error cannot replace the definitive refusal, nor vice versa.
  peer.receive(peer.frame({ type: 'reply', id, error: 'Snapshot unavailable.' }));
  await assert.rejects(first, { code: 'invalid', message: rejected.error });
  for (const [name, fields] of [['workerQueue', scope], ['work', { ...scope, text: 'Check' }], ['workerStart', args]]) {
    const pending = link.request(name, fields);
    const next = peer.read().id;
    peer.receive(peer.frame(name === 'workerStart' ? rejected : { ...rejected, id: next }));
    peer.receive(peer.frame({ type: 'reply', id: next, error: 'Snapshot unavailable.' }));
    await assert.rejects(pending, { code: 'desktop', message: 'Snapshot unavailable.' });
  }
  assert.ok(link.connected && !peer.sent.length);
  link.close();
});

test('confirmed missing selector permits a custom chain but a generic queue failure still holds launches', async () => {
  const { phone, peer } = await onlinePhone();
  const refresh = phone.poll();
  peer.reply(peer.read().id, { ...snapshot, work: { canStart: true, canPrompt: true, startReason: '', promptReason: '' } });
  await refresh;
  const { chat } = phone.read().data;
  const error = 'Queue not started. This project has no scripts/chain/queue.mjs. Use custom stages or recover in desktop Chat.';
  for (const reason of [error, 'Snapshot unavailable.']) {
    const pending = phone.act('workerQueue', chat);
    peer.receive(peer.frame({ type: 'reply', id: peer.read().id, error: reason }));
    assert.equal(await pending, false);
    if (reason === error) assert.equal(phone.read().notice, error);
  }
  assert.match(phone.read().notice, /unconfirmed.*Workers/i);
  assert.equal(await phone.act('workerStart', chat, ['Inspect']), false);
  assert.equal(peer.sent.length, 0);
  phone.pause();
});

test('a stage refusal permits correction; a missing launch snapshot blocks duplicate starts without disconnecting', async () => {
  const { phone, peer } = await onlinePhone();
  const refresh = phone.poll();
  peer.reply(peer.read().id, { ...snapshot, work: { canStart: true, canPrompt: true, startReason: '', promptReason: '' } });
  await refresh;
  const { chat } = phone.read().data;
  const first = phone.act('workerStart', chat, ['Review the fixture']);
  const error = 'Check the stages for private text.';
  const { id } = peer.read();
  peer.receive(peer.frame({ type: 'reply', id, rejected: true, error }));
  peer.reply(id); // A stale snapshot must not turn the refusal into success.
  assert.equal(await first, false);
  assert.equal(phone.read().notice, error);
  const corrected = phone.act('workerStart', chat, ['Build the fixture']);
  const request = peer.read();
  assert.deepEqual(request.args.steps, ['Build the fixture']);
  peer.receive(peer.frame({ type: 'reply', id: request.id, error: 'Snapshot unavailable.' }));
  assert.equal(await corrected, false);
  assert.equal(phone.read().status, 'online');
  assert.match(phone.read().notice, /unconfirmed.*Workers/i);
  assert.equal(await phone.act('workerQueue', chat), false);
  assert.equal(peer.sent.length, 0);
  phone.pause();
});

test('workerStart validates dense plain steps by code points and aggregate UTF-8 bytes before sending', async () => {
  const { link, resume } = harness();
  const s = await resume();
  const base = { id: 4, version: 13 };
  const full = [...Array(6).fill('🍏'.repeat(4000)), 'x'.repeat(4000)];
  for (const steps of [full, Array(32).fill('a')]) {
    const pending = link.request('workerStart', { ...base, steps });
    if (!s.sent.length) await pending;
    const req = s.read();
    assert.deepEqual(req.args.steps, steps);
    s.reply(req.id);
    await pending;
  }
  for (const steps of ['a', [], Array(33).fill('a'), [...full, 'a'], new Array(1), ['x', 3], [' \n\t'],
    ['\udfff'], ['a\0'], ['a\rb'], ['a\u200eb'], ['🍏'.repeat(4001)]]) {
    await assert.rejects(link.request('workerStart', { ...base, steps }), { code: 'invalid' });
  }
  assert.equal(s.sent.length, 0);
  link.close();
});

test('unauthenticated, oversized, stale, wrong direction, unknown and finished replies cannot settle a request', async () => {
  const { link, resume } = harness();
  const s = await resume();
  const p = link.request('state');
  // Use the request's fixture clock. A wall-clock rollover here would make
  // the stale case exactly 60 seconds old, inside the accepted window.
  const { id, at } = s.read();
  const obj = { type: 'reply', id, data: { ...snapshot, project: 'Ignored' } };
  const valid = s.frame(obj);
  for (const frame of [null, 'ff', valid.toUpperCase(), '00'.repeat(262145), valid.slice(0, -1) + (valid.endsWith('0') ? '1' : '0'),
    s.frame(obj, 'phone'), s.frame({ ...obj, id: hex(16) }), s.frame({ ...obj, at: at - 61 }),
    s.frame({ ...obj, data: { chat: null } })]) s.receive(frame);
  s.reply(id);
  assert.deepEqual(await p, snapshot);
  const later = link.request('state');
  s.receive(valid);
  s.reply(s.read().id);
  assert.deepEqual(await later, snapshot);
  link.close();
});

test('interruption discards late answers; foreground resume issues state only and never replays sends', async () => {
  const h = harness();
  const s = await h.resume();
  const p = h.link.request('send', { id: 4, version: 13, text: 'once' });
  const sent = s.read();
  assert.equal(sent.name, 'send');
  h.link.close();
  s.reply(sent.id);
  await assert.rejects(p);
  const resumed = h.link.resume();
  await tick();
  const other = h.sockets[1], req = other.read();
  assert.equal(req.name, 'state');
  assert.equal(other.sent.length, 0);
  other.reply(req.id);
  await resumed;
  const unlinking = h.link.unlink();
  const unlink = other.read();
  assert.equal(unlink.name, 'unlink');
  assert.deepEqual(unlink.args, {});
  other.reply(unlink.id, true);
  assert.equal(await unlinking, true);
  assert.ok(other.closed && !h.stored);
});

async function onlinePhone() {
  const h = harness();
  const phone = createSession(h.link);
  await h.storage.setItemAsync(null, JSON.stringify({ url: h.invite.url, key: h.key }));
  const resume = phone.resume();
  await tick();
  const peer = h.sockets[0];
  peer.reply(peer.read().id);
  await resume;
  return { h, phone, peer };
}

test('revocation in another window stops idle and in-flight clients without deleting a replacement', async () => {
  for (const broadcast of [true, false]) {
    const h = harness();
    const first = {}, next = {};
    let changed;
    h.storage.revision = first;
    h.storage.watch = notify => { changed = notify; };
    h.storage.ifCurrent = async (expected, send) => {
      if (expected !== h.storage.revision) return false;
      send?.();
      return true;
    };
    const link = h.restart(), phone = createSession(link);
    await h.storage.setItemAsync(null, JSON.stringify({ url: h.invite.url, key: h.key }));
    const resume = phone.resume();
    await tick();
    const peer = h.sockets[0];
    peer.reply(peer.read().id);
    await resume;
    phone.edit(snapshot.chat, 'private');
    h.storage.revision = next;
    if (broadcast) changed?.();
    else void phone.act('send', snapshot.chat);
    await tick();
    assert.ok(peer.closed && !peer.sent.length && !link.connected && h.stored);
    assert.equal(phone.read().status, 'welcome');
    assert.ok(!phone.hasDrafts());
    assert.ok(h.storage.revision === next);
  }
});

test('a different saved pairing cannot inherit a paused draft or delivery warning under the same chat name', async () => {
  const { h, phone, peer } = await onlinePhone();
  phone.edit(snapshot.chat, 'only the first desktop may see this');
  const send = phone.act('send', snapshot.chat);
  peer.onclose();
  assert.equal(await send, false);
  phone.pause();
  h.storage.revision = {};
  const resuming = phone.resume();
  await tick();
  const other = h.sockets[1];
  if (other) other.reply(other.read().id);
  await resuming;
  assert.ok(!phone.hasDrafts() && !phone.read().draft && !phone.read().notice.includes('Delivery'));
});

test('offline unlink during a held retry cannot delete the new revision observed in that read', async () => {
  const h = harness(), first = {}, next = {};
  const read = Promise.withResolvers();
  let erased;
  h.storage.revision = first;
  h.storage.deleteRevisionAsync = async expected => { erased = expected; };
  h.storage.deleteItemAsync = async () => { erased = h.storage.revision; };
  await h.resume();
  h.link.close();
  h.storage.getItemAsync = async () => { h.storage.revision = next; return read.promise; };
  const retry = h.link.resume();
  await tick();
  const unlink = h.link.unlink();
  read.resolve(h.stored);
  await assert.rejects(retry);
  await unlink;
  assert.ok(erased === first, 'unlink must be pinned before retry reads the replacement');
});

test('only a fresh, exact session-key desktop event unlinks an idle phone', async () => {
  const { h, phone, peer } = await onlinePhone();
  phone.edit(snapshot.chat, 'private draft');
  const event = { type: 'unlinked', id: hex(16) };
  const valid = peer.frame(event);
  const now = h.invite.expires - 120;
  for (const frame of [JSON.stringify({ ...event, at: now }), peer.frame(event, 'phone'),
    peer.frame(event, 'desktop', h.invite.secret), valid.slice(0, -2),
    ...[{ type: 'unlink' }, { data: true }, { at: now + 61 }, { at: now - 61 }, { at: now + 0.5 },
      { at: String(now) }, { id: undefined }, { id: 'A'.repeat(32) }, { id: 'a'.repeat(31) },
      { id: [event.id] }].map(change => peer.frame({ ...event, ...change }))]) peer.receive(frame);
  await tick();
  assert.ok(h.stored && h.link.connected && phone.read().status === 'online');
  peer.receive(valid);
  assert.equal(phone.read().data, undefined);
  assert.equal(phone.read().draft, undefined);
  await tick();
  assert.equal(phone.read().status, 'welcome');
  assert.match(phone.read().notice, /unlinked.*computer|computer.*unlinked/i);
  assert.ok(!h.link.saved && !h.stored && !h.link.connected && peer.closed && !peer.sent.length);
  await phone.poll();
  assert.equal(h.sockets.length, 1);
});

test('pairing key cannot revoke; session unlink interrupts the first state request', async () => {
  const h = harness(), phone = createSession(h.link);
  await phone.resume();
  phone.review(h.qr);
  const pairing = phone.confirm();
  await tick();
  const peer = h.sockets[0], { id } = peer.read(true);
  peer.receive(peer.frame({ type: 'unlinked', id }, 'desktop', h.invite.secret));
  assert.equal(phone.read().status, 'pairing');
  peer.receive(peer.frame({ type: 'linked', id, key: h.key }));
  await tick();
  const state = peer.read();
  peer.receive(peer.frame({ type: 'unlinked', id: hex(16) }));
  peer.reply(state.id);
  await pairing;
  await tick();
  assert.equal(phone.read().status, 'welcome');
  assert.ok(!h.stored && peer.closed && !peer.sent.length);
});

test('revocation during the initial save erases the committed key without sending a request', async () => {
  const h = harness(), phone = createSession(h.link);
  const gate = Promise.withResolvers(), write = h.storage.setItemAsync;
  h.storage.setItemAsync = async (...args) => { await gate.promise; await write(...args); };
  await phone.resume();
  phone.review(h.qr);
  const confirming = phone.confirm();
  await tick();
  const peer = h.sockets[0];
  peer.receive(peer.frame({ type: 'linked', id: peer.read(true).id, key: h.key }));
  await tick();
  try {
    assert.equal(phone.read().status, 'connecting');
    assert.ok(!h.stored && !h.link.connected);
    peer.receive(peer.frame({ type: 'unlinked', id: hex(16) }));
    assert.equal(phone.read().status, 'unlinking');
  } finally { gate.resolve(); }
  await confirming;
  await tick();
  assert.equal(phone.read().status, 'welcome');
  assert.ok(!peer.sent.length && !h.link.saved && !h.stored);
});

test('unlink interrupts a queued send; deletion stays ahead of resume without revealing a paused screen', async () => {
  const { h, phone, peer } = await onlinePhone();
  phone.edit(snapshot.chat, 'unsent');
  const polling = phone.poll(), read = peer.read(), send = phone.act('send', snapshot.chat);
  const gate = Promise.withResolvers(), remove = h.storage.deleteItemAsync;
  let deletes = 0;
  h.storage.deleteItemAsync = async key => { deletes++; await gate.promise; await remove(key); };
  const receive = peer.onmessage, data = peer.frame({ type: 'unlinked', id: hex(16) });
  receive({ data });
  receive({ data });
  peer.reply(read.id);
  try {
    await tick();
    assert.deepEqual(phone.read(), { status: 'unlinking' });
    assert.ok(peer.closed && !peer.sent.length && h.stored && deletes === 1);
    phone.pause();
    const resuming = phone.resume();
    phone.pause();
    gate.resolve();
    await Promise.all([resuming, polling, send]);
    assert.deepEqual(phone.read(), { status: 'paused' });
    await phone.resume();
    assert.equal(phone.read().status, 'welcome');
    assert.match(phone.read().notice, /unlinked/i);
    assert.ok(!h.stored && !h.link.saved && h.sockets.length === 1);
  } finally { gate.resolve(); phone.pause(); }
});

test('neither a desktop error nor a relay close unlinks; a fresh app resumes state only after desktop restart', async () => {
  const { h, phone, peer } = await onlinePhone();
  const stored = h.stored;
  phone.edit(snapshot.chat, 'do not replay');
  const first = phone.act('send', snapshot.chat);
  peer.receive(peer.frame({ type: 'reply', id: peer.read().id, error: 'unlinked' }));
  assert.equal(await first, false);
  assert.equal(phone.read().status, 'online');
  const second = phone.act('send', snapshot.chat);
  assert.equal(peer.read().name, 'send');
  peer.onclose({ reason: 'unlinked' });
  assert.equal(await second, false);
  assert.equal(phone.read().status, 'offline');
  assert.ok(h.stored === stored && h.link.saved);
  phone.pause();
  h.advance(86400);
  const restarted = createSession(h.restart()), resume = restarted.resume();
  await tick();
  const next = h.sockets[1], state = next.read();
  assert.ok(next.url === h.invite.url && !next.sent.length);
  assert.equal(state.name, 'state');
  next.reply(state.id);
  await resume;
  assert.equal(restarted.read().status, 'online');
  assert.equal(restarted.read().draft, '');
  assert.ok(!next.sent.length && h.stored === stored);
  restarted.pause();
});

test('a held socket callback cannot revoke a resumed link, nor can an old link delete a replacement', async () => {
  const { h, phone, peer } = await onlinePhone();
  const poll = phone.poll(), held = peer.onmessage, data = peer.frame({ type: 'unlinked', id: hex(16) });
  phone.pause();
  await poll;
  const resume = phone.resume();
  await tick();
  const next = h.sockets[1];
  held({ data });
  next.reply(next.read().id);
  await resume;
  assert.ok(h.link.connected && h.stored && phone.read().status === 'online');
  // Like the browser adapter, a read pins the revision for a conditional delete.
  let observed = h.stored;
  const remove = h.storage.deleteItemAsync;
  h.storage.getItemAsync = async () => { observed = h.stored; return observed; };
  h.storage.deleteItemAsync = async key => {
    if (observed !== h.stored) throw Error('private stale revision diagnostic');
    await remove(key);
  };
  const replacement = JSON.stringify({ url: h.invite.url, key: hex(32) });
  await h.storage.setItemAsync(null, replacement);
  next.receive(data);
  await tick();
  assert.ok(h.stored === replacement && !h.link.connected && !phone.read().data);
  assert.equal(phone.read().status, 'offline');
  assert.match(phone.read().notice, /storage/i);
  assert.doesNotMatch(phone.read().notice, /private/);
  phone.pause();
});

test('desktop unlink during phone revocation has one deletion and no conflicting warning', async () => {
  const { h, phone, peer } = await onlinePhone();
  const remove = h.storage.deleteItemAsync;
  let deletes = 0;
  h.storage.deleteItemAsync = async key => { deletes++; await remove(key); };
  const removing = phone.unlink();
  assert.equal(peer.read().name, 'unlink');
  peer.receive(peer.frame({ type: 'unlinked', id: hex(16) }));
  await removing;
  assert.ok(!h.stored && deletes === 1 && !peer.sent.length);
  assert.equal(phone.read().status, 'welcome');
  assert.match(phone.read().notice, /unlinked/i);
  assert.doesNotMatch(phone.read().notice, /Also unlink/);
});

for (const outcome of ['snapshot', 'desktop error', 'disconnect']) {
  test(`unlink during a poll waits for ${outcome} and revokes remotely if still connected`, async () => {
    const { h, phone, peer } = await onlinePhone();
    const polling = phone.poll();
    const read = peer.read();
    assert.equal(read.name, 'state');
    const removing = phone.unlink();
    await phone.poll();
    await tick();
    assert.equal(phone.read().status, 'unlinking');
    assert.ok(!peer.closed && h.stored && !peer.sent.length);
    if (outcome === 'disconnect') peer.onclose();
    else if (outcome === 'desktop error') peer.receive(peer.frame({ type: 'reply', id: read.id, error: 'Unavailable' }));
    else peer.reply(read.id);
    await polling;
    if (outcome !== 'disconnect') {
      assert.equal(phone.read().status, 'unlinking');
      const revoke = peer.read();
      assert.equal(revoke.name, 'unlink');
      assert.deepEqual(revoke.args, {});
      peer.reply(read.id); // A late snapshot must not acknowledge unlink.
      await phone.poll();
      assert.ok(h.stored && !peer.sent.length && !peer.closed);
      peer.reply(revoke.id, true);
    }
    await removing;
    assert.equal(phone.read().status, 'welcome');
    assert.equal(phone.read().notice.includes('Also unlink'), outcome === 'disconnect');
    assert.ok(peer.closed && !h.stored && !h.link.saved);
  });
}

for (const timing of ['before', 'after']) {
  test(`background during a pending poll preserves the unlink warning on resume ${timing} local deletion`, async () => {
    const { h, phone, peer } = await onlinePhone();
    const polling = phone.poll();
    const read = peer.read();
    assert.equal(read.name, 'state');
    const removing = phone.unlink();
    assert.ok(h.stored && !peer.sent.length);
    phone.pause();
    if (timing === 'after') {
      await removing;
      assert.deepEqual(phone.read(), { status: 'paused' });
    }
    await Promise.all([phone.resume(), removing, polling]);
    assert.ok(peer.closed && !peer.sent.length && !h.stored && !h.link.saved);
    assert.equal(h.sockets.length, 1);
    assert.equal(phone.read().status, 'welcome');
    assert.match(phone.read().notice, /Also unlink in Suite/);

    phone.review(h.qr);
    const pairing = phone.confirm();
    await tick();
    const next = h.sockets[1];
    next.receive(next.frame({ type: 'linked', id: next.read(true).id, key: h.key }));
    await tick();
    const fresh = next.read();
    assert.equal(fresh.name, 'state');
    next.reply(fresh.id, { ...snapshot, project: 'New workspace' });
    await pairing;
    peer.reply(read.id);
    assert.equal(phone.read().data.project, 'New workspace');
    assert.equal(phone.read().notice, '');
    assert.ok(h.link.saved && h.stored && !next.sent.length);
    phone.pause();
  });
}

test('background and immediate resume during unlink cannot reload the revoked session', async () => {
  const { h, phone, peer } = await onlinePhone();
  const removing = phone.unlink();
  assert.equal(peer.read().name, 'unlink');
  phone.pause();
  const resuming = phone.resume();
  await tick();
  assert.equal(h.sockets.length, 1);
  await Promise.all([removing, resuming]);
  assert.ok(!h.stored && !h.link.saved);
  assert.equal(phone.read().status, 'welcome');
  assert.match(phone.read().notice, /Also unlink in Suite/);
});

test('background after the unlink acknowledgement does not warn about remote removal', async () => {
  const { h, phone, peer } = await onlinePhone();
  const removing = phone.unlink();
  peer.reply(peer.read().id, true);
  phone.pause();
  await Promise.all([phone.resume(), removing]);
  assert.ok(!h.stored && !h.link.saved);
  assert.deepEqual(phone.read(), { status: 'welcome', notice: '' });
});

test('offline unlink erases local session; close invalidates an outstanding store read', async () => {
  const h = harness();
  await h.resume();
  h.link.close();
  let resolve;
  h.storage.getItemAsync = () => new Promise(done => { resolve = done; });
  const pending = h.link.resume();
  await tick();
  const previous = h.stored;
  h.link.close();
  resolve(previous);
  await assert.rejects(pending);
  assert.equal(h.sockets.length, 1);
  assert.equal(await h.link.unlink(), false);
  assert.equal(h.stored, null);
});
