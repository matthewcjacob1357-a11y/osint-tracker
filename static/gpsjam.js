// GPS interference layer (experimental inference). H3 hexes shaded by the share of aircraft reporting degraded position accuracy.
(() => {
  const KEY = "osint.gpsjam.v1";
  let on = false; try { on = localStorage.getItem(KEY) === "1"; } catch (_) {}
  const $ = (s) => document.querySelector(s);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const col = (p) => (p > 10 ? "#e5483f" : p >= 2 ? "#e6c84a" : "#3fbf6f");
  const cls = (p) => (p > 10 ? "red" : p >= 2 ? "yellow" : "green");
  let layer = null, leg = null, DATA = null, ctl = null, timer = 0, poll = 0, seq = 0;
  const pane = () => { if (!map.getPane("gpsPane")) { const p = map.createPane("gpsPane"); p.style.zIndex = 430; } return map.getPane("gpsPane"); };
  pane();
  const rend = L.canvas({ pane: "gpsPane", padding: 0.3 });

  function legend() {
    if (leg) return;
    leg = L.control({ position: "bottomright" });
    leg.onAdd = () => {
      const d = L.DomUtil.create("div", "risk-legend gj-legend panel");
      d.innerHTML = `<div class="phead"><span>GPS interference</span><button class="pbtn" data-min title="Minimize" aria-label="Minimize GPS legend">&#8211;</button></div><div class="pbody">
        <span><i style="background:#3fbf6f"></i>&lt;2%</span><span><i style="background:#e6c84a"></i>2-10%</span><span><i style="background:#e5483f"></i>&gt;10%</span><br>
        <span class="muted">share of aircraft with degraded GPS accuracy (NACp&lt;8). Solid outline = live adsb.lol window; no outline = GPSJAM daily. Inference only, not proof of jamming.</span>
        <div id="gjHot" class="gj-hot"></div></div>`;
      L.DomEvent.disableClickPropagation(d);
      setTimeout(() => window.Panels && Panels.register(d, { id: "gpslegend", title: "GPS legend", mode: "collapse" }), 0);
      return d;
    };
  }
  function hotspots() {
    const el = $("#gjHot"); if (!el || !DATA || !DATA.meta) return;
    const h = (DATA.meta.hotspots || []).slice(0, 4);
    el.innerHTML = h.length ? `<b>Hotspots</b>` + h.map((x) => `<a href="#" data-gj="${x.lat},${x.lon}">${esc(x.near || "?")} · ${Math.round(x.pct)}%</a>`).join("") : "";
    el.querySelectorAll("[data-gj]").forEach((a) => a.addEventListener("click", (e) => { e.preventDefault(); const [la, lo] = a.dataset.gj.split(",").map(Number); map.setView([la, lo], 6); }));
  }
  function popup(id, pct, n, src, meta, badN) {
    const bad = badN ?? Math.round((pct * n) / 100), live = src === "l";
    const win = live ? `last ${meta.window_hours} h (rolling), updated ${new Date(meta.generated).toLocaleTimeString()}` : `GPSJAM daily file, UTC day ${esc(meta.daily_date)}`;
    const source = live ? `adsb.lol live ADS-B <span class="muted">(community receivers)</span>` : `<a href="https://gpsjam.org" target="_blank" rel="noopener noreferrer">GPSJAM.org</a> daily data`;
    return `<div class="gj-pop"><div class="gj-head"><i style="background:${col(pct)}"></i><b>${pct}% degraded</b> <span class="muted">(${cls(pct)})</span></div>
      <div>${bad} of ${n} aircraft reported degraded GPS accuracy</div><div class="muted">Window: ${win}</div><div class="muted">Source: ${source}</div>
      <div class="gj-note">Inference, not proof of jamming: low NACp can also come from aircraft equipment, receiver or antenna issues, and small samples are noisy.</div></div>`;
  }
  function draw() {
    if (layer) { layer.remove(); layer = null; }
    if (!on || !DATA || !DATA.available || typeof h3 === "undefined") return;
    layer = L.layerGroup().addTo(map);
    for (const [sid, pct, n, src, badN] of DATA.cells) {
      const id = sid.length < 15 ? sid + "ffffffff" : sid;
      let ring; try { ring = h3.cellToBoundary(id); } catch (_) { continue; }
      const lons = ring.map((p) => p[1]); if (Math.max(...lons) - Math.min(...lons) > 180) continue;   // skip antimeridian-crossing cells
      L.polygon(ring, { renderer: rend, color: src === "l" ? "#e9eef3" : col(pct), weight: src === "l" ? 0.8 : 0, opacity: 0.55, fillColor: col(pct), fillOpacity: src === "l" ? 0.5 : 0.42, interactive: true })
        .bindPopup(() => popup(id, pct, n, src, DATA.meta, badN), { className: "gj-popup", maxWidth: 280 }).addTo(layer);
    }
  }
  function stat() {
    const st = $("#gpsStat"); if (!st) return;
    st.hidden = !on;
    if (!on) return;
    if (!DATA) { st.textContent = "loading…"; return; }
    if (!DATA.available) { st.textContent = "unavailable: " + (DATA.reason || ""); return; }
    const m = DATA.meta; st.textContent = `${m.live_cells} live + ${m.daily_cells} daily hexes${m.live_cells ? ` · ${m.live_red} red live` : ""} · live feed: ${m.live_status}`;
  }
  async function load() {
    if (!on) return;
    const my = ++seq, z = map.getZoom();
    let url = `/api/gpsjam?z=${z}`;
    if (z >= 4) { const b = map.getBounds().pad(0.25); url += `&bbox=${[b.getWest(), b.getSouth(), b.getEast(), b.getNorth()].map((x) => x.toFixed(2)).join(",")}`; }
    try { const r = await fetch(url).then((x) => x.json()); if (my !== seq) return; DATA = r; } catch (_) { if (my !== seq) return; DATA = { available: false, reason: "request failed", cells: [] }; }
    draw(); stat(); hotspots();
  }
  function set(v) {
    on = v; try { localStorage.setItem(KEY, v ? "1" : "0"); } catch (_) {}
    const cb = $("#showGps"); if (cb) cb.checked = v;
    clearInterval(poll);
    if (v) { legend(); if (!leg._map) leg.addTo(map); load(); poll = setInterval(load, 600000); }
    else { seq++; if (layer) { layer.remove(); layer = null; } if (leg && leg._map) leg.remove(); DATA = null; }
    stat();
  }
  window.GpsJam = { set, load, get data() { return DATA; } };
  const cb = $("#showGps");
  if (cb) { cb.checked = on; cb.addEventListener("change", (e) => set(e.target.checked)); }
  map.on("moveend", () => { if (!on) return; clearTimeout(timer); timer = setTimeout(load, 600); });
  const h = new URLSearchParams(location.hash.slice(1));
  if (h.get("gps") === "1") on = true; if (h.get("gps") === "0") on = false;
  if (on) set(true);
})();
