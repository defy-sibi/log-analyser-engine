#!/usr/bin/env bash
# One-time setup of the Defy log analyzer on a fresh Ubuntu 24.04 server (GCP e2-micro).
# Run as your normal user in the server's browser SSH window:   bash server-setup.sh
#
# It installs Docker from Ubuntu's own packages, adds 2 GB of swap (the e2-micro has 1 GB of RAM),
# logs in to GitHub's container registry with a read-only token you paste (it is not shown or
# logged), and starts:
#   app      the analyzer, release APP_TAG from .env ("stable" = the newest v* tag), one
#            analysis at a time
#   caddy    HTTPS for logs.defytech.org, certificates from Let's Encrypt, renewed automatically
# Cron jobs:
#   hourly   /opt/defy/update.sh: if a newer release exists and no analysis is running, switch to it
#   nightly  database backup at 03:15 UTC to /opt/defy/backups (last 14 kept)
# Roll back or pin a version:  sudo /opt/defy/use-version.sh v0.2.0   (back to automatic: ... stable)
# Safe to run again: it keeps the existing data, settings and secret salt.
set -euo pipefail

DOMAIN="${DOMAIN:-logs.defytech.org}"
IMAGE="${IMAGE:-ghcr.io/defy-sibi/log-analyser-engine}"
DIR=/opt/defy

echo "== 1/6 Swap (2 GB)"
if ! grep -q /swapfile <<<"$(sudo swapon --show)"; then
  sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile >/dev/null && sudo swapon /swapfile
  grep -q '^/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab >/dev/null
fi
echo 'vm.swappiness=10' | sudo tee /etc/sysctl.d/90-defy.conf >/dev/null && sudo sysctl -q --system

echo "== 2/6 Docker (Ubuntu packages)"
sudo apt-get update -qq
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq docker.io docker-compose-v2 >/dev/null
sudo systemctl enable --now docker >/dev/null

echo "== 3/6 Log in to GitHub's container registry"
if ! sudo test -f /root/.docker/config.json || ! sudo grep -q ghcr.io /root/.docker/config.json; then
  read -rp "GitHub username: " GH_USER
  read -rsp "GitHub token (classic, read:packages only; input hidden): " GH_TOKEN; echo
  printf '%s' "$GH_TOKEN" | sudo docker login ghcr.io -u "$GH_USER" --password-stdin >/dev/null
  unset GH_TOKEN
fi
echo "logged in"

echo "== 4/6 Files in $DIR"
sudo mkdir -p "$DIR/data" "$DIR/backups" "$DIR/caddy"
sudo chown -R 10001:10001 "$DIR/data"   # the app runs as uid 10001 inside its container
if ! sudo test -f "$DIR/.env"; then
  SALT=$(openssl rand -hex 24)
  sudo tee "$DIR/.env" >/dev/null <<EOF
# Defy settings. Edit, then: cd $DIR && sudo docker compose up -d
# Release to run: "stable" follows the newest v* tag; a version (v0.2.0) pins it. Use use-version.sh.
APP_TAG=stable
IP_HASH_SALT=$SALT
MAX_RUNNING_JOBS=1
JOB_MEMORY_MB=1200
MAX_UPLOAD_MB=100
RATE_LIMIT_PER_HOUR=10
# Caddy is the only thing that can reach the app, so trust its forwarded client IP.
FORWARDED_ALLOW_IPS=*
# Optional email alerts (see .env.example in the repo):
ALERT_EMAIL_TO=
SMTP_HOST=
SMTP_USER=
SMTP_PASSWORD=
EOF
  sudo chmod 600 "$DIR/.env"
fi
sudo tee "$DIR/compose.yaml" >/dev/null <<EOF
services:
  app:
    image: $IMAGE:\${APP_TAG:-stable}
    restart: unless-stopped
    env_file: .env
    volumes: ["./data:/data"]
    expose: ["8000"]
    logging: {driver: json-file, options: {max-size: "10m", max-file: "3"}}
  caddy:
    image: caddy:2
    restart: unless-stopped
    ports: ["80:80", "443:443", "443:443/udp"]
    volumes:
      - ./caddy/Caddyfile:/etc/caddy/Caddyfile:ro
      - ./caddy/data:/data
      - ./caddy/config:/config
    depends_on: [app]
    logging: {driver: json-file, options: {max-size: "10m", max-file: "3"}}
