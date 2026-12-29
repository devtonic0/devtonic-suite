import assert from 'node:assert/strict';
import test from 'node:test';
import { createRequire } from 'node:module';
import { compileFunction } from 'node:vm';
import { fileURLToPath } from 'node:url';
import { buildSync } from 'esbuild';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { preview, portablePreset, taskNote } from '../config-options.mjs';

const directory = fileURLToPath(new URL('../', import.meta.url));
const config = { routes: { demo: { enabled: true, top: 'large', cheap: 'fast' } },
  rules: { top: '\\bplan\\b', cheap: '^thanks$' } };
const chat = { id: 1, turn: 2, model: 'standard', provider: 'demo', busy: true, elapsed: 7,
  actualModel: 'large', tier: 'top', status: 'Waiting for reply…', chats: [{ id: 1, name: 'Work' }],
  pending: ['hidden queue'], messages: [{ who: 'user', text: 'hidden draft' }], requests: [],
  plan: [{ id: 'a', content: 'Choose a route', status: 'completed' },
    { id: 'b', content: 'Check the reply', status: 'in_progress' }] };

test('composer preview mirrors the supplied tier rules without transferring a draft or changing provider', () => {
  assert.deepEqual(preview(config, chat, ' PLAN a test'), { model: 'large', tier: 'top' });
  assert.deepEqual(preview(config, chat, 'thanks'), { model: 'fast', tier: 'cheap' });
  assert.deepEqual(preview(config, chat, 'hello'), { model: 'standard', tier: 'mid' });
  assert.equal(preview(config, { ...chat, provider: 'other' }, 'plan it'), null);
  assert.equal(preview({ ...config, routes: {} }, chat, 'hello'), null);
});

test('portable config is nested and excludes Suite, credentials, prompts and other unselected keys', () => {
  const values = { 'stt.local.model': 'base', 'terminal.backend': 'local', 'suite.env_target': '.env', api_key: 'private' };
  assert.deepEqual(portablePreset(values, { 'stt.local.model': [], 'terminal.backend': [] }),
    { stt: { local: { model: 'base' } }, terminal: { backend: 'local' } });
});

test('only unfinished tasks become checklist notes, never a submitted prompt', () => {
  const note = taskNote([...chat.plan, { id: 'c', content: 'Cancelled', status: 'cancelled' }]);
  assert.equal(note, '- [ ] Check the reply');
  assert.equal(taskNote([]), '');
});

test('Config exposes live and portable choices with the native validation bounds', () => {
  const bundle = buildSync({ stdin: { resolveDir: directory, contents: `export { Setting } from './Config.jsx'` },
    platform: 'node', bundle: true, write: false, packages: 'external', loader: { '.css': 'empty' } });
  const mod = {};
  compileFunction(bundle.outputFiles[0].text, ['module', 'require'])(mod, createRequire(import.meta.url));
  const render = (id, spec, value) => renderToStaticMarkup(createElement(mod.exports.Setting, { id, spec, value }));
  assert.match(render('agent.reasoning_effort', ['', 'low', 'high'], 'high'), /value="high" selected/);
  assert.match(render('display.show_cost', false, true), /role="switch" aria-checked="true"/);
  assert.match(render('compression.threshold', 0.5, 0.5), /max="0.95"/);
  assert.match(render('agent.max_turns', 12, 6), /max="100"/);
  assert.match(render('terminal.backend', ['local', 'docker'], 'local'), /docker/);
});

test('Tasks is scoped to a single public turn and distinguishes stopped, empty and busy', () => {
  const bundle = buildSync({ stdin: { resolveDir: directory, contents: `export { StudioContext } from './bridge.js';
    export { default as Tasks } from './Tasks.jsx'` },
    platform: 'node', bundle: true, write: false, packages: 'external', loader: { '.css': 'empty' } });
  const mod = {};
  compileFunction(bundle.outputFiles[0].text, ['module', 'require'])(mod, createRequire(import.meta.url));
  const { StudioContext, Tasks } = mod.exports;
  const render = changes => renderToStaticMarkup(createElement(StudioContext.Provider,
    { value: { state: { chat: { ...chat, ...changes }, config }, note: '' } }, createElement(Tasks)));
  const active = render({});
  assert.match(active, /Choose a route/);
  assert.match(active, /Check the reply/);
  assert.match(active, /aria-valuenow="1"/);
  assert.match(active, /large/);
  assert.doesNotMatch(active, /hidden queue|hidden draft/);
  assert.match(render({ busy: false, status: 'Stopped' }), /Stopped/);
  assert.match(render({ busy: false, turn: 0, plan: [] }), /No active tasks/);
});
