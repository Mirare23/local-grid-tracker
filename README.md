# Local Grid Tracker

Self-hosted Local SEO geo-grid rank tracker. It builds an N×N grid around a center point and sends one direct Google Maps search per pin (`google.com/search?tbm=map`) through [`curl_cffi`](https://github.com/lexiforest/curl_cffi). It shows where your business ranks at each pin as a heatmap on an OpenStreetMap / Leaflet map. It needs no browser, Docker or API key. A 3×3 grid takes about 7 seconds.

```
local-grid-tracker/
├── requirements.txt
├── cli_test.py        # query one coordinate, print top N (verifies pb + JSON indices)
├── bot.py             # Telegram bot: /scan from chat -> summary + heatmap PNG + CSV/HTML
├── app/
│   ├── main.py        # FastAPI routes + async scan engine
│   ├── scraper.py     # curl_cffi tbm=map client + Google Maps share-link resolver
│   ├── grid.py        # N×N lat/lng grid generator (spacing or radius)
│   ├── ranking.py     # target matching (name / Place ID / CID), ARP, ATRP, SoLV, competitors
│   ├── store.py       # JSON persistence in data/scans/
│   ├── engine.py      # scan document + per-pin scoring shared by the API and the bot
│   ├── report.py      # CSV export + self-contained HTML report
│   └── heatmap.py     # color-coded grid PNG (Pillow) used by the bot
├── static/index.html  # single-file Leaflet dashboard
└── tests/test_core.py
```

## Run

```bash
cd local-grid-tracker
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# 1) sanity check: one coordinate, top 5
python cli_test.py --keyword "coffee shop" --lat -6.2088 --lng 106.8456 --zoom 15

# 2) dashboard (needs a login: put these in .env, see "Dashboard login")
#    ENV=dev  AUTH_USERNAME=admin  AUTH_PASSWORD=<anything>
uvicorn app.main:app --port 8000      # open http://localhost:8000

# tests
python -m pytest -q
```

## Google Maps links

The dashboard, the API and the Telegram bot all resolve links with the same function, `resolve_gmaps_link()` in `app/scraper.py`. It accepts `maps.app.goo.gl` share links, `/maps/place/…` URLs, `?q=`, `?cid=` and `ftid=` links, and share-sheet text that has a title line before the link.

- **Coordinates**, best source first:
  1. the place pin (`!3d…!4d…`)
  2. a place-ID lookup (`/maps/preview/place`)
  3. the map camera (`@lat,lng`, marked `approximate`)
  4. a numeric `q=`
  5. a name search
- **Never used:** the Maps page's embedded viewport or `og:image`. Both are your IP's location, not the place.
- **Exact matching:** when a business link identifies a place, the scan ranks that `data_id`, so other branches with the same name don't count. The name is only a label.
- **Safety:** only Google hosts are fetched, and every redirect hop is checked. Results are cached for an hour.

Rules for `POST /api/scan` (`resolve_scan_inputs()`, which the bot uses too):
- **Business name:** a typed `business_name` wins. Otherwise the name comes from the business link.
- **Center:** `center_link` wins, then `center_lat`/`center_lng`, then the business link's location.

```bash
# resolve a link
curl -s -X POST localhost:8000/api/resolve-link -H 'Content-Type: application/json' \
  -d '{"url":"https://maps.app.goo.gl/YOUR_LINK"}'
# scan from a business link, centred on that business
curl -s -X POST localhost:8000/api/scan -H 'Content-Type: application/json' \
  -d '{"business_link":"https://maps.app.goo.gl/YOUR_LINK","keyword":"coffee shop","grid_size":"5x5","spacing_km":1}'
# the same business, but with the grid centred on a second link
curl -s -X POST localhost:8000/api/scan -H 'Content-Type: application/json' \
  -d '{"business_link":"https://maps.app.goo.gl/YOUR_LINK","center_link":"https://maps.app.goo.gl/OTHER","keyword":"coffee shop"}'
# poll the scan using the returned id
curl -s localhost:8000/api/scans/<id> | python -m json.tool | head -40
```

`POST /api/scans` (the dashboard's route) and `POST /api/scan` are the same endpoint. Both accept either field name: `business`/`business_name`, `lat`/`center_lat`, `lng`/`center_lng` and `distance_km`/`spacing_km`.

## Telegram bot

1. Create a bot with [@BotFather](https://t.me/BotFather) (`/newbot`) and copy the token.
2. `cp .env.example .env` and set `TELEGRAM_BOT_TOKEN`. Optionally set `ALLOWED_CHAT_IDS`, a comma-separated list. An unauthorized chat gets a reply with its chat id, so you can message the bot once and copy the id from there.
3. Run `python bot.py` (long polling, so you don't need a public URL).

```
/scan <business> | <keyword> | <lat>,<lng> | [grid_size=3x3] | [spacing_km=1.5]
/scan Kopi Kenangan | coffee shop | -6.2088,106.8456
/scan Audy Dental | dentist | -6.2297,106.8295 | 5x5 | 1
/scan https://maps.app.goo.gl/YOUR_LINK | coffee shop                       # center = business
/scan https://maps.app.goo.gl/YOUR_LINK | coffee shop | https://maps.app.goo.gl/OTHER | 5x5 | 1
/resolve https://maps.app.goo.gl/YOUR_LINK
```

The bot edits one status message as pins finish. When the scan completes it sends:
- a text summary with ARP, ATRP, SoLV and the top 5 competitors
- a heatmap PNG with north at the top and the center pin outlined
- the CSV export and the interactive HTML report as documents

The summary message also links the saved client report (see [Client reports](#client-reports)). Each finished scan is saved as JSON in `data/bot_scans/`. It is not saved to `data/scans/`, because the dashboard process marks unfinished scans in that folder as interrupted when it starts. Only `BOT_MAX_PARALLEL_SCANS` scans run at once (default 1), and further `/scan` requests wait in a queue. `BOT_ZOOM` sets the zoom for each pin (default 15).

## Client reports

Every finished scan (dashboard or `/scan`) saves its HTML report to `REPORTS_DIR` as `<venue-slug>_<10 random hex>.html`. The web service serves that folder at `/reports/`, so the link is `PUBLIC_BASE_URL/reports/<file>.html`, e.g. `https://check.ryugastudio.com/reports/warung-bu-mi_3f9a1c2e7b.html`. The dashboard shows it as "Open client report", and the Telegram summary includes it. Clients open a normal web page, with no file download on iPhone Safari.

- The random part makes the URLs hard to guess, and `/reports/` has no directory listing. Anyone with a link can open that report.
- Reports older than 30 days are deleted at startup and after each scan.
- In Docker, both services write to `/app/reports`, bind-mounted from `./reports` on the VPS.

## Dashboard login

The web service asks for a username and password before it shows the dashboard or answers any API call. Only `/login`, `/logout`, `/health` and `/reports/...` (the client reports) work without signing in. A browser that isn't signed in is sent to `/login?next=<page>`. API calls (`/api/...`, or anything sent with `Accept: application/json` or `X-Requested-With`) get `401` instead.

Production setup (`.env` / the `ENV_FILE` secret):

```bash
python -m app.auth                                             # prints AUTH_PASSWORD_HASH=pbkdf2_sha256:...
python -c "import secrets; print(secrets.token_urlsafe(48))"   # value for SESSION_SECRET_KEY
```

```env
AUTH_USERNAME=admin
AUTH_PASSWORD_HASH=pbkdf2_sha256:600000:...
SESSION_SECRET_KEY=<random 48+ chars>
FORWARDED_ALLOW_IPS=*
```

- Sessions are a signed cookie (`HttpOnly`, `SameSite=Lax`, `Secure` unless `ENV=dev`), valid for 7 days from sign-in. Changing the password or username signs everyone out, and so does changing `SESSION_SECRET_KEY`.
- After 5 failed attempts in 15 minutes from one IP or for one username, sign-in is locked for 30 s, doubling with each further failure up to 15 min. `FORWARDED_ALLOW_IPS=*` lets uvicorn see the real client IP behind the proxy. Without it, all visitors count as one IP.
- `/docs`, `/redoc` and `/openapi.json` only exist with `ENV=dev`. Even then they need a login.
- For scripts, set `API_ACCESS_KEY` and send it as the `X-API-Key` header.
- With neither `AUTH_PASSWORD_HASH` nor `AUTH_PASSWORD` set, nobody can sign in. `AUTH_PASSWORD` (plain text) is meant for local runs.

## Deploy (Docker Compose on a VPS)

`docker-compose.yml` runs two services from one image: `web`, the dashboard on `127.0.0.1:8000`, and `bot`, the Telegram bot. `./data` and `./reports` are bind-mounted, so scans survive rebuilds.

Every push to `main` runs [.github/workflows/deploy.yml](.github/workflows/deploy.yml). You can also start it by hand from the Actions tab. It SSHes into the VPS and pipes in [scripts/deploy.sh](scripts/deploy.sh), which:
1. syncs `~/local-grid-tracker` to `origin/main`
2. writes the `ENV_FILE` secret to `.env` (mode 600)
3. runs `docker compose up -d --build --remove-orphans`
4. prints `ps` and the last 20 log lines, and fails the job if any service isn't running

The VPS needs `git`, Docker with the compose plugin, and a deploy user in the `docker` group. A reverse proxy (Nginx, Caddy, …) terminates HTTPS for `check.ryugastudio.com` and forwards to `127.0.0.1:8000`. The app has its own login (see [Dashboard login](#dashboard-login)), so the proxy needs no auth rules: `/reports/` stays public for clients, everything else asks for a login.

Secrets: `VPS_HOST`, `VPS_USER`, `VPS_SSH_KEY` (private key), `ENV_FILE` (full `.env` contents). Optional: `VPS_PORT`, `VPS_KNOWN_HOSTS`.

## Configuration (environment variables)

| Variable | Default | Meaning |
|---|---|---|
| `ENV` | *(production)* | `dev` for local runs: cookie without `Secure`, `/docs` enabled |
| `AUTH_USERNAME` / `AUTH_PASSWORD_HASH` | *(unset)* | dashboard login; hash from `python -m app.auth` (`AUTH_PASSWORD` = plain-text dev fallback) |
| `SESSION_SECRET_KEY` | *(random per start)* | signs the session cookie; set it, or every restart signs users out |
| `API_ACCESS_KEY` | *(unset)* | optional `X-API-Key` for scripts calling `/api/...` |
| `GOOGLE_GL` | `id` | default country code (can be changed per scan in the UI) |
| `GOOGLE_HL` | `en` | default interface language |
| `PROXY_URL` | *(unset)* | e.g. `http://user:pass@host:port` or `socks5h://host:1080` |
| `SCAN_CONCURRENCY` | `3` | pins requested at the same time (`asyncio.Semaphore`) |
| `DELAY_MIN` / `DELAY_MAX` | `0.8` / `1.8` | random jitter in seconds before each request |
| `SCAN_RETRIES` | `2` | retries with exponential backoff (~2 s, ~4 s) on 429, block, network error or empty payload |
| `PUBLIC_BASE_URL` | `https://check.ryugastudio.com` | base of report links (`…/reports/<file>.html`); set `http://localhost:8000` locally |
| `REPORTS_DIR` | `./reports` (`/app/reports` in Docker) | where finished reports are saved and served from |
| `FETCH_REVIEWS` | `0` | `1` reads review velocity / owner reply rate for the target + top 3 competitors |
| `SERPER_API_KEY` | *(unset)* | Serper.dev key used as the review source (Google's own review RPC answers 403) |
| `REVIEW_SAMPLE` / `REVIEW_COMPETITORS` | `20` / `3` | newest reviews read per venue / competitors besides the target (4 venues max) |

Example: `PROXY_URL=socks5h://127.0.0.1:1080 GOOGLE_GL=us uvicorn app.main:app --port 8000`

## How it works

- **Request:** `GET https://www.google.com/search?tbm=map&authuser=0&hl=en&q=<keyword>&pb=<viewport>`, using a fresh cookie-less `AsyncSession(impersonate="chrome")` per pin so no location is carried over in cookies.
- **`pb` viewport:** `!4m12!1m3!1d<altitude_m>!2d<lng>!3d<lat>!2m3!1f0!2f0!3f0!3m2!1i1024!2i768!4f13.1!7i20!8i0!10b1`.
  - The altitude is computed from the zoom: 156543.03 × cos(lat) ÷ 2^zoom × 768 px.
  - `!7i20!8i0` asks for 20 results starting at offset 0.
- **Response:** the parser strips `)]}'` (and the older `{"d": …}` wrapper), then reads `data[0][1][1:]`. Each business record is at `item[14]`. The index map is documented at the top of [app/scraper.py](app/scraper.py).
- **Viewport check:** Google echoes the viewport center back in `data[1][0]`. The app stores the distance from the requested pin as `viewport_shift_km`. The pin's sidebar shows a warning when it is over 1 km, which usually means the keyword contains a place name and Google moved the map.
- **Rank:** the target's 1-based position among organic listings, or `20+`. Entries without a business record are skipped. A Place ID (`ChIJ…`), CID or `0x…:0x…` data id must match exactly. A name match ignores case, accents and punctuation, and allows containment.
- **Metrics:**
  - **ARP:** average rank where the business was found.
  - **ATRP:** average over all pins, with 20+ counted as 21.
  - **SoLV:** % of pins in the top 3.

## Caveats

- **Undocumented endpoint:** `tbm=map` and its array indices aren't documented by Google and can change without notice. If results come back empty or the parser fails, run `python cli_test.py … --dump raw.txt` and compare against the index map in `scraper.py`.
- **Result variation:** Google sometimes returns a slightly different order for the same coordinate. In testing, about 1 in 4 repeat requests shuffled the top 5. Treat a single scan as a snapshot and compare trends across scans.
- **IP location:** results are localized by the `pb` viewport. If the viewport is malformed or too small, Google mixes in businesses near your IP. Each result therefore gets a `distance_km` from its pin, and results beyond `max(MIN_RESULT_RADIUS_KM=10, 3 × viewport half-diagonal)` are dropped before ranking (override with `MAX_RESULT_KM`). Do not add extra blocks to the `pb` string; see the module docstring in `app/scraper.py`. `gl` is no longer sent.
- **Blocking:** captcha and "unusual traffic" pages are detected and reported as pin errors. The app doesn't try to get past them. If you see them, slow down (lower concurrency, bigger delays) or wait.
- **Terms of Service:** scraping Google may break Google's Terms of Service. Keep volume modest.
