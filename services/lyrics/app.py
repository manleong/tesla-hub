#!/usr/bin/env python3
"""Tesla "now playing" and synchronized-lyrics web page, for any number of cars at once.

Each browser is a device with its own cookie. A phone signs a device in to a Tesla account
and picks the car; that account's token, the car and the call counters belong to that device
only. The server reads the car's media state and confidence-gates matches from several lyric
providers. Tesla calls are counted and capped per device, per account and in total. Per-song
preferences stay in the browser; the global offset is stored per device on the server.
"""
import base64
import collections
import concurrent.futures
import difflib
import hashlib
import hmac
import html
import io
import json
import math
import os
import re
import secrets
import tempfile
import threading
import time
import unicodedata
import urllib.parse
import urllib.request
import urllib.error
from collections import OrderedDict
from functools import wraps
from pathlib import Path

import qrcode
import qrcode.image.svg
from flask import Flask, g, jsonify, request, Response

try:                       # trad->simp folding so 陀飛輪==陀飞轮 when matching titles/artists
    from zhconv import convert as _zhconv
except Exception:
    _zhconv = None

# ─────────────────────────────── Configuration ────────────────────────────────
# Every knob is read from the environment; the common ones are in .env.example, the rest
# keep the defaults below. Real values live in the git-ignored .env file, so nothing
# secret or host-specific is hard-coded here.
def _env(name, default=""):
    v = os.environ.get(name)
    return v if v not in (None, "") else default


# Lyric lookups: User-Agent sent to the lyric sites (LRCLIB asks for one that names the app), and the
# Musixmatch switch. Musixmatch is reached with the desktop app's unofficial guest token, not an
# official API key: set LYRICS_ENABLE_MUSIXMATCH=false to leave it out.
LYRICS_USER_AGENT = _env("LYRICS_USER_AGENT", default="tesla-hub (+https://github.com/manleong/tesla-hub)")
ENABLE_MUSIXMATCH = _env("LYRICS_ENABLE_MUSIXMATCH", default="true").strip().lower() not in ("0", "false", "no", "off")

# Optional bilibili mirror (services/bili, docs/BILIBILI.md). Empty = the menu shows a greyed-out
# "Bilibili (WIP)" item; an http(s) URL or a same-site path (/bili/) makes it a normal link.
# Anything else (javascript:, //host) is ignored, so a typo cannot put a script in the menu.
def _bili_url(raw):
    raw = (raw or "").strip()
    return raw if re.match(r"^(https?://[^\s\"'<>]+|/(?!/)[^\s\"'<>]*)$", raw, re.I) else ""


LYRICS_BILI_URL = _bili_url(_env("LYRICS_BILI_URL"))


# Tesla API (Owner API or Fleet API host). Tokens are never configured here: each phone sign-in
# stores its own account's tokens (see "Devices, accounts and the Tesla call budget").
API_HOST = _env("TESLA_API_HOST", default="https://owner-api.teslamotors.com")
# Refresh endpoint + client id: "ownerapi" on auth.tesla.com for the owner-API login; a Fleet
# API app uses fleet-auth.prd.vn.cloud.tesla.com and its own id.
TESLA_TOKEN_URL = _env("TESLA_TOKEN_URL", default="https://auth.tesla.com/oauth2/v3/token")
TESLA_CLIENT_ID = _env("TESLA_CLIENT_ID", default="ownerapi")
# Hard caps on Tesla API calls (vehicle_data and the car list). Per device: any rolling hour and the
# calendar month (UTC). Per Tesla account: the month, however many devices share it. Whole server:
# the month. Kept across restarts. Fleet API gives a $10 monthly credit = 5000 data calls at $0.002
# (every status below 500 is billed, 408 included), so the defaults leave headroom.
MAX_CALLS_PER_HOUR = int(_env("TESLA_MAX_CALLS_PER_HOUR", default="120"))
# Fleet API price per data call and the monthly credit Tesla gives (USD). Only used for the estimate and
# the default cap: TESLA_MAX_CALLS_PER_MONTH defaults to 80% of the credit, so a month stays free.
FLEET_PRICE_USD = float(_env("TESLA_FLEET_PRICE_USD", default="0.002"))
FLEET_CREDIT_USD = float(_env("TESLA_FLEET_CREDIT_USD", default="10"))
MAX_CALLS_PER_MONTH = int(_env("TESLA_MAX_CALLS_PER_MONTH",
                               default=str(int(FLEET_CREDIT_USD * 0.8 / FLEET_PRICE_USD + 1e-9))))
MAX_ACCOUNT_CALLS_PER_MONTH = int(_env("TESLA_MAX_CALLS_PER_ACCOUNT_MONTH", default="8000"))
MAX_TOTAL_CALLS_PER_MONTH = int(_env("TESLA_MAX_CALLS_TOTAL_MONTH", default="20000"))
# Optional allowlist of VINs (comma or space separated). Empty = any car may be used.
ALLOWED_VINS = frozenset(v.upper() for v in re.split(r"[,\s]+", _env("TESLA_ALLOWED_VINS")) if v)
# A text file of allowed VINs (one per line, # comments), re-read whenever it changes, so the list can be
# edited with no restart. When the file exists it is the whole list and TESLA_ALLOWED_VINS is ignored;
# a file that exists but cannot be read allows no car at all. Missing file = TESLA_ALLOWED_VINS.
ALLOWED_VINS_FILE = _env("ALLOWED_VINS_FILE", default="/config/allowed-cars.txt")
# Phone sign-in. Default: the owner-API client ("ownerapi") with PKCE; the phone pastes
# back the address Tesla's login ends on. With TESLA_CLIENT_SECRET + TESLA_REDIRECT_URI
# (your own Fleet API app) Tesla redirects to this server and nothing is pasted.
TESLA_AUTH_URL = _env("TESLA_AUTH_URL", default="https://auth.tesla.com/oauth2/v3/authorize")
TESLA_CLIENT_SECRET = _env("TESLA_CLIENT_SECRET").strip()
# The Fleet app's domain: its Allowed Origin is https://<domain>, the partner registration names it, and
# the public key must stay hosted on it. Other hosts (e.g. car.example.net) still get "Sign in with Tesla":
# Tesla returns to the domain's redirect URI, and the phone is then sent back to the host it started on.
TESLA_FLEET_DOMAIN = _env("TESLA_FLEET_DOMAIN").strip().lower()   # "" = no Fleet app
# One or more redirect URIs (comma or space separated), each registered in the Tesla app exactly as
# written. Default https://<TESLA_FLEET_DOMAIN>/lyrics/ (none without a domain). A phone uses the one on its own host if there is
# one, else the first.
TESLA_REDIRECT_URI = _env("TESLA_REDIRECT_URI",
                          default=("https://%s/lyrics/" % TESLA_FLEET_DOMAIN) if TESLA_FLEET_DOMAIN else "").strip()
TESLA_SCOPE = _env("TESLA_SCOPE")
# Accounts signed in through "Sign in with Tesla" (Fleet API) use these; pasted tokens keep API_HOST /
# TESLA_TOKEN_URL above. Region: na = North America + Asia-Pacific (Singapore), eu = Europe/Middle East/Africa.
FLEET_REGIONS = {"na": "https://fleet-api.prd.na.vn.cloud.tesla.com",
                 "eu": "https://fleet-api.prd.eu.vn.cloud.tesla.com",
                 "cn": "https://fleet-api.prd.cn.vn.cloud.tesla.cn"}
TESLA_FLEET_REGION = _env("TESLA_FLEET_REGION", default="na").strip().lower()
FLEET_API_HOST = _env("TESLA_FLEET_API_HOST", default=FLEET_REGIONS.get(TESLA_FLEET_REGION, FLEET_REGIONS["na"]))
FLEET_TOKEN_URL = _env("TESLA_FLEET_TOKEN_URL", default="https://fleet-auth.prd.vn.cloud.tesla.com/oauth2/v3/token")
# The Fleet API partner public key, served at /.well-known/appspecific/com.tesla.3p.public-key.pem.
# Only the PUBLIC key goes here; the private key stays outside the image and outside git.
TESLA_PUBLIC_KEY_FILE = _env("TESLA_PUBLIC_KEY_FILE", default="/config/tesla/com.tesla.3p.public-key.pem")
OWNER_REDIRECT_URI = "tesla://auth/callback"   # Tesla changed ownerapi from https://auth.tesla.com/void/callback

# Runtime data files (live on the mounted /data volume).
REPORTED_FILE = _env("REPORTED_FILE", default="/data/reported.json")
HUB_FILE = _env("HUB_FILE", default="/data/hub.json")        # devices, accounts, tokens, call counters
# TRUST_PROXY=1: the server sits behind exactly one reverse proxy that sets X-Forwarded-For /
# X-Forwarded-Proto (needed for per-address limits and the Secure cookie).
TRUST_PROXY = _env("TRUST_PROXY", default="0").lower() in ("1", "true", "yes", "on")
# Path the device cookie is limited to. Behind a sub-path (/lyrics/) set it to that path, so the
# cookie is not sent to the other apps on the same host.
COOKIE_PATH = _env("COOKIE_PATH", default="/")

# Optional: "wrong lyrics" reports become GitHub issues (see README). Unset = no report button.
REPORT_GITHUB_REPO = _env("REPORT_GITHUB_REPO").strip()
REPORT_GITHUB_TOKEN = _env("REPORT_GITHUB_TOKEN").strip()
REPORT_GITHUB_LABEL = _env("REPORT_GITHUB_LABEL", default="lyrics-mismatch").strip()
REPORTS_ENABLED = bool(re.fullmatch(r"[\w.-]+/[\w.-]+", REPORT_GITHUB_REPO) and REPORT_GITHUB_TOKEN)

# Web server + features.
BIND_HOST = _env("BIND_HOST", default="0.0.0.0")
BIND_PORT = int(_env("BIND_PORT", default="8475"))
TRANSLATE_TARGET_LANG = _env("TRANSLATE_TARGET_LANG", default="zh-CN")

app = Flask(__name__)

# Public-endpoint safety limits. These are deliberately well above normal song
# metadata/lyrics sizes while still bounding anonymous work and memory use.
MAX_REQUEST_BYTES = 64 * 1024
MAX_UPSTREAM_BYTES = 2 * 1024 * 1024
MAX_TITLE_CHARS = 200
MAX_ARTIST_CHARS = 200
MAX_SOURCE_CHARS = 2048
MAX_DURATION_SECONDS = 24 * 60 * 60
MAX_LRC_LINES = 300
MAX_LRC_LINE_CHARS = 1000
MAX_LRC_OUTPUT_CHARS = 100_000
MAX_TIMESTAMPS_PER_LINE = 8
MAX_TRANSLATE_LINES = 300
MAX_TRANSLATE_LINE_CHARS = 500
MAX_TRANSLATE_CHARS = 30_000
MAX_TRANSLATE_NETWORK_CALLS = 8
MAX_REPORT_NOTE_CHARS = 500
MAX_REPORTS_PER_DAY = 10
REPORT_DEDUPE_SECONDS = 24 * 60 * 60
app.config["MAX_CONTENT_LENGTH"] = MAX_REQUEST_BYTES


@app.after_request
def _security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    response.headers.setdefault("Cross-Origin-Resource-Policy", "same-origin")
    if request.path.startswith("/api/") or response.mimetype == "text/html":
        response.headers["Cache-Control"] = "no-store"     # pages too: the car's browser must not show an old copy
    if request.path.startswith("/api/"):
        response.headers["X-Hub-Build"] = BUILD_ID
    if response.mimetype == "text/html":
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self' 'unsafe-inline'; "
            "style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
            "connect-src 'self'; font-src 'self'; object-src 'none'; "
            "base-uri 'none'; frame-ancestors 'none'; form-action 'none'",
        )
    return response


class BoundedTTLCache:
    """Small thread-safe mapping with LRU eviction and TTL expiry."""

    def __init__(self, maxsize, ttl):
        self.maxsize = int(maxsize)
        self.ttl = float(ttl)
        self._data = OrderedDict()
        self._lock = threading.RLock()

    def _get(self, key):
        value, created = self._data[key]
        if time.monotonic() - created > self.ttl:
            del self._data[key]
            raise KeyError(key)
        self._data.move_to_end(key)
        return value

    def __getitem__(self, key):
        with self._lock:
            return self._get(key)

    def __setitem__(self, key, value):
        with self._lock:
            self._data[key] = (value, time.monotonic())
            self._data.move_to_end(key)
            while len(self._data) > self.maxsize:
                self._data.popitem(last=False)

    def __contains__(self, key):
        with self._lock:
            try:
                self._get(key)
                return True
            except KeyError:
                return False

    def get(self, key, default=None):
        with self._lock:
            try:
                return self._get(key)
            except KeyError:
                return default

    def clear(self):
        with self._lock:
            self._data.clear()

    def pop(self, key):
        with self._lock:
            self._data.pop(key, None)

    def __len__(self):
        with self._lock:
            for key in list(self._data):
                try:
                    self._get(key)
                except KeyError:
                    pass
            return len(self._data)

_reports_lock = threading.Lock()
_expensive_slots = threading.BoundedSemaphore(3)
# Provider work outlives the HTTP request when a faster source wins. Keep both
# running and queued work globally bounded so anonymous callers cannot create an
# unbounded number of background threads/futures.
_provider_pool = concurrent.futures.ThreadPoolExecutor(max_workers=6, thread_name_prefix="lyrics-provider")
_provider_slots = threading.BoundedSemaphore(10)
_lyrics_cache = BoundedTTLCache(512, 24 * 3600)
_candidate_usable_cache = BoundedTTLCache(2048, 6 * 3600)
STATE_TTL = float(_env("STATE_TTL", default="2.0"))
STATE_STALE_TTL = float(_env("STATE_STALE_TTL", default="30.0"))

# Test hook: each lyrics source records the candidate it actually served here (keyed by
# source name). Not read by the app; tests inspect it to catch wrong-song matches.
_PICK = {}


def _record_pick(source, title="", artist="", duration=None, sid=None, via=None):
    try:
        _PICK[source] = {"title": title or "", "artist": artist or "",
                         "duration": duration, "id": sid, "via": via}
    except Exception:
        pass


class _SameHostHTTPSRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Follow redirects only when they stay HTTPS on the original hostname."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old = urllib.parse.urlsplit(req.full_url)
        new = urllib.parse.urlsplit(urllib.parse.urljoin(req.full_url, newurl))
        if new.scheme != "https" or new.hostname != old.hostname:
            raise urllib.error.HTTPError(newurl, code, "unsafe_redirect", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_HTTP_OPENER = urllib.request.build_opener(_SameHostHTTPSRedirectHandler())


class _Spacer:
    """At most `n` calls per `window` seconds, shared by every thread. take() waits up to `wait` seconds
    for a slot and returns False when none frees up (the caller skips that call)."""

    def __init__(self, n, window):
        self.n, self.window, self.lock, self.times = n, window, threading.Lock(), collections.deque()

    def take(self, wait=2.0):
        end = time.monotonic() + wait
        while True:
            with self.lock:
                now = time.monotonic()
                while self.times and now - self.times[0] >= self.window:
                    self.times.popleft()
                if len(self.times) < self.n:
                    self.times.append(now)
                    return True
                free_at = self.times[0] + self.window
            if free_at > end:
                return False
            time.sleep(max(0.01, free_at - time.monotonic()))


# NetEase blocks bursty callers: the manual source picker and song search (the paths a person can repeat)
# keep to 5 NetEase calls per 10 s across the server. shortcut: automatic lookups (fetch_netease) are not
# spaced, so a car's song change stays fast; add them here if NetEase starts refusing this server.
_netease_spacer = _Spacer(5, 10.0)


def _netease_slot():
    if not _netease_spacer.take():
        raise RuntimeError("netease_spacing")


def _http(url, data=None, headers=None, timeout=15):
    target = urllib.parse.urlsplit(url)
    if target.scheme != "https" or not target.hostname:
        raise ValueError("https_required")
    req = urllib.request.Request(url, data=data, headers=headers or {})
    with _HTTP_OPENER.open(req, timeout=timeout) as r:
        raw = r.read(MAX_UPSTREAM_BYTES + 1)
        if len(raw) > MAX_UPSTREAM_BYTES:
            raise ValueError("upstream_response_too_large")
        return r.status, raw.decode("utf-8", "replace")


def _atomic_write_json(path, payload):
    """Write private JSON mode-0600 from the first byte, then atomically replace."""
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="." + os.path.basename(path) + ".", dir=directory)
    try:
        if hasattr(os, "fchmod"):      # POSIX only; skipped on a Windows dev box
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            fd = -1
            json.dump(payload, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        if os.name != "nt":
            dir_fd = os.open(directory, os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
    finally:
        if fd >= 0:
            os.close(fd)
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass


def song_key(title, artist):
    return (title or "").strip().lower() + "|" + (artist or "").strip().lower()


def _valid_source(source):
    """Allow known providers and opaque provider IDs, never arbitrary schemes."""
    if not isinstance(source, str) or not source or len(source) > MAX_SOURCE_CHARS:
        return False
    if source == "auto" or source in SOURCES:
        return True
    if ":" not in source:
        return False
    provider, opaque_id = source.split(":", 1)
    return (provider in {"lrclib", "netease", "kugou", "petitlyrics", "musixmatch"}
            and ".." not in opaque_id
            and bool(re.fullmatch(r"[A-Za-z0-9._~+/=:-]{1,2030}", opaque_id)))


def _song_query(include_source=False):
    title = (request.args.get("title") or "").strip()
    artist = (request.args.get("artist") or "").strip()
    raw_duration = request.args.get("duration")
    try:
        duration = float(raw_duration) if raw_duration not in (None, "") else None
    except (TypeError, ValueError):
        return None
    if (not title or len(title) > MAX_TITLE_CHARS or len(artist) > MAX_ARTIST_CHARS
            or (duration is not None and
                (not math.isfinite(duration) or duration < 0 or duration > MAX_DURATION_SECONDS))):
        return None
    if not include_source:
        return title, artist, duration
    source = (request.args.get("source") or "auto").strip()
    if not _valid_source(source):
        return None
    return title, artist, duration, source


def _limit_expensive(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        if not _expensive_slots.acquire(blocking=False):
            return jsonify({"ok": False, "error": "busy"}), 429
        try:
            return fn(*args, **kwargs)
        finally:
            _expensive_slots.release()
    return wrapped


# ---------------- Devices, accounts and the Tesla call budget ----------------
# Every browser (a car screen, a phone) is a "device" with its own long-lived cookie; only a hash
# of that cookie is stored. A device is bound to at most one Tesla account and one car. Tokens
# belong to the ACCOUNT (identified by the `sub` claim of its access token), so two devices on one
# account share one single-use refresh token instead of each keeping a copy. Nothing here is
# global: a request only ever reaches the device record its own cookie names.
# shortcut: all state is one JSON file (HUB_FILE) held in memory and rewritten whole on every change,
# fine for a few hundred devices and exactly ONE gunicorn worker (as the Dockerfile runs); move to
# sqlite before adding workers or going beyond that.
DEVICE_COOKIE = "hub_device"
DEVICE_DAYS = 400                  # browsers cap cookie life at about 400 days
UNBOUND_DEVICE_DAYS = 7            # a device that never signed in is forgotten after this
_hub_lock = threading.RLock()
_hub = None                        # {"devices": {sha256(cookie): rec}, "accounts": {id: rec}, "total": {...}}
_rt = {}                           # device -> in-memory hour/day counters (reset by a restart)
_acct_try = {}                     # account -> time of the last refresh attempt
_acct_locks = [threading.Lock() for _ in range(32)]
_state_locks = [threading.Lock() for _ in range(64)]
_state_cache = BoundedTTLCache(1024, 30.0)       # device -> {"data", "ts"}
_cars_cache = BoundedTTLCache(1024, 60.0)        # device -> car list (one Tesla call per minute at most)
_TOKEN_RE = re.compile(r"[A-Za-z0-9._~+/=-]{20,8192}")
_VIN_RE = re.compile(r"[A-Z0-9]{17}")


def _sha(s):
    return hashlib.sha256(s.encode()).hexdigest()


def _month_key():
    return time.strftime("%Y-%m", time.gmtime())


def _hub_state():
    """The in-memory store, loaded from HUB_FILE on first use. Caller holds _hub_lock."""
    global _hub
    if _hub is None:
        hub = {"devices": {}, "accounts": {}, "total": {"m": "", "used": 0}, "fleet": {"m": "", "used": 0}}
        try:
            with open(HUB_FILE, encoding="utf-8") as f:
                data = json.load(f)
            for key in hub:
                if isinstance(data.get(key), dict):
                    hub[key] = {k: v for k, v in data[key].items() if isinstance(v, dict)} if key not in ("total", "fleet") else data[key]
        except Exception:
            pass
        _hub = hub
        _purge_devices()
    return _hub


def _hub_save():
    """Caller holds _hub_lock. A failed write is logged and retried by the next change; the
    in-memory copy stays authoritative, so no live token is lost before a restart."""
    try:
        _atomic_write_json(HUB_FILE, _hub)
    except Exception:
        app.logger.error("hub state not saved")


def _hub_writable():
    """True when a file can be created and replaced next to HUB_FILE. Checked before a refresh:
    Tesla's refresh token is single use, so if the new one could not be saved it would be lost
    by the next restart and the car signed out."""
    directory = os.path.dirname(HUB_FILE) or "."
    try:
        os.makedirs(directory, mode=0o700, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".probe.", dir=directory)
        try:
            os.write(fd, b"x")
        finally:
            os.close(fd)
        os.replace(tmp, tmp + ".2")
        os.unlink(tmp + ".2")
        return True
    except Exception:
        return False


def _bound_accounts(hub):
    return {d.get("acct") for d in hub["devices"].values() if d.get("acct")}


def _drop_account(hub, acct):
    hub["accounts"].pop(acct, None)
    _acct_try.pop(acct, None)


def _purge_devices():
    """Forget devices not seen for a long time. Caller holds _hub_lock."""
    hub, now = _hub, time.time()
    for h, d in list(hub["devices"].items()):
        idle = now - d.get("seen", 0)
        if idle > DEVICE_DAYS * 86400 or (not d.get("acct") and idle > UNBOUND_DEVICE_DAYS * 86400):
            del hub["devices"][h]
            _rt.pop(h, None)
    used = _bound_accounts(hub)
    for a in [a for a in hub["accounts"] if a not in used and now - hub["accounts"][a].get("updated", 0) > 3600]:
        _drop_account(hub, a)


def _device_new():
    """(cookie value, device id), or None when the server holds the most devices it allows.
    Never evicts a device that is signed in; unsigned ones go oldest first."""
    token = secrets.token_urlsafe(32)
    with _hub_lock:
        hub = _hub_state()
        _purge_devices()
        if len(hub["devices"]) >= MAX_DEVICES:
            idle = [h for h, d in hub["devices"].items() if not d.get("acct")]
            if not idle:
                return None
            old = min(idle, key=lambda h: hub["devices"][h].get("seen", 0))
            del hub["devices"][old]
            _rt.pop(old, None)
        now = time.time()
        dev = _sha(token)
        hub["devices"][dev] = {"created": now, "seen": now, "acct": "", "vin": "", "car": "",
                               "offset": 0, "m": "", "used": 0}
        _hub_save()
    return token, dev


def _device_from_cookie():
    """The device id for this request's cookie, or None. Sets g.cookie_token when the cookie
    should be re-issued (it is renewed about once a day, so active devices never expire)."""
    token = request.cookies.get(DEVICE_COOKIE, "")
    if not token or len(token) > 200:
        return None
    dev = _sha(token)
    with _hub_lock:
        d = _hub_state()["devices"].get(dev)
        if d is None or time.time() - d.get("seen", 0) > DEVICE_DAYS * 86400:
            return None
        if time.time() - d.get("seen", 0) > 86400:
            d["seen"] = time.time()
            _hub_save()
            g.cookie_token = token
    return dev


def _device(dev):
    """A copy of the device record, or None."""
    with _hub_lock:
        d = _hub_state()["devices"].get(dev)
        return dict(d) if d else None


def _account_id(access):
    """Stable id of the Tesla account behind an access token (its JWT `sub`); a random id
    when the token carries none, so such a login is never shared with another device."""
    try:
        payload = access.split(".")[1]
        sub = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))).get("sub")
        if isinstance(sub, (str, int)) and str(sub):
            return "a" + _sha("tesla-sub:" + str(sub))[:24]
    except Exception:
        pass
    return "r" + secrets.token_hex(12)


