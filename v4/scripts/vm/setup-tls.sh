#!/usr/bin/env bash
# Add TLS to nginx using Let's Encrypt (certbot).
# Run after DNS has propagated: dig <your host name> should return this host's IP.
# Usage: DOMAIN=<your host name> CERT_EMAIL=<your address> bash scripts/vm/setup-tls.sh
set -euo pipefail

: "${DOMAIN:?Set DOMAIN to your own host name, e.g. DOMAIN=kubeintellect.example.com}"
if [[ ! "$DOMAIN" =~ ^[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?$ ]]; then
    echo "DOMAIN is not a host name: $DOMAIN" >&2
    exit 1
fi
: "${CERT_EMAIL:?Set CERT_EMAIL to your own address for the certificate expiry notices}"

# Install certbot if not present
sudo apt-get install -y certbot python3-certbot-nginx

# Get certificate and auto-configure nginx
sudo certbot --nginx -d "$DOMAIN" --non-interactive --agree-tos -m "$CERT_EMAIL"

# Add HTTPS→HTTP upgrade for SSE in nginx config
sed "s/__DOMAIN__/$DOMAIN/g" << 'EOF' | sudo tee /etc/nginx/sites-available/kubeintellect
server {
    listen 80;
    server_name __DOMAIN__;
    return 301 https://$host$request_uri;
}

server {
    listen 443 ssl;
    server_name __DOMAIN__;

    ssl_certificate     /etc/letsencrypt/live/__DOMAIN__/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/__DOMAIN__/privkey.pem;
    ssl_protocols       TLSv1.2 TLSv1.3;

    # CRITICAL: SSE streaming requires buffering disabled.
    proxy_buffering          off;
    proxy_cache              off;
    proxy_read_timeout       600s;
    keepalive_timeout        620s;

    location / {
        proxy_pass           http://127.0.0.1:18080;
        proxy_set_header     Host api.kubeintellect.local;
        proxy_set_header     X-Real-IP $remote_addr;
        proxy_set_header     X-Forwarded-Proto https;
        proxy_http_version   1.1;
        proxy_set_header     Connection "";
    }
}
EOF

sudo nginx -t && sudo systemctl reload nginx

echo "✅ TLS configured — test with: curl https://$DOMAIN/healthz"
