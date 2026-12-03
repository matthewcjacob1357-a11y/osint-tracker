"""Free, offline geocoder for low-trust items: GeoNames cities (data/gazetteer.json, CC BY 4.0) plus country centroids.

Inputs: free text (title + summary + original) and optionally the places Gemini extracted in the existing tagging pass
(`ai_places`: [{"name","kind":"city|region|country","country":"UA"}]). Gemini only NAMES places; coordinates always come
from the gazetteer, so a quota outage just means the text matcher runs alone. Returns None unless the location is
confident. City matches are exact; region and country matches are flagged approximate.
"""
import json, os, re

ROOT = os.path.dirname(os.path.abspath(__file__))
_G = {"ready": False}

LOCATIVE = re.compile(r"(?:\b(?:in|near|at|on|over|around|outside|toward|towards|into|from|inside|across|of|to|hit|struck|strikes?|attack(?:s|ed)? on)\s+|\bnear\s+the\s+|\bsouth of |\bnorth of |\beast of |\bwest of )$", re.I)
# capitals that are also used as "the government of ..." in headlines: only trust them after a locative word
ACTOR_CAPITALS = {"moscow", "washington", "beijing", "tehran", "kyiv", "kiev", "brussels", "london", "paris", "berlin", "ankara",
                  "jerusalem", "damascus", "riyadh", "pyongyang", "seoul", "taipei", "tokyo", "new delhi", "islamabad", "warsaw", "minsk"}
AMBIGUOUS = {"mobile", "reading", "nice", "orange", "victoria", "phoenix", "salem", "hope", "normal", "chelsea", "union", "center", "central",
              "alliance", "independence", "mission", "bar", "bath", "bonn", "turkey", "jordan", "georgia", "chad", "niger", "mali", "guinea",
              "panama", "israel", "lebanon", "syria", "iran", "iraq", "china", "russia", "ukraine", "india", "cuba", "peru", "kuwait",
              "japan", "korea", "taiwan", "egypt", "libya", "sudan", "yemen", "oman", "qatar", "armenia", "belarus", "poland", "serbia",
              "san marino", "monaco", "luxembourg", "singapore", "hong kong", "djibouti", "kuwait city", "holland",
              "march", "may", "june", "august", "sale", "mars", "sun", "king", "prince", "jackson", "jordan valley", "washington post", "alaska", "hawaii", "texas", "florida", "california", "crimea", "donbas",
              "kherson oblast", "atlantic", "pacific", "baltic", "black sea", "red sea", "persian gulf", "mediterranean", "nato", "pentagon", "kremlin", "white house", "europe", "asia", "africa", "middle east", "balkans", "caucasus", "arctic"}
COUNTRY_ALIASES = {"US": ["united states", "u.s.", "usa", "america"], "RU": ["russian federation"], "GB": ["britain", "uk", "u.k."],
                   "PS": ["palestine", "gaza strip", "gaza", "west bank"], "KP": ["dprk", "north korea"], "KR": ["south korea"],
                   "CD": ["dr congo", "drc"], "CZ": ["czechia"], "TR": ["turkiye", "türkiye"], "IR": ["iran"], "UA": ["ukraine"]}
CASE_ENDINGS = {"а", "у", "е", "и", "і", "ю", "ї", "є", "я", "ом", "ем", "ов", "ом", "ам", "ах", "ях", "ою", "ею", "ові", "еві", "ами", "ами", "ой", "ей", "ого", "ий"}
EXONYMS = {"kiev": "kyiv", "kharkov": "kharkiv", "odessa": "odesa", "nikolaev": "mykolayiv", "mykolaiv": "mykolayiv", "lvov": "lviv", "dnepropetrovsk": "dnipro",
            "dnipropetrovsk": "dnipro", "zaporozhye": "zaporizhzhya", "zaporizhzhia": "zaporizhzhya", "zaporozhe": "zaporizhzhya", "artemovsk": "bakhmut", "avdeevka": "avdiivka",
            "chernigov": "chernihiv", "poltava": "poltava", "sevastopol": "sevastopol", "khan younis": "khan yunis", "khan yunis": "khan yunis", "hodeidah": "al hudaydah",
            "hudaydah": "al hudaydah", "sanaa": "sanaa", "bethlehem": "bethlehem", "mosul": "mosul", "tripoli": "tripoli", "peking": "beijing",
            "teheran": "tehran", "damascus": "damascus", "aleppo": "aleppo", "kherson": "kherson", "kramatorsk": "kramatorsk", "slavyansk": "sloviansk", "slovyansk": "sloviansk"}
