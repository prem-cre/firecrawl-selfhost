"""Gateway in front of the self-hosted Firecrawl API.

Same API as Firecrawl (/v2/scrape, /v2/search; everything else is passed straight through).
Every request goes to the local stack first. Only when the local result is blocked, broken or
empty is the same request sent to the Firecrawl cloud API, and the response says which one
answered in a "_gateway" field. Standard library only.
"""
import hmac, json, os, re, threading, time, urllib.error, urllib.request
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BLOCK_STATUSES = (401, 403, 406, 429)
BLOCK_RE = re.compile(
    r"access denied|security alert|request blocked|just a moment|verify you are (a )?human|"
    r"confirm you are human|captcha|unusual traffic|are you a robot|you have been blocked|"
    r"temporarily blocked|permission to access|performing security verification", re.I)


def classify(http, body, min_words=10):
    """Return why a local result needs the cloud fallback, or None if it is a usable answer."""
    data = body.get("data") or {}
    meta = data.get("metadata") or {}
    err = str(meta.get("error") or body.get("error") or "")
    if "private/internal" in err or "insecure target" in err.lower():
        return None  # SSRF refusal: the cloud must never be asked to get around it
    status = meta.get("statusCode")
    if status in (404, 410):
        return None  # the page genuinely does not exist
    if http == 429:
        return "rate_limited"
    if http >= 500 or (not data and not body.get("success")):
        return "engine_error"
    if status in BLOCK_STATUSES or (isinstance(status, int) and status >= 500):
        return f"status_{status}"
    md = data.get("markdown") or ""
    words = len(md.split())
    if words < 300 and BLOCK_RE.search(md[:2000]):
        return "block_page"
    if words < min_words:
        return "thin_content"
    return None


def _safe(fn, body):
    try:
        return fn(body)
    except Exception as e:  # network error, bad JSON, timeout
        return 599, {"success": False, "error": f"{type(e).__name__}: {e}"}


def scrape_with_fallback(body, local, cloud, budget, min_words=10):
    http, res = _safe(local, body)
    reason = classify(http, res, min_words)
    status = ((res.get("data") or {}).get("metadata") or {}).get("statusCode")
    if reason is None:
        res["_gateway"] = {"source": "local"}
        return res
    info = {"source": "local", "reason": reason, "local_status": status}
    if cloud is None:
        info["skipped"] = "cloud_disabled"
    elif not budget.take():
        info["skipped"] = getattr(budget, "denied_reason", None) or "budget_exhausted"
    else:
        chttp, cres = _safe(cloud, body)
        creason = classify(chttp, cres, min_words)
        if creason is None:
            cres["_gateway"] = {"source": "cloud", "reason": reason, "local_status": status}
            return cres
        info["cloud_failed"] = True
        info["cloud_reason"] = creason
    res["_gateway"] = info
    return res


def search_with_fallback(body, local_search, cloud_search, cloud_scrape, budget, min_words=10):
    http, res = _safe(local_search, body)
    web = (res.get("data") or {}).get("web") or []
    if not web:
        info = {"source": "local", "reason": "no_results"}
        if cloud_search is None:
            info["skipped"] = "cloud_disabled"
        elif not budget.take():
            info["skipped"] = getattr(budget, "denied_reason", None) or "budget_exhausted"
        else:
            chttp, cres = _safe(cloud_search, body)
            if (cres.get("data") or {}).get("web"):
                cres["_gateway"] = {"source": "cloud", "reason": "no_results"}
                return cres
            info["cloud_failed"] = True
        res["_gateway"] = info
        return res
    rescued = []
    for w in web:
        md = w.get("markdown")
        if md is None or cloud_scrape is None:
            continue
        probe = {"success": True, "data": {"markdown": md, "metadata": {"statusCode": 200}}}
        if classify(200, probe, min_words) and budget.take():
            chttp, cres = _safe(cloud_scrape, {"url": w["url"], "formats": ["markdown"], "onlyMainContent": True})
            if classify(chttp, cres, min_words) is None:
                w["markdown"] = cres["data"]["markdown"]
                rescued.append(w["url"])
    res["_gateway"] = {"source": "local", "rescued_urls": rescued}
    return res


