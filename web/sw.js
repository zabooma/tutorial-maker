// Service worker for the installed app. It caches nothing: the editor always
// talks to the local server. Its only job is a friendly page when the app is
// opened while the server isn't running.
const OFFLINE = `<!doctype html><meta charset="utf-8"><title>Tutorial Maker</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>body{margin:0;height:100vh;display:grid;place-items:center;background:#16181d;color:#e6e8ee;
font:15px/1.5 -apple-system,system-ui,sans-serif}main{max-width:460px;padding:24px}
code{background:#262a33;padding:2px 6px;border-radius:4px}button{margin-top:12px;padding:6px 14px;
background:#2f7fd8;color:#fff;border:0;border-radius:6px;font:inherit;cursor:pointer}</style>
<main><h2>The editor isn't running</h2>
<p>Start it in a terminal, then reload:</p>
<p><code>tutorial-maker serve</code></p>
<button onclick="location.reload()">Reload</button></main>`;

self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', (e) => e.waitUntil(self.clients.claim()));
self.addEventListener('fetch', (e) => {
  if (e.request.mode !== 'navigate') return;   // media, API and events go straight to the server
  e.respondWith(fetch(e.request).catch(() =>
    new Response(OFFLINE, { headers: { 'Content-Type': 'text/html; charset=utf-8' } })));
});
