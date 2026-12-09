#!/usr/bin/env bash
# First-time setup: create .env with random secrets, pull images, start, test.
set -euo pipefail
cd "$(dirname "$0")/.."

command -v docker >/dev/null || { echo "Docker is not installed. See https://docs.docker.com/engine/install/"; exit 1; }
docker compose version >/dev/null 2>&1 || { echo "Docker Compose v2 is required (docker compose ...)."; exit 1; }

rand() { openssl rand -hex 24 2>/dev/null || head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n'; }

if [ ! -f .env ]; then
  cp .env.example .env
  sed -i.bak \
    -e "s/^POSTGRES_PASSWORD=.*/POSTGRES_PASSWORD=$(rand)/" \
    -e "s/^BULL_AUTH_KEY=.*/BULL_AUTH_KEY=$(rand)/" \
    -e "s/^SEARXNG_SECRET=.*/SEARXNG_SECRET=$(rand)/" .env
  rm -f .env.bak
  echo "Created .env with random secrets."
else
  echo ".env already exists; keeping it."
fi

PROFILE_ARGS=()
if grep -q '^OLLAMA_BASE_URL=http' .env; then PROFILE_ARGS=(--profile llm); fi

echo "Pulling images (first time takes a few minutes)..."
docker compose ${PROFILE_ARGS[@]+"${PROFILE_ARGS[@]}"} pull
docker compose ${PROFILE_ARGS[@]+"${PROFILE_ARGS[@]}"} up -d

if [ ${#PROFILE_ARGS[@]} -gt 0 ]; then
  MODEL=$(grep '^MODEL_NAME=' .env | cut -d= -f2-)
  [ -n "$MODEL" ] && docker compose exec -T ollama ollama pull "$MODEL"
fi

./scripts/smoke-test.sh
