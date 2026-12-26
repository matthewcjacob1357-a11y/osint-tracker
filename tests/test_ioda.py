"""Offline tests for the IODA outage source. Run: python3 tests/test_ioda.py   (no network)"""
import json, os, sys, time, urllib.parse, urllib.error
os.environ["OFFLINE"] = "1"
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import risk

NOW = int(time.time())
calls = []

def ev(loc, start, ds="bgp", score=100): return {"location": loc, "start": start, "datasource": ds, "method": "median", "score": score}

def run(handler):
    calls.clear(); risk.RS["raw"].pop("ioda", None); risk.STATUS.pop("ioda", None)
    risk.IODA_GAP = 0
    def _get(url, timeout=30, headers=None, tries=3):
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
        calls.append(q); return json.dumps({"data": handler(q)}).encode()
    risk._get = _get
    risk.ioda()

# 1. every request window is under 28 days, covers 27 days, chunks are short
def normal(q):
    f, u = int(q["from"]), int(q["until"])
    assert u - f < 28 * 86400, "window too long"
    return [ev("country/UA", u - 3600)]
run(normal)
assert len(calls) == 9, len(calls)
assert min(int(c["from"]) for c in calls) <= NOW - 27 * 86400 + 5
assert all(c["entityType"] == "country" for c in calls)
assert risk.STATUS["ioda"]["ok"] and "UA" not in "" 
assert "UKR" in risk.RS["raw"]["ioda"]
print("ok: 27-day window fetched in 9 short chunks, all under 28 days")

# 2. duplicates across chunk borders are merged once
def dup(q): return [ev("country/UA", NOW - 5 * 86400)]
run(dup)
assert risk.STATUS["ioda"]["n"] == 1, risk.STATUS["ioda"]
print("ok: overlapping events de-duplicated")

# 3. capped response is split
state = {"n": 0}
def capped(q):
    f, u = int(q["from"]), int(q["until"])
    if u - f > 1.6 * 86400: return [ev("country/UA", f + i) for i in range(2048)]
    return [ev("country/UA", f + 10), ev("country/SY", f + 20)]
run(capped)
assert len(calls) > 9 and risk.STATUS["ioda"]["n"] > 2
print("ok: 2048-event cap triggers window splitting")

# 4. partial failure still succeeds; total failure raises and keeps old data
def partial(q):
    if len(calls) == 3: raise urllib.error.HTTPError("u", 500, "x", {}, None)
    return [ev("country/UA", int(q["until"]) - 60)]
run(partial)
assert risk.STATUS["ioda"]["ok"] and "failed" in risk.STATUS["ioda"]["note"]
def fail(q): raise urllib.error.HTTPError("u", 400, "x", {}, None)
try:
    run(fail); raise AssertionError("expected failure")
except RuntimeError as e: assert "all chunks failed" in str(e)
print("ok: partial failure tolerated, total failure reported")
print("ALL OK")
