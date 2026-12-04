// Collapsible / minimizable panels for the map view. State is remembered in localStorage.
(() => {
  const KEY = "osint.panels.v1";
  let S = {};
  try { S = JSON.parse(localStorage.getItem(KEY) || "{}") || {}; } catch (e) { S = {}; }
  const save = () => { try { localStorage.setItem(KEY, JSON.stringify(S)); } catch (e) {} };
  const reg = {};
  if (!localStorage.getItem(KEY) && (window.innerWidth || 0) < 820) { S.jump = true; S.layers = true; S.gpslegend = true; }
  let raf = 0;
  function fit() {
    cancelAnimationFrame(raf);
    raf = requestAnimationFrame(() => {
      if (typeof map === "undefined" || !map || !map.invalidateSize) return;
      try { map.invalidateSize(); } catch (e) {}
      setTimeout(() => { try { map.invalidateSize(); } catch (e) {} }, 220);
    });
  }
  function apply(id) {
    const r = reg[id]; if (!r) return;
    const min = !!S[id];
    if (r.mode === "collapse") {
      r.el.classList.toggle("collapsed", min);
      if (r.btn) {
        r.btn.textContent = min ? "+" : "\u2013";
        r.btn.title = (min ? "Expand " : "Minimize ") + r.title;
        r.btn.setAttribute("aria-expanded", String(!min));
      }
    } else {
      r.el.classList.toggle("is-hidden", min);
      if (r.tab) r.tab.hidden = !min;
    }
    fit();
  }
  function toggle(id) { if (!reg[id]) return; S[id] = !S[id]; save(); apply(id); }
  function register(el, o) {
    if (!el) return;
    const id = o.id, mode = o.mode || "collapse";
    if (reg[id]) { apply(id); return; }
    const r = reg[id] = { el, id, mode, title: o.title || id, btn: el.querySelector("[data-min]") };
    if (mode === "hide") {
      const t = document.createElement("button");
      t.type = "button";
      t.className = `edgetab edge-${o.edge || "right"}`;
      t.hidden = true;
      t.innerHTML = `<span>${(o.title || id).toUpperCase()}</span>`;
      t.title = `Show ${o.title || id}`;
      t.setAttribute("aria-label", `Show ${o.title || id}`);
      t.addEventListener("click", (e) => { e.preventDefault(); e.stopPropagation(); S[id] = false; save(); apply(id); });
      document.body.appendChild(t); r.tab = t;
    }
    apply(id);
  }
  function setFull(on) {
    S.__full = !!on; save();
    document.body.classList.toggle("fullmap", !!on);
    document.querySelectorAll("#fullBtn, #hudFull").forEach((b) => b.classList.toggle("on", !!on));
    fit();
  }
  function setTicker(show) {
    S.__noticker = !show; save();
    document.body.classList.toggle("no-ticker", !show);
    const b = document.getElementById("tickerBtn"); if (b) b.classList.toggle("on", !show);
    fit();
  }
  function shield(el) {
    if (!el || el.dataset.shielded) return;
    el.dataset.shielded = "1";
    if (typeof L !== "undefined" && L.DomEvent) {
      L.DomEvent.disableClickPropagation(el);
      L.DomEvent.disableScrollPropagation(el);
    }
  }

  const pill = document.createElement("button");
  pill.type = "button"; pill.id = "fullPill";
  pill.innerHTML = "Show panels <kbd>F</kbd>";
  pill.title = "Restore all panels (F, H or Esc)";
  pill.addEventListener("click", (e) => { e.preventDefault(); e.stopPropagation(); setFull(false); });
  document.body.appendChild(pill);

  document.querySelectorAll("[data-panel]").forEach((el) => register(el, {
    id: el.dataset.panel, title: el.dataset.title, mode: el.dataset.mode, edge: el.dataset.edge
  }));

  // Capture-phase delegation so clicks still work if Leaflet stops bubbling, and after re-renders.
  document.addEventListener("click", (e) => {
    const t = e.target && e.target.closest && e.target.closest("button, [data-min]");
    if (!t) return;
    if (t.id === "fullBtn" || t.id === "hudFull" || t.id === "fullPill") {
      e.preventDefault(); e.stopPropagation();
      setFull(t.id === "fullPill" ? false : !S.__full);
      return;
    }
    if (t.id === "tickerBtn") { e.preventDefault(); e.stopPropagation(); setTicker(!!S.__noticker); return; }
    if (t.hasAttribute("data-min") || t.closest("[data-min]")) {
      const btn = t.hasAttribute("data-min") ? t : t.closest("[data-min]");
      const panel = btn.closest("[data-panel]");
      if (!panel) return;
      e.preventDefault(); e.stopPropagation();
      toggle(panel.dataset.panel);
    }
  }, true);

  window.addEventListener("keydown", (e) => {
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    const t = e.target;
    if (t && (/^(INPUT|SELECT|TEXTAREA)$/.test(t.tagName) || t.isContentEditable)) return;
    const k = (e.key || "").toLowerCase();
    if (k === "f" || k === "h") { e.preventDefault(); e.stopPropagation(); setFull(!S.__full); }
    else if (k === "escape" && S.__full) { e.preventDefault(); setFull(false); }
  }, true);

  setTicker(!S.__noticker); setFull(!!S.__full);
  shield(document.querySelector(".map-ctl"));
  document.querySelectorAll(".panel, #hud, header, aside").forEach(shield);
  if (typeof ResizeObserver !== "undefined" && document.getElementById("map")) {
    new ResizeObserver(fit).observe(document.getElementById("map"));
  }
  window.addEventListener("resize", fit);
  window.Panels = { register, setFull, setTicker, fit, toggle };
})();
