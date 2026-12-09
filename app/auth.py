"""Login for the dashboard: signed-cookie sessions, a /login page and an auth gate.

Everything requires a login except /login, /logout, /health and /reports/... (the client
reports, which are shared by link). Unauthenticated API calls get 401; browser page
requests are redirected to /login?next=<path>.

Environment:
  AUTH_USERNAME        the one dashboard user
  AUTH_PASSWORD_HASH   pbkdf2_sha256:<iterations>:<salt>:<hash>, made by `python -m app.auth`
  AUTH_PASSWORD        plain-text fallback for local dev (ignored when the hash is set)
  SESSION_SECRET_KEY   signs the session cookie (`python -c "import secrets; print(secrets.token_urlsafe(48))"`)
  API_ACCESS_KEY       optional: scripts may send it as X-API-Key instead of logging in
  ENV                  "dev" for local runs (cookie without Secure, /docs enabled). Anything
                       else, including unset, is production.

Credentials are read on every login, so changing them needs no code change; changing the
password (or username) also signs out every existing session.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import os
import secrets
import time
from collections import OrderedDict
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from urllib.parse import parse_qs, quote, urlsplit

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.middleware.sessions import SessionMiddleware

log = logging.getLogger("auth")

SESSION_MAX_AGE = 7 * 24 * 3600          # seconds; also enforced server-side from login_at
SESSION_COOKIE = "lgt_session"
PUBLIC_PATHS = {"/login", "/logout", "/health"}
PUBLIC_PREFIXES = ("/reports/",)
HASH_SCHEME = "pbkdf2_sha256"
HASH_ITERATIONS = 600_000
LOGIN_PAGE = Path(__file__).resolve().parent.parent / "static" / "login.html"
MAX_FORM_BYTES = 8 * 1024


# ------------------------------------------------------------------ config
def is_dev() -> bool:
    return os.getenv("ENV", "").strip().lower() in ("dev", "development", "local")


def _username() -> str:
    return os.getenv("AUTH_USERNAME", "").strip()


def _password_hash() -> str:
    return os.getenv("AUTH_PASSWORD_HASH", "").strip()


def _password_plain() -> str:
    return os.getenv("AUTH_PASSWORD", "")


def _api_key() -> str:
    return os.getenv("API_ACCESS_KEY", "").strip()


def session_secret() -> str:
    key = os.getenv("SESSION_SECRET_KEY", "").strip()
    if key:
        if len(key) < 32:
            log.warning("SESSION_SECRET_KEY is shorter than 32 characters; use a longer random value")
        return key
    # Still unguessable, but sessions end whenever the process restarts.
    log.warning("SESSION_SECRET_KEY is not set: using a random key, so every restart signs users out")
    return secrets.token_urlsafe(48)


def session_middleware_kwargs() -> Dict:
    return {"secret_key": session_secret(), "session_cookie": SESSION_COOKIE,
            "max_age": SESSION_MAX_AGE, "same_site": "lax", "https_only": not is_dev()}


def docs_kwargs() -> Dict:
    """FastAPI() arguments: interactive docs and the OpenAPI schema only in dev."""
    if is_dev():
        return {}
    return {"docs_url": None, "redoc_url": None, "openapi_url": None}


# ------------------------------------------------------------------ passwords
def _b64e(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _b64d(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def hash_password(password: str, iterations: int = HASH_ITERATIONS) -> str:
    """pbkdf2_sha256:<iterations>:<salt>:<hash>. Uses ':' and base64url (no '$'), so the
    value survives .env files and docker compose interpolation unquoted."""
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    return f"{HASH_SCHEME}:{iterations}:{_b64e(salt)}:{_b64e(dk)}"


def check_password_hash(password: str, encoded: str) -> bool:
    try:
        scheme, iters, salt, expected = encoded.split(":")
        if scheme != HASH_SCHEME:
            raise ValueError(scheme)
        dk = hashlib.pbkdf2_hmac("sha256", password.encode(), _b64d(salt), int(iters))
        return hmac.compare_digest(dk, _b64d(expected))
    except (ValueError, TypeError):
        log.error("AUTH_PASSWORD_HASH is malformed; expected %s:<iterations>:<salt>:<hash>", HASH_SCHEME)
        return False


def _digest_eq(a: str, b: str) -> bool:
    """Constant-time equality that doesn't leak the length either."""
    return hmac.compare_digest(hashlib.sha256(a.encode()).digest(), hashlib.sha256(b.encode()).digest())


