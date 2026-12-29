import test from 'node:test';
import assert from 'node:assert/strict';
import { createCatalog, modelOptions, routeArgs, routeLocked, validEndpoint, validModel, validProfile } from '../model-options.mjs';

const api = { id: 'example', label: 'Example', kind: 'key', models: ['alpha', 'alpha', 'beta'] };
const local = { id: 'custom', label: 'Local', kind: 'local', models: [] };
const codex = { id: 'openai-codex', label: 'Subscription', kind: 'codex', models: ['demo'] };
const setup = { provider: 'example', model: 'saved', keys: ['example'], codex: false, endpoint: '' };
const chat = { id: 7, version: 19, provider: 'example', model: 'current', pending: [] };

test('only one offline catalog load across consumers; failure is retryable, unsupported entries are excluded', async () => {
  const catalog = createCatalog();
  const calls = [];
  const call = async (...args) => {
    calls.push(args);
    if (calls.length === 1) throw Error('Unavailable');
    return [api, local, codex, { ...api, kind: 'unknown' }, { ...local, id: 'remote' }, { ...codex, id: 'other' }];
  };
  const updates = [];
  const unsubscribe = catalog.subscribe(() => updates.push(catalog.getSnapshot()));
  await Promise.all([catalog.load(call), catalog.load(call)]);
  assert.equal(catalog.getSnapshot().error, 'Unavailable');
  await Promise.all([catalog.load(call), catalog.load(call)]);
  await catalog.load(call);
  assert.deepEqual(calls, [['setup.catalog'], ['setup.catalog']]);
  assert.deepEqual(updates.at(-1).entries, [api, local, codex]);
  unsubscribe();
});

test('refresh is shared and cached, honours route boundaries and keeps the last result on failure', async () => {
  const catalog = createCatalog();
  const calls = [];
  const call = async (name, args) => {
    if (name === 'setup.catalog') return [api, local, codex];
    assert.equal(name, 'setup.refresh');
    calls.push(args);
    if (calls.length === 3) throw Error('Offline');
    return { example: ['new', 'alpha'], custom: ['remote'], 'openai-codex': ['account', 'demo'] };
  };
  await catalog.load(call);
  await Promise.all([catalog.refresh(call, 'public'), catalog.refresh(call, 'public')]);
  await catalog.refresh(call, 'public');
  const rows = () => catalog.getSnapshot().entries.map(item => item.models);
  assert.deepEqual(rows(), [['new', 'alpha', 'beta'], [], ['demo']]);
  await catalog.refresh(call, 'codex');
  assert.deepEqual(rows()[2], ['account', 'demo']);
  await catalog.refresh(call, 'public', true);
  assert.deepEqual(calls, [{ source: 'public' }, { source: 'codex' }, { source: 'public' }]);
  assert.deepEqual(rows()[0], ['new', 'alpha', 'beta']);
  assert.equal(catalog.getSnapshot().public.error, 'Offline');
});

test('reconnecting Codex drops previous discoveries and rejects late results without touching other providers', async () => {
  const catalog = createCatalog();
  await catalog.load(async () => [api, codex]);
  await catalog.refresh(async () => ({ 'openai-codex': ['private-choice'] }), 'codex');
  let finish;
  const slow = catalog.refresh(() => new Promise(resolve => { finish = resolve; }), 'codex', true);
  catalog.resetCodex();
  finish({ 'openai-codex': ['stale'] });
  await slow;
  assert.deepEqual(catalog.getSnapshot().entries, [api, codex]);
});

test('saved and current models stay selectable, scoped to their provider even with no catalog models', () => {
  assert.deepEqual(modelOptions(api, setup, chat), ['saved', 'current', 'alpha', 'beta']);
  assert.deepEqual(modelOptions(local, setup, chat), []);
  assert.deepEqual(modelOptions(local, { ...setup, provider: 'custom' }, chat), ['saved']);
  assert.deepEqual(modelOptions(codex, setup, chat), ['demo']);
  assert.deepEqual(modelOptions(undefined, setup, chat), []);
});

test('custom IDs support organizations, variants and tags but not paths, URLs or credential shapes', () => {
  for (const id of ['org/name.v2:free', 'name:7b-instruct', 'agent+preview', 'm'.repeat(192)]) assert.ok(validModel(id));
  for (const id of ['', ' ', 'a/', 'a/../b', 'a//b', 'a/_b', 'a\n', 'https://example.com', 'sk-test',
    'org/ghp_test', 'x:eyJtest', 'a'.repeat(193), null]) assert.equal(validModel(id), false);
});

test('local endpoint must be literal loopback HTTP with an explicit port and /v1', () => {
  for (const host of ['localhost', '127.0.0.1', '[::1]']) assert.ok(validEndpoint(`http://${host}:11434/v1`));
  for (const url of ['http://localhost/v1', 'http://localhost:0/v1', 'http://localhost:65536/v1',
    'http://localhost:8080/v1?param=x', 'https://localhost:80/v1', 'http://localhost:80',
    'http://127.1:123/v1', 'http://localhost@other:80/v1', 'http://localhost.test:80/v1']) {
    assert.equal(validEndpoint(url), false);
  }
});

test('chat and save payloads are versioned, never transfer endpoints to cloud providers or other chat actions', () => {
  const draft = { provider: api.id, model: 'org/custom' };
  const args = { id: 7, version: 19, ...draft };
  assert.deepEqual(routeArgs(chat, setup, api, draft), args);
  assert.deepEqual(routeArgs(chat, setup, api, draft, true), { ...args, endpoint: '' });
  assert.equal(routeArgs(chat, { ...setup, keys: [] }, api, draft), null);
  assert.equal(routeArgs(chat, setup, undefined, draft), null);
  assert.equal(routeArgs(chat, setup, api, { ...draft, model: 'sk-test' }), null);
  assert.equal(routeArgs(chat, setup, codex, draft), null);
  const account = { provider: codex.id, model: 'demo' };
  assert.equal(routeArgs(chat, setup, codex, account, true), null);
  assert.ok(routeArgs(chat, { ...setup, codex: true }, codex, account, true));
  const endpoint = 'http://127.0.0.1:11434/v1';
  const selected = { provider: local.id, model: 'example:8b', endpoint };
  assert.equal(routeArgs(chat, setup, local, selected), null);
  assert.equal(routeArgs(chat, setup, local, { ...selected, endpoint: '' }, true), null);
  assert.deepEqual(routeArgs(chat, setup, local, selected, true), { id: 7, version: 19, ...selected });
  assert.deepEqual(routeArgs(chat, { ...setup, endpoint }, local, selected),
    { id: 7, version: 19, provider: 'custom', model: 'example:8b' });
});

test('profile names and setup changes respect the host constraints', () => {
  for (const name of ['z', 'client_1-test', 'a'.repeat(32)]) assert.ok(validProfile(name));
  for (const name of ['', '1foo', 'Upper', 'a/b', 'a.b', 'a ', 'a'.repeat(33), 'con', 'lpt0', 'com9']) assert.equal(validProfile(name), false);
  const state = { chat, review: { locked: false } };
  assert.equal(routeLocked(state, { code: false }), false);
  assert.ok(routeLocked(state, { code: true }));
  assert.ok(routeLocked({ ...state, chat: { ...chat, busy: true } }));
  assert.ok(routeLocked({ ...state, chat: { ...chat, pending: ['test'] } }));
  assert.ok(routeLocked({ ...state, review: { locked: true } }));
});
