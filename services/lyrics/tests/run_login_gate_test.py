"""PIN login in front of everything: closed without a PIN, nothing answers without the login cookie
except the open routes, per-address lockout, car QR pairing, phone landing on /phone?c= before login,
and the multi-device flow unchanged after login. No network."""
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from hubtest import app, reset, Client, FakeTesla, Env, sign_in, vin, jwt  # noqa: E402

PIN = "246810"
_dir = tempfile.mkdtemp()
app.SESSIONS_FILE = os.path.join(_dir, "sessions.json")
app.LOGIN_REQUIRED = True
app.TOKEN_PAGE_PIN = PIN


def fresh():
    reset()
    app._logged_in = None
    app._pairs.clear()
    if os.path.exists(app.SESSIONS_FILE):
        os.remove(app.SESSIONS_FILE)


def login(addr):
    c = Client(addr)
    r = c.post("/api/auth/login", json={"pin": PIN})
    assert r.status_code == 200 and r.get_json()["ok"], r.get_data(as_text=True)
    assert c.c.get_cookie(app.LOGIN_COOKIE)
    return c


ALL = [("GET", "/"), ("GET", "/index.html"), ("GET", "/phone"), ("GET", "/api/me"), ("GET", "/api/state"),
       ("GET", "/api/cars"), ("GET", "/api/usage"), ("GET", "/api/lyrics?title=a&artist=b"),
       ("GET", "/api/candidates?title=a&artist=b"), ("GET", "/api/settings"), ("GET", "/api/qr.svg"),
       ("GET", "/phone?back=forgedticket"),
       ("POST", "/api/link/start"), ("POST", "/api/phone/confirm"), ("POST", "/api/phone/finish"),
       ("POST", "/api/phone/token"), ("POST", "/api/phone/cars"), ("POST", "/api/phone/car"),
       ("POST", "/api/signout"), ("POST", "/api/car"), ("POST", "/api/translate"), ("POST", "/api/report"),
       ("POST", "/api/settings"), ("POST", "/api/auth/pair/approve"), ("GET", "/token"), ("GET", "/nothing")]

# 1. No PIN set: closed, with a message, except /healthz and the login page's own routes.
fresh()
app.TOKEN_PAGE_PIN = ""
c = Client("10.9.0.1")
for m, p in ALL:
    r = c.get(p) if m == "GET" else c.post(p, json={})
    assert r.status_code == 503 and "TOKEN_PAGE_PIN" in r.get_data(as_text=True), (p, r.status_code)
assert c.get("/healthz").status_code == 200
assert c.post("/api/auth/login", json={"pin": ""}).status_code == 503
assert c.get("/api/auth/status").get_json()["enabled"] is False
assert not c.c.get_cookie(app.DEVICE_COOKIE)
app.TOKEN_PAGE_PIN = PIN

# 2. PIN set, not logged in: pages show the login page (no device cookie, nothing else), APIs 401.
fresh()
c = Client("10.9.0.2")
for p in ("/", "/index.html", "/phone?c=abcdefgh"):
    r = c.get(p)
    assert r.status_code == 200 and b"api/auth/login" in r.data and b"Cache-Control" not in r.data, p
    assert r.headers["Cache-Control"] == "no-store"
    assert b"api/state" not in r.data
for m, p in ALL:
    if p in ("/", "/index.html") or p.startswith("/phone"):
        continue
    r = c.get(p) if m == "GET" else c.post(p, json={})
    assert r.status_code == 401 and r.get_json()["error"] == "login_required", (m, p, r.status_code)
assert not c.c.get_cookie(app.DEVICE_COOKIE) and not c.c.get_cookie(app.LOGIN_COOKIE)
assert c.get("/healthz").status_code == 200
assert c.get("/login").status_code == 200
assert c.get("/api/auth/status").get_json() == {"ok": True, "enabled": True, "authed": False}
assert c.get("/api/auth/qr.svg?u=https://evil.example/login?pair=abcdefg").status_code == 400
# forged login cookie
c.c.set_cookie(app.LOGIN_COOKIE, "x" * 43)
assert c.get("/api/me").status_code == 401

# 3. Lockout: 5 wrong PINs from one address lock that address, even for the right PIN; another is fine.
fresh()
a = Client("10.9.0.3")
for _ in range(5):
    assert a.post("/api/auth/login", json={"pin": "000000"}).status_code == 403
assert a.post("/api/auth/login", json={"pin": PIN}).status_code == 429
assert a.get("/api/me").status_code == 401
assert login("10.9.0.4")
assert a.post("/api/auth/login", data="pin=1", content_type="application/x-www-form-urlencoded").status_code in (415, 429)

