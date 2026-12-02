"""Offline tests for the social/authenticity pipeline. Run: python3 tests/test_social.py"""
import os, sys, time, json, urllib.error
from datetime import datetime, timezone, timedelta
os.environ["OFFLINE"] = "1"
os.environ.pop("GEMINI_API_KEY", None); os.environ.pop("OPENAI_API_KEY", None)
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import social, server

NOW = datetime.now(timezone.utc)
def ts(h): return (NOW - timedelta(hours=h)).timestamp()

def post(title, h, sub="CredibleDefense", url_over=None, img=None, author="someuser", self_text="", stickied=False):
    d = {"title": title, "selftext": self_text, "created_utc": ts(h), "permalink": f"/r/{sub}/comments/x{abs(hash(title))%99999}/t/",
         "author": author, "score": 120, "num_comments": 30, "upvote_ratio": 0.93, "is_self": not url_over, "stickied": stickied}
    if url_over: d["url_overridden_by_dest"] = url_over; d["url"] = url_over
    if img: d["post_hint"] = "image"; d["url"] = img
    return {"data": d}
def listing(*p): return {"data": {"children": list(p)}}

# --- parsing ---
items = social.parse_reddit_listing(listing(
    post("USS Gerald R. Ford carrier strike group enters Eastern Mediterranean", 2),
    post("Sticky thread", 1, stickied=True),
    post("Best pizza in town", 1, sub="worldnews"),
    post("Navy destroyer deploys to Red Sea", 1, sub="worldnews"),
    post("[removed]", 1, self_text="[removed]")), "CredibleDefense", 1, "all")
assert len(items) == 3, len(items)
kw = social.parse_reddit_listing(listing(post("Best pizza in town", 1, sub="worldnews"),
                                          post("Navy destroyer deploys to Red Sea", 1, sub="worldnews")), "worldnews", 0, "kw")
assert [i["title"] for i in kw] == ["Navy destroyer deploys to Red Sea"], kw
print("parse ok")

# --- corroboration + scoring ---
main = [{"id": "m1", "title": "Ford carrier strike group enters Eastern Mediterranean, Navy says", "summary": "", "source": "USNI News",
         "url": "https://news.usni.org/a", "published": (NOW - timedelta(hours=1)).isoformat()},
        {"id": "m2", "title": "US carrier Gerald R. Ford arrives Eastern Mediterranean amid tensions", "summary": "", "source": "Reuters",
         "url": "https://reuters.com/b", "published": (NOW - timedelta(hours=1.5)).isoformat()},
        {"id": "m3", "title": "Old story: Ford carrier strike group Eastern Mediterranean", "summary": "", "source": "AP",
         "url": "https://ap.org/c", "published": (NOW - timedelta(hours=50)).isoformat()}]
def mk(title, h=2, **kw_):
    it = social.parse_reddit_listing(listing(post(title, h, **kw_)), kw_.get("sub", "CredibleDefense"), 1, "all")[0]
    return dict(id="e" + str(abs(hash(title)) % 9999), title=it["title"], published=it["published"], social=it["social"], source=it["source"])
e1 = mk("USS Gerald R. Ford carrier strike group enters Eastern Mediterranean")
c1 = social.corroborate(e1, main, 12)
assert c1["sources"] == 2, c1          # m3 is outside +-12h
v1 = social.score_authenticity(e1, c1)
assert v1["label"] == "likely_credible", v1
e2 = mk("Secret hypersonic stealth bomber shot down over Taiwan Strait, Pentagon hiding it")
c2 = social.corroborate(e2, main, 12); assert c2["sources"] == 0
v2 = social.score_authenticity(e2, c2); assert v2["label"] == "unverified", v2
e2["ai_text"] = {"verdict": "suspect", "flags": ["sensational"]}
assert social.score_authenticity(e2, c2)["label"] == "unverified"
# link to outlet but only plausible text -> credible; suspect text -> not
e3 = mk("Navy carrier moves near Hormuz", url_over="https://www.twz.com/sea/some-article")
c3 = social.corroborate(e3, main, 12); assert c3["link_outlet"]
assert social.score_authenticity(e3, c3)["label"] == "unverified"      
e3["ai_text"] = {"verdict": "plausible", "flags": []}
assert social.score_authenticity(e3, c3)["label"] == "likely_credible"
e3["ai_text"] = {"verdict": "suspect", "flags": ["x"]}
assert social.score_authenticity(e3, c3)["label"] != "likely_credible"
# recycled image -> likely_fake; reused <7d -> only a penalty
e4 = mk("Fighter jets scramble over Eastern Mediterranean", img="https://i.redd.it/abc.jpg")
e4["image_check"] = {"checked": False, "recycled": {"days": 12, "hours": 290, "author": "other"}}
assert social.score_authenticity(e4, social.corroborate(e4, main, 12))["label"] == "likely_fake"
e4["image_check"] = {"checked": False, "recycled": {"days": 1, "hours": 30, "author": "other"}}
assert social.score_authenticity(e4, {"sources": 0, "matches": []})["label"] != "likely_fake"
# AI image high + uncorroborated -> fake; high + corroborated -> not hard fake
e4["image_check"] = {"checked": True, "ai_likelihood": "high", "observations": ["warped insignia"]}
assert social.score_authenticity(e4, {"sources": 0, "matches": []})["label"] == "likely_fake"
assert social.score_authenticity(e4, {"sources": 2, "matches": [{"source": "A"}, {"source": "B"}]})["label"] != "likely_fake"
# brand-new account penalty
e5 = mk("Navy ship attacked in Red Sea", h=1); e5["social"]["account"]["created"] = (NOW - timedelta(days=2)).isoformat()
assert any("day(s) old" in r for r in social.score_authenticity(e5, {"sources": 0, "matches": []})["reasons"])
print("scoring ok")

