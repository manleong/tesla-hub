# Upstream extras (kept in git history)

This repo is a fork of [lyp04/tesla-hub](https://github.com/lyp04/tesla-hub) (MIT).
The fork point is upstream commit `fa6e667` ("Lyrics packaging and tests; browser test harness"),
also kept as the branch `upstream-base`.

Some upstream files are no longer in this tree. They are unchanged in history at `fa6e667`:

| Path at `fa6e667` | What it is |
|---|---|
| `menu/` | in-car launcher page (`index.html`, `menu-config.example.js`) |
| `test/` | Docker/Playwright browser test harness (`run.sh`, `shot.js`, `snippets/`, ...) |
| `deploy/oauth2-proxy.cfg.example` | oauth2-proxy example config |
| `deploy/docker-compose.override.example.yml` | compose override example |
| `deploy/nginx.conf.example` | upstream nginx example (this tree has a newer one) |
| `bili/` | bilibili mirror at its original path; the same files, unchanged, are now `services/bili/` |

## Read them

```bash
git ls-tree -r fa6e667 --name-only        # every file at the fork point
git show fa6e667:menu                     # list the menu/ folder
git show fa6e667:menu/index.html          # print one file
git checkout fa6e667 -- menu              # restore menu/ into your working tree
git restore --staged menu && rm -r menu   # undo that restore
```

Use `upstream-base` in place of `fa6e667` if you prefer the branch name.
These files are lyp04's work under the MIT License (see `LICENSE`), not changed by this fork.
