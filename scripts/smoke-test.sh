#!/usr/bin/env bash
# Checks SearXNG search, Firecrawl scrape and Firecrawl search.
set -uo pipefail
cd "$(dirname "$0")/.."
set -a; . ./.env; set +a
HOST=${BIND_ADDR:-127.0.0.1}; [ "$HOST" = "0.0.0.0" ] && HOST=127.0.0.1
FC="http://$HOST:${FIRECRAWL_PORT:-3002}"
SX="http://$HOST:${SEARXNG_PORT:-8080}"
fail=0

wait_for() { for _ in $(seq 1 60); do curl -fsS -o /dev/null "$1" 2>/dev/null && return 0; sleep 3; done; return 1; }

echo "Waiting for services..."
wait_for "$SX/healthz" || { echo "FAIL: SearXNG did not start (docker compose logs searxng)"; exit 1; }
for _ in $(seq 1 60); do
  code=$(curl -s -o /dev/null -w '%{http_code}' "$FC/" 2>/dev/null); [ "$code" != "000" ] && break; sleep 3
done

echo "1) SearXNG JSON search"
n=$(curl -fsS "$SX/search?q=open+source+web+crawler&format=json" | grep -o '"url"' | wc -l)
if [ "$n" -gt 0 ]; then echo "   OK: $n results"; else echo "   WARN: 0 results (engines may be rate-limiting this IP; Firecrawl will fall back to DuckDuckGo)"; fi

echo "2) Firecrawl scrape"
out=$(curl -sS -X POST "$FC/v2/scrape" -H 'Content-Type: application/json' \
  -d '{"url":"https://example.com","formats":["markdown"]}')
if echo "$out" | grep -q '"success":true'; then echo "   OK"; else echo "   FAIL: $out" | head -c 600; echo; fail=1; fi

echo "3) Firecrawl search"
out=$(curl -sS -X POST "$FC/v2/search" -H 'Content-Type: application/json' \
  -d '{"query":"firecrawl github","limit":3}')
if echo "$out" | grep -q '"url"'; then echo "   OK"; else echo "   FAIL: $out" | head -c 600; echo; fail=1; fi

[ $fail -eq 0 ] && echo "All checks passed. Firecrawl API: $FC" || { echo "Some checks failed. See: docker compose logs api"; exit 1; }
