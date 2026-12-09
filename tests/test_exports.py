import asyncio
import os
import re
import time

import pytest
from fastapi.testclient import TestClient

import app.main as main
import bot
from app import report as rp
from app.engine import new_scan_doc
from app.ranking import aggregate_competitors, compute_metrics
from app.store import ScanStore


@pytest.fixture
def reports(tmp_path, monkeypatch):
    folder = tmp_path / "reports"
    monkeypatch.setenv("REPORTS_DIR", str(folder))
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://check.ryugastudio.com/")
    return folder


def test_venue_slug():
    assert rp.venue_slug("Warung Bu Mi & Café") == "warung-bu-mi-cafe"
    assert rp.venue_slug("  ") == rp.venue_slug(None) == rp.venue_slug("日本料理") == "report"
    assert len(rp.venue_slug("x" * 200)) == 48


def test_save_report_filename_url_and_dir_creation(reports):
    saved = rp.save_html_report("<!DOCTYPE html><p>hi</p>", "Warung Bu Mi")
    assert re.fullmatch(r"warung-bu-mi_[0-9a-f]{10}\.html", saved["filename"])
    assert saved["url"] == f"https://check.ryugastudio.com/reports/{saved['filename']}"   # slash stripped
    assert (reports / saved["filename"]).read_text() == "<!DOCTYPE html><p>hi</p>"
    assert not list(reports.glob(".*.tmp"))
    assert rp.save_html_report("x", "Warung Bu Mi")["filename"] != saved["filename"]


def test_public_base_url_default(monkeypatch):
    monkeypatch.delenv("PUBLIC_BASE_URL", raising=False)
    assert rp.report_url("a.html") == "https://check.ryugastudio.com/reports/a.html"


def test_unusable_reports_dir_falls_back(monkeypatch, tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("not a dir")
    monkeypatch.setenv("REPORTS_DIR", str(blocker / "sub"))
    monkeypatch.setattr(rp, "DEFAULT_REPORTS_DIR", tmp_path / "fallback")
    assert rp.reports_dir() == tmp_path / "fallback" and (tmp_path / "fallback").is_dir()


def test_cleanup_removes_only_old_html(reports):
    reports.mkdir()
    old, new, other = reports / "old_1.html", reports / "new_1.html", reports / "keep.txt"
    for f in (old, new, other):
        f.write_text("x")
    long_ago = time.time() - 31 * 86400
    os.utime(old, (long_ago, long_ago))
    os.utime(other, (long_ago, long_ago))
    assert rp.cleanup_old_reports() == 1
    assert not old.exists() and new.exists() and other.exists()


def _fake_scraper_cls(results):
    class Fake:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def search(self, keyword, lat, lng, zoom, on_start=None):
            if on_start:
                on_start()
            return {"results": results, "viewport_shift_km": 0.0, "query": keyword}
    return Fake


RESULTS = [{"rank": 1, "name": "Warung Sunset", "data_id": "0x1:0x2", "place_id": "", "cid": "2",
            "rating": 4.7, "reviews_count": 300, "category": "Restaurant", "categories": []},
           {"rank": 2, "name": "Crate Cafe", "data_id": "0x1:0x3", "place_id": "", "cid": "3",
            "rating": 4.6, "reviews_count": 900, "category": "Cafe", "categories": []}]


def test_web_scan_saves_report_and_serves_it(reports, tmp_path, monkeypatch, api_headers):
    monkeypatch.delenv("FETCH_REVIEWS", raising=False)
    monkeypatch.setattr(main, "store", ScanStore(tmp_path / "scans"))
    monkeypatch.setattr(main, "GoogleMapsScraper", _fake_scraper_cls(RESULTS))
    scan = new_scan_doc(business="Warung Sunset", keyword="restaurant", lat=-8.65, lng=115.14,
                        grid_size=3, spacing_km=1.0, zoom=15, gl="id", hl="en")
    main.store.create(scan)
    asyncio.run(main._run_scan(scan["id"]))

    done = main.store.get(scan["id"])
    assert done["status"] == "done"
    assert re.fullmatch(r"https://check\.ryugastudio\.com/reports/warung-sunset_[0-9a-f]{10}\.html",
                        done["report_url"])
    assert (reports / done["report_file"]).is_file()

    # Served over HTTP by the /reports mount (pointed at this test's folder).
    app_mounts = [r for r in main.app.routes if getattr(r, "path", "") == "/reports"]
    monkeypatch.setattr(app_mounts[0].app, "directory", str(reports))
    monkeypatch.setattr(app_mounts[0].app, "all_directories", [str(reports)])
    client = TestClient(main.app)
    r = client.get(f"/reports/{done['report_file']}")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    assert "Warung Sunset" in r.text
    assert client.get("/reports/").status_code == 404          # no directory listing
    assert client.get("/reports/nope_0000000000.html").status_code == 404
    # The report itself is public (no login above); the API needs a session or key.
    assert client.get(f"/api/scans/{scan['id']}").status_code == 401
    assert client.get(f"/api/scans/{scan['id']}", headers=api_headers).json()["report_url"] == done["report_url"]


def test_bot_summary_links_report(reports, tmp_path, monkeypatch):
    monkeypatch.setattr(bot, "SCANS_DIR", tmp_path / "bot_scans")
    scan = new_scan_doc(business="Warung Sunset", keyword="restaurant", lat=-8.65, lng=115.14,
                        grid_size=3, spacing_km=1.0, zoom=15, gl="id", hl="en", source="telegram")
    for p in scan["points"]:
        p.update(status="done", results=RESULTS, rank=1, competitors=RESULTS[1:])
    metrics = compute_metrics(scan["points"])
    comps = aggregate_competitors(scan["points"], "Warung Sunset")
    url = bot._publish_report(scan, rp.render_html_report(scan, metrics, comps))
    assert url and url.startswith("https://check.ryugastudio.com/reports/warung-sunset_")
    assert (reports / scan["report_file"]).is_file() and scan["report_url"] == url
    text = bot.format_summary(scan, metrics, comps, 12.0, url)
    assert f'<a href="{url}">' in text
    assert "Client report" not in bot.format_summary(scan, metrics, comps, 12.0)
