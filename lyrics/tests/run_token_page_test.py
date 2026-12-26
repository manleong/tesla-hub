"""Phone sign-in (owner-API paste and Fleet redirect), car pick, state reads and their cache, token
refresh, the QR image. No network."""
import hashlib
import re
import base64
import json
import os
import sys
import time
import urllib.error
import urllib.parse as up
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))
from hubtest import app, reset, Client, device, FakeTesla, Env, sign_in, vin, jwt  # noqa: E402


def _start(screen, phone, fake):
    s = screen.post("/api/link/start", json={}).get_json()
    return phone.post("/api/phone/confirm", json={"lid": s["lid"], "code": s["code"]}).get_json()


def test_owner_mode_paste_the_address_then_a_single_car_is_chosen():
    reset()
    fake = FakeTesla().add("alice", [(vin(1), "My Y")])
    with Env(fake):
        screen, phone = device(), Client("10.8.0.1")
        s = _start(screen, phone, fake)
        assert s["ok"] and s["mode"] == "paste"
        q = dict(up.parse_qsl(up.urlsplit(s["url"]).query))
        assert q["client_id"] == "ownerapi" and q["redirect_uri"] == "tesla://auth/callback"
        assert q["code_challenge_method"] == "S256" and q["state"] == s["sid"] and "client_secret" not in q
        assert s["url"].startswith("https://auth.tesla.com/oauth2/v3/authorize?")
        sid = s["sid"]
        # a phone browser cannot show or copy tesla://, so owner mode leads with the token path
        assert b"const FLEET=false;" in phone.get("/phone").data
        # nothing is possible before the address is pasted
        assert phone.post("/api/phone/cars", json={"sid": sid}).status_code == 403
        # junk, another login's state, an unknown sign-in id
        code = fake.code_for("alice")
        bad_state = "tesla://auth/callback?code=" + code + "&state=other"
        assert phone.post("/api/phone/finish", json={"sid": sid, "url": bad_state}).status_code == 400
        assert phone.post("/api/phone/finish", json={"sid": sid, "url": "hello"}).status_code == 400
        assert phone.post("/api/phone/finish", json={"sid": "nope", "url": bad_state}).status_code == 403
        # the whole address as copied from the browser works, extra parameters and all
        good = "tesla://auth/callback?code=" + code + "&state=" + sid + "&issuer=https%3A%2F%2Fauth.tesla.com"
        r = phone.post("/api/phone/finish", json={"sid": sid, "url": "  " + good + "\n"})
        assert r.status_code == 200 and r.get_json() == {"ok": True}
        for leaked in list(fake.access) + list(fake.refresh) + [code]:
            assert leaked not in r.get_data(as_text=True)
        one = phone.post("/api/phone/cars", json={"sid": sid}).get_json()
        assert one == {"ok": True, "chosen": "My Y"}
        assert phone.post("/api/phone/cars", json={"sid": sid}).status_code == 403          # the sign-in is over
        assert screen.get("/api/me").get_json()["car"] == "My Y"
        assert screen.get("/api/usage").get_json()["calls"]["month"] == 1                    # the car list was counted
        # a code used once cannot be used again
        s2 = _start(screen, phone, fake)
        again = "tesla://auth/callback?code=" + code + "&state=" + s2["sid"]
        r = phone.post("/api/phone/finish", json={"sid": s2["sid"], "url": again})
        assert r.status_code == 502 and r.get_json()["error"] == "login_failed"
    # PKCE: the verifier sent to Tesla matches the challenge in the address
    reset()
    fake = FakeTesla().add("alice", [(vin(1), "My Y")])
    sent = []
    inner = fake.http

    def spy(url, data=None, headers=None, timeout=15):
        sent.append((url, data))
        return inner(url, data, headers, timeout)
    with mock.patch.object(app, "_http", side_effect=spy):
        screen, phone = device(), Client("10.8.0.2")
        s = _start(screen, phone, fake)
        q = dict(up.parse_qsl(up.urlsplit(s["url"]).query))
        phone.post("/api/phone/finish", json={"sid": s["sid"], "url": fake.code_for("alice")})
        body = dict(up.parse_qsl(sent[0][1].decode()))
        assert body["grant_type"] == "authorization_code" and "client_secret" not in body
        assert base64.urlsafe_b64encode(hashlib.sha256(body["code_verifier"].encode()).digest()).decode().rstrip("=") == q["code_challenge"]


