"""Automatic translation to English for every non-English item, $0 and keyless.

Engine chain (first that works, per item):
  1. Gemini    - primary, but on a SEPARATE small budget (TRANSLATE_GEMINI_PER_CYCLE items, TRANSLATE_GEMINI_DAILY calls) and it
                 stands down for 30 min after any rate-limit error, so risk scoring and tagging keep their quota.
  2. google    - the unofficial keyless endpoint translate.googleapis.com (client=gtx); returns the detected language too.
  3. google_dict - the same service through clients5.google.com (separate host, used when gtx is throttled).
  4. mymemory  - api.mymemory.translated.net, anonymous (about 5k chars/day), last resort.
Each engine is rate-limited and backs off exponentially after 429/403/5xx. Results are cached by content hash (data/translate_cache.json)
so nothing is translated twice; the cache survives restarts wherever the disk persists (Render free tier wipes it on redeploy).
Language detection is a script check plus an English-stopword test, so English text never costs a request.
Standard library only.
"""
import hashlib, json, os, random, re, threading, time, urllib.error, urllib.parse, urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(ROOT, "data", "translate_cache.json")
GEMINI_PER_CYCLE = int(os.environ.get("TRANSLATE_GEMINI_PER_CYCLE", "12"))
GEMINI_DAILY = int(os.environ.get("TRANSLATE_GEMINI_DAILY", "60"))        # Gemini calls per UTC day reserved for translation
GEMINI_BATCH = 6
MIN_GAP = {"gemini": 5.0, "google": 0.7, "google_dict": 1.0, "mymemory": 2.0}
LABEL = {"gemini": "Gemini", "google": "Google Translate (unofficial keyless endpoint)", "google_dict": "Google Translate (unofficial keyless endpoint)",
         "mymemory": "MyMemory"}
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
CORE = set("the of to in and is for on at by with from that this are was be has have it its after over says said will not but they their his her he she we you "
           "more than into about who which been were had out also would could amid against between during before while".split())
NEWS = set("report reports army navy military war strike strikes attack attacks forces force air missile missiles drone drones troops ship ships "
           "iran russia ukraine israel china us president minister government officials official defense defence security deal sanctions oil "
           "killed deadly new first last year day week told say announce announced warns warnings disputes pulls career".split())
LOCK = threading.RLock()
CACHE_D = {}
ENG = {k: {"next_ok": 0.0, "errs": 0, "last": 0.0, "used": 0, "fail": 0, "error": None} for k in MIN_GAP}
GEM = {"day": "", "calls": 0, "cool": 0.0, "items": 0}
_deps = {}

# ---------------------------------------------------------------- language detection (no network)
FOREIGN = {w for w in ("el la los las del por con para una uno que como pero sus este esta fue han ha es se su al y "            # es
    "le les des du une un est pour dans sur par avec qui que ont sont au aux ce cette ses été "                                      # fr
    "der die das und ist nicht mit von zu den dem ein eine für auf auch wie hat sind sich im bei nach über "                         # de
    "il lo gli di del della che per con non sono è una un nel nella dei delle alla "                                                  # it
    "os as do da dos das em um uma não com para por mais foi são "                                                                    # pt
    "bir ve bu ile için da de gibi daha olarak çok ama kadar "                                                                        # tr
    "het een van op te dat zijn met voor niet aan er maar om ook "                                                                    # nl
    "jest nie się na do to że po za od ale jak "                                                                                      # pl
    "yang dan di dengan untuk dari ini itu pada adalah akan").split()}

def detect(text, hint=None):
    """Return an ISO code for clear cases, 'en' for English, 'xx' for a Latin-script text that is probably not English (engine decides)."""
    t = re.sub(r"https?://\S+|[@#]\w+", " ", text or "")
    L = [c for c in t if c.isalpha()]
    if len(L) < 6: return "en"
    n = len(L)
    def share(lo, hi): return sum(1 for c in L if lo <= c <= hi) / n
    if share("\u0400", "\u04ff") > 0.35:
        return "uk" if re.search(r"[іїєґІЇЄҐ]", t) else ("bg" if hint == "bg" else "ru")
    if share("\u0590", "\u05ff") > 0.35: return "he"
    if share("\u0600", "\u06ff") > 0.35: return "fa" if re.search(r"[پچژگ]", t) else "ar"
    if share("\u3040", "\u30ff") > 0.1: return "ja"
    if share("\uac00", "\ud7af") > 0.2: return "ko"
    if share("\u4e00", "\u9fff") > 0.2: return "zh"
    if share("\u0900", "\u097f") > 0.35: return "hi"
    if share("\u0370", "\u03ff") > 0.35: return "el"
    if share("\u0e00", "\u0e7f") > 0.35: return "th"
    if sum(1 for c in L if ord(c) > 0x24f) / n > 0.4: return "xx"
    words = re.findall(r"[A-Za-zÀ-ÿ']+", t.lower())
    if len(words) < 5: return "en"
    core = sum(1 for w in words if w in CORE); news = sum(1 for w in words if w in NEWS)
    if core >= 2 or (core + news >= 3 and core >= 1): return "en"
    if core == 0 and news >= 3: return "en"
    accents = sum(1 for c in L if 0xC0 <= ord(c) <= 0x24f) / n
    if core >= 1 and accents < 0.01: return "en"
    foreign = sum(1 for w in words if w in FOREIGN)
    if len(words) >= 5 and (foreign >= 2 or accents > 0.02) and foreign > core: return "xx"
    return "en"

