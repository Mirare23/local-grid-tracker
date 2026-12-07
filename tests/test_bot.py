import asyncio
import io

import pytest
from PIL import Image

import bot
from app.heatmap import GRAY, GREEN, ORANGE, RED, AMBER, cell_style, render_heatmap
from app.ranking import aggregate_competitors, compute_metrics
from app.report import render_csv


# ---------------------------------------------------------------- parsing
def test_parse_defaults():
    a = bot.parse_scan_args("Kopi Kenangan | coffee shop | -6.2088,106.8456")
    assert (a.business, a.keyword, a.lat, a.lng) == ("Kopi Kenangan", "coffee shop", -6.2088, 106.8456)
    assert a.grid_size == 3 and a.spacing_km == 1.5


@pytest.mark.parametrize("grid,spacing,exp_grid,exp_sp", [
    ("5x5", "1", 5, 1.0), ("7", "0.8km", 7, 0.8), ("9 × 9", "2,5", 9, 2.5), ("", "", 3, 1.5),
])
def test_parse_grid_and_spacing(grid, spacing, exp_grid, exp_sp):
    a = bot.parse_scan_args(f"A | b | 1.5, 2.5 | {grid} | {spacing}")
    assert (a.grid_size, a.spacing_km) == (exp_grid, exp_sp)


@pytest.mark.parametrize("text", [
    None, "", "A | b", "A | | 1,2", "A | b | 1;2", "A | b | 99,2", "A | b | 1,2 | 4x4",
    "A | b | 1,2 | 3x5", "A | b | 1,2 | 3 | 0", "A | b | 1,2 | 3 | abc", "A | b | 1,2 | 3 | 1 | x",
])
def test_parse_rejects(text):
    with pytest.raises(bot.UsageError):
        bot.parse_scan_args(text)


def test_allowed_chat_ids():
    assert bot.parse_allowed_chat_ids(" 123, -100456 ,") == {123, -100456}
    assert bot.parse_allowed_chat_ids(None) == set()
    with pytest.raises(SystemExit):
        bot.parse_allowed_chat_ids("12,abc")


# ---------------------------------------------------------------- scan + output
def _row(rank, name, pid):
    return {"rank": rank, "name": name, "place_id": pid, "cid": None, "rating": 4.5,
            "reviews_count": 1200, "category": "Cafe"}


class FakeScraper:
    """Pin index decides the target's rank: 0 -> error, others rotate through ranks."""

    def __init__(self, *a, **k):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        pass

    async def search(self, keyword, lat, lng, zoom):
        await asyncio.sleep(0)
        if lat > 0.005:   # north row (1 km spacing = 0.009 deg)
            raise RuntimeError("rate limited (HTTP 429)")
        rows = [_row(i + 1, f"Rival {i + 1}", f"P{i}") for i in range(20)]
        pos = 1 if lng < 0 else 6        # west half rank 1, east half rank 6
        rows[pos - 1] = _row(pos, "My Cafe", "ME")
        return {"results": rows, "viewport_shift_km": 0.1, "query": keyword}


def test_run_scan_and_outputs(monkeypatch):
    monkeypatch.setattr(bot, "GoogleMapsScraper", FakeScraper)
    scan = bot.new_scan(bot.parse_scan_args("My Cafe | cafe | 0,0 | 3 | 1"))
    progress = []

    async def on_progress(done, total):
        progress.append((done, total))

    asyncio.run(bot.run_scan(scan, on_progress))
    assert progress[-1] == (9, 9)
    statuses = [p["status"] for p in scan["points"]]
    assert statuses.count("error") == 3 and statuses.count("done") == 6

    m = compute_metrics(scan["points"])
    assert m["pins_done"] == 6 and m["pins_found"] == 6
    comps = aggregate_competitors(scan["points"], "My Cafe")
    text = bot.format_summary(scan, m, comps, 7.2)
    for needle in ("My Cafe", "cafe", "3×3", "1 km", "ARP:", "ATRP:", "SoLV:", "Rival", "3 pin(s) failed"):
        assert needle in text

    png = render_heatmap(scan, m)
    img = Image.open(io.BytesIO(png))
    assert img.format == "PNG" and img.width >= 300
    assert "My Cafe" in render_csv(scan)


def test_summary_escapes_html():
    scan = bot.new_scan(bot.parse_scan_args("<b>x</b> & co | k | 0,0"))
    text = bot.format_summary(scan, compute_metrics(scan["points"]), [], 1)
    assert "&lt;b&gt;x&lt;/b&gt; &amp; co" in text


@pytest.mark.parametrize("point,exp", [
    ({"status": "done", "rank": 1}, (GREEN, "1")), ({"status": "done", "rank": 10}, (AMBER, "10")),
    ({"status": "done", "rank": 11}, (ORANGE, "11")), ({"status": "done", "rank": None}, (RED, "20+")),
    ({"status": "error"}, (GRAY, "–")),
])
def test_cell_style(point, exp):
    assert cell_style(point) == exp
