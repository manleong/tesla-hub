# Architecture

## Repository layout

The repository is a small monorepo of Docker services. Each service is self-contained in
`services/<name>/` (Dockerfile, code, static files, tests) and is one block in the root
`docker-compose.yml`. Everything that runs on the NAS host rather than in a container is in
`deploy/`; developer tools are in `scripts/`.

```text
tesla-hub/
├── docker-compose.yml        one project for DSM Container Manager (build: ./services/<name>)
├── .env.example              every setting, documented; copy to .env (git-ignored)
├── config/                   mounted read-only at /config (allowed cars, Tesla public key)
├── services/
│   └── lyrics/               the lyrics service: app.py, static/, tests/, Dockerfile
├── deploy/                   NAS scripts run as root (nginx address, Tesla key, partner registration)
├── scripts/                  PC tools: tests, compose check, deploy to the NAS share, push preflight
└── docs/                     setup, Fleet API, security, troubleshooting, migration, publishing
```

Why this shape:

- **Build context per service** (`./services/lyrics`): each image sees only its own files, so a
  change in one service does not rebuild another, and `.dockerignore` stays short.
- **One compose file at the root**: DSM Container Manager creates a project from a folder and
  uses its `docker-compose.yml` as is. Host-specific values live in `.env`
  (`LYRICS_DATA_DIR`, `BIND_ADDR`), not in edited copies of the compose file.
- **`deploy/` apart from `scripts/`**: `deploy/` is copied to the NAS and runs there as root;
  `scripts/` runs on the developer PC and is never copied.

## Runtime picture

```text
 car browser ─┐                                          ┌─► Tesla Owner API / Fleet API (capped)
 phone ───────┼─ HTTPS ─► DSM nginx ─► lyrics :8475 ─────┼─► LRCLIB, Musixmatch, NetEase, KuGou,
              │           /lyrics/      (gunicorn,       │   PetitLyrics (lyrics)
              │           /.well-known  Flask, 1 worker, ├─► iTunes Search (native titles)
              │           (public key)  8 threads)       └─► Google Translate (optional)
              │                            │
              │                            ├── /data   hub.json: devices, accounts, tokens, counters
              │                            └── /config allowed-cars.txt, tesla/<public key>.pem (ro)
```

The service keeps all state in one JSON file (`hub.json`, written atomically) plus small cache
files. One gunicorn worker with threads keeps that state in one process.

## Future services

A new feature becomes `services/<feature>/` with its own Dockerfile and a new block in
`docker-compose.yml` (its own port, user id and data folder). `scripts/deploy-to-nas.ps1` and CI
list the deployable paths explicitly; add the new folder there.

## Proposed later split (not done)

`services/lyrics/app.py` is one large module. Moving code was deliberately avoided in the
restructure (risk to a working system). When a second service needs the same parts, extract them
into a shared package, for example:

| Package (proposal) | Content now in `app.py` |
|---|---|
| `shared/auth` | PIN gate, device cookies, pairing codes, rate limits |
| `shared/tesla` | Owner/Fleet API client, token refresh, PKCE sign-in, partner key route |
| `shared/usage` | call counters and caps (screen, account, server, Fleet spend guard) |
| `services/lyrics` | lyric sources, matching, romanization, pages |

Steps: (1) add tests around the seam first, (2) move one area per commit with no behaviour
change, (3) build each service image from the repository root with a per-service Dockerfile path
so `shared/` is in the context.