def auth_configured() -> bool:
    return bool(_username() and (_password_hash() or _password_plain()))


def verify_credentials(username: str, password: str) -> bool:
    if not auth_configured():
        log.warning("login attempted but AUTH_USERNAME / AUTH_PASSWORD_HASH are not set")
        return False
    user_ok = _digest_eq(username, _username())
    stored = _password_hash()
    pw_ok = check_password_hash(password, stored) if stored else _digest_eq(password, _password_plain())
    return user_ok and pw_ok   # both always evaluated: same timing for a wrong user or password


def _credential_fingerprint() -> str:
    """Changes when the username or password changes, which invalidates old sessions."""
    material = f"{_username()}\0{_password_hash() or _password_plain()}"
    return hashlib.sha256(material.encode()).hexdigest()[:16]


# ------------------------------------------------------------------ brute force
class LoginThrottle:
    """Per-IP and per-username failure counter with exponential lockout.

    FREE_ATTEMPTS failures inside WINDOW are allowed; each further failure locks the key
    for BASE_LOCK * 2^(n - FREE_ATTEMPTS) seconds, capped at MAX_LOCK. Kept in memory
    (single uvicorn process), bounded to MAX_KEYS entries.
    """
    FREE_ATTEMPTS = 5
    WINDOW = 15 * 60
    BASE_LOCK = 30
    MAX_LOCK = 15 * 60
    MAX_KEYS = 10_000

    def __init__(self) -> None:
        self._fails: "OrderedDict[str, List[float]]" = OrderedDict()

    def _recent(self, key: str, now: float) -> List[float]:
        fails = [t for t in self._fails.get(key, []) if now - t < self.WINDOW]
        if fails:
            self._fails[key] = fails
        else:
            self._fails.pop(key, None)
        return fails

    def retry_after(self, keys: List[str], now: Optional[float] = None) -> int:
        """Seconds until these keys may try again (0 = allowed now)."""
        now = time.time() if now is None else now
        wait = 0.0
        for key in keys:
            fails = self._recent(key, now)
            extra = len(fails) - self.FREE_ATTEMPTS
            if extra >= 0:
                lock = min(self.BASE_LOCK * 2 ** extra, self.MAX_LOCK)
                wait = max(wait, fails[-1] + lock - now)
        return int(wait + 0.999) if wait > 0 else 0

    def fail(self, keys: List[str], now: Optional[float] = None) -> None:
        now = time.time() if now is None else now
        for key in keys:
            self._fails.setdefault(key, []).append(now)
            self._fails.move_to_end(key)
        while len(self._fails) > self.MAX_KEYS:
            self._fails.popitem(last=False)

    def reset(self, keys: List[str]) -> None:
        for key in keys:
            self._fails.pop(key, None)


throttle = LoginThrottle()


def _throttle_keys(request: Request, username: str) -> List[str]:
    ip = request.client.host if request.client else "unknown"
    return [f"ip:{ip}", f"user:{username.strip().lower()}"]


# ------------------------------------------------------------------ sessions
def is_authenticated(request: Request) -> bool:
    key = _api_key()
    sent = request.headers.get("x-api-key", "")
    if key and sent and secrets.compare_digest(sent.encode(), key.encode()):
        return True
    session = request.scope.get("session") or {}
    user = session.get("user")
    if not user or not auth_configured():
        return False
    try:
        login_at = float(session.get("login_at", 0))
    except (TypeError, ValueError):
        return False
    return (_digest_eq(user, _username())
            and session.get("cred") == _credential_fingerprint()
            and 0 <= time.time() - login_at < SESSION_MAX_AGE)


def safe_next(target: Optional[str]) -> str:
    """Only same-site relative paths; anything else (absolute URLs, //host, /\\host) -> '/'."""
    if not target or not target.startswith("/") or target.startswith("//") or "\\" in target:
        return "/"
    if any(ord(c) < 32 or ord(c) == 127 for c in target):
        return "/"
    parts = urlsplit(target)
    if parts.scheme or parts.netloc:
        return "/"
    if parts.path in ("/login", "/logout"):
        return "/"
    return target


def is_public_path(path: str) -> bool:
    return path in PUBLIC_PATHS or path.startswith(PUBLIC_PREFIXES)


def wants_json(request: Request) -> bool:
    return (request.url.path.startswith("/api")
            or "application/json" in request.headers.get("accept", "").lower()
            or bool(request.headers.get("x-requested-with")))


