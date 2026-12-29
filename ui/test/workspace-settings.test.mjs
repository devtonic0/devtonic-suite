import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { compileFunction } from 'node:vm';
import { fileURLToPath } from 'node:url';
import { buildSync } from 'esbuild';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { appearanceDefaults, createWorkspaceSettings } from '../workspace-settings.mjs';

const defaults = { uiScale: 100, fontSize: 12.5, tabSize: 4, indentSize: 2, wrap: false, lineNumbers: true };

test('workspace preferences round-trip only bounded UI values; appearance reset leaves behavior and other keys alone', t => {
  const data = new Map([['suite.layout', 'untouched'], ['suite.workspace', JSON.stringify({
    uiScale: 71, diffPollSec: 31, mapDepth: -1, fontSize: '12', tabSize: 1.5, indentSize: 0, wrap: 'true', lineNumbers: 0,
  })]]);
  globalThis.localStorage = { getItem: key => data.get(key), setItem: (key, value) => data.set(key, value) };
  t.after(() => { delete globalThis.localStorage; });
  const store = createWorkspaceSettings();
  assert.deepEqual(store.getSnapshot(), { ...defaults, diffPollSec: 8, mapDepth: 6, scaleFailed: false });
  const values = { uiScale: 160, diffPollSec: 3, mapDepth: 9, fontSize: 17.5, tabSize: 8, indentSize: 4, wrap: true, lineNumbers: false };
  store.update({ ...values, project: 'not a preference', recent: ['example.txt'], scaleFailed: true });
  assert.deepEqual(JSON.parse(data.get('suite.workspace')), values);
  const restored = createWorkspaceSettings();
  assert.deepEqual(restored.getSnapshot(), { ...values, scaleFailed: false });
  restored.update(appearanceDefaults);
  assert.deepEqual(JSON.parse(data.get('suite.workspace')), { ...defaults, diffPollSec: 3, mapDepth: 9 });
  assert.equal(data.get('suite.layout'), 'untouched');
  assert.equal(data.size, 2);
});

test('corrupt or disabled storage does not prevent isolated, reactive in-memory settings', () => {
  const store = createWorkspaceSettings(() => '{');
  const other = createWorkspaceSettings();
  const changes = [];
  const unsubscribe = store.subscribe(() => changes.push(store.getSnapshot().diffPollSec));
  const before = store.getSnapshot();
  store.update({ diffPollSec: 8 });
  assert.equal(store.getSnapshot(), before);
  store.update({ diffPollSec: 30 });
  unsubscribe();
  store.update({ diffPollSec: 4 });
  assert.deepEqual(changes, [30]);
  assert.equal(other.getSnapshot().diffPollSec, 8);
  other.update({ wrap: true });
  assert.equal(other.getSnapshot().wrap, true);
});

test('native scale is applied on mount and immediately on changes only; ignore obsolete replies and unsubscribe', async () => {
  const store = createWorkspaceSettings(() => '{"uiScale":115}');
  const calls = [], pending = [];
  const unbind = store.bindScale((...args) => {
    calls.push(args);
    const request = Promise.withResolvers();
    pending.push(request);
    return request.promise;
  });
  store.update({ uiScale: 70 });
  store.update({ fontSize: 19 });
  store.update({ uiScale: 160 });
  assert.deepEqual(calls, [115, 70, 160].map(percent => ['ui.scale', { percent }]));
  pending[2].resolve(true);
  pending[1].reject(Error('Old project'));
  await Promise.resolve();
  assert.equal(store.getSnapshot().scaleFailed, false);
  store.update({ uiScale: 125 });
  pending[3].resolve(false);
  await Promise.resolve();
  assert.equal(store.getSnapshot().scaleFailed, true);
  unbind();
  pending[0].resolve(true);
  store.update({ uiScale: 120 });
  await Promise.resolve();
  assert.equal(calls.length, 4);
});

const require = createRequire(import.meta.url);
function renderer(contents) {
  const bundle = buildSync({ stdin: { resolveDir: fileURLToPath(new URL('../', import.meta.url)), contents },
    bundle: true, platform: 'node', packages: 'external', loader: { '.css': 'empty' }, write: false, logLevel: 'silent' });
  const mod = {};
  compileFunction(bundle.outputFiles[0].text, ['module', 'require'])(mod, require);
  return mod.exports;
}

test('Settings exposes bounded controls even while chat is busy, with project-only actions disabled without a project', () => {
  const { StudioContext, WorkspaceSettings, useWorkspaceScale, workspace } = renderer(`
    export { StudioContext } from './bridge.js';
    export { workspace } from './workspace-settings.mjs';
    export { default as WorkspaceSettings, useWorkspaceScale } from './WorkspaceSettings.jsx';`);
  assert.equal(typeof useWorkspaceScale, 'function');
  workspace.update({ tabSize: 1, indentSize: 1 });
  const value = { theme: 'dark', state: { project: '', chat: { busy: true } } };
  const html = renderToStaticMarkup(createElement(StudioContext.Provider, { value }, createElement(WorkspaceSettings)));
  assert.match(html, /aria-label="UI scale"[^>]*min="70" max="160" step="5"[^>]*value="100"/);
  assert.match(html, /aria-label="Git refresh interval"[^>]*min="3" max="30"/);
  assert.match(html, /aria-label="Map search depth"[^>]*min="3" max="9"/);
  assert.ok(html.includes('aria-valuetext="1 column"') && html.includes('aria-valuetext="1 space"'));
  assert.match(html, /<button[^>]*disabled[^>]*>Clear recent files/);
  for (const label of ['Switch to light theme', 'Font size', 'Tab size', 'Indent size', 'Wrap lines', 'Line numbers',
    'Reset layout', 'Restore appearance defaults']) assert.ok(html.includes(label), label);
});

