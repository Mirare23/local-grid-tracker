#!/usr/bin/env python3
"""2-point location check: same keyword at two pins ~5 km apart, top 3 + distance to each pin.

  python verify_two_pins.py --keyword "coffee shop" --lat -6.2088 --lng 106.8456 [--km 5]
"""
from __future__ import annotations

import argparse
import asyncio
import math
import sys

from app.grid import haversine_km
from app.scraper import DEFAULT_ZOOM, GoogleMapsScraper, max_result_km


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--keyword", default="coffee shop")
    ap.add_argument("--lat", type=float, default=-6.2088)
    ap.add_argument("--lng", type=float, default=106.8456)
    ap.add_argument("--km", type=float, default=5.0, help="eastward offset of pin B")
    ap.add_argument("--zoom", type=float, default=DEFAULT_ZOOM)
    a = ap.parse_args()

    dlng = a.km / (111.320 * math.cos(math.radians(a.lat)))
    pins = {"A": (a.lat, a.lng), "B": (a.lat, round(a.lng + dlng, 7))}
    print(f"keyword={a.keyword!r} zoom={a.zoom} pin distance="
          f"{haversine_km(*pins['A'], *pins['B']):.2f} km  filter={max_result_km(a.zoom, a.lat):.1f} km\n")
    ok = True
    async with GoogleMapsScraper(delay=(0.5, 1.0)) as s:
        outs = {k: await s.search(a.keyword, lat, lng, a.zoom) for k, (lat, lng) in pins.items()}
    for k, out in outs.items():
        lat, lng = pins[k]
        res = out["results"]
        print(f"Pin {k} ({lat}, {lng}) · {len(res)} results · viewport echo shift {out['viewport_shift_km']} km")
        for r in res[:3]:
            dA = haversine_km(*pins["A"], r["lat"], r["lng"])
            dB = haversine_km(*pins["B"], r["lat"], r["lng"])
            closer = "A" if dA < dB else "B"
            ok &= closer == k
            print(f"  {r['rank']}. {r['name'][:45]:45} {r['distance_km']:5.2f} km from pin {k}  "
                  f"(A {dA:.2f} / B {dB:.2f}) {'✓' if closer == k else '✗ closer to other pin'}")
        far = max((r["distance_km"] for r in res if r.get("distance_km") is not None), default=None)
        print(f"  farthest of all {len(res)} results: {far} km\n")
    print("PASS: every top-3 result is closest to its own pin" if ok else "FAIL: see ✗ rows")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