def _jwt_exp(token):
    """Expiry (unix seconds) of a JWT access token, or None when it is not a JWT."""
    try:
        payload = token.split(".")[1]
        data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        exp = data.get("exp")
        return float(exp) if isinstance(exp, (int, float)) else None
    except Exception:
        return None


def _account_store(acct, access, refresh, fleet=None):
    """Create or update an account's tokens (an update replaces the pair every device on it uses).
    `fleet`: True = tokens from "Sign in with Tesla" (Fleet API), False = pasted; None = unchanged."""
    with _hub_lock:
        hub = _hub_state()
        if acct not in hub["accounts"]:
            _purge_devices()
            if len(hub["accounts"]) >= MAX_ACCOUNTS:
                raise RuntimeError("server_full")
            hub["accounts"][acct] = {"created": time.time(), "m": "", "used": 0}
        hub["accounts"][acct].update(access=access, refresh=refresh, updated=time.time())
        if fleet is not None:
            hub["accounts"][acct]["fleet"] = bool(fleet)
        _hub_save()


def _account_fleet(acct):
    with _hub_lock:
        a = _hub_state()["accounts"].get(acct)
        return bool(a and a.get("fleet"))


def _account_tokens(acct):
    with _hub_lock:
        a = _hub_state()["accounts"].get(acct)
        return (a.get("access") or "", a.get("refresh") or "") if a else None


def _acct_lock(acct):
    return _acct_locks[int(_sha(acct)[:8], 16) % len(_acct_locks)]


def _paste_client_id():
    """Client id for pasted tokens: with "Sign in with Tesla" on, TESLA_CLIENT_ID is that app, and pasted
    tokens (Auth app for Tesla) belong to the owner-API client."""
    return "ownerapi" if _fleet_login() else TESLA_CLIENT_ID


def _refresh_grant(refresh, fleet=False):
    """(access, refresh) Tesla issues for a refresh token. Raises on failure."""
    client = TESLA_CLIENT_ID if fleet else _paste_client_id()
    form = {"grant_type": "refresh_token", "client_id": client, "refresh_token": refresh}
    if client == "ownerapi":
        form["scope"] = "openid email offline_access"
    _, txt = _http(FLEET_TOKEN_URL if fleet else TESLA_TOKEN_URL, data=urllib.parse.urlencode(form).encode(),
                   headers={"Content-Type": "application/x-www-form-urlencoded"}, timeout=15)
    data = json.loads(txt)
    access = data.get("access_token") or ""
    if not _TOKEN_RE.fullmatch(access):
        raise RuntimeError("refresh returned no access token")
    return access, data.get("refresh_token") or refresh


def _refresh_access(acct, refresh):
    """Trade the refresh token for a new pair and store it before anything uses it. Tesla
    refresh tokens may be single use. Caller holds the account lock, so two devices on one
    account never refresh at the same time."""
    if not _hub_writable():
        app.logger.error("hub file not writable: refresh skipped so the single-use refresh token is not lost")
        raise RuntimeError("token_store_unwritable")
    _acct_try[acct] = time.time()
    fleet = _account_fleet(acct)
    if fleet:
        why = _take_fleet_call()             # a Fleet refresh counts against the monthly cap too
        if why:
            raise CallCapReached(why)
    access, new_refresh = _refresh_grant(refresh, fleet)
    _account_store(acct, access, new_refresh)
    return access


def get_access(acct, rejected=None):
    """Current access token of an account. Refreshes when it is missing, expires within 5 minutes,
    or is `rejected` (Tesla answered 401 to exactly that token; if another device already
    renewed it, the new one is returned without a second refresh)."""
    with _acct_lock(acct):
        tok = _account_tokens(acct)
        if tok is None:
            raise RuntimeError("login_required")
        access, refresh = tok
        exp = _jwt_exp(access) if access else None
        stale = not access or (exp is not None and exp - time.time() < 300) or (rejected and access == rejected)
        # At most one refresh attempt a minute, so a dead refresh token is not hammered.
        if refresh and stale and time.time() - _acct_try.get(acct, 0.0) > 60:
            try:
                access = _refresh_access(acct, refresh)
            except Exception as e:
                app.logger.error("token refresh failed")
                if not access or (exp is not None and exp <= time.time()):
                    if isinstance(e, urllib.error.HTTPError) and e.code in (400, 401, 403):
                        raise RuntimeError("login_required")       # refresh token dead: sign in again
                    raise
        if not access:
            raise RuntimeError("no Tesla access token")
        return access


# ---- call budget: per device (hour, month), per account (month), whole server (month) ----
class CallCapReached(Exception):
    def __init__(self, why="call_cap"):
        super().__init__(why)
        self.why = why


def _take_call(dev, acct):
    """Claim one Tesla API call. Returns "" or the reason it was refused ("call_cap" = this
    device's hour, "month_cap" = the device's, the account's or the server's month). Every call
    counts, answered or not: Tesla bills every status below 500. Saved before the call is made."""
    with _hub_lock:
        hub = _hub_state()
        d, a, total = hub["devices"].get(dev), hub["accounts"].get(acct), hub["total"]
        if d is None or a is None:
            return "not_signed_in"
        mk = _month_key()
        for rec in (d, a, total):
            if rec.get("m") != mk:
                rec["m"], rec["used"] = mk, 0
        if d["used"] >= MAX_CALLS_PER_MONTH or a["used"] >= MAX_ACCOUNT_CALLS_PER_MONTH \
                or total["used"] >= MAX_TOTAL_CALLS_PER_MONTH:
            return "month_cap"
        fleet = _fleet_month(hub) if a.get("fleet") else None
        if fleet is not None and fleet["used"] >= MAX_CALLS_PER_MONTH:
            return "fleet_cap"
        now, day = time.time(), time.strftime("%Y-%m-%d")
        rt = _rt.setdefault(dev, {"recent": collections.deque(), "day": "", "today": 0})
        while rt["recent"] and now - rt["recent"][0] >= 3600:
            rt["recent"].popleft()
        if len(rt["recent"]) >= MAX_CALLS_PER_HOUR:
            return "call_cap"
        if rt["day"] != day:
            rt.update(day=day, today=0)
        rt["recent"].append(now)
        rt["today"] += 1
        d["used"] += 1
        a["used"] += 1
        total["used"] += 1
        if fleet is not None:
            fleet["used"] += 1
        _hub_save()
        return ""


# Fleet API spend guard: every call the server makes for a "Sign in with Tesla" account (data reads, the
# car list, token exchange and refresh, answered or failed) counts in one server-wide counter per UTC month,
# stopped at MAX_CALLS_PER_MONTH. Tesla bills the app, not a screen, so this is the number that costs money.
# (Tesla says token calls are not billed; they are counted anyway, so the cap errs on the safe side.)
def _fleet_month(hub):
    """The current month's Fleet counter, reset at a new UTC month. Caller holds _hub_lock."""
    rec = hub.setdefault("fleet", {"m": "", "used": 0})
    if rec.get("m") != _month_key():
        rec["m"], rec["used"] = _month_key(), 0
    return rec


def _take_fleet_call():
    """Claim one Fleet call that belongs to no screen (token exchange, refresh). "" or "fleet_cap"."""
    with _hub_lock:
        rec = _fleet_month(_hub_state())
        if rec["used"] >= MAX_CALLS_PER_MONTH:
            return "fleet_cap"
        rec["used"] += 1
        _hub_save()
        return ""


