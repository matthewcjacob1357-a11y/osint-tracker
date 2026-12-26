"""Conflict Risk layer (EXPERIMENTAL ESTIMATE, NOT A PREDICTION).

Per-country scores built from free, keyless public data. Every signal becomes a z-score against the
country's own rolling baseline (or, for static baselines, against all countries). Signals are grouped
into six components; missing signals are dropped and the remaining weights renormalised. All weights
are in data/risk_config.json. Standard library only; GPSJam uses the optional `h3` package.
"""
import csv, gzip, io, json, math, os, re, sys, threading, time, urllib.error, urllib.parse, urllib.request, zipfile
from datetime import datetime, timezone, timedelta

import risk_keyed
ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, "data")
CFG = json.load(open(os.path.join(DATA, "risk_config.json")))
_C = json.load(open(os.path.join(DATA, "risk_countries.json")))
COUNTRIES = _C["countries"]
COUNTRIES.get("TWN", {}).setdefault("subregion", "Eastern Asia")
if "TWN" in COUNTRIES and not COUNTRIES["TWN"]["subregion"]: COUNTRIES["TWN"]["subregion"] = "Eastern Asia"
FSI = _C["fsi_2023"]
FIPS_TO_ISO3 = {f: k for k, c in COUNTRIES.items() for f in c.get("fips", [])}
ISO2_TO_ISO3 = {c["iso2"]: k for k, c in COUNTRIES.items() if c.get("iso2")}
STATIC = CFG["static"]
FOCUS = [c for c in STATIC["focus"] if c in COUNTRIES]
STATE_FILE = os.path.join(DATA, "risk_state.json")
HISTORY_FILE = os.path.join(DATA, "risk_history.jsonl")
UA = "Mozilla/5.0 (compatible; osint-tracker-risk/1.0; educational, low volume)"
ZC = float(CFG.get("z_clip", 3.0))

lock = threading.RLock()
RS = {"gdelt": {}, "gdelt_files": [], "adv_prev": {}, "adv_changes": {}, "gemini": {}, "gemini_last": 0,
      "raw": {}, "scores": {}, "generated": None, "history_day": None}
STATUS = {}
_deps = {}

def _now(): return datetime.now(timezone.utc)
def _iso(): return _now().isoformat()

def _get(url, timeout=30, headers=None, tries=3):
    h = {"User-Agent": UA, "Accept": "*/*", "Accept-Encoding": "gzip"}
    h.update(headers or {})
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=timeout) as r:
                data = r.read(); enc = r.headers.get("Content-Encoding")
            break
        except urllib.error.HTTPError as e:
            if e.code < 500 and e.code != 429 or i == tries - 1: raise
        except (urllib.error.URLError, OSError, ConnectionError):
            if i == tries - 1: raise
        time.sleep(3 * (i + 1))
    if enc == "gzip" or data[:2] == b"\x1f\x8b":
        try: data = gzip.decompress(data)
        except OSError: pass
    return data

def _status(name, ok, n=None, err=None, note=None):
    with lock:
        s = STATUS.setdefault(name, {})
        s.update(ok=ok, last=_iso())
        if n is not None: s["n"] = n
        if err: s["error"] = str(err)[:200]
        elif ok: s.pop("error", None)
        if note: s["note"] = note

def _clip(z): return max(-ZC, min(ZC, z))
def _mean(xs): return sum(xs) / len(xs) if xs else 0.0
def _sd(xs):
    if len(xs) < 2: return 0.0
    m = _mean(xs); return math.sqrt(sum((x - m) ** 2 for x in xs) / (len(xs) - 1))
def _z_own(x, base, floor, rel=0.2):
    """z of x against its own baseline, with a floor on the spread so thin data cannot explode."""
    m, s = _mean(base), _sd(base)
    return _clip((x - m) / max(s, rel * abs(m), floor))
def _z_cross(vals):
    xs = list(vals.values())
    m, s = _mean(xs), _sd(xs) or 1.0
    return {k: _clip((v - m) / s) for k, v in vals.items()}

# ---------------- point-in-country lookup (FIRMS, GPSJam) ----------------
_POLY = None
_cellcache = {}
def _polys():
    global _POLY
    if _POLY is None:
        g = json.load(open(os.path.join(ROOT, "static", "world.geo.json")))
        out = []
        for f in g["features"]:
            gm = f["geometry"]
            polys = gm["coordinates"] if gm["type"] == "MultiPolygon" else [gm["coordinates"]]
            for poly in polys:
                ring = poly[0]
                xs = [p[0] for p in ring]; ys = [p[1] for p in ring]
                out.append((min(xs), min(ys), max(xs), max(ys), ring, f["id"]))
        _POLY = out
    return _POLY

