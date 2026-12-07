"""Grid generation: square N x N grid of lat/lng nodes around a center point."""
from __future__ import annotations

import math
from typing import Dict, List

ALLOWED_SIZES = (3, 5, 7, 9, 11, 13)

KM_PER_DEG_LAT = 110.574          # WGS84 mean, good enough for local grids
KM_PER_DEG_LNG_EQUATOR = 111.320


def spacing_from_radius(size: int, radius_km: float) -> float:
    """Radius = distance from center to the outermost row/column."""
    half = (size - 1) // 2
    return radius_km / half if half else 0.0


def generate_grid(lat: float, lng: float, size: int, spacing_km: float) -> List[Dict]:
    """Return size*size nodes, row 0 = north edge, col 0 = west edge.

    spacing_km is the distance between two adjacent nodes.
    """
    if size not in ALLOWED_SIZES:
        raise ValueError(f"grid size must be one of {ALLOWED_SIZES}")
    if not (-85 < lat < 85) or not (-180 <= lng <= 180):
        raise ValueError("center coordinates out of range")
    if spacing_km <= 0:
        raise ValueError("spacing must be > 0")

    half = (size - 1) // 2
    dlat = spacing_km / KM_PER_DEG_LAT
    dlng = spacing_km / (KM_PER_DEG_LNG_EQUATOR * math.cos(math.radians(lat)))

    points = []
    for row in range(size):
        for col in range(size):
            points.append({
                "index": row * size + col,
                "row": row,
                "col": col,
                "lat": round(lat + (half - row) * dlat, 7),
                "lng": round(lng + (col - half) * dlng, 7),
            })
    return points


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))