FUNCTION_WORDS = {"the", "this", "that", "these", "those", "there", "here", "after", "before", "when", "with", "from", "into", "over", "under", "about", "south", "north", "east", "west", "new", "old", "great", "big", "high", "low", "red", "blue", "black", "white", "green", "first", "last", "next"}
CYR_REGION = set("UA RU BY MD GE AM AZ KZ UZ KG TJ TM BG RS LV LT EE PL SY IR IQ IL LB TR".split())
DATELINE = re.compile(r"(?:^|(?<=[.!?]\s)|(?<=\.\s))[A-Z][\w'’ \-]{2,24},\s+(?:[A-Z][A-Za-z]{1,8}(?:\s+[A-Z][a-z]+)?)\s+[–—-]\s+")
CYR_STOP = {"украина", "россия", "москва"}

def _load():
    if _G["ready"]: return
    places = json.load(open(os.path.join(ROOT, "data", "gazetteer.json"), encoding="utf-8"))
    idx, stems = {}, {}
    for i, (nm, lat, lon, cc, pop, alts) in enumerate(places):
        for n in {nm, *alts}:
            k = n.lower()
            idx.setdefault(k, []).append(i)
            if re.search(r"[а-яіїєґё]", k) and len(k) >= 5:
                st = k[:-1] if k[-1] in "аеиіоуыьйюяїє" else k
                if len(st) >= 4: stems.setdefault(st, []).append(i)
    for v in list(idx.values()) + list(stems.values()): v.sort(key=lambda i: -places[i][4])
    c = json.load(open(os.path.join(ROOT, "data", "risk_countries.json")))["countries"]
    cn, byiso2 = {}, {}
    for iso3, d in c.items():
        byiso2[d["iso2"]] = {"iso3": iso3, "name": d["name"], "lat": d["centroid"][0], "lon": d["centroid"][1]}
        cn.setdefault(d["name"].lower(), d["iso2"])
    for cc, al in COUNTRY_ALIASES.items():
        for a in al: cn[a] = cc
    # West Bank is the Palestine entry in the risk table; Israel stays Israel
    cn["west bank"] = "PS"
    _G.update(places=places, idx=idx, stems=stems, byiso2=byiso2, cn=cn, ready=True,
              cn_re=re.compile(r"(?<![\w])(" + "|".join(sorted((re.escape(k) for k in cn), key=len, reverse=True)) + r")(?![\w])", re.I))

def countries_in(text):
    _load()
    return {_G["cn"][m.group(1).lower()] for m in _G["cn_re"].finditer(text)}

def _pick(cands, cc=None):
    pl = _G["places"]
    if cc:
        same = [i for i in cands if pl[i][3] == cc]
        if same: return same[0]
        return None
    return cands[0] if cands else None

def _city(i, how, approx=False, precision="city"):
    nm, lat, lon, cc, pop, _ = _G["places"][i]
    return {"lat": lat, "lon": lon, "name": f"{nm}, {cc}", "cc": cc, "precision": precision, "approx": approx, "basis": how, "pop": pop}

def _country(cc, how):
    c = _G["byiso2"].get(cc)
    if not c: return None
    return {"lat": c["lat"], "lon": c["lon"], "name": c["name"], "cc": cc, "precision": "country", "approx": True, "basis": how}

def from_ai(places):
    """Resolve places Gemini named; coordinates come from the gazetteer."""
    _load()
    for p in places or []:
        name = str(p.get("name") or "").strip().lower(); cc = str(p.get("country") or "").upper()[:2] or None
        kind = p.get("kind") or "city"
        if kind == "country" or not name:
            cc2 = cc or _G["cn"].get(name)
            r = _country(cc2, "gemini place + country centroid") if cc2 else None
            if r: return r
            continue
        base = re.sub(r"\s+(oblast|region|province|governorate|district|krai|republic)$", "", name)
        for key in (name, base):
            i = _pick(_G["idx"].get(key, []), cc)
            if i is None and not cc and len(_G["idx"].get(key, [])) == 1: i = _G["idx"][key][0]
            if i is not None:
                r = _city(i, "gemini place + gazetteer", approx=(kind == "region"), precision="region" if kind == "region" else "city")
                if kind == "region": r["name"] += " (region)"
                return r
        if cc:
            r = _country(cc, "gemini country + centroid")
            if r: return r
    return None

