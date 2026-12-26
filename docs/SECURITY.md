# Security

Please report vulnerabilities privately through GitHub's
[private vulnerability reporting](../../security/advisories/new) for this repository, not
in a public issue. Do not include real tokens, VINs, cookies, database details or
listening history in reports.

## Design notes

- The bilibili mirror has no login of its own; it listens on 127.0.0.1 by default and is meant to
  sit behind a reverse proxy with authentication. Anyone who reaches it uses the bilibili account
  logged in through it.
- The lyrics service may be public. Each browser is a device with a random cookie (stored only as a
  SHA-256 hash). A device can only ever reach its own record: its Tesla account, car, lyric offset and
  call counters. Tesla tokens belong to the Tesla account (identified by the token's `sub`), live in
  `data/lyrics/hub.json` (mode 0600), and are never returned or logged. A device that is not signed
  in is answered without a Tesla call. Tesla calls are capped per device (hour and month), per
  account (month) and in total (month); stored devices and accounts are capped too, and device,
  QR-code and sign-in creation are rate limited per client address (`TRUST_PROXY=1` behind one proxy).
- Binding a Tesla account to a screen needs the 4-character code shown on that screen, which is not
  part of the QR code, so a phishing link cannot bind a victim's account to an attacker's screen.
  Five wrong codes kill the link, ten from one address lock it for 15 minutes. State-changing routes
  need JSON bodies and the cookie is `SameSite=Lax`, so a foreign page cannot act for a device.
- `config/allowed-cars.txt` (or `TESLA_ALLOWED_VINS`) limits which cars can be chosen and is checked on
  every use, so removing a VIN also stops screens already signed in with it; an unreadable file allows no car.
  A pasted token is accepted only after Tesla itself accepts it. The device cookie is a bearer credential:
  anyone who copies it acts as that screen (its car's media, and its sign-out), so serve the page
  over HTTPS only.
- The mirror only talks to bilibili hosts (an allowlist), does not follow redirects, keeps
  bilibili's HttpOnly login cookies server-side, sends them only to bilibili hosts, and
  drops the login layer's cookies and headers before forwarding.
- Containers run as non-root users with a read-only root filesystem, no capabilities and
  `no-new-privileges`.
