import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { compileFunction } from 'node:vm';
import { fileURLToPath } from 'node:url';
import { buildSync } from 'esbuild';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

const bundle = buildSync({ entryPoints: [fileURLToPath(new URL('../Navigation.jsx', import.meta.url))],
  bundle: true, platform: 'node', packages: 'external', loader: { '.css': 'empty', '.png': 'empty' }, write: false });
const mod = {};
compileFunction(bundle.outputFiles[0].text, ['module', 'require'])(mod, createRequire(import.meta.url));
const tabs = Object.fromEntries(('chat workspaces history plan tasks workers learning code review browser gmail calendar mission git '
  + 'progress notes map secrets config usage settings help').split(' ').map(id => [id, { label: id }]));

function render(t, saved = {}) {
  globalThis.window = { innerWidth: 1400 };
  globalThis.localStorage = { getItem: key => saved[key] };
  t.after(() => { delete globalThis.window; delete globalThis.localStorage; });
  return renderToStaticMarkup(createElement(mod.exports.default, { tabs, active: ['gmail'], actions: {}, working: true }));
}

function checkGroup(html, group, expanded, links) {
  const section = html.split('<section>').slice(1).find(s => s.split('</section>')[0].includes(`aria-label="${group}"`))?.split('</section>')[0];
  assert.ok(section, `Missing ${group} toggle`);
  const toggle = section.match(/<button [^>]*>/)?.[0];
  assert.ok(toggle.includes(`aria-expanded="${expanded}"`));
  const id = toggle.match(/aria-controls="([^"]+)"/)?.[1];
  assert.ok(id);
  const body = section.match(/<div [^>]*>/)?.[0];
  assert.ok(body.includes(`id="${id}"`));
  assert.equal(body.includes('hidden=""'), !expanded);
  for (const label of links) assert.ok(section.includes(`aria-label="${label}"`));
}

test('New project is available alongside Open folder before opening a workspace', t => {
  const html = render(t).split('<nav')[0];
  assert.ok(html.includes('aria-label="New project"'));
  assert.ok(html.includes('aria-label="Open project folder"'));
});

test('Workspace opens by default with Workers next to Agents; Google and Project start collapsed', t => {
  const html = render(t);
  checkGroup(html, 'Workspace', true, ['chat', 'workspaces', 'tasks', 'workers', 'learning', 'code', 'git']);
  const workspace = html.split('<section>')[1].split('</section>')[0];
  assert.match(workspace, /data-panel="code".*data-panel="git".*data-panel="review"/);
  assert.equal(html.match(/data-panel="git"/g).length, 1);
  assert.match(workspace, /data-panel="tasks".*data-panel="workers"[^>]*>.*class="dot busy"/);
  checkGroup(html, 'Google', false, ['gmail', 'calendar']);
  checkGroup(html, 'Project', false, ['mission', 'progress', 'notes', 'map', 'secrets', 'Open system terminal']);
  assert.equal(html.match(/aria-expanded=/g).length, 3);
});

test('sidebar preferences restore independently in either width, even with an open hidden panel', t => {
  for (const compact of ['0', '1']) {
    for (const [workspace, google, project] of [['1', '1', '0'], ['1', '0', '1'], ['0', '0', '0'], ['bad', 'bad', undefined]]) {
      const html = render(t, { 'suite.compact': compact, 'suite.collapsed.Workspace': workspace,
        'suite.collapsed.Google': google, 'suite.collapsed.Project': project });
      assert.equal(html.includes('class="rail compact"'), compact === '1');
      checkGroup(html, 'Workspace', workspace !== '1', ['chat', 'workers', 'learning', 'git']);
      checkGroup(html, 'Google', google === '0', ['gmail', 'calendar']);
      checkGroup(html, 'Project', project === '0', ['mission', 'Open system terminal']);
      assert.match(html, /data-panel="gmail" aria-pressed="true"/);
    }
  }
});
