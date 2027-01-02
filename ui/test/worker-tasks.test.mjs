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
  const controls = new Map(), nodes = new Set(), calls = [];
  const Control = react.forwardRef((props, ref) => {
    const key = props['data-action'] || props['aria-label'];
    react.useLayoutEffect(() => {
      controls.set(key, props);
      nodes.add(props);
      return () => { controls.delete(key); nodes.delete(props); };
    });
    react.useImperativeHandle(ref, () => ({ focus() {} }), []);
    return react.Children.toArray(props.children).filter(react.isValidElement);
  });
  const client = { ...react, createElement: (type, ...args) =>
    createElement(typeof type === 'string' || type === react.Fragment ? Control : type, ...args) };
  const panel = {};
  compileFunction(bundle.outputFiles[0].text, ['module', 'require'])(panel,
    id => id === 'react' ? client : id === 'lucide-react' ? new Proxy({}, { get: () => () => null }) : require(id));
  const state = { epoch: 1, project: 'Fixture', review: {}, chat: { ...chat, ...destination, busy: false, pending: [] },
    workers: { runs: [failed], recovery: { run: failed.id, chat: 4 } } };
  const app = { state, calls, reply: remaining, markDirty: (key, value) => { assert.equal(key, 'workers'); app.dirty = value; },
    call: async (...args) => { calls.push(args); return app.reply; }, openWorker() {}, notify() {},
    get: key => controls.get(key),
    text: () => [...nodes].flatMap(props => react.Children.toArray(props.children))
      .filter(value => typeof value === 'string' || typeof value === 'number').join(' '),
    change: (key, value) => act(() => {
      const field = controls.get(key);
      assert.ok(field && !field.disabled && !field.readOnly, `${key} must be editable`);
      field.onChange({ target: { value, checked: value } });
    }),
    click: key => act(async () => {
      const button = controls.get(key);
      assert.ok(button && !button.disabled, `${key} must be enabled`);
      await button.onClick();
    }),
    show: () => act(() => root.render(createElement(panel.exports.StudioContext.Provider, { value: { ...app } },
      createElement(panel.exports.Workers)))) };
  app.show();
  return app;
}

test('Full access labels immediate launches without promising a second review', () => {
  const idle = { ...chat, busy: false, pending: [], provider: 'local', model: 'fixture' };
  const context = { access: { full: true } };
  const full = render(Workers, [], idle, context);
  assert.match(full, /Start chain/);
  assert.match(full, /Start saved queue/);
  assert.match(full, /Full access.*without asking/i);
  assert.match(full, /verified receipt/);
  assert.doesNotMatch(full, /Nothing starts until|Review chain|Review saved queue|Suite asks before|With your approval/);
  for (const html of [render(Workers, [], idle), render(Workers, [], { ...idle, projectTools: false }, context)]) {
    assert.match(html, /Review chain/);
    assert.match(html, /Review saved queue/);
    assert.doesNotMatch(html, /Start saved queue/);
  }
});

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

