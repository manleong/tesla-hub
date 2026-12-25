#!/usr/bin/env python3
"""Tesla "now playing" and synchronized-lyrics web page.

The app reads the current media state with a Tesla access token that comes from the
environment, a token file, or the PIN-protected /token phone page (optionally kept
fresh with a refresh token), and confidence-gates matches from several lyric
providers. Tesla calls are counted and capped per hour. Per-song preferences stay in
the browser; the global offset is stored on the server.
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


# Tesla API (Owner API or Fleet API host). Tokens: the token file (written by the
# /token phone page or by a refresh) wins over the environment seed values.
API_HOST = _env("TESLA_API_HOST", default="https://owner-api.teslamotors.com")
FORCED_VIN = _env("TESLA_VIN").strip()
ENV_ACCESS_TOKEN = _env("TESLA_ACCESS_TOKEN").strip()
ENV_REFRESH_TOKEN = _env("TESLA_REFRESH_TOKEN").strip()
# Refresh endpoint + client id: "ownerapi" on auth.tesla.com for tokens made by Tesla
# Auth style apps; a Fleet API app uses fleet-auth.prd.vn.cloud.tesla.com and its own id.
TESLA_TOKEN_URL = _env("TESLA_TOKEN_URL", default="https://auth.tesla.com/oauth2/v3/token")
TESLA_CLIENT_ID = _env("TESLA_CLIENT_ID", default="ownerapi")
# Hard cap on Tesla API calls in any rolling hour (vehicle_data and the car list).
MAX_CALLS_PER_HOUR = int(_env("TESLA_MAX_CALLS_PER_HOUR", default="120"))
# Hard cap per calendar month (UTC), kept across restarts. Fleet API gives a $10 monthly
# credit = 5000 data calls at $0.002 (every status below 500 is billed, 408 included);
# 4000 leaves headroom for the car list, rounding and a billing month that differs by hours.
MAX_CALLS_PER_MONTH = int(_env("TESLA_MAX_CALLS_PER_MONTH", default="4000"))
# Phone sign-in. Default: the owner-API client ("ownerapi") with PKCE; the phone pastes
# back the address Tesla's login ends on. With TESLA_CLIENT_SECRET + TESLA_REDIRECT_URI
# (your own Fleet API app) Tesla redirects to this server and nothing is pasted.
TESLA_AUTH_URL = _env("TESLA_AUTH_URL", default="https://auth.tesla.com/oauth2/v3/authorize")
TESLA_CLIENT_SECRET = _env("TESLA_CLIENT_SECRET").strip()
TESLA_REDIRECT_URI = _env("TESLA_REDIRECT_URI").strip()
TESLA_SCOPE = _env("TESLA_SCOPE")
OWNER_REDIRECT_URI = "https://auth.tesla.com/void/callback"
# PIN for the /token page. Unset or shorter than 6 characters = the page is off.
TOKEN_PAGE_PIN = _env("TOKEN_PAGE_PIN")

# Runtime data files (live on the mounted /data volume).
SETTINGS_FILE = _env("SETTINGS_FILE", default="/data/settings.json")
REPORTED_FILE = _env("REPORTED_FILE", default="/data/reported.json")
TOKEN_FILE = _env("TOKEN_FILE", default="/data/tesla-token.json")
SESSIONS_FILE = _env("SESSIONS_FILE", default="/data/sessions.json")
# Login for the page and every API (except /healthz). Off only when your own proxy already
# logs people in. TRUST_PROXY=1: the server sits behind exactly one reverse proxy that sets
# X-Forwarded-For / X-Forwarded-Proto (needed for per-address PIN limits and the Secure cookie).
LOGIN_REQUIRED = _env("LYRICS_LOGIN", default="on").lower() not in ("off", "0", "false", "no")
TRUST_PROXY = _env("TRUST_PROXY", default="0").lower() in ("1", "true", "yes", "on")
CALLS_FILE = _env("CALLS_FILE", default="/data/tesla-calls.json")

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
    if request.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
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

    def __len__(self):
        with self._lock:
            for key in list(self._data):
                try:
                    self._get(key)
                except KeyError:
                    pass
            return len(self._data)

_tok_lock = threading.Lock()
_settings_lock = threading.Lock()
_reports_lock = threading.Lock()
_state_lock = threading.Lock()
_state_refresh_lock = threading.Lock()
_expensive_slots = threading.BoundedSemaphore(3)
# Provider work outlives the HTTP request when a faster source wins. Keep both
# running and queued work globally bounded so anonymous callers cannot create an
# unbounded number of background threads/futures.
_provider_pool = concurrent.futures.ThreadPoolExecutor(max_workers=6, thread_name_prefix="lyrics-provider")
_provider_slots = threading.BoundedSemaphore(10)
_calls_lock = threading.Lock()
# shortcut: call counts live in memory and reset on restart; persist them if that matters.
_calls = {"day": "", "today": 0, "recent": collections.deque(), "why": ""}
_month = {"key": None, "used": 0}
_refresh_state = {"last_try": 0.0}
_pin_fails = {}          # client address -> deque of wrong-PIN times
_vin_cache = {"vin": FORCED_VIN or None}
_lyrics_cache = BoundedTTLCache(512, 24 * 3600)
_candidate_usable_cache = BoundedTTLCache(2048, 6 * 3600)
# Short-TTL cache for /api/state so bursts (scheduled poll + visibilitychange,
# extra tabs, retries) collapse into one Owner API vehicle_data hit. The browser
# already advances lyrics locally, so a couple seconds of staleness is invisible.
_state_cache = {"data": None, "ts": 0.0}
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
    return (provider in {"lrclib", "netease", "kugou", "petitlyrics"}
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


# ---------------- Tesla token + media ----------------
_TOKEN_RE = re.compile(r"[A-Za-z0-9._~+/=-]{20,8192}")


def _jwt_exp(token):
    """Expiry (unix seconds) of a JWT access token, or None when it is not a JWT."""
    try:
        payload = token.split(".")[1]
        data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        exp = data.get("exp")
        return float(exp) if isinstance(exp, (int, float)) else None
    except Exception:
        return None


def _load_tokens():
    if _unsaved:
        return {"access": _unsaved["access"], "refresh": _unsaved["refresh"], "vin": "", "updated": 0}
    try:
        with open(TOKEN_FILE, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and (data.get("access") or data.get("refresh")):
            return {"access": data.get("access") or "", "refresh": data.get("refresh") or "",
                    "vin": data.get("vin") or "", "updated": data.get("updated") or 0}
    except Exception:
        pass
    return {"access": ENV_ACCESS_TOKEN, "refresh": ENV_REFRESH_TOKEN, "vin": "", "updated": 0}


_KEEP = object()


def _save_tokens(access, refresh, vin=_KEEP):
    """Write the token file. The chosen vehicle is kept unless `vin` is given."""
    if vin is _KEEP:
        vin = _load_tokens()["vin"]
    _atomic_write_json(TOKEN_FILE, {"access": access or "", "refresh": refresh or "",
                                    "vin": vin or "", "updated": time.time()})
    _unsaved.clear()


def _token_store_writable():
    """True when a file can be created and replaced next to TOKEN_FILE. Checked before a
    refresh: Tesla's refresh token is single use, so if the new one could not be saved it
    would be lost and the car signed out."""
    directory = os.path.dirname(TOKEN_FILE) or "."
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


_unsaved = {}       # tokens Tesla issued that the file refused: kept in memory, saved again at the next write


def _refresh_access(refresh):
    """Trade the refresh token for a new pair. Tesla refresh tokens may be single use,
    so the token file is proven writable first, and the new pair is written before it is used.
    Caller holds _tok_lock."""
    if not _token_store_writable():
        app.logger.error("token file not writable: refresh skipped so the single-use refresh token is not lost")
        raise RuntimeError("token_store_unwritable")
    _refresh_state["last_try"] = time.time()
    form = {"grant_type": "refresh_token", "client_id": TESLA_CLIENT_ID, "refresh_token": refresh}
    if TESLA_CLIENT_ID == "ownerapi":
        form["scope"] = "openid email offline_access"
    body = urllib.parse.urlencode(form).encode()
    _, txt = _http(TESLA_TOKEN_URL, data=body,
                   headers={"Content-Type": "application/x-www-form-urlencoded"}, timeout=15)
    data = json.loads(txt)
    access = data.get("access_token") or ""
    if not _TOKEN_RE.fullmatch(access):
        raise RuntimeError("refresh returned no access token")
    new_refresh = data.get("refresh_token") or refresh
    try:
        _save_tokens(access, new_refresh)
    except Exception:
        _unsaved.update(access=access, refresh=new_refresh)     # never lose the new single-use token
        app.logger.error("new tokens could not be saved; kept in memory")
    return access


def get_access(force_refresh=False):
    """Current access token; refreshes it when a refresh token is known and the access
    token is missing, expires within 5 minutes, or was just rejected (force_refresh)."""
    with _tok_lock:
        tok = _load_tokens()
        access, refresh = tok["access"], tok["refresh"]
        exp = _jwt_exp(access) if access else None
        stale = not access or (exp is not None and exp - time.time() < 300)
        # At most one refresh attempt a minute, so a dead refresh token is not hammered.
        if refresh and (stale or force_refresh) and time.time() - _refresh_state["last_try"] > 60:
            try:
                access = _refresh_access(refresh)
            except Exception as e:
                app.logger.error("token refresh failed")   # keep a still-valid pasted token
                if not access or (exp is not None and exp <= time.time()):
                    if isinstance(e, urllib.error.HTTPError) and e.code in (400, 401, 403):
                        raise RuntimeError("login_required")   # refresh token dead: sign in again
                    raise
        if not access:
            raise RuntimeError("no Tesla access token")
        return access


def _month_used_locked():
    """Calls made this UTC month. Loaded from CALLS_FILE on first use and again when the
    month changes, so a restart does not hand out a fresh allowance. Caller holds _calls_lock."""
    key = time.strftime("%Y-%m", time.gmtime())
    if _month["key"] != key:
        used = 0
        try:
            with open(CALLS_FILE, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and data.get("month") == key and isinstance(data.get("used"), int):
                used = max(0, data["used"])
        except Exception:
            pass
        _month.update(key=key, used=used)
    return _month["used"]


def _take_call():
    """Claim one Tesla API call under the hour and month caps. False = a cap is reached
    (_calls["why"] says which). Every call counts, answered or not: Tesla bills every
    status below 500. The month counter is saved before the call is made."""
    with _calls_lock:
        now = time.time()
        day = time.strftime("%Y-%m-%d")
        if _calls["day"] != day:
            _calls.update(day=day, today=0)
        recent = _calls["recent"]
        while recent and now - recent[0] >= 3600:
            recent.popleft()
        used = _month_used_locked()
        if used >= MAX_CALLS_PER_MONTH:
            _calls["why"] = "month_cap"
            return False
        if len(recent) >= MAX_CALLS_PER_HOUR:
            _calls["why"] = "call_cap"
            return False
        recent.append(now)
        _calls["today"] += 1
        _month["used"] = used + 1
        try:
            _atomic_write_json(CALLS_FILE, {"month": _month["key"], "used": _month["used"]})
        except Exception:
            app.logger.error("call counter not saved")   # still counted in memory
        return True


def _call_stats():
    with _calls_lock:
        now = time.time()
        today = _calls["today"] if _calls["day"] == time.strftime("%Y-%m-%d") else 0
        hour = sum(1 for t in _calls["recent"] if now - t < 3600)
        used = _month_used_locked()
        return {"today": today, "hour": hour, "cap": MAX_CALLS_PER_HOUR,
                "month": used, "month_cap": MAX_CALLS_PER_MONTH,
                "month_left": max(0, MAX_CALLS_PER_MONTH - used)}


class CallCapReached(Exception):
    def __init__(self, why="call_cap"):
        super().__init__(why)
        self.why = why


def _tesla_get(path, access):
    if not _take_call():
        raise CallCapReached(_calls.get("why", "call_cap"))
    return _http(API_HOST + path, headers={"Authorization": "Bearer " + access})


@app.route("/api/usage")
def api_usage():
    """Tesla call counters. Costs no Tesla call."""
    return jsonify({"ok": True, "calls": _call_stats()})


def get_vin(access):
    chosen = _load_tokens()["vin"]       # picked on the phone page; wins over the env VIN
    if chosen:
        return chosen
    if _vin_cache["vin"]:
        return _vin_cache["vin"]
    _, txt = _tesla_get("/api/1/vehicles", access)
    arr = json.loads(txt).get("response") or []
    if arr:
        _vin_cache["vin"] = arr[0]["vin"]
    return _vin_cache["vin"]


def _store_state(data):
    with _state_lock:
        _state_cache["data"] = data
        _state_cache["ts"] = time.time()
    return data


def _state_reply(data, status=200, **extra):
    """State answers carry the Tesla call counter; errors stay a bare {ok, error}."""
    if not data.get("ok"):
        return jsonify(data), status
    return jsonify({**data, **extra, "calls": _call_stats()}), status


@app.route("/api/state")
def api_state():
    now = time.time()
    with _state_lock:
        cached = _state_cache["data"]
        age = now - _state_cache["ts"]
    if cached is not None and age < STATE_TTL:
        return _state_reply(cached)

    # Only one request performs the Tesla API refresh. Other tabs receive a
    # recent stale value, or wait on a cold start and reuse the completed result.
    acquired = _state_refresh_lock.acquire(blocking=False)
    if not acquired:
        if cached is not None and age < STATE_STALE_TTL:
            return _state_reply(cached)
        with _state_refresh_lock:
            pass
        with _state_lock:
            cached = _state_cache["data"]
            age = time.time() - _state_cache["ts"]
        if cached is not None and age < STATE_STALE_TTL:
            return _state_reply(cached)
        return _state_reply({"ok": False, "error": "upstream_unavailable"}, 502)

    try:
        access = get_access()
        vin = get_vin(access)
        if not vin:
            return _state_reply({"ok": False, "error": "no_vehicle"})
        path = f"/api/1/vehicles/{vin}/vehicle_data?endpoints=" + urllib.parse.quote("vehicle_state")
        try:
            try:
                _, txt = _tesla_get(path, access)
            except urllib.error.HTTPError as e:
                if e.code != 401 or not _load_tokens()["refresh"]:
                    raise
                _, txt = _tesla_get(path, get_access(force_refresh=True))   # one retry after a refresh
        except urllib.error.HTTPError as e:
            if e.code in (408, 405):  # asleep / unavailable
                return _state_reply(_store_state({"ok": True, "online": False}))
            if e.code == 401:
                return _state_reply({"ok": False, "error": "not_signed_in",
                                     "updated": _load_tokens()["updated"]})
            raise
        vs = (json.loads(txt).get("response") or {}).get("vehicle_state") or {}
        mi = vs.get("media_info") or {}
        return _state_reply(_store_state({
            "ok": True, "online": True,
            "playing": (mi.get("media_playback_status") == "Playing"),
            "status": mi.get("media_playback_status"),
            "title": mi.get("now_playing_title") or "",
            "artist": mi.get("now_playing_artist") or "",
            "album": mi.get("now_playing_album") or "",
            "source": mi.get("now_playing_source") or "",
            "elapsed": (mi.get("now_playing_elapsed") or 0) / 1000.0,
            "duration": (mi.get("now_playing_duration") or 0) / 1000.0,
            "ts": time.time(),
        }))
    except CallCapReached as cap:
        if cached is not None:
            return _state_reply(cached, capped=True, cap_reason=cap.why)
        return _state_reply({"ok": False, "error": cap.why}, 429)
    except Exception as e:
        if str(e) == "token_store_unwritable":
            return _state_reply({"ok": False, "error": "token_store_unwritable"}, 503)
        if str(e) in ("login_required", "no Tesla access token"):
            return _state_reply({"ok": False, "error": "not_signed_in", "updated": _load_tokens()["updated"]})
        app.logger.error("state refresh failed: %s", type(e).__name__)   # never the token
        if cached is not None and age < STATE_STALE_TTL:
            return _state_reply(cached)
        return _state_reply({"ok": False, "error": "upstream_unavailable"}, 502)
    finally:
        _state_refresh_lock.release()


# ---------------- Phone page: paste a new token (PIN protected) ----------------
PIN_FAIL_LIMIT = 5            # wrong PINs tolerated per PIN_FAIL_WINDOW, for all callers together
PIN_FAIL_WINDOW = 15 * 60


def _token_page_enabled():
    return len(TOKEN_PAGE_PIN) >= 6


def _token_status():
    tok = _load_tokens()
    return {"configured": bool(tok["access"] or tok["refresh"]),
            "expires_at": _jwt_exp(tok["access"]) if tok["access"] else None,
            "has_refresh": bool(tok["refresh"]),
            "vehicle": bool(tok["vin"] or FORCED_VIN), "updated": tok["updated"],
            "store_writable": _token_store_writable()}


def _json_body_with_pin(check_pin=True):
    """(body, None) for a JSON object from someone allowed in, else (None, error response).
    Allowed = a signed-in session, or the right PIN. Wrong PINs are counted per client address
    (PIN_FAIL_LIMIT per PIN_FAIL_WINDOW), so a stranger locks only himself out, and a session
    never needs the PIN. A right PIN also starts a session (the cookie)."""
    if not _token_page_enabled():
        return None, (jsonify({"ok": False, "error": "token_page_disabled"}), 404)
    if not request.is_json:
        return None, (jsonify({"ok": False, "error": "json_required"}), 415)
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return None, (jsonify({"ok": False, "error": "invalid_input"}), 400)
    if check_pin and not (LOGIN_REQUIRED and _has_session()):
        now, ip = time.time(), _client_ip()
        with _tok_lock:
            fails = _pin_fails.setdefault(ip, collections.deque())
            while fails and now - fails[0] >= PIN_FAIL_WINDOW:
                fails.popleft()
            if len(_pin_fails) > 1000:
                for k in [k for k, v in _pin_fails.items() if not v]:
                    del _pin_fails[k]
            if len(fails) >= PIN_FAIL_LIMIT:
                return None, (jsonify({"ok": False, "error": "too_many_attempts"}), 429)
            pin = body.get("pin")
            if not isinstance(pin, str) or not hmac.compare_digest(pin.encode(), TOKEN_PAGE_PIN.encode()):
                fails.append(now)
                return None, (jsonify({"ok": False, "error": "wrong_pin"}), 403)
        if LOGIN_REQUIRED:
            g.issue_session = True
    return body, None


@app.route("/api/token/status")
def api_token_status():
    authed = not LOGIN_REQUIRED or _has_session()
    if not authed:      # a stranger learns only that the page exists
        return jsonify({"ok": True, "enabled": _token_page_enabled(), "authed": False})
    return jsonify({"ok": True, "enabled": _token_page_enabled(), "authed": True, **_token_status()})


@app.route("/api/token", methods=["POST"])
def api_token():
    if not _token_page_enabled():
        return jsonify({"ok": False, "error": "token_page_disabled"}), 404
    body, err = _json_body_with_pin()
    if err:
        return err
    kind = body.get("kind")
    token = body.get("token")
    token = "".join(token.split()) if isinstance(token, str) else ""
    if kind not in ("access", "refresh") or not _TOKEN_RE.fullmatch(token):
        return jsonify({"ok": False, "error": "invalid_input"}), 400
    try:
        with _tok_lock:
            if kind == "access":
                _save_tokens(token, _load_tokens()["refresh"])
            else:
                _refresh_access(token)      # proves the refresh token works and stores the new pair
    except Exception:
        app.logger.error("token update failed (%s)", kind)
        return jsonify({"ok": False, "error": "refresh_failed" if kind == "refresh" else "storage_unavailable"}), 502
    with _state_lock:
        _state_cache.update(data=None, ts=0.0)
    return jsonify({"ok": True, **_token_status()})


@app.route("/token")
def token_page():
    return Response(TOKEN_HTML, mimetype="text/html")


@app.route("/api/token/qr.svg")
def token_qr():
    """QR code of the /token page URL, made locally. The page sends its own URL so a
    path prefix added by a reverse proxy is kept; only an http(s) .../token URL is drawn."""
    url = (request.args.get("u") or "").strip()
    parts = urllib.parse.urlsplit(url)
    hosts = {request.host, request.headers.get("X-Forwarded-Host", "").split(",")[-1].strip()} if TRUST_PROXY else {request.host}
    if (len(url) > 300 or parts.scheme not in ("http", "https") or parts.netloc not in hosts
            or not parts.path.endswith("/token") or parts.fragment
            or (parts.query and not re.fullmatch(r"pair=[A-Za-z0-9_-]{6,40}", parts.query))):
        return jsonify({"ok": False, "error": "invalid_input"}), 400
    out = io.BytesIO()
    qrcode.make(url, image_factory=qrcode.image.svg.SvgPathImage, box_size=8, border=2).save(out)
    return Response(out.getvalue(), mimetype="image/svg+xml")


# ---------------- Login for the page and every API (car signs in once by QR) ----------------
# Everything except /healthz and the sign-in routes below needs the `hub_session` cookie.
# The car gets it by showing a pairing QR code that a phone approves (PIN, or an already
# signed-in phone); the cookie then lasts SESSION_DAYS, so nobody types in the car.
# Wrong PINs are counted per client address, so a stranger cannot lock the owner out, and an
# already signed-in phone never needs the PIN.
SESSION_COOKIE = "hub_session"
SESSION_DAYS = 180
MAX_SESSIONS = 20
PAIR_TTL = 10 * 60
PAIR_MAX_PENDING = 10
PAIR_STARTS_PER_HOUR = 30
_sess_lock = threading.Lock()
_sessions = None            # sha256(token) -> {"created": ts}; loaded from SESSIONS_FILE on first use
_pairs = {}                 # pairing code -> {"poll": sha256(secret), "created": ts, "approved": bool}
_pair_starts = {}           # client address -> deque of start times

# Reachable without a session. Each of them is harmless on its own: static pages, PIN-checked
# routes, routes that need the secret `sid`/pairing secret, or Tesla's redirect carrying `state`.
OPEN_PATHS = {"/healthz", "/token", "/api/token/status", "/api/token/qr.svg", "/api/token",
              "/api/auth/pair/start", "/api/auth/pair/poll", "/api/auth/pair/approve", "/api/auth/login",
              "/api/login/start", "/api/login/finish", "/api/login/vehicles", "/api/login/vehicle",
              "/auth/tesla/callback"}


def _client_ip():
    """Address used for PIN and pairing limits. Behind one reverse proxy (TRUST_PROXY=1) the
    last X-Forwarded-For entry, the one the proxy added, is the real client."""
    if TRUST_PROXY:
        last = request.headers.get("X-Forwarded-For", "").split(",")[-1].strip()
        if last:
            return last
    return request.remote_addr or "?"


def _is_https():
    return request.is_secure or (TRUST_PROXY and request.headers.get("X-Forwarded-Proto", "") == "https")


def _sha(s):
    return hashlib.sha256(s.encode()).hexdigest()


def _sessions_loaded():
    """Caller holds _sess_lock."""
    global _sessions
    if _sessions is None:
        _sessions = {}
        try:
            with open(SESSIONS_FILE, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                _sessions = {k: v for k, v in data.items() if isinstance(v, dict) and isinstance(v.get("created"), (int, float))}
        except Exception:
            pass
    return _sessions


def _session_create():
    token = secrets.token_urlsafe(32)
    with _sess_lock:
        sessions = _sessions_loaded()
        now = time.time()
        for k in [k for k, v in sessions.items() if now - v["created"] > SESSION_DAYS * 86400]:
            del sessions[k]
        while len(sessions) >= MAX_SESSIONS:
            del sessions[min(sessions, key=lambda k: sessions[k]["created"])]
        sessions[_sha(token)] = {"created": now}
        try:
            _atomic_write_json(SESSIONS_FILE, sessions)
        except Exception:
            app.logger.error("sessions not saved")      # the session still works until a restart
    return token


def _has_session():
    if "has_session" not in g:
        tok = request.cookies.get(SESSION_COOKIE, "")
        ok = False
        if tok and len(tok) < 200:
            with _sess_lock:
                rec = _sessions_loaded().get(_sha(tok))
            ok = bool(rec) and time.time() - rec["created"] <= SESSION_DAYS * 86400
        g.has_session = ok
    return g.has_session


@app.before_request
def _require_login():
    if not LOGIN_REQUIRED or request.path in OPEN_PATHS or _has_session():
        return None
    if request.path in ("/", "/index.html") and request.method == "GET":
        return Response(LOGIN_HTML, mimetype="text/html", headers={"Cache-Control": "no-store"})
    return jsonify({"ok": False, "error": "login_required"}), 401


@app.after_request
def _issue_session_cookie(response):
    if g.get("issue_session"):
        response.set_cookie(SESSION_COOKIE, _session_create(), max_age=SESSION_DAYS * 86400, httponly=True,
                            samesite="Lax", secure=_is_https(), path="/")
    return response


def _pair_get(pid):
    """Pending pairing `pid`, expired ones dropped. Caller holds _login_lock."""
    now = time.time()
    for k in [k for k, v in _pairs.items() if now - v["created"] > PAIR_TTL]:
        del _pairs[k]
    return _pairs.get(pid) if isinstance(pid, str) else None


@app.route("/api/auth/pair/start", methods=["POST"])
def api_pair_start():
    """The car asks for a pairing code to show as a QR code; `poll` is its private secret."""
    if not _token_page_enabled():
        return jsonify({"ok": False, "error": "token_page_disabled"}), 404
    ip, now = _client_ip(), time.time()
    with _login_lock:
        q = _pair_starts.setdefault(ip, collections.deque())
        while q and now - q[0] > 3600:
            q.popleft()
        if len(q) >= PAIR_STARTS_PER_HOUR:
            return jsonify({"ok": False, "error": "too_many_attempts"}), 429
        q.append(now)
        if len(_pair_starts) > 1000:
            _pair_starts.clear()
        _pair_get("")
        while len(_pairs) >= PAIR_MAX_PENDING:
            del _pairs[min(_pairs, key=lambda k: _pairs[k]["created"])]
        pid, poll = secrets.token_urlsafe(6), secrets.token_urlsafe(32)
        _pairs[pid] = {"poll": _sha(poll), "created": now, "approved": False}
    return jsonify({"ok": True, "pid": pid, "poll": poll, "ttl": PAIR_TTL})


@app.route("/api/auth/pair/approve", methods=["POST"])
def api_pair_approve():
    """The phone approves a pairing code: with the PIN, or with its own session."""
    body, err = _json_body_with_pin()
    if err:
        return err
    with _login_lock:
        pair = _pair_get(body.get("pid"))
        if pair is None:
            return jsonify({"ok": False, "error": "login_expired"}), 403
        pair["approved"] = True
    return jsonify({"ok": True})


@app.route("/api/auth/pair/poll", methods=["POST"])
def api_pair_poll():
    body = request.get_json(silent=True) if request.is_json else None
    if not isinstance(body, dict):
        return jsonify({"ok": False, "error": "invalid_input"}), 400
    with _login_lock:
        pair = _pair_get(body.get("pid"))
        secret = body.get("poll")
        if pair is None or not isinstance(secret, str) or not hmac.compare_digest(pair["poll"], _sha(secret)):
            return jsonify({"ok": False, "error": "login_expired"}), 403
        if not pair["approved"]:
            return jsonify({"ok": True, "approved": False})
        del _pairs[body["pid"]]
    g.issue_session = True
    return jsonify({"ok": True, "approved": True})


@app.route("/api/auth/login", methods=["POST"])
def api_auth_login():
    """PIN straight to a session (a phone or PC; the car can use it too if you do not mind typing)."""
    body, err = _json_body_with_pin()
    if err:
        return err
    g.issue_session = True
    return jsonify({"ok": True})


LOGIN_HTML = (Path(__file__).with_name("static") / "login.html").read_text(encoding="utf-8")


# ---------------- Phone sign-in: car QR -> phone -> Tesla login -> tokens on the server ----------------
# Tesla's own login page handles the password; this server only ever sees the one-time
# authorization code and the tokens it is traded for. The PIN is checked once, at
# /api/login/start; the random `sid` it returns then stands for "PIN passed" for 15 minutes.
LOGIN_TTL = 15 * 60
LOGIN_MAX_PENDING = 5
_logins = {}          # sid -> {"verifier", "created", "access", "vehicles"}
_login_lock = threading.Lock()


def _fleet_login():
    return bool(TESLA_CLIENT_SECRET and TESLA_REDIRECT_URI and TESLA_CLIENT_ID != "ownerapi")


def _login_redirect_uri():
    return TESLA_REDIRECT_URI if _fleet_login() else OWNER_REDIRECT_URI


def _login_get(sid):
    """The pending login for `sid`, or None. Expired ones are dropped. Caller holds _login_lock."""
    now = time.time()
    for k in [k for k, v in _logins.items() if now - v["created"] > LOGIN_TTL]:
        del _logins[k]
    return _logins.get(sid) if isinstance(sid, str) else None


def _pkce_pair():
    verifier = secrets.token_urlsafe(64)[:86]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return verifier, challenge


def _login_exchange(code, verifier):
    """Trade an authorization code for tokens (stored by the caller). Raises on failure."""
    form = {"grant_type": "authorization_code", "client_id": TESLA_CLIENT_ID, "code": code,
            "redirect_uri": _login_redirect_uri(), "code_verifier": verifier}
    if _fleet_login():
        form["client_secret"] = TESLA_CLIENT_SECRET
        form["audience"] = API_HOST
    _, txt = _http(TESLA_TOKEN_URL, data=urllib.parse.urlencode(form).encode(),
                   headers={"Content-Type": "application/x-www-form-urlencoded"}, timeout=15)
    data = json.loads(txt)
    access, refresh = data.get("access_token") or "", data.get("refresh_token") or ""
    if not _TOKEN_RE.fullmatch(access) or not _TOKEN_RE.fullmatch(refresh):
        raise RuntimeError("login returned no tokens")
    return access, refresh


def _login_finish_code(sid, code):
    """Exchange `code` for the pending login `sid` and store the tokens at once: Tesla
    invalidates the account's older refresh token as soon as a new one exists."""
    with _login_lock:
        pending = _login_get(sid)
        verifier = pending["verifier"] if pending else None
    if not verifier:
        return "login_expired"
    try:
        access, refresh = _login_exchange(code, verifier)
        with _tok_lock:
            _save_tokens(access, refresh, vin="")
    except Exception as e:
        app.logger.error("login exchange failed: %s", type(e).__name__)   # never the code or tokens
        return "login_failed"
    with _login_lock:
        pending = _login_get(sid)
        if pending:
            pending.update(access=access, vehicles=None)
    _vin_cache["vin"] = FORCED_VIN or None
    with _state_lock:
        _state_cache.update(data=None, ts=0.0)
    return None


