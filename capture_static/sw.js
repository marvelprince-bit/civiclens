/* CivicLens service worker: keeps the page usable without signal and sends queued captures when the connection returns. */
importScripts('/queue.js');
var CACHE = 'civiclens-capture-v2';
var SHELL = ['/capture', '/capture.js', '/queue.js', '/manifest.webmanifest', '/icon.svg'];
self.addEventListener('install', function (e) { e.waitUntil(caches.open(CACHE).then(function (c) { return c.addAll(SHELL); }).then(function () { return self.skipWaiting(); })); });
self.addEventListener('activate', function (e) {
  e.waitUntil(caches.keys().then(function (ks) { return Promise.all(ks.filter(function (k) { return k !== CACHE; }).map(function (k) { return caches.delete(k); })); }).then(function () { return self.clients.claim(); }));
});
self.addEventListener('fetch', function (e) {
  var u = new URL(e.request.url);
  if (e.request.method !== 'GET' || u.origin !== location.origin || u.pathname.indexOf('/api/') === 0) return;
  e.respondWith(fetch(e.request).then(function (r) {
    if (r.ok && SHELL.indexOf(u.pathname) >= 0) { var cp = r.clone(); caches.open(CACHE).then(function (c) { c.put(e.request, cp); }); }
    return r;
  }).catch(function () { return caches.match(e.request).then(function (m) { return m || (u.pathname.indexOf('/capture') === 0 ? caches.match('/capture') : undefined); }); }));
});
self.addEventListener('sync', function (e) { if (e.tag === 'civiclens-upload') e.waitUntil(CLQ.process()); });
