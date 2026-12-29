import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { compileFunction } from 'node:vm';
import { fileURLToPath } from 'node:url';
import { buildSync } from 'esbuild';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

const directory = fileURLToPath(new URL('../', import.meta.url));
const bundle = buildSync({ stdin: { resolveDir: directory, contents: `
  export { StudioContext } from './bridge.js';
  export { default as Chat, Agents } from './Chat.jsx';` },
  bundle: true, platform: 'node', packages: 'external', loader: { '.css': 'empty' }, write: false });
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
function show(component, changes = {}, { locked = false, draft = 'draft', config = {} } = {}) {
  const state = { chat: { ...chat, ...changes }, project: 'demo', review: { locked }, setup: { profile: 'fixture' },
    config: { 'display.tool_progress': true, 'display.show_cost': true, 'suite.show_stats': true, ...config } };
  return renderToStaticMarkup(createElement(StudioContext.Provider, { value: { state, draft } }, createElement(component)));
}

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
  assert.doesNotMatch(show(Chat, { contextPairs: 0 }), /Review saved context/);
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