def test_several_cars_must_be_picked_and_an_unknown_car_is_refused():
    reset()
    fake = FakeTesla().add("alice", [(vin(1), "A"), (vin(2), "B")])
    with Env(fake):
        screen, phone = device(), Client("10.8.0.3")
        s = _start(screen, phone, fake)
        phone.post("/api/phone/finish", json={"sid": s["sid"], "url": fake.code_for("alice")})
        cars = phone.post("/api/phone/cars", json={"sid": s["sid"]}).get_json()
        assert cars["chosen"] is None and [c["name"] for c in cars["cars"]] == ["A", "B"]
        assert screen.get("/api/me").get_json()["signed_in"] is False                       # bound only once a car is chosen
        assert screen.get("/api/state").get_json() == {"ok": False, "error": "not_signed_in"}
        assert fake.vehicle_reads == []
        assert phone.post("/api/phone/car", json={"sid": s["sid"], "id": vin(99)}).status_code == 400
        assert phone.post("/api/phone/car", json={"sid": s["sid"], "id": vin(2)}).get_json() == {"ok": True, "chosen": "B"}
        assert screen.get("/api/state").get_json()["title"] == "Song 0002"
        # a sign-in expires after LOGIN_TTL, a link after LINK_TTL
        s = _start(screen, phone, fake)
        app._logins[s["sid"]]["created"] -= app.LOGIN_TTL + 1
        assert phone.post("/api/phone/finish", json={"sid": s["sid"], "url": fake.code_for("alice")}).status_code == 403
        link = screen.post("/api/link/start", json={}).get_json()
        app._links[link["lid"]]["created"] -= app.LINK_TTL + 1
        assert phone.post("/api/phone/confirm", json={"lid": link["lid"], "code": link["code"]}).status_code == 403
    # an account with no car
    reset()
    fake = FakeTesla().add("nocar", [])
    with Env(fake):
        screen, phone = device(), Client("10.8.0.4")
        s = _start(screen, phone, fake)
        phone.post("/api/phone/finish", json={"sid": s["sid"], "url": fake.code_for("nocar")})
        r = phone.post("/api/phone/cars", json={"sid": s["sid"]})
        assert r.status_code == 404 and r.get_json()["error"] == "no_vehicle"


def test_fleet_mode_redirects_back_and_keeps_the_secret_on_the_server():
    reset()
    fake = FakeTesla().add("alice", [(vin(1), "A")])
    sent = []
    inner = fake.http

    def spy(url, data=None, headers=None, timeout=15):
        sent.append((url, data))
        return inner(url, data, headers, timeout)
    fleet = dict(TESLA_CLIENT_ID="abc-123", TESLA_CLIENT_SECRET="s3cret-value",
                 TESLA_REDIRECT_URI="https://hub.example/lyrics/auth/tesla/callback",
                 API_HOST="https://fleet-api.prd.na.vn.cloud.tesla.com",
                 TESLA_TOKEN_URL="https://fleet-auth.prd.vn.cloud.tesla.com/oauth2/v3/token")
    fake_url = fleet["TESLA_TOKEN_URL"]
    with mock.patch.object(app, "_http", side_effect=spy), \
         mock.patch.multiple(app, **fleet):
        screen, phone = device(), Client("10.8.0.5")
        s = _start(screen, phone, fake)
        q = dict(up.parse_qsl(up.urlsplit(s["url"]).query))
        assert s["mode"] == "redirect" and q["redirect_uri"] == fleet["TESLA_REDIRECT_URI"]
        assert b"const FLEET=true;" in phone.get("/phone").data         # redirect sign-in stays the main path
        assert "s3cret-value" not in s["url"] and "vehicle_device_data" in q["scope"]
        assert phone.get("/auth/tesla/callback?code=" + "c" * 30 + "&state=wrong").status_code == 400 and not sent
        r = phone.get("/auth/tesla/callback?code=" + fake.code_for("alice") + "&state=" + s["sid"])
        assert r.status_code == 302 and r.headers["Location"] == "../../phone"
        body = dict(up.parse_qsl(sent[0][1].decode()))
        assert sent[0][0] == fake_url and body["client_secret"] == "s3cret-value" and body["audience"] == fleet["API_HOST"]
        assert body["redirect_uri"] == fleet["TESLA_REDIRECT_URI"]
        assert phone.post("/api/phone/cars", json={"sid": s["sid"]}).get_json()["chosen"] == "A"
        assert screen.get("/api/state").get_json()["title"] == "Song 0001"
    # without the secret and redirect URI the callback does nothing
    assert Client("10.8.0.6").get("/auth/tesla/callback?code=" + "c" * 30 + "&state=x").status_code == 400


