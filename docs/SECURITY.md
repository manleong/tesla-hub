# Security

## Reporting a vulnerability

Report vulnerabilities privately through GitHub's
[private vulnerability reporting](https://github.com/manleong/tesla-hub/security/advisories/new) for this repository, not in a
public issue. Do not include real tokens, VINs, PINs, cookies, host names or listening history.

## Design

- **PIN gate.** Nothing but `/healthz`, the login page and its own routes answers without the login
  cookie (`hub_login`, HttpOnly, `SameSite=Lax`, 180 days, limited to `COOKIE_PATH`). No
  `TOKEN_PAGE_PIN` = the site is closed. Wrong PINs are counted per client address (5 in 15 minutes
  lock that address). An unlinked car screen's login lasts 5 minutes; a phone's 30 minutes.
  (Temporary search-only mode: an open page's heartbeat keeps the song search routes usable longer, up to
  `LYRICS_SEARCH_ONLY_MAX_MINUTES`; page opens and Tesla routes are not extended.)
- **Devices.** Each browser is a device with a random cookie, stored only as a SHA-256 hash. A
  device reaches only its own record: its Tesla account, car, lyric offset and call counters.
- **Tesla tokens** belong to the Tesla account (the token's `sub`), live in `hub.json` in the data
  folder (mode 0600) and are never returned to a browser or written to the log. Sign out deletes the
  screen's link and, when no other screen uses the account, the account's tokens. Tesla offers no
  revoke call for these tokens; revoke consent on Tesla's own page if needed.
- **Linking a car screen** needs the 4-character code shown on that screen, which the step 2 QR
  code does not carry, so a forwarded link cannot bind someone else's account to your screen. Five
  wrong codes kill the link; ten from one address lock it for 15 minutes.
- **Sign in with Tesla (Fleet API)**: OAuth authorization code with PKCE (S256) and a single-use
  `state`; the client secret is read only from `.env` and never logged. A phone that started on
  another host returns there with a one-time ticket; the return host is fixed when the phone
  confirms the code, not by the callback request.
- **Pasted tokens** are accepted only after Tesla itself accepts them.
- **Allowed cars.** `config/allowed-cars.txt` (or `TESLA_ALLOWED_VINS`) is checked on every use;
  removing a VIN also stops screens already signed in with it; an unreadable file allows no car.
- **Spend guard.** Tesla calls are capped per screen (hour, month), per account (month) and for the
  whole server (month); counters survive restarts. Fleet API calls stop at the monthly cap.
- **Headers.** Pages are `no-store`; CSP, `X-Content-Type-Options: nosniff` and
  `X-Frame-Options: DENY` are set. HSTS is left to the reverse proxy.
- **Container.** Non-root user (uid 10001), read-only root file system, all capabilities dropped,
  `no-new-privileges`, memory and process limits, `/tmp` as a small `noexec` tmpfs.

## Operator responsibilities

- Serve the site over **HTTPS only**. The device and login cookies are bearer credentials.
- Keep `.env` (PIN, client secret), `tesla-private/` (the Fleet private key) and the data folder
  (`hub.json`: tokens) private and out of git. `tesla-private/` must never be under `config/`, which
  the container mounts.
- Use a PIN of 10 or more random characters on a public address.
- Keep one offline copy of `tesla-private/private-key.pem`; a lost key means a new key and a new
  partner registration.
- Use your **own** Tesla developer app (client id and secret). Never share or commit them.

## Third-party endpoints

The lyric sources are used through public web endpoints, several of them unofficial:

- **Musixmatch** is reached with the desktop application's **unofficial guest token**
  (`apic-desktop.musixmatch.com`), not an official API key. It may stop working or breach
  Musixmatch's terms. `LYRICS_ENABLE_MUSIXMATCH=false` turns it off completely.
- NetEase Cloud Music, KuGou, PetitLyrics and the Google Translate `gtx` endpoint are unofficial too;
  see [LYRICS-SOURCES.md](LYRICS-SOURCES.md).
- The Tesla Owner API (`client_id=ownerapi`) is undocumented; the Fleet API is the supported route.

Only track metadata (title, artist, duration) is sent to the lyric sources; no VIN, account or
Tesla data. Lyric text goes to Google Translate only when translation is used.

## Before publishing the repository

Run `scripts/preflight-push.ps1`. It refuses a dirty tree, token environment variables, secrets in
the files or anywhere in the history (tokens, private keys, JWTs, real PINs, VINs, e-mail
addresses, and the words in your local, git-ignored `.preflight-private`), and commit identities
that are not no-reply addresses. Fake test values are allowed by fingerprint in
`scripts/preflight-allow.txt`.
