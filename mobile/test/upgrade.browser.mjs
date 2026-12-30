import assert from 'node:assert/strict';
import test from 'node:test';
import { createServer } from 'node:http';
import { once } from 'node:events';
import { readFile } from 'node:fs/promises';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { chromium } from 'playwright-core';

// Keep the previous cached page open: the default worker lifecycle will leave
// the new one waiting indefinitely. Test both the app and the relay entry point.
test('a relay upgrade replaces a cache-first shell without forcing another open tab to reload', async t => {
  const root = new URL('../', import.meta.url);
  execFileSync(process.execPath, ['web/build.mjs'], { cwd: fileURLToPath(root) });
  const directory = new URL('dist/phone/', root);
  const files = new Map();
  for (const name of ['index.html', 'sw.js', 'phone.js', 'phone.css', 'manifest.webmanifest',
    'icon-180.png', 'icon-192.png', 'icon-512.png', 'THIRD-PARTY.txt']) {
    files.set('/phone/' + name, await readFile(new URL(name, directory)));
  }
  files.set('/phone/', files.get('/phone/index.html'));
  files.set('/', await readFile(new URL('../../relay/setup.html', import.meta.url)));
  files.set('/setup.js', await readFile(new URL('../../relay/setup.js', import.meta.url)));
  let previous = true;
  const old = `self.addEventListener('install', e => e.waitUntil(caches.open('devtonic-companion-old').then(c => c.add('./'))));
    self.addEventListener('fetch', e => e.respondWith(caches.match(e.request).then(hit => hit || fetch(e.request))));`;
  const server = createServer((req, res) => {
    const path = req.url;
    if (!files.has(path)) { res.writeHead(404); res.end(); return; }
    const type = path.endsWith('.js') ? 'text/javascript' : path.endsWith('.css') ? 'text/css' :
      path.endsWith('.png') ? 'image/png' : 'text/html';
    res.writeHead(200, { 'Content-Type': type, 'Cache-Control': 'no-store' });
    if (previous && path === '/phone/') return res.end('<h1>Previous version</h1>');
    res.end(previous && path === '/phone/sw.js' ? old : files.get(path));
  });
  server.listen(0, '127.0.0.1');
  t.after(() => { server.closeAllConnections(); server.close(); });
  await once(server, 'listening');
  const url = `http://127.0.0.1:${server.address().port}`;
  const browser = await chromium.launch({ channel: 'chrome' });
  t.after(() => browser.close());
  const context = await browser.newContext();
  const held = await context.newPage();
  await held.goto(url + '/phone/');
  await held.evaluate(async () => { await navigator.serviceWorker.register('./sw.js'); await navigator.serviceWorker.ready; });
  await held.reload();
  assert.ok(await held.evaluate(() => !!navigator.serviceWorker.controller));
  assert.deepEqual(await held.evaluate(() => caches.keys()), ['devtonic-companion-old']);
  previous = false;
  const tab = await context.newPage();
  await tab.goto(url + '/');
  // Loopback HTTP is secure for service workers, but intentionally not for pairing.
  const outcome = await tab.evaluate(async () => {
    const reg = await navigator.serviceWorker.getRegistration('/phone/');
    await reg.update();
    const next = reg.installing || reg.waiting || reg.active;
    return new Promise(resolve => {
      const done = () => {
        if (['activated', 'redundant'].includes(next.state)) resolve(next.state);
      };
      next.addEventListener('statechange', done);
      setTimeout(() => resolve(next.state), 8000);
      done();
    });
  });
  assert.equal(outcome, 'activated');
  assert.equal(await held.locator('h1').innerText(), 'Previous version');
  const build = files.get('/phone/sw.js').toString().match(/devtonic-companion-([0-9a-f]{20})/)[1];
  assert.deepEqual(await held.evaluate(() => caches.keys()), ['devtonic-companion-' + build]);
  const response = await tab.goto(url + '/phone/');
  assert.equal(response.status(), 200);
  assert.equal(await tab.evaluate(() => document.querySelector('meta[name="companion-build"]')?.content), build);
  assert.equal(await tab.locator('.phone-build span').first().textContent({ timeout: 2500 }), 'Phone build ' + build.slice(0, 8));
  await tab.getByRole('button', { name: 'Check for updates' }).click({ timeout: 2500 });
  await tab.getByText('Up to date on this site.').waitFor({ timeout: 6000 });
  await context.setOffline(true);
  await tab.reload();
  assert.equal(await tab.locator('meta[name=companion-build]').getAttribute('content'), build);
});
