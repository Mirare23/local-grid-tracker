#!/usr/bin/env python3
"""Query ONE coordinate via the tbm=map scraper and print the top businesses.

Verifies that the `pb` viewport is accepted (Google echoes the center back) and that
the JSON array indices still parse.

  python cli_test.py --keyword "coffee shop" --lat -6.2088 --lng 106.8456
  python cli_test.py --keyword "dentist" --lat -6.2 --lng 106.8 --target "Audy Dental" --top 10
  python cli_test.py ... --dump raw.json     # save the raw response for index debugging
  python cli_test.py --reviews 0x2dd2...:0x3c4a...   # or --reviews ChIJ... (place id)
      # newest reviews for one place: uses SERPER_API_KEY from env / .env when set,
      # else Google's review RPC directly (--dump saves that raw response). Check the
      # parsed dates / owner replies against Google Maps before enabling FETCH_REVIEWS=1
"""
from __future__ import annotations

import argparse
import asyncio
import sys
import time
from pathlib import Path

try:   # SERPER_API_KEY etc. from .env, like bot.py
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent / ".env")
except ImportError:
    pass

from app.scraper import GoogleMapsScraper, ScraperError, build_pb, match_target


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--keyword")
    ap.add_argument("--lat", type=float)
    ap.add_argument("--lng", type=float)
    ap.add_argument("--reviews", metavar="DATA_ID", help="read newest reviews for this place (data_id or ChIJ place id) instead")
    ap.add_argument("--zoom", type=float, default=15)
    ap.add_argument("--gl", default=None, help="country code (default env GOOGLE_GL or 'id')")
    ap.add_argument("--hl", default=None, help="language (default env GOOGLE_HL or 'en')")
    ap.add_argument("--target", default=None, help="business name / place_id / cid to rank")
    ap.add_argument("--top", type=int, default=5)
    ap.add_argument("--dump", default=None, help="write raw response text to this file")
    a = ap.parse_args()
    if a.reviews:
        return await check_reviews(a)
    if a.keyword is None or a.lat is None or a.lng is None:
        ap.error("--keyword, --lat and --lng are required (or use --reviews DATA_ID)")

    print(f"pb = {build_pb(a.lat, a.lng, a.zoom)}\n")
    async with GoogleMapsScraper(gl=a.gl, hl=a.hl, delay=(0, 0)) as s:
        if a.dump:
            from app.scraper import SEARCH_URL
            async with s.new_session() as session:
                r = await session.get(SEARCH_URL, params={"tbm": "map", "authuser": "0", "hl": s.hl,
                                      "q": a.keyword, "pb": build_pb(a.lat, a.lng, a.zoom)})
            with open(a.dump, "w", encoding="utf-8") as f:
                f.write(r.text)
            print(f"raw response ({r.status_code}, {len(r.text)} chars) -> {a.dump}\n")
        t0 = time.time()
        try:
            out = await s.search(a.keyword, a.lat, a.lng, a.zoom)
        except ScraperError as e:
            print(f"FAILED: {e}")
            return 1
    results = out["results"]
    print(f"{len(results)} results in {time.time() - t0:.1f}s · hl={s.hl} · "
          f"viewport echo offset: {out['viewport_shift_km']} km\n")
    for r in results[:a.top]:
        rating = f"{r['rating']}★ ({r['reviews_count']})" if r["rating"] is not None else "no rating"
        print(f"{r['rank']:>2}. {r['name']}  —  {rating}  ·  {r['category']}  ·  {r.get('distance_km')} km")
        print(f"    {r['address']}")
        print(f"    place_id={r['place_id']}  cid={r['cid']}  data_id={r['data_id']}")
    if a.target:
        print(f"\nTarget '{a.target}': rank {match_target(results, a.target)}")
    return 0 if results else 2


async def check_reviews(a) -> int:
    """Read the newest reviews for one place through the same path scans use."""
    from app.scraper import (REVIEW_SAMPLE, REVIEWS_URL, SERPER_REVIEWS_URL, build_reviews_pb,
                             compute_review_metrics, parse_reviews_payload, serper_api_key,
                             serper_place_query)
    ref = a.reviews.strip()
    if serper_api_key():
        q = serper_place_query(ref)
        if q is None:
            print("Not a place reference: pass a 0x..:0x.. data_id, a ChIJ.. place id or a decimal cid.")
            return 1
        print(f"Source: Serper {SERPER_REVIEWS_URL} with {q} (sortBy=newest)")
        async with GoogleMapsScraper(gl=a.gl, hl=a.hl, delay=(0, 0)) as s:
            reviews = await s.fetch_reviews(ref, REVIEW_SAMPLE)
        if reviews is None:
            print("Serper returned no usable reviews (bad key, no credits, unknown place or HTTP error: "
                  "see log above). Reports will show 'not captured'.")
            return 1
    else:
        print("Source: Google review RPC directly (SERPER_API_KEY not set in env or .env)")
        if not ref.startswith("0x"):
            print("The direct RPC needs a 0x..:0x.. data_id; set SERPER_API_KEY to use a ChIJ.. place id.")
            return 1
        async with GoogleMapsScraper(gl=a.gl, hl=a.hl, delay=(0, 0)) as s:
            async with s.new_session() as session:
                r = await session.get(REVIEWS_URL, params={"authuser": "0", "hl": s.hl,
                                      "pb": build_reviews_pb(ref, REVIEW_SAMPLE)})
        print(f"HTTP {r.status_code}, {len(r.text)} chars")
        if a.dump:
            with open(a.dump, "w", encoding="utf-8") as f:
                f.write(r.text)
            print(f"raw response -> {a.dump}")
        if r.status_code != 200:
            print("Reviews not readable from this client/IP: set SERPER_API_KEY, or reports show 'not captured'.")
            return 1
        try:
            reviews = parse_reviews_payload(r.text)
        except ScraperError as e:
            print(f"PARSE FAILED: {e}  (layout differs: see app/scraper.py _review_from_record)")
            return 1
    for i, rv in enumerate(reviews, 1):
        print(f"{i:>2}. when={rv['when']!r:<18} ts={rv['timestamp']!r:<14} owner_reply={rv['owner_reply']}")
    print(compute_review_metrics(reviews, sample_limit=REVIEW_SAMPLE))
    return 0

if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
