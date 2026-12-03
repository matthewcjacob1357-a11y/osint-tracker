"""Build data/gazetteer.json from GeoNames cities5000 (CC BY 4.0, https://www.geonames.org/). Run: python3 tools/build_gazetteer.py"""
import io, json, os, re, sys, urllib.request, zipfile
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
URL = "https://download.geonames.org/export/dump/cities5000.zip"
FOCUS_CC = set("UA RU BY PL LT LV EE MD GE AM AZ RS IL PS LB SY JO IQ IR YE SA TR EG LY SD SS ET ER SO KE CD RW CF TD NE ML BF NG CM MZ AF PK IN MM CN TW KP KR JP PH VN VE CO HT MX CU GY AE QA KW OM BH CY".split())
LATIN = re.compile(r"^[A-Za-z .'\-]+$"); CYR = re.compile(r"^[А-Яа-яІіЇїЄєҐґЁё .'\-]+$")
raw = urllib.request.urlopen(URL, timeout=120).read()
rows = zipfile.ZipFile(io.BytesIO(raw)).read("cities5000.txt").decode("utf-8").splitlines()
out = []
for r in rows:
    f = r.split("\t")
    pop, cc = int(f[14] or 0), f[8]
    if pop < 15000 and not (cc in FOCUS_CC and pop >= 5000): continue
    alts = [n.strip() for n in f[3].split(",")]
    cyr = [n for n in alts if CYR.match(n) and len(n) >= 3][:4]
    lat = [n for n in alts if LATIN.match(n) and len(n) >= 3][:4]
    names = []
    for n in [f[1], f[2]] + lat + cyr:
        if n and n not in names: names.append(n)
    out.append([f[2], round(float(f[4]), 3), round(float(f[5]), 3), cc, pop, names])
json.dump(out, open(os.path.join(ROOT, "data", "gazetteer.json"), "w"), ensure_ascii=False, separators=(",", ":"))
print(len(out), "places")
