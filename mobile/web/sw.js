// Cache only this build's static, same-scope files. No QR, session or relay requests.
const version = 'devtonic-companion-__VERSION__';
const assets = new Map(__ASSETS__.map(([path, integrity]) => [new URL(path, self.registration.scope).href, integrity]));
self.addEventListener('install', event => {
  event.waitUntil((async () => {
    const cache = await caches.open(version);
    await cache.addAll(Array.from(assets, ([url, integrity]) => new Request(url, { cache: 'reload', integrity })));
    // Home Screen apps and other tabs may stay open for days. Use the complete
    // new shell on the next navigation without reloading an in-progress chat.
    await self.skipWaiting();
  })());
});
self.addEventListener('activate', event => {
  event.waitUntil((async () => {
    await self.clients.claim();
    const keys = await caches.keys();
    await Promise.all(keys.filter(key => key.startsWith('devtonic-companion-') && key !== version)
      .map(key => caches.delete(key)));
  })());
});
self.addEventListener('message', event => {
  if (event.data === 'companion-build') event.source?.postMessage({ type: 'companion-build', build: '__VERSION__' });
});
self.addEventListener('fetch', event => {
  const { request } = event;
  if (request.method !== 'GET' || !assets.has(request.url)) return;
  event.respondWith(caches.open(version).then(async cache => (await cache.match(request)) || fetch(request)));
});
