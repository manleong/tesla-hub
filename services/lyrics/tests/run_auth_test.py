"""Devices: the cookie, isolation between devices and accounts, the confirm code, rate limits and caps,
the allowlist, sign-out, restart. No network."""
import json
import os
import sys
import threading
import time
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))
from hubtest import app, reset, restart, Client, device, FakeTesla, Env, sign_in, vin, jwt  # noqa: E402


def test_no_cookie_no_access_and_no_tesla_calls():
    reset()
    fake = FakeTesla().add("alice", [(vin(1), "Car 1")])
    with Env(fake):
        c = Client("10.0.0.1")
        for path in ("/api/state", "/api/lyrics?title=a&artist=b", "/api/settings", "/api/usage", "/api/me",
                     "/api/candidates?title=a&artist=b", "/api/cars"):
            r = c.get(path)
            assert r.status_code == 401 and r.get_json()["error"] == "no_device", path
        for path in ("/api/translate", "/api/report", "/api/settings", "/api/car", "/api/signout", "/api/link/start"):
            assert c.post(path, json={}).status_code == 401, path
        assert c.get("/healthz").status_code == 200 and c.get("/phone").status_code == 200
        # only the page hands out a cookie, and it is a device, not a login
        page = c.get("/")
        assert page.status_code == 200 and b"api/state" in page.data
        flags = page.headers["Set-Cookie"]
        assert "HttpOnly" in flags and "SameSite=Lax" in flags and "Max-Age=" in flags and "Path=/" in flags
        # a device that is not signed in is answered without any Tesla call
        assert c.get("/api/state").get_json() == {"ok": False, "error": "not_signed_in"}
        assert c.get("/api/usage").get_json()["calls"]["month"] == 0
        assert c.get("/api/me").get_json()["signed_in"] is False
        assert fake.list_reads == 0 and not fake.vehicle_reads and fake.refreshes == 0
        # a made-up cookie is not a device
        forged = Client("10.0.0.2")
        forged.c.set_cookie(app.DEVICE_COOKIE, "x" * 43)
        assert forged.get("/api/state").status_code == 401


def test_qr_link_phone_code_and_login_bind_only_that_screen():
    reset()
    fake = FakeTesla().add("alice", [(vin(1), "Alice Y")])
    with Env(fake):
        screen, other, phone = device(), device(), Client("10.9.0.1")
        sign_in(screen, phone, fake, "alice")
        me = screen.get("/api/me").get_json()
        assert me["signed_in"] and me["has_car"] and me["car"] == "Alice Y" and me["tail"] == "0001"
        assert other.get("/api/me").get_json()["signed_in"] is False        # the phone's login touched one screen only
        assert screen.get("/api/state").get_json()["title"] == "Song 0001"
        assert other.get("/api/state").get_json() == {"ok": False, "error": "not_signed_in"}
        # the phone page never needed a cookie, and the page's own cookie never shows tokens
        text = screen.get("/api/state").get_data(as_text=True) + screen.get("/api/me").get_data(as_text=True)
        assert all(t not in text for t in fake.access) and all(t not in text for t in fake.refresh)


