import assert from 'node:assert/strict';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { build } from 'esbuild';
import { chromium } from 'playwright-core';
import './storage.browser.mjs';
import './upgrade.browser.mjs';

// Bundle the real workspace and session. Only the transport is a fixture.
let browser, script;
test.before(async () => {
  browser = await chromium.launch({ channel: 'chrome' });
  const bundle = await build({
    stdin: { resolveDir: fileURLToPath(new URL('../', import.meta.url)), loader: 'jsx', contents: `
      import { useEffect, useState, useSyncExternalStore } from 'react';
      import { createRoot } from 'react-dom/client';
      import { Workspace } from './web/workspace.jsx';
      import { createSession } from './session.mjs';
      const chats = Array.from({ length: 30 }, (_, i) => ({ id: i + 1, name: 'Journal ' + (i + 1) }));
      const messages = Array.from({ length: 40 }, (_, i) => ({ who: 'assistant', text: 'A note from the trail: ' + i }));
      let id = 1, busy = window.busy;
      const snapshot = () => ({ project: 'Field Notes', slot: 2, chat: {
        id, version: busy ? 1 : 2, busy, canStop: busy, canSend: !busy, plan: [],
        queue: 0, chats, messages: id === 1 ? [...messages] : [], model: 'Fixture',
      } });
      window.requests = [];
      const phone = window.phone = createSession({
        close() {}, resume: async () => snapshot(),
        request: async (name, args) => {
          window.requests.push(name);
          if (name === 'select') id = args.target;
          if (name === 'new') {
            id = chats.length + 1;
            chats.unshift({ id, name: 'New journal' });
          }
          if (name === 'state') messages.push({ who: 'assistant', text: 'New arrival' });
          busy = false;
          return snapshot();
        },
      });
      function Screen() {
        const state = useSyncExternalStore(phone.subscribe, phone.read);
        const [light, setLight] = useState(false);
        useEffect(() => { document.documentElement.dataset.theme = light ? 'light' : 'dark'; }, [light]);
        return state.status === 'online' ? <Workspace {...{ state, phone, light, setLight }}/> : null;
      }
      phone.resume().then(() => createRoot(document.getElementById('root')).render(<Screen/>));` },
    bundle: true, jsx: 'automatic', write: false,
  });
  script = bundle.outputFiles[0].text;
});
test.after(() => browser?.close());

async function workspace(t, { busy = false, width = 390, height = 844, reducedMotion = 'reduce' } = {}) {
  const page = await browser.newPage({ offline: true, isMobile: true, hasTouch: true, viewport: { width, height }, reducedMotion });
  const errors = [], network = [];
  page.on('pageerror', error => errors.push(error.message));
  page.on('request', request => network.push(request.resourceType()));
  t.after(async () => {
    await page.close();
    assert.deepEqual(errors, []);
    assert.deepEqual(network, []);
  });
  page.setDefaultTimeout(5000);
  await page.setContent('<!doctype html><meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover"><div id="root"></div>');
  await page.addStyleTag({ path: fileURLToPath(new URL('../web/phone.css', import.meta.url)) });
  await page.evaluate(value => { window.busy = value; }, busy);
  await page.addScriptTag({ content: script });
  await page.getByRole('log').waitFor();
  return page;
}

const button = (page, name) => page.getByRole('button', { name, exact: true });
const focused = locator => locator.evaluate(el => el === document.activeElement);
const requests = page => page.evaluate(() => window.requests);
async function rotate(page, width, height) {
  await page.setViewportSize({ width, height });
  // setViewportSize resolves before the browser dispatches resize.
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(resolve)));
}
async function navigate(page, name) {
  await button(page, 'Open navigation').tap();
  await button(page, name).tap();
  await page.getByRole('dialog').waitFor({ state: 'hidden' });
}

