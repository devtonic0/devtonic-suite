import test from 'node:test';
import assert from 'node:assert/strict';
import { once } from 'node:events';
import { readFile, readdir } from 'node:fs/promises';
import { createRelay } from '../server.mjs';

async function start(t, options) {
  const server = createRelay(options);
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  t.after(() => server.shutdown());
  return (path, options) => fetch(`http://127.0.0.1:${server.address().port}${path}`, options);
}

test('ordinary relay stays headless, including when an external companion origin is set', async t => {
  const request = await start(t, { webOrigin: 'https://phone.example.org' });
  assert.equal((await request('/health')).status, 204);
  for (const path of ['/', '/setup.js']) assert.equal((await request(path)).status, 404);
});

test('hosted setup exposes no request headers, source, private files or rooms', async t => {
  const request = await start(t, { hosted: true });
  const page = await request('/', { headers: { 'X-Forwarded-Host': 'untrusted.example' } });
  assert.equal(page.status, 200);
  assert.match(page.headers.get('content-type'), /^text\/html/);
  assert.match(page.headers.get('content-security-policy'), /frame-ancestors 'none'/);
  assert.equal(page.headers.get('cache-control'), 'no-store');
  const html = await page.text();
  assert.match(html, /Copy relay address/);
  assert.match(html, /href="\/phone\/"/);
  assert.match(html, /Android.*Chrome/);
  assert.match(html, /iPhone.*Safari/);
  assert.match(html, /id="phone-build"/);
  assert.doesNotMatch(html, /untrusted\.example|<form|<iframe/);
  assert.match((await request('/setup.js')).headers.get('content-type'), /javascript/);
  assert.equal((await request('/health')).status, 204);
  for (const path of ['/server.mjs', '/package.json', '/?host=elsewhere', '/setup.js?x', '/phone/secret',
    '/phone/phone.js.map', '/phone/%2e%2e%2fserver.mjs', '/v1/' + '1'.repeat(32)]) {
    assert.equal((await request(path)).status, 404);
  }
  assert.equal((await request('/', { method: 'POST' })).status, 404);
});

test('the Docker allowlist includes the complete public phone source', async () => {
  const root = new URL('../../', import.meta.url);
  const allow = (await readFile(new URL('.dockerignore', root), 'utf8')).split(/\r?\n/);
  const dockerfile = await readFile(new URL('Dockerfile', root), 'utf8');
  for (const name of ['session.mjs', 'link.mjs', 'markdown.mjs']) {
    assert.ok(allow.includes(`!mobile/${name}`), `missing shared phone module: ${name}`);
    assert.ok(dockerfile.split(/\s+/).includes(`mobile/${name}`), `missing COPY input: ${name}`);
  }
  for (const name of await readdir(new URL('mobile/web/', root))) {
    if (/\.(m?js|jsx|html|css|webmanifest)$/.test(name)) {
      assert.ok(allow.includes(`!mobile/web/${name}`), `missing Docker build input: ${name}`);
    }
  }
});
