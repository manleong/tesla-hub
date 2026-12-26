# bilibili mirror (optional, work in progress)

**Status: not set up.** The service is in the repository but switched off. The car menu shows a
greyed-out, non-clickable **Bilibili (WIP)** / **哔哩哔哩（开发中）** item with the hint
"Future feature, not set up" until you finish the steps below.

## What it is

`services/bili/` is a reverse proxy of the bilibili desktop site for the Tesla in-car browser:
bilibili's pages, APIs and video streams are put on one origin, its login cookies stay in a
server-side jar, and an injected script scales the page to the car's window and draws video on a
canvas (WebCodecs). Details: the "bilibili mirror" section of the upstream README.

## Credit

Written by lyp04 in [lyp04/tesla-hub](https://github.com/lyp04/tesla-hub) (MIT). The files in
`services/bili/` are upstream `bili/` at commit `fa6e667`, **byte-identical**. Check it with:

```bash
git diff fa6e667:bili HEAD:services/bili      # no output = unchanged
```

Only the compose block (`bili`, profile `bili`) and the `BILI_*` variable names are this project's.
The upstream in-car menu (`menu/`) is not needed by it and is not included; without `BILI_MENU_URL`
the mirror simply shows no "back to menu" tab.

## Risks (read first)

- **It re-serves a third-party site.** bilibili's terms of service apply. Personal use with your own
  account only; never host it for others.
- **No login of its own, and it carries your bilibili login.** Anyone who can reach it uses your
  bilibili account. Keep it private: `BIND_ADDR=127.0.0.1` (default), and publish it only through a
  reverse proxy **with authentication** (upstream used nginx + oauth2-proxy). Nothing exposes it
  publicly by default.
- `data/bili/cookies.json` holds your bilibili session: back it up like a password, keep it out of git
  (the repository ignores `data/`).
- bilibili answers datacenter IP addresses with a 412 risk-control page; it needs a home connection.
- Do not watch video while driving.

## What to set (later)

1. **Login in front.** A host name of its own (e.g. `bili.car.example.com`; bilibili's pages expect
   the site root) on your reverse proxy, with a login (oauth2-proxy, Cloudflare Access, DSM's
   reverse proxy plus an auth layer). Set `BILI_LOCAL_COOKIES` to that login's cookie name prefix so it
   is never forwarded to bilibili.
2. **Data folder** writable by uid 10002: `install -d -m 700 -o 10002 -g 10002 data/bili` (or set
   `BILI_DATA_DIR`, outside any shared folder on Synology).
3. **`.env`** (uncomment what you need; all optional):

   | Variable | Default | Purpose |
   |---|---|---|
   | `BILI_PORT` | `8490` | Host port (on `BIND_ADDR`) |
   | `BILI_DATA_DIR` | `./data/bili` | Cookie jar and "continue watching" state |
   | `BILI_LOCAL_COOKIES` | `_oauth2_proxy` | Cookies of your login proxy, never sent to bilibili |
   | `BILI_MENU_URL` | empty | Optional "back" tab target on bilibili pages (e.g. the lyrics page) |
   | `BILI_UPSTREAM_LANG` | `zh-CN,zh;q=0.9` | Accept-Language sent to bilibili |
   | `BILI_LOG_LEVEL` | `INFO` | Log level |

4. **Start it:** `docker compose --profile bili up -d --build`, then
   `curl -f http://127.0.0.1:8490/__bili/healthz`. A plain `docker compose up` still starts only lyrics.
5. **Menu link:** set `LYRICS_BILI_URL=https://bili.car.example.com/` and rebuild/restart lyrics. The menu
   item turns into a normal link (same tab: the car browser handles extra tabs badly). Only `http(s)://`
   URLs and same-site paths (`/bili/`) are accepted; anything else keeps the item greyed out.
   Clearing it greys the item out again. No code change either way.

`LYRICS_BILI_URL` is not a secret: the page reads it from `/api/me`, which is behind the PIN gate.

## Synology DSM

Container Manager runs the compose file as is; the `bili` service has a profile, so a normal Build
does not build or start it. Starting it on DSM needs the profile: run
`docker compose --profile bili up -d --build` in the project folder as root (SSH, or a DSM Task
Scheduler user-defined script). Not tested on DSM yet; an old Compose without profile support would
start it, so check `docker compose version` (v2.x) first.
