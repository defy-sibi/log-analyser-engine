#!/usr/bin/env bash
# One-time setup of the Defy log analyzer on a fresh Ubuntu 24.04 server (GCP e2-micro).
# Run as your normal user in the server's browser SSH window:
#
#   bash server-setup.sh --build   build each release on the server from the public GitHub repo's
#                                  v* tags (no registry, no token; needs the repo to be public)
#   bash server-setup.sh           use the images CI publishes to ghcr.io (needs GitHub Actions and a
#                                  read-only token with read:packages; works with a private repo)
#
# Running it again in the other mode switches modes and keeps data, settings and the secret salt.
#
# It adds 2 GB of swap (the e2-micro has 1 GB of RAM), installs Docker from Ubuntu's own packages,
# and starts:
#   app      the analyzer, release APP_TAG from .env ("stable" = the newest v* tag), one analysis
#            at a time
#   caddy    HTTPS for logs.defytech.org, certificates from Let's Encrypt, renewed automatically
# Cron jobs:
#   hourly   /opt/defy/update.sh: if a newer release exists and no analysis is running, switch to it
#   nightly  database backup at 03:15 UTC to /opt/defy/backups (last 14 kept)
# Roll back or pin a version:  sudo /opt/defy/use-version.sh v0.2.0   (back to automatic: ... stable)
set -euo pipefail

MODE=registry
[ "${1:-}" = "--build" ] && MODE=build
DOMAIN="${DOMAIN:-logs.defytech.org}"
REPO="${REPO:-defy-sibi/log-analyser-engine}"
DIR=/opt/defy

echo "== 1/6 Swap (2 GB)"
if ! grep -q /swapfile <<<"$(sudo swapon --show)"; then
  sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile >/dev/null && sudo swapon /swapfile
  grep -q '^/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab >/dev/null
fi
echo 'vm.swappiness=10' | sudo tee /etc/sysctl.d/90-defy.conf >/dev/null && sudo sysctl -q --system

echo "== 2/6 Docker and git (Ubuntu packages)"
sudo apt-get update -qq
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq docker.io docker-compose-v2 git >/dev/null
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq docker-buildx >/dev/null 2>&1 || true  # faster builds if available
sudo systemctl enable --now docker >/dev/null

echo "== 3/6 Release source: $MODE"
if [ "$MODE" = registry ]; then
  if ! sudo test -f /root/.docker/config.json || ! sudo grep -q ghcr.io /root/.docker/config.json; then
    read -rp "GitHub username: " GH_USER
    read -rsp "GitHub token (classic, read:packages only; input hidden): " GH_TOKEN; echo
    printf '%s' "$GH_TOKEN" | sudo docker login ghcr.io -u "$GH_USER" --password-stdin >/dev/null
    unset GH_TOKEN
  fi
  echo "logged in to ghcr.io"
else
  tags=$(git ls-remote --tags --refs "https://github.com/$REPO.git" 'v*' || true)
  [ -n "$tags" ] || { echo "No v* tags readable at github.com/$REPO (is the repo public and tagged?)"; exit 1; }
  echo "github.com/$REPO is readable"
fi

echo "== 4/6 Files in $DIR"
sudo mkdir -p "$DIR/data" "$DIR/backups" "$DIR/caddy"
sudo chown -R 10001:10001 "$DIR/data"   # the app runs as uid 10001 inside its container
if ! sudo test -f "$DIR/.env"; then
  SALT=$(openssl rand -hex 24)
  sudo tee "$DIR/.env" >/dev/null <<EOF
# Defy settings. Edit, then: cd $DIR && sudo docker compose up -d
# Release to run: "stable" follows the newest v* tag; a version (v0.2.0) pins it. Use use-version.sh.
APP_TAG=stable
# Managed by update.sh and server-setup.sh:
DEPLOY_MODE=$MODE
REPO=$REPO
REGISTRY_IMAGE=ghcr.io/$REPO
APP_IMAGE=none
IP_HASH_SALT=$SALT
MAX_RUNNING_JOBS=1
JOB_MEMORY_MB=1200
MAX_UPLOAD_MB=100
RATE_LIMIT_PER_HOUR=10
# Caddy is the only thing that can reach the app, so trust its forwarded client IP.
FORWARDED_ALLOW_IPS=*
# DJI .txt logs, off until this is set (see .env.example in the repo):
DJI_API_KEY=