@app.route("/api/login/start", methods=["POST"])
def api_login_start():
    body, err = _json_body_with_pin()
    if err:
        return err
    verifier, challenge = _pkce_pair()
    sid = secrets.token_urlsafe(24)
    with _login_lock:
        _login_get("")                                   # drop expired
        while len(_logins) >= LOGIN_MAX_PENDING:
            del _logins[min(_logins, key=lambda k: _logins[k]["created"])]
        _logins[sid] = {"verifier": verifier, "created": time.time(), "access": "", "vehicles": None}
    scope = TESLA_SCOPE or ("openid vehicle_device_data offline_access" if _fleet_login()
                            else "openid email offline_access")
    q = {"client_id": TESLA_CLIENT_ID, "redirect_uri": _login_redirect_uri(), "response_type": "code",
         "scope": scope, "state": sid, "code_challenge": challenge, "code_challenge_method": "S256",
         "locale": "en-US", "prompt": "login"}
    return jsonify({"ok": True, "sid": sid, "mode": "redirect" if _fleet_login() else "paste",
                    "url": TESLA_AUTH_URL + "?" + urllib.parse.urlencode(q)})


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


@app.route("/api/login/finish", methods=["POST"])
def api_login_finish():
    """Owner-API mode: the phone pastes the address Tesla's login ended on."""
    body, err = _json_body_with_pin(check_pin=False)
    if err:
        return err
    sid = body.get("sid")
    with _login_lock:
        known = _login_get(sid) is not None
    if not known:
        return jsonify({"ok": False, "error": "login_expired"}), 403
    code = _code_from_paste(body.get("url"), sid)
    if not code:
        return jsonify({"ok": False, "error": "invalid_input"}), 400
    failed = _login_finish_code(sid, code)
    if failed:
        return jsonify({"ok": False, "error": failed}), 502 if failed == "login_failed" else 403
    return jsonify({"ok": True, **_token_status()})


