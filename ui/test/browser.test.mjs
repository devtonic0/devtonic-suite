import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { compileFunction } from 'node:vm';
import { buildSync } from 'esbuild';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { address, remember } from '../browser.mjs';
import * as browser from '../browser.mjs';

test('local development servers use HTTP, other bare addresses use HTTPS', () => {
  for (const [input, expected] of [
    [' localhost:3000 ', 'http://localhost:3000/'], ['127.0.0.1:8000/app', 'http://127.0.0.1:8000/app'],
    ['[::1]:5173', 'http://[::1]:5173/'], ['localhost.example.org', 'https://localhost.example.org/'],
    ['example.org:8080/test', 'https://example.org:8080/test'], ['https://localhost', 'https://localhost/'],
    ['HTTP://EXAMPLE.ORG/doc?q=one%20two#notes', 'http://example.org/doc?q=one%20two#notes'],
  ]) assert.equal(address(input), expected);
});

test('reject bad inputs before sending a request the native decoder would drop', () => {
  for (const raw of ['', 'file:///x', 'mailto:user@example.org', 'javascript:1', 'javascript:alert(1)',
    'data:text/plain,x', 'ftp://example.org', 'about:blank', 'http:///a', 'http:/a', '//a', '/tmp/a',
    'https://user:pass@a', 'https://@a', 'https://a%40b', 'http://%61', 'http://a\\@b', 'http://a b',
    'http://a:0', 'http://a:65536', 'http://a:', 'http://a:bad', 'http://a/\nb', 'https://a/%00',
    'http://a/%5c', 'https://a/%0D%0a', `https://a/${'a'.repeat(2048)}`]) assert.ok(!address(raw), raw);
});

test('manual recents are bounded, unique and never retain a query or fragment', () => {
  const list = Array.from({ length: 10 }, (_, i) => `http://localhost:300${i}/`);
  const latest = remember(list, 'http://localhost:3004/?example=1#sample');
  assert.deepEqual(latest, [list[4], list[0], list[1], list[2], list[3], list[5]]);
  assert.equal(list.length, 10);
  assert.deepEqual(remember([], 'https://example.org/docs?key=fixture#part'), ['https://example.org/docs']);
});

test('the native preview clips every viewport edge and keeps the full CSS dimensions for scaling', () => {
  const box = { left: 42.25, top: 84.75, right: 843.5, bottom: 666.4 };
  assert.equal(typeof browser.previewBox, 'function');
  assert.deepEqual(browser.previewBox(box, 1024, 768), [43, 85, 843, 666, 1024, 768]);
  assert.deepEqual(browser.previewBox({ ...box, left: -12, top: -40 }, 1024, 768), [0, 0, 843, 666, 1024, 768]);
  assert.deepEqual(browser.previewBox(box, 810, 620), [43, 85, 810, 620, 810, 620]);
});

test('an 800px client at 135% scale still shows the right pane up to the inset dock edge', () => {
  const slot = { left: 413, top: 54, right: 611, bottom: 364 };
  const dock = { left: 204, top: 10, right: 583, bottom: 405 };
  assert.deepEqual(browser.previewBox(slot, 593, 415, false, { clips: [dock] }), [413, 54, 583, 364, 593, 415]);
});

test('only notices overlapping the visible part of a scrolled pane reserve space', () => {
  const slot = { left: -20, top: -10, right: 610, bottom: 500 };
  const clips = [
    { left: 95.5, top: 54.2, right: 590, bottom: 376.9 },
    { left: 204.3, top: 10, right: 583.8, bottom: 405 },
  ];
  const toasts = [{ left: 20, top: 60, right: 204, bottom: 160 }];
  const updates = [{ left: 584, top: 210, right: 600, bottom: 390 }];
  const place = () => browser.previewBox(slot, 593, 415, false, { clips, toasts, updates });
  assert.deepEqual(place(), [205, 55, 583, 376, 593, 415]);
  toasts.push({ left: 300, top: 40, right: 450, bottom: 91.2 });
  updates.push({ left: 500, top: 299.8, right: 620, bottom: 400 });
  assert.deepEqual(place(), [205, 92, 583, 299, 593, 415]);
});

test('covered, offscreen, invalid and subpixel preview interiors stay hidden', () => {
  const box = { left: 42.25, top: 84.75, right: 843.5, bottom: 666.4 };
  assert.equal(browser.previewBox(box, 1024, 768, true), null);
  assert.equal(browser.previewBox({ ...box, right: 42.25 }, 1024, 768), null);
  assert.equal(browser.previewBox({ ...box, left: 900, right: 1100 }, 900, 768), null);
  assert.equal(browser.previewBox({ ...box, right: Infinity }, 1024, 768), null);
  assert.equal(browser.previewBox(box, 65537, 768), null);
  for (const clip of [{ ...box, right: 43.9 }, { ...box, top: 700, bottom: 750 }]) {
    assert.equal(browser.previewBox(box, 1024, 768, false, { clips: [clip] }), null);
  }
  assert.equal(browser.previewBox(box, 1024, 768, false, { toasts: [box] }), null);
});

test('Browser starts in its dock without a site frame or automatic network request', () => {
  const resolveDir = fileURLToPath(new URL('../', import.meta.url));
  const bundle = buildSync({ stdin: { resolveDir, contents: `
    export {default as Browser} from './Browser.jsx'; export {StudioContext} from './bridge.js';` },
    bundle: true, platform: 'node', packages: 'external', loader: { '.css': 'empty' }, write: false });
  const mod = {};
  compileFunction(bundle.outputFiles[0].text, ['module', 'require'])(mod, createRequire(import.meta.url));
  const { Browser, StudioContext } = mod.exports;
  const html = renderToStaticMarkup(createElement(StudioContext.Provider,
    { value: { call: () => assert.fail('request on render') } }, createElement(Browser)));
  assert.match(html, /aria-label="Web address"/);
  assert.match(html, /localhost:3000/);
  assert.match(html, /localhost:5173/);
  assert.match(html, /type="submit"/);
  assert.doesNotMatch(html, /separate preview window/i);
  assert.doesNotMatch(html, /<iframe|<webview| href=| src=| action=/);
});
