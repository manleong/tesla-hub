# Changelog

All notable changes to this project. Dates are UTC+8.

## [Unreleased] – 2026-12-27

### Changed
- Repository restructured as a monorepo of Docker services: the lyrics service lives in
  `services/lyrics/` (build context `./services/lyrics`); NAS scripts in `deploy/`, PC tools in
  `scripts/`, documentation in `docs/`.
- One `docker-compose.yml` for the PC and Synology DSM: the data folder comes from
  `LYRICS_DATA_DIR`; no `cpus:` limit (Synology kernels refuse it).
- `deploy/add-lyrics-address.sh` reads the host names from `LYRICS_HOSTS` and
  `TESLA_FLEET_DOMAIN` in `.env`; all deploy scripts find the project folder from their own path.
- `TESLA_FLEET_DOMAIN` has no built-in default; host names live only in `.env`.
- `scripts/deploy-to-nas.ps1`: no built-in target (`-Target` or `TESLA_HUB_NAS_PATH`); blocks an
  empty or non-`/volume...` `LYRICS_DATA_DIR` while the NAS compose still mounts an absolute data
  path; copies `services/bili/` only with `-IncludeBili`.
- `scripts/deploy-to-nas.ps1` copies only what the NAS runs: `docker-compose.yml`,
  `services/lyrics/` without `tests/`, and `deploy/*.sh`. New `-IncludeDev` switch copies the tests,
  `.env.example`, `config/allowed-cars.example.txt`, `deploy/README.md` and
  `deploy/nginx.conf.example` as well (first install).
- `docs/MIGRATE-NAS-LAYOUT.md`: backup step first, dry run and copy before the old project is
  stopped, undo covers `deploy/`, check that the bili profile did not start.

### Added
- Optional bilibili mirror back in `services/bili/` (lyp04's upstream `bili/` at `fa6e667`,
  byte-identical), as compose service `bili` under profile `bili`: not started by default.
  See `docs/BILIBILI.md`.
- Car menu item **Bilibili (WIP)** / **哔哩哔哩（开发中）**: greyed out and inert while
  `LYRICS_BILI_URL` is empty (default); a normal same-tab link once it is set. The value reaches
  the page through `/api/me` (behind the PIN gate).
- `LYRICS_ENABLE_MUSIXMATCH` (default `true`) and `LYRICS_USER_AGENT`.
- `scripts/deploy-to-nas.ps1`, `scripts/preflight-push.ps1`, `scripts/push-to-github.ps1`,
  `scripts/run-tests.ps1`, `scripts/check-compose.py`.
- `THIRD_PARTY_NOTICES.md`; docs for NAS setup, the Tesla Fleet API, lyric sources,
  architecture, security, troubleshooting, migration, publishing and releases.

### Removed
- The in-car menu and the browser test harness are no longer in this repository (they remain in
  lyp04's upstream history). The bilibili mirror is back as an optional service (see Added).

## 2026-12-26 – multi-device lyrics with Tesla sign-in

- Sign in with Tesla (Fleet API, OAuth code + PKCE) with a cross-host return, a server-wide Fleet
  spend guard and NAS scripts for the key pair and the partner registration.
- Two-step car sign-in (PIN + car code, then the phone links the Tesla account), song search
  without a Tesla, account menu, English / Chinese switch.
- Multi-device: each browser has its own Tesla account, car and counters; allowed-cars file;
  PIN gate in front of everything.
- Phone sign-in (QR, PKCE, token paste), monthly call caps, low-call read modes, Japanese and
  Korean matching and romanization.

## 2026-11-24 – upstream

- lyp04/tesla-hub: in-car menu, synced lyrics service and bilibili mirror (MIT).
