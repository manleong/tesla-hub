# Lyric sources: review and stored notes

Review of how the lyrics service finds lyrics, written 2026-12-26, plus notes kept for later.
Function names refer to `services/lyrics/app.py`.

## Unofficial endpoints (read first)

- **Musixmatch**: unofficial desktop-app guest token, not an official API key. Off with
  `LYRICS_ENABLE_MUSIXMATCH=false`.
- **NetEase Cloud Music**: unofficial, undocumented web API; may block or change without notice.
- **KuGou**: unofficial, undocumented endpoint; may block or change without notice.
- **PetitLyrics**: unofficial endpoint; may block or change without notice.
- **Google Translate** (`translate.googleapis.com`, `client=gtx`): unofficial free endpoint; the
  official service is the paid Cloud Translation API.
- LRCLIB (open API) and the iTunes Search API are official public endpoints with their own limits.

## A. Our current lyric sourcing

### A.1 Sources and order

All lookups run on the server (`services/lyrics/app.py`). The car browser never calls a
lyric site directly.

| Step | Source | Endpoint | Kind |
|---|---|---|---|
| 0 | Title check | none | Title containing "instrumental", "纯音乐", "off vocal" etc. returns "instrumental" at once (`_INST_TITLE`). |
| 1 | Musixmatch | `apic-desktop.musixmatch.com` (desktop-app token) | Synced only; also gives a high-confidence "instrumental" verdict. Runs first, alone. |
| 2a | iTunes Search | `itunes.apple.com` (HK, TW, CN, JP, KR stores) | Only when the title has no CJK/kana/hangul and a duration is known: recovers the native title/artist (Apple often romanizes or translates them). NetEase search is a second recovery path (`_netease_native_fallback`). |
| 2b | LRCLIB, PetitLyrics, NetEase, KuGou | `lrclib.net`, `p0.petitlyrics.com`, `music.163.com` (direct), `lyrics.kugou.com` | Run in parallel (`_try_sources`). Priority order: LRCLIB > PetitLyrics > NetEase > KuGou. |

Order is the same for every language (`get_lyrics`, base list
`musixmatch, lrclib, petitlyrics, netease, kugou`). A user-chosen source moves
to the front. The manual search page (`/api/candidates`) adds KuGou only when
the title contains CJK.

### A.2 Rules

| Topic | Ours |
|---|---|
| Parallel race | All step-2 sources start together. Overall wait 5 s if nothing hits. After the first hit, a higher-priority source gets 0.6 s more, then the best hit so far wins. |
| Timeouts | LRCLIB get 7 s, search 6 s; NetEase 5 s per call; Musixmatch 5-7 s; iTunes 6 s. |
| Match: NetEase / KuGou / PetitLyrics | `_match_ok`, fail-closed: title must match (exact, substring ≥50 %, suffix-stripped, or cross-script romanized); artist must match (token, CJK run, romaji, cross-script); duration within **6 s** when both are known; if title or artist is missing, duration is required. |
| Match: LRCLIB | Exact `/api/get` with title + artist + duration (LRCLIB itself allows about ±2 s). Search fallback checks **title only** (`title_matches`); artist and duration are not checked. |
| Match: Musixmatch | Score: exact title +45, artist +18, duration up to +24; needs ≥35 and synced lyrics. |
| Synced vs plain | Synced only, except PetitLyrics plain text, which is spread evenly over the song (`make_approx_lrc`). LRCLIB `plainLyrics` is ignored. Minimum 4 lyric lines. |
| Word-by-word timing | PetitLyrics word-sync is converted to line LRC. LRCLIB/NetEase word timing (`yrc`, enhanced LRC) is not used. |
| CJK handling | Traditional→Simplified folding, katakana→romaji, Hangul Revised Romanization, cross-script title/artist match, native-title recovery via iTunes/NetEase, Japanese furigana and romaji, Korean romanization on display. |
| Caching | In memory: resolved song 24 h (512 entries, key = title+artist+2 s duration bucket); by-id lyrics 24 h; candidate checks 6 h. Lost on restart. |
| Rate limits | Inbound: 3 concurrent lyric requests, provider pool 6 threads / 10 slots, manual search capped per 10 min per IP. Outbound: NetEase calls from the source picker and song search share one limit of 5 per 10 s (`_netease_spacer`); automatic lookups are not spaced. |
| Failure | Each source failure is swallowed; next source is tried; no result → empty lyrics. A stale "instrumental" or "none" result is cached 24 h too. |
| Third-party relays | None. NetEase is called directly, not through a public relay. |
| Privacy | Song title, artist and duration go to Musixmatch, LRCLIB, PetitLyrics, NetEase, KuGou and Apple iTunes, from the NAS IP. No Tesla data, VIN or user ID is sent. Translation (when used) sends lyric lines to Google Translate. |

