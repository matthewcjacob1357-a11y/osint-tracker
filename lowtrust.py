"""Low-trust sources: state media, official parties to a conflict, milbloggers, partisan outlets, aggregators and
OSINT accounts. EXPERIMENTAL and kept strictly apart from the trusted pipeline:

* never feeds market-impact tags (oil/defense are always neutral, tickers empty)
* never feeds the risk engine (risk.py only reads trusted events)
* hidden in the UI unless the user turns the "Low-trust sources" toggle on
* every item starts as "Unverified"; it is upgraded to "Likely credible" only when mainstream items already in
  the app's feeds report the same story (reuses social.corroborate, the same matcher the Bluesky check uses)

Ingestion is $0: official RSS, public Telegram web previews (https://t.me/s/<channel>, HTML only, capped fetches per
cycle, exponential back-off), and Bluesky's public API. Russian / Ukrainian text is translated through the existing
Gemini batching only while the per-cycle budget lasts; otherwise the original is shown with a language tag.
Standard library only.
"""
import hashlib, json, os, re, threading, time, urllib.error, urllib.parse, urllib.request
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone, timedelta
from html import unescape

import social
import lowgeo
import translate

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, "data")
CACHE = os.path.join(DATA, "lowtrust_cache.json")
REG = json.load(open(os.path.join(DATA, "lowtrust_sources.json")))["sources"]

EVERY = int(os.environ.get("LOWTRUST_REFRESH_MIN", "20")) * 60
RSS_MIN_GAP = int(os.environ.get("LOWTRUST_RSS_GAP_MIN", "30")) * 60
TG_PER_CYCLE = int(os.environ.get("LOWTRUST_TG_PER_CYCLE", "8"))      # Telegram preview pages fetched per cycle
TG_SLEEP = float(os.environ.get("LOWTRUST_TG_SLEEP", "2.0"))
PER_SOURCE_KEEP = int(os.environ.get("LOWTRUST_PER_SOURCE", "25"))     # newest items kept per fetch
AI_PER_CYCLE = int(os.environ.get("LOWTRUST_AI_PER_CYCLE", "18"))      # items sent to Gemini per cycle (batches of 6)
AI_BATCH = 6
MAX_ITEMS = int(os.environ.get("LOWTRUST_MAX_ITEMS", "500"))
ENABLED = os.environ.get("LOWTRUST_ENABLED", "1") != "0"
BROWSER_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/124.0 Safari/537.36 osint-tracker-educational")
MAX_BODY = 4_000_000

TIER_TEXT = {"C": "credible but biased", "D": "propaganda or partisan", "E": "rumor-prone"}
CAT_NOTE = {
    "State media": "State-controlled media: shows the government's line; claims are treated as propaganda until corroborated.",
    "Official (party to conflict)": "Official channel of a party to the conflict: authoritative about its own claims, not neutral about the other side.",
    "Milblogger": "Military blogger with a partisan lean: fast and sometimes first, but unsourced and often wrong.",
    "Partisan": "Partisan outlet or map account with an editorial line.",
    "Aggregator": "Compilation or aggregator account: frequently recycles or inflates claims.",
    "OSINT": "Open-source analyst or team: usually careful, but works from a stated perspective and can over-reach.",
}
CYR = re.compile(
    r"(ракет|дрон|бпла|беспилот|удар|обстрел|атак|зсу|всу|вс рф|армия|арми[яиюе]|войск|танк|артилл|самол[её]т|авиац|"
    r"вертол[её]т|флот|корабл|подлодк|пво|рэб|штурм|наступлен|фронт|окоп|мобилиз|минобороны|генштаб|нато|санкц|"
    r"звільн|окупац|повітр|сил[иа]х? оборони|тривог|ппо|ворож|наступ|бойов|військ|збройн|шахед|герань|кинжал|"
    r"himars|f-?16|atacms|ударн|ракетн|бойовик|десант|ескадр|бомбард|тактичн)", re.I)

