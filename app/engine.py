"""Scan document + per-pin scoring shared by the web API (app.main) and the Telegram bot."""
from __future__ import annotations

import asyncio
import datetime as dt
import logging
import os
import uuid
from typing import Any, Dict, List, Optional, Tuple

from . import scraper as _scraper
from .grid import generate_grid
from .ranking import (aggregate_competitors, competitors_for_pin, review_keys, target_kind,
                      target_listing)
from .scraper import REVIEW_SAMPLE, clean_keyword, compute_review_metrics, match_target


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def _place_summary(place: Optional[Dict]) -> Optional[Dict]:
    if not place:
        return None
    keys = ("name", "lat", "lng", "data_id", "cid", "place_id", "address", "coords_source",
            "approximate", "resolved_url")
    return {k: place.get(k) for k in keys}


def new_scan_doc(*, business: str, keyword: str, lat: float, lng: float, grid_size: int,
                 spacing_km: float, zoom: int, gl: str, hl: str, target: Optional[str] = None,
                 business_place: Optional[Dict] = None, center_place: Optional[Dict] = None,
                 source: str = "web") -> Dict[str, Any]:
    """Raises ValueError for an invalid grid (size / coordinates / spacing)."""
    points = generate_grid(lat, lng, grid_size, spacing_km)
    for p in points:
        p.update(status="pending", rank=None, rank_label=None, competitors=[], results=[],
                 error=None, scraped_at=None, viewport_shift_km=None)
    business = business.strip()
    return {
        "id": dt.datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6],
        "created_at": now_iso(), "finished_at": None, "status": "running",
        "mode": "google-tbm-map", "source": source, "error": None,
        "params": {"business": business, "target": (target or business).strip(),
                   "keyword": keyword.strip(), "query_sent": clean_keyword(keyword),
                   "lat": lat, "lng": lng, "grid_size": grid_size,
                   "spacing_km": round(spacing_km, 4), "zoom": zoom,
                   "gl": gl.lower(), "hl": hl.lower(),
                   "business_place": _place_summary(business_place),
                   "center_place": _place_summary(center_place)},
        "points": points,
    }


def scan_target(params: Dict) -> str:
    """Matching key: the place id from a business link, else the typed name / ID.

    Scans saved before `target` existed fall back to `business`.
    """
    return params.get("target") or params["business"]


def pin_result_fields(out: Dict, target: str) -> Dict[str, Any]:
    """Point fields for a successful scraper.search() result."""
    results = out["results"]
    rank = match_target(results, target)
    return {"status": "done", "error": None, "scraped_at": now_iso(),
            "rank": rank if isinstance(rank, int) else None, "rank_label": str(rank),
            "competitors": competitors_for_pin(results, target, 3),
            "results": results, "viewport_shift_km": out["viewport_shift_km"]}


def pin_error_fields(err: Exception) -> Dict[str, Any]:
    return {"status": "error", "error": str(err)[:300], "scraped_at": now_iso()}


log = logging.getLogger("engine")

# Review data is fetched for the target plus only the top few competitors: one extra
# request each, so a scan stays fast whatever the grid size.
REVIEW_COMPETITORS = int(os.getenv("REVIEW_COMPETITORS", "3"))
MAX_REVIEW_VENUES = 4   # target + 3 competitors: hard cap per scan (paid API credits)
_VENUE_KEYS = ("name", "data_id", "cid", "place_id", "address", "link", "resolved_url")


def review_venues(scan: Dict, n_competitors: int = REVIEW_COMPETITORS) -> List[Dict]:
    """The venues to read reviews for: the target, then the top competitors (max 4 total).

    The target's ids come from its own result row, then from the place resolved from the
    business link (business_place: covers a target that never ranks in the top 20), then
    from the target itself when it was given as a data_id / cid / place_id.
    """
    prm = scan["params"]
    target = scan_target(prm)
    t = {k: v for k, v in target_listing(scan["points"], target).items() if k in _VENUE_KEYS}
    bp = prm.get("business_place") or {}
    for k in _VENUE_KEYS:
        if not t.get(k) and bp.get(k):
            t[k] = bp[k]
    kind = target_kind(target)
    if kind != "name" and not t.get(kind):
        t[kind] = target
    if not t.get("name"):
        t["name"] = prm["business"]
    t["role"] = "target"
    venues = [t]
    for c in aggregate_competitors(scan["points"], target)[:max(0, n_competitors)]:
        venues.append(dict({k: c.get(k) for k in _VENUE_KEYS}, role="competitor"))
    return venues[:MAX_REVIEW_VENUES]


