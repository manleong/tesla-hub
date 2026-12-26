# tesla-hub

**[中文说明](#中文说明)** · [Quick start](#quick-start) · [Configuration](#configuration) ·
[Lyrics](#lyrics) · [bilibili mirror](#bilibili-mirror) · [Data and privacy](#data-and-privacy) ·
[Development](#development) · [Security](SECURITY.md)

Pages for the Tesla in-car browser, running next to a [TeslaMate](https://github.com/teslamate-org/teslamate)
installation:

- **Menu** (`menu/`): an app-style launcher with a clock, a 继续观看 (continue watching)
  banner and tiles for the lyrics, the bilibili mirror, TeslaMate and Grafana.
- **Lyrics** (`lyrics/`): synced lyrics for whatever the car is playing. Any number of cars can
  use one server: each screen signs in to its own Tesla account from a phone (QR code, no app
  password), with low-call read modes. Formerly `teslamate-lyrics`.
- **bilibili mirror** (`bili/`): the bilibili desktop site through a reverse proxy, adapted
  to the car's browser: Chinese UI, page scaled to the ~800 px window, wide player, a tab
  back to the menu, and video drawn on a canvas.

[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

> [!IMPORTANT]
> - The bilibili mirror has no login of its own. Publish it **only** behind a reverse proxy
>   with authentication (an example with nginx + oauth2-proxy is in `deploy/`). The mirror
>   carries your bilibili login; anyone who can reach it uses your account. The lyrics
>   service is different: it can be public, see [Lyrics only](#lyrics-only-no-teslamate).
> - The bilibili mirror is for personal use with your own account. Do not host it for
>   others. bilibili's terms of service apply.
> - Do not watch video while driving.

Not affiliated with Tesla, TeslaMate or bilibili.

## Requirements

- For lyrics: nothing to configure. Each user signs in to their own Tesla account, see [Lyrics only](#lyrics-only-no-teslamate)
- Docker Engine with Compose v2
- A reverse proxy with HTTPS in front (nginx, Caddy, …); for the mirror also a login (oauth2-proxy,
  Cloudflare Access, …)
- For the bilibili mirror: a residential internet connection. bilibili answers datacenter
  IP addresses with a 412 risk-control page.

## Quick start

```bash
git clone https://github.com/lyp04/tesla-hub.git /opt/tesla-hub
cd /opt/tesla-hub

cp .env.example .env && chmod 600 .env      # optional: caps, TESLA_ALLOWED_VINS, COOKIE_PATH, ...
sudo install -d -m 700 -o 10001 -g 10001 data/lyrics
sudo install -d -m 700 -o 10002 -g 10002 data/bili

docker compose up -d --build
curl -f http://127.0.0.1:8475/healthz; curl -f http://127.0.0.1:8490/__bili/healthz
```

Only the mirror? Start just that service: `docker compose up -d --build bili`.

### Lyrics only (no TeslaMate)

The lyrics service needs no Tesla token in `.env`. A **PIN login** (`TOKEN_PAGE_PIN`, 6+ characters)
sits in front of everything; behind it, every browser (a car
screen, a phone, a laptop) is its own **device**: it signs in to its own Tesla account, picks its own
car, and keeps its own lyric offset and call counters. Nobody can read or change another device's
car, state or token.

```bash
BIND_ADDR=0.0.0.0 docker compose up -d --build lyrics
```

- **PIN login (first level)**: without the login cookie only `/healthz` and the login page's own
  routes answer (`/login`, `/api/auth/status`, `/api/auth/pair/start`, `/api/auth/pair/poll`,
  `/api/auth/login`, `/api/auth/qr.svg`). Everything else, the car page, `/phone`, all APIs and the
  Tesla callback, gets the login page (pages) or 401 (APIs). **No PIN set = closed** (503 with a
  message). `LYRICS_LOGIN=off` turns the gate off, only for a proxy that logs people in. Wrong PINs
  are counted per address: 5 in 15 minutes lock that address. The login cookie (`hub_login`) lasts 180
  days, is HttpOnly and uses `COOKIE_PATH`; all addresses are relative, so a sub-path such as
  `/lyrics/` works.
- **One path with one QR** (the car page does this by itself when it is not signed in):
  1. On the car: the login page shows a QR code and **4 characters**. (Typing the PIN on the screen
     also works.)
  2. On the phone: scan the QR code and type the PIN. A phone that is already logged in skips this.
  3. The same phone page continues to that screen's Tesla sign-in: type the 4 characters, tap
     **Sign in with Tesla**. No second QR, no second PIN. A phone that scans the car's Tesla QR
     before it has logged in is asked for the PIN first and comes back to the same page.
  4. The car page moves on by itself to the lyrics. A car that already has its Tesla linked goes from
     the PIN straight to the lyrics.
  Then:
  3. Log in on Tesla's own page; your password is only ever typed there. Tesla then shows a
     "Page Not Found" page (default mode): copy the address at the top, go back and tap **Paste
     the address**. It reads the clipboard; if the browser refuses, a box appears to paste into.
     In Fleet mode nothing is pasted.
  4. If the account has several cars, tap the one this screen is in. The car page continues by
     itself. The phone does not need to stay signed in to anything.
  - **Two cars on one account**: sign the second screen in the same way and pick the other car.
    **Different accounts**: each screen simply signs in to its own. **Switch car** and **Sign out**
    are in the info panel (歌词信息) on the car page. Signing out the last screen of an account
    deletes that account's tokens from the server.
  - **Why the 4 characters**: they are not in the QR code. A link someone sends you cannot connect
    your Tesla account to their screen (or theirs to yours) unless you can read the code off that
    screen. Five wrong codes kill the link; ten wrong codes from one address lock that address for
    15 minutes.
  - **Accounts shared by screens**: Tesla's refresh token is single use, so tokens belong to the
    account, not the screen. Every screen on an account uses the same stored pair, one refresh at a
    time; a second sign-in on the account replaces the pair for all of its screens.
  - **Tesla login modes**:
  - **Default (owner-API login, `client_id=ownerapi`, PKCE)**: since 2026 Tesla only accepts the redirect `tesla://auth/callback` for this client; `https://auth.tesla.com/void/callback` gives \"The 'redirect_uri' supplied is not registered for this 'client_id'\" ([Powerwall-Dashboard #762](https://github.com/jasonacox/Powerwall-Dashboard/discussions/762), [tesla_auth](https://github.com/adriankumpf/tesla_auth/blob/main/src/auth.rs), [TeslaPy](https://github.com/tdorssers/TeslaPy/blob/master/teslapy/__init__.py)). A phone browser cannot show or copy a `tesla://` address, so the phone page now makes the token path the main one: install the free iPhone app *Auth app for Tesla* (needs iOS 26 or newer; no Android app verified), sign in there, copy the Refresh token, paste it on the phone page. The server renews it. Works only as long as Tesla keeps the owner API alive.
  - **Fleet API login ("Sign in with Tesla")**: you register an app at developer.tesla.com for one
    domain (`TESLA_FLEET_DOMAIN`, default `car.example.com`; Allowed Origin `https://<domain>`,
    Redirect URI `https://<domain>/lyrics/`), host the public key at
    `https://<domain>/.well-known/appspecific/com.tesla.3p.public-key.pem` for as long as the app is
    used, register the domain once (`deploy/register-tesla-domain.sh`), and set `TESLA_CLIENT_ID`,
    `TESLA_CLIENT_SECRET`, `TESLA_FLEET_DOMAIN`, `TESLA_REDIRECT_URI` (see `.env.example`). The button
    shows on every host: a phone that started on another host (e.g. `car.example.net`) comes back from
    Tesla to the domain's redirect URI, and is then sent back to its own host with a one-time ticket.
    The domain is needed for sign-in and registration; daily use works on any host, and token
    refresh is done by the server. Sources: [third-party tokens](https://developer.tesla.com/docs/fleet-api/authentication/third-party-tokens),
    [owner login flow](https://tesla-api.timdorr.com/api-basics/authentication). Neither flow
    has been run against a real Tesla account here; the tests use stubbed answers.
  - **Paste a token instead** (second way in, on the same phone page, for when Tesla's login does not
    work): still type the 4 characters first, then paste an access token (about 8 hours; renewed only
    if that account already has a refresh token here) or a refresh token (the server renews it and
    stores each new single-use one). The car is picked automatically as above. The server asks Tesla
    to accept an access token before it trusts who it names, so a made-up token cannot attach someone
    else's account to your screen. It is per screen, like the normal sign-in.
  - `TESLA_ACCESS_TOKEN`, `TESLA_REFRESH_TOKEN` and `TESLA_VIN` are gone: a token in `.env` would be
    shared by every visitor. `TOKEN_PAGE_PIN` and `LYRICS_LOGIN` are the PIN login above.
- **Read modes** (button next to 同步): **歌尾** (default) makes two reads per song, one about a
  third of the way in (catches a skip, seek or pause made early) and one when the song should
  end (the next song); between reads the lyrics follow a local clock. **手动** reads only when you
  press 同步; **实时** is the old polling every few seconds. No reads while the page is hidden,
  the song is paused, or the car sleeps: press 同步 to resume. About 40 reads an hour (3-minute
  songs); an hour a day is about 1200 a month.
- **Tesla call limits**, all counted in `data/lyrics/hub.json`, so a restart does not reset them:
  per screen `TESLA_MAX_CALLS_PER_HOUR` (default 120) and `TESLA_MAX_CALLS_PER_MONTH` (default
  4000, calendar month UTC); per Tesla account `TESLA_MAX_CALLS_PER_ACCOUNT_MONTH` (default 8000,
  all its screens together); for the whole server `TESLA_MAX_CALLS_TOTAL_MONTH` (default 20000).
  The page shows `API 本月 used/limit · 剩 left`, where left is what remains under the tightest cap. Fleet API pays $10 of calls each month ($0.002 each, 5000
  calls); every answer below HTTP 500 is billed, a 408 "asleep" included. Tesla facts to plan
  for ([billing](https://developer.tesla.com/docs/fleet-api/billing-and-limits),
  [announcements](https://developer.tesla.com/docs/fleet-api/announcements), read 2026-12-26):
  Fleet API access must be requested and approved first; an app with no payment method on file
  is disabled (the billing limit starts at 0), so add a card and set a small billing limit; the
  $10 credit is monthly. Tesla also says calls to vehicle APIs it does not list "will be phased
  out" and that using them can cost you Fleet access, so the default owner-API login is the
  riskier long-term route. In 实时 mode the page reads every 3 s: about 1200 calls an hour, the
  4000 monthly limit is gone in about 3 hours; use it only to test.
- **After a skip or seek the lyrics stay on the old song until the next read**: the page cannot
  know without asking the car. 歌尾 catches it at the check read (about a third into the song)
  or at the song end; press **同步** right after a skip (the page says so next to the button).
  Likewise, when the car sleeps or you pause, the page stops reading: wake the car, start the
  music, press 同步.
- A public port means the Tesla login address and the device cookie cross the internet: put HTTPS in
  front (a reverse proxy with a certificate), never plain HTTP.

### Public use

The lyrics page can be open to everyone: it hands each new browser a device cookie (`hub_device`,
random, kept hashed on the server) and nothing else works without it. A device that is not signed
in is answered without any Tesla call. What stops abuse:

- Limits: `MAX_DEVICES` (default 300; devices that never signed in are replaced oldest first, signed-in
  ones never are, a full server says so), `MAX_ACCOUNTS` (100), `MAX_DEVICES_PER_ACCOUNT` (8; the one
  unused longest is signed out), 60 new devices, 30 QR codes and 30 phone sign-ins per hour per
  client address, and the call caps above.
- **Allowed cars** (who may connect): put your cars in a text file, one VIN per line, `#` starts a
  comment ([`config/allowed-cars.example.txt`](config/allowed-cars.example.txt)). The file is read on
  every use, so an edit takes effect at once with no restart, and removing a VIN also stops screens
  that are already signed in with that car (they show "not allowed" and make no Tesla call). While the
  file exists it is the whole list (an empty list allows no car). If it exists but cannot be read, no
  car is allowed and the log says `NO car is allowed`. No file = `TESLA_ALLOWED_VINS` in `.env`
  (comma separated, empty = any car). The compose file mounts `./config` read-only at `/config`
  (`ALLOWED_VINS_FILE`, default `/config/allowed-cars.txt`).
- `TRUST_PROXY=1` behind exactly one reverse proxy that appends the client address to
  `X-Forwarded-For` (nginx: `proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for`), or all
  limits count the proxy as one client.
- `COOKIE_PATH`: behind a sub-path such as `/lyrics/` set `COOKIE_PATH=/lyrics/`, so the cookie is
  not sent to the other apps on the same host.
- Do not put the lyrics location behind your own login if you want others to use it; keep the login
  for the bilibili mirror (see [`deploy/nginx.conf.example`](deploy/nginx.conf.example)).

HTTPS in four steps (Caddy gets and renews the certificate by itself):

1. Point a host name (e.g. `lyrics.example.com`) at your router's public address and forward
   ports 80 and 443 to the machine that runs Caddy.
2. `.env`: `BIND_ADDR=127.0.0.1` and `TRUST_PROXY=1`. Then `docker compose up -d --build lyrics`.
3. Put this in `/etc/caddy/Caddyfile`: `lyrics.example.com { reverse_proxy 127.0.0.1:8475 }`
4. `sudo systemctl reload caddy`, then open `https://lyrics.example.com` in the car.

No domain or no open ports? Use [Tailscale](https://tailscale.com) or a Cloudflare Tunnel
instead of forwarding ports, or keep the port on your LAN. Do not publish port 8475 itself over
plain HTTP. Delete `data/lyrics/hub.json` to sign every screen out. Create the data folder first so
the server can write it: `sudo install -d -m 700 -o 10001 -g 10001 data/lyrics`. If it cannot, the
page says so and the server refuses to refresh a Tesla token (a refresh token is single use and
would be lost).

### Allowed cars on the NAS (DSM)

Compose runs the container as uid 10001, which DSM does not know, so the folder and the file must be
readable by "Everyone" (read only). In `/volume1/personal/Docker Project/tesla-hub/`, next to `docker-compose.yml`:

1. Make a folder `config` (File Station: Create > Create folder). Copy `config/allowed-cars.example.txt`
   into it and rename the copy to `allowed-cars.txt`. Put your VINs in it (File Station: right-click >
   Open with Text Editor).
2. Right-click the `config` folder > Properties > Permission > Create: User or group **Everyone**, tick
   **Read** (all of it), tick "Apply to this folder, sub-folders and files", Save. Check `allowed-cars.txt`
   shows the same permission.
3. In `docker-compose.yml` the lyrics service has `- ./config:/config:ro` under `volumes:` (mounted as a folder,
   not a single file, so File Station's save-as-new-file edits are seen).
4. `docker compose up -d --build lyrics` once. After that, edit `allowed-cars.txt` any time: no restart.
5. Check: `docker logs tesla-hub-lyrics 2>&1 | grep allowed-cars` shows `allowed-cars file loaded: N car(s)`
   after the first request that needs the list. If it says `cannot be read` or `NO car is allowed`,
   the permission in step 2 is missing: no car can connect until fixed (it fails closed on purpose).

### Updating from the single-login version (PIN, `tesla-token.json`)

Nothing is migrated on purpose: the old token belonged to one person and must not become every
visitor's. After updating, the car shows the QR code once; sign in as above.

1. Copy the new `lyrics/` folder and `docker-compose.yml`, then `docker compose up -d --build lyrics`.
2. In `.env` delete `TESLA_ACCESS_TOKEN`, `TESLA_REFRESH_TOKEN`, `TESLA_VIN` (unused now); keep `TOKEN_PAGE_PIN` and `LYRICS_LOGIN`; add `COOKIE_PATH=/lyrics/` behind a sub-path and keep `TRUST_PROXY=1`.
3. `data/lyrics` stays owned by uid/gid 10001. The new `hub.json` is created there.
4. Create the allowed-cars file as above (without it any car may connect).
5. After the first sign-in delete `data/lyrics/tesla-token.json`, `sessions.json`, `settings.json`
   and `tesla-calls.json`. They are ignored, and the first holds a live refresh token.

### Reverse proxy and login

Put a reverse proxy with a login in front, see [`deploy/nginx.conf.example`](deploy/nginx.conf.example):

- one host name (e.g. `car.example.com`) serves the menu at `/`, the lyrics at `/lyrics/`
  and `/bili-last` for the menu's banner; TeslaMate and Grafana can live there too;
- the mirror needs a host name of its own (e.g. `bilibili.example.com`): bilibili's pages
  expect to sit at the root.

With oauth2-proxy and any OpenID Connect provider:

```bash
cp deploy/oauth2-proxy.cfg.example deploy/oauth2-proxy.cfg     # issuer, client id, host names
echo you@example.com > deploy/emails.txt                          # who may sign in
printf 'OAUTH2_PROXY_CLIENT_SECRET=%s\nOAUTH2_PROXY_COOKIE_SECRET=%s\n' \
  'secret-from-your-provider' "$(openssl rand -base64 32 | tr -- '+/' '-_')" > oauth2-proxy.env
chmod 600 oauth2-proxy.env
cp deploy/docker-compose.override.example.yml docker-compose.override.yml
docker compose up -d
```

Register `https://<each host>/oauth2/callback` as redirect URLs with the provider. The
mirror never forwards the login proxy's cookies (`LOCAL_COOKIES`, matched by prefix) or
headers (`X-Forwarded-*`, `X-Auth-Request-*`, `CF-*`, `Authorization`) to bilibili.

### Menu

Copy `menu/menu-config.example.js` to `menu/menu-config.js` and set the links; tiles
without a link are hidden. Set `MENU_URL` in `.env` to the menu's address to get the tab
back to it on bilibili pages.

## Configuration

All settings are in `.env` (see [`.env.example`](.env.example)); each service only receives
its own.

| Variable | Default | Purpose |
| --- | --- | --- |
| `ALLOWED_VINS_FILE` | `/config/allowed-cars.txt` | Allowed cars, one VIN per line, editable without a restart; while it exists it replaces `TESLA_ALLOWED_VINS` |
| `TESLA_ALLOWED_VINS` | empty | Comma separated VINs, used only when that file is missing; empty = any car |
| `TOKEN_PAGE_PIN` | empty = closed | PIN of the login in front of everything (6+ characters) |
| `LYRICS_LOGIN` | `on` | `off` only behind a proxy that already logs people in |
| `COOKIE_PATH` | `/` | Path of the login and device cookies; `/lyrics/` behind that sub-path |
| `MAX_DEVICES`, `MAX_ACCOUNTS`, `MAX_DEVICES_PER_ACCOUNT` | `300`, `100`, `8` | Stored screens, Tesla accounts, screens per account |
| `TESLA_API_HOST` | Owner API | Or a Fleet API host, e.g. `https://fleet-api.prd.na.vn.cloud.tesla.com` |
| `TESLA_TOKEN_URL`, `TESLA_CLIENT_ID` | `auth.tesla.com`, `ownerapi` | Where the refresh token is traded |
| `TESLA_MAX_CALLS_PER_HOUR` | `120` | Hard cap on Tesla calls per screen in any hour |
| `TESLA_MAX_CALLS_PER_MONTH` | `4000` | Per screen and calendar month (UTC), kept across restarts |
| `TESLA_MAX_CALLS_PER_ACCOUNT_MONTH`, `TESLA_MAX_CALLS_TOTAL_MONTH` | `8000`, `20000` | Per Tesla account, and for the whole server, per month |
| `TESLA_CLIENT_SECRET`, `TESLA_REDIRECT_URI` | off, `https://<TESLA_FLEET_DOMAIN>/lyrics/` | Fleet API phone sign-in (see above); no secret = owner-API login |
| `TESLA_FLEET_DOMAIN` | `car.example.com` | The Fleet app's domain (Allowed Origin, partner registration, hosted public key) |
| `TRANSLATE_TARGET_LANG` | `zh-CN` | Target language of the optional lyric translation |
| `REPORT_GITHUB_REPO`, `REPORT_GITHUB_TOKEN` | off | "Wrong lyrics" button files GitHub issues, see below |
| `REPORT_GITHUB_LABEL` | `lyrics-mismatch` | Label for those issues |
| `MENU_URL` | off | Menu address for the tab on bilibili pages |
| `LOCAL_COOKIES` | `_oauth2_proxy` | Your login proxy's cookies; never forwarded to bilibili |
| `BIND_ADDR` | `127.0.0.1` | Address the services listen on |
| `LYRICS_PORT`, `BILI_PORT` | `8475`, `8490` | Ports |

Host-specific additions (for example an oauth2-proxy container) go into a
`docker-compose.override.yml`, which Compose loads automatically and Git ignores; see
`deploy/docker-compose.override.example.yml`.

## Lyrics

The lyrics service signs each screen in to its own Tesla account (see [Lyrics only](#lyrics-only-no-teslamate)), asks
Tesla's Owner API (or Fleet API) for the car's media state, and matches time-coded lyrics.

```text
phone QR sign-in ── Tesla token ──► lyrics ──► Tesla API (capped) ──► what is playing
                                            ├──► lyric providers ──► timed lyrics
                                            ├──► iTunes catalog  ──► native titles
                                            └──► in-car page     ──► local clock, smooth scrolling
```

- **Providers**: Musixmatch, LRCLIB, PetitLyrics, NetEase and KuGou. Results are checked
  against title, artist and duration; no lyrics is preferred over lyrics of the wrong
  recording. 可选歌词源 lists the other usable matches.
- **Native titles**: when the car reports a romanized or translated title, the original
  CJK title and artist are recovered from the iTunes catalog.
- **Furigana** for Japanese lyrics, and an optional **translation** (Google's free
  endpoint) into `TRANSLATE_TARGET_LANG`.
- **Timing**: the page advances its own clock between state polls and holds small backward
  corrections, so lines do not jump back. 微调 shifts one song (stored in the browser);
  全局延迟 in 歌词信息 shifts every song (stored on the server, `data/lyrics/settings.json`).
- **Wrong lyrics** (optional): with `REPORT_GITHUB_REPO` and `REPORT_GITHUB_TOKEN` set,
  歌词信息 gets a 歌词不对 button that opens a GitHub issue with the track as the car reports
  it, the lyric source, the line count and the timing offset. Nothing else: no VIN, account
  or IP address. Values are quoted so track names cannot add links or mentions. At most one
  issue per track and source a day, and ten a day in total. Use a
  [fine-grained token](https://github.com/settings/personal-access-tokens) limited to that
  repository with *Issues: read and write*.

Add `?mock=1` to the page URL for a synthetic demo without a car.

Japanese and Korean titles and artists match across scripts (kanji/kana/hangul against the
romanized names Apple Music or YouTube Music show), and a **Aa** button shows romaji or Korean
romanization under each line (Japanese: fugashi, already used for furigana; Korean: built-in
rules; no extra download, approximate for unusual words).

In 实时 mode the page asks for the car's media state every few seconds while it is open,
and the service asks Tesla's API (`vehicle_data`); 歌尾 and 手动 ask far less. A sleeping car is not woken up,
but an open page keeps querying an awake one. Tesla is moving third-party access to its
Fleet API; the Owner API may stop working. The lyric providers are used through their
public web endpoints, not official APIs, and may block or change them at any time.

## bilibili mirror

```text
car browser ── https://bilibili.example.com ── reverse proxy (login) ── bili (127.0.0.1:8490) ── bilibili
```

**URL mapping.** bilibili spreads a page over many hosts; the proxy puts them on one origin.

| real URL | on the mirror |
| --- | --- |
| `https://www.bilibili.com/video/BV…` | `/video/BV…` |
| `https://api.bilibili.com/x/…` | `/__h/api.bilibili.com/x/…` (resource form) |
| `https://search.bilibili.com/all?keyword=…` | `/all?keyword=…&__vh=search.bilibili.com` (page form) |

Pages of non-www hosts sit at the root because their front-end routers read
`location.pathname`; `__vh` tells the proxy which host they belong to. Static files on
`*.hdslb.com` are not proxied: that CDN allows cross-origin use, and the page's referrer
policy is forced to `same-origin` because the CDN rejects foreign referrers.

**Page bootstrap** (`bili/static/boot.js`, injected first into every page) rewrites what
bilibili's scripts do: request URLs, element URLs, `document.cookie`, history and window
navigation (everything stays in one tab). It also adapts the pages to the car's browser:
it reports Chinese as the browser language (the car reports English, and bilibili would
switch to its English site), scales the page to fit windows narrower than 1100 px, keeps
bilibili's control bar intact under that scaling, and adds the tab back to the menu.

**Login.** bilibili's own QR-code login works through the mirror. Its cookies stay in a
server-side jar (`data/bili/cookies.json`, mode 600); HttpOnly cookies such as `SESSDATA`
never reach the browser.

**Canvas player** (`bili/static/player.js`). bilibili's player keeps choosing streams,
fetching segments and drawing its controls and danmaku. Underneath, `MediaSource` is
replaced: video samples are decoded with WebCodecs and drawn onto a canvas over the
`<video>` element; the audio goes unchanged into a real `MediaSource` behind a hidden
`<audio>`, whose clock the picture follows, so media keys and the steering wheel buttons
pause and resume. The proxy offers bilibili only H.264 video and AAC audio streams, which
is what the canvas player decodes. Open a page with `?native=1` to use the browser's own
player; `localStorage["bili-debug"]="1"` logs to the console.

**Continue watching.** The player reports the page and position every 15 s and on pause
(`/__bili/now`, kept in `data/bili/last.json`); `/__bili/last` serves it to the menu's
banner and `/__bili/resume` opens it again. Playback diagnostics (decoder errors, stalls,
a summary every 30 s) are posted to `/__bili/report` and written to the container log:
`docker logs tesla-hub-bili 2>&1 | grep car-report`.

## Data and privacy

| What | Where |
| --- | --- |
| Secrets (GitHub token, Fleet client secret) | `.env` (git-ignored) |
| Devices (cookie hash, chosen car, lyric offset, call counts) and, per Tesla account, its access and refresh token | `data/lyrics/hub.json` (mode 0600) |
| bilibili login cookies | `data/bili/cookies.json` |
| Last bilibili video and position | `data/bili/last.json` |
| Musixmatch guest token, recently reported tracks | `data/lyrics/` |
| Per-song lyric source and offset | the car browser's `localStorage` |

There is no analytics. Normal operation sends track metadata to the lyric providers and
the iTunes catalog, lyric text to the translation endpoint when translation is on, and
reports to GitHub only when that is configured. Keep `data/` private.

## Development

```bash
python3 -m venv .venv && . .venv/bin/activate && pip install -r lyrics/requirements.txt
python lyrics/tests/run_security_hardening_test.py
python lyrics/tests/run_candidate_filter_test.py
python lyrics/tests/run_token_page_test.py
python lyrics/tests/run_cjk_matching_test.py
python lyrics/tests/run_auth_test.py
node lyrics/tests/run_lyrics_sync_test.js       # no npm install needed
python lyrics/tests/live_probe.py               # optional, needs network: live hit counts for 40 songs
```

`DISABLE_MXM_WARMUP=1` (set by the tests) skips fetching a Musixmatch guest token at
start-up. `test/` is a headless-browser harness for the menu, the lyrics page and the mirror
(screenshots, console errors, playback checks, CPU profiles); see [`test/README.md`](test/README.md).

## Security

See [SECURITY.md](SECURITY.md).

## 中文说明

tesla-hub 是给特斯拉车机浏览器用的几个页面，和 [TeslaMate](https://github.com/teslamate-org/teslamate)
跑在同一台机器上：

- **车机菜单**（`menu/`）：像手机桌面的启动页，有时钟、「继续观看」横幅，以及歌词、哔哩哔哩、
  TeslaMate、Grafana 几个图标。
- **歌词**（`lyrics/`）：车里正在放的歌的同步歌词。不需要 TeslaMate：每块屏幕用手机扫码、输入屏幕上的 4 位代码、登录自己的 Tesla 账号并选车，
  互不影响（两辆车、两个账号都可以），服务器自己续期令牌；读取模式「歌尾 / 手动 / 实时」可省 API 次数。支持多个歌词源、日文假名注音、可选翻译；「微调」调单首歌，「歌词信息」里的「全局延迟」调所有歌；
  可选的「歌词不对」按钮会自动提一个 GitHub issue（只含歌名、歌手、歌词源和时间偏移）。原来是单独的
  `teslamate-lyrics` 项目。
- **B 站镜像**（`bili/`）：通过反向代理访问 B 站电脑版，并针对车机浏览器做了适配：中文界面、按约 800
  像素的窗口整页缩放、默认宽屏、回菜单的悬浮标签、画布播放画面、声音交给浏览器播放（方向盘可以暂停）。

**必须注意**

- 两个服务都没有自己的登录。只能放在带登录的反向代理后面（`deploy/` 里有 nginx + oauth2-proxy 的例子）。
  B 站镜像带着你的 B 站登录，能访问它的人就是在用你的账号。
- B 站镜像只供自己用自己的账号，不要给别人用，B 站的用户协议照样适用。
- 开车时不要看视频。
- 和特斯拉、TeslaMate、B 站都没有关系；Tesla Owner API 和各歌词源都不是官方开放接口，随时可能变化或失效。

**快速部署**

```bash
git clone https://github.com/lyp04/tesla-hub.git /opt/tesla-hub && cd /opt/tesla-hub
cp .env.example .env && chmod 600 .env      # 可选：调用上限、TESLA_ALLOWED_VINS、COOKIE_PATH 等；不需要 PIN，车机页面扫码登录
sudo install -d -m 700 -o 10001 -g 10001 data/lyrics
sudo install -d -m 700 -o 10002 -g 10002 data/bili
docker compose up -d --build
```

数据库账号建议按上文 [Database access](#database-access) 单独建一个只读的；反向代理和登录见
[Reverse proxy and login](#reverse-proxy-and-login)；菜单链接复制 `menu/menu-config.example.js` 为
`menu/menu-config.js` 后修改。只想用 B 站镜像：`docker compose up -d --build bili`。

## License

MIT, see [LICENSE](LICENSE). bilibili, Tesla, the lyric providers and the translation
endpoint have their own terms; their APIs may change without notice.