lock = threading.RLock()
STATE = {"events": {}, "seen": {}, "src": {}, "last_cycle": None, "ai": {"calls": 0, "items": 0, "errors": 0, "last_error": None}}
_deps = {}

def _now(): return datetime.now(timezone.utc)
def _iso(): return _now().isoformat()

def clean(t):
    t = re.sub(r"<br\s*/?>", "\n", t or "", flags=re.I)
    t = re.sub(r"<[^>]+>", " ", unescape(t))
    return re.sub(r"[ \t\r\f\v]+", " ", re.sub(r"\n\s*\n+", "\n", t)).strip()

def detect_lang(text, hint="en"):
    """'en' for English, an ISO code for clear scripts, 'xx' for Latin-script text that is probably not English."""
    return translate.detect(text, hint)

def _get(url, timeout=25):
    req = urllib.request.Request(url, headers={"User-Agent": BROWSER_UA, "Accept": "*/*", "Accept-Language": "en,ru;q=0.5"})
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read(MAX_BODY)
        except (urllib.error.URLError, ConnectionError, OSError) as e:
            if isinstance(e, urllib.error.HTTPError) or attempt: raise
            time.sleep(3)

# ---------------------------------------------------------------- Telegram web preview
_MSG_SPLIT = re.compile(r'<div class="tgme_widget_message_wrap')
def parse_telegram(html, channel, name):
    """Parse https://t.me/s/<channel> HTML into item dicts. Only public channels with preview enabled work."""
    items = []
    subs = None
    m = re.search(r'counter_value">([\d.,KM]+)</span>\s*<span class="counter_type">subscribers', html)
    if m: subs = m.group(1)
    for block in _MSG_SPLIT.split(html)[1:]:
        pm = re.search(r'data-post="([^"/]+)/(\d+)"', block)
        if not pm: continue
        post_id = pm.group(2)
        # the post's own text (a reply preview may also contain a text div, so take the one after the reply block)
        body = block.split('class="tgme_widget_message_reply', 1)[-1] if "tgme_widget_message_reply" in block else block
        tm = re.search(r'<div class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>', body, re.S)
        if not tm: continue
        text = clean(tm.group(1))
        if len(text) < 25: continue
        dm = re.search(r'<time[^>]*datetime="([^"]+)"', block)
        try: pub = datetime.fromisoformat(dm.group(1)).astimezone(timezone.utc) if dm else None
        except ValueError: pub = None
        if not pub: continue
        has_media = bool(re.search(r"tgme_widget_message_(photo|video)", block))
        lines = [l.strip() for l in text.split("\n") if l.strip() and not l.strip().lower().startswith("fwd from")]
        first = " ".join(lines[0].split()) if lines else ""
        flat = " ".join(" ".join(lines).split())
        title = first if 25 <= len(first) <= 200 else (flat[:197].rsplit(" ", 1)[0] + "…" if len(flat) > 200 else flat)
        items.append({"title": title, "desc": text[:1200], "url": f"https://t.me/{channel}/{post_id}",
                      "published": pub.isoformat(), "source": name, "media": has_media})
    return items, subs

def parse_bsky(raw, handle, name):
    data = json.loads(raw.decode("utf-8", "replace"))
    out = []
    for it in social.parse_bsky_feed(data, tier="community"):
        out.append({"title": it["title"], "desc": (it.get("summary") or "")[:1200], "url": it["url"],
                    "published": it["published"], "source": name, "media": bool((it.get("social") or {}).get("images"))})
    return out

# ---------------------------------------------------------------- fetch one source
def _src_state(sid):
    return STATE["src"].setdefault(sid, {"errs": 0, "next_at": 0, "last": None, "ok": None, "n": 0, "error": None, "fetched_at": 0})

