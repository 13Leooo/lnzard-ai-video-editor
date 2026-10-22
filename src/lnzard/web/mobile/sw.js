'use strict';
// Network only. Never cache credentials, API responses, uploads or video bytes.
// Deliberately no fetch handler and no CacheStorage / IndexedDB usage.
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', event => event.waitUntil(self.clients.claim()));
