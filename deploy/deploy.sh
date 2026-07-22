#!/usr/bin/env bash
set -euo pipefail

REPO_URL="https://github.com/mpfaffenberger/puppy-bench.git"
APP_DIR="/opt/puppy-bench"

set -a
# shellcheck disable=SC1091
source /etc/puppy-bench.env
set +a

if [[ ! -d "$APP_DIR/.git" ]]; then
  git clone "$REPO_URL" "$APP_DIR"
fi

git -C "$APP_DIR" fetch --prune origin main
git -C "$APP_DIR" checkout -q main
git -C "$APP_DIR" reset --hard origin/main

python3 -m venv "$APP_DIR/.venv"
"$APP_DIR/.venv/bin/pip" install --upgrade pip
# pip ignores the local uv workspace source and installs code-puppy from PyPI.
"$APP_DIR/.venv/bin/pip" install -e "$APP_DIR"

install -o root -g root -m 0644 \
  "$APP_DIR/deploy/puppy-bench-api.service" /etc/systemd/system/
install -o root -g root -m 0644 \
  "$APP_DIR/deploy/puppy-bench-worker.service" /etc/systemd/system/
install -o root -g root -m 0644 \
  "$APP_DIR/deploy/puppy-bench-sommelier.service" /etc/systemd/system/
install -o root -g root -m 0644 \
  "$APP_DIR/deploy/puppy-bench-cellar.service" /etc/systemd/system/
install -o root -g root -m 0644 \
  "$APP_DIR/deploy/nginx-puppy-bench.conf" /etc/nginx/snippets/puppy-bench.conf

# Insert the include once, immediately before the HTTPS server's static
# location block. Existing site changes are preserved; no repo reset here.
NGINX_SITE=/etc/nginx/sites-available/codepuppy
if ! grep -q 'snippets/puppy-bench.conf' "$NGINX_SITE"; then
  sed -i '/^[[:space:]]*# Main location block/i\    include /etc/nginx/snippets/puppy-bench.conf;\n' "$NGINX_SITE"
fi

mkdir -p "$APP_DIR/.puppy-bench"
chown -R puppybench:puppybench "$APP_DIR/.puppy-bench"

"$APP_DIR/.venv/bin/python" -c 'from puppy_bench.catalog import migrate; migrate()'
systemctl daemon-reload
systemctl enable puppy-bench-api puppy-bench-worker puppy-bench-sommelier puppy-bench-cellar
systemctl restart puppy-bench-api puppy-bench-worker puppy-bench-sommelier puppy-bench-cellar
nginx -t
systemctl reload nginx

for attempt in {1..20}; do
  if curl --fail --silent http://127.0.0.1:8091/health >/dev/null; then
    echo "puppy-bench deployment healthy"
    exit 0
  fi
  sleep 1
done

echo "puppy-bench API failed its readiness check" >&2
systemctl status puppy-bench-api --no-pager >&2 || true
exit 1