def fetch_source(s):
    """Return a list of raw items for one source; raises on failure."""
    kind = s["kind"]
    if kind == "rss":
        raw = _get(s["url"])
        dated = set()   # parse_rss stamps undated items "now"; for propaganda sources that would fake freshness, so drop them
        for it in ET.fromstring(raw).iter("item"):
            try: parsedate_to_datetime((it.findtext("pubDate") or "").strip()); dated.add((it.findtext("link") or "").strip())
            except Exception: pass
        items = [i for i in _deps["parse_rss"](raw, s["name"]) if i["url"] in dated]
        if not items: raise RuntimeError("feed has no dated items (stale or changed format)")
        for it in items: it["media"] = False
        return items, None
    if kind == "telegram":
        html = _get(f"https://t.me/s/{s['url']}").decode("utf-8", "replace")
        if "tgme_widget_message_wrap" not in html:
            raise RuntimeError("no public preview (channel preview disabled or blocked)")
        return parse_telegram(html, s["url"], s["name"])
    if kind == "bluesky":
        raw = _get(f"{social.BSKY_API}/app.bsky.feed.getAuthorFeed?actor={urllib.parse.quote(s['url'])}&limit=30&filter=posts_no_replies")
        return parse_bsky(raw, s["url"], s["name"]), None
    raise RuntimeError("unknown kind " + kind)

# Optional: TELEGRAM_BOT_TOKEN. Bots cannot read arbitrary public channels (only chats they were added to), so this only
# picks up posts from channels/groups where YOU added the bot as admin. Public channels above use the web preview instead.
BOT_SRC = {"id": "tg_bot", "name": "Your Telegram channels (bot)", "kind": "bot", "category": "Aggregator", "tier": "E",
           "lean": "Channels and groups where you added this bot", "link": "https://core.telegram.org/bots/api", "lang": "en"}
def fetch_bot():
    tok = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if not tok: return []
    st = _src_state("tg_bot")
    base = f"https://api.telegram.org/bot{tok}/"
    off = st.get("offset", 0)
    d = json.loads(_get(base + "getUpdates?" + urllib.parse.urlencode({"offset": off, "timeout": 0, "allowed_updates": json.dumps(["channel_post"])})).decode())
    if not d.get("ok"): raise RuntimeError("Telegram bot API error")
    out = []
    for u in d.get("result", []):
        st["offset"] = max(st.get("offset", 0), u["update_id"] + 1)
        p = u.get("channel_post") or {}
        text = clean(p.get("text") or p.get("caption") or "")
        if len(text) < 25: continue
        ch = p.get("chat") or {}
        link = f"https://t.me/{ch['username']}/{p['message_id']}" if ch.get("username") else f"https://t.me/c/{str(ch.get('id', '')).replace('-100', '')}/{p['message_id']}"
        out.append({"title": " ".join(text.split())[:200], "desc": text[:1200], "url": link, "source": ch.get("title") or "Telegram channel",
                    "published": datetime.fromtimestamp(p["date"], timezone.utc).isoformat(), "media": False})
    return out

def _item_id(sid, url):
    return "lt" + hashlib.sha1((sid + "|" + url).encode()).hexdigest()[:14]

# ---------------------------------------------------------------- relevance + tagging
def prefilter(text, lang):
    if lang in ("ru", "uk"): return bool(CYR.search(text))
    return bool(_deps["military_re"].search(text) or _deps["aircraft_re"].search(text))