test('Branch & PR per stage is an explicit one-launch choice for custom, recovered and queued work', async t => {
  const app = mount(t);
  const checkbox = () => app.get('launch-workflow');
  assert.equal(checkbox()?.checked, false, 'new chains must default to no publishing');
  assert.equal(checkbox().type, 'checkbox');
  assert.match(app.text(), /Branch & PR per stage/);
  for (const term of [/clean main/i, /publish/i, /your approval/i, /diff review/i, /required checks/i, /approvals/i, /merge/i, /verif\w+ main/i, /no .*override/i]) {
    assert.match(app.text(), term);
  }
  app.change('launch-workflow', true);
  await app.click('recover-chain');
  const source = { ...destination, run: failed.id, revision: 2, status: 'failed' };
  assert.deepEqual(app.calls, [['workers.recover', source]], 'reading a recovery never opts into publishing');
  app.reply = 'b'.repeat(32);
  await app.click('review-chain');
  assert.deepEqual(app.calls.at(-1), ['workers.startRecovered', { ...source, steps: remaining, workflow: true }]);
  assert.equal(checkbox().checked, false);
  await app.click('review-queue');
  assert.deepEqual(app.calls.at(-1), ['workers.queue', destination]);
  app.change('Stage 1', 'Separate draft');
  app.change('launch-workflow', true);
  await app.click('review-queue');
  assert.deepEqual(app.calls.at(-1), ['workers.queue', { ...destination, workflow: true }]);
  assert.equal(checkbox().checked, false);
  assert.equal(app.get('Stage 1').value, 'Separate draft');
  app.change('launch-workflow', true);
  await app.click('review-chain');
  assert.deepEqual(app.calls.at(-1), ['workers.start', { ...destination, steps: ['Separate draft'], workflow: true }]);
  assert.equal(checkbox().checked, false);
  app.change('launch-workflow', true);
  app.state.chat.version++;
  app.show();
  assert.equal(checkbox().checked, false, 'a different destination needs a fresh choice');
});

const support = { queue: false, accepting: true, pending: 1, delivered: 3, workflow: false, workflowFrom: 0, phase: '', pr: '' };
const editable = { ...run, steering: support };
function livePanel(t) {
  const app = mount(t);
  app.update = (changes = {}, steering = {}) => {
    app.state.workers = { runs: [{ ...editable, steering: { ...support, ...steering }, ...changes }] };
    app.show();
  };
  app.update();
  return app;
}
const receipt = (stage, mode, revision = 3) => ({ ok: true, stage, mode, revision, message: 'Accepted by the host.' });
const steer = (stage, mode, text, revision = 2, enabled = false) => ['workers.steer', { run: run.id, revision, mode, stage, text, enabled }];

test('a running selector can still be preparing the next unstarted stage', async t => {
  const app = livePanel(t);
  app.update({ status: 'running' }, { queue: true, nextStage: 2 });
  app.reply = receipt(2, 'workflow');
  await app.click('steer-workflow');
  assert.deepEqual(app.calls, [steer(2, 'workflow', '', 2, true)]);
});

test('only the displayed live chain can be edited; counts and plain PR text stay beside the controls', () => {
  const old = { ...failed, id: 'b'.repeat(32), steering: support };
  const live = { ...editable, steering: { ...support, workflow: true, workflowFrom: 2, pr: 'https://fixture.invalid/<img>&test' } };
  const html = render(Workers, [live, old]).split('</article>')[0];
  assert.match(html, /1 pending.*3 delivered/);
  assert.match(html, /Branch &amp; PR per stage.*from stage 2/i);
  assert.match(html, /https:\/\/fixture.invalid\/&lt;img&gt;&amp;test/);
  assert.doesNotMatch(html, /<a\b|<img\b|href=/);
  for (const name of ['stop-chain', 'pause-chain']) {
    const pos = html.indexOf(`data-action="${name}"`);
    assert.ok(pos > 0 && pos < html.indexOf('steer-submit'));
  }
  const history = render(Workers, [live, old], {}, { workerId: old.id });
  assert.match(history, /view-current/);
  assert.doesNotMatch(history, /steer-submit|steer-workflow|fixture.invalid/);
  for (const item of [run, old, { ...editable, status: 'stopping' }, { ...editable, labels: [], results: [], queueUnselected: true }]) {
    assert.doesNotMatch(render(Workers, [item]), /steer-submit|steer-workflow/);
  }
});

