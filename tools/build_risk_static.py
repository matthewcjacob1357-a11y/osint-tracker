#!/usr/bin/env python3
"""One-off builder for the conflict-risk static tables (run on a dev machine, output is committed).

Inputs (all free, no key):
  - world.geo.json: github.com/johan/world.geo.json (ISO3 country polygons, public domain / Natural Earth)
  - ISO 3166 table: github.com/lukes/ISO-3166-Countries-with-Regional-Codes
  - FIPS 10-4 -> ISO table: github.com/mysociety/gaze
  - Fragile States Index 2023 (latest public xlsx): fragilestatesindex.org/excel/
Usage: python3 tools/build_risk_static.py /tmp/geo.json /tmp/iso.csv /tmp/fips.csv /tmp/fsi23.xlsx
"""
import csv, json, os, sys, unicodedata
import openpyxl

geo_p, iso_p, fips_p, fsi_p = sys.argv[1:5]
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
geo = json.load(open(geo_p))
iso = {r["alpha-3"]: r for r in csv.DictReader(open(iso_p))}
iso2_to_3 = {r["alpha-2"]: r["alpha-3"] for r in iso.values()}
fips = {}
for r in csv.DictReader(open(fips_p)):
    if r["ISO 3166"] and r["ISO 3166"] != "-" and r["ISO 3166"] in iso2_to_3:
        fips[r["FIPS 10-4"]] = iso2_to_3[r["ISO 3166"]]

def norm(s):
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    return "".join(c for c in s if c.isalnum())

feats, countries = [], {}
for f in geo["features"]:
    i3 = f["id"]
    if len(i3) != 3 or not i3.isalpha():
        continue  # skip unrecognised territories (-99, CS-KM)
    polys = f["geometry"]["coordinates"] if f["geometry"]["type"] == "MultiPolygon" else [f["geometry"]["coordinates"]]
    xs = [p[0] for poly in polys for p in poly[0]]; ys = [p[1] for poly in polys for p in poly[0]]
    # centroid of the largest ring (good enough for a weather lookup point)
    big = max((poly[0] for poly in polys), key=len)
    cx = sum(p[0] for p in big) / len(big); cy = sum(p[1] for p in big) / len(big)
    r = iso.get(i3, {})
    countries[i3] = {"iso3": i3, "iso2": r.get("alpha-2", ""), "name": f["properties"]["name"],
                     "region": r.get("region", ""), "subregion": r.get("sub-region", ""),
                     "bbox": [round(min(xs), 3), round(min(ys), 3), round(max(xs), 3), round(max(ys), 3)],
                     "centroid": [round(cy, 3), round(cx, 3)]}
    feats.append({"type": "Feature", "id": i3, "properties": {"name": f["properties"]["name"]}, "geometry": f["geometry"]})
for k, v in fips.items():
    if v in countries: countries[v].setdefault("fips", []).append(k)

# Fragile States Index 2023 (total 0-120)
ws = openpyxl.load_workbook(fsi_p).active
byname = {norm(c["name"]): k for k, c in countries.items()}
byname.update({norm(r["name"]): r["alpha-3"] for r in iso.values()})
ALIAS = {"congodemocraticrepublic": "COD", "congorepublic": "COG", "cotedivoire": "CIV", "guineabissau": "GNB",
         "israelandwestbank": "ISR", "kyrgyzrepublic": "KGZ", "laos": "LAO", "northkorea": "PRK", "southkorea": "KOR",
         "russia": "RUS", "syria": "SYR", "iran": "IRN", "tanzania": "TZA", "venezuela": "VEN", "vietnam": "VNM",
         "bolivia": "BOL", "moldova": "MDA", "micronesia": "FSM", "slovakrepublic": "SVK", "unitedkingdom": "GBR",
         "unitedstates": "USA", "czechia": "CZE", "eswatini": "SWZ", "turkey": "TUR", "turkiye": "TUR", "brunei": "BRN",
         "capeverde": "CPV", "gambia": "GMB", "macedonia": "MKD", "northmacedonia": "MKD", "taiwan": "TWN", "palestine": "PSE"}
fsi, miss = {}, []
for row in list(ws.iter_rows(values_only=True))[1:]:
    if not row[0] or row[3] is None: continue
    n = norm(row[0]); k = ALIAS.get(n) or byname.get(n)
    if k: fsi[k] = round(float(row[3]), 1)
    else: miss.append(row[0])
print("FSI unmatched:", miss, file=sys.stderr)

json.dump({"type": "FeatureCollection", "features": feats}, open(os.path.join(ROOT, "static", "world.geo.json"), "w"), separators=(",", ":"))
json.dump({"countries": countries, "fsi_2023": fsi}, open(os.path.join(ROOT, "data", "risk_countries.json"), "w"), indent=0, sort_keys=True)
print(len(countries), "countries;", len(fsi), "FSI scores;", sum(1 for c in countries.values() if c.get("fips")), "with FIPS")
