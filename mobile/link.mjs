// Devtonic Suite v1. No React Native imports: the same client runs in the interop tests.
import { gcm } from '@noble/ciphers/aes.js';
import { bytesToHex, concatBytes, hexToBytes, utf8ToBytes } from '@noble/ciphers/utils.js';
import { validMessage, validSteps } from './session.mjs';

const STORE = 'devtonic.suite.link.v1';
// Reserved v1 error from the pre-reservation check. Every other queue error is ambiguous.
const noQueue = 'Queue not started. This project has no scripts/chain/queue.mjs. Use custom stages or recover in desktop Chat.';
const MAX_FRAME = 524288;
const string = value => typeof value === 'string';
const integer = Number.isSafeInteger;
const keyHex = value => string(value) && /^[0-9a-f]{64}$/.test(value);
const rows = (list, check) => Array.isArray(list) && list.every(check);
const exact = (obj, names) => obj && typeof obj === 'object' && !Array.isArray(obj) &&
  Object.keys(obj).length === names.length && names.every(name => Object.hasOwn(obj, name));
const failure = (code, message) => Object.assign(new Error(message), { code });
const invalid = () => failure('invitation', 'Not a valid Suite QR code. Scan a new invitation from your computer.');
const offline = () => failure('offline', 'No response from Suite. Check your network and keep the linked window open.');
const expired = () => failure('expired', 'Invitation expired. Create a fresh QR code in Suite.');
const storageError = () => failure('storage', 'Cannot access secure storage. Unlock this phone and try again.');

const runId = id => string(id) && /^[0-9a-f]{32}$/.test(id);
const count = n => integer(n) && n >= 0;
const progress = r => count(r?.done) && count(r.count) && r.done <= r.count;
const task = r => string(r?.text) && string(r.status);
const worker = r => progress(r) && r.count > 0 && r.count <= 32 && runId(r.id) && count(r.revision) &&
  ['starting', 'running', 'pausing', 'paused', 'gate', 'stopping', 'stopped', 'interrupted', 'failed', 'done'].includes(r.status) &&
  string(r.phase) && [r.canStop, r.canPause, r.canResume].every(value => typeof value === 'boolean');

// v1 snapshots can predate worker titles entirely. A title is display-only,
// valid only on the same snapshot that declares desktop consent.
const workerTitle = value => string(value) && value.length <= 128 && value.trim().length > 0 &&
  !/[^\p{L}\p{M}\p{N}\p{P}\p{S} ]/u.test(value) && [...value].length <= 64;

function workerProgress(row, shared) {
  if (!worker(row)) return false;
  if (row.queueUnselected !== undefined) {
    // A v1 placeholder cannot hide progress or carry a stage's disclosure.
    return row.queueUnselected === true && row.count === 1 && row.done === 0 &&
      !row.canPause && !row.canResume && row.title === undefined && row.stageTitle === undefined &&
      row.checklist === undefined && ['starting', 'running', 'stopping', 'stopped', 'interrupted', 'failed'].includes(row.status);
  }
  for (const key of ['title', 'stageTitle']) {
    if (row[key] !== undefined && (!shared || !workerTitle(row[key]))) return false;
  }
  const list = row.checklist;
  if (list === undefined) return true;
  const hasCurrent = list?.current !== undefined;
  return exact(list, hasCurrent ? ['done', 'total', 'live', 'current'] : ['done', 'total', 'live']) &&
    count(list.done) && count(list.total) && list.total > 0 && list.done <= list.total &&
    typeof list.live === 'boolean' && (!list.live || ['running', 'pausing'].includes(row.status)) &&
    (!hasCurrent || (shared && list.live && list.done < list.total && workerTitle(list.current)));
}

function validWindows({ window, windows, draftScope }) {
  if (window === undefined && windows === undefined) return draftScope === undefined || runId(draftScope);
  if (draftScope !== undefined) return false;
  return runId(window) && Array.isArray(windows) && windows.length > 0 && windows.length <= 32 &&
    windows.every(row => exact(row, ['id', 'project', 'slot']) && runId(row.id) &&
      string(row.project) && integer(row.slot) && row.slot > 0) &&
    new Set(windows.map(row => row.id)).size === windows.length && windows.some(row => row.id === window);
}

