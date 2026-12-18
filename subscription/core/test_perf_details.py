"""Synthetic timing and wire-size tests. No provider or real ledger access."""
import json
import sqlite3
import unittest
from unittest.mock import patch

import collab_perf as perf


class Details(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("BEGIN")
        self.clock = self.enterContext(patch.object(perf, "_ms", return_value=40 * perf.DAY))

    def emit(self, stage, *, ms=0, job="id-private", provider="grok", **kwargs):
        self.clock.return_value += ms
        perf.mark(self.db, provider, job, stage, **kwargs)

    def report(self, days=7):
        return perf.history(self.db, days)["providers"]["grok"]

    def sample(self, ident, delay, provider="grok", task="check"):
        self.emit("start", job=ident, provider=provider, task=task)
        self.emit("finish", job=ident, provider=provider, ms=delay, outcome="returned")

    def test_legacy_ledger_stays_read_only_and_has_no_invented_boundaries(self):
        self.db.execute(perf._SCHEMA)
        self.db.execute("""INSERT INTO collab_timing_v1
                           (stamp,provider,kind,started,finished,task_bytes,outcome,input_tokens)
                           VALUES('legacy','grok','general',?,?,11,'returned',2)""",
                        (self.clock.return_value - 15, self.clock.return_value))
        self.db.execute("PRAGMA query_only=ON")
        report = self.report()
        self.assertEqual(report["phases"]["to_result"]["median_ms"], 15)
        self.assertEqual(report["reported_tokens"]["input_tokens"], 2)
        self.assertEqual(report["byte_totals"], dict(task=11, context=None, material=None,
                                                      task_with_context=None, output=None))
        self.assertIsNone(report["phases"]["dispatch"]["median_ms"])
        self.assertFalse(self.db.execute("SELECT 1 FROM sqlite_master WHERE name='collab_observed_v1'").fetchone())

    def test_counts_are_utf8_bytes_not_tokens_and_no_replay_overwrite(self):
        body, reply = "sample · 文件", "📚 响应"
        self.emit("start", task="private", context=body, material_bytes=6)
        self.emit("start", task="duplicate", context="other")
        self.emit("dispatched", ms=4)
        self.emit("dispatched", ms=1)
        self.emit("queued")
        self.emit("running", ms=10)
        self.emit("finish", ms=50, output=reply, outcome="returned", fetch_ms=7)
        self.emit("finish", ms=10, output="ignored", outcome="returned", usage={"input_tokens": 8})
        self.emit("review", ms=10)
        self.emit("review", ms=10)
        self.emit("queued")
        report = self.report()
        self.assertEqual(report["reservations"], 1)
        self.assertEqual(report["byte_totals"], dict(task=7, context=len(body.encode()), material=6,
                                                      task_with_context=len(body.encode())+7,
                                                      output=len(reply.encode())))
        self.assertEqual(set(report["byte_samples"].values()), {1})
        self.assertEqual(report["fetch"], dict(samples=1, median_ms=7, p95_ms=7))
        self.assertEqual(report["reported_tokens"]["input_tokens"], 8)
        self.assertIsNone(report["reported_tokens"]["total_tokens"])
        phases = report["phases"]
        self.assertEqual({k: p["median_ms"] for k, p in phases.items()},
                         dict(dispatch=4, queue=10, to_running=15, after_running=50, to_result=65, review=20))
        self.assertIsNone(report["slowest_observed_phase"])
        dump = " ".join(self.db.iterdump()) + json.dumps(report, ensure_ascii=False)
        for text in ("private", "duplicate", body, reply, "ignored"):
            self.assertNotIn(text, dump)

    def test_partial_observations_skip_missing_phases_and_bad_sizes(self):
        self.emit("start", task="check", context="", material_bytes=True)
        self.emit("running", ms=7)
        self.emit("queued", ms=1)
        self.emit("dispatched", ms=1)
        self.emit("finish", outcome="failed", output="must not count", usage={"input_tokens": 17})
        self.emit("finish", outcome="returned", output="ignored", usage={"input_tokens": 12})
        self.emit("start", task="next", job="b", material_bytes=9999)
        self.emit("queued", job="b")
        report = self.report()
        self.assertEqual(report["unresolved"], 1)
        self.assertEqual(report["phases"]["to_running"]["samples"], 1)
        for key in ("dispatch", "queue", "after_running", "to_result"):
            self.assertIsNone(report["phases"][key]["median_ms"])
        self.assertEqual(report["byte_samples"]["context"], 1)
        self.assertEqual(report["byte_totals"]["context"], 0)
        self.assertEqual(report["byte_totals"]["task_with_context"], 5)
        self.assertIsNone(report["byte_totals"]["material"])
        self.assertIsNone(report["byte_totals"]["output"])
        self.assertIsNone(report["reported_tokens"]["input_tokens"])

    def test_phase_delay_uses_nearest_rank_and_ignores_overlapping_totals(self):
        for i in range(20):
            job = str(i)
            self.emit("start", job=job, task="check")
            self.emit("dispatched", job=job, ms=1)
            self.emit("queued", job=job)
            self.emit("running", job=job, ms=i+10)
            self.emit("finish", job=job, ms=4, outcome="returned")
        report = self.report()
        self.assertEqual(report["phases"]["queue"], dict(samples=20, median_ms=19.5, p95_ms=28))
        self.assertEqual(report["slowest_observed_phase"], "queue")

    def test_old_observations_pruned_and_rollback_is_atomic(self):
        self.emit("start", task="test")
        self.emit("start", job="later", task="next", ms=31 * perf.DAY)
        self.assertEqual(self.report()["reservations"], 1)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM collab_observed_v1").fetchone()[0], 1)
        self.db.rollback()
        self.assertEqual(perf.history(self.db, 1)["providers"], {})
        self.assertFalse(self.db.execute("SELECT 1 FROM sqlite_master WHERE name='collab_observed_v1'").fetchone())

    def test_poll_delay_warmup_backoff_and_original_timeout_policy(self):
        delay = lambda provider, category="check", elapsed=0: perf.poll_delay(self.db, provider, category, elapsed, 0.2)
        self.assertEqual(delay("grok"), 0.2)
        for i in range(2):
            self.sample("slow"+str(i), 12000)
        self.assertEqual(delay("grok"), 0.2)
        self.sample("slow3", 12000)
        self.assertEqual(delay("grok"), 2)
        self.assertEqual(delay("grok", elapsed=12), 0.1)
        self.assertEqual(delay("grok", elapsed=15), 0.2)
        self.assertEqual(delay("grok", category="writing"), 0.2)
        self.assertEqual(delay(None), 0.2)
        for i in range(3):
            self.sample("short"+str(i), 300, provider="claude")
        self.assertEqual(delay(None), 0.1)
        self.assertEqual(delay(None, category=None), 0.1)
        self.assertEqual(perf.poll_delay(self.db, "grok", "check", 0, 0), 0)
        self.assertEqual(perf.poll_delay(self.db, "grok", "check", 0, 0.01), 0.01)
        self.clock.return_value += 8 * perf.DAY
        self.assertEqual(delay("grok"), 0.2)

    def test_cached_estimate_uses_seconds_and_reverts_when_overdue(self):
        self.assertEqual(perf.cadence(12, 0.5), 2)
        self.assertAlmostEqual(perf.cadence(1.5, 0.5), 1.3)
        self.assertEqual(perf.cadence(0, 0.5), 0.1)
        self.assertAlmostEqual(perf.cadence(-0.2, 0.5), 0.3)
        self.assertEqual(perf.cadence(2, 0.01), 0.01)
        for value in (-1, float("nan"), float("inf"), True, None):
            self.assertEqual(perf.cadence(value, 0.5), 0.5)

    def test_scheduling_uses_last_twenty_successes_only(self):
        for i in range(26):
            self.sample(str(i), 10000)
        for i in range(20):
            self.sample("new"+str(i), 1500)
        self.db.execute("PRAGMA query_only=ON")
        self.assertEqual(perf.timings(self.db, "check"), {"grok": 1500})
        self.assertEqual(perf.poll_delay(self.db, "grok", "check", 0, 1), 1.3)
        self.assertEqual(perf.poll_delay(self.db, "unavailable", None, 0, 1), 1)


class ReviewReferences(unittest.TestCase):
    def setUp(self):
        self.units = [
            dict(id="must", text="original", mandatory=True, requires=["source"]),
            dict(id="source", text="background"),
            dict(id="base", text="definition"),
            dict(id="edit", text="draft", requires=["base"]),
            dict(id="next", text="dependent", requires=["edit"]),
            dict(id="other", text="unrelated original • " * 100),
        ]
        self.manifest = perf.review_pack(dict(scope="one", units=self.units))["manifest"]
        self.options = dict(scope="one", baseline=self.manifest, accepted_same_scope=True, self_contained=True)
        self.refs = [dict({k: v for k, v in unit.items() if k != "text"},
                          sha256=self.manifest["units"][unit["id"]]) for unit in self.units]

    def preview(self, **changes):
        return perf.review_pack(dict(self.options, units=self.refs) | changes)

    def incomplete(self, out, missing):
        self.assertEqual(out["mode"], "needs_originals")
        self.assertEqual(out["missing_ids"], missing)
        self.assertEqual(out["units"], [])
        self.assertTrue(out["host_review_required"])
        self.assertFalse(out["dispatched"])
        self.assertNotIn("manifest", out)

    def test_unchanged_and_delta_match_full_text_previews(self):
        self.assertEqual(self.preview()["mode"], "unchanged")
        self.assertEqual(self.preview()["manifest"], self.manifest)
        self.units[3]["text"] = "changed"
        self.refs[3] = self.units[3]
        self.incomplete(self.preview(), ["must", "source", "base", "next"])
        self.refs[:-1] = self.units[:-1]
        self.assertEqual(self.preview(), self.preview(units=self.units))
        self.assertEqual(self.preview()["mode"], "incremental")
        self.assertNotIn("unrelated", json.dumps(self.preview()))
        self.assertLess(len(json.dumps(self.refs)), len(json.dumps(self.units)))

    def test_scope_or_layout_change_requires_all_omitted_text(self):
        ids = [u["id"] for u in self.refs]
        for changes in (dict(scope="two"), dict(accepted_same_scope=False), dict(self_contained=False),
                        dict(baseline=None), dict(baseline={"layout": self.manifest["layout"], "units": {}})):
            with self.subTest(changes=changes):
                self.incomplete(self.preview(**changes), ids)
        self.refs[0]["mandatory"] = False
        self.incomplete(self.preview(), ids)
        self.refs[0]["mandatory"] = True
        self.refs[4]["requires"] = ["source"]
        self.incomplete(self.preview(), ids)

    def test_digest_mismatch_blocks_even_otherwise_unaffected_units(self):
        self.refs[3] = dict(self.units[3], text="changed")
        self.refs[-1]["sha256"] = self.refs[2]["sha256"]
        self.incomplete(self.preview(), ["must", "source", "base", "next", "other"])

    def test_invalid_references_fail_closed(self):
        for unit in (dict(id="other"), dict(self.refs[-1], text="full"),
                     dict(self.refs[-1], text=None), dict(id="other", sha256=False),
                     dict(id="other", sha256="ab"), dict(id="other", sha256="z"*64)):
            self.refs[-1] = unit
            with self.assertRaises(ValueError):
                self.preview()