def _fleet_stats():
    with _hub_lock:
        used = _fleet_month(_hub_state())["used"]
    m = _month_key()
    y, mo = int(m[:4]), int(m[5:])
    return {"month": m, "used": used, "cap": MAX_CALLS_PER_MONTH, "left": max(0, MAX_CALLS_PER_MONTH - used),
            "warn": used >= MAX_CALLS_PER_MONTH * 0.8, "stopped": used >= MAX_CALLS_PER_MONTH,
            "resets": "%04d-%02d-01" % (y + mo // 12, mo % 12 + 1),
            "est_usd": round(used * FLEET_PRICE_USD, 2), "price_usd": FLEET_PRICE_USD, "credit_usd": FLEET_CREDIT_USD}


def _call_stats(dev):
    """Counters for one device. month/month_cap are the device's own; month_left is what is left
    under the tightest of the device, account and server caps."""
    with _hub_lock:
        hub = _hub_state()
        d = hub["devices"].get(dev) or {}
        a = hub["accounts"].get(d.get("acct")) or {}
        mk = _month_key()
        used = lambda rec: rec.get("used", 0) if rec.get("m") == mk else 0
        left = min(MAX_CALLS_PER_MONTH - used(d), MAX_TOTAL_CALLS_PER_MONTH - used(hub["total"]),
                   (MAX_ACCOUNT_CALLS_PER_MONTH - used(a)) if a else MAX_ACCOUNT_CALLS_PER_MONTH)
        rt = _rt.get(dev)
        now, day = time.time(), time.strftime("%Y-%m-%d")
        out = {"today": rt["today"] if rt and rt["day"] == day else 0,
               "hour": sum(1 for t in rt["recent"] if now - t < 3600) if rt else 0,
               "cap": MAX_CALLS_PER_HOUR, "month": used(d), "month_cap": MAX_CALLS_PER_MONTH,
               "month_left": max(0, left), "fleet": bool(a.get("fleet"))}
    if out["fleet"]:                    # this screen runs on the Fleet API: the server-wide spend counter
        out["fleet_month"] = _fleet_stats()
        out["month_left"] = min(out["month_left"], out["fleet_month"]["left"])
    return out


def _tesla_get(path, access, dev, acct):
    why = _take_call(dev, acct)
    if why:
        raise CallCapReached(why)
    host = FLEET_API_HOST if _account_fleet(acct) else API_HOST
    return _http(host + path, headers={"Authorization": "Bearer " + access})


def _acct_get(dev, acct, path):
    """GET a Tesla API path as this device's account; one retry with a renewed token after a 401."""
    access = get_access(acct)
    try:
        return _tesla_get(path, access, dev, acct)
    except urllib.error.HTTPError as e:
        if e.code != 401:
            raise
        fresh = get_access(acct, rejected=access)
        if fresh == access:
            raise
        return _tesla_get(path, fresh, dev, acct)


@app.route("/api/usage")
def api_usage():
    """Tesla call counters of this device, plus the server's Fleet API month (used, cap, estimated cost).
    Costs no Tesla call."""
    return jsonify({"ok": True, "calls": _call_stats(g.device), "fleet": _fleet_stats() if _fleet_login() else None})


# ---- cars ----
_allow = {"sig": None, "vins": None, "failed": 0.0}
_allow_lock = threading.Lock()


def _allow_closed(why):
    """No car is allowed (the list file exists but is unusable). Logged at most once a minute."""
    with _allow_lock:
        _allow["sig"] = _allow["vins"] = None
        if time.time() - _allow["failed"] > 60:
            _allow["failed"] = time.time()
            app.logger.error("allowed-cars file %s: %s; NO car is allowed until it can be read", ALLOWED_VINS_FILE, why)
    return frozenset()


def _allowed_vins():
    """None = any car may be used; else the VINs allowed right now. Checked on every use, so editing
    the file takes effect at once and also stops screens already signed in with a removed car."""
    path = ALLOWED_VINS_FILE
    try:
        st = os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return ALLOWED_VINS or None
    except OSError as e:
        return _allow_closed("cannot be reached (%s)" % type(e).__name__)
    sig = (st.st_mtime_ns, st.st_size)
    with _allow_lock:
        if _allow["sig"] == sig and _allow["vins"] is not None:
            return _allow["vins"]
    try:
        with open(path, encoding="utf-8-sig") as f:
            text = f.read(65536)
    except (OSError, UnicodeDecodeError) as e:
        return _allow_closed("cannot be read (%s)" % type(e).__name__)
    vins, bad = set(), 0
    for line in text.splitlines():
        for tok in re.split(r"[,\s]+", line.split("#", 1)[0].strip().upper()):
            if tok and _VIN_RE.fullmatch(tok):
                vins.add(tok)
            elif tok:
                bad += 1
    with _allow_lock:
        _allow.update(sig=sig, vins=frozenset(vins), failed=0.0)
    app.logger.warning("allowed-cars file loaded: %d car(s)%s", len(vins), (", %d entries ignored (not a VIN)" % bad) if bad else "")
    if not vins:
        app.logger.warning("allowed-cars file %s lists no car: NO car is allowed", path)
    return frozenset(vins)


def _vin_allowed(vin):
    allowed = _allowed_vins()
    return allowed is None or vin in allowed


def _parse_cars(txt):
    """([{id, name, tail}], hidden): the cars in a Tesla vehicle list that the allowlist lets through,
    and how many it hid."""
    allowed = _allowed_vins()
    cars, hidden = [], 0
    for v in (json.loads(txt).get("response") or []):
        vin = str(v.get("vin") or "").upper() if isinstance(v, dict) else ""
        if not _VIN_RE.fullmatch(vin):
            continue
        if allowed is not None and vin not in allowed:
            hidden += 1
            continue
        cars.append({"id": vin, "name": str(v.get("display_name") or "Tesla")[:40], "tail": vin[-4:]})
    return cars, hidden


def _fetch_cars(dev, acct):
    """(cars, hidden) of the account. One Tesla call."""
    _, txt = _acct_get(dev, acct, "/api/1/vehicles")
    return _parse_cars(txt)


def _bind(dev, acct, car):
    """Bind the device to the account and car; False when the device or account no longer exists.
    An account keeps at most MAX_DEVICES_PER_ACCOUNT devices: the one unused longest is signed out."""
    with _hub_lock:
        hub = _hub_state()
        d = hub["devices"].get(dev)
        if d is None or acct not in hub["accounts"]:
            return False
        before = d.get("acct")
        d.update(acct=acct, vin=car["id"], car=car["name"])
        mine = [h for h, x in hub["devices"].items() if x.get("acct") == acct and h != dev]
        while len(mine) >= MAX_DEVICES_PER_ACCOUNT:
            old = min(mine, key=lambda h: hub["devices"][h].get("seen", 0))
            hub["devices"][old].update(acct="", vin="", car="")
            mine.remove(old)
            _state_cache.pop(old)
        if before and before != acct and before not in _bound_accounts(hub):
            _drop_account(hub, before)
        _hub_save()
    _state_cache.pop(dev)
    return True


def _unbind(dev):
    with _hub_lock:
        hub = _hub_state()
        d = hub["devices"].get(dev)
        if d is None:
            return
        acct = d.get("acct")
        d.update(acct="", vin="", car="")
        if acct and acct not in _bound_accounts(hub):
            _drop_account(hub, acct)               # the last device left: the tokens go with it
        _hub_save()
    _state_cache.pop(dev)
    _cars_cache.pop(dev)


def _drop_login():
    """Forget this browser's PIN login: its next page open starts at step 1."""
    tok = request.cookies.get(LOGIN_COOKIE, "")
    if tok and len(tok) < 200:
        with _login_lock:
            rows = _logins_loaded()
            if rows.pop(_sha(tok), None) is not None:
                try:
                    _atomic_write_json(SESSIONS_FILE, rows)
                except Exception:
                    app.logger.error("logins not saved")


def _token_dead(dev):
    """The Tesla link is no longer usable (renewal failed, or a pasted access token ran out with no refresh
    token): unlink this screen and drop its login, so the next page open starts again at step 1."""
    _unbind(dev)
    _drop_login()
    return {"ok": False, "error": "token_expired"}


def _me(dev):
    d = _device(dev) or {}
    return {"signed_in": bool(d.get("acct")), "has_car": bool(d.get("vin")), "car": d.get("car") or "",
            "tail": (d.get("vin") or "")[-4:]}


@app.route("/api/me")
def api_me():
    return jsonify({"ok": True, **_me(g.device), "bili_url": LYRICS_BILI_URL})


@app.route("/api/signout", methods=["POST"])
def api_signout():
    _, err = _json_body()
    if err:
        return err
    # Sign out: this screen's Tesla link (the account's tokens go too, but only when no other screen uses them:
    # _unbind keeps them while another device is bound), its device record, its PIN login and both cookies.
    # shortcut: Tesla documents no revoke call for these tokens (only the owner's consent page), so only our copy is deleted.
    dev = g.device
    _unbind(dev)
    with _hub_lock:
        _hub_state()["devices"].pop(dev, None)
        _hub_save()
    _rt.pop(dev, None)
    _drop_login()
    g.cookie_token = None
    resp = jsonify({"ok": True})
    for name in (LOGIN_COOKIE, DEVICE_COOKIE):
        resp.set_cookie(name, "", max_age=0, expires=0, httponly=True, samesite="Lax", secure=_is_https(), path=COOKIE_PATH)
    return resp


@app.route("/api/cars")
def api_cars():
    """The signed-in account's cars, to switch this screen to another one (one Tesla call a minute)."""
    dev = g.device
    d = _device(dev)
    if not d or not d.get("acct"):
        return jsonify({"ok": False, "error": "not_signed_in"}), 401
    cars = _cars_cache.get(dev)
    if cars is None:
        try:
            cars, hidden = _fetch_cars(dev, d["acct"])
        except CallCapReached as cap:
            return jsonify({"ok": False, "error": cap.why}), 429
        except Exception as e:
            if str(e) in ("login_required", "no Tesla access token") or (
                    isinstance(e, urllib.error.HTTPError) and e.code == 401):
                return jsonify(_token_dead(dev)), 401
            app.logger.error("vehicle list failed: %s", type(e).__name__)
            return jsonify({"ok": False, "error": "upstream_unavailable"}), 502
        if not cars:
            return jsonify({"ok": False, "error": "not_allowed" if hidden else "no_vehicle"}), 404
        _cars_cache[dev] = cars
    return jsonify({"ok": True, "cars": cars, "current": d.get("vin") or ""})


@app.route("/api/car", methods=["POST"])
def api_car():
    body, err = _json_body()
    if err:
        return err
    dev = g.device
    d = _device(dev)
    cars = _cars_cache.get(dev)
    if not d or not d.get("acct"):
        return jsonify({"ok": False, "error": "not_signed_in"}), 401
    car = next((c for c in (cars or []) if c["id"] == body.get("id")), None)
    if car is None:                       # only a car /api/cars just listed for THIS device can be chosen
        return jsonify({"ok": False, "error": "invalid_input"}), 400
    if not _vin_allowed(car["id"]):
        return jsonify({"ok": False, "error": "not_allowed"}), 403
    if not _bind(dev, d["acct"], car):
        return jsonify({"ok": False, "error": "login_expired"}), 403
    return jsonify({"ok": True, "chosen": car["name"]})


def _store_state(dev, data):
    _state_cache[dev] = {"data": data, "ts": time.time()}
    return data


def _state_reply(dev, data, status=200, **extra):
    """State answers carry the Tesla call counters; errors stay a bare {ok, error}."""
    if not data.get("ok"):
        return jsonify(data), status
    # "age": seconds since Tesla read the position, so the page can move "elapsed" up to now (slow call, cached reply)
    if "ts" in data:
        extra["age"] = round(max(0.0, time.time() - data["ts"]), 3)
    return jsonify({**data, **extra, "calls": _call_stats(dev)}), status


@app.route("/api/state")
def api_state():
    dev = g.device
    d = _device(dev) or {}
    acct, vin = d.get("acct"), d.get("vin")
    # A device that is not signed in (a car is chosen at the moment it signs in) is answered here: no Tesla call, no refresh.
    if acct and _account_tokens(acct) is None:
        return _state_reply(dev, _token_dead(dev))
    if not acct or not vin:
        return _state_reply(dev, {"ok": False, "error": "not_signed_in"})
    if not _vin_allowed(vin):                 # a car removed from the list stops here, with no Tesla call
        return _state_reply(dev, {"ok": False, "error": "not_allowed"})
    now = time.time()
    hit = _state_cache.get(dev)
    cached, age = (hit["data"], now - hit["ts"]) if hit else (None, 0.0)
    if cached is not None and age < STATE_TTL:
        return _state_reply(dev, cached)

    # Only one request per device performs the Tesla API read. Other tabs receive a recent stale
    # value, or wait on a cold start and reuse the completed result.
    lock = _state_locks[int(dev[:8], 16) % len(_state_locks)]
    if not lock.acquire(blocking=False):
        if cached is not None and age < STATE_STALE_TTL:
            return _state_reply(dev, cached)
        with lock:
            pass
        hit = _state_cache.get(dev)
        if hit is not None and time.time() - hit["ts"] < STATE_STALE_TTL:
            return _state_reply(dev, hit["data"])
        return _state_reply(dev, {"ok": False, "error": "upstream_unavailable"}, 502)

    try:
        path = f"/api/1/vehicles/{vin}/vehicle_data?endpoints=" + urllib.parse.quote("vehicle_state")
        asked = time.time()
        try:
            _, txt = _acct_get(dev, acct, path)
            answered = time.time()
        except urllib.error.HTTPError as e:
            if e.code in (408, 405):  # asleep / unavailable
                return _state_reply(dev, _store_state(dev, {"ok": True, "online": False}))
            if e.code == 401:
                return _state_reply(dev, _token_dead(dev))
            raise
        vs = (json.loads(txt).get("response") or {}).get("vehicle_state") or {}
        mi = vs.get("media_info") or {}
        return _state_reply(dev, _store_state(dev, {
            "ok": True, "online": True,
            "playing": (mi.get("media_playback_status") == "Playing"),
            "status": mi.get("media_playback_status"),
            "title": mi.get("now_playing_title") or "",
            "artist": mi.get("now_playing_artist") or "",
            "album": mi.get("now_playing_album") or "",
            "source": mi.get("now_playing_source") or "",
            "elapsed": (mi.get("now_playing_elapsed") or 0) / 1000.0,
            "duration": (mi.get("now_playing_duration") or 0) / 1000.0,
            "ts": (asked + answered) / 2,       # Tesla sampled "elapsed" somewhere inside the call
        }))
    except CallCapReached as cap:
        if cached is not None:
            return _state_reply(dev, cached, capped=True, cap_reason=cap.why)
        return _state_reply(dev, {"ok": False, "error": cap.why}, 429)
    except Exception as e:
        if str(e) == "token_store_unwritable":
            return _state_reply(dev, {"ok": False, "error": "token_store_unwritable"}, 503)
        if str(e) in ("login_required", "no Tesla access token"):
            return _state_reply(dev, _token_dead(dev))
        app.logger.error("state refresh failed: %s", type(e).__name__)   # never the token
        if cached is not None and age < STATE_STALE_TTL:
            return _state_reply(dev, cached)
        return _state_reply(dev, {"ok": False, "error": "upstream_unavailable"}, 502)
    finally:
        lock.release()


# ---------------- Who is asking: the device cookie ----------------
# Everything except the pages and routes in OPEN_PATHS needs the `hub_device` cookie, which the
# server hands out to any browser that loads "/". It identifies a device, not a person, and it
# carries no right on its own: it only reaches that device's own record.
MAX_DEVICES = int(_env("MAX_DEVICES", default="300"))
MAX_ACCOUNTS = int(_env("MAX_ACCOUNTS", default="100"))
MAX_DEVICES_PER_ACCOUNT = int(_env("MAX_DEVICES_PER_ACCOUNT", default="8"))
DEVICE_STARTS_PER_HOUR = 60            # new devices one client address may create
LINK_STARTS_PER_HOUR = 30              # QR codes one client address may start
CONFIRMS_PER_HOUR = 30                 # Tesla sign-ins one client address may start from a phone
CONFIRM_FAILS = 10                     # wrong confirm codes one client address may enter per 15 minutes

# Reachable without a device cookie: static pages, routes that need a secret (a link or a sign-in id),
# and Tesla's redirect carrying that sign-in id as `state`.
OPEN_PATHS = {"/healthz", "/phone", "/api/qr.svg", "/api/phone/confirm", "/api/phone/finish", "/api/phone/token",
              "/api/phone/cars", "/api/phone/car", "/api/phone/peek",
              "/.well-known/appspecific/com.tesla.3p.public-key.pem"}
_rates = {}            # (bucket, client address) -> deque of event times


def _client_ip():
    """Address used for the rate limits. Behind one reverse proxy (TRUST_PROXY=1) the last
    X-Forwarded-For entry, the one the proxy added, is the real client."""
    if TRUST_PROXY:
        last = request.headers.get("X-Forwarded-For", "").split(",")[-1].strip()
        if last:
            return last
    return request.remote_addr or "?"


def _is_https():
    return request.is_secure or (TRUST_PROXY and request.headers.get("X-Forwarded-Proto", "") == "https")


def _rate(bucket, limit, window, take=True):
    """True while this client address has done fewer than `limit` of `bucket` in `window` seconds;
    `take` records one more."""
    now, key = time.time(), (bucket, _client_ip())
    q = _rates.setdefault(key, collections.deque())
    while q and now - q[0] >= window:
        q.popleft()
    if len(_rates) > 5000:
        for k in [k for k, v in _rates.items() if not v or now - v[-1] > 3600]:
            del _rates[k]
    if len(q) >= limit:
        return False
    if take:
        q.append(now)
    return True


def _json_body():
    """(body, None) for a JSON object, else (None, error response). Requiring JSON keeps a
    cross-site HTML form from changing anything."""
    if not request.is_json:
        return None, (jsonify({"ok": False, "error": "json_required"}), 415)
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return None, (jsonify({"ok": False, "error": "invalid_input"}), 400)
    return body, None


# ---------------- PIN login in front of everything ----------------
# Without the `hub_login` cookie only the routes in GATE_OPEN answer. The car shows a QR code that a
# phone approves with the PIN (or the phone is already logged in), or someone types the PIN on the
# screen. The cookie lasts LOGIN_DAYS. A wrong PIN is counted per client address, so a stranger
# locks only himself out. Behind this gate the multi-device logic (hub_device cookie) is unchanged.
# No PIN set = closed. LYRICS_LOGIN=off only when your own proxy already logs people in.
TOKEN_PAGE_PIN = _env("TOKEN_PAGE_PIN")
LOGIN_REQUIRED = _env("LYRICS_LOGIN", default="on").lower() not in ("off", "0", "false", "no")
SESSIONS_FILE = _env("SESSIONS_FILE", default="/data/sessions.json")
LOGIN_COOKIE = "hub_login"
LOGIN_DAYS = 180                # a browser whose device has a Tesla linked
# A login on a device with NO Tesla linked is short: it only has to last through step 2 (connect the Tesla).
# The car screen's login lasts 5 minutes for page opens and requests alike: after that, with no Tesla linked,
# the screen is back at step 1. The phone, which goes on to step 2 (copying a token), keeps 30 minutes.
UNLINKED_PAGE_SECS = 5 * 60
UNLINKED_PHONE_PAGE_SECS = 30 * 60
UNLINKED_API_SECS = 30 * 60
# Temporary search-only mode (car screen, step 2, no Tesla): while the open page sends a heartbeat, its login
# may go on calling the song search routes past UNLINKED_PAGE_SECS. It is a short lease held in memory only:
# page opens never use it (and end it), so a refresh or a new visit follows the usual rules, and the usual
# expiry applies again SEARCH_ONLY_LEASE_SECS after the last heartbeat. Hard cap counted from the PIN login.
SEARCH_ONLY_MAX_SECS = int(_env("LYRICS_SEARCH_ONLY_MAX_MINUTES", default="120")) * 60
SEARCH_ONLY_LEASE_SECS = 90
SEARCH_ONLY_BEAT_SECS = 30
SEARCH_ONLY_PER_MIN = 12
_SEARCH_ONLY_PATHS = {"/api/search-only", "/api/search/candidates", "/api/search/lyrics", "/api/candidates",
                      "/api/lyrics", "/api/settings", "/api/me", "/api/report"}   # nothing that reaches Tesla
_search_only = {}                # sha256(login cookie) -> lease end


def _unlinked_secs(rec, page=False):
    """How long login `rec` lasts while its device has no Tesla linked."""
    if not rec.get("phone"):
        return UNLINKED_PAGE_SECS
    return UNLINKED_PHONE_PAGE_SECS if page else UNLINKED_API_SECS
PAGE_PATHS = ("/", "/index.html", "/phone", "/search")
MAX_LOGINS = 50
PAIR_TTL = 10 * 60
PAIR_MAX_PENDING = 10
PAIR_STARTS_PER_HOUR = 30
PIN_FAILS = 5                    # wrong PINs per address per 15 minutes
GATE_OPEN = {"/healthz", "/login", "/api/auth/status", "/api/auth/pair/start", "/api/auth/pair/poll",
             "/api/auth/login", "/api/auth/qr.svg", "/.well-known/appspecific/com.tesla.3p.public-key.pem"}
_login_lock = threading.Lock()
_logged_in = None                # sha256(cookie) -> {"created": ts}; loaded from SESSIONS_FILE on first use
_pairs = {}                      # pairing id -> {"poll", "created", "approved", "used", "code", "linked"}
LOGIN_HTML = (Path(__file__).with_name("static") / "login.html").read_text(encoding="utf-8")
_NO_STORE = {"Cache-Control": "no-store"}


def _pin_enabled():
    return len(TOKEN_PAGE_PIN) >= 6


def _sha(s):
    return hashlib.sha256(s.encode()).hexdigest()


def _logins_loaded():
    """Caller holds _login_lock."""
    global _logged_in
    if _logged_in is None:
        _logged_in = {}
        try:
            with open(SESSIONS_FILE, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                _logged_in = {k: v for k, v in data.items()
                              if isinstance(v, dict) and isinstance(v.get("created"), (int, float))}
        except Exception:
            pass
    return _logged_in


def _login_create(phone=False):
    token = secrets.token_urlsafe(32)
    with _login_lock:
        rows = _logins_loaded()
        now = time.time()
        for k in [k for k, v in rows.items() if now - v["created"] > LOGIN_DAYS * 86400]:
            del rows[k]
        while len(rows) >= MAX_LOGINS:
            del rows[min(rows, key=lambda k: rows[k]["created"])]
        rows[_sha(token)] = {"created": now, "phone": bool(phone)}
        try:
            _atomic_write_json(SESSIONS_FILE, rows)
        except Exception:
            app.logger.error("logins not saved")        # still valid until a restart
    return token


def _device_linked():
    """Does this browser's device have a Tesla linked? Read-only: no cookie is renewed or created."""
    token = request.cookies.get(DEVICE_COOKIE, "")
    if not token or len(token) > 200:
        return False
    d = _device(_sha(token))
    return bool(d and d.get("acct"))


def _is_logged_in(page=None):
    """`page`: is this a page open (shorter limit for a device with no Tesla)? Default: this request."""
    if page is None:
        page = request.method == "GET" and request.path in PAGE_PATHS
    key = "logged_in_page" if page else "logged_in"
    if key not in g:
        tok = request.cookies.get(LOGIN_COOKIE, "")
        ok = False
        if tok and len(tok) < 200:
            with _login_lock:
                rec = _logins_loaded().get(_sha(tok))
            age = time.time() - rec["created"] if rec else None
            ok = rec is not None and age <= LOGIN_DAYS * 86400
            if ok and not _device_linked():
                ok = age <= _unlinked_secs(rec, page) or (
                    not page and request.path in _SEARCH_ONLY_PATHS and _search_only.get(_sha(tok), 0) > time.time())
        setattr(g, key, ok)
    return g.get(key)


# "Sign in with Tesla" (Fleet API) returns to the registered redirect URI, which is the app root
# (https://car.example.com/lyrics/): GET /?code=..&state=.. (or ?error=..&state=..). Handled here, before
# the PIN gate and the device cookie, because the phone may have no cookie (step-2 link). `state` must be a
# pending sign-in that started a Fleet redirect and has not been used; the code is exchanged once with its
# PKCE verifier and the client secret. Then the phone goes on to the car pick with a one-time `back` ticket
# that lets exactly one GET /phone through the gate (the page's own calls are authorised by the sign-in id).
# A phone that started on another host (car.example.net) is sent back there: its sign-in id is in that
# host's sessionStorage, and its cookies (if any) are per host.
_CALLBACK_FAIL = {
    "login_expired": ("This sign-in has expired or was already used. Scan the QR code on the car screen again.",
                      "此次登录已过期或已被使用，请重新扫描车机屏幕上的二维码。"),
    "login_failed": ("Tesla declined the sign-in. Scan the QR code on the car screen and try again.",
                     "Tesla 拒绝了此次登录，请重新扫描车机屏幕上的二维码后重试。"),
    "cancelled": ("Sign-in was cancelled on Tesla's page. Nothing was connected.",
                  "已在 Tesla 页面取消登录，未连接任何内容。"),
    "tesla_error": ("Tesla returned an error. Nothing was connected. If Tesla said the redirect_uri is not "
                    "registered, the Tesla developer portal (Allowed Redirect URI) must hold exactly: {uri}",
                    "Tesla 返回错误，未连接任何内容。如果 Tesla 提示 redirect_uri 未注册，请在 Tesla 开发者门户"
                    "（Allowed Redirect URI）填写完全一致的网址：{uri}"),
    "fleet_cap": ("The monthly Tesla request limit has been reached. Try again next month.",
                  "已达到本月 Tesla 请求上限，请下月再试。"),
    "server_full": ("The server cannot add another account.", "服务器无法再添加账号。"),
}


def _callback_fail(why):
    en, zh = _CALLBACK_FAIL.get(why, _CALLBACK_FAIL["login_failed"])
    if why == "tesla_error":       # e.g. a redirect mismatch: name the exact value the portal must hold
        en, zh = en.format(uri=_fleet_redirect()), zh.format(uri=_fleet_redirect())
    return Response("%s\n\n%s\n" % (en, zh), 400, mimetype="text/plain", headers=_NO_STORE)


@app.before_request
def _fleet_callback():
    if not (request.method == "GET" and request.path == "/" and "state" in request.args
            and ("code" in request.args or "error" in request.args) and _fleet_login()):
        return None
    if not _rate("callback", CONFIRMS_PER_HOUR, 3600):
        return _callback_fail("login_failed")
    sid = request.args.get("state", "")
    with _pend_lock:
        pending = _login_get(sid)
        fleet = bool(pending and pending.get("redirect") and not pending.get("exchanged"))
    if not fleet:
        _rate("confirm_fail", CONFIRM_FAILS, 900)          # a forged or replayed state counts as a wrong code
        return _callback_fail("login_expired")
    code = request.args.get("code", "")
    if "error" in request.args or not re.fullmatch(r"[A-Za-z0-9._~-]{10,2048}", code):
        with _pend_lock:
            if pending is _login_get(sid):
                pending["exchanged"] = True
        err = request.args.get("error")
        return _callback_fail("login_failed" if err is None else "cancelled" if err == "access_denied" else "tesla_error")
    failed = _login_finish_code(sid, code)
    if failed:
        return _callback_fail(failed)
    ticket = secrets.token_urlsafe(18)
    with _pend_lock:
        live = _login_get(sid)
        if live is not None:
            live["back"] = _sha(ticket)
    resp = Response("", 302, headers=_NO_STORE)
    home = pending.get("home") or ""
    if home and home != _request_host():
        # The phone started on another host (car screen on car.example.net): back to the same app path
        # there. `home` was stored at confirm time, so this request cannot steer it.
        # rstrip + "/": a redirect URI without the final slash (/lyrics) must still give /lyrics/phone.
        resp.headers["Location"] = "https://%s%s/phone?back=%s" % (
            home, urllib.parse.urlsplit(pending["redirect"]).path.rstrip("/"), ticket)
    else:
        resp.headers["Location"] = "phone?back=" + ticket  # relative: /lyrics/ -> /lyrics/phone
    return resp


def _back_ticket_ok():
    """GET /phone?back=<ticket> right after a Fleet callback: one use, within LINK_AUTH_SID_SECS."""
    ticket = request.args.get("back", "")
    if request.method != "GET" or request.path != "/phone" or not ticket or len(ticket) > 64:
        return False
    h = _sha(ticket)
    with _pend_lock:
        _expire_pending()
        for p in _logins.values():
            if p.get("back") and hmac.compare_digest(p["back"], h):
                p["back"] = ""
                return time.time() - p["created"] <= LINK_AUTH_SID_SECS
    return False


@app.before_request
def _login_gate():
    """First level: registered before the device cookie check, so nothing behind it is reached."""
    if not LOGIN_REQUIRED or request.path in GATE_OPEN:
        return None
    if not _pin_enabled():
        return Response("Closed: set TOKEN_PAGE_PIN (6 or more characters) on the server to open it.",
                        503, mimetype="text/plain", headers=_NO_STORE)
    if request.method == "GET" and request.path in PAGE_PATHS:     # a page opened anew ends search-only mode
        _search_only.pop(_sha(request.cookies.get(LOGIN_COOKIE, "")), None)
    if _is_logged_in():
        return None
    if _step2_link_gate() or _back_ticket_ok():
        return None
    if request.method == "GET" and request.path in PAGE_PATHS:
        return Response(LOGIN_HTML, mimetype="text/html", headers=_NO_STORE)   # same address, so ?c= survives
    return jsonify({"ok": False, "error": "login_required"}), 401


# Step 2 without a second PIN. The car's step-2 link was made by a screen that passed the PIN (the
# gate checked its login cookie at /api/link/start), so for a short time the link itself lets a phone
# WITHOUT a login cookie (e.g. the 2nd scan opened in another browser) reach the token page:
# - only /phone?c=<lid>, /api/phone/peek and /api/phone/confirm with that lid;
# - only while the link is younger than LINK_AUTH_SECS and the car's own PIN login is still valid
#   (sign out or an expired login ends it);
# - single use: the first right code at /api/phone/confirm uses it up; wrong codes count on the link
#   (LINK_TRIES) and per address (CONFIRM_FAILS), and attempts per address are capped (LINK_AUTH_PER_HOUR);
# - the sign-in id confirm returns then authorises /api/phone/token|cars|car|finish for LINK_AUTH_SID_SECS.
# It gives the phone no login cookie and no other page or route.
LINK_AUTH_SECS = 5 * 60
LINK_AUTH_SID_SECS = 15 * 60
LINK_AUTH_PER_HOUR = 30
_LINK_AUTH_PATHS = {"/phone", "/api/phone/peek", "/api/phone/confirm"}
_SID_AUTH_PATHS = {"/api/phone/token", "/api/phone/cars", "/api/phone/car", "/api/phone/finish"}


def _link_authorises(lid):
    """Can step-2 link `lid` stand in for the phone's PIN login right now?"""
    if not isinstance(lid, str) or not lid or len(lid) > 64:
        return False
    with _pend_lock:
        _expire_pending()
        link = _links.get(lid)
        link = dict(link) if link else None
    if (link is None or link.get("auth_used") or not link.get("login")
            or time.time() - link["created"] > LINK_AUTH_SECS):
        return False
    with _login_lock:
        rec = _logins_loaded().get(link["login"])
    if rec is None:
        return False
    age = time.time() - rec["created"]
    d = _device(link["dev"])
    if d is None:
        return False
    return age <= LOGIN_DAYS * 86400 and (age <= _unlinked_secs(rec) or bool(d.get("acct")))


def _step2_link_gate():
    """True when this request may pass the PIN gate on a step-2 link (see above)."""
    path = request.path
    if path in _LINK_AUTH_PATHS:
        if path == "/phone":
            if request.method != "GET":
                return False
            lid = request.args.get("c")
        else:
            if request.method != "POST":
                return False
            body = request.get_json(silent=True)
            lid = body.get("lid") if isinstance(body, dict) else None
        if not lid:
            return False
        if not _rate("link_auth", LINK_AUTH_PER_HOUR, 3600):
            return False
        if not _link_authorises(lid):
            _rate("confirm_fail", CONFIRM_FAILS, 900)          # a dead or forged link counts as a wrong code
            return False
        g.link_auth = lid
        return True
    if path in _SID_AUTH_PATHS and request.method == "POST":
        body = request.get_json(silent=True)
        sid = body.get("sid") if isinstance(body, dict) else None
        if not isinstance(sid, str):
            return False
        with _pend_lock:
            pending = _login_get(sid)
            return bool(pending and pending.get("by_link")
                        and time.time() - pending["created"] <= LINK_AUTH_SID_SECS)
    return False


@app.after_request
def _issue_login_cookie(response):
    if g.get("issue_login"):
        token = _login_create(phone=g.get("login_phone", False))
        response.set_cookie(LOGIN_COOKIE, token, max_age=LOGIN_DAYS * 86400, httponly=True,
                            samesite="Lax", secure=_is_https(), path=COOKIE_PATH)
    return response


PAIR_TRIES = 5


def _pair_code_ok(pair, code):
    """Step 1: the phone must type the 4-letter code shown on the car. Wrong codes are counted on the
    pairing; the fifth throws it away. Caller holds _login_lock."""
    code = str(code or "").strip().upper()
    if hmac.compare_digest(code.encode(), pair["code"].encode()):
        return True
    pair["tries"] = pair.get("tries", 0) + 1
    if pair["tries"] >= PAIR_TRIES:
        pair["created"] = 0           # expired at the next _pair_get
    return False


def _pair_get(pid):
    """Pending pairing `pid`, expired ones dropped. Caller holds _login_lock."""
    now = time.time()
    for k in [k for k, v in _pairs.items() if now - v["created"] > PAIR_TTL]:
        del _pairs[k]
    return _pairs.get(pid) if isinstance(pid, str) else None


@app.route("/login")
def login_page():
    return Response(LOGIN_HTML, mimetype="text/html", headers=_NO_STORE)


@app.route("/api/auth/status")
def api_auth_status():
    return jsonify({"ok": True, "enabled": _pin_enabled(), "authed": not LOGIN_REQUIRED or _is_logged_in(page=True)})


@app.route("/api/auth/pair/start", methods=["POST"])
def api_pair_start():
    """The car asks for a pairing id to show as a QR code; `poll` is its private secret."""
    if not _pin_enabled():
        return jsonify({"ok": False, "error": "login_disabled"}), 503
    if not _rate("pair_start", PAIR_STARTS_PER_HOUR, 3600):
        return jsonify({"ok": False, "error": "too_many_attempts"}), 429
    with _login_lock:
        _pair_get("")
        while len(_pairs) >= PAIR_MAX_PENDING:
            del _pairs[min(_pairs, key=lambda k: _pairs[k]["created"])]
        pid, poll = secrets.token_urlsafe(6), secrets.token_urlsafe(32)
        code = "".join(secrets.choice(_CODE_CHARS) for _ in range(4))
        _pairs[pid] = {"poll": _sha(poll), "created": time.time(), "approved": False, "used": False,
                       "code": code, "linked": False, "tries": 0}
    return jsonify({"ok": True, "pid": pid, "poll": poll, "code": code, "ttl": PAIR_TTL})


@app.route("/api/auth/pair/approve", methods=["POST"])
def api_pair_approve():
    """A phone that is already logged in approves a pairing id (the gate has checked its cookie)."""
    body, err = _json_body()
    if err:
        return err
    with _login_lock:
        pair = _pair_get(body.get("pid"))
        if pair is None:
            return jsonify({"ok": False, "error": "login_expired"}), 403
        if not _pair_code_ok(pair, body.get("code")):
            return jsonify({"ok": False, "error": "wrong_code"}), 403
        pair["approved"] = True
    return jsonify({"ok": True})


@app.route("/api/auth/pair/poll", methods=["POST"])
def api_pair_poll():
    body, err = _json_body()
    if err:
        return err
    with _login_lock:
        pair = _pair_get(body.get("pid"))
        secret = body.get("poll")
        if (pair is None or pair["used"] or not isinstance(secret, str)
                or not hmac.compare_digest(pair["poll"], _sha(secret))):
            return jsonify({"ok": False, "error": "login_expired"}), 403
        if not pair["approved"]:
            return jsonify({"ok": True, "approved": False})
        pair["used"] = True
    dev = _device_from_cookie()
    if dev and _me(dev).get("signed_in"):       # this screen already has its Tesla: PIN straight to the lyrics
        with _login_lock:
            pair["linked"] = True
    g.issue_login = True
    return jsonify({"ok": True, "approved": True})


@app.route("/api/auth/pair/info", methods=["POST"])
def api_pair_info():
    """For the phone after its PIN: has the car reached its Tesla link step (`link`), does it already
    have its Tesla (`linked`), or is it still loading (`waiting`)? Needs the login cookie."""
    body, err = _json_body()
    if err:
        return err
    pid = body.get("pid")
    with _login_lock:
        pair = _pair_get(pid)
    with _pend_lock:
        live = isinstance(pid, str) and pid in _links
    state = "linked" if pair and pair["linked"] else "link" if live else "waiting" if pair else "gone"
    return jsonify({"ok": True, "state": state})


@app.route("/api/auth/login", methods=["POST"])
def api_auth_login():
    """PIN to a login cookie (phone, PC or the car's keyboard). With `pair`, it also approves that
    car's QR code."""
    if not _pin_enabled():
        return jsonify({"ok": False, "error": "login_disabled"}), 503
    body, err = _json_body()
    if err:
        return err
    if not _rate("pin_fail", PIN_FAILS, 900, take=False):
        return jsonify({"ok": False, "error": "too_many_attempts"}), 429
    pin = body.get("pin")
    if not isinstance(pin, str) or not hmac.compare_digest(pin.encode(), TOKEN_PAGE_PIN.encode()):
        _rate("pin_fail", PIN_FAILS, 900)
        return jsonify({"ok": False, "error": "wrong_pin"}), 403
    pid = body.get("pair")
    if pid:
        with _login_lock:
            pair = _pair_get(pid)
            if pair is None:
                return jsonify({"ok": False, "error": "login_expired"}), 403
            if not _pair_code_ok(pair, body.get("code")):
                return jsonify({"ok": False, "error": "wrong_code"}), 403
            pair["approved"] = True
    g.issue_login = True
    g.login_phone = bool(pid or body.get("phone"))      # the phone goes on to step 2, so it keeps a longer first window
    return jsonify({"ok": True})


@app.route("/api/search-only", methods=["POST"])
def api_search_only():
    """Heartbeat of the temporary search-only mode; {"stop": true} ends it. The PIN gate has already
    checked the login, and the device cookie is required. No Tesla call."""
    body, err = _json_body()
    if err:
        return err
    if not LOGIN_REQUIRED:                        # no PIN login, so nothing expires
        return jsonify({"ok": True, "authed": True, "left": SEARCH_ONLY_MAX_SECS})
    if not _rate("search_only", SEARCH_ONLY_PER_MIN, 60):
        return jsonify({"ok": False, "error": "too_many_attempts"}), 429
    key = _sha(request.cookies.get(LOGIN_COOKIE, ""))
    with _login_lock:
        rec = _logins_loaded().get(key)
    now = time.time()
    for k in [k for k, until in _search_only.items() if until <= now]:
        _search_only.pop(k, None)
    if rec is None:
        return jsonify({"ok": False, "error": "login_required"}), 401
    if body.get("stop") is True:
        _search_only.pop(key, None)
        authed = _device_linked() or now - rec["created"] <= _unlinked_secs(rec, page=True)
        return jsonify({"ok": True, "authed": authed})
    if _device_linked():                          # only a screen still at step 2
        _search_only.pop(key, None)
        return jsonify({"ok": False, "error": "linked"}), 409
    left = rec["created"] + SEARCH_ONLY_MAX_SECS - now
    if left <= 0:
        _search_only.pop(key, None)
        return jsonify({"ok": False, "error": "search_only_cap"}), 403
    _search_only[key] = now + min(left, SEARCH_ONLY_LEASE_SECS)
    return jsonify({"ok": True, "left": int(left), "every": SEARCH_ONLY_BEAT_SECS})


@app.route("/api/auth/qr.svg")
def api_auth_qr():
    """QR of this server's /login?pair=<id>&code=<car code> address, drawn locally, for the car's login screen.
    The code in the link is only shown on the phone for a Yes/No match; the login still checks it."""
    return _qr_response("/login", r"pair=[A-Za-z0-9_-]{6,40}(&code=[A-Z2-9]{4})?")


@app.before_request
def _need_device():
    if request.path in OPEN_PATHS or request.path == "/login" or request.path.startswith("/api/auth/"):
        return None
    dev = _device_from_cookie()
    if dev:
        g.device = dev
        return None
    if request.path in ("/", "/search") and request.method == "GET":       # the page hands a new browser its cookie
        if not _rate("device", DEVICE_STARTS_PER_HOUR, 3600):
            return Response("Too many new devices from this address. Try again later.", 429, mimetype="text/plain")
        made = _device_new()
        if made is None:
            return Response("This server is full. Try again later.", 503, mimetype="text/plain")
        g.cookie_token, g.device = made
        return None
    return jsonify({"ok": False, "error": "no_device"}), 401


@app.after_request
def _issue_device_cookie(response):
    token = g.get("cookie_token")
    if token:
        response.set_cookie(DEVICE_COOKIE, token, max_age=DEVICE_DAYS * 86400, httponly=True,
                            samesite="Lax", secure=_is_https(), path=COOKIE_PATH)
    return response


# ---------------- Phone sign-in: car QR -> phone -> Tesla login -> this device only ----------------
# The car screen shows a QR code (a secret link id) and, next to it, a 4-character code that is NOT
# in the QR. The phone must type that code before it gets a Tesla login for THAT screen. So a link
# sent to a stranger cannot bind the stranger's Tesla account to your screen, or yours to theirs,
# unless the stranger can read the code off the screen too. Tesla's own page takes the password.
LINK_TTL = 30 * 60
LINK_MAX_PENDING = 200
LINK_TRIES = 5                  # wrong codes before a link is thrown away
LOGIN_TTL = 30 * 60
LOGIN_MAX_PENDING = 50
_CODE_CHARS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"      # no 0/O/1/I
_pend_lock = threading.Lock()
_links = {}           # link id -> {"dev", "code", "created", "tries"}
_dev_link = {}        # device -> its current link id
_logins = {}          # sid -> {"dev", "verifier", "created", "acct", "cars"}


def _fleet_login():
    return bool(TESLA_CLIENT_SECRET and TESLA_REDIRECT_URI and TESLA_CLIENT_ID != "ownerapi")


def _request_host():
    if TRUST_PROXY:
        fwd = request.headers.get("X-Forwarded-Host", "").split(",")[-1].strip()
        if fwd:
            return fwd.lower()
    return request.host.lower()


def _fleet_redirect():
    """The registered redirect URI for this request: the one on this host if there is one, else the first
    (e.g. a phone on car.example.net signs in through https://car.example.com/lyrics/). "" = Fleet off."""
    if not _fleet_login():
        return ""
    uris = [u for u in re.split(r"[,\s]+", TESLA_REDIRECT_URI) if urllib.parse.urlsplit(u).scheme == "https"]
    host = _request_host()
    return next((u for u in uris if urllib.parse.urlsplit(u).netloc.lower() == host), uris[0] if uris else "")


def _phone_home():
    """The host the phone is on, kept with its sign-in so the callback (on the redirect URI's host) can send
    it back there: its sign-in id is in that host's sessionStorage. "" if the Host header looks odd."""
    host = _request_host()
    return host if re.fullmatch(r"[a-z0-9.-]{1,253}(:[0-9]{1,5})?", host) else ""


def _expire_pending():
    """Drop expired links and sign-ins. Caller holds _pend_lock."""
    now = time.time()
    for k in [k for k, v in _links.items() if now - v["created"] > LINK_TTL]:
        _dev_link.pop(_links.pop(k)["dev"], None)
    for k in [k for k, v in _logins.items() if now - v["created"] > LOGIN_TTL]:
        del _logins[k]


def _login_get(sid):
    """The pending sign-in `sid`, or None. Caller holds _pend_lock."""
    _expire_pending()
    return _logins.get(sid) if isinstance(sid, str) else None


@app.route("/api/link/start", methods=["POST"])
def api_link_start():
    """The car screen asks for a QR link and the code to show beside it."""
    _, err = _json_body()
    if err:
        return err
    if not _rate("link", LINK_STARTS_PER_HOUR, 3600):
        return jsonify({"ok": False, "error": "too_many_attempts"}), 429
    dev = g.device
    lid, code = secrets.token_urlsafe(9), "".join(secrets.choice(_CODE_CHARS) for _ in range(4))
    tok = request.cookies.get(LOGIN_COOKIE, "")
    login = _sha(tok) if LOGIN_REQUIRED and tok and _is_logged_in() else ""     # the car's PIN login (step-2 link auth)
    with _pend_lock:
        _expire_pending()
        old = _dev_link.pop(dev, None)
        _links.pop(old, None)
        while len(_links) >= LINK_MAX_PENDING:
            gone = min(_links, key=lambda k: _links[k]["created"])
            _dev_link.pop(_links.pop(gone)["dev"], None)
        _links[lid] = {"dev": dev, "code": code, "created": time.time(), "tries": 0, "login": login,
                       "auth_used": False}
        _dev_link[dev] = lid
    return jsonify({"ok": True, "lid": lid, "code": code, "ttl": LINK_TTL})


def _pkce_pair():
    verifier = secrets.token_urlsafe(64)[:86]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return verifier, challenge


@app.route("/api/phone/confirm", methods=["POST"])
def api_phone_confirm():
    """The phone types the screen's code; the answer is the Tesla login address for that screen."""
    body, err = _json_body()
    if err:
        return err
    if not _rate("confirm_fail", CONFIRM_FAILS, 900, take=False) or not _rate("confirm", CONFIRMS_PER_HOUR, 3600):
        return jsonify({"ok": False, "error": "too_many_attempts"}), 429
    lid, code = body.get("lid"), str(body.get("code") or "").strip().upper()
    verifier, challenge = _pkce_pair()
    sid = secrets.token_urlsafe(24)
    with _pend_lock:
        _expire_pending()
        link = _links.get(lid) if isinstance(lid, str) else None
        if link is None:
            _rate("confirm_fail", CONFIRM_FAILS, 900)           # guessing link ids counts as a wrong code
            return jsonify({"ok": False, "error": "login_expired"}), 403
        if not hmac.compare_digest(code.encode(), link["code"].encode()):
            link["tries"] += 1
            if link["tries"] >= LINK_TRIES:
                _dev_link.pop(_links.pop(lid)["dev"], None)
            _rate("confirm_fail", CONFIRM_FAILS, 900)
            return jsonify({"ok": False, "error": "wrong_code"}), 403
        by_link = g.get("link_auth") == lid
        if by_link and link.get("auth_used"):                 # replay of a used step-2 link
            return jsonify({"ok": False, "error": "login_required"}), 401
        if _device(link["dev"]) is None:
            return jsonify({"ok": False, "error": "login_expired"}), 403
        if by_link:
            link["auth_used"] = True
        while len(_logins) >= LOGIN_MAX_PENDING:
            del _logins[min(_logins, key=lambda k: _logins[k]["created"])]
        redirect = _fleet_redirect()          # "" = owner-API paste mode (no Fleet, or not on this host)
        _logins[sid] = {"dev": link["dev"], "verifier": verifier, "created": time.time(), "acct": "", "cars": None,
                        "by_link": by_link, "redirect": redirect, "home": _phone_home() if redirect else ""}
    scope = TESLA_SCOPE or ("openid vehicle_device_data offline_access" if redirect
                            else "openid email offline_access")
    q = {"client_id": TESLA_CLIENT_ID if redirect else _paste_client_id(),
         "redirect_uri": redirect or OWNER_REDIRECT_URI, "response_type": "code",
         "scope": scope, "state": sid, "code_challenge": challenge, "code_challenge_method": "S256",
         "locale": "en-US", "prompt": "login"}
    return jsonify({"ok": True, "sid": sid, "mode": "redirect" if redirect else "paste",
                    "url": TESLA_AUTH_URL + "?" + urllib.parse.urlencode(q)})


@app.route("/api/phone/peek", methods=["POST"])
def api_phone_peek():
    """Step 2 on the phone: show the car's code so the owner can check it matches the screen. Only a phone
    that passed the PIN gets here (the gate checks the login cookie), and it still needs the link id from the QR."""
    body, err = _json_body()
    if err:
        return err
    if not _rate("confirm_fail", CONFIRM_FAILS, 900, take=False) or not _rate("peek", CONFIRMS_PER_HOUR, 3600):
        return jsonify({"ok": False, "error": "too_many_attempts"}), 429
    lid = body.get("lid")
    with _pend_lock:
        _expire_pending()
        link = _links.get(lid) if isinstance(lid, str) else None
        code = link["code"] if link else None
    if code is None:
        _rate("confirm_fail", CONFIRM_FAILS, 900)
        return jsonify({"ok": False, "error": "login_expired"}), 403
    return jsonify({"ok": True, "code": code})


def _login_exchange(code, verifier, redirect=""):
    """Trade an authorization code for tokens. `redirect`: the Fleet redirect URI the sign-in started
    with ("" = owner-API paste mode). Raises on failure."""
    form = {"grant_type": "authorization_code", "client_id": TESLA_CLIENT_ID if redirect else _paste_client_id(),
            "code": code, "redirect_uri": redirect or OWNER_REDIRECT_URI, "code_verifier": verifier}
    if redirect:
        form["client_secret"] = TESLA_CLIENT_SECRET
        form["audience"] = FLEET_API_HOST
    _, txt = _http(FLEET_TOKEN_URL if redirect else TESLA_TOKEN_URL, data=urllib.parse.urlencode(form).encode(),
                   headers={"Content-Type": "application/x-www-form-urlencoded"}, timeout=15)
    data = json.loads(txt)
    access, refresh = data.get("access_token") or "", data.get("refresh_token") or ""
    if not _TOKEN_RE.fullmatch(access) or not _TOKEN_RE.fullmatch(refresh):
        raise RuntimeError("login returned no tokens")
    return access, refresh


def _login_finish_code(sid, code):
    """Exchange `code` for pending sign-in `sid` and store the tokens on the account at once:
    Tesla invalidates the account's older refresh token as soon as a new one exists, so every
    device already on this account must get the new pair now, not when a car is picked.
    Returns an error name or None."""
    with _pend_lock:
        pending = _login_get(sid)
        if not pending or pending.get("exchanged"):
            return "login_expired"            # unknown state, or a replayed Fleet callback
        verifier, redirect = pending["verifier"], pending.get("redirect") or ""
        if redirect:
            pending["exchanged"] = True       # Fleet: one callback per sign-in (paste mode may retry)
    if redirect and _take_fleet_call():
        return "fleet_cap"
    try:
        access, refresh = _login_exchange(code, verifier, redirect)
        acct = _account_id(access)
        with _acct_lock(acct):
            _account_store(acct, access, refresh, fleet=bool(redirect))
    except RuntimeError as e:
        if str(e) == "server_full":
            return "server_full"
        app.logger.error("login exchange failed: %s", type(e).__name__)
        return "login_failed"
    except Exception as e:
        app.logger.error("login exchange failed: %s", type(e).__name__)   # never the code or tokens
        return "login_failed"
    with _pend_lock:
        pending = _login_get(sid)
        if pending:
            pending.update(acct=acct, cars=None)
    if pending:
        _cars_cache.pop(pending["dev"])
    return None


def _code_from_paste(text, sid):
    """The `code` out of the address Tesla's login ended on (or a bare code). None if the
    text is not that, or carries a `state` of some other login."""
    text = (text or "").strip()
    if len(text) > 4096:
        return None
    if "code=" in text:
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(text).query)
        code = (q.get("code") or [""])[0]
        state = (q.get("state") or [sid])[0]
        if state != sid:
            return None
    else:
        code = text
    return code if re.fullmatch(r"[A-Za-z0-9._~-]{10,2048}", code) else None


_LOGIN_ERR_STATUS = {"login_failed": 502, "server_full": 503}


@app.route("/api/phone/finish", methods=["POST"])
def api_phone_finish():
    """Owner-API mode: the phone pastes the address Tesla's login ended on."""
    body, err = _json_body()
    if err:
        return err
    sid = body.get("sid")
    with _pend_lock:
        known = _login_get(sid) is not None
    if not known:
        return jsonify({"ok": False, "error": "login_expired"}), 403
    code = _code_from_paste(body.get("url"), sid)
    if not code:
        return jsonify({"ok": False, "error": "invalid_input"}), 400
    failed = _login_finish_code(sid, code)
    if failed:
        return jsonify({"ok": False, "error": failed}), _LOGIN_ERR_STATUS.get(failed, 403)
    return jsonify({"ok": True})


def _pending_account(sid):
    """(pending sign-in, error response) for a sign-in that has its tokens."""
    with _pend_lock:
        pending = _login_get(sid)
        pending = dict(pending) if pending else None
    if pending is None or not pending["acct"] or _account_tokens(pending["acct"]) is None:
        return None, (jsonify({"ok": False, "error": "login_expired"}), 403)
    return pending, None


def _finish_binding(sid, pending, car):
    if not _vin_allowed(car["id"]):
        return jsonify({"ok": False, "error": "not_allowed"}), 403
    if not _bind(pending["dev"], pending["acct"], car):
        return jsonify({"ok": False, "error": "login_expired"}), 403
    with _pend_lock:
        _logins.pop(sid, None)
        for lid in [k for k, v in _links.items() if v["dev"] == pending["dev"]]:
            del _links[lid]
        _dev_link.pop(pending["dev"], None)
    return jsonify({"ok": True, "chosen": car["name"]})


@app.route("/api/phone/token", methods=["POST"])
def api_phone_token():
    """Second way in, for when Tesla's own login does not work: the phone pastes an access token
    (about 8 hours; renewed only if this account already has a refresh token here) or a refresh
    token (renewed by the server). Needs a sign-in id, so the screen's code was typed first. The
    account is taken from the token only after Tesla has accepted it: a made-up token that merely
    names someone else's account is refused by Tesla and never reaches the store."""
    body, err = _json_body()
    if err:
        return err
    sid, kind = body.get("sid"), body.get("kind")
    token = "".join(str(body.get("token") or "").split())
    if kind not in ("access", "refresh") or not _TOKEN_RE.fullmatch(token):
        return jsonify({"ok": False, "error": "invalid_input"}), 400
    if not _rate("token", 30, 3600):
        return jsonify({"ok": False, "error": "too_many_attempts"}), 429
    with _pend_lock:
        pending = _login_get(sid)
        dev = pending["dev"] if pending else None
    if dev is None:
        return jsonify({"ok": False, "error": "login_expired"}), 403
    cars = None
    try:
        if kind == "refresh":
            if not _hub_writable():
                return jsonify({"ok": False, "error": "token_store_unwritable"}), 503
            access, refresh = _refresh_grant(token)           # a rejected token fails here
        else:
            access, refresh = token, ""
            _, txt = _http(API_HOST + "/api/1/vehicles", headers={"Authorization": "Bearer " + access})
            cars, hidden = _parse_cars(txt)                    # Tesla accepted it
            if not cars:
                return jsonify({"ok": False, "error": "not_allowed" if hidden else "no_vehicle"}), 404
        acct = _account_id(access)
        with _acct_lock(acct):
            old = _account_tokens(acct)
            if not refresh and old:
                refresh = old[1]                               # never wipe a refresh token other screens rely on
            _account_store(acct, access, refresh)
    except RuntimeError as e:
        if str(e) == "server_full":
            return jsonify({"ok": False, "error": "server_full"}), 503
        return jsonify({"ok": False, "error": "invalid_token"}), 400
    except Exception as e:
        app.logger.error("token paste failed (%s): %s", kind, type(e).__name__)      # never the token
        if isinstance(e, urllib.error.HTTPError) and e.code in (400, 401, 403):
            return jsonify({"ok": False, "error": "invalid_token"}), 400
        return jsonify({"ok": False, "error": "upstream_unavailable"}), 502
    if cars is not None:
        _take_call(dev, acct)                                  # the check above was one Tesla call
    with _pend_lock:
        live = _login_get(sid)
        if live is not None:
            live.update(acct=acct, cars=cars)
    _cars_cache.pop(dev)
    return jsonify({"ok": True})


@app.route("/api/phone/cars", methods=["POST"])
def api_phone_cars():
    """After sign-in: the account's cars. A single car is chosen at once; with several the
    phone picks the one this screen is in through /api/phone/car."""
    body, err = _json_body()
    if err:
        return err
    sid = body.get("sid")
    pending, err = _pending_account(sid)
    if err:
        return err
    cars = pending["cars"]
    if cars is None:
        try:
            cars, hidden = _fetch_cars(pending["dev"], pending["acct"])
        except CallCapReached as cap:
            return jsonify({"ok": False, "error": cap.why}), 429
        except Exception as e:
            app.logger.error("vehicle list failed: %s", type(e).__name__)
            return jsonify({"ok": False, "error": "upstream_unavailable"}), 502
        if not cars:
            return jsonify({"ok": False, "error": "not_allowed" if hidden else "no_vehicle"}), 404
        with _pend_lock:
            live = _login_get(sid)
            if live is not None:
                live["cars"] = cars
    if len(cars) == 1:
        return _finish_binding(sid, pending, cars[0])
    return jsonify({"ok": True, "chosen": None, "cars": cars})


@app.route("/api/phone/car", methods=["POST"])
def api_phone_car():
    body, err = _json_body()
    if err:
        return err
    sid = body.get("sid")
    pending, err = _pending_account(sid)
    if err:
        return err
    car = next((c for c in (pending["cars"] or []) if c["id"] == body.get("id")), None)
    if car is None:
        return jsonify({"ok": False, "error": "invalid_input"}), 400
    return _finish_binding(sid, pending, car)


@app.route("/.well-known/appspecific/com.tesla.3p.public-key.pem")
def tesla_public_key():
    """The Fleet API partner PUBLIC key (Tesla fetches it from the domain root, so the reverse proxy must
    send this path here). Only a PEM public key is served; anything else in the file is refused."""
    try:
        pem = Path(TESLA_PUBLIC_KEY_FILE).read_text(encoding="ascii")
    except (OSError, UnicodeDecodeError):
        return Response("not found\n", 404, mimetype="text/plain")
    if not re.fullmatch(r"\s*-----BEGIN PUBLIC KEY-----\s+[A-Za-z0-9+/=\s]{40,400}-----END PUBLIC KEY-----\s*", pem):
        app.logger.error("TESLA_PUBLIC_KEY_FILE is not a PEM public key; not served")
        return Response("not found\n", 404, mimetype="text/plain")
    return Response(pem.strip() + "\n", mimetype="application/x-pem-file")


@app.route("/phone")
def phone_page():
    page = PHONE_HTML.replace("/*FLEET*/false", "true" if _fleet_redirect() else "false")
    return Response(page, mimetype="text/html", headers={"Cache-Control": "no-store"})


def _qr_response(suffix, query_re):
    """QR code of an address of this server, made locally. The page sends its own URL so a path prefix
    added by a reverse proxy is kept; only an http(s) .../<suffix>?<query> URL is drawn."""
    if not _rate("qr", 120, 3600):
        return jsonify({"ok": False, "error": "too_many_attempts"}), 429
    url = (request.args.get("u") or "").strip()
    parts = urllib.parse.urlsplit(url)
    hosts = {request.host, request.headers.get("X-Forwarded-Host", "").split(",")[-1].strip()} if TRUST_PROXY else {request.host}
    if (len(url) > 300 or parts.scheme not in ("http", "https") or parts.netloc not in hosts
            or not parts.path.endswith(suffix) or parts.fragment
            or (parts.query and not re.fullmatch(query_re, parts.query))):
        return jsonify({"ok": False, "error": "invalid_input"}), 400
    out = io.BytesIO()
    qrcode.make(url, image_factory=qrcode.image.svg.SvgPathImage, box_size=8, border=2).save(out)
    return Response(out.getvalue(), mimetype="image/svg+xml")


@app.route("/api/qr.svg")
def qr_svg():
    return _qr_response("/phone", r"c=[A-Za-z0-9_-]{6,40}")



# ---------------- Lyrics providers and matching ----------------
_TS = re.compile(r"\[(\d+):(\d{1,2})(?:[.:](\d{1,3}))?\]")
_META = re.compile(r"^\[[a-zA-Z]+:")
_CJK = re.compile(r"[\u4e00-\u9fff]{2,}")
# Production credit lines (CN / TW / JP / EN) that some sources put inside the LRC \u2014
# matched as "<role>:<value>"/"<role>\uff1a<value>" so real lyrics aren't dropped.
_CREDIT = re.compile(
    r"^\s*[^:\uff1a\n]{0,8}?(\u4f5c\s*[\u8bcd\u8a5e]|\u4f5c\s*\u66f2|[\u7f16\u7de8]\s*\u66f2|\u586b\s*[\u8bcd\u8a5e]|[\u8c31\u8b5c]\s*\u66f2|[\u5236\u88fd]\s*\u4f5c(\u4eba)?|[\u76d1\u76e3]\s*[\u5236\u88fd]|\u51fa\u54c1|[\u53d1\u767c]\s*\u884c|"
    r"\u4f01[\u5212\u5283]|[\u7edf\u7d71]\s*[\u7b79\u7c4c]|\u914d\s*\u5531|\u548c\s*[\u58f0\u8072]|\u5408\s*[\u58f0\u8072]|\u6df7\s*\u97f3|\u6bcd\s*[\u5e26\u5e36]|[\u5f55\u9304]\s*\u97f3|\u6f14\s*\u594f|"
    r"\u5409\u4ed6|[\u8d1d\u8c9d]\u65af|\u9f13|[\u952e\u9375]\u76d8|[\u94a2\u92fc]\u7434|\u63d0\u7434|[\u957f\u9577]\u7b1b|\u8428\u514b\u65af|\u85a9\u514b\u65af|[\u7f16\u7de8]\u7a0b|[\u7f16\u7de8]\u8f91|[\u5f55\u9304]\u5236|\u5c01\u9762|[\u76d1\u76e3]\u5531|[\u89c6\u8996][\u89c9\u89ba]|\u7f8e[\u672f\u8853]|[\u8425\u71df][\u9500\u92b7]|\u63a8[\u5e7f\u5ee3]|\u5ba3[\u4f20\u50b3]|\u539f\u5531|\u6f14\u5531|\u6587\u6848|[\u7ecf\u7d93][\u7eaa\u7d00]|\u7248[\u6743\u6b0a]|\u51fa\u7248|[\u534f\u5354]\u529b|\u52a9\u7406|\u5de5\u7a0b|[\u540e\u5f8c]\u671f|[\u91c7\u63a1][\u6837\u6a23]|\u5408\u6210|[\u9e23\u9cf4][\u8c22\u8b1d]|\u7b56[\u5212\u5283]|[\u603b\u7e3d][\u76d1\u76e3]|[\u7f29\u7e2e]\u6df7|\u914d\u5668|\u548c\u97f3|[\u5f26\u7ba1][\u4e50\u6a02]|\u5f26[\u4e50\u6a02]|\u6b4c|\u5504|[\u8bcd\u8a5e]|\u66f2|"
    r"produc(ed|er|ers|tion)|a\s*&\s*r|engineer(ing|ed)?|artwork|written|composed|arranged|mix(ed|ing)|master(ed|ing)|record(ed|ing)?|studio|"
    r"lyric(s|ist)?|compos(er|ed)|vocal|guitar|bass|drums|piano|violin|cello|viola|keyboards?|strings|flute|sax|programm(ed|ing)|OP|SP|ISRC)[^:\uff1a\n]{0,10}[:\uff1a]", re.I)
_BAD_ALIAS = {"原唱", "钢琴", "钢琴曲", "纯音乐", "华语", "流行", "合辑", "音乐", "经典", "热门", "翻唱", "伴奏"}


def parse_lrc(text):
    """Parse a bounded LRC payload; reject amplification-shaped input entirely."""
    out = []
    output_chars = 0
    for line in (text or "").splitlines():
        if len(line) > MAX_LRC_LINE_CHARS:
            return []
        stamps = _TS.findall(line)
        if not stamps:
            continue
        if len(stamps) > MAX_TIMESTAMPS_PER_LINE or len(out) + len(stamps) > MAX_LRC_LINES:
            return []
        body = _TS.sub("", line).strip()
        if _META.match(line) and not body:
            continue
        if _CREDIT.match(body):
            continue
        if re.match(r"^.+\s+-\s+.+$", body) and int(stamps[0][0]) == 0:
            continue
        output_chars += len(body) * len(stamps)
        if output_chars > MAX_LRC_OUTPUT_CHARS:
            return []
        for mm, ss, fr in stamps:
            frac = float("0." + fr) if fr else 0.0
            timestamp = round(int(mm) * 60 + int(ss) + frac, 2)
            if timestamp <= MAX_DURATION_SECONDS:
                out.append([timestamp, body])
    out.sort(key=lambda x: x[0])
    return out


def usable_lyrics(lines):
    return len([txt for _, txt in (lines or []) if (txt or "").strip() and txt != "♪"]) >= 4


def make_approx_lrc(lines, duration=None):
    clean = []
    total_chars = 0
    for value in lines:
        value = re.sub(r"\s+", " ", value or "").strip()
        if not value or len(value) > MAX_LRC_LINE_CHARS:
            continue
        if len(clean) >= MAX_LRC_LINES or total_chars + len(value) > MAX_LRC_OUTPUT_CHARS:
            break
        clean.append(value)
        total_chars += len(value)
    if not clean:
        return None
    dur = float(duration or max(90, len(clean) * 5))
    start = 2.0
    step = max(2.2, (dur - 6.0) / max(len(clean), 1))
    out = []
    for i, line in enumerate(clean):
        t = start + i * step
        out.append(f"[{int(t // 60):02d}:{t % 60:05.2f}]{line}")
    return "\n".join(out)


def _t2s(s):
    if not s or not _zhconv:
        return s or ""
    try:
        return _zhconv(s, "zh-cn")
    except Exception:
        return s


# Katakana -> romaji, so a romanized Apple artist name can match the native
# katakana form on NetEase. Approximate but sufficient for candidate matching.
_KATA = {
    'ア':'a','イ':'i','ウ':'u','エ':'e','オ':'o','カ':'ka','キ':'ki','ク':'ku','ケ':'ke','コ':'ko',
    'サ':'sa','シ':'shi','ス':'su','セ':'se','ソ':'so','タ':'ta','チ':'chi','ツ':'tsu','テ':'te','ト':'to',
    'ナ':'na','ニ':'ni','ヌ':'nu','ネ':'ne','ノ':'no','ハ':'ha','ヒ':'hi','フ':'fu','ヘ':'he','ホ':'ho',
    'マ':'ma','ミ':'mi','ム':'mu','メ':'me','モ':'mo','ヤ':'ya','ユ':'yu','ヨ':'yo',
    'ラ':'ra','リ':'ri','ル':'ru','レ':'re','ロ':'ro','ワ':'wa','ヲ':'wo','ン':'n',
    'ガ':'ga','ギ':'gi','グ':'gu','ゲ':'ge','ゴ':'go','ザ':'za','ジ':'ji','ズ':'zu','ゼ':'ze','ゾ':'zo',
    'ダ':'da','ヂ':'ji','ヅ':'zu','デ':'de','ド':'do','バ':'ba','ビ':'bi','ブ':'bu','ベ':'be','ボ':'bo',
    'パ':'pa','ピ':'pi','プ':'pu','ペ':'pe','ポ':'po','ヴ':'vu',
    'ァ':'a','ィ':'i','ゥ':'u','ェ':'e','ォ':'o','ッ':'','ー':'',
}
_YOUON = {'ャ':'ya','ュ':'yu','ョ':'yo'}


def _kana_romaji(s):
    out = []
    for ch in s or "":
        if ch in _YOUON and out and out[-1].endswith('i') and len(out[-1]) > 1:
            out[-1] = out[-1][:-1] + _YOUON[ch]      # キ+ャ -> kya
        elif ch in _KATA:
            out.append(_KATA[ch])
        elif ch.isalnum():
            out.append(ch.lower())
    return ''.join(out)


_HANGUL = re.compile(r"[\u1100-\u11ff\u3130-\u318f\uac00-\ud7af]")
_NATIVE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\u1100-\u11ff\u3130-\u318f\uac00-\ud7af]")


