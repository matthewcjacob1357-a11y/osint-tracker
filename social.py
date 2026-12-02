"""Reddit ingestion + authenticity heuristics for OSINT Tracker (stdlib only).

Reddit is the only social source. Two access modes:
  * OAuth (preferred): official API, client-credentials, needs REDDIT_CLIENT_ID/SECRET
    (Reddit requires approval for API access).
  * Anonymous public JSON (fallback): gentle, descriptive User-Agent, stops at the
    first 403/429 and backs off for an hour. Reddit blocks many hosting IPs, so
    this may not work from every host; the app reports per-source status honestly.
No attempt is made to evade Reddit's blocks.

Authenticity check = HEURISTIC scoring, never proof. See score_authenticity().
"""
import base64
import html
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone, timedelta

# (subreddit, trust -1/0/+1, mode) mode: all = every post, kw = keyword filtered
REDDIT_SUBS = [
    ("CredibleDefense", 1, "all"), ("LessCredibleDefence", -1, "all"),
    ("aviation", 0, "kw"), ("UAP", -1, "kw"), ("geopolitics", 0, "all"),
    ("OSINT", -1, "kw"), ("navy", 0, "kw"), ("airforce", 0, "kw"),
    ("worldnews", 0, "kw"),
]
REDDIT_KW = re.compile(
    r"\b(military|navy|naval|army|air force|airforce|missile|drone|fighter|bomber|jet|"
    r"carrier|destroyer|submarine|warship|strike|airstrike|deploy|pentagon|nato|iran|"
    r"israel|ukraine|russia|china|taiwan|hormuz|red sea|houthi|north korea|"
    r"b-21|f-47|f-35|f-22|stealth|prototype|experimental|uap|ufo|aircraft|"
    r"oil|sanction|ceasefire|troops|war)\b", re.I)

# Hosts treated as established news outlets when a social post links to them.
KNOWN_OUTLETS = {
    "reuters.com", "apnews.com", "bbc.com", "bbc.co.uk", "nytimes.com", "washingtonpost.com",
    "wsj.com", "ft.com", "bloomberg.com", "cnn.com", "aljazeera.com", "theguardian.com",
    "twz.com", "thedrive.com", "defensenews.com", "breakingdefense.com", "defenseone.com",
    "usni.org", "navalnews.com", "janes.com", "aviationweek.com", "flightglobal.com",
    "theaviationist.com", "taskandpurpose.com", "stripes.com", "airandspaceforces.com",
    "defense.gov", "war.gov", "navy.mil", "af.mil", "army.mil", "centcom.mil", "nato.int",
    "militarytimes.com", "timesofisrael.com", "kyivindependent.com", "npr.org", "politico.com",
    "axios.com", "cbsnews.com", "nbcnews.com", "abcnews.go.com", "france24.com", "dw.com",
}

_STOP = set("""the a an of to in on at for and or with by from as is are was were be been it its this that
these those after over into new says said reports report amid about up out more than has have had will
would could can not but they their there what when which who how also just now still being near off""".split())
_GENERIC = set("""navy military army force forces pentagon trump president american united states war
strike strikes attack attacks news official officials says air us u.s. government carrier group groups ship ships
fleet jet jets missile missiles drone drones aircraft base bases region troops conflict heading enter enters
amid tensions deploy deploys deployed deployment sea ocean fighter fighters submarine submarines destroyer
destroyers report reported reportedly spike major say""".split())
_DESIG = re.compile(r"^[a-z]{1,3}-?\d{1,3}[a-z]?$")


def parse_iso(s):
    if not s:
        return None
    try:
        s = s.strip().replace("Z", "+00:00")
        m = re.match(r"^(.*?T\d\d:\d\d:\d\d)(\.\d+)?(.*)$", s)
        if m:  # trim >6-digit fractions that fromisoformat rejects
            frac = (m.group(2) or "")[:7]
            s = m.group(1) + frac + m.group(3)
        d = datetime.fromisoformat(s)
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except Exception:
        return None


def host_of(url):
    try:
        return urllib.parse.urlparse(url).netloc.lower().removeprefix("www.")
    except Exception:
        return ""


def is_known_outlet(url):
    h = host_of(url)
    return any(h == o or h.endswith("." + o) for o in KNOWN_OUTLETS)


def _http_json(url, headers, data=None, timeout=15):
    req = urllib.request.Request(url, headers=headers, data=data)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


