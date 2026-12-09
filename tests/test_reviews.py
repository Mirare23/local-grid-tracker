import asyncio
import json

import pytest

from app import engine
from app import scraper as sc
from app.engine import collect_review_metrics, maybe_collect_review_metrics, new_scan_doc, review_targets
from app.ranking import aggregate_competitors, competitors_for_pin, compute_metrics
from app.report import render_html_report
from app.scraper import compute_review_metrics, parse_reviews_payload, review_within_days

NOW = 1_796_000_000.0   # fixed "now" (Nov 2026)
DAY = 86400


@pytest.mark.parametrize("when,exp", [
    ("just now", True), ("an hour ago", True), ("5 hours ago", True), ("yesterday", True),
    ("a day ago", True), ("3 days ago", True), ("30 days ago", True), ("31 days ago", False),
    ("a week ago", True), ("2 weeks ago", True), ("3 weeks ago", True), ("Edited 3 weeks ago", True),
    ("4 weeks ago", True), ("5 weeks ago", False),
    ("a month ago", False), ("2 months ago", False), ("a year ago", False), ("3 years ago", False),
    ("", None), (None, None), ("Local Guide · 12 reviews", None),
])
def test_relative_ages(when, exp):
    assert review_within_days(when, now=NOW) is exp


def test_exact_timestamp_and_date_win_over_relative_text():
    # "a month ago" is normally outside 30 days, but an exact date 25 days old is inside.
    assert review_within_days("a month ago", int((NOW - 25 * DAY) * 1e6), now=NOW) is True   # µs
    assert review_within_days("a week ago", int((NOW - 40 * DAY) * 1e3), now=NOW) is False   # ms
    assert review_within_days(None, NOW - 2 * DAY, now=NOW) is True                          # s
    assert review_within_days("2026-11-01", now=1_793_750_400.0 + 10 * DAY) is True
    assert review_within_days("Nov 1, 2026", now=1_793_750_400.0 + 45 * DAY) is False


def _rv(when, reply=False, ts=None):
    return {"when": when, "timestamp": ts, "owner_reply": reply}


def test_metrics_formula():
    reviews = [_rv("2 days ago", True), _rv("a week ago", True), _rv("3 weeks ago"),
               _rv("a month ago", True), _rv("2 months ago"), _rv("a year ago")]
    m = compute_review_metrics(reviews, sample_limit=20, now=NOW)
    assert m["reviews_last_30_days"] == 3
    assert m["owner_reply_rate_pct"] == round(3 / 6 * 100, 1) == 50.0
    assert m["sampled_reviews"] == 6 and m["reviews_last_30_days_capped"] is False
    assert compute_review_metrics([_rv("a day ago", True)] * 2 + [_rv("a day ago")], now=NOW)[
        "owner_reply_rate_pct"] == 66.7


def test_metrics_unavailable_and_edge_cases():
    none = compute_review_metrics(None)
    assert none["reviews_last_30_days"] is None and none["owner_reply_rate_pct"] is None
    empty = compute_review_metrics([])
    assert empty["reviews_last_30_days"] == 0 and empty["owner_reply_rate_pct"] is None
    # Full newest-first sample, all recent: true count may be higher -> capped.
    full = compute_review_metrics([_rv("a day ago")] * 20, sample_limit=20, now=NOW)
    assert full["reviews_last_30_days"] == 20 and full["reviews_last_30_days_capped"]
    # Most dates unreadable -> no velocity, but reply rate still known.
    junk = compute_review_metrics([_rv(None, True), _rv(None), _rv("a day ago")], now=NOW)
    assert junk["reviews_last_30_days"] is None and junk["owner_reply_rate_pct"] == 33.3
    # Not sorted newest-first: a 30-day count would be meaningless.
    assert compute_review_metrics([_rv("a day ago")], newest_first=False)["reviews_last_30_days"] is None


def _payload(records):
    return ")]}'\n" + json.dumps([None, "next", records])


def test_parse_reviews_payload_and_fail_closed():
    rec = lambda when, reply: [["id", [None, None, 1_795_000_000_000_000, None, None, None, when],  # noqa: E731
                                None, [None] * 14 + [[[reply]]] if reply else None]]
    out = parse_reviews_payload(_payload([rec("2 weeks ago", "Thank you!"), rec("a month ago", None)]))
    assert out == [{"when": "2 weeks ago", "timestamp": 1_795_000_000_000_000, "owner_reply": True},
                   {"when": "a month ago", "timestamp": 1_795_000_000_000_000, "owner_reply": False}]
    assert parse_reviews_payload(")]}'\n[null, null]") == []          # place without reviews
    with pytest.raises(sc.ScraperError):                               # layout changed
        parse_reviews_payload(_payload([[["id", ["no", "dates", "here"]]]]))
    with pytest.raises(sc.ScraperError):
        parse_reviews_payload(")]}'\n[null, null, \"oops\"]")


