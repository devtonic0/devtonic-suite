const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { generateKeyPairSync, verify, createHash } = require('node:crypto');
const { versionAt, makeFeed, canPublish } = require('./release.cjs');

const commit = 'a'.repeat(40);
const version = '0.1.0a5';
const repo = 'devtonic0/devtonic-suite';
const filenames = [
  'devtonic-suite_0.1.0a5_amd64.deb',
  'Devtonic-Suite-0.1.0a5-win32-x64-Setup.exe',
  'Devtonic-Suite-0.1.0a5-darwin-arm64.dmg',
];
const { publicKey, privateKey } = generateKeyPairSync('ed25519');

test('one increasing native version per main commit, stable across reruns', () => {
  assert.equal(versionAt(1), version);
  assert.equal(versionAt(2), '0.1.0a6');
  assert.equal(versionAt(1), version);
  for (const n of [0, -1, NaN, 1.5]) assert.throws(() => versionAt(n));
});

test('only a current main push on the canonical repository may publish', () => {
  const env = { GITHUB_REPOSITORY: repo, GITHUB_REF: 'refs/heads/main', GITHUB_SHA: commit, GITHUB_EVENT_NAME: 'push' };
  assert.equal(canPublish(env, commit), true);
  assert.equal(canPublish(env, 'b'.repeat(40)), false);
  for (const change of [{GITHUB_EVENT_NAME: 'pull_request'}, {GITHUB_REF:'refs/heads/test'},
    {GITHUB_REPOSITORY: 'a/fork'}, {GITHUB_REF:'refs/tags/v1.0.0'}]) {
    assert.equal(canPublish({...env, ...change}, commit), false);
  }
});

function fixture(t) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'installers-'));
  t.after(() => fs.rmSync(dir, {recursive:true, force:true}));
  for (const name of filenames) {
    fs.writeFileSync(path.join(dir, name), name);
    const hash = createHash('sha256').update(name).digest('hex');
    fs.writeFileSync(path.join(dir, name + '.sha256'), `${hash}  ${name}\n`);
  }
  return dir;
}

test('signature binds version, repository, source, names, bytes and sizes', t => {
  const dir = fixture(t);
  const envelope = makeFeed(dir, version, commit, privateKey, publicKey);
  const bytes = Buffer.from(envelope.payload, 'base64');
  assert.ok(verify(null, bytes, publicKey, Buffer.from(envelope.signature,'base64')));
  const assets = {};
  for (const name of filenames) assets[name] = {size: name.length, sha256: createHash('sha256').update(name).digest('hex')};
  assert.deepEqual(JSON.parse(bytes), {schema:1, repo, version, commit, assets});
  const other = generateKeyPairSync('ed25519').privateKey;
  assert.throws(() => makeFeed(dir, version, commit, other, publicKey));
});

test('no signing a missing, empty, foreign or unexpected installer', t => {
  const dir = fixture(t);
  const sign = () => makeFeed(dir, version, commit, privateKey, publicKey);
  const extra = path.join(dir, 'untrusted.sh');
  fs.writeFileSync(extra,'extra');
  assert.throws(sign);
  fs.unlinkSync(extra);
  assert.throws(() => makeFeed(dir, '0.1.0a6', commit, privateKey, publicKey));
  const first = path.join(dir, filenames[0]);
  fs.appendFileSync(first, 'changed');
  assert.throws(sign);
  fs.writeFileSync(first, '');
  assert.throws(sign);
  fs.unlinkSync(first);
  assert.throws(sign);
});
