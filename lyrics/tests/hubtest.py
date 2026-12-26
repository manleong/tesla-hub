"""Shared helpers for the device / sign-in tests: the app module, a fake Tesla (single-use refresh
tokens, per-account cars), and the full QR -> phone -> Tesla -> car steps. No network."""
import base64
import importlib.util
import json
import os
import secrets
import tempfile
import time
import urllib.error
import urllib.parse
from pathlib import Path
from unittest import mock

os.environ["DISABLE_MXM_WARMUP"] = "1"
os.environ.setdefault("LYRICS_LOGIN", "off")      # the PIN gate has its own test (run_login_gate_test.py)

APP_PATH = Path(__file__).resolve().parents[1] / "app.py"
spec = importlib.util.spec_from_file_location("tesla_hub_lyrics_app_devices", APP_PATH)
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)

DATA_DIR = tempfile.mkdtemp()


def reset():
    """A fresh server: empty store, counters, limits and pending sign-ins."""
    app.HUB_FILE = os.path.join(DATA_DIR, "hub.json")
    app.ALLOWED_VINS_FILE = os.path.join(DATA_DIR, "config", "allowed-cars.txt")      # absent unless a test writes it
    if os.path.exists(app.ALLOWED_VINS_FILE):
        os.remove(app.ALLOWED_VINS_FILE)
    app._allow.update(sig=None, vins=None, failed=0.0)
    if os.path.exists(app.HUB_FILE):
        os.remove(app.HUB_FILE)
    app._hub = None
    for d in (app._rt, app._acct_try, app._rates, app._links, app._dev_link, app._logins):
        d.clear()
    app._state_cache.clear()
    app._cars_cache.clear()


def restart():
    """A server restart: memory is lost, the store file stays."""
    app._hub = None
    for d in (app._rt, app._acct_try, app._rates, app._links, app._dev_link, app._logins):
        d.clear()
    app._state_cache.clear()
    app._cars_cache.clear()


class Client:
    """A browser: its own cookie jar and its own client address."""

    def __init__(self, addr="10.0.0.1"):
        self.c = app.app.test_client()
        self.env = {"REMOTE_ADDR": addr}

    def get(self, *a, **k):
        return self.c.get(*a, environ_base=self.env, **k)

    def post(self, *a, **k):
        return self.c.post(*a, environ_base=self.env, **k)

    def cookie(self):
        c = self.c.get_cookie(app.DEVICE_COOKIE)
        return c.value if c else None


_n = [0]


def device(addr=None):
    """A browser that has loaded the page once, so it holds a device cookie."""
    _n[0] += 1
    c = Client(addr or "10.1.%d.%d" % divmod(_n[0], 250))
    r = c.get("/")
    assert r.status_code == 200 and c.cookie(), r.status_code
    return c


def jwt(sub, ttl=8 * 3600):
    part = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")
    return part({"alg": "none"}) + "." + part({"sub": sub, "exp": int(time.time()) + ttl, "jti": secrets.token_hex(6)}) + ".signaturepartsignature"


class FakeTesla:
    """accounts: sub -> cars [(vin, name)]. Refresh tokens are single use, like Tesla's."""

    def __init__(self, ttl=8 * 3600):
        self.ttl = ttl
        self.accounts = {}
        self.codes = {}
        self.access = {}          # access token -> sub
        self.refresh = {}         # current refresh token -> sub
        self.refreshes = 0
        self.vehicle_reads = []   # (sub, vin)
        self.list_reads = 0

    def add(self, sub, cars):
        self.accounts[sub] = cars
        return self

    def code_for(self, sub):
        code = "code" + secrets.token_hex(12)
        self.codes[code] = sub
        return code

    def _mint(self, sub):
        for t in [t for t, s in self.refresh.items() if s == sub]:
            del self.refresh[t]               # a new pair kills the account's older refresh token
        access, refresh = jwt(sub, self.ttl), "NA_" + secrets.token_hex(24)
        self.access[access], self.refresh[refresh] = sub, sub
        return {"access_token": access, "refresh_token": refresh, "expires_in": self.ttl}

    def http(self, url, data=None, headers=None, timeout=15):
        err = lambda code: urllib.error.HTTPError(url, code, "x", {}, None)
        if url in (app.TESLA_TOKEN_URL, app.FLEET_TOKEN_URL):
            form = dict(urllib.parse.parse_qsl(data.decode()))
            if form["grant_type"] == "authorization_code":
                sub = self.codes.pop(form["code"], None)
                if sub is None:
                    raise err(400)
                return 200, json.dumps(self._mint(sub))
            sub = self.refresh.get(form["refresh_token"])
            if sub is None:
                raise err(401)                 # used before, or never issued
            self.refreshes += 1
            return 200, json.dumps(self._mint(sub))
        sub = self.access.get((headers or {}).get("Authorization", "")[7:])
        if sub is None:
            raise err(401)
        path = urllib.parse.urlsplit(url).path
        if path == "/api/1/vehicles":
            self.list_reads += 1
            return 200, json.dumps({"response": [{"vin": v, "display_name": n} for v, n in self.accounts[sub]]})
        vin = path.split("/")[4]
        if vin not in [v for v, _ in self.accounts[sub]]:
            raise err(403)
        self.vehicle_reads.append((sub, vin))
        return 200, json.dumps({"response": {"vehicle_state": {"media_info": {
            "now_playing_title": "Song " + vin[-4:], "media_playback_status": "Playing",
            "now_playing_elapsed": 1000, "now_playing_duration": 180000}}}})


def vin(n):
    return "5YJ3E1EA7KF%06d" % n


def sign_in(screen, phone, fake, sub, pick=0):
    """The whole flow: screen shows its QR + code, phone types the code, signs in on Tesla, picks a car."""
    s = screen.post("/api/link/start", json={}).get_json()
    assert s["ok"], s
    c = phone.post("/api/phone/confirm", json={"lid": s["lid"], "code": s["code"]}).get_json()
    assert c["ok"], c
    sid = c["sid"]
    url = "tesla://auth/callback?code=%s&state=%s" % (fake.code_for(sub), sid)
    r = phone.post("/api/phone/finish", json={"sid": sid, "url": url})
    assert r.status_code == 200, r.get_data(as_text=True)
    cars = phone.post("/api/phone/cars", json={"sid": sid}).get_json()
    assert cars["ok"], cars
    if cars["chosen"] is None:
        picked = phone.post("/api/phone/car", json={"sid": sid, "id": cars["cars"][pick]["id"]}).get_json()
        assert picked["ok"], picked
    return sid


def patched(fake, **extra):
    """Context managers' worth of patches: the fake Tesla, plus any app settings."""
    stack = [mock.patch.object(app, "_http", side_effect=fake.http)]
    stack += [mock.patch.object(app, k, v) for k, v in extra.items()]
    return stack


class Env:
    def __init__(self, fake, **extra):
        self.stack = patched(fake, **extra)

    def __enter__(self):
        for m in self.stack:
            m.start()
        return self

    def __exit__(self, *a):
        for m in reversed(self.stack):
            m.stop()
