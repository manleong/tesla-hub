"""Login gate, QR pairing, per-address PIN lockout, no Tesla spend without a session, token-file
write check before a refresh. No network."""
import importlib.util
import json
import os
import tempfile
import time
from pathlib import Path
from unittest import mock

os.environ["DISABLE_MXM_WARMUP"] = "1"

APP_PATH = Path(__file__).resolve().parents[1] / "app.py"
spec = importlib.util.spec_from_file_location("tesla_hub_lyrics_app_auth", APP_PATH)
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)

PIN = "246810"
_dir = tempfile.mkdtemp()
app.SESSIONS_FILE = os.path.join(_dir, "sessions.json")
app.CALLS_FILE = os.path.join(_dir, "calls.json")
app.TOKEN_FILE = os.path.join(_dir, "token.json")
app.TOKEN_PAGE_PIN = PIN
app.LOGIN_REQUIRED = True


def _reset():
    app._sessions = None
    app._pairs.clear()
    app._pair_starts.clear()
    app._pin_fails.clear()
    app._month.update(key=None, used=0)
    app._calls["recent"].clear()
    app._state_cache.update(data=None, ts=0.0)
    if os.path.exists(app.SESSIONS_FILE):
        os.remove(app.SESSIONS_FILE)


class _Client:
    """A test client that connects from a chosen address."""

    def __init__(self, addr):
        self.c = app.app.test_client()
        self.env = {"REMOTE_ADDR": addr}

    def get(self, *a, **k):
        return self.c.get(*a, environ_base=self.env, **k)

    def post(self, *a, **k):
        return self.c.post(*a, environ_base=self.env, **k)

    def set_cookie(self, *a, **k):
        return self.c.set_cookie(*a, **k)

    def get_cookie(self, *a, **k):
        return self.c.get_cookie(*a, **k)


def _client(addr="10.0.0.1"):
    return _Client(addr)


def test_no_session_no_access_and_no_tesla_calls():
    _reset()
    c = _client()
    with mock.patch.object(app, "_http") as http, mock.patch.object(app, "get_access", return_value="tok"):
        for path in ("/api/state", "/api/lyrics?title=a&artist=b", "/api/settings", "/api/usage",
                     "/api/candidates?title=a&artist=b", "/index.html"[:0] or "/api/report"):
            r = c.get(path)
            assert r.status_code == 401 and r.get_json()["error"] == "login_required", path
        for path in ("/api/translate", "/api/report", "/api/settings"):
            assert c.post(path, json={}).status_code == 401, path
        assert http.call_count == 0 and app._call_stats()["month"] == 0       # B2: nothing was spent
    page = c.get("/")
    assert page.status_code == 200 and b"api/auth/pair/start" in page.data     # the login page, not the lyrics page
    assert b"api/state" not in page.data
    assert c.get("/healthz").status_code == 200
    status = c.get("/api/token/status").get_json()
    assert status == {"ok": True, "enabled": True, "authed": False}              # a stranger learns nothing else


def test_car_pairs_by_qr_and_keeps_a_long_lived_cookie():
    _reset()
    car, phone = _client("10.0.0.2"), _client("10.0.0.3")
    s = car.post("/api/auth/pair/start", json={}).get_json()
    assert s["ok"] and len(s["pid"]) >= 6
    assert car.get("/api/token/qr.svg?u=http://localhost/token%3Fpair%3D" + s["pid"]).status_code == 200
    waiting = car.post("/api/auth/pair/poll", json={"pid": s["pid"], "poll": s["poll"]}).get_json()
    assert waiting == {"ok": True, "approved": False}
    # someone who only knows the code (it is shown on screen and in the QR) cannot take the session
    assert phone.post("/api/auth/pair/poll", json={"pid": s["pid"], "poll": "guess"}).status_code == 403
    assert phone.post("/api/auth/pair/approve", json={"pid": s["pid"], "pin": "000000"}).status_code == 403
    ok = phone.post("/api/auth/pair/approve", json={"pid": s["pid"], "pin": PIN})
    assert ok.status_code == 200 and app.SESSION_COOKIE in ok.headers.get("Set-Cookie", "")   # the phone is signed in too
    done = car.post("/api/auth/pair/poll", json={"pid": s["pid"], "poll": s["poll"]})
    assert done.get_json() == {"ok": True, "approved": True}
    cookie = done.headers["Set-Cookie"]
    assert "HttpOnly" in cookie and "SameSite=Lax" in cookie and "Max-Age=%d" % (app.SESSION_DAYS * 86400) in cookie
    assert car.post("/api/auth/pair/poll", json={"pid": s["pid"], "poll": s["poll"]}).status_code == 403   # one use
    # the car's cookie opens the page and the API
    assert b"api/state" in car.get("/").data
    assert car.get("/api/usage").status_code == 200
    # the cookie survives a restart (sessions are on disk, stored hashed)
    assert app.SESSION_COOKIE not in open(app.SESSIONS_FILE).read()
    app._sessions = None
    assert car.get("/api/usage").status_code == 200
    # and expires
    app._sessions = None
    data = json.load(open(app.SESSIONS_FILE))
    for v in data.values():
        v["created"] -= app.SESSION_DAYS * 86400 + 5
    json.dump(data, open(app.SESSIONS_FILE, "w"))
    assert car.get("/api/usage").status_code == 401


