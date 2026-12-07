import json

import pytest

from app.grid import generate_grid, haversine_km, spacing_from_radius
from app.ranking import compute_metrics, find_rank, is_target
from app.scraper import (BlockedError, ScraperError, build_pb, decode_payload, match_target,
                         parse_response)


def test_grid_shape_and_spacing():
    pts = generate_grid(40.0, -74.0, 5, 1.0)
    assert len(pts) == 25
    center = pts[12]
    assert (center["lat"], center["lng"]) == (40.0, -74.0)
    assert abs(haversine_km(pts[12]["lat"], pts[12]["lng"], pts[13]["lat"], pts[13]["lng"]) - 1) < 0.01
    assert abs(haversine_km(pts[12]["lat"], pts[12]["lng"], pts[7]["lat"], pts[7]["lng"]) - 1) < 0.01
    assert pts[0]["lat"] > center["lat"] and pts[0]["lng"] < center["lng"]  # row 0 = NW corner


def test_radius_conversion():
    assert spacing_from_radius(7, 3.0) == 1.0


def test_matching():
    assert is_target({"name": "Joe's Pizza - Times Square"}, "joes pizza")
    assert is_target({"name": "Café Lalo"}, "cafe lalo")
    assert not is_target({"name": "Joe's Pizzeria"}, "Joe's Pizza")
    assert is_target({"name": "X", "place_id": "ChIJN1t_tDeuEmsRUsoyG83frY4"}, "ChIJN1t_tDeuEmsRUsoyG83frY4")
    assert is_target({"name": "X", "cid": "2830287580433446347"}, "2830287580433446347")


def test_rank_and_metrics():
    rows = [{"rank": i + 1, "name": f"Biz {i}"} for i in range(20)]
    rows[4]["name"] = "Target Co"
    assert find_rank(rows, "Target Co") == 5
    assert match_target(rows, "Target Co") == 5
    assert match_target(rows[:4], "Target Co") == "20+"
    pts = [{"status": "done", "rank": 1}, {"status": "done", "rank": 5},
           {"status": "done", "rank": None}, {"status": "error", "rank": None}]
    m = compute_metrics(pts)
    assert m["arp"] == 3.0
    assert m["atrp"] == round((1 + 5 + 21) / 3, 2)
    assert m["solv"] == 33.3
    assert m["pins_error"] == 1


def test_build_pb():
    pb = build_pb(-6.2088, 106.8456, 14)
    assert "!2d106.8456000!3d-6.2088000" in pb and "!7i20!8i0" in pb


# --- tbm=map parser, synthetic payload with the verified index layout -------------
def _biz(name, data_id, place_id, rating, reviews, cats, addr, lat, lng):
    b = [None] * 180
    b[4] = [None] * 7 + [rating, reviews]
    b[9] = [None, None, lat, lng]
    b[10], b[11], b[13], b[39], b[78] = data_id, name, cats, addr, place_id
    b[18] = f"{name}, {addr}"
    return b


def _payload(bizs, lat=-6.2, lng=106.8):
    items = [[None] * 8 + ["meta"]]  # first row = query metadata, no business
    items += [[None] * 14 + [b] for b in bizs]
    items.insert(2, [None] * 10)     # a non-place row in the middle must not consume a rank
    return [["kw", items], [[1000.0, lng, lat], [0, 0, 0], [1024, 768], 13.1]]


def test_parse_response():
    bizs = [_biz("Alpha Cafe", "0x1:0x2a", "ChIJa", 4.5, 120, ["Cafe"], "1 Main St", -6.2, 106.8),
            _biz("Beta Coffee", "0x1:0xff", "ChIJb", None, None, [], "2 Main St", -6.21, 106.81),
            _biz("Alpha Cafe", "0x1:0x2a", "ChIJa", 4.5, 120, ["Cafe"], "1 Main St", -6.2, 106.8)]
    text = ")]}'\n" + json.dumps(_payload(bizs))
    results, vp = parse_response(text)
    assert vp == (-6.2, 106.8)
    assert [r["name"] for r in results] == ["Alpha Cafe", "Beta Coffee"]   # de-duplicated
    a, b = results
    assert (a["rank"], a["rating"], a["reviews_count"], a["category"]) == (1, 4.5, 120, "Cafe")
    assert a["cid"] == "42" and a["place_id"] == "ChIJa" and a["address"] == "1 Main St"
    assert (b["rank"], b["rating"], b["reviews_count"], b["category"]) == (2, None, None, "")


def test_decode_wrapped_and_blocked():
    inner = ")]}'\n" + json.dumps([[None, []]])
    assert decode_payload(json.dumps({"c": 0, "d": inner}) + '/*""*/') == [[None, []]]
    with pytest.raises(BlockedError):
        decode_payload("<html>Our systems have detected unusual traffic</html>")
    with pytest.raises(ScraperError):
        decode_payload("<html>hello</html>")


def test_clean_keyword():
    from app.scraper import clean_keyword
    assert clean_keyword("laundry near me") == "laundry"
    assert clean_keyword("Laundry Near Me open now") == "Laundry open now"
    assert clean_keyword("laundry di dekat saya") == "laundry"
    assert clean_keyword("laundry nearby") == "laundry nearby"      # still respects the viewport
    assert clean_keyword("laundry pererenan") == "laundry pererenan"
    assert clean_keyword("near me") == "near me"                      # never send an empty query


def test_viewport_ignored_is_rejected(monkeypatch):
    import asyncio
    from app import scraper as sc

    body = ")]}'\n" + json.dumps(_payload([_biz("Far Laundry", "0x1:0x2", "ChIJf", 4.0, 5, ["Laundry"],
                                                  "Jimbaran", -8.785, 115.188)], lat=-8.785, lng=115.188))

    class Resp:
        status_code, url, text = 200, "https://www.google.com/search", body

    class FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            pass

        async def get(self, *a, **k):
            return Resp()

    async def run():
        async with sc.GoogleMapsScraper(delay=(0, 0), retries=2) as s:
            monkeypatch.setattr(s, "new_session", FakeSession)
            with pytest.raises(sc.ViewportIgnoredError):
                await s.search("laundry near me", -8.626, 115.145, 14)

    asyncio.run(run())


def test_parse_response_drops_out_of_area_and_adds_distance():
    bizs = [_biz("Local", "0x1:0x1", "ChIJl", 4.0, 3, ["Cafe"], "Jakarta", -6.205, 106.845),
            _biz("Bali Leak", "0x1:0x2", "ChIJb", 4.9, 900, ["Cafe"], "Kerobokan", -8.66, 115.16),
            _biz("Local 2", "0x1:0x3", "ChIJm", 4.1, 9, ["Cafe"], "Jakarta", -6.21, 106.85)]
    text = ")]}'\n" + json.dumps(_payload(bizs, lat=-6.2088, lng=106.8456))
    results, _ = parse_response(text, pin=(-6.2088, 106.8456), max_km=10)
    assert [(r["name"], r["rank"]) for r in results] == [("Local", 1), ("Local 2", 2)]
    assert all(r["distance_km"] < 1 for r in results)


def test_build_pb_has_no_trailing_blocks():
    assert build_pb(-6.2088, 106.8456).endswith("!7i20!8i0!10b1")