### A.3 Live spot check (2026-12-26, 16 requests, spaced 1.5 s)

Direct calls the same way the app makes them (LRCLIB exact get; NetEase top
search hit, then its lyric).

| Song | LRCLIB exact | NetEase top hit | NetEase synced |
|---|---|---|---|
| 晴天 / 周杰伦 (zh) | synced | a cover "晴天 (原唱 周杰伦)" | yes |
| 小幸运 / 田馥甄 (zh) | 404 | a cover by "田馥甄的小迷妹" | yes |
| 夜に駆ける / YOASOBI (ja) | plain only | correct | yes |
| 에잇 / IU (ko) | 404 | correct (feat. SUGA) | yes |
| Shape of You / Ed Sheeran (en) | synced | correct | yes |

LRCLIB synced: 2/5. NetEase synced: 5/5, but 2 of 5 top hits were covers.
Latency: LRCLIB 0.4-0.7 s, NetEase 0.8-1.4 s per call. The LRCLIB search
fallback, Musixmatch, PetitLyrics and KuGou were not tested.

Note on 小幸运: our artist check accepts a CJK run found inside the candidate
artist, so "田馥甄" matches "田馥甄的小迷妹". With a 1 s duration gap this cover
would pass `_match_ok` if ranked first. The scorer usually ranks the original
higher, but this is not guaranteed.

### A.4 Article vs ours

| Article feature | Ours | Gap | Risk | Recommended action (effort) |
|---|---|---|---|---|
| LRCLIB first for non-Chinese titles | Musixmatch first, then LRCLIB top priority in the race | None in practice; we have one more source | Musixmatch uses an unofficial desktop token | Keep. (none) |
| LRCLIB word-by-word timing | Not used | No karaoke-style word highlight | Low | Optional later: parse LRCLIB enhanced LRC. (M) |
| NetEase first for Chinese/Japanese/Korean | NetEase is 3rd in priority for all titles; parallel race with 0.6 s grace | CJK songs may get a weaker LRCLIB/PetitLyrics match before NetEase | Spot check: NetEase synced 5/5, LRCLIB 2/5 for CJK-heavy set | **Done 2026-12-27** (fix/car-test-1): NetEase before LRCLIB when the title or artist has CJK/kana/hangul (`has_native`), test in `run_candidate_filter_test.py`. |
| LRCLIB in parallel as fallback when NetEase is slow/down | Already parallel with deadline and grace | None | None | Keep. (none) |
| NetEase through a public relay | Direct `music.163.com` from the NAS | We do not depend on a third-party relay | NetEase may block or rate-limit the NAS IP; no fallback relay | Keep direct. Watch for 403/empty results. (none) |
| Space requests (relay rejects >5 per 10 s) | No outbound spacing; one song can make ~6-10 NetEase calls (search, up to 6 lyric fetches, recovery searches) | Bursts possible with several cars or manual search | NetEase IP block | **Partly done 2026-12-27**: picker and song search keep to 5 NetEase calls per 10 s (shared); automatic lookups not yet. |
| Config switch (`chineseSourcesFirst`, `neteaseApi`) | Order hard-coded; user can pick a source per song | No server-wide switch | Low | Optional env `LYRICS_CJK_ORDER`. Only if needed. (S) |
| QQ Music via own Cloudflare Worker | Not present | No QQ source | See section B | Store only (section B). (M when needed) |
| QQ match: same title, same artist (or album), length ≤3 s | NetEase/KuGou: title + artist, ≤6 s; LRCLIB search: title only | Looser than article; cover/decoy risk (see A.3) | Wrong lyrics or wrong timing | (1) LRCLIB search fallback: also require artist match and duration ≤6 s via `_match_ok`. (2) CJK artist: require whole-name equality, not substring. (3) Consider 3-4 s duration window. (S each, add tests to `services/lyrics/tests/run_candidate_filter_test.py`) |
| Unofficial endpoints may stop; app shows LRCLIB | Same: failures fall through; nothing shown if all fail | None | NetEase, KuGou, PetitLyrics, Musixmatch are all unofficial | Keep. Consider caching on disk so known songs survive outages and restarts. (M) |

