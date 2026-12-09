/* MotoSafe Service Worker
 * 目的：支援「加入主畫面」(PWA installability)。
 * 策略：network-first（避免開發時取到舊快取），離線時回退快取的 App Shell。
 * 僅快取同源靜態檔，不快取 API 與地圖圖磚（確保資料即時）。
 */
const CACHE = "motosafe-v1";
const SHELL = ["./", "./index.html", "./style.css", "./app.js", "./manifest.json", "./icon.svg"];

self.addEventListener("install", (e) => {
  self.skipWaiting();
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).catch(() => {}));
});
self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys().then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k)))).then(() => self.clients.claim()));
});
self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  // 只處理同源 GET 的 App Shell；API / 外部圖磚一律直連網路
  if (e.request.method !== "GET" || url.origin !== location.origin || url.pathname.startsWith("/api/")) return;
  e.respondWith(
    fetch(e.request).then((resp) => {
      const copy = resp.clone();
      caches.open(CACHE).then((c) => c.put(e.request, copy)).catch(() => {});
      return resp;
    }).catch(() => caches.match(e.request).then((m) => m || caches.match("./index.html")))
  );
});
