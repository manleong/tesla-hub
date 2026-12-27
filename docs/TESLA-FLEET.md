# Tesla Fleet API ("Sign in with Tesla")

Optional. Without it, each phone signs in by pasting a token (see the README). With it, the phone
shows **Sign in with Tesla** and the server does the OAuth exchange itself. Facts below were read
from [developer.tesla.com](https://developer.tesla.com/docs/fleet-api) on 2026-12-26; check them
again, Tesla changes the portal.

Placeholders: `car.example.com` = your Fleet domain (`TESLA_FLEET_DOMAIN`),
`car.example.net` = another host name the car may use. Use your own names.

## 1. Developer app (developer.tesla.com)

1. Create an application. Request Fleet API access and accept the Fleet API Agreement.
2. **OAuth Grant Type**: *Authorization Code and Machine-to-Machine*. (Client credentials alone
   cannot sign users in; the machine-to-machine part gives the partner token used in step 5.)
3. **Allowed Origin(s)**: `https://car.example.com` (no path).
4. **Allowed Redirect URI(s)**: `https://car.example.com/lyrics` (no final `/`, like Tesla's own
   sample). It must equal `TESLA_REDIRECT_URI` exactly, or Tesla answers `invalid_redirect_url` /
   "redirect_uri supplied is not registered". The trailing-slash form `https://car.example.com/lyrics/`
   also works if it is written the same way in both places. The no-slash form needs the nginx rule from
   `deploy/add-lyrics-address.sh` (it keeps `?code=&state=` on the `/lyrics` -> `/lyrics/` redirect).
   Known limit: with the no-slash form, a phone that starts on **another** host (e.g. `car.example.net`)
   is sent back to `/lyricsphone` after Tesla's sign-in (app bug, fix pending). Until it is fixed, start
   the phone on the Fleet domain, or use the trailing-slash form.
5. **Scopes**: `openid`, `offline_access`, `vehicle_device_data`. A virtual key is not needed for
   reading what is playing.
6. **Billing**: add a payment method (apps without one are disabled; the default billing limit is
   0) and set the billing limit as low as allowed. Tesla grants a US$10 monthly credit, and a
   data request costs US$0.002 (5,000 requests). Every answer below HTTP 500 is billed,
   including 408 "asleep".

Free dynamic DNS domains may be refused by the portal or by registration; then use a domain you
own. One domain is enough: the car can still use any other host name day to day.

## 2. `.env`

```dotenv
TESLA_CLIENT_ID=<client id from the portal>       # replaces ownerapi
TESLA_CLIENT_SECRET=<client secret>               # only here, never in git
TESLA_FLEET_DOMAIN=car.example.com
TESLA_REDIRECT_URI=https://car.example.com/lyrics   # exactly the portal's Allowed Redirect URI
TESLA_FLEET_REGION=na                              # na = North America and Asia-Pacific; eu; cn
TESLA_MAX_CALLS_PER_MONTH=4000                     # spend guard, see below
LYRICS_HOSTS=car.example.net car.example.com       # for deploy/add-lyrics-address.sh
```

## 3. Key pair (NAS, as root)

Run `deploy/make-tesla-key.sh`. It creates `tesla-private/private-key.pem` (prime256v1, mode 600,
never replaced on a rerun) and `config/tesla/com.tesla.3p.public-key.pem` (readable by the
container), and removes DSM's ACL from `config/` so uid 10001 can read it. Result:
`make-tesla-key-result.txt`, ending in `RESULT: OK`. Keep an offline copy of the private key.

## 4. Serve the public key

Rebuild the project, then run `deploy/add-lyrics-address.sh` as root. It must print
`Tesla public key (car.example.com): OK` and `Tesla return /lyrics?code= (car.example.com): OK`
(the query string survives the `/lyrics` -> `/lyrics/` redirect). From outside your network,
`https://car.example.com/.well-known/appspecific/com.tesla.3p.public-key.pem` must show
`-----BEGIN PUBLIC KEY-----`. Tesla requires the key to **stay** hosted.

## 5. Register the domain (once per region)

Run `deploy/register-tesla-domain.sh` as root. It checks that the served key equals the local
one, gets a partner token inside the container, and calls `POST /api/1/partner_accounts` with
`TESLA_FLEET_DOMAIN`. Result: `register-tesla-domain-result.txt`; `HTTP status: 200` and
`RESULT: OK` mean done.

| Result | Meaning |
|---|---|
| `421` | wrong region: set `TESLA_FLEET_REGION=eu` (or `na`), rebuild, run again |
| `step: token` with 400/401 | wrong client id or secret, or the grant type lacks machine-to-machine |
| `412 Root domain … must match registered allowed origin` | Allowed Origin differs from `TESLA_FLEET_DOMAIN` |
| key differs / 404 | run step 3 and 4 again |
| Sign-in: Tesla shows "The 'redirect_uri' supplied is not registered for this 'client_id'." / `invalid_redirect_url` | portal Allowed Redirect URI and `TESLA_REDIRECT_URI` differ (slash, host, `https`) | Make them identical, rebuild. This server sends the `TESLA_REDIRECT_URI` value from `.env` (copy it into the portal). Tesla usually shows this error on its own page; if it does return an `error=` to the app, the app's answer names the exact value. |
| After Tesla sign-in: "Tesla returned an error ... must hold exactly: https://..." | Tesla came back with an `error=` other than `access_denied` | Same check: the address in the message is the one the portal must hold |

## 6. Use

Car: step 1 (PIN) → step 2 QR → phone scans → confirms the code → **Sign in with Tesla** → Tesla
login → back on the phone → pick the car. A phone that started on `car.example.net` returns from
Tesla through `car.example.com` and is sent back with a one-time ticket.

## Spend guard

`TESLA_MAX_CALLS_PER_MONTH` (default 4000 = 80 % of the US$10 credit) is also a server-wide cap on
all Fleet calls per UTC month (vehicle data, car list, token exchange and refresh, failed calls
too). At 80 % the car shows an amber banner; at the cap Tesla calls stop until the 1st (UTC). The
counter is stored in `hub.json` and survives restarts. **Live** is not offered with Fleet sign-in.
`GET /lyrics/api/usage` returns `used`, `cap`, `left` and an estimated cost. Tesla's portal shows
real usage under *Application Usage* and e-mails at 80 % and 100 % of your billing limit.

## Is the domain needed every day?

| What | Needs the Fleet domain |
|---|---|
| Public key hosting | yes, always |
| Sign in with Tesla | only during the sign-in hop |
| Partner registration | once |
| Daily car use, token refresh | no |
