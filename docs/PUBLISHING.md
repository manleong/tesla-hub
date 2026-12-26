# Publishing to GitHub

The history starts with lyp04's seven upstream commits (`18acacc` … `fa6e667`, MIT), unchanged,
followed by this project's commits. That keeps both choices open. Nothing is pushed by any script
until a remote named `origin` exists, and `scripts/push-to-github.ps1` pushes only `main`.

Before either choice:

1. `LICENSE` keeps "Copyright (c) 2026 lyp04". The second line,
   `Copyright (c) 2026 manleong (tesla-hub changes)`, is the owner-name line: change `manleong` to
   the public name or GitHub handle you want, and commit.
2. If your GitHub handle is not `manleong`, update the default `LYRICS_USER_AGENT` in
   `services/lyrics/app.py` and the clone URLs in `README.md`.
3. Commit identities must be no-reply addresses (`<id>+<user>@users.noreply.github.com` or
   `<user>@users.noreply.github.com`). Set them for this repository:
   `git config user.email <user>@users.noreply.github.com`.
4. Put your private words (real host names, client id, personal e-mail) one per line in
   `.preflight-private` (git-ignored), then run `pwsh scripts/preflight-push.ps1` until it passes.

## (a) Fork of lyp04/tesla-hub

Shows the link to the original on GitHub ("forked from lyp04/tesla-hub"). A fork of a public
repository is public.

With the GitHub CLI:

```powershell
gh auth login
gh repo fork lyp04/tesla-hub --clone=false            # creates <you>/tesla-hub
git remote add origin https://github.com/<you>/tesla-hub.git
pwsh scripts/push-to-github.ps1                       # preflight, then git push -u origin main
```

On the web: open https://github.com/lyp04/tesla-hub > **Fork** > owner = you > **Create fork**,
then the `git remote add` and push lines above. The fork's `main` already has the upstream
commits, so the push only adds this project's commits on top (no force push needed). This holds
while lyp04's `main` is still at `fa6e667` (checked 2026-12-27). If it has moved on, the push is
refused as non-fast-forward: then `git fetch upstream` and rebase onto it, or push to a new
branch (`git push -u origin main:tesla-hub`) and make that the fork's default branch.

## (b) Standalone repository

Public or private, no fork link. The MIT notice in `LICENSE` and `THIRD_PARTY_NOTICES.md` keep the
attribution that the license requires.

```powershell
gh auth login
gh repo create <you>/tesla-hub --private --source . --remote origin --description "Synced lyrics for the Tesla in-car browser"
# or --public instead of --private
pwsh scripts/push-to-github.ps1
```

On the web: https://github.com/new > name `tesla-hub` > Private or Public > do **not** add a
README, license or .gitignore > **Create repository**, then:

```powershell
git remote add origin https://github.com/<you>/tesla-hub.git
pwsh scripts/push-to-github.ps1
```

## After the first push

- Settings > Security: turn on private vulnerability reporting and secret scanning.
- The CI workflow (`.github/workflows/test.yml`) runs the tests on every push.
- Never push other local branches; the push script pushes `main` only.
