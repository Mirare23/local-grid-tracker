"""Google Maps link resolver (offline: the HTTP session is faked) + API / bot wiring."""
import asyncio
import json
from urllib.parse import quote

import pytest

import bot
from app import scraper as sc
from app.scraper import LinkResolveError, parse_gmaps_url, resolve_gmaps_link, resolve_scan_inputs

DATA_ID = "0x2e69f5d2e764b12d:0x3d2ad6e1e0e9bcc8"
PLACE_URL = ("https://www.google.com/maps/place/National+Monument/@-6.1753924,106.8245779,17z/"
             f"data=!3m1!4b1!4m6!3m5!1s{DATA_ID}!8m2!3d-6.1753924!4d106.8271528!16zL20vMDNkbjdo?entry=ttu")


def _biz(name="National Monument", lat=-6.1753083, lng=106.8271106, data_id=DATA_ID):
    """Minimal business record in the tbm=map / preview-place layout (see scraper docstring)."""
    b = [None] * 80
    b[11], b[10], b[78], b[39] = name, data_id, "ChIJLbFk59L1aS4RyLzp4OHWKj0", "Merdeka Square, Jakarta"
    b[9] = [None, None, lat, lng]
    return b


class FakeResp:
    def __init__(self, status=200, text="", headers=None, url=""):
        self.status_code, self.text, self.headers, self.url = status, text, headers or {}, url


class FakeSession:
    """Routes by URL prefix; records every request."""

    def __init__(self, routes):
        self.routes, self.calls = routes, []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        pass

    async def get(self, url, params=None, allow_redirects=False):
        self.calls.append((url, params))
        for prefix, resp in self.routes.items():
            if url.startswith(prefix):
                return resp(url, params) if callable(resp) else resp
        raise AssertionError(f"unexpected request {url}")


@pytest.fixture(autouse=True)
def _clear_cache():
    sc._resolve_cache.clear()
    yield
    sc._resolve_cache.clear()


def _use(monkeypatch, routes, per_client=None):
    """Fake sessions. `per_client` maps an impersonation name to its own routes."""
    sess = FakeSession(routes)
    sess.clients = []

    def factory(timeout, impersonate="chrome"):
        sess.clients.append(impersonate)
        if per_client and impersonate in per_client:
            other = FakeSession(per_client[impersonate])
            other.calls = sess.calls
            return other
        return sess
    monkeypatch.setattr(sc, "_session", factory)
    return sess


def run(coro):
    return asyncio.run(coro)


# ---------------------------------------------------------------- offline URL parsing
def test_parse_place_url_prefers_pin_over_camera():
    info = parse_gmaps_url(PLACE_URL)
    assert info["name"] == "National Monument"
    assert (info["lat"], info["lng"], info["coords_source"]) == (-6.1753924, 106.8271528, "pin")
    assert info["data_id"] == DATA_ID and info["cid"] == str(int("3d2ad6e1e0e9bcc8", 16))


@pytest.mark.parametrize("url,exp", [
    ("https://www.google.com/maps/place/Joe's+Pizza/@40.73,-74.0021,17z", (40.73, -74.0021, "viewport")),
    ("https://maps.google.com/?q=-6.2088,106.8456", (-6.2088, 106.8456, "query")),
    ("https://www.google.com/maps?ll=-8.69,115.17&z=15", (-8.69, 115.17, "query")),
    ("https://www.google.com/maps/search/?api=1&query=loc:-6.2,106.8", (-6.2, 106.8, "query")),
    ("https://www.google.com/maps?q=-8.72206,+115.1841716", (-8.72206, 115.1841716, "query")),
    # dropped pins: exact coordinates in the path
    ("https://www.google.com/maps/search/-8.72206,+115.1841716?entry=tts", (-8.72206, 115.1841716, "pin")),
    ("https://www.google.com/maps/search/-8.72206,%20115.1841716", (-8.72206, 115.1841716, "pin")),
    ("https://www.google.com/maps/place/-8.72206,115.1841716/@-8.72,115.18,17z", (-8.72206, 115.1841716, "pin")),
])
def test_parse_fallback_coords(url, exp):
    info = parse_gmaps_url(url)
    assert (info["lat"], info["lng"], info["coords_source"]) == exp


