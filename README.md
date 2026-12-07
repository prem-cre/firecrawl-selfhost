# Firecrawl self-hosted + SearXNG

An in-house scrape and search API for our own server. No paid APIs, no proxies, no
page database: every request searches and fetches live.

```
Your app / agent
      │  HTTP (port 3002, local network only)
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
firewall or a VPN such as Tailscale or WireGuard. Never forward it to the internet.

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

## Test status

Tested on 2026-12-07 in a sandboxed Linux container (Docker 29.9, 4 cores, 16 GB):

- All six services started and stayed healthy.
- `POST /v2/scrape` on example.com returned markdown.
- `POST /v2/search` ran SearXNG and then the DuckDuckGo fallback, as designed. Both
  returned no results only because the sandbox's network blocks the search engines.
  Run `./scripts/smoke-test.sh` on the office server to confirm search there.

Built on [Firecrawl](https://github.com/firecrawl/firecrawl) (AGPL-3.0) and
[SearXNG](https://github.com/searxng/searxng) (AGPL-3.0), used unmodified as published
images.
