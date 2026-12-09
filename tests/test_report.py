import json
import re

from app.engine import new_scan_doc
from app.ranking import aggregate_competitors, competitors_for_pin, compute_metrics
from app.report import render_html_report

TARGET = "Warung Sunset"


def _scan():
    scan = new_scan_doc(business=TARGET, keyword="restaurant canggu", lat=-8.65, lng=115.14,
                        grid_size=3, spacing_km=1.0, zoom=15, gl="id", hl="en")
    for p in scan["points"]:
        names = ["Crate Cafe", "Evil </script><b>x", TARGET] if p["col"] else ["Crate Cafe", "Milk & Madu"]
        res = [{"rank": i + 1, "name": n, "rating": 4.5, "reviews_count": 1000 + i,
                "category": "Restaurant", "place_id": None, "cid": None} for i, n in enumerate(names)]
        for r in res:
            if r["name"] == TARGET:
                r.update(rating=4.7, reviews_count=321)
        rank = next((r["rank"] for r in res if r["name"] == TARGET), None)
        p.update(status="done", results=res, rank=rank, competitors=competitors_for_pin(res, TARGET))
    return scan


def _render(profile=None):
    scan = _scan()
    return render_html_report(scan, compute_metrics(scan["points"]),
                              aggregate_competitors(scan["points"], TARGET), profile)


def _data(html):
    raw = re.search(r"const D = (\{.*?\});\n", html, re.S).group(1)
    return json.loads(raw.replace("<\\/", "</").replace("<\\!--", "<!--"))


def test_sections_and_iphone_map_fixes_present():
    h = _render()
    for sec in ('id="overlook"', 'id="geogrid"', 'id="score"', 'id="gap"', 'id="debug-banner"',
                'id="rv-cur"', 'id="rv-lift"', 'id="rv-proj"', 'id="rv-spend"'):
        assert sec in h
    assert "#map{width:100%;height:420px;min-height:360px;display:block;" in h
    assert "https://unpkg.com/leaflet@1.9.4/dist/leaflet.js" in h
    assert "map.invalidateSize" in h and "}, 300);" in h
    assert 'window.addEventListener("load", fix' in h


def test_scraped_strings_cannot_break_out_of_script():
    h = _render()
    assert "Evil </script>" not in h
    assert h.count("</script>") == 4  # head, leaflet, CDN fallback, main


def test_target_listing_and_profile_matching():
    d = _data(_render({"venues": {"warung SUNSET": {"recent_reviews": 5, "reply_rate": 80},
                                  "Crate Café": {"reply_rate": 0.5}},
                       "direction_requests": 400, "avg_spend_idr": 200000}))
    assert d["venue"]["rating"] == 4.7 and d["venue"]["reviews_count"] == 321
    assert d["venue"]["profile"] == {"reviews_last_30_days": 5, "owner_reply_rate_pct": 80.0,
                                     "velocity_label": "5 (last 30d)", "reply_label": "80%"}
    crate = next(c for c in d["competitors"] if c["name"] == "Crate Cafe")
    assert crate["profile"]["reply_label"] == "50%"
    assert crate["profile"]["velocity_label"] == "not captured"
    assert d["profile"] == {"direction_requests": 400, "avg_spend_idr": 200000}


def test_renders_without_profile_or_target_listing():
    scan = _scan()
    for p in scan["points"]:
        p["results"] = [r for r in p["results"] if r["name"] != TARGET]
        p["rank"] = None
    d = _data(render_html_report(scan, compute_metrics(scan["points"]), []))
    assert d["venue"]["profile"]["velocity_label"] == "not captured"
    assert d["venue"]["profile"]["reply_label"] == "not captured"
    assert d["venue"].get("rating") is None
    assert d["profile"] == {}
