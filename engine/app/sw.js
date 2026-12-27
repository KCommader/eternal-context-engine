// Keeps a copy of the page itself (never of the notes), so it opens even while the engine is off.
const SHELL = ['/app', '/app/app.js', '/app/app.css', '/app/icon.png'];
addEventListener('install', e => e.waitUntil(caches.open('ece').then(c => c.addAll(SHELL)).then(() => skipWaiting())));
addEventListener('activate', e => e.waitUntil(clients.claim()));
addEventListener('fetch', e => {
  const path = new URL(e.request.url).pathname;
  if (e.request.method !== 'GET' || !SHELL.includes(path)) return;
  e.respondWith(fetch(e.request).then(r => {
    if (r.ok) { const copy = r.clone(); e.waitUntil(caches.open('ece').then(c => c.put(path, copy))); }
    return r;
  }).catch(() => caches.match(path)));
});
