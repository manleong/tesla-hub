# Synology NAS setup (DSM 7.2, Container Manager)

The README has the overall order. This page gives the DSM click paths and the permission details.
Paths use `/volume1/docker/tesla-hub` for the project folder and
`/volume1/tesla-hub-data/lyrics` for the data folder (directly under the volume, so it is not an SMB shared folder); any names work.

## Before you start

| Need | Where in DSM |
|---|---|
| DSM 7.2 or newer, x86_64 or arm64 | Control Panel > Info Center |
| Container Manager | Package Center > Container Manager > Install |
| A host name that points to your router | Control Panel > External Access > DDNS (or your own domain) |
| Port 443 (and 80 for Let's Encrypt) forwarded to the NAS | your router |
| A certificate for the host name(s) | Control Panel > Security > Certificate > Add > Let's Encrypt; set it as default or assign it to the DSM web service |

The lyrics page is served by DSM's own nginx under `https://<host>/lyrics/`, through a small rule
file that `deploy/add-lyrics-address.sh` writes. No DSM reverse-proxy entry is needed.

## 1. Project folder

1. File Station: create the project folder (for example in the `docker` shared folder).
2. Put the repository files in it. From a PC with the repository: map the share as a drive, then
   `pwsh scripts/deploy-to-nas.ps1 -Target <drive>:\<folder> -IncludeDev -Apply` (`-IncludeDev` adds
   `.env.example`, `config/allowed-cars.example.txt`, the tests and the deploy README / nginx example;
   later updates leave it out and copy only what the NAS runs). Without git: download the
   repository ZIP (GitHub: Code > Download ZIP) and copy `docker-compose.yml`, `.env.example`, `services/`, `deploy/`, `config/`.
3. Copy `.env.example` to `.env` in the same folder and fill it in (README, "Configuration").

## 2. Data folder (outside the share if you can)

The container runs as uid/gid **10001**, which DSM does not know. Create the data folder once as
root (Control Panel > Task Scheduler > Create > Scheduled Task > User-defined script, user `root`,
Enabled unticked, then Run):

```sh
install -d -m 700 -o 10001 -g 10001 /volume1/tesla-hub-data/lyrics
```

Then set `LYRICS_DATA_DIR=/volume1/tesla-hub-data/lyrics` in `.env`. Keeping it out of an
SMB share keeps the Tesla tokens in `hub.json` away from share users.

## 3. Allowed cars

1. Create `config/allowed-cars.txt` from `config/allowed-cars.example.txt`, one VIN per line.
2. The container must be able to read `config/`. Either run `deploy/make-tesla-key.sh` (it removes
   DSM's ACL from `config/`, sets the folder to 755 and the file to 644), or in File Station:
   `config` > Properties > Permission > Create > **Everyone**: Read, apply to sub-folders and files.
3. Edits take effect at once, no restart. An unreadable file allows **no** car (fail closed);
   the log then says `NO car is allowed`.

## 4. Create the project

1. Container Manager > Project > Create.
2. Project name `tesla-hub`; Path: the project folder; Source: *Use existing docker-compose.yml*.
3. Skip the web portal option. Done: Container Manager builds the image and starts `tesla-hub-lyrics`.
4. Check: Container > `tesla-hub-lyrics` > Log shows `Listening at: http://0.0.0.0:8475`.

If DSM says *NanoCPUs can not be set*, a `cpus:` line was added to the compose file; remove it
(Synology kernels lack CFS quota).

## 5. Web address

Run as root: `sh "/volume1/docker/tesla-hub/deploy/add-lyrics-address.sh"` (Task Scheduler as
above). Needs `LYRICS_HOSTS` in `.env`. Result in `lyrics-check.log`: `App: OK` and
`/lyrics (<host>): OK` and `Tesla return /lyrics?code= (<host>): OK` for each host. Keep this task: **run it again after every DSM update**,
which rewrites nginx and drops the rule.

## 6. Updating

1. On the PC: `git pull` (or your own commits), `pwsh scripts/run-tests.ps1`.
2. `pwsh scripts/deploy-to-nas.ps1 -Target <drive>:\<folder>` (dry run), then `-Apply`.
3. Container Manager > Project > `tesla-hub` > Action > **Build** (rebuilds the image from the new
   files; a plain restart keeps the old code). Then run `add-lyrics-address.sh` if the log or a
   DSM update asks for it.
4. Check: `curl -sI https://<host>/lyrics/api/auth/status | grep -i x-hub-build` changes when
   `index.html` changed; open car tabs reload by themselves.

## 7. Backup

| Back up | Why |
|---|---|
| `.env` | PIN, Fleet client secret, host names |
| `tesla-private/private-key.pem` (offline copy too) | lost key = new key and new registration |
| `config/` | allowed cars, public key |
| data folder (`hub.json`, `sessions.json`, `mxm_token.json`, `reported.json`) | screens, PIN logins and Tesla sign-ins (optional: without it, screens sign in again) |

Hyper Backup of the project and data folders covers all four. Do not put backups in a public share.