class HttpError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


def parse_body(raw, max_bytes, declared_length=None):
    if (declared_length if declared_length is not None else len(raw)) > max_bytes:
        raise HttpError(413, "request body too large")
    if not raw:
        return {}
    try:
        body = json.loads(raw)
    except ValueError:
        raise HttpError(400, "body is not valid JSON")
    if not isinstance(body, dict):
        raise HttpError(400, "body must be a JSON object")
    return body


def authorized(headers, key):
    """Bearer-token check. No key configured means open (localhost-only default)."""
    if not key:
        return True
    return hmac.compare_digest(str(headers.get("Authorization", "")), f"Bearer {key}")


class Stats:
    def __init__(self):
        self.lock = threading.Lock()
        self.c = {"requests": 0, "local": 0, "cloud_rescued": 0, "cloud_skipped": 0, "cloud_failed": 0}
        self.reasons = {}

    def record(self, path, g):
        with self.lock:
            self.c["requests"] += 1
            if g.get("source") == "cloud":
                self.c["cloud_rescued"] += 1
            elif g.get("skipped"):
                self.c["cloud_skipped"] += 1
            elif g.get("cloud_failed"):
                self.c["cloud_failed"] += 1
            elif not g.get("reason") and g.get("source") == "local":
                self.c["local"] += 1
            if g.get("reason"):
                self.reasons[g["reason"]] = self.reasons.get(g["reason"], 0) + 1

    def snapshot(self):
        with self.lock:
            return {**self.c, "reasons": dict(self.reasons)}


def retry_after_seconds(body):
    m = re.search(r"retry after (\d+)", str(body.get("error", "")), re.I)
    return min(int(m.group(1)), 20) if m else 10


def with_retry(fn, sleep=time.sleep):
    """Wrap a (http, body) call: on HTTP 429 wait as the server asks, then try once more."""
    def wrapped(body):
        res = fn(body)
        if res[0] == 429:
            sleep(retry_after_seconds(res[1]))
            res = fn(body)
        return res
    return wrapped


class Pacer:
    """Spaces calls so we stay under the cloud plan's per-minute rate limit.
    wait(max_wait) returns False (without sleeping or using a slot) if the next slot is too far away."""
    def __init__(self, per_minute, clock=time.monotonic, sleep=time.sleep):
        self.interval, self.clock, self.sleep = 60.0 / per_minute, clock, sleep
        self.next_at, self.lock = 0.0, threading.Lock()

    def wait(self, max_wait=None):
        with self.lock:
            now = self.clock()
            start = max(now, self.next_at)
            if max_wait is not None and start - now > max_wait:
                return False
            self.next_at = start + self.interval
        if start > now:
            self.sleep(start - now)
        return True


class Budget:
    """Daily cap on cloud calls (each costs credits). Resets at midnight, kept in memory."""
    def __init__(self, limit):
        self.limit, self.used, self.day, self.lock = limit, 0, date.today(), threading.Lock()

    def refund(self):
        with self.lock:
            self.used = max(0, self.used - 1)

    def take(self):
        with self.lock:
            if date.today() != self.day:
                self.day, self.used = date.today(), 0
            if self.used >= self.limit:
                return False
            self.used += 1
            return True


class CloudGate:
    """Decides whether one more cloud call is allowed: daily cap first, then pacing."""
    def __init__(self, budget, pacer, max_wait):
        self.budget, self.pacer, self.max_wait, self._local = budget, pacer, max_wait, threading.local()

    @property
    def denied_reason(self):
        return getattr(self._local, "reason", None)

    @property
    def used(self):
        return self.budget.used

    @property
    def limit(self):
        return self.budget.limit

    def take(self):
        if not self.budget.take():
            self._local.reason = "budget_exhausted"
            return False
        if not self.pacer.wait(self.max_wait):
            self.budget.refund()
            self._local.reason = "cloud_busy"
            return False
        return True


def _post(url, body, headers, timeout):
    req = urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json", **headers})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except Exception:
            return e.code, {"success": False, "error": f"HTTP {e.code}"}


