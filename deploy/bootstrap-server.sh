#!/usr/bin/env bash
set -euo pipefail

apt-get update
DEBIAN_FRONTEND=noninteractive apt-get install -y \
  docker.io postgresql postgresql-contrib python3-venv git curl ca-certificates
systemctl enable --now docker postgresql

id puppybench >/dev/null 2>&1 || useradd --system --home /opt/puppy-bench --shell /usr/sbin/nologin puppybench

if [[ ! -f /etc/puppy-bench.env ]]; then
  : "${PUPPY_BENCH_GITHUB_TOKEN:?set PUPPY_BENCH_GITHUB_TOKEN for initial bootstrap}"
  DB_PASSWORD="$(openssl rand -hex 24)"
  sudo -u postgres psql -v ON_ERROR_STOP=1 <<SQL
CREATE USER puppybench WITH PASSWORD '$DB_PASSWORD';
CREATE DATABASE puppybench OWNER puppybench;
SQL
  install -o root -g puppybench -m 0640 /dev/null /etc/puppy-bench.env
  cat > /etc/puppy-bench.env <<EOF
PUPPY_BENCH_DATABASE_URL=postgresql://puppybench:$DB_PASSWORD@127.0.0.1:5432/puppybench
PUPPY_BENCH_GITHUB_TOKEN=$PUPPY_BENCH_GITHUB_TOKEN
PUPPY_BENCH_DATA_DIR=/opt/puppy-bench/.puppy-bench
PUPPY_BENCH_MIN_STARS=100
PUPPY_BENCH_CLASSIFIER_URL=https://inference.chaos-emerald.com/v1
PUPPY_BENCH_CLASSIFIER_MODEL=Qwen/Qwen3.6-27B-FP8
PUPPY_BENCH_WINDOW_MIN_DAYS=0
PUPPY_BENCH_WINDOW_MAX_DAYS=60
EOF
fi

bash /tmp/deploy-puppy-bench.sh
