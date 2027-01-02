import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { compileFunction } from 'node:vm';
import { fileURLToPath } from 'node:url';
import { buildSync } from 'esbuild';
import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import { renderToStaticMarkup } from 'react-dom/server';

const directory = fileURLToPath(new URL('../', import.meta.url));
const bundle = buildSync({ stdin: { resolveDir: directory, contents: `
  export { StudioContext } from './bridge.js';
  export { default as Config } from './Config.jsx';
  export { GitRunView } from './GitRunView.jsx';
  export { default as Workers } from './Workers.jsx';
  export { default as Setup } from './Setup.jsx';
  export { default as Chat, Agents } from './Chat.jsx';` },
  bundle: true, platform: 'node', packages: 'external', loader: { '.css': 'empty', '.png': 'empty' }, write: false });
const mod = {};
const require = createRequire(import.meta.url);
// The desktop catalog is a client-only external store. Read its initial snapshot
// for static rendering without subscribing or invoking the native bridge.
const react = require('react');
const serverReact = { ...react, useLayoutEffect: react.useEffect,
  useSyncExternalStore: (subscribe, snapshot) => react.useSyncExternalStore(subscribe, snapshot, snapshot) };
compileFunction(bundle.outputFiles[0].text, ['module', 'require'])(mod, id => id === 'react' ? serverReact : require(id));
const { StudioContext, Chat, Agents } = mod.exports;
const chat = { id: 2, version: 4, chats: [{ id: 1, name: 'Inactive chat' }, { id: 2, name: 'Release notes' }],
  provider: 'local', model: 'demo', busy: true, turn: 3, status: 'Waiting for reply…', elapsed: 65,
  messages: [], pending: ['private follow-up', 'later prompt'], canStop: true };
function show(component, changes = {}, { locked = false, draft = 'draft', config = {}, access, workers } = {}) {
  const state = { chat: { ...chat, ...changes }, project: 'demo', review: { locked }, setup: { profile: 'fixture' }, workers,
    config: { 'display.tool_progress': true, 'display.show_cost': true, 'suite.show_stats': true, ...config } };
  return renderToStaticMarkup(createElement(StudioContext.Provider, { value: { state, draft, access } }, createElement(component)));
}

test('Chat does not offer remembered approval when the store is unavailable', () => {
  const access = { count: null, full: false };
  const view = show(Chat, { projectTools: true }, { access });
  assert.match(view, /Permissions unavailable/);
  assert.doesNotMatch(view, /Choose once or always/);
  const off = show(Chat, { projectTools: false, busy: false, pending: [] }, { access });
  assert.ok(off.includes('Chat only.') && off.includes('Saved rules and Full access are unavailable.'));
  assert.ok(!off.includes('Enable Permissions unavailable'));
});

test('Auto preview after a review compares the draft with the retained ordinary session', () => {
  const reviewed = { busy: false, pending: [], status: 'Review ready', actualModel: 'demo', sessionModel: 'reason' };
  const config = { routes: { local: { enabled: true, top: 'reason' } }, rules: { top: '^explain\\b' } };
  const label = draft => show(Chat, reviewed, { draft, config }).match(/class="route-prediction"[^>]*>([^<]+)/)?.[1];
  assert.deepEqual([label('Explain that again'), label('Fix this')],
    ['Deep reasoning → reason', 'Everyday work → demo · fresh session']);
});

test('Chat shows the actual tier, task and checked counters, never a guessed dollar cost', () => {
  const busy = show(Chat, { plan: [{ content: 'Verify the installer', status: 'in_progress' }],
    actualModel: 'test-fast', tier: 'cheap', received: 23 });
  assert.match(busy, /Verify the installer/);
  assert.match(busy, /test-fast/);
  const finished = show(Chat, { busy: false, pending: [], requests: ['SERVICE_URL'], messages: [
    { who: 'hermes', text: 'done', tier: 'top', model: 'reason', elapsed: 3, stats: { tokens: 57, cost: 'Included' } },
  ] });
  assert.match(finished, /57 tokens/);
  assert.match(finished, /Included/);
  assert.match(finished, /reason/);
  assert.match(finished, /SERVICE_URL/);
  assert.doesNotMatch(finished, /\$0\.00/);
});

test('only attributed replies and finished workers offer review, not the current working tree', () => {
  const id = 'ba'.repeat(16);
  const body = show(Chat, { busy: false, pending: [], messages: [
    { who: 'hermes', text: 'Without a saved review' },
    { who: 'user', text: 'Go', gitRun: id },
    { who: 'hermes', text: 'Updated', gitRun: id },
    { who: 'worker', text: 'In progress', run: id, status: 'starting' },
    { who: 'worker', text: 'Working', run: id, status: 'running' },
    { who: 'worker', text: 'Waiting', run: id, status: 'paused' },
    { who: 'worker', text: 'Done', run: id, status: 'done' },
  ] });
  assert.equal(body.match(/Review changes/g)?.length, 2);
  assert.doesNotMatch(body, /git\.status/);
  assert.ok(!body.includes(id));
});

test('restored messages keep the model without inventing elapsed time; zero is a real duration', () => {
  const details = elapsed => show(Chat, { busy: false, pending: [], messages: [
    { who: 'hermes', text: 'A short loop', model: 'demo', elapsed },
  ] }).match(/class="turn-details">([^<]+)/)?.[1];
  assert.equal(details(), 'demo');
  assert.equal(details(0), 'demo · 00:00');
  assert.equal(details(65), 'demo · 01:05');
});

test('search matches only names and wraps keyboard selection inside filtered results', async () => {
  const { matchingChats, nextChatIndex } = await import('../chat-switcher.mjs');
  const chats = [...chat.chats, { id: 3, name: 'Ｒｅｌｅａｓｅ build', draft: 'private' }];
  const results = matchingChats(chats, '  RELEASE ');
  assert.deepEqual(results.map(item => item.id), [2, 3]);
  assert.deepEqual(matchingChats(chats, 'private'), []);
  assert.deepEqual(matchingChats(chats, '  '), chats);
  assert.equal(nextChatIndex('ArrowUp', 0, results.length), 1);
  assert.equal(nextChatIndex('ArrowDown', 1, results.length), 0);
  assert.equal(nextChatIndex('ArrowDown', 0, 0), -1);
});

test('Agents separates the live turn, elapsed timer and selected route from private inputs and saved Progress', () => {
  const html = show(Agents, { messages: [{ who: 'user', text: 'private question' }] });
  assert.match(html, /Current turn/);
  assert.match(html, /class="agent-status active" role="status"/);
  assert.match(html, /Release notes/);
  assert.match(html, /Waiting for reply…/);
  assert.match(html, /role="timer"[^>]*>01:05/);
  assert.match(html, /Selected route.*local.*demo/);
  assert.match(html, /2 queued/);
  assert.match(html, /Progress/);
  assert.doesNotMatch(html, /Inactive chat|private question|private follow-up|later prompt|Edit queued/);
});

