""""Sign in with Tesla" (Fleet API, OAuth code + PKCE) and the Fleet spend guard, against a fake Tesla
OAuth server: callback on the app root (the registered redirect URI https://car.example.com/lyrics/),
wrong state, replay, wrong code, cancel, missing env, cross-host sign-in from a car.example.net car screen,
cookie-less phone behind the PIN gate,
monthly cap with warn / stop / restart / new month, pasted tokens unaffected. No network."""
import base64
import hashlib
import json
import os
import sys
import tempfile
import time
import urllib.error
import urllib.parse as up
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))
from hubtest import app, reset, restart, Client, FakeTesla, vin  # noqa: E402

PIN = "246810"
app.SESSIONS_FILE = os.path.join(tempfile.mkdtemp(), "sessions.json")
app.LOGIN_REQUIRED = True
app.TOKEN_PAGE_PIN = PIN
HOST = "car.example.com"
REDIRECT = "https://car.example.com/lyrics/"
OTHER = "car.example.net"      # the everyday car address: not registered with Tesla
SECRET = "test-secret-not-real"
FLEET = dict(TESLA_CLIENT_ID="00000000-0000-4000-8000-000000000001", TESLA_CLIENT_SECRET=SECRET,
             TESLA_REDIRECT_URI=REDIRECT)


class FakeFleet(FakeTesla):
    """FakeTesla plus Fleet OAuth rules: an authorization code is bound to the PKCE challenge, client id and
    redirect URI it was issued for; the exchange needs the secret, the verifier and audience = Fleet host."""

    def __init__(self):
        super().__init__()
        self.grants = {}          # code -> (sub, challenge, redirect)
        self.hosts = []           # API hosts called
        self.token_calls = []     # token-endpoint forms

    def authorize(self, url, sub):
        q = dict(up.parse_qsl(up.urlsplit(url).query))
        assert q["response_type"] == "code" and q["client_id"] == FLEET["TESLA_CLIENT_ID"]
        assert q["code_challenge_method"] == "S256" and "offline_access" in q["scope"]
        code = super().code_for(sub)
        self.grants[code] = (sub, q["code_challenge"], q["redirect_uri"])
        return code, q["state"]

    def http(self, url, data=None, headers=None, timeout=15):
        if url == app.FLEET_TOKEN_URL:
            form = dict(up.parse_qsl(data.decode()))
            self.token_calls.append(form)
            if form["grant_type"] == "authorization_code":
                g = self.grants.pop(form["code"], None)
                chal = base64.urlsafe_b64encode(hashlib.sha256(form.get("code_verifier", "").encode()).digest()).decode().rstrip("=")
                if (g is None or form.get("client_secret") != SECRET or chal != g[1] or form["redirect_uri"] != g[2]
                        or form.get("audience") != app.FLEET_API_HOST or form["client_id"] != FLEET["TESLA_CLIENT_ID"]):
                    self.codes.pop(form["code"], None)
                    raise urllib.error.HTTPError(url, 400, "x", {}, None)
        elif url != app.TESLA_TOKEN_URL:
            self.hosts.append(up.urlsplit(url).netloc)
        return super().http(url, data, headers, timeout)


def fresh():
    reset()
    app._logged_in = None
    app._pairs.clear()
    if os.path.exists(app.SESSIONS_FILE):
        os.remove(app.SESSIONS_FILE)


_n = [0]


class HostClient(Client):
    """A browser on one public host (the Host header decides which redirect URI applies)."""

    def __init__(self, addr, host=HOST):
        super().__init__(addr)
        self.base, self.host = "https://" + host, host

    def cookie(self, name=None):
        c = self.c.get_cookie(name or app.DEVICE_COOKIE, domain=self.host)
        return c.value if c else None

    def get(self, *a, **k):
        return super().get(*a, base_url=self.base, **k)

    def post(self, *a, **k):
        return super().post(*a, base_url=self.base, **k)


def browser(host=HOST):
    _n[0] += 1
    return HostClient("10.7.%d.%d" % divmod(_n[0], 250), host)


def car_at_step2(host=HOST):
    """A car screen that passed step 1 (PIN) and shows its step-2 link."""
    car = browser(host)
    assert car.post("/api/auth/login", json={"pin": PIN}).status_code == 200
    assert car.get("/").status_code == 200
    s = car.post("/api/link/start", json={}).get_json()
    assert s["ok"], s
    return car, s


