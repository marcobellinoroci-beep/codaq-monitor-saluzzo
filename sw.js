// Service worker minimo per CodaQ Monitor (necessario per le notifiche web su iPhone/iPad).
// Versione: 202612132250
const SW_VERSION = '202612132250';

self.addEventListener('install', (event) => {
  self.skipWaiting();
});

self.addEventListener('activate', (event) => {
  // Nessuna cache dei file: elimina eventuali cache di versioni precedenti,
  // così iPhone carica sempre l'ultima versione della pagina.
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener('notificationclick', (event) => {
  event.notification.close();
  event.waitUntil(
    self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then((clientList) => {
      for (const client of clientList) {
        if ('focus' in client) return client.focus();
      }
      if (self.clients.openWindow) return self.clients.openWindow('./');
    })
  );
});
