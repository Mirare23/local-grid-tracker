"""Browserless Google Maps scraper using Google's `tbm=map` search endpoint.

One GET per grid pin:
    https://www.google.com/search?tbm=map&authuser=0&hl=en&q=<kw>&pb=<viewport>

The `pb` string pins the map viewport to the grid coordinate + zoom, and requests
20 results from offset 0 (`!7i20!8i0`). The response is `)]}'`-prefixed JSON.

Response layout (verified 2026-12 against live responses):
    data[1][0]          -> echoed viewport [altitude_m, lng, lat]
    data[0][1][0]       -> query metadata (no business)
    data[0][1][1:]      -> ordered results; business record at item[14]:
        [11] name             [4][7] rating      [4][8] review count
        [13] categories       [39] full address  [18] "name, address"
        [10] data_id 0x..:0x.. (cid = int(second hex part))
        [78] place_id ChIJ..  [9][2]/[9][3] lat/lng
        [7][0] website        [178][0][0] phone
Google changes these without notice; if parsing breaks, run `python cli_test.py --dump`.

Location accuracy (verified 2026-12, live A/B from an IP in Bali):
  * Any extra pb block after `!10b1` (e.g. `!12m8!1m1!18b1!2m3!5m1!6e2!20e3`) makes Google
    reject the viewport and answer for the requester's IP location with 0 results.
  * A viewport shorter than the real 768 px (e.g. altitude = m/px * 600) lets IP-local
    businesses leak into the list (~950 km away). Keep altitude = m/px * VIEW_H.
  * The tbm=map payload carries no sponsored/ad marker; leaked out-of-area rows are
    structurally identical to organic ones, so they are dropped by distance from the pin.
  * `gl` had no measurable effect on location and is not sent.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import math
import os
import random
import re
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union
from urllib.parse import parse_qs, unquote, unquote_plus, urljoin, urlsplit

from curl_cffi.requests import AsyncSession
from curl_cffi.requests.exceptions import RequestException

from .grid import haversine_km
from .ranking import MAX_RANK, find_rank, is_target

log = logging.getLogger("scraper")

SEARCH_URL = "https://www.google.com/search"
VIEW_W, VIEW_H = 1024, 768
XSSI_PREFIX = ")]}'"


class ScraperError(Exception):
    pass


class BlockedError(ScraperError):
    """HTTP 429 / google.com/sorry captcha page / consent wall."""


class ViewportIgnoredError(ScraperError):
    """Google answered for a different location than the pin (not retried: deterministic)."""


# Max distance between the requested pin and the viewport Google echoes back before the
# results are considered to belong to another location.
MAX_VIEWPORT_SHIFT_KM = float(os.getenv("MAX_VIEWPORT_SHIFT_KM", "2"))
# Floor for the per-result distance filter (see max_result_km). MAX_RESULT_KM overrides it outright.
MIN_RESULT_RADIUS_KM = float(os.getenv("MIN_RESULT_RADIUS_KM", "10"))
_MAX_RESULT_KM_ENV = os.getenv("MAX_RESULT_KM")

# "near me"-style phrases make Google search around the requester's IP location and
# ignore the pb viewport. The pin itself is the "me", so these are removed from the query.
_NEAR_ME_RE = re.compile(
    r"\b(?:near\s*(?:by\s*)?me|nearby\s+me|close\s+(?:to|by)\s+me|around\s+me|"
    r"near\s+my\s+location|near\s+here|"
    r"(?:di\s*)?dekat\s+(?:saya|sini|aku|gue|gw)|terdekat\s+(?:dari\s+)?(?:saya|sini)|"
    r"sekitar\s+(?:saya|sini)|deket\s+(?:saya|sini|aku|gue|gw))\b",
    re.I,
)


def clean_keyword(keyword: str) -> str:
    """Remove phrases that override the viewport with IP location ("laundry near me" -> "laundry")."""
    cleaned = " ".join(_NEAR_ME_RE.sub(" ", keyword).split())
    return cleaned or keyword.strip()


# --------------------------------------------------------------------- pb builder
def viewport_altitude(lat: float, zoom: float, height_px: int = VIEW_H) -> float:
    """Meters of ground covered by the viewport height at `zoom` (Web Mercator)."""
    return 156543.03392 * math.cos(math.radians(lat)) / (2 ** zoom) * height_px


DEFAULT_ZOOM = 15


def build_pb(lat: float, lng: float, zoom: float = DEFAULT_ZOOM, offset: int = 0, count: int = 20) -> str:
    alt = viewport_altitude(lat, zoom)
    return (
        "!4m12"
        f"!1m3!1d{alt:.4f}!2d{lng:.7f}!3d{lat:.7f}"   # camera: altitude, lng, lat
        "!2m3!1f0!2f0!3f0"                             # heading / tilt
        f"!3m2!1i{VIEW_W}!2i{VIEW_H}"                  # viewport px
        "!4f13.1"                                      # field of view
        f"!7i{count}!8i{offset}"                       # page size, offset
        "!10b1"                                        # nothing after this: see module doc
    )


def max_result_km(zoom: float, lat: float = 0.0) -> float:
    """Farthest a result may be from the pin before it is treated as out-of-area leakage.

    3x the viewport half-diagonal (z14 ~18 km, z15 ~9 km at the equator), never below
    MIN_RESULT_RADIUS_KM so sparse keywords keep legitimately distant results.
    """
    h = viewport_altitude(lat, zoom) / 1000
    half_diag = math.hypot(h * VIEW_W / VIEW_H, h) / 2
    return max(MIN_RESULT_RADIUS_KM, 3 * half_diag)


# --------------------------------------------------------------------- parsing
def _get(obj: Any, *path: int) -> Any:
    for k in path:
        if not isinstance(obj, list) or len(obj) <= k:
            return None
        obj = obj[k]
    return obj


def decode_payload(text: str) -> Any:
    """Strip anti-XSSI prefix (and the older {"d": ")]}'..."} wrapper) and parse JSON."""
    t = (text or "").strip()
    if t.endswith('/*""*/'):
        t = t[:-6].rstrip()
    if t.startswith("{"):
        try:
            t = json.loads(t).get("d", "")
        except ValueError as e:
            raise ScraperError("unparseable wrapped response") from e
    if not t.startswith(XSSI_PREFIX):
        lowered = t[:2000].lower()
        if "unusual traffic" in lowered or "/sorry/" in lowered or "captcha" in lowered:
            raise BlockedError("Google returned a captcha / unusual-traffic page")
        if "consent" in lowered:
            raise BlockedError("Google returned a consent page (try a different gl/hl or a proxy)")
        raise ScraperError("response is not tbm=map JSON")
    t = t[len(XSSI_PREFIX):].lstrip()
    try:
        return json.loads(t)
    except ValueError as e:
        raise ScraperError("invalid JSON after XSSI prefix") from e


def _to_float(v: Any) -> Optional[float]:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _to_int(v: Any) -> Optional[int]:
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _cid_from_data_id(data_id: str) -> str:
    try:
        return str(int(data_id.split(":")[1], 16))
    except (IndexError, ValueError):
        return ""


def parse_business(b: List) -> Optional[Dict]:
    name = _get(b, 11)
    if not isinstance(name, str) or not name.strip():
        return None
    data_id = _get(b, 10) if isinstance(_get(b, 10), str) else ""
    place_id = _get(b, 78) if isinstance(_get(b, 78), str) else ""
    cats = _get(b, 13) if isinstance(_get(b, 13), list) else []
    cats = [c for c in cats if isinstance(c, str)]
    address = _get(b, 39) if isinstance(_get(b, 39), str) else ""
    if not address and isinstance(_get(b, 18), str):
        address = _get(b, 18).split(", ", 1)[-1]
    website = _get(b, 7, 0)
    phone = _get(b, 178, 0, 0)
    return {
        "name": name.strip(),
        "place_id": place_id,
        "cid": _cid_from_data_id(data_id),
        "data_id": data_id,
        "rating": _to_float(_get(b, 4, 7)),
        "reviews_count": _to_int(_get(b, 4, 8)),
        "address": address,
        "category": cats[0] if cats else "",
        "categories": cats,
        "lat": _to_float(_get(b, 9, 2)),
        "lng": _to_float(_get(b, 9, 3)),
        "website": website if isinstance(website, str) else "",
        "phone": phone if isinstance(phone, str) else "",
        "link": f"https://www.google.com/maps/place/?q=place_id:{place_id}" if place_id else "",
    }


def parse_response(text: str, limit: int = MAX_RANK, pin: Optional[Tuple[float, float]] = None,
                   max_km: Optional[float] = None) -> Tuple[List[Dict], Optional[Tuple[float, float]]]:
    """Return (ordered local results with 1-based rank, echoed viewport (lat, lng)).

    With `pin`, each result gets `distance_km` from it; with `max_km` as well, results
    farther than that (out-of-area leakage) are dropped before ranks are assigned.
    """
    data = decode_payload(text)
    vp = _get(data, 1, 0)
    viewport = (vp[2], vp[1]) if isinstance(vp, list) and len(vp) >= 3 and _to_float(vp[1]) is not None else None

    items = _get(data, 0, 1)
    results: List[Dict] = []
    seen = set()
    if isinstance(items, list):
        for item in items:
            # Entries without a business record at [14] are metadata / non-place rows (skipped,
            # so ranks count only real listings).
            biz = parse_business(_get(item, 14)) if isinstance(_get(item, 14), list) else None
            if not biz:
                continue
            key = biz["data_id"] or biz["place_id"] or biz["name"]
            if key in seen:
                continue
            seen.add(key)
            if pin is not None:
                biz["distance_km"] = (round(haversine_km(pin[0], pin[1], biz["lat"], biz["lng"]), 3)
                                      if biz["lat"] is not None and biz["lng"] is not None else None)
                if max_km is not None and biz["distance_km"] is not None and biz["distance_km"] > max_km:
                    log.debug("dropped out-of-area result %r (%.1f km)", biz["name"], biz["distance_km"])
                    continue
            biz["rank"] = len(results) + 1
            results.append(biz)
            if len(results) >= limit:
                break
    return results, viewport


def match_target(results: Sequence[Dict], target: str) -> Union[int, str]:
    """1-based rank of the target business, or "20+" if absent from the top 20."""
    rank = find_rank(list(results), target)
    return rank if rank is not None else f"{MAX_RANK}+"


# --------------------------------------------------------------------- client
class GoogleMapsScraper:
    """Async client. Use as `async with GoogleMapsScraper() as s: await s.search(...)`."""

    def __init__(self, gl: Optional[str] = None, hl: Optional[str] = None,
                 proxy: Optional[str] = None, concurrency: Optional[int] = None,
                 delay: Optional[Tuple[float, float]] = None, retries: Optional[int] = None,
                 timeout: float = 20.0):
        # Kept for scan metadata only; not sent (see module doc).
        self.gl = (gl or os.getenv("GOOGLE_GL", "id")).lower()
        self.hl = (hl or os.getenv("GOOGLE_HL", "en")).lower()
        self.proxy = proxy if proxy is not None else (os.getenv("PROXY_URL") or None)
        self.concurrency = concurrency or int(os.getenv("SCAN_CONCURRENCY", "3"))
        self.delay = delay or (float(os.getenv("DELAY_MIN", "0.8")), float(os.getenv("DELAY_MAX", "1.8")))
        self.retries = int(os.getenv("SCAN_RETRIES", "2")) if retries is None else retries
        self.timeout = timeout
        # Created in __aenter__: on Python 3.9 a Semaphore binds to the event loop at
        # construction, which crashes when built outside a running loop (e.g. sync routes).
        self.sem: Optional[asyncio.Semaphore] = None

    async def __aenter__(self) -> "GoogleMapsScraper":
        self.sem = asyncio.Semaphore(self.concurrency)
        return self

    async def __aexit__(self, *exc) -> None:
        pass

    def new_session(self) -> AsyncSession:
        """Fresh, cookie-less session. One per request so a location Google stores in
        cookies (NID etc.) for one pin can never bias another pin."""
        kwargs: Dict[str, Any] = {"impersonate": "chrome", "timeout": self.timeout, "cookies": {}}
        if self.proxy:
            kwargs["proxy"] = self.proxy   # http://, https://, socks5://, socks5h://
        return AsyncSession(**kwargs)

    def _backoff(self, attempt: int) -> float:
        return (2 ** attempt) * 2.0 + random.uniform(0, 1.0)   # ~2s, ~4s, ...

    async def search(self, keyword: str, lat: float, lng: float, zoom: float = DEFAULT_ZOOM,
                     on_start: Optional[Callable[[], None]] = None) -> Dict:
        """Search one coordinate. Returns {"results": [...], "viewport_shift_km": float|None}.

        `on_start` runs once a concurrency slot is acquired (used to mark the pin running;
        it may raise to abort).
        """
        assert self.sem is not None, "use `async with GoogleMapsScraper()`"
        query = clean_keyword(keyword)
        params = {"tbm": "map", "authuser": "0", "hl": self.hl, "q": query, "pb": build_pb(lat, lng, zoom)}
        max_km = float(_MAX_RESULT_KM_ENV) if _MAX_RESULT_KM_ENV else max_result_km(zoom, lat)
        async with self.sem:
            if on_start:
                on_start()
            last_err: Optional[Exception] = None
            for attempt in range(self.retries + 1):
                await asyncio.sleep(random.uniform(*self.delay))   # jitter between requests
                try:
                    async with self.new_session() as session:
                        r = await session.get(SEARCH_URL, params=params)
                except RequestException as e:
                    last_err = ScraperError(f"network error: {e}")
                else:
                    try:
                        if r.status_code == 429 or "/sorry/" in str(r.url):
                            raise BlockedError(f"rate limited (HTTP {r.status_code})")
                        if r.status_code != 200:
                            raise ScraperError(f"HTTP {r.status_code}")
                        results, vp = parse_response(r.text, pin=(lat, lng), max_km=max_km)
                        shift = round(haversine_km(lat, lng, vp[0], vp[1]), 2) if vp else None
                        if shift is not None and shift > MAX_VIEWPORT_SHIFT_KM:
                            raise ViewportIgnoredError(
                                f"Google answered for a location {shift:.1f} km from this pin "
                                f"(query: {query!r}). Remove place names or 'near me' from the "
                                f"keyword, or set a proxy in this region.")
                        if results:
                            return {"results": results, "viewport_shift_km": shift, "query": query}
                        last_err = None   # empty payload -> retry, then accept as "no results"
                        empty = {"results": [], "viewport_shift_km": shift, "query": query}
                    except ViewportIgnoredError:
                        raise
                    except ScraperError as e:
                        last_err = e
                if attempt < self.retries:
                    wait = self._backoff(attempt)
                    log.info("retry %s/%s in %.1fs (%s)", attempt + 1, self.retries, wait,
                             last_err or "empty payload")
                    await asyncio.sleep(wait)
            if last_err:
                raise last_err
            return empty

    async def fetch_reviews(self, place_ref: str, limit: Optional[int] = None) -> Optional[List[Dict]]:
        """Newest-first review sample for one place, or None when it can't be read.

        `place_ref` is a data_id (0x..:0x..) or a place_id (ChIJ..). With SERPER_API_KEY
        set, reviews come from Serper's /reviews API; otherwise Google's review RPC is tried
        directly (which currently answers 403 to plain clients, giving None).

        One attempt, no retries: review data is a nice-to-have and must never slow a scan
        down or fail it. Any HTTP error, block or unexpected layout returns None, which the
        report shows as "not captured".
        """
        assert self.sem is not None, "use `async with GoogleMapsScraper()`"
        limit = limit or REVIEW_SAMPLE
        if serper_api_key():
            return await self._fetch_reviews_serper(place_ref, limit)
        if not _DATA_ID_RE.fullmatch(place_ref or ""):
            return None   # the direct RPC needs a data_id
        params = {"authuser": "0", "hl": self.hl, "pb": build_reviews_pb(place_ref, limit)}
        async with self.sem:
            await asyncio.sleep(random.uniform(*self.delay))
            try:
                async with self.new_session() as session:
                    r = await session.get(REVIEWS_URL, params=params)
                if r.status_code != 200:
                    log.info("reviews for %s: HTTP %s (not captured)", place_ref, r.status_code)
                    return None
                return parse_reviews_payload(r.text)[:limit]
            except (RequestException, ScraperError, ValueError) as e:
                log.info("reviews for %s not captured: %s", place_ref, e)
                return None

    async def lookup_place(self, name: str, address: Optional[str] = None) -> Optional[Dict]:
        """Exact-name place lookup (tbm=map at world zoom), used only to find a missing id for
        the few venues whose reviews are read. Returns the place only if its name matches."""
        assert self.sem is not None, "use `async with GoogleMapsScraper()`"
        if not (name or "").strip():
            return None
        text = f"{name}, {address}" if address else name
        async with self.sem:
            await asyncio.sleep(random.uniform(*self.delay))
            async with self.new_session() as session:
                place, _ = await _lookup_place(session, text, self.hl)
        return place if place and is_target(place, name) else None

    async def _fetch_reviews_serper(self, place_ref: str, limit: int) -> Optional[List[Dict]]:
        query = serper_place_query(place_ref)
        if query is None:
            return None
        key = serper_api_key()
        headers = {"X-API-KEY": key, "Content-Type": "application/json"}
        reviews: List[Dict] = []
        token: Optional[str] = None
        async with self.sem:
            try:
                async with self.new_session() as session:
                    # ~10 reviews per page: one request per page, at most enough pages for `limit`.
                    for _ in range(max(1, math.ceil(limit / SERPER_PAGE_SIZE))):
                        body = dict(query, sortBy="newest", hl=self.hl, gl=self.gl)
                        if token:
                            body["nextPageToken"] = token
                        r = await session.post(SERPER_REVIEWS_URL, headers=headers,
                                               data=json.dumps(body))
                        if r.status_code != 200:
                            # 401/403 bad key, 400/429 out of credits: never log the key itself.
                            log.warning("Serper reviews for %s: HTTP %s (not captured)",
                                        place_ref, r.status_code)
                            return None
                        page = parse_serper_reviews(r.json())
                        reviews += page["reviews"]
                        token = page["next"]
                        if not token or not page["reviews"] or len(reviews) >= limit:
                            break
            except (RequestException, ScraperError, ValueError) as e:
                log.info("Serper reviews for %s not captured: %s", place_ref, e)
                return None   # a partial sample would undercount the last 30 days
        return reviews[:limit]


# --------------------------------------------------------------------- reviews
# Review velocity (reviews in the last 30 days) and owner reply rate for the target and
# the top few competitors. Off unless FETCH_REVIEWS=1.
#
# Sources, in order: Serper /reviews when SERPER_API_KEY is set (fields used:
# reviews[].date / isoDate / response, nextPageToken; check with `cli_test.py --reviews`),
# else Google's own review RPC below.
#
# Direct RPC NOT YET VERIFIED against a live response (2026-12): from this client the endpoint below
# answered HTTP 403, so the layout in _review_from_record is based on the publicly known
# listugcposts structure, not on a capture. Before enabling it, run
#   python cli_test.py --reviews <data_id>
# and check the parsed dates and replies against the place's reviews on Google Maps.
# Everything downstream (date parsing, metrics, report) is layout-independent and tested.
REVIEWS_URL = "https://www.google.com/maps/rpc/listugcposts"


def fetch_reviews_enabled() -> bool:
    """FETCH_REVIEWS=1, read at call time: the web app loads .env after some imports, and a
    flag frozen at import time silently disabled reviews in full scans."""
    return os.getenv("FETCH_REVIEWS", "0").strip().lower() in ("1", "true", "yes", "on")


def review_source() -> str:
    """"serper" when SERPER_API_KEY is set, else "direct" (Google's RPC, currently 403)."""
    return "serper" if serper_api_key() else "direct"


def extract_data_id(*texts: Any) -> Optional[str]:
    """First 0x..:0x.. data_id found in Maps URLs / place fields (link, resolved_url, ...)."""
    for t in texts:
        if isinstance(t, str) and t:
            m = _DATA_ID_RE.search(unquote(t))
            if m:
                return m.group(1).lower()
    return None
REVIEW_SAMPLE = int(os.getenv("REVIEW_SAMPLE", "20"))   # reviews read per place, newest first

# Serper (https://serper.dev) /reviews: the working source while the direct RPC answers 403.
# Costs one Serper credit per page of ~10 reviews, so REVIEW_SAMPLE=20 is 2 credits per venue.
SERPER_REVIEWS_URL = "https://google.serper.dev/reviews"
SERPER_PAGE_SIZE = 10
_PLACE_ID_RE = re.compile(r"^ChIJ[\w-]{10,}$")


def serper_api_key() -> str:
    """Read at call time, so a .env loaded after import (cli_test.py) still counts."""
    return os.getenv("SERPER_API_KEY", "").strip()


def serper_place_query(place_ref: str) -> Optional[Dict[str, str]]:
    """Serper place selector: {"cid": "<decimal>"} from a data_id, {"placeId": ..} from a
    ChIJ place id, else None."""
    ref = (place_ref or "").strip()
    if _DATA_ID_RE.fullmatch(ref):
        cid = _cid_from_data_id(ref)
        return {"cid": cid} if cid else None
    if _PLACE_ID_RE.match(ref):
        return {"placeId": ref}
    if re.fullmatch(r"\d{6,}", ref):
        return {"cid": ref}
    return None


def _iso_seconds(value: Any) -> Optional[float]:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        d = dt.datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.timezone.utc)
    return d.timestamp()


