import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { compileFunction } from 'node:vm';
import { fileURLToPath } from 'node:url';
import { buildSync } from 'esbuild';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

const file = fileURLToPath(new URL('../ProjectSetup.jsx', import.meta.url));
const bundle = buildSync({ entryPoints: [file], write: false, platform: 'node', packages: 'external',
  bundle: true, loader: { '.css': 'empty' } });
const mod = {};
compileFunction(bundle.outputFiles[0].text, ['module', 'require'])(mod, createRequire(import.meta.url));
const { ProjectOffer, ScanPreview, scanBlock, projectNameError } = mod.exports;
const html = (component, props) => renderToStaticMarkup(createElement(component, props));

test('folder offer has scan, manual setup and dismiss, never overwrites an existing or legacy config', () => {
  const offer = doc => html(ProjectOffer, { doc, project: 'Project' });
  const fresh = offer({ source: '' });
  assert.match(fresh, /Scan project/);
  assert.match(fresh, /Create without scanning/);
  assert.match(fresh, /Not now/);
  assert.doesNotMatch(offer({ source: '.hermes/mission.json' }), /Scan project/);
  assert.match(offer({ source: '.hermes/mission.json' }), /Copy legacy config/);
  assert.equal(offer(null), '');
  assert.equal(offer({ source: 'devtonic.config.json' }), '');
});

test('setup is disabled during edits, writes or a stale project; ordinary clean scans work', () => {
  const mission = { doc: { source: '' } };
  assert.equal(scanBlock(mission, {}, false), '');
  for (const tab of ['progress', 'notes', 'mission']) assert.ok(scanBlock(mission, { [tab]: true }, false));
  for (const blocker of [{ busy: true }, { error: 'Unreadable' }, { doc: null }]) {
    assert.ok(scanBlock({ ...mission, ...blocker }, {}, false));
  }
  assert.ok(scanBlock(mission, {}, true));
});

test('a scan preview is inert text and clearly distinguishes already completed tasks', () => {
  const props = { preview: { notes: '<img src=x>', phases: [{ name: 'Build', status: 'active' }],
    tasks: [{ title: 'Verify', done: false }, { title: 'Prototype', done: true }],
    layers: [{ name: 'App', items: [{ name: 'Main' }] }], features: [{ name: 'Workspace' }],
    folders: { src: { clusterShort: 'Application' } }, changed: true, copied: 1 } };
  const value = html(ScanPreview, props);
  for (const label of ['Verify', 'Prototype', 'Completed', 'Build', 'Workspace', 'Main', 'src', 'Application']) assert.ok(value.includes(label), label);
  assert.match(value, /&lt;img/);
  assert.doesNotMatch(value, /<img|<a |<button/);
  assert.match(html(ScanPreview, { preview: { changed: false } }), /No new/);
});

test('the name form asks for a folder name, never a path', () => {
  for (const value of ['.', '..', './a', '../b', 'a/b', 'a\\b', 'C:root', 'bad.', ' ', 'a\nb']) assert.ok(projectNameError(value), value);
  assert.equal(projectNameError('Summer π'), '');
});