AI_SYSTEM = """You process posts from LOW-TRUST sources (state media, partisan military bloggers, aggregators) for an educational
dashboard. Posts may be in English, Russian or Ukrainian. For each post return JSON only:
{"items":[{"id":"...","relevant":true|false,"lang":"en|ru|uk|other","title_en":"...","summary_en":"...","poi_ids":[...],"places":[...],"asset_type":"..."}]}
- relevant: true only if it concerns military activity, armed conflict, weapons, aircraft, naval activity or security; false for sport, culture, weather, ordinary domestic politics.
- title_en: faithful English headline (max 150 chars). If the original is not English, translate it; do not add claims; keep attributions ("Russian MoD says...").
- summary_en: at most 2 sentences, written as an attributed claim ("The channel claims ..."), never as established fact. No coordinates, no advice on visiting sites.
- poi_ids: 0-3 ids from the list below that the post is clearly about (region level).
- places: up to 2 specific places the post says the event happened at, most specific first, as [{"name":"English place name","kind":"city|region|country","country":"ISO 3166 alpha-2"}]. Use [] when the post names no clear place. Never guess a place that is not in the text.
- asset_type: short label such as "Strike / operation", "Air defense / missiles", "Ground forces", "Maritime security", "Policy / blockade", "Arms sale", "General".
Return one object per input id."""

def _llm_batch(batch, poi_list):
    blocks = [f"{i}. id={b['_id']} source={b['source']} ({b['lt']['category']}, tier {b['lt']['tier']})\nText: {b['desc'][:700]}" for i, b in enumerate(batch, 1)]
    out = _deps["llm_chat"]([{"role": "system", "content": AI_SYSTEM + "\nPOI ids: " + ", ".join(poi_list)},
                             {"role": "user", "content": "\n\n".join(blocks)}], timeout=90)
    rows = out.get("items") if isinstance(out, dict) else out
    return {str(r.get("id")): r for r in (rows or []) if isinstance(r, dict)}

def _neutral():
    return {"dir": "neutral", "conf": "low"}

def build_event(raw, s, ai=None):
    """Build the stored event. `ai` is the Gemini row or None (untranslated)."""
    text = raw["desc"] or raw["title"]
    alang = str((ai or {}).get("lang") or "").lower()[:2]
    lang = alang if re.fullmatch(r"[a-z]{2}", alang) and alang != "ot" else detect_lang(text, s.get("lang", "en"))
    if lang != "en" and detect_lang(text, s.get("lang", "en")) == "en" and not (ai or {}).get("title_en"): lang = "en"
    translated = bool(ai and ai.get("title_en") and lang != "en")
    title = (ai or {}).get("title_en") or raw["title"]
    summary = (ai or {}).get("summary_en") or ("" if lang != "en" else raw["desc"][:400])
    pois = [p for p in ((ai or {}).get("poi_ids") or []) if p in _deps["poi_ids"]][:3]
    if not pois and lang == "en":
        pois = _deps["match_pois"](text)[:3]
    ev = {
        "id": raw["_id"], "title": title, "url": raw["url"], "source": raw["source"], "date": raw["published"][:10],
        "published": raw["published"], "summary": summary if summary != title else "",
        "asset_type": (ai or {}).get("asset_type") or "General", "poi_ids": pois,
        "regions": sorted({_deps["region_of"][p] for p in pois if p in _deps["region_of"]}),
        "oil": _neutral(), "defense": _neutral(), "tickers": [], "category": "posture", "sighting_class": None,
        "reasoning": "Low-trust source: never counted toward market impact. Open the original and compare outlets.",
        "tagger": "gemini" if ai else "keywords",
        "market_counted": False, "source_class": "Low-trust · " + s["category"],
        "lowtrust": {"source_id": s["id"], "category": s["category"], "tier": s["tier"], "lean": s["lean"], "lang": lang,
                     "translated": translated, "ai_done": bool(ai), "platform": {"rss": "RSS", "telegram": "Telegram", "bluesky": "Bluesky", "bot": "Telegram"}[s["kind"]],
                     "original": raw["desc"][:700] if lang != "en" else "", "link": s["link"], "media": bool(raw.get("media"))},
    }
    if lang != "en":
        ev["original"] = {"title": raw["title"], "text": raw["desc"][:700]}
        if translated: ev["translation"] = {"lang": lang, "engine": "gemini", "label": translate.label("gemini")}
    places = (ai or {}).get("places")
    places = [p for p in places if isinstance(p, dict)] if isinstance(places, list) else None
    try:
        ev["geo"] = lowgeo.geocode(" . ".join(x for x in (title, summary, raw["desc"][:700]) if x), places, s.get("cc"))
    except Exception as e:
        _deps["log_err"](f"lowtrust geocode: {str(e)[:80]}"); ev["geo"] = None
    return ev