def needs(text, hint=None):
    return detect(text, hint) != "en"

# ---------------------------------------------------------------- cache
def _key(title, summary): return hashlib.sha1(((title or "") + "\x1f" + (summary or "")[:600]).encode("utf-8", "replace")).hexdigest()[:20]
def load():
    try: d = json.load(open(CACHE, encoding="utf-8"))
    except Exception: return
    cut = time.time() - 14 * 86400
    with LOCK: CACHE_D.update({k: v for k, v in d.items() if v.get("ts", 0) > cut})
def save():
    with LOCK:
        if len(CACHE_D) > 6000:
            for k in sorted(CACHE_D, key=lambda k: CACHE_D[k].get("ts", 0))[:len(CACHE_D) - 5000]: del CACHE_D[k]
        blob = dict(CACHE_D)
    try:
        tmp = CACHE + ".tmp"; json.dump(blob, open(tmp, "w", encoding="utf-8"), ensure_ascii=False); os.replace(tmp, CACHE)
    except OSError: pass

# ---------------------------------------------------------------- engines
class Backoff(Exception): pass

def _wait(name):
    e = ENG[name]
    if time.time() < e["next_ok"]: raise Backoff(name)
    gap = MIN_GAP[name] * random.uniform(1.0, 1.4) - (time.time() - e["last"])
    if gap > 0: time.sleep(gap)
    e["last"] = time.time()

def _fail(name, err, hard=False):
    e = ENG[name]; e["errs"] += 1; e["fail"] += 1; e["error"] = str(err)[:100]
    e["next_ok"] = time.time() + min(1800, 30 * (2 ** min(e["errs"], 6))) * (2 if hard else 1)

def _ok(name):
    e = ENG[name]; e["errs"] = 0; e["used"] += 1; e["error"] = None

def _http(url, data=None, timeout=20):
    req = urllib.request.Request(url, data=data, headers={"User-Agent": UA, "Content-Type": "application/x-www-form-urlencoded"})
    with urllib.request.urlopen(req, timeout=timeout) as r: return r.read()

def _google(text):
    _wait("google")
    try:
        d = json.loads(_http("https://translate.googleapis.com/translate_a/single",
                             urllib.parse.urlencode({"client": "gtx", "sl": "auto", "tl": "en", "dt": "t", "q": text}).encode()))
        out = "".join(p[0] for p in d[0] if p and p[0]); lang = d[2] if len(d) > 2 and isinstance(d[2], str) else "xx"
        if not out: raise ValueError("empty translation")
        _ok("google"); return out, lang
    except urllib.error.HTTPError as e:
        _fail("google", f"HTTP {e.code}", hard=e.code in (429, 403)); raise
    except Exception as e:
        _fail("google", e); raise

def _google_dict(text):
    _wait("google_dict")
    try:
        d = json.loads(_http("https://clients5.google.com/translate_a/t?" + urllib.parse.urlencode({"client": "dict-chrome-ex", "sl": "auto", "tl": "en", "q": text})))
        row = d[0] if isinstance(d, list) else d
        out, lang = (row[0], row[1]) if isinstance(row, list) else (row, "xx")
        if not out: raise ValueError("empty translation")
        _ok("google_dict"); return out, lang
    except urllib.error.HTTPError as e:
        _fail("google_dict", f"HTTP {e.code}", hard=e.code in (429, 403)); raise
    except Exception as e:
        _fail("google_dict", e); raise

def _mymemory(text, lang):
    _wait("mymemory")
    try:
        sl = lang if re.fullmatch(r"[a-z]{2}", lang or "") else "ru"
        d = json.loads(_http("https://api.mymemory.translated.net/get?" + urllib.parse.urlencode({"q": text[:450], "langpair": f"{sl}|en"})))
        out = (d.get("responseData") or {}).get("translatedText") or ""
        if not out or str(d.get("responseStatus")) not in ("200",) or "MYMEMORY WARNING" in out.upper(): raise ValueError("MyMemory refused")
        _ok("mymemory"); return out, sl
    except urllib.error.HTTPError as e:
        _fail("mymemory", f"HTTP {e.code}", hard=True); raise
    except Exception as e:
        _fail("mymemory", e, hard=True); raise

def _free_translate(text, lang):
    """Run the keyless chain on one string. Returns (english, detected_lang, engine) or raises."""
    last = None
    for name, fn in (("google", lambda: _google(text)), ("google_dict", lambda: _google_dict(text)), ("mymemory", lambda: _mymemory(text, lang))):
        try:
            out, dl = fn(); return out, dl, name
        except Backoff: continue
        except Exception as e: last = e; continue
    raise RuntimeError(f"all free engines unavailable ({last})")

