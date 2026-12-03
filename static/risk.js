// Conflict Risk layer: EXPERIMENTAL ESTIMATE, NOT A PREDICTION.
(() => {
  const COMP = { movement: "Movement", society: "Society", diplomacy: "Diplomacy", economics: "Economics", news: "News", history: "History & baseline" };
  let GEO = null, RISK = null, HZ = "short", layer = null, on = false, selectedIso = null;
  // dark-friendly ramp: deep slate -> steel blue -> amber -> red
  const color = (s) => s == null ? "#00000000" : s >= 80 ? "#e5484d" : s >= 65 ? "#d9622b" : s >= 50 ? "#c9922f" : s >= 35 ? "#4f7a8a" : s >= 20 ? "#2a4a5f" : "#1a2a38";
  const ink = (s) => s >= 50 ? "#0b0d10" : "#e6ebf0";
  const pct = (s) => `${Math.round(s)}`;
  const zfmt = (z) => (z > 0 ? "+" : "") + z.toFixed(1);

  async function load() {
    const [g, r] = await Promise.all([GEO ? GEO : fetch("/world.geo.json").then((x) => x.json()), fetch(`/api/risk?h=${HZ}`).then((x) => x.json())]);
    GEO = g; RISK = r; draw(); renderList();
    if (selectedIso) panel(selectedIso, false);
  }
  function draw() {
    if (layer) map.removeLayer(layer);
    if (!on || !GEO || !RISK) return;
    if (!map.getPane("riskPane")) { map.createPane("riskPane"); map.getPane("riskPane").style.zIndex = 350; }
    layer = L.geoJSON(GEO, {
      pane: "riskPane",
      style: (f) => { const c = RISK.countries[f.id]; return { color: "#3a4452", weight: 0.6, fillColor: color(c && c.score), fillOpacity: c ? 0.62 : 0 }; },
      onEachFeature: (f, l) => {
        const c = RISK.countries[f.id];
        l.bindTooltip(c ? `${esc(c.name)}: ${pct(c.score)}/100 (experimental)` : `${esc(f.properties.name)}: not enough data`, { sticky: true });
        l.on("click", () => panel(f.id, true));
      },
    }).addTo(map);
    legend();
  }
  let leg = null;
  function legend() {
    if (leg) return;
    leg = L.control({ position: "bottomright" });
    leg.onAdd = () => { const d = L.DomUtil.create("div", "risk-legend panel"); d.innerHTML = `<div class="phead"><span>Risk index <i>experimental</i></span><button class="pbtn" data-min title="Minimize" aria-label="Minimize legend">&#8211;</button></div><div class="pbody">` + [[80, "80+"], [65, "65-80"], [50, "50-65"], [35, "35-50"], [20, "20-35"], [0, "<20"]].map(([v, t]) => `<span><i style="background:${color(v)}"></i>${t}</span>`).join("") + `<br><span class="muted">no shading = not enough data</span></div>`; L.DomEvent.disableClickPropagation(d); setTimeout(() => window.Panels && Panels.register(d, { id: "legend", title: "Legend", mode: "collapse" }), 0); return d; };
  }
  function toggleLegend() { if (!leg) legend(); if (on) leg.addTo(map); else leg.remove(); }

  async function panel(iso, show) {
    selectedIso = iso;
    const c = RISK && RISK.countries[iso];
    const el = $("#tab-risk");
    if (!c) { el.innerHTML = `<p class="hint">Not enough free signals for this country yet. The layer needs at least 4 signals covering about half the formula.</p>` + listHtml(); if (show) showTab("risk"); return; }
    let det = null;
    try { det = await fetch(`/api/risk/country?iso3=${iso}`).then((x) => x.json()); } catch (e) {}
    const other = det && det[HZ === "short" ? "long" : "short"];
    const comps = Object.entries(c.components).map(([k, v]) => `<div class="rbar"><span>${COMP[k] || k}</span><b style="width:${Math.min(100, Math.abs(v) / 3 * 100)}%;background:${v >= 0 ? "#d9622b" : "#3fa7ff"}"></b><em>${zfmt(v)}</em></div>`).join("");
    const top = c.top.map((t) => `<li><b>${esc(t.label_short)}</b> z ${zfmt(t.z)} <span class="muted">(${t.contrib >= 0 ? "+" : ""}${t.contrib.toFixed(2)} to k·R)</span><br><span class="muted">${esc(t.label)}</span></li>`).join("");
    const adv = det && det.advisory ? `<p class="note">US travel advisory: <a href="${esc(det.advisory.link)}" target="_blank" rel="noopener">${esc(det.advisory.title)}</a></p>` : "";
    el.innerHTML = `<div class="place risk">
      <div class="banner">Experimental estimate from free public data. <b>Not a prediction</b>, and not for safety, travel or investment decisions.</div>
      <div class="kind">Conflict risk · ${esc(RISK.horizon_label)}</div>
      <h2>${esc(c.name)} <span class="rscore" style="background:${color(c.score)};color:${ink(c.score)}">${pct(c.score)}/100</span></h2>
      ${other ? `<p class="muted">Other horizon: ${pct(other.score)}/100 (${HZ === "short" ? "long term" : "short term"})</p>` : ""}
      <p class="note"><b>Why:</b> ${esc(c.explain)} <i class="muted">(${c.explain_source === "gemini" ? "Gemini" : "auto summary"})</i></p>
      <h3>Components (mean z-score)</h3>${comps}
      <h3>Top contributing signals</h3><ul class="rtop">${top}</ul>
      <p class="muted">R = ${c.R.toFixed(2)} · ${c.n_signals} signals · coverage ${Math.round(c.coverage * 100)}% of the formula weight · updated ${RISK.generated ? timeAgo(RISK.generated) : "pending"}</p>
      ${adv}
      <p><a href="#" data-risklist="1">← All countries</a> · <a href="#" data-tab="about">How it's calculated</a></p>
    </div>`;
    if (show) showTab("risk");
  }
  function listHtml() {
    if (!RISK) return "";
    const rows = Object.entries(RISK.countries).sort((a, b) => b[1].score - a[1].score).slice(0, 25);
    const src = RISK.sources || {};
    const live = Object.entries(src).filter(([, s]) => s.ok).map(([k]) => k), bad = Object.entries(src).filter(([, s]) => !s.ok).map(([k, s]) => `${k} (${s.error || "error"})`);
    return `<div class="banner">Experimental estimate, not a prediction. Scores compare unusual activity against each country's own recent baseline.</div>
      <div class="rhz"><label><input type="radio" name="rhz" value="short" ${HZ === "short" ? "checked" : ""}> Short term (1-7 days)</label> <label><input type="radio" name="rhz" value="long" ${HZ === "long" ? "checked" : ""}> Long term (1-6 months)</label></div>
      ${rows.length ? `<table class="rlist">${rows.map(([k, c], i) => `<tr data-riso="${k}"><td>${i + 1}</td><td>${esc(c.name)}</td><td><span class="rscore" style="background:${color(c.score)};color:${ink(c.score)}">${pct(c.score)}</span></td><td class="muted">${esc((c.top[0] || {}).label_short || "")}</td></tr>`).join("")}</table>` : `<p class="hint">Scores are still being computed (the first run after a restart backfills 30 days of GDELT data, about 2-4 minutes).</p>`}
      <p class="disclaimer">Live sources: ${esc(live.join(", ") || "starting")}${bad.length ? `<br>Unavailable right now: ${esc(bad.join("; "))}` : ""}<br>Updated ${RISK.generated ? timeAgo(RISK.generated) : "pending"}. Download the daily history for backtesting: <a href="/api/risk/history">risk_history.jsonl</a> · <a href="/api/risk/config" target="_blank">weights</a></p>`;
  }
  function renderList() { if (!selectedIso) $("#tab-risk").innerHTML = listHtml(); }

  $("#riskToggle").addEventListener("change", (e) => { on = e.target.checked; toggleLegend(); if (on && !RISK) load(); else draw(); });
  $("#riskHz").addEventListener("change", (e) => { HZ = e.target.value; load(); });
  document.addEventListener("change", (e) => { if (e.target.name === "rhz") { HZ = e.target.value; $("#riskHz").value = HZ; selectedIso = null; load(); } });
  document.addEventListener("click", (e) => {
    const r = e.target.closest("[data-riso]"); if (r) { panel(r.dataset.riso, true); if (!on) { $("#riskToggle").checked = true; on = true; toggleLegend(); draw(); } return; }
    const b = e.target.closest("[data-risklist]"); if (b) { e.preventDefault(); selectedIso = null; renderList(); }
  });
  const h = new URLSearchParams(location.hash.slice(1));
  if (h.get("risk")) { on = true; $("#riskToggle").checked = true; if (h.get("risk") === "long") { HZ = "long"; $("#riskHz").value = "long"; } toggleLegend(); }
  load().then(() => { if (h.get("iso3")) panel(h.get("iso3").toUpperCase(), true); });
  setInterval(load, 5 * 60000);
})();
