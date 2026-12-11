/* ===== MotoSafe 機車路線風險導航 前端 =====
 * 流程：目前位置(起點) → 輸入地址(目的地) → 三路線比較(最佳/最安全/折衷) → 跟隨導航
 * 地圖：MapLibre GL + OpenFreeMap liberty 向量圖磚（免金鑰，3D 建築可上色）
 * 資料：全部來自本專案 FastAPI 後端（嚴謹模型，10,393 路口）
 */
"use strict";

const API = "";
const RCOL = ["#34A853", "#FBBC04", "#FA7B17", "#EA4335"];
const TAIPEI = { center: [121.5435, 25.0478], zoom: 12.4 };
const SCU = [121.5429, 25.0956]; // 東吳士林校區附近（定位失敗時的示範起點）

const state = {
  screen: "search",      // search | compare | nav
  wx: "auto",            // auto | clear | rain
  pitched: false,
  showRisk: true,        // 事故風險圖層
  showHotspots: true,    // 路線事故熱區標記
  show3dBuild: true,     // 3D 建築（泛用輕量 extrusion）
  showPoc: false,        // 真實建物屬性 PoC（Overture，南京東路/敦化北路）
  panel: "route",        // route | layers（桌面 rail 當前面板）
  start: null, startLabel: "",
  end: null, endLabel: "",
  routes: [], selected: null, roleMap: {}, cards: [], data: null,
  nav: {
    active: false, following: true, voice: true, role: "balanced",
    steps: [], coords: [], stepIdx: 0, pos: null, watchId: null, sim: null,
    offCount: 0, lastSpoken: -1, totalDist: 0, totalDur: 0,
  },
};

/* ---------- 地圖 ---------- */
const map = new maplibregl.Map({
  container: "map",
  // Positron：低飽和度、清爽、高辨識度（符合 Cool Map 的日間地圖方向）
  style: "https://tiles.openfreemap.org/styles/positron",
  center: TAIPEI.center,
  zoom: TAIPEI.zoom,
  pitch: 0,
  attributionControl: { compact: true },
});

/* ---------- DOM 小工具 ---------- */
const $ = (id) => document.getElementById(id);
const toast = (msg, ms = 2400) => {
  const t = $("toast"); t.textContent = msg; t.classList.remove("hidden");
  clearTimeout(toast._t); toast._t = setTimeout(() => t.classList.add("hidden"), ms);
};

/* ---------- 幾何工具 ---------- */
function haversine(a, b) {
  const R = 6371000, r = Math.PI / 180;
  const dLat = (b[1] - a[1]) * r, dLon = (b[0] - a[0]) * r;
  const s = Math.sin(dLat / 2) ** 2 + Math.cos(a[1] * r) * Math.cos(b[1] * r) * Math.sin(dLon / 2) ** 2;
  return 2 * R * Math.asin(Math.sqrt(s));
}
function bearing(a, b) {
  const r = Math.PI / 180, d = 180 / Math.PI;
  const y = Math.sin((b[0] - a[0]) * r) * Math.cos(b[1] * r);
  const x = Math.cos(a[1] * r) * Math.sin(b[1] * r) - Math.sin(a[1] * r) * Math.cos(b[1] * r) * Math.cos((b[0] - a[0]) * r);
  return (Math.atan2(y, x) * d + 360) % 360;
}
function nearestOnRoute(pos, coords) {
  let bi = 0, bd = Infinity;
  for (let i = 0; i < coords.length; i++) { const d = haversine(pos, coords[i]); if (d < bd) { bd = d; bi = i; } }
  return { index: bi, dist: bd };
}
function remainDist(coords, index, pos) {
  let s = haversine(pos, coords[index]);
  for (let i = index; i < coords.length - 1; i++) s += haversine(coords[i], coords[i + 1]);
  return s;
}
function densify(coords, stepM) {
  const out = [];
  for (let i = 0; i < coords.length - 1; i++) {
    const a = coords[i], b = coords[i + 1], n = Math.max(1, Math.floor(haversine(a, b) / stepM));
    for (let k = 0; k < n; k++) { const t = k / n; out.push([a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t]); }
  }
  out.push(coords[coords.length - 1]);
  return out;
}
const fmtDist = (m) => (m < 950 ? Math.max(0, Math.round(m / 10) * 10) + " 公尺" : (m / 1000).toFixed(1) + " 公里");
const fmtMin = (s) => Math.max(1, Math.round(s / 60));
const etaStr = (remSec) => {
  const d = new Date(Date.now() + remSec * 1000);
  return String(d.getHours()).padStart(2, "0") + ":" + String(d.getMinutes()).padStart(2, "0");
};

/* ---------- 動態偏好、spring 與手勢底部面板 ---------- */
const REDUCE = () => matchMedia("(prefers-reduced-motion: reduce)").matches;
// 動量投射（Apple「Designing Fluid Interfaces」指數衰減式），px/s → 投射位移 px
function project(v, dr = 0.995) { return (v / 1000) * dr / (1 - dr); }

/* 可拖曳 sheet：手機才啟用。拖曳時 1:1 跟手（直接寫 transform、無過場），
 * 放開以帶速度的臨界阻尼 spring 收合到最近的 snap；可隨時中斷重新導向。 */
function makeSheet(el, opts) {
  let dragging = false, startPointer = 0, startY = 0, hist = [];
  const H = () => el.getBoundingClientRect().height;
  const setY = (y) => { el._ty = y; el.style.transform = `translateY(${y}px)`; };
  const stopSpring = () => { if (el._raf) { cancelAnimationFrame(el._raf); el._raf = null; } };
  function spring(to, v0, done) {
    stopSpring();
    if (REDUCE()) { setY(to); done && done(); return; }
    let x = el._ty || 0, v = v0 || 0, last = performance.now();
    const k = 170, c = 26; // 臨界阻尼：無回彈、優雅收斂（response ≈ 0.4s）
    const frame = (now) => {
      const dt = Math.min((now - last) / 1000, 0.032); last = now;
      v += (-k * (x - to) - c * v) * dt; x += v * dt;
      if (Math.abs(x - to) < 0.5 && Math.abs(v) < 8) { setY(to); el._raf = null; done && done(); return; }
      setY(x); el._raf = requestAnimationFrame(frame);
    };
    el._raf = requestAnimationFrame(frame);
  }
  function onDown(e) {
    if (innerWidth >= 768) return;                 // 僅手機啟用手勢
    if (e.target.closest("button")) return;        // 按鈕點擊不觸發拖曳
    stopSpring();                                  // 中斷進行中的 spring，從目前位置接手
    dragging = true; el.setAttribute("data-dragging", "");
    startPointer = e.clientY; startY = el._ty || 0;
    hist = [{ y: e.clientY, t: performance.now() }];
    try { el.setPointerCapture(e.pointerId); } catch (_) {}
  }
  function onMove(e) {
    if (!dragging) return;
    const snaps = opts.snaps(H()), minY = Math.min(...snaps);
    let y = startY + (e.clientY - startPointer);
    if (y < minY) y = minY - (minY - y) * 0.2;     // 頂端橡皮筋，不硬停
    setY(y);
    hist.push({ y: e.clientY, t: performance.now() }); if (hist.length > 6) hist.shift();
  }
  function onUp() {
    if (!dragging) return; dragging = false; el.removeAttribute("data-dragging");
    const h = H(), snaps = opts.snaps(h);
    let v = 0;
    if (hist.length >= 2) { const a = hist[0], b = hist[hist.length - 1], dt = (b.t - a.t) / 1000; if (dt > 0) v = (b.y - a.y) / dt; }
    const projected = (el._ty || 0) + project(v);
    if (opts.dismissAt && projected > opts.dismissAt(h)) {
      spring(h, v, () => { el.style.transform = ""; el._ty = 0; opts.onDismiss && opts.onDismiss(); });
      return;
    }
    let to = snaps[0];
    for (const s of snaps) if (Math.abs(projected - s) < Math.abs(projected - to)) to = s;
    spring(to, v);
  }
  (opts.handles || []).filter(Boolean).forEach((h) => h.addEventListener("pointerdown", onDown));
  window.addEventListener("pointermove", onMove, { passive: true });
  window.addEventListener("pointerup", onUp);
  window.addEventListener("pointercancel", onUp);
  return {
    openTo(y = 0) {
      if (innerWidth >= 768) { el.style.transform = ""; el._ty = 0; return; }
      setY(H()); spring(y);                        // 由下方滑入到目標位置
    },
    clear() { stopSpring(); el.style.transform = ""; el._ty = 0; },
  };
}