# Paywall, off until both Razorpay values are set; it then needs the SELLER_ values too, phone optional (see .env.example in the repo):
RAZORPAY_KEY_ID=
RAZORPAY_KEY_SECRET=
REPORT_PRICE=99
REPORT_CURRENCY=INR
SELLER_NAME=
SELLER_GSTIN=
SELLER_ADDRESS=
SELLER_EMAIL=
SELLER_PHONE=
PUBLIC_BASE_URL=https://$DOMAIN
# Optional email alerts (see .env.example in the repo):
ALERT_EMAIL_TO=
SMTP_HOST=
SMTP_USER=
SMTP_PASSWORD=
EOF
  sudo chmod 600 "$DIR/.env"
fi
sudo sed -i "s|^DEPLOY_MODE=.*|DEPLOY_MODE=$MODE|" "$DIR/.env"

sudo tee "$DIR/compose.yaml" >/dev/null <<'EOF'
services:
  app:
    image: ${APP_IMAGE}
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

sudo tee "$DIR/update.sh" >/dev/null <<'UPDATE'
#!/usr/bin/env bash
# Bring the app to the release APP_TAG names ("stable" = newest v* tag), from GitHub (build mode)
# or ghcr.io (registry mode). Switches only while no analysis is running, unless given --now.
set -uo pipefail
cd /opt/defy || exit 1
cfg() { grep -E "^$1=" .env | tail -1 | cut -d= -f2-; }
log() { echo "$(date -u +%FT%TZ) $*" | tee -a /opt/defy/update.log; }
MODE=$(cfg DEPLOY_MODE); TAG=$(cfg APP_TAG); REPO=$(cfg REPO); REG=$(cfg REGISTRY_IMAGE)

if [ "$MODE" = build ]; then
  target=$TAG
  if [ "$TAG" = stable ]; then
    target=$(git ls-remote --tags --refs "https://github.com/$REPO.git" 'v*' | awk -F/ '{print $3}' | sort -V | tail -1)
    [ -n "$target" ] || { log "no v* tags found at github.com/$REPO"; exit 1; }
  fi
  want="defy-logs:$target"
  if ! docker image inspect "$want" >/dev/null 2>&1; then
    log "building $target from github.com/$REPO (a few minutes on this server)"
    src=$(mktemp -d)
    if ! git -c advice.detachedHead=false clone -q --depth 1 --branch "$target" "https://github.com/$REPO.git" "$src/repo"; then
      log "clone of $target failed"; rm -rf "$src"; exit 1
    fi
    if ! docker build -q -t "$want" "$src/repo" >/dev/null; then
      log "build of $target failed"; rm -rf "$src"; exit 1
    fi
    rm -rf "$src"
  fi
else
  want="$REG:$TAG"
  docker pull -q "$want" >/dev/null || { log "pull of $want failed"; exit 1; }
fi

running=$(docker inspect -f '{{.Image}}' "$(docker compose ps -q app 2>/dev/null)" 2>/dev/null || echo none)
wanted=$(docker image inspect -f '{{.Id}}' "$want")
[ "$running" = "$wanted" ] && exit 0
if [ "${1:-}" != "--now" ] && [ "$running" != none ]; then
  busy=$(docker compose exec -T app python -c "import json,urllib.request as u; h=json.load(u.urlopen('http://127.0.0.1:8000/api/health', timeout=5)); print(h['jobs_running']+h['jobs_waiting'])" 2>/dev/null || echo 0)
  if [ "$busy" != "0" ]; then log "$want ready, waiting: $busy analysis(es) in progress, retry next hour"; exit 0; fi
fi
sed -i "s|^APP_IMAGE=.*|APP_IMAGE=$want|" .env
docker compose up -d app && log "switched to $want"
docker image prune -f >/dev/null 2>&1
exit 0
UPDATE

sudo tee "$DIR/use-version.sh" >/dev/null <<'USEVERSION'
#!/usr/bin/env bash
# Run a specific release now:  sudo /opt/defy/use-version.sh v0.2.0    Back to automatic:  ... stable
set -euo pipefail
[ $# -eq 1 ] || { echo "usage: $0 <v0.2.0|stable>"; exit 1; }
cd /opt/defy || exit 1
sed -i "s/^APP_TAG=.*/APP_TAG=$1/" .env
/opt/defy/update.sh --now
sleep 5
docker compose exec -T app python -c "import json,urllib.request as u; print('now running engine', json.load(u.urlopen('http://127.0.0.1:8000/api/health', timeout=10))['engine_version'])" || true
USEVERSION
sudo chmod 755 "$DIR/update.sh" "$DIR/use-version.sh"

echo "== 5/6 Start (build mode compiles the release here: allow 3-6 minutes)"
sudo "$DIR/update.sh" --now
cd "$DIR"
sudo docker compose up -d --remove-orphans

echo "== 6/6 Hourly release check and nightly backup"
sudo tee /etc/cron.d/defy >/dev/null <<'CRON'
SHELL=/bin/bash
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
7 * * * * root /opt/defy/update.sh >/dev/null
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
