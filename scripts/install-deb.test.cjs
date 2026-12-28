// The privileged helper consumes only a signed manifest and bytes on stdin.
// Test its staging path without root privileges or invoking apt.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const {spawnSync} = require('node:child_process');
const {createHash, generateKeyPairSync, sign} = require('node:crypto');
const {privateKey, publicKey} = generateKeyPairSync('ed25519');
const spki = publicKey.export({format:'der', type:'spki'}).toString('base64');
const body = Buffer.from('verified bytes');
const asset = {size:body.length, sha256:createHash('sha256').update(body).digest('hex')};
const info = {schema:1,repo:'devtonic0/devtonic-suite',version:'0.1.0a5',assets:{'devtonic-suite_0.1.0a5_amd64.deb':asset}};
function envelope(data) {
  const raw = Buffer.from(JSON.stringify(data));
  return Buffer.from(JSON.stringify({payload:raw.toString('base64'),signature:sign(null,raw,privateKey).toString('base64')})).toString('base64') + '\n';
}
const linux = process.platform === 'linux';
test('root-side staging authenticates the copied snapshot, not a user-provided pathname or hash', {skip:!linux}, () => {
  const script = 'scripts/native/install-deb';
  const code = `import runpy,io,sys
stage=runpy.run_path(sys.argv[1])['stage']
output=io.BytesIO()
stage(sys.stdin.buffer,output,sys.argv[2])
sys.stdout.buffer.write(output.getvalue())`;
  function stage(header, data, key=spki) {
    return spawnSync('/usr/bin/python3', ['-I','-B','-c',code,script,key],{input:Buffer.concat([Buffer.from(header),data])});
  }
  assert.ok(fs.statSync(script).mode & 0o100);
  const valid = envelope(info);
  const good = stage(valid,body);
  assert.equal(good.status,0,good.stderr.toString());
  assert.deepEqual(good.stdout,body);
  for (const [header,data,key] of [[valid,Buffer.alloc(body.length)],[valid,body.subarray(1)],
    [valid,Buffer.concat([body,body])], [envelope({...info,repo:'other'}),body],
    [valid,body,generateKeyPairSync('ed25519').publicKey.export({type:'spki',format:'der'}).toString('base64')],
    ['not-a-feed\n',body]]) assert.notEqual(stage(header,data,key).status,0);
});
