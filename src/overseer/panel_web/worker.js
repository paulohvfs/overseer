// Keeps the page itself, so that the installed app opens while the panel is closed, and says so instead of showing an error
// of the browser. What the panel tells about a project goes through /api/ and is never kept.
const PAGE = ['/', '/panel.css', '/panel.js', '/art/antigravity.svg', '/art/claude.svg', '/art/codex.svg', '/art/gear.svg', '/art/icons.svg', '/art/other.svg', '/art/overseer.svg', '/art/scene.svg'];

self.addEventListener('install', (event) => event.waitUntil(caches.open('page').then((kept) => kept.addAll(PAGE)).then(() => self.skipWaiting())));
self.addEventListener('activate', (event) => event.waitUntil(self.clients.claim()));
self.addEventListener('fetch', (event) => {
  const { origin, pathname } = new URL(event.request.url);
  if (event.request.method !== 'GET' || origin !== self.location.origin || !PAGE.includes(pathname)) return;
  event.respondWith(fetch(event.request).then(async (fresh) => {
    if (fresh.ok) await (await caches.open('page')).put(pathname, fresh.clone());
    return fresh;
  }).catch(async () => (await caches.match(pathname)) || Response.error()));
});
