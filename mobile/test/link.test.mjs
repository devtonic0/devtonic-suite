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
    frame(data, side = 'desktop') {
      const nonce = randomBytes(12);
      const cipher = createCipheriv('aes-256-gcm', Buffer.from(data.type === 'linked' ? secret : key, 'hex'), nonce);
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
  const link = createLink({ randomBytes, WebSocket: Socket, storage, now: () => time, ...options });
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
  return { link, invite, qr, sockets, key, resume, storage, get stored() { return stored; },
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

test('unauthenticated, oversized, stale, wrong direction, unknown and finished replies cannot settle a request', async () => {
  const { link, resume } = harness();
  const s = await resume();
  const p = link.request('state');
  const { id } = s.read();
  const obj = { type: 'reply', id, data: { ...snapshot, project: 'Ignored' } };
  const valid = s.frame(obj);
  for (const frame of [null, 'ff', valid.toUpperCase(), '00'.repeat(262145), valid.slice(0, -1) + (valid.endsWith('0') ? '1' : '0'),
    s.frame(obj, 'phone'), s.frame({ ...obj, id: hex(16) }), s.frame({ ...obj, at: Math.floor(Date.now()/1000) - 61 }),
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
