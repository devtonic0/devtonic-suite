import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { compileFunction } from 'node:vm';
import { fileURLToPath } from 'node:url';
import { buildSync } from 'esbuild';
import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import { defaultLayout, restoreLayout, visiblePanels } from '../dock-layout.mjs';

// Exercise the panel registered in the actual dock, with controlled native replies.
const directory = fileURLToPath(new URL('../', import.meta.url));
const bundle = buildSync({ stdin: { resolveDir: directory, loader: 'jsx', contents:
  readFileSync(directory + 'App.jsx', 'utf8') + '\nexport { TABS, StudioContext };' },
  platform: 'node', bundle: true, packages: 'external', write: false, loader: { '.css': 'empty', '.png': 'empty' } });
const load = compileFunction(bundle.outputFiles[0].text, ['module', 'require', 'window']);
const require = createRequire(import.meta.url);
const react = require('react');
const empty = { revision: 'one', enabled: false, globalEnabled: false, autoReview: true, entries: [] };
const fields = { kind: 'skill', scope: 'project', name: 'ship-check', description: 'Check the release',
  content: '# Checks\n\tCheck the notes. <img src=x>', enabled: true };
const skill = { ...fields, origin: 'agent', updated: 1793661000 };
const initial = { ...empty, entries: [skill] };

async function mount(t, data = initial, project = 'Demo', visible = true) {
  globalThis.window = Object.assign(new EventTarget(), { HTMLIFrameElement: class {}, navigator: { userAgent: 'Suite' } });
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  const root = createRoot(Object.assign(new EventTarget(), { nodeType: 1, tagName: 'DIV', ownerDocument: new EventTarget() }));
  t.after(() => { act(() => root.unmount()); delete globalThis.window; delete globalThis.IS_REACT_ACT_ENVIRONMENT; });
  const nodes = new Set();
  const Control = react.forwardRef((props, ref) => {
    react.useLayoutEffect(() => { nodes.add(props); return () => nodes.delete(props); });
    react.useImperativeHandle(ref, () => ({ focus() {} }), []);
    return react.Children.toArray(props.children).filter(react.isValidElement);
  });
  const client = { ...react, createElement: (type, ...args) => createElement(typeof type === 'string' ? Control : type, ...args) };
  const mod = {};
  load(mod, id => id === 'react' ? client : id === 'lucide-react' ? new Proxy({}, { get: () => () => null }) : require(id), window);
  const { StudioContext, TABS } = mod.exports;
  assert.ok(TABS.learning, 'missing learning panel in App dock');
  const app = { tabs: TABS, reply: data, calls: [], guards: [], prompts: [], allow: true, visible,
    state: { project, epoch: 1, setup: { profile: 'sample' }, chat: { busy: false, pending: [], turn: 1 },
      workers: { runs: [] }, review: { locked: false } } };
  const value = { state: app.state, writing: {}, pick() { app.picked = true; },
    markDirty(id, dirty) { if (id === 'learning') app.dirty = dirty; },
    markWriting(id, writing) { app.guards.push([id, writing]); },
    async confirm(text) { app.prompts.push(text); return app.allow; },
    async call(...args) { app.calls.push(args); return typeof app.reply === 'function' ? app.reply() : app.reply; } };
  app.show = () => act(async () => { root.render(createElement(StudioContext.Provider,
    { value: { ...value, visible: app.visible ? ['learning'] : [] } }, TABS.learning.content.props.children)); });
  app.close = () => act(() => { window.dispatchEvent(new CustomEvent('studio:tab-closed', { detail: 'learning' })); });
  app.find = name => [...nodes].find(p => p['aria-label'] === name || p['data-action'] === name);
  app.get = name => { const props = app.find(name); assert.ok(props, `Missing ${name}`); return props; };
  app.text = () => [...nodes].flatMap(p => react.Children.toArray(p.children)).filter(v => typeof v === 'string').join(' ');
  app.click = name => act(async () => {
    const p = app.get(name);
    assert.ok(!p.disabled, `${name} disabled`);
    p.onClick();
  });
  app.change = (name, next) => act(() => {
    const p = app.get(name);
    assert.ok(!p.disabled && !p.readOnly, `${name} locked`);
    p.onChange({ target: { value: next } });
  });
  app.submit = () => act(async () => { app.get('Entry editor').onSubmit({ preventDefault() {} }); });
  await app.show();
  return app;
}