def phone_confirm(link, host=HOST):
    """A phone with NO cookie (second scan in another browser): link page, code, confirm."""
    ph = browser(host)
    page = ph.get("/phone?c=" + link["lid"]).get_data(as_text=True)
    assert "const FLEET=true;" in page, "Sign in with Tesla shown on the registered host"
    c = ph.post("/api/phone/confirm", json={"lid": link["lid"], "code": link["code"]}).get_json()
    assert c["ok"] and c["mode"] == "redirect", c
    return ph, c


class Patched:
    def __init__(self, fake, **extra):
        self.ps = [mock.patch.object(app, "_http", side_effect=fake.http), mock.patch.multiple(app, **{**FLEET, **extra})]

    def __enter__(self):
        for p in self.ps:
            p.start()

    def __exit__(self, *a):
        for p in reversed(self.ps):
            p.stop()


def test_sign_in_with_tesla_from_a_cookieless_phone():
    fresh()
    fake = FakeFleet().add("alice", [(vin(1), "Model Y")])
    with Patched(fake):
        car, link = car_at_step2()
        ph, c = phone_confirm(link)
        q = dict(up.parse_qsl(up.urlsplit(c["url"]).query))
        assert c["url"].startswith("https://auth.tesla.com/oauth2/v3/authorize?")
        assert q["redirect_uri"] == REDIRECT and q["state"] == c["sid"] and SECRET not in c["url"]
        assert q["scope"] == "openid vehicle_device_data offline_access"
        code, state = fake.authorize(c["url"], "alice")
        # Tesla sends the phone back to the app root with code + state; handled before the PIN gate
        r = ph.get("/?code=%s&state=%s" % (code, state))
        assert r.status_code == 302 and r.headers["Location"].startswith("phone?back="), (r.status_code, r.headers)
        assert not ph.cookie(app.LOGIN_COOKIE) and not ph.cookie()
        form = fake.token_calls[-1]
        assert form["client_secret"] == SECRET and form["code_verifier"] and form["redirect_uri"] == REDIRECT
        back = r.headers["Location"]
        page = ph.get("/" + back).get_data(as_text=True)
        assert "api/phone/cars" in page and "api/auth/login" not in page          # the token/car page, not step 1
        assert "api/auth/login" in ph.get("/" + back).get_data(as_text=True)      # the ticket works once
        assert "api/auth/login" in ph.get("/phone?back=forged").get_data(as_text=True)
        assert ph.post("/api/phone/cars", json={"sid": c["sid"]}).get_json()["chosen"] == "Model Y"
        st = car.get("/api/state").get_json()
        assert st["title"] == "Song 0001" and st["calls"]["fleet"] is True
        assert fake.hosts and set(fake.hosts) == {"fleet-api.prd.na.vn.cloud.tesla.com"}
        acct = app._hub_state()["devices"][app._sha(car.cookie())]["acct"]
        assert app._hub_state()["accounts"][acct]["fleet"] is True
        assert SECRET not in open(app.HUB_FILE, encoding="utf-8").read()
        # replay of the same callback: refused, nothing exchanged again
        n = len(fake.token_calls)
        r = ph.get("/?code=%s&state=%s" % (code, state))
        assert r.status_code == 400 and len(fake.token_calls) == n


def test_wrong_state_wrong_code_cancel_and_replay():
    fresh()
    fake = FakeFleet().add("bob", [(vin(2), "Model 3")])
    with Patched(fake):
        car, link = car_at_step2()
        ph, c = phone_confirm(link)
        code, state = fake.authorize(c["url"], "bob")
        r = ph.get("/?code=%s&state=%s" % (code, "forged-state-123"))
        assert r.status_code == 400 and "expired" in r.get_data(as_text=True) and not fake.token_calls
        # a wrong code: Tesla refuses it, and the sign-in is used up (no second try with the right code)
        r = ph.get("/?code=%s&state=%s" % ("wrongcode0123456789", state))
        assert r.status_code == 400 and "declined" in r.get_data(as_text=True)
        r = ph.get("/?code=%s&state=%s" % (code, state))
        assert r.status_code == 400 and len([f for f in fake.token_calls if f["grant_type"] == "authorization_code"]) == 1
        assert car.get("/api/me").get_json()["signed_in"] is False
        # cancel on Tesla's page
        car2, link2 = car_at_step2()
        ph2, c2 = phone_confirm(link2)
        r = ph2.get("/?error=access_denied&state=" + c2["sid"])
        assert r.status_code == 400 and "cancelled" in r.get_data(as_text=True)
        # a PKCE verifier that does not match (code issued for another sign-in) is refused by Tesla
        car3, link3 = car_at_step2()
        ph3, c3 = phone_confirm(link3)
        car4, link4 = car_at_step2()
        ph4, c4 = phone_confirm(link4)
        other_code, _ = fake.authorize(c4["url"], "bob")
        assert ph3.get("/?code=%s&state=%s" % (other_code, c3["sid"])).status_code == 400