GEM_SYSTEM = ("Translate each item to English faithfully and neutrally. Keep the author's attributions and uncertainty; add nothing; "
              "use standard English spellings of places (Kyiv, Kharkiv). Return JSON only: "
              '{"items":[{"id":"...","lang":"ISO 639-1 of the original","title_en":"...","summary_en":"..."}]}. summary_en is "" when the input has no summary.')

def _gemini_ok():
    day = time.strftime("%Y-%m-%d", time.gmtime())
    if GEM["day"] != day: GEM.update(day=day, calls=0)
    return bool(_deps.get("llm_enabled")) and _deps.get("llm_chat") and time.time() >= GEM["cool"] and GEM["calls"] < GEMINI_DAILY

def _gemini_batch(batch):
    blocks = [f"{i}. id={b['key']}\nTitle: {b['title'][:300]}\nSummary: {(b.get('summary') or '')[:600]}" for i, b in enumerate(batch, 1)]
    _wait("gemini")
    try:
        GEM["calls"] += 1
        out = _deps["llm_chat"]([{"role": "system", "content": GEM_SYSTEM}, {"role": "user", "content": "\n\n".join(blocks)}], timeout=90)
    except Exception as e:
        msg = str(e); GEM["cool"] = time.time() + (1800 if ("429" in msg or "RateLimit" in type(e).__name__) else 300)
        _fail("gemini", msg); raise
    _ok("gemini")
    rows = out.get("items") if isinstance(out, dict) else out
    return {str(r.get("id")): r for r in (rows or []) if isinstance(r, dict) and r.get("title_en")}

# ---------------------------------------------------------------- public API
def translate_many(items, budget_s=240, use_gemini=True):
    """items: [{"key","title","summary","lang"}]. Returns {key: {"title","summary","lang","engine"}} for translated items;
    items whose text turns out to be English come back with engine 'none'. Untranslatable items (all engines down) are omitted."""
    out, todo, t0 = {}, [], time.time()
    for it in items:
        ck = _key(it["title"], it.get("summary"))
        with LOCK: hit = CACHE_D.get(ck)
        if hit: out[it["key"]] = dict(hit, cached=True)
        else: todo.append(dict(it, _ck=ck))
    def put(it, title, summary, lang, engine):
        rec = {"title": title.strip(), "summary": (summary or "").strip(), "lang": lang, "engine": engine, "ts": time.time()}
        with LOCK: CACHE_D[it["_ck"]] = rec
        out[it["key"]] = rec
    # 1) Gemini, small separate budget
    if todo and use_gemini and GEMINI_PER_CYCLE and _gemini_ok():
        pool = todo[:GEMINI_PER_CYCLE]; done = set()
        for i in range(0, len(pool), GEMINI_BATCH):
            if not _gemini_ok() or time.time() - t0 > budget_s: break
            batch = pool[i:i + GEMINI_BATCH]
            try: rows = _gemini_batch(batch)
            except Exception: break
            for it in batch:
                r = rows.get(str(it["key"]))
                if r and str(r.get("lang") or "").lower().startswith("en"):
                    put(it, it["title"], it.get("summary") or "", "en", "none"); done.add(it["key"])
                elif r:
                    put(it, str(r["title_en"]), str(r.get("summary_en") or ""), str(r.get("lang") or it.get("lang") or "xx")[:5], "gemini"); done.add(it["key"])
        GEM["items"] += len(done); todo = [it for it in todo if it["key"] not in done]
    # 2) keyless chain, with its own rate limits and back-off
    for it in todo:
        if time.time() - t0 > budget_s: break
        try:
            title, summary = it["title"], (it.get("summary") or "")
            if summary and summary.strip() != title.strip():
                joined, dl, eng = _free_translate(title + "\n\n" + summary[:900], it.get("lang") or "xx")
                parts = re.split(r"\n\s*\n", joined.strip(), maxsplit=1)
                if len(parts) == 2: t_en, s_en = parts
                else:
                    t_en, s_en = joined.split("\n", 1)[0], ""
                    s_en = joined if len(joined) > len(t_en) + 5 else ""
            else:
                t_en, dl, eng = _free_translate(title, it.get("lang") or "xx"); s_en = ""
            if dl == "en":
                put(it, title, summary, "en", "none")
            else:
                put(it, t_en, s_en, dl, eng)
        except Exception:
            continue
    if out: save()
    return out

def label(engine): return LABEL.get(engine, engine)

def stats():
    with LOCK:
        return {"cache_size": len(CACHE_D), "gemini": {"calls_today": GEM["calls"], "daily_cap": GEMINI_DAILY, "per_cycle": GEMINI_PER_CYCLE,
                "cooling_down_min": max(0, round((GEM["cool"] - time.time()) / 60)), "items": GEM["items"]},
                "engines": {k: {"used": v["used"], "failed": v["fail"], "backoff_s": max(0, round(v["next_ok"] - time.time())), "error": v["error"]} for k, v in ENG.items()}}

def start(**deps):
    _deps.update(deps); load()