@app.route("/auth/tesla/callback")
def auth_tesla_callback():
    """Fleet API mode: Tesla sends the browser here. Back to the phone page afterwards."""
    sid = request.args.get("state", "")
    code = request.args.get("code", "")
    if not (_fleet_login() and code and re.fullmatch(r"[A-Za-z0-9._~-]{10,2048}", code)):
        return Response("Sign-in failed. Close this page and try again.", 400, mimetype="text/plain")
    failed = _login_finish_code(sid, code)
    if failed:
        return Response("Sign-in failed (%s). Close this page and try again." % failed, 400, mimetype="text/plain")
    resp = Response("", 302)
    resp.headers["Location"] = "../../token"      # this route is two levels deep, so this is the /token page
    return resp


def _list_vehicles(sid):
    """[{id, name}] for the pending login, one Tesla call (cached for the login's life)."""
    with _login_lock:
        pending = _login_get(sid)
        if pending is None or not pending["access"]:
            return None
        if pending["vehicles"] is not None:
            return pending["vehicles"]
        access = pending["access"]
    _, txt = _tesla_get("/api/1/vehicles", access)
    cars = []
    for v in (json.loads(txt).get("response") or []):
        if isinstance(v, dict) and re.fullmatch(r"[A-Z0-9]{17}", str(v.get("vin") or "")):
            cars.append({"id": v["vin"], "name": str(v.get("display_name") or "Tesla")[:40],
                         "tail": v["vin"][-4:]})
    with _login_lock:
        pending = _login_get(sid)
        if pending is not None:
            pending["vehicles"] = cars
    return cars


