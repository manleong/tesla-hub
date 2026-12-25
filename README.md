# tesla-hub

**[中文说明](#中文说明)** · [Quick start](#quick-start) · [Configuration](#configuration) ·
[Lyrics](#lyrics) · [bilibili mirror](#bilibili-mirror) · [Data and privacy](#data-and-privacy) ·
[Development](#development) · [Security](SECURITY.md)

Pages for the Tesla in-car browser, running next to a [TeslaMate](https://github.com/teslamate-org/teslamate)
installation:

- **Menu** (`menu/`): an app-style launcher with a clock, a 继续观看 (continue watching)
  banner and tiles for the lyrics, the bilibili mirror, TeslaMate and Grafana.
- **Lyrics** (`lyrics/`): synced lyrics for whatever the car is playing, with a Tesla token
  you paste in (or let it refresh), and low-call read modes. Formerly `teslamate-lyrics`.
- **bilibili mirror** (`bili/`): the bilibili desktop site through a reverse proxy, adapted
  to the car's browser: Chinese UI, page scaled to the ~800 px window, wide player, a tab
  back to the menu, and video drawn on a canvas.

[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

> [!IMPORTANT]
> - Neither service has a login of its own. Publish them **only** behind a reverse proxy
>   with authentication (an example with nginx + oauth2-proxy is in `deploy/`). The mirror
>   carries your bilibili login; anyone who can reach it uses your account.
> - The bilibili mirror is for personal use with your own account. Do not host it for
>   others. bilibili's terms of service apply.
> - Do not watch video while driving.

Not affiliated with Tesla, TeslaMate or bilibili.

## Requirements

- A Tesla access token (and optionally a refresh token), see [Lyrics only](#lyrics-only-no-teslamate)
- Docker Engine with Compose v2
- A reverse proxy with HTTPS and a login in front (nginx + oauth2-proxy, Cloudflare Access,
  …)
- For the bilibili mirror: a residential internet connection. bilibili answers datacenter
  IP addresses with a 412 risk-control page.

## Quick start

```bash
git clone https://github.com/lyp04/tesla-hub.git /opt/tesla-hub
cd /opt/tesla-hub

cp .env.example .env && chmod 600 .env      # fill in TOKEN_PAGE_PIN, TESLA_VIN, ...
sudo install -d -m 700 -o 10001 -g 10001 data/lyrics
sudo install -d -m 700 -o 10002 -g 10002 data/bili

docker compose up -d --build
curl -f http://127.0.0.1:8475/healthz; curl -f http://127.0.0.1:8490/__bili/healthz
```

Only the mirror? Start just that service: `docker compose up -d --build bili`.

### Lyrics only (no TeslaMate)

The lyrics service needs only a Tesla token. Set `TOKEN_PAGE_PIN` (6+ characters) and
`TESLA_VIN` in `.env`, then run just that service:

```bash
BIND_ADDR=0.0.0.0 docker compose up -d --build lyrics
```

- **Sign in from your phone**: with no token yet (or after Tesla rejects it) the car page shows
  a QR code. On the phone: enter the PIN, tap **Sign in with Tesla**, log in on Tesla's own
  page, and the server stores the refresh token and picks the car (a list when the account has
  several). The car page notices by itself. Your Tesla password is only ever typed on Tesla's
  page. Two modes:
  - **Default (owner-API login, `client_id=ownerapi`, PKCE)**: needs nothing registered. Tesla
    ends the login on a "Page Not Found" page at `auth.tesla.com/void/callback`; copy that
    address from the browser and paste it into the page. Works only as long as Tesla keeps the
    owner API alive (no end date announced; Tesla has said it will phase it out).
  - **Fleet API login**: you register an app at developer.tesla.com, own an HTTPS domain that
    serves your public key under `/.well-known/appspecific/com.tesla.3p.public-key.pem`, register
    the app in your region, allow `https://<your host>/…/auth/tesla/callback` as redirect URL,
    and set `TESLA_CLIENT_ID`, `TESLA_CLIENT_SECRET`, `TESLA_REDIRECT_URI`, `TESLA_API_HOST` and
    `TESLA_TOKEN_URL` (see `.env.example`). Tesla then sends the phone back to the server and
    nothing is pasted. Sources: [third-party tokens](https://developer.tesla.com/docs/fleet-api/authentication/third-party-tokens),
    [owner login flow](https://tesla-api.timdorr.com/api-basics/authentication). Neither flow
    has been run against a real Tesla account here; the tests use stubbed answers.
- **Paste a token instead** (fallback, same page, under "Paste a token instead"): an access token
  (about 8 h) or a refresh token. With a refresh token the server renews the access token itself
  and stores each new single-use refresh token (and the chosen car) in
  `data/lyrics/tesla-token.json`. `TESLA_ACCESS_TOKEN` / `TESLA_REFRESH_TOKEN` in `.env` are only
  the first values. Tokens are never shown back or logged. Five wrong PINs lock the page for 15 minutes.
- **Read modes** (button next to 同步): **歌尾** (default) makes two reads per song, one about a
  third of the way in (catches a skip, seek or pause made early) and one when the song should
  end (the next song); between reads the lyrics follow a local clock. **手动** reads only when you
  press 同步; **实时** is the old polling every few seconds. No reads while the page is hidden,
  the song is paused, or the car sleeps: press 同步 to resume. About 40 reads an hour (3-minute
  songs); an hour a day is about 1200 a month.
- **Tesla call limits**: `TESLA_MAX_CALLS_PER_HOUR` (default 120) and `TESLA_MAX_CALLS_PER_MONTH`
  (default 4000, calendar month UTC) stop all Tesla calls on the server. The month count is kept
  in `data/lyrics/tesla-calls.json`, so a restart does not reset it, and it is shown on the page
  as `API 本月 used/limit · 剩 left`. Fleet API pays $10 of calls each month ($0.002 each, 5000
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
- A public port means the PIN, the login address and tokens cross the internet: put HTTPS in front (a reverse
  proxy with a certificate), never plain HTTP. Anyone who can open the lyrics page can spend
  your hourly call budget, so keep the cap low.

### Login and HTTPS on a public address

The lyrics page and every API need a login, except `/healthz`. Set `TOKEN_PAGE_PIN` (10+
random characters), open the page on the car: it shows a QR code, scan it with your phone,
enter the PIN once, tap approve. The car then keeps a 180-day cookie, so nothing is typed in
the car. Your phone is signed in as well (no PIN again). Unsigned requests are refused before
they reach Tesla, so strangers cannot spend your calls. Wrong PINs are counted per address.

HTTPS in four steps (Caddy gets and renews the certificate by itself):

1. Point a host name (e.g. `lyrics.example.com`) at your router's public address and forward
   ports 80 and 443 to the machine that runs Caddy.
2. `.env`: `BIND_ADDR=127.0.0.1` and `TRUST_PROXY=1`. Then `docker compose up -d --build lyrics`.
3. Put this in `/etc/caddy/Caddyfile`: `lyrics.example.com { reverse_proxy 127.0.0.1:8475 }`
4. `sudo systemctl reload caddy`, then open `https://lyrics.example.com` in the car.

No domain or no open ports? Use [Tailscale](https://tailscale.com) or a Cloudflare Tunnel
instead of forwarding ports, or keep the port on your LAN. Do not publish port 8475 itself over
plain HTTP. If your own proxy already logs people in (the section below), set `LYRICS_LOGIN=off`.
The sessions are stored hashed in `data/lyrics/sessions.json`; delete that file to sign every
screen out. Create the data folder first so the server can write it:
`sudo install -d -m 700 -o 10001 -g 10001 data/lyrics`. If it cannot, the page says so and the
server refuses to refresh the Tesla token (a refresh token is single use and would be lost).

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
| `TESLA_ACCESS_TOKEN`, `TESLA_REFRESH_TOKEN` | blank | First tokens; the token file from `/token` wins |
| `TOKEN_PAGE_PIN` | off | PIN of the `/token` page (6+ characters) |
| `TESLA_VIN` | first car | Car whose media to follow |
| `TESLA_API_HOST` | Owner API | Or a Fleet API host, e.g. `https://fleet-api.prd.na.vn.cloud.tesla.com` |
| `TESLA_TOKEN_URL`, `TESLA_CLIENT_ID` | `auth.tesla.com`, `ownerapi` | Where the refresh token is traded |
| `TESLA_MAX_CALLS_PER_HOUR` | `120` | Hard cap on Tesla calls in any hour |
| `TESLA_MAX_CALLS_PER_MONTH` | `4000` | Hard cap per calendar month (UTC), kept across restarts |
| `TESLA_CLIENT_SECRET`, `TESLA_REDIRECT_URI` | off | Fleet API phone sign-in (see above); blank = owner-API login |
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

The lyrics service takes a Tesla token (see [Lyrics only](#lyrics-only-no-teslamate)), asks
Tesla's Owner API (or Fleet API) for the car's media state, and matches time-coded lyrics.

```text
/token page or .env ── Tesla token ──► lyrics ──► Tesla API (capped) ──► what is playing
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
| Secrets (first Tesla tokens, token-page PIN, GitHub token) | `.env` (git-ignored) |
| Current Tesla access and refresh token | `data/lyrics/tesla-token.json` (mode 0600) |
| bilibili login cookies | `data/bili/cookies.json` |
| Last bilibili video and position | `data/bili/last.json` |
| Global lyric offset, Musixmatch guest token, recently reported tracks | `data/lyrics/` |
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
- **歌词**（`lyrics/`）：车里正在放的歌的同步歌词。不需要 TeslaMate：用手机扫码打开 /token 页（PIN 保护）粘贴 Tesla 令牌，
  有 refresh token 时服务器自己续期；读取模式「歌尾 / 手动 / 实时」可省 API 次数。支持多个歌词源、日文假名注音、可选翻译；「微调」调单首歌，「歌词信息」里的「全局延迟」调所有歌；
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
cp .env.example .env && chmod 600 .env      # 填 TOKEN_PAGE_PIN、TESLA_VIN 等；令牌可在 /token 页用手机粘贴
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
