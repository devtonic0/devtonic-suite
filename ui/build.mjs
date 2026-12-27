// Build one offline document. No development server, CDN, file fetches or node at runtime.
import { build } from 'esbuild';
import { createHash } from 'node:crypto';
import { mkdir, readdir, readFile, writeFile } from 'node:fs/promises';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

process.chdir(dirname(fileURLToPath(import.meta.url)));
const bundle = await build({
  entryPoints: ['main.jsx'], outdir: 'dist', write: false, bundle: true, minify: true,
  platform: 'browser', target: ['safari16.4', 'chrome110'], metafile: true, legalComments: 'inline',
  loader: { '.woff2': 'dataurl', '.png': 'dataurl', '.svg': 'dataurl' },
  define: { 'process.env.NODE_ENV': '"production"' },
});
const output = ext => bundle.outputFiles.find(f => f.path.endsWith(ext)).text;
const js = output('.js').replace(/\r\n?/g, '\n').replace(/<\/script/gi, '<\\/script');
const css = output('.css').replace(/<\/style/gi, '<\\/style');
const hash = createHash('sha256').update(js).digest('base64');
// wxWebView wraps RunScriptAsync in eval on WebKit. Only this exact bundle can
// start; no scripts from files, event attributes, frames or network sources.
const csp = `default-src 'none'; script-src 'sha256-${hash}' 'unsafe-eval'; script-src-attr 'none'; style-src 'unsafe-inline'; img-src data:; font-src data:; base-uri 'none'; form-action 'none'; connect-src 'none'; object-src 'none'`;
const html = `<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="${csp}">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Devtonic Suite</title><style>${css}</style></head><body>
<div id="root"></div><script>${js}</script></body></html>`;

// Include the full upstream notices for packages that actually went into the binary.
const packages = new Set();
for (const source of Object.keys(bundle.metafile.inputs)) {
  const root = source.match(/^(.*node_modules\/(?:@[^/]+\/)?[^/]+)\//)?.[1];
  if (root) packages.add(root);
}
const notices = [];
for (const root of [...packages].sort()) {
  const { name, version, license } = JSON.parse(await readFile(join(root, 'package.json'), 'utf8'));
  const files = (await readdir(root)).filter(path => /^(licen[cs]e|copying|ofl|notice)(\.|$)/i.test(path));
  // rc-new-window omits the Apache license text in its npm tarball; its parent ships it.
  if (!files.length && name === 'rc-new-window' && license === 'Apache-2.0') {
    notices.push(`${name} ${version} (${license})`, await readFile('node_modules/rc-dock/LICENSE', 'utf8'));
    continue;
  }
  if (!files.length) throw Error(`Missing license: ${name}`);
  notices.push(`${name} ${version} (${license})`, ...await Promise.all(files.sort().map(f => readFile(join(root, f), 'utf8'))));
}
await mkdir('dist', { recursive: true });
await writeFile('dist/index.html', html);
await writeFile('dist/THIRD-PARTY.txt', notices.join('\n\n'));
console.log(`Bundled ${packages.size} dependencies into ${Buffer.byteLength(html)} bytes.`);
