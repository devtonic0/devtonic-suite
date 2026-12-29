import assert from 'node:assert/strict';
import test from 'node:test';
import { createDraftSaver } from '../chat-drafts.mjs';

test('a pending autosave cannot reinsert a just-sent prompt during admission', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  let text = 'first draft';
  const calls = [], flags = [], started = Promise.withResolvers();
  const saver = createDraftSaver(() => {
    calls.push(text);
    return calls.length === 1 ? started.promise : Promise.resolve(true);
  }, value => flags.push(value));
  saver.schedule(350);
  t.mock.timers.tick(350);
  text = 'sent';
  saver.schedule(350);
  saver.pause();
  started.resolve(true);
  await Promise.resolve();
  t.mock.timers.tick(1000);
  assert.deepEqual(calls, ['first draft']);
  assert.equal(flags.at(-1), true);
  text = 'follow up';
  saver.schedule(350);
  t.mock.timers.tick(1000);
  assert.equal(calls.length, 1);
  saver.resume();
  t.mock.timers.tick(0);
  await Promise.resolve();
  assert.deepEqual(calls, ['first draft', 'follow up']);
  assert.equal(flags.at(-1), false);
});

test('rejection restores autosave while unmount cancels a late admission', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const flags = [], calls = [];
  const saver = createDraftSaver(async () => { calls.push('rejected draft'); return false; }, value => flags.push(value));
  saver.schedule(350);
  saver.pause();
  saver.resume();
  t.mock.timers.tick(0);
  await Promise.resolve();
  assert.equal(flags.at(-1), true);
  saver.pause();
  saver.dispose();
  saver.resume();
  t.mock.timers.tick(1000);
  assert.equal(calls.length, 1);
});
