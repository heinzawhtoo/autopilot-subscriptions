#!/usr/bin/env bash
set -euo pipefail

SERVER="${1:-deploy@203.0.113.10}"
REMOTE_DIR="/opt/subscription-engine"
LOCAL_DIR="$(cd "$(dirname "$0")" && pwd)"

echo "Syncing docker-compose.yml and litestream.yml to ${SERVER}:${REMOTE_DIR}..."
rsync -rlvz \
  "${LOCAL_DIR}/docker-compose.yml" \
  "${LOCAL_DIR}/litestream.yml" \
  "${SERVER}:${REMOTE_DIR}/"

echo "Pulling latest images and restarting containers on ${SERVER}..."
ssh "${SERVER}" "cd ${REMOTE_DIR} && chmod 644 docker-compose.yml litestream.yml && docker compose pull && docker compose up -d && docker image prune -f && docker compose ps"
