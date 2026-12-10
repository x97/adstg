#!/usr/bin/env bash
# Retry adding the apex domain to the adstg certificate once its A record is
# live. Installed by deploy-server.sh only while the apex is missing.
# Certbot's own timer handles normal renewal.

set -Eeuo pipefail
umask 077

DOMAIN="${DOMAIN:-adstg.org}"
ALT_DOMAIN="${ALT_DOMAIN:-www.$DOMAIN}"
CERT_DIR="/etc/letsencrypt/live/$DOMAIN"
CERT_EMAIL="${CERT_EMAIL:-}"

log() { printf '[adstg-cert] %s\n' "$*"; }
warn() { printf '[adstg-cert] WARNING: %s\n' "$*" >&2; }

[[ "$(id -u)" -eq 0 ]] || { echo "run as root" >&2; exit 1; }
[[ -f "$CERT_DIR/cert.pem" ]] || exit 0

cert_has_domain() {
    openssl x509 -in "$CERT_DIR/cert.pem" -noout -text 2>/dev/null \
        | grep -q "DNS:$1"
}
if cert_has_domain "$DOMAIN"; then
    systemctl disable --now adstg-cert-watch.timer >/dev/null 2>&1 || true
    exit 0
fi

server_ip="$(curl -4 -fsS --max-time 10 https://api.ipify.org 2>/dev/null || hostname -I | awk '{print $1}')"
resolves_here() {
    [[ "$(getent ahostsv4 "$1" | awk 'NR==1{print $1}')" == "$server_ip" ]]
}
if ! resolves_here "$DOMAIN"; then
    log "$DOMAIN does not resolve to $server_ip yet; waiting"
    exit 0
fi

eligible=()
for name in "$DOMAIN" "$ALT_DOMAIN"; do
    resolves_here "$name" && eligible+=("$name")
done
((${#eligible[@]})) || exit 0

log "apex DNS is ready; expanding certificate to: ${eligible[*]}"
certbot_args=(certonly --nginx --cert-name "$DOMAIN" --expand \
    --non-interactive --agree-tos)
for name in "${eligible[@]}"; do
    certbot_args+=(-d "$name")
done
if [[ -n "$CERT_EMAIL" ]]; then
    certbot_args+=(--email "$CERT_EMAIL")
fi
if certbot "${certbot_args[@]}"; then
    nginx -t
    systemctl reload nginx
    systemctl disable --now adstg-cert-watch.timer >/dev/null 2>&1 || true
    log "certificate now covers: ${eligible[*]}"
else
    warn "certificate expansion failed; will retry on the next timer run"
fi
