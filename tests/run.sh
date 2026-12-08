#!/usr/bin/env bash
# Full test suite: scrape, JavaScript rendering, 404s, map, crawl, search+scrape,
# 30 parallel scrapes, and the SearXNG -> DuckDuckGo fallback.
# Run from the repo root after ./scripts/setup.sh. Needs python3.
set -euo pipefail
cd "$(dirname "$0")/.."
export COMPOSE_FILE="docker-compose.yml:tests/fixtures.compose.yml${EXTRA_COMPOSE_FILES:+:$EXTRA_COMPOSE_FILES}"
echo "Starting stack with test fixtures..."
docker compose up -d >/dev/null
sleep 20
python3 tests/deeptest.py; rc=$?

echo; echo "Search fallback (fake SearXNG: ok / empty / fail)"
export TEST_SEARXNG_ENDPOINT=http://mocksx:8080
docker compose up -d api >/dev/null; sleep 20
for mode in ok empty fail; do
  docker compose exec -T mocksx sh -c "echo $mode > /mode"
  n=$(curl -s -X POST http://127.0.0.1:${FIRECRAWL_PORT:-3002}/v2/search -H 'Content-Type: application/json' \
      -d '{"query":"real estate agents pune","limit":3}' | python3 -c "import sys,json;print(len((json.load(sys.stdin).get('data') or {}).get('web',[])))")
  echo "  SearXNG $mode -> $n results"
done
echo "  (ok = fake results; empty/fail should still return results via DuckDuckGo if this server can reach it)"

echo; echo "Restoring normal stack (real SearXNG, no fixtures)..."
unset TEST_SEARXNG_ENDPOINT
docker compose down >/dev/null 2>&1
if [ -n "${EXTRA_COMPOSE_FILES:-}" ]; then export COMPOSE_FILE="docker-compose.yml:$EXTRA_COMPOSE_FILES"; else unset COMPOSE_FILE; fi
docker compose up -d >/dev/null
exit $rc