EOF
sudo tee "$DIR/caddy/Caddyfile" >/dev/null <<EOF
$DOMAIN {
    encode zstd gzip
    request_body {
        max_size 110MB
    }
    @static path /static/*
    header @static Cache-Control "public, max-age=604800"
    reverse_proxy app:8000 {
        transport http {
            read_timeout 120s
        }
    }
}
EOF

echo "== 5/6 Start"
cd "$DIR"
sudo docker compose pull -q
sudo docker compose up -d --remove-orphans

echo "== 6/6 Hourly release check and nightly backup"
sudo tee "$DIR/update.sh" >/dev/null <<'UPDATE'
#!/usr/bin/env bash
# Switch to a newer release of APP_TAG, but only while no analysis is running or waiting.
set -uo pipefail
cd /opt/defy || exit 1
log() { echo "$(date -u +%FT%TZ) $*" >> /opt/defy/update.log; }
docker compose pull -q app || { log "pull failed"; exit 1; }
ref=$(docker compose config --images | grep log-analyser)
running=$(docker inspect -f '{{.Image}}' "$(docker compose ps -q app)" 2>/dev/null || echo none)
latest=$(docker image inspect -f '{{.Id}}' "$ref" 2>/dev/null || echo none)
[ "$running" = "$latest" ] && exit 0
busy=$(docker compose exec -T app python -c "import json,urllib.request as u; h=json.load(u.urlopen('http://127.0.0.1:8000/api/health', timeout=5)); print(h['jobs_running']+h['jobs_waiting'])" 2>/dev/null || echo 0)
if [ "$busy" != "0" ]; then log "new release of $ref waiting: $busy analysis(es) in progress, retry next hour"; exit 0; fi
docker compose up -d app && log "switched to $ref ($latest)"
docker image prune -f >/dev/null 2>&1
UPDATE
sudo tee "$DIR/use-version.sh" >/dev/null <<'USEVERSION'
#!/usr/bin/env bash
# Run a specific release now:  sudo /opt/defy/use-version.sh v0.2.0    Back to automatic:  ... stable
set -euo pipefail
[ $# -eq 1 ] || { echo "usage: $0 <v0.2.0|stable>"; exit 1; }
cd /opt/defy || exit 1
sed -i "s/^APP_TAG=.*/APP_TAG=$1/" .env
docker compose pull -q app && docker compose up -d app
echo "$(date -u +%FT%TZ) manual switch to $1" >> /opt/defy/update.log
sleep 5
docker compose exec -T app python -c "import json,urllib.request as u; print('now running engine', json.load(u.urlopen('http://127.0.0.1:8000/api/health', timeout=10))['engine_version'])" || true
USEVERSION
sudo chmod 755 "$DIR/update.sh" "$DIR/use-version.sh"
sudo tee /etc/cron.d/defy >/dev/null <<'CRON'
SHELL=/bin/bash
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
7 * * * * root /opt/defy/update.sh
15 3 * * * root cd /opt/defy && docker compose exec -T app python -c "import sqlite3; s=sqlite3.connect('/data/defy.db'); d=sqlite3.connect('/data/backup.db'); s.backup(d); d.close()" && mv data/backup.db backups/defy-$(date -u +\%Y\%m\%d).db && ls -1t backups/defy-*.db | tail -n +15 | xargs -r rm -f
CRON
sudo chmod 644 /etc/cron.d/defy

echo
echo "Waiting for the app to report healthy..."
for _ in $(seq 1 60); do
  if sudo docker compose exec -T app python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=3)" >/dev/null 2>&1; then
    echo "App is up. Open https://$DOMAIN (the HTTPS certificate can take a minute on first start)."
    exit 0
  fi
  sleep 2
done
echo "The app did not report healthy. Logs: cd $DIR && sudo docker compose logs --tail 50"
exit 1
