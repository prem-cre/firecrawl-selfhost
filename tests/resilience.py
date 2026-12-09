"""Fault-injection tests for the cloud-fallback gateway. Uses a STUB cloud API: no credits are spent.
Starts its own throwaway gateway processes on port 3013 and a stub cloud on 3099.

  python3 tests/resilience.py            # gateway-only scenarios (no Docker needed)
  python3 tests/resilience.py --docker   # also stop/start real services (needs the stack + fixtures up)
"""
import json, os, subprocess, sys, threading, time, urllib.request, urllib.error
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
GW = "http://127.0.0.1:3013"
STUB = {"calls": {}, "rate_limit_first": 0, "up": True}
results = []


# ---------- stub cloud ----------
class Stub(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        url = body.get("url", "")
        n = STUB["calls"][url] = STUB["calls"].get(url, 0) + 1
        if STUB["rate_limit_first"] and n <= STUB["rate_limit_first"]:
            out, code = {"success": False, "error": "Rate limit exceeded. please retry after 1"}, 429
        else:
            out, code = {"success": True, "data": {"markdown": "cloud rescued content " * 30, "metadata": {"statusCode": 200}}}, 200
        raw = json.dumps(out).encode()
        self.send_response(code); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)

    def log_message(self, *a): pass


def start_stub():
    srv = ThreadingHTTPServer(("127.0.0.1", 3099), Stub)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


