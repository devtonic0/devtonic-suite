import assert from 'node:assert/strict';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { build } from 'esbuild';
import { chromium } from 'playwright-core';

// Use real key events: a synthetic click misses a button changing between
// keydown and keyup. No camera, account, relay or live messages are involved.
test('finishing a turn during a held Stop never sends the next draft', async t => {
  const browser = await chromium.launch({ channel: 'chrome' });
  t.after(() => browser.close());
  const page = await browser.newPage({ offline: true });
  page.setDefaultTimeout(5000);
  const bundle = await build({
    stdin: { resolveDir: fileURLToPath(new URL('../', import.meta.url)), loader: 'jsx', contents: `
      import { useSyncExternalStore } from 'react';
      import { createRoot } from 'react-dom/client';
      import { Workspace } from './web/workspace.jsx';
      import { createSession } from './session.mjs';
      const snapshot = busy => ({ project: 'Fixture', slot: 1, chat: {
        id: 1, version: busy ? 1 : 2, busy, canStop: busy, canSend: !busy,
        queue: 0, chats: [], messages: [], model: 'Fixture',
      } });
      window.requests = [];
      const phone = createSession({
        resume: async () => snapshot(true),
        request: async name => { window.requests.push(name); return snapshot(false); },
      });
      window.finish = phone.poll;
      function Screen() {
        const state = useSyncExternalStore(phone.subscribe, phone.read);
        return <Workspace phone={phone} state={state}/>;
      }
      phone.resume().then(() => createRoot(document.body).render(<Screen/>));` },
    bundle: true, jsx: 'automatic', write: false,
  });
  await page.addScriptTag({ content: bundle.outputFiles[0].text });
  const input = page.getByRole('textbox', { name: 'Message' });
  const send = page.getByRole('button', { name: 'Send message' });
  await input.fill('Unsent draft');
  await page.getByRole('button', { name: 'Stop turn' }).focus();
  await page.keyboard.down('Space');
  await page.evaluate(() => window.finish());
  await send.waitFor();
  await page.keyboard.up('Space');
  assert.deepEqual(await page.evaluate(() => window.requests), ['state']);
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
  assert.deepEqual(await page.evaluate(() => window.requests), ['state', 'send']);
});
