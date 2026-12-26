"""Optional keyed data sources for the conflict-risk engine. Every job here is OFF until its environment variable(s)
appear (e.g. on Render); nothing breaks or changes when they are absent. All keys are free tiers.

| env var(s)                                   | turns on                                                         |
| FIRMS_MAP_KEY                                | NASA FIRMS area API (VIIRS NOAA-21/NOAA-20, MODIS NRT) for the "fires" signal |
| FRED_API_KEY                                 | FRED Brent + FX (fills gaps when Yahoo Finance fails)            |
| ACLED_EMAIL + ACLED_PASSWORD (or ACLED_KEY)  | ACLED events -> "acled_events" signal                            |
| UCDP_TOKEN                                   | UCDP GED candidate events -> "ucdp_deaths" signal                |
| CLOUDFLARE_RADAR_TOKEN                       | Cloudflare Radar outage annotations -> "cf_outages" signal       |
| FAA_NOTAM_CLIENT_ID + FAA_NOTAM_CLIENT_SECRET| FAA NOTAM API -> "notam_restrictions" signal                      |

Jobs take the risk module `R` (for _get, _status, z-score helpers, COUNTRIES) so there is no duplicated logic.
"""
import csv, io, json, math, os, re, time, urllib.error, urllib.parse, urllib.request
from datetime import datetime, timezone, timedelta

def _env(*names):
    for n in names:
        v = os.environ.get(n, "").strip()
        if v: return v
    return ""

def _acled_pw(): return _env("ACLED_PASSWORD", "ACLED_KEY")

# env requirements for each source: (name, label, [env alternatives groups])
SOURCES = {
    "firms_keyed": ("NASA FIRMS area API", ["FIRMS_MAP_KEY"], lambda: bool(_env("FIRMS_MAP_KEY"))),
    "fred": ("FRED (Brent + FX)", ["FRED_API_KEY"], lambda: bool(_env("FRED_API_KEY"))),
    "acled": ("ACLED", ["ACLED_EMAIL", "ACLED_PASSWORD (or ACLED_KEY)"], lambda: bool(_env("ACLED_EMAIL") and _acled_pw())),
    "ucdp": ("UCDP GED candidate events", ["UCDP_TOKEN"], lambda: bool(_env("UCDP_TOKEN"))),
    "cloudflare": ("Cloudflare Radar outages", ["CLOUDFLARE_RADAR_TOKEN"], lambda: bool(_env("CLOUDFLARE_RADAR_TOKEN"))),
    "notam": ("FAA NOTAM API", ["FAA_NOTAM_CLIENT_ID", "FAA_NOTAM_CLIENT_SECRET"], lambda: bool(_env("FAA_NOTAM_CLIENT_ID") and _env("FAA_NOTAM_CLIENT_SECRET"))),
}

def enabled(key): return SOURCES[key][2]()

# ---------------------------------------------------------------- NASA FIRMS (keyed area API)
FIRMS_SOURCES = ["VIIRS_NOAA21_NRT", "VIIRS_NOAA20_NRT", "MODIS_NRT"]   # VIIRS_SNPP_NRT ended 2026-11-02
def firms_keyed(R):
    key = _env("FIRMS_MAP_KEY")
    focus = list(R.FOCUS)
    src_used = None
    counts, days = {}, set()
    for src in FIRMS_SOURCES:
        counts, days, bad = {}, set(), 0
        try:
            for iso3 in focus:
                w, s, e, n = R.COUNTRIES[iso3]["bbox"]
                url = f"https://firms.modaps.eosdis.nasa.gov/api/area/csv/{key}/{src}/{w:.3f},{s:.3f},{e:.3f},{n:.3f}/5"
                raw = R._get(url, timeout=60, tries=2).decode("utf-8", "replace")
                if raw.lstrip().lower().startswith(("invalid", "error", "<")) or "latitude" not in raw[:300]:
                    if "latitude" not in raw[:300]:
                        bad += 1
                        if bad > 3: raise RuntimeError(raw[:80].strip() or "empty response")
                        continue
                for r in csv.DictReader(io.StringIO(raw)):
                    try:
                        lat, lon = float(r["latitude"]), float(r["longitude"])
                    except (ValueError, KeyError): continue
                    conf = str(r.get("confidence", "")).lower()
                    if conf in ("l", "low") or (conf.isdigit() and int(conf) < 50): continue
                    if R.country_at(lat, lon) != iso3: continue
                    day = r["acq_date"]; days.add(day)
                    counts.setdefault(iso3, {}).setdefault(day, 0); counts[iso3][day] += 1
                time.sleep(0.3)
            src_used = src
            break
        except Exception as ex:
            R._status("firms", False, err=f"{src}: {ex}")
            continue
    if not src_used: raise RuntimeError("no FIRMS source returned data")
    ds = sorted(days)
    if len(ds) < 3: raise RuntimeError("too few days from FIRMS area API")
    last, base = ds[-2], ds[:-2]
    res = {}
    for iso3 in focus:
        c = counts.get(iso3, {}); b = [c.get(d, 0) for d in base]
        res[iso3] = {"z": R._z_own(c.get(last, 0), b, max(3.0, math.sqrt(R._mean(b) or 1))), "day": c.get(last, 0)}
    with R.lock: R.RS["raw"]["firms"] = res
    R._status("firms", True, n=sum(sum(v.values()) for v in counts.values()), note=f"keyed area API, {src_used}, focus countries")

