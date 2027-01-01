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
      const snapshot = () => ({ project: 'Field Notes', slot: 2, ...window.changes, chat: {
        id, version: busy ? 1 : 2, busy, canStop: busy, canSend: !busy, plan: [],
        queue: 0, chats, messages: id === 1 ? [...messages] : [], model: 'Fixture', ...window.changes?.chat,
      } });
      window.requests = [];
      window.payloads = [];
      const phone = window.phone = createSession({
        close() {}, resume: async () => snapshot(),
        request: async (name, args) => {
          window.requests.push(name);
          window.payloads.push(args);
          if (name === window.refuse) throw Object.assign(new Error('Finish the desktop action.'), { code: 'desktop' });
          if (name === 'state' && args?.window && window.changes.windows) {
            const row = window.changes.windows.find(item => item.id === args.window);
            if (window.holdSwitch) await new Promise(resolve => { window.release = resolve; });
            window.changes = { ...window.changes, project: row.project, slot: row.slot, window: row.id };
          }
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
        const [large, setLarge] = useState(false);
        useEffect(() => { document.documentElement.dataset.theme = light ? 'light' : 'dark'; }, [light]);
        return state.status === 'online' ? <Workspace {...{ state, phone, light, setLight, large, setLarge }}/> : null;
      }
      phone.resume().then(() => createRoot(document.getElementById('root')).render(<Screen/>));` },
    bundle: true, jsx: 'automatic', write: false,
  });
  script = bundle.outputFiles[0].text;
});
test.after(() => browser?.close());

async function workspace(t, { busy = false, width = 390, height = 844, reducedMotion = 'reduce', changes } = {}) {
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
  await page.evaluate(values => Object.assign(window, values) && null, { busy, changes });
  await page.addScriptTag({ content: script });
  await page.getByRole('log').waitFor();
  return page;
}

const button = (page, name) => page.getByRole('button', { name, exact: true });
const focused = locator => locator.evaluate(el => el === document.activeElement);
const requests = page => page.evaluate(() => window.requests);
const poll = (page, changes) => page.evaluate(data => {
  window.changes = data;
  return window.phone.poll();
}, changes);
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

test('a held Stop cannot cancel a different turn after the desktop revision changes', async t => {
  const page = await workspace(t, { busy: true });
  await button(page, 'Stop turn').focus();
  await page.keyboard.down('Space');
  await poll(page, { chat: { busy: true, canStop: true, canSend: false, version: 3 } });
  await page.getByText('New arrival').waitFor();
  await page.keyboard.up('Space');
  assert.deepEqual(await requests(page), ['state']);
  await button(page, 'Stop turn').tap();
  assert.deepEqual(await requests(page), ['state', 'stop']);
});

test('reopening a single window retires held controls even for the same chat number', async t => {
  const single = { draftScope: 'a'.repeat(32) };
  const page = await workspace(t, { changes: single });
  const input = page.getByRole('textbox', { name: 'Message' });
  await input.fill('Only for the original chat');
  await poll(page, single);
  assert.equal(await input.inputValue(), 'Only for the original chat');
  await button(page, 'New chat').focus();
  await page.keyboard.down('Space');
  await poll(page, { draftScope: 'b'.repeat(32) });
  await page.keyboard.up('Space');
  assert.deepEqual(await requests(page), ['state', 'state']);
  assert.equal(await input.inputValue(), '');
  await button(page, 'New chat').tap();
  assert.deepEqual(await requests(page), ['state', 'state', 'new']);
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
  assert.deepEqual(await nav.getByRole('button').allInnerTexts(), ['Chat', 'History', 'Agents', 'Workers', 'Tasks', 'Mission', 'Settings']);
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
  for (const name of ['Agents', 'Workers', 'Tasks', 'Mission', 'Settings']) {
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

const windows = [1, 2].map(slot => ({ project: 'Field Notes', slot, id: String(slot).repeat(32) }));
const live = { windows, window: windows[1].id, workers: [], chat: { provider: 'Test provider' },
  work: { canPrompt: true, canStart: true, promptReason: '', startReason: '' } };

test('live windows isolate drafts and send every authorized message as project work without a picker', async t => {
  const page = await workspace(t, { width: 320, height: 568, changes: live });
  const input = page.getByRole('textbox'), send = button(page, 'Send project prompt');
  assert.equal(await page.getByRole('group', { name: 'Message access' }).count(), 0);
  assert.equal(await button(page, 'Chat only').count(), 0);
  assert.equal(await button(page, 'Project work').count(), 0);
  await input.fill('A draft');
  assert.equal(await button(page, 'Send message').count(), 0);
  assert.ok(await send.isEnabled());
  await button(page, 'Open navigation').tap();
  assert.ok(await button(page, 'Field Notes · Window 2').isDisabled());
  assert.deepEqual(await requests(page), []);
  await page.evaluate(() => { window.holdSwitch = true; });
  const first = button(page, 'Field Notes · Window 1');
  await first.tap();
  await page.waitForFunction(() => !!window.release);
  assert.ok(await first.isDisabled());
  await page.evaluate(() => { window.holdSwitch = false; window.release(); });
  await page.getByRole('dialog').waitFor({ state: 'hidden' });
  assert.match(await page.locator('.topbar').innerText(), /Window 1/);
  assert.equal(await input.inputValue(), '');
  assert.ok(await send.isDisabled());
  await input.fill('Run tests');
  await send.tap();
  assert.equal(await input.inputValue(), '');
  await input.fill('Explain');
  await send.tap();
  await navigate(page, 'Field Notes · Window 2');
  assert.equal(await input.inputValue(), 'A draft');
  await send.tap();
  assert.deepEqual(await requests(page), ['state', 'work', 'work', 'state', 'work']);
  assert.deepEqual(await page.evaluate(() => window.payloads), [
    { window: windows[0].id }, { window: windows[0].id, id: 1, version: 2, text: 'Run tests' },
    { window: windows[0].id, id: 1, version: 2, text: 'Explain' },
    { window: windows[1].id }, { window: windows[1].id, id: 1, version: 2, text: 'A draft' },
  ]);
});

test('a held project send cannot cross a desktop block or silently fall back to plain chat', async t => {
  const page = await workspace(t, { changes: live });
  const input = page.getByRole('textbox'), send = button(page, 'Send project prompt');
  await input.fill('Keep this draft');
  await send.focus();
  await page.keyboard.down('Space');
  const promptReason = 'Turn on project tools on your computer.';
  await poll(page, { ...live, work: { ...live.work, canPrompt: false, promptReason } });
  await page.getByText(promptReason).waitFor();
  await page.keyboard.up('Space');
  assert.ok(await send.isDisabled());
  assert.equal(await button(page, 'Send message').count(), 0);
  assert.equal(await input.inputValue(), 'Keep this draft');
  await poll(page, live);
  assert.deepEqual(await requests(page), ['state', 'state']);
  await send.tap();
  assert.deepEqual(await requests(page), ['state', 'state', 'work']);
});

test('worker launches require fresh review of stages, desktop target, costs and tools', async t => {
  const page = await workspace(t, { width: 320, height: 568, changes: live });
  await navigate(page, 'Workers');
  const start = button(page, 'New worker'), review = button(page, 'Review launch'), confirm = button(page, 'Confirm start');
  assert.equal(await start.count(), 1);
  await start.tap();
  const stage = n => page.getByRole('textbox', { name: `Stage ${n}`, exact: true });
  assert.ok(await review.isDisabled());
  await stage(1).fill('Inspect');
  await button(page, 'Add stage').tap();
  assert.ok(await review.isDisabled());
  await stage(2).fill('Fix');
  await review.tap();
  for (const text of ['Inspect', 'Fix', 'Journal 1', 'Test provider', 'Fixture', /model charges/, /commands/]) {
    assert.ok(await page.getByText(text, { exact: true }).isVisible());
  }
  assert.ok(await page.locator('.page').evaluate(el => el.scrollWidth <= el.clientWidth));
  await confirm.focus();
  await page.keyboard.down('Space');
  await poll(page, { ...live, chat: { ...live.chat, version: 3 } });
  await confirm.waitFor({ state: 'detached' });
  await page.keyboard.up('Space');
  assert.equal(await stage(2).inputValue(), 'Fix');
  await review.tap();
  assert.deepEqual(await requests(page), ['state']);
  await confirm.tap();
  await start.tap();
  await stage(1).fill('Check');
  await review.tap();
  await confirm.tap();
  await start.tap();
  await button(page, 'Project queue').tap();
  await review.tap();
  assert.ok(await page.getByText(/queue.mjs/).isVisible());
  assert.deepEqual(await requests(page), ['state', 'workerStart', 'workerStart']);
  await confirm.tap();
  const base = { window: live.window, id: 1, version: 3 };
  assert.deepEqual(await requests(page), ['state', 'workerStart', 'workerStart', 'workerQueue']);
  assert.deepEqual(await page.evaluate(() => window.payloads.slice(1)), [
    { ...base, steps: ['Inspect', 'Fix'] }, { ...base, steps: ['Check'] }, base,
  ]);
  assert.equal(await page.evaluate(() => window.phone.read().workerDraft), null);
});

test('worker drafts survive navigation, pause and temporary refusal without restoring confirmation', async t => {
  const single = { work: live.work, chat: live.chat, workers: [] };
  const page = await workspace(t, { changes: single });
  const steps = ['Trace the failure', 'Verify the fix'];
  const tap = name => button(page, name).tap();
  const stage = n => page.getByRole('textbox', { name: `Stage ${n}`, exact: true });
  const confirm = button(page, 'Confirm start');
  await navigate(page, 'Workers');
  await tap('New worker');
  await stage(1).fill(steps[0]);
  await tap('Add stage');
  await stage(2).fill(steps[1]);
  await tap('Review launch');
  await navigate(page, 'Tasks');
  await navigate(page, 'Workers');
  assert.equal(await confirm.count(), 0);
  assert.equal(await stage(2).inputValue(), steps[1]);
  await tap('Project queue');
  await tap('Review launch');
  assert.ok(await page.locator('.launch dd').getByText('Field Notes · Window 2', { exact: true }).isVisible());
  await page.evaluate(() => window.phone.pause());
  assert.equal(await page.getByText(/queue.mjs/).count(), 0);
  await page.evaluate(() => window.phone.resume());
  await navigate(page, 'Workers');
  assert.equal(await confirm.count(), 0);
  assert.equal(await button(page, 'Project queue').getAttribute('aria-pressed'), 'true');
  assert.deepEqual(await page.evaluate(() => window.phone.read().workerDraft), { steps, queue: true });
  await tap('Review launch');
  await confirm.tap();
  await tap('Custom stages');
  await page.evaluate(() => { window.refuse = 'state'; return window.phone.poll(); });
  assert.equal(await page.getByRole('alert').textContent(), 'Finish the desktop action.');
  assert.equal(await stage(1).inputValue(), steps[0]);
  await page.evaluate(() => { window.refuse = 'workerStart'; });
  await tap('Review launch');
  await poll(page, { ...single, work: { ...single.work, canStart: false, startReason: 'Chain is busy.' } });
  assert.ok(await button(page, 'Review launch').isDisabled());
  await poll(page, single);
  await tap('Review launch');
  await confirm.tap();
  assert.match(await page.getByRole('alert').textContent(), /unconfirmed.*Workers.*Finish the desktop action\./);
  assert.equal(await confirm.count(), 0);
  for (const [i, text] of steps.entries()) assert.equal(await stage(i + 1).inputValue(), text);
  assert.equal(await page.evaluate(() => window.phone.hasDrafts()), true);
  await tap('Cancel');
  assert.equal(await page.evaluate(() => window.phone.read().workerDraft), null);
  assert.equal(await page.evaluate(() => window.phone.hasDrafts()), false);
  assert.ok(await button(page, 'New worker').isEnabled());
  assert.deepEqual(await requests(page), ['workerQueue', 'state', 'state', 'state', 'workerStart']);
});

test('worker review uses the drawer’s distinguishing window label and expires on label or draft changes', async t => {
  const twin = { ...windows[1], id: live.window.slice(0, -1) + '1' };
  const twins = { ...live, windows: [twin, windows[1]] };
  const page = await workspace(t, { width: 320, height: 568, changes: twins });
  const label = `Field Notes · Window 2 · ${live.window}`;
  assert.equal(await page.locator('.topbar span').textContent(), label);
  assert.ok(await page.locator('.topbar span').evaluate(el => el.scrollWidth <= el.clientWidth), 'the last distinguishing digit fits');
  await button(page, 'Open navigation').tap();
  assert.ok(await button(page, label).isDisabled());
  await button(page, 'Settings').tap();
  assert.ok(await page.locator('dd').getByText(label, { exact: true }).isVisible());
  await navigate(page, 'Workers');
  const review = button(page, 'Review launch'), confirm = button(page, 'Confirm start');
  await button(page, 'New worker').tap();
  await page.getByRole('textbox').fill('Inspect');
  await review.tap();
  assert.ok(await page.locator('.launch dd').getByText(label, { exact: true }).isVisible());
  assert.ok(await page.locator('.page').evaluate(el => el.scrollWidth <= el.clientWidth));
  await confirm.focus();
  await page.keyboard.down('Space');
  await poll(page, live);
  await confirm.waitFor({ state: 'detached' });
  await page.keyboard.up('Space');
  await review.focus();
  await page.keyboard.down('Space');
  await poll(page, twins);
  await page.keyboard.up('Space');
  assert.equal(await confirm.count(), 0);
  await review.tap();
  await page.evaluate(() => window.phone.editWorker(window.phone.read().data.chat, { steps: ['Revised'], queue: false }));
  assert.equal(await confirm.count(), 0);
  assert.equal(await page.getByRole('textbox').inputValue(), 'Revised');
  await review.tap();
  await poll(page, { ...twins, chat: { ...twins.chat, id: 2 } });
  assert.ok(await button(page, 'New worker').isEnabled());
  await poll(page, twins);
  assert.equal(await page.getByRole('textbox').inputValue(), 'Revised');
  assert.equal(await confirm.count(), 0);
  assert.deepEqual(await requests(page), ['state', 'state', 'state', 'state']);
});

test('Settings only reveals unavailable drafts on request and discards exactly the reviewed list', async t => {
  const third = { ...windows[0], slot: 3, id: '3'.repeat(32) };
  const page = await workspace(t, { width: 320, height: 568, changes: { ...live, windows: [...windows, third] } });
  const available = windows => poll(page, { ...live, windows });
  const message = 'Unsent private message', stage = 'Unsent private stage';
  const reveal = button(page, 'Review unavailable drafts'), discard = button(page, 'Discard unavailable drafts');
  const confirm = button(page, 'Confirm discard'), inputs = page.getByRole('textbox');
  await navigate(page, 'Field Notes · Window 1');
  await inputs.fill(message);
  await navigate(page, 'Field Notes · Window 3');
  await navigate(page, 'Workers');
  await button(page, 'New worker').tap();
  await inputs.fill(stage);
  await navigate(page, 'Field Notes · Window 2');
  assert.equal(await inputs.inputValue(), '');
  await navigate(page, 'Workers');
  assert.ok(await button(page, 'New worker').isEnabled());
  await navigate(page, 'Settings');
  assert.equal(await reveal.count(), 0);
  await available([windows[1], third]);
  assert.equal(await page.locator('textarea').count(), 0);
  assert.equal(await page.getByText(message).count(), 0);
  await reveal.tap();
  assert.equal(await inputs.inputValue(), message);
  assert.equal(await inputs.isEditable(), false);
  await discard.tap();
  await button(page, 'Keep drafts').tap();
  assert.equal(await page.evaluate(() => window.phone.read().unavailableDrafts.length), 1);
  await discard.tap();
  await confirm.focus();
  await page.keyboard.down('Space');
  await available(windows); // Same count, but now the worker draft is inaccessible instead.
  await confirm.waitFor({ state: 'detached' });
  await page.keyboard.up('Space');
  assert.equal(await page.locator('textarea').count(), 0);
  await available([windows[1]]);
  await reveal.tap();
  const drafts = await page.evaluate(() => window.phone.read().unavailableDrafts);
  assert.equal(drafts.length, 2);
  assert.ok(drafts.some(draft => draft.text.includes(stage)));
  for (const { label, text } of drafts) {
    const input = page.getByRole('textbox', { name: label, exact: true });
    assert.equal(await input.inputValue(), text);
    assert.ok(await input.evaluate(el => { el.select(); return el.readOnly && el.selectionEnd === el.value.length; }));
  }
  assert.ok(await page.locator('.page').evaluate(el => el.scrollWidth <= el.clientWidth));
  await discard.tap();
  await available([windows[1]]);
  await confirm.tap();
  assert.equal(await page.evaluate(() => window.phone.hasDrafts()), false);
  assert.equal(await reveal.count(), 0);
  assert.ok((await requests(page)).every(name => name === 'state'));
});

test('worker stage limits count Unicode characters and aggregate UTF-8 bytes', async t => {
  const page = await workspace(t, { changes: live });
  await navigate(page, 'Workers');
  const start = button(page, 'New worker'), review = button(page, 'Review launch'), add = button(page, 'Add stage');
  assert.equal(await start.count(), 1);
  await start.tap();
  const stage = n => page.getByRole('textbox', { name: `Stage ${n}`, exact: true });
  await stage(1).fill('🍏'.repeat(4001));
  assert.ok(await review.isDisabled());
  for (let i = 1; i <= 6; i++) {
    await stage(i).fill('🍏'.repeat(4000));
    await add.tap();
  }
  await stage(7).fill('🍏'.repeat(1000));
  assert.ok(await review.isEnabled());
  await stage(7).fill('🍏'.repeat(1001));
  assert.ok(await review.isDisabled());
  await button(page, 'Remove stage 7').tap();
  assert.ok(await review.isEnabled());
  for (let i = 7; i <= 32; i++) await add.click();
  assert.ok(await add.isDisabled());
  assert.deepEqual(await requests(page), []);
});

test('Workers omits queue reservation counts and shows progress after selection', async t => {
  const row = { id: 'a'.repeat(32), revision: 1, status: 'running', phase: '', done: 0, count: 1,
    canStop: true, canPause: false, canResume: false };
  const queue = { ...row, queueUnselected: true };
  const page = await workspace(t, { changes: { workers: [queue], workerTitles: true } });
  await navigate(page, 'Workers');
  await page.getByText(/Reading saved queue/).waitFor();
  assert.equal(await button(page, 'Stop chain').count(), 1);
  assert.equal(await page.getByRole('progressbar').count(), 0);
  assert.equal(await page.getByText(/Stage 1 of 1|0 of 1 complete|Title unavailable|No checklist/).count(), 0);
  await poll(page, { workers: [row] });
  await page.getByText('Stage 1 of 1').waitFor();
  assert.equal(await page.getByRole('progressbar').count(), 1);
});

test('Workers updates the current stage in place and forgets shared titles on a narrow phone', async t => {
  const run = { id: 'e'.repeat(32), revision: 7, status: 'running', done: 1, count: 3, phase: 'Waiting for approval…',
    canPause: true, canStop: true, canResume: false };
  const titles = { title: 'Prepare release', stageTitle: '文'.repeat(64) };
  const counts = { done: 1, total: 4, live: true };
  const active = { ...run, ...titles, checklist: { ...counts, current: 'Inspect assets' } };
  const page = await workspace(t, { width: 320, height: 568, changes: { workerTitles: true, workers: [active] } });
  await navigate(page, 'Workers');
  for (const text of [titles.title, titles.stageTitle, 'Stage 2 of 3', 'Inspect assets', 'Checklist · 1 of 4', run.phase]) {
    await page.getByText(text, { exact: true }).waitFor();
  }
  assert.ok(await page.locator('.page').evaluate(el => el.scrollWidth <= el.clientWidth));
  await poll(page, { workerTitles: true, workers: [{ ...active, checklist: { ...counts, done: 3 } }] });
  await page.getByText('Checklist · 3 of 4').waitFor();
  assert.equal(await page.getByText('Inspect assets').count(), 0);
  await poll(page, { workerTitles: false, workers: [{ ...run, status: 'stopped', phase: '' }] });
  await page.getByText('Stopped', { exact: true }).waitFor();
  await page.getByText(/Share worker titles/).waitFor();
  for (const value of Object.values(titles)) assert.equal(await page.getByText(value).count(), 0);
  assert.ok((await requests(page)).every(name => name === 'state'));
});

test('Workers controls target the displayed run and discard held or stale confirmations', async t => {
  const page = await workspace(t, { width: 320, height: 568 });
  const run = { id: 'a'.repeat(32), revision: 5, status: 'running', phase: 'Checking the build',
    done: 1, count: 4, canPause: true, canStop: true, canResume: false };
  const completed = { ...run, id: 'b'.repeat(32), status: 'done', phase: '', done: 4, canPause: false, canStop: false };
  const show = row => poll(page, { workers: [row, completed] });
  // Inspect the UI/session boundary as well as the action seen by the fixture transport.
  await page.evaluate(() => {
    window.controls = [];
    const act = window.phone.act;
    window.phone.act = async (name, chat, row) => {
      const { data } = window.phone.read();
      window.controls.push([name, chat === data.chat && row === data.workers[0], row.id, row.revision]);
      return act(name, chat, row);
    };
  });
  await show(run);
  await navigate(page, 'Workers');
  await page.getByText(run.phase).waitFor();
  await page.getByText('1 of 4 complete').waitFor();
  assert.equal(await button(page, 'Stop chain').count(), 1);
  assert.equal(await button(page, 'Resume').count(), 0);
  await button(page, 'Stop chain').tap();
  const id = page.getByText(run.id, { exact: true });
  assert.ok(await id.isVisible(), 'the stop confirmation identifies the full run');
  assert.ok(await id.evaluate(el => el.getBoundingClientRect().height <= parseFloat(getComputedStyle(el).lineHeight) + 1),
    'the complete ID fits on a narrow phone');
  assert.ok(await page.locator('.page').evaluate(el => el.scrollWidth <= el.clientWidth));
  await button(page, 'Cancel').tap();
  await button(page, 'Stop chain').tap();
  await button(page, 'Confirm stop').focus();
  await page.keyboard.down('Space');
  const next = { ...run, id: 'c'.repeat(32) };
  await show(next);
  await button(page, 'Confirm stop').waitFor({ state: 'detached' });
  await page.keyboard.up('Space');
  assert.deepEqual(await page.evaluate(() => window.controls), []);
  await button(page, 'Pause after stage').tap();
  const paused = { ...next, revision: 6, status: 'paused', canPause: false, canResume: true };
  await show(paused);
  assert.ok(await page.getByText(/model charges/).isVisible());
  await button(page, 'Resume').tap();
  await show({ ...paused, status: 'gate', revision: 7 });
  await button(page, 'Recheck gate').tap();
  await button(page, 'Stop chain').tap();
  await button(page, 'Confirm stop').tap();
  assert.deepEqual(await page.evaluate(() => window.controls), [
    ['workerPause', true, next.id, 5], ['workerResume', true, next.id, 6],
    ['workerResume', true, next.id, 7], ['workerStop', true, next.id, 7],
  ]);
  assert.deepEqual((await requests(page)).filter(name => name !== 'state'),
    ['workerPause', 'workerResume', 'workerResume', 'workerStop']);
});

test('Tasks separates live and saved work, including partial lists and unavailable desktops', async t => {
  const page = await workspace(t, { width: 320, height: 568 });
  const chat = { busy: true, plan: [{ text: 'Review test', status: 'in_progress' }] };
  const tasks = { count: 60, done: 26, items: [{ text: 'Check spec', status: 'completed' }, { text: 'Publish', status: 'pending' }] };
  await page.getByRole('textbox').fill('Keep this');
  await poll(page, { chat, tasks });
  await navigate(page, 'Tasks');
  for (const text of ['Review test', '26 of 60 complete', 'Check spec', 'Publish', /Showing 2 of 60/]) {
    await page.getByText(text).waitFor();
  }
  await poll(page, { chat: { ...chat, busy: false }, tasks: null });
  await page.getByText('Unfinished').waitFor();
  await page.getByText(/unavailable/i).waitFor();
  await navigate(page, 'Workers');
  await page.getByText(/Update Suite.*pair again/).waitFor();
  await poll(page, { workers: null });
  await page.getByText(/unavailable/i).waitFor();
  await poll(page, { workers: [], tasks: { count: 0, done: 0, items: [] } });
  await page.getByText(/No worker runs/).waitFor();
  await navigate(page, 'Tasks');
  await page.getByText('No saved tasks yet.').waitFor();
  assert.equal(await page.getByRole('progressbar').count(), 0);
  await navigate(page, 'Chat');
  assert.equal(await page.getByRole('textbox').inputValue(), 'Keep this');
  assert.ok((await requests(page)).every(name => name === 'state'));
});

test('the disabled composer explains the desktop block without losing its draft', async t => {
  const page = await workspace(t, { width: 320, height: 568 });
  const sendReason = 'Choose a model on your computer before sending a message.';
  await page.getByRole('textbox').fill('Try again');
  await poll(page, { chat: { canSend: false, sendReason, status: 'Ready' } });
  assert.equal(await button(page, 'Send message').isDisabled(), true);
  assert.equal(await page.locator('.activity').innerText(), sendReason);
  await page.locator('.activity').tap();
  await page.getByText(sendReason).waitFor();
  await navigate(page, 'Chat');
  assert.equal(await page.getByRole('textbox').inputValue(), 'Try again');
  assert.deepEqual(await requests(page), ['state']);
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

test('Markdown in replies stays inert and scrolls within a narrow chat in both display modes', async t => {
  const code = '  const  route = "**' + 'track'.repeat(20) + '**";\n\tshow(route);';
  const text = ['## Trail report', 'A **bold** and *quiet* `note`.', '- Supplies\n- [x] Water\n- [ ] Food',
    '3. Start\n4. Finish', '> Keep left', '```js\n' + code + '\n```',
    '| Waypoint | Elevation | Miles | Time |\n| --- | ---: | ---: | --- |\n| Creek | 745 | 5 | Morning |',
    '[Map](https://example.org/map) [blocked](javascript:alert(1)) ![ridge](https://image.invalid/track)',
    '<img src="https://image.invalid/load"><script>notMarkup()</script>'].join('\n\n');
  const messages = [{ who: 'system', text: '## System' }, { who: 'user', text: '**Raw draft**' }, { who: 'hermes', text }];
  const page = await workspace(t, { width: 320, height: 568, changes: { chat: { messages } } });
  const log = page.getByRole('log');
  assert.equal(await log.locator('.system > div').textContent(), '## System');
  assert.equal(await log.locator('.user > div').textContent(), '**Raw draft**');
  assert.equal(await log.getByRole('heading', { name: 'Trail report', level: 2 }).count(), 1);
  assert.ok(await log.locator('h2 + p').evaluate(el => parseFloat(getComputedStyle(el).marginTop) > 0));
  assert.equal(await log.locator('strong').textContent(), 'bold');
  assert.equal(await log.locator('em').textContent(), 'quiet');
  assert.equal(await log.locator('p code').textContent(), 'note');
  assert.equal(await log.locator('ul li').count(), 3);
  for (const label of ['Checked', 'Unchecked']) assert.equal(await log.getByLabel(label, { exact: true }).count(), 1);
  assert.equal(await log.locator('ol').getAttribute('start'), '3');
  assert.equal(await log.locator('blockquote').textContent(), 'Keep left');
  assert.equal(await log.locator('pre code').textContent(), code);
  assert.equal(await log.getByRole('columnheader', { name: 'Waypoint' }).count(), 1);
  assert.equal(await log.getByRole('cell', { name: 'Creek' }).count(), 1);
  assert.equal(await log.locator('img, script, a, iframe, input, button, [href], [src]').count(), 0);
  assert.match(await log.innerText(), /<script>notMarkup\(\)<\/script>/);
  await log.getByText(/Map \(https:\/\/example.org\/map\) blocked .*ridge/).tap();
  assert.equal(page.url(), 'about:blank');
  assert.deepEqual(await requests(page), []);
  const checkWidth = async () => {
    assert.ok(await log.evaluate(el => el.scrollWidth === el.clientWidth));
    for (const area of [log.locator('pre'), log.getByLabel('Table')]) {
      assert.ok(await area.evaluate(el => { el.scrollLeft = 80; return el.scrollLeft > 0; }));
    }
  };
  await checkWidth();
  await navigate(page, 'Settings');
  await page.getByRole('switch', { name: 'Dark mode' }).tap();
  await page.getByRole('switch', { name: 'Larger messages' }).tap();
  await navigate(page, 'Chat');
  assert.deepEqual(await log.locator('blockquote p').evaluate(el => {
    const { fontSize, color } = getComputedStyle(el);
    return [fontSize, color];
  }), ['19px', 'rgb(26, 29, 43)']);
  await checkWidth();
});

test('follow content growth even without a new last message, but respect scrolling up', async t => {
  const page = await workspace(t);
  const log = page.getByRole('log');
  const gap = () => log.evaluate(el => el.scrollHeight - el.scrollTop - el.clientHeight);
  // Simulate a late reflow inside the transcript without resizing the scrollport.
  const grow = () => log.evaluate(el => {
    el.querySelector('article:last-child > div').style.paddingBottom = '240px';
    return new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve())));
  });
  const messages = await page.evaluate(() => window.phone.read().data.chat.messages);
  messages.at(-2).text = 'Still streaming. '.repeat(120);
  await poll(page, { chat: { messages } });
  await grow();
  assert.ok(await gap() <= 1, 'follow same-count snapshots and delayed text reflow');
  const reading = await log.evaluate(el => { el.scrollTop -= 85; return el.scrollTop; });
  await button(page, 'Latest').waitFor();
  messages.push({ who: 'hermes', text: '## Another message\n\n```js\n  stillTyping()' });
  await poll(page, { chat: { messages } });
  await log.getByRole('heading', { name: 'Another message' }).waitFor();
  assert.equal(await log.evaluate(el => el.scrollTop), reading);
  await button(page, 'Latest').tap();
  messages.at(-1).text = 'An update. '.repeat(80);
  await poll(page, { chat: { messages } });
  assert.ok(await gap() <= 1, 'Latest resumes following later arrivals');
});

test('an arrival between scrolling up and the scroll event preserves the reading position', async t => {
  const page = await workspace(t);
  const log = page.getByRole('log');
  const reading = await log.evaluate(async el => {
    el.scrollTop -= 120;
    const position = el.scrollTop;
    await window.phone.poll();
    return position;
  });
  await page.getByText('New arrival').waitFor();
  assert.equal(await log.evaluate(el => el.scrollTop), reading);
  await button(page, 'Latest').waitFor();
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