def _choose_vehicle(sid, vin):
    with _tok_lock:
        tok = _load_tokens()
        _save_tokens(tok["access"], tok["refresh"], vin=vin)
    _vin_cache["vin"] = vin
    with _state_lock:
        _state_cache.update(data=None, ts=0.0)
    with _login_lock:
        _logins.pop(sid, None)


@app.route("/api/login/vehicles", methods=["POST"])
def api_login_vehicles():
    """After sign-in: the account's cars. A single car is chosen at once; with several the
    phone picks one through /api/login/vehicle."""
    body, err = _json_body_with_pin(check_pin=False)
    if err:
        return err
    sid = body.get("sid")
    try:
        cars = _list_vehicles(sid)
    except CallCapReached as cap:
        return jsonify({"ok": False, "error": cap.why}), 429
    except Exception as e:
        app.logger.error("vehicle list failed: %s", type(e).__name__)
        return jsonify({"ok": False, "error": "upstream_unavailable"}), 502
    if cars is None:
        return jsonify({"ok": False, "error": "login_expired"}), 403
    if not cars:
        return jsonify({"ok": False, "error": "no_vehicle"}), 404
    if len(cars) == 1:
        _choose_vehicle(sid, cars[0]["id"])
        return jsonify({"ok": True, "chosen": cars[0]["name"], "vehicles": []})
    return jsonify({"ok": True, "chosen": None, "vehicles": cars})


