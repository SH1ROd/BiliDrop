// Minimal Service Worker enabling Android PWA installation & Web Share Target.
const CACHE_NAME = "bilidrop-v1";

self.addEventListener("install", (event) => {
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(self.clients.claim());
});

self.addEventListener("fetch", (event) => {
  // Always network-first so share submissions and status checks are never stale.
  event.respondWith(fetch(event.request));
});
