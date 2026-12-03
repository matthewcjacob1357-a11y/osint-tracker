const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const COLORS = { base: "#3fa7ff", chokepoint: "#e8a33d", region: "#8d86d9", aircraft: "#36c6c0" };
const ARROW = { up: "↑", down: "↓", neutral: "→" };
const CONFW = { low: 1, medium: 2, high: 3 };
let POIS = [], EVENTS = [], IMPACT = {}, MARKETS = null, selected = null;
let LOWTRUST = [], LOWMETA = null, SHOW_LOW = false;
try { SHOW_LOW = localStorage.getItem("osint.lowtrust.v1") === "1"; } catch (_) {}
let ARCHIVE = false, SHOW_SOCIAL = true, STATUS = {}, WINDOW_H = 72, ARCHIVED_N = 0;
const AUTH = { likely_credible: ["ok", "Likely credible"], unverified: ["unv", "Unverified"], likely_fake: ["bad", "Likely fake or recycled"] };
function timeAgo(iso) {
  const m = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 60000));
  if (m < 1) return "just now"; if (m < 60) return `${m}m ago`;
  const h = Math.round(m / 60); if (h < 48) return `${h}h ago`;
  return `${Math.round(h / 24)}d ago`;
}
const layers = { base: L.layerGroup(), chokepoint: L.layerGroup(), region: L.layerGroup(), aircraft: L.layerGroup() };
const markerById = {};

// ---------- map ----------
const map = L.map("map", { worldCopyJump: true, minZoom: 2, maxZoom: 9, zoomSnap: 0.5 }).setView([25, 40], 2.5);
const esriAttr = 'Tiles &copy; Esri, HERE, Garmin, &copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors';
// CARTO's free raster tiles now return an "API key required" watermark, so use Esri's free dark-gray canvas (no key).
const dark = L.layerGroup([
  L.tileLayer("https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Base/MapServer/tile/{z}/{y}/{x}", { maxZoom: 16, attribution: esriAttr }),
  L.tileLayer("https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Reference/MapServer/tile/{z}/{y}/{x}", { maxZoom: 16 }),
]).addTo(map);
const osm = L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 19, attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors' });
L.control.layers({ "Dark (Esri)": dark, "Street (OpenStreetMap)": osm }, null, { position: "bottomleft" }).addTo(map);
Object.values(layers).forEach((l) => l.addTo(map));