@app.route("/api/login/vehicle", methods=["POST"])
def api_login_vehicle():
    body, err = _json_body_with_pin(check_pin=False)
    if err:
        return err
    sid, vin = body.get("sid"), body.get("id")
    with _login_lock:
        pending = _login_get(sid)
        cars = pending["vehicles"] if pending else None
    if cars is None:
        return jsonify({"ok": False, "error": "login_expired"}), 403
    car = next((c for c in cars if c["id"] == vin), None)
    if car is None:
        return jsonify({"ok": False, "error": "invalid_input"}), 400
    _choose_vehicle(sid, car["id"])
    return jsonify({"ok": True, "chosen": car["name"]})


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
    headers = {"User-Agent": "tesla-hub-lyrics (+https://github.com/lyp04/tesla-hub)"}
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
    headers = {"User-Agent": "tesla-hub-lyrics (+https://github.com/lyp04/tesla-hub)"}
    _, txt = _http(f"https://lrclib.net/api/get/{urllib.parse.quote(str(lid), safe='')}", headers=headers, timeout=16)
    return json.loads(txt).get("syncedLyrics")


def search_lrclib(title, artist, duration, limit=5):
    headers = {"User-Agent": "tesla-hub-lyrics (+https://github.com/lyp04/tesla-hub)"}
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
    _, txt = _http(f"https://music.163.com/api/song/lyric?id={urllib.parse.quote(str(sid), safe='')}&lv=-1&kv=-1&tv=-1", headers=h, timeout=5)
    lrc = (json.loads(txt).get("lrc") or {}).get("lyric") or ""
    return lrc if _TS.search(lrc) else None


