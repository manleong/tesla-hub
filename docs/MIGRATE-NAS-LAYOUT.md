# Migrate a NAS install to the services/ layout

For an install made before the restructure: compose had `build: ./lyrics`, an absolute data path
edited into `docker-compose.yml`, and host names inside `deploy/add-lyrics-address.sh`. The new
layout builds from `./services/lyrics`, reads the data path and the host names from `.env`, and
keeps `docker-compose.yml` identical to the repository.

Kept as they are: `.env` (two lines added), `config/`, `tesla-private/`, the data folder. Screens
stay signed in: the data folder does not move.

## Steps

1. **Container Manager** > Project > `tesla-hub` > Action > **Stop**, then Action > **Delete**
   (this deletes the project entry and container, not the folder or the data). Then
   Image > `tesla-hub-lyrics` > Delete, or Project list > **Clean** for unused images.
2. **`.env`** (File Station > right-click > Open with Text Editor), add two lines:
   ```dotenv
   LYRICS_DATA_DIR=<the absolute path your old compose mounted at /data>
   LYRICS_HOSTS=<primary host> <other hosts>
   ```
   The old path is the left part of the `- …:/data` line in the old `docker-compose.yml`.
3. **On the PC**: copy the NAS `docker-compose.yml` to `docker-compose.yml.old` (for undo). Then
   `pwsh scripts/deploy-to-nas.ps1` (dry run, check the list), then
   `pwsh scripts/deploy-to-nas.ps1 -Apply`. It refuses to run while step 2's
   `LYRICS_DATA_DIR` is missing.
4. **Container Manager** > Project > **Create**: name `tesla-hub`, path = the project folder,
   *Use existing docker-compose.yml*. It builds and starts.
5. **Task Scheduler**: run `deploy/add-lyrics-address.sh` as root. `lyrics-check.log` must show
   `App: OK`, `/lyrics (<host>): OK` for each host and `Tesla public key (<domain>): OK`.
6. Open the car page once. When everything works, delete the old `lyrics/` folder in the project
   folder (no longer used). The root `add-lyrics-address.sh` wrapper, if you have one, keeps working.

Undo: stop and delete the new project, copy the previous `docker-compose.yml` and `lyrics/`
back (keep a copy before step 3), create the project again.