# --- fetch_reddit: modes, blocking, rate limit ---
class Fake:
    remaining = None
    def __init__(s, mode): s.mode = mode; s.calls = 0
    def get(s, path, params=None):
        s.calls += 1
        if s.mode == "403": raise urllib.error.HTTPError("u", 403, "Blocked", {}, None)
        return listing(post("Navy carrier strike group deploys to Red Sea", 1, sub=path.split("/")[2]), post("old", 200, sub="x"))
its, st = social.fetch_reddit("", "", "ua", 72, client=Fake("ok"), sleep=0); assert st["ok"] and len(its) == 9 and st["mode"] == "anonymous", st
cl = Fake("403"); its, st = social.fetch_reddit("", "", "ua", 72, client=cl, sleep=0)
assert not st["ok"] and st["blocked"] and cl.calls == 1 and "REDDIT_CLIENT_ID" in st["note"], st   # stops at first 403
print("fetch ok")

# --- pipeline with stubbed Reddit + gate ---
server.load_seed()
now_pub = lambda h: (NOW - timedelta(hours=h)).isoformat()
server.state["events"]["m1"] = dict(main[0], poi_ids=[], regions=[], oil={"dir": "neutral", "conf": "low"}, defense={"dir": "neutral", "conf": "low"}, tickers=[])
server.state["events"]["m2"] = dict(main[1], poi_ids=[], regions=[], oil={"dir": "neutral", "conf": "low"}, defense={"dir": "neutral", "conf": "low"}, tickers=[])
fake_items = social.parse_reddit_listing(listing(
    post("USS Gerald R. Ford carrier strike group enters Eastern Mediterranean", 2, img="https://i.redd.it/aaa.jpg", author="a1"),
    post("Navy submarine and carrier group heading to Strait of Hormuz, officials say, oil will spike", 3, sub="UAP", author="a2"),
    post("Navy carrier near Hormuz (old)", 100)), "CredibleDefense", 1, "all")
server.social.fetch_reddit = lambda *a, **k: (fake_items, {"enabled": True, "mode": "anonymous", "ok": True, "count": 3, "note": "stub"})
server.CACHE_FILE = "/tmp/test_cache.json"
server.refresh_news.__globals__["FEEDS"] = []
server.fetch_gdelt = lambda q=None: []
server.refresh_news()
evs = {e["id"]: e for e in server.state["events"].values() if e.get("social")}
assert len(evs) == 2, [e["title"] for e in evs.values()]     # 100h-old item dropped
fords = [e for e in evs.values() if "Ford" in e["title"]][0]
assert fords["verification"]["label"] == "likely_credible", fords["verification"]
rest = [e for e in evs.values() if "submarine" in e["title"]][0]
assert rest["verification"]["label"] == "unverified", rest["verification"]
assert rest["oil"]["dir"] == "neutral" and rest["tickers"] == [] and rest["market_counted"] is False, rest
assert "Not counted" in rest["reasoning"]
assert fords["market_counted"] is True and fords["source_class"] == "Social / unverified"
print("pipeline ok; ford oil:", fords["oil"], "hormuz raw oil:", rest["raw_impact"]["oil"])
# recency + archive
cut = server.window_cutoff().isoformat()
fresh = [e for e in server.state["events"].values() if e["published"] >= cut]
assert all(not (e.get("seed") and e["published"] < cut) for e in fresh)
print("fresh", len(fresh), "of", len(server.state["events"]), "archived seeds", len(server.state["events"]) - len(fresh))
print("ALL OK")
