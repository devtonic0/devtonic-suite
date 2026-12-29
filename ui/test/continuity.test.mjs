import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { createRequire } from 'node:module';
import { compileFunction } from 'node:vm';
import { fileURLToPath } from 'node:url';
import { buildSync } from 'esbuild';
import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import { renderToStaticMarkup } from 'react-dom/server';

const directory = fileURLToPath(new URL('../', import.meta.url));
const bundle = buildSync({ stdin: { resolveDir: directory, contents: `export { StudioContext } from './bridge.js';
  export { default as Mission, projectBrief, noteState, useMission } from './Mission.jsx';
  export { Notes } from './Panels.jsx';
  export { default as Tasks } from './Tasks.jsx';
  export { default as History, HistoryMessages, HistorySettings } from './History.jsx';` },
  platform: 'node', bundle: true, write: false, packages: 'external', loader: { '.css': 'empty' } });
const mod = {};
const require = createRequire(import.meta.url);
const react = require('react');
const serverReact = { ...react, useLayoutEffect: react.useEffect };
compileFunction(bundle.outputFiles[0].text, ['module', 'require'])(mod, id => id === 'react' ? serverReact : require(id));
const { StudioContext, Mission, projectBrief, noteState, useMission, Notes, Tasks, History, HistoryMessages, HistorySettings } = mod.exports;
const doc = { source: 'devtonic.config.json', notes: 'private note', notesRevision: 'a', phasesRevision: 'first', count: 2, done: 1,
  phases: [{ index: 0, name: 'Build', status: 'active' }, { index: 1, name: 'Ship', status: 'pending' }],
  layers: [{ name: 'Tools', items: [{ name: 'Workspace', refs: [{ file: 'ui/App.jsx', line: 42 }] }] }],
  features: [{ name: 'Chat', desc: '<img src=x>', flow: [{ title: 'Connect' }] }], upNext: ['Test'] };
const render = (component, value = {}, props = {}) => renderToStaticMarkup(createElement(StudioContext.Provider,
  { value: { state: { project: 'Work', review: {} }, dirty: {}, writing: {}, ...value } }, createElement(component, props)));

// Mount the app-owned hook independently of the dock. The probe renders no DOM.
async function mountMission(t) {
  globalThis.window = Object.assign(new EventTarget(), { HTMLIFrameElement: class {} });
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  const root = createRoot(Object.assign(new EventTarget(), { nodeType: 1, tagName: 'DIV', ownerDocument: new EventTarget() }));
  t.after(() => {
    act(() => root.unmount());
    delete globalThis.window;
    delete globalThis.IS_REACT_ACT_ENVIRONMENT;
  });
  const app = { next: doc, dirty: {}, calls: [], notices: [], approve: true };
  const call = (...args) => { app.calls.push(args); return app.next; };
  const markDirty = (id, dirty) => { app.dirty[id] = dirty; };
  const confirm = async () => app.approve, notify = text => app.notices.push(text), markWriting = () => {};
  function Probe() {
    app.mission = useMission('Work', call, confirm, notify, markDirty, markWriting);
    return null;
  }
  await act(async () => root.render(createElement(Probe)));
  return app;
}

test('Mission shows the shared source, phases, diagrams, feature flows and relative code references as text', () => {
  const html = render(Mission, { mission: { doc } });
  for (const text of ['devtonic.config.json', 'Build', 'Ship', 'Tools', 'Workspace', 'ui/App.jsx:42', 'Connect', '&lt;img'])
    assert.ok(html.includes(text), text);
  assert.doesNotMatch(html, /<img|private note/);
  const brief = projectBrief(doc);
  assert.match(brief, /Build/);
  assert.match(brief, /Test/);
  assert.doesNotMatch(brief, /private note|Ship|Workspace|App.jsx/);
});

test('a refresh during a note edit preserves its original revision until saved or explicitly discarded', () => {
  const initial = noteState(doc);
  assert.equal(initial.text, doc.notes);
  const edit = { ...initial, text: 'my draft' };
  const fresh = { ...doc, notesRevision: 'b', notes: 'external' };
  assert.deepEqual(noteState(fresh, edit), edit);
  assert.equal(noteState(fresh, initial).text, 'external');
  assert.equal(noteState(fresh).revision, 'b');
});

const legacy = { ...doc, source: '.hermes/mission.json', phasesRevision: 'legacy' };
const removed = { ...doc, source: '', phases: [], phasesRevision: 'missing' };
const edited = [{ ...doc.phases[0], name: 'My draft' }];