# ------------------------------------------------------------------ Reddit --
def parse_reddit_listing(data, sub, trust=0, mode="all"):
    items = []
    for ch in ((data or {}).get("data") or {}).get("children", []):
        d = ch.get("data") or {}
        if d.get("stickied") or d.get("over_18") or d.get("removed_by_category"):
            continue
        title = html.unescape(d.get("title") or "").strip()
        body = html.unescape(d.get("selftext") or "").strip()
        if not title or body in ("[removed]", "[deleted]"):
            continue
        if mode == "kw" and not REDDIT_KW.search(title + " " + body[:300]):
            continue
        created = d.get("created_utc")
        if not created:
            continue
        pub = datetime.fromtimestamp(float(created), tz=timezone.utc)
        link = d.get("url_overridden_by_dest") or d.get("url")
        if d.get("is_self") or (link and host_of(link).endswith(("reddit.com", "redd.it"))):
            link_out = None
        else:
            link_out = link
        imgs = []
        if d.get("post_hint") == "image" and d.get("url"):
            imgs.append(html.unescape(d["url"]))
        else:
            for im in ((d.get("preview") or {}).get("images") or [])[:1]:
                u = (im.get("source") or {}).get("url")
                if u:
                    imgs.append(html.unescape(u))
        text = (title + ("\n" + body if body else ""))[:1000]
        items.append({
            "title": title[:200],
            "summary": (body[:600] or title),
            "url": "https://www.reddit.com" + (d.get("permalink") or ""),
            "source": f"r/{sub} (Reddit)",
            "published": pub.isoformat(),
            "social": {
                "platform": "Reddit", "handle": "u/" + (d.get("author") or "[deleted]"), "display": d.get("author"),
                "subreddit": sub, "tier": "community", "text": text, "link": link_out, "images": imgs[:1],
                "account": {"created": None, "karma": None, "author_name": d.get("author")},
                "engagement": {"score": d.get("score"), "comments": d.get("num_comments"), "ratio": d.get("upvote_ratio")},
                "trust": trust,
            },
        })
    return items


class RedditClient:
    """Minimal OAuth2 client-credentials client for Reddit's official API."""

    def __init__(self, cid, secret, ua):
        self.cid, self.secret, self.ua = cid, secret, ua
        self.token, self.exp = None, 0
        self.remaining = None

    def _auth(self):
        if self.token and time.time() < self.exp - 60:
            return
        basic = base64.b64encode(f"{self.cid}:{self.secret}".encode()).decode()
        req = urllib.request.Request(
            "https://www.reddit.com/api/v1/access_token",
            data=urllib.parse.urlencode({"grant_type": "client_credentials"}).encode(),
            headers={"User-Agent": self.ua, "Authorization": "Basic " + basic})
        with urllib.request.urlopen(req, timeout=15) as r:
            j = json.loads(r.read().decode())
        self.token = j["access_token"]
        self.exp = time.time() + int(j.get("expires_in", 3600))

    def get(self, path, params=None):
        self._auth()
        url = "https://oauth.reddit.com" + path + "?" + urllib.parse.urlencode(dict(params or {}, raw_json=1))
        req = urllib.request.Request(url, headers={"User-Agent": self.ua, "Authorization": "Bearer " + self.token})
        with urllib.request.urlopen(req, timeout=15) as r:
            rem = r.headers.get("X-Ratelimit-Remaining")
            self.remaining = float(rem) if rem else None
            return json.loads(r.read().decode())