# ---------------------------------------------------------------- FRED
FRED_FX = {"CNY": "DEXCHUS", "INR": "DEXINUS", "KRW": "DEXKOUS", "TWD": "DEXTAUS", "JPY": "DEXJPUS", "MXN": "DEXMXUS",
           "BRL": "DEXBZUS", "ZAR": "DEXSFUS"}
def _fred(R, sid, key):
    start = (datetime.now(timezone.utc) - timedelta(days=200)).strftime("%Y-%m-%d")
    url = "https://api.stlouisfed.org/fred/series/observations?" + urllib.parse.urlencode(
        {"series_id": sid, "api_key": key, "file_type": "json", "observation_start": start})
    obs = json.loads(R._get(url, timeout=30)).get("observations", [])
    out = {}
    for o in obs:
        try: out[o["date"]] = float(o["value"])
        except (ValueError, KeyError): pass  # FRED uses "." for missing days
    return out

def fred(R):
    key = _env("FRED_API_KEY"); res = {"fx": {}}
    ser = _fred(R, "DCOILBRENTEU", key)
    r = R._ret5(ser) if len(ser) > 30 else {}
    z = R._zlast(r) if r else None
    if z is not None: res["brent"] = {"z": R._clip(z), "r5": round(r[sorted(r)[-1]] * 100, 2)}
    for iso3, cur in R.STATIC["currency"].items():
        sid = FRED_FX.get(cur)
        if not sid: continue
        try:
            s = _fred(R, sid, key)
            if len(s) > 30:
                rr = R._ret5(s); zz = R._zlast(rr)
                if zz is not None: res["fx"][iso3] = {"z": R._clip(zz), "r5": round(rr[sorted(rr)[-1]] * 100, 2), "sym": sid}
        except Exception: pass
        time.sleep(0.3)
    with R.lock: R.RS["raw"]["fred"] = res
    R._status("fred", True, n=len(res["fx"]) + ("brent" in res), note="Brent + FX; used when Yahoo has no value")

# ---------------------------------------------------------------- ACLED
_acled_tok = {"t": None, "exp": 0}
def _acled_token(R):
    if _acled_tok["t"] and time.time() < _acled_tok["exp"] - 300: return _acled_tok["t"]
    body = urllib.parse.urlencode({"username": _env("ACLED_EMAIL"), "password": _acled_pw(), "grant_type": "password",
                                   "client_id": "acled", "scope": "authenticated"}).encode()
    req = urllib.request.Request("https://acleddata.com/oauth/token", data=body, headers={"Content-Type": "application/x-www-form-urlencoded", "User-Agent": R.UA})
    try:
        d = json.loads(urllib.request.urlopen(req, timeout=30).read())
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"ACLED login HTTP {e.code} (check credentials; Open-tier / personal-email accounts have no API access)") from None
    _acled_tok.update(t=d["access_token"], exp=time.time() + int(d.get("expires_in", 86400)))
    return _acled_tok["t"]

ACLED_ALIAS = {"PSE": "Palestine", "RUS": "Russia", "COD": "Democratic Republic of Congo", "KOR": "South Korea", "PRK": "North Korea",
               "SYR": "Syria", "IRN": "Iran", "VEN": "Venezuela", "TWN": "Taiwan", "MMR": "Myanmar", "SSD": "South Sudan",
               "CAF": "Central African Republic", "MDA": "Moldova", "VNM": "Vietnam", "TUR": "Turkey"}