// Use real key events: a synthetic click misses a button changing between keydown and keyup.
test('finishing a turn during a held Stop never sends the next draft', async t => {
  const page = await workspace(t, { busy: true });
  const input = page.getByRole('textbox', { name: 'Message' });
  const send = page.getByRole('button', { name: 'Send message' });
  await input.fill('Unsent draft');
  await page.getByRole('button', { name: 'Stop turn' }).focus();
  await page.keyboard.down('Space');
  await page.evaluate(() => window.phone.poll());
  await send.waitFor();
  await page.keyboard.up('Space');
  assert.deepEqual(await requests(page), ['state']);
  assert.equal(await input.inputValue(), 'Unsent draft');

  const full = '🍏'.repeat(8000);
  await input.fill('');
  await page.keyboard.insertText(full);
  assert.equal(await input.inputValue(), full);
  await input.evaluate(el => el.setSelectionRange(2, 2));
  await page.keyboard.insertText('X');
  assert.equal((await input.inputValue()) === full, true, 'an over-limit edit must not trim the existing draft');
  await page.getByRole('alert').waitFor();
  await input.fill('Ready');
  await send.click();
  assert.deepEqual(await requests(page), ['state', 'send']);
});

test('navigation slides over the same chat, traps focus and dismisses without a request', async t => {
  const page = await workspace(t, { reducedMotion: 'no-preference' });
  const open = button(page, 'Open navigation'), close = button(page, 'Close navigation');
  const dialog = page.getByRole('dialog'), nav = page.getByRole('navigation');
  const input = page.getByRole('textbox'), log = page.getByRole('log');
  await input.fill('In progress');
  await log.evaluate(el => { window.log = el; el.scrollTop = 240; });
  await button(page, 'Latest').waitFor();
  assert.equal(await nav.count(), 0, 'no permanent bottom bar');
  assert.equal(await open.getAttribute('aria-expanded'), 'false');
  await page.evaluate(() => {
    window.slides = 0;
    document.addEventListener('transitionrun', event => {
      if (event.propertyName === 'transform' && event.target.matches('[role=dialog]')) window.slides++;
    });
  });
  await open.tap();
  await dialog.waitFor();
  assert.equal(await dialog.getAttribute('aria-modal'), 'true');
  assert.match(await dialog.textContent(), /Field Notes/);
  assert.match(await dialog.textContent(), /Window 2/);
  assert.equal(await focused(close), true);
  await page.locator('textarea').evaluate(el => el.focus());
  assert.equal(await focused(close), true, 'the chat behind the drawer is inert');
  await page.waitForFunction(() => window.slides === 1);
  assert.deepEqual(await nav.getByRole('button').allInnerTexts(), ['Chat', 'History', 'Agents', 'Mission', 'Settings']);
  assert.equal(await button(page, 'Chat').getAttribute('aria-current'), 'page');
  await page.keyboard.press('Shift+Tab');
  assert.equal(await focused(button(page, 'Settings')), true);
  await page.keyboard.press('Tab');
  assert.equal(await focused(close), true);
  await page.keyboard.press('Escape');
  await dialog.waitFor({ state: 'hidden' });
  assert.equal(await page.evaluate(() => window.slides), 2);
  assert.equal(await focused(open), true);
  await open.tap();
  await close.tap();
  assert.equal(await focused(open), true);
  await open.tap();
  await page.touchscreen.tap(380, 350);
  assert.equal(await focused(open), true);
  await navigate(page, 'Chat');
  assert.equal(await log.evaluate(el => window.log === el && el.scrollTop === 240), true);
  assert.equal(await input.inputValue(), 'In progress');
  assert.deepEqual(await requests(page), []);
});

test('all destinations fit a narrow phone; history, new chat and per-chat drafts survive navigation', async t => {
  const page = await workspace(t, { width: 320, height: 568 });
  const input = page.getByRole('textbox', { name: 'Message' });
  await input.fill('Trail draft');
  await navigate(page, 'History');
  const search = page.getByRole('searchbox');
  await search.fill('journal 28');
  await button(page, 'Open navigation').tap();
  assert.equal(await button(page, 'History').getAttribute('aria-current'), 'page');
  assert.equal(await page.evaluate(() => document.getAnimations().length), 0, 'reduced motion');
  for (const target of await page.getByRole('dialog').getByRole('button').all()) {
    const { width, height, x, y } = await target.boundingBox();
    assert.ok(width >= 44 && height >= 44 && x >= 0 && x + width <= 320 && y >= 0 && y + height <= 568);
  }
  await button(page, 'Close navigation').tap();
  assert.equal(await search.inputValue(), 'journal 28');
  await button(page, 'Journal 28').tap();
  assert.equal(await input.inputValue(), '');
  await input.fill('Another draft');
  await button(page, 'New chat').tap();
  await page.getByRole('heading', { name: 'New journal' }).waitFor();
  assert.equal(await input.inputValue(), '');
  for (const name of ['Agents', 'Mission', 'Settings']) {
    await navigate(page, name);
    await page.getByRole('heading', { name, exact: true }).waitFor();
  }
  await page.getByRole('switch', { name: 'Dark mode' }).tap();
  await page.locator('html[data-theme=light]').waitFor({ state: 'attached' });
  await navigate(page, 'History');
  await button(page, 'Journal 1').tap();
  assert.equal(await input.inputValue(), 'Trail draft');
  await navigate(page, 'History');
  await button(page, 'Journal 28').tap();
  assert.equal(await input.inputValue(), 'Another draft');
  assert.deepEqual(await requests(page), ['select', 'new', 'select', 'select']);
});

