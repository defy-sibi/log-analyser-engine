#!/usr/bin/env bash
# Set up (first run only) and start the Defy log analyzer at http://127.0.0.1:8000
set -euo pipefail
cd "$(dirname "$0")"

PY=""
for c in python3.13 python3.12 python3; do
  if command -v "$c" >/dev/null && "$c" -c 'import sys; sys.exit(sys.version_info < (3, 12))'; then PY="$c"; break; fi
done
if [ -z "$PY" ]; then
  echo "Needs Python 3.12 or newer. Install it with:  brew install python@3.12   then run this again."; exit 1
fi

if [ ! -d .venv ]; then
  echo "Creating .venv with $($PY --version)..."
  "$PY" -m venv .venv
fi
source .venv/bin/activate
pip install -q -r requirements-dev.txt

# Homebrew's Python can be missing its certificate list, which blocks every https call. Use the Mac's own.
if [ -z "${SSL_CERT_FILE:-}" ] && [ -f /etc/ssl/cert.pem ] &&
   ! python -c 'import os, ssl, sys; p = ssl.get_default_verify_paths(); sys.exit(not (p.cafile or p.capath and os.listdir(p.capath)))'; then
  export SSL_CERT_FILE=/etc/ssl/cert.pem
fi

mkdir -p data
if [ ! -f .env ]; then
  cat > .env <<EOF
DATABASE_URL=sqlite:///$PWD/data/defy.db
UPLOAD_DIR=$PWD/data/uploads
IP_HASH_SALT=$(openssl rand -hex 24)
RATE_LIMIT_PER_HOUR=50
EOF
fi

[ -f demo.bin ] || python -c "from tests.synth import make_flight; make_flight('demo.bin', {'vibration'})"

echo
echo "Open http://127.0.0.1:8000 and drop demo.bin (or any ArduCopter .bin) on the page. Ctrl+C to stop."
exec uvicorn app.main:app --reload --reload-dir app --reload-dir engine