def test_https_proxy_sets_secure_cookie():
    _reset()
    c = _client()
    with mock.patch.object(app, "TRUST_PROXY", True):
        r = c.post("/api/auth/login", json={"pin": PIN}, headers={"X-Forwarded-Proto": "https"})
    assert r.status_code == 200 and "Secure" in r.headers["Set-Cookie"]


def test_a_stranger_cannot_lock_the_owner_out():
    _reset()
    stranger, owner = _client("203.0.113.9"), _client("198.51.100.7")
    for _ in range(app.PIN_FAIL_LIMIT):
        stranger.post("/api/auth/login", json={"pin": "nope"})
    assert stranger.post("/api/auth/login", json={"pin": PIN}).status_code == 429       # the stranger is locked
    assert owner.post("/api/auth/login", json={"pin": PIN}).status_code == 200          # the owner is not
    # a signed-in phone does not need the PIN at all, even from a locked address
    stranger_with_cookie = _client("203.0.113.9")
    stranger_with_cookie.set_cookie(app.SESSION_COOKIE, owner.get_cookie(app.SESSION_COOKIE).value)
    assert stranger_with_cookie.post("/api/auth/pair/approve", json={"pid": "x"}).status_code == 403   # past the PIN gate: unknown code
    # behind a proxy the address is the one the proxy added, not what the client claims
    _reset()
    with mock.patch.object(app, "TRUST_PROXY", True):
        for i in range(app.PIN_FAIL_LIMIT):
            _client("127.0.0.1").post("/api/auth/login", json={"pin": "nope"},
                                      headers={"X-Forwarded-For": "1.1.1.%d, 203.0.113.9" % i})
        assert _client("127.0.0.1").post("/api/auth/login", json={"pin": PIN},
                                         headers={"X-Forwarded-For": "198.51.100.7"}).status_code == 200


def test_pairing_start_is_limited_and_needs_the_pin_set():
    _reset()
    c = _client("10.9.9.9")
    for _ in range(app.PAIR_STARTS_PER_HOUR):
        assert c.post("/api/auth/pair/start", json={}).status_code == 200
    assert c.post("/api/auth/pair/start", json={}).status_code == 429
    assert len(app._pairs) <= app.PAIR_MAX_PENDING
    with mock.patch.object(app, "TOKEN_PAGE_PIN", ""):
        assert _client("10.8.8.8").post("/api/auth/pair/start", json={}).status_code == 404


def test_refresh_is_skipped_when_the_token_file_cannot_be_written():
    _reset()
    access = "a" * 40
    refresh = "NA_" + "r" * 40
    tok = os.path.join(_dir, "ro", "t.json")
    os.makedirs(os.path.dirname(tok), exist_ok=True)
    json.dump({"access": "", "refresh": refresh}, open(tok, "w"))
    with mock.patch.object(app, "TOKEN_FILE", tok), mock.patch.object(app, "ENV_ACCESS_TOKEN", ""), \
         mock.patch.object(app, "ENV_REFRESH_TOKEN", ""), mock.patch.object(app, "_http") as http, \
         mock.patch.object(app, "_token_store_writable", return_value=False):
        app._refresh_state["last_try"] = 0.0
        try:
            app.get_access()
            raise AssertionError("expected a failure")
        except RuntimeError as e:
            assert str(e) == "token_store_unwritable"
        assert http.call_count == 0                       # Tesla was never asked, so no refresh token was spent
        r = _signed_in().get("/api/state")
        assert r.status_code == 503 and r.get_json()["error"] == "token_store_unwritable"
    # when the file refuses the new pair after Tesla answered, the pair is kept in memory
    app._unsaved.clear()
    with mock.patch.object(app, "TOKEN_FILE", tok), mock.patch.object(app, "_token_store_writable", return_value=True), \
         mock.patch.object(app, "_save_tokens", side_effect=OSError("disk full")), \
         mock.patch.object(app, "_http", return_value=(200, json.dumps({"access_token": access, "refresh_token": "NA_" + "n" * 40}))):
        app._refresh_state["last_try"] = 0.0
        assert app._refresh_access(refresh) == access
        assert app._load_tokens()["refresh"] == "NA_" + "n" * 40
    app._unsaved.clear()
    assert app._token_store_writable() is True


def _signed_in():
    c = _client("10.0.0.50")
    assert c.post("/api/auth/login", json={"pin": PIN}).status_code == 200
    return c


def test_login_can_be_switched_off_for_a_proxy_that_does_it():
    _reset()
    with mock.patch.object(app, "LOGIN_REQUIRED", False):
        assert _client().get("/api/usage").status_code == 200
        assert b"api/state" in _client().get("/").data


if __name__ == "__main__":
    test_no_session_no_access_and_no_tesla_calls()
    test_car_pairs_by_qr_and_keeps_a_long_lived_cookie()
    test_https_proxy_sets_secure_cookie()
    test_a_stranger_cannot_lock_the_owner_out()
    test_pairing_start_is_limited_and_needs_the_pin_set()
    test_refresh_is_skipped_when_the_token_file_cannot_be_written()
    test_login_can_be_switched_off_for_a_proxy_that_does_it()
    print("auth tests passed")
