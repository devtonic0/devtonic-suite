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
const tabs = Object.fromEntries(('chat workspaces history plan tasks workers code review browser gmail calendar mission git '
  + 'progress notes map secrets config usage settings help').split(' ').map(id => [id, { label: id }]));

function render(t, saved = {}) {
  globalThis.window = { innerWidth: 1400 };
  globalThis.localStorage = { getItem: key => saved[key] };
  t.after(() => { delete globalThis.window; delete globalThis.localStorage; });
  return renderToStaticMarkup(createElement(mod.exports.default, { tabs, active: ['gmail'], actions: {}, working: true }));
}

function checkGroup(html, group, expanded, links) {
  const section = html.split('<section>').find(s => s.split('</section>')[0].includes(`aria-label="${group}"`))?.split('</section>')[0];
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

test('Workers stays next to Agents with a separate activity dot and no collapsible parent', t => {
  const html = render(t);
  const workspace = html.split('<section>')[1].split('</section>')[0];
  assert.match(workspace, /data-panel="tasks".*data-panel="workers"[^>]*>.*class="dot busy"/);
  assert.doesNotMatch(workspace, /aria-expanded|hidden=""/);
});

test('Google and Project are initially open; Terminal belongs to the Project disclosure', t => {
  const html = render(t);
  checkGroup(html, 'Google', true, ['gmail', 'calendar']);
  checkGroup(html, 'Project', true, ['mission', 'git', 'progress', 'notes', 'map', 'secrets', 'Open system terminal']);
  assert.equal(html.match(/aria-expanded=/g).length, 2);
});

test('collapsed groups restore independently, even with an open panel and the compact sidebar', t => {
  for (const [google, project] of [['1', '0'], ['0', '1'], ['1', '1'], ['invalid', undefined]]) {
    const html = render(t, { 'suite.compact': '1', 'suite.collapsed.Google': google, 'suite.collapsed.Project': project });
    assert.match(html, /class="rail compact"/);
    checkGroup(html, 'Google', google !== '1', ['gmail', 'calendar']);
    checkGroup(html, 'Project', project !== '1', ['mission', 'Open system terminal']);
    assert.match(html, /data-panel="gmail" aria-pressed="true"/);
  }
});
