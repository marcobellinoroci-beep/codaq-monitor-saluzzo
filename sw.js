// Service worker di CodaQ Monitor (necessario per le notifiche web su iPhone/iPad).
// Versione: 202612141220
const SW_VERSION = '202612150730';
const APP_URL = './';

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

// Notifica push inviata dal controllo su GitHub Actions (anche ad app chiusa).
self.addEventListener('push', (event) => {
  let data = {};
  if (event.data) {
    try {
      data = event.data.json();
    } catch (err) {
      data = { body: event.data.text() };
    }
  }
  const title = data.title || 'CodaQ Monitor: posto disponibile!';
  const options = {
    body: data.body || 'Si è liberato un posto. Tocca per aprire.',
    icon: './icon-192.png',
    badge: './icon-192.png',
    tag: data.tag || 'codaq-disponibilita',
    renotify: true,
    data: { url: data.url || APP_URL }
  };
  event.waitUntil(self.registration.showNotification(title, options));
});

self.addEventListener('notificationclick', (event) => {
  event.notification.close();
  const target = (event.notification.data && event.notification.data.url) || APP_URL;
  event.waitUntil(
    self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then((clientList) => {
      for (const client of clientList) {
        if ('focus' in client) return client.focus();
      }
      if (self.clients.openWindow) return self.clients.openWindow(target);
    })
  );
});