def search_netease(title, artist, duration, limit=5):
    h = {"Referer": "https://music.163.com/", "User-Agent": "Mozilla/5.0 (X11; Linux x86_64)",
         "Cookie": "appver=2.0.2"}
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
                       headers={"User-Agent": "tesla-hub-lyrics (+https://github.com/lyp04/tesla-hub)"}, timeout=timeout)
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


SOURCES = {"musixmatch": fetch_musixmatch, "lrclib": fetch_lrclib, "netease": fetch_netease,
           "kugou": fetch_kugou, "petitlyrics": fetch_petitlyrics}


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


if os.environ.get("DISABLE_MXM_WARMUP") != "1":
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
            raw = (fetch_lrclib_id(sid) if name == "lrclib" else
                   fetch_netease_id(sid) if name == "netease" else
                   fetch_kugou_id(sid) if name == "kugou" else
                   fetch_petitlyrics_id(sid) if name == "petitlyrics" else None)
        except Exception:
            raw = None
        if raw:
            lines = parse_lrc(raw)
            if usable_lyrics(lines):
                _lyrics_cache[key] = lines
                return source, lines
        return None, []
    # chosen source first, then always fall back to the others until one hits
    base = ["musixmatch", "lrclib", "petitlyrics", "netease", "kugou"]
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


