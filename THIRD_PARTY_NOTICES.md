# Third-party notices

## Based on

tesla-hub by lyp04 — https://github.com/lyp04/tesla-hub — MIT License,
Copyright (c) 2026 lyp04. This project is a modified version of it; see [LICENSE](LICENSE).
The first seven commits of this repository's history are lyp04's, unchanged.

## Python packages (installed at build time, not included in this repository)

| Package | License | Source |
|---|---|---|
| Flask | BSD-3-Clause | https://github.com/pallets/flask |
| gunicorn | MIT | https://github.com/benoitc/gunicorn |
| qrcode | BSD-3-Clause | https://github.com/lincolnloop/python-qrcode |
| fugashi | MIT; includes MeCab, BSD-3-Clause | https://github.com/polm/fugashi |
| unidic-lite | MIT or WTFPL; includes UniDic 2.1.2, BSD | https://github.com/polm/unidic-lite |
| zhconv | code MIT; conversion tables GPL-2.0-or-later (from MediaWiki and OpenCC) | https://github.com/gumblex/zhconv |

Docker images built from this repository contain these packages. **The zhconv conversion tables in
such an image are under GPL-2.0-or-later**; their source is at the zhconv link above. If you
distribute a built image, include the GPL-2.0 text and that source pointer with it.

Optional bilibili mirror (`services/bili/`, only built with `--profile bili`):

| Package | License | Source |
|---|---|---|
| aiohttp | Apache-2.0 | https://github.com/aio-libs/aiohttp |
| brotli | MIT | https://github.com/google/brotli |

`services/bili/` is lyp04's upstream `bili/` (commit `fa6e667`), unchanged, MIT.

Base image: `python:3.12-slim` (Debian; its packages carry their own licenses).

## Services

This software calls third-party services at run time: Tesla (Owner API and Fleet API), LRCLIB,
NetEase Cloud Music, KuGou, PetitLyrics, Musixmatch, the iTunes Search API and Google Translate.
Several of these endpoints are unofficial (see [docs/LYRICS-SOURCES.md](docs/LYRICS-SOURCES.md)).
Each service has its own terms; you are responsible for complying with them.
The optional bilibili mirror re-serves bilibili's website (www.bilibili.com and its API and video
hosts) through your server; bilibili's terms of service apply, and it is for private use with your
own account only. Lyrics belong to
their rights holders and are not stored in or distributed with this repository.

Not affiliated with Tesla, TeslaMate, bilibili or any lyrics provider.
