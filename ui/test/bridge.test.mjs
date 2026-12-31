import test from 'node:test';
import assert from 'node:assert/strict';
import { connect, preference } from '../bridge.js';

test('treat content as data, resolve out-of-order calls, reject stale closures and late replies', async () => {
  const messages = [], states = [];
  global.window = { suite: { postMessage: raw => messages.push(JSON.parse(raw)) } };
  const request = connect('nonce', {epoch:0}, state => states.push(state));
  const a = request(0, 'files.open', {path: 'example.md'});
  const b = request(0, 'chat.send', {text: '</script><img src=x>'});
  assert.equal(messages[1].args.text, '</script><img src=x>');
  assert.equal(messages[1].token, 'nonce');
  window.receiveStudio({ id: messages[1].id, state:{epoch:0}, data:'ok' });
  assert.equal(await b, 'ok');
  const c = request(0, 'project.pick');
  window.receiveStudio({ id: messages[2].id, state:{epoch:1} });
  await c;
  window.receiveStudio({ id: messages[0].id, data:'previous project', state:{epoch:0} });
  await assert.rejects(a, /project changed/);
  await assert.rejects(request(0, 'files.save'), /project changed/);
  assert.equal(messages.length, 3);
  assert.deepEqual(states, [{epoch:0},{epoch:1}]);
  await assert.rejects(request(1, 'chat.send', {text:'x'.repeat(4_000_000)}), /too large/);
  const bad = request(1, 'files.save');
  window.receiveStudio({id:messages[3].id,error:'Conflict'});
  await assert.rejects(bad, /Conflict/);
  delete global.window;
});

test('disabled storage does not prevent launching the app', () => {
  assert.doesNotThrow(() => preference('theme','light'));
  assert.equal(preference('layout'), undefined);
});

test('workspace changes freeze input synchronously through publication and release on failure', async () => {
  const messages = [], root = { inert: false };
  global.window = { suite: { postMessage: raw => messages.push(JSON.parse(raw)) } };
  try {
    const request = connect('nonce', { epoch: 0 }, () => assert.equal(root.inert, true), root);
    for (const op of ['project.pick', 'project.create', 'workspace.open', 'workspace.close']) {
      const switching = request(0, op);
      assert.equal(root.inert, true);
      await assert.rejects(request(0, 'workspace.close'), /switch|changing/);
      window.receiveStudio({ id: messages.at(-1).id, error: 'Unavailable' });
      await assert.rejects(switching, /Unavailable/);
      assert.equal(root.inert, false);
    }
    const closing = request(0, 'workspace.close');
    window.receiveStudio({ id: messages.at(-1).id, state: { epoch: 1 }, data: true });
    await closing;
    assert.equal(root.inert, false);
    window.suite.postMessage = () => { throw Error(); };
    await assert.rejects(request(1, 'project.pick'), /not available/);
    assert.equal(root.inert, false);
  } finally { delete global.window; }
});

test('only a native workspace change can resolve an earlier epoch, never a stale autosave', async () => {
  const messages = [];
  global.window = { suite: { postMessage: raw => messages.push(JSON.parse(raw)) } };
  try {
    const request = connect('nonce', { epoch: 2 }, () => {});
    const draft = request(2, 'workspace.view', { drafts: {} });
    const open = request(2, 'workspace.open', { id: 'a'.repeat(32) });
    window.receiveStudio({ id: messages[1].id, state: { epoch: 3 }, data: true });
    assert.equal(await open, true);
    window.receiveStudio({ id: messages[0].id, data: true });
    await assert.rejects(draft, /project changed/);
  } finally { delete global.window; }
});