// ---------- low-trust map markers (dashed rings, never confused with verified events) ----------
const lowLayer = L.layerGroup().addTo(map);
const TIER_COL = { C: "#9fb4c7", D: "#e0a85a", E: "#e5736f" };
let lowPred = () => true;
const lowLegend = L.control({ position: "bottomleft" });
lowLegend.onAdd = () => { const d = L.DomUtil.create("div", "lt-legend"); d.hidden = true; d.innerHTML = `<b>Low-trust reports</b><span><i class="lt-sw t-C"></i>C</span><span><i class="lt-sw t-D"></i>D</span><span><i class="lt-sw t-E"></i>E</span><span><i class="lt-sw approx"></i>≈ approx.</span><em>unverified location from place names</em>`; L.DomEvent.disableClickPropagation(d); return d; };
lowLegend.addTo(map);
let lowSig = "";
function drawLowMarkers(pred) {
  if (pred) lowPred = pred;
  const leg = lowLegend.getContainer(); if (leg) leg.hidden = !SHOW_LOW;
  if (!SHOW_LOW) { lowSig = ""; lowLayer.clearLayers(); return; }
  const items = LOWTRUST.filter((e) => e.geo && lowPred(e) && (SHOW_SOCIAL || !e.social));
  const sig = map.getZoom() + "|" + items.map((e) => e.id + (e.verification || {}).label).join(",");
  if (sig === lowSig) return;   // nothing changed: keep any open popup instead of redrawing every refresh
  lowSig = sig; lowLayer.clearLayers();
  const cell = 40 / Math.pow(2, map.getZoom());   // grid shrinks as you zoom in, so piles split into separate markers
  const groups = new Map();
  for (const e of items) {
    const k = `${Math.floor(e.geo.lat / cell)}:${Math.floor(e.geo.lon / cell)}:${e.geo.approx ? "a" : "c"}`;
    if (!groups.has(k)) groups.set(k, []);
    groups.get(k).push(e);
  }
  for (const g of groups.values()) {
    g.sort((x, y) => y.published.localeCompare(x.published));
    const lat = g.reduce((s, e) => s + e.geo.lat, 0) / g.length, lon = g.reduce((s, e) => s + e.geo.lon, 0) / g.length;
    const counts = {}; g.forEach((e) => { counts[e.lowtrust.tier] = (counts[e.lowtrust.tier] || 0) + 1; });
    const tier = Object.keys(counts).sort((x, y) => counts[y] - counts[x] || y.localeCompare(x))[0];
    const approx = g.every((e) => e.geo.approx), size = 18 + Math.min(g.length, 12) * 1.5;
    const icon = L.divIcon({ className: "", iconSize: [size, size], html: `<div class="lt-mk t-${tier}${approx ? " approx" : ""}" style="width:${size}px;height:${size}px" title="${g.length} low-trust report${g.length > 1 ? "s" : ""}">${g.length > 1 ? g.length : "<i></i>"}</div>` });
    L.marker([lat, lon], { icon, zIndexOffset: -200, keyboard: true, title: `${g.length} low-trust report${g.length > 1 ? "s" : ""}` }).addTo(lowLayer).bindPopup(lowPopup(g), { maxWidth: 300, minWidth: 220, className: "lt-popup", autoPanPaddingTopLeft: window.innerWidth < 700 ? [10, 120] : [20, 210], autoPanPaddingBottomRight: [20, 40] });
  }
}
function lowPopup(g) {
  const place = [...new Set(g.map((e) => e.geo.name))].slice(0, 3).join(" · ");
  const rows = g.slice(0, 6).map((e) => {
    const lt = e.lowtrust, v = e.verification || { label: "unverified" }, a = AUTH[v.label] || AUTH.unverified;
    return `<div class="lt-item"><div class="lt-meta"><b>${esc(e.source)}</b> <span class="tag">${esc(lt.platform)}</span> <span class="tag tier-${esc(lt.tier)}">Tier ${esc(lt.tier)}</span> <span class="tag auth-${a[0]}">${esc(a[1])}</span>${trTag(e)}</div>
      <div class="lt-title">${esc(e.title)}</div>${e.summary && e.summary !== e.title ? `<div class="lt-sum">${esc(e.summary)}</div>` : ""}
      ${origHtml(e)}<div class="lt-foot"><span title="${esc(new Date(e.published).toLocaleString())}">${timeAgo(e.published)}</span> · ${e.geo.approx ? `<span class="lt-approx" title="Only a country or region could be identified">≈ approximate: ${esc(e.geo.precision)}-level</span>` : esc(e.geo.name)} · <a href="${esc(e.url)}" target="_blank" rel="noopener noreferrer">Open source ↗</a></div></div>`;
  }).join("");
  return `<div class="lt-pop"><div class="lt-head">${g.length} unverified low-trust report${g.length > 1 ? "s" : ""} · ${esc(place)}</div>${rows}${g.length > 6 ? `<div class="muted">+${g.length - 6} more: zoom in or open the feed</div>` : ""}<div class="lt-note">Location is read from place names in the text, not from the source. Not counted toward market impact.</div></div>`;
}
map.on("zoomend", () => { if (SHOW_LOW) drawLowMarkers(); });

const visibleEvents = () => (SHOW_LOW ? EVENTS.concat(LOWTRUST) : EVENTS).filter((e) => SHOW_SOCIAL || !e.social);
function eventsFor(id) { return visibleEvents().filter((e) => e.poi_ids.includes(id)); }
function recentCount(id) { return eventsFor(id).length; }