def test_state_is_cached_asleep_is_reported_and_dead_login_asks_again():
    reset()
    fake = FakeTesla().add("alice", [(vin(1), "A")])
    with Env(fake):
        screen, phone = device(), Client("10.8.0.7")
        sign_in(screen, phone, fake, "alice")
        before = len(fake.vehicle_reads)
        first = screen.get("/api/state").get_json()
        for _ in range(3):
            assert screen.get("/api/state").get_json()["title"] == first["title"]
        assert len(fake.vehicle_reads) == before + 1                      # a burst is one Tesla read
        assert first["calls"]["month"] == 2 and first["calls"]["month_cap"] == app.MAX_CALLS_PER_MONTH
        # asleep (408) is a normal answer, and it is billed like any other call
        app._state_cache.clear()
        with mock.patch.object(app, "_http", side_effect=urllib.error.HTTPError("u", 408, "asleep", {}, None)):
            assert screen.get("/api/state").get_json()["online"] is False
        assert screen.get("/api/usage").get_json()["calls"]["month"] == 3
        # a dead refresh token (Tesla answers 400/401) means: sign in again, not "unavailable"
        acct = next(iter(app._hub["accounts"]))
        app._hub["accounts"][acct].update(access="", refresh="NA_dead" + "x" * 20)
        app._acct_try.clear()
        app._state_cache.clear()
        assert screen.get("/api/state").get_json()["error"] == "token_expired"
        assert screen.get("/api/me").get_json()["signed_in"] is False      # the screen is unlinked: step 1 comes next
        # signing in again repairs the same device without losing its place
        sign_in(screen, phone, fake, "alice")
        assert screen.get("/api/state").get_json()["ok"]


def test_expiring_token_is_refreshed_once_and_the_pair_is_stored():
    reset()
    fake = FakeTesla(ttl=200).add("alice", [(vin(1), "A")])       # always inside the 5-minute renewal window
    with Env(fake, STATE_TTL=0.0):
        screen, phone = device(), Client("10.8.0.8")
        sign_in(screen, phone, fake, "alice")                       # the car list already renewed it once
        n = fake.refreshes
        assert n == 1
        screen.get("/api/state")                                    # inside the 60 s retry spacing: no second refresh
        assert fake.refreshes == n
        app._acct_try.clear()
        assert screen.get("/api/state").get_json()["ok"] and fake.refreshes == n + 1
        acct = next(iter(app._hub["accounts"]))
        assert app._hub["accounts"][acct]["refresh"] in fake.refresh   # the rotated pair is what is stored
        saved = json.load(open(app.HUB_FILE))["accounts"][acct]
        assert saved["refresh"] in fake.refresh and saved["access"] in fake.access
        if os.name != "nt":
            assert os.stat(app.HUB_FILE).st_mode & 0o777 == 0o600


def _confirm(screen, phone):
    s = screen.post("/api/link/start", json={}).get_json()
    return phone.post("/api/phone/confirm", json={"lid": s["lid"], "code": s["code"]}).get_json()["sid"]


