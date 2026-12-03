// Collapsible / minimizable panels for the map view. State is remembered in localStorage.
(() => {
  const KEY = "osint.panels.v1";
  let S = {};
  try { S = JSON.parse(localStorage.getItem(KEY) || "{}") || {}; } catch (e) { S = {}; }
  const save = () => { try { localStorage.setItem(KEY, JSON.stringify(S)); } catch (e) {} };
  const reg = {};
  if (!localStorage.getItem(KEY) && innerWidth < 820) { S.jump = true; S.layers = true; }  // small screens start with the map controls folded
  let raf = 0;
  function fit() {
    cancelAnimationFrame(raf);
    raf = requestAnimationFrame(() => {
      if (typeof map === "undefined") return;
      map.invalidateSize();
      setTimeout(() => map.invalidateSize(), 220);
    });
  }
  function apply(id) {
    const r = reg[id]; if (!r) return;
    const min = !!S[id];
    if (r.mode === "collapse") {
      r.el.classList.toggle("collapsed", min);
      if (r.btn) { r.btn.textContent = min ? "+" : "\u2013"; r.btn.title = (min ? "Expand " : "Minimize ") + r.title; r.btn.setAttribute("aria-expanded", String(!min)); }
    } else {
      r.el.classList.toggle("is-hidden", min);
      r.tab.hidden = !min;
    }
    fit();
  }
  function register(el, o) {
    const id = o.id, mode = o.mode || "collapse";
    const r = reg[id] = { el, id, mode, title: o.title || id, btn: el.querySelector("[data-min]") };
    if (mode === "hide") {
      const t = document.createElement("button");
      t.className = `edgetab edge-${o.edge || "right"}`; t.hidden = true;
      t.innerHTML = `<span>${(o.title || id).toUpperCase()}</span>`;
      t.title = `Show ${o.title || id}`; t.setAttribute("aria-label", `Show ${o.title || id}`);
      t.addEventListener("click", () => { S[id] = false; save(); apply(id); });
      document.body.appendChild(t); r.tab = t;
    }
    if (r.btn) r.btn.addEventListener("click", () => { S[id] = !S[id]; save(); apply(id); });
    apply(id);
  }
  function setFull(on) {
    S.__full = !!on; save();
    document.body.classList.toggle("fullmap", !!on);
    const b = document.getElementById("fullBtn"); if (b) b.classList.toggle("on", !!on);
    fit();
  }
  function setTicker(show) {
    S.__noticker = !show; save();
    document.body.classList.toggle("no-ticker", !show);
    fit();
  }
  const pill = document.createElement("button");
  pill.id = "fullPill"; pill.innerHTML = "Show panels <kbd>F</kbd>"; pill.title = "Restore all panels (F, H or Esc)";
  pill.addEventListener("click", () => setFull(false));
  document.body.appendChild(pill);

  document.querySelectorAll("[data-panel]").forEach((el) => register(el, { id: el.dataset.panel, title: el.dataset.title, mode: el.dataset.mode, edge: el.dataset.edge }));
  document.getElementById("fullBtn").addEventListener("click", () => setFull(!S.__full));
  document.getElementById("tickerBtn").addEventListener("click", () => setTicker(!!S.__noticker));
  document.addEventListener("keydown", (e) => {
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    const t = e.target; if (t && /^(INPUT|SELECT|TEXTAREA)$/.test(t.tagName) || (t && t.isContentEditable)) return;
    const k = e.key.toLowerCase();
    if (k === "f" || k === "h") { e.preventDefault(); setFull(!S.__full); }
    else if (k === "escape" && S.__full) setFull(false);
  });
  setTicker(!S.__noticker); setFull(!!S.__full);
  if (typeof ResizeObserver !== "undefined") new ResizeObserver(fit).observe(document.getElementById("map"));
  window.addEventListener("resize", fit);
  window.Panels = { register, setFull, fit };
})();
