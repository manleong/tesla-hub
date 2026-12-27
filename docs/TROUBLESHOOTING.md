# Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| `https://<host>/lyrics/` gives 404 after a DSM update | DSM rewrote nginx and dropped the rule | Run `deploy/add-lyrics-address.sh` as root |
| `add-lyrics-address.sh`: `LYRICS_HOSTS is not set` | `.env` lacks the host list | Add `LYRICS_HOSTS=<primary> <other>` to `.env`, run again |
| `add-lyrics-address.sh`: `web server rejected the setting` | nginx syntax error (old rule kept) | Read the `emerg` line in `lyrics-check.log`; check host names in `LYRICS_HOSTS` |
| Page says the site is closed (503) | `TOKEN_PAGE_PIN` is empty | Set a PIN in `.env`, rebuild |
| PIN refused, then locked | 5 wrong PINs in 15 minutes from one address | Wait 15 minutes |
| All screens count as one client / locked together | `TRUST_PROXY=0` behind nginx | `TRUST_PROXY=1` (exactly one proxy in front) |
| "No car is allowed" / car not in the list | `config/allowed-cars.txt` unreadable by uid 10001, or VIN missing | Run `deploy/make-tesla-key.sh` (fixes the ACL) or give Everyone read; add the VIN |
| Log: `NO car is allowed` | the allowed-cars file exists but cannot be read | same as above |
| Public key URL 404 | the app cannot read `config/tesla/...pem` (DSM ACL), or no key yet | Run `deploy/make-tesla-key.sh`, then `add-lyrics-address.sh` |
| `register-tesla-domain.sh`: HTTP 421 | wrong Fleet region | `TESLA_FLEET_REGION=eu` or `na`, rebuild, run again |
| `register-tesla-domain.sh`: 412 "must match registered allowed origin" | portal Allowed Origin differs from `TESLA_FLEET_DOMAIN` | Fix the portal (origin without path), or the domain |
| `register-tesla-domain.sh`: `step: token` 400/401 | wrong client id/secret, or grant type lacks machine-to-machine | Copy the secret again; grant type *Authorization Code and Machine-to-Machine* |
| Lyrics are behind the song, or ahead of it | position lag, or the lyric version is timed differently | Behind: tap or hold **+**. Ahead: **minus**. Or pick another version under **Lyric sources** |
| Tesla: `invalid_redirect_url` / "redirect_uri supplied is not registered" | `TESLA_REDIRECT_URI` differs from the portal Allowed Redirect URI | Make them identical, including the final `/` or its absence (recommended `https://<domain>/lyrics`), rebuild |
| After Tesla sign-in: lyrics page instead of the car list, or `login_expired` | nginx `/lyrics` -> `/lyrics/` redirect dropped `?code=&state=` (old rule) | Run `deploy/add-lyrics-address.sh`; it must print `Tesla return /lyrics?code= (<host>): OK` |
| No **Sign in with Tesla** button | `TESLA_CLIENT_ID` still `ownerapi`, or no secret / domain | Set the Fleet lines in `.env`, rebuild |
| Car shows "monthly limit reached" | Fleet spend guard at `TESLA_MAX_CALLS_PER_MONTH` | Waits for the 1st (UTC); raise the cap only within your Tesla billing limit |
| Step 2 screen drops to step 1 after 5 minutes, but you only want song search | no Tesla is connected | Tap the step 2 QR code 5 times quickly: temporary search-only mode |
| Temporary search-only mode ended and step 1 is back | page refreshed or hidden for over 90 s after the first 5 minutes, server rebuilt, or the 2-hour cap | Sign in with the PIN again, then tap the QR 5 times |
| Car falls back to step 1 with a note | token expired and could not be renewed | Sign in again from the phone |
| Lyrics stay on the old song after a skip | **Auto** reads the car only at set points: about 2 s after each new song starts, plus one check at 15% of the song (at least 15 s later) | Wait for the next read: the 15% check of the song that *was* playing if you skipped before it, otherwise that song's expected end. To correct at once, switch to **Manual** and press **Sync** |
| No lyrics for a song | no source has synced lyrics that match | Pick another source in the info panel; see `docs/LYRICS-SOURCES.md` |
| Container Manager: *NanoCPUs can not be set* | a `cpus:` limit in the compose file | Remove it (Synology kernels lack CFS quota) |
| Container restarts; log: permission denied on `/data` | data folder not owned by uid 10001 | `install -d -m 700 -o 10001 -g 10001 <LYRICS_DATA_DIR>` as root |
| New code not live after copying files | the image was not rebuilt | Container Manager > Project > Build (a restart keeps the old image) |
| Car keeps an old page | old tab | Pages are `no-store` and reload on a new build; reload the tab once |

Logs: Container Manager > Container > `tesla-hub-lyrics` > Log, or
`docker logs tesla-hub-lyrics 2>&1 | tail -50` as root. Script results are in the project folder:
`lyrics-check.log`, `make-tesla-key-result.txt`, `register-tesla-domain-result.txt`.