def _pip(x, y, ring):
    inside = False; j = len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i]; xj, yj = ring[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / ((yj - yi) or 1e-12) + xi:
            inside = not inside
        j = i
    return inside

def country_at(lat, lon, step=0.25):
    key = (round(lat / step), round(lon / step))
    if key in _cellcache: return _cellcache[key]
    hit = None
    for x0, y0, x1, y1, ring, iso3 in _polys():
        if x0 <= lon <= x1 and y0 <= lat <= y1 and _pip(lon, lat, ring):
            hit = iso3; break
    _cellcache[key] = hit
    return hit

# ---------------- GDELT 2.0 events (news volume, Goldstein tone, CAMEO classes) ----------------
GD_BASE = "https://data.gdeltproject.org/gdeltv2/"
def _gdelt_ingest(stamp):
    """Aggregate one 15-minute GDELT export file into per-day per-country sums."""
    raw = _get(f"{GD_BASE}{stamp}.export.CSV.zip", timeout=40)
    zf = zipfile.ZipFile(io.BytesIO(raw))
    text = zf.read(zf.namelist()[0]).decode("utf-8", "replace")
    day = f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:8]}"
    agg = {}
    for line in text.splitlines():
        c = line.split("\t")
        if len(c) < 61: continue
        iso3 = FIPS_TO_ISO3.get(c[53])
        if not iso3: continue
        try:
            art = int(c[33] or 0); gold = float(c[30] or 0); q = c[29]; root = c[28]
        except ValueError:
            continue
        a = agg.setdefault(iso3, [0, 0.0, 0, 0, 0, 0])  # articles, goldstein*articles, q4, r14, r15, r13+16
        a[0] += art; a[1] += gold * art
        if q == "4": a[2] += art
        if root == "14": a[3] += art
        elif root == "15": a[4] += art
        elif root in ("13", "16"): a[5] += art
    with lock:
        d = RS["gdelt"].setdefault(day, {"files": 0, "c": {}})
        d["files"] += 1
        d["tot"] = d.get("tot", 0) + sum(v[0] for v in agg.values())
        for k, v in agg.items():
            t = d["c"].setdefault(k, [0, 0.0, 0, 0, 0, 0])
            for i in range(6): t[i] += v[i]
        RS["gdelt_files"].append(stamp)
        RS["gdelt_files"] = RS["gdelt_files"][-4000:]
        keep = (_now() - timedelta(days=CFG["gdelt_backfill_days"] + 8)).strftime("%Y-%m-%d")
        for k in [k for k in RS["gdelt"] if k < keep]: del RS["gdelt"][k]

def gdelt_latest():
    txt = _get(GD_BASE + "lastupdate.txt", timeout=20).decode()
    m = re.search(r"/(\d{14})\.export\.CSV\.zip", txt)
    if not m: raise RuntimeError("no export file in lastupdate.txt")
    stamp = m.group(1)
    if stamp in RS["gdelt_files"]: return
    _gdelt_ingest(stamp)
    _status("gdelt", True, n=len(RS["gdelt"]), note="15-min export; daily per-file means")

def gdelt_backfill():
    """Sample N files per past day so the 30-day baselines exist right after a cold start."""
    per = CFG["gdelt_backfill_files_per_day"]; hours = [int(24 / per * i) for i in range(per)]
    today = _now().date(); done = 0
    for back in range(CFG["gdelt_backfill_days"], 0, -1):
        d = today - timedelta(days=back)
        for h in hours:
            stamp = f"{d:%Y%m%d}{h:02d}0000"
            if stamp in RS["gdelt_files"]: continue
            try: _gdelt_ingest(stamp); done += 1
            except Exception as e: _status("gdelt_backfill", False, err=e)
            time.sleep(0.4)
    _status("gdelt_backfill", True, n=done, note=f"{per} files/day for {CFG['gdelt_backfill_days']} days")

def gdelt_signals():
    """Counts are expressed as the country's SHARE of all GDELT articles that day, so the time of day a
    file was sampled (backfill vs live) does not bias the baseline."""
    with lock:
        days = sorted(RS["gdelt"])
        series = {}
        for day in days:
            d = RS["gdelt"][day]; tot = d.get("tot") or sum(v[0] for v in d["c"].values()) or 1
            for k, v in d["c"].items():
                series.setdefault(k, {})[day] = (v[0] / tot, (v[1] / v[0]) if v[0] else 0.0, v[2] / tot, v[3] / tot, v[4] / tot, v[5] / tot)
    out = {}
    if len(days) < 8: return out, {}
    today = days[-1]; last7 = days[-7:]; last3 = days[-3:]; base = days[-37:-7] or days[:-7]
    base1 = days[-31:-1]
    level = {}
    F = 2e-4  # absolute floor on the spread of a share (0.02 % of all coverage)
    for iso3, s in series.items():
        g = lambda i, ds: [s[d][i] if d in s else 0.0 for d in ds]
        b_art = g(0, base1)
        if _mean(b_art) < 3e-4 and s.get(today, (0,))[0] < 3e-4: continue  # too thin to say anything
        o = {}
        o["news_spike"] = _z_own(s.get(today, (0,))[0], b_art, F, rel=0.25)
        tone_b = [s[d][1] for d in base if d in s and s[d][0] > 0]
        tone7 = [s[d][1] for d in last7 if d in s and s[d][0] > 0]
        if len(tone_b) >= 5 and tone7:
            o["tone_trend"] = _clip(-(_mean(tone7) - _mean(tone_b)) / max(_sd(tone_b), 0.3))
        o["violence_trend"] = _z_own(_mean(g(2, last7)), g(2, base), F / 2, rel=0.25)
        o["protests"] = _z_own(_mean(g(3, last3)), g(3, base), F / 4, rel=0.25)
        o["force_posture"] = _z_own(_mean(g(4, last3)), g(4, base), F / 4, rel=0.25)
        o["diplomatic_downgrade"] = _z_own(_mean(g(5, last3)), g(5, base), F / 4, rel=0.25)
        out[iso3] = o
        level[iso3] = math.log10(1e-6 + _mean(g(2, days[-30:])))
    return out, level