function drawPois() {
  Object.values(layers).forEach((l) => l.clearLayers());
  for (const p of POIS) {
    const n = recentCount(p.id);
    let m;
    if (p.type === "region") {
      L.circle([p.lat, p.lon], { radius: (p.radius || 600) * 1000, color: COLORS.region, weight: 1, fillOpacity: 0.08 + Math.min(n, 8) * 0.02, interactive: false }).addTo(layers.region);
      m = L.circleMarker([p.lat, p.lon], { radius: 7 + Math.min(n, 10), color: COLORS.region, weight: 2, fillColor: COLORS.region, fillOpacity: 0.55 });
    } else if (p.type === "aircraft") {
      if (p.radius) {
        L.circle([p.lat, p.lon], { radius: p.radius * 1000, color: COLORS.aircraft, weight: 1, fillOpacity: 0.07 + Math.min(n, 8) * 0.015, interactive: false }).addTo(layers.aircraft);
      }
      const s = 16 + Math.min(n, 8) * 1.5;
      m = L.marker([p.lat, p.lon], { icon: L.divIcon({ className: "", iconSize: [s, s], html: `<div class="poi-icon aircraft-mark" style="width:${s}px;height:${s}px;clip-path:polygon(50% 0,100% 100%,0 100%);background:${COLORS.aircraft};display:flex;align-items:flex-end;justify-content:center;font-size:9px;color:#0e1116">${n || ""}</div>` }) });
    } else if (p.type === "chokepoint") {
      const s = 14 + Math.min(n, 8) * 1.5;
      m = L.marker([p.lat, p.lon], { icon: L.divIcon({ className: "", iconSize: [s, s], html: `<div class="poi-icon" style="width:${s}px;height:${s}px;background:${COLORS.chokepoint};transform:rotate(45deg);border:2px solid #0e1116;border-radius:3px"><span style="transform:rotate(-45deg)">${n || ""}</span></div>` }) });
    } else {
      m = L.circleMarker([p.lat, p.lon], { radius: 5 + Math.min(n, 6), color: "#0b0d10", weight: 1.5, fillColor: COLORS.base, fillOpacity: 0.95 });
    }
    m.bindTooltip(`${esc(p.name)}${n ? ` · ${n} event${n > 1 ? "s" : ""}` : ""}`);
    m.on("click", () => selectPoi(p.id, false));
    m.addTo(layers[p.type]);
    markerById[p.id] = m;
  }
}

function flyTo(id, instant = false) {
  if (id === "world") return map.flyTo([25, 40], 2.5);
  const p = POIS.find((x) => x.id === id);
  if (!p) return;
  const z = p.type === "region" || (p.type === "aircraft" && p.radius) ? 4.5 : p.type === "chokepoint" ? 5.5 : p.type === "aircraft" ? 6.5 : 7;
  if (instant) map.setView([p.lat, p.lon], z); else map.flyTo([p.lat, p.lon], z, { duration: 1.2 });
}

