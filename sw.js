// Strategia "network-first": il frontend viene sempre scaricato dalla rete
// (riconvalidando la cache HTTP di Cloudflare Pages) e la cache locale serve solo
// come ripiego offline. Non serve più cambiare CACHE_NAME a ogni modifica.
const CACHE_NAME = 'aversa-meteo-shell';
const ASSETS_TO_CACHE = [
  './',
  './index.html',
  './privacy.html',
  './manifest.json',
  './styles.css',
  './vendor/chart.umd.min.js',
  './icons/icon-192.png',
  './icons/icon-512.png',
  './APPLE_ICON.png'
];
// Oltre questo tempo senza risposta si usa la copia in cache (rete lenta/assente).
const NETWORK_TIMEOUT_MS = 5000;

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME)
      .then((cache) => cache.addAll(ASSETS_TO_CACHE.map((url) => new Request(url, { cache: 'no-cache' }))))
  );
  self.skipWaiting();
});

self.addEventListener('activate', (event) => {
  event.waitUntil((async () => {
    const oldKeys = (await caches.keys()).filter((key) => key !== CACHE_NAME);
    await Promise.all(oldKeys.map((key) => caches.delete(key)));
    await self.clients.claim();

    // Se c'era un service worker precedente (versione cache-first), le pagine
    // aperte potrebbero mostrare un frontend vecchio: ricaricale una volta.
    if (oldKeys.length > 0) {
      const windows = await self.clients.matchAll({ type: 'window' });
      windows.forEach((client) => client.navigate(client.url).catch(() => {}));
    }
  })());
});

// Copia in cache della richiesta (per le pagine, in mancanza: index.html).
async function cachedCopy(cache, request) {
  return (await cache.match(request, { ignoreSearch: true }))
    || (request.mode === 'navigate' ? cache.match('./index.html') : undefined);
}

function timeout(ms) {
  return new Promise((_, reject) => setTimeout(() => reject(new Error('timeout')), ms));
}

// Prima la rete, la cache solo se la rete è lenta, assente o in errore.
// La richiesta di rete non viene abbandonata dopo il timeout: quando arriva,
// aggiorna comunque la cache, così la versione nuova è pronta al prossimo avvio.
function networkFirst(event) {
  const { request } = event;

  // Tiene vivo il service worker finché la copia nuova non è salvata in cache
  // (va registrato subito, durante l'evento: più tardi non è consentito).
  let aggiornamentoFinito;
  event.waitUntil(new Promise((resolve) => { aggiornamentoFinito = resolve; }));

  // Si usa l'URL: una Request di tipo "navigate" non accetta opzioni aggiuntive.
  const network = fetch(request.url, { cache: 'no-cache', credentials: 'same-origin' }).then(
    (response) => {
      if (response.ok) {
        const copia = response.clone();  // prima che la pagina legga il corpo
        caches.open(CACHE_NAME)
          .then((cache) => cache.put(request, copia))
          .catch(() => {})
          .finally(aggiornamentoFinito);
      } else {
        aggiornamentoFinito();
      }
      return response;
    },
    (err) => { aggiornamentoFinito(); throw err; }
  );

  return (async () => {
    const cache = await caches.open(CACHE_NAME);
    try {
      const response = await Promise.race([network, timeout(NETWORK_TIMEOUT_MS)]);
      // Errore temporaneo del server: meglio la copia funzionante, se c'è.
      if (response.status >= 500) {
        return (await cachedCopy(cache, request)) || response;
      }
      return response;
    } catch (err) {
      const cached = await cachedCopy(cache, request);
      if (cached) return cached;
      // Nessuna copia (es. primo avvio su rete lenta): si aspetta la rete.
      return network;
    }
  })();
}

self.addEventListener('fetch', (event) => {
  const { request } = event;
  if (request.method !== 'GET') return;

  // Dati sempre freschi, mai dalla cache
  if (request.url.includes('alert.json') || request.url.includes('open-meteo.com')) {
    event.respondWith(fetch(request, { cache: 'no-store' }));
    return;
  }

  // File dell'app (stesso dominio): prima la rete, cache solo offline
  if (new URL(request.url).origin === self.location.origin) {
    event.respondWith(networkFirst(event));
  }
  // Risorse esterne (CDN Tailwind/Chart.js, icone): gestite dal browser
});
