"""Token phone page, token sources/refresh and the Tesla call cap. No network."""
import base64
import importlib.util
import json
import os
import tempfile
import time
import urllib.error
from pathlib import Path
from unittest import mock

os.environ["DISABLE_MXM_WARMUP"] = "1"

APP_PATH = Path(__file__).resolve().parents[1] / "app.py"
spec = importlib.util.spec_from_file_location("tesla_hub_lyrics_app_token", APP_PATH)
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)
app.LOGIN_REQUIRED = False      # these tests are about other things; run_auth_test.py covers the login

PIN = "246810"
_calls_dir = tempfile.mkdtemp()                       # the month counter never touches /data
app.CALLS_FILE = os.path.join(_calls_dir, "tesla-calls.json")


def fake_jwt(exp):
    part = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")
    return part({"alg": "none"}) + "." + part({"exp": exp, "sub": "x"}) + ".signaturepartsignature"


def _reset():
    app._pin_fails.clear()
    app._refresh_state["last_try"] = 0.0
    app._state_cache.update(data=None, ts=0.0)
    app._calls.update(day="", today=0)
    app._calls["recent"].clear()
    app._month.update(key=None, used=0)
    if os.path.exists(app.CALLS_FILE):
        os.remove(app.CALLS_FILE)
    app._logins.clear()


def test_token_page_requires_pin_and_never_returns_the_token():
    _reset()
    client = app.app.test_client()
    secret = fake_jwt(int(time.time()) + 8 * 3600)
    with tempfile.TemporaryDirectory() as tmp:
        token_file = os.path.join(tmp, "tesla-token.json")
        with mock.patch.object(app, "TOKEN_FILE", token_file), \
             mock.patch.object(app, "ENV_ACCESS_TOKEN", ""), mock.patch.object(app, "ENV_REFRESH_TOKEN", ""):
            with mock.patch.object(app, "TOKEN_PAGE_PIN", ""):          # no PIN set: page is off
                assert client.post("/api/token", json={"pin": "", "kind": "access", "token": secret}).status_code == 404
            with mock.patch.object(app, "TOKEN_PAGE_PIN", "12345"):     # too short: still off
                assert client.post("/api/token", json={"pin": "12345", "kind": "access", "token": secret}).status_code == 404
            with mock.patch.object(app, "TOKEN_PAGE_PIN", PIN):
                assert client.get("/token").status_code == 200
                assert client.post("/api/token", data="{}").status_code == 415
                wrong = client.post("/api/token", json={"pin": "000000", "kind": "access", "token": secret})
                assert wrong.status_code == 403 and not os.path.exists(token_file)
                bad = client.post("/api/token", json={"pin": PIN, "kind": "access", "token": "short"})
                assert bad.status_code == 400
                ok = client.post("/api/token", json={"pin": PIN, "kind": "access", "token": " " + secret + "\n"})
                assert ok.status_code == 200, ok.get_data(as_text=True)
                body = ok.get_json()
                assert body["ok"] and body["configured"] and not body["has_refresh"]
                assert abs(body["expires_at"] - (time.time() + 8 * 3600)) < 60
                assert app.get_access() == secret
                for response in (ok, client.get("/api/token/status"), client.get("/token")):
                    assert secret not in response.get_data(as_text=True)
                    assert secret.split(".")[1] not in response.get_data(as_text=True)
                if os.name != "nt":
                    assert os.stat(token_file).st_mode & 0o777 == 0o600

                # Wrong PINs lock the page for everyone after PIN_FAIL_LIMIT tries.
                for _ in range(app.PIN_FAIL_LIMIT - 1):
                    assert client.post("/api/token", json={"pin": "nope", "kind": "access", "token": secret}).status_code == 403
                locked = client.post("/api/token", json={"pin": PIN, "kind": "access", "token": secret})
                assert locked.status_code == 429