def _has_owner_response(resp: Any) -> bool:
    if isinstance(resp, str):
        return bool(resp.strip())
    if isinstance(resp, dict):
        return any(isinstance(resp.get(k), str) and resp[k].strip()
                   for k in ("snippet", "text", "response", "content"))
    return bool(resp) and not isinstance(resp, (int, float))


def parse_serper_reviews(data: Any) -> Dict[str, Any]:
    """{"reviews": [normalized], "next": token|None} from a Serper /reviews response.

    Each review: `isoDate` (exact, preferred) -> timestamp, `date` ("2 weeks ago") -> when,
    a non-empty `response` -> owner_reply. Raises ScraperError if `reviews` isn't a list.
    """
    if not isinstance(data, dict):
        raise ScraperError("unexpected Serper response")
    items = data.get("reviews")
    if items is None:
        items = []
    if not isinstance(items, list):
        raise ScraperError("unexpected Serper reviews layout")
    out = []
    for it in items:
        if not isinstance(it, dict):
            continue
        out.append({"when": it.get("date") if isinstance(it.get("date"), str) else None,
                    "timestamp": _iso_seconds(it.get("isoDate")),
                    "owner_reply": _has_owner_response(it.get("response"))})
    token = data.get("nextPageToken")
    return {"reviews": out, "next": token if isinstance(token, str) and token else None}