test('reconfiguring editor preferences preserves the document, selection, dirty edit and undo history', () => {
  const { editorOptions } = renderer(`export { editorOptions } from './Code.jsx';`);
  const { Compartment, EditorState } = require('@codemirror/state');
  const { history, undo } = require('@codemirror/commands');
  const { getIndentUnit } = require('@codemirror/language');
  const preferences = new Compartment();
  let state = EditorState.create({ doc: 'initial', extensions: [history(), preferences.of(editorOptions(defaults))] });
  state = state.update({ changes: { from: 7, insert: ' edit' }, selection: { anchor: 12 } }).state;
  const edited = state.doc;
  state = state.update({ effects: preferences.reconfigure(editorOptions({
    ...defaults, tabSize: 8, indentSize: 4, wrap: true, lineNumbers: false,
  })) }).state;
  assert.equal(state.doc, edited);
  assert.equal(state.selection.main.head, 12);
  assert.equal(state.tabSize, 8);
  assert.equal(getIndentUnit(state), 4);
  assert.ok(undo({ state, dispatch: transaction => { state = transaction.state; } }));
  assert.equal(state.doc.toString(), 'initial');
  assert.equal(state.tabSize, 8);
});

test('Git schedules one refresh only while a manually loaded, visible, ready list is idle and Chat is busy', t => {
  const { scheduleGitPoll } = renderer(`export { scheduleGitPoll } from './Git.jsx';`);
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const ready = { manual: true, visible: true, busy: true, status: 'ready', seconds: 3 };
  let count = 0;
  const refresh = () => count++;
  for (const excluded of [{ manual: false }, { visible: false }, { busy: false }, { status: 'failed' },
    { status: 'no-repo' }, { chosen: { path: 'demo' } }, { reading: true }]) {
    scheduleGitPoll({ ...ready, ...excluded }, refresh);
  }
  const stop = scheduleGitPoll(ready, refresh);
  t.mock.timers.tick(2999);
  stop();
  scheduleGitPoll({ ...ready, seconds: 30 }, refresh);
  t.mock.timers.tick(29999);
  assert.equal(count, 0);
  t.mock.timers.tick(1);
  t.mock.timers.tick(60000);
  assert.equal(count, 1);
});

const folder = path => ({ path, name: path.split('/').at(-1), folder: true });
const leaf = path => ({ ...folder(path), folder: false });

test('explicit Map search uses only child listings, includes the chosen depth, and reuses an expanded branch', async () => {
  const { searchSubfolders, mapView } = await import('../map-model.mjs');
  const entries = [folder('src'), leaf('demo.md')];
  const branch = { path: 'src', entries: [folder('src/a'), leaf('src/demo.js')] };
  const calls = [];
  const request = async (action, { path }) => {
    calls.push([action, path]);
    return { entries: [folder(path + '/next'), leaf(path + '/demo.js')] };
  };
  const args = { entries, branch, depth: 3, query: 'Demo' };
  const signal = new AbortController().signal;
  const scan = await searchSubfolders(request, args, signal);
  assert.deepEqual(calls, [['files.list', 'src/a']]);
  const view = mapView(entries, { expanded: 'src', query: args.query }, branch.entries, scan.matches);
  assert.deepEqual(view.nodes.map(item => item.path), ['demo.md', 'src/demo.js', 'src/a/demo.js']);
  assert.equal(scan.limited, false);
  await searchSubfolders(request, { ...args, depth: 4, query: 'a\\next' }, signal);
  assert.deepEqual(calls.at(-1), ['files.list', 'src/a/next']);
});

test('Map does no work for an empty query, caps breadth and hits, and abandons an in-flight listing on cancellation', async () => {
  const { searchSubfolders } = await import('../map-model.mjs');
  const args = { entries: Array.from({ length: 500 }, (_, i) => folder(`src${i}`)), query: 'test', depth: 9 };
  const controller = new AbortController();
  const calls = [];
  const request = async (action, { path }) => { calls.push(path); return { entries: [] }; };
  await searchSubfolders(request, { ...args, query: '  ' }, controller.signal);
  assert.equal(calls.length, 0);
  assert.equal((await searchSubfolders(request, args, controller.signal)).limited, true);
  assert.equal(calls.length, 32);
  const hits = await searchSubfolders(async () => ({ entries: args.entries.map(item => leaf(`src0/test${item.name}`)) }), args, controller.signal);
  assert.equal(hits.matches.length, 120);
  assert.equal(hits.limited, true);
  const pending = Promise.withResolvers();
  let reads = 0;
  const search = searchSubfolders(() => { reads++; return pending.promise; }, args, controller.signal);
  controller.abort();
  pending.resolve({ entries: [leaf('src0/test.js')] });
  assert.equal(await search, null);
  assert.equal(reads, 1);
});