// ---------- rendering ----------
function tagHtml(e) {
  if (e.lowtrust) return `<div class="tags"><span class="tag" title="Low-trust items never move oil or defense tags">No market tags</span><span class="tag">${esc(e.asset_type)}</span>${e.regions.map((r) => `<span class="tag">${esc(r)}</span>`).join("")}</div>`;
  const t = (k, label) => `<span class="tag ${e[k].dir}">${label} ${ARROW[e[k].dir]} · ${e[k].conf}</span>`;
  const cls = e.sighting_class ? `<span class="tag aircraft">${esc(e.sighting_class)}</span>` : "";
  const tick = (e.tickers || []).map((tk) => `<span class="tag ${tk.dir}" title="${esc(tk.note || tk.name)}">${esc(tk.symbol)} ${ARROW[tk.dir] || "→"}</span>`).join("");
  return `<div class="tags">${t("oil", "Oil")}${t("defense", "Defense")}<span class="tag">${esc(e.asset_type)}</span>${cls}${e.regions.map((r) => `<span class="tag">${esc(r)}</span>`).join("")}</div>${tick ? `<div class="tickers">${tick}</div>` : ""}`;
}
const trTag = (e) => {
  const t = e.translation, lt = e.lowtrust;
  if (t) return `<span class="tag lang" title="Machine-translated to English by ${esc(t.label)}. Machine translation can be wrong.">${esc(String(t.lang).toUpperCase())} → EN</span>`;
  if (lt && lt.lang !== "en") return `<span class="tag lang" title="Waiting for translation; showing the original">${lt.lang === "xx" ? "?" : esc(lt.lang.toUpperCase())} · translating</span>`;
  return "";
};
const origHtml = (e) => {
  const o = e.original, t = e.translation; if (!o || !(o.title || o.text)) return "";
  return `<details class="orig-tog"><summary>Show original</summary><div class="orig" lang="${esc(t ? t.lang : "")}">${o.title ? `<b>${esc(o.title)}</b>` : ""}${o.text && o.text !== o.title ? `<div>${esc(o.text)}</div>` : ""}</div>${t ? `<div class="muted">Translated by ${esc(t.label)} · machine translation, may be inaccurate.</div>` : ""}</details>`;
};
const LANG = { ru: "Russian", uk: "Ukrainian", ar: "Arabic", en: "English" };
function lowHtml(e) {
  const v = e.verification || { label: "unverified", reasons: [] }, lt = e.lowtrust;
  const orig = "";
  return `<details class="auth ${(AUTH[v.label] || AUTH.unverified)[0]}"><summary>Source & verification · ${esc((AUTH[v.label] || AUTH.unverified)[1])}</summary>
    <ul>${(v.reasons || []).map((r) => `<li>${esc(r)}</li>`).join("")}${orig}</ul>
    <p class="muted">Lean: ${esc(lt.lean)}. Low-trust sources are <b>never counted toward market impact or the risk index</b>. “Likely credible” only means mainstream outlets in this app reported a matching story, not that this source's framing is right. Open the source and compare outlets.</p></details>`;
}
function authHtml(e) {
  if (e.lowtrust) return lowHtml(e);
  if (!e.social) return "";
  const v = e.verification || { label: "unverified", reasons: [], checks: {} };
  const imgs = (e.social.images || []).map((u) => `<a href="${esc(u)}" target="_blank" rel="noopener noreferrer">attached image (unverified)</a> · <a href="https://lens.google.com/uploadbyurl?url=${encodeURIComponent(u)}" target="_blank" rel="noopener noreferrer">reverse-image search</a>`).join("<br>");
  const ic = e.image_check || {};
  const imgLine = ic.checked ? `<li>Image model view: AI-artifact likelihood <b>${esc(ic.ai_likelihood)}</b>${ic.looks_like ? `, looks like ${esc(ic.looks_like)}` : ""}.</li>` : ic.error ? `<li>${esc(ic.error)}.</li>` : "";
  return `<details class="auth ${(AUTH[v.label] || AUTH.unverified)[0]}"><summary>Authenticity check · ${esc((AUTH[v.label] || AUTH.unverified)[1])}${v.score != null ? ` (score ${v.score})` : ""}</summary>
    <ul>${(v.reasons || []).map((r) => `<li>${esc(r)}</li>`).join("")}${imgLine}</ul>
    ${imgs ? `<div class="imgs">${imgs}</div>` : ""}
    <p class="muted">${e.market_counted ? "Counted toward market impact because it is Likely credible." : "Not counted toward market impact unless it becomes Likely credible."}
    This is a heuristic check, <b>not proof</b>: it cannot detect every fake or confirm that any post is real. Open the source and compare outlets.</p></details>`;
}
function eventHtml(e, showPlaces = true) {
  const places = showPlaces ? e.poi_ids.map((id) => { const p = POIS.find((x) => x.id === id); return p ? `<span class="poi-link" data-poi="${id}">${esc(p.name.split(" (")[0])}</span>` : ""; }).join(", ") : "";
  const when = e.seed ? `<span title="Curated background story">${esc(e.date)} · curated</span>` : `<span title="${esc(new Date(e.published).toLocaleString())}">${timeAgo(e.published)}</span>`;
  const plat = (e.social && e.social.platform) || (e.source_class || "Social").replace(/^Social · /, "") || "social";
  const soc = e.social ? `<span class="tag social" title="User-generated post, not verified reporting">Social · ${esc(plat)}</span>${e.verification ? `<span class="tag auth-${(AUTH[e.verification.label] || AUTH.unverified)[0]}">${esc((AUTH[e.verification.label] || AUTH.unverified)[1])}</span>` : ""}` : "";
  const lt = e.lowtrust;
  const low = lt ? `<span class="tag low" title="${esc(lt.lean)}">Low-trust · ${esc(lt.category)}</span><span class="tag tier-${esc(lt.tier)}" title="${{ C: "credible but biased", D: "propaganda or partisan", E: "rumor-prone" }[lt.tier]}">Tier ${esc(lt.tier)}</span><span class="tag">${esc(lt.platform)}</span>${e.verification ? `<span class="tag auth-${(AUTH[e.verification.label] || AUTH.unverified)[0]}">${esc((AUTH[e.verification.label] || AUTH.unverified)[1])}</span>` : ""}` : "";
  return `<div class="ev${e.social ? " is-social" : ""}${lt ? " is-low" : ""}${e.archive ? " archived" : ""}">
    <h4><a href="${esc(e.url)}" target="_blank" rel="noopener noreferrer">${esc(e.title)}</a></h4>
    <div class="meta">${when}<span>· ${esc(e.source)}</span>${places ? `<span>· ${places}</span>` : ""}${e.archive ? `<span class="tag">archive</span>` : ""}${soc}${low}${trTag(e)}</div>
    ${e.summary && e.summary !== e.title ? `<p>${esc(e.summary)}</p>` : ""}
    ${origHtml(e)}
    ${tagHtml(e)}
    <p class="why">Why: ${esc(e.reasoning)} <i>(${esc(e.tagger || "")})</i></p>
    ${authHtml(e)}
  </div>`;
}

