#!/bin/sh
# Registers the Fleet domain (TESLA_FLEET_DOMAIN in the container) with Tesla. Run ONCE, as root, AFTER the lyrics container was
# rebuilt with the Fleet build and make-tesla-key.sh + deploy/add-lyrics-address.sh both said OK:
#   sh "/volume1/<share>/<folder>/tesla-hub/deploy/register-tesla-domain.sh"
# The client secret is read inside the container and never printed. No token is written anywhere.
# Result: register-tesla-domain-result.txt in the project folder.
D="${TESLA_HUB_DIR:-$(cd "$(dirname "$0")/.." && pwd)}"   # project folder = parent of deploy/
CT=tesla-hub-lyrics
PUB="$D/config/tesla/com.tesla.3p.public-key.pem"
R="$D/register-tesla-domain-result.txt"
DK=docker; [ -x /usr/local/bin/docker ] && DK=/usr/local/bin/docker
echo "register-tesla-domain $(date '+%Y-%m-%d %H:%M:%S')" > "$R" || { echo "FAILED: cannot write $R"; exit 1; }
say() { echo "$1"; echo "$1" >> "$R"; }
stop() { say "FAILED: $1"; [ -n "$2" ] && say "HINT: $2"; say "RESULT: FAILED"; exit 1; }

# 1. Container running
[ "$($DK inspect -f '{{.State.Running}}' "$CT" 2>/dev/null)" = true ] \
    || stop "container $CT is not running" "Rebuild + start it in Container Manager (docker compose up -d --build lyrics)."
say "OK: container $CT running"
# The domain and redirect URI the app runs with (no secret is read here)
DOMAIN=$($DK exec "$CT" printenv TESLA_FLEET_DOMAIN 2>/dev/null | tr -d '\r' | tr 'A-Z' 'a-z')
[ -n "$DOMAIN" ] || stop "TESLA_FLEET_DOMAIN is not set in the container" "Set TESLA_FLEET_DOMAIN=<your Fleet domain> in .env, rebuild."
case "$DOMAIN" in *[!a-z0-9.-]*) stop "TESLA_FLEET_DOMAIN looks wrong: $DOMAIN" "Set TESLA_FLEET_DOMAIN=<host name only, e.g. car.example.com> in .env, rebuild." ;; esac
RU=$($DK exec "$CT" printenv TESLA_REDIRECT_URI 2>/dev/null | tr -d '\r')
RU=${RU:-https://$DOMAIN/lyrics/}
say "domain: $DOMAIN"
say "redirect URI: $RU"
case "$RU" in "https://$DOMAIN/"*) ;; *) stop "TESLA_REDIRECT_URI ($RU) is not on $DOMAIN" "Set TESLA_REDIRECT_URI=https://$DOMAIN/lyrics/ in .env (same as the portal), rebuild." ;; esac
URL="https://$DOMAIN/.well-known/appspecific/com.tesla.3p.public-key.pem"

# 2. Public key reachable and equal to the local one
[ -s "$PUB" ] || stop "no local public key at $PUB" "Run make-tesla-key.sh first."
TMP=$(mktemp) || stop "mktemp failed"
trap 'rm -f "$TMP"' EXIT
CODE=$(curl -sk -o "$TMP" -w '%{http_code}' --max-time 10 --resolve "$DOMAIN:443:127.0.0.1" "$URL")
WHERE="NAS web server"
if [ "$CODE" != 200 ]; then
    CODE=$(curl -s -o "$TMP" -w '%{http_code}' --max-time 15 "$URL"); WHERE="public internet"
fi
[ "$CODE" = 200 ] || stop "public key URL answered HTTP $CODE ($URL)" \
    "Run deploy/add-lyrics-address.sh as root (must print 'Tesla public key: OK'); run deploy/make-tesla-key.sh again (it must print 'the app (uid 10001) reads the public key')."
if [ "$(tr -d '\r' < "$TMP")" != "$(tr -d '\r' < "$PUB")" ]; then
    stop "key served at $URL differs from $PUB" "Restart the lyrics container so it reads the new key, then run again."
fi
say "OK: public key served at $URL equals the local file (checked via $WHERE)"

