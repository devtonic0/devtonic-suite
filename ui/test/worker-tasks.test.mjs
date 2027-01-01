import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { compileFunction } from 'node:vm';
import { buildSync } from 'esbuild';
import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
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
  assert.match(html, /<option[^>]*>Running · Two · aaaaaaaa<\/option>/);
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

const failed = { ...run, ended: 2, status: 'failed' };
const destination = { id: 4, version: 2, provider: 'custom', model: 'demo' };
const remaining = ['Two\nExact instructions', 'Three\nVerify the result'];

test('Tasks waits for an actual queue assignment before describing its checklist', () => {
  const queue = { ...run, labels: [], results: [], tasks: undefined, queueUnselected: true };
  for (const ended of [0, 2]) {
    const html = render(Tasks, [{ ...queue, ended, status: ended ? 'failed' : 'running' }]);
    assert.doesNotMatch(html, /No checklist reported|stage 1/i);
    assert.match(html, ended ? /No assignments selected/ : /Reading saved queue/);
  }
  const assigned = render(Tasks, [{ ...run, labels: ['One'], results: [], tasks: undefined }]);
  assert.match(assigned, /No checklist reported for stage 1 yet/);
});

test('a queue reservation has no progress bar, numbered stage or count in the recovery draft', () => {
  const queue = { ...run, labels: [], results: [], tasks: undefined, queueUnselected: true };
  for (const status of ['starting', 'running', 'stopping']) {
    const html = render(Workers, [{ ...queue, status }]).split('</article>')[0];
    assert.match(html, /Current chain.*Reading saved queue/);
    assert.doesNotMatch(html, /Stage \d|\d+\/\d+ completed|<progress|chain-stages|pause-chain/);
    assert.equal(buttons.get('stop-chain').disabled, status === 'stopping');
  }
  let draft;
  const html = render(Workers, [{ ...queue, status: 'failed', ended: 2, detail: 'Selector unavailable' }],
    { ...destination, busy: false, pending: [] }, { setDraft: fn => { draft = fn(''); }, open() {} }).split('</article>')[0];
  assert.match(html, /No assignments selected.*Selector unavailable/);
  assert.doesNotMatch(html, /stage \d|\d+\/\d+ completed|<progress|chain-stages/i);
  buttons.get('recover-in-chat').onClick();
  assert.match(draft, /no assignments selected/i);
  assert.match(draft, /read_worker_status/);
  assert.doesNotMatch(draft, /\d+\/\d+|Selector unavailable/);
  const custom = render(Workers, [{ ...run, labels: ['Read the project queue'], results: [], tasks: undefined }]);
  assert.match(custom, /Stage 1 of 1/);
  assert.match(custom, /0\/1 completed/);
});

test('the current chain stays pinned above history even when an old report has expired', () => {
  const old = { ...failed, id: 'b'.repeat(32), tasks: [], detail: 'Earlier error' };
  const opened = [];
  for (const workerId of [old.id, 'c'.repeat(32)]) {
    const html = render(Workers, [{ ...run, phase: 'Checking…' }, old], {}, { workerId, openWorker: id => opened.push(id) });
    assert.match(html.split('class="chain-scroll"')[0], /Current chain.*aaaaaaaa.*Running.*Stage 2 of 3.*Checking…/);
    assert.match(html, workerId === old.id ? /Earlier error/ : /Report no longer available/);
    assert.doesNotMatch(html, /stop-chain|Check B|recover-in-chat/);
    buttons.get('view-current').onClick();
  }
  assert.deepEqual(opened, [undefined, undefined]);
  for (const [status, label] of [['paused', 'Paused'], ['gate', 'Waiting for gate'], ['stopping', 'Stopping']]) {
    const bar = render(Workers, [{ ...run, status }]).split('class="chain-scroll"')[0];
    assert.ok(bar.includes(label));
    assert.ok(!buttons.has('view-current'));
  }
});