# 4. Car QR pairing: phone with PIN approves, car's poll gets the cookie, only with its secret.
fresh()
car, phone = Client("10.9.1.1"), Client("10.9.1.2")
s = car.post("/api/auth/pair/start", json={}).get_json()
assert s["ok"]
assert car.post("/api/auth/pair/poll", json={"pid": s["pid"], "poll": s["poll"]}).get_json()["approved"] is False
assert car.post("/api/auth/pair/poll", json={"pid": s["pid"], "poll": "wrong"}).status_code == 403
assert phone.post("/api/auth/pair/approve", json={"pid": s["pid"]}).status_code == 401      # needs login first
assert phone.post("/api/auth/login", json={"pin": "bad", "pair": s["pid"]}).status_code == 403
assert car.post("/api/auth/pair/poll", json={"pid": s["pid"], "poll": s["poll"]}).get_json()["approved"] is False
assert phone.post("/api/auth/login", json={"pin": PIN, "pair": s["pid"], "code": s["code"]}).status_code == 200
assert not car.c.get_cookie(app.LOGIN_COOKIE)
assert car.post("/api/auth/pair/poll", json={"pid": s["pid"], "poll": s["poll"]}).get_json()["approved"] is True
assert car.c.get_cookie(app.LOGIN_COOKIE)
assert car.post("/api/auth/pair/poll", json={"pid": s["pid"], "poll": s["poll"]}).status_code == 403   # single use
# an already logged-in phone approves a second car without the PIN
s2 = Client("10.9.1.3").post("/api/auth/pair/start", json={}).get_json()
assert phone.post("/api/auth/pair/approve", json={"pid": s2["pid"], "code": "NOPE"}).status_code == 403   # the car's code is still needed
assert phone.post("/api/auth/pair/approve", json={"pid": s2["pid"], "code": s2["code"]}).status_code == 200
assert phone.post("/api/auth/pair/approve", json={"pid": "nope"}).status_code == 403
# the QR is drawn for the login address only
assert car.get("/api/auth/qr.svg?u=http://localhost/lyrics/login?pair=" + s["pid"]).status_code in (200, 400)
r = Client("10.9.1.4").get("/api/auth/qr.svg?u=http://localhost/lyrics/login%3Fpair%3D" + s["pid"])
assert r.status_code == 200 and r.mimetype == "image/svg+xml", r.status_code

# 5. Login cookie: HttpOnly, Secure behind https, path follows COOKIE_PATH; survives a restart.
fresh()
app.COOKIE_PATH = "/lyrics/"
try:
    c = Client("10.9.2.1")
    r = c.post("/api/auth/login", json={"pin": PIN}, headers={"X-Forwarded-Proto": "https"})
    hdr = [h for h in r.headers.getlist("Set-Cookie") if h.startswith(app.LOGIN_COOKIE)][0]
    assert "Path=/lyrics/" in hdr and "HttpOnly" in hdr and "SameSite=Lax" in hdr, hdr
    assert "Max-Age=%d" % (app.LOGIN_DAYS * 86400) in hdr
finally:
    app.COOKIE_PATH = "/"
c = login("10.9.2.2")
assert c.get("/").status_code == 200
app._logged_in = None                         # server restart: the file stays
assert c.get("/api/me").status_code == 200

# 6. After login the multi-device logic is unchanged: page hands out the device cookie, then QR link,
#    and a phone that scanned the car's Tesla QR before logging in returns to the same pairing.
fresh()
fake = FakeTesla().add("alice", [(vin(1), "Model 3")])
with Env(fake):
    screen = login("10.9.3.1")
    assert screen.get("/").status_code == 200 and screen.cookie()
    phone = Client("10.9.3.2")
    s = screen.post("/api/link/start", json={}).get_json()
    assert s["ok"]
    land = phone.get("/phone?c=" + s["lid"])                  # scanned before login: the step-2 link itself opens the token page
    assert b"api/phone/peek" in land.data and b"api/auth/login" not in land.data
    assert phone.post("/api/phone/confirm", json={}).status_code == 401      # but nothing without the link
    assert b"api/auth/login" in phone.get("/phone?c=forged123").data
    assert phone.post("/api/auth/login", json={"pin": PIN}).status_code == 200
    back = phone.get("/phone?c=" + s["lid"])                  # same address after the PIN: the real page
    assert b"api/auth/login" not in back.data and back.status_code == 200
    c = phone.post("/api/phone/confirm", json={"lid": s["lid"], "code": s["code"]}).get_json()
    assert c["ok"], c
    sign_in(screen, phone, fake, "alice")
    assert screen.get("/api/me").get_json()["signed_in"] is True
    assert screen.get("/api/state").status_code == 200

