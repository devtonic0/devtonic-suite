import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { compileFunction } from 'node:vm';
import { fileURLToPath } from 'node:url';
import { buildSync } from 'esbuild';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

const dir = fileURLToPath(new URL('../', import.meta.url));
const bundle = buildSync({ stdin: { resolveDir: dir, contents:
  `export { default as Secrets } from './Secrets.jsx'; export { StudioContext } from './bridge.js';` },
  bundle: true, platform: 'node', packages: 'external', loader: { '.css': 'empty' }, write: false, logLevel: 'silent' });
const mod = {};
compileFunction(bundle.outputFiles[0].text, ['module', 'require'])(mod, createRequire(import.meta.url));
const { Secrets, StudioContext } = mod.exports;
function panel({ project = 'fixture', busy = false, locked = false, writing = {}, target = '.env' } = {}) {
  const state = { epoch: 2, project, config: { 'suite.env_target': target }, chat: { id: 3, version: 7, requests: ['APP_TOKEN'], busy,
    pending: ['Waiting'], paused: true, messages: [{ text: 'fixture-transcript' }] }, review: { locked } };
  const value = { state, writing, call: () => assert.fail('Opening Secrets must not scan or prompt') };
  return renderToStaticMarkup(createElement(StudioContext.Provider, { value }, createElement(Secrets)));
}

test('the Secrets panel offers only project targets and never collects values in the page', () => {
  const html = panel();
  assert.match(html, /APP_TOKEN/);
  assert.match(html, /\.env\.local/);
  assert.match(html, />\.env</);
  assert.match(html, /[Ss]how names/);
  assert.match(html, /masked field in Suite/);
  assert.doesNotMatch(html, /native window|system dialog/i);
  assert.match(html, /switch/i);
  assert.doesNotMatch(html, /fixture-transcript|<textarea|<input|\.env\.production/);
  assert.doesNotMatch(html, /<button[^>]*data-action="env-prompt"[^>]*disabled/);
});

test('the starting file follows the profile choice, without a config or file request', () => {
  for (const target of ['.env', '.env.local']) {
    const selected = panel({ target }).match(/<option selected="">([^<]+)<\/option>/)?.[1];
    assert.equal(selected, target);
  }
});

test('no stale project requests; pause prompts while a turn, review or write owns the workspace', () => {
  const empty = panel({ project: '' });
  assert.match(empty, /open (?:a )?(?:trusted )?(?:project )?folder/i);
  assert.doesNotMatch(empty, /APP_TOKEN|env-prompt|env-list/);
  for (const state of [{ busy: true }, { locked: true }, { writing: { code: true } }]) {
    assert.match(panel(state), /<button[^>]*data-action="env-prompt"[^>]*disabled/);
  }
});