def candidate_identity_matches_query(title, artist, duration, candidate):
    """Keep loose provider rows from showing lyrics for a different song.

    A provider search can return a perfectly lyric-bearing but unrelated song
    by the same/near title. Usability alone is not enough for the picker: the row
    must also match the queried track identity.
    """
    source = candidate.get("source") or (candidate.get("id") or "").split(":", 1)[0]
    if source not in {"netease", "kugou", "petitlyrics"}:
        return True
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
        raw = (fetch_lrclib_id(sid) if name == "lrclib" else
               fetch_netease_id(sid) if name == "netease" else
               fetch_kugou_id(sid) if name == "kugou" else
               fetch_petitlyrics_id(sid) if name == "petitlyrics" else None)
        ok = bool(raw and usable_lyrics(parse_lrc(raw)))
    except Exception:
        # A provider timeout is not evidence that lyrics do not exist. Do not
        # turn a transient failure into a six-hour negative cache entry.
        return False
    _candidate_usable_cache[cid] = ok
    return ok


@app.route("/api/candidates")
@_limit_expensive
def api_candidates():
    parsed = _song_query()
    if parsed is None:
        return jsonify({"ok": False, "error": "invalid_input"}), 400
    title, artist, duration = parsed
    cand = []
    seen = set()
    natives = recover_native_meta(title, artist, duration)
    # For Apple Music's English/pinyin metadata, the original title often only
    # returns covers or irrelevant tracks. Once the native title+artist are known,
    # search candidates with those directly to keep the panel responsive.
    query_pairs = [(nt, na, 3) for nt, na in natives] + [(title, artist, 0)]
    for qtitle, qartist, penalty in query_pairs:
        # KuGou is a Chinese-only catalog and slow on Latin queries — skip it there.
        fns = (search_lrclib, search_petitlyrics, search_netease, search_kugou) if has_cjk(qtitle) else (search_lrclib, search_petitlyrics, search_netease)
        for fn in fns:
            try:
                for c in fn(qtitle, qartist, duration, limit=5):
                    cid = c.get("id")
                    if not cid or cid in seen:
                        continue
                    seen.add(cid)
                    if not candidate_identity_matches_query(qtitle, qartist, duration, c):
                        continue
                    if not candidate_has_usable_lyrics(c):
                        continue
                    if qtitle != title:
                        c["album"] = ((c.get("album") or "") + f" · 原名匹配: {qtitle}").strip(" ·")
                        c["score"] = max(0, int(c.get("score") or 0) - penalty)
                    cand.append(c)
            except Exception:
                pass
    cand.sort(key=lambda x: x.get("score", 0), reverse=True)
    return jsonify({"ok": True, "candidates": cand[:12], "aliases": [nt for nt, _ in natives]})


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


