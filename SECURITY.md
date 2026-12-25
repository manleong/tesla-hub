# Security

Please report vulnerabilities privately through GitHub's
[private vulnerability reporting](../../security/advisories/new) for this repository, not
in a public issue. Do not include real tokens, VINs, cookies, database details or
listening history in reports.

## Design notes

- Neither service has a login of its own; both listen on 127.0.0.1 by default and are meant
  to sit behind a reverse proxy with authentication. Anyone who reaches the bilibili
  mirror uses the bilibili account logged in through it; anyone who reaches the lyrics
  service sees what the car is playing and can change the global lyric offset.
- The lyrics service holds a Tesla access token (and maybe a refresh token) in `.env` and
  `data/lyrics/tesla-token.json` (mode 0600); keep both private. The `/token` page that
  replaces them needs `TOKEN_PAGE_PIN`, locks after five wrong PINs in 15 minutes, never
  returns or logs a token, and should only be reached over HTTPS. Tesla calls are capped
  per hour (`TESLA_MAX_CALLS_PER_HOUR`).
- The mirror only talks to bilibili hosts (an allowlist), does not follow redirects, keeps
  bilibili's HttpOnly login cookies server-side, sends them only to bilibili hosts, and
  drops the login layer's cookies and headers before forwarding.
- Containers run as non-root users with a read-only root filesystem, no capabilities and
  `no-new-privileges`.
