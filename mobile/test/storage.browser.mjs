import assert from 'node:assert/strict';
import test from 'node:test';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { build } from 'esbuild';
import { chromium, webkit } from 'playwright-core';

// Use a real HTTPS origin without a server or DNS. Reopen the same disposable
// profile in a new process: an in-memory CryptoKey would survive a tab test.
const origin = 'https://companion.invalid/';
const engine = process.env.TEST_WEBKIT === '1' ? webkit : chromium;
const bundle = await build({
  stdin: { resolveDir: fileURLToPath(new URL('../', import.meta.url)), contents: `
    import { browserStorage } from './web/browser.mjs';
    import { createLink } from './link.mjs';
    const name = 'devtonic.suite.link.v1', storage = browserStorage();
    const fixture = n => JSON.stringify({ url: 'wss://fixture.invalid/v1/' + n.repeat(32), key: n.repeat(64) });
    window.save = n => storage.setItemAsync(name, fixture(n));
    window.matches = async n => (await storage.getItemAsync(name)) === (n ? fixture(n) : null);
    window.forget = () => storage.deleteItemAsync(name);
    window.observe = () => {
      const revision = storage.revision;
      window.admitted = 0;
      window.check = () => storage.ifCurrent?.(revision, () => { window.admitted++; });
      window.removeObserved = () => storage.deleteRevisionAsync?.(revision);
      storage.watch?.(() => { window.changed = true; });
    };
    window.restore = async () => {
      let opened = false;
      const link = createLink({ storage, WebSocket: class {
        constructor(url) { opened = url === JSON.parse(fixture('a')).url; throw Error(); }
      } });
      window.unlink = () => link.unlink();
      try { await link.resume(); } catch (e) { return opened && e.code === 'offline' && link.saved; }
      return false;
    };
    window.database = 'devtonic.suite.companion';
    window.inspect = change => new Promise((resolve, reject) => {
      const open = indexedDB.open(window.database);
      open.onerror = reject;
      open.onsuccess = () => {
        const db = open.result, tx = db.transaction('pairing', 'readwrite');
        db.close();
        const cursor = tx.objectStore('pairing').openCursor();
        let result;
        cursor.onsuccess = () => {
          const row = cursor.result;
          if (!row) return;
          const { wrappingKey, ciphertext } = row.value;
          result = row.key instanceof ArrayBuffer && row.key.byteLength === 12 &&
            Object.keys(row.value).sort().join() === 'ciphertext,wrappingKey' &&
            wrappingKey instanceof CryptoKey && !wrappingKey.extractable &&
            wrappingKey.algorithm.name === 'AES-GCM' && wrappingKey.algorithm.length === 256 &&
            ciphertext instanceof ArrayBuffer && ciphertext.byteLength === fixture('a').length + 16 &&
            !new TextDecoder().decode(ciphertext).includes('fixture.invalid');
          if (change) change(row);
        };
        tx.oncomplete = () => resolve(result);
        tx.onabort = reject;
      };
    });
  ` }, bundle: true, write: false,
});

async function profile(t) {
  const directory = await mkdtemp(join(tmpdir(), 'pair-'));
  const errors = [];
  let context;
  t.after(async () => {
    await context?.close();
    await rm(directory, { recursive: true, force: true });
    assert.deepEqual(errors, []);
  });
  return async (restart = false) => {
    if (restart) await context.close();
    if (!context || restart) {
      context = await engine.launchPersistentContext(directory, {
        ...(engine === chromium ? { channel: 'chrome' } : {}), offline: true, serviceWorkers: 'block',
      });
      await context.route('**/*', route => route.request().url() === origin
        ? route.fulfill({ contentType: 'text/html', body: '<!doctype html><title>Fixture</title>' }) : route.abort());
      await context.addInitScript({ content: bundle.outputFiles[0].text });
      context.on('weberror', () => errors.push('uncaught page error'));
    }
    const page = await context.newPage();
    await page.goto(origin);
    return page;
  };
}

test('browser link survives reload and process restart; unlink survives restart', async t => {
  const open = await profile(t);
  let page = await open();
  assert.ok(await page.evaluate(() => matches(null)));
  await page.evaluate(() => save('a'));
  await page.reload();
  assert.ok(await page.evaluate(() => matches('a')), 'reload must restore the pairing');
  assert.ok(await page.evaluate(() => inspect()));
  assert.ok(await page.evaluate(async () => !localStorage.length && !sessionStorage.length && !(await caches.keys()).length));
  page = await open(true);
  assert.ok(await page.evaluate(() => restore()), 'resume must reach the synthetic transport');
  await page.evaluate(() => unlink());
  page = await open(true);
  assert.ok(await page.evaluate(() => matches(null)));
});