def test_pasting_a_token_is_a_second_way_in():
    reset()
    fake = FakeTesla().add("alice", [(vin(1), "A")]).add("bob", [(vin(2), "B1"), (vin(3), "B2")])
    with Env(fake, STATE_TTL=0.0):
        screen, phone = device(), Client("10.8.2.1")
        # the code from the screen is still needed
        r = phone.post("/api/phone/token", json={"sid": "nope", "kind": "access", "token": "a" * 40})
        assert r.status_code == 403
        sid = _confirm(screen, phone)
        for bad in ({"kind": "other", "token": "a" * 40}, {"kind": "access", "token": "short"}, {"kind": "access"}):
            assert phone.post("/api/phone/token", json={"sid": sid, **bad}).status_code == 400
        # a made-up token that names Alice's account is refused by Tesla and stores nothing
        forged = jwt("alice")
        r = phone.post("/api/phone/token", json={"sid": sid, "kind": "access", "token": forged})
        assert r.status_code == 400 and r.get_json()["error"] == "invalid_token" and app._hub["accounts"] == {}
        assert phone.post("/api/phone/token", json={"sid": sid, "kind": "refresh", "token": "NA_" + "x" * 40}).status_code == 400
        assert app._hub["accounts"] == {}
        # a real access token (spaces and line breaks from copying are fine); the single car is picked by itself
        access = fake._mint("alice")["access_token"]
        r = phone.post("/api/phone/token", json={"sid": sid, "kind": "access", "token": access[:20] + "\n " + access[20:]})
        assert r.status_code == 200 and r.get_json() == {"ok": True}
        assert access not in r.get_data(as_text=True)
        assert phone.post("/api/phone/cars", json={"sid": sid}).get_json() == {"ok": True, "chosen": "A"}
        assert screen.get("/api/state").get_json()["title"] == "Song 0001"
        assert screen.get("/api/usage").get_json()["calls"]["month"] == 2         # the check and the state read
        # a refresh token is traded by the server, which then keeps and rotates the pair itself
        other, sid2 = device(), None
        sid2 = _confirm(other, phone)
        old_refresh = next(t for t, sub in fake.refresh.items() if sub == "bob") if "bob" in fake.refresh.values() else fake._mint("bob")["refresh_token"]
        assert phone.post("/api/phone/token", json={"sid": sid2, "kind": "refresh", "token": old_refresh}).status_code == 200
        assert fake.refreshes == 1 and old_refresh not in fake.refresh              # single use
        cars = phone.post("/api/phone/cars", json={"sid": sid2}).get_json()
        assert cars["chosen"] is None and [c["name"] for c in cars["cars"]] == ["B1", "B2"]
        assert phone.post("/api/phone/car", json={"sid": sid2, "id": vin(3)}).get_json()["chosen"] == "B2"
        assert other.get("/api/state").get_json()["title"] == "Song 0003"
        # pasting an access token for an account that already has a refresh token keeps that refresh token
        acct = app._hub["devices"][app._sha(other.cookie())]["acct"]
        kept = app._hub["accounts"][acct]["refresh"]
        third = device()
        sid3 = _confirm(third, phone)
        access_b = fake._mint("bob")["access_token"]                                 # (a mint kills `kept` on Tesla's side...)
        app._hub["accounts"][acct]["refresh"] = kept
        assert phone.post("/api/phone/token", json={"sid": sid3, "kind": "access", "token": access_b}).status_code == 200
        assert app._hub["accounts"][acct]["refresh"] == kept and app._hub["accounts"][acct]["access"] == access_b
        assert len(app._hub["accounts"]) == 2
        # an allowlist applies to pasted tokens too
        with mock.patch.object(app, "ALLOWED_VINS", frozenset({vin(9)})):
            sid4 = _confirm(device(), phone)
            r = phone.post("/api/phone/token", json={"sid": sid4, "kind": "access", "token": fake._mint("alice")["access_token"]})
            assert r.status_code == 404 and r.get_json()["error"] == "not_allowed"
    # the store must be writable before a single-use refresh token is spent
    reset()
    fake = FakeTesla().add("alice", [(vin(1), "A")])
    with Env(fake):
        screen, phone = device(), Client("10.8.2.2")
        sid = _confirm(screen, phone)
        token = fake._mint("alice")["refresh_token"]
        with mock.patch.object(app, "_hub_writable", return_value=False):
            r = phone.post("/api/phone/token", json={"sid": sid, "kind": "refresh", "token": token})
        assert r.status_code == 503 and fake.refreshes == 0 and token in fake.refresh


def test_qr_is_a_local_svg_of_the_phone_page_only():
    reset()
    c = Client("10.8.0.9")
    r = c.get("/api/qr.svg?u=" + "http://localhost/lyrics/phone")
    assert r.status_code == 200 and r.mimetype == "image/svg+xml" and b"<svg" in r.data
    assert c.get("/api/qr.svg?u=http://localhost/phone%3Fc%3Dabc123XY_-").status_code == 200   # the screen's link
    assert c.get("/api/qr.svg?u=http://car.example/lyrics/phone").status_code == 400            # another host
    # the same app answers under either public host: the QR follows the Host it was asked on
    for host in ("car.example.com", "car.example.net", "car.example.org"):
        assert c.get("/api/qr.svg?u=https://%s/lyrics/phone%%3Fc%%3Dabc123XY" % host, headers={"Host": host}).status_code == 200
    for bad in ("javascript:alert(1)", "http://e/phone?x=1", "http://e/other", "ftp://e/phone", "x" * 400,
                "http://localhost/phone?c=a", "http://localhost/phone#f"):
        assert c.get("/api/qr.svg", query_string={"u": bad}).status_code == 400, bad


def test_the_pages_are_plain_and_have_no_pin():
    reset()
    c = Client("10.8.1.1")
    phone = c.get("/phone").get_data(as_text=True)
    page = device().get("/")  # noqa: F841
    for text in (phone, open(os.path.join(os.path.dirname(app.__file__), "static", "index.html"), encoding="utf-8").read()):
        assert not re.search(r"\bpin\b", text, re.I)
    assert "api/phone/confirm" in phone and "api/phone/peek" in phone


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn()
    print("token page tests passed")