test('a draft rewraps to fit after rotation without hiding the last line', async t => {
  const page = await workspace(t, { width: 800, height: 390 });
  const input = page.getByRole('textbox');
  await input.fill('First light over the dunes, before the sun rises.');
  const wide = await input.boundingBox();
  await rotate(page, 320, 568);
  assert.ok((await input.boundingBox()).height > wide.height);
  assert.ok(await input.evaluate(el => el.scrollHeight <= el.clientHeight), 'a short wrapped draft fits');
  await rotate(page, 800, 390);
  assert.equal((await input.boundingBox()).height, wide.height);
  assert.deepEqual(await requests(page), []);
});

test('a short landscape keyboard leaves room for a warning, active turn and composer', async t => {
  const page = await workspace(t, { width: 800, height: 208, busy: true });
  const input = page.getByRole('textbox');
  await input.fill('Keep this draft');
  await input.fill('x'.repeat(8001));
  await page.getByRole('alert').waitFor();
  const composer = await page.locator('.composer').boundingBox();
  assert.ok(composer.y + composer.height <= 208, 'Chat only and the composer must stay visible');
  const log = await page.getByRole('log').boundingBox();
  assert.ok(log.height >= 44 && log.y + log.height <= composer.y);
  assert.equal(await button(page, 'New chat').isDisabled(), true);
  assert.equal(await button(page, 'Stop turn').isVisible(), true);
  await button(page, 'Dismiss').tap();
  assert.equal(await input.inputValue(), 'Keep this draft');
  assert.deepEqual(await requests(page), []);
});

test('keyboard resize follows the bottom but never pulls a reader away from earlier messages', async t => {
  const page = await workspace(t);
  const input = page.getByRole('textbox'), log = page.getByRole('log');
  const gap = () => log.evaluate(el => el.scrollHeight - el.scrollTop - el.clientHeight);
  const viewport = (height, offsetTop, scale = 1) => page.evaluate(([height, offsetTop, scale]) => {
    // Like iOS, change only the visual viewport. The layout viewport is still tall.
    Object.defineProperties(visualViewport, {
      height: { value: height, configurable: true }, offsetTop: { value: offsetTop, configurable: true },
      scale: { value: scale, configurable: true },
    });
    visualViewport.dispatchEvent(new Event('resize'));
    return new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve())));
  }, [height, offsetTop, scale]);
  await input.focus();
  assert.ok(await gap() <= 1);
  await viewport(330, 65);
  assert.ok(await gap() <= 1, 'the newest message is still visible above the keyboard');
  await input.fill('Several lines\n'.repeat(16));
  await page.waitForFunction(() => {
    const el = document.querySelector('[role=log]');
    return el.scrollHeight - el.scrollTop - el.clientHeight <= 1;
  });
  const composer = page.locator('.composer');
  const box = await composer.boundingBox();
  assert.ok(box.y + box.height <= 395 && box.y >= 65);
  assert.ok(await input.evaluate(el => el.scrollHeight > el.clientHeight));
  await viewport(150, 95, 2);
  assert.deepEqual(await composer.boundingBox(), box, 'pinch zoom must not reflow the workspace');
  await viewport(844, 0);
  await log.evaluate(el => { el.scrollTop = 225; });
  await button(page, 'Latest').waitFor();
  await viewport(290, 30);
  await page.evaluate(() => window.phone.poll());
  assert.equal(await log.evaluate(el => el.scrollTop), 225);
  await button(page, 'Latest').tap();
  assert.ok(await gap() <= 1);
  assert.deepEqual(await requests(page), ['state']);
});