# ---------------------------------------------------------------- verification (corroboration against trusted feeds)
NEED = {"C": 1, "D": 2, "E": 2}
def verify(ev, trusted):
    lt = ev["lowtrust"]; tier = lt["tier"]
    shim = {"id": ev["id"], "title": ev["title"], "published": ev["published"], "social": {"text": ev.get("summary", ""), "link": None}}
    corro = social.corroborate(shim, trusted, _deps.get("corroborate_hours", 12))
    n = corro["sources"]
    reasons = [f"{lt['category']} · tier {tier} ({TIER_TEXT[tier]}). {CAT_NOTE[lt['category']]}"]
    if lt["lang"] != "en" and not lt["translated"]:
        reasons.append("Not translated yet, so it cannot be matched against English-language outlets; treated as unverified.")
    if n:
        reasons.append(f"{n} mainstream outlet(s) in this app's feeds reported a matching story: " + ", ".join(m["source"] for m in corro["matches"][:3]) + ".")
    else:
        reasons.append("No mainstream outlet in this app's feeds has reported a matching story yet.")
    need = NEED.get(tier, 2)
    label = "likely_credible" if n >= need else "unverified"
    if label == "likely_credible":
        reasons.append(f"Upgraded: tier {tier} sources need {need} independent mainstream match(es) and found {n}. This confirms that the event was reported, not the source's framing.")
    return {"label": label, "label_text": social.LABEL_TEXT[label], "score": n, "reasons": reasons,
            "checks": {"corroboration": n, "matches": corro["matches"], "source_tier": tier, "category": lt["category"]},
            "heuristic": True, "checked_at": _iso(),
            "disclaimer": "Heuristic only: low-trust sources are never treated as proof, and never move market-impact tags."}

def tr_pass():
    """Translate every stored non-English item that Gemini did not translate (keyless engines, cached, rate-limited)."""
    with lock:
        for ev in STATE["events"].values():   # items stored before translation metadata existed
            lt = ev["lowtrust"]
            if lt["lang"] != "en" and lt["translated"] and not ev.get("translation"):
                ev["translation"] = {"lang": lt["lang"], "engine": "gemini", "label": translate.label("gemini")}
                ev.setdefault("original", {"title": "", "text": lt.get("original") or ""})
        todo = []
        for ev in STATE["events"].values():
            lt = ev["lowtrust"]
            if lt["lang"] == "en" or lt["translated"]: continue
            o = ev.get("original") or {}
            todo.append({"key": ev["id"], "title": o.get("title") or ev["title"], "summary": o.get("text") or lt.get("original") or ev.get("summary") or "", "lang": lt["lang"]})
    if not todo: return
    res = translate.translate_many(todo, budget_s=int(os.environ.get("LOWTRUST_TRANSLATE_BUDGET_S", "200")), use_gemini=False)
    n = 0
    with lock:
        for k, r in res.items():
            ev = STATE["events"].get(k)
            if not ev: continue
            lt = ev["lowtrust"]; o = ev.setdefault("original", {"title": ev["title"], "text": lt.get("original") or ""})
            if r["engine"] == "none":      # detector was wrong: the text is English
                lt["lang"] = "en"; ev.pop("original", None); continue
            lt["lang"] = r["lang"] if re.fullmatch(r"[a-z]{2,3}(-[A-Za-z]+)?", r["lang"] or "") else lt["lang"]
            ev["title"] = r["title"]; ev["summary"] = r["summary"] if r["summary"] and r["summary"] != r["title"] else ""
            lt["translated"] = True
            ev["translation"] = {"lang": lt["lang"], "engine": r["engine"], "label": translate.label(r["engine"])}
            if not ev.get("geo") or ev["geo"].get("approx"):   # the English text may name places the original spelling hid (and vice versa)
                src = next((x for x in REG if x["id"] == lt["source_id"]), {})
                try:
                    g = lowgeo.geocode(" . ".join(x for x in (ev["title"], ev["summary"], o.get("text"), o.get("title")) if x), None, src.get("cc"))
                    if g and (not ev.get("geo") or not g["approx"]): ev["geo"] = g
                except Exception: pass
            n += 1
    print(f"[lowtrust] translated {n} items ({sum(1 for r in res.values() if r.get('cached'))} from cache)", flush=True)