function selectPoi(id, fly = true, instant = false) {
  selected = id;
  const p = POIS.find((x) => x.id === id);
  if (!p) return;
  if (fly) flyTo(id, instant);
  const evs = eventsFor(id);
  const oil = evs.reduce((s, e) => s + ({ up: 1, down: -1 }[e.oil.dir] || 0) * CONFW[e.oil.conf], 0);
  const def = evs.reduce((s, e) => s + ({ up: 1, down: -1 }[e.defense.dir] || 0) * CONFW[e.defense.conf], 0);
  const kind = { base: "Publicly known US base", chokepoint: "Shipping chokepoint", region: "Reported deployment area (region level)", aircraft: "Public test area or reported aircraft-sighting region" }[p.type] || p.type;
  $("#tab-place").innerHTML = `<div class="place">
    <div class="kind">${kind} · ${esc(p.region)}${p.oil ? ` · oil sensitivity: ${esc(p.oil)}` : ""}</div>
    <h2>${esc(p.name)}</h2>
    <p class="note">${esc(p.note)} <a href="${esc(p.ref)}" target="_blank" rel="noopener">Reference</a></p>
    <div class="tags"><span class="tag ${oil > 0 ? "up" : oil < 0 ? "down" : ""}">Net oil signal ${oil > 0 ? "+" : ""}${oil}</span><span class="tag ${def > 0 ? "up" : def < 0 ? "down" : ""}">Net defense signal ${def > 0 ? "+" : ""}${def}</span><span class="tag">${evs.length} event${evs.length === 1 ? "" : "s"}</span></div>
    <h3>News events</h3>
    ${evs.length ? evs.map((e) => eventHtml(e, false)).join("") : `<p class="hint">No stories mention this place in the current window. Try Refresh, or look at the nearby deployment area.</p>`}
  </div>`;
  showTab("place");
}

function renderPlaceHint() {
  if (selected) return selectPoi(selected, false);
  const top = POIS.map((p) => [p, recentCount(p.id)]).filter((x) => x[1]).sort((a, b) => b[1] - a[1]).slice(0, 8);
  $("#tab-place").innerHTML = `<div class="place"><h2>Pick a place on the map</h2>
    <p class="hint">Zoom and drag the map, then click a base (blue), chokepoint (yellow diamond), reported deployment area (purple) or aircraft-sighting / public test area (teal triangle) to see its news, sources and market-impact tags. Educational tool, not investment advice.</p>
    <h3>Most active right now</h3>${top.map(([p, n]) => `<div class="ev"><span class="poi-link" data-poi="${p.id}">${esc(p.name)}</span> <span class="muted">· ${n} events · ${esc(p.region)}</span></div>`).join("")}
    <p class="disclaimer">Region-level public reporting only. Educational tool, not investment advice.</p></div>`;
}

