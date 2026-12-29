import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { compileFunction } from 'node:vm';
import { buildSync } from 'esbuild';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { address, remember } from '../browser.mjs';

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

test('the docked panel is a launcher, never a page or an automatic request', () => {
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
  assert.doesNotMatch(html, /<iframe|<webview| href=| src=| action=/);
});
