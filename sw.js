const CACHE_NAME = 'moex-app-v2';

// Список статических файлов для минимальной работы PWA
const STATIC_ASSETS = [
  '/',
  '/manifest.json',
  '/icon-192.png',
  '/icon-512.png'
];

// 1. Установка Service Worker и активация без ожидания закрытия вкладок
self.addEventListener('install', (event) => {
  self.skipWaiting();
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => {
      return cache.addAll(STATIC_ASSETS);
    })
  );
});

// 2. Очистка устаревших кэшей при обновлении версии
self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys().then((cacheNames) => {
      return Promise.all(
        cacheNames
          .filter((name) => name !== CACHE_NAME)
          .map((name) => caches.delete(name))
      );
    }).then(() => self.clients.claim())
  );
});

// 3. Перехват сетевых запросов
self.addEventListener('fetch', (event) => {
  const url = new URL(event.request.url);

  // Все API-запросы (/api/quotes, /api/macro и др.) и POST-запросы
  // ВСЕГДА идут напрямую на сервер FastAPI без кэширования
  if (url.pathname.startsWith('/api/') || event.request.method !== 'GET') {
    event.respondWith(fetch(event.request, { cache: 'no-store' }));
    return;
  }

  // Для HTML и статики используем стратегию Network First (сначала свежий файл с диска, если сервер недоступен — из кэша)
  event.respondWith(
    fetch(event.request)
      .then((networkResponse) => {
        if (networkResponse && networkResponse.status === 200) {
          const responseClone = networkResponse.clone();
          caches.open(CACHE_NAME).then((cache) => {
            cache.put(event.request, responseClone);
          });
        }
        return networkResponse;
      })
      .catch(() => caches.match(event.request))
  );
});