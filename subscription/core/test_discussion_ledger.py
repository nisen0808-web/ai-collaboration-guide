"""Offline two-round handoff tests. Only synthetic adapter calls and temporary ledgers."""

import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

import discussion
from coordinator import Coordinator, InputError


TEAM = dict(tier="team", providers=["claude", "grok"], lead="codex", sequence="parallel")
TOPIC = "Compare queues and direct dispatch for a synthetic workload."
ROOT = "discussion-key"
NEXT = discussion.exchange_key(ROOT)


class DiscussionLedgerTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Path(directory.name) / "requests.sqlite3"
        self.adapters = {"claude": Mock(), "grok": Mock()}
        self.slots = {p: threading.BoundedSemaphore(1) for p in self.adapters}
        for p, adapter in self.adapters.items():
            adapter.status.return_value = {"configured": True}
            adapter.submit.side_effect = lambda **kw: {"status": "queued", "job_id": kw["task_id"]}
            adapter.poll.return_value = dict(status="succeeded", output=f"private-note\nPOINT: {p}-idea",
                                             truncated=False, local_exit_confirmed=True)
        self.core = Coordinator(self.db, self.adapters)

    def wait_receipts(self):
        for slot in self.slots.values():
            self.assertTrue(slot.acquire(timeout=5))
            slot.release()

    def send(self, **changes):
        defaults = dict(request_key=ROOT, topic=TOPIC, assignment=TEAM, stage="open", slots=self.slots)
        return self.core.discuss(**{**defaults, **changes})

    def results(self, key=ROOT):
        self.wait_receipts()
        members = self.core.snapshot(key)["members"]
        return {p: self.core.result(p, item["request_key"]) for p, item in members.items()}

    def approvals(self):
        replies = self.results()
        return dict(stage="exchange", approved=True, codex_view="host-idea",
                    claude_point="claude-idea", grok_point="grok-idea",
                    **{p + "_ref": reply["review_ref"] for p, reply in replies.items()})

    def blocked(self, args, code="review_ref_stale"):
        with self.assertRaises(InputError) as raised:
            self.send(**args)
        self.assertEqual(raised.exception.code, code)
        self.assertEqual(self.core.get(NEXT)["status"], "not_found")
        for adapter in self.adapters.values():
            adapter.submit.assert_called_once()

    def test_two_rounds_minimal_disclosure_and_final_review(self):
        first = self.send()
        self.assertEqual((first["request_key"], first["stage"], first["tier"]), (ROOT, "open", 4))
        args = self.approvals()
        self.core = Coordinator(self.db, self.adapters)
        second = self.send(**args)
        self.assertEqual((second["request_key"], second["stage"], second["tier"]), (NEXT, "exchange", 4))
        self.assertTrue(self.send()["replayed"])
        self.assertTrue(self.send(**args)["replayed"])
        self.assertNotIn("review_ref", str(second))
        for item in self.core.snapshot(ROOT)["members"].values():
            self.assertEqual(item["decision"], "accepted")
        answers = self.results(NEXT)
        for name, peer in (("claude", "grok"), ("grok", "claude")):
            first_call, second_call = self.adapters[name].submit.call_args_list
            self.assertIn(TOPIC, first_call.kwargs["task"])
            self.assertNotIn("-idea", first_call.kwargs["task"])
            prompt = second_call.kwargs["task"]
            self.assertIn(peer + "-idea", prompt)
            self.assertIn("host-idea", prompt)
            self.assertNotIn(name + "-idea", prompt)
            self.assertNotIn("private-note", prompt)
            self.assertNotIn("point_available", answers[name])
        for text in [TOPIC, "-idea", "private-note"]:
            self.assertNotIn(text.encode(), self.db.read_bytes())
        refs = {p + "_ref": a["review_ref"] for p, a in answers.items()}
        with self.assertRaises(InputError):
            self.send(request_key=NEXT, **{**args, **refs})
        final = self.core.review_and_finish(NEXT, "accepted", "accepted", **refs)
        self.assertEqual(final["status"], "completed")

    def test_no_extras_and_parallel_team_required(self):
        for options in (dict(assignment=None), dict(assignment={**TEAM, "sequence": "grok_first"}),
                        dict(assignment={**TEAM, "providers": ["grok"]}), dict(stage="third"),
                        dict(approved=True), dict(topic=""), dict(stage="exchange")):
            with self.assertRaises(InputError):
                self.send(**options)
        self.assertEqual(self.core.get(ROOT)["status"], "not_found")
        for adapter in self.adapters.values():
            adapter.submit.assert_not_called()

    def test_no_ordinary_pair_upgrade_even_with_identical_prompts(self):
        task = discussion.opening(TOPIC)
        self.core.submit_pair(task, task, ROOT, True, slots=self.slots, assignment=TEAM)
        args = self.approvals()
        self.blocked({}, "request_key_conflict")
        self.blocked(args)

    def test_requires_both_current_exact_points_same_assignment_topic_and_approval(self):
        self.send()
        args = self.approvals()
        for approval in (1, "true", False, None):
            self.blocked({**args, "approved": approval}, "invalid_discussion")
        self.blocked({**args, "extra": "payload"}, "invalid_discussion")
        for change in (dict(topic="another question"), dict(assignment={**TEAM, "lead": "grok"}),
                       dict(claude_ref=args["grok_ref"]), dict(grok_point="altered-idea")):
            self.blocked({**args, **change})
        newer = self.approvals()
        self.blocked(args)
        self.assertTrue(all(not m["decision"] for m in self.core.snapshot(ROOT)["members"].values()))
        self.assertFalse(self.send(**newer)["replayed"])
        self.wait_receipts()
        for change in ({"codex_view": "changed"}, {"grok_ref": args["grok_ref"]}):
            with self.assertRaises(InputError) as raised:
                self.send(**{**newer, **change})
            self.assertEqual(raised.exception.code, "request_key_conflict")

    def test_unusable_points_do_not_replace_raw_answers_or_permit_exchange(self):
        self.send()
        args = self.approvals()
        for body in ("missing", "POINT: grok-idea\nPOINT: duplicate"):
            self.adapters["grok"].poll.return_value["output"] = body
            replies = self.results()
            self.assertFalse(replies["grok"]["point_available"])
            self.assertTrue(replies["claude"]["point_available"])
            self.assertEqual(replies["grok"]["output"], body)
            self.blocked({**args, **{p + "_ref": a["review_ref"] for p, a in replies.items()}})

    def test_explicit_evidence_conflict_or_pending_stops_transfer(self):
        self.send()
        for quality in ({"client_evidence_status": "mismatch"}, {"client_evidence_status": "pending"},
                        {"client_evidence_status": "matched", "client_effort_matches_requested": False},
                        {"model_usage_matches_requested": False}):
            self.adapters["grok"].poll.return_value["quality_verification"] = quality
            self.blocked(self.approvals())

    def test_read_in_progress_and_conflicting_job_cannot_exchange(self):
        member = self.send()["members"]["claude"]["request_key"]
        args = self.approvals()
        with self.core._db() as conn:
            conn.execute("INSERT INTO result_reads VALUES (?, 'poll')", (member,))
        self.blocked(args)
        with self.core._db() as conn:
            conn.execute("DELETE FROM result_reads")
            conn.execute("UPDATE requests SET job_id=NULL WHERE request_key=?", (member,))
        self.blocked(args)

    def test_failure_to_reserve_rolls_back_both_decisions(self):
        self.send()
        args = self.approvals()
        with patch("coordinator._assigned_text", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.send(**args)
        snapshot = self.core.snapshot(ROOT)
        self.assertEqual(snapshot["status"], "pair_registered")
        self.assertTrue(all(m["decision"] is None for m in snapshot["members"].values()))
        self.assertFalse(self.send(**args)["replayed"])
        self.wait_receipts()

    def test_after_reservation_crash_does_not_resubmit(self):
        self.send()
        args = self.approvals()
        with patch.object(self.core, "_start_pair", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.send(**args)
        self.core = Coordinator(self.db, self.adapters)
        replay = self.send(**args)
        self.assertTrue(replay["replayed"])
        for provider, member in replay["members"].items():
            self.assertEqual(member["status"], "submission_uncertain")
            self.adapters[provider].submit.assert_called_once()

    def test_concurrent_exchange_one_dispatch(self):
        self.send()
        args = self.approvals()
        with ThreadPoolExecutor(max_workers=4) as pool:
            receipts = list(pool.map(lambda _: self.send(**args), range(4)))
        self.assertEqual(sum(not reply["replayed"] for reply in receipts), 1)
        self.wait_receipts()
        for adapter in self.adapters.values():
            self.assertEqual(adapter.submit.call_count, 2)
