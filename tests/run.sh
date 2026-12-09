#!/usr/bin/env bash
# Full test suite: gateway unit tests, scrape, JavaScript rendering, 404s, map, crawl, search+scrape,
# 30 parallel scrapes, and the SearXNG -> DuckDuckGo fallback (asserted).
# Run from the repo root after ./scripts/setup.sh. Needs python3.
set -uo pipefail
cd "$(dirname "$0")/.."
export COMPOSE_FILE="docker-compose.yml:tests/fixtures.compose.yml${EXTRA_COMPOSE_FILES:+:$EXTRA_COMPOSE_FILES}"
rc=0

restore() {
  echo; echo "Restoring normal stack (real SearXNG, no fixtures)..."
  unset TEST_SEARXNG_ENDPOINT
  docker compose down >/dev/null 2>&1
  if [ -n "${EXTRA_COMPOSE_FILES:-}" ]; then export COMPOSE_FILE="docker-compose.yml:$EXTRA_COMPOSE_FILES"; else unset COMPOSE_FILE; fi
  docker compose up -d >/dev/null
}
trap restore EXIT   # always restore, even when a check fails

echo "Gateway unit tests"
python3 -m unittest tests/test_gateway.py 2>&1 | tail -3
[ "${PIPESTATUS[0]}" -eq 0 ] || rc=1

echo; echo "Gateway resilience (stub cloud: caps, 429 retry, bursts, cloud down)"
python3 tests/resilience.py || rc=1

# Start with the fake SearXNG so every search check in deeptest.py runs against the fixture,
# not the real internet.
export TEST_SEARXNG_ENDPOINT=http://mocksx:8080
echo "Starting stack with test fixtures..."
docker compose up -d >/dev/null
sleep 20
python3 tests/deeptest.py || rc=1

echo; echo "Search fallback (fake SearXNG: ok / empty / fail)"
for mode in ok empty fail; do
  docker compose exec -T mocksx sh -c "echo $mode > /mode"
  out=$(curl -s -X POST http://127.0.0.1:${FIRECRAWL_PORT:-3002}/v2/search -H 'Content-Type: application/json' \
      -d '{"query":"real estate agents pune","limit":3}' | python3 -c "
import sys,json
d=json.load(sys.stdin); web=(d.get('data') or {}).get('web',[])
print(len(web), 'acme' if any('acmerealty.com' in (w.get('url') or '') for w in web) else 'other')" 2>/dev/null || echo "0 error")
  n=${out% *}; src=${out#* }
  case $mode in
    ok)  [ "$n" -ge 1 ] && [ "$src" = acme ] && v=PASS || v=FAIL ;;
    *)   [ "$n" -ge 1 ] && [ "$src" = other ] && v=PASS || v=FAIL ;;  # must come from DuckDuckGo
  esac
  [ $v = PASS ] || rc=1
  echo "  $v SearXNG $mode -> $n results from: $src"
done
[ $rc -eq 0 ] && echo "ALL TESTS PASSED" || echo "SOME TESTS FAILED"
exit $rc