def test_refresh_token_is_traded_saved_and_never_echoed():
    _reset()
    client = app.app.test_client()
    old_refresh = "NA_" + "r" * 40
    new_refresh = "NA_" + "n" * 40
    new_access = fake_jwt(int(time.time()) + 8 * 3600)
    sent = []

    def fake_http(url, data=None, headers=None, timeout=15):
        sent.append((url, data))
        return 200, json.dumps({"access_token": new_access, "refresh_token": new_refresh, "expires_in": 28800})

    with tempfile.TemporaryDirectory() as tmp:
        token_file = os.path.join(tmp, "tesla-token.json")
        with mock.patch.object(app, "TOKEN_FILE", token_file), mock.patch.object(app, "TOKEN_PAGE_PIN", PIN), \
             mock.patch.object(app, "_http", side_effect=fake_http):
            r = client.post("/api/token", json={"pin": PIN, "kind": "refresh", "token": old_refresh})
            assert r.status_code == 200 and r.get_json()["has_refresh"]
            text = r.get_data(as_text=True)
            assert old_refresh not in text and new_refresh not in text and new_access not in text
            assert sent[0][0] == app.TESLA_TOKEN_URL and b"grant_type=refresh_token" in sent[0][1]
            with open(token_file) as f:
                saved = json.load(f)
            assert saved["access"] == new_access and saved["refresh"] == new_refresh   # rotated pair kept

        # A refresh that Tesla rejects stores nothing and says only "refresh_failed".
        os.remove(token_file)
        app._refresh_state["last_try"] = 0.0
        err = urllib.error.HTTPError(app.TESLA_TOKEN_URL, 401, "unauthorized", {}, None)
        with mock.patch.object(app, "TOKEN_FILE", token_file), mock.patch.object(app, "TOKEN_PAGE_PIN", PIN), \
             mock.patch.object(app, "_http", side_effect=err):
            r = client.post("/api/token", json={"pin": PIN, "kind": "refresh", "token": old_refresh})
        assert r.status_code == 502 and r.get_json() == {"ok": False, "error": "refresh_failed"}
        assert not os.path.exists(token_file)


def test_expiring_env_token_is_refreshed_once_by_the_server():
    _reset()
    expiring = fake_jwt(int(time.time()) + 60)
    fresh = fake_jwt(int(time.time()) + 8 * 3600)
    with tempfile.TemporaryDirectory() as tmp:
        with mock.patch.object(app, "TOKEN_FILE", os.path.join(tmp, "t.json")), \
             mock.patch.object(app, "ENV_ACCESS_TOKEN", expiring), \
             mock.patch.object(app, "ENV_REFRESH_TOKEN", "NA_" + "r" * 40), \
             mock.patch.object(app, "_http", return_value=(200, json.dumps({"access_token": fresh}))) as http:
            assert app.get_access() == fresh
            assert app.get_access() == fresh      # now read from the token file, no second refresh
        assert http.call_count == 1
    # Without a refresh token the pasted token is simply used.
    with mock.patch.object(app, "TOKEN_FILE", "/nonexistent/t.json"), \
         mock.patch.object(app, "ENV_ACCESS_TOKEN", fresh), mock.patch.object(app, "ENV_REFRESH_TOKEN", ""):
        assert app.get_access() == fresh


def test_hourly_call_cap_stops_tesla_calls_and_counts_them():
    _reset()
    client = app.app.test_client()
    payload = json.dumps({"response": {"vehicle_state": {"media_info": {
        "now_playing_title": "Song", "media_playback_status": "Playing",
        "now_playing_elapsed": 1000, "now_playing_duration": 180000}}}})
    with mock.patch.object(app, "MAX_CALLS_PER_HOUR", 3), mock.patch.object(app, "STATE_TTL", 0.0), \
         mock.patch.object(app, "get_access", return_value="tok"), \
         mock.patch.object(app, "get_vin", return_value="VIN"), \
         mock.patch.object(app, "_http", return_value=(200, payload)) as http:
        replies = [client.get("/api/state") for _ in range(5)]
    assert http.call_count == 3
    assert [r.get_json()["calls"]["today"] for r in replies] == [1, 2, 3, 3, 3]
    assert replies[2].get_json().get("capped") is None
    assert replies[3].status_code == 200 and replies[3].get_json()["capped"] is True   # cached state + flag
    assert replies[3].get_json()["title"] == "Song"

    _reset()
    with mock.patch.object(app, "MAX_CALLS_PER_HOUR", 0), \
         mock.patch.object(app, "get_access", return_value="tok"), \
         mock.patch.object(app, "get_vin", return_value="VIN"), \
         mock.patch.object(app, "_http") as http:
        r = client.get("/api/state")
    assert r.status_code == 429 and r.get_json()["error"] == "call_cap" and http.call_count == 0