/* ---------- 標記與位置指標 ---------- */
let startMarker = null, endMarker = null, puckMarker = null, hotspotMarkers = [];
function makeMk(kind) { const el = document.createElement("div"); el.className = "mk " + kind; return new maplibregl.Marker({ element: el, anchor: "bottom" }); }
function placeMarker(which, ll) {
  const key = which === "start" ? "startMarker" : "endMarker";
  if (!window[key]) window[key] = makeMk(which === "start" ? "a" : "b");
  window[key].setLngLat(ll).addTo(map);
}
function placePuck(ll, heading) {
  if (!puckMarker) { const el = document.createElement("div"); el.className = "puck"; puckMarker = new maplibregl.Marker({ element: el, rotationAlignment: "map" }); }
  puckMarker.setLngLat(ll).addTo(map);
  if (heading != null && isFinite(heading)) puckMarker.setRotation(heading);
}

/* ---------- 3D 建築上色 ---------- */
function colorizeBuildings() {
  const style = map.getStyle(); if (!style || !style.layers) return;
  style.layers.filter((l) => l.type === "fill-extrusion").forEach((l) => { try { map.removeLayer(l.id); } catch (e) {} });
  if (!map.getSource("openmaptiles") || map.getLayer("moto-buildings")) return;
  let before; for (const l of map.getStyle().layers) { if (l.type === "symbol") { before = l.id; break; } }
  try {
    map.addLayer({
      id: "moto-buildings", type: "fill-extrusion", source: "openmaptiles", "source-layer": "building",
      minzoom: 14,   // 僅拉近時出現，不干擾路網總覽；作為空間理解輔助
      layout: { visibility: state.show3dBuild ? "visible" : "none" },
      paint: {
        // 自然城市色漸層：低樓暖米、中樓暖褐、高樓轉冷灰藍，增添層次但仍克制
        "fill-extrusion-color": ["interpolate", ["linear"],
          ["coalesce", ["get", "render_height"], ["get", "height"], 3],
          0, "#EFE7D6", 12, "#E8D8BD", 30, "#DCC6A1", 60, "#CBBBA2", 120, "#B7B2BE", 220, "#A6A8C2"],
        "fill-extrusion-height": ["coalesce", ["get", "render_height"], ["get", "height"], 3],
        "fill-extrusion-base": ["coalesce", ["get", "render_min_height"], ["get", "min_height"], 0],
        "fill-extrusion-opacity": 0.82,
      },
    }, before);
  } catch (e) { /* 某些圖磚無建築資料時略過 */ }
}
function setBuildingsVisible(v) { try { map.setLayoutProperty("moto-buildings", "visibility", v ? "visible" : "none"); } catch (e) {} }

/* ---------- 底圖上色：為 positron 注入克制的自然色（公園綠、水藍、主幹道對比）---------- */
function colorizeBaseMap() {
  const layers = (map.getStyle() && map.getStyle().layers) || [];
  const GREEN = "#CFE7C7", WATER = "#A9D4EC", ROAD_HI = "#F6E2B8", ROAD_HI_CASE = "#EBCF96";
  for (const l of layers) {
    const id = l.id.toLowerCase();
    try {
      if (l.type === "fill") {
        if (id.includes("water")) map.setPaintProperty(l.id, "fill-color", WATER);
        else if (/park|wood|grass|green|forest|golf|pitch|cemeter|scrub|meadow|garden|recreation|farmland|landcover|vegetation/.test(id))
          map.setPaintProperty(l.id, "fill-color", GREEN);
      } else if (l.type === "line") {
        if (id.includes("water") || id.includes("river") || id.includes("waterway")) map.setPaintProperty(l.id, "line-color", WATER);
        else if (/motorway|trunk/.test(id) && id.includes("case")) map.setPaintProperty(l.id, "line-color", ROAD_HI_CASE);
        else if (/motorway|trunk/.test(id)) map.setPaintProperty(l.id, "line-color", ROAD_HI);
      }
    } catch (e) {}
  }
}

/* ---------- PoC：真實建物屬性（Overture，南京東路/敦化北路小範圍）----------
 * 誠實原則：Overture/OSM 在此區「外牆/屋頂顏色」非空比例≈0%，故「不宣稱真實顏色」，
 * 僅以「建物用途(class，≈74%)」做中性低飽和配色；高度用真實 height，缺值以樓層×3.2 推估，
 * 皆無則用預設值。避免與泛用 extrusion 重疊造成 Z-fighting：PoC 開啟時隱藏泛用建築。 */
const POC_CENTER = [121.5495, 25.0523];   // 南京東路/敦化北路周邊
// 用途→中性低飽和色（非真實外牆色；僅供視覺區分）
const POC_PALETTE = [
  "apartments", "#E3DACB", "residential", "#E7DECF", "commercial", "#DAD7CC",
  "retail", "#E0D6C4", "office", "#D2D3CE", "hotel", "#DED2C0",
  "school", "#D8DFCF", "kindergarten", "#D8DFCF", "hospital", "#E0D2CE",
  "temple", "#E2CBB6", "industrial", "#D6D4CF",
];
let _pocLoaded = false;
async function addPocBuildings() {
  if (_pocLoaded) return;
  let gj; try { gj = await (await fetch(`${API}/poc_buildings_nje.geojson`)).json(); } catch (e) { toast("PoC 建物資料載入失敗"); return; }
  // 解析高度：真實 h → 樓層 fl×3.2 → 預設 9m
  for (const f of gj.features) {
    const p = f.properties || {};
    p.hh = (typeof p.h === "number" && p.h > 0) ? p.h
         : (typeof p.fl === "number" && p.fl > 0) ? +(p.fl * 3.2).toFixed(1) : 9;
    p.src = (typeof p.h === "number" || typeof p.fl === "number") ? "data" : "default";
  }
  if (!map.getSource("poc-build")) map.addSource("poc-build", { type: "geojson", data: gj });
  else map.getSource("poc-build").setData(gj);
  let before; for (const l of map.getStyle().layers) { if (l.type === "symbol") { before = l.id; break; } }
  if (!map.getLayer("poc-buildings")) {
    map.addLayer({
      id: "poc-buildings", type: "fill-extrusion", source: "poc-build",
      layout: { visibility: "none" },
      paint: {
        "fill-extrusion-color": ["match", ["get", "cls"], ...POC_PALETTE, "#DED8CE"],
        "fill-extrusion-height": ["get", "hh"],
        "fill-extrusion-base": 0,
        // 有真實/推估高度者較實、預設者較透明，誠實呈現資料可信度差異
        "fill-extrusion-opacity": 0.9,
      },
    }, before);
  }
  _pocLoaded = true;
}
async function togglePoc(v) {
  if (v) {
    await addPocBuildings();
    try { map.setLayoutProperty("poc-buildings", "visibility", "visible"); } catch (e) {}
    setBuildingsVisible(false);   // 隱藏泛用建築，避免重疊/Z-fighting
    map.flyTo({ center: POC_CENTER, zoom: 16, pitch: 62, bearing: -18, duration: 900 });
    toast("PoC：Overture 建物（依用途配色、樓層推估高度）");
  } else {
    try { map.setLayoutProperty("poc-buildings", "visibility", "none"); } catch (e) {}
    setBuildingsVisible(state.show3dBuild);   // 還原泛用建築
  }
}

