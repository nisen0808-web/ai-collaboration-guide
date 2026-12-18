"""Paired dispatch, recovery, privacy and review with no provider connections."""

import json
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

from coordinator import Coordinator, InputError


class PairTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "ledger.db"
        self.adapters = {"claude": Mock(), "grok": Mock()}
        for name, adapter in self.adapters.items():
            adapter.status.return_value = {"configured": True}
            adapter.submit.side_effect = lambda **kw: {"status": "queued", "job_id": kw["task_id"]}
            adapter.poll.return_value = {"status": "succeeded", "output": name + "-answer",
                                         "local_exit_confirmed": True}
        self.c = Coordinator(self.db, self.adapters)

    def send(self, *, wait_for_receipts=False):
        # submit_pair can return a partial snapshot after 0.5 s. Result tests
        # need both mock dispatchers to finish writing their receipts. Each
        # slot is acquired before thread start and released after dispatch.
        slots = ({name: threading.BoundedSemaphore(1) for name in self.adapters}
                 if wait_for_receipts else None)
        pair = self.c.submit_pair("first-body", "second-body", "batch", True, slots=slots)
        if slots is not None:
            for name, slot in slots.items():
                self.assertTrue(slot.acquire(timeout=5), f"{name} mock dispatch did not finish")
                slot.release()
        return pair

    def read(self, name):
        key = self.c.snapshot("batch")["members"][name]["request_key"]
        return self.c.result(name, key)

    def finish(self, ref):
        return self.c.review_and_finish("batch", "accepted", "rejected", claude_ref=ref)

    def test_validate_both_before_reserving(self):
        for invalid in ("", " ", "\ud800", "汉" * 33334):
            with self.assertRaises(InputError):
                self.c.submit_pair("valid", invalid, "batch", True)
        for flag in (False, 1, "true", None):
            with self.assertRaises(InputError):
                self.c.submit_pair("a", "b", "batch", flag)
        self.assertEqual(self.c.get("batch")["status"], "not_found")
        for adapter in self.adapters.values():
            adapter.submit.assert_not_called()

    def test_both_reservations_visible_before_either_dispatch(self):
        seen = []

        def submit(**kwargs):
            with closing(sqlite3.connect(self.db)) as conn:
                seen.append((conn.execute("SELECT count(*) FROM requests").fetchone()[0],
                             conn.execute("SELECT count(*) FROM pair_members").fetchone()[0]))
            return {"status": "queued", "job_id": kwargs["task_id"]}

        for adapter in self.adapters.values():
            adapter.submit.side_effect = submit
        self.send(wait_for_receipts=True)
        self.assertEqual(seen, [(3, 2), (3, 2)])

    def test_parallel_replay_restart_and_single_key_collisions(self):
        with ThreadPoolExecutor(max_workers=5) as pool:
            receipts = list(pool.map(lambda _: self.send(), range(5)))
        self.assertEqual(sum(not x["replayed"] for x in receipts), 1)
        self.c = Coordinator(self.db, self.adapters)
        replay = self.send()
        self.assertTrue(replay["replayed"])
        with self.assertRaises(InputError):
            self.c.submit_pair("first-body", "changed", "batch", True)
        with self.assertRaises(InputError):
            self.c.submit("claude", "first-body", "batch")
        key = replay["members"]["claude"]["request_key"]
        self.assertTrue(self.c.submit("claude", "first-body", key)["replayed"])
        with self.assertRaises(InputError):
            self.c.submit_pair("a", "b", key, True)
        for adapter in self.adapters.values():
            adapter.submit.assert_called_once()

    def test_interrupted_after_commit_does_not_start_on_reopen(self):
        with patch.object(self.c, "_start_pair", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.send()
        self.c = Coordinator(self.db, self.adapters)
        replay = self.send()
        for name, item in replay["members"].items():
            self.assertEqual(item["status"], "submission_uncertain")
            self.adapters[name].submit.assert_not_called()

    def test_saturated_or_unavailable_provider_leaves_other_usable(self):
        slots = {"claude": threading.BoundedSemaphore(0), "grok": threading.BoundedSemaphore(1)}
        pair = self.c.submit_pair("a", "b", "batch", True, slots=slots)
        self.assertEqual(pair["members"]["claude"]["reason"], "provider_busy")
        self.adapters["claude"].submit.assert_not_called()
        result = self.read("grok")
        self.assertEqual(self.c.review_and_finish("batch", "rejected", "accepted",
                                                 grok_ref=result["review_ref"])["status"], "completed")
        self.c = Coordinator(self.db, {"claude": self.adapters["claude"]})
        other = self.c.submit_pair("a", "b", "another", True)
        self.assertEqual(other["members"]["grok"]["reason"], "adapter_unavailable")
        self.assertEqual(other["members"]["claude"]["status"], "queued")

    def test_blocked_submit_returns_partial_receipts_and_keeps_slot(self):
        release = threading.Event()
        slots = {p: threading.BoundedSemaphore(1) for p in self.adapters}

        def blocked(**kwargs):
            release.wait(8)
            return {"status": "queued", "job_id": "late"}

        self.adapters["claude"].submit.side_effect = blocked
        try:
            pair = self.c.submit_pair("a", "b", "batch", True, slots=slots)
            self.assertEqual(pair["members"]["claude"]["status"], "submission_uncertain")
            self.assertFalse(slots["claude"].acquire(blocking=False))
            self.assertEqual(self.read("grok")["output"], "grok-answer")
        finally:
            release.set()
            self.assertTrue(slots["claude"].acquire(timeout=4))
        self.assertEqual(self.c.snapshot("batch")["members"]["claude"]["status"], "queued")
        self.read("claude")
        self.adapters["claude"].poll.assert_called_once_with("late")

    def test_private_text_not_in_ledger_or_passive_snapshot(self):
        self.adapters["grok"].submit.side_effect = RuntimeError("sensitive-diagnostic")
        self.send(wait_for_receipts=True)
        ref = self.read("claude")["review_ref"]
        for adapter in self.adapters.values():
            adapter.reset_mock()
        with patch.object(self.c, "_connect", side_effect=AssertionError("read/write connection")):
            snap = self.c.snapshot("batch")
            receipt = self.c.get(snap["members"]["claude"]["request_key"])
        self.assertEqual(receipt["status"], "succeeded")
        self.assertEqual(snap["members"]["grok"]["status"], "submission_uncertain")
        for adapter in self.adapters.values():
            self.assertFalse(adapter.mock_calls)
        self.assertNotIn("job_id", snap["members"]["claude"])
        self.assertNotIn(ref, json.dumps([snap, receipt]))
        with closing(sqlite3.connect(self.db)) as conn:
            stored = "\n".join(conn.iterdump())
        for text in ("first-body", "second-body", "claude-answer", "sensitive-diagnostic"):
            self.assertNotIn(text, stored + json.dumps([snap, receipt]))
        with self.assertRaises(InputError):
            self.finish(ref)

    def test_passive_lookups_cannot_write_or_create_a_missing_database(self):
        with self.c._read_db(timeout=2) as conn:
            self.assertEqual(conn.execute("PRAGMA query_only").fetchone()[0], 1)
            with self.assertRaises(sqlite3.OperationalError):
                conn.execute("CREATE TABLE should_fail (id INTEGER)")
        missing = self.db.with_name("missing.db")
        with patch.object(self.c, "path", str(missing)):
            for lookup in (self.c.get, self.c.snapshot):
                with self.assertRaises(sqlite3.OperationalError):
                    lookup("batch")
                self.assertFalse(missing.exists())

    def test_review_requires_latest_result_and_both_decisions_are_atomic(self):
        self.send(wait_for_receipts=True)
        old = self.read("claude")["review_ref"]
        ref = self.read("claude")["review_ref"]
        with self.assertRaises(InputError):
            self.finish(ref)  # Second job still queued.
        other = self.read("grok")["review_ref"]
        for wrong in (None, "f" * 32, old, other):
            with self.assertRaises(InputError):
                self.finish(wrong)
        with self.assertRaises(InputError):
            self.c.review_and_finish("batch", "accepted", "accepted", ref, ref)
        with self.assertRaises(InputError):
            self.c.review_and_finish("batch", "rejected", "rejected")
        self.assertTrue(all(m["decision"] is None for m in self.c.snapshot("batch")["members"].values()))
        self.assertFalse(self.finish(ref)["replayed"])
        self.c = Coordinator(self.db, self.adapters)
        self.assertNotIn("review_ref", self.read("claude"))
        self.assertTrue(self.finish(ref)["replayed"])
        with self.assertRaises(InputError):
            self.c.review_and_finish("batch", "accepted", "accepted", ref, other)
        self.assertEqual(self.send()["status"], "completed")
        for adapter in self.adapters.values():
            adapter.submit.assert_called_once()

    def test_pending_read_blocks_new_acceptance_but_not_completed_replay(self):
        self.send(wait_for_receipts=True)
        self.read("grok")
        ref = self.read("claude")["review_ref"]
        poll = self.adapters["claude"].poll
        for completed in (False, True):
            entered, release = threading.Event(), threading.Event()

            def delayed(job):
                entered.set()
                if not release.wait(10):
                    raise TimeoutError()
                return poll.return_value

            poll.side_effect = delayed
            with ThreadPoolExecutor(max_workers=1) as pool:
                pending = pool.submit(self.read, "claude")
                try:
                    self.assertTrue(entered.wait(5))
                    if completed:
                        self.assertTrue(self.finish(ref)["replayed"])
                    else:
                        with self.assertRaises(InputError):
                            self.finish(ref)
                        self.assertEqual(self.c.snapshot("batch")["status"], "pair_registered")
                finally:
                    release.set()
                result = pending.result(timeout=10)
            if not completed:
                ref = result["review_ref"]
                self.assertFalse(self.finish(ref)["replayed"])

    def test_failed_or_inconsistent_read_invalidates_previous_reference(self):
        self.send(wait_for_receipts=True)
        self.read("grok")
        adapter = self.adapters["claude"]
        good = adapter.poll.return_value
        for bad in ({"status": "running"}, {"status": "succeeded"}, None,
                    {"status": "succeeded", "output": "answer"},
                    {**good, "truncated": True}, {**good, "output": "   "},
                    {**good, "local_exit_confirmed": False}, {**good, "error": "operator_released"}):
            adapter.poll.return_value = good
            ref = self.read("claude")["review_ref"]
            adapter.poll.return_value = bad
            self.assertNotIn("review_ref", self.read("claude"))
            with self.assertRaises(InputError):
                self.finish(ref)

    def test_nonzero_exit_blocks_acceptance_without_blocking_other_member(self):
        self.send(wait_for_receipts=True)
        self.adapters["grok"].poll.return_value["exit_code"] = 1
        good = self.read("claude")  # Older Claude receipts omit the numeric exit code.
        bad = self.read("grok")
        with self.assertRaises(InputError):
            self.c.review_and_finish("batch", "accepted", "accepted",
                                     good["review_ref"], bad.get("review_ref"))
        self.assertNotIn("review_ref", bad)
        self.assertEqual((bad["status"], bad["output_kind"]), ("incomplete", "partial"))
        self.assertEqual(bad["output"], "grok-answer")
        self.assertEqual(self.finish(good["review_ref"])["status"], "completed")
        for adapter in self.adapters.values():
            adapter.submit.assert_called_once()

    def test_conflicting_exit_revokes_only_unspent_refs(self):
        self.send(wait_for_receipts=True)
        self.read("grok")
        receipt = self.adapters["claude"].poll.return_value
        for invalid in (-1, 1, False, True, "0", 0.0, None):
            with self.subTest(invalid=invalid):
                receipt["exit_code"] = 0
                ref = self.read("claude")["review_ref"]
                receipt["exit_code"] = invalid
                self.assertNotIn("review_ref", self.read("claude"))
                with self.assertRaises(InputError):
                    self.finish(ref)
        receipt["exit_code"] = 0
        accepted = self.read("claude")["review_ref"]
        self.assertFalse(self.finish(accepted)["replayed"])
        receipt["exit_code"] = 1
        self.assertNotIn("review_ref", self.read("claude"))
        self.assertTrue(self.finish(accepted)["replayed"])

    def test_observed_limit_and_truncated_output_cannot_be_accepted(self):
        self.send(wait_for_receipts=True)
        self.adapters["claude"].poll.return_value = {"status": "rate_limited", "error": "quota_exceeded"}
        self.adapters["grok"].poll.return_value.update(truncated=True)
        claude = self.read("claude")
        grok = self.read("grok")
        self.assertEqual(claude["error"], "quota_exceeded")
        self.assertEqual(grok["output_kind"], "partial")
        for reply in (claude, grok):
            self.assertNotIn("review_ref", reply)
        for adapter in self.adapters.values():
            adapter.submit.assert_called_once()
            adapter.poll.assert_called_once()
        with self.assertRaises(InputError):
            self.finish("a" * 32)

    def test_one_failure_preserved_after_partial_content_acceptance(self):
        self.send(wait_for_receipts=True)
        self.adapters["grok"].poll.return_value = {"status": "timed_out"}
        self.read("grok")
        success = self.read("claude")
        self.assertFalse(success["quality_verification"]["verified"])
        self.assertEqual(self.finish(success["review_ref"])["scope"], "content_only")
        member = self.c.snapshot("batch")["members"]["grok"]
        self.assertEqual((member["status"], member["decision"]), ("timed_out", "rejected"))

    def test_claude_incomplete_content_never_gets_a_review_reference(self):
        for n, (extra, expected) in enumerate((
                ({"output": " "}, "incomplete"), ({"truncated": True}, "incomplete"),
                ({"content_status": "refused"}, "refused"), ({"content_status": "incomplete"}, "incomplete"))):
            pair = self.c.submit_pair("left", "right", f"batch-{n}", True)
            self.adapters["claude"].poll.return_value = {
                "status": "succeeded", "output": "part", "local_exit_confirmed": True, **extra}
            key = pair["members"]["claude"]["request_key"]
            reply = self.c.result("claude", key)
            self.assertEqual(reply["status"], expected)
            self.assertEqual(reply["output_kind"], "partial")
            self.assertNotIn("review_ref", reply)
            self.assertEqual(self.c.get(key)["status"], expected)