test('idle and unavailable are distinct; a failed start links to earlier progress without replaying it', () => {
  const empty = { ...failed, id: 'b'.repeat(32), results: [], labels: ['Read queue'], tasks: [] };
  const opened = [];
  const html = render(Workers, [empty, failed], {}, { openWorker: id => opened.push(id) });
  assert.match(html, /No active chain in this project/);
  assert.match(html, /Previous progress.*1\/3/);
  buttons.get('previous-progress').onClick();
  assert.deepEqual(opened, [failed.id]);
  const error = render(Workers, [], {}, { state: { project: 'Fixture', review: {}, chat,
    workers: { error: 'Could not check', runs: [run] } } });
  assert.match(error, /Status unavailable/);
  assert.doesNotMatch(error, /No active chain|Current chain|stop-chain/);
});

test('agent recovery drafts a request for verification only, not a dispatch or a replay of report text', () => {
  const chatState = { ...destination, busy: false, pending: [] };
  const opened = [];
  let message = '';
  const context = { setDraft: fn => { message = fn(message); }, open: key => opened.push(key) };
  render(Workers, [failed], chatState, context);
  buttons.get('recover-in-chat').onClick();
  assert.deepEqual(opened, ['chat']);
  for (const part of [failed.id, '1/3', 'read_worker_status', 'HANDOFF.md', 'update_progress', 'start_worker_chain']) {
    assert.ok(message.includes(part), part);
  }
  assert.doesNotMatch(message, /First report|Check B|Earlier work|One|Two|Three/);
  assert.match(message, /approval/i);
  assert.match(message, /missing/i);
  for (const [changes, draft] of [[{}, 'Not empty'], [{ busy: true }, ''], [{ projectTools: false }, '']]) {
    render(Workers, [failed], { ...chatState, ...changes }, { ...context, draft });
    assert.ok(buttons.get('recover-in-chat').disabled);
  }
  render(Workers, [{ ...failed, status: 'stopped' }], chatState, context);
  assert.ok(!buttons.has('recover-in-chat'));
});

test('old reports explain how to enter only outstanding work, never replay labels', () => {
  const html = render(Workers, [failed]).split('</article>')[0];
  assert.match(html, /enter only the remaining.*stage 2/i);
  assert.match(html, /Review saved queue.*first unverified/i);
  assert.doesNotMatch(html, /Review remaining stages/);
});

test('a closed originating chat or a different head offers manual recovery only', () => {
  const state = { project: 'Demo', review: {}, chat: { ...chat, ...destination, busy: false, pending: [] },
    workers: { runs: [failed], recovery: { run: failed.id, chat: 5 } } };
  render(Workers, [], {}, { state });
  assert.ok(!buttons.has('recover-chain'));
  state.workers = { runs: [run, { ...failed, id: 'b'.repeat(32) }], recovery: { run: 'b'.repeat(32), chat: 4 } };
  render(Workers, [], {}, { state, workerId: 'b'.repeat(32) });
  assert.ok(!buttons.has('recover-chain'));
});

// Mount the real panel with controlled native replies and no browser or Agent.
function mount(t) {
  globalThis.window = Object.assign(new EventTarget(), { HTMLIFrameElement: class {} });
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  const root = createRoot(Object.assign(new EventTarget(), { nodeType: 1, tagName: 'DIV', ownerDocument: new EventTarget() }));
  t.after(() => { act(() => root.unmount()); delete globalThis.window; delete globalThis.IS_REACT_ACT_ENVIRONMENT; });
  const controls = new Map(), calls = [];
  const Control = react.forwardRef((props, ref) => {
    const key = props['data-action'] || props['aria-label'];
    react.useLayoutEffect(() => { controls.set(key, props); return () => controls.delete(key); });
    react.useImperativeHandle(ref, () => ({ focus() {} }), []);
    return react.Children.toArray(props.children).filter(react.isValidElement);
  });
  const client = { ...react, createElement: (type, ...args) => createElement(typeof type === 'string' ? Control : type, ...args) };
  const panel = {};
  compileFunction(bundle.outputFiles[0].text, ['module', 'require'])(panel,
    id => id === 'react' ? client : id === 'lucide-react' ? new Proxy({}, { get: () => () => null }) : require(id));
  const state = { epoch: 1, project: 'Fixture', review: {}, chat: { ...chat, ...destination, busy: false, pending: [] },
    workers: { runs: [failed], recovery: { run: failed.id, chat: 4 } } };
  const app = { state, calls, reply: remaining, markDirty: (_, value) => { app.dirty = value; },
    call: async (...args) => { calls.push(args); return app.reply; }, openWorker() {}, notify() {},
    get: key => controls.get(key),
    show: () => act(() => root.render(createElement(panel.exports.StudioContext.Provider, { value: { ...app } },
      createElement(panel.exports.Workers)))) };
  app.show();
  return app;
}

