"""Offline tests with synthetic provider adapters and throwaway ledgers."""
from concurrent.futures import ThreadPoolExecutor, TimeoutError
import threading
import unittest
from unittest.mock import patch

import mcp_stdio as transport
import test_pairs
from coordinator import InputError
from test_resume import QUALITY


class ReadTests(unittest.TestCase):
    setUp = test_pairs.PairTests.setUp

    def pair(self, **options):
        args = dict(request_key="pair", independent=True, claude_task="a", grok_task="b")
        return transport._tool_call(self.c, "collab_submit_pair", {**args, **options})

    def batch(self, keys, **options):
        return transport._tool_call(self.c, "collab_result",
                                    {"provider": "grok", "request_keys": keys, **options})

    def test_first_ready_validated_before_dispatch(self):
        for opts in ({"first_ready": True}, {"first_ready": True, "collect_seconds": 0},
                     {"first_ready": 1, "collect_seconds": 1}, {"first_ready": "true", "collect_seconds": 1}):
            with self.assertRaises(InputError):
                self.pair(**opts)
        for adapter in self.adapters.values():
            adapter.submit.assert_not_called()
        self.assertNotIn("early_results", self.pair(first_ready=False))

    def _wait_for_answer(self, matched):
        gate, started, checked = threading.Event(), threading.Event(), threading.Event()
        workers = []
        evidence = QUALITY if matched else {}

        def slow(job):
            workers.append(threading.current_thread())
            started.set()
            gate.wait(10)
            return self.adapters["claude"].poll.return_value

        def fast(job):
            if not started.wait(2):
                raise TimeoutError
            return dict(self.adapters["grok"].poll.return_value, job_id=job, truncated=False,
                        quality_verification=evidence)

        verify = transport._ready_answer

        def inspect(reply):
            result = verify(reply)
            checked.set()
            return result

        self.adapters["claude"].poll.side_effect = slow
        self.adapters["grok"].poll.side_effect = fast
        events = [{"provider": p} for p in self.adapters]
        with patch.object(self.c, "wait", return_value={"events": events}), \
                patch.object(transport, "_READ_BUDGET", 6), \
                patch.object(transport, "_ready_answer", inspect), ThreadPoolExecutor(1) as pool:
            future = pool.submit(self.pair, collect_seconds=2, first_ready=True)
            try:
                self.assertTrue(checked.wait(3))
                if matched:
                    reply = future.result(timeout=2)
                    self.assertEqual(list(reply["early_results"]), ["grok"])
                    self.assertEqual(reply["follow_original_only"], ["claude"])
                    self.assertEqual(reply["ready_for_review"], ["grok"])
                else:
                    with self.assertRaises(TimeoutError):
                        future.result(timeout=.1)
            finally:
                gate.set()
                for worker in workers:
                    worker.join(3)
                    self.assertFalse(worker.is_alive())
            if not matched:
                self.assertEqual(set(future.result(timeout=2)["early_results"]), set(self.adapters))
        replay = self.pair(collect_seconds=1, first_ready=True)
        self.assertTrue(replay["replayed"])
        self.assertNotIn("early_results", replay)
        for name, adapter in self.adapters.items():
            adapter.submit.assert_called_once()
            adapter.poll.assert_called_once()
            self.assertEqual(replay["members"][name]["status"], "succeeded")
            self.assertIsNone(replay["members"][name]["decision"])

    def test_only_first_matched_client_result_wakes_waiter(self):
        self._wait_for_answer(True)

    def test_review_ref_without_matched_client_evidence_does_not_wake_waiter(self):
        self._wait_for_answer(False)

    def test_validate_entire_batch_before_polling_any_member(self):
        self.c.submit("grok", "task", "a")
        self.c.submit("claude", "task", "b")
        self.c.submit("grok", "task", "ordered", assignment=dict(
            providers=["grok", "claude"], sequence="grok_first", tier="team", lead="codex"))
        member = self.pair()["members"]["grok"]["request_key"]
        for keys in ([], "a", ["a", "a"], ["a", "b"], ["a", "missing"], ["a", "ordered"],
                     ["a", member], ["a", ""], ["a", {}], ["a", "b", "c", "d"]):
            with self.subTest(keys=keys), self.assertRaises(InputError):
                self.batch(keys)
        with self.assertRaises(InputError):
            self.batch(["a"], request_key="a")
        with self.assertRaises(InputError):
            self.batch(["a"], provider="auto")
        for adapter in self.adapters.values():
            adapter.poll.assert_not_called()
        self.assertEqual(transport._tool_call(self.c, "collab_result",
                         {"request_key": "a", "provider": "grok"})["output"], "grok-answer")

    def test_mail_and_ambiguous_jobs_rejected(self):
        for key in ("a", "b", "mail"):
            self.c.submit("grok", "task", key)
        with self.c._db() as db:
            db.execute("CREATE TABLE mail_turns(client_key TEXT PRIMARY KEY)")
            db.execute("INSERT INTO mail_turns VALUES ('mail')")
            db.execute("UPDATE requests SET job_id='collision' WHERE request_key IN ('a','b')")
        for key in ("a", "mail"):
            with self.assertRaises(InputError):
                self.batch([key])
        self.adapters["grok"].poll.assert_not_called()

    def test_same_provider_parallel_reads_are_bounded_and_maintain_input_order(self):
        keys = ["c", "a", "b"]
        expected = {k: self.c.submit("grok", "task", k)["job_id"] for k in keys}
        active, seen, peak = set(), [], []
        barrier, lock = threading.Barrier(2, timeout=3), threading.Lock()

        def read(job):
            with lock:
                active.add(job)
                seen.append(job)
                peak.append(len(active))
                rendezvous = len(seen) <= 2
            if rendezvous:
                barrier.wait()
            with lock:
                active.remove(job)
            return dict(status="succeeded", output=job, local_exit_confirmed=True, job_id=job)

        self.adapters["grok"].poll.side_effect = read
        with patch.object(transport, "_READ_BUDGET", 5):
            reply = self.batch(keys)
        self.assertEqual(list(reply["results"]), keys)
        self.assertEqual({k: v["output"] for k, v in reply["results"].items()}, expected)
        self.assertEqual(max(peak), 2)
        self.assertCountEqual(seen, expected.values())
        self.assertEqual(reply["follow_original_only"], [])
        self.assertFalse(reply["resubmit"])
        self.assertEqual(self.adapters["grok"].submit.call_count, 3)
        self.adapters["claude"].poll.assert_not_called()

    def test_late_original_read_not_duplicated_and_no_wrong_body(self):
        slow = self.c.submit("grok", "task", "slow")["job_id"]
        self.c.submit("grok", "task", "wrong")
        active = self.c.submit("grok", "task", "active")["job_id"]
        release, started = threading.Event(), threading.Event()
        workers = []

        def read(job):
            if job == slow:
                workers.append(threading.current_thread())
                started.set()
                release.wait(6)
                return self.adapters["grok"].poll.return_value
            if job == active:
                return dict(status="running", job_id=job)
            return dict(status="succeeded", output="wrong-body", job_id=slow)

        self.adapters["grok"].poll.side_effect = read
        try:
            reply = self.batch(["slow", "wrong"])
            self.assertTrue(started.is_set())
            self.assertNotIn("wrong-body", str(reply))
            self.assertEqual(reply["follow_original_only"], ["slow", "wrong"])
            follow = self.batch(["slow", "active"])
            self.assertEqual(follow["pending_reads"], ["slow"])
            self.assertEqual(follow["follow_original_only"], ["slow", "active"])
            self.assertFalse(follow["resubmit"])
            self.assertEqual(list(follow["results"]), ["active"])
            self.assertEqual(self.adapters["grok"].poll.call_count, 3)
        finally:
            release.set()
            for worker in workers:
                worker.join(3)
                self.assertFalse(worker.is_alive())
        self.assertEqual(self.c.get("slow")["status"], "succeeded")
        with self.c._read_db(timeout=1) as db:
            self.assertIsNone(db.execute("SELECT 1 FROM result_reads WHERE request_key='slow'").fetchone())
        self.assertEqual(sum(c.args[0] == slow for c in self.adapters["grok"].poll.call_args_list), 1)
        self.assertEqual(self.adapters["grok"].submit.call_count, 3)

    def test_simultaneous_batches_join_before_read_receipt_and_ignore_missing_status(self):
        self.c.submit("grok", "task", "x")
        started, release = threading.Event(), threading.Event()
        original = self.c.result

        def pause(*args):
            started.set()
            release.wait(6)
            return original(*args)

        with patch.object(self.c, "result", side_effect=pause) as reader, \
                patch.object(transport, "_READ_BUDGET", 5), ThreadPoolExecutor(1) as pool:
            first = pool.submit(self.batch, ["x"])
            try:
                self.assertTrue(started.wait(2))
                self.assertEqual(self.batch(["x"])["follow_original_only"], ["x"])
                self.assertEqual(reader.call_count, 1)
            finally:
                release.set()
            result = first.result(timeout=3)["results"]["x"]
        del result["status"]
        with patch.object(self.c, "result", return_value=result):
            self.assertEqual(self.batch(["x"])["follow_original_only"], ["x"])
        self.adapters["grok"].submit.assert_called_once()

    def test_existing_claim_is_distinct_from_completed_read(self):
        self.c.submit("grok", "task", "x")
        with self.c._db() as db:
            db.execute("INSERT INTO result_reads VALUES ('x','unresolved')")
        waiting = self.batch(["x"])
        # The diagnostic is a subset of the keys to follow, not an extra action.
        self.assertEqual(waiting["pending_reads"], ["x"])
        self.assertEqual(waiting["follow_original_only"], ["x"])
        self.assertIs(waiting["resubmit"], False)
        self.assertEqual(waiting["results"], {})
        self.adapters["grok"].poll.assert_not_called()
        with self.c._db() as db:
            db.execute("DELETE FROM result_reads WHERE request_key='x' AND token='unresolved'")
        for _ in range(2):
            read = self.batch(["x"])
            self.assertEqual(read["pending_reads"], [])
            self.assertEqual(read["results"]["x"]["output"], "grok-answer")
        self.adapters["grok"].submit.assert_called_once()