TARGET = "Warung Sunset"


def _scan():
    scan = new_scan_doc(business=TARGET, keyword="restaurant", lat=-8.65, lng=115.14,
                        grid_size=3, spacing_km=1.0, zoom=15, gl="id", hl="en")
    names = ["A Cafe", "B Bistro", TARGET, "C Grill", "D Deli", "E Eatery"]
    for p in scan["points"]:
        res = [{"rank": i + 1, "name": n, "data_id": f"0x1:0x{i + 10:x}", "place_id": None, "cid": None,
                "rating": 4.5, "reviews_count": 500, "category": "Restaurant"} for i, n in enumerate(names)]
        p.update(status="done", results=res, rank=3, competitors=competitors_for_pin(res, TARGET))
    return scan


def test_review_targets_are_target_plus_top_competitors():
    ids = review_targets(_scan(), n_competitors=3)
    assert ids == ["0x1:0xc", "0x1:0xa", "0x1:0xb", "0x1:0xd"]   # target first, then top 3


class FakeScraper:
    def __init__(self, data, places=None):
        self.data, self.calls, self.places, self.lookups = data, [], places or {}, []

    async def lookup_place(self, name, address=None):
        self.lookups.append(name)
        return self.places.get(name)

    async def fetch_reviews(self, data_id, limit=None):
        self.calls.append(data_id)
        return self.data.get(data_id)


def test_collect_review_metrics_marks_failures_as_none():
    fake = FakeScraper({"0x1:0xc": [_rv("2 days ago", True), _rv("2 months ago")]})
    out = asyncio.run(collect_review_metrics(fake, _scan(), n_competitors=2))
    assert fake.calls == ["0x1:0xc", "0x1:0xa", "0x1:0xb"]
    assert out["0x1:0xc"]["owner_reply_rate_pct"] == 50.0
    assert out["0x1:0xa"]["reviews_last_30_days"] is None and out["0x1:0xa"]["owner_reply_rate_pct"] is None


def test_maybe_collect_is_off_by_default_and_never_raises(monkeypatch):
    monkeypatch.delenv("FETCH_REVIEWS", raising=False)
    assert asyncio.run(maybe_collect_review_metrics(FakeScraper({}), _scan())) is None

    class Boom:
        async def fetch_reviews(self, *a):
            raise RuntimeError("boom")

        async def lookup_place(self, *a):
            return None
    monkeypatch.setenv("FETCH_REVIEWS", "1")
    assert asyncio.run(maybe_collect_review_metrics(Boom(), _scan())) is None


def test_report_labels_from_scan_review_metrics():
    scan = _scan()
    scan["review_metrics"] = {
        "0x1:0xc": compute_review_metrics([_rv("2 days ago", True), _rv("a week ago"), _rv("a year ago", True)], now=NOW),
        "0x1:0xa": compute_review_metrics(None),
    }
    h = render_html_report(scan, compute_metrics(scan["points"]), aggregate_competitors(scan["points"], TARGET))
    raw = h.split("const D = ", 1)[1].split(";\n", 1)[0]
    d = json.loads(raw.replace("<\\/", "</"))
    vp = d["venue"]["profile"]
    assert vp["velocity_label"] == "2 (last 30d)" and vp["reviews_last_30_days"] == 2
    assert vp["reply_label"] == "67%" and vp["owner_reply_rate_pct"] == 66.7
    a = next(c for c in d["competitors"] if c["name"] == "A Cafe")["profile"]
    assert a["velocity_label"] == a["reply_label"] == "not captured"
    assert a["reviews_last_30_days"] is None and a["owner_reply_rate_pct"] is None
    # Manual profile overrides scraped values.
    h2 = render_html_report(scan, compute_metrics(scan["points"]), [],
                            {"venues": {TARGET: {"reply_rate": 0.9}}})
    assert '"reply_label": "90%"' in h2


# ------------------------------------------------------------------ Serper /reviews
from app.engine import MAX_REVIEW_VENUES  # noqa: E402
from app.scraper import GoogleMapsScraper, parse_serper_reviews, serper_place_query  # noqa: E402

DATA_ID = "0x2dd2448a2c599cd3:0xda638b6c0c520fbb"


def test_serper_place_query():
    assert serper_place_query(DATA_ID) == {"cid": str(int("da638b6c0c520fbb", 16))} == {"cid": "15736574819142078395"}
    assert serper_place_query("ChIJL8DOsus50i0Ry0DN71eQC10") == {"placeId": "ChIJL8DOsus50i0Ry0DN71eQC10"}
    assert serper_place_query("15736574819142078395") == {"cid": "15736574819142078395"}
    assert serper_place_query("Some Cafe") is None and serper_place_query("") is None