test('refocus after deletion, legacy fallback or replacement keeps a copyable phase conflict until confirmed discard', async t => {
  const app = await mountMission(t);
  act(() => app.mission.setPhases(edited));
  for (const next of [removed, legacy, { ...doc, phasesRevision: 'new', phases: edited }]) {
    app.next = next;
    await act(async () => { window.dispatchEvent(new Event('focus')); });
    assert.deepEqual(app.mission.phaseDraft, { revision: 'first', phases: edited });
    assert.equal(app.dirty.mission, true);
    const html = render(Mission, app);
    assert.match(html, /role="alert">Phases changed/);
    assert.match(html, /<input[^>]*readonly[^>]*value="My draft"/);
    assert.match(html, /<button class="tb-btn">Discard<\/button>/);
    assert.doesNotMatch(html, /<button class="tb-btn">(?:Create shared config|Copy legacy config)/);
    await act(async () => app.mission.savePhases());
  }
  assert.ok(app.calls.every(([name]) => name === 'mission.load'));
  app.approve = false;
  await act(async () => app.mission.discardPhases());
  assert.equal(app.dirty.mission, true);
  app.approve = true;
  await act(async () => app.mission.discardPhases());
  assert.equal(app.dirty.mission, false);
  assert.equal(app.mission.phaseDraft, null);
});

test('a delayed discard reload cannot clear a newer edit; closing Mission clears it even without a shared file', async t => {
  const app = await mountMission(t);
  act(() => app.mission.setPhases([]));
  const pending = Promise.withResolvers();
  app.next = pending.promise;
  let reload;
  await act(async () => { reload = app.mission.discardPhases(); });
  assert.equal(app.mission.busy, true);
  act(() => app.mission.setPhases(edited));
  await act(async () => { pending.resolve(removed); await reload; });
  assert.deepEqual(app.mission.phaseDraft, { revision: 'first', phases: edited });
  assert.equal(app.dirty.mission, true);
  act(() => { window.dispatchEvent(new CustomEvent('studio:tab-closed', { detail: 'mission' })); });
  assert.equal(app.mission.phaseDraft, null);
  assert.equal(app.dirty.mission, false);
  assert.doesNotMatch(render(Mission, app), /My draft|Discard/);
});

test('Tasks directs legacy Notes to Mission and even a retained setter cannot dirty the migration', async t => {
  const app = await mountMission(t);
  const state = { chat: { plan: [{ id: 'a', status: 'pending', content: 'Check' }], pending: [] } };
  assert.match(render(Tasks, { ...app, state }), /Add unfinished tasks to Notes/);
  const { setNote } = app.mission;
  app.next = legacy;
  await act(async () => app.mission.run());
  const html = render(Tasks, { ...app, state });
  assert.doesNotMatch(html, /Add unfinished tasks to Notes/);
  assert.match(html, /Copy legacy config in Mission/);
  act(() => { setNote('stale'); app.mission.setNote('blocked'); });
  assert.equal(app.mission.note, legacy.notes);
  assert.ok(!app.dirty.notes);
  assert.match(app.notices.at(-1), /Mission/);
  assert.match(render(Mission, app), /<button class="tb-btn">Copy legacy config/);
});

test('compact Notes keeps save, reload and alerts outside any hidden hint', () => {
  const html = render(Notes, { note: 'draft', dirty: { notes: true }, mission: { doc, conflict: true, error: 'Read failed' } });
  assert.match(html, /role="group" aria-label="Note actions".*Save notes.*Reload/);
  assert.match(html, /role="alert">Read failed/);
  assert.match(html, /role="alert">Notes changed/);
  assert.doesNotMatch(readFileSync(new URL('../map.css', import.meta.url), 'utf8'), /\.studio-notes small\s*\{[^}]*display:\s*none/);
});

test('the unlinked History panel offers consent and settings can disconnect even on an unreadable file', () => {
  const history = { enabled: false, sessions: [] };
  assert.match(render(History, { history }), /Link Electron history/);
  assert.match(render(HistorySettings, { history: { ...history, error: 'Unreadable' } }), /Disconnect/);
});

test('history search is local, plain text and offers only a draft, never a send or rendered HTML', () => {
  const messages = [{ who: 'user', text: 'other text' }, { who: 'hermes', text: '<img src=x> answer' }];
  const html = render(HistoryMessages, {}, { messages, query: 'ANSWER' });
  assert.match(html, /&lt;img/);
  assert.match(html, /Add to draft/);
  assert.doesNotMatch(html, /other text|<img|Send|<a /);
});
