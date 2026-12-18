"""No provider connections. Real coordination, simultaneous reads, replay and eligibility."""
import threading
import unittest
from unittest.mock import patch
import test_pairs
import mcp_stdio as transport
from coordinator import InputError


class AutoCheck(unittest.TestCase):
    setUp = test_pairs.PairTests.setUp

    def request(self, **kw):
        args = dict(provider="auto", eligible_providers=["claude", "grok"],
                    task="Check 12 + 17 = 29", request_key="routing-test")
        return transport._tool_call(self.c, "collab_submit", {**args, **kw})

    def test_auto_uses_capacity_and_pins_original(self):
        self.adapters["claude"].status.return_value = {"local_active": 1, "local_limit": 1}
        self.adapters["grok"].status.return_value = {"local_available_slots": 1}
        first = self.request()
        self.assertEqual(first["provider"], "grok")
        self.adapters["claude"].status.return_value = {"local_active": 0, "local_limit": 1}
        self.adapters["grok"].status.return_value = {"local_available_slots": 0}
        second = self.request()
        self.assertEqual(second["task_id"], first["task_id"])
        self.adapters["grok"].submit.assert_called_once()
        self.adapters["claude"].submit.assert_not_called()
        self.adapters["claude"].status.assert_called_once()
        with self.assertRaises(InputError):
            self.request(task="Check 10+1")

    def test_no_permission_no_capacity_or_non_interchangeable(self):
        for args in ({"eligible_providers": ["grok"]}, {"after_key": "x"}, {"task": "Check Grok"},
                     {"task": "Check https://example.org"}, {"task": "检查并写推文"},
                     {"provider": "claude"}, {"assignment": {}}, {}):
            with self.assertRaises(InputError):
                self.request(**args)
        self.assertEqual(self.c.get("routing-test")["status"], "not_found")
        for client in self.adapters.values():
            client.submit.assert_not_called()

    def pair(self):
        return self.c.submit_pair("check a", "check b", "p", True)

    def collect(self, receipt):
        events = [{"provider": p} for p in self.adapters]
        with patch.object(self.c, "wait", return_value={"events": events}):
            return transport._collect_first(self.c, "p", receipt, 1)

    def test_parallel_poll_two_originals(self):
        gate = threading.Barrier(2, timeout=4)
        pair = self.pair()
        for client in self.adapters.values():
            def poll(*args, _client=client, **kw):
                gate.wait()
                return _client.poll.return_value
            client.poll.side_effect = poll
        with patch.object(transport, "_READ_BUDGET", 5):
            result = self.collect(pair)
        self.assertEqual(set(result["ready_for_review"]), {"claude", "grok"})
        self.assertEqual(result["follow_original_only"], [])
        self.assertFalse(self.c.snapshot("p")["members"]["grok"]["decision"])

    def test_late_result_does_not_replace_early_peer_or_retry(self):
        pair = self.pair()
        release, done = threading.Event(), threading.Event()
        result = self.c.result
        def slow(p, key):
            if p == "grok":
                return result(p, key)
            try:
                release.wait(5)
                return result(p, key)
            finally:
                done.set()
        try:
            with patch.object(self.c, "result", side_effect=slow):
                early = self.collect(pair)
                self.assertEqual(early["ready_for_review"], ["grok"])
                self.assertEqual(early["follow_original_only"], ["claude"])
                self.assertFalse(done.is_set())
        finally:
            release.set()
            self.assertTrue(done.wait(5))
        self.assertEqual(self.c.snapshot("p")["members"]["claude"]["status"], "succeeded")
        self.assertTrue(self.pair()["replayed"])
        for adapter in self.adapters.values():
            adapter.submit.assert_called_once()

    def test_no_submission_on_untrusted_or_unknown_load(self):
        self.adapters["grok"].status.return_value = {"local_available_slots": 1, "loggedIn": False}
        self.adapters["claude"].status.return_value = {"ready": True}
        with self.assertRaises(InputError):
            self.request()
        for adapter in self.adapters.values():
            adapter.submit.assert_not_called()
