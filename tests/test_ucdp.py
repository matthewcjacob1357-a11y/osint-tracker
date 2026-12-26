"""Offline tests for the UCDP keyed source. Run: python3 tests/test_ucdp.py   (no network, no real token)"""
import io, json, os, sys, threading, urllib.error
from datetime import datetime, timezone, timedelta
os.environ["OFFLINE"] = "1"
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import risk, risk_keyed as K

FAKE = "test-token-not-real"
NOW = datetime.now(timezone.utc)
calls = []

def http_err(code, url="u"): return urllib.error.HTTPError(url, code, "err", {}, io.BytesIO(b""))

def make_get(table):
    def _get(url, timeout=30, headers=None, tries=3):
        calls.append((url, dict(headers or {})))
        ver = url.split("/gedevents/")[1].split("?")[0]
        r = table.get(ver, 404)
        if isinstance(r, int): raise http_err(r, url)
        return json.dumps(r).encode()
    return _get

def events(days_ago_list, country="Ukraine"):
    return [{"country": country, "date_start": (NOW - timedelta(days=d)).strftime("%Y-%m-%d"), "best": 3} for d in days_ago_list]

def reset():
    calls.clear(); K._ucdp_req.update(day="", n=0, last=0.0)
    risk.RS["raw"].pop("ucdp", None); risk.STATUS.pop("ucdp", None)

# 1. no token: source disabled, and calling it makes no request
os.environ.pop("UCDP_TOKEN", None)
assert not K.enabled("ucdp")
assert "ucdp" not in [n for n, _ in K.active_jobs()]
assert any("UCDP" in s["source"] for s in K.skipped())
reset(); risk._get = make_get({})
try: K.ucdp(risk); raise AssertionError("should fail without token")
except K.UcdpError: pass
assert calls == []
print("ok: disabled and silent without UCDP_TOKEN")

os.environ["UCDP_TOKEN"] = FAKE
assert K.enabled("ucdp") and "ucdp" in [n for n, _ in K.active_jobs()]

# 2. header on every request; newest missing version (404) skipped; empty existing version skipped; data version used + paginated
yy = NOW.year % 100
vers = K._ucdp_versions(NOW)
assert vers[0] == f"{yy}.0.{NOW.month}" or os.environ.get("UCDP_VERSION")
page0 = {"Result": events([1, 3, 5, 20, 40, 60]), "NextPageUrl": "x"}
page1 = {"Result": events([2, 30], "Syria"), "NextPageUrl": None}
seq = {"i": 0}
def get_paged(url, timeout=30, headers=None, tries=3):
    calls.append((url, dict(headers or {})))
    ver = url.split("/gedevents/")[1].split("?")[0]
    if ver == vers[0]: raise http_err(404, url)
    if ver == vers[1]: return json.dumps({"Result": [], "TotalCount": 0}).encode()          # exists but nothing in window
    if ver == vers[2]:
        return json.dumps(page1 if "page=1" in url else page0).encode()
    raise http_err(404, url)
reset(); risk._get = get_paged
K.UCDP_GAP = 0
K.ucdp(risk)
assert all(h.get("x-ucdp-access-token") == FAKE for _, h in calls), calls
assert len(calls) == 4, [c[0] for c in calls]
assert "ucdp" in risk.RS["raw"] and risk.RS["raw"]["ucdp"], risk.RS["raw"].get("ucdp")
st = risk.STATUS["ucdp"]; assert st["ok"] and vers[2] in st["note"], st
assert FAKE not in json.dumps(st)
print("ok: header sent on every request, 404 and empty versions skipped, pagination, status note has no token")

# 3. rejected token -> clear error, no token in message, stops immediately
reset(); risk._get = make_get({v: 401 for v in vers})
try: K.ucdp(risk); raise AssertionError("expected rejection")
except K.UcdpError as e: assert "401" in str(e) and FAKE not in str(e)
assert len(calls) == 1
print("ok: 401 stops with a clear error")

# 4. 429 -> stop, no further versions tried
reset(); risk._get = make_get({v: 429 for v in vers})
try: K.ucdp(risk); raise AssertionError("expected 429")
except K.UcdpError as e: assert "429" in str(e)
assert len(calls) == 1
print("ok: 429 backs off")

# 5. daily self-cap
reset(); K._ucdp_req.update(day=NOW.strftime("%Y-%m-%d"), n=K.UCDP_DAILY_CAP)
risk._get = make_get({})
try: K.ucdp(risk); raise AssertionError("expected cap")
except K.UcdpError as e: assert "cap" in str(e)
assert calls == []
assert K.UCDP_DAILY_CAP < 5000
print("ok: daily self-cap well under 5,000")

# 6. signal flows into the per-country signal dict (History component)
reset(); risk._get = get_paged
K.ucdp(risk)
sig = {k: {} for k in risk.FOCUS}
K.signals(risk, sig)
assert any("ucdp_deaths" in v for v in sig.values()), sig
cfg = json.load(open(os.path.join(os.path.dirname(__file__), "..", "data", "risk_config.json")))
assert cfg["signals"]["ucdp_deaths"]["component"] == "history"
print("ok: ucdp_deaths signal emitted for the History component")
os.environ.pop("UCDP_TOKEN", None)
print("ALL OK")
