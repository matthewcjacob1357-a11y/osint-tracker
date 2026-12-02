"""Social sources + authenticity heuristics for OSINT Tracker (stdlib only).

Bluesky is the active social source:
  * Public AppView author feeds (unauthenticated getAuthorFeed / getProfiles) for a
    curated list of defense/aviation outlets and journalists.
  * Keyword search via the official app.bsky.feed.searchPosts endpoint (correct
    casing only). Unauthenticated search is often 403 from hosting IPs; if
    BSKY_HANDLE and BSKY_APP_PASSWORD are set, the app signs in and retries.
    No case-variant or other workarounds are used.

Reddit is dormant unless REDDIT_CLIENT_ID and REDDIT_CLIENT_SECRET are set
(OAuth only; anonymous attempts are not made automatically).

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


BSKY_API = "https://public.api.bsky.app/xrpc"
BSKY_AUTH_API = "https://bsky.social/xrpc"

# (handle, tier). outlet = news organisation's own account; journalist = named
# reporter on a curated list (identity not independently verified).
BSKY_ACCOUNTS = [
    ("twz.com", "outlet"), ("theaviationist.com", "outlet"),
    ("breakingdefense.com", "outlet"), ("usni.org", "outlet"),
    ("navalnews.com", "outlet"), ("taskandpurpose.com", "outlet"),
    ("defensenews.bsky.social", "outlet"), ("defenseone.bsky.social", "outlet"),
    ("starsandstripes.bsky.social", "outlet"),
    ("franticgoat.bsky.social", "journalist"), ("howardaltman.bsky.social", "journalist"),
    ("stephenlosey.bsky.social", "journalist"), ("bychrisgordon.bsky.social", "journalist"),
    ("beverstine.bsky.social", "journalist"),
]

# Official searchPosts queries (used only when unauthenticated search works, or
# when a Bluesky app password is configured).
BSKY_QUERIES = [
    "carrier strike group", "carrier group", "B-21 Raider", "NGAD F-47",
    "collaborative combat aircraft CCA", "hypersonic test", "mystery aircraft UAP",
    "Strait of Hormuz", "Taiwan Strait", "Red Sea Houthi",
    "military deployment", "prototype aircraft",
]

BSKY_KW = re.compile(
    r"\b(military|navy|naval|army|air force|airforce|missile|drone|fighter|bomber|jet|"
    r"carrier|destroyer|submarine|warship|strike|airstrike|deploy|pentagon|nato|iran|"
    r"israel|ukraine|russia|china|taiwan|hormuz|red sea|houthi|north korea|"
    r"b-21|f-47|f-35|f-22|ngad|cca|stealth|prototype|experimental|uap|ufo|aircraft|"
    r"oil|sanction|ceasefire|troops|war|hypersonic|raider|aviation|defense|defence)\b", re.I)

ACCOUNT_TIER = {h: t for h, t in BSKY_ACCOUNTS}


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

# ----------------------------------------------------------------- Bluesky --
def _bsky_item(post, tier=None, profiles=None):
    """Convert one Bluesky post view to an item dict, or None if unusable."""
    profiles = profiles or {}
    rec = post.get("record") or {}
    text = (rec.get("text") or "").strip()
    if not text:
        return None
    author = post.get("author") or {}
    handle = author.get("handle") or ""
    embed = post.get("embed") or {}
    media = embed.get("media") or {}
    ext = embed.get("external") or media.get("external") or {}
    imgs = [i.get("fullsize") for i in (embed.get("images") or media.get("images") or []) if i.get("fullsize")]
    link = ext.get("uri")
    if not link:
        for fc in rec.get("facets") or []:
            for ft in fc.get("features") or []:
                if ft.get("uri"):
                    link = ft["uri"]
                    break
    # indexedAt is when the network first saw the post; createdAt is author-supplied
    # and can be backdated, so recency uses indexedAt.
    indexed = parse_iso(post.get("indexedAt")) or parse_iso(rec.get("createdAt"))
    if not indexed:
        return None
    rkey = (post.get("uri") or "").rsplit("/", 1)[-1]
    if not rkey:
        return None
    prof = profiles.get(handle) or {}
    title = text.split("\n", 1)[0].strip()
    if len(title) > 170:
        title = title[:167].rstrip() + "..."
    if ext.get("title") and len(title) < 25:
        title = ext["title"]
    tier = tier or ACCOUNT_TIER.get(handle, "community")
    return {
        "title": title,
        "summary": (text + (" — " + ext["title"] if ext.get("title") and ext["title"] not in text else ""))[:900],
        "url": f"https://bsky.app/profile/{handle}/post/{rkey}",
        "source": f"@{handle} (Bluesky)",
        "published": indexed.astimezone(timezone.utc).isoformat(),
        "social": {
            "platform": "Bluesky", "handle": handle, "display": author.get("displayName") or handle,
            "tier": tier, "text": text[:1000], "link": link, "images": imgs[:2],
            "account": {
                "created": author.get("createdAt") or prof.get("createdAt"),
                "followers": prof.get("followersCount"),
                "domain_handle": bool(handle) and not handle.endswith((".bsky.social", ".brid.gy")),
                "verified": ((prof.get("verification") or author.get("verification") or {}).get("verifiedStatus") == "valid"),
            },
            "engagement": {"likes": post.get("likeCount"), "reposts": post.get("repostCount")},
            "trust": {"outlet": 2, "journalist": 1}.get(tier, 0),
        },
    }


def parse_bsky_feed(data, tier=None, profiles=None):
    """Convert a getAuthorFeed response to item dicts (originals only, no reposts)."""
    items = []
    for f in data.get("feed", []):
        if f.get("reason"):
            continue
        it = _bsky_item(f.get("post") or {}, tier, profiles)
        if it:
            items.append(it)
    return items


def parse_bsky_search(data, profiles=None):
    items = []
    for post in data.get("posts") or []:
        it = _bsky_item(post, None, profiles)
        if it:
            items.append(it)
    return items


class BlueskySession:
    """Optional authenticated session using a Bluesky app password (not the account password)."""

    def __init__(self, handle, app_password, ua):
        self.handle, self.app_password, self.ua = handle, app_password, ua
        self.token, self.exp = None, 0

    def _login(self):
        if self.token and time.time() < self.exp - 60:
            return
        body = json.dumps({"identifier": self.handle, "password": self.app_password}).encode()
        req = urllib.request.Request(
            BSKY_AUTH_API + "/com.atproto.server.createSession", data=body,
            headers={"User-Agent": self.ua, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=15) as r:
            j = json.loads(r.read().decode())
        self.token = j["accessJwt"]
        self.exp = time.time() + 10 * 60  # refresh often; tokens last longer but we do not persist them

    def headers(self, auth=False):
        h = {"User-Agent": self.ua, "Accept": "application/json"}
        if auth:
            self._login()
            h["Authorization"] = "Bearer " + self.token
        return h


def _bsky_get(path, params, ua, session=None, auth=False, timeout=15):
    url = BSKY_API + "/" + path + "?" + urllib.parse.urlencode(params)
    hdr = session.headers(auth=auth) if session else {"User-Agent": ua, "Accept": "application/json"}
    return _http_json(url, hdr, timeout=timeout)


def _topic_ok(it):
    text = (it.get("title") or "") + " " + ((it.get("social") or {}).get("text") or "")
    return bool(BSKY_KW.search(text))


def fetch_bluesky(ua, max_age_hours, handle=None, app_password=None, accounts=None,
                  queries=None, sleep=0.35, session=None):
    """Fetch recent Bluesky posts. Returns (items, status).

    Search uses only the official app.bsky.feed.searchPosts path. If that returns
    403/401 and app-password credentials are provided, search is retried with a
    session. Author feeds are always public and unauthenticated.
    """
    cutoff = datetime.now(timezone.utc) - timedelta(hours=max_age_hours)
    hdr = {"User-Agent": ua, "Accept": "application/json"}
    accounts = accounts or BSKY_ACCOUNTS
    queries = queries if queries is not None else BSKY_QUERIES
    if session is None and handle and app_password:
        session = BlueskySession(handle, app_password, ua)

    profiles = {}
    try:
        q = "&".join("actors=" + urllib.parse.quote(h) for h, _ in accounts[:25])
        for p in _http_json(f"{BSKY_API}/app.bsky.actor.getProfiles?{q}", hdr).get("profiles", []):
            profiles[p.get("handle")] = p
    except Exception:
        pass

    search_items, search_st = [], {"tried": False, "ok": False, "mode": None, "count": 0, "note": ""}
    if queries:
        search_st["tried"] = True
        def _run_search(auth):
            got, fail = [], []
            for q in queries:
                try:
                    data = _bsky_get("app.bsky.feed.searchPosts", {"q": q, "limit": 20, "sort": "latest"},
                                     ua, session, auth=auth)
                    for it in parse_bsky_search(data, profiles):
                        if parse_iso(it["published"]) >= cutoff and _topic_ok(it):
                            got.append(it)
                except urllib.error.HTTPError as e:
                    fail.append(f"HTTP {e.code}")
                    if e.code in (401, 403, 429):
                        raise
                except Exception as e:
                    fail.append(type(e).__name__)
                time.sleep(sleep)
            return got, fail
        try:
            got, fail = _run_search(auth=False)
            search_items, search_st["ok"] = got, True
            search_st["mode"] = "public"
            if fail:
                search_st["note"] = "issues: " + ", ".join(fail[:3])
        except urllib.error.HTTPError as e:
            if e.code in (401, 403) and session is not None:
                try:
                    got, fail = _run_search(auth=True)
                    search_items, search_st["ok"] = got, True
                    search_st["mode"] = "app-password"
                    if fail:
                        search_st["note"] = "issues: " + ", ".join(fail[:3])
                except Exception as e2:
                    kind = type(e2).__name__
                    code = getattr(e2, "code", "")
                    search_st["note"] = (f"Unauthenticated search HTTP {e.code}; signed-in search failed "
                                         f"({kind}{(' ' + str(code) if code else '')}). Check BSKY_HANDLE / BSKY_APP_PASSWORD.")
            elif e.code in (401, 403):
                search_st["mode"] = "blocked"
                search_st["note"] = (f"Unauthenticated searchPosts returned HTTP {e.code}. "
                                     "Set BSKY_HANDLE and BSKY_APP_PASSWORD (a Bluesky app password, not the account password) "
                                     "to enable keyword search. Curated author feeds still work without login.")
            else:
                search_st["note"] = f"searchPosts HTTP {e.code}"
        except Exception as e:
            search_st["note"] = f"search failed: {type(e).__name__}"
    search_st["count"] = len(search_items)

    feed_items, ok, fail = [], 0, []
    for acc, tier in accounts:
        try:
            data = _bsky_get("app.bsky.feed.getAuthorFeed",
                             {"actor": acc, "limit": 25, "filter": "posts_no_replies"}, ua)
            ok += 1
            for it in parse_bsky_feed(data, tier, profiles):
                if parse_iso(it["published"]) >= cutoff and _topic_ok(it):
                    feed_items.append(it)
        except Exception as e:
            code = getattr(e, "code", "")
            fail.append(f"{acc}: {type(e).__name__}{(' ' + str(code) if code else '')}")
        time.sleep(sleep)

    # newest first, unique by post URL
    seen, items = set(), []
    for it in sorted(search_items + feed_items, key=lambda x: x["published"], reverse=True):
        if it["url"] in seen:
            continue
        seen.add(it["url"])
        items.append(it)

    note_parts = [f"author feeds {ok}/{len(accounts)} accounts, {len(feed_items)} posts"]
    if search_st["tried"]:
        if search_st["ok"]:
            note_parts.append(f"search ({search_st['mode']}) {search_st['count']} posts")
        else:
            note_parts.append("search unavailable: " + (search_st["note"] or "failed"))
    if fail:
        note_parts.append("feed issues: " + ", ".join(fail[:3]))
    status = {
        "enabled": True, "ok": ok > 0 or search_st["ok"], "accounts_ok": ok,
        "accounts_failed": len(fail), "count": len(items),
        "search": search_st, "note": "; ".join(note_parts),
    }
    return items, status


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
    +  Bluesky outlet account (+2), domain-verified handle (+1), official verification (+1),
       curated journalist (+1), Reddit subreddit standards ±1, account >90 days (+1),
       community followers >=1000 (+1) or <20 (-1)
    +  Gemini text review: plausible +1, suspect -2
    -  account <7 days old (-2), sensational/AI-text flags (via suspect)
    -  image: model flags likely AI/manipulated (-3 high, -1 medium),
       same image file seen earlier in this app (-1; -3 and "recycled" if >=7 days earlier)
    Label: likely_fake only on HARD evidence (recycled image >=7 days old, or
    vision model high-confidence AI/manipulation plus no corroboration);
    likely_credible needs score >=3, no 'suspect' text review, AND (outlet corroboration,
    or an outlet-tier Bluesky account that links to its site or has a plausible text review,
    or an outlet link plus a 'plausible' text review); everything else is "unverified".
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

    platform = soc.get("platform") or ("Reddit" if soc.get("subreddit") else "social")
    tier = soc.get("tier")
    if tier == "outlet":
        score += 2
        reasons.append("Posted by a news organisation's own account (curated list).")
        if acct.get("domain_handle"):
            score += 1
            reasons.append("Account handle is the outlet's own web domain (domain-verified identity).")
        if acct.get("verified"):
            score += 1
            reasons.append("Bluesky lists this account as verified.")
    elif tier == "journalist":
        score += 1
        reasons.append("Named reporter's account from a curated list (identity not independently verified).")
        if acct.get("verified"):
            score += 1
            reasons.append("Bluesky lists this account as verified.")
    else:
        t = soc.get("trust", 0)
        if t and soc.get("subreddit"):
            score += t
            reasons.append("r/%s has %s sourcing standards." % (soc.get("subreddit"), "stricter" if t > 0 else "looser"))
        reasons.append(f"{platform} community/anonymous account; treated as a rumor until corroborated.")
        if acct.get("verified"):
            score += 1
            reasons.append("Bluesky lists this account as verified.")

    created = parse_iso(acct.get("created"))
    if created:
        age = (now - created).days
        if age < 7:
            score -= 2
            reasons.append(f"Account is only {age} day(s) old.")
        elif age > 90 and tier != "outlet":
            score += 1
            reasons.append(f"Established account (~{age} days old).")
    fol = acct.get("followers")
    if isinstance(fol, int):
        if fol >= 1000 and tier == "community":
            score += 1
            reasons.append(f"Account has {fol:,} followers (popularity is not the same as reliability).")
        elif fol < 20 and tier == "community":
            score -= 1
            reasons.append(f"Very small account ({fol} followers).")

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
    elif score >= 3 and text_state != "suspect" and (
            n >= 1
            or (tier == "outlet" and (corro.get("link_outlet") or text_state == "plausible"))
            or (corro.get("link_outlet") and text_state == "plausible")):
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
