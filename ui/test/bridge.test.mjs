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