LOCAL_URL = os.environ.get("LOCAL_URL", "http://api:3002").rstrip("/")
CLOUD_URL = os.environ.get("CLOUD_URL", "https://api.firecrawl.dev").rstrip("/")
CLOUD_KEY = os.environ.get("FIRECRAWL_CLOUD_API_KEY", "")
CLOUD_ON = os.environ.get("CLOUD_FALLBACK", "true").lower() == "true" and bool(CLOUD_KEY)
MIN_WORDS = int(os.environ.get("MIN_WORDS", "10"))
PACER = Pacer(int(os.environ.get("CLOUD_RATE_PER_MIN", "8")))
CLOUD_MAX_WAIT = float(os.environ.get("CLOUD_MAX_WAIT_S", "20"))
API_KEY = os.environ.get("GATEWAY_API_KEY", "")
MAX_BODY = int(os.environ.get("MAX_BODY_BYTES", "1000000"))
STATS = Stats()
BUDGET = CloudGate(Budget(int(os.environ.get("CLOUD_DAILY_LIMIT", "100"))), PACER, CLOUD_MAX_WAIT)


def local_call(path):
    return lambda body: _post(LOCAL_URL + path, body, {}, 150)


def cloud_call(path):
    if not CLOUD_ON:
        return None
    def call(body):
        return _post(CLOUD_URL + path, body, {"Authorization": f"Bearer {CLOUD_KEY}"}, 150)
    return with_retry(call)


class Server(ThreadingHTTPServer):
    request_queue_size = 256   # default is 5: bursts above ~50 clients were reset
    daemon_threads = True


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, obj):
        raw = json.dumps(obj).encode()
        self.send_response(code); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)

    def _guard(self, fn):
        try:
            if not (self.command == "GET" and self.path == "/health") and not authorized(self.headers, API_KEY):
                raise HttpError(401, "missing or wrong bearer key")
            fn()
        except HttpError as e:
            self._send(e.code, {"success": False, "error": e.message})
        except Exception as e:  # never drop the connection without an answer
            print(f"ERROR {self.command} {self.path}: {type(e).__name__}: {e}", flush=True)
            self._send(502, {"success": False, "error": "gateway error"})

    def do_GET(self):
        self._guard(self._get)

    def do_POST(self):
        self._guard(self._post)

    def _get(self):
        if self.path == "/health":
            return self._send(200, {"ok": True, "cloud_fallback": CLOUD_ON, "cloud_used_today": BUDGET.used,
                                    "cloud_daily_limit": BUDGET.limit, "auth": bool(API_KEY), "stats": STATS.snapshot()})
        try:  # passthrough, e.g. crawl status
            with urllib.request.urlopen(LOCAL_URL + self.path, timeout=60) as r:
                self._send(r.status, json.load(r))
        except urllib.error.HTTPError as e:
            self._send(e.code, {"success": False, "error": f"HTTP {e.code}"})

    def _post(self):
        declared = int(self.headers.get("Content-Length", 0) or 0)
        if declared > MAX_BODY:
            raise HttpError(413, "request body too large")
        body = parse_body(self.rfile.read(declared), MAX_BODY)
        t0 = time.time()
        if self.path == "/v2/scrape":
            res = scrape_with_fallback(body, local_call("/v2/scrape"), cloud_call("/v2/scrape"), BUDGET, MIN_WORDS)
        elif self.path == "/v2/search":
            res = search_with_fallback(body, local_call("/v2/search"), cloud_call("/v2/search"), cloud_call("/v2/scrape"), BUDGET, MIN_WORDS)
        else:
            http, res = _post(LOCAL_URL + self.path, body, {}, 150)
            return self._send(http, res)
        g = res.get("_gateway", {})
        STATS.record(self.path, g)
        print(f"{self.path} {body.get('url') or body.get('query')} -> {g.get('source')} {g.get('reason', '')} {g.get('skipped', '')} {time.time() - t0:.1f}s", flush=True)
        self._send(200, res)

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "3003"))
    print(f"gateway on :{port} local={LOCAL_URL} cloud_fallback={CLOUD_ON} auth={bool(API_KEY)} daily_limit={BUDGET.limit}", flush=True)
    Server(("0.0.0.0", port), Handler).serve_forever()