def geo_backfill():
    """Geolocate stored items that predate the geocoder (text-only, free, local)."""
    with lock:
        for ev in STATE["events"].values():
            if "geo" in ev: continue
            s = next((x for x in REG if x["id"] == ev["lowtrust"]["source_id"]), {})
            try: ev["geo"] = lowgeo.geocode(" . ".join(x for x in (ev["title"], ev.get("summary"), ev["lowtrust"].get("original")) if x), None, s.get("cc"))
            except Exception: ev["geo"] = None

def reassess():
    trusted = _deps["trusted_events"]()
    with lock:
        for k, ev in list(STATE["events"].items()):
            ev["verification"] = verify(ev, trusted)

# ---------------------------------------------------------------- the cycle
def due_sources():
    now = time.time()
    rss, tg = [], []
    for s in REG:
        st = _src_state(s["id"])
        if st["next_at"] > now: continue
        if s["kind"] == "telegram": tg.append((st["fetched_at"], s))
        else:
            if now - st["fetched_at"] >= RSS_MIN_GAP: rss.append((st["fetched_at"], s))
    rss.sort(key=lambda x: x[0]); tg.sort(key=lambda x: x[0])
    cap = TG_PER_CYCLE * 3 if any(f == 0 for f, _ in tg) else TG_PER_CYCLE  # one gentle warm-up sweep after a (re)start
    return [s for _, s in rss], [s for _, s in tg][:cap]

