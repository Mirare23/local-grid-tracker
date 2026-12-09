"""Test-wide auth settings.

Set here, before any test imports app.main, so the developer's .env (loaded by app.main
with python-dotenv, which never overrides variables already set) can't change them.
"""
import os

import pytest

TEST_USER = "tester"
TEST_PASSWORD = "correct horse battery staple"
TEST_API_KEY = "test-api-key-0123456789abcdef"

os.environ["ENV"] = "dev"                       # TestClient talks plain http://testserver
os.environ["AUTH_USERNAME"] = TEST_USER
os.environ["AUTH_PASSWORD"] = ""
os.environ["SESSION_SECRET_KEY"] = "test-session-secret-" + "x" * 32
os.environ["API_ACCESS_KEY"] = TEST_API_KEY

from app import auth  # noqa: E402

# Few iterations: the format carries its own count, and tests log in many times.
os.environ["AUTH_PASSWORD_HASH"] = auth.hash_password(TEST_PASSWORD, iterations=1000)


@pytest.fixture(autouse=True)
def _fresh_login_throttle():
    auth.throttle.reset(list(auth.throttle._fails))
    yield


@pytest.fixture
def api_headers():
    """Headers that pass the auth gate for API calls in tests that aren't about auth."""
    return {"X-API-Key": TEST_API_KEY}
