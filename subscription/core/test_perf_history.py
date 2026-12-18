"""Offline tests of scoped planning and transaction-bound measurements."""
import json
import sqlite3
import unittest
from unittest.mock import patch

import collab_perf as perf
import mcp_stdio as transport
from coordinator import InputError
from test_pairs import PairTests as _Fixture


class Preview(unittest.TestCase):
    def setUp(self):
        self.units = [
            dict(id="always", text="constant", mandatory=True),
            dict(id="context", text="definitions"),
            dict(id="a", text="old", requires=["context"]),
            dict(id="b", text="reaction", requires=["a"]),
            dict(id="other", text="separate"),
        ]
        self.args = dict(scope="one", units=self.units)
        self.args.update(baseline=perf.review_pack(self.args)["manifest"],
                         accepted_same_scope=True, self_contained=True)

    def test_verified_delta_and_required_context(self):
        self.assertEqual(perf.review_pack(self.args)["mode"], "unchanged")
        self.units[2]["text"] = "new"
        out = transport._tool_call(None, "collab_status", {"review_pack": self.args})["review"]
        self.assertEqual(out["mode"], "incremental")
        self.assertEqual([u["id"] for u in out["units"]], ["always", "context", "a", "b"])
        self.assertFalse(out["dispatched"])

    def test_require_fresh_baseline_after_boundary_change(self):
        for key, value in (("scope", "two"), ("baseline", {}), ("accepted_same_scope", False),
                           ("self_contained", False), ("units", self.units[:-1])):
            self.assertEqual(perf.review_pack({**self.args, key: value})["mode"], "full")
        self.units[0]["mandatory"] = False
        self.assertEqual(perf.review_pack(self.args)["mode"], "full")

    def test_only_exact_duplicates(self):
        body = "alpha " * 60
        units = [dict(id=str(i), text=text) for i, text in enumerate([body, body, body.rstrip()])]
        out = perf.review_pack(dict(scope="s", units=units))["units"]
        self.assertEqual(out[1]["same_text_as"], "0")
        self.assertEqual(out[2]["text"], body.rstrip())
        self.assertEqual(units[1]["text"], body)

    def test_invalid_units_fail_without_calls(self):
        for unit in [dict(id="a", text="duplicate"), dict(id="z", text="new", requires=["missing"]),
                     dict(id="x", text="x" * 100001), dict(id="a", text=" ", mandatory=1)]:
            with self.assertRaises(InputError):
                transport._tool_call(None, "collab_status", dict(review_pack={"scope":"a","units":self.units+[unit]}))


