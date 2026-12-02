#!/usr/bin/env python3
"""OSINT Tracker - public-news dashboard of reported US military deployments
and their likely effect on oil and defense stocks.

Standard library only: run with `python3 server.py` and open http://127.0.0.1:8787

Scope: public news reporting only, aggregated to region or public-airfield
level, including published prototype, experimental and unidentified aircraft
sightings. This app does NOT ingest ADS-B / AIS transponder feeds or produce
coordinates of individual units, and it does not provide visit or photography
guidance for restricted sites. Educational tool, not investment advice.
"""
import hashlib, html, json, os, re, threading, time, urllib.parse, urllib.request
import urllib.error
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, "data")
STATIC = os.path.join(ROOT, "static")
CACHE_FILE = os.path.join(DATA, "cache.json")

HOST = os.environ.get("HOST", "0.0.0.0")
PORT = int(os.environ.get("PORT", "8787"))
NEWS_EVERY = int(os.environ.get("NEWS_REFRESH_MIN", "15")) * 60
MARKET_EVERY = int(os.environ.get("MARKET_REFRESH_MIN", "5")) * 60
MAX_AGE_DAYS = int(os.environ.get("MAX_AGE_DAYS", "10"))
# Prefer free Gemini tagging when GEMINI_API_KEY is set; otherwise OpenAI-compatible keys.
_gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
_openai_key = os.environ.get("OPENAI_API_KEY", "").strip()
if _gemini_key:
    LLM_PROVIDER = "gemini"
    LLM_KEY = _gemini_key
    LLM_BASE = os.environ.get("GEMINI_BASE_URL",
        "https://generativelanguage.googleapis.com/v1beta/openai").rstrip("/")
    LLM_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
elif _openai_key:
    LLM_PROVIDER = "openai"
    LLM_KEY = _openai_key
    LLM_BASE = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    LLM_MODEL = os.environ.get("OPENAI_MODEL", "gpt-4o-mini")
else:
    LLM_PROVIDER = None
    LLM_KEY = ""
    LLM_BASE = ""
    LLM_MODEL = None
LLM_MAX_PER_CYCLE = int(os.environ.get("LLM_MAX_PER_CYCLE", "25"))
LLM_BATCH_SIZE = max(1, int(os.environ.get("LLM_BATCH_SIZE", "6")))
LLM_THROTTLE_SEC = float(os.environ.get("LLM_THROTTLE_SEC", "5"))
OFFLINE = os.environ.get("OFFLINE", "") == "1"
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) osint-tracker/1.0"

def gnews(q):
    return "https://news.google.com/rss/search?" + urllib.parse.urlencode(
        {"q": q + " when:3d", "hl": "en-US", "gl": "US", "ceid": "US:en"})

FEEDS = [
    ("USNI News", "https://news.usni.org/feed"),
    ("US Dept. of War", "https://www.war.gov/DesktopModules/ArticleCS/RSS.ashx?ContentType=1&Site=945&max=20"),
    ("Defense News", "https://www.defensenews.com/arc/outboundfeeds/rss/?outputType=xml"),
    ("Breaking Defense", "https://breakingdefense.com/feed/"),
    ("Google News", gnews('"US Navy" deployed OR "carrier strike group"')),
    ("Google News", gnews('Pentagon troops deploy OR deployment')),
    ("Google News", gnews('"Strait of Hormuz" OR "Red Sea" US Navy')),
    ("Google News", gnews('"Taiwan Strait" OR "South China Sea" US Navy')),
    ("Google News", gnews('Pentagon contract award OR "arms sale" Lockheed OR RTX OR Northrop')),
    ("Google News", gnews('oil prices Brent military')),
    ("The Aviationist", "https://theaviationist.com/feed/"),
    ("The War Zone", "https://www.twz.com/feed"),
    ("Air & Space Forces", "https://www.airandspaceforces.com/feed/"),
    ("Aviation Week", "https://aviationweek.com/rss.xml"),
    ("Google News", gnews('B-21 Raider')),
    ("Google News", gnews('F-47 OR NGAD aircraft')),
    ("Google News", gnews('YFQ-42 OR YFQ-44 OR "collaborative combat aircraft" CCA')),
    ("Google News", gnews('X-plane OR "experimental aircraft" "flight test"')),
    ("Google News", gnews('hypersonic "test flight" OR HACM OR "hypersonic cruise missile"')),
    ("Google News", gnews('"mystery aircraft spotted" OR "unidentified aircraft" spotted')),
    ("Google News", gnews('UAP OR AARO "unidentified anomalous" report')),
]
GDELT_QUERY = ('("US Navy" OR Pentagon OR "carrier strike group" OR "US troops") '
               '(deploy OR deployed OR deployment OR blockade) sourcelang:english')
