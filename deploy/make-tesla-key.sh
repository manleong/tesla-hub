#!/bin/sh
# Makes the Tesla Fleet key pair for tesla-hub (FLEET-build.md steps 7-9). Run as root from DSM Task Scheduler:
#   sh "/volume1/<share>/<folder>/tesla-hub/deploy/make-tesla-key.sh"
# Safe to run again: an existing private key is NEVER replaced; the public key is re-made from it.
# Private key: tesla-private/private-key.pem (700/600, root only). Never share it, never put it in config/ or git.
# Public key:  config/tesla/com.tesla.3p.public-key.pem (644), served by the app at /.well-known/appspecific/.
# Result: make-tesla-key-result.txt in the project folder (no private key data in it).
D="${TESLA_HUB_DIR:-$(cd "$(dirname "$0")/.." && pwd)}"   # project folder = parent of deploy/
PRIV="$D/tesla-private/private-key.pem"
PUB="$D/config/tesla/com.tesla.3p.public-key.pem"
R="$D/make-tesla-key-result.txt"
APP_UID=10001   # container user (docker-compose.yml user: "10001:10001")
FAIL=0
umask 077
echo "make-tesla-key $(date '+%Y-%m-%d %H:%M:%S')" > "$R" || { echo "FAILED: cannot write $R"; exit 1; }
say() { echo "$1"; echo "$1" >> "$R"; }
bad() { say "FAILED: $1"; FAIL=1; }
end() {
    if [ "$FAIL" = 0 ]; then say "RESULT: OK"; else say "RESULT: FAILED"; fi
    chmod 644 "$R" 2>/dev/null
    exit "$FAIL"
}

OSSL=$(command -v openssl 2>/dev/null)
[ -z "$OSSL" ] && [ -x /usr/bin/openssl ] && OSSL=/usr/bin/openssl
if [ -z "$OSSL" ]; then bad "openssl is missing on this NAS (not found in PATH or /usr/bin). Nothing was made."; end; fi
say "openssl: $("$OSSL" version 2>&1)"

[ -d "$D" ] || { bad "project folder not found: $D"; end; }
mkdir -p "$D/tesla-private" "$D/config/tesla" || { bad "cannot create folders"; end; }
chmod 700 "$D/tesla-private"
chmod 755 "$D/config/tesla"

if [ -s "$PRIV" ]; then
    say "OK: private key already there, kept as is (not replaced)"
else
    TMP="$D/tesla-private/.new-key.$$"
    if "$OSSL" ecparam -name prime256v1 -genkey -noout -out "$TMP" 2>/dev/null && [ -s "$TMP" ] && [ ! -e "$PRIV" ]; then
        mv "$TMP" "$PRIV" && say "OK: new private key made"
    else
        rm -f "$TMP"; bad "could not make the private key"; end
    fi
fi
chmod 600 "$PRIV"
chown 0:0 "$PRIV" "$D/tesla-private" 2>/dev/null

if ! "$OSSL" ec -in "$PRIV" -noout -text 2>/dev/null | grep -q 'prime256v1'; then
    bad "private key is not a prime256v1 EC key (left untouched; check it by hand)"; end
fi
say "OK: curve prime256v1"

PTMP="$D/config/tesla/.pub.$$"
if "$OSSL" ec -in "$PRIV" -pubout -out "$PTMP" 2>/dev/null && [ -s "$PTMP" ]; then
    if [ -f "$PUB" ] && cmp -s "$PTMP" "$PUB"; then rm -f "$PTMP"; say "OK: public key already matches"
    else mv "$PTMP" "$PUB" && say "OK: public key written"; fi
else
    rm -f "$PTMP"; bad "could not make the public key"; end
fi
chmod 644 "$PUB"
chown "$APP_UID:$APP_UID" "$D/config/tesla" "$PUB" 2>/dev/null \
    && say "OK: config/tesla owned by uid $APP_UID (app can read it)" \
    || say "NOTE: chown to uid $APP_UID failed; file is 644 so the app can still read it"
# config/ is mounted at /config. A DSM share ACL on it (named users only) stops uid 10001 from even
# entering it, so the key and allowed-cars.txt cannot be read (HTTP 404, no car allowed). Drop that ACL.
for P in "$D/config" "$D/config/allowed-cars.txt"; do
    [ -e "$P" ] || continue
    synoacltool -del "$P" >/dev/null 2>&1
    if [ -d "$P" ]; then chmod 755 "$P"; else chmod 644 "$P"; fi
done
say "config: $(ls -ld "$D/config" | cut -c1-11)  allowed-cars.txt: $(ls -l "$D/config/allowed-cars.txt" 2>/dev/null | cut -c1-11)"
DK=docker; [ -x /usr/local/bin/docker ] && DK=/usr/local/bin/docker
if OUT=$($DK exec tesla-hub-lyrics python -c "print(len(open('/config/tesla/com.tesla.3p.public-key.pem').read()))" 2>&1); then
    say "OK: the app (uid $APP_UID) reads the public key ($OUT bytes)"
else
    bad "the app cannot read the public key: $(echo "$OUT" | tail -n 1)"
fi

if [ "$(head -n 1 "$PUB")" = "-----BEGIN PUBLIC KEY-----" ]; then say "OK: public key starts with BEGIN PUBLIC KEY"
else bad "public key file does not start with BEGIN PUBLIC KEY"; fi
if "$OSSL" ec -pubin -in "$PUB" -noout -text 2>/dev/null | grep -q 'prime256v1'; then say "OK: public key curve prime256v1"
else bad "public key curve is not prime256v1"; fi
if grep -q PRIVATE "$PUB"; then bad "public key file contains PRIVATE data"; fi

FP=$("$OSSL" ec -pubin -in "$PUB" -outform DER 2>/dev/null | "$OSSL" dgst -sha256 2>/dev/null | sed 's/^.*= *//')
say "public key sha256 fingerprint: ${FP:-unknown}"
say "public key file: $PUB"
say "private key file: $PRIV (keep a copy somewhere safe; never share it)"
end
