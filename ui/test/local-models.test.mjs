import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { compileFunction } from 'node:vm';
import { fileURLToPath } from 'node:url';
import { buildSync } from 'esbuild';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

const directory = fileURLToPath(new URL('../', import.meta.url));
function render(overrides = {}) {
  const bundle = buildSync({ stdin: { resolveDir: directory, contents: `export { ModelList } from './LocalModels.jsx';` },
    bundle: true, platform: 'node', packages: 'external', loader: { '.css': 'empty' }, write: false });
  const mod = {};
  compileFunction(bundle.outputFiles[0].text, ['module', 'require'])(mod, createRequire(import.meta.url));
  const model = { id: 'sample:2b', name: 'Sample · 2B', size: 2.5e9, ram: 10, use: 'Chat', suggested: true };
  return renderToStaticMarkup(createElement(mod.exports.ModelList, { models: [{ ...model, ...overrides }] }));
}

test('recommended downloads show storage, memory, use and a distinct installed action', () => {
  const first = render();
  for (const text of ['Recommended', '2.5 GB', '10 GiB', 'Download &amp; run', 'sample:2b']) assert.ok(first.includes(text), text);
  const ready = render({ installed: true });
  assert.match(ready, /Installed/);
  assert.match(ready, /Run model/);
  assert.doesNotMatch(ready, /Download/);
  const blocked = render({ blocked: 'Low disk space', suggested: false });
  assert.match(blocked, /Low disk space/);
  assert.match(blocked, /disabled/);
});