/* ---------- 地圖資料圖層（風險點 + 路線）---------- */
const emptyFC = () => ({ type: "FeatureCollection", features: [] });
function addMapData() {
  if (!map.getSource("risk-pts")) {
    map.addSource("risk-pts", { type: "geojson", data: emptyFC() });
    map.addLayer({
      id: "risk-pts-layer", type: "circle", source: "risk-pts",
      layout: { visibility: state.showRisk ? "visible" : "none" },
      paint: {
        "circle-radius": ["interpolate", ["linear"], ["zoom"], 11, 2.5, 14, 4.5, 17, 8],
        "circle-color": ["match", ["get", "level"], 0, RCOL[0], 1, RCOL[1], 2, RCOL[2], 3, RCOL[3], "#888"],
        "circle-opacity": 0.8,
        "circle-stroke-width": ["case", ["get", "alert"], 1.5, 0],
        "circle-stroke-color": "#fff",
      },
    });
  }
  if (!map.getSource("routes-src")) {
    map.addSource("routes-src", { type: "geojson", data: emptyFC() });
    map.addLayer({
      id: "routes-casing", type: "line", source: "routes-src",
      layout: { "line-cap": "round", "line-join": "round" },
      paint: { "line-color": "#FFFFFF", "line-width": ["case", ["get", "sel"], 11, 7], "line-opacity": 0.9 },
    });
    map.addLayer({
      id: "routes-line", type: "line", source: "routes-src",
      layout: { "line-cap": "round", "line-join": "round" },
      paint: {
        "line-color": ["case", ["get", "sel"], "#1A73E8", "#9AA7B4"],
        "line-width": ["case", ["get", "sel"], 7, 4.5],
        "line-opacity": ["case", ["get", "sel"], 1, 0.75],
      },
    });
  }
  refreshRisk();
}
map.on("load", () => { colorizeBaseMap(); colorizeBuildings(); addMapData(); applyLayerState(); loadBbox(); autoLocate(); });
map.on("style.load", () => { colorizeBaseMap(); colorizeBuildings(); addMapData(); });

/* ---------- 風險點（框內載入）---------- */
let bboxTimer = null, _riskFC = null;
map.on("moveend", () => { clearTimeout(bboxTimer); bboxTimer = setTimeout(loadBbox, 250); });
async function loadBbox() {
  if (!state.showRisk || map.getZoom() < 12 || state.screen === "nav") return;
  const b = map.getBounds();
  const q = new URLSearchParams({ min_lon: b.getWest(), min_lat: b.getSouth(), max_lon: b.getEast(), max_lat: b.getNorth(), max_points: 2500 });
  try {
    const r = await fetch(`${API}/api/intersections/bbox?${q}`);
    const j = await r.json();
    _riskFC = {
      type: "FeatureCollection",
      features: j.points.map((p) => ({
        type: "Feature", geometry: { type: "Point", coordinates: [p.lon, p.lat] },
        properties: { osmid: p.osmid, level: p.risk_level, alert: p.extreme_risk_alert },
      })),
    };
    refreshRisk();
  } catch (e) {}
}
function refreshRisk() { const s = map.getSource("risk-pts"); if (s && _riskFC) s.setData(_riskFC); }
function setRiskVisible(v) { try { map.setLayoutProperty("risk-pts-layer", "visibility", v ? "visible" : "none"); } catch (e) {} }

/* 點風險點 → 詳細；點空白 → 設目的地 */
map.on("click", "risk-pts-layer", (e) => { if (!e.features[0]) return; if (armedPick) return; e.originalEvent._hit = true; showDetail(e.features[0].properties.osmid); });
map.on("mouseenter", "risk-pts-layer", () => (map.getCanvas().style.cursor = "pointer"));
map.on("mouseleave", "risk-pts-layer", () => (map.getCanvas().style.cursor = ""));
let armedPick = null, startChosen = false;   // armedPick：取點模式；startChosen：使用者是否已自選起點（避免定位回呼覆蓋）
function disarmPick() { armedPick = null; $("startPinBtn").classList.remove("armed"); $("endPinBtn").classList.remove("armed"); }
map.on("click", (e) => {
  if (e.originalEvent._hit || state.screen === "nav") return;
  const ll = [e.lngLat.lng, e.lngLat.lat];
  const label = `地圖座標 ${ll[1].toFixed(4)}, ${ll[0].toFixed(4)}`;
  if (armedPick === "start") { setStart(ll, label, false); startChosen = true; toast("已設為起點，可按「規劃路線」"); }
  else { setEndCoord(ll, label); toast("已設為目的地，可按「規劃路線」"); }
  disarmPick();
});

/* ---------- SHAP 因子長條 ---------- */
function shapBars(factors) {
  const fs = (factors || []).slice(0, 4);
  if (!fs.length) return "<div class='factor'>無突出因素</div>";
  const maxAbs = Math.max(...fs.map((f) => Math.abs(f.shap_value)), 1e-6);
  return `<div class="shap">` + fs.map((f) => {
    const up = !/降低|減少|下降/.test(f.effect || "");   // 預設視為提高風險
    const w = Math.max(6, Math.round(Math.abs(f.shap_value) / maxAbs * 100));
    return `<div class="shap-row">
      <div class="shap-top"><b>${f.label}</b><span class="shap-eff">${up ? "↑提高" : "↓降低"}　${f.shap_value >= 0 ? "+" : ""}${f.shap_value.toFixed(3)}</span></div>
      <div class="shap-bar"><i class="${up ? "shap-up" : "shap-down"}" style="width:${w}%"></i></div>
    </div>`;
  }).join("") + `</div>`;
}

/* ---------- 路口詳細 ---------- */
async function showDetail(osmid) {
  try {
    const r = await fetch(`${API}/api/intersection/${osmid}`); if (!r.ok) return;
    const d = await r.json(), p = d.probabilities;
    $("detailBody").innerHTML = `
      <h3>路口 #${d.osmid}</h3>
      <span class="lvl" style="background:${RCOL[d.risk_level]}">${d.risk_label}</span>
      <div style="font-size:13px;color:var(--text-2)">風險分數 <b style="color:var(--text)">${Math.round(d.risk_score_0_100)}</b> / 100　岔路數 ${d.street_count ?? "—"}</div>
      <div class="prob">${["低", "中", "高", "極高"].map((n) => `<div><div class="pv">${(p[n] * 100).toFixed(0)}%</div>${n}</div>`).join("")}</div>
      <div class="factors"><div style="font-size:12px;color:var(--text-2);margin-bottom:2px">主要影響因子（SHAP，統計關聯非因果）</div>${shapBars(d.top_factors)}</div>
      <div class="detail-note">長條長度＝該因子對此分類的 SHAP 影響大小；<span style="color:var(--risk-3)">紅＝提高</span>、<span style="color:var(--safe)">綠＝降低</span>風險模型輸出。風險分數為等級縮放值，非事故發生機率。</div>`;
    $("detail").classList.remove("hidden");
    if (innerWidth < 768) detailSheet.openTo(0);
  } catch (e) {}
}
$("detailClose").onclick = () => { $("detail").classList.add("hidden"); detailSheet.clear(); };