AIRCRAFT_GDELT_QUERY = (
    '("B-21" OR Raider OR "F-47" OR NGAD OR "YFQ-42" OR "YFQ-44" OR "collaborative combat aircraft" '
    'OR "mystery aircraft" OR UAP OR AARO OR hypersonic) sourcelang:english')

MARKETS = [
    ("CL=F", "WTI crude (front month)", "oil"),
    ("BZ=F", "Brent crude (front month)", "oil"),
    ("LMT", "Lockheed Martin", "defense"),
    ("RTX", "RTX", "defense"),
    ("NOC", "Northrop Grumman", "defense"),
    ("GD", "General Dynamics", "defense"),
    ("LHX", "L3Harris", "defense"),
    ("ITA", "iShares US Aerospace & Defense ETF", "defense"),
    ("BA", "Boeing", "aerospace"),
    ("KTOS", "Kratos Defense & Security", "aerospace"),
    ("AVAV", "AeroVironment", "aerospace"),
]

MILITARY_TERMS = re.compile(r"\b(navy|naval|marine corps|marines|army|air force|pentagon|department of war|"
    r"carrier|strike group|destroyer|warship|amphibious|troops|deploy\w*|military|missile|interceptor|"
    r"blockade|centcom|eucom|indopacom|southcom|africom|fleet|f-35|patriot|arms sale|defense contract|"
    r"hegseth|nato|b-21|raider|f-47|ngad|yfq-?4[24]|collaborative combat|\bcca\b|x-plane|hypersonic|"
    r"\buap\b|aaro|mystery aircraft|unidentified)\b", re.I)
AIRCRAFT_TERMS = re.compile(
    r"\b(b-21|raider|f-47|ngad|yfq-?4[24]|fq-?4[24]|collaborative combat|\bcca\b|x-plane|x-\d+|"
    r"hypersonic|hacm|mystery aircraft|unidentified (aircraft|aerial|anomalous)|\buap\b|aaro|"
    r"prototype (aircraft|bomber|fighter)|experimental aircraft|flight test|edwards|plant 42|"
    r"palmdale|creech|china lake|groom lake|tonopah|nellis range|woomera)\b", re.I)

ASSET_RULES = [
    ("Carrier strike group", r"carrier strike group|aircraft carrier|\bcvn-?\d+|\bcsg\b"),
    ("Amphibious ready group", r"amphibious|\barg\b|\bmeu\b|marine expeditionary"),
    ("Submarine", r"submarine|\bssn-?\d+"),
    ("Surface combatants", r"destroyer|cruiser|frigate|warship|\bddg-?\d+"),
    ("Air defense / missiles", r"patriot|thaad|interceptor|missile defense|pac-3|sm-6|sm-3"),
    ("Unidentified aircraft", r"\buap\b|aaro|mystery aircraft|unidentified (aircraft|aerial|anomalous)|dorito[- ]shaped"),
    ("Prototype aircraft", r"b-21|raider|\bf-47\b|ngad|yfq-?4[24]|fq-?4[24]|collaborative combat|\bcca\b|prototype"),
    ("Experimental aircraft", r"x-plane|\bx-\d+\b|hypersonic|hacm|experimental aircraft|demonstrator"),
    ("Aircraft (squadron level)", r"f-35|f-22|f-15|f-16|b-52|b-2|bomber|fighter jets|squadron"),
    ("Ground forces", r"troops|soldiers|brigade|battalion|division|army"),
    ("Arms sale", r"arms sale|foreign military sale|\bfms\b|to buy f-|approves sale"),
    ("Contract", r"contract|award|order for|multiyear|multi-year"),
    ("Strike / operation", r"\bstrike[sd]?\b|airstrike|operation\b|raid"),
    ("Maritime security", r"tanker|mine|shipping|ukmto|escort"),
    ("Policy / blockade", r"blockade|sanction|ceasefire|talks|agreement|deal"),
]
OIL_UP = r"hormuz|tanker|mine[sd]?\b|blockade|houthi|refiner|pipeline|oil export|escalat|attack on ship|seiz|sanction|strikes? on iran|close the strait"
OIL_DOWN = r"ceasefire|truce|peace deal|agreement reached|reopen|de-?escalat|talks resume|withdraw|lifts? (the )?blockade|supply surplus"
DEF_UP = r"contract|award|arms sale|interceptor|munition|replenish|budget increase|deploy|f-35|patriot|order for|stockpile|production|multiyear|multi-year|rearm|flight test|live[- ]fire|maiden flight"
DEF_DOWN = r"budget cut|cancel|continuing resolution|shutdown|delay|cost overrun|behind schedule|withdraw|test failure|crash"