def build_reviews_pb(data_id: str, count: int = REVIEW_SAMPLE) -> str:
    return (f"!1m7!1s{data_id}!3s!6m4!4m1!1e1!4m1!1e3!2m2!1i{count}!2s!5m2!1s!7e81"
            "!8m9!2b1!3b1!5b1!7b1!12m4!1b1!2b1!4m1!1e1!11m0"
            "!13m1!1e2")                                   # sort: 2 = newest first


_REL_AGE_RE = re.compile(r"\b(a|an|one|\d+)\s+(second|minute|hour|day|week|month|year)s?\s+ago\b", re.I)
_RECENT_WORDS_RE = re.compile(r"\b(just now|moments? ago|today|yesterday)\b", re.I)
_EXACT_DATE_FORMATS = ("%Y-%m-%d", "%b %d, %Y", "%B %d, %Y", "%d %b %Y", "%d %B %Y")
_UNIT_DAYS = {"second": 0, "minute": 0, "hour": 0, "day": 1, "week": 7}


def _epoch_seconds(ts: Any) -> Optional[float]:
    """Unix time from s / ms / µs epoch numbers (Google uses µs); None if implausible."""
    if not isinstance(ts, (int, float)) or isinstance(ts, bool) or ts <= 0:
        return None
    for div in (1e6, 1e3, 1.0):
        sec = ts / div
        if 946684800 <= sec <= 4102444800:          # 2000-01-01 .. 2100-01-01
            return sec
    return None