def test_missing_env_hides_the_button():
    fresh()
    fake = FakeFleet().add("carol", [(vin(3), "S")])
    with mock.patch.object(app, "_http", side_effect=fake.http):          # no secret, no redirect URI
        car, link = car_at_step2()
        ph = browser()
        assert "const FLEET=false;" in ph.get("/phone?c=" + link["lid"]).get_data(as_text=True)
        c = ph.post("/api/phone/confirm", json={"lid": link["lid"], "code": link["code"]}).get_json()
        assert c["mode"] == "paste" and "client_id=ownerapi" in c["url"]
        r = car.get("/?code=abcdefghijklmnop&state=" + c["sid"])          # not a callback: the normal page
        assert r.status_code == 200 and "api/state" in r.get_data(as_text=True)
        assert car.get("/api/usage").get_json()["fleet"] is None
    with mock.patch.multiple(app, TESLA_CLIENT_ID=FLEET["TESLA_CLIENT_ID"], TESLA_CLIENT_SECRET="",
                             TESLA_REDIRECT_URI=REDIRECT):                  # client id but no secret: off
        assert not app._fleet_login()
    # defaults: no Fleet domain and no redirect URI unless .env sets them (host names live only in .env)
    if not os.environ.get("TESLA_FLEET_DOMAIN") and not os.environ.get("TESLA_REDIRECT_URI"):
        assert app.TESLA_FLEET_DOMAIN == "" and app.TESLA_REDIRECT_URI == ""


def test_cross_host_sign_in_from_a_ddns_car_screen():
    """Car screen and phone on car.example.net (normal use). Tesla knows only the duckdns redirect URI:
    the callback lands on duckdns with no cookie, then the phone goes back to ddns with its one-time
    ticket (its sign-in id is in ddns sessionStorage), picks the car, and the ddns car screen is paired."""
    fresh()
    fake = FakeFleet().add("gina", [(vin(7), "Model Y")])
    with Patched(fake):
        car, link = car_at_step2(OTHER)
        page = browser(OTHER).get("/phone?c=" + link["lid"]).get_data(as_text=True)
        assert "const FLEET=true;" in page, "button shown on the ddns host too"
        ph, c = phone_confirm(link, OTHER)
        q = dict(up.parse_qsl(up.urlsplit(c["url"]).query))
        assert q["redirect_uri"] == REDIRECT and OTHER not in c["url"]
        code, state = fake.authorize(c["url"], "gina")
        # Tesla sends the phone's browser to the duckdns host: a fresh origin, no cookie there
        cb = browser(HOST)
        r = cb.get("/?code=%s&state=%s" % (code, state))
        loc = r.headers.get("Location", "")
        assert r.status_code == 302 and loc.startswith("https://%s/lyrics/phone?back=" % OTHER), (r.status_code, loc)
        assert not cb.cookie(app.LOGIN_COOKIE) and not cb.cookie()
        assert fake.token_calls[-1]["redirect_uri"] == REDIRECT
        back = up.urlsplit(loc)
        # the ticket works on the ddns host, once
        page = ph.get("/phone?" + back.query).get_data(as_text=True)
        assert "api/phone/cars" in page and "api/auth/login" not in page
        assert "api/auth/login" in ph.get("/phone?" + back.query).get_data(as_text=True)
        assert ph.post("/api/phone/cars", json={"sid": c["sid"]}).get_json()["chosen"] == "Model Y"
        st = car.get("/api/state").get_json()
        assert st["title"] == "Song 0007" and st["calls"]["fleet"] is True
        # replay on either host: refused, nothing exchanged again
        n = len(fake.token_calls)
        assert cb.get("/?code=%s&state=%s" % (code, state)).status_code == 400
        assert ph.get("/?code=%s&state=%s" % (code, state)).status_code == 400 and len(fake.token_calls) == n
        # sessions stay per host: the ddns car login does not open duckdns pages, PIN gate intact
        assert "api/auth/login" in cb.get("/").get_data(as_text=True)
        assert "api/auth/login" in browser(OTHER).get("/").get_data(as_text=True)
        # a Host header on the callback request cannot steer where the ticket goes
        car2, link2 = car_at_step2(OTHER)
        ph2, c2 = phone_confirm(link2, OTHER)
        code2, state2 = fake.authorize(c2["url"], "gina")
        r = HostClient("10.7.9.9", "evil.example").get("/?code=%s&state=%s" % (code2, state2))
        assert r.status_code == 302 and r.headers["Location"].startswith("https://%s/lyrics/phone?back=" % OTHER)