test('two tabs cannot overwrite or delete a newer pairing; eviction leaves no memory copy', async t => {
  const open = await profile(t);
  const first = await open(), second = await open();
  assert.ok(await second.evaluate(() => matches(null)));
  await first.evaluate(() => save('a'));
  await assert.rejects(second.evaluate(() => save('c')), /Cannot access saved phone link/);
  assert.ok(await second.evaluate(() => matches('a')));
  await first.evaluate(() => save('b'));
  await assert.rejects(second.evaluate(() => save('c')), /Cannot access saved phone link/);
  await assert.rejects(second.evaluate(() => forget()), /Cannot access saved phone link/);
  assert.ok(await first.evaluate(() => matches('b')));
  await first.evaluate(() => new Promise((resolve, reject) => {
    const request = indexedDB.deleteDatabase(database);
    request.onsuccess = () => resolve();
    request.onerror = request.onblocked = () => reject(Error('database still open'));
  }));
  await assert.rejects(second.evaluate(() => save('c')), /Cannot access saved phone link/);
  assert.ok(await first.evaluate(() => matches(null)));
  await first.evaluate(() => save('c'));
  assert.ok(await second.evaluate(() => matches('c')));
});

test('sibling deletion notifies the active window and blocks stale sends and deletes', async t => {
  const open = await profile(t);
  const first = await open(), second = await open();
  await first.evaluate(() => save('a'));
  await first.evaluate(() => observe());
  assert.equal(await first.evaluate(() => check()), true);
  assert.ok(await second.evaluate(() => matches('a')));
  await second.evaluate(() => forget());
  await first.waitForFunction(() => window.changed, null, { timeout: 3000 });
  assert.equal(await first.evaluate(() => check()), false);
  await second.evaluate(() => save('b'));
  assert.ok(await first.evaluate(() => matches('b')));
  assert.equal(await first.evaluate(() => check()), false);
  assert.equal(await first.evaluate(() => window.admitted), 1);
  await assert.rejects(first.evaluate(() => removeObserved()), /Cannot access saved phone link/);
  assert.ok(await second.evaluate(() => matches('b')));
});

test('missing WebCrypto or denied site storage fails before pairing without a memory fallback', async t => {
  const open = await profile(t);
  const page = await open();
  for (const property of ['crypto', 'indexedDB']) {
    await page.evaluate(name => {
      Object.defineProperty(window, name, { get() { throw Error('private diagnostic'); } });
    }, property);
    await assert.rejects(page.evaluate(() => matches(null)), /Cannot access saved phone link/);
    await assert.rejects(page.evaluate(() => save('a')), /Cannot access saved phone link/);
    await page.reload();
    assert.ok(await page.evaluate(() => matches(null)));
  }
});

test('an aborted replacement preserves the old link; eviction protection is best effort', async t => {
  const open = await profile(t);
  const page = await open();
  await page.evaluate(() => {
    window.attempts = 0;
    Object.defineProperty(navigator, 'storage', { value: {
      persisted: async () => false,
      persist: async () => { window.attempts++; throw Error('private diagnostic'); },
    } });
    return save('a');
  });
  assert.equal(await page.evaluate(() => window.attempts), 1);
  await page.evaluate(() => {
    IDBObjectStore.prototype.add = () => { throw new DOMException('private diagnostic', 'QuotaExceededError'); };
  });
  await assert.rejects(page.evaluate(() => save('b')), /Cannot access saved phone link/);
  await page.reload();
  assert.ok(await page.evaluate(() => matches('a')));
});

test('unauthenticated or unreadable pairing fails closed but can be explicitly unlinked', async t => {
  const open = await profile(t);
  const page = await open();
  await page.evaluate(() => save('a'));
  await page.evaluate(() => inspect(row => {
    new Uint8Array(row.value.ciphertext)[0] ^= 1;
    row.update(row.value);
  }));
  await page.reload();
  await assert.rejects(page.evaluate(() => matches('a')), /Cannot access saved phone link/);
  await page.evaluate(() => inspect(row => row.update({})));
  await page.reload();
  await assert.rejects(page.evaluate(() => matches('a')), /Cannot access saved phone link/);
  await page.evaluate(() => forget());
  assert.ok(await page.evaluate(() => matches(null)));
});