def has_native(s):
    """Any CJK ideograph, kana or hangul: text a Latin-only search would not match."""
    return bool(_NATIVE.search(s or ""))


def _fold(s):
    """Lower-case, full/half-width folded, katakana as hiragana, Traditional as Simplified."""
    s = unicodedata.normalize("NFKC", s or "").lower()
    return _t2s(_kata_to_hira(s))


def _norm_title(s):
    return re.sub(r"[^a-z0-9\u3040-\u309f\u3400-\u9fff\u1100-\u11ff\u3130-\u318f\uac00-\ud7af]+", "", _fold(s))


# Revised Romanization of Hangul, with the common sound changes (liaison, final-sound
# neutralisation, nasalisation, l/n). Approximate: it is used to compare names and to show
# a reading, not as a dictionary.
_RR_L = ["g", "kk", "n", "d", "tt", "r", "m", "b", "pp", "s", "ss", "", "j", "jj", "ch", "k", "t", "p", "h"]
_RR_V = ["a", "ae", "ya", "yae", "eo", "e", "yeo", "ye", "o", "wa", "wae", "oe", "yo", "u", "wo", "we", "wi",
         "yu", "eu", "ui", "i"]
_RR_T = ["", "k", "k", "k", "n", "n", "n", "t", "l", "k", "m", "l", "l", "l", "p", "l", "m", "p", "p", "t", "t",
         "ng", "t", "t", "k", "t", "p", "t"]