def place_ref(venue: Dict) -> Tuple[Optional[str], str]:
    """(ref usable by fetch_reviews, where it came from) without any network call.

    Order: data_id field -> 0x..:0x.. inside its Maps URL / place fields -> decimal cid ->
    ChIJ place_id. (None, "none") when the venue has no id at all.
    """
    did = venue.get("data_id")
    if did and _scraper.extract_data_id(did) == did.lower():
        return did, "data_id"
    found = _scraper.extract_data_id(venue.get("link"), venue.get("resolved_url"), did)
    if found:
        return found, "url"
    cid = str(venue.get("cid") or "")
    if cid.isdigit():
        return cid, "cid"
    pid = venue.get("place_id")
    if pid:
        return pid, "place_id"
    return None, "none"


async def resolve_place_ref(scraper: Any, venue: Dict) -> Tuple[Optional[str], str]:
    """place_ref, else one quick name lookup (only for these few venues)."""
    ref, src = place_ref(venue)
    if ref:
        return ref, src
    try:
        place = await scraper.lookup_place(venue.get("name") or "", venue.get("address"))
    except Exception as e:  # noqa: BLE001 - a failed lookup just means "not captured"
        log.info("place lookup for %r failed: %s", venue.get("name"), e)
        return None, "none"
    if place:
        ref, _ = place_ref(place)
        if ref:
            venue.update({k: place[k] for k in ("data_id", "cid", "place_id") if place.get(k)})
            return ref, "lookup"
    return None, "none"


def review_targets(scan: Dict, n_competitors: int = REVIEW_COMPETITORS) -> List[str]:
    """Place refs available without network for review_venues(scan) (venues without one
    are resolved by name during collect_review_metrics)."""
    out: List[str] = []
    for v in review_venues(scan, n_competitors):
        ref, _ = place_ref(v)
        if ref and ref not in out:
            out.append(ref)
    return out


async def collect_review_metrics(scraper: Any, scan: Dict,
                                 n_competitors: int = REVIEW_COMPETITORS) -> Dict[str, Dict]:
    """{key: metrics} for review_venues(scan). Each venue's metrics are stored under every
    key in ranking.review_keys(venue) plus the ref used, so the report finds them whether
    its row carries a data_id, cid, place_id or only a name. Venues whose reviews can't be
    read get None metrics (shown as "not captured"). Logs a one-line summary.
    """
    venues = review_venues(scan, n_competitors)
    refs = await asyncio.gather(*(resolve_place_ref(scraper, v) for v in venues))

    async def fetch(ref: Optional[str]) -> Optional[List[Dict]]:
        return await scraper.fetch_reviews(ref, REVIEW_SAMPLE) if ref else None

    samples = await asyncio.gather(*(fetch(ref) for ref, _ in refs))
    out: Dict[str, Dict] = {}
    parts = []
    for v, (ref, src), sample in zip(venues, refs, samples):
        m = dict(compute_review_metrics(sample, sample_limit=REVIEW_SAMPLE), fetched_at=now_iso(),
                 ref=ref, ref_source=src)
        keys = ([ref] if ref else []) + review_keys(v)
        for k in keys:
            if k.startswith("name:"):
                out.setdefault(k, m)   # ids win over a (possibly shared) name
            else:
                out[k] = m
        status = "no id" if not ref else f"{len(sample)} reviews" if sample is not None else "None"
        parts.append(f"{v['role'] if v['role'] == 'target' else (v.get('name') or '?')[:24]}"
                     f"={status}" + (f" ({src})" if ref else ""))
    with_ref = sum(1 for ref, _ in refs if ref)
    with_data = sum(1 for s in samples if s is not None)
    log.info("reviews scan=%s source=%s: %d venues (target + %d competitors), id %d/%d, data %d/%d · %s",
             scan.get("id"), _scraper.review_source(), len(venues), len(venues) - 1,
             with_ref, len(venues), with_data, len(venues), " · ".join(parts))
    return out


async def maybe_collect_review_metrics(scraper: Any, scan: Dict) -> Optional[Dict[str, Dict]]:
    """collect_review_metrics when FETCH_REVIEWS=1, else None. Never raises: a review
    problem must not fail a finished scan."""
    if not _scraper.fetch_reviews_enabled():
        log.info("reviews scan=%s skipped: FETCH_REVIEWS is not 1 (report shows 'not captured')",
                 scan.get("id"))
        return None
    if _scraper.review_source() == "direct":
        log.info("reviews scan=%s: SERPER_API_KEY not set, trying Google's review RPC directly "
                 "(usually HTTP 403 -> 'not captured')", scan.get("id"))
    try:
        return await collect_review_metrics(scraper, scan)
    except Exception:  # noqa: BLE001
        log.exception("review metrics failed for scan %s", scan.get("id"))
        return None
