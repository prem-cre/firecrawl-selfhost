# Firecrawl self-hosted + SearXNG

An in-house scrape and search API for our own server. No paid APIs, no proxies, no
page database: every request searches and fetches live.

```
Your app / agent
      │  HTTP (port 3002, this server only by default)
      ▼
Firecrawl API ──► search: SearXNG ──► (empty or error) ──► DuckDuckGo fallback
      │
      └─────────► fetch: plain HTTP ──► Playwright browser if the page needs JavaScript
                         ▼
                  clean markdown / JSON back to the caller
```

| Service | Job |
|---|---|
| `api` | Firecrawl API and workers (`/v2/scrape`, `/v2/search`, `/v2/crawl`, `/v2/map`, `/v2/extract`) |
| `playwright-service` | Headless Chromium for JavaScript-heavy pages (images and video blocked for speed) |
| `searxng` | Self-hosted metasearch over Google, Bing, DuckDuckGo, Brave, Mojeek, Startpage, Qwant and Wikipedia |
| `redis`, `rabbitmq`, `nuq-postgres` | Firecrawl's job queue. Postgres here holds queued jobs, not scraped pages |
| `ollama` (optional) | Local LLM on the GPU for `/extract` and JSON output |

## Requirements

- Linux server with Docker Engine and Docker Compose v2
- At least 4 CPU cores and 16 GB RAM. 8+ cores and 32–64 GB RAM for heavier use
- About 15 GB disk for images, plus models if you use Ollama
- For the GPU option: an NVIDIA GPU, its driver and the NVIDIA Container Toolkit

## Install

```bash
git clone <this-repo-url> firecrawl-selfhost
```

```bash
cd firecrawl-selfhost
```

```bash
./scripts/setup.sh
```

`setup.sh` creates `.env` with random secrets, pulls the images, starts everything and
runs `scripts/smoke-test.sh`. After that, use `docker compose up -d` and
`docker compose down` as normal.

## Use it

Scrape a page:

```bash
curl -X POST http://127.0.0.1:3002/v2/scrape -H 'Content-Type: application/json' -d '{"url":"https://example.com","formats":["markdown"]}'
```

Search the web and scrape the top results in one call:

```bash
curl -X POST http://127.0.0.1:3002/v2/search -H 'Content-Type: application/json' -d '{"query":"real estate agents in Pune","limit":5,"scrapeOptions":{"formats":["markdown"]}}'
```

From Python, the official SDK works against this server:

```python
from firecrawl import Firecrawl
fc = Firecrawl(api_key="self-hosted", api_url="http://127.0.0.1:3002")
print(fc.scrape("https://example.com", formats=["markdown"]))
```

Test SearXNG on its own:

```bash
curl 'http://127.0.0.1:8080/search?q=test&format=json'
```

## Cloud fallback gateway (optional, port 3003)

The gateway has the same API as Firecrawl. Point your app at `http://127.0.0.1:3003` instead of
`:3002`. Every request goes to the local stack first. Only when the local result is blocked
(401, 403, 406, 429, a block page served with 200), broken, or empty is the same request sent to the
Firecrawl cloud API. Each response carries a `_gateway` field saying who answered and why.

```
{"_gateway": {"source": "cloud", "reason": "status_403", "local_status": 403}, "data": {...}}
```

- **Set it up:** put `FIRECRAWL_CLOUD_API_KEY=...` in `.env` (never in git). Leave it empty to run local only.
- **It costs credits.** `CLOUD_DAILY_LIMIT` (default 100) caps cloud calls per day, and
  `CLOUD_RATE_PER_MIN` (default 8) keeps it under the plan's rate limit. A 429 is retried once.
- **What never goes to the cloud:** 404s (the page really is missing), and Firecrawl's private-address
  refusals. Good local results never use it.
- **Search:** if local search returns nothing, the cloud search answers. Results whose scraped page
  is a block page are re-scraped on the cloud (`_gateway.rescued_urls`).
- **Check it:** `curl http://127.0.0.1:3003/health` shows the cap and today's usage.
- Unit tests: `python3 -m unittest tests/test_gateway.py`

## Reading results correctly

- **Check `data.metadata.statusCode` and `data.metadata.error`, not only `success`.**
  Firecrawl returns `"success": true` for many failed fetches (404s, blocked sites,
  unreachable hosts) and puts the problem in `metadata`. Treat a page as usable only
  when `statusCode` is 2xx and `markdown` is not empty.
- **Private and internal addresses are refused** (`"Blocked insecure target URL ...
  resolves to a private/internal address"`). This is Firecrawl's SSRF protection, so
  nobody can use the scraper to reach machines inside your office network. It means
  you cannot scrape intranet sites with it.
- **URLs need a real domain ending** such as `.com` or `.in`, or an IP address.
  `http://myserver/` is rejected as a bad request.
- **JavaScript pages:** pass `"waitFor": 2000` (milliseconds) for pages that load
  content after the first paint.

## Local LLM on the GPU (optional)

1. In `.env` set `OLLAMA_BASE_URL=http://ollama:11434/api` and `MODEL_NAME=qwen2.5:7b`
   (or another Ollama model that fits your GPU memory).
2. Start with the profile and pull the model:

```bash
docker compose --profile llm up -d
```

```bash
docker compose exec ollama ollama pull qwen2.5:7b
```

