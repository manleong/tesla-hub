# deploy/

NAS scripts for tesla-hub. Run as root (DSM Task Scheduler, user-defined script, user root), in this order:

| # | Script | When | Result |
|---|---|---|---|
| 1 | `make-tesla-key.sh` | once, before the Fleet rebuild | `make-tesla-key-result.txt` |
| 2 | `add-lyrics-address.sh` | after each rebuild of lyrics | `lyrics-check.log` |
| 3 | `register-tesla-domain.sh` | once, after 2 shows `Tesla public key (car.example.com): OK` | `register-tesla-domain-result.txt` |

The Fleet domain is `TESLA_FLEET_DOMAIN` in `.env` (default `car.example.com`); script 3 registers it and checks
the key there. Script 2 serves the key on car.example.com and car.example.net.
Result files are written to the project folder (`/volume1/personal/Docker Project/tesla-hub`).
`make-tesla-key.sh` never replaces an existing private key (`tesla-private/private-key.pem`); keep it out of git.

Examples (not scripts): `docker-compose.override.example.yml`, `nginx.conf.example`, `oauth2-proxy.cfg.example`.