def acled(R):
    tok = _acled_token(R)
    end = datetime.now(timezone.utc).date(); start = end - timedelta(days=70)
    daily = {}; latest = None
    for iso3 in R.FOCUS:
        name = ACLED_ALIAS.get(iso3, R.COUNTRIES[iso3]["name"])
        page = 1
        while page <= 6:
            url = "https://acleddata.com/api/acled/read?" + urllib.parse.urlencode(
                {"_format": "json", "country": name, "event_date": f"{start}|{end}", "event_date_where": "BETWEEN",
                 "fields": "event_date|event_type|fatalities", "limit": 5000, "page": page})
            data = json.loads(R._get(url, timeout=60, headers={"Authorization": f"Bearer {tok}"})).get("data", [])
            for e in data:
                if e.get("event_type") not in ("Battles", "Explosions/Remote violence", "Violence against civilians"): continue
                d = e.get("event_date"); w = 1 + math.log10(1 + float(e.get("fatalities") or 0))
                daily.setdefault(iso3, {}); daily[iso3][d] = daily[iso3].get(d, 0) + w
                if latest is None or d > latest: latest = d
            if len(data) < 5000: break
            page += 1
        time.sleep(0.5)
    if not latest: raise RuntimeError("ACLED returned no events (tier may restrict recent data)")
    lag = (end - datetime.strptime(latest, "%Y-%m-%d").date()).days
    if lag > 45: raise RuntimeError(f"ACLED data for this account ends {latest} ({lag} days old); not used as a current signal")
    ref = datetime.strptime(latest, "%Y-%m-%d").date()
    res = {}
    for iso3 in R.FOCUS:
        d = daily.get(iso3, {})
        wk = [sum(d.get((ref - timedelta(days=i * 7 + j)).strftime("%Y-%m-%d"), 0) for j in range(7)) for i in range(0, 9)]
        res[iso3] = {"z": R._z_own(wk[0], wk[1:], max(2.0, math.sqrt(R._mean(wk[1:]) or 1))), "week": round(wk[0], 1)}
    with R.lock: R.RS["raw"]["acled"] = res
    R._status("acled", True, n=sum(len(v) for v in daily.values()), note=f"latest event {latest}")

# ---------------------------------------------------------------- UCDP GED candidate
# Token: HTTP header "x-ucdp-access-token" on every request (UCDP, Dec 2026). Quota: 5,000 requests/day incl. errors and pages,
# reset at midnight UTC. We self-cap far below that and pace requests.
UCDP_DAILY_CAP = int(os.environ.get("UCDP_MAX_REQ_DAY", "300"))
UCDP_GAP = float(os.environ.get("UCDP_GAP_SEC", "1.0"))
_ucdp_req = {"day": "", "n": 0, "last": 0.0}

class UcdpError(RuntimeError): pass

def _ucdp_get(R, url, tok):
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if _ucdp_req["day"] != day: _ucdp_req.update(day=day, n=0)
    if _ucdp_req["n"] >= UCDP_DAILY_CAP: raise UcdpError(f"UCDP self-imposed daily cap reached ({UCDP_DAILY_CAP})")
    wait = UCDP_GAP - (time.time() - _ucdp_req["last"])
    if wait > 0: time.sleep(wait)
    _ucdp_req["n"] += 1; _ucdp_req["last"] = time.time()
    try:
        return json.loads(R._get(url, timeout=60, headers={"x-ucdp-access-token": tok}, tries=2))
    except urllib.error.HTTPError as e:
        if e.code == 429:
            # back off until the next UTC midnight rather than burning the quota with retries
            raise UcdpError("UCDP rate limited (HTTP 429)") from None
        raise

def _ucdp_versions(now):
    out = []
    if _env("UCDP_VERSION"): out.append(_env("UCDP_VERSION"))
    yy = now.year % 100
    for back in range(0, 6):  # candidate releases are YY.0.M; the newest one may not exist yet
        m = now.month - back; y = yy
        while m <= 0: m += 12; y -= 1
        out.append(f"{y}.0.{m}")
    seen = set(); return [v for v in out if not (v in seen or seen.add(v))]

