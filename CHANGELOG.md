# Changelog

All notable changes to this project. Dates are UTC+8.

## [Unreleased] – 2026-12-27

### Added
- Temporary search-only mode: tap the step 2 QR code 5 times to use song search with no Tesla. The open
  page stays past the 5-minute rule (cap `LYRICS_SEARCH_ONLY_MAX_MINUTES`, default 120); refresh or leaving
  follows the usual rules. New endpoint `POST /api/search-only` (PIN login required, rate limited).

### Changed
- The page title is **Tesla Browser Lyrics**, followed by the song name while one is on screen.
- The fine-tune seconds are bigger and bold, and the reset icon always shows above them.

### Changed (after the car test passed)
- **Auto** makes its early check at 15% of the song, never sooner than 15 s, so an
  early skip is corrected sooner. Still two reads per song.
- The default read mode is now called **Auto** (中文 **自动**). Only the name changed; a saved choice is kept.
  README and troubleshooting now say when a skipped song is corrected.
- The car name is shown in full when it fits: the menu popup is up to 560 px wide (was 380 px), and in
  the menu, Switch car and the phone car list only the name is ever cut short (ellipsis); the last 4
  VIN digits always show.
- README rewritten for newcomers: how it works, supported music players, costs, privacy, roadmap.

### Changed (owner feedback after car test 1)
- Live is not offered with Fleet sign-in: the greyed **Live (!)** chip and its explanation are gone, and
  the mode button cycles Auto and Manual. Pasted-token screens keep Live.
- Fine-tune and global delay: **+ now shows lyrics earlier** (lyrics behind the song), minus later (lyrics
  ahead). It was the other way round. Saved values keep their effect and are shown with the new sign.
- Press and hold minus or plus to repeat in 1 s, 2 s, then 5 s steps; a tap is still 0.5 s.
- Fine-tune range is now 60 s either way (was 10 s), for car songs and searched lyrics.
- Car song position now includes its age (slow Tesla call or cached reply), so lyrics no longer start
  that much behind.
- Global delay now also moves searched lyrics. With no song the bar shows 0.0s, not the last song's value.
- A long status note wraps instead of pushing the bottom bar off a narrow screen.
- Fine-tune reset: tap the value between the minus and plus buttons to go back to 0.0s. A reset icon
  shows above it when the offset is not 0.0.
- Phone step 2: no standing redirect URI help (an `error=` answer from Tesla still names the exact URI)
  and no step number badges.

### Fixed (car test 1, branch `fix/car-test-1`)
- Searched-lyric restart button showed an empty box in the car (U+27F2 not in the car's font). Every
  button icon is now inline SVG: restart, fine-tune and global delay -/+. `Live ⚠` is `Live (!)`,
  the current car in Switch car is marked `(current)` instead of a check mark.
- **Lyric sources** showed nothing while a searched lyric played (no current song). A searched lyric
  is now the current song: the popup lists its versions and a pick loads it; its fine-tune is saved
  per song. With no song at all the popup says what to do.
- Song search showed LRCLIB only: with no artist and no duration the identity check dropped every
  NetEase/KuGou/PetitLyrics row. A typed search now keeps rows whose title matches; all sources
  (plus Musixmatch when enabled) are asked in parallel (8 s cap) and each result names its source.
- Fleet sign-in return to another host built `/lyricsphone` when `TESLA_REDIRECT_URI` has no final
  slash; now `/lyrics/phone` with or without it.

### Added (car test 1)
- Car menu **Lyric alignment** (left, center, right), saved as `tesla-hub:align`; default left.
- Song search fields: plain text inputs outside a form (the car keyboard showed no Space key), a
  **Space** button that types a space at the caret, and a clear (x) button in each field.
- Phone step 2 prints the exact redirect URI this server sends to Tesla, with a hint for Tesla's
  "redirect_uri ... not registered" error; any other Tesla `error=` names it too.
- CJK, kana or hangul title/artist: NetEase is asked before LRCLIB. NetEase calls from the picker and
  song search share a 5-per-10-s limit.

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