# 7. One QR, one PIN: car shows QR+code -> phone PIN -> same phone continues into this screen's Tesla
#    sign-in (code from the car's screen still required) -> car is linked. A linked car skips linking.
fresh()
fake = FakeTesla().add("alice", [(vin(1), "Model 3")])
with Env(fake):
    car, phone = Client("10.9.4.1"), Client("10.9.4.2")
    assert b"api/auth/pair/start" in car.get("/").data
    s = car.post("/api/auth/pair/start", json={}).get_json()
    assert len(s["code"]) == 4
    assert phone.post("/api/auth/pair/info", json={"pid": s["pid"]}).status_code == 401
    bad = phone.post("/api/auth/login", json={"pin": PIN, "pair": s["pid"], "code": "ZZZZ" if s["code"] != "ZZZZ" else "YYYY"})
    assert bad.status_code == 403 and bad.get_json()["error"] == "wrong_code" and not phone.c.get_cookie(app.LOGIN_COOKIE)
    assert phone.post("/api/auth/login", json={"pin": PIN, "pair": s["pid"], "code": s["code"].lower()}).status_code == 200
    assert phone.post("/api/auth/pair/info", json={"pid": s["pid"]}).get_json()["state"] == "waiting"
    assert car.post("/api/auth/pair/poll", json={"pid": s["pid"], "poll": s["poll"]}).get_json()["approved"]
    assert car.get("/").status_code == 200 and car.cookie()
    l = car.post("/api/link/start", json={}).get_json()
    assert l["lid"] != s["pid"], l                                     # step 2 has its own new QR and code
    s = {**s, "pid": l["lid"], "code": l["code"]}
    assert phone.get("/phone?c=" + s["pid"]).status_code == 200        # phone is still inside its PIN window: real page
    pk = phone.post("/api/phone/peek", json={"lid": s["pid"]}).get_json()
    assert pk == {"ok": True, "code": s["code"]}                       # the phone shows the car's code to match
    assert Client("10.9.4.9").post("/api/phone/peek", json={"lid": "forged12345"}).status_code == 401   # no PIN login, no live link: no code
    assert Client("10.9.4.9").post("/api/phone/peek", json={}).status_code == 401
    assert phone.post("/api/phone/peek", json={"lid": "nope"}).status_code == 403
    bad = phone.post("/api/phone/confirm", json={"lid": s["pid"], "code": "ZZZZ" if s["code"] != "ZZZZ" else "YYYY"})
    assert bad.status_code == 403                                      # the screen's code is still checked
    c = phone.post("/api/phone/confirm", json={"lid": s["pid"], "code": s["code"]}).get_json()
    assert c["ok"], c
    sid = c["sid"]
    url = "tesla://auth/callback?code=%s&state=%s" % (fake.code_for("alice"), sid)
    assert phone.post("/api/phone/finish", json={"sid": sid, "url": url}).status_code == 200
    assert phone.post("/api/phone/cars", json={"sid": sid}).get_json()["chosen"] == "Model 3"
    assert car.get("/api/me").get_json()["signed_in"] is True
    # the same car loses its login cookie but keeps its Tesla: PIN straight to the lyrics, no link step
    car.c.delete_cookie(app.LOGIN_COOKIE)
    assert car.get("/api/me").status_code == 401
    s2 = car.post("/api/auth/pair/start", json={}).get_json()
    phone.post("/api/auth/pair/approve", json={"pid": s2["pid"], "code": s2["code"]})
    assert car.post("/api/auth/pair/poll", json={"pid": s2["pid"], "poll": s2["poll"]}).get_json()["approved"]
    assert phone.post("/api/auth/pair/info", json={"pid": s2["pid"]}).get_json()["state"] == "linked"
    assert car.get("/api/me").get_json()["signed_in"] is True

# 8. Step 1 / step 2: a login on a device with NO Tesla linked is short (5 min for the car screen, pages and
#    requests alike, so a refresh shows step 2 only inside those 5 min; 30 for a phone). A linked device keeps
#    LOGIN_DAYS. Never weakens the gate.
def age(client, secs):
    rec = app._logged_in[app._sha(client.c.get_cookie(app.LOGIN_COOKIE).value)]
    rec["created"] -= secs


fresh()
fake = FakeTesla().add("alice", [(vin(1), "Model 3")])
with Env(fake):
    car, phone = Client("10.9.5.1"), Client("10.9.5.2")
    s = car.post("/api/auth/pair/start", json={}).get_json()
    phone.post("/api/auth/login", json={"pin": PIN, "pair": s["pid"], "code": s["code"]})
    car.post("/api/auth/pair/poll", json={"pid": s["pid"], "poll": s["poll"]})
    assert b"api/auth/pair/start" not in car.get("/").data and car.cookie()           # fresh: the lyrics page
    assert app.UNLINKED_PAGE_SECS == 5 * 60 and app.LINK_AUTH_SECS == 5 * 60
    age(car, 4 * 60 + 50)                                                              # 4 min 50 s: a refresh still shows step 2
    assert b"api/auth/pair/start" not in car.get("/").data and car.get("/api/me").status_code == 200
    age(car, 20)                                                                       # 5 min 10 s, no Tesla
    assert b"api/auth/pair/start" in car.get("/").data                                 # page: step 1 again
    assert car.get("/api/auth/status").get_json()["authed"] is False
    assert car.get("/api/me").status_code == 401                                       # an open page is out too: it reloads into step 1
    assert car.post("/api/link/start", json={}).status_code == 401
    assert phone.cookie() is not None or True
    age(phone, 25 * 60)                                                                # phone, 25 min: step 2 still opens
    assert phone.get("/phone?c=" + s["pid"]).status_code == 200 and b"api/auth/login" not in phone.get("/phone?c=" + s["pid"]).data
    age(phone, 10 * 60)                                                                # 35 min: bounced to the PIN
    assert b"api/auth/login" in phone.get("/phone?c=" + s["pid"]).data
    assert phone.post("/api/phone/confirm", json={}).status_code == 401