// Real single-finger scrolling, including gestures that start off the transcript.
async function swipe(cdp, x, y, dy, scroller) {
  // Tapping during momentum stops the fling instead of activating the button.
  if (scroller) await scroller.evaluate(el => {
    window.settled = false;
    el.addEventListener('touchstart', () => {
      el.addEventListener('scrollend', () => { window.settled = true; }, { once: true });
    }, { once: true, passive: true });
  });
  for (let step = 0; step <= 6; step++) {
    await cdp.send('Input.dispatchTouchEvent', { type: step ? 'touchMove' : 'touchStart',
      touchPoints: [{ x, y: y + dy * step / 6 }] });
  }
  await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
  if (scroller) await scroller.page().waitForFunction(() => window.settled);
}

test('touch scroll stays inside the transcript, draft, history and short drawer, not the document', async t => {
  const page = await workspace(t);
  const cdp = await page.context().newCDPSession(page);
  const root = () => page.evaluate(() => [scrollY, document.body.scrollTop, document.documentElement.scrollTop]);
  const log = page.getByRole('log'), input = page.getByRole('textbox');
  const latest = await log.evaluate(el => el.scrollTop);
  await swipe(cdp, 170, 35, 180);
  await swipe(cdp, 160, 630, -190);
  await swipe(cdp, 170, 820, -120);
  assert.deepEqual(await root(), [0, 0, 0]);
  assert.equal(await log.evaluate(el => el.scrollTop), latest);
  await swipe(cdp, 160, 320, 215, log);
  await button(page, 'Latest').waitFor();
  assert.ok(await log.evaluate(el => el.scrollTop) < latest);
  await input.fill('A long unsent note\n'.repeat(30));
  await input.evaluate(el => { el.scrollTop = 0; });
  const box = await input.boundingBox();
  await swipe(cdp, box.x + 35, box.y + box.height - 10, -75, input);
  assert.ok(await input.evaluate(el => el.scrollTop > 0));
  await navigate(page, 'History');
  const history = page.locator('.page');
  await swipe(cdp, 200, 630, -260, history);
  assert.ok(await history.evaluate(el => el.scrollTop > 0));
  await rotate(page, 800, 260);
  await button(page, 'Open navigation').tap();
  const nav = page.getByRole('navigation');
  const rect = await nav.boundingBox();
  await swipe(cdp, rect.x + 85, rect.y + rect.height - 25, -115, nav);
  assert.ok(await nav.evaluate(el => el.scrollTop > 0));
  await swipe(cdp, 650, 220, -130);
  assert.deepEqual(await root(), [0, 0, 0]);
  await button(page, 'Settings').tap();
  await page.getByRole('heading', { name: 'Settings' }).waitFor();
  assert.deepEqual(await requests(page), []);
});

test('workspace contains Safari boundary swipes, allows zoom and unlocks when paused', async t => {
  const page = await workspace(t);
  const guarded = (selector, dy, count = 1) => page.evaluate(([selector, dy, count]) => {
    const target = document.querySelector(selector);
    function touch(type, y) {
      const touches = Array.from({ length: count }, (_, identifier) => new Touch({ identifier, target, clientY: y }));
      return !target.dispatchEvent(new TouchEvent(type, { touches, bubbles: true, cancelable: true }));
    }
    touch('touchstart', 200);
    return touch('touchmove', 200 + dy);
  }, [selector, dy, count]);
  assert.equal(await guarded('header', -50), true);
  assert.equal(await guarded('header', -50, 2), false);
  assert.equal(await guarded('[role=log]', -50), true, 'bottom boundary');
  assert.equal(await guarded('[role=log]', 50), false, 'room to scroll up');
  await page.getByRole('log').evaluate(el => { el.scrollTop = 0; });
  assert.equal(await guarded('[role=log]', 50), true, 'top boundary');
  assert.equal(await guarded('[role=log]', -50), false);
  await button(page, 'Open navigation').tap();
  await page.evaluate(() => window.phone.pause());
  assert.equal(await page.getByRole('dialog').count(), 0);
  await page.evaluate(() => {
    const tall = document.createElement('main');
    tall.className = 'connect';
    tall.style.minHeight = '1600px';
    document.body.append(tall);
    window.scrollTo(0, 210);
  });
  assert.equal(await guarded('.connect', -50), false);
  assert.equal(await page.evaluate(() => scrollY), 210);
  assert.deepEqual(await requests(page), []);
});