class AnonRedditClient:
    """Unauthenticated public JSON reads (www.reddit.com/r/<sub>/new.json)."""

    def __init__(self, ua):
        self.ua, self.remaining = ua, None

    def get(self, path, params=None):
        url = "https://www.reddit.com" + path + ".json?" + urllib.parse.urlencode(dict(params or {}, raw_json=1))
        req = urllib.request.Request(url, headers={"User-Agent": self.ua, "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=15) as r:
            rem = r.headers.get("X-Ratelimit-Remaining")
            self.remaining = float(rem) if rem else None
            return json.loads(r.read().decode())


def fetch_reddit(cid, secret, ua, max_age_hours, subs=None, limit=25, sleep=2.0, client=None):
    """Fetch new posts from the configured subreddits. Returns (items, status)."""
    mode = "oauth" if (cid and secret) else "anonymous"
    if client is None:
        client = RedditClient(cid, secret, ua) if mode == "oauth" else AnonRedditClient(ua)
    cutoff = datetime.now(timezone.utc) - timedelta(hours=max_age_hours)
    items, ok, fail, blocked = [], 0, [], False
    for sub, trust, kind in (subs or REDDIT_SUBS):
        if client.remaining is not None and client.remaining < 5:
            fail.append(f"{sub}: rate-limit budget used")
            break
        try:
            data = client.get(f"/r/{sub}/new", {"limit": limit})
            ok += 1
            for it in parse_reddit_listing(data, sub, trust, kind):
                if parse_iso(it["published"]) >= cutoff:
                    items.append(it)
        except urllib.error.HTTPError as e:
            fail.append(f"{sub}: HTTP {e.code}")
            if e.code in (401, 403, 429):  # blocked or throttled: stop, do not retry or work around
                blocked = True
                break
        except Exception as e:
            fail.append(f"{sub}: {type(e).__name__}")
        time.sleep(sleep)
    note = f"Reddit {'official API (OAuth)' if mode == 'oauth' else 'public JSON, anonymous'}"
    if fail:
        note += f"; issues: {', '.join(fail[:3])}"
    if blocked and mode == "anonymous":
        note += (". Reddit blocks anonymous requests from many hosting IPs; set REDDIT_CLIENT_ID / "
                 "REDDIT_CLIENT_SECRET (approved API app) to enable this source.")
    return items, {"enabled": True, "mode": mode, "ok": ok > 0, "blocked": blocked, "subs_ok": ok,
                   "subs_failed": len(fail), "count": len(items), "note": note}


# --------------------------------------------------------- text similarity --
def tokens(text):
    out = set()
    for w in re.findall(r"[a-z0-9][a-z0-9\-\.]*[a-z0-9]|[a-z0-9]", (text or "").lower()):
        w = w.strip(".-")
        if not w or w in _STOP:
            continue
        if len(w) > 4 and w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]
        if len(w) >= 4 or _DESIG.match(w):
            out.add(w)
    return out


def similar(a, b):
    """Two token sets describe the same story: >=3 distinctive shared tokens (or 2 plus a high overlap / aircraft designator)."""
    inter = a & b
    if len(inter) < 3:
        return False
    distinct = {t for t in inter if t not in _GENERIC}
    if len(distinct) < 2:
        return False
    desig = {t for t in distinct if _DESIG.match(t)}
    ratio = len(inter) / max(1, min(len(a), len(b)))
    return len(distinct) >= 3 or (len(distinct) >= 2 and (ratio >= 0.5 or bool(desig)))


def corroborate(ev, mainstream, hours=12):
    """Find non-social events about the same story within +-hours of this post."""
    soc = ev.get("social") or {}
    t = tokens(ev.get("title", "") + " " + soc.get("text", ""))
    pub = parse_iso(ev.get("published"))
    link = soc.get("link")
    matches, seen_src = [], set()
    for m in mainstream:
        if m.get("id") == ev.get("id") or m.get("social"):
            continue
        mp = parse_iso(m.get("published"))
        if not (pub and mp) or abs((pub - mp).total_seconds()) > hours * 3600:
            continue
        same_link = bool(link) and host_of(link) == host_of(m.get("url", "")) and link.rstrip("/") == (m.get("url") or "").rstrip("/")
        if same_link or similar(t, tokens(m.get("title", "") + " " + (m.get("summary") or ""))):
            src = m.get("source", "")
            if src in seen_src:
                continue
            seen_src.add(src)
            matches.append({"source": src, "title": m.get("title", "")[:140], "url": m.get("url"),
                            "hours_apart": round(abs((pub - mp).total_seconds()) / 3600, 1)})
    return {"sources": len(matches), "matches": matches[:4],
            "link_outlet": bool(link) and is_known_outlet(link), "link_host": host_of(link) if link else None}


# ------------------------------------------------------------------ scoring --
LABEL_TEXT = {"likely_credible": "Likely credible", "unverified": "Unverified",
              "likely_fake": "Likely fake or recycled"}


def score_authenticity(ev, corro, now=None):
    """Return a verification dict. HEURISTIC: a score of signals, not proof.

    +  corroborated by >=2 independent outlets within the window .......... +3
    +  corroborated by 1 outlet, or links to a known outlet ................ +2
    +  subreddit sourcing standards (+1 strict, -1 loose), account >90 days (+1, OAuth only)
    +  Gemini text review: plausible +1, suspect -2
    -  account <7 days old (-2), sensational/AI-text flags (via suspect)
    -  image: model flags likely AI/manipulated (-3 high, -1 medium),
       same image file seen earlier in this app (-1; -3 and "recycled" if >=7 days earlier)
    Label: likely_fake only on HARD evidence (recycled image >=7 days old, or
    vision model high-confidence AI/manipulation plus no corroboration);
    likely_credible needs score >=3, no 'suspect' text review, AND (outlet corroboration, or an outlet link plus a 'plausible' text review); everything else is "unverified".
    """
    now = now or datetime.now(timezone.utc)
    soc = ev.get("social") or {}
    acct = soc.get("account") or {}
    reasons, score = [], 0
    hard_fake = []

    n = corro.get("sources", 0)
    if n >= 2:
        score += 3
        reasons.append(f"Corroborated: {n} independent outlets reported the same story within the window "
                       f"({', '.join(m['source'] for m in corro['matches'][:3])}).")
    elif n == 1:
        score += 2
        reasons.append(f"Partly corroborated: one outlet reported a matching story ({corro['matches'][0]['source']}).")
    elif corro.get("link_outlet"):
        score += 2
        reasons.append(f"Links to an established outlet ({corro.get('link_host')}); the claim is only as reliable as that article, and the post title may not match it.")
    else:
        reasons.append("No mainstream outlet in this app's feeds has reported a matching story yet.")

    tier = soc.get("tier")
    t = soc.get("trust", 0)
    if t:
        score += t
        reasons.append("r/%s has %s sourcing standards." % (soc.get("subreddit"), "stricter" if t > 0 else "looser"))
    reasons.append("Anonymous Reddit account; treated as a rumor until corroborated.")

    created = parse_iso(acct.get("created"))
    if created:
        age = (now - created).days
        if age < 7:
            score -= 2
            reasons.append(f"Account is only {age} day(s) old.")
        elif age > 90:
            score += 1
            reasons.append(f"Established account (~{age} days old).")

    txt = ev.get("ai_text")
    text_state = "not_run"
    if txt:
        text_state = txt.get("verdict", "unverified")
        flags = "; ".join(txt.get("flags") or [])
        if text_state == "plausible":
            score += 1
            reasons.append("Text review: plausible, no red flags." + (f" ({flags})" if flags else ""))
        elif text_state == "suspect":
            score -= 2
            reasons.append("Text review: suspect — " + (flags or "sensational or inconsistent claims") + ".")
        else:
            reasons.append("Text review: could not judge" + (f" ({flags})" if flags else "") + ".")

    img = ev.get("image_check")
    img_state = "no_image" if not soc.get("images") else "not_checked"
    if img:
        rec = img.get("recycled")
        if rec:
            if rec.get("days", 0) >= 7:
                score -= 3
                img_state = "recycled"
                hard_fake.append("recycled")
                reasons.append(f"Same image file was already posted {rec['days']} days ago (by {rec.get('author') or 'another account'}) — possibly old footage presented as new.")
            else:
                score -= 1
                img_state = "reused"
                reasons.append(f"Same image file also appeared earlier in another post ({rec.get('hours', 0)}h earlier); may be a shared press photo.")
        if img.get("checked"):
            lk = img.get("ai_likelihood")
            obs = "; ".join((img.get("observations") or [])[:2])
            if lk == "high":
                score -= 3
                img_state = "ai_high"
                reasons.append("Image review: strong signs of AI generation or editing" + (f" ({obs})" if obs else "") + ".")
                if n == 0:
                    hard_fake.append("ai_image")
            elif lk == "medium":
                score -= 1
                img_state = img_state if img_state in ("recycled", "reused") else "ai_medium"
                reasons.append("Image review: some possible AI/editing artifacts" + (f" ({obs})" if obs else "") + ".")
            elif lk == "low":
                img_state = img_state if img_state in ("recycled", "reused") else "ok"
                reasons.append("Image review: no obvious AI artifacts (this does not prove it is genuine or current).")
        elif img_state == "not_checked":
            reasons.append("Attached image was not machine-checked this cycle.")

    if hard_fake:
        label = "likely_fake"
    elif score >= 3 and text_state != "suspect" and (n >= 1 or (corro.get("link_outlet") and text_state == "plausible")):
        label = "likely_credible"
    else:
        label = "unverified"
    return {
        "label": label, "label_text": LABEL_TEXT[label], "score": score, "reasons": reasons,
        "checks": {"corroboration": n, "link_outlet": corro.get("link_outlet", False), "matches": corro.get("matches", []),
                   "text_review": text_state, "image": img_state, "account_tier": tier},
        "heuristic": True, "checked_at": now.isoformat(),
        "disclaimer": "Heuristic signals only — not proof of authenticity or fakery.",
    }