def test_confirm_code_blocks_a_phishing_link():
    reset()
    fake = FakeTesla().add("victim", [(vin(7), "Victim")])
    with Env(fake):
        attacker_screen, victim_phone = device(), Client("10.9.0.2")
        s = attacker_screen.post("/api/link/start", json={}).get_json()
        assert len(s["code"]) == 4 and s["code"] not in s["lid"]
        # the QR carries only the link id: the code is not in it, so the victim cannot confirm
        for guess in ("AAAA", "", "0000", None, "BBBB"):
            r = victim_phone.post("/api/phone/confirm", json={"lid": s["lid"], "code": guess})
            assert r.status_code == 403 and r.get_json()["error"] in ("wrong_code", "login_expired")
        # five wrong codes kill the link, even for the right code afterwards
        r = victim_phone.post("/api/phone/confirm", json={"lid": s["lid"], "code": s["code"]})
        assert r.status_code == 403
        assert attacker_screen.get("/api/me").get_json()["signed_in"] is False
        assert not fake.refresh and fake.list_reads == 0
        # a sign-in id from one link cannot be used with another login's address
        s2 = attacker_screen.post("/api/link/start", json={}).get_json()
        c2 = victim_phone.post("/api/phone/confirm", json={"lid": s2["lid"], "code": s2["code"]}).get_json()
        url = "https://x/void/callback?code=%s&state=other" % fake.code_for("victim")
        assert victim_phone.post("/api/phone/finish", json={"sid": c2["sid"], "url": url}).status_code == 400
        # lowercase input is accepted, one link makes one login id per confirm
        s3 = attacker_screen.post("/api/link/start", json={}).get_json()
        assert victim_phone.post("/api/phone/confirm", json={"lid": s3["lid"], "code": s3["code"].lower()}).status_code == 200
        assert victim_phone.post("/api/phone/confirm", json={"lid": s2["lid"], "code": s2["code"]}).status_code == 403   # replaced by s3


def test_wrong_codes_are_limited_per_address():
    reset()
    with Env(FakeTesla()):
        screen, bad = device(), Client("203.0.113.9")
        good = Client("198.51.100.7")
        for _ in range(app.CONFIRM_FAILS):
            s = screen.post("/api/link/start", json={}).get_json()
            assert bad.post("/api/phone/confirm", json={"lid": s["lid"], "code": "ZZZZ"}).status_code == 403
        s = screen.post("/api/link/start", json={}).get_json()
        assert bad.post("/api/phone/confirm", json={"lid": s["lid"], "code": s["code"]}).status_code == 429   # locked, right code or not
        assert good.post("/api/phone/confirm", json={"lid": s["lid"], "code": s["code"]}).status_code == 200  # others are not
    # behind a proxy the address is the one the proxy added, not what the client claims
    reset()
    with Env(FakeTesla(), TRUST_PROXY=True):
        for i in range(app.CONFIRM_FAILS):
            Client("127.0.0.1").post("/api/phone/confirm", json={"lid": "none", "code": "ZZZZ"},
                                     headers={"X-Forwarded-For": "1.1.1.%d, 203.0.113.9" % i})
        r = Client("127.0.0.1").post("/api/phone/confirm", json={"lid": "none", "code": "ZZZZ"},
                                     headers={"X-Forwarded-For": "198.51.100.7"})
        assert r.status_code == 403                                               # another address: just a wrong link
        r = Client("127.0.0.1").post("/api/phone/confirm", json={"lid": "none", "code": "ZZZZ"},
                                     headers={"X-Forwarded-For": "9.9.9.9, 203.0.113.9"})
        assert r.status_code == 429                                               # the proxy-added address is the locked one


def test_two_accounts_two_cars_are_isolated():
    reset()
    fake = FakeTesla().add("alice", [(vin(1), "Alice Y")]).add("bob", [(vin(2), "Bob 3")])
    with Env(fake):
        a, b, phone = device(), device(), Client("10.9.0.3")
        sign_in(a, phone, fake, "alice")
        sign_in(b, phone, fake, "bob")
        assert a.get("/api/state").get_json()["title"] == "Song 0001"
        assert b.get("/api/state").get_json()["title"] == "Song 0002"
        assert sorted(fake.vehicle_reads) == [("alice", vin(1)), ("bob", vin(2))]
        # each device lists only its own account's cars, and can pick only from its own list
        assert [c["id"] for c in a.get("/api/cars").get_json()["cars"]] == [vin(1)]
        assert [c["id"] for c in b.get("/api/cars").get_json()["cars"]] == [vin(2)]
        assert a.post("/api/car", json={"id": vin(2)}).status_code == 400          # Bob's car: not in Alice's list
        assert b.get("/api/me").get_json()["car"] == "Bob 3"
        # offsets and counters are per device
        assert a.post("/api/settings", json={"globalOffset": 1.5}).status_code == 200
        assert a.get("/api/settings").get_json()["globalOffset"] == 1.5
        assert b.get("/api/settings").get_json()["globalOffset"] == 0
        assert a.get("/api/usage").get_json()["calls"]["month"] == 3 and b.get("/api/usage").get_json()["calls"]["month"] == 3
        # nothing on the wire names another device: replies to A never contain B's car or token
        for t in fake.access:
            assert t not in a.get("/api/state").get_data(as_text=True)
        # the cookie is stored only as a hash
        stored = open(app.HUB_FILE).read()
        assert a.cookie() not in stored and b.cookie() not in stored
        assert app._sha(a.cookie()) in stored
        # a sign-in id belongs to its link's screen: finishing A's sign-in with B's cookie changes nothing for B
        s = a.post("/api/link/start", json={}).get_json()
        c = phone.post("/api/phone/confirm", json={"lid": s["lid"], "code": s["code"]}).get_json()
        assert b.post("/api/phone/cars", json={"sid": c["sid"]}).status_code == 403    # no tokens yet for that sign-in
        assert b.get("/api/me").get_json()["car"] == "Bob 3"


