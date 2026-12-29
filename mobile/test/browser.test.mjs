import assert from 'node:assert/strict';
import test from 'node:test';
import { readFile } from 'node:fs/promises';
import { browserStorage, watchVisibility, scanVideo } from '../web/browser.mjs';

// A browser installation must not quietly become a durable credential store.
test('link data lives only in one page and can be removed', async () => {
  const storage = browserStorage();
  await storage.setItemAsync('link', 'fixture');
  assert.equal(await storage.getItemAsync('link'), 'fixture');
  assert.equal(await browserStorage().getItemAsync('link'), null);
  await storage.deleteItemAsync('link');
  assert.equal(await storage.getItemAsync('link'), null);
});

test('hide and pagehide drop the active connection once; visible and pageshow resume once', () => {
  const doc = Object.assign(new EventTarget(), { hidden: false }), win = new EventTarget();
  const calls = [];
  const stop = watchVisibility({ pause: () => calls.push('pause'), resume: () => calls.push('resume'), poll() {} }, doc, win);
  try {
    doc.hidden = true;
    doc.dispatchEvent(new Event('visibilitychange'));
    win.dispatchEvent(new Event('pagehide'));
    win.dispatchEvent(new Event('pageshow'));
    doc.hidden = false;
    doc.dispatchEvent(new Event('visibilitychange'));
    win.dispatchEvent(new Event('pageshow'));
    assert.deepEqual(calls, ['resume', 'pause', 'resume']);
  } finally { stop(); }
  win.dispatchEvent(new Event('pageshow'));
  assert.deepEqual(calls, ['resume', 'pause', 'resume', 'pause']);
});

test('late camera permission after cancel immediately releases tracks and never reads a frame', async () => {
  const grant = Promise.withResolvers();
  let released = 0, results = 0;
  const stop = scanVideo({}, () => results++, () => results++, { getUserMedia(options) {
    assert.equal(options.audio, false);
    assert.equal(options.video.facingMode.ideal, 'environment');
    return grant.promise;
  } });
  stop();
  grant.resolve({ getTracks: () => [{ stop: () => released++ }] });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(released, 1);
  assert.equal(results, 0);
});

test('camera failure releases all tracks without exposing underlying errors', async () => {
  const events = [];
  const video = { play: async () => { throw Error('private diagnostic'); } };
  const stop = scanVideo(video, () => events.push('scan'), () => events.push('failure'), {
    getUserMedia: async () => ({ getTracks: () => [{ stop: () => events.push('stop') }] }),
  });
  await new Promise(resolve => setImmediate(resolve));
  stop();
  assert.deepEqual(events, ['stop', 'failure']);
  assert.equal(video.srcObject, null);
});

test('web install and native builds are distinct physical-device targets', async () => {
  const load = async name => JSON.parse(await readFile(new URL(name, import.meta.url), 'utf8'));
  const manifest = await load('../web/manifest.webmanifest');
  assert.equal(manifest.display, 'standalone');
  assert.equal(manifest.start_url, './');
  assert.equal(manifest.scope, './');
  assert.ok(manifest.icons.some(icon => icon.sizes === '512x512'));
  const { build } = await load('../eas.json');
  assert.equal(build.iphone.distribution, 'internal');
  assert.equal(build.testflight.distribution, 'store');
  for (const profile of [build.iphone, build.testflight]) {
    assert.equal(profile.ios.simulator, false);
    assert.equal(profile.ios.buildConfiguration, 'Release');
  }
});