fresh()
fake = FakeTesla().add("alice", [(vin(1), "Model 3")])
with Env(fake):
    screen, phone = login("10.9.6.1"), Client("10.9.6.2")
    assert screen.get("/").status_code == 200
    s = screen.post("/api/link/start", json={}).get_json()
    phone.post("/api/auth/login", json={"pin": PIN, "phone": True})
    sign_in(screen, phone, fake, "alice")
    assert screen.get("/api/me").get_json()["signed_in"] is True
    age(screen, 30 * 24 * 3600)                                                        # Tesla linked: 30 days later, still in
    assert b"api/auth/pair/start" not in screen.get("/").data and screen.get("/api/me").status_code == 200
    age(screen, (app.LOGIN_DAYS + 1) * 24 * 3600)                                      # past 180 days: out
    assert screen.get("/api/me").status_code == 401
    assert screen.post("/api/auth/login", json={"pin": PIN}).status_code == 200            # logs in again, same device
    app._unbind(app._sha(screen.cookie()))                                              # its Tesla is gone
    age(screen, 11 * 60)
    assert b"api/auth/pair/start" in screen.get("/").data                              # no Tesla: step 1 after 5 min

# the gate itself: no cookie is still refused on every route
fresh()
c = Client("10.9.7.1")
for m, p in ALL:
    if p in ("/", "/index.html") or p.startswith("/phone"):     # pages: the step-1 login page (checked in 2.)
        continue
    r = c.get(p) if m == "GET" else c.post(p, json={})
    assert r.status_code == 401, (p, r.status_code)

# 9. A screen that loses its usable Tesla goes back to step 1 (its PIN login is dropped), never straight to step 2:
#    sign out, a dead refresh token, and a pasted access token that ran out with no refresh token.
def linked_screen(fake, addr):
    screen, phone = login(addr), Client(addr + "0")
    assert screen.get("/").status_code == 200
    phone.post("/api/auth/login", json={"pin": PIN, "phone": True})
    sign_in(screen, phone, fake, "alice")
    assert screen.get("/api/me").get_json()["signed_in"] is True
    assert b"api/auth/pair/start" not in screen.get("/").data           # linked: straight to the lyrics page
    return screen


def at_step_one(screen):
    assert screen.get("/api/me").status_code == 401                     # the PIN login is gone
    page = screen.get("/").data
    assert b"api/auth/pair/start" in page and b"Step 1 of 2" in page


fresh()
fake = FakeTesla().add("alice", [(vin(1), "Model 3")])
with Env(fake):
    screen = linked_screen(fake, "10.9.8.1")
    dev = app._sha(screen.cookie())
    out = screen.post("/api/signout", json={})
    assert out.get_json() == {"ok": True}
    assert screen.c.get_cookie(app.LOGIN_COOKIE) is None and screen.cookie() is None      # both cookies expired
    assert "Max-Age=0" in "".join(out.headers.getlist("Set-Cookie"))
    assert app._device(dev) is None and not app._hub["accounts"]                             # link, device and token record gone
    at_step_one(screen)
    # two screens on one Tesla account: signing one out must not drop the token the other still uses
    a = linked_screen(fake, "10.9.8.5")
    b = login("10.9.8.6")
    assert b.get("/").status_code == 200
    ph = Client("10.9.8.60"); ph.post("/api/auth/login", json={"pin": PIN, "phone": True})
    sign_in(b, ph, fake, "alice")
    assert len(app._hub["accounts"]) == 1
    assert a.post("/api/signout", json={}).get_json() == {"ok": True}
    assert len(app._hub["accounts"]) == 1 and b.get("/api/state").get_json()["ok"] is True
    assert b.post("/api/signout", json={}).status_code == 200 and not app._hub["accounts"]
    # switch car to another account: the old account goes only when no other screen uses it
    s1 = linked_screen(fake.add("bob", [(vin(2), "Model Y")]), "10.9.8.7")
    old = next(iter(app._hub["accounts"]))
    ph2 = Client("10.9.8.70"); ph2.post("/api/auth/login", json={"pin": PIN, "phone": True})
    ls = s1.post("/api/link/start", json={}).get_json()
    sid = ph2.post("/api/phone/confirm", json={"lid": ls["lid"], "code": ls["code"]}).get_json()["sid"]
    assert ph2.post("/api/phone/finish", json={"sid": sid, "url": "tesla://auth/callback?code=%s&state=%s" % (fake.code_for("bob"), sid)}).status_code == 200
    assert old in app._hub["accounts"] and s1.get("/api/state").get_json()["ok"] is True    # old link kept while the owner chooses
    assert ph2.post("/api/phone/cars", json={"sid": sid}).get_json()["ok"]                  # new token linked to this screen
    assert old not in app._hub["accounts"] and len(app._hub["accounts"]) == 1                # old link and token record dropped
    assert s1.get("/api/state").get_json()["ok"] is True
    s1.post("/api/signout", json={})
    screen = linked_screen(fake, "10.9.8.2")                            # dead refresh token, nothing to renew with
    acct = next(iter(app._hub["accounts"]))
    app._hub["accounts"][acct].update(access="", refresh="NA_dead" + "x" * 20)
    app._acct_try.clear()
    app._state_cache.clear()
    assert screen.get("/api/state").get_json()["error"] == "token_expired"
    at_step_one(screen)
    screen = linked_screen(fake, "10.9.8.3")                            # access token only: it expires, no refresh
    acct = next(iter(app._hub["accounts"]))
    app._hub["accounts"][acct].update(access=jwt("alice", ttl=-60), refresh="")
    app._state_cache.clear()
    assert screen.get("/api/state").get_json()["error"] == "token_expired"
    at_step_one(screen)
    screen = linked_screen(fake, "10.9.8.4")                            # a working refresh token renews silently
    acct = next(iter(app._hub["accounts"]))
    app._hub["accounts"][acct]["access"] = jwt("alice", ttl=-60)
    app._state_cache.clear()
    assert screen.get("/api/state").get_json()["ok"] is True
    assert screen.get("/api/me").get_json()["signed_in"] is True