test('Skills & Tools restores as a guarded dock tab and opens a folder without reading a library first', async t => {
  const app = await mount(t, empty, '');
  const tab = app.tabs.learning;
  assert.equal(tab.label, 'Skills & Tools');
  assert.equal(tab.closable, false);
  assert.equal(tab.title.type, app.tabs.config.title.type);
  const layout = defaultLayout(['learning']);
  layout.dockbox.children[1].activeId = 'learning';
  assert.deepEqual(visiblePanels(restoreLayout(JSON.stringify(layout), Object.keys(app.tabs))), ['chat', 'learning']);
  await app.click('Open folder');
  assert.equal(app.picked, true);
  assert.deepEqual(app.calls, []);
});

test('each opt-in uses the last returned revision; review can be turned off before enabling learning', async t => {
  const app = await mount(t, empty);
  assert.deepEqual(app.calls, [['library.read', {}]]);
  const values = { enabled: false, globalEnabled: false, autoReview: true };
  const controls = { autoReview: 'Automatic review', enabled: 'Enable learning', globalEnabled: 'Share global entries' };
  assert.match(app.text(), /desktop-launched workers/i);
  assert.match(app.text(), /one extra billed model call/i);
  assert.match(app.text(), /opted.in projects/i);
  let revision = empty.revision;
  for (const [field, name] of Object.entries(controls)) {
    assert.equal(app.get(name)['aria-checked'], values[field]);
    values[field] = !values[field];
    app.reply = { ...empty, ...values, revision: field };
    await app.click(name);
    assert.deepEqual(app.calls.at(-1), ['library.configure', { revision, ...values }]);
    assert.equal(app.get(name)['aria-checked'], values[field]);
    revision = field;
  }
  assert.equal(app.calls.length, 4);
});

test('create while off, preserve the exact command, guard one write and display the native read-back', async t => {
  const app = await mount(t, empty);
  const tool = { ...fields, kind: 'tool', name: 'check_ui', content: 'node scripts/check.mjs\n\t' };
  await app.click('New entry');
  assert.equal(app.get('Kind').value, 'skill');
  assert.match(app.text(), /Markdown/);
  for (const key of ['kind', 'name', 'description', 'content']) app.change(key[0].toUpperCase() + key.slice(1), tool[key]);
  assert.match(app.text(), /project permissions/i);
  assert.match(app.text(), /never runs/i);
  assert.equal(app.dirty, true);
  const pending = Promise.withResolvers();
  app.reply = pending.promise;
  const held = app.get('Entry editor').onSubmit;
  await app.submit();
  act(() => { held({ preventDefault() {} }); });
  assert.ok(app.get('Save entry').disabled);
  assert.deepEqual(app.calls, [['library.read', {}], ['library.save', { revision: 'one', ...tool }]]);
  assert.deepEqual(app.guards, [['learning', true]]);
  const saved = { ...empty, revision: 'two', entries: [{ ...tool, updated: skill.updated, origin: 'user' }, skill] };
  await act(async () => pending.resolve(saved));
  assert.deepEqual(app.guards, [['learning', true], ['learning', false]]);
  assert.equal(app.dirty, false);
  assert.match(app.text(), /ship-check/);
  assert.match(app.text(), /check_ui/);
  assert.ok(!app.find('Run'));
  app.reply = { ...saved, revision: 'three', entries: [{ ...saved.entries[0], enabled: false }] };
  if (!app.find('Disable')) await app.click('Project tool check_ui');
  await app.click('Disable');
  assert.deepEqual(app.calls.at(-1), ['library.save', { revision: 'two', ...tool, enabled: false }]);
  assert.doesNotMatch(app.text(), /ship-check/);
  assert.ok(app.find('Enable'));
  await app.click('Refresh library');
  assert.deepEqual(app.calls.at(-1), ['library.read', {}]);
  assert.match(app.text(), /Disabled/);
});

