#!/usr/bin/env python3
"""Query ONE coordinate via the tbm=map scraper and print the top businesses.

Verifies that the `pb` viewport is accepted (Google echoes the center back) and that
the JSON array indices still parse.

  python cli_test.py --keyword "coffee shop" --lat -6.2088 --lng 106.8456
  python cli_test.py --keyword "dentist" --lat -6.2 --lng 106.8 --target "Audy Dental" --top 10
  python cli_test.py ... --dump raw.json     # save the raw response for index debugging
"""
from __future__ import annotations

import argparse
import asyncio
import sys
import time

from app.scraper import GoogleMapsScraper, ScraperError, build_pb, match_target


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--keyword", required=True)
    ap.add_argument("--lat", type=float, required=True)
    ap.add_argument("--lng", type=float, required=True)
    ap.add_argument("--zoom", type=float, default=15)
    ap.add_argument("--gl", default=None, help="country code (default env GOOGLE_GL or 'id')")
    ap.add_argument("--hl", default=None, help="language (default env GOOGLE_HL or 'en')")
    ap.add_argument("--target", default=None, help="business name / place_id / cid to rank")
    ap.add_argument("--top", type=int, default=5)
    ap.add_argument("--dump", default=None, help="write raw response text to this file")
    a = ap.parse_args()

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


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