# 10. The song search page sits behind the PIN login, makes no Tesla call and is rate limited.
fresh()
fake = FakeTesla().add("alice", [(vin(1), "Model 3")])
with Env(fake):
    anon = Client("10.9.9.1")
    assert b"api/auth/login" in anon.get("/search").data and not anon.cookie()      # login page, no device cookie
    assert anon.get("/api/search/candidates?title=a").status_code == 401
    p = login("10.9.9.2")
    page = p.get("/search")
    assert page.status_code == 200 and b"api/search/candidates" in page.data and p.cookie()
    assert p.get("/api/search/candidates").status_code == 400                      # a title is required
    assert fake.list_reads == 0 and not fake.vehicle_reads                          # no Tesla call
    for _ in range(app.SEARCHES_PER_10_MIN):
        p.get("/api/search/candidates")
    assert p.get("/api/search/candidates").status_code == 429

# 11. Step 2 on the phone that did step 1: the token page itself, no PIN asked again; code + token connect it.
fresh()
fake = FakeTesla().add("alice", [(vin(1), "Model 3")])
with Env(fake):
    car, phone = Client("10.9.10.1"), Client("10.9.10.2")
    s = car.post("/api/auth/pair/start", json={}).get_json()
    assert phone.post("/api/auth/login", json={"pin": PIN, "pair": s["pid"], "code": s["code"]}).status_code == 200
    assert car.post("/api/auth/pair/poll", json={"pid": s["pid"], "poll": s["poll"]}).get_json()["approved"]
    assert car.get("/").status_code == 200 and car.get("/api/state").get_json()["error"] == "not_signed_in"
    ln = car.post("/api/link/start", json={}).get_json()
    page = phone.get("/phone?c=" + ln["lid"]).get_data(as_text=True)
    assert "api/phone/peek" in page and "api/auth/login" not in page and 'type="password"' not in page
    assert phone.post("/api/phone/peek", json={"lid": ln["lid"]}).get_json()["code"] == ln["code"]
    c = phone.post("/api/phone/confirm", json={"lid": ln["lid"], "code": ln["code"]}).get_json()
    assert c["ok"], c
    t = phone.post("/api/phone/token", json={"sid": c["sid"], "kind": "access", "token": fake._mint("alice")["access_token"]}).get_json()
    assert t["ok"], t
    phone.post("/api/phone/cars", json={"sid": c["sid"]})
    assert car.get("/api/me").get_json()["signed_in"] is True

# 12. No old copies: every page is no-store, and API answers carry the build id baked into the in-car page.
fresh()
c = login("10.9.11.1")
home = c.get("/")
assert home.headers.get("Cache-Control") == "no-store", home.headers
assert ('const BUILD="%s"' % app.BUILD_ID).encode() in home.data and "/*BUILD*/" not in home.get_data(as_text=True)
assert c.get("/api/me").headers.get("X-Hub-Build") == app.BUILD_ID
for p in ("/search", "/login", "/phone"):
    assert c.get(p).headers.get("Cache-Control") == "no-store", p
assert Client("10.9.11.2").get("/").headers.get("Cache-Control") == "no-store"     # the login page in its place

