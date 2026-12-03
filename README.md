# OSINT Tracker

A small local web app that maps **publicly reported** US military deployments, defense news,
and published **prototype, experimental or unidentified aircraft sightings**,
and estimates how each story could move **oil prices** and **US defense or aerospace stocks**.

Educational tool built from public news. **Not investment advice.**

## Run it (Mac, one command)

```sh
cd osint-tracker
./run.sh
```

It opens http://127.0.0.1:8787 in your browser. Stop it with Ctrl+C.

* Needs only `python3` (3.9+), no `pip install`. On a new Mac, if `python3` asks to install the
  Command Line Developer Tools, click Install, or install Python from python.org.
* The first news pull takes about 20 seconds; the map shows the curated events right away.
* If macOS says `permission denied`, run `chmod +x run.sh` once, or start it with `python3 server.py`.

## Optional: AI summaries and impact tags

```sh
cp .env.example .env     # then put your key in .env
./run.sh
```

Set `GEMINI_API_KEY` for free Gemini tagging (default model `gemini-3.5-flash-lite`).
If that is unset, `OPENAI_API_KEY` (and optionally `OPENAI_MODEL`, default `gpt-4o-mini`) works
with any OpenAI-compatible endpoint through `OPENAI_BASE_URL` (Groq, OpenRouter, or a local Ollama).
Without a key the app tags stories with a keyword model and says so on every tag.

## What it does

* **Map** (Leaflet + Esri/OpenStreetMap tiles): zoom and pan; click a publicly known base (blue),
  a shipping chokepoint (yellow diamond) or a region-level reported deployment area (purple)
  to see its news, sources and market-impact tags. Quick-jump buttons for Hormuz, Red Sea,
  Taiwan Strait, Europe and Caribbean. Deep links: `/#poi=hormuz`, `/#tab=markets`.
* **Aircraft sightings** layer: public test areas (Edwards, Palmdale Plant 42, Creech, China Lake, the Nellis range area, Tonopah region, Woomera) with prototype / experimental / unidentified labels and conservative ticker tags. Public reporting only; no live transponder tracking and no site-visit guidance.
* **Live news** every 15 min from USNI News, US Dept. of War, Defense News and Breaking Defense
  RSS, Google News searches (Reuters, AP, CNBC and others) and the GDELT DOC API. Stories are kept
  only if they mention the military and can be pinned to a place on the map.
* **Impact tags** per story: oil up/down/neutral and defense up/down/neutral, each with a
  confidence and a one-line reason. The feed shows an average 72-hour signal per region.
* **Markets** every 5 min from Yahoo Finance (delayed): WTI, Brent, LMT, RTX, NOC, GD, LHX, ITA,
  with 1-day, 5-day and 1-month change and 3-month sparklines. Falls back to a bundled
  Dec 2, 2026 snapshot if the fetch fails.
* **Event feed** with search, filters (region, asset type, impact) and sorting.

## Recent news only, Reddit, and the authenticity check

- **Recency:** live items older than `MAX_AGE_HOURS` (default 72) are dropped from the cache and the UI. Times show as "3h ago" and the feed is newest first. The curated starter stories that are older than the window live in an **archive** (the "Show archive" checkbox, off by default) so the map is never silently empty.
- **Bluesky (active social source):** curated defense/aviation author feeds via the public AppView (`getAuthorFeed`), labelled "Social · Bluesky". Keyword search (`app.bsky.feed.searchPosts`, official casing only) is tried unauthenticated; hosting IPs often get HTTP 403. To enable search, set `BSKY_HANDLE` and `BSKY_APP_PASSWORD` (a Bluesky app password, not the account password). X/Twitter is not used: its API has no free tier ($0.005 per post read) and scraping it breaks its terms.
- **Reddit:** code remains, but stays dormant unless `REDDIT_CLIENT_ID` and `REDDIT_CLIENT_SECRET` are set. The blocked-banner is hidden unless those credentials are configured.
- **Authenticity badge (heuristic, not proof, not a deepfake detector):** *Likely credible / Unverified / Likely fake or recycled*, with reasons. Signals: corroboration by mainstream outlets within `CORROBORATE_HOURS`, a link to an established outlet, Bluesky account age / followers / verification, curated outlet or journalist tier, Gemini text review, Gemini image review for AI artifacts, and a same-image-seen-before check. "Likely fake or recycled" needs hard evidence. Posts affect the oil/defense impact tags only when "Likely credible".
- Run the offline tests with `python3 tests/test_social.py`.

## Scope (on purpose)

* Region-level public reporting only: no coordinates of individual units.
* No ADS-B (aircraft) or AIS (ship) transponder tracking.
* Base locations are well-known public facilities linked to their official pages.

## Files

- `social.py` - Reddit fetching, corroboration and authenticity scoring
- `tests/test_social.py` - offline tests

* `server.py` — backend (standard library only): ingestion, tagging, market fetch, JSON API, static files.
* `static/` — frontend (`home.html` at `/`, `map.html` at `/map`, `app.js`, `panels.js`, `risk.js`, `style.css`).
* `data/pois.json` — places on the map. Add your own here.
* `data/seed_events.json` — curated, sourced events researched Dec 2, 2026.
* `data/market_snapshot.json` — fallback price history.
* `data/cache.json` — created at runtime; the news collected so far.

API: `GET /api/pois`, `GET /api/events`, `GET /api/markets`, `GET /api/status`, `POST /api/refresh`.

## Credits and inspiration

Inspired by open-source dashboards such as
[koala73/worldmonitor](https://github.com/koala73/worldmonitor) (AGPL-3.0) and
[nikankad/situation-monitor](https://github.com/nikankad/situation-monitor) (MIT). No code was
copied from them; this app is a small standalone build.

## Conflict Risk layer (experimental)

**An experimental estimate from free public data, not a prediction.** Tick "Conflict risk (experimental)" on the map
(or open `/map#risk=1`, `/map#risk=long&iso3=UKR`) to shade countries 0-100 and click one for its score, top signals and a
one-line Gemini explanation. The Risk tab ranks countries; About explains the formula.

* Code: `risk.py`. All weights: `data/risk_config.json`. Static tables: `data/risk_countries.json`
  (built by `tools/build_risk_static.py`), country shapes: `static/world.geo.json`.
* Free keyless sources: GDELT 2.0 events, US State Dept travel advisories, IODA, OFAC recent actions, Yahoo Finance
  (defense baskets, Brent, gold, FX), UNHCR, FAO Food Price Index, Open-Meteo (drought), NASA FIRMS public 7-day CSV,
  GPSJam (needs the optional `h3` package), this tracker's own feed, and Gemini (only if `GEMINI_API_KEY` is set).
* API: `/api/risk?h=short|long`, `/api/risk/country?iso3=UKR`, `/api/risk/config`, `/api/risk/history` (daily JSONL
  of every signal z-score and score, for a later logistic-regression backtest).
* After a restart the app backfills 30 days of GDELT (4 files a day, about 11 MB) so the baselines exist again.
  Set `RISK_ENABLED=0` to turn the layer off.

## UI

* `/` is the landing page (live stats from the APIs); `/map` is the map app. Old links such as `/#risk=1` or `/#tab=markets`
  redirect to `/map` with the same hash.
* On the map every panel (header, ticker, navigate, layers, legend, sidebar) has a minimize button; **F** or **H** hides
  everything for a full map (Esc or the "Show panels" pill restores). State is saved in `localStorage` (`osint.panels.v1`).
* Basemap: Esri World Dark Gray (free, no key). CARTO's free raster tiles now require a key, so they are not used.
