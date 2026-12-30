import { build } from 'esbuild';
import Jimp from 'jimp-compact';
import { createHash } from 'node:crypto';
import { mkdir, readFile, readdir, writeFile } from 'node:fs/promises';
import { basename, join } from 'node:path';
import { fileURLToPath } from 'node:url';

process.chdir(fileURLToPath(new URL('../', import.meta.url)));
const output = 'dist/phone';
const bundle = await build({
  entryPoints: ['web/phone.jsx'], outdir: output, write: false, bundle: true, minify: true,
  platform: 'browser', target: ['safari16.4', 'chrome110'], metafile: true, jsx: 'automatic',
  define: { 'process.env.NODE_ENV': '"production"' },
});
const files = new Map(bundle.outputFiles.map(file => [basename(file.path), file.contents]));
for (const name of ['index.html', 'manifest.webmanifest']) files.set(name, await readFile('web/' + name));
const icon = await Jimp.read('icon.png');
for (const size of [180, 192, 512]) {
  const resized = icon.clone().resize(size, size, Jimp.RESIZE_BICUBIC);
  files.set(`icon-${size}.png`, await resized.getBufferAsync(Jimp.MIME_PNG));
}

const notices = [];
const dependencies = new Set(Object.keys(bundle.metafile.inputs).map(path =>
  path.match(/^(.*node_modules\/(?:@[^/]+\/)?[^/]+)\//)?.[1]).filter(Boolean));
for (const dir of [...dependencies].sort()) {
  const pkg = JSON.parse(await readFile(join(dir, 'package.json'), 'utf8'));
  notices.push(`${pkg.name} ${pkg.version}`, await readFile(join(dir, 'LICENSE'), 'utf8'));
}
files.set('THIRD-PARTY.txt', notices.join('\n\n'));
const hash = createHash('sha256');
for (const [name, data] of files) hash.update(name).update(data);
const worker = await readFile('web/sw.js', 'utf8');
const version = hash.update(worker).digest('hex').slice(0, 20);
files.set('index.html', files.get('index.html').toString().replace('__VERSION__', version));
// Don't activate a mixture of old and new files during a rolling redeploy.
const assets = ['./', ...files.keys()].map(path => {
  const data = files.get(path === './' ? 'index.html' : path);
  return [path, 'sha256-' + createHash('sha256').update(data).digest('base64')];
});
files.set('sw.js', worker.replaceAll('__VERSION__', version).replace('__ASSETS__', JSON.stringify(assets)));
await mkdir(output, { recursive: true });
// Never upload another Expo target, a stale bundle, or a symlink from dist.
for (const item of await readdir(output, { withFileTypes: true })) {
  if (!item.isFile() || !files.has(item.name)) throw Error('Unexpected contents in dist/phone. Use a clean checkout.');
}
for (const [name, data] of files) await writeFile(join(output, name), data);
console.log(`Companion ${version}: ${files.size} static files in ${output}`);
