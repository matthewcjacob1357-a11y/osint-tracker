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

## Low-trust sources (experimental, off by default)

**Layers → Low-trust sources** adds 32 less-trusted feeds. The choice is remembered in your browser (`localStorage`, key `osint.lowtrust.v1`; deep link `/map#low=1`). The code is `lowtrust.py`; the registry is `data/lowtrust_sources.json`; the API is `/api/lowtrust` (`?meta=1` for status only).

| Category | Sources | Tier |
|---|---|---|
| State media | TASS, RIA Novosti, Anadolu (C); RT, Sputnik, CGTN, IRNA, Mehr, SANA, Press TV (D) | C/D |
| Official (party to conflict) | Russian MoD (English), Ukraine General Staff, AFU StratCom, Ukraine Air Force | C |
| Milblogger | Rybar (EN + RU), Dva Mayora, Fighterbomber, WarGonzo, Colonelcassad | D |
| Partisan | The Cradle, Al Mayadeen English, Suriyakmaps, Quds News Network, MilitaryLand | C/D |
| Aggregator | Military Informant, Intel Slava, Military Summary, Middle East Spectator | D/E |
| OSINT | DeepState, Mannie's War Room, OSINTtechnical (Bluesky) | C |

Deliberately left out: SouthFront, NewsFront and Al-Manar (US-sanctioned), KCNA Watch (feed needs a membership), Liveuamap (feed now paid), Xinhua (its RSS is frozen at 2018 items), and two Telegram channels that failed a live check (ADSBEx, now spam; Ukraine Weapons Tracker, now only a backup).

* **Ingestion ($0).** Official RSS where it works; public Telegram previews (`https://t.me/s/<channel>`, plain HTML, unofficial, a browser User-Agent, at most 8 channel pages per 20-minute cycle with a one-off warm-up sweep, 2 s between pages, per-source exponential back-off up to 6 h); Bluesky's public API for OSINTtechnical.
* **Badges.** Every item shows `Low-trust · <category>`, `Tier C/D/E`, platform, a verification badge and a language tag. It starts **Unverified**. It becomes **Likely credible** only if mainstream items already in the app's feeds report the same story (`social.corroborate`, ±12 h): one match for tier C, two for D and E. That says the event was reported, not that the source's framing is right.
* **Isolation.** Low-trust items live in their own store. They never set oil/defense tags or tickers, never reach `impact_summary`, and never feed the risk index (which keeps reading trusted events only).
* **Gemini budget.** Posts pass a keyword pre-filter first; only relevant ones go to Gemini, in batches of 6, at most 18 posts per cycle, round-robin across sources so one chatty channel cannot use the quota. Russian and Ukrainian posts are translated to English (original kept in the details). On a quota error the cycle stops spending and the item shows its original text with a language tag, then is retried next cycle.
* **Env switches:** `LOWTRUST_ENABLED=0` (turn off ingestion), `LOWTRUST_TG_PER_CYCLE`, `LOWTRUST_AI_PER_CYCLE`, `LOWTRUST_REFRESH_MIN`, `LOWTRUST_TG_SLEEP`.
* **Legal.** RT and Sputnik are under EU broadcast bans; reading their public RSS in the US is lawful, and the app only links back. Telegram's terms do not offer a public preview API, so treat that path as best-effort.

## Optional free keys (auto-enable when the env var exists)

Nothing changes until a variable is set (for example in Render → Environment). Each source then switches on at the next start and appears under Risk → data sources.

| Env var(s) | Turns on | Notes |
|---|---|---|
| `FIRMS_MAP_KEY` | NASA FIRMS area API for the `fires` signal (VIIRS NOAA-21, then NOAA-20, then MODIS NRT) | `VIIRS_SNPP_NRT` ended 2026-11-02, so it is not used. Per-country bounding boxes keep requests well under 5,000 transactions / 10 min. |
| `FRED_API_KEY` | FRED Brent (`DCOILBRENTEU`) and FX (`DEXCHUS`, `DEXINUS`, `DEXKOUS`, `DEXTAUS`, `DEXJPUS`, `DEXMXUS`, `DEXBZUS`, `DEXSFUS`) | Only fills gaps when Yahoo Finance returns nothing. |
| `ACLED_EMAIL` + `ACLED_PASSWORD` (`ACLED_KEY` accepted as the password) | `acled_events` signal | ACLED now uses OAuth (email + password, 24 h token). Open-tier accounts, including personal-email ones, have no API access. If the account's data is more than 45 days behind, it is ignored. |
| `UCDP_TOKEN` | `ucdp_deaths` signal (GED candidate events) | Sent as header `x-ucdp-access-token`. The app tries the newest candidate release (`YY.0.M`) and walks back; set `UCDP_VERSION` to pin one. |
| `CLOUDFLARE_RADAR_TOKEN` | `cf_outages` signal (Radar outage annotations) | Token needs Account → Radar → Read. |
| `FAA_NOTAM_CLIENT_ID` + `FAA_NOTAM_CLIENT_SECRET` | `notam_restrictions` signal | The FAA approves API clients manually. |
| `TELEGRAM_BOT_TOKEN` | Posts from channels where you added your bot as admin | Bots cannot read other public channels, so this is only an add-on. |

Every new signal has a weight in `data/risk_config.json`; missing signals are dropped and the rest renormalised, as before.

### Low-trust map markers

With **Low-trust sources** on, items whose text names a place also get a marker on the map: a **dashed ring colored by tier** (grey-blue C, amber D, red E), never a solid verified-event icon. A **dotted** ring means approximate (only a country or region could be identified; it sits on the country centroid). Piles are grouped on a zoom-dependent grid, so a busy city shows one numbered ring that splits as you zoom in. Click a ring for source, platform, tier, the Unverified / Likely credible badge, the (translated) text, the time and a link out. Markers follow the same source, authenticity, region and search filters as the feed, stay visible in Full map mode, and have a legend (bottom left).

