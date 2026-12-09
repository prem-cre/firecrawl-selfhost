"""Load and stress test against the LOCAL test site (acmerealty.com fixture). Never aims at third-party sites.

Needs the fixtures running:
  export COMPOSE_FILE=docker-compose.yml:tests/fixtures.compose.yml TEST_SEARXNG_ENDPOINT=http://mocksx:8080
  docker compose up -d
Examples:
  python3 tests/load.py --base http://127.0.0.1:3003 -c 20 -n 400 --mix static
  python3 tests/load.py --base http://127.0.0.1:3003 --ramp 10,25,50,100 -n 200 --mix mixed
  python3 tests/load.py --base http://127.0.0.1:3003 -c 10 --duration 240 --mix static    # soak
"""
import argparse, json, shutil, statistics, subprocess, threading, time, urllib.request, urllib.error
from concurrent.futures import ThreadPoolExecutor

PAGES = {  # url -> (body options, text that must be in the markdown)
    "static": [("http://acmerealty.com/listings/%d.html" % i, {}, "Agent: Priya Shah") for i in (1, 2, 3)],
    "js": [("http://acmerealty.com/js.html", {"waitFor": 1500}, "RENDERED")],
}
PAGES["mixed"] = PAGES["static"] + PAGES["js"] * 3  # 50% rendered by the browser


def one(base, key, item):
    url, opts, token = item
    body = json.dumps({"url": url, "formats": ["markdown"], **opts}).encode()
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    t0 = time.time()
    try:
        with urllib.request.urlopen(urllib.request.Request(base + "/v2/scrape", body, headers), timeout=180) as r:
            d = json.load(r)
        md = ((d.get("data") or {}).get("markdown") or "").replace("\\", "")
        ok = token in md
        return time.time() - t0, "ok" if ok else "bad_content"
    except urllib.error.HTTPError as e:
        return time.time() - t0, f"http_{e.code}"
    except Exception as e:
        return time.time() - t0, type(e).__name__


def sample_docker(stop, peaks):
    if not shutil.which("docker"):
        return
    while not stop.is_set():
        out = subprocess.run(["docker", "stats", "--no-stream", "--format", "{{.Name}}|{{.CPUPerc}}|{{.MemUsage}}"],
                             capture_output=True, text=True).stdout
        for line in out.splitlines():
            name, cpu, mem = line.split("|")
            name = name.replace("firecrawl-selfhost-", "")
            name = name[:-2] if name.endswith("-1") else name
            cpu_v = float(cpu.strip("%") or 0)
            mem_v = _mib(mem.split("/")[0])
            p = peaks.setdefault(name, [0.0, 0.0]); p[0] = max(p[0], cpu_v); p[1] = max(p[1], mem_v)
        stop.wait(2)


def _mib(s):
    s = s.strip()
    for unit, mult in (("GiB", 1024), ("MiB", 1), ("KiB", 1 / 1024), ("B", 1 / 1048576)):
        if s.endswith(unit):
            return float(s[:-len(unit)]) * mult
    return 0.0


def run(base, key, mix, conc, n=None, duration=None):
    items = PAGES[mix]
    results, t0 = [], time.time()
    stop, peaks = threading.Event(), {}
    threading.Thread(target=sample_docker, args=(stop, peaks), daemon=True).start()
    if duration:
        lock, i = threading.Lock(), [0]
        def worker():
            while time.time() - t0 < duration:
                with lock:
                    item = items[i[0] % len(items)]; i[0] += 1
                results.append(one(base, key, item))
        with ThreadPoolExecutor(conc) as ex:
            list(ex.map(lambda _: worker(), range(conc)))
    else:
        jobs = [items[i % len(items)] for i in range(n)]
        with ThreadPoolExecutor(conc) as ex:
            results = list(ex.map(lambda it: one(base, key, it), jobs))
    wall = time.time() - t0
    stop.set()
    lat = sorted(t for t, s in results if s == "ok")
    errs = {}
    for _, s in results:
        if s != "ok":
            errs[s] = errs.get(s, 0) + 1
    pct = lambda q: round(lat[min(len(lat) - 1, int(len(lat) * q))], 2) if lat else None
    return {"mix": mix, "concurrency": conc, "requests": len(results), "ok": len(lat),
            "error_rate_pct": round(100 * (len(results) - len(lat)) / max(1, len(results)), 1),
            "rps": round(len(results) / wall, 1), "p50": pct(0.50), "p95": pct(0.95), "p99": pct(0.99),
            "max": round(max(lat), 2) if lat else None, "errors": errs, "wall_s": round(wall, 1),
            "peak": {k: {"cpu%": round(v[0]), "mem_mib": round(v[1])} for k, v in peaks.items() if k in ("api", "playwright-service", "gateway", "searxng", "nuq-postgres", "redis", "rabbitmq")}}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:3003")
    ap.add_argument("--key", default="")
    ap.add_argument("--mix", choices=list(PAGES), default="static")
    ap.add_argument("-c", type=int, default=10)
    ap.add_argument("-n", type=int, default=200)
    ap.add_argument("--duration", type=int, default=0)
    ap.add_argument("--ramp", default="")
    a = ap.parse_args()
    levels = [int(x) for x in a.ramp.split(",")] if a.ramp else [a.c]
    for c in levels:
        r = run(a.base, a.key, a.mix, c, n=a.n, duration=a.duration or None)
        print(json.dumps(r), flush=True)
        if r["error_rate_pct"] > 20:
            print("stopping ramp: error rate above 20%"); break