# 3. Partner registration inside the container (python reads env there; prints status + short error only)
OUT=$($DK exec -i "$CT" python - "$DOMAIN" 2>&1 <<'EOF'
import os, sys, json, urllib.request as r, urllib.parse as p, urllib.error as ue
dom = sys.argv[1]
reg = (os.environ.get("TESLA_FLEET_REGION") or "na").strip().lower()
A = {"na": "https://fleet-api.prd.na.vn.cloud.tesla.com", "eu": "https://fleet-api.prd.eu.vn.cloud.tesla.com",
     "cn": "https://fleet-api.prd.cn.vn.cloud.tesla.cn"}.get(reg)
print("REGION", reg)
if not A: print("STEP config"); print("STATUS 0"); print("ERROR unknown TESLA_FLEET_REGION"); sys.exit(0)
cid, sec = os.environ.get("TESLA_CLIENT_ID", ""), os.environ.get("TESLA_CLIENT_SECRET", "")
if not sec or cid in ("", "ownerapi"):
    print("STEP config"); print("STATUS 0"); print("ERROR TESLA_CLIENT_ID or TESLA_CLIENT_SECRET not set in .env"); sys.exit(0)
def short(e):
    try: b = e.read()[:400].decode("utf-8", "replace")
    except Exception: b = ""
    try:
        j = json.loads(b); b = " ".join(str(j.get(k, "")) for k in ("error", "error_description", "message") if j.get(k))
    except Exception: pass
    return " ".join(b.split())[:200] or str(getattr(e, "reason", e))[:200]
step = "token"
try:
    f = p.urlencode({"grant_type": "client_credentials", "client_id": cid, "client_secret": sec,
                     "scope": "openid vehicle_device_data", "audience": A}).encode()
    t = json.load(r.urlopen("https://fleet-auth.prd.vn.cloud.tesla.com/oauth2/v3/token", f, timeout=30))["access_token"]
    step = "register"
    q = r.Request(A + "/api/1/partner_accounts", json.dumps({"domain": dom}).encode(),
                  {"Authorization": "Bearer " + t, "Content-Type": "application/json"})
    s = r.urlopen(q, timeout=30).status
    print("STEP", step); print("STATUS", s)
except ue.HTTPError as e:
    print("STEP", step); print("STATUS", e.code); print("ERROR", short(e))
except Exception as e:
    print("STEP", step); print("STATUS 0"); print("ERROR", type(e).__name__, str(e)[:200])
EOF
)
REGION=$(echo "$OUT" | sed -n 's/^REGION //p')
STEP=$(echo "$OUT" | sed -n 's/^STEP //p')
ST=$(echo "$OUT" | sed -n 's/^STATUS //p')
ER=$(echo "$OUT" | sed -n 's/^ERROR //p')
[ -z "$ST" ] && { ST=0; ER=$(echo "$OUT" | tail -n 3 | cut -c1-200); STEP=exec; }
say "region: ${REGION:-?}"
say "step: $STEP"
say "HTTP status: $ST"
[ -n "$ER" ] && say "Tesla said: $ER"

case "$ST" in
    200|201) say "OK: $DOMAIN registered with Tesla"; say "RESULT: OK"; exit 0 ;;
esac
LC=$(echo "$ER" | tr 'A-Z' 'a-z')
if [ "$ST" = 421 ]; then
    say "HINT: wrong region. Set TESLA_FLEET_REGION=eu in .env, rebuild/restart lyrics, run this again."
elif [ "$STEP" = token ] && { [ "$ST" = 401 ] || [ "$ST" = 400 ] || [ "$ST" = 403 ]; }; then
    say "HINT: Tesla refused the app login (bad client id/secret or grant type). Check TESLA_CLIENT_ID and TESLA_CLIENT_SECRET in .env, and the portal grant type 'Authorization Code and Machine-to-Machine'."
elif [ "$ST" = 401 ]; then
    say "HINT: 401 = bad secret or token. Check TESLA_CLIENT_SECRET in .env (copy it again from the portal)."
elif echo "$LC" | grep -q 'public key\|public_key\|pem\|well-known'; then
    say "HINT: Tesla could not find or read the key. Open $URL from a phone on mobile data: it must show BEGIN PUBLIC KEY. Then run again."
elif echo "$LC" | grep -q 'domain\|origin'; then
    say "HINT: domain rejected. The portal Allowed Origin must be exactly https://$DOMAIN (no path, no last /). If it is, Tesla may refuse this free domain: a domain you own is needed for Fleet. Token paste keeps working."
elif [ "$STEP" = config ]; then
    say "HINT: fill the .env lines from FLEET-build.md, rebuild/restart lyrics, run again."
else
    say "HINT: not a known error. Read 'Tesla said' above; run again later if it was a network error."
fi
say "RESULT: FAILED"
exit 1