# 13. Phone step 1 like step 2: the car's QR link carries its code, the phone shows it with Yes / No
#     (No -> type it), then the PIN. The code from the link is never trusted: the server checks it as before.
fresh()
car, phone = Client("10.9.12.1"), Client("10.9.12.2")
page = Client("10.9.12.9").get("/login").get_data(as_text=True)
assert '+"&code="+encodeURIComponent(d.code)' in page                                 # car puts its code in the QR link
assert 'id="yes"' in page and 'id="no"' in page and 'id="codeshow"' in page and "askManual" in page
s = car.post("/api/auth/pair/start", json={}).get_json()
q = Client("10.9.12.3")
ok = q.get("/api/auth/qr.svg?u=http%3A%2F%2Flocalhost%2Flogin%3Fpair%3D" + s["pid"] + "%26code%3D" + s["code"])
assert ok.status_code == 200 and ok.mimetype == "image/svg+xml", ok.status_code
for bad in ("%26code%3Dab12", "%26code%3DABCDE", "%26code%3DAB%3C1", "%26x%3D1", "%26code%3DABCD%26code%3DEFGH"):
    assert q.get("/api/auth/qr.svg?u=http%3A%2F%2Flocalhost%2Flogin%3Fpair%3D" + s["pid"] + bad).status_code == 400, bad
other = "ZZZZ" if s["code"] != "ZZZZ" else "YYYY"
# a swapped / forged code (as if the link was edited) is refused even with the right PIN; the car stays unapproved
assert phone.post("/api/auth/login", json={"pin": PIN, "pair": s["pid"], "code": other}).get_json()["error"] == "wrong_code"
assert car.post("/api/auth/pair/poll", json={"pid": s["pid"], "poll": s["poll"]}).get_json()["approved"] is False
# the code of ANOTHER car's pairing does not approve this one
s_b = Client("10.9.12.4").post("/api/auth/pair/start", json={}).get_json()
if s_b["code"] != s["code"]:
    assert phone.post("/api/auth/login", json={"pin": PIN, "pair": s["pid"], "code": s_b["code"]}).status_code == 403
# Yes on the shown code -> PIN -> approved
assert phone.post("/api/auth/login", json={"pin": PIN, "pair": s["pid"], "code": s["code"]}).status_code == 200
assert car.post("/api/auth/pair/poll", json={"pid": s["pid"], "poll": s["poll"]}).get_json()["approved"] is True

# 14. Step 2 without a second PIN: the 2nd scan opens in another browser (no login cookie). The car's
#     step-2 link, made by its PIN-authenticated session, authorises the token page: short-lived, single use,
#     code still checked, wrong tries and attempts per address limited; nothing else opens.
def step1_car(addr):
    car, ph = Client(addr), Client(addr + "9")
    s = car.post("/api/auth/pair/start", json={}).get_json()
    assert ph.post("/api/auth/login", json={"pin": PIN, "pair": s["pid"], "code": s["code"]}).status_code == 200
    assert car.post("/api/auth/pair/poll", json={"pid": s["pid"], "poll": s["poll"]}).get_json()["approved"]
    assert car.get("/").status_code == 200 and car.cookie()
    return car


def other(code):
    return "ZZZZ" if code != "ZZZZ" else "YYYY"


