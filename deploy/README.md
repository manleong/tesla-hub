# deploy/

Scripts for a Synology NAS (DSM 7.2). They run on the NAS as **root**, through DSM Task Scheduler
(Control Panel > Task Scheduler > Create > Scheduled Task > User-defined script, user `root`,
"Enabled" unticked, run by hand). Each one finds the project folder from its own location
(the parent of `deploy/`), so the command is simply:

```sh
sh "/volume1/<share>/<folder>/tesla-hub/deploy/<script>.sh"
```

| # | Script | When | Reads from `.env` | Result file (project folder) |
|---|---|---|---|---|
| 1 | `make-tesla-key.sh` | once, before the first Fleet build | nothing | `make-tesla-key-result.txt` |
| 2 | `add-lyrics-address.sh` | after each rebuild and after every DSM update | `LYRICS_HOSTS`, `TESLA_FLEET_DOMAIN` | `lyrics-check.log` |
| 3 | `register-tesla-domain.sh` | once, after 2 shows `Tesla public key (<domain>): OK` | the container's `TESLA_FLEET_DOMAIN`, `TESLA_REDIRECT_URI`, client id and secret | `register-tesla-domain-result.txt` |

- `make-tesla-key.sh` never replaces an existing private key (`tesla-private/private-key.pem`).
  It also removes DSM's ACL from `config/` so the container user (uid 10001) can read the public
  key and `allowed-cars.txt`.
- `add-lyrics-address.sh` writes `/usr/local/etc/nginx/conf.d/www.tesla-lyrics.conf`, tests it with
  `nginx -t` and puts the old file back if nginx rejects it. `/lyrics` (no slash) redirects to `/lyrics/`
  with the query kept, so a Tesla redirect URI without the final `/` works; the log line
  `Tesla return /lyrics?code= (<host>): OK` checks it. Undo:
  `rm /usr/local/etc/nginx/conf.d/www.tesla-lyrics.conf && nginx -s reload`.
- `register-tesla-domain.sh` reads the client secret inside the container and never prints it.
- `TESLA_HUB_DIR=/path` overrides the project folder for any of them.

`nginx.conf.example` is for a plain Linux host with its own nginx; DSM does not need it.
Full steps: [docs/SETUP-NAS.md](../docs/SETUP-NAS.md) and [docs/TESLA-FLEET.md](../docs/TESLA-FLEET.md).
