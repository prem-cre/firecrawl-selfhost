"""Unit tests for the cloud-fallback gateway. Pure logic, no network, no Docker.
Run: python3 -m unittest tests/test_gateway.py"""
import os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "gateway"))
import app as gw

WORDS = "word " * 120  # comfortably above the thin-content threshold


def ok(md=WORDS, status=200):
    return 200, {"success": True, "data": {"markdown": md, "metadata": {"statusCode": status}}}


def blocked(status=403, md="Access Denied", error="Forbidden"):
    return 200, {"success": True, "data": {"markdown": md, "metadata": {"statusCode": status, "error": error}}}


class Budget:
    def __init__(self, n): self.n = n
    def take(self):
        if self.n <= 0: return False
        self.n -= 1; return True
    def refund(self): self.n += 1


class ClassifyTests(unittest.TestCase):
    def test_good_page_needs_no_fallback(self):
        self.assertIsNone(gw.classify(*ok()))

    def test_404_is_a_real_answer_not_a_block(self):
        self.assertIsNone(gw.classify(*blocked(404, md=WORDS, error="Not Found")))

    def test_block_status_codes_trigger_fallback(self):
        for code in (401, 403, 406, 429):
            self.assertEqual(gw.classify(*blocked(code)), f"status_{code}")

    def test_engine_failure_triggers_fallback(self):
        self.assertEqual(gw.classify(500, {"success": False, "error": "All scraping engines failed"}), "engine_error")

    def test_block_page_served_with_200_triggers_fallback(self):
        self.assertEqual(gw.classify(*ok(md="Access Denied. You don't have permission to access this server.")), "block_page")

    def test_short_but_real_page_is_not_thin(self):
        # a 15-word listing page is a legitimate answer; sending it to the paid cloud wastes credits
        self.assertIsNone(gw.classify(*ok(md="Listing 1 Price: Rs 45 lakh. Area: 900 sq ft. Agent: Priya Shah. Back home Next listing")))

    def test_thin_200_triggers_fallback(self):
        self.assertEqual(gw.classify(*ok(md="Loading...")), "thin_content")

    def test_ssrf_refusal_never_goes_to_cloud(self):
        self.assertIsNone(gw.classify(*blocked(403, md="", error='Blocked insecure target URL "x": resolves to a private/internal address')))


class ScrapeFallbackTests(unittest.TestCase):
    def test_good_local_result_never_calls_cloud(self):
        calls = []
        out = gw.scrape_with_fallback({"url": "u"}, lambda b: ok(), lambda b: calls.append(b) or ok(), Budget(5))
        self.assertEqual(calls, [])
        self.assertEqual(out["_gateway"]["source"], "local")

    def test_blocked_local_result_is_replaced_by_cloud(self):
        out = gw.scrape_with_fallback({"url": "u"}, lambda b: blocked(), lambda b: ok("cloud content " * 60), Budget(5))
        self.assertEqual(out["_gateway"]["source"], "cloud")
        self.assertEqual(out["_gateway"]["reason"], "status_403")
        self.assertIn("cloud content", out["data"]["markdown"])

    def test_cloud_that_also_fails_returns_local_result_and_says_so(self):
        out = gw.scrape_with_fallback({"url": "u"}, lambda b: blocked(), lambda b: blocked(403), Budget(5))
        self.assertEqual(out["_gateway"]["source"], "local")
        self.assertTrue(out["_gateway"]["cloud_failed"])

    def test_exhausted_budget_skips_cloud(self):
        calls = []
        out = gw.scrape_with_fallback({"url": "u"}, lambda b: blocked(), lambda b: calls.append(b) or ok(), Budget(0))
        self.assertEqual(calls, [])
        self.assertEqual(out["_gateway"]["reason"], "status_403")
        self.assertEqual(out["_gateway"]["skipped"], "budget_exhausted")

    def test_no_cloud_configured_returns_local(self):
        out = gw.scrape_with_fallback({"url": "u"}, lambda b: blocked(), None, Budget(5))
        self.assertEqual(out["_gateway"]["skipped"], "cloud_disabled")

    def test_cloud_exception_is_handled(self):
        def boom(b): raise OSError("network down")
        out = gw.scrape_with_fallback({"url": "u"}, lambda b: blocked(), boom, Budget(5))
        self.assertTrue(out["_gateway"]["cloud_failed"])