def test_two_cars_on_one_account_share_one_refresh_token():
    reset()
    fake = FakeTesla(ttl=8 * 3600).add("alice", [(vin(1), "Car One"), (vin(2), "Car Two")])
    with Env(fake, STATE_TTL=0.0):
        one, two, phone = device(), device(), Client("10.9.0.4")
        sign_in(one, phone, fake, "alice", pick=0)
        sign_in(two, phone, fake, "alice", pick=1)         # a second login on the same account: new token pair
        assert one.get("/api/state").get_json()["title"] == "Song 0001"
        assert two.get("/api/state").get_json()["title"] == "Song 0002"
        assert len(app._hub["accounts"]) == 1 and len(app._hub["devices"]) == 2
        # the first login's refresh token died when the second login minted a pair; the shared record has the new one
        assert fake.refreshes == 0
        # both devices read on an expiring token: one refresh, one pair, both keep working
        acct = next(iter(app._hub["accounts"]))
        app._hub["accounts"][acct]["access"] = jwt("alice", ttl=60)
        fake.access[app._hub["accounts"][acct]["access"]] = "alice"
        results = []

        def read(c):
            results.append(c.get("/api/state").get_json()["ok"])
        threads = [threading.Thread(target=read, args=(c,)) for c in (one, two)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        assert results == [True, True] and fake.refreshes == 1
        # the stored pair is the rotated one, used by both
        assert one.get("/api/state").get_json()["ok"] and two.get("/api/state").get_json()["ok"]
        assert fake.refreshes == 1
        # a token Tesla rejects (401) is renewed once, and a rejection of an already replaced token costs no second refresh
        stale = app._hub["accounts"][acct]["access"]
        fake.access.pop(stale)
        app._acct_try.clear()
        app._state_cache.clear()
        assert one.get("/api/state").get_json()["ok"] and fake.refreshes == 2
        assert app._hub["accounts"][acct]["access"] != stale
        app._state_cache.clear()
        assert two.get("/api/state").get_json()["ok"] and fake.refreshes == 2


def test_sign_out_and_switch_car():
    reset()
    fake = FakeTesla().add("alice", [(vin(1), "One"), (vin(2), "Two")])
    with Env(fake):
        one, two, phone = device(), device(), Client("10.9.0.5")
        sign_in(one, phone, fake, "alice")
        sign_in(two, phone, fake, "alice", pick=1)
        # switch car on the screen itself: list, then tap
        listed = one.get("/api/cars").get_json()
        assert [c["id"] for c in listed["cars"]] == [vin(1), vin(2)] and listed["current"] == vin(1)
        assert one.post("/api/car", json={"id": vin(2)}).get_json() == {"ok": True, "chosen": "Two"}
        assert one.get("/api/state").get_json()["title"] == "Song 0002"
        # sign out one device: the other keeps the shared account
        assert one.post("/api/signout", json={}).get_json() == {"ok": True}
        assert one.get("/api/state").status_code == 401 and one.cookie() is None      # its device cookie is expired too
        assert two.get("/api/state").get_json()["ok"] and len(app._hub["accounts"]) == 1
        # the last device leaving removes the tokens
        assert two.post("/api/signout", json={}).status_code == 200
        assert app._hub["accounts"] == {}
        assert "NA_" not in open(app.HUB_FILE).read()
        assert two.get("/api/state").status_code == 401 and two.cookie() is None


def test_a_screen_is_remembered_across_restarts_and_old_files_are_ignored():
    reset()
    old = os.path.join(os.path.dirname(app.HUB_FILE), "tesla-token.json")
    json.dump({"access": jwt("old-owner"), "refresh": "NA_old", "vin": vin(9)}, open(old, "w"))
    json.dump({"deadbeef": {"created": time.time()}}, open(os.path.join(os.path.dirname(app.HUB_FILE), "sessions.json"), "w"))
    fake = FakeTesla().add("alice", [(vin(1), "One")])
    with Env(fake):
        old_cookie = Client("10.0.0.7")
        old_cookie.c.set_cookie("hub_session", "deadbeef")
        assert old_cookie.get("/api/state").status_code == 401                    # old cookies mean nothing
        screen, phone = device(), Client("10.9.0.6")
        assert screen.get("/api/state").get_json()["error"] == "not_signed_in"    # the old token file is not used
        sign_in(screen, phone, fake, "alice")
        restart()
        assert screen.get("/api/state").get_json()["title"] == "Song 0001"        # same cookie, same Tesla, after a restart
    assert os.path.exists(old)                                                      # nothing deleted behind the user's back


def test_cookie_path_and_secure_flag_follow_the_setup():
    reset()
    with Env(FakeTesla(), COOKIE_PATH="/lyrics/", TRUST_PROXY=True):
        r = Client("127.0.0.1").get("/", headers={"X-Forwarded-Proto": "https", "X-Forwarded-For": "198.51.100.1"})
        cookie = r.headers["Set-Cookie"]
        assert "Path=/lyrics/" in cookie and "Secure" in cookie


def test_device_creation_link_starts_and_stores_are_capped():
    reset()
    with Env(FakeTesla(), DEVICE_STARTS_PER_HOUR=3):
        codes = [Client("192.0.2.2").get("/").status_code for _ in range(5)]
        assert codes == [200, 200, 200, 429, 429]
        assert Client("192.0.2.3").get("/").status_code == 200                    # another address is not affected
    reset()
    with Env(FakeTesla(), LINK_STARTS_PER_HOUR=2):
        d = device("192.0.2.4")
        assert [d.post("/api/link/start", json={}).status_code for _ in range(3)] == [200, 200, 429]
    # total devices: unsigned ones are replaced oldest first, signed-in ones never are
    reset()
    fake = FakeTesla().add("alice", [(vin(1), "One")])
    with Env(fake, MAX_DEVICES=3):
        phone = Client("10.9.0.7")
        keep = device()
        sign_in(keep, phone, fake, "alice")
        a, b = device(), device()
        c = device()                                                              # evicts the oldest unsigned one (a)
        assert a.get("/api/me").status_code == 401 and b.get("/api/me").status_code == 200
        assert keep.get("/api/me").get_json()["signed_in"] and len(app._hub["devices"]) == 3
    reset()
    fake = FakeTesla().add("a", [(vin(1), "A")]).add("b", [(vin(2), "B")])
    with Env(fake, MAX_DEVICES=2):
        phone = Client("10.9.0.8")
        d1, d2 = device(), device()
        sign_in(d1, phone, fake, "a")
        sign_in(d2, phone, fake, "b")
        assert Client("192.0.2.9").get("/").status_code == 503                     # full of signed-in devices: refuse, never evict
        assert d1.get("/api/me").get_json()["signed_in"]
    # accounts: a new account is refused when the server holds the most it allows
    reset()
    fake = FakeTesla().add("a", [(vin(1), "A")]).add("b", [(vin(2), "B")])
    with Env(fake, MAX_ACCOUNTS=1):
        phone = Client("10.9.0.9")
        d1, d2 = device(), device()
        sign_in(d1, phone, fake, "a")
        s = d2.post("/api/link/start", json={}).get_json()
        c = phone.post("/api/phone/confirm", json={"lid": s["lid"], "code": s["code"]}).get_json()
        r = phone.post("/api/phone/finish", json={"sid": c["sid"], "url": fake.code_for("b")})
        assert r.status_code == 503 and r.get_json()["error"] == "server_full"
        assert d1.get("/api/state").get_json()["ok"]
    # devices per account: the one unused longest is signed out
    reset()
    fake = FakeTesla().add("a", [(vin(1), "A")])
    with Env(fake, MAX_DEVICES_PER_ACCOUNT=2):
        phone = Client("10.9.0.10")
        ds = [device() for _ in range(3)]
        for i, d in enumerate(ds):
            sign_in(d, phone, fake, "a")
            app._hub["devices"][app._sha(d.cookie())]["seen"] = time.time() - 100 + i
        assert [d.get("/api/me").get_json()["signed_in"] for d in ds] == [False, True, True]


def test_call_caps_per_device_account_and_server():
    reset()
    fake = FakeTesla().add("a", [(vin(1), "A")]).add("b", [(vin(2), "B")])
    with Env(fake, STATE_TTL=0.0):
        phone = Client("10.9.1.1")
        a1, a2, b1 = device(), device(), device()
        sign_in(a1, phone, fake, "a")
        sign_in(a2, phone, fake, "a")
        sign_in(b1, phone, fake, "b")
        base = {"a1": a1.get("/api/usage").get_json()["calls"]["month"]}
        # per device: a1 stops, a2 and b1 go on
        with mock.patch.object(app, "MAX_CALLS_PER_MONTH", base["a1"] + 2):
            replies = [a1.get("/api/state") for _ in range(3)]
            assert [r.status_code for r in replies] == [200, 200, 200]
            assert replies[2].get_json()["capped"] is True and replies[2].get_json()["cap_reason"] == "month_cap"
            app._state_cache.clear()
            r = a1.get("/api/state")
            assert r.status_code == 429 and r.get_json()["error"] == "month_cap"
            assert a2.get("/api/state").get_json()["ok"] and b1.get("/api/state").get_json()["ok"]
        # per account: a's two devices share it, b is not affected
        used = app._hub["accounts"][app._hub["devices"][app._sha(a1.cookie())]["acct"]]["used"]
        with mock.patch.object(app, "MAX_ACCOUNT_CALLS_PER_MONTH", used + 1):
            assert a1.get("/api/state").get_json()["ok"]
            app._state_cache.clear()
            assert a2.get("/api/state").get_json()["error"] == "month_cap"
            assert b1.get("/api/state").get_json()["ok"]
        # whole server
        with mock.patch.object(app, "MAX_TOTAL_CALLS_PER_MONTH", app._hub["total"]["used"]):
            app._state_cache.clear()
            assert b1.get("/api/state").get_json()["error"] == "month_cap"
        # the counters survive a restart and start over in a new month
        before = app._hub["total"]["used"]
        restart()
        assert app._hub_state()["total"]["used"] == before
        app._hub["total"]["m"] = "1999-01"
        assert a1.get("/api/usage").get_json()["calls"]["month_left"] > 0
    # hourly cap is per device and counts every call
    reset()
    fake = FakeTesla().add("a", [(vin(1), "A")])
    with Env(fake, STATE_TTL=0.0, MAX_CALLS_PER_HOUR=2):
        phone = Client("10.9.1.2")
        d1, d2 = device(), device()
        sign_in(d1, phone, fake, "a")
        sign_in(d2, phone, fake, "a")
        app._rt.clear()
        replies = [d1.get("/api/state") for _ in range(3)]
        assert [r.status_code for r in replies] == [200, 200, 200]               # the third is the cached answer, flagged
        assert replies[2].get_json()["capped"] is True and replies[2].get_json()["cap_reason"] == "call_cap"
        assert d2.get("/api/state").get_json().get("capped") is None


def test_allowlist_of_vins():
    reset()
    fake = FakeTesla().add("a", [(vin(1), "Mine"), (vin(2), "Theirs")]).add("z", [(vin(3), "Nope")])
    with Env(fake, ALLOWED_VINS=frozenset({vin(1)})):
        phone = Client("10.9.2.1")
        d1, d2 = device(), device()
        sign_in(d1, phone, fake, "a")                                            # one allowed car: chosen at once
        assert d1.get("/api/me").get_json()["car"] == "Mine"
        assert [c["id"] for c in d1.get("/api/cars").get_json()["cars"]] == [vin(1)]
        s = d2.post("/api/link/start", json={}).get_json()
        c = phone.post("/api/phone/confirm", json={"lid": s["lid"], "code": s["code"]}).get_json()
        phone.post("/api/phone/finish", json={"sid": c["sid"], "url": fake.code_for("z")})
        r = phone.post("/api/phone/cars", json={"sid": c["sid"]})
        assert r.status_code == 404 and r.get_json()["error"] == "not_allowed"
        assert d2.get("/api/me").get_json()["signed_in"] is False
    # a car stored before the list was tightened stops working, with no Tesla call
    reads = len(fake.vehicle_reads)
    with Env(fake, ALLOWED_VINS=frozenset({vin(5)})):
        assert d1.get("/api/state").get_json() == {"ok": False, "error": "not_allowed"}
        assert len(fake.vehicle_reads) == reads


def _write_list(text):
    os.makedirs(os.path.dirname(app.ALLOWED_VINS_FILE), exist_ok=True)
    with open(app.ALLOWED_VINS_FILE, "w", encoding="utf-8") as f:
        f.write(text)
    st = os.stat(app.ALLOWED_VINS_FILE)
    os.utime(app.ALLOWED_VINS_FILE, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))      # a clock that moved on