def test_parse_name_decoding_and_ids():
    info = parse_gmaps_url("https://www.google.com/maps/place/Caf%C3%A9+%26+Bar+Jaya/")
    assert info["name"] == "Café & Bar Jaya" and info["lat"] is None
    info = parse_gmaps_url("https://www.google.com/maps?q=Joe%27s+Pizza,+7+Carmine+St&ftid=0x89C2:0x43B2")
    assert info["query"] == "Joe's Pizza, 7 Carmine St" and info["data_id"] == "0x89c2:0x43b2"
    assert parse_gmaps_url("https://maps.google.com/?cid=123456789012")["cid"] == "123456789012"
    # coordinates in the place segment are not a name
    assert parse_gmaps_url("https://www.google.com/maps/place/-6.17,106.82/@-6.17,106.82,17z")["name"] is None


def test_parse_consent_wrapper():
    info = parse_gmaps_url("https://consent.google.com/ml?continue=" + quote(PLACE_URL, safe=""))
    assert info["name"] == "National Monument" and info["coords_source"] == "pin"


def test_extract_link_from_share_text():
    assert sc.extract_link("Kopi Kenangan\nhttps://maps.app.goo.gl/AbC123?g_st=ic.") == "https://maps.app.goo.gl/AbC123?g_st=ic"
    assert sc.extract_link("maps.app.goo.gl/AbC123") == "https://maps.app.goo.gl/AbC123"
    assert sc.extract_link("just a name") is None
    assert sc.looks_like_gmaps_link("https://www.google.co.id/maps/place/x")
    assert not sc.looks_like_gmaps_link("https://example.com/maps/place/x")


# ---------------------------------------------------------------- resolver (faked network)
def test_full_place_url_needs_no_network(monkeypatch):
    sess = _use(monkeypatch, {})
    r = run(resolve_gmaps_link(PLACE_URL))
    assert (r["name"], r["lat"], r["lng"]) == ("National Monument", -6.1753924, 106.8271528)
    assert r["resolved_url"] == PLACE_URL and r["data_id"] == DATA_ID and not r["approximate"]
    assert sess.calls == []


def test_short_link_follows_redirect_as_mobile_client(monkeypatch):
    sess = _use(monkeypatch, {"https://maps.app.goo.gl/": FakeResp(302, headers={"location": PLACE_URL})})
    r = run(resolve_gmaps_link("https://maps.app.goo.gl/AbC123"))
    assert r["resolved_url"] == PLACE_URL and r["lat"] == -6.1753924
    assert sess.clients[0] == "safari_ios"
    # the place URL already has the pin: the Maps page itself is never fetched
    assert [c[0] for c in sess.calls] == ["https://maps.app.goo.gl/AbC123"]


INTERSTITIAL = FakeResp(200, '<html><link rel="canonical" href="https://maps.app.goo.gl/AbC123"></html>')


def test_app_interstitial_falls_back_to_next_client(monkeypatch):
    sess = _use(monkeypatch, {}, per_client={
        "safari_ios": {"https://maps.app.goo.gl/": INTERSTITIAL},
        "chrome_android": {"https://maps.app.goo.gl/": FakeResp(302, headers={"location": PLACE_URL})},
    })
    r = run(resolve_gmaps_link("https://maps.app.goo.gl/AbC123"))
    assert r["name"] == "National Monument" and sess.clients[:2] == ["safari_ios", "chrome_android"]


def test_interstitial_for_every_client_is_a_clear_error(monkeypatch):
    _use(monkeypatch, {"https://maps.app.goo.gl/": INTERSTITIAL})
    with pytest.raises(LinkResolveError, match="app page"):
        run(resolve_gmaps_link("https://maps.app.goo.gl/AbC123"))


