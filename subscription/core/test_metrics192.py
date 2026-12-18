"""Synthetic SQLite counters only. No client, account, or persistent ledger."""
import importlib.util
import json
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch


source = Path(__file__).with_name("collab_perf.py")
if not source.is_file():
    source = source.parent.parent / "candidate" / "collab_perf.py"
spec = importlib.util.spec_from_file_location("metrics_fixture", source)
perf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(perf)


class Metrics(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("BEGIN")
        self.clock = self.enterContext(patch.object(perf, "_ms", return_value=40 * perf.DAY))
        self.states = {p: dict(ready=True, available_slots=1) for p in perf.PROVIDERS}

    def sample(self, ident, provider="grok", task="check private", context="private notes",
               reads=1, duration=1000, tokens=256, result="returned"):
        self.clock.return_value += 1
        perf.mark(self.db, provider, ident, "start", task=task, context=context)
        for _ in range(reads):
            perf.mark(self.db, provider, ident, "read")
        self.clock.return_value += duration
        if result:
            perf.mark(self.db, provider, ident, "finish", outcome=result, output="private result",
                      usage={"total_tokens": tokens} if tokens is not None else {})
        return perf.warnings(self.db, provider, ident)

    def schedule(self):
        return perf.schedule(self.states, "check", perf.timings(self.db, "check"))

    def test_warning_thresholds_and_replay(self):
        for index in range(3):
            self.assertEqual(self.sample(str(index)), [])
        original = "private-id"
        self.assertEqual(self.sample(original, duration=2000, reads=5, tokens=384), list(perf._FLAGS))
        first = perf.history(self.db, 1)["providers"]["grok"]
        self.assertEqual(first["warnings"], list(perf._FLAGS))
        self.assertEqual(first["reads"], dict(total=8, samples=4, median=1, p95=5))
        perf.mark(self.db, "grok", original, "read")
        perf.mark(self.db, "grok", original, "finish", outcome="returned", usage={"total_tokens": 7})
        self.assertEqual(first, perf.history(self.db, 1)["providers"]["grok"])
        self.assertNotIn("private", json.dumps(first) + " ".join(self.db.iterdump()))
        self.assertNotIn(perf._stamp("grok", original), json.dumps(first))
        self.assertEqual(perf.warnings(self.db, "claude", original), [])
        self.clock.return_value += 31 * perf.DAY
        self.sample("fresh")
        self.assertEqual(perf.warnings(self.db, "grok", original), [])
        self.assertEqual(self.db.execute("SELECT count(*) FROM collab_reads_v1").fetchone()[0], 1)

    def test_no_inference_from_sparse_missing_or_noncomparable_measurements(self):
        for i in range(3):
            for label, kwargs in (
                ("peer", dict(provider="claude")), ("unknown", dict(context=None)),
                ("other", dict(task="research")), ("large", dict(context="z" * 999)),
                ("partial", dict(reads=0, tokens=None)), ("failed", dict(result="failed")),
            ):
                self.sample(label+str(i), **kwargs)
        self.assertEqual(self.sample("slow", duration=2000, reads=20, tokens=2000), ["slowdown"])
        self.clock.return_value += 8 * perf.DAY
        self.assertEqual(self.sample("expired", duration=5000, reads=60, tokens=5000), [])
        self.assertEqual(self.sample("large", duration=9000, reads=100, tokens=9000), [])

    def test_no_warning_below_absolute_floor_or_on_nonreturn(self):
        for i in range(3):
            self.sample(str(i), duration=1, tokens=1)
        self.assertEqual(self.sample("small", duration=999, reads=4, tokens=128), [])
        for result in ("limited", "failed", "not_submitted", None):
            self.assertEqual(self.sample(str(result), result=result, duration=10000, reads=8, tokens=9000), [])
        self.assertEqual(self.sample("late", tokens=None), [])
        perf.mark(self.db, "grok", "late", "finish", outcome="returned", usage={"total_tokens": 1000})
        self.assertEqual(perf.warnings(self.db, "grok", "late"), ["token_regression"])

    def test_components_compared_only_with_same_counter_never_summed(self):
        for i in range(5):
            ident = str(i)
            self.sample(ident, "claude", tokens=None)
            key = "input_tokens" if i == 3 else "output_tokens"
            perf.mark(self.db, "claude", ident, "finish", outcome="returned",
                      usage={key: 100 if i < 3 else 3000})
        self.assertEqual(perf.warnings(self.db, "claude", "3"), [])
        self.assertEqual(perf.warnings(self.db, "claude", "4"), ["token_regression"])
        counters = perf.history(self.db, 1)["providers"]["claude"]["reported_tokens"]
        self.assertIsNone(counters["total_tokens"])
        self.assertEqual(counters["output_tokens"], 3300)

    def test_reliability_is_bounded_recent_and_scoped(self):
        for i in range(3):
            self.sample(str(i), "grok", duration=950)
            self.sample(str(i), "claude", duration=1000)
        for result in ("failed", "limited"):
            self.sample(result, result=result, task="research")
            self.sample(result+"-pending", result=None)
            self.sample(result+"-unsubmitted", result="not_submitted")
        self.assertEqual(self.schedule()["check_order"][0], "grok")
        for i in range(20):
            self.sample("limited"+str(i), result="limited")
        self.assertEqual(self.schedule()["check_order"][0], "claude")
        self.assertNotIn("penalties", json.dumps(self.schedule()))
        self.assertEqual(perf.estimate(self.db, "grok", "check"), 950)
        for i in range(20):
            self.sample("ok"+str(i), duration=950)
        self.assertEqual(self.schedule()["check_order"][0], "grok")
        self.clock.return_value += 8 * perf.DAY
        self.assertFalse(self.schedule()["used_history"])

    def test_slots_cannot_override_unavailable_or_missing_members(self):
        for i in range(3):
            for p in perf.PROVIDERS:
                self.sample(str(i), p)
        self.states["grok"].update(available_slots=3, inflight_count=1)
        self.assertEqual(self.schedule()["check_order"][0], "grok")
        for changes in (dict(ok=False), dict(ready=False), dict(local_available_slots=0),
                        dict(local_active=1, local_limit=1), dict(available_slots=-1),
                        dict(available_slots=True), dict(loggedIn=False)):
            self.states["grok"] = dict({"available_slots": 5}, **changes)
            self.assertEqual(self.schedule()["check_order"], ["claude"])
        del self.states["grok"]
        self.states["unexpected"] = {"available_slots": 9}
        self.assertEqual(self.schedule()["check_order"], ["claude"])
        self.assertFalse(self.schedule()["dispatched"])

    def test_sql_counter_chunks_keep_exact_totals_and_rank(self):
        self.sample("create", "claude")
        now = self.clock.return_value
        n = 2051
        self.db.executemany("""INSERT INTO collab_timing_v1
            (stamp,provider,kind,started,finished,outcome,task_bytes,input_tokens)
            VALUES (?,'grok','check',?,?,'returned',12,?)""",
            ((str(i), now-i, now, perf._LIMIT) for i in range(n)))
        self.db.execute("PRAGMA query_only=ON")
        observed = []
        self.db.set_trace_callback(observed.append)
        result = perf.history(self.db, 1)["providers"]["grok"]
        self.assertEqual(len(observed), 2)
        self.assertEqual(result["reported_tokens"]["input_tokens"], perf._LIMIT * n)
        self.assertEqual(result["median_observed_ms"], n//2)
        self.assertEqual(result["phases"]["to_result"]["p95_ms"], (95*n-1)//100)
        self.assertIsNone(result["reads"]["total"])
        self.assertEqual(result["warnings"], [])
        observed.clear()
        self.assertEqual(perf.estimate(self.db, "grok", "check"), 9.5)
        self.assertEqual(len(observed), 1)
        self.assertNotIn("claude", observed[0])
        plan = list(self.db.execute("EXPLAIN QUERY PLAN " + observed[0]))
        self.assertTrue(any("collab_kind_v1" in row[-1] for row in plan), plan)

    def test_legacy_and_missing_storage_are_read_only(self):
        self.assertIsNone(perf.estimate(self.db, "grok", "check"))
        self.assertEqual(perf.warnings(self.db, "grok", "missing"), [])
        self.assertEqual(perf.timings(self.db, "check"), {})
        self.db.execute(perf._SCHEMA)
        self.db.execute(perf._OBSERVATIONS)
        self.db.execute("PRAGMA query_only=ON")
        self.assertEqual(perf.history(self.db, 7)["providers"], {})
        self.assertIsNone(perf.estimate(self.db, "grok", "unrecognized"))
        self.assertEqual(self.db.execute("SELECT count(*) FROM sqlite_master WHERE name='collab_reads_v1'").fetchone()[0], 0)