function renderFeed() {
  const src = $("#fSrc").value, au = $("#fAuth").value;
  const q = $("#q").value.toLowerCase(), r = $("#fRegion").value, a = $("#fAsset").value, imp = $("#fImpact").value, sort = $("#fSort").value, seed = $("#fSeed").checked;
  const cat = $("#fCat") ? $("#fCat").value : "", cls = $("#fClass") ? $("#fClass").value : "";
  const pred = (e) => (seed || !e.seed) && (!src || (src === "lowtrust" ? !!e.lowtrust : src === "social" ? !!e.social : src === "news" ? !(e.social || e.lowtrust) : (e.social && (e.social.platform || "").toLowerCase() === src))) && (!au || ((e.social || e.lowtrust) && (e.verification || {}).label === au)) && (!q || (e.title + " " + e.summary).toLowerCase().includes(q)) && (!r || e.regions.includes(r)) && (!a || e.asset_type === a) && (!cat || (e.category || (e.sighting_class ? "aircraft" : "posture")) === cat) && (!cls || e.sighting_class === cls);
  let list = visibleEvents().filter(pred);
  drawLowMarkers((e) => pred(e) && (!imp || e[imp.split(":")[0]].dir === imp.split(":")[1]));
  if (imp) { const [k, d] = imp.split(":"); list = list.filter((e) => e[k].dir === d); }
  const strength = (e) => Math.max(e.oil.dir !== "neutral" ? CONFW[e.oil.conf] : 0, e.defense.dir !== "neutral" ? CONFW[e.defense.conf] : 0);
  list.sort((x, y) => sort === "old" ? x.published.localeCompare(y.published) : sort === "conf" ? strength(y) - strength(x) || y.published.localeCompare(x.published) : y.published.localeCompare(x.published));
  const srcs = STATUS.sources || {};
  const rd = srcs.reddit, bk = srcs.bluesky;
  const notes = [];
  if (rd && rd.configured && !rd.ok) notes.push("Reddit: " + (rd.note || "not available"));
  if (bk && bk.enabled && !bk.ok) notes.push("Bluesky: " + (bk.note || "not available"));
  if (SHOW_LOW && LOWMETA) notes.push(`Low-trust sources are ON (${LOWMETA.count} items, ${LOWMETA.sources_ok}/${LOWMETA.sources_total} sources reachable). Everything from them is Unverified unless mainstream outlets corroborate it, and none of it moves market tags or the risk index.`);
  const rdNote = notes.length ? `<div class="banner">${notes.map(esc).join("<br>")}</div>` : "";
  const arch = !ARCHIVE && ARCHIVED_N ? ` · ${ARCHIVED_N} older background stor${ARCHIVED_N === 1 ? "y" : "ies"} hidden (tick “Show archive” to see them)` : "";
  $("#feed").innerHTML = rdNote + (list.length ? `<div class="muted" style="margin-bottom:6px">${list.length} events · newest first · only the last ${WINDOW_H}h${arch}</div>` + list.map((e) => eventHtml(e)).join("") : `<div class="empty">No events match these filters in the last ${WINDOW_H}h${arch}.</div>`);
  const regs = Object.entries(IMPACT);
  const sg = (x) => `<span class="${x > 0.2 ? "pos" : x < -0.2 ? "neg" : ""}">${x > 0 ? "+" : ""}${x.toFixed(1)}</span>`;
  $("#impact").innerHTML = regs.length ? regs.map(([reg, v]) => `<div class="imp" title="Average impact tag per story in the last 72h, -3 (strong down) to +3 (strong up)"><b>${esc(reg)} · 72h</b>Oil ${sg(v.oil_avg)} · Def ${sg(v.defense_avg)} <span class="muted">(${v.events})</span></div>`).join("") : "";
}

function fillFilters() {
  const regions = [...new Set(POIS.map((p) => p.region))].sort();
  const assets = [...new Set(EVENTS.map((e) => e.asset_type))].sort();
  const keep = (sel, vals, first) => { const v = sel.value; sel.innerHTML = `<option value="">${first}</option>` + vals.map((x) => `<option>${esc(x)}</option>`).join(""); sel.value = vals.includes(v) ? v : ""; };
  keep($("#fRegion"), regions, "All regions");
  keep($("#fAsset"), assets, "All asset types");
}