Priority: (1) CJK-first order, (2) tighter matching, (3) outbound limiter.
Each is small and local to `services/lyrics/app.py`.

## B. QQ Music backup via Cloudflare Worker (stored for later, NOT enabled)

Use this only if lyric lookups for Chinese songs fail in future.

### B.1 Why a Worker

QQ Music blocks or limits direct server calls and needs specific headers. A
Worker on the owner's free Cloudflare account acts as a small relay. Free plan:
100,000 requests per day, no card needed.

### B.2 Setup steps (owner, about 10 minutes)

1. Create a free account at [dash.cloudflare.com](https://dash.cloudflare.com).
2. Go to **Workers & Pages → Create → Start with Hello World!**
3. Name it, for example `qq-lyrics`. Click **Deploy**.
4. Click **Edit code**. Replace all code with our Worker script (to be written,
   see B.4; suggested path `services/lyrics/relay/qq-lyrics-worker.js`). Click **Deploy**.
5. Copy the Worker address: `https://qq-lyrics.<name>.workers.dev`.
6. Check it in a browser: `<address>/search?q=林俊杰` must show JSON.
7. Put the address in the NAS `.env` as `QQ_LYRICS_RELAY=<address>` and restart
   the container. (In the article this was `lyricsRelay` in
   `public/js/config.js`; our app is server-side, so it is an env variable.)
8. Optional: set a shared secret `QQ_LYRICS_RELAY_KEY` in both the Worker
   (Settings → Variables) and the NAS `.env`.

### B.3 Code change needed in our app (not done)

- `_env("QQ_LYRICS_RELAY")` and `_env("QQ_LYRICS_RELAY_KEY")` near the other
  `_env` settings.
- `fetch_qq(title, artist, duration)`: call `<relay>/search?q=<title artist>`,
  score candidates, gate each with `_match_ok` plus a 3 s duration limit and the
  album rule below, then call `<relay>/lyric?mid=<songmid>`; return the LRC only
  if it has timestamps.
- `search_qq` and `fetch_qq_id` for the manual search page, following the
  NetEase pattern; add `"qq"` to `_valid_source` and `SOURCES`.
- Order when the relay is set and the song is Chinese: QQ before NetEase.
  When `QQ_LYRICS_RELAY` is empty, skip QQ entirely (no behaviour change).
- Timeout 5 s; include QQ in the outbound limiter.
- Tests: add QQ fixtures to `services/lyrics/tests/run_candidate_filter_test.py` (cover,
  same-title decoy, other-language artist matched by album).

Match rule (from the article): same title; same artist, or same album when the
artist is written in another language; length within 3 s.

### B.4 Worker script (described, not built)

The Worker must:

1. Accept only `GET /search?q=` and `GET /lyric?mid=`. Return 404 for anything
   else.
2. Check the shared key header if one is configured; return 401 otherwise.
3. Limit `q` length (e.g. 100 chars) and validate `mid` as a short
   alphanumeric id.
4. For `/search`: call the QQ Music search endpoint with the headers QQ expects
   (Referer `https://y.qq.com/`, a browser User-Agent), and return a trimmed
   JSON list: `songmid`, title, artist names, album name, duration in seconds.
5. For `/lyric`: call the QQ lyric endpoint for that `songmid`, decode the
   Base64 lyric if needed, and return `{ "lrc": "...", "trans": "..." }`.
6. Cache answers at the edge (Cache API) for about 1 day to save quota.
7. Return JSON with `Content-Type: application/json`; no CORS needed, since only
   the NAS calls it.
8. Never log or store the query beyond Cloudflare's default request logs.

### B.5 Limits and risks

- QQ Music endpoints are unofficial. They may change or stop without notice.
  Then QQ returns nothing and the app falls back to NetEase, LRCLIB and the
  others, as today.
- Using them may breach QQ Music / Tencent terms of service. Use for personal,
  low-volume use only. Do not publish the Worker address.
- QQ may block Cloudflare IP ranges or limit by region.
- Free plan: 100,000 requests per day, 10 ms CPU per request. Ample for a few cars.
- Privacy: song title and artist pass through Cloudflare and Tencent. No Tesla
  or user data is sent.
- Cost: none on the free plan. No card is required.

Use this only if lyric lookups for Chinese songs fail in future.