def test_cross_host_return_with_and_without_final_slash():
    """The owner's portal value is https://<host>/lyrics (no final slash). The cross-host return must still be
    /lyrics/phone (it was /lyricsphone), and the slash form keeps working."""
    for redirect in ("https://car.example.com/lyrics", REDIRECT):
        fresh()
        fake = FakeFleet().add("hana", [(vin(8), "Model 3")])
        with Patched(fake, TESLA_REDIRECT_URI=redirect):
            car, link = car_at_step2(OTHER)
            ph, c = phone_confirm(link, OTHER)
            assert dict(up.parse_qsl(up.urlsplit(c["url"]).query))["redirect_uri"] == redirect
            code, state = fake.authorize(c["url"], "hana")
            r = browser(HOST).get("/?code=%s&state=%s" % (code, state))
            loc = r.headers.get("Location", "")
            assert r.status_code == 302 and loc.startswith("https://%s/lyrics/phone?back=" % OTHER), (redirect, loc)
            page = ph.get("/phone?" + up.urlsplit(loc).query).get_data(as_text=True)
            assert "api/phone/cars" in page, redirect


def test_redirect_uri_named_only_on_tesla_error():
    """The normal phone page carries no redirect URI help; an error= answer from Tesla names the exact
    value. access_denied stays 'cancelled'."""
    fresh()
    fake = FakeFleet().add("ivy", [(vin(9), "Model Y")])
    with Patched(fake):
        car, link = car_at_step2()
        page = browser().get("/phone?c=" + link["lid"]).get_data(as_text=True)
        assert REDIRECT not in page and "redirect_uri" not in page and 'class="n"' not in page
        ph, c = phone_confirm(link)
        r = ph.get("/?error=invalid_request&error_description=x&state=" + c["sid"])
        body = r.get_data(as_text=True)
        assert r.status_code == 400 and REDIRECT in body and "redirect_uri" in body and "cancelled" not in body


def _fleet_screen(fake, sub):
    car, link = car_at_step2()
    ph, c = phone_confirm(link)
    code, state = fake.authorize(c["url"], sub)
    assert ph.get("/?code=%s&state=%s" % (code, state)).status_code == 302
    assert ph.post("/api/phone/cars", json={"sid": c["sid"]}).get_json()["chosen"]
    return car


def test_state_reports_how_old_the_position_is():
    """A slow Tesla call and a cached reply both say the age of "elapsed", in real time."""
    fresh()
    fake = FakeFleet().add("lee", [(vin(5), "Y")])
    with Patched(fake, STATE_TTL=30.0):
        car = _fleet_screen(fake, "lee")

        def slow(*a, **k):
            time.sleep(0.6)
            return fake.http(*a, **k)
        with mock.patch.object(app, "_http", side_effect=slow):
            first = car.get("/api/state").get_json()
        assert 0.25 <= first["age"] < 1.5, first          # half of the 0.6 s call
        time.sleep(1.0)
        assert car.get("/api/state").get_json()["age"] >= first["age"] + 0.9   # cached reply is older


