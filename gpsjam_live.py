"""GPS-interference layer. EXPERIMENTAL INFERENCE, not proof of jamming.

Live: a few wide-radius adsb.lol queries (keyless, 500 requests/day per IP) over hotspot regions, spread over the hour. Each airborne
ADS-B aircraft reports its position accuracy (NACp, and NIC); one with NACp < 8 (worse than 0.05 nm) is counted as "degraded", the same
rule GPSJAM uses. Observations are aggregated per H3 cell (resolution 4, ~1,700 km2) over a rolling window (12 h); a cell is shown only with
at least MIN_AC distinct aircraft (3; 8 where GPSJAM's daily file already covers the cell). A cell is classified per AIRCRAFT (majority of its samples in that cell), so one slow-reporting
aircraft cannot dominate.
Fallback: GPSJAM's own daily H3 file (https://gpsjam.org, fetched every 6 h) for cells the live data is too thin to colour.
Requires the `h3` package (already in requirements.txt); without it the layer reports itself as unavailable.
Standard library + h3 only.
"""
import json, math, os, threading, time, urllib.error, urllib.request
from datetime import datetime, timezone

try:
    import h3
except ImportError:
    h3 = None

ROOT = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(ROOT, "data", "gpsjam_live_cache.json")
RES = 4
WINDOW_H = float(os.environ.get("GPSJAM_WINDOW_H", "12"))
MIN_AC = int(os.environ.get("GPSJAM_MIN_AIRCRAFT", "3"))
DAILY_MIN_AC = 10
LIVE_OVERRIDE_AC = 8   # a cell GPSJAM also covers is taken from live data only once live has this many aircraft
INTERVAL = float(os.environ.get("GPSJAM_POLL_MIN", "55")) * 60      # per region; 10 regions -> ~260 requests/day
DAILY_CAP = int(os.environ.get("GPSJAM_MAX_REQ_DAY", "320"))         # hard self-imposed cap, under adsb.lol's 500/day/IP
MIN_REMAINING = 60                                                   # stop when adsb.lol says fewer calls are left
ENABLED = os.environ.get("GPSJAM_ENABLED", "1") != "0"
UA = "osint-tracker-educational/1.0 (+https://osint-tracker-a9nr.onrender.com; low volume)"
# adsb.lol answers circles up to 250 nm
REGIONS = [
    ("baltic", "Baltic / Kaliningrad", 55.0, 21.0), ("finland", "Gulf of Finland / Nordics", 59.5, 25.0),
    ("poland", "Poland / Belarus / W. Ukraine", 51.0, 24.0), ("blacksea-w", "Romania / Moldova / W. Black Sea", 45.5, 29.0),
    ("caucasus", "Black Sea E. / Caucasus", 41.5, 41.0), ("levant", "Eastern Med / Levant", 33.5, 35.5),
    ("gulf", "Persian Gulf / Hormuz", 26.5, 52.0), ("iraq", "Iraq / Kuwait / W. Iran", 31.0, 45.5),
    ("redsea", "Red Sea / Yemen", 15.5, 43.0), ("korea", "Korean peninsula", 37.5, 127.5),
]
lock = threading.RLock()
OBS = {}                      # cell -> {icao: [ts, good, bad]}
REG = {r[0]: {"last": 0.0, "ok": None, "n": 0, "error": None} for r in REGIONS}
REQ = {"day": "", "count": 0, "remaining": None, "pause_until": 0.0}
DAILY = {"date": None, "cells": {}, "fetched": 0.0, "centers": {}, "error": None}
_started = {"v": False}

def _now(): return time.time()
def _iso(ts=None): return datetime.fromtimestamp(ts or _now(), timezone.utc).isoformat()
def available(): return h3 is not None and ENABLED

