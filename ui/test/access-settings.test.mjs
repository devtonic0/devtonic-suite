import test from 'node:test';
import assert from 'node:assert/strict';
import { accessLabel, linkLabel, initialAccess, changeAccess, canUnlink } from '../access-state.mjs';

test('full access never masks chat only, and permission scopes are visible', () => {
  assert.equal(accessLabel(false, { full: true }), 'Chat only');
  assert.equal(accessLabel(true, initialAccess), 'Ask first');
  assert.equal(accessLabel(true, { full: true }), 'Full access');
  assert.equal(accessLabel(true, { count: 1 }), 'Saved rules');
  assert.match(linkLabel('linked'), /linked/i);
  assert.match(linkLabel('reconnecting'), /reconnecting/i);
  assert.match(linkLabel('expired'), /expired/i);
  assert.equal(linkLabel('secret'), linkLabel('closed'));
});

test('fail closed on invalid desktop status; never merge untrusted fields', () => {
  assert.deepEqual(changeAccess({ full: 'false', count: -4, phone: 'unknown', qr: 'no' }), initialAccess);
  assert.deepEqual(changeAccess({ full: false, count: 3, phone: 'linked', other: true }),
    { full: false, count: 3, phone: 'linked' });
});

test('unavailable permissions never mask a live phone or imply a usable grant', () => {
  for (const phone of ['linked', 'reconnecting', 'closed']) {
    for (const permissions of [{ full: false, count: null }, { full: true, count: -1 }, { count: 2 }]) {
      const state = changeAccess({ ...permissions, phone, qr: 'private' });
      assert.deepEqual(state, { full: false, count: null, phone });
      assert.equal(canUnlink(state.phone), phone !== 'closed');
      assert.equal(accessLabel(true, state), 'Permissions unavailable');
      assert.equal(accessLabel(false, state), 'Chat only');
    }
  }
});
