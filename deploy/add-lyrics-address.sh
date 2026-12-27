#!/bin/sh
# Synology DSM: puts /lyrics/ on your host names in DSM's own nginx, plus the Tesla Fleet public key path at the
# domain root of the Fleet domain and the primary host. Run as root (DSM Task Scheduler, user-defined script):
#   sh "/volume1/<share>/<folder>/tesla-hub/deploy/add-lyrics-address.sh"
# Run it after each DSM update (DSM rewrites nginx and drops this rule) and after an update of this script.
# Host names come from the project .env (never from this file):
#   LYRICS_HOSTS=car.example.net car.example.com     space separated; the first one is the primary
#   TESLA_FLEET_DOMAIN=car.example.com                optional; gets the public key path too
# Result: lyrics-check.log in the project folder (appended).
# Undo: rm /usr/local/etc/nginx/conf.d/www.tesla-lyrics.conf && nginx -s reload (or copy the .bak back)
P="${TESLA_HUB_DIR:-$(cd "$(dirname "$0")/.." && pwd)}"   # project folder = parent of deploy/
C=/usr/local/etc/nginx/conf.d/www.tesla-lyrics.conf
LOG="$P/lyrics-check.log"
say() { echo "$1"; echo "$(date '+%Y-%m-%d %H:%M:%S') $1" >> "$LOG"; }
# Value of KEY from .env (last line wins; quotes and CR removed). Only host names are read.
envval() { [ -r "$P/.env" ] && sed -n "s/^$1=//p" "$P/.env" | tail -n 1 | tr -d "\r\"'"; }

HOSTS=$(envval LYRICS_HOSTS | tr 'A-Z' 'a-z')
FLEET=$(envval TESLA_FLEET_DOMAIN | tr 'A-Z' 'a-z')
if [ -z "$HOSTS" ]; then
    say "FAILED: LYRICS_HOSTS is not set in $P/.env"
    say "HINT: add a line like  LYRICS_HOSTS=car.example.net car.example.com  (your host names, primary first)"
    exit 1
fi
for H in $HOSTS $FLEET; do
    case "$H" in *[!a-z0-9.-]*|.*|*..*) say "FAILED: host name looks wrong: $H"; exit 1 ;; esac
done
PRIMARY=${HOSTS%% *}
# nginx regex of a host list: dots escaped, joined with |
rx() { printf '%s\n' "$@" | awk 'NF && !s[$0]++' | sed 's/\./\\./g' | awk '{ o = o (NR > 1 ? "|" : "") $0 } END { print o }'; }
ALL_RX=$(rx $HOSTS)
KEY_HOSTS="$PRIMARY"; [ -n "$FLEET" ] && KEY_HOSTS="$FLEET $PRIMARY"
KEY_RX=$(rx $KEY_HOSTS)

# Start the app if it is not answering
DK=docker; [ -x /usr/local/bin/docker ] && DK=/usr/local/bin/docker
health() { curl -s -o /dev/null -w '%{http_code}' --max-time 8 http://127.0.0.1:8475/healthz; }
if [ "$(health)" != 200 ]; then
    if OUT=$($DK restart tesla-hub-lyrics 2>&1); then
        say "App was down: restarted"
        for i in 1 2 3 4 5 6 7 8 9 10 11 12; do sleep 5; [ "$(health)" = 200 ] && break; done
    else
        say "Could not start app: $OUT"
    fi
    if [ "$(health)" != 200 ]; then
        say "Last app log lines:"
        $DK logs --tail 15 tesla-hub-lyrics 2>&1 | tee -a "$LOG"
    fi
fi
# Wanted rule. An older rule file (other host list) is replaced; the old one is kept as .bak
# and put back if nginx -t rejects the new one.
WANT=$(mktemp)
cat > "$WANT" <<EOF
# /lyrics (no slash) -> /lyrics/ with the query kept: Tesla's sign-in returns to the redirect URI
# https://<host>/lyrics?code=...&state=... when it is registered without the trailing slash.
location = /lyrics {
    if (\$host !~* ^($ALL_RX)\$) { return 404; }
    return 301 https://\$host/lyrics/\$is_args\$args;
}
# Tesla Fleet API partner public key: Tesla reads it from the domain root of the app's Allowed Origin.
location = /.well-known/appspecific/com.tesla.3p.public-key.pem {
    if (\$host !~* ^($KEY_RX)\$) { return 404; }
    proxy_pass http://127.0.0.1:8475/.well-known/appspecific/com.tesla.3p.public-key.pem;
    proxy_set_header Host \$host;
}
location ^~ /lyrics/ {
    if (\$host !~* ^($ALL_RX)\$) { return 404; }
    if (\$scheme != "https") { return 301 https://\$host\$request_uri; }
    proxy_pass http://127.0.0.1:8475/;
    proxy_http_version 1.1;
    proxy_set_header Host \$host;
    proxy_set_header X-Forwarded-Proto https;
    proxy_set_header X-Forwarded-For \$remote_addr;
    proxy_read_timeout 60s;
}
EOF
CHANGED=no
if [ ! -e "$C" ]; then
    cp "$WANT" "$C"; chmod 644 "$C"; CHANGED=new; say "Rule created"
elif ! cmp -s "$WANT" "$C"; then
    cp "$C" "$C.bak" && cp "$WANT" "$C"; chmod 644 "$C"; CHANGED=updated; say "Old rule replaced (copy: $C.bak)"
fi
rm -f "$WANT"
if ! ERR=$(nginx -t 2>&1); then
    if [ "$CHANGED" = new ]; then rm -f "$C"
    elif [ "$CHANGED" = updated ]; then cp "$C.bak" "$C"; say "Old rule put back"; fi
    say "FAILED: web server rejected the setting"
    echo "$ERR" | grep -E "emerg|failed" | tee -a "$LOG"
    exit 1
fi
nginx -s reload >/dev/null 2>&1 || synosystemctl reload nginx >/dev/null 2>&1
sleep 3
A=$(curl -s -o /dev/null -w '%{http_code}' --max-time 8 http://127.0.0.1:8475/healthz)
[ "$A" = 200 ] && say "App: OK" || say "App: NOT RUNNING - start tesla-hub in Container Manager"
for H in $HOSTS; do
    W=$(curl -sk -o /dev/null -w '%{http_code}' --max-time 8 --resolve "$H:443:127.0.0.1" "https://$H/lyrics/")
    [ "$W" = 200 ] && say "/lyrics ($H): OK" || say "/lyrics ($H): NOT WORKING (code $W)"
    # Tesla sign-in return on a redirect URI without the slash: the 301 must keep ?code=&state=
    L=$(curl -skI --max-time 8 --resolve "$H:443:127.0.0.1" "https://$H/lyrics?code=zz&state=zz" | tr -d '\r' | sed -n 's/^[Ll]ocation:[ ]*//p' | tail -n 1)
    case "$L" in
        *'/lyrics/?code=zz&state=zz') say "Tesla return /lyrics?code= ($H): OK" ;;
        *) say "Tesla return /lyrics?code= ($H): FAILED (Location: ${L:-none})" ;;
    esac
done
for H in $KEY_HOSTS; do
    K=$(curl -sk -o /dev/null -w '%{http_code}' --max-time 8 --resolve "$H:443:127.0.0.1" "https://$H/.well-known/appspecific/com.tesla.3p.public-key.pem")
    [ "$K" = 200 ] && say "Tesla public key ($H): OK" || say "Tesla public key ($H): NOT SERVED (code $K; 404 = the app cannot read config/tesla/com.tesla.3p.public-key.pem: run deploy/make-tesla-key.sh)"
done
