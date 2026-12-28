// Run in a fresh Actions checkout. No npm dependencies in the signing job.
const { execFileSync } = require('node:child_process');
const { createHash, createPrivateKey, createPublicKey, sign, verify } = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');

const repo = 'devtonic0/devtonic-suite';
const anchor = '411bee93cf1d548d8d2ac4db5d2cf2f0337ef13f'; // Last main commit before the update feed.
const key = 'MCowBQYDK2VwAyEAKuPlsod3xA885ZyL4qqbo/N6+Vaq7Keiv2N7VtpJQUo='; // Pinned Ed25519 public key (SPKI).

function versionAt(distance) {
  assert.ok(Number.isSafeInteger(distance) && distance > 0);
  return `0.1.0a${4 + distance}`;
}

function versionForCheckout() {
  const git = (...args) => execFileSync('git', args, { encoding: 'utf8' }).trim();
  assert.equal(git('rev-parse', '--is-shallow-repository'), 'false');
  git('merge-base', '--is-ancestor', anchor, 'HEAD');
  return versionAt(Number(git('rev-list', '--first-parent', '--count', `${anchor}..HEAD`)));
}

// Stamp only the disposable build checkout. Re-running a job cannot change its version.
function stamp(version) {
  const file = 'pyproject.toml';
  const project = fs.readFileSync(file, 'utf8');
  const field = /^version = "[\d.a]+"$/m;
  assert.match(project, field);
  fs.writeFileSync(file, project.replace(field, `version = "${version}"`));
  console.log(`Packaging ${repo} ${version}`);
}

function canPublish(env, main) {
  return env.GITHUB_REPOSITORY === repo && env.GITHUB_EVENT_NAME === 'push' &&
    env.GITHUB_REF === 'refs/heads/main' && env.GITHUB_SHA === main && /^[0-9a-f]{40}$/.test(main);
}

function digest(file) {
  return createHash('sha256').update(fs.readFileSync(file)).digest('hex');
}

function makeFeed(dir, version, commit, privateKey, publicKey) {
  const names = [
    `devtonic-suite_${version}_amd64.deb`,
    `Devtonic-Suite-${version}-win32-x64-Setup.exe`,
    `Devtonic-Suite-${version}-darwin-arm64.dmg`,
  ];
  assert.deepEqual(fs.readdirSync(dir).sort(), names.flatMap(name => [name, name + '.sha256']).sort());
  const assets = {};
  for (const name of names) {
    const file = path.join(dir, name);
    const info = fs.lstatSync(file);
    assert.ok(info.isFile() && info.size > 0 && info.size <= 512 * 1024 * 1024);
    const sha256 = digest(file);
    assert.equal(fs.readFileSync(file + '.sha256', 'utf8').trim(), `${sha256}  ${name}`);
    assets[name] = { size: info.size, sha256 };
  }
  const data = Buffer.from(JSON.stringify({ schema: 1, repo, version, commit, assets }));
  const signature = sign(null, data, privateKey);
  assert.ok(verify(null, data, publicKey, signature), 'Signing key differs from the application trust key');
  return { payload: data.toString('base64'), signature: signature.toString('base64') };
}

function publish() {
  const { GITHUB_SHA: commit, DEVTONIC_UPDATE_SIGNING_KEY: encoded } = process.env;
  delete process.env.DEVTONIC_UPDATE_SIGNING_KEY; // Never pass the signing key to gh.
  const version = versionForCheckout();
  const gh = (...args) => execFileSync('gh', args, { encoding: 'utf8' }).trim();
  const current = () => canPublish(process.env, gh('api', `repos/${repo}/commits/main`, '--jq', '.sha'));
  if (!current()) return console.log('Not the current main push; skipping publication.');
  const tag = `v${version}`;
  const tags = () => JSON.parse(gh('api', `repos/${repo}/git/matching-refs/tags/${tag}`));
  assert.ok(!tags().some(ref => ref.ref === `refs/tags/${tag}`), 'Tag already exists');
  const dir = 'installers';
  const privateKey = createPrivateKey({ key: Buffer.from(encoded, 'base64'), type: 'pkcs8', format: 'der' });
  const publicKey = createPublicKey({ key: Buffer.from(key, 'base64'), type: 'spki', format: 'der' });
  const feed = makeFeed(dir, version, commit, privateKey, publicKey);
  fs.writeFileSync(`${dir}/update.json`, JSON.stringify(feed) + '\n', { flag: 'wx' });
  const sums = fs.readdirSync(dir).sort().map(name => `${digest(`${dir}/${name}`)}  ${name}\n`).join('');
  fs.writeFileSync(`${dir}/SHA256SUMS`, sums, { flag: 'wx' });
  const files = fs.readdirSync(dir).sort();
  // Do not replace existing tags. Verify the server's own asset digests before discovery.
  gh('release', 'create', tag, '-R', repo, '--target', commit, '--draft', '--title', `Devtonic Suite preview ${version}`,
    '--notes-file', 'docs/release.md', ...files.map(name => `${dir}/${name}`));
  const id = gh('release', 'view', tag, '-R', repo, '--json', 'databaseId', '--jq', '.databaseId');
  const release = JSON.parse(gh('api', `repos/${repo}/releases/${id}`));
  assert.ok(release.draft && release.target_commitish === commit && release.tag_name === tag);
  assert.deepEqual(release.assets.map(a => a.name).sort(), files);
  for (const asset of release.assets) {
    assert.equal(asset.digest, `sha256:${digest(`${dir}/${asset.name}`)}`);
  }
  if (!current()) return console.log('A newer push superseded this draft.');
  assert.ok(!tags().some(ref => ref.ref === `refs/tags/${tag}`), 'Tag appeared during upload');
  console.log(gh('release', 'edit', tag, '-R', repo, '--draft=false', '--latest'));
  assert.equal(gh('api', `repos/${repo}/git/ref/tags/${tag}`, '--jq', '.object.sha'), commit);
}

if (require.main === module) {
  const mode = process.argv[2];
  if (mode === 'stamp') stamp(versionForCheckout());
  else if (mode === 'publish') publish();
  else throw Error('Expected stamp or publish');
}
module.exports = { versionAt, canPublish, makeFeed };