def _exact_date_seconds(text: str) -> Optional[float]:
    t = re.sub(r"^\s*(?:edited\s+)?", "", text or "", flags=re.I).strip()
    for fmt in _EXACT_DATE_FORMATS:
        try:
            return dt.datetime.strptime(t, fmt).replace(tzinfo=dt.timezone.utc).timestamp()
        except ValueError:
            continue
    return None


def review_within_days(when: Optional[str], timestamp: Any = None, days: int = 30,
                       now: Optional[float] = None) -> Optional[bool]:
    """Whether a review is at most `days` old. None when its age can't be read.

    An exact timestamp or date wins. Relative strings ("3 days ago", "a week ago",
    "2 weeks ago", "Edited 3 weeks ago") are counted by their stated age. "a month ago",
    "N months ago" and "years ago" are treated as older than 30 days, because Google
    switches to months once a review is roughly four weeks old.
    """
    now = time.time() if now is None else now
    sec = _epoch_seconds(timestamp)
    if sec is None and when:
        sec = _exact_date_seconds(when)
    if sec is not None:
        return (now - sec) / 86400 <= days   # clock skew (slightly future) counts as recent
    if not when:
        return None
    if _RECENT_WORDS_RE.search(when):
        return True
    m = _REL_AGE_RE.search(when)
    if not m:
        return None
    qty = 1 if m.group(1).lower() in ("a", "an", "one") else int(m.group(1))
    unit = m.group(2).lower()
    if unit in ("month", "year"):
        return False
    return qty * _UNIT_DAYS[unit] <= days