def test_monthly_cap_is_hard_persisted_and_counts_every_call():
    _reset()
    client = app.app.test_client()
    err408 = urllib.error.HTTPError("https://x/vehicle_data", 408, "asleep", {}, None)
    with mock.patch.object(app, "MAX_CALLS_PER_MONTH", 3), mock.patch.object(app, "STATE_TTL", 0.0), \
         mock.patch.object(app, "get_access", return_value="tok"), \
         mock.patch.object(app, "get_vin", return_value="VIN"), \
         mock.patch.object(app, "_http", side_effect=err408) as http:
        replies = [client.get("/api/state") for _ in range(4)]
        assert http.call_count == 3                                   # a 408 is billed, so it counts
        assert replies[3].get_json()["capped"] is True and replies[3].get_json()["cap_reason"] == "month_cap"
        assert replies[2].get_json()["calls"]["month_left"] == 0
        app._state_cache.update(data=None, ts=0.0)
        r = client.get("/api/state")
        assert r.status_code == 429 and r.get_json()["error"] == "month_cap" and http.call_count == 3
        # a restart (fresh in-memory counter) reads the file and stays at the cap
        app._month.update(key=None, used=0)
        app._calls["recent"].clear()
        app._state_cache.update(data=None, ts=0.0)
        assert client.get("/api/state").status_code == 429 and http.call_count == 3
        assert client.get("/api/usage").get_json()["calls"] == {**app._call_stats()}
        # a new month starts again from zero
        with open(app.CALLS_FILE, "w") as f:
            json.dump({"month": "1999-01", "used": 3}, f)
        app._month.update(key=None, used=0)
        assert app._call_stats()["month"] == 0


def test_not_signed_in_is_reported_instead_of_a_generic_error():
    _reset()
    client = app.app.test_client()
    with tempfile.TemporaryDirectory() as tmp, \
         mock.patch.object(app, "TOKEN_FILE", os.path.join(tmp, "t.json")), \
         mock.patch.object(app, "ENV_ACCESS_TOKEN", ""), mock.patch.object(app, "ENV_REFRESH_TOKEN", ""), \
         mock.patch.object(app, "_http") as http:
        r = client.get("/api/state")
        assert r.get_json() == {"ok": False, "error": "not_signed_in", "updated": 0} and http.call_count == 0
        # dead refresh token (Tesla answers 400/401) = sign in again, not "unavailable"
        app._save_tokens("", "NA_" + "r" * 40)
        app._state_cache.update(data=None, ts=0.0)
        http.side_effect = urllib.error.HTTPError(app.TESLA_TOKEN_URL, 401, "login_required", {}, None)
        assert client.get("/api/state").get_json()["error"] == "not_signed_in"


def _login_env(tmp, **extra):
    stack = [mock.patch.object(app, "TOKEN_FILE", os.path.join(tmp, "t.json")),
             mock.patch.object(app, "TOKEN_PAGE_PIN", PIN),
             mock.patch.object(app, "ENV_ACCESS_TOKEN", ""), mock.patch.object(app, "ENV_REFRESH_TOKEN", ""),
             mock.patch.object(app, "FORCED_VIN", "")]
    stack += [mock.patch.object(app, k, v) for k, v in extra.items()]
    return stack


def _enter(stack):
    for m in stack:
        m.start()


def _leave(stack):
    for m in reversed(stack):
        m.stop()