class SearchFallbackTests(unittest.TestCase):
    def test_empty_local_search_uses_cloud_search(self):
        local = lambda b: (200, {"success": True, "data": {"web": []}})
        cloud = lambda b: (200, {"success": True, "data": {"web": [{"url": "https://x", "title": "t"}]}})
        out = gw.search_with_fallback({"query": "q"}, local, cloud, lambda b: ok(), Budget(5))
        self.assertEqual(out["_gateway"]["source"], "cloud")
        self.assertEqual(len(out["data"]["web"]), 1)

    def test_block_pages_in_local_results_are_rescraped_via_fallback(self):
        web = [{"url": "https://a", "markdown": WORDS}, {"url": "https://b", "markdown": "Access Denied"}]
        local = lambda b: (200, {"success": True, "data": {"web": [dict(w) for w in web]}})
        rescrape = lambda b: ok("rescued " * 80)
        out = gw.search_with_fallback({"query": "q", "scrapeOptions": {"formats": ["markdown"]}}, local, None, rescrape, Budget(5))
        self.assertIn("rescued", out["data"]["web"][1]["markdown"])
        self.assertEqual(out["data"]["web"][0]["markdown"], WORDS)
        self.assertEqual(out["_gateway"]["rescued_urls"], ["https://b"])


class RateLimitTests(unittest.TestCase):
    RL = (429, {"success": False, "error": "Rate limit exceeded. Consumed (req/min): 16, Remaining (req/min): 0. Upgrade your plan or please retry after 12"})

    def test_429_is_labelled_rate_limited_not_engine_error(self):
        self.assertEqual(gw.classify(*self.RL), "rate_limited")

    def test_retry_after_seconds_are_parsed_and_capped(self):
        self.assertEqual(gw.retry_after_seconds(self.RL[1]), 12)
        self.assertEqual(gw.retry_after_seconds({"error": "please retry after 500"}), 20)
        self.assertEqual(gw.retry_after_seconds({"error": "no hint"}), 10)

    def test_with_retry_waits_once_then_succeeds(self):
        seq, slept = [self.RL, ok()], []
        out = gw.with_retry(lambda b: seq.pop(0), slept.append)({"url": "u"})
        self.assertEqual(out[0], 200)
        self.assertEqual(slept, [12])

    def test_with_retry_gives_up_after_one_retry(self):
        calls = []
        def fn(b): calls.append(1); return self.RL
        out = gw.with_retry(fn, lambda s: None)({"url": "u"})
        self.assertEqual(out[0], 429)
        self.assertEqual(len(calls), 2)

    def test_pacer_spaces_calls_to_the_per_minute_limit(self):
        t, slept = [100.0], []
        def sleep(s): slept.append(round(s, 2)); t[0] += s
        pacer = gw.Pacer(per_minute=6, clock=lambda: t[0], sleep=sleep)  # one call per 10s
        pacer.wait(); pacer.wait(); pacer.wait()
        self.assertEqual(slept, [10.0, 10.0])