test('append targets the visible current stage once, reports acceptance and keeps the launch draft dirty', async t => {
  const app = livePanel(t);
  assert.equal(app.get('steer-stage')?.value, 2);
  assert.match(app.text(), /safe checkpoint/i);
  assert.match(app.text(), /next turn/i);
  assert.match(app.text(), /not interrupt|won’t interrupt/i);
  app.change('Stage 1', 'Other chain');
  const text = 'Check the diff\nDo not merge yet';
  app.change('steer-text', text);
  const button = app.get('steer-submit');
  assert.equal(button.disabled, false);
  const held = Promise.withResolvers();
  app.reply = held.promise;
  try {
    act(() => { button.onClick(); button.onClick(); });
    assert.deepEqual(app.calls, [steer(2, 'append', text)]);
    assert.ok(app.get('steer-submit').disabled && app.get('steer-workflow').disabled);
    assert.equal(app.get('stop-chain').disabled, false);
    app.update({ revision: 3 }, { pending: 2 });
  } finally {
    await act(async () => held.resolve(receipt(2, 'append')));
  }
  assert.match(app.text(), /Accepted by the host\./);
  assert.equal(app.get('steer-text').value, '');
  assert.equal(app.get('Stage 1').value, 'Other chain');
  assert.equal(app.dirty, true);
  app.change('Stage 1', '');
  assert.equal(app.dirty, false);
});

test('a closed current stage still allows future instructions; replacements are typed only for unstarted custom stages', async t => {
  const app = livePanel(t);
  const options = key => react.Children.toArray(app.get(key).children).map(option => option.props);
  const replace = () => options('steer-mode').find(option => option.value === 'replace');
  assert.ok(app.get('steer-stage'), 'missing live stage picker');
  assert.deepEqual(options('steer-stage').filter(o => !o.disabled).map(o => o.value), [2, 3]);
  assert.ok(replace().disabled);
  app.change('steer-stage', '3');
  assert.equal(replace().disabled, false);
  app.change('steer-mode', 'replace');
  assert.equal(app.get('steer-text').value, '', 'the clipped title is not an instruction');
  assert.match(app.text(), /complete replacement/i);
  assert.ok(app.get('steer-submit').disabled);
  app.change('steer-text', 'Rebuild from source');
  app.reply = receipt(3, 'replace');
  await app.click('steer-submit');
  assert.deepEqual(app.calls, [steer(3, 'replace', 'Rebuild from source')]);
  app.update({ revision: 3 }, { queue: true, accepting: false });
  assert.deepEqual(options('steer-stage').filter(o => !o.disabled).map(o => o.value), [3]);
  assert.ok(replace().disabled);
  app.change('steer-mode', 'remaining');
  assert.match(app.text(), /every.*stage|all remaining/i);
  app.change('steer-text', 'Keep the existing checks');
  app.reply = receipt(3, 'remaining', 4);
  await app.click('steer-submit');
  assert.deepEqual(app.calls.at(-1), steer(3, 'remaining', 'Keep the existing checks', 3));
  app.update({ status: 'paused', revision: 4 });
  assert.equal(app.get('steer-stage').value, 2);
  assert.equal(replace().disabled, false);
  app.change('steer-mode', 'replace');
  app.change('steer-text', 'New stage two');
  app.reply = receipt(2, 'replace', 5);
  await app.click('steer-submit');
  assert.deepEqual(app.calls.at(-1), steer(2, 'replace', 'New stage two', 4));
});

test('only plain, nonempty instructions up to 4,000 characters send; host refusal keeps the exact draft', async t => {
  const app = livePanel(t);
  for (const value of ['', '  \n', 'no\0control', 'x'.repeat(4001)]) {
    app.change('steer-text', value);
    const submit = app.get('steer-submit');
    assert.ok(submit.disabled);
    await act(async () => submit.onClick());
  }
  assert.deepEqual(app.calls, []);
  const text = '🧪'.repeat(4000);
  app.change('steer-text', text);
  app.reply = Promise.reject(new Error('Worker status changed. Check Workers.'));
  await app.click('steer-submit');
  assert.match(app.text(), /Worker status changed/);
  assert.equal(app.dirty, true);
  assert.equal(app.get('steer-text').value, text);
  app.reply = { ok: false, message: 'Cannot apply this instruction.' };
  await app.click('steer-submit');
  assert.match(app.text(), /Cannot apply this instruction/);
  assert.equal(app.get('steer-text').value, text);
  assert.equal(app.calls.length, 2);
});