class History(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("BEGIN")

    def test_pruning_and_no_plaintext(self):
        with patch.object(perf, "_ms", return_value=0):
            perf.mark(self.db, "grok", "sensitive-id", "start", task="sensitive-task")
            self.assertNotIn("sensitive", " ".join(self.db.iterdump()))
        self.assertFalse(perf.history(self.db, 30)["providers"])
        perf.mark(self.db, "claude", "other", "start", task="test")
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM collab_timing_v1").fetchone()[0], 1)

    def test_recovery_keeps_first_time_and_verified_usage_once(self):
        with patch.object(perf, "_ms", side_effect=[100, 110, 120, 130, 140, 150, 160]):
            emit = lambda *a, **kw: perf.mark(self.db, "grok", "same", *a, **kw)
            emit("start", task="check")
            emit("finish", outcome="returned")
            emit("finish", outcome="returned", usage={"output_tokens":3})
            emit("review")
            emit("review")
            emit("finish", outcome="returned", usage={"output_tokens":300})
            report = perf.history(self.db, 1)["providers"]["grok"]
        self.assertEqual((report["median_observed_ms"],report["median_to_review_ms"]), (10,20))
        self.assertEqual(report["reported_tokens"]["output_tokens"], 3)
        self.assertIsNone(report["reported_tokens"]["total_tokens"])
        self.assertEqual(report["reported_samples"]["input_tokens"], 0)

    def test_sample_floor_and_capacity(self):
        for i in range(3):
            self.assertFalse(perf.timings(self.db, "check"))
            perf.mark(self.db, "grok", str(i), "start", task="check")
            perf.mark(self.db, "grok", str(i), "finish", outcome="returned")
        self.assertIn("grok", perf.timings(self.db, "check"))
        self.assertFalse(perf.timings(self.db, "writing"))
        ready = {"claude":{"ready":True}, "grok":{"ready":True}}
        recent = {"claude":120,"grok":40}
        self.assertEqual(perf.schedule(ready, "check", recent)["check_order"][0], "grok")
        ready["grok"]["local_active"] = 1
        self.assertEqual(perf.schedule(ready, "check", recent)["check_order"][0], "claude")
        ready["grok"]["local_limit"] = 1
        self.assertEqual(perf.schedule(ready, "check", recent)["check_order"], ["claude"])

    def test_malformed_or_conflicting_usage(self):
        for counts in ({"total_tokens":0,"input_tokens":1},{"input_tokens":True},{"output_tokens":-1}):
            self.assertFalse(perf.clean_usage(counts))
        self.assertEqual(perf.clean_usage({"model":"example","output_tokens":1}), {"output_tokens":1})


class MeasurePair(unittest.TestCase):
    setUp = _Fixture.setUp
    send = _Fixture.send
    read = _Fixture.read

    def history(self):
        return transport._tool_call(self.c, "collab_status", dict(performance_only=True,history_days=7))["history"]

    def test_new_connection_and_replay_no_double_count(self):
        self.send(wait_for_receipts=True)
        self.send()
        client = self.adapters["grok"]
        client.poll.side_effect = lambda jid: dict(status="succeeded",output="reply", job_id=jid,
                                                    local_exit_confirmed=True,token_usage={"input_tokens":11})
        for _ in range(2):
            self.assertEqual(self.read("grok")["token_usage"]["input_tokens"],11)
        with patch.object(self.c, "status", side_effect=AssertionError):
            report = self.history()
        self.assertNotIn("batch",json.dumps(report))
        for p in perf.PROVIDERS:
            self.assertEqual(report["providers"][p]["reservations"],1)
        self.assertEqual(report["providers"]["grok"]["reported_tokens"]["input_tokens"],11)
        self.assertEqual(report["providers"]["claude"]["unresolved"],1)

    def test_unbound_usage_ignored(self):
        self.send(wait_for_receipts=True)
        self.adapters["claude"].poll.return_value["token_usage"] = {"input_tokens":20}
        self.assertNotIn("token_usage", self.read("claude"))
        self.assertIsNone(self.history()["providers"]["claude"]["reported_tokens"]["input_tokens"])

    def test_unavailable_peer_no_long_wait(self):
        self.adapters["claude"].status.return_value = {"ready":False}
        with patch.object(self.c, "wait", return_value={"events":[]}) as wait:
            reply = transport._tool_call(self.c,"collab_submit_pair",dict(claude_task="a",grok_task="b",
                independent=True,request_key="pair",collect_seconds=30))
            wait.assert_called_once_with("pair",seconds=0)
        self.assertEqual(reply["collection"],"peer_unavailable")
        self.assertEqual(reply["follow_original_only"],["grok"])
        self.assertEqual(self.history()["providers"]["claude"]["outcomes"]["not_submitted"],1)
        self.adapters["claude"].submit.assert_not_called()
        self.adapters["grok"].submit.assert_called_once()

    def test_status_scope_and_invalid_windows(self):
        r = transport._tool_call(self.c,"collab_status",dict(work_kind="check",scope="grok"))
        self.assertEqual(r["schedule"]["check_order"],["grok"])
        self.adapters["claude"].status.assert_not_called()
        for n in (0,31,True,"1",None):
            with self.assertRaises(InputError):
                transport._tool_call(self.c,"collab_status",dict(performance_only=True,history_days=n))


del _Fixture
