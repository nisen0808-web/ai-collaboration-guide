"""Offline collection from the original pair. No provider or account access."""
import json
import unittest
from unittest.mock import patch
from test_pairs import PairTests as _Fixture
import coordinator
import mcp_stdio as transport
from coordinator import InputError


class FirstCompletion(unittest.TestCase):
    setUp = _Fixture.setUp

    def send(self, **kw):
        args = dict(claude_task="left", grok_task="right", request_key="pair", independent=True)
        return transport._tool_call(self.c, "collab_submit_pair", {**args, **kw})

    def test_early_result_and_replay_without_polling_peer(self):
        with patch.object(self.c, "wait", return_value={"events": [{"provider": "grok"}]}) as wait:
            first = self.send(collect_seconds=2)
            self.assertEqual(first["early_results"]["grok"]["output"], "grok-answer")
            self.assertNotIn("claude", first["early_results"])
            self.assertIsNone(first["members"]["grok"]["decision"])
            self.assertTrue(self.send(collect_seconds=1)["replayed"])
            wait.assert_called_once_with("pair", seconds=2)
        self.adapters["grok"].poll.assert_called_once()
        self.adapters["claude"].poll.assert_not_called()
        for client in self.adapters.values():
            client.submit.assert_called_once()

    def test_actual_completion_store_via_mcp(self):
        from coordinator import completion

        def submit(**kw):
            self.assertTrue(completion.worker_done("grok", self.db.parent, kw["task_id"], "succeeded"))
            return {"status": "queued", "job_id": kw["task_id"]}

        self.adapters["grok"].submit.side_effect = submit
        args = dict(claude_task="left", grok_task="right", request_key="live-store",
                    independent=True, collect_seconds=1)
        call = dict(jsonrpc="2.0", method="tools/call", id=1,
                    params=dict(name="collab_submit_pair", arguments=args))
        result = transport.handle(self.c, call)["result"]["structuredContent"]
        self.assertEqual(result["collection"], "received", result)
        self.assertEqual(set(result["early_results"]), {"grok"})
        self.assertEqual(result["early_results"]["grok"]["output"], "grok-answer")
        self.adapters["claude"].poll.assert_not_called()
        self.assertIsNone(self.c.snapshot("live-store")["members"]["grok"]["decision"])

    def test_timeout_keeps_receipt(self):
        with patch.object(self.c, "wait", return_value={"events": [], "timed_out": True}):
            r = self.send(collect_seconds=1)
        self.assertEqual(r["collection"], "timed_out")
        self.assertEqual(r["members"], self.c.snapshot("pair")["members"])
        for client in self.adapters.values():
            client.poll.assert_not_called()

    def test_missing_signal_never_loses_receipt(self):
        with patch.object(self.c, "wait", side_effect=OSError("sensitive")):
            r = self.send(collect_seconds=1)
        self.assertEqual(r["collection"], "unavailable")
        self.assertNotIn("sensitive", str(r))
        self.assertTrue(self.send()["replayed"])

    def test_wrong_task_suppressed(self):
        with patch.object(self.c, "wait", return_value={"partial_events": [{"provider":"claude"}]}), \
             patch.object(self.c, "result", return_value={"task_id":"foreign", "provider":"claude",
                                                         "job_id":"other", "output":"secret"}):
            self.assertNotIn("secret", str(self.send(collect_seconds=30)))

    def test_validate_before_send(self):
        for invalid in (True, -1, 31, "1", 1.0, None):
            with self.assertRaises(InputError):
                self.send(collect_seconds=invalid)
        for client in self.adapters.values():
            client.submit.assert_not_called()

    def test_statistics_no_probe_or_content(self):
        perf = coordinator._Performance()
        with patch.object(transport, "_PERF", perf), patch.object(coordinator, "_PERF", perf):
            self.send(request_key="sensitive-key", grok_task="sensitive-task")
            with patch.object(self.c, "status", side_effect=AssertionError):
                stats = transport._tool_call(self.c, "collab_status", {"performance_only": True})["performance"]
                self.assertEqual(stats["groups"]["dispatch"]["calls"], 1)
                self.assertIsNone(stats["provider_tokens"])
                self.assertEqual(stats["adapter_calls"]["claude"]["task_bytes"], len("left"))
                self.assertEqual(stats["adapter_calls"]["grok"]["attempts"], 1)
                self.assertNotIn("sensitive", json.dumps(stats))
                with self.assertRaises(InputError):
                    transport._tool_call(self.c, "collab_status", {"performance_only":True, "scope":"team"})


del _Fixture
