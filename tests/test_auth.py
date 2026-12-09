import time

import pytest
from fastapi.testclient import TestClient

import app.main as main
from app import auth
from app.store import ScanStore
from conftest import TEST_API_KEY, TEST_PASSWORD, TEST_USER


@pytest.fixture
def reports_dir(tmp_path, monkeypatch):
    folder = tmp_path / "reports"
    folder.mkdir()
    (folder / "warung-sunset_0123456789.html").write_text("<!DOCTYPE html><h1>Warung Sunset</h1>")
    mount = next(r for r in main.app.routes if getattr(r, "path", "") == "/reports")
    monkeypatch.setattr(mount.app, "directory", str(folder))
    monkeypatch.setattr(mount.app, "all_directories", [str(folder)])
    return folder


@pytest.fixture
def client(tmp_path, monkeypatch, reports_dir):
    monkeypatch.setattr(main, "store", ScanStore(tmp_path / "scans"))
    return TestClient(main.app, follow_redirects=False)


def login(c, username=TEST_USER, password=TEST_PASSWORD, next_url=None):
    data = {"username": username, "password": password}
    if next_url is not None:
        data["next"] = next_url
    return c.post("/login", data=data)


# ---------------------------------------------------------------- unauthenticated
def test_dashboard_redirects_to_login(client):
    r = client.get("/")
    assert r.status_code == 302 and r.headers["location"] == "/login?next=%2F"


def test_unknown_page_redirect_keeps_path_and_query(client):
    r = client.get("/runs?x=1&y=2")
    assert r.status_code == 302
    assert r.headers["location"] == "/login?next=%2Fruns%3Fx%3D1%26y%3D2"


@pytest.mark.parametrize("method,path", [
    ("get", "/api/config"), ("get", "/api/scans"), ("get", "/api/scans/abc"),
    ("post", "/api/scans"), ("post", "/api/scan"), ("post", "/api/resolve-link"),
    ("get", "/api/scans/abc/export.csv"), ("get", "/api/scans/abc/report.html"),
])
def test_api_returns_401(client, method, path):
    r = getattr(client, method)(path)
    assert r.status_code == 401 and r.json() == {"detail": "Not authenticated"}


def test_json_or_xhr_requests_outside_api_get_401(client):
    assert client.get("/", headers={"Accept": "application/json"}).status_code == 401
    assert client.get("/export", headers={"X-Requested-With": "XMLHttpRequest"}).status_code == 401


def test_api_key_header(client):
    assert client.get("/api/scans", headers={"X-API-Key": TEST_API_KEY}).status_code == 200
    assert client.get("/api/scans", headers={"X-API-Key": "wrong"}).status_code == 401
    assert client.get("/api/scans", headers={"X-API-Key": ""}).status_code == 401


def test_api_key_disabled_when_unset(client, monkeypatch):
    monkeypatch.setenv("API_ACCESS_KEY", "")
    assert client.get("/api/scans", headers={"X-API-Key": ""}).status_code == 401
    assert client.get("/api/scans", headers={"X-API-Key": TEST_API_KEY}).status_code == 401


def test_public_paths(client):
    assert client.get("/health").json() == {"ok": True}
    assert client.get("/login").status_code == 200
    r = client.get("/reports/warung-sunset_0123456789.html")
    assert r.status_code == 200 and "Warung Sunset" in r.text
    assert client.get("/reports/missing_0000000000.html").status_code == 404
    assert client.get("/reports/").status_code == 404           # still no directory listing


def test_docs_are_behind_login_even_in_dev(client):
    for path in ("/docs", "/openapi.json"):
        assert client.get(path).status_code in (302, 401)


# ---------------------------------------------------------------- login
def test_login_page_renders_form(client):
    r = client.get("/login?next=/api/scans")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert 'name="username"' in r.text and 'type="password"' in r.text
    assert 'name="next" value="/api/scans"' in r.text


def test_login_page_escapes_next(client):
    r = client.get('/login?next=/x"><script>alert(1)</script>')
    assert "<script>alert(1)" not in r.text and "&quot;&gt;&lt;script&gt;" in r.text


@pytest.mark.parametrize("username,password", [
    (TEST_USER, "wrong password"), ("someone", TEST_PASSWORD), ("", ""), (TEST_USER.upper(), TEST_PASSWORD),
])
def test_invalid_credentials_fail(client, username, password):
    r = login(client, username, password)
    assert r.status_code == 401 and "Incorrect username or password" in r.text
    assert auth.SESSION_COOKIE not in r.cookies
    assert client.get("/").status_code == 302
    assert client.get("/api/scans").status_code == 401


def test_valid_login_grants_access(client):
    r = login(client, next_url="/")
    assert r.status_code == 303 and r.headers["location"] == "/"
    cookie = r.headers["set-cookie"].lower()
    assert f"{auth.SESSION_COOKIE}=" in cookie and "httponly" in cookie and "samesite=lax" in cookie
    assert client.get("/").status_code == 200
    assert client.get("/api/scans").json() == []
    assert client.get("/api/config").status_code == 200
    r = client.get("/login")                                    # already signed in
    assert r.status_code == 302 and r.headers["location"] == "/"


def test_login_redirects_to_next(client):
    r = login(client, next_url="/api/scans?limit=5")
    assert r.headers["location"] == "/api/scans?limit=5"