async def auth_gate(request: Request, call_next):
    if is_public_path(request.url.path) or is_authenticated(request):
        return await call_next(request)
    if wants_json(request):
        return JSONResponse({"detail": "Not authenticated"}, status_code=401)
    target = request.url.path + (f"?{request.url.query}" if request.url.query else "")
    return RedirectResponse(f"/login?next={quote(target, safe='')}", status_code=302)


def install(app: FastAPI) -> None:
    """Add the auth gate, the session middleware and the /login + /logout routes.

    The session middleware is added last so it wraps the gate (outermost runs first).
    """
    app.middleware("http")(auth_gate)
    app.add_middleware(SessionMiddleware, **session_middleware_kwargs())
    app.include_router(router)
    if not auth_configured():
        log.warning("AUTH_USERNAME and AUTH_PASSWORD_HASH are not set: nobody can sign in")
    elif not _password_hash() and not is_dev():
        log.warning("using plain AUTH_PASSWORD outside dev; set AUTH_PASSWORD_HASH instead")


# ------------------------------------------------------------------ routes
router = APIRouter()


def _esc(s: str) -> str:
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;").replace("'", "&#x27;"))


def render_login(next_url: str = "/", error: str = "", username: str = "", status: int = 200,
                 headers: Optional[Dict[str, str]] = None) -> HTMLResponse:
    page = LOGIN_PAGE.read_text(encoding="utf-8")
    err = f'<div class="error" role="alert">{_esc(error)}</div>' if error else ""
    page = (page.replace("{{error}}", err).replace("{{next}}", _esc(next_url))
            .replace("{{username}}", _esc(username)))
    h = {"Cache-Control": "no-store", "X-Frame-Options": "DENY",
         "Referrer-Policy": "same-origin", **(headers or {})}
    return HTMLResponse(page, status_code=status, headers=h)


async def _read_form(request: Request) -> Tuple[Dict[str, str], bool]:
    """Parse an urlencoded body without python-multipart. Returns (fields, too_large)."""
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_FORM_BYTES:
            return {}, True
    fields = parse_qs(body.decode("utf-8", "replace"), keep_blank_values=True)
    return {k: v[0] for k, v in fields.items()}, False


@router.get("/login", include_in_schema=False)
def login_page(request: Request, next: str = "/"):   # noqa: A002 - query param name
    nxt = safe_next(next)
    if is_authenticated(request):
        return RedirectResponse(nxt, status_code=302)
    return render_login(nxt)


@router.post("/login", include_in_schema=False)
async def login_submit(request: Request):
    form, too_large = await _read_form(request)
    if too_large:
        return render_login(error="Request too large.", status=413)
    username = form.get("username", "")[:200]
    password = form.get("password", "")[:1000]
    nxt = safe_next(form.get("next") or request.query_params.get("next"))
    keys = _throttle_keys(request, username)

    wait = throttle.retry_after(keys)
    if wait:
        mins = max(1, (wait + 59) // 60)
        return render_login(nxt, f"Too many failed attempts. Try again in {mins} minute"
                                 f"{'s' if mins > 1 else ''}.", username, status=429,
                            headers={"Retry-After": str(wait)})

    if not verify_credentials(username, password):
        throttle.fail(keys)
        ip = request.client.host if request.client else "?"
        log.warning("failed login for %r from %s", username, ip)
        return render_login(nxt, "Incorrect username or password.", username, status=401)

    throttle.reset(keys)
    request.session.clear()
    request.session.update({"user": _username(), "login_at": int(time.time()),
                            "cred": _credential_fingerprint()})
    log.info("login: %s", _username())
    return RedirectResponse(nxt, status_code=303)


@router.post("/logout", include_in_schema=False)
@router.get("/logout", include_in_schema=False)
def logout(request: Request) -> Response:
    request.session.clear()
    return RedirectResponse("/login", status_code=303)


# ------------------------------------------------------------------ CLI
if __name__ == "__main__":   # python -m app.auth  -> prints an AUTH_PASSWORD_HASH value
    import getpass
    import sys

    pw = sys.stdin.readline().rstrip("\n") if not sys.stdin.isatty() else getpass.getpass("Password: ")
    if sys.stdin.isatty() and getpass.getpass("Repeat: ") != pw:
        sys.exit("passwords do not match")
    if len(pw) < 10:
        sys.exit("use at least 10 characters")
    print(f"AUTH_PASSWORD_HASH={hash_password(pw)}")