_RR_T_CARRY = {1: 0, 2: 1, 4: 2, 7: 3, 8: 5, 16: 6, 17: 7, 19: 9, 20: 10, 22: 12, 23: 14, 24: 15, 25: 16,
               26: 17, 27: 18}     # final jamo index -> the initial index it becomes before a vowel (ㅇ)


def hangul_rr(s):
    out, syl = [], []
    for ch in unicodedata.normalize("NFC", s or ""):
        o = ord(ch) - 0xAC00
        syl.append((o // 588, (o % 588) // 28, o % 28) if 0 <= o < 11172 else ch)
    for i, a in enumerate(syl):
        if isinstance(a, str):
            out.append(a)
            continue
        lead, vowel, tail = a
        prev = syl[i - 1] if i and not isinstance(syl[i - 1], str) else None
        nxt = syl[i + 1] if i + 1 < len(syl) and not isinstance(syl[i + 1], str) else None
        if prev and prev[2] in _RR_T_CARRY and lead == 11 and prev[2] != 21:
            lead = _RR_T_CARRY[prev[2]]          # liaison: 한국어 -> han-gu-geo
        if prev and prev[2] == 8 and lead == 2:
            lead = 5                              # l+n -> ll
        if prev and prev[2] in (1, 7, 17) and lead in (2, 6):
            pass                                  # nasalisation is applied on the final below
        final = _RR_T[tail]
        if nxt and tail:
            nl = nxt[0]
            if nl == 11 and tail != 21 and tail in _RR_T_CARRY:
                final = ""                        # the final moves to the next syllable
            elif final in ("k", "t", "p") and nl in (2, 6):
                final = {"k": "ng", "t": "n", "p": "m"}[final]
            elif final == "n" and nl == 5:
                final = "l"
            elif final == "l" and nl == 2:
                final = "l"
        out.append(_RR_L[lead] + _RR_V[vowel] + final)
    return "".join(out)


def _jp_words(s):
    """[(surface, hiragana reading, is_particle, joins_previous)] for Japanese text; [] without fugashi."""
    if not _tagger or not s:
        return []
    with _furi_lock:
        words = list(_tagger(s))
    out = []
    for w in words:
        if not w.surface:
            continue
        kana = getattr(w.feature, "kana", None)
        read = _kata_to_hira(kana) if kana and _KANJI.search(w.surface) else _kata_to_hira(w.surface)
        pos1, pos2 = getattr(w.feature, "pos1", ""), getattr(w.feature, "pos2", "")
        out.append((w.surface, read, pos1 == "助詞",
                    pos1 in ("助動詞", "接尾辞") or pos2 in ("接続助詞", "非自立可能")))
    return out


_HEP = dict(zip(
    "あいうえおかきくけこさしすせそたちつてとなにぬねのはひふへほまみむめもやゆよらりるれろわをんがぎぐげござじずぜぞだぢづでどばびぶべぼぱぴぷぺぽゔぁぃぅぇぉゎ",
    ("a i u e o ka ki ku ke ko sa shi su se so ta chi tsu te to na ni nu ne no ha hi fu he ho ma mi mu me mo "
     "ya yu yo ra ri ru re ro wa o n ga gi gu ge go za ji zu ze zo da ji zu de do ba bi bu be bo "
     "pa pi pu pe po vu a i u e o wa").split()))
_SMALL_Y = {"ゃ": "a", "ゅ": "u", "ょ": "o"}
_SMALL_V = {"ぁ": "a", "ぃ": "i", "ぅ": "u", "ぇ": "e", "ぉ": "o"}
_Y_BASE = {"き": "ky", "し": "sh", "ち": "ch", "に": "ny", "ひ": "hy", "み": "my", "り": "ry", "ぎ": "gy",
           "じ": "j", "ぢ": "j", "び": "by", "ぴ": "py"}
_V_BASE = {"ふ": "f", "て": "t", "で": "d", "う": "w", "し": "sh", "じ": "j", "ち": "ch", "ゔ": "v"}


def kana_to_romaji(hira):
    """Hepburn-style romaji (no macrons: long vowels are written out) from hiragana/katakana."""
    s = _kata_to_hira(hira or "")
    out, i, double = [], 0, False
    while i < len(s):
        ch, nx = s[i], s[i + 1] if i + 1 < len(s) else ""
        step = 1
        if ch == "っ":
            double = True
            i += 1
            continue
        if ch == "ー":
            m = re.search(r"[aiueo]$", "".join(out))
            piece = m.group(0) if m else ""
        elif ch in _Y_BASE and nx in _SMALL_Y:
            base = _Y_BASE[ch]
            piece, step = (base + _SMALL_Y[nx]) if base[-1] != "y" else (base + _SMALL_Y[nx]), 2
        elif ch in _V_BASE and nx in _SMALL_V:
            piece, step = _V_BASE[ch] + _SMALL_V[nx], 2
        elif ch == "ん":
            piece = "n" + ("'" if nx and nx in "あいうえおやゆよ" else "")
        else:
            piece = _HEP.get(ch, ch)
        if double and piece and piece[0].isalpha() and piece[0] not in "aiueo":
            piece = ("t" if piece.startswith("ch") else piece[0]) + piece
        double = False
        out.append(piece)
        i += step
    return "".join(out)


_PARTICLE = {"は": "wa", "へ": "e", "を": "o"}


def romanize_japanese(text):
    """Word-spaced romaji of one Japanese line; Latin, digits and punctuation pass through."""
    segs = []                       # [text, is_kana_reading]; tokens that cannot stand alone are glued on
    for surf, read, particle, joins in _jp_words(text):
        if particle and surf in _PARTICLE:
            segs.append([_PARTICLE[surf], False])
        elif has_kana(read) or _KANJI.search(read):
            glue = segs and segs[-1][1] and (joins or read[0] in "ゃゅょぁぃぅぇぉゎっー"
                                             or segs[-1][0].endswith("っ"))
            if glue:
                segs[-1][0] += read
            else:
                segs.append([read, True])
        else:
            segs.append([surf, False])
    out = [kana_to_romaji(s) if kana else s for s, kana in segs]
    return re.sub(r"\s+", " ", " ".join(out)).strip()


def romanize_korean(text):
    """Revised Romanization of the hangul in a line; other characters are kept."""
    return re.sub(r"[\u1100-\u11ff\u3130-\u318f\uac00-\ud7af]+", lambda m: hangul_rr(m.group(0)), text or "")


def _latin_form(s):
    """Letters-and-digits Latin form of a name in any script, for cross-script comparison
    ('白日' ~ 'hakujitsu', '봄날' ~ 'bomnal'). Chinese-only text gets a Japanese reading
    that matches nothing Latin, which is harmless."""
    s = unicodedata.normalize("NFKC", s or "")
    if _HANGUL.search(s):
        s = hangul_rr(s)
    elif has_kana(s) or _KANJI.search(s):
        s = romanize_japanese(s) or s
    s = s.lower()
    for a, b in (("ou", "o"), ("oo", "o"), ("uu", "u"), ("shi", "si"), ("chi", "ti"), ("tsu", "tu"),
                 ("fu", "hu"), ("ji", "zi"), ("sh", "s"), ("ch", "c")):
        s = s.replace(a, b)
    return re.sub(r"[^a-z0-9]+", "", s)


def cross_script_match(a, b):
    """True when two names are one word in two scripts (one Latin/romanized, the other
    kana, kanji or hangul), by fuzzy match of their Latin forms."""
    if has_native(a) == has_native(b):
        return False        # same script: the normal comparison covers it
    la, lb = _latin_form(a), _latin_form(b)
    if min(len(la), len(lb)) < 4:
        return la == lb and len(la) >= 2
    return la == lb or difflib.SequenceMatcher(None, la, lb).ratio() >= 0.8


def title_matches(want, got):
    w = _norm_title(want)
    g = _norm_title(got)
    if not w or not g:
        return False
    if w == g:
        return True
    # LRCLIB sometimes prefixes track numbers, e.g. "04.紅".
    return len(w) <= 2 and g.endswith(w) and re.fullmatch(r"\d+" + re.escape(w), g)


def fetch_lrclib(title, artist, duration):
    headers = {"User-Agent": LYRICS_USER_AGENT}
    artists = artist_query_aliases(artist)
    for a in artists:
        if duration:
            q = urllib.parse.urlencode({"track_name": title, "artist_name": a, "duration": int(duration)})
            try:
                _, txt = _http("https://lrclib.net/api/get?" + q, headers=headers, timeout=7)
                obj = json.loads(txt)
                sy = obj.get("syncedLyrics")
                if sy:
                    _record_pick("lrclib", obj.get("trackName") or title, obj.get("artistName") or a,
                                 obj.get("duration") or duration, obj.get("id"), via="exact")
                    return sy
            except Exception:
                pass
    for a in artists:
        try:
            _, txt = _http("https://lrclib.net/api/search?" +
                           urllib.parse.urlencode({"q": f"{title} {a}".strip()}), headers=headers, timeout=6)
        except Exception:
            continue
        for it in json.loads(txt):
            if it.get("syncedLyrics") and title_matches(title, it.get("trackName") or ""):
                _record_pick("lrclib", it.get("trackName"), it.get("artistName"),
                             it.get("duration"), it.get("id"), via="search")
                return it["syncedLyrics"]
    return None


def fetch_lrclib_id(lid):
    headers = {"User-Agent": LYRICS_USER_AGENT}
    _, txt = _http(f"https://lrclib.net/api/get/{urllib.parse.quote(str(lid), safe='')}", headers=headers, timeout=16)
    return json.loads(txt).get("syncedLyrics")


def search_lrclib(title, artist, duration, limit=5):
    headers = {"User-Agent": LYRICS_USER_AGENT}
    _, txt = _http("https://lrclib.net/api/search?" +
                   urllib.parse.urlencode({"q": f"{title} {artist}".strip()}), headers=headers, timeout=12)
    out = []
    for i, it in enumerate(json.loads(txt)):
        if not it.get("syncedLyrics"):
            continue
        dur = it.get("duration") or 0
        score = max(0, 100 - i * 8 - (abs(float(dur) - float(duration or 0)) if duration and dur else 0) / 3)
        out.append({"id": f"lrclib:{it.get('id')}", "source": "lrclib", "title": it.get("trackName") or "",
                    "artist": it.get("artistName") or "", "album": it.get("albumName") or "",
                    "duration": dur, "score": round(score)})
        if len(out) >= limit:
            break
    return out


def _norm_words(s):
    return set(re.findall(r"[a-z0-9\u3040-\u309f\u3400-\u9fff\u1100-\u11ff\u3130-\u318f\uac00-\ud7af]+", _fold(s)))


_ARTIST_SPLIT = re.compile(r"\s*(?:,|;|&|/|、|×|\bx\b|\bfeat\.?|\bft\.?|\bwith\b|\band\b)\s*", re.I)


def _artist_parts(s):
    """Individual artist names in a credit line, brackets stripped ('IVE (아이브)' -> IVE, 아이브)."""
    parts = []
    for chunk in re.split(r"[()（）]", s or ""):
        parts += [p.strip() for p in _ARTIST_SPLIT.split(chunk) if p and p.strip()]
    return parts


def _candidate_score(title, artist, duration, item, index=0):
    dur = (item.get("duration") or 0) / 1000.0
    artists = ", ".join(a.get("name", "") for a in (item.get("artists") or []) if a.get("name"))
    score = 80 - index * 7
    if title and (item.get("name") or "").strip().lower() == title.strip().lower():
        score += 18
    if duration and dur:
        score += max(0, 30 - abs(float(dur) - float(duration)) / 2)
    awant = _norm_words(artist)
    ahave = _norm_words(artists)
    if awant and ahave:
        overlap = len(awant & ahave)
        score += 18 * overlap / max(len(awant), 1)
        if overlap == 0:
            score -= 18
    return score


def _strip_suffix(s):
    # Drop trailing descriptors that shouldn't block a title match: bracketed
    # groups ((Live)/(电影…片尾曲)/(feat. X)/（cover …）) and "feat." clauses.
    s = re.sub(r"\s*[(（\[【].*?[)）\]】]\s*", " ", s or "")
    s = re.sub(r"\s*(feat\.?|ft\.?|featuring)\s.*$", "", s, flags=re.I)
    return s.strip()


def _title_match(qt, ct):
    def hit(a, b):
        if not a or not b:
            return False
        if a == b:
            return True
        lo, hi = (a, b) if len(a) <= len(b) else (b, a)   # one a substantial substring of the other
        return len(lo) >= 3 and lo in hi and len(lo) / len(hi) >= 0.5
    # compare both the full titles and their suffix-stripped base forms, so e.g.
    # "Fruits (feat. asmi)" still matches "Fruits" while "唯一 (Only One)" still
    # matches "Only One" (the full form is kept too).
    qs = {_norm_title(qt), _norm_title(_strip_suffix(qt))} - {""}
    cs = {_norm_title(ct), _norm_title(_strip_suffix(ct))} - {""}
    if any(hit(a, b) for a in qs for b in cs):
        return True
    # romanized query vs native candidate (or the reverse): "Yoru ni Kakeru" ~ 夜に駆ける
    return any(cross_script_match(a, b) for a in {qt, _strip_suffix(qt)} for b in {ct, _strip_suffix(ct)})


def _artist_match(qartist, cartist, aliases):
    cand = _t2s((cartist or "")).lower()
    cand_toks = {t for t in _norm_words(cartist) if len(t) > 1}   # drop 1-char latin noise (the g/e/m of "G.E.M.")
    cand_romaji = _kana_romaji(cartist or "")                    # ツルシマアンナ -> tsurushimaanna
    for a in list(aliases or []) + [qartist]:
        a2 = _t2s((a or "")).lower()
        if {t for t in _norm_words(a) if len(t) > 1} & cand_toks:
            return True
        for run in re.findall(r"[一-鿿]{2,}", a2):   # CJK alias run inside the candidate artist
            if run in cand:
                return True
        an = re.sub(r"[^a-z0-9]", "", a2)            # romanized alias vs katakana artist
        if len(an) >= 4 and cand_romaji and (an in cand_romaji or cand_romaji in an):
            return True
        # same name in another script: "Kenshi Yonezu" / "米津玄師", "IU" / "아이유"
        if any(cross_script_match(x, y) for x in _artist_parts(a) for y in _artist_parts(cartist)):
            return True
    return False


def _match_ok(qt, qa, qd, ct, ca, cd, aliases):
    """Fail closed unless the candidate describes the queried recording."""
    try:
        dd = abs(float(cd) - float(qd)) if (qd and cd) else None
    except (TypeError, ValueError):
        dd = None
    t = _title_match(qt, ct)
    a = _artist_match(qa, ca, aliases)
    title_known = bool((qt or "").strip() and (ct or "").strip())
    artist_known = bool((qa or "").strip() and (ca or "").strip())
    if title_known and not t:
        return False
    if artist_known and not a:
        return False
    if not title_known and not artist_known:
        return False
    if dd is not None and dd > 6:
        return False
    # If either metadata field is absent, duration must provide the second anchor.
    return (title_known and artist_known) or dd is not None


def fetch_netease(title, artist, duration=None):
    h = {"Referer": "https://music.163.com/", "User-Agent": "Mozilla/5.0 (X11; Linux x86_64)",
         "Cookie": "appver=2.0.2"}
    _, txt = _http("https://music.163.com/api/search/get/?" +
                   urllib.parse.urlencode({"s": f"{title} {artist}".strip(), "type": 1, "limit": 8}), headers=h, timeout=5)
    songs = (json.loads(txt).get("result") or {}).get("songs") or []
    aliases = artist_query_aliases(artist)
    scored = sorted(enumerate(songs), key=lambda p: _candidate_score(title, artist, duration, p[1], p[0]), reverse=True)
    for _, s in scored[:6]:
        sid = s.get("id")
        if not sid:
            continue
        cartists = ", ".join(a.get("name", "") for a in (s.get("artists") or []) if a.get("name"))
        cd = (s.get("duration") or 0) / 1000.0
        # Gate: skip a candidate whose identity doesn't match the query (the real
        # song may have no synced lyrics, in which case we'd rather return nothing
        # than serve a popular same-titled decoy's lyrics).
        if not _match_ok(title, artist, duration, s.get("name") or "", cartists, cd, aliases):
            continue
        try:
            _, txt = _http(f"https://music.163.com/api/song/lyric?id={sid}&lv=-1&kv=-1&tv=-1", headers=h, timeout=5)
            lrc = (json.loads(txt).get("lrc") or {}).get("lyric") or ""
            if _TS.search(lrc):
                _record_pick("netease", s.get("name"), cartists, cd, sid)
                return lrc
        except Exception:
            continue
    return None


def fetch_netease_id(sid):
    h = {"Referer": "https://music.163.com/", "User-Agent": "Mozilla/5.0 (X11; Linux x86_64)",
         "Cookie": "appver=2.0.2"}
    _netease_slot()
    _, txt = _http(f"https://music.163.com/api/song/lyric?id={urllib.parse.quote(str(sid), safe='')}&lv=-1&kv=-1&tv=-1", headers=h, timeout=5)
    lrc = (json.loads(txt).get("lrc") or {}).get("lyric") or ""
    return lrc if _TS.search(lrc) else None


def search_netease(title, artist, duration, limit=5):
    h = {"Referer": "https://music.163.com/", "User-Agent": "Mozilla/5.0 (X11; Linux x86_64)",
         "Cookie": "appver=2.0.2"}
    _netease_slot()
    _, txt = _http("https://music.163.com/api/search/get/?" +
                   urllib.parse.urlencode({"s": f"{title} {artist}".strip(), "type": 1, "limit": limit}), headers=h, timeout=5)
    out = []
    for i, s in enumerate((json.loads(txt).get("result") or {}).get("songs") or []):
        dur = (s.get("duration") or 0) / 1000.0
        score = max(0, 82 - i * 8 - (abs(float(dur) - float(duration or 0)) if duration and dur else 0) / 3)
        artists = ", ".join(a.get("name", "") for a in (s.get("artists") or []) if a.get("name"))
        album = (s.get("album") or {}).get("name") or ""
        out.append({"id": f"netease:{s.get('id')}", "source": "netease", "title": s.get("name") or "",
                    "artist": artists, "album": album, "duration": dur, "score": round(score)})
    return out


def has_cjk(s):
    return bool(_CJK.search(s or ""))


def _latin_key(s):
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def _dedupe(seq):
    out = []
    seen = set()
    for x in seq:
        if x and x not in seen:
            out.append(x)
            seen.add(x)
    return out


_artist_alias_cache = BoundedTTLCache(512, 6 * 3600)


def artist_query_aliases(artist):
    cached = _artist_alias_cache.get(artist)
    if cached is not None:
        return cached
    aliases = [artist]
    # Generic Apple Music case: English artist name, Chinese song catalog.
    # NetEase search for the artist usually exposes the local Chinese spelling.
    if artist and not has_native(artist):
        try:
            for s in _netease_raw_search(artist, limit=6):
                for a in s.get("artists") or []:
                    name = a.get("name") or ""
                    if has_native(name):
                        aliases.append(name)
        except Exception:
            pass
    out = _dedupe(aliases)
    _artist_alias_cache[artist] = out
    return out


def _netease_raw_search(query, limit=8):
    h = {"Referer": "https://music.163.com/", "User-Agent": "Mozilla/5.0 (X11; Linux x86_64)",
         "Cookie": "appver=2.0.2"}
    _, txt = _http("https://music.163.com/api/search/get/?" +
                   urllib.parse.urlencode({"s": query, "type": 1, "limit": limit}), headers=h, timeout=5)
    return (json.loads(txt).get("result") or {}).get("songs") or []


_ITUNES_STORES = ["HK", "TW", "CN", "JP", "KR"]
_ITUNES_LANG = {"JP": "ja_jp", "KR": "ko_kr"}      # other stores: zh_CN
_INSTRUMENTAL = re.compile(
    r"(钢琴|鋼琴|piano|纯音乐|純音樂|instrumental|karaoke|伴奏|cover|八音盒|music box|"
    r"吉他|guitar|口琴|萨克斯|薩克斯|古筝|古箏|二胡|笛子|remix|dj)", re.I)
# Compilation / playlist / cover-collection names that turn up in iTunes search
# and must NOT be mistaken for a track's native title (e.g. 最新热歌慢摇).
_COMPILATION = re.compile(
    r"(最新|热歌|熱歌|慢摇|慢搖|串烧|串燒|精选|精選|合辑|合輯|合集|排行|金曲|對唱|对唱|網絡|网络|"
    r"抖音|快手|车载|車載|纯享|純享|翻唱|cover|various|v\.?\s*a\.?|群星|榜|歌单|歌單)", re.I)
_native_cache = BoundedTTLCache(512, 6 * 3600)
_auto_cache = BoundedTTLCache(512, 24 * 3600)


def _itunes_search(term, country, limit=8, timeout=6):
    p = urllib.parse.urlencode({"term": term, "entity": "song", "country": country,
                                "limit": limit, "lang": _ITUNES_LANG.get(country, "zh_CN")})
    try:
        _, txt = _http("https://itunes.apple.com/search?" + p,
                       headers={"User-Agent": LYRICS_USER_AGENT}, timeout=timeout)
        return json.loads(txt).get("results") or []
    except Exception:
        return []


def recover_native_meta(title, artist, duration=None, limit=4):
    """Recover native (CJK) title + artist when Apple Music reports a romanized /
    translated name. Apple's iTunes catalog carries the same recording under
    native names in the CN/TW/HK storefronts; the English term still matches the
    search index there, and duration is a stable cross-storefront join key. Fully
    generic — no per-song table. Returns (native_title, native_artist) pairs."""
    # A duration is required to anchor the cross-storefront join; without it the
    # match is too weak (it made English songs latch onto unrelated same-length
    # Chinese tracks).
    if not title or has_native(title) or not duration:
        return []
    ck = (_latin_key(title), _latin_key(artist), int(duration) // 2)
    cached = _native_cache.get(ck)
    if cached is not None:
        return cached
    term = (title + " " + artist).strip()
    results = []
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(_ITUNES_STORES)) as ex:
            for country, rs in zip(_ITUNES_STORES, ex.map(lambda c: _itunes_search(term, c), _ITUNES_STORES)):
                for r in rs:
                    r["_country"] = country
                results.extend(rs)
    except Exception:
        results = []
    awant = _norm_words(artist)
    scored = {}
    for r in results:
        tn = (r.get("trackName") or "").strip()
        an = (r.get("artistName") or "").strip()
        if not (has_native(tn) or has_native(an)):
            continue            # nothing native to recover (title may stay Latin: "Lemon" by 米津玄師)
        if _COMPILATION.search(tn) or _COMPILATION.search(an):
            continue   # playlist / compilation / cover entry — not the original track
        dur = (r.get("trackTimeMillis") or 0) / 1000.0
        if not dur or abs(dur - float(duration)) > 4:
            continue   # only trust a tight duration match
        score = 50 - abs(dur - float(duration)) * 4
        if _INSTRUMENTAL.search(tn):
            score -= 45
        artist_ok = bool(awant and (awant & _norm_words(an))) or cross_script_match(artist, an)
        if artist_ok:
            score += 20   # romanized artist tokens line up (typical for English artists)
        if r.get("_country") in ("JP", "KR"):
            # Japanese and Korean storefronts hold many same-length unrelated tracks: demand
            # a title or artist link, not just the duration.
            qn = _norm_title(title)
            if not (artist_ok or cross_script_match(title, tn) or qn == _norm_title(tn)
                    or (len(qn) >= 4 and qn in _norm_title(tn))):     # "봄날 (Spring Day)"
                continue
        pair = (tn, an if has_native(an) else artist)
        if score > scored.get(pair, -1e9):
            scored[pair] = score
    out = [p for p, s in sorted(scored.items(), key=lambda kv: kv[1], reverse=True) if s > 0][:limit]
    # NOTE: the old NetEase substring-harvest fallback was removed here — it fired on
    # nearly every non-CJK indie/JP title iTunes doesn't carry and cost 5–15s of
    # serial NetEase queries per song for almost no gain (those have no Chinese name).
    _native_cache[ck] = out
    return out


def _netease_native_fallback(title, artist, duration=None, limit=4):
    """When iTunes can't bridge the translation, harvest likely Chinese titles
    from NetEase search results (duration-weighted). Returns (title, artist) pairs."""
    scored = {}
    artist_aliases = artist_query_aliases(artist)
    cjk_artist = next((a for a in artist_aliases if has_cjk(a)), artist)

    def add(text, base):
        if _COMPILATION.search(text or ""):
            return
        for m in _CJK.findall(text or ""):
            m = m.strip(" 的")
            if len(m) < 2 or m in _BAD_ALIAS or m in artist_aliases:
                continue
            if any(b in m for b in _BAD_ALIAS) and len(m) > 4:
                continue
            sc = base + (12 if (text or "").startswith(m) else 0)
            scored[m] = max(scored.get(m, 0), sc)

    for a in artist_aliases:
        try:
            songs = _netease_raw_search((title + " " + a).strip(), limit=8)
        except Exception:
            songs = []
        for i, s in enumerate(songs):
            dur = (s.get("duration") or 0) / 1000.0
            close = max(0, 30 - abs(dur - float(duration or 0)) / 3) if duration and dur else 8
            album = s.get("album") or {}
            for text in [s.get("name") or "", *(s.get("alias") or []),
                         album.get("name") or "", *(album.get("transNames") or [])]:
                add(text, 60 - i * 6 + close)
    best = [t for t, _ in sorted(scored.items(), key=lambda kv: kv[1], reverse=True)[:limit]]
    return [(t, cjk_artist) for t in best]


def _try_sources(qtitle, qartist, duration, order, deadline=5.0, grace=0.6):
    """Run candidate sources concurrently and return the highest-priority usable
    result (`order` defines priority). Returns the moment priority is decided; but
    once SOME source has hit, a higher-priority source gets only `grace` more
    seconds to answer — so a fast hit from a lower-priority source isn't stuck
    behind a slow/empty higher one (e.g. NetEase ready in 0.5s while LRCLIB grinds
    to its timeout). `deadline` caps the wait while nothing has hit yet. Stragglers
    finish in the background and are discarded."""
    def run(name):
        try:
            raw = SOURCES[name](qtitle, qartist, duration)
        except Exception:
            raw = None
        if raw:
            lines = parse_lrc(raw)
            if usable_lyrics(lines):
                return lines
        return None

    futs, done = {}, set()
    for name in order:
        if not _provider_slots.acquire(blocking=False):
            done.add(name)
            continue
        try:
            fut = _provider_pool.submit(run, name)
        except Exception:
            _provider_slots.release()
            done.add(name)
            continue
        fut.add_done_callback(lambda _f: _provider_slots.release())
        futs[fut] = name
    found, pending = {}, set(futs)
    start, first_hit = time.monotonic(), None

    def cancel_pending():
        for fut in pending:
            fut.cancel()

    def decide():
        # Earliest source in `order` that has a hit wins; if an earlier source is
        # still pending we must wait; if everything finished with no hit, give up.
        for n in order:
            if n in found:
                return n, found[n]
            if n not in done:
                return False
        return None, None

    while pending:
        now = time.monotonic()
        budget = (first_hit + grace if first_hit is not None else start + deadline) - now
        done_now, pending = concurrent.futures.wait(
            pending, timeout=max(0.0, budget), return_when=concurrent.futures.FIRST_COMPLETED)
        if not done_now:          # grace window (or overall deadline) elapsed
            break
        for fut in done_now:
            done.add(futs[fut])
            try:
                lines = fut.result()
            except Exception:
                lines = None
            if lines:
                found[futs[fut]] = lines
                if first_hit is None:
                    first_hit = time.monotonic()
        verdict = decide()
        if verdict is not False:
            cancel_pending()
            return verdict
    cancel_pending()
    for n in order:
        if n in found:
            return n, found[n]
    return None, None


def _strip_kugou_highlight(s):
    return re.sub(r"</?em>", "", s or "").strip()


def search_kugou(title, artist, duration, limit=5):
    h = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64)"}
    # KuGou's old lyrics endpoint often returns no result for "title artist"
    # on Chinese songs, but title-only returns usable candidates with singer info.
    queries = []
    if title:
        queries.append(title)
    if artist:
        queries.append(f"{title} {artist}".strip())
    seen = set()
    out = []
    for qtxt in queries:
        _, txt = _http("https://lyrics.kugou.com/search?" + urllib.parse.urlencode({
            "ver": 1, "man": "yes", "client": "pc", "keyword": qtxt,
            "duration": int(duration or 0)
        }), headers=h, timeout=6)
        for i, c in enumerate((json.loads(txt).get("candidates") or [])):
            cid = str(c.get("download_id") or c.get("id") or "")
            ak = c.get("accesskey") or ""
            if not cid or not ak or (cid, ak) in seen:
                continue
            seen.add((cid, ak))
            dur = float(c.get("duration") or 0)   # KuGou reports seconds (NOT ms)
            song = _strip_kugou_highlight(c.get("song") or title)
            singer = _strip_kugou_highlight(c.get("singer") or "")
            display_artist = artist if artist and (not singer or singer == song) else singer
            score = 78 - i * 6
            if duration and dur:
                score -= abs(float(dur) - float(duration)) / 3
            if title and song and title.strip().lower() == song.strip().lower():
                score += 6
            if artist:
                score += 12 if artist in display_artist else -8
            label = " / ".join(x for x in [c.get("product_from"), c.get("language")] if x) or "KuGou"
            out.append({"id": f"kugou:{cid}:{ak}", "source": "kugou", "title": song,
                        "artist": display_artist, "album": label, "duration": dur, "score": round(max(0, score))})
            if len(out) >= limit:
                return out
    return out


def fetch_kugou_id(token):
    parts = str(token).split(":", 1)
    if len(parts) != 2:
        return None
    cid, ak = parts
    h = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64)"}
    _, txt = _http("https://lyrics.kugou.com/download?" + urllib.parse.urlencode({
        "ver": 1, "client": "pc", "id": cid, "accesskey": ak,
        "fmt": "lrc", "charset": "utf8"
    }), headers=h, timeout=6)
    content = json.loads(txt).get("content") or ""
    if not content:
        return None
    return base64.b64decode(content).decode("utf-8", "replace")