test('fixed identities, Unicode limits and collisions are checked before submitting a draft', async t => {
  const app = await mount(t);
  await app.click('New entry');
  app.change('Name', skill.name);
  app.change('Description', 'x'.repeat(160));
  app.change('Content', 'x'.repeat(16000));
  assert.match(app.text(), /already exists/i);
  assert.ok(app.get('Save entry').disabled);
  for (const name of ['Ship', '-bad', 'space here', 'x'.repeat(65)]) {
    app.change('Name', name);
    assert.ok(app.get('Save entry').disabled);
  }
  app.change('Name', '1' + '_'.repeat(63));
  assert.ok(!app.get('Save entry').disabled);
  for (const desc of [' ', 'two\nlines', 'a'.repeat(161)]) {
    app.change('Description', desc);
    assert.ok(app.get('Save entry').disabled);
  }
  app.change('Description', 'Valid');
  for (const [kind, limit] of [['skill', 16000], ['memory', 1000], ['tool', 4096]]) {
    app.change('Kind', kind);
    app.change('Content', '𐐀'.repeat(limit));
    assert.ok(!app.get('Save entry').disabled);
    for (const text of ['\t \n', 'a\0b', 'a'.repeat(limit + 1)]) {
      app.change('Content', text);
      assert.ok(app.get('Save entry').disabled);
      await app.submit();
    }
  }
  assert.deepEqual(app.calls, [['library.read', {}]]);
});

test('a stale save retains the original dirty draft through a refresh, never rebases or retries', async t => {
  const app = await mount(t);
  await app.click('Project skill ship-check');
  assert.ok(app.text().includes(skill.content));
  assert.match(app.text(), /Agent/);
  await app.click('Edit');
  for (const key of ['Kind', 'Scope', 'Name']) assert.ok(app.get(key).disabled || app.get(key).readOnly);
  app.change('Content', 'Important draft');
  app.reply = () => { throw Error('Library changed in another window.'); };
  await app.submit();
  assert.match(app.text(), /Library changed in another window/);
  assert.equal(app.get('Content').value, 'Important draft');
  assert.equal(app.dirty, true);
  assert.deepEqual(app.guards.at(-1), ['learning', false]);
  assert.deepEqual(app.calls.at(-1), ['library.save', { revision: 'one', ...fields, content: 'Important draft' }]);
  const latest = { ...initial, revision: 'two', entries: [{ ...skill, content: 'Other edits' }] };
  app.reply = latest;
  await app.click('Refresh library');
  assert.equal(app.get('Content').value, 'Important draft');
  assert.ok(app.get('Save entry').disabled);
  await app.submit();
  assert.equal(app.calls.length, 3);
  app.allow = false;
  await app.click('Cancel');
  assert.equal(app.get('Content').value, 'Important draft');
  app.allow = true;
  await app.click('Cancel');
  assert.equal(app.dirty, false);
  assert.match(app.text(), /Other edits/);
});

test('an incomplete or mismatched write read-back is not success, even if the identity matches', async t => {
  const app = await mount(t);
  await app.click('Project skill ship-check');
  await app.click('Edit');
  app.change('Content', 'Local edit');
  for (const reply of [initial, { ...initial, revision: undefined, entries: [{ ...skill, content: 'Local edit' }] }]) {
    app.reply = reply;
    await app.submit();
    assert.equal(app.dirty, true);
    assert.equal(app.get('Content').value, 'Local edit');
    assert.match(app.text(), /Could not verify/);
    assert.deepEqual(app.guards.at(-1), ['learning', false]);
  }
  assert.equal(app.calls.length, 3);
});

test('worker activity during a save coalesces into one fresh read, never a second write', async t => {
  const app = await mount(t, empty);
  const pending = Promise.withResolvers();
  app.reply = pending.promise;
  await app.click('Enable learning');
  app.state.workers.runs = [{ id: 'new', status: 'running', results: [] }];
  await app.show();
  app.state.workers.runs[0].status = 'done';
  await app.show();
  assert.equal(app.calls.length, 2);
  app.reply = { ...initial, enabled: true, revision: 'three' };
  await act(async () => pending.resolve({ ...empty, enabled: true, revision: 'two' }));
  assert.deepEqual(app.calls.map(([name]) => name), ['library.read', 'library.configure', 'library.read']);
  assert.match(app.text(), /ship-check/);
});

