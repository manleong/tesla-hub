#!/bin/sh
# Puts /lyrics back on car.example.net (primary), car.example.com and car.example.org, plus the Tesla Fleet
# public key path at the domain root of car.example.com (the Fleet domain) and car.example.net. Run as root, only when it stops working or after an update of this script.
# Undo: rm /usr/local/etc/nginx/conf.d/www.tesla-lyrics.conf && nginx -s reload (or copy the .bak back)
C=/usr/local/etc/nginx/conf.d/www.tesla-lyrics.conf
LOG="/volume1/personal/Docker Project/tesla-hub/lyrics-check.log"
say() { echo "$1"; echo "$(date '+%Y-%m-%d %H:%M:%S') $1" >> "$LOG"; }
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
cat > "$WANT" <<'EOF'
location = /lyrics {
    if ($host !~* ^car.example.(net|com|org)$) { return 404; }
    return 301 https://$host/lyrics/;
}
# Tesla Fleet API partner public key: Tesla reads it from the domain root of the app's Allowed Origin
# (car.example.com); kept on car.example.net too.
location = /.well-known/appspecific/com.tesla.3p.public-key.pem {
    if ($host !~* ^car.example.(com|net)$) { return 404; }
    proxy_pass http://127.0.0.1:8475/.well-known/appspecific/com.tesla.3p.public-key.pem;
    proxy_set_header Host $host;
}
location ^~ /lyrics/ {
    if ($host !~* ^car.example.(net|com|org)$) { return 404; }
    if ($scheme != "https") { return 301 https://$host$request_uri; }
    proxy_pass http://127.0.0.1:8475/;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-Proto https;
    proxy_set_header X-Forwarded-For $remote_addr;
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
W=$(curl -sk -o /dev/null -w '%{http_code}' --max-time 8 --resolve car.example.net:443:127.0.0.1 https://car.example.net/lyrics/)
[ "$A" = 200 ] && say "App: OK" || say "App: NOT RUNNING - start tesla-hub in Container Manager"
[ "$W" = 200 ] && say "/lyrics (ddns.net primary): OK" || say "/lyrics (ddns.net): NOT WORKING (code $W)"
W2=$(curl -sk -o /dev/null -w '%{http_code}' --max-time 8 --resolve car.example.com:443:127.0.0.1 https://car.example.com/lyrics/)
[ "$W2" = 200 ] && say "/lyrics (duckdns.org): OK" || say "/lyrics (duckdns.org): NOT WORKING (code $W2)"
for H in car.example.com car.example.net; do
    K=$(curl -sk -o /dev/null -w '%{http_code}' --max-time 8 --resolve $H:443:127.0.0.1 https://$H/.well-known/appspecific/com.tesla.3p.public-key.pem)
    [ "$K" = 200 ] && say "Tesla public key ($H): OK" || say "Tesla public key ($H): NOT SERVED (code $K; 404 = the app cannot read config/tesla/com.tesla.3p.public-key.pem: run deploy/make-tesla-key.sh)"
done