def test_allowed_cars_file_is_live_and_fails_closed():
    reset()
    fake = FakeTesla().add("a", [(vin(1), "Mine"), (vin(2), "Other")])
    with Env(fake, STATE_TTL=0.0):
        phone, d1, d2 = Client("10.9.4.1"), device(), device()
        # no file: the environment list applies (empty = open)
        assert app._allowed_vins() is None
        with mock.patch.object(app, "ALLOWED_VINS", frozenset({vin(9)})):
            assert app._allowed_vins() == frozenset({vin(9)})
        # the file is the whole list; comments, blank lines, lower case, several per line and junk are handled
        _write_list("\ufeff# my cars\n\n%s  # the Y\n%s, 5yj3e1ea7kf000099\nnot-a-vin\n" % (vin(1), vin(7)))
        assert app._allowed_vins() == frozenset({vin(1), vin(7), "5YJ3E1EA7KF000099"})
        with mock.patch.object(app, "ALLOWED_VINS", frozenset({vin(9)})):
            assert vin(9) not in app._allowed_vins()                                  # the file wins over the environment
        sign_in(d1, phone, fake, "a")                                                  # only vin(1) is offered: chosen at once
        assert d1.get("/api/me").get_json()["car"] == "Mine" and d1.get("/api/state").get_json()["ok"]
        # the owner edits the file: vin(1) is gone and vin(2) is in. No restart.
        _write_list("# now the other one\n%s\n" % vin(2))
        reads = len(fake.vehicle_reads)
        assert d1.get("/api/state").get_json() == {"ok": False, "error": "not_allowed"}
        assert len(fake.vehicle_reads) == reads                                        # stopped without a Tesla call
        listed = d1.get("/api/cars").get_json()
        assert [c["id"] for c in listed["cars"]] == [vin(2)]
        assert d1.post("/api/car", json={"id": vin(2)}).get_json()["ok"] and d1.get("/api/state").get_json()["title"] == "Song 0002"
        # a car cache from before the edit cannot bring a removed car back
        _write_list("# removed all but 2\n%s\n" % vin(2))
        d1.get("/api/cars")
        _write_list("# only car 1 now\n%s\n" % vin(1))
        app._allow.update(sig=None, vins=None)
        assert d1.post("/api/car", json={"id": vin(2)}).status_code == 403
        # a file with no cars allows none
        _write_list("# nothing yet\n")
        assert app._allowed_vins() == frozenset()
        assert d2.get("/api/state").get_json()["error"] == "not_signed_in"
        # unreadable (exists, no permission): closed, and the log says so
        _write_list("%s\n" % vin(1))
        real_open = open

        def deny(path, *a, **k):
            if str(path) == app.ALLOWED_VINS_FILE:
                raise PermissionError(13, "Permission denied")
            return real_open(path, *a, **k)
        app._allow.update(sig=None, vins=None)
        with mock.patch("builtins.open", side_effect=deny), mock.patch.object(app.app.logger, "error") as log:
            assert app._allowed_vins() == frozenset()
            assert d1.get("/api/state").get_json()["error"] == "not_allowed"
            assert log.called and "NO car is allowed" in log.call_args[0][0]
            assert "PermissionError" in str(log.call_args[0][2:])
        # readable again: back to the list, no restart
        assert app._allowed_vins() == frozenset({vin(1)})
        # a folder that cannot be entered is closed too
        with mock.patch.object(app.os, "stat", side_effect=PermissionError(13, "denied")):
            assert app._allowed_vins() == frozenset()