def fetch_kugou(title, artist, duration=None):
    aliases = artist_query_aliases(artist)
    for c in search_kugou(title, artist, duration, limit=5):
        if not _match_ok(title, artist, duration, c.get("title") or "", c.get("artist") or "", c.get("duration"), aliases):
            continue
        raw = fetch_kugou_id(c["id"].split(":", 1)[1])
        if raw and _TS.search(raw):
            _record_pick("kugou", c.get("title"), c.get("artist"), c.get("duration"), c.get("id"))
            return raw
    return None




# ---------------- PetitLyrics (JP catalog / word-sync) -------------------------
# Unofficial but long-lived client endpoint used by the MusicBee PetitLyrics plugin.
# lyricsType=3 returns word-sync XML; we collapse each line to a normal LRC timestamp
# using the first word start time.  If a song only has plain text, fall back to an
# approximate timeline so it is still displayable.
_PETIT_BASE = "https://p0.petitlyrics.com/api/GetPetitLyricsData.php"
_PETIT_APP_ID = os.environ.get("PETITLYRICS_CLIENT_APP_ID", "p1110417")
_PETIT_HDRS = {
    "Content-Type": "application/x-www-form-urlencoded",
    "User-Agent": "MusicBee.PetitLyrics",
}


def _petit_call(title=None, artist=None, album=None, duration=None, lyrics_type="3"):
    params = {
        "clientAppId": _PETIT_APP_ID,
        "lyricsType": str(lyrics_type),
        "terminalType": "10",
        "key_title": title or "",
        "key_artist": artist or "",
        "key_album": album or "",
    }
    if duration:
        # Endpoint accepts duration in milliseconds and uses it as a fuzzy matcher.
        params["duration"] = str(int(float(duration) * 1000))
    _, txt = _http(_PETIT_BASE, data=urllib.parse.urlencode(params).encode("utf-8"),
                   headers=_PETIT_HDRS, timeout=8)
    try:
        import xml.etree.ElementTree as ET
        return ET.fromstring(txt)
    except Exception:
        return None