def _http(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Encoding": "gzip"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data, hdr = r.read(), r.headers
    if data[:2] == b"\x1f\x8b":
        import gzip; data = gzip.decompress(data)
    return data, hdr

def _day_reset():
    d = time.strftime("%Y-%m-%d", time.gmtime())
    if REQ["day"] != d: REQ.update(day=d, count=0)

# ---------------------------------------------------------------- live aggregation
def classify(ac):
    """True = degraded, False = good, None = no usable accuracy field. Airborne ADS-B only."""
    if not str(ac.get("type", "")).startswith("adsb"): return None          # skip MLAT / TIS-B / ADS-R: no own-GPS accuracy
    if "lat" not in ac or "lon" not in ac or ac.get("seen_pos", 99) > 20: return None
    alt = ac.get("alt_baro")
    if alt == "ground" or not isinstance(alt, (int, float)) or alt < 500: return None
    nacp = ac.get("nac_p")
    if isinstance(nacp, int): return nacp < 8
    nic = ac.get("nic")
    if isinstance(nic, int) and nic >= 1: return nic < 6                       # NIC 0 means "unknown", not "bad"
    return None

def ingest(aircraft, ts=None):
    ts = ts or _now(); n = 0
    with lock:
        for ac in aircraft:
            bad = classify(ac)
            if bad is None: continue
            try: cell = h3.latlng_to_cell(ac["lat"], ac["lon"], RES)
            except Exception: continue
            rec = OBS.setdefault(cell, {}).setdefault(str(ac.get("hex")), [ts, 0, 0])
            rec[0] = ts; rec[2 if bad else 1] += 1; n += 1
    return n

def _prune():
    cut = _now() - WINDOW_H * 3600
    with lock:
        for c in list(OBS):
            for k in [k for k, v in OBS[c].items() if v[0] < cut]: del OBS[c][k]
            if not OBS[c]: del OBS[c]

def poll(region):
    rid, name, lat, lon = region
    _day_reset()
    if REQ["count"] >= DAILY_CAP: raise RuntimeError("daily self-imposed request cap reached")
    if REQ["remaining"] is not None and 0 < REQ["remaining"] < MIN_REMAINING: raise RuntimeError("adsb.lol quota nearly used up")
    if _now() < REQ["pause_until"]: raise RuntimeError("paused after HTTP 429 (adsb.lol rate limit), retrying later")
    REQ["count"] += 1
    try:
        data, hdr = _http(f"https://api.adsb.lol/v2/point/{lat}/{lon}/250")
    except urllib.error.HTTPError as e:
        if e.code == 429:   # shared hosting IPs can already be over adsb.lol's per-IP quota: back off hard, 30 min doubling to 6 h
            REQ["fails"] = REQ.get("fails", 0) + 1
            REQ["pause_until"] = _now() + min(6 * 3600, 1800 * 2 ** (REQ["fails"] - 1)); REQ["remaining"] = 0
            REG[rid]["rate_limited"] = True
        raise
    REQ["fails"] = 0; REQ["remaining"] = None
    REG[rid]["rate_limited"] = False
    try: REQ["remaining"] = int(hdr.get("x-ratelimit-remaining"))
    except (TypeError, ValueError): pass
    ac = json.loads(data).get("ac", [])
    n = ingest(ac)
    REG[rid].update(ok=True, last=_now(), n=n, total=len(ac), error=None)
    return n

# ---------------------------------------------------------------- GPSJAM daily fallback
def refresh_daily(force=False):
    if not force and _now() - DAILY["fetched"] < 6 * 3600: return
    try:
        man, _ = _http("https://gpsjam.org/data/manifest.csv")
        dates = [l.split(",")[0] for l in man.decode().splitlines()[1:] if l.strip()]
        d = dates[-1]
        if d == DAILY["date"] and DAILY["cells"]:
            DAILY["fetched"] = _now(); return
        txt, _ = _http(f"https://gpsjam.org/data/{d}-h3_4.csv", timeout=90)
        cells, centers = {}, {}
        for line in txt.decode().splitlines()[1:]:
            p = line.split(",")
            if len(p) < 3: continue
            good, bad = int(p[1]), int(p[2])
            if good + bad < DAILY_MIN_AC: continue
            cells[p[0]] = (good, bad)
            la, lo = h3.cell_to_latlng(p[0]); centers[p[0]] = (round(la, 3), round(lo, 3))
        with lock: DAILY.update(date=d, cells=cells, centers=centers, fetched=_now(), error=None)
    except Exception as e:
        DAILY["error"] = str(e)[:120]; DAILY["fetched"] = _now() - 5 * 3600   # retry in an hour

# ---------------------------------------------------------------- merged view
def _live_cells():
    out = {}
    with lock:
        for c, acs in OBS.items():
            n = len(acs)
            if n < MIN_AC: continue
            bad = sum(1 for v in acs.values() if v[2] > v[1])
            out[c] = (n, bad)
    return out

def _short(c): return c[:-8] if c.endswith("ffffffff") else c

def merged():
    live = _live_cells(); rows = []
    for c, (n, bad) in list(live.items()):
        if c in DAILY["cells"] and n < LIVE_OVERRIDE_AC: del live[c]; continue
        la, lo = h3.cell_to_latlng(c)
        rows.append((c, la, lo, round(100.0 * bad / n, 1), n, "l", bad))
    with lock:
        for c, (g, b) in DAILY["cells"].items():
            if c in live: continue
            la, lo = DAILY["centers"][c]
            rows.append((c, la, lo, round(100.0 * b / (g + b), 1), g + b, "d", b))
    return rows

def _nearest(lat, lon):
    try:
        import lowgeo; lowgeo._load()
        best, bd = None, 1e9
        for nm, la, lo, cc, pop, _ in lowgeo._G["places"]:
            if pop < 100000: continue
            d = (la - lat) ** 2 + ((lo - lon) * math.cos(math.radians(lat))) ** 2
            if d < bd: best, bd = f"{nm}, {cc}", d
        return best if best and math.sqrt(bd) * 111 < 250 else None
    except Exception:
        return None

def payload(bbox=None, zoom=3):
    if not available():
        return {"available": False, "reason": "needs the h3 package" if h3 is None else "disabled", "cells": []}
    rows = merged()
    w = s = e = n = None
    if bbox:
        w, s, e, n = bbox
    sel = [r for r in rows if (not bbox or (s <= r[1] <= n and (w <= r[2] <= e if w <= e else (r[2] >= w or r[2] <= e))))]
    if zoom < 4: sel = [r for r in sel if r[3] >= 2.0]     # world view: only yellow/red, keeps the payload small
    if len(sel) > 9000: sel = sorted(sel, key=lambda r: (-(r[3] >= 2.0), -r[4]))[:9000]
    live_rows = [r for r in rows if r[5] == "l"]
    hot, seen = [], set()
    for r in sorted((r for r in rows if r[3] >= 10 and r[4] >= 10), key=lambda r: -(r[3] * math.log(r[4]))):
        nm = _nearest(r[1], r[2]) or f"{r[1]:.1f},{r[2]:.1f}"
        if nm in seen: continue
        seen.add(nm); hot.append((r, nm))
        if len(hot) >= 10: break
    with lock:
        regions = [{"id": r[0], "name": r[1], "last": _iso(REG[r[0]]["last"]) if REG[r[0]]["last"] else None, "ok": REG[r[0]]["ok"],
                    "aircraft_sampled": REG[r[0]].get("n"), "error": REG[r[0]]["error"]} for r in REGIONS]
        meta = {"window_hours": WINDOW_H, "min_aircraft_live": MIN_AC, "min_aircraft_daily": DAILY_MIN_AC, "res": RES,
                "live_cells": len(live_rows), "daily_cells": sum(1 for r in rows if r[5] == "d"), "total_cells": len(rows),
                "live_red": sum(1 for r in live_rows if r[3] > 10), "live_yellow": sum(1 for r in live_rows if 2 <= r[3] <= 10),
                "daily_date": DAILY["date"], "daily_error": DAILY["error"], "regions": regions,
                "live_status": ("rate-limited by adsb.lol for this server's IP; showing GPSJAM daily data" if _now() < REQ["pause_until"] else "ok" if any(REG[r[0]]["ok"] for r in REGIONS) else "warming up"),
                "requests_today": REQ["count"], "request_cap": DAILY_CAP, "adsb_remaining": REQ["remaining"],
                "generated": _iso(), "sent": len(sel),
                "hotspots": [{"lat": r[1], "lon": r[2], "pct": r[3], "n": r[4], "src": "live" if r[5] == "l" else "gpsjam daily", "near": nm} for r, nm in hot]}
    return {"available": True, "experimental": True,
            "cells": [[_short(r[0]), round(r[3]), r[4], r[5], r[6]] for r in sel], "meta": meta,
            "disclaimer": "Inference from aircraft position-accuracy reports, not proof of jamming: it can also reflect receiver, antenna or aircraft-equipment issues."}

# ---------------------------------------------------------------- scheduler + persistence
def save():
    with lock: blob = {"obs": OBS, "reg": REG, "req": REQ}
    try:
        tmp = CACHE + ".tmp"; json.dump(blob, open(tmp, "w")); os.replace(tmp, CACHE)
    except OSError: pass

def load():
    try: d = json.load(open(CACHE))
    except Exception: return
    with lock:
        OBS.update(d.get("obs") or {})
        for k, v in (d.get("reg") or {}).items():
            if k in REG: REG[k].update(v)
        r = d.get("req") or {}
        if r.get("day") == time.strftime("%Y-%m-%d", time.gmtime()): REQ.update(count=r.get("count", 0), remaining=r.get("remaining"))
        REQ.update(fails=r.get("fails", 0), pause_until=r.get("pause_until", 0.0))

def _loop(log_err):
    time.sleep(15)
    while True:
        try:
            refresh_daily(); _prune()
            due = [r for r in REGIONS if _now() - REG[r[0]]["last"] >= INTERVAL]
            if due:
                r = min(due, key=lambda r: REG[r[0]]["last"])
                try: poll(r)
                except Exception as e:
                    REG[r[0]].update(ok=False, last=_now(), error=str(e)[:100])
                    log_err(f"gpsjam_live {r[0]}: {str(e)[:100]}")
                save()
        except Exception as e:
            log_err(f"gpsjam_live loop: {str(e)[:100]}")
        time.sleep(float(os.environ.get("GPSJAM_TICK", "40")))   # one region per tick: requests are spread out, never bursts

def start(log_err=print):
    if _started["v"] or not available(): return
    _started["v"] = True; load()
    threading.Thread(target=_loop, args=(log_err,), daemon=True).start()