# ---------------- Global settings: one lyric offset added to every song ----
GLOBAL_OFFSET_LIMIT = 5.0


def _load_settings():
    try:
        with open(SETTINGS_FILE) as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


@app.route("/api/settings", methods=["GET", "POST"])
def api_settings():
    if request.method == "GET":
        off = _load_settings().get("globalOffset", 0)
        if not isinstance(off, (int, float)) or not math.isfinite(off):
            off = 0
        return jsonify({"globalOffset": off})
    if not request.is_json:
        return jsonify({"ok": False, "error": "json_required"}), 415
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"ok": False, "error": "invalid_input"}), 400
    try:
        off = round(float(body.get("globalOffset", 0)), 1)
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "invalid_input"}), 400
    if not math.isfinite(off) or abs(off) > GLOBAL_OFFSET_LIMIT:
        return jsonify({"ok": False, "error": "invalid_input"}), 400
    with _settings_lock:
        settings = _load_settings()
        settings["globalOffset"] = off
        _atomic_write_json(SETTINGS_FILE, settings)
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
    for key, low, high in (("duration", 0, MAX_DURATION_SECONDS), ("offset", -15, 15), ("lineCount", 0, 10000)):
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
    return Response(page, mimetype="text/html")


# The in-car page (HTML, CSS and script in one file).
INDEX_HTML = (Path(__file__).with_name("static") / "index.html").read_text(encoding="utf-8")
# The phone page for pasting a new Tesla token.
TOKEN_HTML = (Path(__file__).with_name("static") / "token.html").read_text(encoding="utf-8")

if __name__ == "__main__":
    app.run(host=BIND_HOST, port=BIND_PORT)