def _petit_decode_lyrics_data(text):
    if not text:
        return ""
    try:
        return base64.b64decode(text).decode("utf-8", "replace")
    except Exception:
        return ""


def _petit_song_meta(song):
    def tx(name):
        return (song.findtext(name) or "").strip()
    dur = 0.0
    try:
        dur = float(tx("duration") or 0) / 1000.0
    except Exception:
        dur = 0.0
    return {
        "lyrics_id": tx("lyricsId"),
        "title": tx("title"),
        "artist": tx("artist"),
        "album": tx("album"),
        "duration": dur,
        "lyrics_type": tx("lyricsType"),
        "available_type": tx("availableLyricsType"),
    }


def _petit_token(meta):
    raw = json.dumps({"t": meta.get("title") or "", "a": meta.get("artist") or "",
                      "b": meta.get("album") or "", "d": meta.get("duration") or 0},
                     ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _petit_untoken(token):
    try:
        raw = token + "=" * (-len(token) % 4)
        d = json.loads(base64.urlsafe_b64decode(raw.encode("ascii")).decode("utf-8"))
        return d.get("t") or "", d.get("a") or "", d.get("b") or "", d.get("d") or None
    except Exception:
        return "", "", "", None


def _petit_wordxml_to_lrc(xml_text):
    if not xml_text or "<wsy" not in xml_text:
        return None
    try:
        import xml.etree.ElementTree as ET
        root = ET.fromstring(xml_text)
    except Exception:
        return None
    out = []
    for line in root.findall(".//line"):
        text = (line.findtext("linestring") or "").strip()
        if not text:
            continue
        starts = []
        for w in line.findall("word"):
            try:
                starts.append(int(w.findtext("starttime") or 0))
            except Exception:
                pass
        if not starts:
            continue
        sec = min(starts) / 1000.0
        out.append(f"[{int(sec // 60):02d}:{sec % 60:05.2f}]{text}")
    return "\n".join(out) if out else None


def _petit_fetch_raw(title, artist, album="", duration=None):
    # Prefer word-sync; fall back to plain text if the song only has text lyrics.
    aliases = artist_query_aliases(artist)
    for lt in ("3", "1"):
        root = _petit_call(title, artist, album, duration, lyrics_type=lt)
        songs = root.findall(".//song") if root is not None else []
        for song in songs:
            meta = _petit_song_meta(song)
            if not _match_ok(
                    title, artist, duration,
                    meta.get("title") or "", meta.get("artist") or "",
                    meta.get("duration") or 0, aliases):
                continue
            raw = _petit_decode_lyrics_data(song.findtext("lyricsData"))
            if not raw:
                continue
            if lt == "3":
                lrc = _petit_wordxml_to_lrc(raw)
                if lrc and _TS.search(lrc):
                    _record_pick("petitlyrics", meta.get("title"), meta.get("artist"), meta.get("duration"), meta.get("lyrics_id"), via="wordsync")
                    return lrc
            else:
                lines = [x.strip() for x in raw.splitlines() if x.strip()]
                lrc = make_approx_lrc(lines, duration or meta.get("duration"))
                if lrc:
                    _record_pick("petitlyrics", meta.get("title"), meta.get("artist"), meta.get("duration"), meta.get("lyrics_id"), via="plain")
                    return lrc
    return None


def fetch_petitlyrics(title, artist, duration=None):
    return _petit_fetch_raw(title, artist, "", duration)


def fetch_petitlyrics_id(token):
    title, artist, album, duration = _petit_untoken(token)
    if not title:
        return None
    return _petit_fetch_raw(title, artist, album, duration)


def search_petitlyrics(title, artist, duration, limit=5):
    root = _petit_call(title, artist, "", duration, lyrics_type="3")
    songs = root.findall(".//song") if root is not None else []
    out = []
    aliases = artist_query_aliases(artist)
    for i, song in enumerate(songs):
        meta = _petit_song_meta(song)
        dur = meta.get("duration") or 0
        if not _match_ok(
                title, artist, duration,
                meta.get("title") or "", meta.get("artist") or "", dur, aliases):
            continue
        score = 84 - i * 6
        if title and title_matches(title, meta.get("title") or ""):
            score += 8
        if artist and _artist_match(artist, meta.get("artist") or "", artist_query_aliases(artist)):
            score += 8
        if duration and dur:
            score -= abs(float(dur) - float(duration)) / 3
        out.append({"id": f"petitlyrics:{_petit_token(meta)}", "source": "petitlyrics",
                    "title": meta.get("title") or "", "artist": meta.get("artist") or "",
                    "album": meta.get("album") or "", "duration": dur,
                    "score": round(max(0, score))})
        if len(out) >= limit:
            break
    return out


# ---------------- Musixmatch (Apple Music's own lyrics provider) ----------------
# Same source Apple uses, so it indexes Apple's translated titles and carries
# high-quality synced (and word-by-word) lyrics. The public desktop endpoint is
# token-gated and rate-limited from datacenter IPs, so we cache + retry the token
# and persist it. Matching is strict (title + artist + duration) — on a weak match
# we return None and let the other sources answer, never wrong lyrics.
_MXM_BASE = "https://apic-desktop.musixmatch.com/ws/1.1/"
_MXM_TOKEN_FILE = os.environ.get("MXM_TOKEN_FILE", "/data/mxm_token.json")
_mxm_lock = threading.Lock()
_mxm_tok = {"token": None, "exp": 0}
_MXM_HDRS = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64)", "Cookie": "x-mxm-token-guid=1"}


def _mxm_fetch_token():
    url = _MXM_BASE + "token.get?app_id=web-desktop-app-v1.0&format=json&user_language=en"
    _, txt = _http(url, headers=_MXM_HDRS, timeout=7)
    return (((json.loads(txt).get("message") or {}).get("body")) or {}).get("user_token")


def _mxm_token():
    with _mxm_lock:
        if _mxm_tok["token"] and _mxm_tok["exp"] > time.time():
            return _mxm_tok["token"]
        for _ in range(3):
            try:
                tk = _mxm_fetch_token()
            except Exception:
                tk = None
            if tk and len(tk) > 20:
                _mxm_tok.update(token=tk, exp=time.time() + 600)
                try:
                    _atomic_write_json(_MXM_TOKEN_FILE, {"token": tk})
                except Exception:
                    pass
                return tk
            time.sleep(0.8)
        if not _mxm_tok["token"]:  # last resort: a token persisted from a prior run
            try:
                with open(_MXM_TOKEN_FILE) as f:
                    _mxm_tok["token"] = json.load(f).get("token")
                    _mxm_tok["exp"] = time.time() + 120
            except Exception:
                pass
        return _mxm_tok["token"]


def _mxm_call(path, timeout=5, **params):
    tok = _mxm_token()
    if not tok:
        return None
    params.update(app_id="web-desktop-app-v1.0", usertoken=tok, format="json")
    _, txt = _http(_MXM_BASE + path + "?" + urllib.parse.urlencode(params), headers=_MXM_HDRS, timeout=timeout)
    return json.loads(txt)


# Title text that itself declares no sung lyrics. Deliberately narrow — excludes
# cover/remix/piano, which usually DO have vocals.
_INST_TITLE = re.compile(
    r"(instrumental|纯音乐|純音樂|伴奏|off[\s\-]?vocal|karaoke|卡拉\s*ok|消音|backing\s*track|\(inst\b|（inst)", re.I)


def _mxm_match_score(title, artist, duration, tr):
    """How well a Musixmatch track matches the query, independent of whether it has
    lyrics (so it can also score instrumental tracks)."""
    score = 0.0
    nt_w, nt_g = _norm_title(title), _norm_title(tr.get("track_name") or "")
    if nt_w and nt_g:
        if nt_w == nt_g or cross_script_match(title, tr.get("track_name") or ""):
            score += 45
        elif nt_w in nt_g or nt_g in nt_w:
            score += 10
        else:
            score -= 30
    aw, ag = _norm_words(artist), _norm_words(tr.get("artist_name") or "")
    if aw and ag:
        same = (aw & ag) or any(cross_script_match(x, y) for x in _artist_parts(artist)
                                for y in _artist_parts(tr.get("artist_name") or ""))
        score += 18 if same else -6        # Apple often romanizes the artist
    d = tr.get("track_length") or 0
    if duration and d:
        score += max(-12, 24 - abs(float(d) - float(duration)) * 2)
    return score


def _mxm_score(title, artist, duration, tr):
    # For picking a lyrics-bearing track: must have synced lyrics, else match score.
    if not tr.get("has_subtitles"):
        return -1e9
    return _mxm_match_score(title, artist, duration, tr)


def musixmatch_probe(title, artist, duration=None):
    """One Musixmatch search -> ('synced', lrc) | ('instrumental', None) | ('none', None).
    Returns synced lyrics from the best lyric-bearing match; flags 'instrumental' only
    on a HIGH-confidence match (exact title + artist/duration) so a near-name miss
    (e.g. a different 'Summer') can't mislabel a real song as instrumental."""
    if not ENABLE_MUSIXMATCH:
        return "none", None
    try:
        s = _mxm_call("track.search", q_track=title, q_artist=artist or "",
                      page_size=12, s_track_rating="desc")
    except Exception:
        return "none", None
    tl = (((s or {}).get("message") or {}).get("body") or {}).get("track_list") or []
    best_lyr, bl, best_match, bm = None, 0.0, None, 0.0
    for it in tl:
        tr = it.get("track") or {}
        sl = _mxm_score(title, artist, duration, tr)
        if sl > bl:
            bl, best_lyr = sl, tr
        sm = _mxm_match_score(title, artist, duration, tr)
        if sm > bm:
            bm, best_match = sm, tr
    if best_lyr and bl >= 35 and best_lyr.get("has_subtitles"):   # need exact title, or strong artist+duration — a bare substring match isn't enough
        try:
            sub = _mxm_call("track.subtitle.get", track_id=best_lyr["track_id"], subtitle_format="lrc")
            body = ((sub or {}).get("message") or {}).get("body")
            lrc = ((body or {}).get("subtitle") or {}).get("subtitle_body") if isinstance(body, dict) else ""
            if lrc and _TS.search(lrc):
                _record_pick("musixmatch", best_lyr.get("track_name"), best_lyr.get("artist_name"),
                             best_lyr.get("track_length"), best_lyr.get("track_id"))
                return "synced", lrc
        except Exception:
            pass
    if best_match and bm >= 40 and best_match.get("instrumental"):
        return "instrumental", None
    return "none", None


def fetch_musixmatch(title, artist, duration=None):
    kind, lrc = musixmatch_probe(title, artist, duration)
    return lrc if kind == "synced" else None


def search_musixmatch(title, artist, duration, limit=5):
    """Picker rows: Musixmatch tracks that have synced lyrics. One track.search call; nothing when disabled."""
    if not ENABLE_MUSIXMATCH:
        return []
    s = _mxm_call("track.search", q_track=title, q_artist=artist or "", page_size=10, s_track_rating="desc")
    out = []
    for it in (((s or {}).get("message") or {}).get("body") or {}).get("track_list") or []:
        tr = it.get("track") or {}
        if not tr.get("has_subtitles") or not tr.get("track_id"):
            continue
        out.append({"id": f"musixmatch:{tr['track_id']}", "source": "musixmatch", "title": tr.get("track_name") or "",
                    "artist": tr.get("artist_name") or "", "album": tr.get("album_name") or "",
                    "duration": tr.get("track_length") or 0,
                    "score": round(max(0, min(100, 40 + _mxm_match_score(title, artist, duration, tr))))})
        if len(out) >= limit:
            break
    return out


def fetch_musixmatch_id(track_id):
    if not ENABLE_MUSIXMATCH:
        return None
    sub = _mxm_call("track.subtitle.get", track_id=track_id, subtitle_format="lrc")
    body = ((sub or {}).get("message") or {}).get("body")
    lrc = ((body or {}).get("subtitle") or {}).get("subtitle_body") if isinstance(body, dict) else ""
    return lrc if lrc and _TS.search(lrc) else None


SOURCES = {"musixmatch": fetch_musixmatch, "lrclib": fetch_lrclib, "netease": fetch_netease,
           "kugou": fetch_kugou, "petitlyrics": fetch_petitlyrics}
# One picked version ("<source>:<id>" from the picker) -> its LRC text.
FETCH_BY_ID = {"lrclib": lambda i: fetch_lrclib_id(i), "netease": lambda i: fetch_netease_id(i),
               "kugou": lambda i: fetch_kugou_id(i), "petitlyrics": lambda i: fetch_petitlyrics_id(i),
               "musixmatch": lambda i: fetch_musixmatch_id(i)}


def _mxm_warmup():
    # Keep the first song from waiting on Musixmatch's slow token.get: optimistically
    # adopt the token persisted from a prior run, then refresh it in the background.
    try:
        with open(_MXM_TOKEN_FILE) as f:
            tk = json.load(f).get("token")
        if tk:
            _mxm_tok.update(token=tk, exp=time.time() + 45)
    except Exception:
        pass
    try:
        tk = _mxm_fetch_token()
        if tk and len(tk) > 20:
            _mxm_tok.update(token=tk, exp=time.time() + 600)
            _atomic_write_json(_MXM_TOKEN_FILE, {"token": tk})
    except Exception:
        pass


if ENABLE_MUSIXMATCH and os.environ.get("DISABLE_MXM_WARMUP") != "1":
    threading.Thread(target=_mxm_warmup, daemon=True).start()


def _duration_cache_bucket(duration):
    """Two-second buckets keep duration-sensitive matches isolated without churn."""
    try:
        return int(round(float(duration or 0) / 2.0) * 2)
    except (TypeError, ValueError):
        return 0


def get_lyrics(title, artist, duration, source):
    if ":" in source:
        name, sid = source.split(":", 1)
        key = (song_key(title, artist), source)
        cached = _lyrics_cache.get(key)
        if cached is not None:
            return source, cached
        try:
            raw = FETCH_BY_ID[name](sid) if name in FETCH_BY_ID else None
        except Exception:
            raw = None
        if raw:
            lines = parse_lrc(raw)
            if usable_lyrics(lines):
                _lyrics_cache[key] = lines
                return source, lines
        return None, []
    # chosen source first, then always fall back to the others until one hits. A CJK, kana or hangul
    # title/artist asks NetEase before LRCLIB: NetEase has those catalogues, LRCLIB often a romanised copy.
    base = ["musixmatch", "lrclib", "petitlyrics", "netease", "kugou"]
    if has_native(title) or has_native(artist):
        base = ["musixmatch", "netease", "lrclib", "petitlyrics", "kugou"]
    order = ([source] + [s for s in base if s != source]) if source in SOURCES else base
    sk = (song_key(title, artist), _duration_cache_bucket(duration))
    cached = _auto_cache.get(sk) if source == "auto" else None
    if cached is not None:   # replay of an already-resolved song -> instant
        return cached
    rest = [s for s in order if s != "musixmatch"]   # Musixmatch handled by the probe below

    def probe(qt, qa):
        # Musixmatch only: synced lyrics, a fast 'instrumental' verdict, or nothing.
        kind, lrc = musixmatch_probe(qt, qa, duration)
        if kind == "synced":
            ls = parse_lrc(lrc)
            if usable_lyrics(ls):
                return "musixmatch", ls, False
        return ("instrumental", [], True) if kind == "instrumental" else (None, [], False)

    def done(used, lines, inst):
        if source == "auto":
            _auto_cache[sk] = ("instrumental", []) if inst else (used, lines)
        return ("instrumental", []) if inst else (used, lines)

    # Fast path: the title itself declares it's instrumental / off-vocal.
    if title and _INST_TITLE.search(title):
        return done(None, [], True)
    # 1) Musixmatch on the raw Apple metadata — covers English songs, many translated
    #    ones, and the instrumental verdict.
    used, lines, inst = probe(title, artist)
    if not inst and not lines:
        natives = recover_native_meta(title, artist, duration)[:2] if (title and not has_native(title) and duration) else []
        if natives:
            # 2a) Apple romanized/translated a CJK title -> try the recovered name(s).
            #     Skip the wasted other-source pass on the (useless) translated title.
            for nt, na in natives:
                used, lines, inst = probe(nt, na)
                if inst or lines:
                    break
                u, ls = _try_sources(nt, na, duration, rest)
                if ls:
                    used, lines = u, ls
                    break
            if not inst and not lines:
                # the recovered name did not help: still try the names Apple/YouTube gave
                used, lines = _try_sources(title, artist, duration, rest)
        else:
            # 2b) No native recovery (English / Japanese-romaji / CJK title): other sources.
            used, lines = _try_sources(title, artist, duration, rest)
    if inst or lines:
        return done(used, lines, inst)
    return None, []


# ---------------- Japanese furigana (ruby) -------------------------------------
# A real morphological analyzer (fugashi + unidic-lite) so kanji get their
# context-correct kun/on reading (君->きみ, not くん). Katakana words are annotated
# with their hiragana equivalent per request; pure-hiragana / latin / digit tokens
# are left untouched. Only run on tracks that actually contain kana, so Chinese
# (hanzi-only) lyrics are never mis-annotated with Japanese readings.
try:
    import fugashi
    _tagger = fugashi.Tagger()
except Exception:
    _tagger = None
_furi_lock = threading.Lock()

_KANA = re.compile(r"[぀-ヿㇰ-ㇿｦ-ﾟ]")
_KANJI = re.compile(r"[㐀-䶿一-鿿豈-﫿々〆〇]")
_KATAKANA = re.compile(r"[ァ-ヺヽヾㇰ-ㇿｦ-ﾝ]")


def has_kana(s):
    return bool(_KANA.search(s or ""))


def _kata_to_hira(s):
    out = []
    for ch in s or "":
        o = ord(ch)
        out.append(chr(o - 0x60) if 0x30A1 <= o <= 0x30F6 else ch)
    return "".join(out)


