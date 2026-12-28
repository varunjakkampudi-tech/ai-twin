/* Static-asset cache only. Never cache API/backend responses or tokens. */
const CACHE = 'ai-twin-static-v2';
const ASSETS = ['./', 'index.html', 'manifest.webmanifest', 'assets/app.css', 'assets/app.js', 'assets/lib.js', 'assets/content.js', 'assets/control.js', 'assets/live-status.js', 'assets/import-validate.js', 'assets/error-monitor.js', 'assets/favicon.svg'];
self.addEventListener('install', (e) => { e.waitUntil(caches.open(CACHE).then((c) => c.addAll(ASSETS)).then(() => self.skipWaiting())); });
self.addEventListener('activate', (e) => { e.waitUntil(caches.keys().then((ks) => Promise.all(ks.filter((k) => k !== CACHE).map((k) => caches.delete(k)))).then(() => self.clients.claim())); });
self.addEventListener('fetch', (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== 'GET' || url.origin !== self.location.origin || url.pathname.includes('/v1/')) return;
  e.respondWith(caches.match(e.request).then((hit) => hit || fetch(e.request).then((res) => {
    const copy = res.clone(); caches.open(CACHE).then((c) => c.put(e.request, copy)); return res;
  }).catch(() => e.request.mode === 'navigate' ? caches.match('index.html') : Response.error())));
});