def compute_review_metrics(reviews: Optional[List[Dict]], *, newest_first: bool = True,
                           sample_limit: Optional[int] = None,
                           now: Optional[float] = None) -> Dict[str, Any]:
    """reviews_last_30_days and owner_reply_rate_pct from a review sample.

    `reviews` items: {"when": "2 weeks ago" | None, "timestamp": epoch | None,
    "owner_reply": bool}. None (fetch failed) gives None for both metrics.

    * reviews_last_30_days needs a newest-first sample (otherwise None). If every review
      in a full sample is recent, the true count may be higher: `reviews_last_30_days_capped`
      is set so the report can show "20+". If fewer than half the dates can be read, the
      count is unreliable and is None.
    * owner_reply_rate_pct = round(replied / sampled * 100, 1), None for an empty sample.
    """
    out: Dict[str, Any] = {"reviews_last_30_days": None, "reviews_last_30_days_capped": False,
                           "owner_reply_rate_pct": None, "sampled_reviews": 0}
    if reviews is None:
        return out
    n = len(reviews)
    out["sampled_reviews"] = n
    if n:
        replied = sum(1 for r in reviews if r.get("owner_reply"))
        out["owner_reply_rate_pct"] = round(replied / n * 100, 1)
    if newest_first:
        flags = [review_within_days(r.get("when"), r.get("timestamp"), now=now) for r in reviews]
        known = [f for f in flags if f is not None]
        if n == 0:
            out["reviews_last_30_days"] = 0
        elif len(known) * 2 >= n:
            out["reviews_last_30_days"] = sum(1 for f in known if f)
            out["reviews_last_30_days_capped"] = bool(
                sample_limit and n >= sample_limit and flags[-1] is True)
    return out


def _first_age_string(node: Any, depth: int = 0) -> Optional[str]:
    if isinstance(node, str):
        return node if (_REL_AGE_RE.search(node) or _RECENT_WORDS_RE.search(node)) and len(node) < 40 else None
    if isinstance(node, list) and depth < 3:
        for x in node:
            hit = _first_age_string(x, depth + 1)
            if hit:
                return hit
    return None


def _review_from_record(rv: List) -> Dict[str, Any]:
    """UNVERIFIED layout (see section comment). rv = one review record:
        [1][2]          created timestamp (µs)
        [1][6]          relative age, e.g. "2 weeks ago" (searched shallowly in [1])
        [3][14][0][0]   owner response text (present only when the owner replied)
    """
    meta = _get(rv, 1)
    reply = _get(rv, 3, 14, 0, 0)
    return {"when": _first_age_string(meta), "timestamp": _get(meta, 2),
            "owner_reply": isinstance(reply, str) and bool(reply.strip())}


def parse_reviews_payload(text: str) -> List[Dict]:
    """Normalized reviews from a listugcposts response. Raises ScraperError when the layout
    doesn't look as expected, so a changed format yields "not captured", not wrong numbers."""
    data = decode_payload(text)
    records = _get(data, 2)
    if records is None:
        return []          # place without reviews
    if not isinstance(records, list):
        raise ScraperError("unexpected reviews layout")
    out = [_review_from_record(_get(w, 0)) for w in records if isinstance(_get(w, 0), list)]
    if records and (not out or not any(r["when"] or _epoch_seconds(r["timestamp"]) for r in out)):
        raise ScraperError("review dates not found: layout changed?")
    return out



# --------------------------------------------------------------------- share-link resolver
# Turns any Google Maps link (maps.app.goo.gl share link, /maps/place/ URL, ?q=, ?cid=,
# ftid=) into {"name", "lat", "lng", "resolved_url", ...}. Used by the web API and bot.py.
#
# Sources, best first (verified 2026-12):
#   * `!3d<lat>!4d<lng>` in the URL `data=` block: the place's own pin.
#   * place id in the URL (`!1s0x..:0x..`, `ftid=`, `cid=`): /maps/preview/place returns
#     the same business record layout as tbm=map item[14], with exact name + pin.
#   * `@lat,lng` (map camera, ~ the place) or a numeric `q=`/`ll=`.
#   * name only (`/maps/place/<Name>` or text `q=`): tbm=map search at world zoom, which
#     answers a specific name with that single place.
# Never used: the Maps page's APP_INITIALIZATION_STATE / og:image center. Both are the
# requester's IP location, not the place.
#
# Short links (maps.app.goo.gl), verified 2026-12 on a live link: desktop browser
# fingerprints (chrome / safari / firefox impersonation, with or without a CONSENT cookie)
# get a 200 "open in app" JS page that contains no destination URL. Mobile fingerprints
# (safari_ios, chrome_android) and plain clients get a normal 302 to the /maps/place/ URL,
# and a clean 404 for dead links. Short links are therefore opened as a mobile browser.