function spark(series, w = 400, h = 46) {
  const v = series.map((s) => s.c); if (v.length < 2) return "";
  const min = Math.min(...v), max = Math.max(...v), sx = w / (v.length - 1), sy = (h - 4) / (max - min || 1);
  const pts = v.map((c, i) => `${(i * sx).toFixed(1)},${(h - 2 - (c - min) * sy).toFixed(1)}`).join(" ");
  const col = v[v.length - 1] >= v[0] ? "#3fb950" : "#f85149";
  return `<svg viewBox="0 0 ${w} ${h}" width="100%" height="${h}" preserveAspectRatio="none"><polyline fill="none" stroke="${col}" stroke-width="1.5" points="${pts}"/></svg>`;
}
const pct = (x) => x == null ? "–" : `<span class="${x >= 0 ? "pos" : "neg"}">${x >= 0 ? "+" : ""}${x.toFixed(2)}%</span>`;

function renderMarkets() {
  if (!MARKETS || !MARKETS.quotes.length) { $("#tab-markets").innerHTML = `<div class="empty">Loading prices…</div>`; return; }
  const qs = MARKETS.quotes;
  $("#ticker").innerHTML = qs.map((q) => `<span class="t"><span class="sym">${esc(q.symbol.replace("=F", ""))}</span>${q.price.toFixed(2)} ${pct(q.chg_1d)}</span>`).join("");
  const block = (kind, title) => `<h3>${title}</h3>` + qs.filter((q) => q.kind === kind).map((q) => `<div class="q">
      <div class="row"><div><b>${esc(q.symbol)}</b> <span class="nm">${esc(q.name)}</span></div><div class="px">$${q.price.toFixed(2)}</div></div>
      <div class="chg"><span>1D ${pct(q.chg_1d)}</span><span>5D ${pct(q.chg_5d)}</span><span>1M ${pct(q.chg_1m)}</span></div>
      ${spark(q.series)}
      <div class="muted">3-month daily closes${q.stale ? " · bundled snapshot (live fetch failed)" : q.as_of ? ` · last trade ${new Date(q.as_of).toLocaleString()}` : ""}</div></div>`).join("");
  const aero = qs.some((q) => q.kind === "aerospace") ? block("aerospace", "Aerospace & uncrewed systems") : "";
  $("#tab-markets").innerHTML = block("oil", "Crude oil") + block("defense", "Defense stocks & ETF") + aero +
    `<p class="disclaimer">Source: ${esc(MARKETS.source)}. Fetched ${new Date(MARKETS.fetched).toLocaleTimeString()}. Front-month futures roll between contracts, which can cause jumps. Ticker tags on news stories are educational guesses only. Not investment advice.</p>`;
}

function showTab(name) {
  document.querySelectorAll(".tabs button").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
  document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t.id === "tab-" + name));
}

// ---------- low-trust sources (experimental, off by default) ----------
async function loadLow(force = false) {
  try {
    const r = await fetch(`/api/lowtrust${SHOW_LOW ? "" : "?meta=1"}`).then((x) => x.json());
    LOWMETA = r; LOWTRUST = SHOW_LOW ? r.items : [];
  } catch (_) { LOWMETA = null; LOWTRUST = []; }
  const st = $("#lowStat");
  if (st) { st.hidden = !(LOWMETA && SHOW_LOW); if (LOWMETA) st.textContent = `${LOWMETA.count} items · ${LOWMETA.geolocated || 0} on map · ${LOWMETA.sources_ok}/${LOWMETA.sources_total} sources`; }
  const ab = $("#lowAbout");
  if (ab && LOWMETA) ab.innerHTML = LOWMETA.sources.map((s) => `<li><a href="${esc(s.link)}" target="_blank" rel="noopener noreferrer">${esc(s.name)}</a> <span class="muted">· ${esc(s.category)} · tier ${esc(s.tier)} · ${esc(s.kind)} · ${s.ok === true ? "ok" : s.ok === false ? "unreachable, backing off" : "pending"}</span></li>`).join("") + `<li class="muted">Not included: ${(LOWMETA.excluded || []).map(esc).join("; ")}.</li>`;
}
function setLow(on) {
  SHOW_LOW = on; try { localStorage.setItem("osint.lowtrust.v1", on ? "1" : "0"); } catch (_) {}
  $("#showLow").checked = on; if (!on) { LOWTRUST = []; drawLowMarkers(); if ($("#fSrc").value === "lowtrust") $("#fSrc").value = ""; }
  loadLow().then(() => { drawPois(); fillFilters(); renderFeed(); renderPlaceHint(); });
}