def test_phone_login_owner_mode_paste_then_single_car_is_chosen():
    import urllib.parse as up
    _reset()
    client = app.app.test_client()
    access = fake_jwt(int(time.time()) + 8 * 3600)
    refresh = "NA_" + "r" * 40
    sent = []

    def fake_http(url, data=None, headers=None, timeout=15):
        sent.append((url, data, headers))
        if url == app.TESLA_TOKEN_URL:
            return 200, json.dumps({"access_token": access, "refresh_token": refresh})
        return 200, json.dumps({"response": [{"vin": "5YJ3E1EA7KF000001", "display_name": "My Y"}]})

    with tempfile.TemporaryDirectory() as tmp:
        stack = _login_env(tmp)
        _enter(stack)
        try:
            with mock.patch.object(app, "_http", side_effect=fake_http):
                assert client.post("/api/login/start", json={"pin": "bad"}).status_code == 403
                s = client.post("/api/login/start", json={"pin": PIN}).get_json()
                assert s["ok"] and s["mode"] == "paste"
                q = dict(up.parse_qsl(up.urlsplit(s["url"]).query))
                assert q["client_id"] == "ownerapi" and q["redirect_uri"] == "https://auth.tesla.com/void/callback"
                assert q["code_challenge_method"] == "S256" and q["state"] == s["sid"] and "client_secret" not in q
                assert s["url"].startswith("https://auth.tesla.com/oauth2/v3/authorize?")
                sid = s["sid"]
                # a vehicle list before sign-in finishes is refused
                assert client.post("/api/login/vehicles", json={"sid": sid}).status_code == 403
                # pasted address with another login's state, junk, or an unknown sid
                bad_state = "https://auth.tesla.com/void/callback?code=" + "c" * 30 + "&state=other"
                assert client.post("/api/login/finish", json={"sid": sid, "url": bad_state}).status_code == 400
                assert client.post("/api/login/finish", json={"sid": sid, "url": "hello"}).status_code == 400
                assert client.post("/api/login/finish", json={"sid": "nope", "url": bad_state}).status_code == 403
                good = "https://auth.tesla.com/void/callback?code=" + "c" * 30 + "&state=" + sid + "&issuer=x"
                r = client.post("/api/login/finish", json={"sid": sid, "url": good})
                assert r.status_code == 200 and r.get_json()["has_refresh"], r.get_data(as_text=True)
                body = sent[0][1].decode()
                assert "grant_type=authorization_code" in body and "code_verifier=" in body and "client_secret" not in body
                v = dict(up.parse_qsl(body))["code_verifier"]
                import hashlib, base64
                assert base64.urlsafe_b64encode(hashlib.sha256(v.encode()).digest()).decode().rstrip("=") == q["code_challenge"]
                for leaked in (access, refresh, "c" * 30):
                    assert leaked not in r.get_data(as_text=True)
                with open(os.path.join(tmp, "t.json")) as f:
                    saved = json.load(f)
                assert saved["access"] == access and saved["refresh"] == refresh and saved["vin"] == ""
                one = client.post("/api/login/vehicles", json={"sid": sid}).get_json()
                assert one["ok"] and one["chosen"] == "My Y"
                with open(os.path.join(tmp, "t.json")) as f:
                    assert json.load(f)["vin"] == "5YJ3E1EA7KF000001"
                assert app.get_vin(access) == "5YJ3E1EA7KF000001"
                assert client.post("/api/login/vehicles", json={"sid": sid}).status_code == 403   # login is over
                assert app._call_stats()["month"] == 1                                          # the car list was counted
        finally:
            _leave(stack)


def test_phone_login_several_cars_must_be_picked_and_unknown_car_is_refused():
    _reset()
    client = app.app.test_client()
    access = fake_jwt(int(time.time()) + 8 * 3600)

    def fake_http(url, data=None, headers=None, timeout=15):
        if url == app.TESLA_TOKEN_URL:
            return 200, json.dumps({"access_token": access, "refresh_token": "NA_" + "r" * 40})
        return 200, json.dumps({"response": [{"vin": "5YJ3E1EA7KF000001", "display_name": "A"},
                                             {"vin": "5YJ3E1EA7KF000002", "display_name": "B"}]})
    with tempfile.TemporaryDirectory() as tmp:
        stack = _login_env(tmp)
        _enter(stack)
        try:
            with mock.patch.object(app, "_http", side_effect=fake_http):
                sid = client.post("/api/login/start", json={"pin": PIN}).get_json()["sid"]
                assert client.post("/api/login/finish", json={"sid": sid, "url": "c" * 30}).status_code == 200   # bare code is fine
                cars = client.post("/api/login/vehicles", json={"sid": sid}).get_json()
                assert cars["chosen"] is None and [c["name"] for c in cars["vehicles"]] == ["A", "B"]
                assert client.post("/api/login/vehicle", json={"sid": sid, "id": "5YJ3E1EA7KF999999"}).status_code == 400
                ok = client.post("/api/login/vehicle", json={"sid": sid, "id": "5YJ3E1EA7KF000002"}).get_json()
                assert ok == {"ok": True, "chosen": "B"}
                assert app.get_vin(access) == "5YJ3E1EA7KF000002"
        finally:
            _leave(stack)
    # a login expires after LOGIN_TTL
    _reset()
    with tempfile.TemporaryDirectory() as tmp:
        stack = _login_env(tmp)
        _enter(stack)
        try:
            sid = client.post("/api/login/start", json={"pin": PIN}).get_json()["sid"]
            app._logins[sid]["created"] -= app.LOGIN_TTL + 1
            assert client.post("/api/login/finish", json={"sid": sid, "url": "c" * 30}).status_code == 403
        finally:
            _leave(stack)


