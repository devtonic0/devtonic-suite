import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { compileFunction } from 'node:vm';
import { buildSync } from 'esbuild';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

const directory = fileURLToPath(new URL('../', import.meta.url));
const bundle = buildSync({ stdin: { resolveDir: directory, contents: `export { StudioContext } from './bridge.js';
  export { default as Tasks } from './Tasks.jsx'; export { default as Workers } from './Workers.jsx';` },
  platform: 'node', bundle: true, write: false, packages: 'external', loader: { '.css': 'empty' } });
const require = createRequire(import.meta.url);
const mod = {};
const buttons = new Map();
const react = { ...require('react'), createElement(type, ...args) {
  const element = createElement(type, ...args);
  if (type === 'button') buttons.set(element.props['data-action'] || element.props.children?.at?.(-1), element.props);
  return element;
} };
compileFunction(bundle.outputFiles[0].text, ['module', 'require'])(mod, id => id === 'react' ? react : require(id));
const { StudioContext, Tasks, Workers } = mod.exports;

const task = (content, status = 'in_progress', id = 'a') => ({ id, content, status });
const first = { rows: [task('Earlier work', 'completed')], done: 1, total: 1, live: false };
const second = { rows: [task('Check A', 'completed'), { ...task('Check B & verify', 'in_progress', 'b'), parent: 'a' },
  task('Skip optional', 'cancelled', 'c')], done: 1, total: 3, live: true };
const run = { id: 'a'.repeat(32), provider: 'custom', model: 'demo', revision: 2, started: 1, ended: 0,
  status: 'running', labels: ['One', 'Two', 'Three'], results: ['First report'], tasks: [first, second, null], files: [] };
const chat = { id: 4, version: 2, chats: [{ id: 4, name: 'Work' }], turn: 3, busy: true, canStop: true,
  pending: ['Not a checklist'], status: 'Working', elapsed: 5, projectTools: true, plan: [task('Chat only')] };

function render(Component, runs, changes = {}, context = {}) {
  buttons.clear();
  const value = { state: { project: 'Fixture', review: {}, chat: { ...chat, ...changes }, workers: { runs } }, ...context };
  return renderToStaticMarkup(createElement(StudioContext.Provider, { value }, createElement(Component)));
}

const checklist = (html, stage) => html.match(new RegExp(`<details[^>]*class="worker-checklist"[^>]*data-stage="${stage}"[^>]*>[\\s\\S]*?</details>`))?.[0] || '';

test('Workers shows live, nested tasks and retained counts without moving or replacing chain controls', () => {
  const html = render(Workers, [run]);
  const current = checklist(html, 2);
  assert.ok(current, 'missing stage 2 checklist');
  assert.match(current, /open=""/);
  assert.match(current, /1 of 3 tasks complete/);
  assert.match(current, /data-live="true" data-subtask="true"[^>]*>.*Check B &amp; verify/);
  assert.match(current, /Cancelled/);
  assert.match(checklist(html, 1), /1 of 1 tasks? complete.*Earlier work/);
  assert.equal(checklist(html, 3), '');
  for (const control of ['pause-chain', 'stop-chain']) {
    const pos = html.indexOf(`data-action="${control}"`);
    assert.ok(pos > 0 && pos < html.indexOf(current), control);
  }
  assert.doesNotMatch(html, /Chat only|Not a checklist/);
});

test('gate, stopping, failed, interrupted, stopped and completed stages never imply a live worker', () => {
  for (const status of ['gate', 'stopping', 'failed', 'interrupted', 'stopped', 'done']) {
    const ended = ['gate', 'stopping'].includes(status) ? 0 : 2;
    const results = status === 'done' ? ['First report', 'Second report', 'Third report'] : run.results;
    const fixture = { ...run, status, ended, results };
    for (const panel of [Workers, Tasks]) {
      const html = render(panel, [fixture], { plan: [], busy: false });
      const retained = checklist(html, 2);
      assert.match(retained, /Check B &amp; verify.*Unfinished/, `${status} retained`);
      assert.doesNotMatch(retained, /data-live="true"/);
      if (panel === Workers && status === 'gate') assert.match(html, /data-action="recheck-chain"/);
    }
  }
  const checkingGate = { ...run, tasks: [first, { ...second, live: false }, null] };
  assert.doesNotMatch(render(Workers, [checkingGate]), /data-live="true"/);
});

test('Tasks keeps chat actions and notes scoped to chat; the worker opens its own report', () => {
  const calls = [];
  const older = { ...run, id: 'b'.repeat(32), status: 'failed', ended: 2,
    tasks: [{ ...first, rows: [task('Other run', 'completed')] }, null, null] };
  const html = render(Tasks, [run, older], {}, { workerId: older.id, openWorker: id => calls.push(id),
    setNote: value => calls.push(value), open: panel => calls.push(panel), act: (...args) => calls.push(args) });
  const group = html.match(/<section[^>]+aria-label="Worker tasks"[\s\S]*?<\/section>/)?.[0];
  assert.ok(group, 'separate worker group');
  assert.match(html, /aria-label="Agent checklist".*Chat only/);
  assert.match(group, /Earlier work/);
  assert.match(checklist(group, 2), /Check B &amp; verify/);
  assert.doesNotMatch(group, /Chat only|Add unfinished|Other run|Not a checklist|Stop chain/);
  assert.doesNotMatch(html.replace(group, ''), /Check B|Earlier work/);
  buttons.get('worker-task-report').onClick();
  buttons.get(' Add unfinished tasks to Notes').onClick();
  assert.deepEqual(calls, [run.id, '- [ ] Chat only', 'notes']);
  const idle = render(Tasks, [run], { plan: [], busy: false });
  assert.match(checklist(idle, 2), /data-live="true"/);
  assert.doesNotMatch(idle, /Add unfinished tasks to Notes/);
});

test('older reports, missing lists, capped counts and selected run boundaries', () => {
  const legacy = { ...run, id: 'b'.repeat(32), tasks: undefined, status: 'failed', ended: 2 };
  const html = render(Workers, [run, legacy], {}, { workerId: legacy.id });
  assert.match(html, /First report/);
  assert.doesNotMatch(html, /worker-checklist|Earlier work|Check B/);
  assert.doesNotMatch(render(Tasks, []), /worker-checklist/);
  const capped = { ...run, tasks: [first, { ...second, done: 14, total: 18 }, null] };
  for (const panel of [Tasks, Workers]) {
    const partial = checklist(render(panel, [capped]), 2);
    assert.match(partial, /14 of 18 tasks complete/);
    assert.match(partial, /Showing 3 of 18/);
  }
});

test('the failure reason stays above a long checklist, and a stale report is not the active one', () => {
  const failed = { ...run, status: 'failed', ended: 2, detail: 'Verification failed' };
  const html = render(Workers, [failed]);
  assert.ok(html.indexOf('Verification failed') > 0 && html.indexOf('Verification failed') < html.indexOf('Check B'));
  const missing = render(Workers, [run], {}, { workerId: 'c'.repeat(32) });
  assert.match(missing, /Report no longer available/);
  assert.doesNotMatch(missing, /worker-checklist|Earlier work|Check B/);
});