TICKER_RULES = [
    ("NOC", "Northrop Grumman", r"b-21|raider|northrop|hacm"),
    ("LMT", "Lockheed Martin", r"\bf-47\b|ngad|\bf-22\b|lockheed|skunk works|arrw"),
    ("BA", "Boeing", r"\bf-47\b|ngad|boeing|f/a-xx|f-a-xx"),
    ("RTX", "RTX", r"\brtx\b|raytheon|hacm|amraam|aim-120|patriot"),
    ("LHX", "L3Harris", r"l3harris|l3 harris|\blhx\b"),
    ("KTOS", "Kratos", r"kratos|\bktos\b|collaborative combat|\bcca\b|yfq-?4[24]|loyal wingman"),
    ("AVAV", "AeroVironment", r"aerovironment|\bavav\b|switchblade|collaborative combat|\bcca\b"),
]
PRIVATE_NOTES = [
    (r"general atomics|ga-asi|yfq-?42|fq-?42|vengeance",
     "GA-ASI is private; public comparables include KTOS and AVAV."),
    (r"anduril|yfq-?44|fq-?44|\bfury\b",
     "Anduril is private; public comparables include KTOS and AVAV."),
]

POIS = json.load(open(os.path.join(DATA, "pois.json")))
POI_IDS = {p["id"] for p in POIS}
REGION_OF = {p["id"]: p["region"] for p in POIS}

lock = threading.Lock()
state = {"events": {}, "markets": None, "status": {"news_last": None, "market_last": None,
         "errors": [], "llm": bool(LLM_KEY), "llm_provider": LLM_PROVIDER,
         "llm_model": LLM_MODEL if LLM_KEY else None}}

def now_iso():
    return datetime.now(timezone.utc).isoformat()

def log_err(msg):
    print("[warn]", msg, flush=True)
    with lock:
        state["status"]["errors"] = (state["status"]["errors"] + [f"{now_iso()} {msg}"])[-15:]