def test_parse_serper_reviews_maps_fields():
    page = parse_serper_reviews({"reviews": [
        {"date": "2 weeks ago", "isoDate": "2026-11-20T08:00:00.000Z", "response": {"snippet": "Thanks!"}},
        {"date": "a month ago", "response": None},
        {"date": "3 days ago", "response": {"date": "2 days ago", "snippet": ""}},
        {"date": "a week ago", "response": "Terima kasih"},
        "junk",
    ], "nextPageToken": "tok"})
    assert page["next"] == "tok"
    assert [r["owner_reply"] for r in page["reviews"]] == [True, False, False, True]
    assert page["reviews"][0]["timestamp"] == 1795161600.0 and page["reviews"][1]["timestamp"] is None
    assert parse_serper_reviews({})["reviews"] == [] and parse_serper_reviews({})["next"] is None
    with pytest.raises(sc.ScraperError):
        parse_serper_reviews({"reviews": "nope"})


class FakeResp:
    def __init__(self, status, data=None, text=""):
        self.status_code, self._data, self.text = status, data, text

    def json(self):
        return self._data


class FakeSession:
    def __init__(self, responses, calls):
        self.responses, self.calls = responses, calls

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def post(self, url, headers=None, data=None):
        self.calls.append(("POST", url, headers, json.loads(data)))
        return self.responses.pop(0)

    async def get(self, url, params=None):
        self.calls.append(("GET", url, None, params))
        return self.responses.pop(0)


def _fetch(monkeypatch, responses, ref=DATA_ID, limit=20, key="test-key"):
    calls = []
    if key:
        monkeypatch.setenv("SERPER_API_KEY", key)
    else:
        monkeypatch.delenv("SERPER_API_KEY", raising=False)

    async def run():
        async with GoogleMapsScraper(delay=(0, 0)) as s:
            s.new_session = lambda: FakeSession(responses, calls)
            return await s.fetch_reviews(ref, limit)
    return asyncio.run(run()), calls


def _serper_page(n, when="a day ago", token=None, reply=False):
    return FakeResp(200, {"reviews": [{"date": when, "response": {"snippet": "ok"} if reply else None}] * n,
                          "nextPageToken": token})


def test_serper_fetch_request_and_pagination(monkeypatch):
    out, calls = _fetch(monkeypatch, [_serper_page(10, token="p2", reply=True), _serper_page(10, "2 months ago")])
    assert len(out) == 20
    method, url, headers, body = calls[0]
    assert (method, url) == ("POST", "https://google.serper.dev/reviews")
    assert headers == {"X-API-KEY": "test-key", "Content-Type": "application/json"}
    assert body["cid"] == "15736574819142078395" and body["sortBy"] == "newest" and "nextPageToken" not in body
    assert calls[1][3]["nextPageToken"] == "p2"
    m = compute_review_metrics(out, sample_limit=20)
    assert m["reviews_last_30_days"] == 10 and m["owner_reply_rate_pct"] == 50.0


def test_serper_place_id_and_single_page(monkeypatch):
    out, calls = _fetch(monkeypatch, [_serper_page(4)], ref="ChIJL8DOsus50i0Ry0DN71eQC10")
    assert len(out) == 4 and len(calls) == 1          # no token -> no second page
    assert calls[0][3]["placeId"] == "ChIJL8DOsus50i0Ry0DN71eQC10" and "cid" not in calls[0][3]


@pytest.mark.parametrize("responses", [
    [FakeResp(403, {"message": "Unauthorized"})],
    [FakeResp(400, {"message": "Not enough credits"})],
    [_serper_page(10, token="p2"), FakeResp(429, {})],   # partial sample -> None, not an undercount
    [FakeResp(200, {"reviews": "bad"})],
])
def test_serper_failures_fall_back_to_none(monkeypatch, responses):
    out, _ = _fetch(monkeypatch, responses)
    assert out is None


def test_serper_rejects_unknown_ref_without_request(monkeypatch):
    out, calls = _fetch(monkeypatch, [], ref="Some Cafe")
    assert out is None and calls == []


def test_without_key_direct_rpc_403_is_none(monkeypatch):
    out, calls = _fetch(monkeypatch, [FakeResp(403, text=")]}'\n[]")], key="")
    assert out is None and calls[0][0] == "GET" and calls[0][1] == sc.REVIEWS_URL
    out, calls = _fetch(monkeypatch, [], ref="ChIJL8DOsus50i0Ry0DN71eQC10", key="")
    assert out is None and calls == []                # direct RPC needs a data_id