```bash
docker compose up -d api
```

## Security

Self-hosted Firecrawl has **no API keys or authentication**. Anyone who can reach port
3002 can use it. Ports are bound to `127.0.0.1` by default. To call it from other office
machines, set `BIND_ADDR` in `.env` to the server's LAN IP and keep it behind the office
firewall or a VPN such as Tailscale or WireGuard. Never forward it to the internet. SearXNG has its own `SEARXNG_BIND_ADDR` (localhost by default) because it has no auth and no rate limit.

## Tuning

| Setting in `.env` | What it changes |
|---|---|
| `CRAWL_CONCURRENT_REQUESTS` | Pages fetched at once, and browser tabs at once |
| `NUM_WORKERS_PER_QUEUE` | Worker processes per queue |
| `BROWSER_POOL_SIZE` | Browser instances kept ready |
| `API_CPUS`, `API_MEM`, `PLAYWRIGHT_CPUS`, `PLAYWRIGHT_MEM` | Container resource limits |
| `SEARXNG_ENGINES` | Comma-separated engine list per query. Empty uses all engines in `searxng/settings.yml` |

To add or remove search engines, edit `searxng/settings.yml`, then run
`docker compose restart searxng`.

## When search or scraping gets blocked

Everything goes out through the server's own IP address.

- **Search returns nothing:** an engine may be showing CAPTCHAs to your IP. SearXNG pauses
  failing engines and keeps using the rest, and Firecrawl then falls back to DuckDuckGo.
  Check which engines failed with
  `curl 'http://127.0.0.1:8080/search?q=test&format=json'` and look at
  `unresponsive_engines`. Lower the request rate or enable more engines.
- **A site blocks scraping:** heavily protected sites (for example Zillow or Google Maps)
  may block the office IP. The `PROXY_*` settings in `.env` exist for that case, but are
  left empty on purpose.

## Updating

```bash
docker compose pull
```

```bash
docker compose up -d
```

For reproducible deploys, pin the image tags in `.env` instead of `latest`.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `searxng` restarts with "Address family not supported" | Already handled by `GRANIAN_HOST=0.0.0.0` in the compose file |
| `api` fails with "error setting rlimits" | Your Docker host forbids raising open-file limits. Lower `ulimits.nofile` in `docker-compose.yml` |
| SearXNG returns HTTP 403 | JSON output is disabled. Check `search.formats` in `searxng/settings.yml` |
| Logs | `docker compose logs -f api` (or `searxng`, `playwright-service`) |

## Tests

`./scripts/smoke-test.sh` is a quick check: one SearXNG search, one scrape, one search.

`./tests/run.sh` is the full suite. It starts a small local "Acme Realty" test website
and a fake SearXNG next to the stack, runs the checks below, then restores the normal
stack:

| Check | What it proves |
|---|---|
| Scrape a static page | Markdown, links and page title come back |
| Main content only | Navigation and footer are stripped |
| JavaScript page | Content added by JavaScript is captured (Playwright) |
| 404 page and bad hostname | Errors are reported in `metadata` |
| Map | All 6 pages found from the sitemap and links |
| Crawl | All 6 pages crawled and converted |
| Search and scrape | Search results come back with page content |
| 30 parallel scrapes | All succeed under load |
| JSON-LD | Structured data is available in the raw HTML |
| Real site | example.com scrapes from the open internet |
| Search fallback | With SearXNG working, empty or crashing, search still returns results |

The test site uses the name `acmerealty.com` on a separate Docker network
(`11.11.0.0/24`) so Firecrawl treats it as a public site. Nothing leaves the server.

### Load, stress and resilience tools

```bash
python3 tests/resilience.py            # fault injection with a stub cloud (no credits spent)
python3 tests/resilience.py --docker   # also stops/starts real services and checks recovery
python3 tests/load.py --base http://127.0.0.1:3003 --ramp 10,50,100,250 -n 400 --mix static
python3 tests/load.py --base http://127.0.0.1:3003 -c 10 --duration 240 --mix mixed   # soak
```

`load.py` only targets the local `acmerealty.com` fixture (start it with the test fixtures up). Run it with
`CLOUD_FALLBACK=false` on the gateway so a test can never spend cloud credits.

### Last results (2026-12-08, sandboxed Linux container, 4 cores, 16 GB)

- `scripts/setup.sh` on a fresh clone: all services up and smoke test passed in 29 s.
- `tests/run.sh`: 14 of 14 checks passed. Crawl of 6 pages: about 10 s. 30 parallel
  scrapes: 2.5 s total, median 1.7 s each. JavaScript page: about 2.1 s.
- Search fallback: correct in all three modes (SearXNG ok, empty, failing).
- Real search: SearXNG answered through DuckDuckGo while the other engines were
  unreachable in the sandbox, which shows its engine failover. Search with scraping
  took 0.6–1.5 s for 5 results.
- After `docker compose restart`, everything came back and scraping worked.
- Not covered: Google, Bing and most real websites, because the sandbox's network
  blocked them. Run `./tests/run.sh` on the office server to cover real-world sites.

Built on [Firecrawl](https://github.com/firecrawl/firecrawl) (AGPL-3.0) and
[SearXNG](https://github.com/searxng/searxng) (AGPL-3.0), used unmodified as published
images.