test('filter locally, copy only to a free identity and confirm the exact deletion', async t => {
  const memory = { ...skill, kind: 'memory', name: 'defaults', description: 'Preferred settings', content: 'Metric', origin: 'review' };
  const app = await mount(t, { ...initial, entries: [skill, memory] });
  app.change('Search entries', 'MeTriC');
  assert.doesNotMatch(app.text(), /ship-check/);
  assert.match(app.text(), /defaults/);
  await app.click('Skills');
  assert.match(app.text(), /No matching entries/);
  app.change('Search entries', '');
  await app.click('Project skill ship-check');
  const global = { ...skill, scope: 'global' };
  app.reply = { ...initial, revision: 'two', entries: [skill, global, memory] };
  await app.click('Copy to global');
  assert.deepEqual(app.calls, [['library.read', {}], ['library.save', { revision: 'one', ...fields, scope: 'global' }]]);
  assert.match(app.text(), /Copied.*ship-check.*global/i);
  app.change('Filter by scope', 'global');
  assert.ok(!app.find('Project skill ship-check'));
  if (!app.find('Copy to project')) await app.click('Global skill ship-check');
  assert.ok(app.get('Copy to project').disabled);
  app.allow = false;
  await app.click('Delete');
  assert.match(app.prompts.at(-1), /global.*skill.*ship-check/i);
  assert.equal(app.calls.length, 2);
  app.allow = true;
  app.reply = { ...initial, revision: 'three' };
  await app.click('Delete');
  assert.deepEqual(app.calls.at(-1), ['library.remove', { revision: 'two', scope: 'global', kind: 'skill', name: 'ship-check' }]);
  assert.ok(!app.find('Global skill ship-check'));
});

test('only visible panels refresh after chats and workers; late reads and closed tabs are retired', async t => {
  const app = await mount(t, initial, 'Demo', false);
  assert.deepEqual(app.calls, []);
  app.visible = true;
  await app.show();
  const late = Promise.withResolvers();
  app.reply = late.promise;
  await app.click('Refresh library');
  app.visible = false;
  app.state.chat.turn++;
  await app.show();
  assert.equal(app.calls.length, 2);
  app.reply = empty;
  app.visible = true;
  await app.show();
  await act(async () => late.resolve(initial));
  assert.doesNotMatch(app.text(), /ship-check/);
  app.reply = { ...initial, revision: 'two' };
  app.state.chat.turn++;
  await app.show();
  assert.match(app.text(), /ship-check/);
  await app.click('Project skill ship-check');
  await app.click('Edit');
  app.change('Description', 'Keep me');
  app.state.workers.runs = [{ id: 'new', status: 'done', ended: 123, results: ['done'] }];
  await app.show();
  assert.equal(app.calls.length, 5);
  assert.equal(app.get('Description').value, 'Keep me');
  const pending = Promise.withResolvers();
  app.reply = pending.promise;
  await app.click('Refresh library');
  app.close();
  await act(async () => pending.resolve(initial));
  assert.equal(app.dirty, false);
  assert.ok(!app.find('Entry editor'));
  assert.doesNotMatch(app.text(), /ship-check/);
});

test('an old confirmation or reply cannot write into the next project, even with the same folder label', async t => {
  const app = await mount(t);
  await app.click('Project skill ship-check');
  const answer = Promise.withResolvers();
  app.allow = answer.promise;
  await app.click('Delete');
  app.state.epoch++;
  app.reply = empty;
  await app.show();
  await act(async () => answer.resolve(true));
  assert.deepEqual(app.calls, [['library.read', {}], ['library.read', {}]]);
  assert.doesNotMatch(app.text(), /ship-check/);
  const pending = Promise.withResolvers();
  app.reply = pending.promise;
  await app.click('Enable learning');
  app.state.epoch++;
  app.reply = empty;
  await app.show();
  await act(async () => pending.resolve({ ...initial, enabled: true }));
  assert.doesNotMatch(app.text(), /ship-check/);
  assert.equal(app.get('Enable learning')['aria-checked'], false);
});