class HardeningTests(unittest.TestCase):
    def test_valid_json_body_is_parsed(self):
        self.assertEqual(gw.parse_body(b'{"url": "u"}', 1000), {"url": "u"})

    def test_empty_body_is_an_empty_object(self):
        self.assertEqual(gw.parse_body(b"", 1000), {})

    def test_malformed_json_is_a_400(self):
        with self.assertRaises(gw.HttpError) as cm:
            gw.parse_body(b"not json", 1000)
        self.assertEqual(cm.exception.code, 400)

    def test_json_that_is_not_an_object_is_a_400(self):
        with self.assertRaises(gw.HttpError) as cm:
            gw.parse_body(b"[1, 2]", 1000)
        self.assertEqual(cm.exception.code, 400)

    def test_oversized_body_is_a_413(self):
        with self.assertRaises(gw.HttpError) as cm:
            gw.parse_body(b"{}", 1, declared_length=5000)
        self.assertEqual(cm.exception.code, 413)

    def test_no_key_configured_means_open(self):
        self.assertTrue(gw.authorized({}, ""))

    def test_correct_bearer_key_is_accepted(self):
        self.assertTrue(gw.authorized({"Authorization": "Bearer s3cret"}, "s3cret"))

    def test_missing_or_wrong_key_is_rejected(self):
        self.assertFalse(gw.authorized({}, "s3cret"))
        self.assertFalse(gw.authorized({"Authorization": "Bearer nope"}, "s3cret"))
        self.assertFalse(gw.authorized({"Authorization": "s3cret"}, "s3cret"))

    def test_server_can_queue_a_burst_of_connections(self):
        # the stdlib default backlog of 5 dropped connections at 50+ concurrent clients in the stress test
        self.assertGreaterEqual(gw.Server.request_queue_size, 128)
        self.assertTrue(gw.Server.daemon_threads)

    def test_stats_count_each_outcome(self):
        st = gw.Stats()
        st.record("/v2/scrape", {"source": "local"})
        st.record("/v2/scrape", {"source": "cloud", "reason": "status_403"})
        st.record("/v2/scrape", {"source": "local", "reason": "status_403", "skipped": "budget_exhausted"})
        st.record("/v2/scrape", {"source": "local", "reason": "status_403", "cloud_failed": True})
        snap = st.snapshot()
        self.assertEqual(snap["requests"], 4)
        self.assertEqual(snap["local"], 1)
        self.assertEqual(snap["cloud_rescued"], 1)
        self.assertEqual(snap["cloud_skipped"], 1)
        self.assertEqual(snap["cloud_failed"], 1)
        self.assertEqual(snap["reasons"], {"status_403": 3})


class CloudGateTests(unittest.TestCase):
    def make_pacer(self, t):
        slept = []
        def sleep(x): slept.append(round(x, 2)); t[0] += x
        return gw.Pacer(per_minute=6, clock=lambda: t[0], sleep=sleep), slept

    def test_pacer_refuses_when_the_wait_would_exceed_the_limit(self):
        t = [100.0]
        pacer, slept = self.make_pacer(t)
        self.assertTrue(pacer.wait(max_wait=5))      # first call is immediate
        self.assertFalse(pacer.wait(max_wait=5))     # next slot is 10s away
        self.assertEqual(slept, [])                  # it did not sleep
        self.assertTrue(pacer.wait(max_wait=15))     # and the refusal did not use up the slot
        self.assertEqual(slept, [10.0])

    def test_gate_denies_when_budget_is_spent(self):
        gate = gw.CloudGate(Budget(0), self.make_pacer([100.0])[0], max_wait=5)
        self.assertFalse(gate.take())
        self.assertEqual(gate.denied_reason, "budget_exhausted")

    def test_gate_denies_when_cloud_is_busy_and_refunds_the_budget(self):
        budget = Budget(5)
        pacer, _ = self.make_pacer([100.0])
        gate = gw.CloudGate(budget, pacer, max_wait=5)
        self.assertTrue(gate.take())
        self.assertFalse(gate.take())
        self.assertEqual(gate.denied_reason, "cloud_busy")
        self.assertEqual(budget.n, 4)                # only the one real call was charged

    def test_scrape_reports_why_the_cloud_was_skipped(self):
        gate = gw.CloudGate(Budget(5), self.make_pacer([100.0])[0], max_wait=5)
        gate.take()                                   # use the free slot
        out = gw.scrape_with_fallback({"url": "u"}, lambda b: blocked(), lambda b: ok(), gate)
        self.assertEqual(out["_gateway"]["skipped"], "cloud_busy")


if __name__ == "__main__":
    unittest.main()