def cycle():
    cutoff = _deps["window_cutoff"]()
    rss, tg = due_sources()
    fresh_raw = []
    if os.environ.get("TELEGRAM_BOT_TOKEN", "").strip():
        try:
            for it in fetch_bot():
                it["_id"] = _item_id("tg_bot", it["url"]); it["_s"] = BOT_SRC; fresh_raw.append(it)
            _src_state("tg_bot").update(ok=True, error=None, last=_iso())
        except Exception as e:
            _src_state("tg_bot").update(ok=False, error="bot API: " + str(e)[:100], last=_iso())
    for n, s in enumerate(rss + tg):
        st = _src_state(s["id"])
        try:
            items, subs = fetch_source(s)
            st.update(ok=True, errs=0, error=None, next_at=0, last=_iso(), fetched_at=time.time(), n=len(items))
            if subs: st["subscribers"] = subs
            items = [i for i in items if i.get("url") and i.get("title")]
            items.sort(key=lambda i: i["published"], reverse=True)
            for it in items[:PER_SOURCE_KEEP]:
                try:
                    if datetime.fromisoformat(it["published"]) < cutoff: continue
                except ValueError: continue
                it["_id"] = _item_id(s["id"], it["url"]); it["_s"] = s
                fresh_raw.append(it)
        except Exception as e:
            st["errs"] += 1
            st.update(ok=False, last=_iso(), fetched_at=time.time(), error=str(e)[:160])
            st["next_at"] = time.time() + min(6 * 3600, 1200 * (2 ** st["errs"]))
            _deps["log_err"](f"lowtrust {s['id']}: {str(e)[:120]}")
        if s["kind"] == "telegram": time.sleep(TG_SLEEP)
        else: time.sleep(0.4)
    # new items only
    new = []
    with lock:
        for it in fresh_raw:
            if it["_id"] in STATE["events"] or it["_id"] in STATE["seen"]: continue
            new.append(it)
    new.sort(key=lambda i: i["published"], reverse=True)
    pending_ai = []
    retry = []  # untranslated leftovers are handled by translate.py (keyless fallback), not by spending more Gemini quota
    for it in new:
        s = it["_s"]; text = it["desc"] or it["title"]
        lang = detect_lang(text, s.get("lang", "en"))
        if lang not in ("en", "ru", "uk"):   # other languages: translate first, then judge relevance on the English
            r = translate.translate_many([{"key": it["_id"], "title": it["title"], "summary": it["desc"][:600], "lang": lang}], 30, use_gemini=False).get(it["_id"])
            if r and r["engine"] != "none":
                text, lang = (r["title"] + " " + r["summary"]), "en"
            elif r: lang = "en"
            else: continue   # every engine is down right now: leave the item unseen and try again next cycle
        if not prefilter(text, lang):
            with lock: STATE["seen"][it["_id"]] = it["published"]  # irrelevant: remember, spend nothing on it
            continue
        pending_ai.append(it)
    # round-robin across sources so one chatty channel (e.g. air-raid alerts) cannot eat the whole Gemini budget
    ranked, per = [], {}
    for it in sorted(pending_ai + retry, key=lambda i: i["published"], reverse=True):
        sid = it["_s"]["id"]; per[sid] = per.get(sid, 0) + 1
        ranked.append((per[sid], it["published"], it))
    ranked.sort(key=lambda x: (0 if detect_lang(x[2]["desc"] or x[2]["title"], x[2]["_s"].get("lang", "en")) in ("ru", "uk") else 1,
                               x[0], [-ord(c) for c in x[1]]))  # Russian/Ukrainian first (translation is the point), then fairness, then newest
    queue = [x[2] for x in ranked][:AI_PER_CYCLE]
    ai_rows = {}
    if _deps.get("llm_enabled") and queue:
        for i in range(0, len(queue), AI_BATCH):
            batch = queue[i:i + AI_BATCH]
            for b in batch: b["lt"] = {"category": b["_s"]["category"], "tier": b["_s"]["tier"]}
            try:
                ai_rows.update(_llm_batch(batch, sorted(_deps["poi_ids"])))
                STATE["ai"]["calls"] += 1; STATE["ai"]["items"] += len(batch)
            except Exception as e:
                STATE["ai"]["errors"] += 1; STATE["ai"]["last_error"] = str(e)[:160]
                _deps["log_err"](f"lowtrust Gemini batch skipped (quota/overload): {str(e)[:100]}")
                break  # stop spending quota this cycle; the rest stay untranslated and retry next cycle
            if i + AI_BATCH < len(queue): time.sleep(_deps.get("throttle", 5))
    stored = 0
    with lock:
        for it in pending_ai + [r for r in queue if r.get("_retry")]:
            s = it["_s"]; ai = ai_rows.get(it["_id"])
            if ai is not None and ai.get("relevant") is False:
                STATE["seen"][it["_id"]] = it["published"]; STATE["events"].pop(it["_id"], None); continue
            if it.get("_retry") and ai is None: continue
            ev = build_event(it, s, ai)
            if ai is None and ev["lowtrust"]["lang"] == "en" and not ev["poi_ids"]:
                pass  # English with keyword relevance but no place: still shown in the feed
            STATE["events"][ev["id"]] = ev; stored += 1
        # prune
        for k in [k for k, v in STATE["events"].items() if datetime.fromisoformat(v["published"]) < cutoff]: del STATE["events"][k]
        for k in [k for k, v in STATE["seen"].items() if datetime.fromisoformat(v) < cutoff]: del STATE["seen"][k]
        if len(STATE["events"]) > MAX_ITEMS:
            for k in sorted(STATE["events"], key=lambda k: STATE["events"][k]["published"])[:len(STATE["events"]) - MAX_ITEMS]: del STATE["events"][k]
        STATE["last_cycle"] = _iso()
    tr_pass(); geo_backfill(); reassess(); save()
    print(f"[lowtrust] {len(rss)} rss + {len(tg)} telegram fetched, {len(fresh_raw)} raw, {stored} stored, {len(STATE['events'])} total, "
          f"{STATE['ai']['calls']} AI calls", flush=True)

