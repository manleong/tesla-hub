# Migrate a NAS install to the services/ layout

For an install made before the restructure: compose had `build: ./lyrics`, an absolute data path
edited into `docker-compose.yml`, and host names inside `deploy/add-lyrics-address.sh`. The new
layout builds from `./services/lyrics`, reads the data path and the host names from `.env`, and
keeps `docker-compose.yml` identical to the repository.

Kept as they are: `.env` (two lines added), `config/`, `tesla-private/`, the data folder. Screens
stay signed in: the data folder does not move.

This assumes the old compose mounted an **absolute** data path (`- /volume1/...:/data`). If yours
mounted a relative one (for example `./lyrics/data:/data`), move that folder out first and use its
new absolute path below; the dry run refuses to copy until `LYRICS_DATA_DIR` is an absolute
`/volume...` path.

If your old `docker-compose.yml` had your own values written as `${VAR:-value}` defaults, put
those values into `.env` too: the new compose has the repository's defaults.

## Steps

The site keeps running until step 4. Steps 0 to 3 only copy files.

0. **Back up** (File Station: select, right-click > Copy to, or Download) to a private folder
   outside the project folder:
   - `.env`
   - `config/`
   - `tesla-private/`
   - the data folder (the path left of `:/data` in the old `docker-compose.yml`)
   - the old `docker-compose.yml`
   - `deploy/` and `lyrics/` (step 3 overwrites `deploy/*.sh`; step 6 deletes `lyrics/`)
1. **`.env`** (File Station > right-click > Open with Text Editor), add two lines:
   ```dotenv
   LYRICS_DATA_DIR=<the absolute path your old compose mounted at /data>
   LYRICS_HOSTS=<primary host> <other hosts>
   ```
   Copy the path exactly: the left part of the `- …:/data` line in the old `docker-compose.yml`,
   for example `/volume1/docker/tesla-hub/data/lyrics`. An empty value or a typo would start the
   new project with an empty data folder (every screen signed out; the old data is not lost).
   DSM's Text Editor may save with Windows line endings (CRLF); the scripts and compose handle
   that, so no need to fix it.
2. **On the PC, dry run**: `pwsh scripts/deploy-to-nas.ps1 -Target <drive>:\<project folder>`.
   Check the list. It must not say `BLOCKED`; if it does, fix `.env` and run it again. Nothing is
   written yet, and the old project is still running.
3. **On the PC, copy**: the same command with `-Apply`. The running container is not affected (it
   uses the image built from `lyrics/`).
4. **Container Manager** > Project > `tesla-hub` > Action > **Stop**, then Action > **Delete**
   (this deletes the project entry and container, not the folder or the data). Then
   Image > `tesla-hub-lyrics` > Delete, or Project list > **Clean** for unused images.
5. **Container Manager** > Project > **Create**: name `tesla-hub`, path = the project folder,
   *Use existing docker-compose.yml*. It builds and starts `tesla-hub-lyrics` only.
   **Check that it did not start the optional bili service**: Container Manager > Container must
   list `tesla-hub-lyrics` and no `tesla-hub-bili`, and Image must have no `tesla-hub-bili`. The
   compose puts bili behind `profiles: [bili]`, which Compose v2 skips. If DSM's Compose is too old
   for profiles and starts it anyway: stop and delete the project, delete the `bili:` block from
   the NAS `docker-compose.yml` (the deploy script does not copy `services/bili/` unless you pass
   `-IncludeBili`), and create the project again.
6. **Task Scheduler**: run `deploy/add-lyrics-address.sh` as root. `lyrics-check.log` must show
   `App: OK`, `/lyrics (<host>): OK` for each host and `Tesla public key (<domain>): OK`.
7. Open the car page once. When everything works, delete the old `lyrics/` folder in the project
   folder (no longer used). The root `add-lyrics-address.sh` wrapper, if you have one, keeps working.
8. Optional slim-down: the deploy script now copies only what the NAS runs (`docker-compose.yml`,
   `services/lyrics/` without `tests/`, `deploy/*.sh`). Files from an earlier copy show as `extra`
   in the dry run: `services/lyrics/tests/`, `.env.example`, `deploy/README.md`,
   `deploy/nginx.conf.example`, `config/allowed-cars.example.txt`. You may delete them; the image does not
   use them (the Dockerfile copies only `app.py`, `requirements.txt` and `static/`), so no rebuild is
   needed. `-IncludeDev` copies them back.

## Undo

Before step 4: nothing to undo for the running site. To put the files back, restore
`docker-compose.yml` and `deploy/` from the step 0 backup and remove the two `.env` lines.

After step 4: stop and delete the new project, restore `docker-compose.yml`, `deploy/` and
`lyrics/` from the step 0 backup (`lyrics/` is still in place until step 7), create the project
again, then run the old `deploy/add-lyrics-address.sh` as root.