test('a revision invalidates held writes and requires an explicit rebind, even when the stage did not change', async t => {
  const app = livePanel(t);
  app.change('steer-stage', '3');
  app.change('steer-text', 'Check deployment');
  const held = app.get('steer-submit');
  const workflow = app.get('steer-workflow');
  app.update({ revision: 3 }, { delivered: 4 });
  assert.match(app.text(), /stale draft/i);
  assert.equal(app.get('steer-text').value, 'Check deployment');
  assert.ok(app.get('steer-text').readOnly);
  assert.ok(!app.get('steer-submit') || app.get('steer-submit').disabled);
  await act(async () => { await held.onClick(); await workflow.onClick(); });
  assert.deepEqual(app.calls, []);
  await app.click('steer-rebind');
  assert.equal(app.get('steer-stage').value, 3);
  assert.equal(app.get('steer-text').value, 'Check deployment');
  assert.deepEqual(app.calls, [], 'rebind does not send');
  app.reply = receipt(3, 'append', 4);
  await app.click('steer-submit');
  assert.deepEqual(app.calls, [steer(3, 'append', 'Check deployment', 3)]);
  assert.equal(app.dirty, false);
  assert.ok(app.get('steer-workflow').disabled, 'wait for the host snapshot, not the receipt alone');
});

test('a revision between choosing a replacement and typing cannot silently switch to appending on the current stage', async t => {
  const app = livePanel(t);
  app.change('steer-stage', '3');
  app.change('steer-mode', 'replace');
  app.update({ revision: 3 });
  assert.match(app.text(), /stale draft/i);
  await app.click('steer-rebind');
  assert.equal(app.get('steer-stage').value, 3);
  assert.equal(app.get('steer-mode').value, 'replace');
  assert.equal(app.get('steer-text').value, '');
  assert.ok(app.get('steer-submit').disabled);
  assert.deepEqual(app.calls, []);
});

test('history and the launch form cannot drop, clear or redirect an edit to a completed stage or another run', async t => {
  const app = livePanel(t);
  app.change('steer-text', 'For stage two only');
  app.change('Stage 1', 'New chain');
  app.change('Stage 1', '');
  assert.equal(app.dirty, true);
  const old = { ...failed, id: 'c'.repeat(32) };
  app.state.workers.runs.push(old);
  app.workerId = old.id;
  app.show();
  assert.ok(!app.get('steer-submit') && !app.get('steer-text'));
  assert.equal(app.dirty, true);
  app.workerId = null;
  app.show();
  assert.equal(app.get('steer-text').value, 'For stage two only');
  app.update({ revision: 3, results: ['A', 'B'] });
  assert.ok(!app.get('steer-rebind') || app.get('steer-rebind').disabled);
  for (const changes of [{ status: 'stopping' }, { status: 'stopped', ended: 3 }, { id: 'e'.repeat(32) }]) {
    app.update(changes);
    assert.ok(app.get('steer-text').readOnly);
    assert.equal(app.get('steer-text').value, 'For stage two only');
    assert.ok(!app.get('steer-rebind') || app.get('steer-rebind').disabled);
    assert.equal(app.dirty, true);
  }
  app.state.workers.error = 'Status unavailable';
  app.show();
  assert.ok(app.get('steer-text').readOnly);
  await app.click('steer-discard');
  assert.equal(app.dirty, false);
  assert.deepEqual(app.calls, []);
});