def test_html_redirect_via_og_url(monkeypatch):
    page = f'<html><meta content="{PLACE_URL}" property="og:url"></html>'
    _use(monkeypatch, {"https://maps.app.goo.gl/": FakeResp(200, page)})
    r = run(resolve_gmaps_link("https://maps.app.goo.gl/AbC123"))
    assert r["resolved_url"] == PLACE_URL and r["coords_source"] == "pin"


def test_redirect_off_google_is_refused(monkeypatch):
    _use(monkeypatch, {"https://maps.app.goo.gl/": FakeResp(302, headers={"location": "http://169.254.169.254/latest"})})
    with pytest.raises(LinkResolveError, match="Not a Google Maps link"):
        run(resolve_gmaps_link("https://maps.app.goo.gl/AbC123"))


def test_non_google_link_is_refused_without_request(monkeypatch):
    sess = _use(monkeypatch, {})
    with pytest.raises(LinkResolveError):
        run(resolve_gmaps_link("http://localhost:8001/maps/place/x/@1,2"))
    assert sess.calls == []


def test_id_only_link_uses_preview_place(monkeypatch):
    payload = ")]}'\n" + json.dumps([None, [], None, None, None, None, _biz()])
    _use(monkeypatch, {sc.PREVIEW_PLACE_URL: FakeResp(200, payload)})
    r = run(resolve_gmaps_link("https://maps.google.com/?cid=4407571450964851912"))
    assert r["name"] == "National Monument" and r["coords_source"] == "place"
    assert (r["lat"], r["lng"]) == (-6.1753083, 106.8271106) and r["data_id"] == DATA_ID


def test_name_only_link_uses_search_and_flags_ambiguity(monkeypatch):
    def search(url, params):
        rows = [[None] * 14 + [_biz("Kopi Kenangan", -8.6, 115.1, f"0x1:0x{i}")] for i in range(3)]
        return FakeResp(200, ")]}'\n" + json.dumps([[None, [None] + rows], None]))
    _use(monkeypatch, {sc.SEARCH_URL: search})
    r = run(resolve_gmaps_link("https://www.google.com/maps/place/Kopi+Kenangan/"))
    assert r["coords_source"] == "search" and r["approximate"] is True
    assert r["data_id"] is None            # ambiguous: don't pin the scan to a random branch


def test_dead_short_link(monkeypatch):
    _use(monkeypatch, {"https://maps.app.goo.gl/": FakeResp(404, "<title>Dynamic Link Not Found</title>")})
    with pytest.raises(LinkResolveError, match="doesn't exist"):
        run(resolve_gmaps_link("https://maps.app.goo.gl/nope"))


def test_resolve_is_cached(monkeypatch):
    sess = _use(monkeypatch, {
        "https://maps.app.goo.gl/": FakeResp(302, headers={"location": PLACE_URL}),
        "https://www.google.com/": FakeResp(200, ""),
    })
    run(resolve_gmaps_link("https://maps.app.goo.gl/AbC123"))
    n = len(sess.calls)
    run(resolve_gmaps_link("https://maps.app.goo.gl/AbC123"))
    assert len(sess.calls) == n


# ---------------------------------------------------------------- shared scan-input rules
CENTER_URL = "https://www.google.com/maps/place/Senayan/@-6.2186,106.8023,15z"


def test_scan_inputs_precedence(monkeypatch):
    _use(monkeypatch, {})
    r = run(resolve_scan_inputs(business_link=PLACE_URL))
    assert (r["business"], r["target"], r["lat"]) == ("National Monument", DATA_ID, -6.1753924)
    r = run(resolve_scan_inputs(business="My label", business_link=PLACE_URL, lat=-6.3, lng=106.9))
    assert (r["business"], r["target"], r["lat"], r["lng"]) == ("My label", DATA_ID, -6.3, 106.9)
    r = run(resolve_scan_inputs(business_link=PLACE_URL, center_link=CENTER_URL, lat=-6.3, lng=106.9))
    assert (r["lat"], r["lng"]) == (-6.2186, 106.8023)
    r = run(resolve_scan_inputs(business="Joe's", lat=1.0, lng=2.0))
    assert r["target"] == "Joe's" and r["business_place"] is None
    with pytest.raises(LinkResolveError):
        run(resolve_scan_inputs(business="Joe's"))