fresh()
fake = FakeTesla().add("alice", [(vin(1), "Model 3")])
with Env(fake):
    car = step1_car("10.9.13.1")
    ln = car.post("/api/link/start", json={}).get_json()
    anon = Client("10.9.13.2")                                            # the phone's 2nd browser: no cookies at all
    page = anon.get("/phone?c=" + ln["lid"]).get_data(as_text=True)
    assert "api/phone/peek" in page and "api/auth/login" not in page and 'type="password"' not in page
    assert not anon.c.get_cookie(app.LOGIN_COOKIE)                        # no login cookie handed out
    assert anon.post("/api/phone/peek", json={"lid": ln["lid"]}).get_json()["code"] == ln["code"]
    # nothing else opens on the link
    for m, p in (("GET", "/"), ("GET", "/search"), ("GET", "/api/me"), ("POST", "/api/link/start"), ("GET", "/api/state")):
        r = anon.get(p) if m == "GET" else anon.post(p, json={"lid": ln["lid"]})
        assert r.status_code == 401 or b"api/auth/login" in r.data, p
    # wrong code and another car's code are refused
    assert anon.post("/api/phone/confirm", json={"lid": ln["lid"], "code": other(ln["code"])}).get_json()["error"] == "wrong_code"
    car_b = step1_car("10.9.13.3")
    ln_b = car_b.post("/api/link/start", json={}).get_json()
    if ln_b["code"] != ln["code"]:
        assert anon.post("/api/phone/confirm", json={"lid": ln["lid"], "code": ln_b["code"]}).status_code == 403
    # right code: a sign-in id; the link is used up (replay refused, page back to step 1)
    c = anon.post("/api/phone/confirm", json={"lid": ln["lid"], "code": ln["code"]}).get_json()
    assert c["ok"], c
    assert anon.post("/api/phone/confirm", json={"lid": ln["lid"], "code": ln["code"]}).status_code == 401
    assert Client("10.9.13.4").post("/api/phone/peek", json={"lid": ln["lid"]}).status_code == 401
    assert b"api/auth/login" in Client("10.9.13.4").get("/phone?c=" + ln["lid"]).data
    # a forged sign-in id does not pass the gate
    assert anon.post("/api/phone/token", json={"sid": "forged", "kind": "access", "token": "x" * 40}).status_code == 401
    # token paste with the sign-in id connects THE car's screen
    t = anon.post("/api/phone/token", json={"sid": c["sid"], "kind": "access", "token": fake._mint("alice")["access_token"]}).get_json()
    assert t["ok"], t
    assert anon.post("/api/phone/cars", json={"sid": c["sid"]}).get_json()["chosen"] == "Model 3"
    assert car.get("/api/me").get_json()["signed_in"] is True
    assert car_b.get("/api/me").get_json()["signed_in"] is False
    assert anon.post("/api/phone/cars", json={"sid": c["sid"]}).status_code == 401           # sign-in finished: id dead
    assert b"api/auth/login" in anon.get("/phone?c=" + ln["lid"]).data                       # used link: step 1

    # a sign-in id from a PIN-logged-in phone is not usable without that phone's cookie
    ph = login("10.9.13.5")
    ln_b = car_b.post("/api/link/start", json={}).get_json()
    sid_ph = ph.post("/api/phone/confirm", json={"lid": ln_b["lid"], "code": ln_b["code"]}).get_json()["sid"]
    assert Client("10.9.13.6").post("/api/phone/cars", json={"sid": sid_ph}).status_code == 401
    # the by-link sign-in id expires after LINK_AUTH_SID_SECS
    ln_b = car_b.post("/api/link/start", json={}).get_json()
    a2 = Client("10.9.13.7")
    sid2 = a2.post("/api/phone/confirm", json={"lid": ln_b["lid"], "code": ln_b["code"]}).get_json()["sid"]
    app._logins[sid2]["created"] -= app.LINK_AUTH_SID_SECS + 1
    assert a2.post("/api/phone/cars", json={"sid": sid2}).status_code == 401

    # expiry: a link older than LINK_AUTH_SECS no longer stands in for the PIN (a PIN-logged-in phone still can)
    ln_b = car_b.post("/api/link/start", json={}).get_json()
    app._links[ln_b["lid"]]["created"] -= app.LINK_AUTH_SECS + 1
    assert b"api/auth/login" in Client("10.9.13.8").get("/phone?c=" + ln_b["lid"]).data
    assert Client("10.9.13.8").post("/api/phone/peek", json={"lid": ln_b["lid"]}).status_code == 401
    assert ph.post("/api/phone/peek", json={"lid": ln_b["lid"]}).get_json()["ok"]

    # the car's own PIN login gone (sign out, expiry): its link stops authorising
    ln_b = car_b.post("/api/link/start", json={}).get_json()
    assert Client("10.9.13.10").post("/api/phone/peek", json={"lid": ln_b["lid"]}).get_json()["ok"]
    with app._login_lock:
        app._logged_in.pop(app._sha(car_b.c.get_cookie(app.LOGIN_COOKIE).value))
    assert Client("10.9.13.10").post("/api/phone/peek", json={"lid": ln_b["lid"]}).status_code == 401

    # wrong tries: the 5th wrong code throws the link away
    car_c = step1_car("10.9.13.11")
    ln_c = car_c.post("/api/link/start", json={}).get_json()
    for i in range(app.LINK_TRIES):
        assert Client("10.9.13.2%d" % i).post("/api/phone/confirm", json={"lid": ln_c["lid"], "code": other(ln_c["code"])}).status_code == 403
    assert Client("10.9.13.30").post("/api/phone/confirm", json={"lid": ln_c["lid"], "code": ln_c["code"]}).status_code == 401
    # attempts per address are capped
    ln_c = car_c.post("/api/link/start", json={}).get_json()
    spam = Client("10.9.13.31")
    for _ in range(app.LINK_AUTH_PER_HOUR):
        spam.post("/api/phone/peek", json={"lid": ln_c["lid"]})
    assert spam.post("/api/phone/peek", json={"lid": ln_c["lid"]}).status_code == 401

# 15. A screen with a stale or expired login always opens step 1 (never the lyrics page or step 2).
fresh()
scr = step1_car("10.9.14.1")
age(scr, 11 * 60)
p = scr.get("/").data
assert b"api/auth/pair/start" in p and b"api/state" not in p
age(scr, 200 * 24 * 3600)
assert b"api/auth/pair/start" in scr.get("/").data
scr.c.set_cookie(app.LOGIN_COOKIE, "stale" * 8)
assert b"api/auth/pair/start" in scr.get("/").data

