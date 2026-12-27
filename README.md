# tesla-hub

A self-hosted, synced-lyrics web page for the Tesla in-car browser.

Play music in the car, open this page in the car's browser, and the lyrics scroll line by line in
time with the song. You run it yourself, on a Synology NAS or any Docker host.

[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

> **Fork notice.** This project is based on [lyp04/tesla-hub](https://github.com/lyp04/tesla-hub)
> (MIT, Copyright (c) 2026 lyp04). The first seven commits of the history are lyp04's, unchanged;
> everything after them is this project's work. See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

> [!IMPORTANT]
> - Do not interact with the screen while driving. Set the page up while parked.
> - Not affiliated with, or endorsed by, Tesla, Musixmatch or any lyrics or music provider.
> - Several lyric sources and the Tesla Owner API are unofficial and may stop working at any time.
>   See [docs/LYRICS-SOURCES.md](docs/LYRICS-SOURCES.md).

## Contents

[Who it is for](#who-it-is-for) · [How it works](#how-it-works) · [Features](#features) ·
[Music players](#supported-music-players) · [Languages](#languages) · [Requirements](#requirements) ·
[Quick start](#quick-start) · [Full setup](#full-setup) · [Signing in a car](#signing-in-a-car) ·
[Using the page](#using-the-page) · [Configuration](#configuration) · [Operations](#operations) ·
[Costs and limits](#costs-and-limits) · [Privacy and security](#privacy-and-security) ·
[Troubleshooting](#troubleshooting) · [Project layout](#project-layout) · [Development](#development) ·
[Roadmap](#roadmap) · [License and credits](#license-and-credits)

## Who it is for

A Tesla owner who likes to see the words of the song, and is willing to run a small server at home:
a NAS or Linux host, a host name with HTTPS, and about an hour of setup. Family cars and friends'
cars can share one server, each with its own Tesla account.

## How it works

```text
  Car browser                 Your server                      Outside
 ┌───────────┐   HTTPS    ┌──────────────────┐
 │ lyrics    │◄──────────►│ tesla-hub        │──► Tesla API: title, artist, position
 │ page      │            │ (Docker)         │──► lyric sources: time-synced lines
 └───────────┘            └──────────────────┘
       ▲                           ▲
       │ shows QR code             │ PIN + Tesla sign-in
       └────────── your phone ─────┘
```

1. The server asks the Tesla API what the car is playing and where in the song it is.
2. It looks up time-synced lyrics in several sources and checks that they match the song.
3. The page runs its own clock and highlights the current line. It does not poll Tesla for each line.

The inside of the server and the NAS wiring: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Features

**Lyrics**

- Sources: Musixmatch, LRCLIB, PetitLyrics, NetEase Cloud Music and KuGou. Chinese, Japanese and
  Korean titles ask NetEase before LRCLIB. Matches are checked against the song; a source can still
  return a wrong version, so you can pick another one in **Lyric sources**.
- Song search that needs no car data: type a title and artist, pick a result, play it.
- Fine-tune: **+** shows lyrics earlier, **−** later. Tap for 0.5 s, hold for bigger steps (up to
  60 s), tap the value to reset. Saved per song, plus a global delay for all songs.
- Left, centre or right alignment; optional translation of the lyrics.

**Sign-in and cars**

- A PIN in front of everything.
- Two steps by QR code: the phone enters the PIN, then links a Tesla account.
- **Sign in with Tesla** (Fleet API, your own developer app) or paste a token.
- Several screens, cars and Tesla accounts, each kept separate. **Switch car** and **Sign out** in
  the menu.
- Optional allowed-cars list (VINs), so only your cars can connect.

**Cost control**

- Read modes that keep Tesla calls low.
- Call caps per screen, per account and per server, including a monthly spend guard.

**Other**

- English and 中文 interface.
- A hardened container (non-root, read-only file system).

## Supported music players

**Tested by the owner on a real car:** all of the Tesla built-in media players worked, including
**YouTube Music**, **Spotify** and **Apple Music**.

The page does not talk to any music service. It only reads what the car reports as "now playing":
title, artist, position and length. So lyrics depend on the car reporting those correctly.

**Not verified:** Bluetooth, USB, radio and other sources. They may report less information, and
then lyrics may be missing, wrong or out of step. You can still use song search.

## Languages

| What | Supported |
|---|---|
| Lyrics | whatever the sources hold, including Latin-script, Chinese, Japanese and Korean |
| Romanization (**Aa** button) | Japanese (romaji) and Korean; not Chinese |
| Extras | furigana for Japanese; translation to `TRANSLATE_TARGET_LANG` (default `zh-CN`) |
| Interface | English, 中文 |

## Requirements

| Item | Notes |
|---|---|
| Synology NAS with **DSM 7.2** or newer | x86_64 or arm64. Any Linux host with Docker Compose v2 also works (use `deploy/nginx.conf.example`). |
| **Container Manager** | from Package Center |
| A **host name** | DDNS or your own domain, pointing to your router |
| **HTTPS** | a certificate for the host name (DSM: Let's Encrypt), port 443 forwarded to the server |
| A **PIN** | 10 or more random characters for a public address |
| **Tesla developer app** (optional) | for *Sign in with Tesla*: developer.tesla.com, Fleet API access, a payment method. Without it, phones paste a token. |
| A PC (optional) | Git and PowerShell 7, to run the tests and `scripts/deploy-to-nas.ps1` |

## Quick start

On any machine with Docker Compose v2, to see the page without a car:

```bash
git clone https://github.com/manleong/tesla-hub.git
cd tesla-hub
cp .env.example .env               # set TOKEN_PAGE_PIN
mkdir -p data/lyrics
sudo chown 10001:10001 data/lyrics # the container runs as uid 10001
docker compose up -d --build
```

Open `http://127.0.0.1:8475/?mock=1` on that machine and enter the PIN. This is a demo only: a real
car needs a host name and HTTPS (below).

## Full setup

| Guide | For |
|---|---|
| [docs/SETUP-NAS.md](docs/SETUP-NAS.md) | DSM click paths and permissions |
| [docs/TESLA-FLEET.md](docs/TESLA-FLEET.md) | Sign in with Tesla: developer app, key pair, domain |
| [deploy/README.md](deploy/README.md) | the NAS scripts |
| [docs/MIGRATE-NAS-LAYOUT.md](docs/MIGRATE-NAS-LAYOUT.md) | moving an old install to the `services/` layout |

Paths below use `/volume1/docker/tesla-hub` as the project folder. `car.example.com` is your Fleet
domain, `car.example.net` another host name of yours.

### 1. Copy the files to the NAS

Create the project folder first (File Station). Then, from a PC with a `git clone`:

```powershell
pwsh scripts/deploy-to-nas.ps1 -Target '\\<nas>\docker\tesla-hub' -IncludeDev          # dry run
pwsh scripts/deploy-to-nas.ps1 -Target '\\<nas>\docker\tesla-hub' -IncludeDev -Apply
```

The script copies committed files only. To skip `-Target` later, set `$env:TESLA_HUB_NAS_PATH`.
Without `-IncludeDev` it copies only what the NAS runs: `docker-compose.yml`, `services/lyrics/`
without tests, and `deploy/*.sh`. Without a PC, download the repository ZIP and copy
`docker-compose.yml`, `.env.example`, `services/`, `deploy/` and `config/` with File Station.

### 2. Create `.env`

Copy `.env.example` to `.env` and edit it (see [Configuration](#configuration)). Never commit it.

### 3. Data folder

As root (DSM Task Scheduler > Create > Scheduled Task > User-defined script, user `root`):

```sh
install -d -m 700 -o 10001 -g 10001 /volume1/tesla-hub-data/lyrics
```

Set `LYRICS_DATA_DIR` to that path. A folder made this way directly under `/volume1` is not a shared
folder, so the Tesla tokens in it are not visible over SMB.

### 4. Allowed cars (optional)

Copy `config/allowed-cars.example.txt` to `config/allowed-cars.txt`, one VIN per line. The container
must be able to read it (step 5 fixes DSM permissions, or give *Everyone* read access). Edits apply
at once. While the file exists it is the whole list; an unreadable file allows no car.

### 5. Tesla key pair (only for Sign in with Tesla)

```sh
sh "/volume1/docker/tesla-hub/deploy/make-tesla-key.sh"
```

It creates `tesla-private/private-key.pem` (never replaced) and
`config/tesla/com.tesla.3p.public-key.pem`. `make-tesla-key-result.txt` ends with `RESULT: OK`.
Keep an offline copy of the private key.

### 6. Build

Container Manager > Project > Create > name `tesla-hub`, path = the project folder,
*Use existing docker-compose.yml* > Done.

### 7. Web address

Run `deploy/add-lyrics-address.sh` as root. `lyrics-check.log` should show `App: OK`, `/lyrics (<host>): OK`
for each host in `LYRICS_HOSTS`, and `Tesla public key (<domain>): OK`. Without a Fleet app the key line says
`NOT SERVED (code 404 ...)`; that is expected.

### 8. Tesla developer portal (only for Sign in with Tesla)

| Field | Value |
|---|---|
| OAuth Grant Type | Authorization Code and Machine-to-Machine |
| Allowed Origin(s) | `https://car.example.com` (no path) |
| Allowed Redirect URI(s) | `https://car.example.com/lyrics` (no final `/`; same as `TESLA_REDIRECT_URI`) |
| Scopes | `openid`, `offline_access`, `vehicle_device_data` |
| Billing | add a payment method and set a low billing limit |

Put the client id, secret and redirect URI in `.env`, then Build again.

### 9. Register the domain with Tesla (once)

Run `deploy/register-tesla-domain.sh` as root. `register-tesla-domain-result.txt` shows
`HTTP status: 200` and `RESULT: OK`. Errors: [docs/TESLA-FLEET.md](docs/TESLA-FLEET.md).

## Signing in a car

1. Open `https://car.example.net/lyrics/` in the car's browser.
2. **Step 1:** the car shows a QR code and a 4-character code. Scan it with the phone, check that the
   phone shows the same code (**Yes**), then enter the PIN. You can also type the PIN on the car.
3. **Step 2:** the car shows a new QR code. Scan it, check the code, then either:
   - **Sign in with Tesla:** Tesla's login page opens; then pick the car if there are several; or
   - **Use a token instead:** paste a Tesla refresh or access token (for example from the iOS app
     *Auth app for Tesla*).
4. The car opens the lyrics. A linked screen stays linked for 180 days.

## Using the page

| Control | What it does |
|---|---|
| Read mode **Auto** (**自动**, default) | syncs about 2 seconds after each new song starts, plus one check at 15% of the song, never sooner than 15 seconds (catches a skip or seek made early) |
| Read mode **Manual** | only the **Sync** button reads |
| Read mode **Live** | constant checking (token sign-in only) |
| **Sync** | read now (shown in Manual) |
| Search button | find lyrics by title and artist |
| **Lyric sources** | pick another version |
| **Lyrics info** | song details, global delay |
| **−** / value / **+** | fine-tune later / reset (tap the seconds) / earlier |
| **Menu** | Home, Switch car, Sign out, alignment, language |

**After you skip a song** in Auto, the lyrics are corrected at the next scheduled read. If you skipped
before the 15% check, that is the 15% check of the song that *was* playing. Otherwise it is that song's
expected end. For a correction at once, switch to Manual and press **Sync**.

The browser tab reads **Tesla Browser Lyrics**, followed by the song name while one is on screen.

**Temporary search-only mode** lets a screen use song search without a Tesla. On the step 2 screen (PIN
done, no Tesla connected), tap the QR code 5 times within 3 seconds. Search, Lyrics info, Lyric sources,
fine-tune and Menu work; the Tesla-only controls are hidden and the car is never read. The screen does not
drop to step 1 after 5 minutes while the page stays open, for at most 2 hours from the PIN sign-in
(`LYRICS_SEARCH_ONLY_MAX_MINUTES`). Refreshing or leaving the page follows the usual 5-minute rule.
**Menu → Exit temporary mode and connect Tesla** goes back to step 2, or to step 1 if the 5 minutes are over.

## Configuration

All settings live in `.env`. Every line is explained in [`.env.example`](.env.example).

| Setting | Set it to |
|---|---|
| `TOKEN_PAGE_PIN` | your PIN. Empty = the site stays closed. |
| `LYRICS_LOGIN` | `on`. `off` only behind a proxy that already logs users in. |
| `LYRICS_SEARCH_ONLY_MAX_MINUTES` | `120`. Longest temporary search-only mode, from the PIN sign-in. |
| `TESLA_API_HOST`, `TESLA_TOKEN_URL` | leave the defaults (used for pasted tokens) |
| `TESLA_CLIENT_ID` | `ownerapi`, or your Fleet app's client id |
| `TESLA_CLIENT_SECRET` | your Fleet app's secret; empty without a Fleet app |
| `TESLA_FLEET_DOMAIN` | your Fleet domain, host name only; empty without a Fleet app |
| `TESLA_REDIRECT_URI` | exactly the portal's value, recommended `https://<domain>/lyrics` (no final `/`). Empty = `https://<domain>/lyrics/`. |
| `TESLA_FLEET_REGION` | `na` (North America and Asia-Pacific), `eu` or `cn` |
| `TESLA_PUBLIC_KEY_FILE`, `TESLA_AUTH_URL`, `TESLA_SCOPE` | leave the defaults |
| `TESLA_MAX_CALLS_PER_HOUR` | per screen; default 120 |
| `TESLA_MAX_CALLS_PER_MONTH` | per screen, and the server-wide Fleet cap; default 4000 |
| `TESLA_MAX_CALLS_PER_ACCOUNT_MONTH`, `TESLA_MAX_CALLS_TOTAL_MONTH` | defaults 8000 and 20000 |
| `TESLA_ALLOWED_VINS`, `ALLOWED_VINS_FILE` | fallback list and file path; usually leave |
| `TRUST_PROXY` | `1` behind DSM nginx |
| `COOKIE_PATH` | `/lyrics/` when served under `/lyrics/` |
| `MAX_DEVICES`, `MAX_ACCOUNTS`, `MAX_DEVICES_PER_ACCOUNT` | storage limits; defaults are fine |
| `LYRICS_ENABLE_MUSIXMATCH` | `true`, or `false` to leave Musixmatch out |
| `LYRICS_USER_AGENT` | empty for the default |
| `TRANSLATE_TARGET_LANG` | for example `en` or `zh-CN` |
| `REPORT_GITHUB_REPO`, `REPORT_GITHUB_TOKEN`, `REPORT_GITHUB_LABEL` | optional "wrong lyrics" button; empty hides it |
| `LYRICS_BILI_URL` | empty (Bilibili is work in progress) |
| `LYRICS_DATA_DIR` | data folder, for example `/volume1/tesla-hub-data/lyrics` |
| `BIND_ADDR`, `LYRICS_PORT` | `127.0.0.1` and `8475` |
| `LYRICS_HOSTS` | host names that serve `/lyrics/`, primary first (used by the NAS script) |

## Operations

| Task | How |
|---|---|
| **After a DSM upgrade or update** | Run `deploy/add-lyrics-address.sh` as root. DSM rewrites nginx and drops the rule. |
| **Update tesla-hub** | On the PC: `git pull`, `pwsh scripts/run-tests.ps1`, `pwsh scripts/deploy-to-nas.ps1` (dry run), then with `-Apply`. Then Container Manager > Project > `tesla-hub` > **Build**. Open car tabs reload by themselves. |
| **Back up** | `.env`, `config/`, `tesla-private/` and the data folder |
| **Sign every screen out** | Stop the project, delete `hub.json` and `sessions.json` in the data folder, start it |
| **Logs** | Container Manager > Container > `tesla-hub-lyrics` > Log |

PC and NAS scripts:

| Script | Runs on | Purpose |
|---|---|---|
| `deploy/make-tesla-key.sh` | NAS, root | Tesla key pair; fixes permissions on `config/` |
| `deploy/add-lyrics-address.sh` | NAS, root | nginx rule for `/lyrics/` and the public key; health check |
| `deploy/register-tesla-domain.sh` | NAS, root | registers your domain with Tesla |
| `scripts/deploy-to-nas.ps1` | PC | copies committed files to the NAS (dry run unless `-Apply`) |
| `scripts/run-tests.ps1` | PC | 8 test suites, script syntax check, compose check |
| `scripts/check-compose.py` | PC | checks the compose file and Dockerfile without Docker |
| `scripts/preflight-push.ps1` | PC | clean tree, no token variables, secret scan |
| `scripts/push-to-github.ps1` | PC | preflight, then push `main` |

Publishing: [docs/PUBLISHING.md](docs/PUBLISHING.md). Releases:
[docs/RELEASE-CHECKLIST.md](docs/RELEASE-CHECKLIST.md).

## Costs and limits

- The software is free. You pay for your hardware, your domain (if any) and Tesla API use.
- **Auto** reads the car twice per song: about 30 calls an hour with 4-minute songs.
- **Fleet API** (Sign in with Tesla): Tesla grants a US$10 monthly credit. A data request costs
  US$0.002, so about 5,000 requests. Every answer below HTTP 500 is billed, "car asleep" included.
  Prices are Tesla's and may change; check the developer portal.
- The app stops Fleet calls at `TESLA_MAX_CALLS_PER_MONTH` (default 4000, 80 % of the credit) for
  the whole server, shows an amber banner at 80 % of that, and starts again on the 1st (UTC).
- The page shows this month's calls. The estimate can differ from Tesla's bill, so also set a
  billing limit in Tesla's portal.
- Pasted tokens use the unofficial Owner API, which is not billed today.

## Privacy and security

- Your server holds your Tesla tokens (in `hub.json`). They are never sent to a browser.
- Lyric sources receive only song title, artist and length. No VIN and no account data.
- Translation, if you press it, sends lyric lines to Google Translate.
- Serve the site over HTTPS only. Use a long PIN and your own Tesla developer app.
- Keep `.env`, `tesla-private/` and the data folder private and out of git.

Design and how to report a problem privately: [docs/SECURITY.md](docs/SECURITY.md).

## Troubleshooting

| Symptom | Fix |
|---|---|
| `/lyrics/` gives 404 after a DSM upgrade | run `deploy/add-lyrics-address.sh` |
| Site closed (503) | set `TOKEN_PAGE_PIN`, then Build |
| "No car is allowed" | make `config/` readable (`make-tesla-key.sh`), check the VIN |
| Public key 404 | run `make-tesla-key.sh`, then `add-lyrics-address.sh` |
| Registration 421 / 412 / 401 | region / Allowed Origin / client secret |
| `redirect_uri ... not registered` | portal value and `TESLA_REDIRECT_URI` must be identical |
| No *Sign in with Tesla* button | Fleet lines in `.env` incomplete; Build |
| *NanoCPUs can not be set* | remove any `cpus:` line from the compose file |
| New code is not live | Build the project; a restart keeps the old image |

More: [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) and [docs/TESLA-FLEET.md](docs/TESLA-FLEET.md).

## Project layout

```text
tesla-hub/
├── docker-compose.yml    one Compose project (build: ./services/lyrics)
├── .env.example          all settings, documented
├── config/               allowed-cars.example.txt; real files stay local
├── services/lyrics/      app.py, static/ (car, phone, search pages), tests/, Dockerfile
├── services/bili/        optional bilibili mirror (upstream, unchanged; off by default)
├── deploy/               NAS scripts and nginx.conf.example
├── scripts/              PC tools: tests, compose check, deploy, preflight, push
├── docs/                 setup, Fleet API, lyric sources, architecture, security
├── .github/workflows/    CI: tests, script syntax, compose config
└── CHANGELOG.md, LICENSE, THIRD_PARTY_NOTICES.md
```

The upstream in-car menu and browser test harness are not included; see
[docs/UPSTREAM-EXTRAS.md](docs/UPSTREAM-EXTRAS.md). New features go into `services/<name>/`.

## Development

```bash
python -m venv .venv && . .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r services/lyrics/requirements.txt pyyaml
pwsh scripts/run-tests.ps1                          # needs Node.js too
```

`DISABLE_MXM_WARMUP=1` (set by the tests) skips the Musixmatch token fetch at start-up. Add `?mock=1`
to the page address for a demo without a car.

## Roadmap

Work in progress or ideas; no dates, no promises.

- **Bilibili** (`services/bili/`): off by default; the menu shows a greyed **Bilibili (WIP)** item.
  See [docs/BILIBILI.md](docs/BILIBILI.md).
- Other features built on Tesla data.
- Tighter lyric matching and more sources ([docs/LYRICS-SOURCES.md](docs/LYRICS-SOURCES.md)).

Changes so far: [CHANGELOG.md](CHANGELOG.md).

## License and credits

MIT, see [LICENSE](LICENSE). Copyright (c) 2026 lyp04 (original tesla-hub) and the tesla-hub
contributors. Third-party packages and services: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

- [lyp04/tesla-hub](https://github.com/lyp04/tesla-hub): the original lyrics service.
- Lyric providers: Musixmatch, [LRCLIB](https://lrclib.net), PetitLyrics, NetEase Cloud Music, KuGou.
  Lyrics belong to their rights holders.
- [zhconv](https://github.com/gumblex/zhconv), [fugashi](https://github.com/polm/fugashi) and
  [UniDic](https://github.com/polm/unidic-lite) for Chinese and Japanese text.
- Tesla's [Fleet API documentation](https://developer.tesla.com/docs/fleet-api).

## Disclaimer

A personal hobby project, provided as is, without warranty. Not affiliated with Tesla. Unofficial
lyric sources and APIs may break, or may not be allowed by their terms; using them is your choice.
"Tesla", "YouTube Music", "Spotify" and "Apple Music" are trademarks of their owners.