/* ---------- 定位與地址 ---------- */
function setStart(ll, label, fly) { state.start = ll; state.startLabel = label; $("startInput").value = label; placeMarker("start", ll); if (fly) map.flyTo({ center: ll, zoom: 15 }); }
function setEndCoord(ll, label) { state.end = ll; state.endLabel = label; $("endInput").value = label; placeMarker("end", ll); }
function autoLocate(force) {
  // force=true：使用者主動按「目前位置」鈕；否則為載入時自動定位（不覆蓋使用者已自選的起點）
  if (!navigator.geolocation) { if (force) toast("此裝置無法定位，請輸入地址或點地圖"); else if (!startChosen) setStart(SCU, "示範起點（東吳士林）", false); return; }
  navigator.geolocation.getCurrentPosition(
    (pos) => { if (force || !startChosen) { setStart([pos.coords.longitude, pos.coords.latitude], "目前位置", true); startChosen = true; } },
    () => {
      if (force) toast("無法取得定位，請輸入地址或點地圖");
      else if (!startChosen) { setStart(SCU, "示範起點（東吳士林）", false); toast("無法取得定位，先用示範起點，可手動輸入"); }
    },
    { enableHighAccuracy: true, timeout: 8000 }
  );
}
async function geocode(q) {
  // 走後端代理：Google Geocoding 優先、Nominatim 後備（金鑰留在伺服器端）
  const r = await fetch(`${API}/api/geocode?q=${encodeURIComponent(q)}`);
  const j = await r.json();
  return j.found ? [j.lon, j.lat] : null;
}
async function geocodeEnd(q) {
  if (!q.trim()) return false;
  try { const ll = await geocode(q); if (!ll) { toast("找不到此地址，可改用地標名稱（如「東吳大學」）或直接點地圖設定"); return false; } setEndCoord(ll, q); map.flyTo({ center: ll, zoom: 15 }); return true; }
  catch (e) { toast("搜尋失敗，請直接點地圖設定"); return false; }
}
async function geocodeStart(q) {
  if (!q.trim()) return false;
  try { const ll = await geocode(q); if (!ll) { toast("找不到起點地址"); return false; } setStart(ll, q, true); startChosen = true; return true; }
  catch (e) { return false; }
}
$("endInput").addEventListener("keydown", (e) => { if (e.key === "Enter") geocodeEnd(e.target.value); });
$("startInput").addEventListener("keydown", (e) => { if (e.key === "Enter" && e.target.value !== "目前位置") geocodeStart(e.target.value); });
$("locateBtn").onclick = () => autoLocate(true);
// 在地圖上點選起點／終點：按圖釘鈕「武裝」下一次地圖點擊
$("startPinBtn").onclick = () => {
  const on = armedPick !== "start"; disarmPick();
  if (on) { armedPick = "start"; $("startPinBtn").classList.add("armed"); toast("請在地圖上點選起點"); }
};
$("endPinBtn").onclick = () => {
  const on = armedPick !== "end"; disarmPick();
  if (on) { armedPick = "end"; $("endPinBtn").classList.add("armed"); toast("請在地圖上點選終點"); }
};

// 規劃前確保起／終點已解析（輸入了地址但沒按 Enter 也能用）
async function ensurePoint(which) {
  const isStart = which === "start";
  const input = isStart ? $("startInput") : $("endInput");
  const cur = isStart ? state.start : state.end;
  const curLabel = isStart ? state.startLabel : state.endLabel;
  const v = input.value.trim();
  if (isStart && v === "目前位置" && cur) return true;   // 使用目前位置
  if (cur && (v === "" || v === curLabel)) return true;   // 已設定且輸入未變更
  if (v === "") { if (!cur) toast(isStart ? "請設定起點：輸入地址、按定位或點地圖" : "請設定終點：輸入地址或點地圖"); return !!cur; }
  return isStart ? await geocodeStart(v) : await geocodeEnd(v);  // 輸入了新地址 → 地理編碼
}