# ---------------------------------------------------------------- API
@pytest.fixture
def client(monkeypatch, tmp_path, api_headers):
    from fastapi.testclient import TestClient
    from app import main
    from app.store import ScanStore
    monkeypatch.setattr(main, "store", ScanStore(tmp_path))

    async def no_run(scan_id):
        return None
    monkeypatch.setattr(main, "_run_scan", no_run)
    _use(monkeypatch, {})
    return TestClient(main.app, headers=api_headers), main


def test_api_resolve_link(client):
    c, _ = client
    r = c.post("/api/resolve-link", json={"url": PLACE_URL})
    assert r.status_code == 200
    assert r.json()["name"] == "National Monument" and r.json()["lat"] == -6.1753924
    assert c.post("/api/resolve-link", json={"url": "https://example.com/x"}).status_code == 422


def test_api_scan_with_links_and_spec_field_names(client):
    c, main = client
    r = c.post("/api/scan", json={"business_link": PLACE_URL, "center_link": CENTER_URL,
                                  "keyword": "museum", "grid_size": "3x3", "spacing_km": 1.5})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["business"] == "National Monument" and body["target"] == DATA_ID
    assert (body["lat"], body["lng"], body["spacing_km"]) == (-6.2186, 106.8023, 1.5)
    prm = main.store.get(body["id"])["params"]
    assert prm["grid_size"] == 3 and prm["business_place"]["data_id"] == DATA_ID


def test_api_scan_dashboard_payload_still_works(client):
    c, _ = client
    r = c.post("/api/scans", json={"business": "Joe's Pizza", "keyword": "pizza", "lat": 40.73,
                                   "lng": -74.0, "grid_size": 5, "distance_km": 1})
    assert r.status_code == 201 and r.json()["target"] == "Joe's Pizza"
    r = c.post("/api/scan", json={"business_name": "X", "keyword": "pizza"})
    assert r.status_code == 422 and "center" in r.json()["detail"].lower()


# ---------------------------------------------------------------- bot uses the same rules
def test_bot_parses_links():
    a = bot.parse_scan_args("https://maps.app.goo.gl/AbC123 | coffee shop")
    assert (a.business, a.business_link, a.lat, a.center_link) == ("", "https://maps.app.goo.gl/AbC123", None, None)
    a = bot.parse_scan_args("My Cafe https://maps.app.goo.gl/AbC | coffee | https://maps.app.goo.gl/XyZ | 5x5 | 1")
    assert (a.business, a.center_link, a.grid_size) == ("My Cafe", "https://maps.app.goo.gl/XyZ", 5)
    with pytest.raises(bot.UsageError):
        bot.parse_scan_args("Plain name | coffee")   # no link -> center required


def test_bot_resolves_like_api(monkeypatch):
    _use(monkeypatch, {})
    a = bot.parse_scan_args(f"{PLACE_URL} | museum | | 3")
    scan = bot.new_scan(a, run(bot.resolve_args(a)))
    prm = scan["params"]
    assert (prm["business"], prm["target"], prm["lat"]) == ("National Monument", DATA_ID, -6.1753924)
    assert "exact place" in bot._match_line(prm) and "business location" in bot._center_line(prm)


@pytest.mark.parametrize("title,exp", [
    ("Tropicana Spa · Jl. Kartika Plaza, Kuta - Google Maps", "Tropicana Spa"),
    ("Tropicana Spa · Google Maps", "Tropicana Spa"),
    ("Google Maps", None), ("Dropped pin", None), ("-8.72206, 115.1841716", None),
    ("8°43'19.4\"S 115°11'03.0\"E", None),
])
def test_og_title_cleanup(title, exp):
    import html
    assert sc._og_title(f'<meta content="{html.escape(title)}" property="og:title">') == exp
