import test from 'node:test';
import assert from 'node:assert/strict';
import { once } from 'node:events';
import { WebSocket } from 'ws';
import { createRelay } from '../server.mjs';

const room = 'a'.repeat(32);
const frame = '1e'.repeat(200);

async function fixture(t, options = {}) {
  const server = createRelay(options);
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  t.after(() => server.shutdown());
  return async (path = '/v1/' + room, headers) => {
    const client = new WebSocket(`ws://127.0.0.1:${server.address().port}${path}`, { headers });
    await once(client, 'open');
    return client;
  };
}

test('two peers in one room only, opaque text in both directions, no backlog on rejoin', async t => {
  const connect = await fixture(t);
  const pc = await connect();
  pc.send('ab'.repeat(50));
  const unrelated = await connect('/v1/' + 'b'.repeat(32));
  unrelated.on('message', () => assert.fail('cross-room delivery'));
  const phone = await connect();
  await assert.rejects(connect(), /403|409|429|503/);
  let incoming = once(phone, 'message');
  pc.send(frame);
  const [data, binary] = await incoming;
  assert.equal(data.toString(), frame);
  assert.equal(binary, false);
  incoming = once(pc, 'message');
  phone.send(frame);
  assert.equal((await incoming)[0].toString(), frame);
  phone.close();
  await once(phone, 'close');
  const next = await connect();
  incoming = once(pc, 'message');
  next.send(frame);
  assert.equal((await incoming)[0].toString(), frame);
});

test('rejects browser origins, credentials in query, extra paths and excess rooms', async t => {
  const connect = await fixture(t, { maxRooms: 1 });
  for (const path of ['/', '/v1/xyz', `/v1/${room}?token=bad`, `/v1/${room}/`, '/v1/' + room.toUpperCase()]) {
    await assert.rejects(connect(path), /403|404/);
  }
  await assert.rejects(connect(undefined, { Origin: 'https://unexpected.example' }), /403/);
  await connect();
  await assert.rejects(connect('/v1/' + 'c'.repeat(32)), /429|503/);
  await connect();
});

test('hosted phone can join a native peer on its own HTTPS domain, not a different site', async t => {
  const connect = await fixture(t, { hosted: true });
  const Host = 'my-relay.example.org';
  const desktop = await connect(undefined, { Host });
  await assert.rejects(connect(undefined, { Host, Origin: 'https://other.example.org' }), /403/);
  const phone = await connect(undefined, { Host, Origin: `https://${Host}` });
  const incoming = once(desktop, 'message');
  phone.send(frame);
  assert.equal((await incoming)[0].toString(), frame);
});

test('web companion is opt-in and only the configured HTTPS origin can join', async t => {
  const origin = 'https://phone.example.org';
  const connect = await fixture(t, { webOrigin: origin });
  for (const Origin of ['null', 'http://phone.example.org', origin + '.other.example', origin + '/', origin + ':9000']) {
    await assert.rejects(connect(undefined, { Origin }), /403/);
  }
  const pc = await connect();
  const phone = await connect(undefined, { Origin: origin });
  const incoming = once(pc, 'message');
  phone.send(frame);
  assert.equal((await incoming)[0].toString(), frame);
});

test('reject invalid browser origin configuration rather than falling back to a wildcard', () => {
  for (const webOrigin of ['*', 'null', 'http://phone.example.org', 'https://user@host', 'https://example.org/path',
    'https://example.org?x=1', 'https://example.org#help', 'https://example.org/', 'not a URL']) {
    assert.throws(() => createRelay({ webOrigin }), /HTTPS origin/);
  }
});

test('rejects non-envelopes and does not forward unbounded traffic', async t => {
  const connect = await fixture(t, { burst: 2 });
  const pc = await connect();
  pc.on('message', data => assert.equal(data.toString(), frame));
  for (const bad of ['hello', Buffer.from(frame), 'a'.repeat(75), '01'.repeat(262145)]) {
    const phone = await connect();
    const closed = once(phone, 'close');
    phone.send(bad);
    const [code] = await closed;
    assert.ok([1008, 1009, 1006].includes(code));
  }
  const phone = await connect();
  const closed = once(phone, 'close');
  for (let i = 0; i < 4; i++) phone.send(frame);
  assert.equal((await closed)[0], 1008);
});