def from_text(text, hint_cc=None):
    """Find the best confident place in free text. Returns None if nothing passes the confidence rules."""
    _load()
    text = DATELINE.sub(". ", text)   # "Tehran, IRNA – ..." is where the agency filed, not where it happened
    ctn = countries_in(text)
    ctx = next(iter(ctn)) if len(ctn) == 1 else hint_cc
    cands = []
    # Latin: runs of capitalised words (1-3), longest match first
    for m in re.finditer(r"(?<![\w])([A-Z][\w'’\-]*(?:\s+(?:[A-Z][\w'’\-]*|of|el|al|de|la))*)", text):
        words = m.group(1).split()
        start = m.start(1)
        for n in range(min(3, len(words)), 0, -1):
            ph = " ".join(words[:n]); k = ph.lower().replace("’", "'")
            if k in EXONYMS and not (k == "odessa" and ctx == "US"): k = EXONYMS[k]
            if k in AMBIGUOUS or k in FUNCTION_WORDS or len(k) < 4 or k not in _G["idx"]: continue
            if ph.isupper(): continue   # acronyms (IRNA, TASS, NATO) are not places
            ids = _G["idx"][k]
            i = ids[0]
            if ctx:
                j = _pick(ids, ctx)
                if j is not None and _G["places"][j][4] * 10 >= _G["places"][i][4]: i = j   # context only breaks near-ties
            pop = _G["places"][i][4]; cc = _G["places"][i][3]
            if k not in (_G["places"][i][0].lower(), _G["places"][i][5][0].lower()) and pop < 250000: break   # alternate spellings only for big cities (Kiev, Odessa)
            prefix = text[max(0, start - 28):start]
            loc = bool(LOCATIVE.search(prefix))
            if k in ACTOR_CAPITALS and not loc: break
            if not (pop >= 50000 or (ctx and cc == ctx)): break
            cands.append((start, loc, i, "text match + gazetteer", ph)); break
    # Cyrillic words (exact name, then declension stem)
    for m in re.finditer(r"[А-Яа-яІіЇїЄєҐґЁё][А-Яа-яІіЇїЄєҐґЁё'’\-]{3,}", text):
        if not m.group(0)[0].isupper(): continue   # place names are capitalised; "шахты" (mines) is not Shakhty
        w = m.group(0).lower()
        if w in CYR_STOP: continue
        ids = _G["idx"].get(w)
        if not ids:
            for cut in (1, 2, 3):
                st = w[:len(w) - cut]
                if len(st) >= 4 and st in _G["stems"] and w[len(st):] in CASE_ENDINGS and (len(st) >= 5 or (ctx and _G["places"][_G["stems"][st][0]][3] == ctx)):
                    ids = _G["stems"][st]; break
        if not ids: continue
        i = _pick(ids, ctx) if ctx else None
        if i is None:  # Cyrillic text is mostly about the post-Soviet space and the Middle East: prefer those places over namesakes elsewhere
            i = next((j for j in ids if _G["places"][j][3] in CYR_REGION), None)
        if i is None: i = ids[0] if _G["places"][ids[0]][4] >= 200000 else None
        if i is None: continue
        pop, cc = _G["places"][i][4], _G["places"][i][3]
        if pop < 30000 and not (ctx and cc == ctx): continue
        if _G["places"][i][0].lower() in ACTOR_CAPITALS: continue
        cands.append((m.start(), True, i, "original-language match + gazetteer", m.group(0)))
    if len({c[2] for c in cands}) >= 4: return None   # digests and roundups name too many places to pin one
    if cands:
        cands.sort(key=lambda c: (not c[1], c[0]))
        r = _city(cands[0][2], cands[0][3]); r["match"] = cands[0][4]; return r
    if len(ctn) == 1:
        return _country(next(iter(ctn)), "country named in text + centroid")
    return None

def geocode(text, ai_places=None, hint_cc=None):
    return from_ai(ai_places) or from_text(text, hint_cc)