def test_refresh_is_skipped_when_the_store_cannot_be_written():
    reset()
    fake = FakeTesla().add("a", [(vin(1), "A")])
    with Env(fake, STATE_TTL=0.0):
        phone, d = Client("10.9.3.1"), device()
        sign_in(d, phone, fake, "a")
        acct = next(iter(app._hub["accounts"]))
        app._hub["accounts"][acct]["access"] = ""                                 # only the refresh token is left
        app._acct_try.clear()
        with mock.patch.object(app, "_hub_writable", return_value=False):
            reads = len(fake.vehicle_reads)
            r = d.get("/api/state")
            assert r.status_code == 503 and r.get_json()["error"] == "token_store_unwritable"
            assert fake.refreshes == 0 and len(fake.vehicle_reads) == reads      # Tesla was never asked: no single-use token spent
        assert app._hub_writable() is True
        # a failed write after Tesla answered keeps the new pair in memory
        app._acct_try.clear()
        with mock.patch.object(app, "_atomic_write_json", side_effect=OSError("disk full")):
            assert d.get("/api/state").get_json()["ok"] and fake.refreshes == 1
            acct = next(iter(app._hub["accounts"]))
            assert app._hub["accounts"][acct]["refresh"] in fake.refresh


def test_bili_url_from_env_reaches_the_menu_only_through_api_me():
    # LYRICS_BILI_URL: empty (default) = greyed-out WIP item; a http(s) URL or same-site path = a link; junk is dropped.
    assert app._bili_url("") == "" and app._bili_url(None) == ""
    assert app._bili_url(" https://bili.car.example.com/ ") == "https://bili.car.example.com/"
    assert app._bili_url("/bili/") == "/bili/"
    for bad in ("javascript:alert(1)", "//evil.example", "data:text/html,x", "ftp://x", "https://a b", 'https://x"><b>'):
        assert app._bili_url(bad) == "", bad
    reset()
    fake = FakeTesla().add("alice", [(vin(1), "Car 1")])
    with Env(fake):
        assert Client("10.0.0.9").get("/api/me").status_code == 401          # no cookie: not shown
        d = device()
        with mock.patch.object(app, "LYRICS_BILI_URL", ""):
            assert d.get("/api/me").get_json()["bili_url"] == ""
        with mock.patch.object(app, "LYRICS_BILI_URL", "/bili/"):
            assert d.get("/api/me").get_json()["bili_url"] == "/bili/"


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn()
    print("auth tests passed")