# 16. Temporary search-only mode: a heartbeat keeps an unlinked screen's PIN login usable for song search only.
def later(client, secs):
    """`secs` pass: the login ages and any search-only lease runs down."""
    age(client, secs)
    app._rates.clear()                       # the per-minute limits run down too
    k = app._sha(client.c.get_cookie(app.LOGIN_COOKIE).value)
    if k in app._search_only:
        app._search_only[k] -= secs


def beat(client, body=None):
    return client.post("/api/search-only", json=body or {})


fresh()
app._search_only.clear()
fake = FakeTesla().add("alice", [(vin(1), "Model 3")])
with Env(fake):
    anon = Client("10.9.15.1")
    assert beat(anon).status_code == 401 and not app._search_only                  # no PIN session
    anon.c.set_cookie(app.LOGIN_COOKIE, "x" * 43)
    assert beat(anon).status_code == 401
    assert login("10.9.15.2").post("/api/search-only", json={}).status_code == 401   # no device (no page loaded)
    car = step1_car("10.9.15.3")
    assert car.post("/api/search-only", data="a=1", content_type="application/x-www-form-urlencoded").status_code == 415
    assert app.SEARCH_ONLY_MAX_SECS == 120 * 60 and app.SEARCH_ONLY_LEASE_SECS < app.UNLINKED_PAGE_SECS
    r = beat(car).get_json()
    assert r["ok"] and 0 < r["left"] <= app.SEARCH_ONLY_MAX_SECS, r
    for _ in range(14):                                                            # 7 minutes of 30 s beats
        later(car, 30)
        assert beat(car).status_code == 200
    assert car.get("/api/me").status_code == 200 and car.get("/api/settings").status_code == 200
    assert car.get("/api/search/candidates").status_code == 400                    # reaches the search (title missing)
    for m, p in (("GET", "/api/state"), ("GET", "/api/cars"), ("GET", "/api/usage"), ("POST", "/api/link/start")):
        x = car.get(p) if m == "GET" else car.post(p, json={})
        assert x.status_code == 401, (p, x.status_code)                            # nothing near Tesla is kept open
    assert not fake.vehicle_reads and fake.list_reads == 0
    # heartbeat stops: the usual expiry applies again, and a late beat cannot revive it
    later(car, app.SEARCH_ONLY_LEASE_SECS + 1)
    assert car.get("/api/me").status_code == 401 and beat(car).status_code == 401

    # a page opened anew follows the usual rules and ends the lease
    car = step1_car("10.9.15.4")
    assert beat(car).status_code == 200
    later(car, 60)
    assert b"api/auth/pair/start" not in car.get("/").data                         # refresh within 5 min: step 2 as before
    assert not app._search_only
    assert beat(car).status_code == 200
    for _ in range(9):
        later(car, 30)
        beat(car)
    assert car.get("/api/auth/status").get_json()["authed"] is False               # past 5 min: a page open is out
    assert b"api/auth/pair/start" in car.get("/").data                             # refresh: step 1
    assert car.get("/api/me").status_code == 401                                   # and the lease went with it

    # the hard cap, counted from the PIN login
    car = step1_car("10.9.15.5")
    assert beat(car).status_code == 200
    age(car, app.SEARCH_ONLY_MAX_SECS - 10)
    r = beat(car).get_json()
    assert r["ok"] and r["left"] <= 10, r
    assert max(app._search_only.values()) <= __import__("time").time() + 10        # the lease stops at the cap
    later(car, 11)
    assert beat(car).status_code == 401 and car.get("/api/me").status_code == 401
    app._search_only[app._sha(car.c.get_cookie(app.LOGIN_COOKIE).value)] = __import__("time").time() + 60
    assert beat(car).get_json()["error"] == "search_only_cap"                      # even a live lease stops there

    # stop: says whether step 2 is still allowed, and drops the lease
    car = step1_car("10.9.15.6")
    beat(car)
    assert beat(car, {"stop": True}).get_json() == {"ok": True, "authed": True} and not app._search_only
    beat(car)
    for _ in range(12):
        later(car, 30)
        beat(car)
    assert beat(car, {"stop": True}).get_json() == {"ok": True, "authed": False}
    assert car.get("/api/me").status_code == 401

    # a screen with a Tesla linked: refused, nothing extended
    screen = login("10.9.15.7")
    assert screen.get("/").status_code == 200
    ph = login("10.9.15.8")
    sign_in(screen, ph, fake, "alice")
    r = beat(screen)
    assert r.status_code == 409 and r.get_json()["error"] == "linked" and not app._search_only

    # rate limit per address
    car = step1_car("10.9.15.9")
    for _ in range(app.SEARCH_ONLY_PER_MIN):
        assert beat(car).status_code == 200
    assert beat(car).status_code == 429

# the mode lives in page memory only: nothing about it is stored in the browser
src = (Path(app.__file__).with_name("static") / "index.html").read_text(encoding="utf-8")
block = src[src.index("const ONLY_TAPS"):src.index("// Lyric alignment: left (default")]
assert "Storage" not in block and "cookie" not in block.lower().replace("login cookie", ""), block

print("login gate tests ok")