# ---------------- US State Dept travel advisories (keyless JSON) ----------------
def advisories():
    data = json.loads(_get("https://cadataapi.state.gov/api/TravelAdvisories", timeout=40))
    now = _now(); cur = {}
    ALIAS = {"XWB": "PSE", "XGZ": "PSE", "HKG": "CHN", "MAC": "CHN"}
    for a in data:
        m = re.search(r"Level (\d)", a.get("Title", ""))
        if not m: continue
        lvl = int(m.group(1))
        lm = re.search(r"destination\.([a-z]{3})\.html", a.get("Link", ""))
        iso3 = lm.group(1).upper() if lm else None
        iso3 = ALIAS.get(iso3, iso3)
        if iso3 not in COUNTRIES:
            cats = a.get("Category") or []
            iso3 = FIPS_TO_ISO3.get(cats[0]) if cats else None
        if iso3 not in COUNTRIES: continue
        summ = re.sub(r"<[^>]+>", " ", a.get("Summary", "")).lower()
        dep = 3.0 if "ordered departure" in summ else 1.5 if "authorized departure" in summ else \
              2.0 if re.search(r"suspended (its )?operations|embassy (is )?closed", summ) else 0.0
        try: upd = datetime.fromisoformat(a.get("Updated") or a.get("Published"))
        except Exception: upd = None
        c = cur.get(iso3)
        if c is None or lvl > c["level"] or (lvl == c["level"] and dep > c["departure"]):
            cur[iso3] = {"level": lvl, "departure": max(dep, c["departure"] if c else 0), "upd": upd,
                         "title": a.get("Title", ""), "updated": a.get("Updated"), "link": a.get("Link")}
    res = {}
    with lock:
        prev = RS["adv_prev"]; changes = RS["adv_changes"]
        for iso3, v in cur.items():
            lvl, upd = v.pop("level"), v.pop("upd")
            p = prev.get(iso3)
            if p is not None and lvl != p:
                changes[iso3] = {"from": p, "to": lvl, "seen": now.isoformat()}
            prev[iso3] = lvl
            ch = 0.0
            c = changes.get(iso3)
            if c and now - datetime.fromisoformat(c["seen"]) < timedelta(days=14):
                ch = 3.0 if c["to"] > c["from"] else -1.0
            elif upd and now - upd < timedelta(days=7) and lvl >= 3:
                ch = 1.0 if lvl == 3 else 2.0
            res[iso3] = dict(v, level=lvl, change=ch)
    with lock: RS["raw"]["advisories"] = res
    _status("advisories", True, n=len(res))

# ---------------- IODA internet outages (keyless) ----------------
IODA_URL = "https://api.ioda.inetintel.cc.gatech.edu/v2/outages/events"
IODA_DAYS = 27          # IODA now rejects windows of 28 days or more unless entity codes are given (HTTP 400)
IODA_CHUNK = 3 * 86400  # responses are capped at 2048 events, so fetch in short chunks and merge
IODA_CAP = 2048
IODA_GAP = 1.0          # seconds between requests (polite, keyless public API)

def _ioda_fetch(frm, until, depth=0):
    """Events overlapping [frm, until). Splits the window if the response hits the 2048-event cap."""
    url = IODA_URL + "?" + urllib.parse.urlencode({"from": int(frm), "until": int(until), "entityType": "country", "format": "codf", "limit": 5000})
    data = json.loads(_get(url, timeout=60, tries=2)).get("data") or []
    if len(data) >= IODA_CAP and depth < 4 and until - frm > 3600:
        mid = (frm + until) / 2
        time.sleep(IODA_GAP); left = _ioda_fetch(frm, mid, depth + 1)
        time.sleep(IODA_GAP); right = _ioda_fetch(mid, until, depth + 1)
        return left + right
    return data