class LinkResolveError(ScraperError):
    """The link is not a Google Maps link, or no location could be extracted from it."""


PREVIEW_PLACE_URL = "https://www.google.com/maps/preview/place"
_SHORT_HOSTS = {"maps.app.goo.gl", "goo.gl", "g.co"}
_GOOGLE_HOST_RE = re.compile(r"(?:^|\.)google\.(?:[a-z]{2,3}|com?\.[a-z]{2})$")
_NUM = r"(-?\d{1,3}(?:\.\d+)?)"
_PIN_RE = re.compile(rf"!3d{_NUM}!4d{_NUM}")
# Dropped pin: /maps/search/-8.72,+115.18 or /maps/place/-8.72,115.18 (exact coordinates)
_DROPPED_PIN_RE = re.compile(rf"/maps/(?:search|place)/{_NUM},[\s+]*{_NUM}(?:[/?#]|$)")
_AT_RE = re.compile(rf"@{_NUM},{_NUM}")
_LATLNG_RE = re.compile(rf"^\s*(?:loc:\s*)?{_NUM}\s*,\s*{_NUM}\s*$")
_DATA_ID_RE = re.compile(r"(0x[0-9a-f]{1,16}:0x[0-9a-f]{1,16})", re.I)
_URL_DATA_ID_RE = re.compile(r"!1s(0x[0-9a-f]{1,16}:0x[0-9a-f]{1,16})", re.I)
_PLACE_SEG_RE = re.compile(r"/maps/place/([^/@?#]+)")
_URL_IN_TEXT_RE = re.compile(r"https?://[^\s<>\"']+", re.I)
_BARE_LINK_RE = re.compile(r"(?:^|\s)((?:maps\.app\.goo\.gl|goo\.gl/maps|(?:www\.|maps\.)?google\.[a-z.]{2,6}/maps)\S*)", re.I)
_META_RE = re.compile(r"<meta\b[^>]*>", re.I)
_REFRESH_RE = re.compile(r"""http-equiv=["']?refresh["']?[^>]*content=["'][^"']*url=([^"'>]+)""", re.I)
_LINK_TAG_RE = re.compile(r"<link\b[^>]*>", re.I)
# Clients tried for short links, in order (None = curl_cffi without impersonation).
_SHORT_LINK_CLIENTS: Tuple[Optional[str], ...] = ("safari_ios", "chrome_android", None)
_BROWSER_HEADERS = {"Accept-Language": "en-US,en;q=0.9"}
_CONSENT_COOKIES = {"CONSENT": "YES+cb.20260101-00-p0.en+FX+111"}   # skips the EU consent wall

_resolve_cache: Dict[str, Tuple[float, Dict]] = {}
_RESOLVE_TTL_S = 3600.0


def extract_link(text: Optional[str]) -> Optional[str]:
    """First Google Maps-looking URL in free text (share sheets add a title line), or None."""
    text = (text or "").strip()
    m = _URL_IN_TEXT_RE.search(text)
    if m:
        return m.group(0).rstrip(").,;!>]")
    m = _BARE_LINK_RE.search(text)
    return ("https://" + m.group(1).rstrip(").,;!>]")) if m else None


def looks_like_gmaps_link(text: Optional[str]) -> bool:
    link = extract_link(text)
    if not link:
        return False
    host = (urlsplit(link).hostname or "").lower()
    return host in _SHORT_HOSTS or bool(_GOOGLE_HOST_RE.search(host))