/* ---------- 路線規劃 ---------- */
async function planRoute(overrideStart) {
  if (!overrideStart) {
    if (!(await ensurePoint("start"))) { $("startInput").focus(); return null; }
  }
  const s = overrideStart || state.start;
  if (!s) { toast("請先設定起點：輸入地址、按定位或點地圖"); return null; }
  if (!(await ensurePoint("end"))) { $("endInput").focus(); return null; }
  const body = { start: s, end: state.end, alternatives: true };
  if (state.wx === "rain") body.weather_override = { is_raining: true };
  if (state.wx === "clear") body.weather_override = { is_raining: false };
  const r = await fetch(`${API}/api/route/plan`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  if (!r.ok) throw new Error(await r.text());
  return r.json();
}
function setPlanData(data) {
  state.data = data; state.routes = data.routes;
  const rec = data.recommended;
  state.roleMap = { fast: rec.fastest_route_index, safe: rec.safest_route_index, balanced: rec.balanced_route_index ?? rec.fastest_route_index };
  // 每一條不同的實體路線各一張卡；卡上標註它所拿到的角色徽章（最快/最安全/推薦）。
  const roleByIdx = {};
  for (const [role, idx] of Object.entries(state.roleMap)) { (roleByIdx[idx] = roleByIdx[idx] || []).push(role); }
  state.cards = state.routes.map((rt, idx) => ({ idx, roles: roleByIdx[idx] || [] }));
  // 排序：推薦(折衷)優先，其餘依行車時間由短到長
  state.cards.sort((a, b) => {
    const ra = a.roles.includes("balanced") ? 0 : 1, rb = b.roles.includes("balanced") ? 0 : 1;
    if (ra !== rb) return ra - rb;
    return state.routes[a.idx].duration_s - state.routes[b.idx].duration_s;
  });
}
// 路線取捨標語（Cool Map 式）：以真實 API 結果比較「最安全」與「最快」路線
function hiCount(rt) { return (rt.summary.level_counts["2"] || 0) + (rt.summary.level_counts["3"] || 0); }
function renderTradeoff() {
  const el = $("tradeoff"); if (!el) return;
  const fi = state.roleMap.fast, si = state.roleMap.safe;
  const rf = state.routes[fi], rs = state.routes[si];
  if (fi == null || si == null || fi === si || !rf || !rs) { el.classList.add("hidden"); return; }
  const dMin = fmtMin(rs.duration_s) - fmtMin(rf.duration_s);
  const dHot = hiCount(rf) - hiCount(rs);
  const dScore = Math.round(rf.mean_risk_score_adjusted - rs.mean_risk_score_adjusted);
  const timePart = dMin > 0 ? `多花 ${dMin} 分鐘` : (dMin < 0 ? `還快 ${-dMin} 分鐘` : "時間相近");
  let gain;
  if (dHot > 0) gain = `可避開 ${dHot} 處已識別的歷史事故熱區`;
  else if (dScore > 0) gain = `路線風險分可降低 ${dScore}`;
  else { el.classList.add("hidden"); return; }   // 無取捨優勢則不顯示，避免誤導
  el.innerHTML = `<span class="ti">🛡️</span><span>選「最安全路線」比最快路線${timePart}，${gain}。</span>`;
  el.classList.remove("hidden");
}
function primaryRole(roles) { for (const r of ["balanced", "safe", "fast"]) if (roles.includes(r)) return r; return null; }
function roleOf(idx) { for (const r of ["balanced", "safe", "fast"]) if (state.roleMap[r] === idx) return r; return "balanced"; }

async function doPlanAndCompare() {
  toast("路線規劃中…");
  let data; try { data = await planRoute(); } catch (e) { toast("規劃失敗，請確認起訖點或稍後再試"); return; }
  if (!data) return;
  setPlanData(data);
  state.selected = state.roleMap.balanced;
  renderCards();
  drawRoutes(false);
  fitRoutes();
  showCompare();
}

const ROLE_META = {
  fast: { name: "最佳路線", badge: "最快", cls: "fast" },
  safe: { name: "最安全路線", badge: "最安全", cls: "safe" },
  balanced: { name: "相對快速且安全", badge: "推薦", cls: "balanced" },
};
function renderCards() {
  const data = state.data;
  $("routeCards").innerHTML = state.cards.map((c) => {
    const rt = state.routes[c.idx], pr = primaryRole(c.roles);
    const name = pr ? ROLE_META[pr].name : "替代路線";
    const mins = fmtMin(rt.duration_s), km = (rt.distance_m / 1000).toFixed(1);
    const hi = (rt.summary.level_counts["2"] || 0) + (rt.summary.level_counts["3"] || 0);
    const score = rt.mean_risk_score_adjusted;
    const badges = c.roles.map((r) => `<span class="badge ${ROLE_META[r].cls}">${ROLE_META[r].badge}</span>`).join("") || `<span class="badge alt">替代</span>`;
    return `<div class="rcard ${c.idx === state.selected ? "sel" : ""}" data-i="${c.idx}">
      <div class="rtop"><span class="rname">${name}</span><span class="badges">${badges}</span></div>
      <div class="rbig">${mins} <small>分鐘</small></div>
      <div class="rbar"><i style="width:${Math.min(100, score)}%;background:${RCOL[rt.summary.max_risk_level]}"></i></div>
      <div class="rmeta"><div>距離 <b>${km}</b> km</div><div>風險分 <b>${Math.round(score)}</b></div><div>高風險路口 <b>${hi}</b></div></div>
    </div>`;
  }).join("");
  $("routeCards").querySelectorAll(".rcard").forEach((el) => el.onclick = () => { state.selected = +el.dataset.i; renderCards(); drawRoutes(false); });
  renderTradeoff();
  $("explanation").textContent = data.explanation;
  const dq = data.data_quality;
  $("dataQuality").textContent = `路線來源：${dq.osrm === "osrm" ? "OSRM" : "直線估計（OSRM 不可用）"}　天氣：${data.weather.condition}（${dq.weather}）　說明：${dq.explanation === "gemini" ? "Gemini" : "規則式"}`;
  $("weatherInfo").textContent = data.weather.is_raining ? "🌧 雨天情境" : "☀ 晴天情境";
  const n = state.routes.length;
  $("compareSub").textContent = `${n} 條路線供比較`;
}

function drawRoutes(navMode) {
  const src = map.getSource("routes-src"); if (!src) return;
  const feats = state.routes.map((rt, i) => ({ type: "Feature", geometry: { type: "LineString", coordinates: rt.geometry }, properties: { sel: i === state.selected } }));
  src.setData({ type: "FeatureCollection", features: navMode ? feats.filter((f) => f.properties.sel) : feats });
  drawRouteHotspots();
}
function drawRouteHotspots() {
  hotspotMarkers.forEach((m) => m.remove()); hotspotMarkers = [];
  if (!state.showHotspots) return;
  const rt = state.routes[state.selected]; if (!rt) return;
  (rt.hotspots || []).filter((h) => h.risk_level >= 2).forEach((h) => {
    const el = document.createElement("div"); el.className = "mk"; el.style.background = RCOL[h.risk_level]; el.style.cursor = "pointer";
    const mk = new maplibregl.Marker({ element: el, anchor: "bottom" }).setLngLat([h.lon, h.lat]).addTo(map);
    el.onclick = () => showDetail(h.osmid); hotspotMarkers.push(mk);
  });
}
function fitRoutes() {
  const all = state.routes.flatMap((r) => r.geometry); if (!all.length) return;
  const lons = all.map((c) => c[0]), lats = all.map((c) => c[1]);
  const mob = innerWidth < 768;
  map.fitBounds([[Math.min(...lons), Math.min(...lats)], [Math.max(...lons), Math.max(...lats)]],
    { padding: { top: mob ? 150 : 40, bottom: mob ? Math.round(innerHeight * 0.5) : 40, left: mob ? 40 : 430, right: 40 }, pitch: 0 });
}

/* ---------- 畫面切換 ---------- */
function showCompare() {
  state.screen = "compare";
  $("comparePanel").classList.remove("hidden");
  if (innerWidth < 768) {
    compareSheet.openTo(0);
  } else {
    compareSheet.clear();
    // 桌面：規劃完成後自動收合「路線規劃」面板，讓比較面板升到頂端不被遮擋
    $("searchCard").classList.add("collapsed");
    $("routeCollapse").textContent = "›";
  }
}
function expandRoutePanel() {
  $("searchCard").classList.remove("collapsed");
  $("routeCollapse").textContent = "‹";
}
$("compareClose").onclick = () => { $("comparePanel").classList.add("hidden"); compareSheet.clear(); expandRoutePanel(); state.screen = "search"; };
$("planBtn").onclick = doPlanAndCompare;
$("startNavBtn").onclick = () => startNav(state.selected);

/* ---------- 導航（跟隨）---------- */
function glyph(s) {
  const t = s.type, m = s.modifier || "";
  if (t === "arrive") return "◉";
  if (t === "roundabout" || t === "rotary") return "↻";
  if (m === "uturn") return "↩";
  if (m.includes("left")) return m.includes("slight") ? "↖" : "←";
  if (m.includes("right")) return m.includes("slight") ? "↗" : "→";
  return "↑";
}
/* ---- 語音：優先挑裝置上的中文「女聲」（實際聲音視裝置而定；要改男聲改 VOICE_GENDER 即可）---- */
const VOICE_GENDER = "female";   // "female" | "male"
const FEMALE_HINTS = ["mei-jia", "meijia", "hsiaochen", "yating", "hanhan", "xiaoxiao", "xiaoyi", "zhiyu", "shanshan", "google 國語", "google mandarin", "female", "女"];
const MALE_HINTS = ["yunjhe", "zhiwei", "kangkang", "yunyang", "liang", "male", "男"];
let ttsVoice = null;
function pickVoice() {
  if (!("speechSynthesis" in window)) return;
  const all = speechSynthesis.getVoices();
  const zh = all.filter((v) => /zh/i.test(v.lang));
  if (!zh.length) { ttsVoice = null; return; }
  const tw = zh.filter((v) => /tw|hant/i.test(v.lang));
  const pool = tw.length ? tw : zh;
  const want = VOICE_GENDER === "male" ? MALE_HINTS : FEMALE_HINTS;
  const avoid = VOICE_GENDER === "male" ? FEMALE_HINTS : MALE_HINTS;
  let pick = pool.find((v) => want.some((n) => v.name.toLowerCase().includes(n)));
  if (!pick) pick = pool.find((v) => !avoid.some((n) => v.name.toLowerCase().includes(n)));
  ttsVoice = pick || pool[0];
}
if ("speechSynthesis" in window) { pickVoice(); speechSynthesis.onvoiceschanged = pickVoice; }

function speak(t) {
  if (!state.nav.voice || !("speechSynthesis" in window)) return;
  try {
    const u = new SpeechSynthesisUtterance(t);
    u.lang = "zh-TW"; u.rate = 1.05;
    if (!ttsVoice) pickVoice();
    if (ttsVoice) u.voice = ttsVoice;
    speechSynthesis.cancel(); speechSynthesis.speak(u);
  } catch (e) {}
}

/* ---- 路線風險：分數 → 等級徽章（與地圖圖例同色系）---- */
function riskBand(score) {
  const s = Number(score) || 0;
  if (s >= 75) return { lvl: 3, label: "極高" };
  if (s >= 55) return { lvl: 2, label: "高" };
  if (s >= 30) return { lvl: 1, label: "中" };
  return { lvl: 0, label: "低" };
}
function setNavRisk(score) {
  const b = riskBand(score), el = $("navRisk");
  if (!el) return;
  el.textContent = b.label;
  el.style.background = RCOL[b.lvl];
  el.style.color = (b.lvl === 1) ? "#4A3800" : "#fff";   // 黃底用深字確保可讀性
}
function startNav(idx) {
  const rt = state.routes[idx]; if (!rt) { toast("請先選擇路線"); return; }
  state.screen = "nav"; state.selected = idx;
  const n = state.nav;
  n.active = true; n.following = true; n.role = roleOf(idx);
  n.steps = (rt.steps && rt.steps.length) ? rt.steps.slice()
    : [{ text: "出發", type: "depart", location: rt.geometry[0] }, { text: "抵達目的地", type: "arrive", location: rt.geometry[rt.geometry.length - 1] }];
  n.coords = rt.geometry.slice();
  n.hotspots = rt.hotspots || [];
  n.lastCam = null;
  n.stepIdx = 0; n.lastSpoken = -1; n.offCount = 0; n.totalDist = rt.distance_m; n.totalDur = rt.duration_s;
  $("searchCard").classList.add("hidden"); $("comparePanel").classList.add("hidden"); compareSheet.clear(); $("legend").classList.add("hidden");
  $("navBanner").classList.remove("hidden"); $("navBar").classList.remove("hidden");
  setNavRisk(rt.mean_risk_score_adjusted);
  setRiskVisible(false);
  drawRoutes(true);
  map.easeTo({ center: n.coords[0], zoom: 17, pitch: 60, bearing: bearing(n.coords[0], n.coords[1] || n.coords[0]), duration: 900 });
  speak("開始導航。" + (n.steps[0] ? n.steps[0].text : ""));
  startTracking();
  onPos(n.coords[0][0], n.coords[0][1], null);
}
function startTracking() {
  stopTracking();
  if (navigator.geolocation) {
    state.nav.watchId = navigator.geolocation.watchPosition(
      (p) => onPos(p.coords.longitude, p.coords.latitude, isFinite(p.coords.heading) ? p.coords.heading : null),
      () => toast("定位不可用，可按「示範」查看導航效果"),
      { enableHighAccuracy: true, maximumAge: 1000, timeout: 12000 }
    );
  }
}
function stopTracking() { if (state.nav.watchId != null) { try { navigator.geolocation.clearWatch(state.nav.watchId); } catch (e) {} state.nav.watchId = null; } }

function onPos(lon, lat, heading) {
  const n = state.nav; if (!n.active) return;
  const pos = [lon, lat]; n.pos = pos;
  placePuck(pos, heading);
  const near = nearestOnRoute(pos, n.coords);
  const steps = n.steps; let i = n.stepIdx;
  while (i < steps.length - 1 && haversine(pos, steps[i].location) < 22) i++;
  n.stepIdx = i;
  const tgt = steps[i], dMan = haversine(pos, tgt.location);
  $("manDist").textContent = (tgt.type === "arrive" && dMan < 40) ? "即將抵達" : fmtDist(dMan);
  $("manInstr").textContent = tgt.text;
  $("manIcon").textContent = glyph(tgt);
  if (n.voice && i !== n.lastSpoken && dMan < 150) { speak(tgt.text); n.lastSpoken = i; }
  const remain = remainDist(n.coords, near.index, pos);
  $("navRemain").textContent = fmtDist(remain);
  $("navEta").textContent = etaStr(n.totalDist > 0 ? n.totalDur * (remain / n.totalDist) : 0);
  if (haversine(pos, n.coords[n.coords.length - 1]) < 25) { arrive(); return; }
  if (near.dist > 60) n.offCount++; else n.offCount = 0;
  if (n.offCount >= 3) { n.offCount = 0; reroute(pos); }
  // 前方高風險路口警示（真實歷史熱點，≤150m，不閃爍）
  let wH = null, wD = Infinity;
  for (const h of n.hotspots) {
    if (h.risk_level < 2) continue;
    const d = haversine(pos, [h.lon, h.lat]);
    if (d < 150 && d < wD) { wD = d; wH = h; }
  }
  const warnEl = $("navWarn");
  if (wH) { warnEl.textContent = `⚠ 前方約 ${fmtDist(wD)}　${wH.risk_label}路口（歷史事故熱點）`; warnEl.style.background = RCOL[wH.risk_level]; warnEl.classList.remove("hidden"); }
  else warnEl.classList.add("hidden");
  // 跟隨相機：僅更新中心與方位（傾斜/縮放在導航開始時設好，不每幀重設以免跳動）
  if (n.following) {
    const b = (heading != null && isFinite(heading)) ? heading : bearing(n.coords[Math.max(0, near.index)], n.coords[Math.min(n.coords.length - 1, near.index + 1)]);
    const moved = !n.lastCam || haversine(pos, n.lastCam) > 2;   // 小於 2m 的抖動不重置相機
    if (moved) {
      n.lastCam = pos;
      if (REDUCE()) map.jumpTo({ center: pos, bearing: b, zoom: 17, pitch: 60 });
      else map.easeTo({ center: pos, bearing: b, zoom: 17, pitch: 60, duration: 650, easing: (t) => t });
    }
  }
}
function arrive() { speak("您已抵達目的地"); toast("🏁 已抵達目的地"); setTimeout(endNav, 1800); }
async function reroute(pos) {
  toast("偏離路線，重新規劃…");
  let data; try { data = await planRoute(pos); } catch (e) { return; }
  if (!data || !state.nav.active) return;
  setPlanData(data);
  const idx = state.roleMap[state.nav.role] ?? 0, rt = state.routes[idx];
  state.selected = idx;
  const n = state.nav;
  n.steps = (rt.steps && rt.steps.length) ? rt.steps.slice() : n.steps;
  n.coords = rt.geometry.slice(); n.stepIdx = 0; n.lastSpoken = -1; n.totalDist = rt.distance_m; n.totalDur = rt.duration_s;
  setNavRisk(rt.mean_risk_score_adjusted);
  drawRoutes(true); speak("路線已更新");
}
function endNav() {
  const n = state.nav; n.active = false; stopTracking();
  if (n.sim) { clearInterval(n.sim); n.sim = null; $("simBtn").classList.remove("active"); }
  $("navBanner").classList.add("hidden"); $("navBar").classList.add("hidden"); $("navWarn").classList.add("hidden");
  $("searchCard").classList.remove("hidden"); if (innerWidth >= 768) $("legend").classList.remove("hidden");
  setRiskVisible(state.showRisk);
  state.screen = "compare"; $("comparePanel").classList.remove("hidden");
  if (innerWidth < 768) compareSheet.openTo(0); else compareSheet.clear();
  drawRoutes(false); fitRoutes();
}
$("endNavBtn").onclick = endNav;
$("voiceBtn").onclick = () => { state.nav.voice = !state.nav.voice; $("voiceBtn").classList.toggle("active", state.nav.voice); if (!state.nav.voice && "speechSynthesis" in window) speechSynthesis.cancel(); toast(state.nav.voice ? "語音開啟" : "語音關閉"); };
$("simBtn").onclick = () => {
  const n = state.nav;
  if (n.sim) { clearInterval(n.sim); n.sim = null; $("simBtn").classList.remove("active"); return; }
  if (!n.active) { toast("請先開始導航"); return; }
  $("simBtn").classList.add("active"); n.following = true;
  const path = densify(n.coords, 14); let k = 0;
  n.sim = setInterval(() => {
    if (!n.active || k >= path.length) { clearInterval(n.sim); n.sim = null; $("simBtn").classList.remove("active"); return; }
    const p = path[k], q = path[Math.min(path.length - 1, k + 1)];
    onPos(p[0], p[1], bearing(p, q)); k++;
  }, 240);
  toast("示範行駛中（無需實際移動）");
};

/* ---------- 浮動控制 ---------- */
$("tiltBtn").onclick = () => { state.pitched = !state.pitched; map.easeTo({ pitch: state.pitched ? 55 : 0, duration: 500 }); $("tiltBtn").classList.toggle("active", state.pitched); };
$("recenterBtn").onclick = () => { if (state.nav.active && state.nav.pos) { state.nav.following = true; map.easeTo({ center: state.nav.pos, zoom: 17, pitch: 60, duration: 500 }); } else if (state.start) map.flyTo({ center: state.start, zoom: 15 }); };
$("homeBtn").onclick = () => map.flyTo({ center: TAIPEI.center, zoom: TAIPEI.zoom, pitch: 0, bearing: 0 });

/* 天氣情境切換 */
document.querySelectorAll(".seg-btn").forEach((b) => b.onclick = () => {
  document.querySelectorAll(".seg-btn").forEach((x) => x.classList.remove("active"));
  b.classList.add("active"); state.wx = b.dataset.wx;
  if (state.screen === "compare") doPlanAndCompare();
});

/* 使用者拖動地圖時暫停跟隨（導航中）*/
map.on("dragstart", () => { if (state.nav.active) state.nav.following = false; });

/* ---------- 手勢底部面板實體（手機）---------- */
const compareSheet = makeSheet($("comparePanel"), {
  handles: [$("panelHandle"), $("comparePanel").querySelector(".panel-head")],
  snaps: (h) => [0, Math.max(0, h - 210)],          // 全開 / 窺視（露出標題＋部分卡片）
  dismissAt: (h) => Math.max(0, h - 210) + 120,     // 由窺視再下拉夠多 → 關閉
  onDismiss: () => { $("comparePanel").classList.add("hidden"); state.screen = "search"; },
});
const detailSheet = makeSheet($("detail"), {
  handles: [$("detail")],
  snaps: () => [0],
  dismissAt: (h) => h * 0.32,                        // 下滑約 1/3 高度即關閉
  onDismiss: () => { $("detail").classList.add("hidden"); },
});
const layerSheet = makeSheet($("layerPanel"), {
  handles: [$("layerHandle"), $("layerPanel").querySelector(".panel-head")],
  snaps: (h) => [0],
  dismissAt: (h) => h * 0.3,
  onDismiss: () => closeLayers(),
});

/* ================= Cool Map 式面板切換（rail / 收合 / 圖層）================= */
const SVG = {
  warn: '<path d="M12 4 2 20h20L12 4Z"/><path d="M12 10v5M12 18h.01"/>',
  pin: '<path d="M12 21s7-6.5 7-12a7 7 0 1 0-14 0c0 5.5 7 12 7 12Z"/><circle cx="12" cy="9" r="2.3"/>',
  bldg: '<path d="M5 21V5l7-2v18M12 21V9l6 2v10"/><path d="M3 21h18"/>',
  dots: '<circle cx="7" cy="8" r="1.6"/><circle cx="14" cy="7" r="1.6"/><circle cx="10" cy="14" r="1.6"/><circle cx="17" cy="15" r="1.6"/>',
  clock: '<circle cx="12" cy="12" r="8"/><path d="M12 8v4l3 2"/>',
  umbrella: '<path d="M12 3a8 8 0 0 1 8 8H4a8 8 0 0 1 8-8Z"/><path d="M12 11v7a2.5 2.5 0 0 0 5 0"/>',
};
// 真實圖層（有資料、可操作）＋ 待整合（無資料，停用、標示清楚，不做假按鈕）
const LAYER_DEFS = [
  { id: "risk", icon: "warn", name: "事故風險圖層", desc: "10,393 路口歷史風險分級（框內載入）", get: () => state.showRisk,
    set: (v) => { state.showRisk = v; setRiskVisible(v); if (v) loadBbox(); } },
  { id: "hotspot", icon: "pin", name: "路線事故熱區標記", desc: "所選路線上的高風險路口", get: () => state.showHotspots,
    set: (v) => { state.showHotspots = v; drawRouteHotspots(); } },
  { id: "build3d", icon: "bldg", name: "3D 建築", desc: "泛用輕量量體，輔助空間理解，拉近時可見", get: () => state.show3dBuild,
    set: (v) => { state.show3dBuild = v; if (!state.showPoc) setBuildingsVisible(v); } },
  { id: "poc", icon: "bldg", name: "真實建物屬性 PoC", desc: "南京東路／敦化北路：Overture 建物，依用途配色、樓層推估高度", get: () => state.showPoc,
    set: (v) => { state.showPoc = v; togglePoc(v); } },
  { id: "accpoints", icon: "dots", name: "歷史事故點位", desc: "A1／A2 個別事故點位（原始點位資料待載入後端）", soon: true },
  { id: "timeband", icon: "clock", name: "時段分布篩選", desc: "日間／夜間／尖峰重算（需原始事故時間欄位）", soon: true },
  { id: "shelter", icon: "umbrella", name: "騎樓／遮蔽圖層", desc: "可遮雨路段（資料待整合）", soon: true },
];
function buildLayerPanel() {
  $("layerList").innerHTML = LAYER_DEFS.map((L) => {
    const soon = !!L.soon;
    const toggle = soon
      ? `<label class="toggle"><input type="checkbox" disabled><span class="track"></span><span class="thumb"></span></label>`
      : `<label class="toggle"><input type="checkbox" data-layer="${L.id}" ${L.get() ? "checked" : ""}><span class="track"></span><span class="thumb"></span></label>`;
    return `<div class="layer-row ${soon ? "soon" : ""}">
      <span class="layer-ico ico-${L.id}"><svg viewBox="0 0 24 24" class="ico" aria-hidden="true">${SVG[L.icon]}</svg></span>
      <span class="layer-txt">
        <span class="layer-name">${L.name}${soon ? '<span class="tag-soon">待整合</span>' : ""}</span>
        <span class="layer-desc">${L.desc}</span>
      </span>
      ${toggle}
    </div>`;
  }).join("");
  $("layerList").querySelectorAll('input[data-layer]').forEach((inp) => {
    inp.addEventListener("change", () => {
      const def = LAYER_DEFS.find((d) => d.id === inp.dataset.layer);
      def.set(inp.checked); saveLayerPrefs();
    });
  });
}
function saveLayerPrefs() {
  try { localStorage.setItem("motosafe.layers", JSON.stringify({ risk: state.showRisk, hotspot: state.showHotspots, build3d: state.show3dBuild })); } catch (e) {}
}
function loadLayerPrefs() {
  try {
    const p = JSON.parse(localStorage.getItem("motosafe.layers") || "{}");
    if (typeof p.risk === "boolean") state.showRisk = p.risk;
    if (typeof p.hotspot === "boolean") state.showHotspots = p.hotspot;
    if (typeof p.build3d === "boolean") state.show3dBuild = p.build3d;
  } catch (e) {}
}
loadLayerPrefs();

function openLayers() {
  state.panel = "layers";
  $("infoPanel").classList.add("hidden"); infoSheet.clear();
  $("railInfo") && $("railInfo").classList.remove("active");
  $("railLayers") && $("railLayers").classList.add("active");
  $("railRoute") && $("railRoute").classList.remove("active");
  $("layerPanel").classList.remove("hidden");
  buildLayerPanel();
  if (innerWidth < 768) layerSheet.openTo(0); else layerSheet.clear();
}
function closeLayers() {
  state.panel = "route";
  $("layerPanel").classList.add("hidden"); layerSheet.clear();
  $("railLayers") && $("railLayers").classList.remove("active");
  $("railRoute") && $("railRoute").classList.add("active");
}
$("railLayers").onclick = () => { state.panel === "layers" && !$("layerPanel").classList.contains("hidden") ? closeLayers() : openLayers(); };
$("railRoute").onclick = () => { closeLayers(); closeInfo(); expandRoutePanel(); };
$("layerClose").onclick = closeLayers;
$("layersBtn").onclick = () => { $("layerPanel").classList.contains("hidden") ? openLayers() : closeLayers(); };
$("routeCollapse").onclick = () => {
  const c = $("searchCard").classList.toggle("collapsed");
  $("routeCollapse").textContent = c ? "›" : "‹";
};

/* ---------- 資訊面板：危險路口排行 + 模型方法 + 誠信 ---------- */
const infoSheet = makeSheet($("infoPanel"), {
  handles: [$("infoHandle"), $("infoPanel").querySelector(".panel-head")],
  snaps: () => [0], dismissAt: (h) => h * 0.3, onDismiss: () => closeInfo(),
});
const pct = (x) => (x == null ? "—" : (x * 100).toFixed(1) + "%");
let _infoLoaded = false;
async function buildInfoPanel() {
  if (_infoLoaded) { return; }
  $("infoBody").innerHTML = `<div class="info-sec">載入中…</div>`;
  let meta = {}, top = [];
  try { [meta, top] = await Promise.all([
    fetch(`${API}/api/meta`).then((r) => r.json()),
    fetch(`${API}/api/intersections/top?n=20`).then((r) => r.json()),
  ]); } catch (e) { $("infoBody").innerHTML = `<div class="info-sec">資訊載入失敗，請稍後再試</div>`; return; }
  const ranks = top.map((t, i) => `
    <div class="rank-row" data-osmid="${t.osmid}" data-lon="${t.lon}" data-lat="${t.lat}">
      <span class="rank-no">${i + 1}</span>
      <span class="rank-dot" style="background:${RCOL[t.risk_level]}"></span>
      <span class="rank-main">
        <span class="rank-title">路口 #${t.osmid}　<span style="color:${RCOL[t.risk_level]}">${t.risk_label}</span></span>
        <span class="rank-sub">岔路 ${t.street_count ?? "—"}・極高機率 ${(t.extreme_risk_score * 100).toFixed(0)}%</span>
      </span>
      <span class="rank-score">${Math.round(t.risk_score_0_100)}</span>
    </div>`).join("");
  $("infoBody").innerHTML = `
    <div class="info-sec">
      <h4>全市危險路口排行 <small>Top 20・點擊定位</small></h4>
      ${ranks}
    </div>
    <div class="info-sec">
      <h4>模型與方法</h4>
      <div class="metrics">
        <div class="metric"><b>${pct(meta.cv_macro_f1)}</b><span>Macro F1（時序 CV）</span></div>
        <div class="metric"><b>${pct(meta.development_holdout_macro_f1)}</b><span>Macro F1（113年 holdout）</span></div>
        <div class="metric"><b>${pct(meta.cv_recall_level_3)}</b><span>極高風險 recall（CV）</span></div>
        <div class="metric"><b>${pct(meta.holdout_recall_high_or_extreme)}</b><span>高+極高 recall（holdout）</span></div>
      </div>
      <div style="margin-top:9px">
        <div class="kv"><span>模型</span><b>${meta.model_name || "Random Forest"}</b></div>
        <div class="kv"><span>特徵數</span><b>${meta.feature_count ?? "—"} 項</b></div>
        <div class="kv"><span>路口數</span><b>${(meta.intersection_count ?? 0).toLocaleString()} 個</b></div>
        <div class="kv"><span>極高風險警示 F1</span><b>${pct(meta.extreme_alert_f1)}</b></div>
      </div>
    </div>
    <div class="info-sec">
      <h4>資料與誠信</h4>
      <div class="kv"><span>資料來源</span><b>${meta.data_source || "交通部 A1／A2 + OSM"}</b></div>
      <div class="kv"><span>涵蓋期間</span><b>${meta.data_period || "民國 109–113 年・臺北市"}</b></div>
      <div class="info-note" style="margin-top:8px">${meta.notes || "風險分數為等級縮放值，非事故發生機率；SHAP 為統計關聯非因果。"}</div>
    </div>`;
  $("infoBody").querySelectorAll(".rank-row").forEach((el) => el.onclick = () => {
    const osmid = +el.dataset.osmid, ll = [+el.dataset.lon, +el.dataset.lat];
    map.flyTo({ center: ll, zoom: 17, pitch: 45, duration: 800 });
    if (innerWidth < 768) closeInfo();
    showDetail(osmid);
  });
  _infoLoaded = true;
}
function openInfo() {
  state.panel = "info";
  $("layerPanel").classList.add("hidden"); layerSheet.clear();
  $("railLayers") && $("railLayers").classList.remove("active");
  $("railRoute") && $("railRoute").classList.remove("active");
  $("railInfo") && $("railInfo").classList.add("active");
  $("infoPanel").classList.remove("hidden");
  buildInfoPanel();
  if (innerWidth < 768) infoSheet.openTo(0); else infoSheet.clear();
}
function closeInfo() {
  state.panel = "route";
  $("infoPanel").classList.add("hidden"); infoSheet.clear();
  $("railInfo") && $("railInfo").classList.remove("active");
  $("railRoute") && $("railRoute").classList.add("active");
}
$("railInfo").onclick = () => { (state.panel === "info" && !$("infoPanel").classList.contains("hidden")) ? closeInfo() : openInfo(); };
$("infoClose").onclick = closeInfo;
$("infoBtn").onclick = () => { $("infoPanel").classList.contains("hidden") ? openInfo() : closeInfo(); };

/* 一鍵體驗範例路線（真實 API：東吳大學 → 台北101）*/
const DEMO = { start: [121.5429, 25.0960], end: [121.5645, 25.0339] };  // 東吳大學 / 台北101 備援座標
$("demoBtn").onclick = async () => {
  toast("載入範例路線…");
  // 先試地理編碼，失敗則用備援座標 → demo 不受公用服務影響
  let a, b;
  try { a = await geocode("東吳大學"); } catch (e) {}
  try { b = await geocode("台北101"); } catch (e) {}
  a = a || DEMO.start; b = b || DEMO.end;
  setStart(a, "東吳大學（範例起點）", false); startChosen = true; setEndCoord(b, "台北101（範例終點）");
  doPlanAndCompare();
};

/* 套用已存圖層偏好到地圖與控制狀態 */
function applyLayerState() {
  setRiskVisible(state.showRisk); setBuildingsVisible(state.show3dBuild);
}

/* PWA：加入主畫面（需 HTTPS 或 localhost）*/
if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => { navigator.serviceWorker.register("sw.js").catch(() => {}); });
}
