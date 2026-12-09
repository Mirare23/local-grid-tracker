"""Target matching, per-pin rank and Local SEO metrics (ARP / ATRP / SoLV)."""
from __future__ import annotations

import re
import unicodedata
from typing import Dict, List, Optional

MAX_RANK = 20                 # depth=1 -> top 20; anything beyond is "20+"
UNRANKED_VALUE = MAX_RANK + 1  # value used for unranked pins in ATRP

_PLACE_ID_RE = re.compile(r"^ChIJ[\w-]{10,}$")
_DATA_ID_RE = re.compile(r"^0x[0-9a-f]+:0x[0-9a-f]+$", re.I)
_CID_RE = re.compile(r"^\d{10,}$")


def norm(text: Optional[str]) -> str:
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.lower().replace("&", " and ")
    text = re.sub(r"['’`]", "", text)  # "Joe's" -> "joes"
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(text.split())


def target_kind(target: str) -> str:
    t = (target or "").strip()
    if _PLACE_ID_RE.match(t):
        return "place_id"
    if _DATA_ID_RE.match(t):
        return "data_id"
    if _CID_RE.match(t):
        return "cid"
    return "name"


def is_target(row: Dict, target: str) -> bool:
    t = (target or "").strip()
    kind = target_kind(t)
    if kind != "name":
        return str(row.get(kind) or "").strip().lower() == t.lower()

    tn, rn = norm(t), norm(row.get("name"))
    if not tn or not rn:
        return False
    if tn == rn:
        return True
    # "Joe's Pizza" should match "Joe's Pizza - Downtown" (word-boundary containment)
    if len(tn) >= 3 and f" {tn} " in f" {rn} ":
        return True
    # Listing name shorter than the typed name, e.g. typed "Acme Dental Clinic NYC"
    if len(rn.split()) >= 2 and f" {rn} " in f" {tn} ":
        return True
    return False


def find_rank(rows: List[Dict], target: str, max_rank: int = MAX_RANK) -> Optional[int]:
    for row in rows[:max_rank]:
        if is_target(row, target):
            return int(row["rank"])
    return None


def competitors_for_pin(rows: List[Dict], target: str, n: int = 3) -> List[Dict]:
    out = []
    for row in rows:
        if is_target(row, target):
            continue
        out.append(row)
        if len(out) >= n:
            break
    return out


def _avg(values: List[float]) -> Optional[float]:
    return round(sum(values) / len(values), 2) if values else None


def compute_metrics(points: List[Dict]) -> Dict:
    done = [p for p in points if p.get("status") == "done"]
    ranks = [p.get("rank") for p in done]
    found = [r for r in ranks if r is not None]
    n = len(done)
    return {
        "pins_total": len(points),
        "pins_done": n,
        "pins_error": sum(1 for p in points if p.get("status") == "error"),
        "pins_found": len(found),
        # ARP: average rank across pins where the business appears in the top 20
        "arp": _avg(found),
        # ATRP: average across ALL scanned pins, unranked pins counted as 21
        "atrp": _avg([r if r is not None else UNRANKED_VALUE for r in ranks]),
        # SoLV: share of scanned pins where the business is in the top 3
        "solv": round(100.0 * sum(1 for r in found if r <= 3) / n, 1) if n else None,
        "top10_pct": round(100.0 * sum(1 for r in found if r <= 10) / n, 1) if n else None,
    }


def aggregate_competitors(points: List[Dict], target: str, limit: int = 10) -> List[Dict]:
    """Competitors across the whole grid, ranked by top-3 presence then avg rank."""
    agg: Dict[str, Dict] = {}
    for p in points:
        if p.get("status") != "done":
            continue
        for row in p.get("results") or []:
            if is_target(row, target):
                continue
            key = row.get("place_id") or row.get("cid") or norm(row.get("name"))
            if not key:
                continue
            a = agg.setdefault(key, {
                "name": row.get("name"), "category": row.get("category"),
                "data_id": row.get("data_id"), "place_id": row.get("place_id"),
                "cid": row.get("cid"), "address": row.get("address"), "link": row.get("link"),
                "rating": row.get("rating"), "reviews_count": row.get("reviews_count"),
                "appearances": 0, "top3": 0, "_rank_sum": 0,
            })
            a["appearances"] += 1
            a["_rank_sum"] += int(row["rank"])
            if int(row["rank"]) <= 3:
                a["top3"] += 1
    out = []
    for a in agg.values():
        a["avg_rank"] = round(a.pop("_rank_sum") / a["appearances"], 2)
        out.append(a)
    out.sort(key=lambda a: (-a["top3"], -a["appearances"], a["avg_rank"]))
    return out[:limit]


_LISTING_KEYS = ("name", "data_id", "cid", "place_id", "rating", "reviews_count", "category",
                 "categories", "address", "website", "phone", "link")


def target_listing(points: List[Dict], target: str) -> Dict:
    """The target's own Maps listing, from the first result list it appears in ({} if never)."""
    for p in points:
        if p.get("status") != "done":
            continue
        for row in p.get("results") or []:
            if is_target(row, target):
                return {k: row.get(k) for k in _LISTING_KEYS}
    return {}


def review_keys(row: Dict) -> List[str]:
    """Keys a venue's review metrics are stored / looked up under (scan["review_metrics"]):
    its ids, then its normalized name, so a venue whose result row lacked an id still
    finds metrics fetched via a resolved id."""
    keys = [str(row[k]) for k in ("data_id", "cid", "place_id") if row.get(k)]
    name = norm(row.get("name"))
    if name:
        keys.append("name:" + name)
    return keys