def test_review_targets_capped_at_four_and_place_id_fallback():
    scan = _scan()
    assert len(review_targets(scan, n_competitors=10)) == MAX_REVIEW_VENUES == 4
    for p in scan["points"]:
        for r in p["results"]:
            if r["name"] == TARGET:
                r.update(data_id="", place_id="ChIJtargetPlaceId12345")
    assert review_targets(scan, 1)[0] == "ChIJtargetPlaceId12345"
    scan["review_metrics"] = {"ChIJtargetPlaceId12345": compute_review_metrics([_rv("a day ago", True)], now=NOW)}
    h = render_html_report(scan, compute_metrics(scan["points"]), [])
    assert '"velocity_label": "1 (last 30d)"' in h and '"reply_label": "100%"' in h



# ------------------------------------------------------------------ full-scan review path
from app.engine import place_ref, review_venues  # noqa: E402


def test_fetch_flag_is_read_at_call_time(monkeypatch):
    monkeypatch.setenv("FETCH_REVIEWS", "1")
    assert sc.fetch_reviews_enabled()
    monkeypatch.setenv("FETCH_REVIEWS", "0")
    assert not sc.fetch_reviews_enabled()


def test_place_ref_fallback_order():
    assert place_ref({"data_id": DATA_ID, "cid": "1"}) == (DATA_ID, "data_id")
    link = "https://www.google.com/maps/place/X/data=!4m2!3m1!1s0x2dd2448a2c599cd3:0xda638b6c0c520fbb"
    assert place_ref({"data_id": "", "link": link}) == (DATA_ID, "url")
    assert place_ref({"data_id": None, "resolved_url": link.replace(":", "%3A")}) == (DATA_ID, "url")
    assert place_ref({"cid": "15736574819142078395", "place_id": "ChIJx"}) == ("15736574819142078395", "cid")
    assert place_ref({"place_id": "ChIJL8DOsus50i0Ry0DN71eQC10"}) == ("ChIJL8DOsus50i0Ry0DN71eQC10", "place_id")
    assert place_ref({"name": "No Ids"}) == (None, "none")


def test_target_outside_top20_uses_business_link_place():
    scan = _scan()
    for p in scan["points"]:
        p["results"] = [r for r in p["results"] if r["name"] != TARGET]
    scan["params"]["business_place"] = {"name": TARGET, "data_id": DATA_ID, "lat": 0, "lng": 0}
    v = review_venues(scan, 3)
    assert v[0]["role"] == "target" and v[0]["data_id"] == DATA_ID and len(v) == 4


def test_missing_ids_resolved_by_lookup_and_summary_logged(caplog, monkeypatch):
    scan = _scan()
    for p in scan["points"]:
        for r in p["results"]:
            if r["name"] in ("A Cafe", TARGET):
                r.update(data_id="", cid="", place_id="")
    fake = FakeScraper({DATA_ID: [_rv("a day ago", True)], "0x1:0xb": [_rv("2 months ago")]},
                       places={"A Cafe": {"name": "A Cafe", "data_id": DATA_ID}})
    monkeypatch.setenv("SERPER_API_KEY", "k")
    with caplog.at_level("INFO", logger="engine"):
        out = asyncio.run(collect_review_metrics(fake, scan, n_competitors=2))
    assert fake.lookups == [TARGET, "A Cafe"]              # only venues without any id
    assert out[DATA_ID]["ref_source"] == "lookup" and out["name:a cafe"]["owner_reply_rate_pct"] == 100.0
    assert out["name:warung sunset"]["ref"] is None and out["name:warung sunset"]["ref_source"] == "none"
    line = next(r.message for r in caplog.records if r.message.startswith("reviews scan="))
    assert "source=serper" in line and "id 2/3" in line and "data 2/3" in line and "target=no id" in line

    # Report finds metrics for a competitor row that had no id, via its name alias.
    scan["review_metrics"] = out
    h = render_html_report(scan, compute_metrics(scan["points"]), aggregate_competitors(scan["points"], TARGET))
    d = json.loads(h.split("const D = ", 1)[1].split(";\n", 1)[0].replace("<\\/", "</"))
    a = next(c for c in d["competitors"] if c["name"] == "A Cafe")["profile"]
    assert a["velocity_label"] == "1 (last 30d)" and a["reply_label"] == "100%"
    assert d["venue"]["profile"]["velocity_label"] == "not captured"


def test_skip_is_logged_when_flag_off(caplog, monkeypatch):
    monkeypatch.delenv("FETCH_REVIEWS", raising=False)
    with caplog.at_level("INFO", logger="engine"):
        assert asyncio.run(maybe_collect_review_metrics(FakeScraper({}), _scan())) is None
    assert any("FETCH_REVIEWS is not 1" in r.message for r in caplog.records)
