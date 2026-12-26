"""PIN login in front of everything: closed without a PIN, nothing answers without the login cookie
except the open routes, per-address lockout, car QR pairing, phone landing on /phone?c= before login,
and the multi-device flow unchanged after login. No network."""
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from hubtest import app, reset, Client, FakeTesla, Env, sign_in, vin  # noqa: E402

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
       ("GET", "/auth/tesla/callback?code=abcdefghijkl&state=x"),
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
assert phone.post("/api/auth/login", json={"pin": PIN, "pair": s["pid"]}).status_code == 200
assert not car.c.get_cookie(app.LOGIN_COOKIE)
assert car.post("/api/auth/pair/poll", json={"pid": s["pid"], "poll": s["poll"]}).get_json()["approved"] is True
assert car.c.get_cookie(app.LOGIN_COOKIE)
assert car.post("/api/auth/pair/poll", json={"pid": s["pid"], "poll": s["poll"]}).status_code == 403   # single use
# an already logged-in phone approves a second car without the PIN
s2 = Client("10.9.1.3").post("/api/auth/pair/start", json={}).get_json()
assert phone.post("/api/auth/pair/approve", json={"pid": s2["pid"]}).status_code == 200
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
    land = phone.get("/phone?c=" + s["lid"])                  # scanned before login: the login page
    assert b"api/auth/login" in land.data and phone.post("/api/phone/confirm", json={}).status_code == 401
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
    assert phone.post("/api/auth/login", json={"pin": PIN, "pair": s["pid"]}).status_code == 200
    assert phone.post("/api/auth/pair/info", json={"pid": s["pid"]}).get_json()["state"] == "waiting"
    assert car.post("/api/auth/pair/poll", json={"pid": s["pid"], "poll": s["poll"]}).get_json()["approved"]
    assert car.get("/").status_code == 200 and car.cookie()
    l = car.post("/api/link/start", json={}).get_json()
    assert l["lid"] == s["pid"] and l["code"] == s["code"], l          # same QR id, same code
    assert car.post("/api/link/start", json={}).get_json()["lid"] == s["pid"]   # a reload keeps it
    assert phone.post("/api/auth/pair/info", json={"pid": s["pid"]}).get_json()["state"] == "link"
    bad = phone.post("/api/phone/confirm", json={"lid": s["pid"], "code": "ZZZZ" if s["code"] != "ZZZZ" else "YYYY"})
    assert bad.status_code == 403                                      # the screen's code is still checked
    assert phone.get("/phone?c=" + s["pid"]).status_code == 200        # phone has its login cookie: real page
    c = phone.post("/api/phone/confirm", json={"lid": s["pid"], "code": s["code"]}).get_json()
    assert c["ok"], c
    sid = c["sid"]
    url = "https://auth.tesla.com/void/callback?code=%s&state=%s" % (fake.code_for("alice"), sid)
    assert phone.post("/api/phone/finish", json={"sid": sid, "url": url}).status_code == 200
    assert phone.post("/api/phone/cars", json={"sid": sid}).get_json()["chosen"] == "Model 3"
    assert car.get("/api/me").get_json()["signed_in"] is True
    # the same car loses its login cookie but keeps its Tesla: PIN straight to the lyrics, no link step
    car.c.delete_cookie(app.LOGIN_COOKIE)
    assert car.get("/api/me").status_code == 401
    s2 = car.post("/api/auth/pair/start", json={}).get_json()
    phone.post("/api/auth/pair/approve", json={"pid": s2["pid"]})
    assert car.post("/api/auth/pair/poll", json={"pid": s2["pid"], "poll": s2["poll"]}).get_json()["approved"]
    assert phone.post("/api/auth/pair/info", json={"pid": s2["pid"]}).get_json()["state"] == "linked"
    assert car.get("/api/me").get_json()["signed_in"] is True

print("login gate tests ok")