def ucdp(R):
    tok = _env("UCDP_TOKEN")
    if not tok: raise UcdpError("UCDP_TOKEN not set")
    now = datetime.now(timezone.utc)
    end = now.date(); start = end - timedelta(days=90)
    data_all, used, tried = None, None, []
    for v in _ucdp_versions(now):
        try:
            ev, page = [], 0
            while page < 40:
                url = f"https://ucdpapi.pcr.uu.se/api/gedevents/{v}?" + urllib.parse.urlencode(
                    {"pagesize": 1000, "page": page, "StartDate": str(start), "EndDate": str(end)})
                d = _ucdp_get(R, url, tok)
                ev += d.get("Result", [])
                if not d.get("NextPageUrl"): break
                page += 1
        except UcdpError:
            raise
        except urllib.error.HTTPError as e:
            if e.code in (401, 403): raise UcdpError(f"UCDP token rejected (HTTP {e.code})") from None
            tried.append(f"{v}:{e.code}"); continue
        except Exception as e:
            tried.append(f"{v}:{type(e).__name__}"); continue
        # A version can exist but hold nothing in the window (e.g. the annual GED release ends the previous year): keep looking.
        if ev and max(str(e.get("date_start", ""))[:10] for e in ev) >= str(start):
            data_all, used = ev, v; break
        tried.append(f"{v}:empty")
    if data_all is None: raise UcdpError("no UCDP candidate version with recent events answered (" + ", ".join(tried) + ")")
    name_to_iso = {}
    for k in R.FOCUS:
        name_to_iso[R.COUNTRIES[k]["name"].lower()] = k
    name_to_iso.update({"russia (soviet union)": "RUS", "iran": "IRN", "syria": "SYR", "myanmar (burma)": "MMR", "dr congo (zaire)": "COD",
                        "yemen (north yemen)": "YEM", "turkey": "TUR", "south korea": "KOR", "north korea": "PRK", "vietnam": "VNM",
                        "israel": "ISR", "palestine": "PSE", "georgia": "GEO", "moldova": "MDA", "serbia (yugoslavia)": "SRB",
                        "belarus": "BLR", "kyrgyzstan": "KGZ"})
    daily, latest = {}, None
    for e in data_all:
        iso3 = name_to_iso.get(str(e.get("country", "")).lower())
        if not iso3: continue
        d = str(e.get("date_start", ""))[:10]
        daily.setdefault(iso3, {}); daily[iso3][d] = daily[iso3].get(d, 0) + math.log10(1 + float(e.get("best") or 0)) + 0.3
        if latest is None or d > latest: latest = d
    if not latest: raise UcdpError("UCDP candidate returned no focus-country events")
    ref = datetime.strptime(latest, "%Y-%m-%d").date()
    res = {}
    for iso3 in R.FOCUS:
        d = daily.get(iso3, {})
        wk = [sum(d.get((ref - timedelta(days=i * 14 + j)).strftime("%Y-%m-%d"), 0) for j in range(14)) for i in range(0, 6)]
        res[iso3] = {"z": R._z_own(wk[0], wk[1:], max(1.5, math.sqrt(R._mean(wk[1:]) or 1))), "fortnight": round(wk[0], 1)}
    with R.lock: R.RS["raw"]["ucdp"] = res
    R._status("ucdp", True, n=len(data_all), note=f"GED candidate {used}, latest event {latest}, {_ucdp_req['n']} requests today")