const run = { id: 'ab'.repeat(16), revision: 7, status: 'running', started: 10, ended: 0, provider: 'custom', model: 'demo',
  labels: ['Inspect', 'Change', 'Test'], results: ['A private stage report'], files: [], phase: 'Read a file…' };

test('Agents tracks workers independently without exposing stage content or the foreground stop button', () => {
  const html = show(Agents, { busy: false, pending: [] }, { workers: { runs: [run] } });
  assert.match(html, /Worker chains/);
  assert.match(html, /Stage 2 of 3/);
  assert.match(html, /Read a file…/);
  assert.doesNotMatch(html, /A private stage report|agent-stop|private follow-up/);
});

test('Chat and Agents distinguish queue selection from the first actual assignment', () => {
  const queue = { ...run, labels: [], results: [], phase: '', queueUnselected: true };
  const messages = [{ who: 'worker', run: run.id, status: 'starting', text: 'Dispatched.' }];
  for (const panel of [Chat, Agents]) {
    const display = row => show(panel, { busy: false, pending: [], messages }, { workers: { runs: [row] } });
    assert.match(display(queue), /Reading saved queue/);
    assert.doesNotMatch(display(queue), /Stage \d|0 of \d/);
    assert.match(display({ ...run, labels: ['Read the project queue'], results: [] }), /Stage 1 of 1/);
  }
  const failed = show(Agents, {}, { workers: { runs: [{ ...queue, status: 'failed', ended: 20 }] } });
  assert.match(failed, /Failed.*No assignments selected/);
  assert.doesNotMatch(failed, /Stage \d|0 of \d/);
});

