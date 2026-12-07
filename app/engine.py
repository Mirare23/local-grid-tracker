"""Scan document + per-pin scoring shared by the web API (app.main) and the Telegram bot."""
from __future__ import annotations

import datetime as dt
import uuid
from typing import Any, Dict, Optional

from .grid import generate_grid
from .ranking import competitors_for_pin
from .scraper import clean_keyword, match_target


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