def http_get(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()

def clean(text):
    text = re.sub(r"<[^>]+>", " ", html.unescape(text or ""))
    return re.sub(r"\s+", " ", text).strip()

# ---------------- tagging ----------------
def match_pois(text):
    t = text.lower()
    hits = []
    for p in POIS:
        for kw in p["keywords"] + [p["name"].lower().split(" (")[0]]:
            if re.search(r"(?<![a-z])" + re.escape(kw.lower()) + r"(?![a-z])", t):
                hits.append(p["id"]); break
    # prefer specific places (chokepoints/bases) but keep regions too; cap at 4
    order = {"chokepoint": 0, "base": 1, "aircraft": 1, "region": 2}
    hits.sort(key=lambda i: order[next(p["type"] for p in POIS if p["id"] == i)])
    return hits[:4]

def keyword_tag(title, desc):
    text = f"{title}. {desc}".lower()
    asset = next((name for name, rx in ASSET_RULES if re.search(rx, text)), "General")
    def direction(up, down):
        u, d = len(re.findall(up, text)), len(re.findall(down, text))
        if u > d: return "up", u - d
        if d > u: return "down", d - u
        return "neutral", 0
    oil, on = direction(OIL_UP, OIL_DOWN)
    dfn, dn = direction(DEF_UP, DEF_DOWN)
    conf = lambda n: "medium" if n >= 2 else "low"
    reasons = []
    if oil != "neutral": reasons.append(f"oil {oil}: matched {'supply-risk' if oil=='up' else 'de-escalation'} keywords")
    if dfn != "neutral": reasons.append(f"defense {dfn}: matched {'demand' if dfn=='up' else 'spending-risk'} keywords")
    summary = desc if desc and len(desc) > 40 else ""
    if len(summary) > 320: summary = summary[:317].rsplit(" ", 1)[0] + "..."
    sighting = classify_sighting(text)
    tickers = keyword_tickers(text, sighting)
    if sighting and not any("aircraft" in r.lower() or "drone" in r.lower() for r in reasons):
        if sighting == "unidentified":
            reasons.append("unidentified/mystery aircraft report; no firm contract signal")
        else:
            reasons.append(f"{sighting} aircraft story; ticker tags from program keywords")
    return {"asset_type": asset, "summary": summary,
            "oil": {"dir": oil, "conf": conf(on) if oil != "neutral" else "low"},
            "defense": {"dir": dfn, "conf": conf(dn) if dfn != "neutral" else "low"},
            "reasoning": "; ".join(reasons) or "No strong market keywords (keyword fallback).",
            "tagger": "keywords",
            "category": "aircraft" if sighting else "posture",
            "sighting_class": sighting,
            "tickers": tickers}

def classify_sighting(text):
    t = text.lower()
    if re.search(r"\buap\b|aaro|mystery aircraft|unidentified (aircraft|aerial|anomalous)|dorito[- ]shaped", t):
        return "unidentified"
    if re.search(r"b-21|raider|\bf-47\b|ngad|yfq-?4[24]|fq-?4[24]|collaborative combat|\bcca\b|prototype (aircraft|bomber|fighter)", t):
        return "prototype"
    if re.search(r"x-plane|\bx-\d+\b|hypersonic|hacm|experimental aircraft|demonstrator", t):
        return "experimental"
    if AIRCRAFT_TERMS.search(t):
        return "experimental"
    return None

def keyword_tickers(text, sighting):
    t = text.lower()
    notes = [note for rx, note in PRIVATE_NOTES if re.search(rx, t)]
    note = " ".join(dict.fromkeys(notes))
    out, seen = [], set()
    for sym, name, rx in TICKER_RULES:
        if not re.search(rx, t):
            continue
        if sym in seen:
            continue
        seen.add(sym)
        # Unidentified sightings stay conservative unless a named program is also present.
        if sighting == "unidentified" and not re.search(r"b-21|f-47|ngad|yfq|hacm|contract|award", t):
            direction, c = "neutral", "low"
        elif re.search(DEF_DOWN, t) and not re.search(DEF_UP, t):
            direction, c = "down", "low"
        elif sighting or re.search(DEF_UP, t):
            direction, c = "up", "low"
        else:
            direction, c = "neutral", "low"
        rec = {"symbol": sym, "name": name, "dir": direction, "conf": c}
        if note:
            rec["note"] = note
        out.append(rec)
    if sighting and not out and note:
        for sym, name in (("KTOS", "Kratos"), ("AVAV", "AeroVironment")):
            out.append({"symbol": sym, "name": name, "dir": "up", "conf": "low", "note": note})
    return out

LLM_PROMPT = """You tag public news about US military activity and published aircraft sightings for an educational dashboard.
Return ONLY JSON with keys:
summary (2 sentences, plain English, region-level only, never include coordinates or advice on visiting or photographing sites),
asset_type (one of: Carrier strike group, Amphibious ready group, Submarine, Surface combatants, Air defense / missiles, Prototype aircraft, Experimental aircraft, Unidentified aircraft, Aircraft (squadron level), Ground forces, Arms sale, Contract, Strike / operation, Maritime security, Policy / blockade, Market reaction, General),
poi_ids (array, choose 0-3 from: %s),
oil {dir: up|down|neutral, conf: low|medium|high},
defense {dir: up|down|neutral, conf: low|medium|high},
category (aircraft if this is a prototype, experimental, hypersonic-test, X-plane, CCA/drone demonstrator, or unidentified/mystery/UAP sighting; otherwise posture),
sighting_class (prototype, experimental, unidentified, or null),
tickers (array of {symbol, name, dir: up|down|neutral, conf: low|medium|high, note} for publicly traded names only, choosing from NOC, LMT, BA, RTX, LHX, KTOS, AVAV, GD, ITA). If the prime is private (GA-ASI, Anduril), say so in note and you may add public comparables KTOS or AVAV at low/medium confidence.
reasoning (one sentence on why oil prices / named stocks might react).
Be conservative: use neutral/low when the link to markets is weak. This is not investment advice."""

class LLMRateLimitError(Exception):
    pass

def _redact(text):
    text = text or ""
    if LLM_KEY:
        text = text.replace(LLM_KEY, "[REDACTED]")
    return text

def _parse_llm_json(text):
    text = (text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    return json.loads(text)

def _norm_impact(d):
    d = d or {}
    return {"dir": d.get("dir", "neutral") if d.get("dir") in ("up", "down", "neutral") else "neutral",
            "conf": d.get("conf", "low") if d.get("conf") in ("low", "medium", "high") else "low"}

def _norm_tickers(raw):
    allowed = {s for s, _, _ in TICKER_RULES} | {"GD", "ITA"}
    names = {s: n for s, n, _ in TICKER_RULES}
    names.update({"GD": "General Dynamics", "ITA": "iShares US Aerospace & Defense ETF"})
    out = []
    if not isinstance(raw, list):
        return out
    for rec in raw[:8]:
        if not isinstance(rec, dict):
            continue
        sym = str(rec.get("symbol", "")).upper().strip()
        if sym not in allowed:
            continue
        out.append({
            "symbol": sym,
            "name": str(rec.get("name") or names.get(sym, sym))[:60],
            "dir": rec.get("dir") if rec.get("dir") in ("up", "down", "neutral") else "neutral",
            "conf": rec.get("conf") if rec.get("conf") in ("low", "medium", "high") else "low",
            "note": str(rec.get("note", ""))[:240],
        })
    return out

def _tag_from_out(out, fallback_title=""):
    sighting = out.get("sighting_class")
    if sighting not in ("prototype", "experimental", "unidentified"):
        sighting = None
    asset = str(out.get("asset_type", "General"))
    if not sighting and asset in ("Prototype aircraft", "Experimental aircraft", "Unidentified aircraft"):
        sighting = {"Prototype aircraft": "prototype", "Experimental aircraft": "experimental",
                    "Unidentified aircraft": "unidentified"}[asset]
    category = out.get("category") if out.get("category") in ("aircraft", "posture") else (
        "aircraft" if sighting else "posture")
    return {"summary": str(out.get("summary", "") or fallback_title)[:500],
            "asset_type": asset,
            "poi_ids": [i for i in out.get("poi_ids", []) if i in POI_IDS][:3],
            "oil": _norm_impact(out.get("oil")), "defense": _norm_impact(out.get("defense")),
            "reasoning": str(out.get("reasoning", ""))[:400],
            "tagger": f"{LLM_PROVIDER}:{LLM_MODEL}",
            "category": category,
            "sighting_class": sighting,
            "tickers": _norm_tickers(out.get("tickers"))}

def llm_chat(messages, timeout=60):
    body = {"model": LLM_MODEL, "temperature": 0.2,
            "response_format": {"type": "json_object"}, "messages": messages}
    req = urllib.request.Request(LLM_BASE + "/chat/completions", data=json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {LLM_KEY}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            payload = json.loads(r.read())
    except urllib.error.HTTPError as e:
        detail = _redact(e.read().decode("utf-8", "replace")[:300])
        if e.code == 429:
            raise LLMRateLimitError(f"HTTP 429 {detail}") from None
        raise RuntimeError(f"LLM HTTP {e.code}: {detail}") from None
    content = payload["choices"][0]["message"]["content"]
    return _parse_llm_json(content)

def llm_tag(title, desc, source):
    out = llm_chat([
        {"role": "system", "content": LLM_PROMPT % ", ".join(sorted(POI_IDS))},
        {"role": "user", "content": f"Source: {source}\nHeadline: {title}\nSnippet: {desc[:1200]}"},
    ], timeout=40)
    tag = _tag_from_out(out, title)
    if not tag["summary"]:
        tag["summary"] = title
    return tag

def llm_tag_batch(stories):
    """Tag several stories in one request to stay within free-tier RPM limits."""
    blocks = []
    for i, s in enumerate(stories, 1):
        blocks.append(f"{i}. id={s['id']}\nSource: {s['source']}\nHeadline: {s['title']}\nSnippet: {(s.get('desc') or '')[:800]}")
    system = (LLM_PROMPT % ", ".join(sorted(POI_IDS))
              + '\nWhen given multiple stories, return {"items":[...]} with one object per story, each including the provided id.')
    user = 'Tag these stories. Return ONLY JSON of the form {"items":[...]} with one object per story, including its id.\n\n' + "\n\n".join(blocks)
    out = llm_chat([{"role": "system", "content": system},
                    {"role": "user", "content": user}], timeout=90)
    rows = out.get("items") if isinstance(out, dict) else out
    if not isinstance(rows, list):
        rows = [out] if isinstance(out, dict) else []
    by_id = {}
    for obj in rows:
        if not isinstance(obj, dict):
            continue
        tid = str(obj.get("id", ""))
        if not tid:
            continue
        by_id[tid] = _tag_from_out(obj, next((s["title"] for s in stories if s["id"] == tid), ""))
    return by_id

def _store_event(it, tag):
    ev = {"id": it["id"], "title": it["title"], "url": it["url"], "source": it["source"],
          "date": it["published"][:10], "published": it["published"], **tag}
    ev["regions"] = sorted({REGION_OF[p] for p in ev["poi_ids"]})
    ev.setdefault("category", "aircraft" if ev.get("sighting_class") else "posture")
    ev.setdefault("sighting_class", None)
    ev.setdefault("tickers", [])
    with lock:
        state["events"][it["id"]] = ev

# ---------------- news ingestion ----------------
def parse_rss(raw, default_source):
    items = []
    root = ET.fromstring(raw)
    for it in root.iter("item"):
        g = lambda tag: (it.findtext(tag) or "").strip()
        title, link = clean(g("title")), g("link")
        src_el = it.find("source")
        source = clean(src_el.text) if src_el is not None and src_el.text else default_source
        if default_source == "Google News" and " - " in title:
            title, _, source = title.rpartition(" - ")
        try:
            dt = parsedate_to_datetime(g("pubDate")).astimezone(timezone.utc)
        except Exception:
            dt = datetime.now(timezone.utc)
        desc = clean(g("description"))
        if default_source == "Google News": desc = ""  # Google's description just repeats the headline
        items.append({"title": title, "url": link, "source": source, "published": dt.isoformat(), "desc": desc})
    return items

def fetch_gdelt(query=None):
    url = "https://api.gdeltproject.org/api/v2/doc/doc?" + urllib.parse.urlencode(
        {"query": query or GDELT_QUERY, "mode": "artlist", "format": "json", "maxrecords": "60", "timespan": "2d", "sort": "datedesc"})
    raw = http_get(url, timeout=25)
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        raise RuntimeError("GDELT rate-limited or returned non-JSON: " + raw[:80].decode(errors="ignore"))
    out = []
    for a in data.get("articles", []):
        try:
            dt = datetime.strptime(a["seendate"], "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        except Exception:
            dt = datetime.now(timezone.utc)
        out.append({"title": clean(a.get("title")), "url": a.get("url"), "source": a.get("domain", "GDELT"),
                    "published": dt.isoformat(), "desc": ""})
    return out

def norm_key(title):
    return hashlib.sha1(re.sub(r"[^a-z0-9]+", " ", title.lower()).strip()[:90].encode()).hexdigest()[:16]

def refresh_news():
    raw_items = []
    for name, url in FEEDS:
        try:
            raw_items += parse_rss(http_get(url), name)
        except Exception as e:
            log_err(f"feed {name} failed: {e}")
        time.sleep(0.5)
    try:
        raw_items += fetch_gdelt(GDELT_QUERY)
    except Exception as e:
        log_err(f"GDELT: {e}")
    try:
        raw_items += fetch_gdelt(AIRCRAFT_GDELT_QUERY)
    except Exception as e:
        log_err(f"GDELT aircraft: {e}")
    cutoff = datetime.now(timezone.utc) - timedelta(days=MAX_AGE_DAYS)
    pending, seen = [], set()
    for it in raw_items:
        if not it["title"] or not it["url"]: continue
        if datetime.fromisoformat(it["published"]) < cutoff: continue
        text = f"{it['title']}. {it['desc']}"
        if not MILITARY_TERMS.search(text) and not AIRCRAFT_TERMS.search(text) and not re.search(OIL_UP, text, re.I): continue
        pois = match_pois(text)
        if not pois: continue  # keep only items we can place at region level
        key = norm_key(it["title"])
        if key in seen: continue
        seen.add(key)
        with lock:
            if key in state["events"]: continue  # already tagged; do not re-send to the model
        pending.append({"id": key, "title": it["title"], "url": it["url"], "source": it["source"],
                        "published": it["published"], "desc": it["desc"], "pois": pois})

    added = 0
    llm_left = LLM_MAX_PER_CYCLE if LLM_KEY else 0
    use_llm = bool(LLM_KEY)
    i = 0
    while i < len(pending):
        if use_llm and llm_left > 0:
            batch = pending[i:i + min(LLM_BATCH_SIZE, llm_left)]
            try:
                tagged = llm_tag_batch(batch)
                for s in batch:
                    tag = tagged.get(s["id"])
                    if tag is None:
                        tag = keyword_tag(s["title"], s["desc"]); tag["poi_ids"] = s["pois"]
                    elif not tag["poi_ids"]:
                        tag["poi_ids"] = s["pois"]
                    _store_event(s, tag)
                    added += 1
                llm_left -= len(batch)
                i += len(batch)
                if use_llm and llm_left > 0 and i < len(pending):
                    time.sleep(LLM_THROTTLE_SEC)
                continue
            except LLMRateLimitError as e:
                log_err(f"LLM rate-limited, remaining stories use keywords: {e}")
                use_llm = False
                for s in batch:
                    tag = keyword_tag(s["title"], s["desc"]); tag["poi_ids"] = s["pois"]
                    _store_event(s, tag)
                    added += 1
                i += len(batch)
                continue
            except Exception as e:
                log_err(f"LLM tagging failed, using keywords: {e}")
                for s in batch:
                    tag = keyword_tag(s["title"], s["desc"]); tag["poi_ids"] = s["pois"]
                    _store_event(s, tag)
                    added += 1
                i += len(batch)
                if use_llm and llm_left > 0 and i < len(pending):
                    time.sleep(LLM_THROTTLE_SEC)
                continue
        s = pending[i]
        tag = keyword_tag(s["title"], s["desc"]); tag["poi_ids"] = s["pois"]
        _store_event(s, tag)
        added += 1
        i += 1
    with lock:
        # prune old live events
        for k in [k for k, v in state["events"].items()
                  if not v.get("seed") and datetime.fromisoformat(v["published"]) < cutoff]:
            del state["events"][k]
        state["status"]["news_last"] = now_iso()
        state["status"]["news_added_last"] = added
    save_cache()
    print(f"[news] {len(raw_items)} raw items, {added} new events", flush=True)

def load_seed():
    for s in json.load(open(os.path.join(DATA, "seed_events.json"))):
        s = dict(s, seed=True, tagger="curated (researched Dec 2, 2026)",
                 published=s["date"] + "T12:00:00+00:00")
        s["regions"] = sorted({REGION_OF[p] for p in s["poi_ids"]})
        s.setdefault("category", "aircraft" if s.get("sighting_class") else "posture")
        s.setdefault("sighting_class", None)
        s.setdefault("tickers", [])
        state["events"][s["id"]] = s

# ---------------- markets ----------------
def fetch_quote(sym):
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(sym)}?range=3mo&interval=1d"
    d = json.loads(http_get(url))["chart"]["result"][0]
    m = d["meta"]
    closes = d["indicators"]["quote"][0]["close"]
    series = [{"d": datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d"), "c": round(c, 2)}
              for t, c in zip(d["timestamp"], closes) if c is not None]
    return {"price": m.get("regularMarketPrice"), "time": m.get("regularMarketTime"), "series": series}

def build_quote(sym, name, kind, series, price=None, ts=None, stale=False):
    last = price if price is not None else series[-1]["c"]
    def pct(n):
        if len(series) <= n: return None
        base = series[-1 - n]["c"]
        return round((last / base - 1) * 100, 2) if base else None
    return {"symbol": sym, "name": name, "kind": kind, "price": round(last, 2),
            "chg_1d": pct(1), "chg_5d": pct(5), "chg_1m": pct(21),
            "as_of": datetime.fromtimestamp(ts, timezone.utc).isoformat() if ts else None,
            "series": series[-63:], "stale": stale}

def refresh_markets():
    snap = {q["symbol"]: q for q in json.load(open(os.path.join(DATA, "market_snapshot.json")))["quotes"]}
    quotes = []
    for sym, name, kind in MARKETS:
        try:
            if OFFLINE: raise RuntimeError("offline mode")
            q = fetch_quote(sym)
            quotes.append(build_quote(sym, name, kind, q["series"], q["price"], q["time"]))
        except Exception as e:
            if sym in snap:
                quotes.append(build_quote(sym, name, kind, snap[sym]["series"], stale=True))
            log_err(f"market {sym}: {e}")
        time.sleep(0.3)
    with lock:
        state["markets"] = {"quotes": quotes, "source": "Yahoo Finance (delayed ~15+ min)", "fetched": now_iso()}
        state["status"]["market_last"] = now_iso()

# ---------------- persistence & loops ----------------
def save_cache():
    with lock:
        live = {k: v for k, v in state["events"].items() if not v.get("seed")}
    tmp = CACHE_FILE + ".tmp"
    json.dump(live, open(tmp, "w"))
    os.replace(tmp, CACHE_FILE)

def load_cache():
    try:
        state["events"].update(json.load(open(CACHE_FILE)))
    except Exception:
        pass

def loop(fn, every, name):
    while True:
        try:
            fn()
        except Exception as e:
            log_err(f"{name} loop error: {e}")
        time.sleep(every)

def impact_summary(events):
    """Net market pressure per region from events in the last 72h (+1 up, -1 down, weighted by confidence)."""
    w = {"low": 1, "medium": 2, "high": 3}
    cutoff = datetime.now(timezone.utc) - timedelta(hours=72)
    out = {}
    for e in events:
        if datetime.fromisoformat(e["published"]) < cutoff: continue
        for r in e["regions"] or ["Global"]:
            o = out.setdefault(r, {"oil": 0, "defense": 0, "events": 0})
            o["events"] += 1
            for k in ("oil", "defense"):
                s = {"up": 1, "down": -1}.get(e[k]["dir"], 0)
                o[k] += s * w.get(e[k]["conf"], 1)
    for o in out.values():  # average per event, so 50 copies of one story don't swamp the scale (-3..+3)
        o["oil_avg"] = round(o["oil"] / o["events"], 2)
        o["defense_avg"] = round(o["defense"] / o["events"], 2)
    return out

# ---------------- HTTP ----------------
class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=STATIC, **kw)

    def log_message(self, fmt, *args):
        pass

    def send_json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        if path == "/api/pois":
            with lock: evs = list(state["events"].values())
            counts = {}
            for e in evs:
                for p in e["poi_ids"]: counts[p] = counts.get(p, 0) + 1
            return self.send_json([dict(p, event_count=counts.get(p["id"], 0)) for p in POIS])
        if path == "/api/events":
            with lock: evs = sorted(state["events"].values(), key=lambda e: e["published"], reverse=True)
            return self.send_json({"events": evs, "impact": impact_summary(evs)})
        if path == "/api/markets":
            with lock: m = state["markets"]
            return self.send_json(m or {"quotes": [], "source": "loading"})
        if path == "/api/status":
            with lock: s = dict(state["status"], event_count=len(state["events"]))
            return self.send_json(s)
        return super().do_GET()

    def do_POST(self):
        if urllib.parse.urlparse(self.path).path == "/api/refresh":
            threading.Thread(target=lambda: (refresh_news(), refresh_markets()), daemon=True).start()
            return self.send_json({"ok": True, "message": "refresh started"})
        self.send_json({"error": "not found"}, 404)

def main():
    load_seed()
    load_cache()
    if not OFFLINE:
        threading.Thread(target=loop, args=(refresh_news, NEWS_EVERY, "news"), daemon=True).start()
    threading.Thread(target=loop, args=(refresh_markets, MARKET_EVERY, "markets"), daemon=True).start()
    ai = f"on, {LLM_PROVIDER} / {LLM_MODEL}" if LLM_KEY else "off, keyword fallback"
    print(f"OSINT Tracker running at http://{HOST}:{PORT}  (AI tagging: {ai})", flush=True)
    try:
        srv = ThreadingHTTPServer((HOST, PORT), Handler)
    except OSError:
        raise SystemExit(f"Port {PORT} is busy. Start with another port, e.g.  PORT=8788 ./run.sh")
    srv.serve_forever()

if __name__ == "__main__":
    main()