def test_phone_login_fleet_mode_redirects_back_and_sends_the_secret_server_side():
    import urllib.parse as up
    _reset()
    client = app.app.test_client()
    access = fake_jwt(int(time.time()) + 8 * 3600)
    sent = []

    def fake_http(url, data=None, headers=None, timeout=15):
        sent.append((url, data))
        return 200, json.dumps({"access_token": access, "refresh_token": "NA_" + "r" * 40})
    fleet = dict(TESLA_CLIENT_ID="abc-123", TESLA_CLIENT_SECRET="s3cret-value", TESLA_REDIRECT_URI="https://hub.example/auth/tesla/callback",
                 API_HOST="https://fleet-api.prd.na.vn.cloud.tesla.com",
                 TESLA_TOKEN_URL="https://fleet-auth.prd.vn.cloud.tesla.com/oauth2/v3/token")
    with tempfile.TemporaryDirectory() as tmp:
        stack = _login_env(tmp, **fleet)
        _enter(stack)
        try:
            with mock.patch.object(app, "_http", side_effect=fake_http):
                s = client.post("/api/login/start", json={"pin": PIN}).get_json()
                q = dict(up.parse_qsl(up.urlsplit(s["url"]).query))
                assert s["mode"] == "redirect" and q["redirect_uri"] == fleet["TESLA_REDIRECT_URI"]
                assert "s3cret-value" not in s["url"] and "vehicle_device_data" in q["scope"]
                bad = client.get("/auth/tesla/callback?code=" + "c" * 30 + "&state=wrong")
                assert bad.status_code == 400 and not sent
                r = client.get("/auth/tesla/callback?code=" + "c" * 30 + "&state=" + s["sid"])
                assert r.status_code == 302 and r.headers["Location"] == "../../token"
                body = dict(up.parse_qsl(sent[0][1].decode()))
                assert body["client_secret"] == "s3cret-value" and body["audience"] == fleet["API_HOST"]
                assert body["redirect_uri"] == fleet["TESLA_REDIRECT_URI"] and sent[0][0] == fleet["TESLA_TOKEN_URL"]
        finally:
            _leave(stack)
    # without the secret and redirect URI the callback route does nothing
    assert client.get("/auth/tesla/callback?code=" + "c" * 30 + "&state=x").status_code == 400


def test_qr_is_local_svg_of_the_token_page_only():
    client = app.app.test_client()
    r = client.get("/api/token/qr.svg?u=" + "http://localhost/lyrics/token")
    assert r.status_code == 200 and r.mimetype == "image/svg+xml" and b"<svg" in r.data
    assert client.get("/api/token/qr.svg?u=http://localhost/token%3Fpair%3Dabc123XY").status_code == 200   # the car's pairing link
    assert client.get("/api/token/qr.svg?u=http://car.example/lyrics/token").status_code == 400            # another host
    for bad in ("javascript:alert(1)", "http://e/token?x=1", "http://e/other", "ftp://e/token", "x" * 400):
        assert client.get("/api/token/qr.svg", query_string={"u": bad}).status_code == 400


if __name__ == "__main__":
    test_token_page_requires_pin_and_never_returns_the_token()
    test_refresh_token_is_traded_saved_and_never_echoed()
    test_expiring_env_token_is_refreshed_once_by_the_server()
    test_hourly_call_cap_stops_tesla_calls_and_counts_them()
    test_monthly_cap_is_hard_persisted_and_counts_every_call()
    test_not_signed_in_is_reported_instead_of_a_generic_error()
    test_phone_login_owner_mode_paste_then_single_car_is_chosen()
    test_phone_login_several_cars_must_be_picked_and_unknown_car_is_refused()
    test_phone_login_fleet_mode_redirects_back_and_sends_the_secret_server_side()
    test_qr_is_local_svg_of_the_token_page_only()
    print("token page tests passed")
