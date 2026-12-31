import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { compileFunction } from 'node:vm';
import { fileURLToPath } from 'node:url';
import { buildSync } from 'esbuild';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

const require = createRequire(import.meta.url);
const bundle = buildSync({ stdin: { resolveDir: fileURLToPath(new URL('../', import.meta.url)), contents: `
  export { Commit, Branches, RemoteActions } from './GitControls.jsx';
  export { default as GitHub, PullLink } from './GitHub.jsx';` },
  bundle: true, platform: 'node', packages: 'external', write: false });
const mod = {};
compileFunction(bundle.outputFiles[0].text, ['module', 'require'])(mod, require);
const { Commit, Branches, RemoteActions, GitHub, PullLink } = mod.exports;
const oid = '1'.repeat(40);
const repo = { head: oid, branch: 'topic', snapshot: 'test', remote: 'https://github.com/example/project',
  github: 'example/project', upstream: 'origin/topic', branches: ['topic', 'main'], stagedSafe: true,
  log: [{ oid, subject: '<script>unsafe()</script>' }] };
const hub = { available: true, login: 'public-name', accounts: ['public-name'], pulls: [] };
const pr = { login: 'public-name', title: 'Draft', body: 'Text', draft: false, base: 'main',
  sourceBase: 'main', snapshot: 'test', route: 'current' };
const panel = { newBranch: '', target: '', message: 'Commit staged', commitSnapshot: 'test', hub, pr };
const git = { data: repo, panel, route: 'current', chat: { model: 'demo', provider: 'local' } };
const show = (component, paths = {}, props = {}) => renderToStaticMarkup(createElement(component,
  { git: { ...git, ...paths }, ...props }));
const disabled = (markup, name) => {
  const button = markup.match(new RegExp(`<button[^>]+data-action="${name}"[^>]*>`));
  assert.ok(button, `Expected ${name}`);
  return button[0].includes('disabled');
};

test('detached, unborn and local-only checkouts describe their state without advertising unsupported writes', () => {
  for (const action of ['fetch', 'pull', 'push', 'sync']) {
    assert.equal(disabled(show(RemoteActions), action), false);
    assert.equal(disabled(show(RemoteActions, { data: { ...repo, remote: '' } }), action), true);
    for (const patch of [{ detached: true }, { head: '' }]) {
      assert.equal(disabled(show(RemoteActions, { data: { ...repo, ...patch } }), action), action !== 'fetch');
    }
  }
  assert.ok(!disabled(show(Commit, {}, { staged: 1 }), 'commit'));
  assert.ok(disabled(show(Commit, { data: { ...repo, detached: true } }, { staged: 1 }), 'commit'));
  const markup = show(Branches);
  assert.match(markup, /&lt;script&gt;/);
  assert.doesNotMatch(markup, /<script>/);
});

test('create cannot use an obsolete model draft or a new base, account or status without review', () => {
  const form = patch => show(GitHub, { panel: { ...panel, pr: { ...pr, ...patch } } });
  assert.equal(disabled(form({}), 'createPr'), false);
  for (const delta of [{ route: 'old' }, { base: 'next' }, { snapshot: 'next' }, { title: ' ' }]) {
    assert.equal(disabled(form(delta), 'createPr'), true);
  }
  assert.doesNotMatch(form({ login: 'other' }), /aria-label="PR body"|data-action="createPr"/);
  assert.doesNotMatch(show(GitHub, { panel: { ...panel, hub: { ...hub, available: false } } }), /data-action="login"|data-action="createPr"/);
});

test('only matching HTTPS pull URLs produce a host action, never a navigable anchor', () => {
  const url = 'https://github.com/example/project/pull/4';
  const link = input => show(PullLink, {}, { url: input, number: 4 });
  assert.match(link(url), /Open PR #4/);
  assert.doesNotMatch(link(url), /<a |href=|https:\/\/github/);
  for (const other of [url + '?query', url + '#fragment', url + '5', url.replace('https:', 'http:'),
    url.replace('github.com', 'github.com.example'), url.replace('example', 'other')]) assert.equal(link(other), '');
});
