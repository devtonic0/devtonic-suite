import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { compileFunction } from 'node:vm';
import { fileURLToPath } from 'node:url';
import { buildSync } from 'esbuild';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

// Exercise the renderer with real React, without a native window or an updater.
const entry = fileURLToPath(new URL('../AppUpdates.jsx', import.meta.url));
const bundle = buildSync({ entryPoints: [entry], bundle: true, platform: 'node', packages: 'external',
  loader: { '.css': 'empty' }, write: false, logLevel: 'silent' });
const mod = {};
compileFunction(bundle.outputFiles[0].text, ['module', 'require'])(mod, createRequire(entry));
const { createUpdateMonitor, UpdateContext, UpdateSettings, UpdateIndicator, UpdateNotice } = mod.exports;
const installed = { current: '3.1.4', enabled: true, phase: 'idle', version: '', progress: 0, message: '' };
const ready = { ...installed, phase: 'ready', version: '3.2.0' };
const show = (Component, status) => renderToStaticMarkup(createElement(UpdateContext.Provider,
  { value: { status } }, createElement(Component)));

test('a verified download offers Restart and Later, with a persistent Settings action', () => {
  const notice = show(UpdateNotice, ready);
  assert.match(notice, /Update downloaded/);
  assert.match(notice, /3\.2\.0/);
  assert.match(notice, /Restart/);
  assert.match(notice, /Later/);
  assert.match(show(UpdateSettings, ready), /Restart/);
  for (const status of [{ ...ready, enabled: false }, { ...ready, version: '' }, installed,
    ...['checking','downloading','error','unpublished'].map(phase => ({ ...ready, phase }))]) {
    assert.equal(show(UpdateNotice, status), '');
    assert.doesNotMatch(show(UpdateSettings, status), /Restart/);
  }
});

test('Later suppresses the one download only, and blocked restarts explain why', () => {
  const render = options => renderToStaticMarkup(createElement(UpdateContext.Provider,
    { value: { status: ready, ...options } }, createElement(UpdateNotice)));
  assert.equal(render({ dismissed: ready.version }), '');
  assert.match(render({ dismissed: '3.1.5' }), /Restart/);
  const busy = render({ blocker: 'Finish the active chat first.' });
  assert.match(busy, /Finish the active chat first/);
  assert.match(busy, /disabled=""/);
});

test('Settings keeps the installed version, progress, errors and opt-out visible; only ready reaches the rail', () => {
  for (const phase of ['idle', 'current', 'checking', 'downloading', 'error', 'unsupported']) {
    const status = { ...installed, phase, progress: 42, message: `Fixture: ${phase}` };
    assert.equal(show(UpdateIndicator, status), '');
    const html = show(UpdateSettings, status);
    assert.match(html, /3\.1\.4/);
    assert.match(html, /role="switch"[^>]*aria-checked="true"/);
    assert.match(html, new RegExp(status.message));
    assert.match(html, /Check now/);
    assert.equal(/<button[^>]*class="tb-btn"[^>]*disabled/.test(html), ['checking', 'downloading', 'unsupported'].includes(phase));
    assert.equal(/role="switch"[^>]*disabled/.test(html), phase === 'unsupported');
    assert.equal(html.includes('<progress'), phase === 'downloading');
    if (phase === 'downloading') assert.match(html, /42%/);
  }
  for (const Component of [UpdateSettings, UpdateIndicator]) {
    assert.match(show(Component, ready), /3\.2\.0.*when you quit/i);
    const manual = show(Component, { ...ready, enabled: false, message: 'Installing automatically' });
    assert.match(manual, /enable automatic updates.*when you quit/i);
    assert.doesNotMatch(manual, /installing automatically|system authorization|restart now|quit now/i);
  }
});

test('an unpublished feed or verification failure does not promise an install on quit', () => {
  for (const phase of ['unpublished', 'error']) {
    const status = { ...installed, phase, message: 'No signed feed available.' };
    const html = show(UpdateSettings, status);
    assert.match(html, /No signed feed available/);
    assert.match(html, /Check now/);
    assert.doesNotMatch(html, /install when you quit|up to date/i);
    assert.equal(show(UpdateIndicator, status), '');
  }
});

test('only action crosses the bridge; one poller follows manual checks without enabling or accepting stale results', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const calls = [];
  let reply = installed, view;
  const call = (...args) => { calls.push(args); return reply; };
  const monitor = createUpdateMonitor(call, next => { view = next; });
  await monitor.watch(false);
  assert.deepEqual(calls, [['app.updates', { action: 'status' }]]);
  const old = Promise.withResolvers();
  reply = old.promise;
  t.mock.timers.tick(30_000);
  assert.equal(calls.length, 2);
  reply = { ...installed, enabled: false };
  await monitor.run('disable');
  old.resolve(ready);
  await Promise.resolve();
  assert.equal(view.status.enabled, false);
  await monitor.watch(true);
  reply = { ...reply, phase: 'checking' };
  await monitor.run('check');
  assert.equal(view.status.enabled, false);
  reply = { ...ready, enabled: false };
  t.mock.timers.tick(2000);
  await Promise.resolve();
  assert.match(show(UpdateSettings, view.status), /enable automatic updates/i);
  reply = ready;
  await monitor.run('enable');
  assert.equal(view.status.enabled, true);
  monitor.stop();
  t.mock.timers.tick(60_000);
  assert.deepEqual(calls, ['status', 'status', 'disable', 'status', 'check', 'status', 'enable'].map(action => ['app.updates', { action }]));
});

test('an unavailable bridge does not require a provider or advertise a ready update', async () => {
  let view;
  const monitor = createUpdateMonitor(async () => { throw Error('No bridge'); }, next => { view = next; });
  await monitor.watch(true);
  monitor.stop();
  assert.equal(view.status.phase, 'error');
  assert.equal(show(UpdateIndicator, view.status), '');
  assert.match(show(UpdateSettings, view.status), /unavailable/i);
});