def test_spend_cap_warns_stops_survives_restart_and_resets_next_month():
    fresh()
    fake = FakeFleet().add("dan", [(vin(4), "X")])
    with Patched(fake, MAX_CALLS_PER_MONTH=10, STATE_TTL=0.0, STATE_STALE_TTL=0.0):
        car = _fleet_screen(fake, "dan")            # exchange (1) + car list (1)
        u = car.get("/api/usage").get_json()["fleet"]
        assert u["used"] == 2 and u["cap"] == 10 and not u["warn"] and u["month"] == app._month_key()
        for _ in range(5):
            assert car.get("/api/state").get_json()["ok"]
        u = car.get("/api/usage").get_json()
        assert u["fleet"]["used"] == 7 and not u["fleet"]["warn"] and u["calls"]["fleet_month"]["used"] == 7
        assert car.get("/api/state").get_json()["calls"]["fleet_month"]["warn"] is True     # 8 of 10 = 80%
        # a refresh counts too (even a failed one)
        acct = app._hub_state()["devices"][app._sha(car.cookie())]["acct"]
        app._hub_state()["accounts"][acct]["access"] = "expired"
        app._acct_try.clear()
        assert car.get("/api/state").get_json()["ok"]                                       # refresh + read
        assert fake.refreshes == 1 and fake.token_calls[-1]["client_id"] == FLEET["TESLA_CLIENT_ID"]
        u = car.get("/api/usage").get_json()["fleet"]
        assert u["used"] == 10 and u["stopped"] and u["est_usd"] == round(10 * app.FLEET_PRICE_USD, 2)
        reads = len(fake.vehicle_reads)
        r = car.get("/api/state").get_json()                    # last song kept on screen, marked capped, no Tesla read
        assert r["capped"] and r["cap_reason"] == "fleet_cap" and len(fake.vehicle_reads) == reads
        restart()                                                                           # kept across a restart
        r = car.get("/api/state")
        assert r.status_code == 429 and r.get_json()["error"] == "fleet_cap" and len(fake.vehicle_reads) == reads
        assert car.get("/api/usage").get_json()["fleet"]["used"] == 10
        # a new sign-in is refused at the cap before Tesla is asked
        car2, link = car_at_step2()
        ph, c = phone_confirm(link)
        code, state = fake.authorize(c["url"], "dan")
        n = len(fake.token_calls)
        r = ph.get("/?code=%s&state=%s" % (code, state))
        assert r.status_code == 400 and "monthly" in r.get_data(as_text=True) and len(fake.token_calls) == n
        # next UTC month: counting starts again
        with mock.patch.object(app, "_month_key", return_value="2099-01"):
            assert car.get("/api/state").get_json()["ok"]
            u = car.get("/api/usage").get_json()["fleet"]
            assert u["used"] == 1 and u["month"] == "2099-01" and u["resets"] == "2099-02-01"


def test_pasted_tokens_keep_the_owner_api_and_do_not_count():
    fresh()
    fake = FakeFleet().add("erin", [(vin(5), "3")])
    with Patched(fake, STATE_TTL=0.0):
        car, link = car_at_step2()
        ph = browser()
        ph.get("/phone?c=" + link["lid"])
        c = ph.post("/api/phone/confirm", json={"lid": link["lid"], "code": link["code"]}).get_json()
        refresh = fake._mint("erin")["refresh_token"]
        r = ph.post("/api/phone/token", json={"sid": c["sid"], "kind": "refresh", "token": refresh}).get_json()
        assert r["ok"], r
        assert ph.post("/api/phone/cars", json={"sid": c["sid"]}).get_json()["chosen"]
        st = car.get("/api/state").get_json()
        assert st["ok"] and st["calls"]["fleet"] is False and "fleet_month" not in st["calls"]
        assert set(fake.hosts) == {"owner-api.teslamotors.com"}
        assert car.get("/api/usage").get_json()["fleet"]["used"] == 0


def test_default_cap_is_80_percent_of_the_credit_and_public_key_route():
    assert app.MAX_CALLS_PER_MONTH == int(app.FLEET_CREDIT_USD * 0.8 / app.FLEET_PRICE_USD) == 4000
    fresh()
    c = Client("10.7.8.1")
    path = "/.well-known/appspecific/com.tesla.3p.public-key.pem"
    d = tempfile.mkdtemp()
    with mock.patch.object(app, "TESLA_PUBLIC_KEY_FILE", os.path.join(d, "missing.pem")):
        assert c.get(path).status_code == 404
    pub = "-----BEGIN PUBLIC KEY-----\n" + "A" * 64 + "\n" + "B" * 60 + "==\n-----END PUBLIC KEY-----\n"
    with open(os.path.join(d, "pub.pem"), "w") as f:
        f.write(pub)
    with open(os.path.join(d, "priv.pem"), "w") as f:
        f.write("-----BEGIN EC PRIVATE KEY-----\nAAAA\n-----END EC PRIVATE KEY-----\n")
    with mock.patch.object(app, "TESLA_PUBLIC_KEY_FILE", os.path.join(d, "pub.pem")):
        r = c.get(path)                                     # open: no PIN, no cookie
        assert r.status_code == 200 and r.get_data(as_text=True) == pub and not c.c.get_cookie(app.DEVICE_COOKIE)
    with mock.patch.object(app, "TESLA_PUBLIC_KEY_FILE", os.path.join(d, "priv.pem")):
        assert c.get(path).status_code == 404               # never serves a private key


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn()
    print("fleet tests passed")
