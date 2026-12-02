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
- **Reddit (only social source):** new posts from r/CredibleDefense, LessCredibleDefence, geopolitics, aviation, UAP, OSINT, navy, airforce and keyword-filtered worldnews, labelled "Social / unverified". X/Twitter is not used: its API has no free tier ($0.005 per post read, pay-per-use) and scraping it breaks its terms.
- **Reddit access:** Reddit now blocks anonymous JSON/RSS from many hosting IPs and requires approval for API use. The app tries anonymously (descriptive User-Agent, stops at the first 403/429, backs off for an hour) and shows the real state in `/api/status` -> `sources.reddit` and in a banner in the feed. For reliable access, request Data API access from Reddit, create an app at reddit.com/prefs/apps, then set `REDDIT_CLIENT_ID`, `REDDIT_CLIENT_SECRET` and `REDDIT_USERNAME`.
- **Authenticity badge (heuristic, not proof, not a deepfake detector):** *Likely credible / Unverified / Likely fake or recycled*, with reasons. Signals: corroboration by mainstream outlets within `CORROBORATE_HOURS`, a link to an established outlet, subreddit sourcing standards, account age (OAuth only), Gemini text review, Gemini image review for AI artifacts, and a same-image-seen-before check. "Likely fake or recycled" needs hard evidence. Posts affect the oil/defense impact tags only when "Likely credible".
- Run the offline tests with `python3 tests/test_social.py`.

## Scope (on purpose)

* Region-level public reporting only: no coordinates of individual units.
* No ADS-B (aircraft) or AIS (ship) transponder tracking.
* Base locations are well-known public facilities linked to their official pages.

## Files

- `social.py` - Reddit fetching, corroboration and authenticity scoring
- `tests/test_social.py` - offline tests

* `server.py` — backend (standard library only): ingestion, tagging, market fetch, JSON API, static files.
* `static/` — frontend (`index.html`, `app.js`, `style.css`).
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