def save():
    with lock:
        blob = {"events": STATE["events"], "seen": STATE["seen"], "src": STATE["src"], "ai": STATE["ai"]}
    try:
        tmp = CACHE + ".tmp"; json.dump(blob, open(tmp, "w")); os.replace(tmp, CACHE)
    except OSError:
        pass

def load():
    try: d = json.load(open(CACHE))
    except Exception: return
    cutoff = _deps["window_cutoff"]()
    with lock:
        for k, v in (d.get("events") or {}).items():
            try:
                if datetime.fromisoformat(v["published"]) >= cutoff: STATE["events"][k] = v
            except Exception: pass
        STATE["seen"].update({k: v for k, v in (d.get("seen") or {}).items()})
        for k, v in (d.get("src") or {}).items():
            v["next_at"] = 0; STATE["src"][k] = v
        STATE["ai"].update(d.get("ai") or {})

def _loop():
    time.sleep(20)  # let the main news cycle go first
    while True:
        try: cycle()
        except Exception as e: _deps["log_err"](f"lowtrust cycle error: {str(e)[:160]}")
        time.sleep(EVERY)

def start(**deps):
    _deps.update(deps)
    if not ENABLED: return
    load()
    threading.Thread(target=_loop, daemon=True).start()

# ---------------------------------------------------------------- API
def payload(items=True):
    cutoff = _deps["window_cutoff"]().isoformat() if _deps else ""
    with lock:
        evs = sorted((e for e in STATE["events"].values() if e["published"] >= cutoff), key=lambda e: e["published"], reverse=True)
        srcs = []
        for s in REG + ([BOT_SRC] if os.environ.get("TELEGRAM_BOT_TOKEN", "").strip() else []):
            st = STATE["src"].get(s["id"], {})
            srcs.append({"id": s["id"], "name": s["name"], "kind": s["kind"], "category": s["category"], "tier": s["tier"], "lean": s["lean"],
                         "link": s["link"], "ok": st.get("ok"), "last": st.get("last"), "error": st.get("error"), "n": st.get("n"),
                         "subscribers": st.get("subscribers"), "retry_in_min": max(0, round((st.get("next_at", 0) - time.time()) / 60)) if st.get("next_at") else 0})
        return {"enabled": ENABLED, "experimental": True, "items": evs if items else [], "count": len(evs), "sources": srcs,
                "non_english": sum(1 for e in evs if e["lowtrust"]["lang"] != "en"), "translated": sum(1 for e in evs if e["lowtrust"]["lang"] != "en" and e["lowtrust"]["translated"]),
                "translation": translate.stats(),
                "geolocated": sum(1 for e in evs if e.get("geo")), "approximate": sum(1 for e in evs if (e.get("geo") or {}).get("approx")),
                "sources_ok": sum(1 for s in srcs if s["ok"]), "sources_total": len(srcs), "last_cycle": STATE["last_cycle"],
                "ai": dict(STATE["ai"], enabled=bool(_deps.get("llm_enabled")), per_cycle=AI_PER_CYCLE),
                "excluded": ["Xinhua (RSS frozen at 2018)", "ADSBEx and Ukraine Weapons Tracker Telegram channels (spam / backup only)", "SouthFront (US/UK/EU sanctioned)", "NewsFront (US sanctioned)", "Al-Manar (US sanctioned)",
                             "KCNA Watch (feed needs membership)", "Liveuamap (feed is now a paid API)"],
                "disclaimer": "Low-trust sources are shown only when you turn them on. They never move market-impact tags or the risk index."}