# ---------------------------------------------------------------- Cloudflare Radar
def cloudflare(R):
    tok = _env("CLOUDFLARE_RADAR_TOKEN")
    url = "https://api.cloudflare.com/client/v4/radar/annotations/outages?" + urllib.parse.urlencode({"dateRange": "30d", "limit": 500, "format": "json"})
    d = json.loads(R._get(url, timeout=40, headers={"Authorization": f"Bearer {tok}"}))
    if not d.get("success", True): raise RuntimeError(str(d.get("errors"))[:120])
    anns = (d.get("result") or {}).get("annotations", [])
    now = datetime.now(timezone.utc); daily = {}
    for a in anns:
        try: st = datetime.fromisoformat(str(a.get("startDate")).replace("Z", "+00:00"))
        except ValueError: continue
        day = int((now - st).total_seconds() // 86400)
        if not (0 <= day < 30): continue
        for loc in a.get("locations") or []:
            iso3 = R.ISO2_TO_ISO3.get(str(loc).upper())
            if iso3: daily.setdefault(iso3, [0.0] * 30)[day] += 1
    res = {}
    for iso3 in R.COUNTRIES:
        dd = daily.get(iso3, [0.0] * 30)
        base = [sum(dd[i:i + 3]) for i in range(3, 28, 3)]
        res[iso3] = {"z": R._z_own(sum(dd[0:3]), base, 1.0), "recent": sum(dd[0:3]), "n30": sum(dd)}
    with R.lock: R.RS["raw"]["cloudflare"] = res
    R._status("cloudflare", True, n=len(anns), note="Radar outage annotations, 30 days")

# ---------------------------------------------------------------- FAA NOTAM
NOTAM_ICAO = {"UKR": ["UKBB", "UKLL", "UKDD"], "RUS": ["UUEE", "ULLI"], "ISR": ["LLBG"], "IRN": ["OIIE", "OIFM"], "IRQ": ["ORBI"],
              "SYR": ["OSDI"], "LBN": ["OLBA"], "JOR": ["OJAI"], "YEM": ["OYSN"], "SAU": ["OERK"], "TUR": ["LTFM"],
              "TWN": ["RCTP"], "KOR": ["RKSI"], "PRK": ["ZKPY"], "CHN": ["ZBAA", "ZSPD"], "JPN": ["RJTT"], "PHL": ["RPLL"],
              "IND": ["VIDP"], "PAK": ["OPKC"], "AFG": ["OAKB"], "POL": ["EPWA"], "LTU": ["EYVI"], "EGY": ["HECA"],
              "LBY": ["HLLT"], "SDN": ["HSSS"], "VEN": ["SVMI"], "CUB": ["MUHA"], "ETH": ["HAAB"]}
NOTAM_RE = re.compile(r"(AIRSPACE.{0,25}(CLOSED|RESTRICT|PROHIBIT)|PROHIBITED AREA|DANGER AREA|RESTRICTED AREA|MISSILE|ROCKET|LASER|MILITARY|"
                      r"GPS.{0,20}(UNRELIABLE|JAMM|INTERFER)|UAS|DRONE|LAUNCH|HAZARDOUS)", re.I)
def notam(R):
    hdr = {"client_id": _env("FAA_NOTAM_CLIENT_ID"), "client_secret": _env("FAA_NOTAM_CLIENT_SECRET")}
    vals, total, ok = {}, 0, 0
    for iso3, codes in NOTAM_ICAO.items():
        n = 0; got = False
        for code in codes:
            try:
                d = json.loads(R._get("https://external-api.faa.gov/notamapi/v1/notams?" + urllib.parse.urlencode(
                    {"icaoLocation": code, "pageSize": 200, "pageNum": 1}), timeout=40, headers=hdr, tries=2))
                got = True
                for it in d.get("items", []):
                    txt = (((it.get("properties") or {}).get("coreNOTAMData") or {}).get("notam") or {}).get("text", "")
                    if NOTAM_RE.search(txt or ""): n += 1
                    total += 1
            except urllib.error.HTTPError as e:
                if e.code in (401, 403): raise RuntimeError(f"FAA NOTAM credentials rejected (HTTP {e.code}); the app needs FAA approval") from None
            except Exception:
                pass
            time.sleep(1.0)
        if got: vals[iso3] = math.log10(1 + n); ok += 1
    if ok < 5: raise RuntimeError("FAA NOTAM API returned too little data")
    res = {k: {"z": z} for k, z in R._z_cross(vals).items()}
    with R.lock: R.RS["raw"]["notam"] = res
    R._status("notam", True, n=total, note=f"{ok} countries; cross-country z of restriction-type NOTAMs")

JOBS = {"fred": fred, "acled": acled, "ucdp": ucdp, "cloudflare": cloudflare, "notam": notam}   # firms_keyed replaces "firms"
MINUTES = {"fred": 360, "acled": 720, "ucdp": 720, "cloudflare": 120, "notam": 240}

def active_jobs():
    """(name, fn) pairs for every keyed source whose env vars are present."""
    return [(k, fn) for k, fn in JOBS.items() if enabled(k)]

def signals(R, sig):
    """Add keyed signals into the per-country signal dict. Absent data is simply skipped."""
    raw = R.RS["raw"]
    for k, v in raw.get("acled", {}).items(): sig[k]["acled_events"] = v["z"]
    for k, v in raw.get("ucdp", {}).items(): sig[k]["ucdp_deaths"] = v["z"]
    # Radar annotations are sparse and curated; countries with none in 30 days are left out so a flat 0 does not dilute their score
    for k, v in raw.get("cloudflare", {}).items():
        if v.get("n30"): sig[k]["cf_outages"] = v["z"]
    for k, v in raw.get("notam", {}).items(): sig[k]["notam_restrictions"] = v["z"]

def skipped():
    out = []
    for key, (label, envs, ok) in SOURCES.items():
        if not ok(): out.append({"source": label + (" (keyed)" if key == "firms_keyed" else ""), "why": "off until " + " + ".join(envs) + " is set"})
    return out