def ioda():
    until = int(time.time()); frm = until - IODA_DAYS * 86400
    seen, data, ok_chunks, errors = set(), [], 0, []
    t = frm
    while t < until:
        t2 = min(until, t + IODA_CHUNK)
        try:
            for e in _ioda_fetch(t, t2):
                k = (e.get("location"), e.get("start"), e.get("datasource"), e.get("method"))
                if k not in seen: seen.add(k); data.append(e)
            ok_chunks += 1
        except Exception as ex:
            errors.append(str(ex)[:80])
        t = t2
        if t < until: time.sleep(IODA_GAP)
    if not ok_chunks: raise RuntimeError("IODA: all chunks failed: " + "; ".join(errors[:2]))
    daily = {}
    for e in data:
        iso3 = ISO2_TO_ISO3.get(str(e.get("location", "")).split("/")[-1])
        if not iso3: continue
        day = int((until - int(e.get("start", until))) // 86400)
        if 0 <= day < 30:
            daily.setdefault(iso3, [0.0] * 30)[day] += math.log10(1 + max(0.0, float(e.get("score") or 0)))
    res = {}
    for iso3 in COUNTRIES:
        d = daily.get(iso3, [0.0] * 30)
        recent = sum(d[0:3])
        base = [sum(d[i:i + 3]) for i in range(3, 28, 3)]
        res[iso3] = {"z": _z_own(recent, base, 1.0), "recent": round(recent, 2)}
    with lock: RS["raw"]["ioda"] = res
    _status("ioda", True, n=len(data), note=f"{IODA_DAYS}-day window in chunks" + (f"; {len(errors)} chunk(s) failed" if errors else ""))

# ---------------- OFAC recent actions (keyless HTML) ----------------
OFAC_NAMES = {"iran": "IRN", "russia": "RUS", "venezuela": "VEN", "cuba": "CUB", "north korea": "PRK", "dprk": "PRK",
              "syria": "SYR", "belarus": "BLR", "burma": "MMR", "south sudan": "SSD", "sudan": "SDN", "yemen": "YEM",
              "hizballah": "LBN", "lebanon": "LBN", "iraq": "IRQ", "libya": "LBY", "somalia": "SOM", "nicaragua": "NIC",
              "mali": "MLI", "central african": "CAF", "congo": "COD", "ethiopia": "ETH", "afghanistan": "AFG",
              "hong kong": "CHN", "china": "CHN", "chinese military": "CHN", "ukraine": "UKR", "balkans": "SRB",
              "houthi": "YEM", "hamas": "PSE", "haiti": "HTI", "mexico": "MEX", "cartel": "MEX"}
def ofac():
    acts = []
    oldest = (_now() - timedelta(days=92)).strftime("%Y%m%d")
    for page in range(12):
        html = _get(f"https://ofac.treasury.gov/recent-actions?page={page}", timeout=30).decode("utf-8", "replace")
        got = re.findall(r'<a href="/recent-actions/(\d{8})[^"]*"[^>]*>(.*?)</a>', html)
        acts += got
        if got and min(d for d, _ in got) < oldest: break
        time.sleep(1.5)
    now = _now().date(); counts = {}
    for d, title in acts:
        try: age = (now - datetime.strptime(d, "%Y%m%d").date()).days
        except ValueError: continue
        if age > 90 or "designation" not in title.lower(): continue
        t = title.lower()
        hit = set()
        for name, iso3 in OFAC_NAMES.items():
            if name == "sudan" and "south sudan" in t and t.count("sudan") == 1: continue
            if name in t: hit.add(iso3)
        for iso3 in hit:
            c = counts.setdefault(iso3, [0] * 5)  # buckets of ~18 days, 0 = newest
            c[min(4, age // 18)] += 1
    res = {}
    for iso3 in COUNTRIES:
        c = counts.get(iso3, [0] * 5)
        res[iso3] = {"z": _z_own(c[0], c[1:], 1.0), "recent": c[0]}
    with lock: RS["raw"]["ofac"] = res
    _status("ofac", True, n=len(acts))

# ---------------- markets: Yahoo chart API (same free source as the Markets tab) ----------------
def _yahoo(sym):
    d = json.loads(_get(f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(sym)}?range=6mo&interval=1d",
                        timeout=20))["chart"]["result"][0]
    out = {}
    for t, c in zip(d["timestamp"], d["indicators"]["quote"][0]["close"]):
        if c: out[datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d")] = c
    return out

def _ret5(series):
    ds = sorted(series); v = [series[d] for d in ds]
    return {ds[i]: math.log(v[i] / v[i - 5]) for i in range(5, len(v))}

def _zlast(r):
    ks = sorted(r)
    if len(ks) < 25: return None
    hist = [r[k] for k in ks[:-5]]
    return (r[ks[-1]] - _mean(hist)) / max(_sd(hist), 0.004)

def markets():
    got, bad = {}, []
    syms = {"SPY", "BZ=F", "GC=F"} | {s for b in STATIC["defense_baskets"].values() for s in b}
    syms |= {f"{c}=X" for c in STATIC["currency"].values()}
    for s in sorted(syms):
        try: got[s] = _yahoo(s)
        except Exception: bad.append(s)
        time.sleep(0.4)
    res = {"baskets": {}, "fx": {}}
    spy = _ret5(got["SPY"]) if "SPY" in got else {}
    for name, members in STATIC["defense_baskets"].items():
        rets = [_ret5(got[m]) for m in members if m in got]
        if not rets or not spy: continue
        # match each local close to the nearest earlier SPY 5-day return (calendars differ)
        sd = sorted(spy)
        def spy_at(day):
            prior = [d for d in sd if d <= day]
            return spy[prior[-1]] if prior else None
        days = sorted(set.intersection(*[set(r) for r in rets]))
        ar = {}
        for day in days:
            s = spy_at(day)
            if s is not None: ar[day] = _mean([r[day] for r in rets]) - s
        z = _zlast(ar)
        if z is not None: res["baskets"][name] = {"z": _clip(z), "ar5": round(ar[sorted(ar)[-1]] * 100, 2)}
    for k, sym in (("brent", "BZ=F"), ("gold", "GC=F")):
        if sym in got:
            r = _ret5(got[sym]); z = _zlast(r)
            if z is not None: res[k] = {"z": _clip(z), "r5": round(r[sorted(r)[-1]] * 100, 2)}
    for iso3, cur in STATIC["currency"].items():
        sym = f"{cur}=X"
        if sym in got and len(got[sym]) > 30:
            r = _ret5(got[sym]); z = _zlast(r)
            if z is not None: res["fx"][iso3] = {"z": _clip(z), "r5": round(r[sorted(r)[-1]] * 100, 2), "sym": sym}
    with lock: RS["raw"]["markets"] = res
    _status("markets", True, n=len(got), note=("missing: " + ", ".join(bad)) if bad else None)

# ---------------- UNHCR displacement (keyless API) ----------------
def unhcr():
    yr = _now().year - 1; items = []
    for y in (yr, yr - 1, yr - 2):
        url = f"https://api.unhcr.org/population/v1/population/?year={y}&coo_all=true&limit=400"
        items = json.loads(_get(url, timeout=40)).get("items", [])
        if len(items) > 50: break
    vals = {}
    for it in items:
        iso3 = it.get("coo_iso")
        if iso3 in COUNTRIES:
            tot = sum(float(it.get(k) or 0) for k in ("refugees", "asylum_seekers", "idps", "oip") if str(it.get(k, "")).replace(".", "").isdigit())
            vals[iso3] = math.log10(1 + tot)
    with lock: RS["raw"]["unhcr"] = {"z": _z_cross(vals), "year": y}
    _status("unhcr", True, n=len(vals), note=f"year {y}")

# ---------------- FAO food price index (keyless CSV) ----------------
def fao():
    page = _get("https://www.fao.org/worldfoodsituation/foodpricesindex/en/", timeout=30).decode("utf-8", "replace")
    m = re.search(r'href="([^"]*food_price_indices_data\.csv[^"]*)"', page)
    url = m.group(1).replace("&amp;", "&") if m else \
        "https://www.fao.org/media/docs/worldfoodsituationlibraries/wfs-library/food_price_indices_data.csv?download=true"
    rows = list(csv.reader(io.StringIO(_get(url, timeout=30).decode("utf-8", "replace"))))
    ser = [(r[0], float(r[1])) for r in rows if r and re.match(r"\d{4}-\d{2}$", r[0]) and r[1].strip()]
    ser = [s for s in ser if s[0] >= "2000-01"]
    ch = [math.log(ser[i][1] / ser[i - 3][1]) for i in range(3, len(ser))]
    z = _clip((ch[-1] - _mean(ch[:-1])) / max(_sd(ch[:-1]), 0.01))
    with lock: RS["raw"]["fao"] = {"z": z, "month": ser[-1][0], "index": ser[-1][1], "chg3m": round(ch[-1] * 100, 2)}
    _status("fao", True, n=len(ser), note=f"latest {ser[-1][0]}")

# ---------------- drought: Open-Meteo archive at the country centroid (keyless) ----------------
def drought():
    end = (_now() - timedelta(days=6)).date(); res = dict(RS["raw"].get("drought", {}))
    start = end.replace(year=end.year - 10) - timedelta(days=95)
    for iso3 in FOCUS:
        lat, lon = COUNTRIES[iso3]["centroid"]
        url = ("https://archive-api.open-meteo.com/v1/archive?" + urllib.parse.urlencode(
            {"latitude": lat, "longitude": lon, "start_date": str(start), "end_date": str(end), "daily": "precipitation_sum"}))
        try:
            d = json.loads(_get(url, timeout=30))["daily"]
        except Exception as e:
            _status("drought", False, err=e); time.sleep(2); continue
        pr = dict(zip(d["time"], d["precipitation_sum"]))
        def win(e):
            s = e - timedelta(days=89)
            v = [pr.get(str(s + timedelta(days=i))) for i in range(90)]
            v = [x for x in v if x is not None]
            return sum(v) if len(v) > 80 else None
        now = win(end)
        hist = [w for w in (win(end.replace(year=end.year - k)) for k in range(1, 11)) if w is not None]
        if now is not None and len(hist) >= 5:
            res[iso3] = {"z": _clip(-(now - _mean(hist)) / max(_sd(hist), 10.0)), "mm90": round(now), "mm90_avg": round(_mean(hist))}
        time.sleep(1.5)
    with lock: RS["raw"]["drought"] = res
    _status("drought", True, n=len(res), note="focus countries only, one centroid point each")

# ---------------- NASA FIRMS fire hotspots (keyless public 7-day CSV) ----------------
def firms():
    url = "https://firms.modaps.eosdis.nasa.gov/data/active_fire/modis-c6.1/csv/MODIS_C6_1_Global_7d.csv"
    raw = _get(url, timeout=90).decode("utf-8", "replace")
    focus = set(FOCUS); bb = {k: COUNTRIES[k]["bbox"] for k in focus}
    counts = {}; days = set()
    rd = csv.DictReader(io.StringIO(raw))
    for r in rd:
        try:
            lat, lon, conf = float(r["latitude"]), float(r["longitude"]), int(float(r.get("confidence") or 0))
        except (ValueError, KeyError): continue
        if conf < 50: continue
        if not any(b[0] <= lon <= b[2] and b[1] <= lat <= b[3] for b in bb.values()): continue
        iso3 = country_at(lat, lon)
        if iso3 in focus:
            day = r["acq_date"]; days.add(day)
            counts.setdefault(iso3, {}).setdefault(day, 0); counts[iso3][day] += 1
    ds = sorted(days)
    if len(ds) < 4: raise RuntimeError("too few days in FIRMS file")
    last, base = ds[-2], ds[:-2]  # the newest day is partial, so score the last full day
    res = {}
    for iso3 in focus:
        c = counts.get(iso3, {})
        b = [c.get(d, 0) for d in base]
        res[iso3] = {"z": _z_own(c.get(last, 0), b, max(3.0, math.sqrt(_mean(b) or 1))), "day": c.get(last, 0)}
    with lock: RS["raw"]["firms"] = res
    _status("firms", True, n=sum(sum(v.values()) for v in counts.values()), note="MODIS 7-day file, focus countries")

# ---------------- GPSJam (keyless daily CSV, needs the h3 package) ----------------
_hexcache = {}
def gpsjam():
    try:
        import h3
    except ImportError:
        _status("gpsjam", False, err="python package h3 not installed (pip install h3)"); return
    man = _get("https://gpsjam.org/data/manifest.csv", timeout=30).decode()
    dates = [l.split(",")[0] for l in man.splitlines()[1:] if l.strip()][-15:]
    per = {}
    cache = RS["raw"].setdefault("gpsjam_days", {})
    for d in dates:
        if d not in cache:
            txt = _get(f"https://gpsjam.org/data/{d}-h3_4.csv", timeout=60).decode()
            agg = {}
            for line in txt.splitlines()[1:]:
                p = line.split(",")
                if len(p) < 3: continue
                hx = p[0]
                if hx not in _hexcache:
                    lat, lon = h3.cell_to_latlng(hx); _hexcache[hx] = country_at(lat, lon, step=0.5)
                iso3 = _hexcache[hx]
                if not iso3: continue
                a = agg.setdefault(iso3, [0, 0]); a[0] += int(p[1]); a[1] += int(p[2])
            cache[d] = {k: v[1] / (v[0] + v[1]) for k, v in agg.items() if v[0] + v[1] >= 20}
            time.sleep(1)
        per[d] = cache[d]
    for k in [k for k in cache if k not in dates]: del cache[k]
    last, base = dates[-1], dates[:-1]
    res = {}
    for iso3 in COUNTRIES:
        if iso3 not in per[last]: continue
        b = [per[d][iso3] for d in base if iso3 in per[d]]
        if len(b) >= 5: res[iso3] = {"z": _z_own(per[last][iso3], b, 0.02), "bad_share": round(per[last][iso3] * 100, 1)}
    with lock: RS["raw"]["gpsjam"] = res
    _status("gpsjam", True, n=len(res), note=f"latest {last}")

# ---------------- tracker feed mentions ----------------
DEMONYM = {"UKR": "ukrain", "RUS": "russia", "ISR": "israel", "IRN": "iran", "CHN": "china|chinese", "TWN": "taiwan",
           "PRK": "north korea", "KOR": "south korea", "YEM": "yemen|houthi", "LBN": "lebanon|hezbollah", "SYR": "syria",
           "IRQ": "iraq", "PSE": "gaza|west bank|palestin", "VEN": "venezuela", "PHL": "philippin", "JPN": "japan",
           "IND": "india", "PAK": "pakistan", "SDN": "sudan", "SOM": "somali", "LBY": "libya", "POL": "poland|polish",
           "SAU": "saudi", "TUR": "turkey|turkish|türkiye", "EGY": "egypt", "CUB": "cuba", "MEX": "mexic", "COL": "colombia"}
def tracker_mentions():
    evs = _deps["events"]() if "events" in _deps else []
    titles = [((e.get("title") or "") + " " + (e.get("summary") or "")).lower() for e in evs]
    vals = {}
    for iso3 in FOCUS:
        pat = DEMONYM.get(iso3) or re.escape(COUNTRIES[iso3]["name"].lower())
        rx = re.compile(r"\b(" + pat + r")")
        vals[iso3] = math.log1p(sum(1 for t in titles if rx.search(t)))
    return _z_cross(vals) if any(vals.values()) else {}

# ---------------- Gemini: hostile tone, military moves, one-line explanation ----------------
GEM_PROMPT = """You score recent public news headlines about countries for an EXPERIMENTAL educational conflict-risk map.
For each country you get recent headlines and the strongest numeric signals. Return JSON only:
{"countries":[{"iso3":"UKR","hostility":0.0,"dehumanizing":0.0,"military_moves":0.0,"explain":"..."}]}
- hostility 0..1: how hostile / escalatory the coverage is (0.3 = normal political news, 0.8+ = active fighting or threats of war).
- dehumanizing 0..1: dehumanising or eliminationist language about a group (0 = none).
- military_moves 0..1: reported military exercises, troop deployments, mobilisation or major arms deals (0 = none, 1 = major).
- explain: ONE plain sentence, max 28 words, saying why the score is where it is, naming the top signals. Hedge; never predict war."""

def gemini_pass(force=False):
    if not _deps.get("llm_enabled"): _status("gemini", False, err="GEMINI_API_KEY not set"); return
    g = CFG["gemini"]
    if not force and time.time() - RS["gemini_last"] < g["refresh_hours"] * 3600: return
    sc = RS["scores"].get("short", {})
    top = sorted(sc, key=lambda k: -sc[k]["score"])[:g["top_n"]]
    if not top: return
    blocks = []
    for iso3 in top:
        name = COUNTRIES[iso3]["name"]
        heads = []
        try:
            raw = _get(_deps["gnews"](f'"{name}" military OR attack OR troops OR protest OR sanctions'), timeout=20)
            heads = [it["title"] for it in _deps["parse_rss"](raw, "Google News")[:g["headlines_per_country"]]]
        except Exception:
            pass
        sig = ", ".join(f"{t['label_short']} z={t['z']:+.1f}" for t in sc[iso3]["top"][:3])
        blocks.append(f"## {iso3} {name}\nSignals: {sig}\n" + "\n".join("- " + h for h in heads))
        time.sleep(1.5)
    msgs = [{"role": "system", "content": GEM_PROMPT}, {"role": "user", "content": "\n\n".join(blocks)}]
    out = None
    for attempt in range(3):
        try:
            out = _deps["llm_chat"](msgs, timeout=90); break
        except Exception as e:
            err = e
            if attempt < 2 and ("503" in str(e) or "429" in str(e) or "imeout" in str(e)): time.sleep(30 * (attempt + 1)); continue
            # retry in ~30 min instead of waiting the full refresh period
            _status("gemini", False, err=e); RS["gemini_last"] = time.time() - g["refresh_hours"] * 3600 + 1800; return
    got = 0
    with lock:
        for c in (out or {}).get("countries", []):
            iso3 = str(c.get("iso3", "")).upper()
            if iso3 not in COUNTRIES: continue
            f = lambda k: max(0.0, min(1.0, float(c.get(k) or 0)))
            RS["gemini"][iso3] = {"hostility": f("hostility"), "dehumanizing": f("dehumanizing"), "military_moves": f("military_moves"),
                                  "explain": str(c.get("explain", ""))[:240], "at": _iso()}
            got += 1
        RS["gemini_last"] = time.time()
        cut = (_now() - timedelta(hours=36)).isoformat()
        for k in [k for k, v in RS["gemini"].items() if v["at"] < cut]: del RS["gemini"][k]
    _status("gemini", True, n=got, note=f"{len(top)} countries per {g['refresh_hours']} h, one batched call")

# ---------------- scoring ----------------
SHORT_LABEL = {"force_posture": "force-posture reports", "fires": "fire hotspots", "gps_jamming": "GPS jamming",
    "tracker_mentions": "tracker feed mentions", "internet_outages": "internet outages", "protests": "protests",
    "hostile_tone_ai": "hostile tone (AI)", "displacement": "displacement", "advisory_change": "travel-advisory change",
    "embassy_departure": "embassy departure", "advisory_level": "travel-advisory level", "sanctions": "OFAC sanctions",
    "diplomatic_downgrade": "threats / reduced relations", "military_moves_ai": "military moves (AI)", "arms_imports": "arms imports",
    "defense_stocks": "defense stocks", "oil": "oil", "gold": "gold", "currency": "currency", "food_prices": "food prices",
    "news_spike": "news volume spike", "tone_trend": "hostile news tone", "violence_trend": "violence trend",
    "violence_level": "violence level", "fragility": "fragility", "resource_dispute": "resource dispute", "drought": "drought",
    "acled_events": "ACLED violent events", "ucdp_deaths": "UCDP conflict deaths", "cf_outages": "Cloudflare outage reports", "notam_restrictions": "airspace-restriction NOTAMs"}

def collect_signals():
    raw = RS["raw"]; sig = {k: {} for k in COUNTRIES}
    gd, level = gdelt_signals()
    for k, o in gd.items(): sig[k].update(o)
    for k, z in _z_cross(level).items(): sig[k]["violence_level"] = z
    for k, v in raw.get("firms", {}).items(): sig[k]["fires"] = v["z"]
    for k, v in raw.get("gpsjam", {}).items(): sig[k]["gps_jamming"] = v["z"]
    for k, z in tracker_mentions().items(): sig[k]["tracker_mentions"] = z
    for k, v in raw.get("ioda", {}).items(): sig[k]["internet_outages"] = v["z"]
    for k, z in raw.get("unhcr", {}).get("z", {}).items(): sig[k]["displacement"] = z
    for k, v in raw.get("advisories", {}).items():
        sig[k]["advisory_level"] = float(v["level"] - 2)
        sig[k]["advisory_change"] = v["change"]; sig[k]["embassy_departure"] = v["departure"]
    for k, v in raw.get("ofac", {}).items(): sig[k]["sanctions"] = v["z"]
    top10 = STATIC["arms_imports_sipri_2020_24_top10"]
    for k, z in _z_cross({k: (1.0 - top10.index(k) * 0.08) if k in top10 else 0.0 for k in COUNTRIES}).items():
        sig[k]["arms_imports"] = z
    gcfg = CFG["gemini"]
    for k, v in RS["gemini"].items():
        sig[k]["hostile_tone_ai"] = _clip((max(v["hostility"], v["dehumanizing"] * 1.2) - gcfg["zero_point"]) / gcfg["scale"])
        sig[k]["military_moves_ai"] = _clip((v["military_moves"] - gcfg["zero_point"]) / gcfg["scale"])
    m = raw.get("markets", {}); exp = STATIC["defense_exposure"]
    for k in COUNTRIES:
        basket, w = exp.get(k, exp["_default"])
        if basket in m.get("baskets", {}): sig[k]["defense_stocks"] = m["baskets"][basket]["z"] * w
        if "brent" in m and k in STATIC["oil_exposure"]: sig[k]["oil"] = m["brent"]["z"] * STATIC["oil_exposure"][k]
        if "gold" in m: sig[k]["gold"] = m["gold"]["z"] * 0.5
        if k in m.get("fx", {}): sig[k]["currency"] = m["fx"][k]["z"]
        if "fao" in raw and k in FSI: sig[k]["food_prices"] = _clip(raw["fao"]["z"] * FSI[k] / 100.0)
    fr = raw.get("fred", {})
    for k in COUNTRIES:  # FRED (optional key) only fills gaps left by Yahoo Finance
        if "brent" not in m and "brent" in fr and k in STATIC["oil_exposure"]: sig[k]["oil"] = fr["brent"]["z"] * STATIC["oil_exposure"][k]
        if k not in m.get("fx", {}) and k in fr.get("fx", {}): sig[k]["currency"] = fr["fx"][k]["z"]
    risk_keyed.signals(sys.modules[__name__], sig)
    for k, z in _z_cross({k: FSI[k] for k in COUNTRIES if k in FSI}).items(): sig[k]["fragility"] = z
    for k, z in _z_cross({k: STATIC["resource_dispute"].get(k, 0.0) for k in COUNTRIES}).items(): sig[k]["resource_dispute"] = z
    for k, v in raw.get("drought", {}).items(): sig[k]["drought"] = v["z"]
    return sig

def score(sig, horizon):
    h = CFG["horizons"][horizon]; S = CFG["signals"]; W = h["components"]
    comps, contrib = {}, []
    for comp in W:
        items = [(s, S[s][horizon], sig[s]) for s in S if S[s]["component"] == comp and S[s][horizon] > 0 and s in sig]
        tw = sum(w for _, w, _ in items)
        if tw: comps[comp] = (sum(w * z for _, w, z in items) / tw, items, tw)
    totw = sum(W[c] for c in comps)
    if not totw: return None
    R = sum(W[c] * comps[c][0] for c in comps) / totw
    for c, (val, items, tw) in comps.items():
        for s, w, z in items:
            contrib.append({"id": s, "label": S[s]["label"], "label_short": SHORT_LABEL.get(s, s), "component": c,
                            "z": round(z, 2), "contrib": round(h["k"] * W[c] / totw * w / tw * z, 3)})
    contrib.sort(key=lambda x: -x["contrib"])
    P = 100.0 / (1.0 + math.exp(-(h["k"] * R - h["b"])))
    return {"score": round(P, 1), "R": round(R, 3), "coverage": round(totw / sum(W.values()), 2),
            "components": {c: round(v[0], 2) for c, v in comps.items()},
            "n_signals": sum(len(v[1]) for v in comps.values()), "top": contrib[:5], "all": contrib}

# signals that are the same every day or the same for every country; a country needs 3+ other signals to be shaded
STATIC_LIKE = {"fragility", "resource_dispute", "arms_imports", "displacement", "advisory_level", "gold", "food_prices", "defense_stocks"}
def compute():
    with lock:
        sig = collect_signals()
        out = {}
        for hz in CFG["horizons"]:
            res = {}
            for k, s in sig.items():
                r = score(s, hz)
                dyn = sum(1 for x in s if x not in STATIC_LIKE)
                if r and r["coverage"] >= CFG["min_coverage"] and r["n_signals"] >= 4 and dyn >= 3: res[k] = r
            out[hz] = res
        RS["scores"] = out; RS["signals"] = sig; RS["generated"] = _iso()
        _append_history(sig, out)

def _append_history(sig, out):
    day = _now().strftime("%Y-%m-%d")
    if RS.get("history_day") == day: return
    RS["history_day"] = day
    rec = {"day": day, "generated": RS["generated"], "config_weights": {h: CFG["horizons"][h] for h in CFG["horizons"]},
           "countries": {k: {"z": {s: round(z, 3) for s, z in sig[k].items()},
                             **{h: out[h][k]["score"] for h in out if k in out[h]}} for k in sig if sig[k]}}
    try:
        lines = open(HISTORY_FILE).read().splitlines()[-399:] if os.path.exists(HISTORY_FILE) else []
        lines.append(json.dumps(rec, separators=(",", ":")))
        open(HISTORY_FILE, "w").write("\n".join(lines) + "\n")
    except OSError as e:
        _status("history", False, err=e)

def save():
    with lock:
        keep = {k: RS[k] for k in ("gdelt", "gdelt_files", "adv_prev", "adv_changes", "gemini", "gemini_last", "raw", "history_day")}
        try:
            tmp = STATE_FILE + ".tmp"; json.dump(keep, open(tmp, "w")); os.replace(tmp, STATE_FILE)
        except (OSError, TypeError) as e:
            _status("state_save", False, err=e)

def load():
    try:
        d = json.load(open(STATE_FILE))
        with lock: RS.update(d)
    except (OSError, ValueError):
        pass

# ---------------- scheduler ----------------
FAST = [("gdelt", gdelt_latest), ("advisories", advisories), ("ioda", ioda), ("ofac", ofac), ("fao", fao),
        ("unhcr", unhcr), ("markets", markets)]
SLOW = [("firms", firms), ("gpsjam", gpsjam), ("drought", drought)]
JOBS = FAST + SLOW
_last = {}
def _recompute():
    _last["compute"] = time.time()
    _safe("compute", compute)
    save()

def _runner(jobs, first_compute):
    mins = CFG["refresh_minutes"]
    while True:
        ran = False
        for name, fn in jobs:
            if time.time() - _last.get(name, 0) >= mins.get(name, 60) * 60:
                _last[name] = time.time(); _safe(name, fn); ran = True
                if first_compute and not RS["scores"]: _recompute()  # show something as soon as possible
        if ran and not first_compute: _recompute()
        if first_compute and (time.time() - _last.get("compute", 0) >= mins["compute"] * 60 or not RS["scores"]):
            _recompute()
        if first_compute and RS["scores"]:
            before = RS["gemini_last"]
            _safe("gemini", gemini_pass)  # self-throttled to once per refresh_hours
            if RS["gemini_last"] != before: _recompute()
        time.sleep(30)

def _backfill():
    _safe("gdelt_backfill", gdelt_backfill)
    _recompute()

def _loop():
    if RS.get("raw"): _recompute()  # restored state: scores right away
    threading.Thread(target=_backfill, daemon=True).start()
    threading.Thread(target=_runner, args=(SLOW, False), daemon=True).start()
    _runner(FAST, True)

def _safe(name, fn):
    try: fn()
    except Exception as e:
        _status(name, False, err=e)
        if "log_err" in _deps: _deps["log_err"](f"risk {name}: {e}")

def _keyed(fn):
    return lambda: fn(sys.modules[__name__])

def start(**deps):
    _deps.update(deps)
    load()
    # optional keyed sources switch on automatically when their env vars exist
    if risk_keyed.enabled("firms_keyed"):
        SLOW[:] = [(n, _keyed(risk_keyed.firms_keyed)) if n == "firms" else (n, f) for n, f in SLOW]
    for name, fn in reversed(risk_keyed.active_jobs()):  # quick keyed jobs first so they are not stuck behind the long FIRMS sweep
        SLOW.insert(0, (name, _keyed(fn))); CFG["refresh_minutes"].setdefault(name, risk_keyed.MINUTES[name])
    global JOBS
    JOBS = FAST + SLOW
    threading.Thread(target=_loop, daemon=True).start()

# ---------------- API payloads ----------------
SKIPPED_STATIC = [
    {"source": "AISStream ship tracking", "why": "needs a free API key (sign-up) and a persistent websocket; also outside this app's no-transponder-tracking scope"},
    {"source": "Google Trends (pytrends)", "why": "unofficial, blocks cloud IPs with HTTP 429; not reliable enough"},
    {"source": "SIPRI arms-transfer database", "why": "no API; a static top-10 importer list (SIPRI 2020-24 fact sheet) is used"},
]
def payload(horizon="short"):
    hz = horizon if horizon in CFG["horizons"] else "short"
    with lock:
        sc = RS["scores"].get(hz, {})
        countries = {}
        for k, r in sc.items():
            g = RS["gemini"].get(k)
            countries[k] = {"name": COUNTRIES[k]["name"], "score": r["score"], "R": r["R"], "coverage": r["coverage"],
                            "components": r["components"], "n_signals": r["n_signals"],
                            "top": [{kk: t[kk] for kk in ("id", "label", "label_short", "z", "contrib")} for t in r["top"]],
                            "explain": g["explain"] if g else _template_explain(r), "explain_source": "gemini" if g else "template"}
        return {"experimental": True, "disclaimer": "Experimental estimate from public data, not a prediction. Do not use it for safety, travel or investment decisions.",
                "horizon": hz, "horizon_label": CFG["horizons"][hz]["label"], "generated": RS["generated"],
                "countries": countries, "sources": dict(STATUS), "skipped": risk_keyed.skipped() + SKIPPED_STATIC}

def _template_explain(r):
    up = [t["label_short"] for t in r["top"] if t["contrib"] > 0][:3]
    return ("Mainly driven by " + ", ".join(up) + ".") if up else "No signal is unusually high right now."

def country(iso3):
    iso3 = (iso3 or "").upper()
    with lock:
        if iso3 not in COUNTRIES: return None
        raw = RS["raw"]; out = {"iso3": iso3, "name": COUNTRIES[iso3]["name"], "signals": RS.get("signals", {}).get(iso3, {}),
                                "gemini": RS["gemini"].get(iso3), "advisory": raw.get("advisories", {}).get(iso3)}
        for hz in CFG["horizons"]:
            r = RS["scores"].get(hz, {}).get(iso3)
            out[hz] = dict(r, all=r["all"]) if r else None
        return out

def config():
    return CFG

def history_text():
    try: return open(HISTORY_FILE).read()
    except OSError: return ""
