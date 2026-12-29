// Keeps the page itself, so that the installed app opens while the panel is closed, and says so instead of showing an error
// of the browser. What the panel tells about a project goes through /api/ and is never kept.
const PAGE = ['/', '/panel.css', '/pro.css', '/panel.js', '/art/antigravity.svg', '/art/chevron.svg', '/art/claude.svg', '/art/codex.svg', '/art/devin.svg', '/art/gear.svg', '/art/icons.svg', '/art/opencode.svg', '/art/other.svg', '/art/overseer.svg',
  '/art/pro/antigravity-gone.webp', '/art/pro/antigravity-off.webp', '/art/pro/antigravity-on-1.webp', '/art/pro/antigravity-on-2.webp', '/art/pro/antigravity-on.webp', '/art/pro/antigravity-rest.webp', '/art/pro/claude-gone.webp', '/art/pro/claude-off.webp', '/art/pro/claude-on-1.webp', '/art/pro/claude-on-2.webp', '/art/pro/claude-on.webp', '/art/pro/claude-rest.webp', '/art/pro/codex-gone.webp', '/art/pro/codex-off.webp', '/art/pro/codex-on-1.webp', '/art/pro/codex-on.webp', '/art/pro/codex-rest.webp', '/art/pro/devin-gone.webp', '/art/pro/devin-off.webp', '/art/pro/devin-on-1.webp', '/art/pro/devin-on-2.webp', '/art/pro/devin-on.webp', '/art/pro/devin-rest.webp', '/art/pro/opencode-gone.webp', '/art/pro/opencode-off.webp', '/art/pro/opencode-on-1.webp', '/art/pro/opencode-on-2.webp', '/art/pro/opencode-on.webp', '/art/pro/opencode-rest.webp', '/art/pro/other-gone.webp', '/art/pro/other-off.webp', '/art/pro/other-on-1.webp', '/art/pro/other-on-2.webp', '/art/pro/other-on.webp', '/art/pro/other-rest.webp'];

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

// The message that wakes this is empty, because it comes through the servers of the browser. What happened is asked of the
// panel itself, with a secret that only this browser and the panel know.
self.addEventListener('push', (event) => event.waitUntil(tell()));
async function tell() {
  let said = { title: 'Overseer needs you', text: 'Open it to see what happened.', project: '' };
  try {
    const subscription = await self.registration.pushManager.getSubscription();
    const secret = btoa(String.fromCharCode(...new Uint8Array(subscription.getKey('auth')))).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
    const reply = await fetch('/api/alert', { headers: { 'X-Overseer-Alert': secret }, signal: AbortSignal.timeout(8000) });
    const got = reply.ok ? await reply.json() : {};
    if (got.title) said = got;
  } catch { /* The computer is out of reach. */ }
  if (said.quiet) { // what this device still shows was dealt with on another one
    for (const old of await self.registration.getNotifications()) old.close();
    if ((await self.clients.matchAll({ type: 'window' })).some((each) => each.visibilityState === 'visible')) return;
  }
  await self.registration.showNotification(said.title, { body: said.text, tag: `overseer-${said.project}`, renotify: !said.quiet, silent: Boolean(said.quiet), icon: '/art/app-192.png', badge: '/art/badge-96.png', data: said.project });
  // The browser wants to see one for each message, or it shows one of its own. When nothing is left, it goes away after that.
  if (said.over) setTimeout(async () => { for (const old of await self.registration.getNotifications({ tag: 'overseer-' })) old.close(); }, 1500);
}
self.addEventListener('notificationclick', (event) => {
  event.notification.close();
  event.waitUntil((async () => {
    const at = event.notification.data ? `/#/${event.notification.data}` : '/';
    const windows = await self.clients.matchAll({ type: 'window' });
    const open = windows.find((each) => each.url.includes(at)) || windows[0];
    if (!open) return self.clients.openWindow(at);
    await open.focus();
    return open.navigate(at).catch(() => {});
  })());
});