def _require_google_host(url: str) -> str:
    """Only Google hosts are fetched (the API takes user URLs: no open proxy / SSRF)."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or not (host in _SHORT_HOSTS or _GOOGLE_HOST_RE.search(host)):
        raise LinkResolveError("Not a Google Maps link (expected maps.app.goo.gl/… or google.com/maps/…).")
    return host


def _valid_coords(lat: float, lng: float) -> bool:
    return -90 <= lat <= 90 and -180 <= lng <= 180 and not (lat == 0 and lng == 0)


def _name_from_segment(seg: str) -> Optional[str]:
    name = unquote_plus(seg).strip()
    # "/maps/place/-6.17,106.82" or DMS "6°10'31.1"S 106°49'37.6"E" are coordinates, not names
    if not name or _LATLNG_RE.match(name) or "°" in name:
        return None
    return name


def parse_gmaps_url(url: str) -> Dict[str, Any]:
    """Offline parse of a (long) Google Maps URL. No network."""
    parts = urlsplit(url)
    qs = {k: v[0] for k, v in parse_qs(parts.query).items() if v}
    # EU consent wall: consent.google.com/?continue=<real maps url>
    if (parts.hostname or "").startswith("consent.") and qs.get("continue"):
        return parse_gmaps_url(qs["continue"])

    text = unquote(url)
    out: Dict[str, Any] = {"name": None, "lat": None, "lng": None, "coords_source": None,
                           "data_id": None, "cid": None, "place_id": None, "query": None}
    m = _PIN_RE.search(text) or _DROPPED_PIN_RE.search(unquote_plus(parts.path) + "/")
    if m:
        out.update(lat=float(m.group(1)), lng=float(m.group(2)), coords_source="pin")
    else:
        m = _AT_RE.search(text)
        if m:
            out.update(lat=float(m.group(1)), lng=float(m.group(2)), coords_source="viewport")

    q = qs.get("q") or qs.get("query") or qs.get("destination") or ""
    for key in ("q", "query", "ll", "center"):
        mm = _LATLNG_RE.match(qs.get(key, ""))
        if mm and out["lat"] is None:
            out.update(lat=float(mm.group(1)), lng=float(mm.group(2)), coords_source="query")
    if out["lat"] is not None and not _valid_coords(out["lat"], out["lng"]):
        out.update(lat=None, lng=None, coords_source=None)

    seg = _PLACE_SEG_RE.search(parts.path)
    if seg:
        out["name"] = _name_from_segment(seg.group(1))
    if q and not _LATLNG_RE.match(q):
        if q.startswith("place_id:"):
            out["place_id"] = q.split(":", 1)[1].strip()
        else:
            out["query"] = q.strip()
    out["place_id"] = out["place_id"] or qs.get("query_place_id") or None

    m = _URL_DATA_ID_RE.search(text) or _DATA_ID_RE.fullmatch(qs.get("ftid", "").strip())
    if m:
        out["data_id"] = m.group(1).lower()
    cid = qs.get("cid", "").strip()
    if cid.isdigit():
        out["cid"] = cid
    elif out["data_id"]:
        out["cid"] = _cid_from_data_id(out["data_id"]) or None
    return out


def _tag_attr(html_text: str, tag_re: "re.Pattern[str]", key: str, value: str, attr: str) -> Optional[str]:
    """Value of `attr` on the first tag where `key` == `value` (attributes in any order)."""
    import html as _html
    for tag in tag_re.findall(html_text or ""):
        if re.search(rf"""\b{key}=["']{re.escape(value)}["']""", tag, re.I):
            m = re.search(rf"""\b{attr}=["']([^"']*)["']""", tag, re.I)
            if m:
                return _html.unescape(m.group(1)).strip()
    return None


def _og_title(html_text: str) -> Optional[str]:
    title = _tag_attr(html_text, _META_RE, "property", "og:title", "content")
    if not title:
        return None
    title = re.sub(r"\s+[·-]\s+Google Maps$", "", title).strip()
    # generic page title, or a dropped pin titled with its coordinates
    if (not title or title.lower() in ("google maps", "dropped pin") or _LATLNG_RE.match(title)
            or "°" in title):
        return None
    return title.split(" · ")[0].strip()


def _html_candidate_urls(base: str, html_text: str) -> List[str]:
    """og:url, <link rel=canonical> and meta-refresh targets (JS/meta redirects)."""
    out = []
    for raw in (_tag_attr(html_text, _META_RE, "property", "og:url", "content"),
                _tag_attr(html_text, _LINK_TAG_RE, "rel", "canonical", "href")):
        if raw:
            out.append(urljoin(base, raw))
    m = _REFRESH_RE.search((html_text or "")[:20000])
    if m:
        import html as _html
        out.append(urljoin(base, _html.unescape(m.group(1).strip())))
    return out


def _is_short(url: str) -> bool:
    return (urlsplit(url).hostname or "").lower() in _SHORT_HOSTS


def _has_location_info(info: Dict) -> bool:
    return bool(info["lat"] is not None or info["data_id"] or info["cid"] or info["name"] or info["query"])


def _session(timeout: float, impersonate: Optional[str] = "chrome") -> AsyncSession:
    kwargs: Dict[str, Any] = {"timeout": timeout, "allow_redirects": False,
                              "headers": dict(_BROWSER_HEADERS), "cookies": dict(_CONSENT_COOKIES)}
    if impersonate:
        kwargs["impersonate"] = impersonate
    if os.getenv("PROXY_URL"):
        kwargs["proxy"] = os.getenv("PROXY_URL")
    return AsyncSession(**kwargs)


async def _follow(session: AsyncSession, url: str, max_hops: int = 8) -> Tuple[str, str]:
    """Follow HTTP and HTML (meta refresh / og:url / canonical) redirects one hop at a time,
    checking every hop against the Google allowlist. Stops without fetching as soon as the
    URL itself carries a location (the Maps page HTML adds nothing reliable)."""
    seen = set()
    for _ in range(max_hops):
        _require_google_host(url)
        if not _is_short(url) and _has_location_info(parse_gmaps_url(url)):
            return url, ""
        seen.add(url)
        try:
            r = await session.get(url, allow_redirects=False)
        except RequestException as e:
            raise ScraperError(f"network error while opening the link: {e}") from None
        loc = r.headers.get("location")
        if r.status_code in (301, 302, 303, 307, 308) and loc:
            url = urljoin(url, loc)
            continue
        body = r.text if r.status_code == 200 else ""
        nxt = next((c for c in _html_candidate_urls(url, body) if c not in seen and looks_like_gmaps_link(c)), None)
        if nxt:
            url = nxt
            continue
        if r.status_code == 404:
            raise LinkResolveError("This share link doesn't exist (HTTP 404). Copy it again from Google Maps.")
        if r.status_code == 429 or "/sorry/" in url:
            raise BlockedError(f"rate limited by Google while opening the link (HTTP {r.status_code})")
        return url, body
    raise LinkResolveError("Too many redirects while opening the link.")


async def _fetch_place(session: AsyncSession, data_id: str, hl: str) -> Optional[Dict]:
    """Exact place record by id via /maps/preview/place (world camera: no IP dependence)."""
    pb = f"!1m14!1s{data_id}!3m12!1m3!1d20000000!2d0!3d0!2m3!1f0!2f0!3f0!3m2!1i1024!2i768!4f13.1"
    try:
        r = await session.get(PREVIEW_PLACE_URL, params={"authuser": "0", "hl": hl, "pb": pb})
        if r.status_code != 200:
            return None
        biz = _get(decode_payload(r.text), 6)
        return parse_business(biz) if isinstance(biz, list) else None
    except (RequestException, ScraperError, ValueError):
        return None


async def _lookup_place(session: AsyncSession, text: str, hl: str) -> Tuple[Optional[Dict], int]:
    """Name -> best place via tbm=map at world zoom. Returns (place, number of candidates)."""
    params = {"tbm": "map", "authuser": "0", "hl": hl, "q": clean_keyword(text), "pb": build_pb(0.0, 0.0, 3)}
    try:
        r = await session.get(SEARCH_URL, params=params)
        if r.status_code != 200:
            return None, 0
        results, _ = parse_response(r.text)
    except (RequestException, ScraperError, ValueError):
        return None, 0
    results = [x for x in results if x["lat"] is not None]
    return (results[0] if results else None), len(results)


async def _open_link(link: str, timeout: float) -> Tuple[str, Dict[str, Any]]:
    """Fetch a link that has no usable location in it (short links). Returns the resolved
    URL and the parsed info of the best candidate URL (final URL, og:url, canonical)."""
    clients = _SHORT_LINK_CLIENTS if _is_short(link) else ("chrome",)
    for client in clients:
        async with _session(timeout, client) as s:
            resolved, body = await _follow(s, link)
        if _is_short(resolved):
            log.info("short link stayed on %s with client %s (app interstitial), trying next",
                     urlsplit(resolved).hostname, client or "plain")
            continue
        cands = [resolved] + [c for c in _html_candidate_urls(resolved, body)
                              if looks_like_gmaps_link(c) and not _is_short(c)]
        infos = [parse_gmaps_url(c) for c in cands]
        info = (next((i for i in infos if i["lat"] is not None), None)
                or next((i for i in infos if i["data_id"] or i["cid"]), None) or infos[0])
        info["name"] = info["name"] or next((i["name"] for i in infos if i["name"]), None) or _og_title(body)
        return resolved, info
    raise LinkResolveError("Google showed an app page instead of the place for this share link. "
                           "Open it in Google Maps and copy the full URL from the address bar instead.")


async def resolve_gmaps_link(url: str, *, hl: Optional[str] = None, timeout: float = 15.0) -> Dict[str, Any]:
    """Resolve a Google Maps share/place link.

    Returns {"name": str|None, "lat": float, "lng": float, "resolved_url": str,
             "data_id", "cid", "place_id", "address", "coords_source", "approximate"}.
    Raises LinkResolveError (bad/unsupported link) or ScraperError (network / blocked).
    """
    link = extract_link(url)
    if not link:
        raise LinkResolveError("No link found. Paste a Google Maps share link (maps.app.goo.gl/…).")
    hit = _resolve_cache.get(link)
    if hit and time.monotonic() - hit[0] < _RESOLVE_TTL_S:
        return dict(hit[1])

    hl = (hl or os.getenv("GOOGLE_HL", "en")).lower()
    host = _require_google_host(link)
    resolved, info = link, parse_gmaps_url(link)
    candidates = 1
    if host in _SHORT_HOSTS or not _has_location_info(info):
        resolved, info = await _open_link(link, timeout)

    async with _session(timeout) as s:
        place = None
        pid = info["data_id"] or (f"0x0:{int(info['cid']):#x}" if info["cid"] else None)
        if pid and (info["coords_source"] != "pin" or not info["name"]):
            place = await _fetch_place(s, pid, hl)
        if place is None and info["lat"] is None and (info["name"] or info["query"]):
            place, candidates = await _lookup_place(s, info["name"] or info["query"], hl)

    out = {"name": info["name"], "lat": info["lat"], "lng": info["lng"], "resolved_url": resolved,
           "data_id": info["data_id"], "cid": info["cid"], "place_id": info["place_id"],
           "address": None, "coords_source": info["coords_source"]}
    if place:
        out["name"] = out["name"] or place["name"]
        out["address"] = place["address"] or None
        if place["lat"] is not None and info["coords_source"] != "pin":
            out.update(lat=place["lat"], lng=place["lng"],
                       coords_source="place" if pid else "search")
        if pid or candidates == 1:       # an id lookup, or an unambiguous name search
            out["data_id"] = place["data_id"] or out["data_id"]
            out["cid"] = place["cid"] or out["cid"]
            out["place_id"] = out["place_id"] or place["place_id"] or None
    if out["lat"] is None:
        raise LinkResolveError("Couldn't find a location in this link. Open the place in Google Maps, "
                               "tap Share → Copy link, and paste that link.")
    if not out["name"] and info["query"]:
        out["name"] = info["query"]
    out["lat"], out["lng"] = round(out["lat"], 7), round(out["lng"], 7)
    # Camera position, or a name search that matched several places: close, but not the pin.
    out["approximate"] = out["coords_source"] == "viewport" or (out["coords_source"] == "search" and candidates > 1)
    if len(_resolve_cache) > 256:
        _resolve_cache.clear()
    _resolve_cache[link] = (time.monotonic(), dict(out))
    return out


def place_target(place: Optional[Dict]) -> Optional[str]:
    """Most exact matching key for a resolved place: data_id, else cid (see ranking.is_target)."""
    if not place:
        return None
    return place.get("data_id") or place.get("cid") or None


async def resolve_scan_inputs(business: Optional[str] = None, business_link: Optional[str] = None,
                              center_link: Optional[str] = None, lat: Optional[float] = None,
                              lng: Optional[float] = None) -> Dict[str, Any]:
    """Shared scan-input rules for the web API and the Telegram bot.

    * business name: explicit `business` wins, else the business link's place name.
    * matching target: the business link's place id (exact branch) when available,
      else the business text (name / Place ID / CID).
    * center: center_link > explicit lat/lng > business link coordinates.
    """
    biz_place = await resolve_gmaps_link(business_link) if business_link else None
    center_place = await resolve_gmaps_link(center_link) if center_link else None
    name = (business or "").strip() or (biz_place or {}).get("name") or ""
    if not name:
        raise LinkResolveError("No business name: give a business name or a business link that points to a place.")
    target = place_target(biz_place) or name
    if center_place:
        lat, lng = center_place["lat"], center_place["lng"]
    elif lat is None or lng is None:
        if not biz_place:
            raise LinkResolveError("No center: give lat/lng, a center link, or a business link.")
        lat, lng = biz_place["lat"], biz_place["lng"]
    if not (-85 < lat < 85) or not (-180 <= lng <= 180):
        raise LinkResolveError("Center coordinates out of range.")
    return {"business": name[:200], "target": target, "lat": lat, "lng": lng,
            "business_place": biz_place, "center_place": center_place}