test('Review remaining stages fills a dirty editable draft; only Review chain asks to start', async t => {
  const app = mount(t);
  assert.deepEqual(app.calls, []);
  const html = render(Workers, [], {}, { state: app.state });
  assert.match(html.split('</article>')[0], /Review remaining stages/);
  assert.match(html, /edits remain/i);
  assert.match(html, /handoff/i);
  await act(async () => app.get('recover-chain').onClick());
  assert.deepEqual(app.calls, [['workers.recover', { ...destination, run: failed.id, revision: 2, status: 'failed' }]]);
  assert.equal(app.dirty, true);
  assert.deepEqual([1, 2].map(n => app.get(`Stage ${n}`).value), remaining);
  act(() => app.get('Stage 1').onChange({ target: { value: 'Finish the edit' } }));
  // Viewing a different report must not retarget the edited draft.
  app.state.workers.runs.push({ ...failed, id: 'c'.repeat(32) });
  app.workerId = 'c'.repeat(32);
  app.show();
  app.reply = 'b'.repeat(32);
  await act(async () => app.get('review-chain').onClick());
  assert.deepEqual(app.calls.slice(1), [['workers.startRecovered', { ...app.calls[0][1], steps: ['Finish the edit', remaining[1]] }]]);
  assert.equal(app.dirty, false);
});

test('a stale recovery cannot be rebound or fall back to a manual start', async t => {
  const app = mount(t);
  await act(async () => app.get('recover-chain').onClick());
  const held = app.get('review-chain');
  app.state.chat.version++;
  app.show();
  assert.ok(app.get('review-chain').disabled);
  assert.ok(!app.get('bind-chain'));
  delete app.state.workers.recovery;
  app.show();
  app.reply = false;
  await act(async () => held.onClick());
  assert.deepEqual(app.calls.slice(1), [['workers.startRecovered', { ...app.calls[0][1], steps: remaining }]]);
  assert.equal(app.dirty, true);
});

test('manual stages stay independent of a visible recovery offer', async t => {
  const app = mount(t);
  act(() => app.get('Stage 1').onChange({ target: { value: 'Separate task' } }));
  app.reply = 'b'.repeat(32);
  await act(async () => app.get('review-chain').onClick());
  assert.deepEqual(app.calls, [['workers.start', { ...destination, steps: ['Separate task'] }]]);
});

test('recovery never replaces a separate draft or redirects a recovered draft to another model', async t => {
  const app = mount(t);
  assert.ok(app.get('recover-chain'));
  const edit = value => act(() => app.get('Stage 1').onChange({ target: { value } }));
  edit('Unrelated');
  assert.ok(app.get('recover-chain').disabled);
  await act(async () => app.get('recover-chain').onClick());
  assert.equal(app.get('Stage 1').value, 'Unrelated');
  assert.deepEqual(app.calls, []);
  edit('');
  await act(async () => app.get('recover-chain').onClick());
  app.state.chat = { ...app.state.chat, model: 'another', version: 3 };
  app.show();
  assert.ok(app.get('review-chain').disabled);
  assert.ok(!app.get('bind-chain'));
});

test('a late recovery after a new head, chat switch or panel close never dirties the draft', async t => {
  const app = mount(t);
  for (const change of [() => { app.state.chat.version++; },
    () => window.dispatchEvent(new CustomEvent('studio:tab-closed', { detail: 'workers' })),
    () => { app.state.workers.runs = [{ ...failed, revision: 3 }]; }]) {
    assert.ok(app.get('recover-chain'));
    let finish;
    app.reply = new Promise(resolve => { finish = resolve; });
    act(() => { app.get('recover-chain').onClick(); });
    act(change);
    app.show();
    await act(async () => finish(remaining));
    assert.equal(app.get('Stage 1').value, '');
    assert.ok(!app.dirty);
  }
  assert.equal(app.calls.length, 3);
});