function isSnapshot(data) {
  const c = data?.chat, m = data?.mission;
  return string(data?.project) && integer(data.slot) && integer(c?.id) && integer(c.version) &&
    [c.model, c.provider, c.status].every(string) && integer(c.queue) && c.queue >= 0 &&
    [c.busy, c.canSend, c.canStop].every(value => typeof value === 'boolean') &&
    rows(c.chats, r => integer(r?.id) && string(r.name)) &&
    rows(c.messages, r => ['hermes', 'user', 'system'].includes(r?.who) && string(r.text)) &&
    rows(c.plan, task) && (c.sendReason === undefined || string(c.sendReason)) &&
    validWindows(data) && (data.work === undefined ||
      (exact(data.work, ['canPrompt', 'canStart', 'promptReason', 'startReason']) &&
       typeof data.work.canPrompt === 'boolean' && typeof data.work.canStart === 'boolean' &&
       string(data.work.promptReason) && string(data.work.startReason))) &&
    (data.workerTitles === undefined || (typeof data.workerTitles === 'boolean' && data.workers !== undefined)) &&
    (data.workers == null || (Array.isArray(data.workers) && data.workers.length <= 12 &&
      data.workers.every(row => workerProgress(row, data.workerTitles === true)))) &&
    (data.tasks == null || (progress(data.tasks) && rows(data.tasks.items, task) &&
      data.tasks.items.length <= Math.min(100, data.tasks.count))) &&
    (m === null || (integer(m?.count) && integer(m.done) && m.done >= 0 && m.count >= m.done &&
      rows(m.upNext, string) && rows(m.phases, r => string(r?.title) && string(r.status))));
}

function validRequest(name, args) {
  if (name === 'unlink') return exact(args, []);
  const route = args?.window === undefined ? [] : ['window'];
  if (route.length && !runId(args.window)) return false;
  if (name === 'state') return exact(args, route);
  if (!integer(args?.id) || args.id < 0 || !integer(args.version) || args.version < 0) return false;
  const fields = ['id', 'version', ...route];
  if (name === 'workerStart') return exact(args, [...fields, 'steps']) && validSteps(args.steps);
  if (name === 'workerQueue') return exact(args, fields);
  if (name === 'workerStop') return exact(args, [...fields, 'run']) && runId(args.run);
  if (name === 'workerPause' || name === 'workerResume') {
    return exact(args, [...fields, 'run', 'revision']) && runId(args.run) && count(args.revision);
  }
  if (name === 'new' || name === 'stop') return exact(args, fields);
  if (name === 'select') return exact(args, [...fields, 'target']) && integer(args.target) && args.target >= 0;
  return (name === 'send' || name === 'work') && exact(args, [...fields, 'text']) && validMessage(args.text);
}

function endpoint(url, allowLoopback) {
  // Check the original representation before URL parsing can normalize paths, credentials or whitespace.
  const match = string(url) && url.length <= 512 && /^(wss|ws):\/\/([a-zA-Z0-9.-]+|\[[a-fA-F0-9:.]+\])(:[1-9]\d{0,4})?\/v1\/([a-f0-9]{32})$/.exec(url);
  if (!match) throw invalid();
  const [, protocol, hostname, port = '', room] = match;
  if (protocol !== 'wss' && !(allowLoopback === true && hostname === '127.0.0.1' && port)) throw invalid();
  const literal = hostname.startsWith('[');
  if (!literal && (hostname.length > 253 || !hostname.split('.').every(label =>
    /^[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?$/.test(label)))) throw invalid();
  let parsed;
  try { parsed = new URL(url); } catch { throw invalid(); }
  if ((!literal && parsed.hostname.toLowerCase() !== hostname.toLowerCase()) || Number(port.slice(1)) > 65535) throw invalid();
  // Android builds Origin from the supplied URL, including any explicit default port.
  return { url, href: parsed.href, room, host: hostname + port };
}

function seal(key, room, value, nonce) {
  const aad = utf8ToBytes(`devtonic:1:${room}:phone`);
  const bytes = utf8ToBytes(JSON.stringify(value));
  if ((bytes.length + 28) * 2 > MAX_FRAME) throw new Error();
  return bytesToHex(concatBytes(nonce, gcm(key, nonce, aad).encrypt(bytes)));
}

function open(key, room, frame) {
  if (!string(frame) || frame.length < 56 || frame.length > MAX_FRAME || frame.length % 2 || !/^[0-9a-f]+$/.test(frame)) return;
  const bytes = hexToBytes(frame);
  const aad = utf8ToBytes(`devtonic:1:${room}:desktop`);
  const plain = gcm(key, bytes.subarray(0, 12), aad).decrypt(bytes.subarray(12));
  return JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(plain));
}

function dispose(peer) {
  peer.onmessage = peer.onclose = peer.onerror = null;
  function stop() {
    try { peer.close(); } catch { /* already gone */ }
  }
  // RN Android registers the native socket only on open. An earlier close can be a no-op.
  if (peer.onopen) peer.onopen = () => { peer.onopen = null; stop(); };
  stop();
}

