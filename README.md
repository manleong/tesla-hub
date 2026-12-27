# tesla-hub

Synced lyrics for the Tesla in-car browser, self-hosted on a Synology NAS (or any Docker host).
The car's browser shows the lyrics of whatever the car is playing, line by line, in time with the
music. Each car screen signs in to its own Tesla account from a phone; the server keeps Tesla API
use low and capped.

[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

> **Fork notice.** This project is based on [lyp04/tesla-hub](https://github.com/lyp04/tesla-hub)
> (MIT, Copyright (c) 2026 lyp04). The first seven commits of the history are lyp04's, unchanged;
> everything after them is this project's work. See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
> The upstream in-car menu is not included; the upstream bilibili mirror is included unchanged as an
> optional, switched-off service (see [Optional / future features](#optional--future-features)).

> [!IMPORTANT]
> - Do not interact with the screen while driving. Set the page up while parked.
> - Not affiliated with Tesla, Musixmatch or any lyrics provider. The Tesla Owner API and several
>   lyric endpoints are unofficial and may stop working at any time (see
>   [docs/LYRICS-SOURCES.md](docs/LYRICS-SOURCES.md)).

## Contents

[Features](#features) · [Architecture](#architecture) · [Requirements](#requirements) ·
[Setup](#setup) · [Signing in a car](#signing-in-a-car) · [Configuration](#configuration) ·
[Operations](#operations) · [Security](#security) · [Troubleshooting](#troubleshooting) ·
[Scripts](#scripts) · [Optional / future features](#optional--future-features) · [Project layout](#project-layout) ·
[Development](#development) · [License and credits](#license-and-credits)

## Features

- **Synced lyrics** from LRCLIB, Musixmatch, NetEase Cloud Music, PetitLyrics and KuGou, checked
  against title, artist and duration; no lyrics is preferred to the lyrics of another recording.
- **Japanese and Korean** titles matched across scripts; furigana, romaji and Korean
  romanization on demand; optional translation.
- **Several cars, several accounts**: every browser is its own device with its own Tesla account,
  car, lyric offset and counters.
- **Phone sign-in** in two steps: the car shows a QR code and a short code; the phone enters the PIN
  and links the Tesla account by **Sign in with Tesla** (Fleet API) or by pasting a token.
- **Low Tesla API use**: *Song end* mode reads the car twice per song; *Manual* only on **Sync**;
  *Live* polls every few seconds (testing only).
- **Spend guard**: caps per screen, per account and per server; a Fleet API month cap that stops
  before Tesla's free monthly credit is used up.
- **Allowed cars** list, PIN gate in front of everything, hardened container.
- **English / Chinese** interface.

## Architecture

```text
                       Synology NAS (DSM 7.2)
 car browser ─┐       ┌────────────────────────────────────────────────────────────┐
              │ HTTPS │ DSM nginx            Container Manager project "tesla-hub" │
 phone ───────┼──────►│ /lyrics/ ───────────► tesla-hub-lyrics :8475 (127.0.0.1)   │
              │       │ /.well-known/...pem ─►  Flask + gunicorn, uid 10001         │
              │       │ (add-lyrics-address.sh)   │            │                   │
              │       │                           │ /data      │ /config (ro)      │
              │       │                           ▼            ▼                   │
              │       │                     hub.json      allowed-cars.txt         │
              │       │                     (tokens)      tesla/public-key.pem     │
              │       └──────────────────────────────┬─────────────────────────────┘
              │                                      │ outbound only
              │            ┌─────────────────────────┼──────────────────────────┐
              │            ▼                         ▼                          ▼
              │   Tesla Fleet / Owner API   lyric sources (LRCLIB, …)   iTunes, Google Translate
              └─ Tesla login page (auth.tesla.com) during sign-in only
```

More: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Requirements

| Item | Notes |
|---|---|
| Synology NAS with **DSM 7.2** or newer | x86_64 or arm64. Any Linux host with Docker Compose v2 also works (use `deploy/nginx.conf.example`). |
| **Container Manager** | Package Center |
| A **host name** | DDNS (DSM: Control Panel > External Access > DDNS) or your own domain, pointing to your router |
| **HTTPS** | A certificate for the host name (DSM: Let's Encrypt); port 443 forwarded to the NAS |
| A **PIN** | 10 or more random characters for a public address |
| **Tesla developer app** (optional) | For *Sign in with Tesla*: developer.tesla.com, Fleet API access, a payment method. Without it, phones sign in by pasting a token. |
| A PC (optional) | Git and PowerShell 7 to run the tests and `scripts/deploy-to-nas.ps1` |

## Setup

Paths below use `/volume1/docker/tesla-hub` as the project folder. Placeholders:
`car.example.com` is your Fleet domain, `car.example.net` another host name of yours.
DSM click paths and permission details are in [docs/SETUP-NAS.md](docs/SETUP-NAS.md).

### 1. Get the files onto the NAS

First create the project folder on the NAS (File Station, for example `docker/tesla-hub`): the
script does not create it. The script needs a `git clone` (it copies committed files); with a
ZIP download use File Station as below. From a PC:

```powershell
git clone https://github.com/manleong/tesla-hub.git
cd tesla-hub
pwsh scripts/deploy-to-nas.ps1 -Target '\\<nas>\docker\tesla-hub' -IncludeDev          # dry run
pwsh scripts/deploy-to-nas.ps1 -Target '\\<nas>\docker\tesla-hub' -IncludeDev -Apply
```

To skip `-Target` next time, set `$env:TESLA_HUB_NAS_PATH = '\\<nas>\docker\tesla-hub'` in your
PowerShell profile. By default the script copies only what the NAS runs: `docker-compose.yml`,
`services/lyrics/` without `tests/`, and the `deploy/*.sh` scripts. `-IncludeDev` (first install)
also copies `.env.example`, `config/allowed-cars.example.txt`, the tests, `deploy/README.md` and
`deploy/nginx.conf.example`. The optional bili service (`services/bili/`) is copied only with `-IncludeBili`.

Or download the repository ZIP and copy `docker-compose.yml`, `.env.example`, `services/`,
`deploy/` and `config/` into the project folder with File Station.

### 2. Create `.env`

Copy `.env.example` to `.env` in the project folder and edit it. Never commit `.env`.

| Line | Set it to |
|---|---|
| `TOKEN_PAGE_PIN` | Your PIN (10+ random characters). Empty = the site stays closed. |
| `LYRICS_LOGIN` | `on`. `off` only behind a proxy that already logs users in. |
| `TESLA_API_HOST`, `TESLA_TOKEN_URL` | Leave the defaults (used for pasted tokens). |
| `TESLA_CLIENT_ID` | `ownerapi`, or your Fleet app's client id for *Sign in with Tesla*. |
| `TESLA_CLIENT_SECRET` | Your Fleet app's client secret; empty without a Fleet app. |
| `TESLA_FLEET_DOMAIN` | Your Fleet domain, host name only (`car.example.com`); empty without a Fleet app. |
| `TESLA_REDIRECT_URI` | Exactly the portal's redirect URI, recommended `https://<TESLA_FLEET_DOMAIN>/lyrics` (no final `/`). Empty = `https://<TESLA_FLEET_DOMAIN>/lyrics/`. |
| `TESLA_FLEET_REGION` | `na` (North America and Asia-Pacific), `eu`, or `cn`. |
| `TESLA_PUBLIC_KEY_FILE` | Leave the default. |
| `TESLA_AUTH_URL`, `TESLA_SCOPE` | Leave empty / default. |
| `TESLA_MAX_CALLS_PER_HOUR` | Per screen per hour; default 120. |
| `TESLA_MAX_CALLS_PER_MONTH` | Per screen per month, and the server-wide Fleet cap; default 4000 (80 % of the US$10 credit). |
| `TESLA_MAX_CALLS_PER_ACCOUNT_MONTH`, `TESLA_MAX_CALLS_TOTAL_MONTH` | Per Tesla account and per server, per month; defaults 8000 and 20000. |
| `TESLA_ALLOWED_VINS` | Fallback list when `config/allowed-cars.txt` does not exist; empty = any car. |
| `ALLOWED_VINS_FILE` | Leave the default. |
| `TRUST_PROXY` | `1` behind DSM nginx (one proxy). |
| `COOKIE_PATH` | `/lyrics/` when served under `/lyrics/`. |
| `MAX_DEVICES`, `MAX_ACCOUNTS`, `MAX_DEVICES_PER_ACCOUNT` | Storage limits; defaults are fine. |
| `LYRICS_ENABLE_MUSIXMATCH` | `true`, or `false` to leave out Musixmatch (unofficial desktop token). |
| `LYRICS_USER_AGENT` | Empty for the default. |
| `TRANSLATE_TARGET_LANG` | Translation target, e.g. `en` or `zh-CN`. |
| `REPORT_GITHUB_REPO`, `REPORT_GITHUB_TOKEN`, `REPORT_GITHUB_LABEL` | Optional "wrong lyrics" button that opens GitHub issues; leave empty to hide it. |
| `LYRICS_DATA_DIR` | Absolute data folder on the NAS, e.g. `/volume1/tesla-hub-data/lyrics`. Not inside a shared folder that users mount over SMB (see step 3). |
| `BIND_ADDR`, `LYRICS_PORT` | `127.0.0.1` and `8475`. |
| `LYRICS_HOSTS` | Host names that serve `/lyrics/`, primary first: `car.example.net car.example.com`. |

### 3. Data folder

As root (DSM Task Scheduler > Create > Scheduled Task > User-defined script, user `root`):

```sh
install -d -m 700 -o 10001 -g 10001 /volume1/tesla-hub-data/lyrics
```

A folder made this way directly under `/volume1` is not a DSM shared folder, so it never shows up
over SMB. If you put it inside a shared folder (for example `docker`), anyone with access to that
share can read the Tesla tokens in it.

### 4. Allowed cars

Copy `config/allowed-cars.example.txt` to `config/allowed-cars.txt` and list your VINs, one per
line. The container must be able to read `config/` (step 5 fixes DSM's permissions; or give
*Everyone* read access in File Station). Edits apply at once; an unreadable file allows no car.

### 5. Tesla key pair (only for Sign in with Tesla)

Run `deploy/make-tesla-key.sh` as root:

```sh
sh "/volume1/docker/tesla-hub/deploy/make-tesla-key.sh"
```

It creates `tesla-private/private-key.pem` (never replaced) and
`config/tesla/com.tesla.3p.public-key.pem`, and makes `config/` readable by the container.
`make-tesla-key-result.txt` ends with `RESULT: OK`. Keep an offline copy of the private key.

### 6. Build in Container Manager

Container Manager > Project > Create > name `tesla-hub`, path = the project folder,
*Use existing docker-compose.yml* > Done. The image builds and `tesla-hub-lyrics` starts.

### 7. Web address

Run `deploy/add-lyrics-address.sh` as root. `lyrics-check.log` shows `App: OK`,
`/lyrics (<host>): OK` for each host in `LYRICS_HOSTS`, and `Tesla public key (<domain>): OK`.
Without a Fleet app (pasted tokens only) the key line says `NOT SERVED (404)`: that is expected
and harmless, since there is no key to serve.

### 8. Tesla developer portal (only for Sign in with Tesla)

| Field | Value |
|---|---|
| OAuth Grant Type | Authorization Code and Machine-to-Machine |
| Allowed Origin(s) | `https://car.example.com` (no path) |
| Allowed Redirect URI(s) | `https://car.example.com/lyrics` (no final `/`; same as `TESLA_REDIRECT_URI`) |
| Scopes | `openid`, `offline_access`, `vehicle_device_data` |
| Billing | add a payment method; set a low billing limit |

Put the client id, the secret and `TESLA_REDIRECT_URI=https://car.example.com/lyrics` in `.env`, then
Container Manager > Project > Build. The trailing-slash form also works if the portal and `.env` match
exactly. See [TESLA-FLEET.md](docs/TESLA-FLEET.md) for the no-slash limit on other hosts.

### 9. Register the domain with Tesla (once)

Run `deploy/register-tesla-domain.sh` as root. `register-tesla-domain-result.txt` shows
`HTTP status: 200` and `RESULT: OK`. Details and error codes: [docs/TESLA-FLEET.md](docs/TESLA-FLEET.md).

## Signing in a car

1. Open `https://car.example.net/lyrics/` in the car's browser.
2. **Step 1**: the car shows a QR code and a 4-character code. Scan the QR code with the phone,
   confirm that the phone shows the same code (**Yes**), then enter the PIN. (Typing the PIN on the
   car screen also works.)
3. **Step 2**: the car moves on by itself and shows a new QR code and code. Scan it, confirm the
   code, then:
   - **Sign in with Tesla**: Tesla's own login page opens; after it, the phone returns and you pick
     the car if the account has several; or
   - **Use a token instead**: paste a Tesla refresh token (for example from the iOS app *Auth app
     for Tesla*) or an access token. The server checks the token with Tesla before accepting it and
     renews it by itself.
4. The car opens the lyrics. A linked screen stays linked for 180 days; the menu has **Switch car**
   and **Sign out**.

Read modes (button in the bottom bar): **Song end** (default; two reads per song), **Manual**
(reads only on **Sync**), **Live** (every few seconds; not offered with Fleet sign-in). After a skip,
press **Sync**.

**Fine-tune** (bottom bar): **+** when the lyrics are **behind** the song, **minus** when they are
**ahead**. A tap is 0.5 s; press and hold for 1 s, 2 s, then 5 s steps (up to 60 s). Tap the value to go back
to 0.0s. It is saved per song. **Global delay** (in Lyrics info) works the same way for all songs.

**Usage and spend.** The page shows the month's Tesla calls and what remains under the tightest
cap. With a Fleet app, an amber banner appears at 80 % of `TESLA_MAX_CALLS_PER_MONTH` and calls stop
at the cap until the 1st of the month (UTC). `GET /lyrics/api/usage` returns the numbers and an
estimated cost; Tesla's portal shows the billed usage.

## Configuration

All settings are in `.env`, documented line by line in [`.env.example`](.env.example) and in the
table in [Setup step 2](#2-create-env). `docker-compose.yml` passes them to the container; host
names never appear in the repository.

## Operations

| Task | How |
|---|---|
| **After a DSM update** | Run `deploy/add-lyrics-address.sh` as root (DSM rewrites nginx and drops the rule). |
| **Update** | On the PC: `git pull`, `pwsh scripts/run-tests.ps1`, `pwsh scripts/deploy-to-nas.ps1`, then `-Apply`. Container Manager > Project > `tesla-hub` > **Build**. Open car tabs reload by themselves. |
| **Back up** | `.env`, `tesla-private/` (plus an offline copy of the private key), `config/`, the whole data folder (`hub.json`, `sessions.json`, `mxm_token.json`, `reported.json`). |
| **Sign every screen out** | Stop the project, delete `hub.json` and `sessions.json` in the data folder (`hub.json` alone leaves PIN logins valid), start it. |
| **Logs** | Container Manager > Container > `tesla-hub-lyrics` > Log. |
| **Old layout (`build: ./lyrics`)** | Follow [docs/MIGRATE-NAS-LAYOUT.md](docs/MIGRATE-NAS-LAYOUT.md). |

## Security

- HTTPS only; the login and device cookies are bearer credentials.
- `.env`, `tesla-private/` and the data folder hold secrets: keep them private, out of git and out
  of public shares.
- Use your own Tesla developer app; never share its client id or secret.
- Musixmatch is reached through its desktop application's **unofficial guest token**;
  `LYRICS_ENABLE_MUSIXMATCH=false` turns it off.
- Report vulnerabilities privately; see [docs/SECURITY.md](docs/SECURITY.md) for the design.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `/lyrics/` gives 404 after a DSM update | Run `deploy/add-lyrics-address.sh` |
| Site closed (503) | Set `TOKEN_PAGE_PIN`, Build |
| "No car is allowed" | Make `config/` readable (`make-tesla-key.sh`), check the VIN |
| Public key 404 | Run `make-tesla-key.sh`, then `add-lyrics-address.sh` |
| Registration 421 / 412 / 401 | Region / Allowed Origin / client secret, see [TESLA-FLEET.md](docs/TESLA-FLEET.md) |
| No *Sign in with Tesla* button | Fleet lines in `.env` incomplete; Build |
| *NanoCPUs can not be set* | Remove any `cpus:` line from the compose file |
| New code not live | Build the project; a restart keeps the old image |

Full table: [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md).

## Scripts

| Script | Runs on | Purpose |
|---|---|---|
| `deploy/make-tesla-key.sh` | NAS, root | Tesla Fleet key pair; fixes DSM permissions on `config/` |
| `deploy/add-lyrics-address.sh` | NAS, root | DSM nginx rule for `/lyrics/` and the public key; health check |
| `deploy/register-tesla-domain.sh` | NAS, root | Registers `TESLA_FLEET_DOMAIN` with Tesla |
| `scripts/deploy-to-nas.ps1` | PC | Copies committed deployable files to the NAS share (dry run unless `-Apply`; `-IncludeDev` adds tests and examples) |
| `scripts/run-tests.ps1` | PC | 8 test suites, `sh -n` of the deploy scripts, compose check |
| `scripts/check-compose.py` | PC | Static check of `docker-compose.yml` and the Dockerfile without Docker |
| `scripts/preflight-push.ps1` | PC | Clean tree, no token variables, secret scan of files and history |
| `scripts/push-to-github.ps1` | PC | Preflight, then `git push -u origin main` if `origin` exists |

Publishing (fork or standalone): [docs/PUBLISHING.md](docs/PUBLISHING.md). Releases:
[docs/RELEASE-CHECKLIST.md](docs/RELEASE-CHECKLIST.md).

## Optional / future features

Work in progress. Off by default: a plain `docker compose up` (or a Container Manager Build) does not
start them, and nothing has to be set.

| Feature | Status | Turn on |
|---|---|---|
| bilibili mirror (`services/bili/`, upstream, unchanged) | WIP, not set up; the car menu shows a greyed-out **Bilibili (WIP)** item | [docs/BILIBILI.md](docs/BILIBILI.md): `--profile bili`, a private host name behind a login, then `LYRICS_BILI_URL` |

## Project layout

```text
tesla-hub/
├── docker-compose.yml        Container Manager project (build: ./services/lyrics)
├── .env.example              all settings, documented
├── config/                   allowed-cars.example.txt; real files stay local
├── services/lyrics/          app.py, static/ (car, phone, search pages), tests/, Dockerfile
├── services/bili/            optional bilibili mirror (upstream, unchanged; profile `bili`)
├── deploy/                   NAS scripts (root) and nginx.conf.example
├── scripts/                  PC tools: tests, compose check, deploy, preflight, push
├── docs/                     setup, Fleet API, sources, architecture, security, operations
├── .github/workflows/        CI: tests, deploy script syntax, compose config
├── CHANGELOG.md, LICENSE, THIRD_PARTY_NOTICES.md
```

Not included: the upstream in-car menu, browser test harness and oauth2/nginx examples; see
[docs/UPSTREAM-EXTRAS.md](docs/UPSTREAM-EXTRAS.md) to read them from history at `fa6e667`.
New features go into `services/<name>/` with their own compose block.

## Development

```bash
python -m venv .venv && . .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r services/lyrics/requirements.txt pyyaml
pwsh scripts/run-tests.ps1                         # or run each services/lyrics/tests/run_*_test.py
node services/lyrics/tests/run_lyrics_sync_test.js
```

`DISABLE_MXM_WARMUP=1` (set by the tests) skips the Musixmatch token fetch at start-up. Add
`?mock=1` to the page URL for a demo without a car.

## License and credits

MIT, see [LICENSE](LICENSE). Copyright (c) 2026 lyp04 (original tesla-hub) and the tesla-hub
contributors. Third-party packages and services: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

Credits: [lyp04/tesla-hub](https://github.com/lyp04/tesla-hub) (original lyrics service);
[LRCLIB](https://lrclib.net) and the other lyric sources; [zhconv](https://github.com/gumblex/zhconv),
[fugashi](https://github.com/polm/fugashi) and [UniDic](https://github.com/polm/unidic-lite) for
Chinese and Japanese text; Tesla's [Fleet API documentation](https://developer.tesla.com/docs/fleet-api).