* **Geocoding is free and offline** (`lowgeo.py`): Gemini (inside the existing translation pass, no extra requests) only *names* places as `{name, kind, country}`; coordinates always come from the GeoNames gazetteer (`data/gazetteer.json`, built by `tools/build_gazetteer.py` from cities5000, **CC BY 4.0 © GeoNames**). When the Gemini quota is out, a text matcher reads place names directly, including Russian and Ukrainian declensions.
* **Confidence rules.** Capitalised names only; acronyms and ambiguous words are skipped; news datelines ("Tehran, IRNA –") are ignored; national capitals count only after a locative word ("in Kyiv", not "Kyiv says"); small towns need a country context or a source country hint; roundups naming four or more places are left unpinned. Items with no confident place stay in the feed only.
* The location comes from place names in the text, not from the source, and can be wrong (for example a person's hometown rather than the event). The popup says so.

## Automatic translation (all sources)

Every non-English item, in the low-trust feed and the main feed, is shown in English with a language tag such as **RU → EN**, a **Show original** toggle (feed cards and map popups) and a note naming the engine. The code is `translate.py`.

* **Detection is local and free**: a script check (Cyrillic, Arabic/Persian, Hebrew, CJK, Devanagari, Greek, Thai) and, for Latin text, English versus common Spanish/French/German/Italian/Portuguese/Turkish/Dutch/Polish/Indonesian function words. English never costs a request. If a text turns out to be English, the engine's own detection corrects it.
* **Engine chain**: Gemini first (a separate small budget: `TRANSLATE_GEMINI_PER_CYCLE`, default 12 items, and `TRANSLATE_GEMINI_DAILY`, default 60 calls per day, with a 30-minute cool-down after any rate-limit error, so risk scoring and tagging keep their quota). Then the unofficial keyless Google endpoint `translate.googleapis.com` (client=gtx, ~0.7 s between requests), its second host `clients5.google.com`, and MyMemory (anonymous, about 5k chars/day, last resort). Each engine backs off exponentially after 429/403/5xx. The low-trust feed's own Gemini pass (relevance, places, translation for up to 18 posts per cycle) is unchanged, and everything it does not reach goes to the keyless engines, so there is no untranslated backlog.
* **Cache**: translations are cached by content hash in `data/translate_cache.json` (14-day expiry, 6,000 entries), so nothing is translated twice. On Render's free plan the disk is wiped on redeploy, so the first cycle after a deploy re-translates the current window.
* **Geocoding** reads the English translation and the original text together, so a place spelled either way is found.
* **Not self-hosted**: Argos/LibreTranslate need hundreds of MB of RAM and model downloads, which the free 512 MB plan cannot hold. The Google endpoint is unofficial and can be throttled or changed without notice; the other engines are the safety net.

## GPS interference layer (experimental inference, off by default)
Layers → **GPS interference**. H3 resolution-4 hexes (~1,700 km²) are shaded green (<2%), yellow (2-10%) or red (>10%) by the share of aircraft reporting degraded position accuracy (ADS-B NACp < 8, same rule as GPSJAM). It is an inference, **not proof of jamming**: weak receivers, old avionics and small samples produce the same signature.

- **Live:** `gpsjam_live.py` polls [adsb.lol](https://api.adsb.lol) (no key, 500 requests/day per IP) with 10 wide-radius (250 nm) queries over hotspot regions, one query every ~40 s tick per due region, each region about hourly (≈260 requests/day; self-cap 320, and it stops if adsb.lol reports <60 left). Airborne ADS-B aircraft only (no MLAT/TIS-B). Distinct aircraft are aggregated per hex over a rolling 12 h window; a live hex needs ≥3 aircraft (≥8 where GPSJAM's file also covers it).
- **Shared-IP caveat:** on Render's free tier the server shares an outbound IP with other tenants, so adsb.lol's per-IP quota may already be spent (HTTP 429). The poller then backs off (30 min doubling to 6 h) and the layer runs on the GPSJAM daily data alone; the legend/status line says so.
- **Fallback:** GPSJAM's latest daily H3 file (hexes with ≥10 aircraft), refreshed every 6 h. adsb.lol's community coverage is thin outside Europe, so the daily file fills most of the map; live hexes are drawn with a thin outline.
- The map requests only the visible bounding box (`/api/gpsjam?bbox=…&z=…`); the world view sends only yellow/red hexes. Hex outlines are drawn in the browser with h3-js (CDN). Needs the `h3` package on the server.
- Env knobs: `GPSJAM_ENABLED=0`, `GPSJAM_WINDOW_H`, `GPSJAM_MIN_AIRCRAFT`, `GPSJAM_POLL_MIN`, `GPSJAM_MAX_REQ_DAY`.
- The Conflict Risk engine keeps using its own GPSJAM daily signal; the live share is not fed into it (too thin to be a stable z-score input).
- Attribution: daily fallback data from [GPSJAM.org](https://gpsjam.org) (John Wiseman); live data from adsb.lol (ODbL).

- **UCDP:** `UCDP_TOKEN` is sent as the HTTP header `x-ucdp-access-token` on every request. UCDP allows 5,000 requests/day (errors and pages count, resets midnight UTC); the tracker self-caps at 300/day (`UCDP_MAX_REQ_DAY`), paces requests 1 s apart, runs twice a day, skips candidate versions that are missing or empty in the 90-day window, and stops on 401/403/429. Without the token the source stays off and is listed as skipped.
