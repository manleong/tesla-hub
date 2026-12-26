# Release checklist

1. `git status` is clean on `main`; the change is in logical commits.
2. `pwsh scripts/run-tests.ps1` passes (8 suites, `sh -n` of `deploy/*.sh`, compose check).
3. A user-visible change: check the car page at 804×638 and 1568×796 (narrow and wide car screens).
4. `CHANGELOG.md`: move items from *Unreleased* to a new version with today's date.
5. New or renamed setting: `.env.example`, `docker-compose.yml` (environment), README
   configuration table. `python scripts/check-compose.py` catches a compose variable missing
   from `.env.example`.
6. New NAS step: `deploy/README.md`, `docs/SETUP-NAS.md`, and if it changes an existing install,
   a migration note.
7. Tag: `git tag -a vX.Y.Z -m "vX.Y.Z"`.
8. NAS: `pwsh scripts/deploy-to-nas.ps1 -Target <NAS folder>` (or `$env:TESLA_HUB_NAS_PATH`), review, `-Apply`; Container Manager > Build; run
   `deploy/add-lyrics-address.sh` if needed; check `X-Hub-Build` and the car page.
9. Publishing: `pwsh scripts/push-to-github.ps1` (runs the preflight). Push the tag only after
   the preflight passed: `git push origin vX.Y.Z`.
