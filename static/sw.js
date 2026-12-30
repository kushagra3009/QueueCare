/* Lightweight QueueCare static shell Service Worker (never caches API/patient data) */
const CACHE_NAME = "queuecare-shell-v2";
const SHELL_ASSETS = [
  "/assets/styles.css",
  "/assets/common.js",
  "/assets/portal.js",
  "/assets/clinic.js",
  "/assets/patient.js",
  "/assets/reception.js",
  "/assets/poster.js",
  "/assets/display.js",
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(SHELL_ASSETS)).catch(() => {})
  );
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)))
    )
  );
  self.clients.claim();
});

self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);
  if (event.request.method !== "GET" || url.origin !== self.location.origin) {
    return;
  }
  if (!url.pathname.startsWith("/assets/")) {
    return;
  }
  event.respondWith(
    caches.match(event.request).then((cached) => {
      const net = fetch(event.request)
        .then((resp) => {
          if (resp.ok) {
            const clone = resp.clone();
            caches.open(CACHE_NAME).then((c) => c.put(event.request, clone)).catch(() => {});
          }
          return resp;
        })
        .catch(() => cached);
      return cached || net;
    })
  );
});