@pytest.mark.parametrize("target", [
    "https://evil.com", "//evil.com", "/\\evil.com", "\\\\evil.com", "evil.com", "javascript:alert(1)",
    "/\tevil", "/login", "/logout", "", None,
])
def test_open_redirects_blocked(client, target):
    assert auth.safe_next(target) == "/"
    r = login(client, next_url=target)
    assert r.status_code == 303 and r.headers["location"] == "/"


def test_safe_next_keeps_relative_paths():
    assert auth.safe_next("/") == "/"
    assert auth.safe_next("/api/scans/1?x=a%2Fb") == "/api/scans/1?x=a%2Fb"


def test_logout_clears_session(client):
    login(client)
    r = client.post("/logout")
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert client.get("/").status_code == 302
    assert client.get("/api/scans").status_code == 401


def test_get_logout_also_works(client):
    login(client)
    assert client.get("/logout").headers["location"] == "/login"
    assert client.get("/api/scans").status_code == 401


# ---------------------------------------------------------------- sessions
def test_session_expires_after_max_age(client, monkeypatch):
    login(client)
    assert client.get("/api/scans").status_code == 200
    later = time.time() + auth.SESSION_MAX_AGE + 1
    monkeypatch.setattr(auth.time, "time", lambda: later)
    assert client.get("/api/scans").status_code == 401


def test_password_change_signs_everyone_out(client, monkeypatch):
    login(client)
    monkeypatch.setenv("AUTH_PASSWORD_HASH", auth.hash_password("a brand new password", iterations=1000))
    assert client.get("/api/scans").status_code == 401


def test_tampered_cookie_is_rejected(client):
    login(client)
    value = client.cookies[auth.SESSION_COOKIE]
    client.cookies.clear()
    client.cookies.set(auth.SESSION_COOKIE, value[:-4] + ("AAAA" if not value.endswith("AAAA") else "BBBB"))
    assert client.get("/api/scans").status_code == 401


# ---------------------------------------------------------------- brute force
def test_lockout_after_repeated_failures(client):
    for _ in range(auth.LoginThrottle.FREE_ATTEMPTS):
        assert login(client, password="nope").status_code == 401
    r = login(client)                                           # correct, but locked out
    assert r.status_code == 429 and int(r.headers["retry-after"]) > 0
    assert "Too many failed attempts" in r.text
    assert client.get("/api/scans").status_code == 401


def test_success_resets_failures(client):
    for _ in range(auth.LoginThrottle.FREE_ATTEMPTS - 1):
        login(client, password="nope")
    assert login(client).status_code == 303
    client.post("/logout")
    for _ in range(auth.LoginThrottle.FREE_ATTEMPTS - 1):
        assert login(client, password="nope").status_code == 401


def test_throttle_backoff_grows_and_expires():
    t = auth.LoginThrottle()
    keys = ["ip:1.2.3.4"]
    for i in range(t.FREE_ATTEMPTS):
        t.fail(keys, now=1000 + i)
    assert t.retry_after(keys, now=1005) == t.BASE_LOCK - 1
    t.fail(keys, now=1005)
    assert t.retry_after(keys, now=1005) == t.BASE_LOCK * 2
    assert t.retry_after(keys, now=1005 + t.BASE_LOCK * 2) == 0
    assert t.retry_after(keys, now=1000 + t.WINDOW + 10) == 0   # old failures forgotten
    assert t.retry_after(["ip:other"], now=1005) == 0


# ---------------------------------------------------------------- config & passwords
def test_hash_roundtrip_and_malformed():
    h = auth.hash_password("s3cret-pass", iterations=1000)
    assert h.startswith("pbkdf2_sha256:1000:") and "$" not in h
    assert auth.check_password_hash("s3cret-pass", h)
    assert not auth.check_password_hash("s3cret-Pass", h)
    assert not auth.check_password_hash("x", "garbage")
    assert not auth.check_password_hash("x", "bcrypt:1:2:3")


def test_plain_password_fallback(client, monkeypatch):
    monkeypatch.setenv("AUTH_PASSWORD_HASH", "")
    monkeypatch.setenv("AUTH_PASSWORD", "local-dev-pass")
    assert login(client, password=TEST_PASSWORD).status_code == 401
    assert login(client, password="local-dev-pass").status_code == 303


def test_unconfigured_auth_fails_closed(client, monkeypatch):
    monkeypatch.setenv("AUTH_USERNAME", "")
    assert login(client, username="", password=TEST_PASSWORD).status_code == 401
    monkeypatch.setenv("AUTH_USERNAME", TEST_USER)
    monkeypatch.setenv("AUTH_PASSWORD_HASH", "")
    monkeypatch.setenv("AUTH_PASSWORD", "")
    assert login(client, password="").status_code == 401


def test_production_settings(monkeypatch):
    monkeypatch.setenv("ENV", "production")
    kw = auth.session_middleware_kwargs()
    assert kw["https_only"] is True and kw["same_site"] == "lax" and kw["max_age"] == 7 * 86400
    assert auth.docs_kwargs() == {"docs_url": None, "redoc_url": None, "openapi_url": None}
    monkeypatch.delenv("ENV")                                   # unset counts as production
    assert auth.session_middleware_kwargs()["https_only"] is True and auth.docs_kwargs()
    monkeypatch.setenv("ENV", "dev")
    assert auth.session_middleware_kwargs()["https_only"] is False and auth.docs_kwargs() == {}


def test_missing_secret_gets_random_key(monkeypatch):
    monkeypatch.setenv("SESSION_SECRET_KEY", "")
    a, b = auth.session_secret(), auth.session_secret()
    assert len(a) >= 48 and a != b