test('workflow goes to the next unstarted stage only, including paused chains, and never substitutes for verification', async t => {
  const app = livePanel(t);
  app.reply = receipt(3, 'workflow');
  await app.click('steer-workflow');
  assert.deepEqual(app.calls, [steer(3, 'workflow', '', 2, true)]);
  assert.match(app.text(), /Accepted by the host/);
  app.update({ revision: 3, status: 'paused' }, { workflow: true, workflowFrom: 2 });
  app.reply = receipt(2, 'workflow', 4);
  await app.click('steer-workflow');
  assert.deepEqual(app.calls.at(-1), steer(2, 'workflow', '', 3, false));
  app.update({ revision: 4, results: ['First', 'Second'] });
  assert.ok(app.get('steer-workflow').disabled, 'already in final stage');
  await act(async () => app.get('steer-workflow').onClick());
  app.update({ revision: 5 }, { workflow: true, workflowFrom: 1, phase: 'publishing' });
  assert.ok(app.get('steer-workflow').disabled);
  await act(async () => app.get('steer-workflow').onClick());
  const controls = [];
  app.act = (...args) => controls.push(args);
  app.update({ revision: 6, status: 'gate', phase: 'Review required on the PR.' },
    { workflow: true, workflowFrom: 1, accepting: false, phase: 'waiting' });
  assert.match(app.text(), /Review required on the PR\./);
  assert.match(app.text(), /Recheck (PR|Git)/);
  assert.ok(app.get('steer-workflow').disabled);
  assert.notEqual(app.get('steer-stage')?.value, 2);
  await app.click('recheck-chain');
  assert.deepEqual(controls, [['workers.resume', { run: run.id, revision: 6 }]]);
  assert.equal(app.calls.length, 2);
  app.update({ revision: 7, status: 'gate', results: ['A', 'B'] }, { accepting: false });
  assert.match(app.text(), /Recheck gate/);
  assert.ok(!app.get('steer-submit') || app.get('steer-submit').disabled);
});

test('unconfirmed startup, sealed targets, review locks and closed tabs cannot dispatch held changes', async t => {
  const app = livePanel(t);
  app.update({ status: 'starting' });
  assert.ok(!app.get('steer-submit') && !app.get('steer-workflow'));
  app.update({ status: 'paused' }, { accepting: false });
  assert.notEqual(app.get('steer-stage')?.value, 2);
  assert.ok(!app.get('steer-workflow') || app.get('steer-workflow').disabled);
  app.update({ status: 'pausing' });
  app.change('steer-text', 'Run the checks');
  const held = app.get('steer-submit');
  app.state.review.locked = true;
  app.show();
  assert.ok(app.get('steer-submit').disabled && app.get('steer-workflow').disabled);
  await act(async () => { await held.onClick(); await app.get('steer-submit').onClick(); });
  app.state.review.locked = false;
  app.state.chat.projectTools = false;
  app.show();
  assert.ok(app.get('steer-submit').disabled && app.get('steer-workflow').disabled);
  app.state.chat.projectTools = true;
  app.show();
  const submit = app.get('steer-submit');
  assert.ok(!submit.disabled);
  act(() => window.dispatchEvent(new CustomEvent('studio:tab-closed', { detail: 'workers' })));
  await act(async () => submit.onClick());
  assert.deepEqual(app.calls, []);
});

test('a workflow receipt never clears an instruction, nor does a mismatched text receipt', async t => {
  const app = livePanel(t);
  app.change('steer-text', 'Supplemental instruction');
  app.reply = receipt(3, 'workflow');
  await app.click('steer-workflow');
  app.update({ revision: 3 }, { workflow: true, workflowFrom: 3 });
  assert.match(app.text(), /stale draft/i);
  assert.equal(app.dirty, true);
  await app.click('steer-rebind');
  for (const bad of [receipt(3, 'append', 4), { ...receipt(2, 'append', 4), ok: 'no' }]) {
    app.reply = bad;
    await app.click('steer-submit');
    assert.equal(app.get('steer-text').value, 'Supplemental instruction');
    assert.equal(app.dirty, true);
    assert.doesNotMatch(app.text(), /Accepted by the host/);
  }
  await app.click('steer-discard');
  assert.equal(app.dirty, false);
});