// ---------- data ----------
async function loadAll() {
  const qs = ARCHIVE ? "?archive=1" : "";
  const [pois, ev, mk, st] = await Promise.all([`/api/pois${qs}`, `/api/events${qs}`, "/api/markets", "/api/status"].map((u) => fetch(u).then((r) => r.json())));
  POIS = pois; EVENTS = ev.events; IMPACT = ev.impact; MARKETS = mk; STATUS = st; WINDOW_H = ev.window_hours || 72; ARCHIVED_N = ev.archived_count || 0;
  await loadLow();
  drawPois(); fillFilters(); renderFeed(); renderMarkets(); renderPlaceHint();
  const t = st.news_last ? new Date(st.news_last).toLocaleTimeString() : "pending";
  const srcs = st.sources || {};
  const bk = srcs.bluesky, rd = srcs.reddit;
  const socialBits = [];
  if (bk) socialBits.push(`Bluesky ${bk.ok ? "on" : (bk.enabled ? "issue" : "off")}`);
  if (rd && rd.configured) socialBits.push(`Reddit ${rd.ok ? "on" : "issue"}`);
  $("#status").textContent = `${st.event_count} events (last ${WINDOW_H}h) · ${st.social_count || 0} social · news ${t} · ${socialBits.join(" · ") || "social off"} · AI ${st.llm ? "on" : "off"}`;
}

document.addEventListener("click", (e) => {
  const poi = e.target.closest("[data-poi]"); if (poi) return selectPoi(poi.dataset.poi);
  const fly = e.target.closest("[data-fly]"); if (fly) { flyTo(fly.dataset.fly); if (fly.dataset.fly !== "world") selectPoi(fly.dataset.fly, false); return; }
  const tab = e.target.closest("[data-tab]"); if (tab) return showTab(tab.dataset.tab);
});
document.querySelectorAll("[data-layer]").forEach((cb) => cb.addEventListener("change", () => cb.checked ? layers[cb.dataset.layer].addTo(map) : map.removeLayer(layers[cb.dataset.layer])));
["#q", "#fRegion", "#fAsset", "#fImpact", "#fSort", "#fSeed", "#fCat", "#fClass", "#fSrc", "#fAuth"].forEach((s) => { const el = $(s); if (el) el.addEventListener("input", renderFeed); });
$("#fArchive").addEventListener("change", (e) => { ARCHIVE = e.target.checked; loadAll(); });
$("#showSocial").addEventListener("change", (e) => { SHOW_SOCIAL = e.target.checked; drawPois(); renderFeed(); renderPlaceHint(); });
$("#showLow").checked = SHOW_LOW;
$("#showLow").addEventListener("change", (e) => setLow(e.target.checked));
$("#refreshBtn").addEventListener("click", async () => { $("#refreshBtn").disabled = true; await fetch("/api/refresh", { method: "POST" }); setTimeout(() => { loadAll(); $("#refreshBtn").disabled = false; }, 15000); });

// deep links: #poi=hormuz, #tab=markets, #tab=feed&src=social&open=1
loadAll().then(() => {
  const h = new URLSearchParams(location.hash.slice(1));
  if (h.get("low") === "1" && !SHOW_LOW) setLow(true);
  if (h.get("low") === "0" && SHOW_LOW) setLow(false);
  if (h.get("poi")) selectPoi(h.get("poi"), true, true);
  if (h.get("src")) { $("#fSrc").value = h.get("src"); renderFeed(); }
  if (h.get("auth")) { $("#fAuth").value = h.get("auth"); renderFeed(); }
  if (h.get("open")) document.querySelectorAll("details.auth").forEach((d) => (d.open = true));
  if (h.get("tab")) showTab(h.get("tab"));
});
setInterval(loadAll, 60000);