export function createLink({ WebSocket, randomBytes, storage, allowLoopback = false,
  now = () => Math.floor(Date.now() / 1000) }) {
  let socket, relay, sessionKey, pending, generation = 0, saved = false;
  let removing, notifyUnlinked, notifyChanged, revision;
  // Order store operations even when foregrounding races with an in-flight save or unlink.
  let writes = Promise.resolve();
  function store(operation) {
    const result = writes.then(operation);
    writes = result.catch(() => {});
    return result.catch(() => { throw storageError(); });
  }

  function invitation(raw) {
    if (!string(raw) || raw.length > 1024) throw invalid();
    let value;
    try { value = JSON.parse(raw); } catch { throw invalid(); }
    if (!exact(value, ['v', 'url', 'secret', 'expires']) || value.v !== 1 || !keyHex(value.secret) ||
        !integer(value.expires) || value.expires > now() + 180) throw invalid();
    if (value.expires <= now()) throw expired();
    return { ...endpoint(value.url, allowLoopback), secret: value.secret, expires: value.expires };
  }

  function inspect(raw) {
    const { host, expires } = invitation(raw);
    return { host, expires };
  }

  function close(reason = offline()) {
    generation++;
    const old = socket;
    socket = relay = undefined;
    sessionKey?.fill(0);
    sessionKey = undefined;
    pending?.reject(reason);
    if (old) dispose(old);
  }

  function current(token) {
    if (token !== generation) throw offline();
  }

  function connected() {
    return Boolean(socket && sessionKey && saved);
  }

  function changed() {
    close();
    saved = false;
    revision = undefined;
    notifyChanged?.();
  }

  // BroadcastChannel is best effort. Check ownership inside the browser's
  // storage transaction on every request, even if the wake-up never arrives.
  async function guard(operation, frame) {
    const token = generation;
    try {
      const valid = await storage.ifCurrent(revision, () => {
        if (operation && token === generation && pending === operation) socket.send(frame);
      });
      if (!valid && token === generation) changed();
    } catch {
      if (token === generation) close(storageError());
    }
  }
  storage.watch?.(() => { if (saved && !removing) void guard(); });

  function wait(ms, onTimeout, start) {
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => close(onTimeout()), ms);
      function settle(done, value) {
        clearTimeout(timer);
        if (socket) socket.onopen = null;
        pending = undefined;
        done(value);
      }
      pending = { resolve: value => settle(resolve, value), reject: error => settle(reject, error) };
      try { start(pending); } catch { close(); }
    });
  }

  async function connect(url, ms = 10000) {
    relay = endpoint(url, allowLoopback);
    const token = generation;
    await wait(Math.min(10000, ms), offline, operation => {
      const peer = socket = new WebSocket(relay.href);
      peer.onerror = peer.onclose = () => { if (socket === peer) close(); };
      // Desktop revocation is unsolicited, including between state polls.
      peer.onmessage = event => {
        if (socket !== peer || token !== generation) return;
        const key = sessionKey ?? pending?.pairingKey;
        if (!key) return;
        let reply;
        try { reply = open(key, relay.room, event.data); } catch { return; }
        if (!integer(reply?.at) || Math.abs(now() - reply.at) > 60) return;
        if (reply.type !== 'unlinked') return pending?.receive?.(reply);
        if (!sessionKey || !exact(reply, ['type', 'at', 'id']) ||
            !string(reply.id) || !/^[a-f0-9]{32}$/.test(reply.id)) return;
        close();
        const deletion = removing ?? forget(true);
        notifyUnlinked?.(deletion);
      };
      peer.onopen = () => {
        if (socket !== peer || pending !== operation) return;
        if (peer.url && new URL(peer.url).href !== relay.href) return close();
        operation.resolve();
      };
    });
  }

  function exchange(key, payload, ttl, isPair = false) {
    return wait(ttl, isPair ? expired : offline, operation => {
      const id = bytesToHex(randomBytes(16));
      const frame = seal(key, relay.room, { ...payload, at: now(), id }, randomBytes(12));
      if (isPair) operation.pairingKey = key;
      operation.receive = reply => {
        if (reply.id !== id) return;
        if (isPair) {
          if (reply.type === 'linked' && keyHex(reply.key)) operation.resolve(reply.key);
          return;
        }
        if (reply.type !== 'reply') return;
        // Only a pre-dispatch rejection rules out a launch. A generic error
        // can also mean the desktop couldn't return the post-launch snapshot.
        if (payload.name === 'workerStart' && exact(reply, ['type', 'at', 'id', 'error', 'rejected']) &&
            reply.rejected === true && string(reply.error)) {
          operation.reject(failure('invalid', reply.error.slice(0, 300) || 'Check the worker stages.'));
        } else if (exact(reply, ['type', 'at', 'id', 'error']) && string(reply.error)) {
          const refused = payload.name === 'workerQueue' && reply.error === noQueue;
          operation.reject(failure(refused ? 'invalid' : 'desktop', reply.error.slice(0, 300) || 'Suite declined the request.'));
        } else if (exact(reply, ['type', 'at', 'id', 'data']) &&
            (payload.name === 'unlink' ? reply.data === true : isSnapshot(reply.data))) {
          operation.resolve(reply.data);
        }
      };
      if (!isPair && storage.ifCurrent) void guard(operation, frame);
      else socket.send(frame);
    });
  }

  async function request(name, args = {}) {
    if (!validRequest(name, args)) throw failure('invalid', 'Invalid chat action. Refresh and try again.');
    if (name === 'unlink') return unlink();
    if (!connected()) throw offline();
    if (pending) throw failure('busy', 'Wait for the current request to finish.');
    const reply = exchange(sessionKey, { type: 'request', name, args }, 12000);
    if (name === 'state' && pending) pending.read = reply;
    return reply;
  }

  async function pair(raw, onCode, onApproved) {
    const info = invitation(raw);
    raw = undefined;
    close();
    const token = generation;
    const pairingKey = hexToBytes(info.secret);
    info.secret = undefined;
    try {
      await connect(info.url, (info.expires - now()) * 1000);
      current(token);
      if (info.expires <= now()) throw expired();
      // Rejection sampling keeps leading zeros and all six-digit codes equally likely.
      let code = '';
      while (code.length < 6) {
        for (const b of randomBytes(8)) if (b < 250 && code.length < 6) code += b % 10;
      }
      onCode(code);
      current(token);
      const key = await exchange(pairingKey, { type: 'pair', code }, (info.expires - now()) * 1000, true);
      pairingKey.fill(0);
      current(token);
      if (info.expires <= now()) throw expired();
      // End the cancellable phase before queuing a durable session write.
      onApproved?.();
      current(token);
      // Accept revocation during the save, but don't send requests until it commits.
      sessionKey = hexToBytes(key);
      await store(async () => {
        if (storage.revision !== undefined) throw storageError();
        await storage.setItemAsync(STORE, JSON.stringify({ url: info.url, key }));
        revision = storage.revision;
      });
      saved = true;
      current(token);
    } catch (error) {
      if (token === generation) close();
      if (error?.code === 'storage' || error?.code === 'expired') throw error;
      throw failure('pair', 'Link not confirmed. Check the relay and scan a new QR code.');
    } finally { pairingKey.fill(0); }
    return request('state');
  }

  async function resume() {
    close();
    const token = generation;
    let stored;
    try {
      stored = await store(() => storage.getItemAsync(STORE));
    } finally {
      // A cancelled read must not retarget an unlink that was already
      // confirmed. An unreadable record can still be explicitly removed.
      current(token);
      if ((saved || revision !== undefined) && revision !== storage.revision) {
        changed();
        throw offline();
      }
      revision = storage.revision;
    }
    saved = stored != null;
    if (!saved) return null;
    let data;
    try {
      data = JSON.parse(stored);
      if (!exact(data, ['url', 'key']) || !keyHex(data.key)) throw invalid();
      endpoint(data.url, allowLoopback);
    } catch { throw failure('storage', 'Invalid saved link. Unlink this phone and pair again.'); }
    await connect(data.url);
    current(token);
    sessionKey = hexToBytes(data.key);
    return request('state');
  }

  async function revoke() {
    const token = generation;
    if (pending?.read) {
      try { await pending.read; } catch { /* A declined read may leave the socket usable. */ }
      if (token !== generation) return false;
    }
    let acknowledged = false;
    if (connected() && !pending) {
      try { acknowledged = await exchange(sessionKey, { type: 'request', name: 'unlink', args: {} }, 2500); }
      catch { /* Local revocation must also work without a response. */ }
    }
    if (token === generation) close();
    return acknowledged;
  }

  function forget(result) {
    // Reserve deletion now, ahead of any foreground read or replacement pairing's save.
    removing = store(async () => {
      const acknowledged = await result;
      // Do not re-read: the browser deletes only the revision this session loaded.
      if (storage.deleteRevisionAsync) await storage.deleteRevisionAsync(revision);
      else await storage.deleteItemAsync(STORE);
      revision = undefined;
      saved = false;
      return acknowledged;
    });
    const finished = () => { removing = undefined; };
    removing.then(finished, finished);
    return removing;
  }

  function unlink() {
    return removing ?? forget(revoke());
  }

  return { inspect, pair, resume, request, close, unlink,
    onUnlinked(fn) { notifyUnlinked = fn; },
    onChanged(fn) { notifyChanged = fn; },
    get saved() { return saved; }, get host() { return relay?.host ?? ''; },
    get connected() { return connected(); } };
}