test('launch receipts show only their own live phase, final status or unavailable history', () => {
  const messages = [{ who: 'worker', run: run.id, status: 'starting', text: 'Dispatched. Wait for results.' }];
  const receipt = runs => show(Chat, { busy: false, pending: [], messages }, { workers: { runs } })
    .match(/<div class="msg worker-message[\s\S]*?class="worker-text">.*?<\/div>/)?.[0] || '';
  assert.match(receipt([run]), /Running.*Stage 2 of 3.*Read a file…/);
  const newer = { ...run, id: 'e'.repeat(32) };
  const history = receipt([newer, { ...run, status: 'failed', ended: 20 }]);
  assert.match(history, /Failed/);
  assert.doesNotMatch(history, /Dispatched|Wait for results|Read a file|private stage report/);
  assert.match(receipt([newer]), /Status unavailable/);
  assert.doesNotMatch(receipt([newer]), /Running|Wait for results|Read a file/);
});

test('worker reports are inert, individually linked and distinguishable from agent answers', () => {
  const html = show(Chat, { busy: false, pending: [], messages: [
    { who: 'worker', run: run.id, status: 'failed', text: 'A **failure** <img src="https://example.org/">' },
  ] }, { workers: { runs: [run] } });
  assert.match(html, /Worker chain · Failed/);
  assert.match(html, /Open report/);
  assert.match(html, /A \*\*failure\*\* &lt;img/);
  assert.doesNotMatch(html, /<img src="https:/);
});

test('project access is visible, defaults to asking and stays locked during a turn', () => {
  const running = show(Chat, { projectTools: true, activity: ['Read a file · Done'] });
  assert.match(running, /aria-label="Project tools"[^>]*aria-pressed="true"[^>]*disabled/);
  assert.match(running, /Read a file · Done/);
  const idle = show(Chat, { busy: false, pending: [], projectTools: false });
  assert.match(idle, /Chat only/);
  assert.doesNotMatch(idle, /aria-label="Project tools"[^>]*disabled/);
});

test('restored conversations require an explicit choice before including old messages', () => {
  const restored = show(Chat, { busy: false, pending: [], contextPairs: 2 });
  assert.match(restored, /Review saved context/);
  assert.match(restored, /not sent/i);
  assert.ok(restored.includes('aria-label="Review saved context · 2 exchanges · not sent by default'));
  assert.ok(restored.includes('next turn with demo only'));
  assert.doesNotMatch(show(Chat, { contextPairs: 0 }), /Review saved context/);
});

test('status, access, Auto preview and queue sit above the frame; model and send controls stay inside', () => {
  const config = { routes: { local: { enabled: true, mid: 'everyday' } }, rules: {} };
  const [before, frame] = show(Chat, { contextPairs: 2, projectTools: true }, { workers: {}, config }).split('class="composer"');
  const status = before.split('class="chat-status"')[1];
  assert.ok(status, 'expected a separate status area before the composer');
  for (const label of ['Set up chat', 'Review saved context', '2 exchanges', 'Project access', 'Workers', 'Everyday work → everyday',
    '2 queued', 'Edit queued prompt 1', 'Interrupt &amp; send', 'queue-add']) {
    assert.ok(status.includes(label), label);
    assert.ok(!frame.includes(label), label);
  }
  assert.match(frame, /<textarea[^>]*class="chat-input".*Choose model.*<select[^>]*aria-label="Reasoning effort".*Configure Auto routing.*Review files.*Stop turn/);
  assert.doesNotMatch(frame, /Use profile model|>Effort</);
  const [blocked, input] = show(Chat, { busy: false, pending: [], missing: true }, { locked: true }).split('class="composer"');
  assert.match(blocked, /class="chat-status".*Agent not found.*Open.*review/i);
  assert.match(input, /class="send-btn" disabled/);
});

test('selected context names its exact next-turn destination without a second model paragraph', () => {
  const model = 'fixture/long-model-900k';
  const [before, frame] = show(Chat, { busy: false, pending: [], contextReady: true, model }).split('class="composer"');
  const detail = `Saved context included on your next turn with ${model} only.`;
  for (const attr of ['title', 'aria-label']) assert.ok(before.includes(`${attr}="${detail}"`), attr);
  assert.match(before.replace(/<[^>]*>/g, ''), /Saved context.*next turn/i);
  assert.ok(!before.replace(/<[^>]*>/g, '').includes(model));
  assert.doesNotMatch(before, /Review saved context|route-prediction/);
  assert.doesNotMatch(frame, /Saved context/);
});

test('an Auto preview for another model does not promise to share saved context there', () => {
  const config = { routes: { local: { enabled: true, mid: 'different' } }, rules: {} };
  const html = show(Chat, { busy: false, pending: [], contextReady: true }, { config });
  assert.ok(html.includes('with demo only') && html.includes('Everyday work → different'));
  assert.ok(html.replace(/<[^>]*>/g, '').includes('Saved context · Not included'));
});

test('Full access stays explicit while locked, and phone and Chat only limits stay distinct', () => {
  const access = { full: true, count: 1 };
  const active = show(Chat, { projectTools: true }, { access });
  assert.match(active, /data-full="true".*aria-label="Project tools"[^>]*disabled/);
  assert.match(active.replace(/<[^>]*>/g, ''), /Full access.*Tools run without asking.*Settings/);
  assert.match(active, /title="[^"]*Turn off Full access[^"]*Settings/);
  assert.match(active, /title="Full access[^"\n]*worker chains[^"\n]*Git/i);
  assert.match(show(Chat, { projectTools: true, remoteTurn: true }, { access }), /Phone turn · chat only/);
  const remoteWork = show(Chat, { projectTools: true, remoteTurn: true, remoteWork: true }, { access });
  assert.match(remoteWork, /Phone turn · project work/);
  assert.doesNotMatch(remoteWork, /Phone turn · chat only/);
  const off = show(Chat, { projectTools: false, busy: false, pending: [] }, { access });
  assert.match(off, /data-full="false".*Chat only/);
  assert.doesNotMatch(off, /aria-pressed="true"/);
  assert.match(off, /title="Chat only[^"]*Full access/);
});

test('Agents distinguishes interrupt, stop, review, paused retry and finished turns without duplicating replies', () => {
  const interrupt = show(Agents, { stopping: true, status: 'Stopping…' });
  assert.match(interrupt, /Replacement next/);
  assert.match(show(Agents, { stopping: true, paused: true }), /Replacement next.*remaining paused/);
  const stopped = show(Agents, { stopping: true, canStop: false, paused: true, status: 'Could not cancel. Waiting for exit…' });
  assert.match(stopped, /Could not cancel/);
  assert.match(stopped, /2 queued · Paused/);
  assert.doesNotMatch(stopped, /Replacement next|queue-resume/);
  assert.match(show(Agents, { reviewing: true, pending: [] }), /File review/);
  const paused = show(Agents, { busy: false, canRetry: true, paused: true, status: 'Turn failed' });
  assert.match(paused, /Queue paused/);
  assert.match(paused, /Retry available in chat/);
  const done = show(Agents, { busy: false, pending: [], status: 'Reply received', messages: [{ who: 'hermes', text: 'final prose' }] });
  assert.match(done, /Last turn/);
  assert.doesNotMatch(done, /Current turn|final prose|agent-stop|agent-track/);
  const reset = show(Agents, { busy: false, pending: [], status: 'Ready', elapsed: 0 });
  assert.match(reset, /No active turn/);
  assert.doesNotMatch(reset, /Last turn|role="timer"/);
});

test('Chat keeps its native switcher and guards editing, row boundaries and priority prompts', () => {
  const busy = show(Chat);
  assert.match(busy, /<select class="session-select"[^>]*disabled/);
  for (const label of ['Search chats', 'Rename chat']) assert.match(busy, new RegExp(`aria-label="${label}"[^>]*disabled`));
  assert.match(busy, /aria-label="Move queued prompt 1 up"[^>]*disabled/);
  assert.match(busy, /aria-label="Move queued prompt 2 down"[^>]*disabled/);
  assert.doesNotMatch(busy, /aria-label="Edit queued prompt 1"[^>]*disabled/);
  const priority = show(Chat, { stopping: true });
  assert.match(priority, /aria-label="Edit queued prompt 1"[^>]*disabled/);
  assert.match(priority, /aria-label="Move queued prompt 2 up"[^>]*disabled/);
  assert.match(show(Chat, {}, { locked: true }), /aria-label="Edit queued prompt 2"[^>]*disabled/);
  const idle = show(Chat, { busy: false, pending: [] });
  assert.doesNotMatch(idle, /aria-label="(?:Search chats|Rename chat)"[^>]*disabled/);
});

// Let React mount and retire keyed controls, without a native webview or dock.
async function mountChat(t, setup = {}, runs, profile) {
  globalThis.window = Object.assign(new EventTarget(), { HTMLIFrameElement: class {} });
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  const root = createRoot(Object.assign(new EventTarget(), { nodeType: 1, tagName: 'DIV', ownerDocument: new EventTarget() }));
  t.after(() => {
    act(() => root.unmount());
    delete globalThis.window;
    delete globalThis.IS_REACT_ACT_ENVIRONMENT;
  });
  const app = { active: 'editor', calls: [], allow: true, actions: {}, steps: [], setup, controls: {}, panels: [], notices: [],
    workers: { runs: runs || [] }, chat: {}, dirty: {}, writing: {}, confirm: async () => true };
  const Control = react.forwardRef((props, ref) => {
    const [node] = react.useState(() => ({ clientHeight: 40, focus() { app.active = this; },
      showModal() { app.dialog = this; }, close() { app.dialog = null; }, querySelector() { return null; } }));
    react.useImperativeHandle(ref, () => node, []);
    react.useLayoutEffect(() => {
      if (props.autoFocus) node.focus();
      return () => { if (app.active === node) app.active = null; };
    }, []);
    const action = props['data-action'];
    react.useLayoutEffect(() => {
      if (!action) return;
      app.actions[action] = node;
      return () => { delete app.actions[action]; };
    }, [action]);
    if (props.className === 'setup-tour') app.steps.push(props['data-step']);
    node.props = props;
    react.useLayoutEffect(() => {
      if (!props.className) return;
      app.controls[props.className] = node;
      return () => { if (app.controls[props.className] === node) delete app.controls[props.className]; };
    }, [props.className]);
    if (props['aria-label']) app[props['aria-label']] = node;
    if (props.className === 'chat-effort') app.effort = node;
    if (props.className === 'cfg-option') app[props['data-setting']] = props.children[1].props;
    if (props.className === 'chat-hint') app[props.children[0].split(' · ')[0].trim()] = node;
    return react.Children.toArray(props.children).filter(react.isValidElement);
  });
  const client = { ...react, createElement: (type, ...args) =>
    createElement(typeof type === 'string' ? Control : type, ...args) };
  const mounted = {};
  compileFunction(bundle.outputFiles[0].text, ['module', 'require', 'CSS', 'ResizeObserver', 'document'])(mounted,
    id => id === 'react' ? client : id === 'lucide-react' ? new Proxy({}, { get: () => () => null }) : require(id),
    { supports: () => true }, class {
      constructor(resize) { this.resize = resize; }
      observe(node) { node.resized = this.resize; }
      disconnect() {}
    }, new EventTarget());
  const { StudioContext, Chat, Setup, Workers, Config, GitRunView } = mounted.exports;
  const drafts = { 1: 'other draft', 2: 'my draft' };
  const call = async (...args) => {
    if (args[0] === 'config.schema') return profile.schema;
    if (args[0] === 'config.read') return profile.read ? profile.read() : profile.saved;
    if (args[0] === 'local.list') return { models: [], job: { busy: false } };
    if (args[0] === 'setup.catalog') return [{ id: 'custom', kind: 'local', models: ['demo'] },
      { id: 'example', kind: 'key', models: ['alpha'] }, { id: 'openai-codex', kind: 'codex', models: ['beta'] }];
    app.calls.push(args);
    if (args[0] === 'git.review') return app.lookup(args[1].run);
    if (args[0] === 'config.save') return profile.save(args[1]);
    return app.allow;
  };
  function Host({ id, version, pending, chats }) {
    const [draft, setDraft] = react.useState(drafts[2]);
    const config = profile && { ...profile.saved.values, revision: profile.saved.revision };
    const state = { config, project: 'demo', review: { locked: app.locked }, workspace: { view: { drafts } }, workers: app.workers,
      setup: { endpoint: 'http://localhost:8080/v1', keys: [], firstRun: false, ...app.setup },
      chat: { ...chat, id, version, chats, provider: 'custom', busy: false, pending, projectTools: id === 2, contextPairs: 1,
        effort: config?.[effort], pins: {}, ...app.chat } };
    const value = { state, draft, setDraft, call, act: call, markDirty(id, dirty) { app.dirty[id] = dirty; },
      writing: app.writing, dirty: app.dirty, configPage: 'chat', markWriting(id, value) { app.writing[id] = value; },
      openWorker() {}, openGitReview: next => { app.review = next; }, access: app.access, open: panel => app.panels.push(panel),
      notify: text => app.notices.push(text), confirm: app.confirm };
    return createElement(StudioContext.Provider, { value }, createElement(Chat), createElement(Setup),
      runs && createElement(Workers), profile?.open && createElement(Config),
      app.review && createElement(GitRunView, { review: app.review, close: () => { app.review = null; } }));
  }
  app.openSetup = detail => act(() => { window.dispatchEvent(new CustomEvent('studio:setup', { detail })); });
  app.click = name => {
    const { disabled, onClick } = app.actions[name].props;
    assert.ok(!disabled, `${name} is disabled`);
    return onClick();
  };
  let chats = chat.chats;
  app.show = (id, version, pending = []) => act(async () => {
    if (!chats.some(item => item.id === id)) chats = [...chats, { id, name: 'New chat' }];
    root.render(createElement(Host, { id, version, pending, chats }));
  });
  await app.show(2, 4);
  return app;
}

test('late or missing run comparisons never replace the requested review with a live diff', async t => {
  const app = await mountChat(t);
  const first = 'ab'.repeat(16), second = 'bc'.repeat(16), third = 'cd'.repeat(16);
  let finish;
  const file = path => ({ path, status: 'M', diff: '--- old\n+++ new\n+fruit' });
  app.lookup = run => {
    if (run === first) return new Promise(resolve => { finish = resolve; });
    if (run === second) return { files: [file('current.md')] };
    throw Error('missing');
  };
  app.chat.messages = [{ who: 'worker', text: 'Ready', run: first, status: 'done' }];
  await app.show(2, 5);
  act(() => app.controls['worker-link'].props.onClick());
  assert.equal(app.review.id, first);
  await app.show(2, 5);
  app.review = { id: second, title: 'Chat changes' };
  await app.show(2, 5);
  assert.ok(app['Changes to current.md']);
  await act(async () => finish({ files: [file('stale.md')] }));
  assert.ok(!app['Changes to stale.md']);
  assert.ok(app.controls['run-columns']);
  app.review = { id: third, title: 'Worker changes' };
  await app.show(2, 5);
  assert.ok(!app.controls['run-columns']);
  assert.deepEqual(app.calls, [first, second, third].map(run => ['git.review', { run }]));
  act(() => app['Return to working tree'].props.onClick());
  assert.equal(app.review, null);
});

const effort = 'agent.reasoning_effort';
function profileFixture() {
  return {
    schema: { live: { [effort]: ['', 'low', 'high'], 'agent.max_turns': 12 } },
    saved: { revision: 'initial', values: { [effort]: 'low', 'agent.max_turns': 8, 'terminal.backend': 'docker' },
      personas: { Custom: 'Stay brief.' }, routes: { test: { enabled: true, cheap: 'demo' } } },
    save(data) { return this.saved = { ...data, revision: 'next' }; },
  };
}

test('composer pins and resets effort without writing Config, losing drafts or conflating Default with inheritance', async t => {
  const profile = profileFixture();
  profile.open = true;
  const original = structuredClone(profile.saved);
  const app = await mountChat(t, {}, undefined, profile);
  assert.ok(app.effort, 'missing composer effort');
  const change = value => act(async () => app.effort.props.onChange({ target: { value } }));
  assert.equal(app.effort.props.value, 'inherit');
  assert.equal(app.effort.props.title, 'Effort');
  const [inherited, pins] = react.Children.toArray(app.effort.props.children);
  assert.match(inherited.props.label, /profile default/i);
  assert.equal(inherited.props.children.props.children, 'low');
  assert.match(pins.props.label, /workspace/i);
  assert.deepEqual(react.Children.toArray(pins.props.children).map(option => option.props.value), ['', 'low', 'high']);
  await change('inherit');
  await change('ultra');
  assert.deepEqual(app.calls, []);
  await change('high');
  assert.deepEqual(app.calls, [['chat.effort', { id: 2, version: 4, effort: 'high' }]]);
  app.chat = { effort: 'high', pins: { effort: 'high' } };
  await app.show(2, 5);
  assert.equal(app.effort.props.value, 'high');
  assert.equal(app.effort.props.title, 'Effort');
  assert.equal(app[effort].value, 'low');
  assert.ok(!app.dirty.config);
  assert.equal(app['Message Devtonic'].props.value, 'my draft');
  await change('');
  assert.deepEqual(app.calls.at(-1), ['chat.effort', { id: 2, version: 5, effort: '' }]);
  assert.deepEqual(profile.saved, original);
  app.chat = { effort: '', pins: { effort: '' } };
  profile.saved = { ...original, revision: 'sibling', values: { ...original.values, [effort]: 'high' } };
  await app.show(2, 6);
  assert.equal(app[effort].value, 'high');
  assert.equal(app.effort.props.value, '');
  await change('inherit');
  assert.deepEqual(app.calls.at(-1), ['chat.effort', { id: 2, version: 6, effort: null }]);
});

test('composer does not bypass review, queue, turn, write or dirty Config locks', async t => {
  const profile = profileFixture();
  profile.open = true;
  const app = await mountChat(t, {}, undefined, profile);
  assert.ok(app.effort, 'missing composer effort');
  async function blocked(pending) {
    await app.show(2, 4, pending);
    assert.ok(app.effort.props.disabled);
    await act(async () => app.effort.props.onChange({ target: { value: 'high' } }));
    assert.deepEqual(app.calls, []);
  }
  await blocked(['paused']);
  app.locked = true;
  await blocked();
  app.locked = false;
  app.chat.busy = true;
  await blocked();
  app.chat.busy = false;
  app.writing.code = true;
  await blocked();
  app.writing.code = false;
  app.workers.runs = [run];
  await app.show(2, 4);
  assert.equal(app.effort.props.disabled, false, 'the worker already has its own effort snapshot');
  app.workers.runs = [];
  act(() => app['agent.max_turns'].onChange({ target: { value: '27' } }));
  await blocked();
  assert.match(app.effort.props.title, /Config/);
  profile.saved = { ...profile.saved, revision: 'newer' };
  await blocked();
  assert.equal(app['agent.max_turns'].value, 27);
  assert.ok(app.dirty.config);
});

test('effort sends one scoped change, reports host refusal without claiming the new value', async t => {
  const profile = profileFixture();
  const app = await mountChat(t, {}, undefined, profile);
  assert.ok(app.effort, 'missing composer effort');
  const change = () => app.effort.props.onChange({ target: { value: 'high' } });
  const reply = Promise.withResolvers();
  app.allow = reply.promise;
  await act(async () => {
    const first = change();
    const second = change();
    assert.ok(Object.values(app.writing).some(Boolean));
    reply.reject(Error('Workspace changed'));
    await Promise.all([first, second]);
  });
  assert.deepEqual(app.calls, [['chat.effort', { id: 2, version: 4, effort: 'high' }]]);
  assert.match(app.notices.at(-1), /Workspace changed/);
  assert.equal(app.effort.props.value, 'inherit');
  assert.ok(!Object.values(app.writing).some(Boolean));
});

test('model picker exposes workspace pins, separate chat overrides and independent resets', async t => {
  const app = await mountChat(t, { provider: 'custom', model: 'demo' });
  const picker = () => act(() => app['Choose model'].props.onClick());
  picker();
  assert.match(app.actions.apply.props.children, /workspace/i);
  assert.ok(!app.actions.save, 'the composer cannot write the profile');
  act(() => app['Model ID'].props.onChange({ target: { value: 'pinned' } }));
  await act(async () => app.click('apply'));
  const pins = { provider: 'custom', model: 'pinned' };
  assert.deepEqual(app.calls, [['chat.pinModel', { id: 2, version: 4, ...pins }]]);
  app.chat = { ...pins, pins };
  await app.show(2, 5);
  picker();
  assert.ok(app.actions['reset-model']);
  act(() => app['Model ID'].props.onChange({ target: { value: 'override' } }));
  await act(async () => app.click('chat-only'));
  assert.deepEqual(app.calls.at(-1), ['chat.route', { id: 2, version: 5, provider: 'custom', model: 'override' }]);
  app.chat = { ...app.chat, ownRoute: true, model: 'override' };
  await app.show(2, 6);
  picker();
  assert.ok(app.actions['reset-model'], 'workspace pin remains independently editable from a chat override');
  await act(async () => app.click('follow-model'));
  assert.deepEqual(app.calls.at(-1), ['chat.followModel', { id: 2, version: 6 }]);
  app.chat = { ...pins, pins };
  await app.show(2, 7);
  picker();
  await act(async () => app.click('reset-model'));
  assert.deepEqual(app.calls.at(-1), ['chat.resetModel', { id: 2, version: 7 }]);
  assert.equal(app['Message Devtonic'].props.value, 'my draft');
});

test('Config still saves the profile effort while a workspace keeps its own choice', async t => {
  const profile = profileFixture();
  profile.open = true;
  const app = await mountChat(t, {}, undefined, profile);
  app.chat = { pins: { effort: '' }, effort: '' };
  await app.show(2, 5);
  const before = structuredClone(profile.saved);
  act(() => app[effort].onChange({ target: { value: 'high' } }));
  await act(async () => app.controls['panel-body suite-config'].props.onSubmit({ preventDefault() {} }));
  assert.deepEqual(app.calls, [['config.save', { ...before, values: { ...before.values, [effort]: 'high' } }]]);
  await app.show(2, 6);
  assert.equal(app.effort.props.value, '');
  assert.equal(app[effort].value, 'high');
  assert.equal(app.effort.props.children[0].props.children.props.children, 'high');
});

test('chat follows growing content and a new turn, but preserves scrollback until the reader returns', async t => {
  const app = await mountChat(t);
  const log = app.controls['chat-scroll'];
  const grow = async (height, text) => {
    log.scrollHeight = height;
    app.chat = { ...app.chat, busy: true, messages: [{ who: 'system', text }] };
    await app.show(2, 5);
  };
  await grow(300, 'First message');
  assert.equal(log.scrollTop, 300);
  await grow(550, 'A longer message at the same index');
  assert.equal(log.scrollTop, 550);
  const content = app.controls['chat-log'];
  log.scrollHeight = 800;
  act(() => content.resized()); // delayed reflow, with no React or viewport change
  assert.equal(log.scrollTop, 800);
  const scroll = top => act(() => {
    log.scrollTop = top;
    log.props.onScroll({ currentTarget: log });
  });
  scroll(44);
  await grow(1000, 'Another reply');
  act(() => { content.resized(); log.resized(); });
  assert.equal(log.scrollTop, 44);
  scroll(960);
  log.scrollHeight = 1150;
  act(() => content.resized());
  assert.equal(log.scrollTop, 1150);
  scroll(50);
  app.chat.turn = 4;
  await app.show(2, 6);
  assert.equal(log.scrollTop, 1150);
});

test('a delayed scroll event during worker and activity growth keeps following; Latest resumes after reading', async t => {
  const app = await mountChat(t);
  const log = app.controls['chat-scroll'];
  const update = top => act(() => {
    log.scrollTop = top;
    log.props.onScroll({ currentTarget: log });
  });
  log.scrollHeight = 400;
  app.chat = { busy: true, messages: [{ who: 'worker', run: 'a', status: 'running', text: 'Launched' }] };
  await app.show(2, 5);
  assert.equal(log.scrollTop, 400);
  log.scrollHeight = 720;
  update(400); // The previous pin's scroll event arrives after layout, before ResizeObserver.
  act(() => app.controls['chat-log'].resized());
  assert.equal(log.scrollTop, 720, 'growth is not an intentional scroll away');
  assert.equal(app.actions['chat-latest'], undefined);
  log.scrollTop = 180; // A user scroll can also beat the event and the next render.
  log.scrollHeight = 940;
  app.chat.messages[0].text = 'Completed';
  await app.show(2, 6);
  assert.equal(log.scrollTop, 180);
  assert.ok(app.actions['chat-latest']);
  act(() => app.click('chat-latest'));
  assert.equal(log.scrollTop, 940);
  assert.equal(app.actions['chat-latest'], undefined);
  log.scrollHeight = 1100;
  app.chat.activity = ['Reviewing the latest changes'];
  await app.show(2, 7);
  assert.equal(log.scrollTop, 1100);
  update(100);
  log.clientHeight = 0;
  act(() => log.resized());
  log.clientHeight = 300;
  act(() => log.resized());
  assert.equal(log.scrollTop, 100, 'hiding the dock must preserve scrollback');
  app.chat.turn = 4;
  await app.show(2, 8);
  assert.equal(log.scrollTop, 1100);
  assert.equal(app.actions['chat-latest'], undefined);
});

async function readingChat(t) {
  const app = await mountChat(t);
  const log = app.controls['chat-scroll'];
  const scrolled = () => act(() => log.props.onScroll({ currentTarget: log }));
  log.clientHeight = 200;
  log.scrollHeight = 900;
  app.chat.busy = true;
  await app.show(2, 5);
  log.scrollTop = 500;
  scrolled();
  assert.ok(app.actions['chat-latest']);
  return { app, log, scrolled, content: app.controls['chat-log'] };
}

test('enlarging the dock into the bottom margin does not end scrollback', async t => {
  const { app, log, scrolled, content } = await readingChat(t);
  log.clientHeight = 388; // Only 12px remain, without moving the reader.
  act(() => log.resized());
  assert.equal(log.scrollTop, 500);
  scrolled(); // A late notification at the same position is not a return.
  assert.ok(app.actions['chat-latest']);
  log.scrollHeight += 100;
  act(() => content.resized());
  assert.equal(log.scrollTop, 500);
  log.scrollTop = log.scrollHeight - log.clientHeight;
  act(() => content.resized()); // Layout can beat the reader's scroll event.
  scrolled();
  assert.equal(app.actions['chat-latest'], undefined);
});

for (const order of ['before', 'after']) {
  test(`collapsing activity keeps scrollback when the clamped scroll fires ${order} resize`, async t => {
    const { app, log, scrolled, content } = await readingChat(t);
    act(() => app.controls['activity-head'].props.onClick());
    log.scrollHeight = 600;
    log.scrollTop = log.scrollHeight - log.clientHeight; // Browser clamps to the new end.
    if (order === 'before') scrolled();
    act(() => content.resized());
    if (order === 'after') scrolled();
    assert.ok(app.actions['chat-latest']);
    log.scrollHeight += 40;
    act(() => content.resized());
    assert.equal(log.scrollTop, 400);
    log.scrollTop = log.scrollHeight - log.clientHeight; // Still below the pre-clamp offset.
    scrolled();
    assert.equal(app.actions['chat-latest'], undefined);
  });
}

test('worker draft stays local and must be rebound after a chat change before review', async t => {
  const app = await mountChat(t, {}, []);
  const stage = n => app[`Stage ${n}`];
  act(() => stage(1).props.onChange({ target: { value: ' Inspect ' } }));
  act(() => app.click('add-stage'));
  act(() => stage(2).props.onChange({ target: { value: 'Verify' } }));
  const launch = app.actions['review-chain'];
  assert.ok(!launch.props.disabled);
  launch.focus();
  await app.show(1, 5);
  assert.notEqual(launch, app.actions['review-chain']);
  assert.ok(app.actions['review-chain'].props.disabled);
  await app.show(2, 6);
  assert.ok(app.actions['review-chain'].props.disabled);
  assert.equal(stage(1).props.value, ' Inspect ');
  act(() => app.click('bind-chain'));
  app.allow = false;
  await act(async () => app.click('review-chain'));
  assert.equal(stage(1).props.value, ' Inspect ');
  assert.deepEqual(app.calls, [['workers.start', { id: 2, version: 6, provider: 'custom', model: 'demo',
    steps: ['Inspect', 'Verify'] }]]);
});

test('a journal read failure preserves the dirty draft and binding but prevents either launch', async t => {
  const app = await mountChat(t, {}, []);
  const stage = app['Stage 1'];
  stage.focus();
  act(() => stage.props.onChange({ target: { value: 'Keep this step' } }));
  assert.equal(app.dirty.workers, true);
  for (const name of ['review-chain', 'review-queue']) assert.ok(!app.actions[name].props.disabled);
  app.workers = { runs: [], error: 'Cannot read worker records.' };
  await app.show(2, 4);
  assert.equal(app.active, stage);
  assert.equal(app.dirty.workers, true);
  assert.match(show(mod.exports.Workers, {}, { workers: app.workers }), /role="alert"[^>]*>Cannot read worker records\./);
  for (const name of ['review-chain', 'review-queue']) {
    assert.equal(app.actions[name].props.disabled, true);
    await act(async () => app.actions[name].props.onClick());
  }
  assert.deepEqual(app.calls, []);
  app.workers = { runs: [], error: '' };
  await app.show(2, 4);
  for (const name of ['review-chain', 'review-queue']) assert.ok(!app.actions[name].props.disabled);
  app.workers = { runs: [], error: 'Cannot read worker records.' };
  await app.show(2, 5);
  app.workers = { runs: [], error: '' };
  await app.show(2, 5);
  assert.equal(app['Stage 1'], stage);
  assert.equal(stage.props.value, 'Keep this step');
  assert.equal(app.dirty.workers, true);
  assert.ok(!app.actions['review-queue'].props.disabled);
  assert.equal(app.actions['review-chain'].props.disabled, true);
  act(() => app.click('bind-chain'));
  await act(async () => app.click('review-chain'));
  assert.deepEqual(app.calls, [['workers.start', { id: 2, version: 5, provider: 'custom', model: 'demo', steps: ['Keep this step'] }]]);
  assert.equal(app.dirty.workers, false);
});

test('worker actions pin pause and resume to the displayed revision but stop only to the run', async t => {
  const app = await mountChat(t, {}, [run]);
  await act(async () => app.click('pause-chain'));
  app.workers.runs = [{ ...run, revision: 8, status: 'pausing' }];
  await app.show(2, 4);
  await act(async () => app.click('resume-chain'));
  app.workers.runs = [{ ...run, revision: 9, status: 'paused' }];
  await app.show(2, 4);
  await act(async () => app.click('resume-chain'));
  await act(async () => app.click('stop-chain'));
  assert.deepEqual(app.calls, [['workers.pause', { run: run.id, revision: run.revision }],
    ['workers.resume', { run: run.id, revision: 8 }], ['workers.resume', { run: run.id, revision: 9 }],
    ['workers.stop', { run: run.id }]]);
});

test('a held pause survives activity but not a handoff or a missed pause/resume cycle', async t => {
  const app = await mountChat(t, {}, [{ ...run, results: [], revision: 6 }]);
  const pause = () => app.actions['pause-chain'];
  const first = pause();
  first.focus();
  app.workers.runs = [{ ...app.workers.runs[0], phase: 'Checking…', files: ['fixture.js'] }];
  await app.show(2, 4);
  assert.equal(pause(), first);
  assert.equal(app.active, first);
  for (const next of [run, { ...run, revision: 9 }]) {
    const held = pause();
    held.focus();
    app.workers.runs = [next];
    await app.show(2, 4);
    assert.notEqual(pause(), held);
    assert.equal(app.active, null);
  }
  assert.deepEqual(app.calls, []);
});

test('opening Workers does not select or run a project queue; review carries only the pinned destination', async t => {
  const app = await mountChat(t, {}, []);
  assert.deepEqual(app.calls, []);
  const button = app.actions['review-queue'];
  await act(async () => app.click('review-queue'));
  assert.deepEqual(app.calls, [['workers.queue', { id: 2, version: 4, provider: 'custom', model: 'demo' }]]);
  await app.show(1, 5);
  assert.notEqual(button, app.actions['review-queue']);
  assert.ok(app.actions['review-queue'].props.disabled);
});

test('an external gate only offers an explicit recheck or stop', async t => {
  const app = await mountChat(t, {}, [{ ...run, status: 'gate' }]);
  assert.deepEqual(app.calls, []);
  assert.equal(app.actions['pause-chain'], undefined);
  const held = app.actions['recheck-chain'];
  held.focus();
  app.workers.runs = [{ ...run, status: 'gate', revision: 9 }];
  await app.show(2, 4);
  assert.notEqual(app.actions['recheck-chain'], held);
  assert.equal(app.active, null);
  await act(async () => app.click('recheck-chain'));
  assert.deepEqual(app.calls, [['workers.resume', { run: run.id, revision: 9 }]]);
});

test('closing a turn-zero chat with no draft prompts only when it has a worker receipt', async t => {
  const app = await mountChat(t, {}, [run]);
  const prompts = [];
  app.confirm = async message => { prompts.push(message); return false; };
  app.chat = { turn: 0, contextPairs: 0, messages: [{ who: 'worker', run: run.id, status: 'starting', text: 'Dispatched.' }] };
  await app.show(3, 5);
  assert.equal(app['Message Devtonic'].props.value, '');
  await act(async () => app['Close chat'].props.onClick());
  assert.equal(prompts.length, 1);
  assert.match(prompts[0], /does not stop workers/i);
  assert.deepEqual(app.calls, []);
  app.chat = { turn: 0, contextPairs: 0, pendingWorkers: true, messages: [] };
  await app.show(3, 6);
  await act(async () => app['Close chat'].props.onClick());
  assert.equal(prompts.length, 2);
  assert.match(prompts[1], /does not stop workers/i);
  assert.deepEqual(app.calls, []);
  app.chat.pendingWorkers = false;
  await app.show(3, 7);
  await act(async () => app['Close chat'].props.onClick());
  assert.equal(prompts.length, 2);
  assert.deepEqual(app.calls, [['chat.close', { id: 3, version: 7 }]]);
});

test('phone changes leave the editor alone and never redirect Enter or drafts to another chat', async t => {
  const app = await mountChat(t);
  await app.show(3, 5);
  assert.equal(app.active, 'editor');
  window.dispatchEvent(new Event('studio:focus-chat'));
  assert.equal(app.active, app['Message Devtonic']);
  act(() => app.active.props.onChange({ target: { value: 'unfinished' } }));
  await app.show(2, 6);
  assert.equal(app.active, null);
  assert.equal(app['Message Devtonic'].props.value, 'my draft');
  app.Send.focus();
  await app.show(3, 7);
  assert.equal(app.active, null);
  assert.equal(app['Message Devtonic'].props.value, 'unfinished');
  assert.deepEqual(app.calls, []);
});

test('a held Space cannot follow Project tools to another chat or revision', async t => {
  const app = await mountChat(t);
  const tools = () => app['Project tools'];
  assert.equal(tools().props['aria-pressed'], true);
  tools().focus();
  await app.show(2, 4);
  assert.equal(app.active, tools());
  for (const [id, version] of [[1, 5], [1, 6], [3, 6]]) {
    const held = tools();
    held.focus();
    await app.show(id, version);
    assert.notEqual(tools(), held, 'the focused button must be retired before keyup');
    assert.equal(app.active, null);
    assert.equal(tools().props['aria-pressed'], false);
  }
  assert.deepEqual(app.calls, []);
  await act(async () => tools().props.onClick());
  assert.deepEqual(app.calls, [['chat.access', { id: 3, version: 6, enabled: true }]]);
});

test('chat changes retire header and composer actions but a revision does not interrupt typing', async t => {
  const app = await mountChat(t, { endpoint: '' });
  const labels = ['Close chat', 'New chat', 'Review saved context', 'Set up chat', 'Review files', 'Choose model'];
  const input = app['Message Devtonic'];
  const status = app.controls['chat-status'];
  input.focus();
  act(() => input.props.onChange({ target: { value: 'unfinished' } }));
  for (const [id, version] of [[2, 5], [1, 6]]) {
    const before = labels.map(label => app[label]);
    await app.show(id, version);
    if (id === 2) {
      assert.equal(app.active, input);
      assert.equal(app.controls['chat-status'], status);
      assert.equal(input.props.value, 'unfinished');
      app['Close chat'].focus();
    } else {
      assert.equal(app.active, null);
      assert.notEqual(app.controls['chat-status'], status, 'another chat must not inherit a scrolled-away access warning');
    }
    assert.deepEqual(labels.filter((label, i) => app[label] === before[i]), [], 'controls reused across scopes');
  }
  assert.deepEqual(app.calls, []);
  await act(async () => app['Review saved context'].props.onClick());
  assert.deepEqual(app.calls, [['chat.context', { id: 1, version: 6 }]]);
});

test('returning by phone does not autofocus a stale queue edit', async t => {
  const app = await mountChat(t);
  await app.show(2, 5, ['queued']);
  act(() => app['Edit queued prompt 1'].props.onClick());
  assert.equal(app.active.props.value, 'queued');
  await app.show(2, 6);
  app.active = 'editor';
  await app.show(1, 7);
  await app.show(2, 8);
  assert.equal(app.active, 'editor');
});

test('access settings, Workers, Skills & Tools and review shortcuts navigate without granting, sharing or sending', async t => {
  const app = await mountChat(t);
  for (const full of [true, false]) {
    app.access = { full, count: 2 };
    await app.show(2, 4);
    assert.ok(app.controls['access-settings']);
    act(() => app.controls['access-settings'].props.onClick());
  }
  act(() => app.controls['chat-workers'].props.onClick());
  const learning = app['Skills & Tools'];
  assert.ok(learning, 'missing library shortcut in desktop Chat');
  assert.match(learning.props.title, /Learn skills, tools & memory/);
  act(() => learning.props.onClick());
  app.locked = true;
  await app.show(2, 5);
  assert.equal(app['Review saved context'].props.disabled, true);
  assert.equal(app['Project tools'].props.disabled, true);
  assert.equal(app.Send.props.disabled, true);
  act(() => app.click('open-review'));
  act(() => app['Review files'].props.onClick());
  await act(async () => app['Message Devtonic'].props.onKeyDown({ key: 'Enter', nativeEvent: {}, preventDefault() {} }));
  assert.deepEqual(app.panels, ['settings', 'settings', 'workers', 'learning', 'review', 'review']);
  assert.match(app.notices.at(-1), /cancel the file review/);
  assert.deepEqual(app.calls, []);
});

test('a held queue action cannot follow a revision; explicit interrupt keeps the scoped route', async t => {
  const app = await mountChat(t);
  app.chat = { busy: true };
  await app.show(2, 5, ['one']);
  const held = app.controls['queue-add'];
  held.focus();
  await app.show(2, 6, ['one', 'two']);
  assert.notEqual(app.controls['queue-add'], held);
  assert.equal(app.active, null);
  assert.deepEqual(app.calls, []);
  await act(async () => app.controls['queue-interrupt'].props.onClick());
  assert.deepEqual(app.calls, [['chat.send', { id: 2, version: 6, provider: 'custom', model: 'demo', text: 'my draft', interrupt: true }]]);
  assert.equal(app['Message Devtonic'].props.value, '');
});

test('closing the last stale edit restores the message field, never another chat after a phone switch', async t => {
  const app = await mountChat(t);
  let frame;
  globalThis.requestAnimationFrame = callback => { frame = callback; };
  t.after(() => { delete globalThis.requestAnimationFrame; });
  for (const version of [5, 7]) {
    await app.show(2, version, ['queued']);
    act(() => app['Edit queued prompt 1'].props.onClick());
    await app.show(2, version + 1);
    assert.equal(app.controls['queue-save'].props.disabled, true);
    act(() => app.controls['queue-editor'].props.onKeyDown({ key: 'Escape', nativeEvent: {}, preventDefault() {}, stopPropagation() {} }));
    assert.equal(app.dirty.queue, false);
    if (version === 7) await app.show(1, 9);
    frame();
    assert.equal(app.active, version === 5 ? app['Message Devtonic'] : null);
  }
  assert.deepEqual(app.calls, []);
});

test('only successful local navigation focuses its own destination', async t => {
  const app = await mountChat(t);
  await act(async () => app.Conversation.props.onChange({ target: { value: '1' } }));
  await app.show(1, 5);
  assert.equal(app.active, app['Message Devtonic']);
  await act(async () => app['New chat'].props.onClick());
  await app.show(3, 6);
  assert.equal(app.active, app['Message Devtonic']);
  await act(async () => app['Close chat'].props.onClick());
  await app.show(2, 7);
  assert.equal(app.active, app['Message Devtonic']);
  app.allow = false;
  await act(async () => app['New chat'].props.onClick());
  await app.show(1, 8);
  assert.equal(app.active, null);
  assert.deepEqual(app.calls.map(([name]) => name), ['chat.select', 'chat.new', 'chat.close', 'chat.new']);
});

test('a late local acknowledgement cannot refocus a subsequent phone selection', async t => {
  const app = await mountChat(t);
  const reply = Promise.withResolvers();
  app.allow = reply.promise;
  act(() => { app['New chat'].props.onClick(); });
  await app.show(3, 5);
  await app.show(1, 6);
  await act(async () => reply.resolve(true));
  assert.equal(app.active, 'editor');
});

for (const [change, id, version] of [['phone switch', 1, 5], ['new revision', 2, 5], ['different chat ID', 3, 4]]) {
  test(`a ${change} retires setup without rendering the old model draft even once`, async t => {
    const app = await mountChat(t, { keys: ['example'] });
    app.openSetup({ provider: 'example', model: 'draft' });
    act(() => app.click('next'));
    assert.equal(app['Model ID'].props.value, 'draft');
    assert.ok(app.actions.apply && app.actions.save);
    app.steps.length = 0;
    await app.show(id, version);
    assert.deepEqual(app.steps, []);
    assert.equal(app.dialog, null);
    assert.deepEqual(app.calls, []);
  });
}

test('a delayed apply acknowledgement cannot close a fresh setup dialog', async t => {
  const app = await mountChat(t, { keys: ['example'] });
  app.openSetup({ provider: 'example', model: 'draft' });
  act(() => app.click('next'));
  const reply = Promise.withResolvers();
  app.allow = reply.promise;
  act(() => { app.click('apply'); });
  assert.deepEqual(app.calls, [['chat.pinModel', { id: 2, version: 4, provider: 'example', model: 'draft' }]]);
  await app.show(2, 5);
  app.openSetup();
  const fresh = app.dialog;
  await act(async () => reply.resolve(true));
  assert.ok(fresh && app.dialog === fresh);
  assert.equal(app.dialog.props['data-step'], 0);
});

test('first-run setup starts over on a phone switch and saves only after the new connection snapshot', async t => {
  const app = await mountChat(t, { firstRun: true });
  act(() => app.click('key'));
  await app.show(3, 5);
  assert.equal(app.dialog.props['data-step'], 0);
  act(() => app.click('codex'));
  await act(async () => app.click('connect'));
  assert.ok(app.actions.save.props.disabled);
  app.setup.codex = true;
  await app.show(3, 5);
  assert.equal(app.actions.apply, undefined);
  await act(async () => app.click('save'));
  assert.equal(app.dialog, null);
  assert.deepEqual(app.calls, [['setup.codex', undefined], ['setup.save',
    { id: 3, version: 5, provider: 'openai-codex', model: 'beta', endpoint: '' }]]);
});

test('first-run manual local setup saves its endpoint and completes on the route revision', async t => {
  const app = await mountChat(t, { firstRun: true, endpoint: '' });
  await act(async () => app.click('local'));
  act(() => app.click('manual'));
  const endpoint = 'http://127.0.0.1:9090/v1';
  act(() => app['Local endpoint'].props.onChange({ target: { value: endpoint } }));
  act(() => app.click('next'));
  act(() => app['Model ID'].props.onChange({ target: { value: 'suite-loopback' } }));
  const saved = Promise.withResolvers();
  app.allow = saved.promise;
  act(() => { app.click('save'); });
  app.setup = { firstRun: false, endpoint };
  await app.show(2, 5);
  await act(async () => saved.resolve(true));
  assert.equal(app.dialog, null);
  assert.deepEqual(app.calls, [['setup.save', { id: 2, version: 4, provider: 'custom', model: 'suite-loopback', endpoint }]]);
});

test('adding a key can pin the requested model without saving a new profile default', async t => {
  const app = await mountChat(t);
  app.openSetup({ provider: 'example', model: 'requested' });
  await act(async () => app.click('add-key'));
  assert.ok(app.actions.save.props.disabled);
  app.setup.keys = ['example'];
  await app.show(2, 4);
  await act(async () => app.click('apply'));
  assert.equal(app.dialog, null);
  assert.deepEqual(app.calls, [['setup.key', { provider: 'example' }], ['chat.pinModel',
    { id: 2, version: 4, provider: 'example', model: 'requested' }]]);
});