def _is_kana_ch(ch):
    o = ord(ch)
    return 0x3040 <= o <= 0x309F or 0x30A0 <= o <= 0x30FF


def _ruby(base, rt):
    return "<ruby>" + html.escape(base) + "<rt>" + html.escape(rt) + "</rt></ruby>"


def _furi_word(surface, reading):
    """reading = hiragana reading of the whole surface (may be empty)."""
    has_kanji = bool(_KANJI.search(surface))
    has_kata = bool(_KATAKANA.search(surface))
    if not has_kanji and not has_kata:
        return html.escape(surface)              # kana / latin / digits / symbols
    if not has_kanji:                            # pure katakana -> hiragana above
        return _ruby(surface, _kata_to_hira(surface))
    if not reading:
        return html.escape(surface)
    s, r = surface, reading
    # strip a shared trailing kana run (okurigana) so ruby covers only the kanji
    i = 0
    while i < len(s) and i < len(r) and _is_kana_ch(s[-1 - i]) and s[-1 - i] == r[-1 - i]:
        i += 1
    suf = s[len(s) - i:] if i else ""
    if i:
        s, r = s[:len(s) - i], r[:len(r) - i]
    # ...and a shared leading kana run (rare prefixes)
    j = 0
    while j < len(s) and j < len(r) and _is_kana_ch(s[j]) and s[j] == r[j]:
        j += 1
    pre, s, r = s[:j], s[j:], r[j:]
    if not s:
        return html.escape(surface)
    return html.escape(pre) + _ruby(s, r) + html.escape(suf)


def furigana_line(text):
    """Ruby-annotated HTML for one line, or None if nothing needed annotating."""
    if not _tagger or not text:
        return None
    res, pos, changed = [], 0, False
    with _furi_lock:
        words = list(_tagger(text))
    for w in words:
        surf = w.surface
        if not surf:
            continue
        idx = text.find(surf, pos)
        if idx > pos:                            # preserve spaces / dropped gaps
            res.append(html.escape(text[pos:idx]))
        if idx >= 0:
            pos = idx + len(surf)
        kana = getattr(w.feature, "kana", None)
        reading = _kata_to_hira(kana) if kana else ""
        frag = _furi_word(surf, reading)
        if "<ruby" in frag:
            changed = True
        res.append(frag)
    if pos < len(text):
        res.append(html.escape(text[pos:]))
    return "".join(res) if changed else None


def furigana_lines(lines):
    """Per-line ruby HTML (aligned to lines), or None for non-Japanese tracks."""
    if not _tagger or not any(has_kana(t) for _, t in lines):
        return None
    return [furigana_line(t) for _, t in lines]


# ---------------- Translation (Google gtx endpoint, batched + cached) ----------
_GT_HDRS = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64)"}
_trans_cache = BoundedTTLCache(256, 6 * 3600)
_trans_lock = threading.Lock()


def _gt_batch(texts, tl):
    payload = urllib.parse.urlencode({"q": "\n".join(texts)}).encode("utf-8")
    url = ("https://translate.googleapis.com/translate_a/single?client=gtx&sl=auto&tl="
           + urllib.parse.quote(tl) + "&dt=t")
    headers = dict(_GT_HDRS, **{"Content-Type": "application/x-www-form-urlencoded"})
    _, txt = _http(url, data=payload, headers=headers, timeout=6)
    segs = json.loads(txt)[0] or []
    joined = "".join(s[0] for s in segs if s and s[0])
    return joined.split("\n")


def is_chinese_lyrics(texts):
    """True for all-Han, no-kana lyrics: a Chinese track. Translating those to a
    Chinese target just reproduces the original (the "double subtitle" the user
    sees), so we skip translation for them entirely. Any kana => Japanese, which
    we DO translate (every line, including pure-kanji ones)."""
    return (not any(has_kana(t) for t in texts)
            and any(_KANJI.search(t or "") for t in texts))


def _translate_raw(texts, tl):
    """Translate in bounded batches with a strict total network-call budget."""
    calls = 0

    def translate_chunk(chunk):
        nonlocal calls
        if not chunk or calls >= MAX_TRANSLATE_NETWORK_CALLS:
            return ["" for _ in chunk]
        calls += 1
        try:
            got = _gt_batch(chunk, tl)
        except Exception:
            got = []
        if len(got) == len(chunk):
            return got
        # Split a misaligned batch only while budget remains. This preserves exact
        # alignment without the former worst case of 300 serial 12-second calls.
        if len(chunk) <= 1 or calls >= MAX_TRANSLATE_NETWORK_CALLS:
            return ["" for _ in chunk]
        mid = len(chunk) // 2
        return translate_chunk(chunk[:mid]) + translate_chunk(chunk[mid:])

    out = []
    for i in range(0, len(texts), 40):
        out.extend(translate_chunk(texts[i:i + 40]))
    return out


def translate_lines(texts, tl="zh-CN"):
    """Translate lines -> `tl`, preserving 1:1 alignment with the input. Lyrics
    already in the target language are returned blank so the page shows no
    near-identical second subtitle."""
    if tl.lower().startswith("zh") and is_chinese_lyrics(texts):
        return ["" for _ in texts]
    out = ["" for _ in texts]
    todo = [i for i, t in enumerate(texts) if t.strip()]
    if todo:
        got = _translate_raw([texts[i] for i in todo], tl)
        for i, g in zip(todo, got):
            out[i] = g
    return out


def candidate_identity_matches_query(title, artist, duration, candidate, typed=False):
    """Keep loose provider rows from showing lyrics for a different song.

    A provider search can return a perfectly lyric-bearing but unrelated song
    by the same/near title. Usability alone is not enough for the picker: the row
    must also match the queried track identity.

    `typed`: a person typed the query on the song search page. With no artist and no
    duration there is only the title to check, so the title must match (it used to
    drop every NetEase/KuGou/PetitLyrics row there, leaving only LRCLIB).
    """
    source = candidate.get("source") or (candidate.get("id") or "").split(":", 1)[0]
    if source not in {"netease", "kugou", "petitlyrics", "musixmatch"}:
        return True
    if typed and not (artist or "").strip() and not duration:
        return _title_match(title, candidate.get("title") or "")
    return _match_ok(title, artist, duration, candidate.get("title") or "",
                     candidate.get("artist") or "", candidate.get("duration") or 0,
                     artist_query_aliases(artist))


def candidate_has_usable_lyrics(candidate):
    """Return True only when a source-picker candidate can actually serve lyrics.

    Search APIs often return a high-confidence song metadata match even when the
    provider has no usable lyric body for that ID (for example NetEase returning
    only 作词/作曲 credit lines). Hide those rows from the picker so "相关度 80"
    doesn't look like a lyric match that then fails after clicking.
    """
    cid = candidate.get("id") or ""
    if not cid or ":" not in cid:
        return False
    sentinel = object()
    cached = _candidate_usable_cache.get(cid, sentinel)
    if cached is not sentinel:
        return cached
    name, sid = cid.split(":", 1)
    try:
        raw = FETCH_BY_ID[name](sid) if name in FETCH_BY_ID else None
        ok = bool(raw and usable_lyrics(parse_lrc(raw)))
    except Exception:
        # A provider timeout is not evidence that lyrics do not exist. Do not
        # turn a transient failure into a six-hour negative cache entry.
        return False
    _candidate_usable_cache[cid] = ok
    return ok


# The picker's own threads (searches, then lyric checks), apart from _provider_pool so a slow picker
# never holds up a car's automatic lookup. Each phase waits at most CANDIDATE_WAIT_S; late answers are dropped.
_cand_pool = concurrent.futures.ThreadPoolExecutor(max_workers=8, thread_name_prefix="lyrics-picker")
CANDIDATE_WAIT_S = 8.0


def _gather(jobs):
    """Run (fn, args) jobs on _cand_pool; results in job order, None for a job that failed or ran late."""
    futs = [_cand_pool.submit(fn, *args) for fn, args in jobs]
    concurrent.futures.wait(futs, timeout=CANDIDATE_WAIT_S)
    out = []
    for f in futs:
        try:
            out.append(f.result(timeout=0) if f.done() else None)
        except Exception:
            out.append(None)
        f.cancel()
    return out


def find_candidates(title, artist, duration, typed=False):
    """Every enabled source, asked at the same time: (candidates best first, native aliases)."""
    natives = recover_native_meta(title, artist, duration)
    # For Apple Music's English/pinyin metadata, the original title often only
    # returns covers or irrelevant tracks. Once the native title+artist are known,
    # search candidates with those directly to keep the panel responsive.
    query_pairs = [(nt, na, 3) for nt, na in natives] + [(title, artist, 0)]
    jobs, meta = [], []
    for qtitle, qartist, penalty in query_pairs:
        # KuGou is a Chinese-only catalog and slow on Latin queries — skip it there.
        fns = [search_lrclib, search_petitlyrics, search_netease] + ([search_kugou] if has_cjk(qtitle) else [])
        if qtitle == title:
            fns.append(search_musixmatch)      # one Musixmatch search per lookup (it returns nothing when disabled)
        for fn in fns:
            jobs.append((fn, (qtitle, qartist, duration, 5)))
            meta.append((qtitle, qartist, penalty))
    rows, seen = [], set()
    for (qtitle, qartist, penalty), found in zip(meta, _gather(jobs)):
        for c in found or []:
            cid = c.get("id")
            if not cid or cid in seen:
                continue
            seen.add(cid)
            if not candidate_identity_matches_query(qtitle, qartist, duration, c, typed=typed):
                continue
            if qtitle != title:
                c["album"] = ((c.get("album") or "") + f" · 原名匹配: {qtitle}").strip(" ·")
                c["score"] = max(0, int(c.get("score") or 0) - penalty)
            rows.append(c)
    usable = _gather([(candidate_has_usable_lyrics, (c,)) for c in rows])
    cand = [c for c, ok in zip(rows, usable) if ok]
    cand.sort(key=lambda x: x.get("score", 0), reverse=True)
    return cand[:12], [nt for nt, _ in natives]


@app.route("/api/candidates")
@_limit_expensive
def api_candidates(typed=False):
    parsed = _song_query()
    if parsed is None:
        return jsonify({"ok": False, "error": "invalid_input"}), 400
    cand, aliases = find_candidates(*parsed, typed=typed)
    return jsonify({"ok": True, "candidates": cand, "aliases": aliases})


def romanize_lines(lines):
    """Per-line romanization (Japanese romaji, Korean Revised Romanization) aligned to `lines`,
    or None when the track has no kana or hangul. Local libraries only, no network."""
    texts = [t for _, t in lines]
    if any(_HANGUL.search(t or "") for t in texts):
        return [romanize_korean(t) if _HANGUL.search(t or "") else "" for t in texts]
    if _tagger and any(has_kana(t) for t in texts):
        return [romanize_japanese(t) if has_kana(t) or _KANJI.search(t or "") else "" for t in texts]
    return None


@app.route("/api/lyrics")
@_limit_expensive
def api_lyrics():
    parsed = _song_query(include_source=True)
    if parsed is None:
        return jsonify({"ok": False, "error": "invalid_input"}), 400
    title, artist, duration, source = parsed
    used, lines = get_lyrics(title, artist, duration, source)
    # `translatable` is False for Chinese lyrics under a Chinese target: the UI
    # hides the 翻译 button there, since translating would only duplicate them.
    translatable = bool(lines) and not (
        TRANSLATE_TARGET_LANG.lower().startswith("zh")
        and is_chinese_lyrics([t for _, t in lines]))
    return jsonify({"ok": True, "found": bool(lines), "instrumental": used == "instrumental",
                    "source": used, "lines": lines, "translatable": translatable,
                    "furigana": furigana_lines(lines) if lines else None,
                    "roman": romanize_lines(lines) if lines else None})


# ---------------- Song search: lyrics timing check, no Tesla ----------------
# A page behind the PIN login only. It makes no Tesla call and needs no linked Tesla. The two routes below
# are the lyric search and lyric fetch of the lyrics page, with their own modest per-address limit.
SEARCH_HTML = (Path(__file__).with_name("static") / "search.html").read_text(encoding="utf-8")
SEARCHES_PER_10_MIN = 30


@app.route("/search")
def search_page():
    return Response(SEARCH_HTML, mimetype="text/html", headers=_NO_STORE)


@app.route("/api/search/candidates")
def api_search_candidates():
    if not _rate("song_search", SEARCHES_PER_10_MIN, 600):
        return jsonify({"ok": False, "error": "too_many_attempts"}), 429
    return api_candidates(typed=True)


@app.route("/api/search/lyrics")
def api_search_lyrics():
    if not _rate("song_lyrics", SEARCHES_PER_10_MIN, 600):
        return jsonify({"ok": False, "error": "too_many_attempts"}), 429
    return api_lyrics()


@app.route("/api/translate", methods=["POST"])
@_limit_expensive
def api_translate():
    """Translate the current lyric lines (default -> Simplified Chinese)."""
    if not request.is_json:
        return jsonify({"ok": False, "error": "json_required"}), 415
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or not isinstance(body.get("lines", []), list):
        return jsonify({"ok": False, "error": "invalid_input"}), 400
    raw_lines = body.get("lines") or []
    if (len(raw_lines) > MAX_TRANSLATE_LINES
            or any(not isinstance(x, str) or len(x) > MAX_TRANSLATE_LINE_CHARS for x in raw_lines)):
        return jsonify({"ok": False, "error": "invalid_input"}), 400
    lines = list(raw_lines)
    if sum(len(x) for x in lines) > MAX_TRANSLATE_CHARS:
        return jsonify({"ok": False, "error": "invalid_input"}), 400
    tl = body.get("tl") or TRANSLATE_TARGET_LANG
    if (not isinstance(tl, str) or not re.fullmatch(r"[A-Za-z]{2,3}(?:-[A-Za-z]{2,8})?", tl)
            or tl.lower() != TRANSLATE_TARGET_LANG.lower()):
        return jsonify({"ok": False, "error": "invalid_input"}), 400
    if not lines:
        return jsonify({"ok": True, "trans": []})
    digest = hashlib.sha256(json.dumps(lines, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
    key = (tl.lower(), digest)
    with _trans_lock:
        cached = _trans_cache.get(key)
    if cached is not None and len(cached) == len(lines):
        return jsonify({"ok": True, "trans": cached, "cached": True})
    trans = translate_lines(lines, tl)
    # Cache only complete results. Provider timeouts/misaligned batches produce
    # blanks for non-empty source lines; caching those would preserve a transient
    # Google failure for six hours.
    complete = all(not source.strip() or bool(target.strip())
                   for source, target in zip(lines, trans))
    if complete:
        with _trans_lock:
            _trans_cache[key] = trans
    return jsonify({"ok": True, "trans": trans})


# ---------------- Per-device settings: one lyric offset added to every song ----
GLOBAL_OFFSET_LIMIT = 5.0


@app.route("/api/settings", methods=["GET", "POST"])
def api_settings():
    dev = g.device
    if request.method == "GET":
        off = (_device(dev) or {}).get("offset", 0)
        if not isinstance(off, (int, float)) or not math.isfinite(off):
            off = 0
        return jsonify({"globalOffset": off})
    body, err = _json_body()
    if err:
        return err
    try:
        off = round(float(body.get("globalOffset", 0)), 1)
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "invalid_input"}), 400
    if not math.isfinite(off) or abs(off) > GLOBAL_OFFSET_LIMIT:
        return jsonify({"ok": False, "error": "invalid_input"}), 400
    with _hub_lock:
        d = _hub_state()["devices"].get(dev)
        if d is not None:
            d["offset"] = off
            _hub_save()
    return jsonify({"ok": True})


# ---------------- "Wrong lyrics" reports -> GitHub issues (optional) ----
# Off unless REPORT_GITHUB_REPO and REPORT_GITHUB_TOKEN are set. An issue carries only
# what is needed to fix a match: the track as the car reports it, what was matched,
# the provider and the timing offset. Never the VIN, the account, IP addresses or
# tokens. One issue per track and source a day, at most MAX_REPORTS_PER_DAY a day.
_GH_SAFE_RE = re.compile(r"[`\r\n\t\x00-\x1f\x7f]")


def _gh_code(value, limit=200):
    """Inline code: keeps @mentions, links and Markdown in track names inert."""
    text = _GH_SAFE_RE.sub(" ", str(value if value is not None else "")).strip()[:limit]
    return "`" + text.replace("|", "\\|") + "`" if text else "—"     # \| keeps the table intact


def _report_issue(rep):
    title = f"歌词不对：{rep['title']}" + (f" — {rep['artist']}" if rep["artist"] else "")
    title = _GH_SAFE_RE.sub(" ", title)[:200]
    rows = [
        ("车上播放", f"{_gh_code(rep['title'])} — {_gh_code(rep['artist'])}"),
        ("时长", _gh_code(f"{rep['duration']:.0f} s" if rep["duration"] else "")),
        ("歌词源", _gh_code(rep["source"])),
        ("是否找到", "是" if rep["found"] else "否"),
        ("歌词行数", _gh_code(rep["lineCount"])),
        ("时间偏移", _gh_code(f"{rep['offset']:+.1f} s（本曲微调 + 全局）")),
    ]
    body = "| | |\n|---|---|\n" + "\n".join(f"| {k} | {v} |" for k, v in rows)
    if rep["note"]:
        body += "\n\n备注：" + _gh_code(rep["note"], MAX_REPORT_NOTE_CHARS)
    body += "\n\n<sub>由车机歌词页「歌词不对」按钮自动提交。</sub>"
    payload = {"title": title, "body": body}
    if REPORT_GITHUB_LABEL:
        payload["labels"] = [REPORT_GITHUB_LABEL]
    req = urllib.request.Request(
        f"https://api.github.com/repos/{REPORT_GITHUB_REPO}/issues",
        data=json.dumps(payload).encode(), method="POST",
        headers={"Authorization": "Bearer " + REPORT_GITHUB_TOKEN,
                 "Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28",
                 "Content-Type": "application/json",
                 "User-Agent": "tesla-hub-lyrics"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read(MAX_UPSTREAM_BYTES)).get("html_url", "")


def _load_reported():
    try:
        with open(REPORTED_FILE) as f:
            d = json.load(f)
            return d if isinstance(d, dict) else {}
    except Exception:
        return {}


@app.route("/api/report", methods=["POST"])
def api_report():
    if not REPORTS_ENABLED:
        return jsonify({"ok": False, "error": "reports_disabled"}), 404
    if not request.is_json:
        return jsonify({"ok": False, "error": "json_required"}), 415
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"ok": False, "error": "invalid_input"}), 400
    rep = {}
    for k, limit in (("title", MAX_TITLE_CHARS), ("artist", MAX_ARTIST_CHARS),
                     ("source", MAX_SOURCE_CHARS), ("note", MAX_REPORT_NOTE_CHARS)):
        v = body.get(k, "")
        if v is None:
            v = ""
        if not isinstance(v, str) or len(v) > limit:
            return jsonify({"ok": False, "error": "invalid_input"}), 400
        rep[k] = v.strip()
    if not rep["title"] or (rep["source"] and not _valid_source(rep["source"])):
        return jsonify({"ok": False, "error": "invalid_input"}), 400
    for key, low, high in (("duration", 0, MAX_DURATION_SECONDS), ("offset", -65, 65), ("lineCount", 0, 10000)):
        value = body.get(key) or 0
        try:
            value = float(value)
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "invalid_input"}), 400
        if not math.isfinite(value) or value < low or value > high:
            return jsonify({"ok": False, "error": "invalid_input"}), 400
        rep[key] = value
    rep["lineCount"] = int(rep["lineCount"])
    if body.get("found") is not None and not isinstance(body.get("found"), bool):
        return jsonify({"ok": False, "error": "invalid_input"}), 400
    rep["found"] = bool(body.get("found"))

    now = time.time()
    key = song_key(rep["title"], rep["artist"]) + "|" + rep["source"]
    # Claim the slot first (failed attempts count too, so a broken token is not retried
    # endlessly), then talk to GitHub outside the lock.
    with _reports_lock:
        seen = {k: t for k, t in _load_reported().items()
                if isinstance(t, (int, float)) and now - t < REPORT_DEDUPE_SECONDS}
        if key in seen:
            return jsonify({"ok": True, "duplicate": True})
        if len(seen) >= MAX_REPORTS_PER_DAY:
            return jsonify({"ok": False, "error": "too_many_reports"}), 429
        seen[key] = now
        try:
            _atomic_write_json(REPORTED_FILE, seen)
        except Exception:
            app.logger.exception("reported-file write failed")
            return jsonify({"ok": False, "error": "storage_unavailable"}), 500
    try:
        url = _report_issue(rep)
    except Exception:
        app.logger.exception("report issue failed")
        return jsonify({"ok": False, "error": "report_failed"}), 502
    return jsonify({"ok": True, "url": url})


@app.route("/healthz")
def healthz():
    return "ok"


@app.route("/")
def index():
    page = INDEX_HTML.replace("/*REPORTS*/false", "true", 1) if REPORTS_ENABLED else INDEX_HTML
    page = page.replace("/*BUILD*/", BUILD_ID, 1)
    return Response(page, mimetype="text/html")


# The in-car page (HTML, CSS and script in one file).
INDEX_HTML = (Path(__file__).with_name("static") / "index.html").read_text(encoding="utf-8")
# The phone page: type the code from the screen, sign in with Tesla.
PHONE_HTML = (Path(__file__).with_name("static") / "phone.html").read_text(encoding="utf-8")
# Changes whenever the in-car page changes; an open tab with another id reloads itself (see index.html).
BUILD_ID = hashlib.sha256(INDEX_HTML.encode()).hexdigest()[:12]

if __name__ == "__main__":
    app.run(host=BIND_HOST, port=BIND_PORT)