# ---------- helpers ----------
def start_gateway(**env):
    e = {**os.environ, "PORT": "3013", "CLOUD_URL": "http://127.0.0.1:3099", "FIRECRAWL_CLOUD_API_KEY": "stub",
         "CLOUD_FALLBACK": "true", "LOCAL_URL": "http://127.0.0.1:3999", **{k: str(v) for k, v in env.items()}}
    p = subprocess.Popen([sys.executable, os.path.join(ROOT, "gateway", "app.py")], env=e,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(50):
        try:
            urllib.request.urlopen(GW + "/health", timeout=1); return p
        except Exception:
            time.sleep(0.2)
    raise RuntimeError("gateway did not start")


def stop(p):
    p.terminate(); p.wait(timeout=10)


def scrape(url, timeout=120, **opts):
    req = urllib.request.Request(GW + "/v2/scrape", json.dumps({"url": url, "formats": ["markdown"], **opts}).encode(),
                                 {"Content-Type": "application/json"})
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            d = json.load(r)
    except Exception as ex:
        return {"_error": type(ex).__name__}, time.time() - t0
    return d, time.time() - t0


def check(name, ok, detail=""):
    results.append(ok)
    print(("PASS " if ok else "FAIL ") + name + (" - " + detail if detail else ""), flush=True)


# ---------- scenarios ----------
def local_outage_respects_daily_cap():
    STUB["calls"].clear(); STUB["rate_limit_first"] = 0
    p = start_gateway(CLOUD_DAILY_LIMIT=4, CLOUD_RATE_PER_MIN=600)
    try:
        outs = [scrape(f"http://example.test/{i}")[0].get("_gateway", {}) for i in range(8)]
        cloud = sum(1 for g in outs if g.get("source") == "cloud")
        skipped = sum(1 for g in outs if g.get("skipped") == "budget_exhausted")
        check("local outage: cloud rescues up to the daily cap, then stops spending", cloud == 4 and skipped == 4, f"rescued={cloud} skipped={skipped}")
    finally:
        stop(p)


def cloud_429_is_retried():
    STUB["calls"].clear(); STUB["rate_limit_first"] = 1
    p = start_gateway(CLOUD_RATE_PER_MIN=600)
    try:
        d, secs = scrape("http://example.test/ratelimited")
        check("cloud 429: waits as asked and retries once, then succeeds",
              d.get("_gateway", {}).get("source") == "cloud" and STUB["calls"]["http://example.test/ratelimited"] == 2 and secs >= 1,
              f"stub calls={STUB['calls']['http://example.test/ratelimited']} took {secs:.1f}s")
    finally:
        stop(p); STUB["rate_limit_first"] = 0


def burst_is_bounded():
    STUB["calls"].clear()
    p = start_gateway(CLOUD_RATE_PER_MIN=6, CLOUD_MAX_WAIT_S=15)  # one slot per 10s, refuse if >15s away
    try:
        t0 = time.time()
        with ThreadPoolExecutor(10) as ex:
            outs = list(ex.map(lambda i: scrape(f"http://example.test/burst{i}"), range(10)))
        wall = time.time() - t0
        gs = [d.get("_gateway", {}) for d, _ in outs]
        cloud = sum(1 for g in gs if g.get("source") == "cloud")
        busy = sum(1 for g in gs if g.get("skipped") == "cloud_busy")
        check("burst of 10 blocked pages: bounded wait, excess skipped as cloud_busy", cloud == 2 and busy == 8 and wall < 25,
              f"rescued={cloud} cloud_busy={busy} wall={wall:.1f}s")
    finally:
        stop(p)


def cloud_down_does_not_hang():
    p = start_gateway(CLOUD_URL="http://127.0.0.1:3998", CLOUD_RATE_PER_MIN=600)  # nothing listens there
    try:
        d, secs = scrape("http://example.test/clouddown", timeout=30)
        g = d.get("_gateway", {})
        check("cloud unreachable: answers fast with the local result and says the cloud failed", g.get("cloud_failed") is True and secs < 10, f"{secs:.1f}s {g}")
    finally:
        stop(p)


def compose(*args):
    env = {**os.environ, "COMPOSE_FILE": "docker-compose.yml:tests/fixtures.compose.yml", "TEST_SEARXNG_ENDPOINT": "http://mocksx:8080"}
    return subprocess.run(["docker", "compose", *args], cwd=ROOT, env=env, capture_output=True, text=True)


def wait_healthy(service, timeout=150):
    t0 = time.time()
    while time.time() - t0 < timeout:
        out = compose("ps", "--format", "{{.Service}} {{.Status}}").stdout
        if any(l.startswith(service + " ") and "(healthy)" in l for l in out.splitlines()):
            return round(time.time() - t0)
        time.sleep(3)
    return None


def api_outage_and_recovery():
    p = start_gateway(LOCAL_URL="http://127.0.0.1:3002", CLOUD_RATE_PER_MIN=600)
    try:
        d, _ = scrape("http://acmerealty.com/listings/1.html")
        check("api up: served locally", d.get("_gateway", {}).get("source") == "local")
        compose("stop", "api")
        d, secs = scrape("http://acmerealty.com/listings/1.html", timeout=60)
        g = d.get("_gateway", {})
        check("api DOWN: gateway answers via cloud instead of failing", g.get("source") == "cloud" and g.get("reason") == "engine_error", f"{secs:.1f}s {g}")
        compose("start", "api")
        rec = wait_healthy("api")
        d, _ = scrape("http://acmerealty.com/listings/1.html")
        check("api restarted: back to local", rec is not None and d.get("_gateway", {}).get("source") == "local", f"healthy again after {rec}s")
    finally:
        stop(p); compose("start", "api")


def playwright_outage_and_recovery():
    p = start_gateway(LOCAL_URL="http://127.0.0.1:3002", CLOUD_FALLBACK="false")
    try:
        compose("stop", "playwright-service")
        d, secs = scrape("http://acmerealty.com/js.html", timeout=90, waitFor=2000)
        md = ((d.get("data") or {}).get("markdown") or "").replace("\\", "")
        check("playwright DOWN: JS page cannot be rendered, and the gateway reports it instead of hanging",
              "RENDERED_BY_JS" not in md and secs < 80, f"{secs:.1f}s status={((d.get('data') or {}).get('metadata') or {}).get('statusCode')} gw={d.get('_gateway')}")
        compose("start", "playwright-service")
        rec = wait_healthy("playwright-service")
        time.sleep(5)
        d, _ = scrape("http://acmerealty.com/js.html", waitFor=2000)
        md = ((d.get("data") or {}).get("markdown") or "").replace("\\", "")
        check("playwright restarted: JS pages render again", rec is not None and "RENDERED_BY_JS" in md, f"healthy again after {rec}s")
    finally:
        stop(p); compose("start", "playwright-service")


if __name__ == "__main__":
    start_stub()
    local_outage_respects_daily_cap()
    cloud_429_is_retried()
    burst_is_bounded()
    cloud_down_does_not_hang()
    if "--docker" in sys.argv:
        api_outage_and_recovery()
        playwright_outage_and_recovery()
    print(f"\n{sum(results)}/{len(results)} passed")
    sys.exit(0 if all(results) else 1)
