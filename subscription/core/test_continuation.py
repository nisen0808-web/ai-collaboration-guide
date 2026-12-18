"""Exercise the public transport against isolated ledgers and deterministic adapters."""

import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock

from coordinator import Coordinator
from mcp_stdio import handle


PAIR = dict(request_key="batch", independent=True, claude_task="left-only", grok_task="right-only")


class ContinuationTests(unittest.TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(tempfile.TemporaryDirectory())) / "ledger"
        self.claude, self.grok = Mock(), Mock()
        self.adapters = {"claude": self.claude, "grok": self.grok}
        for adapter in self.adapters.values():
            adapter.status.return_value = {"configured": True, "ready": None}
            adapter.submit.side_effect = lambda **kw: {"status": "queued", "job_id": kw["task_id"]}
            adapter.poll.return_value = dict(status="succeeded", output="private-output",
                                             local_exit_confirmed=True, truncated=False)
        self.core = Coordinator(self.db, self.adapters)

    def call(self, name, *, rejected=False, **args):
        response = handle(self.core, dict(jsonrpc="2.0", id=1, method="tools/call",
                          params=dict(name="collab_" + name, arguments=args)))["result"]
        self.assertIs(response["isError"], rejected, response)
        result = response["structuredContent"]
        if not rejected:
            self.assertEqual(result, json.loads(response["content"][0]["text"]))
        if "continuation" in result:
            hint = result["continuation"]
            self.assertEqual(hint["host_action"], "continue_independent")
            for secret in ("private", "left-only", "right-only", "batch", "review_ref", "job_id"):
                self.assertNotIn(secret, str(hint))
        return result

    def settled_pair(self):
        self.call("submit_pair", **PAIR)
        for slot in self.core._pair_slots.values():
            # Wait for both permits so a delayed mock cannot outlive its temporary DB.
            for _ in range(2):
                self.assertTrue(slot.acquire(timeout=5))
            for _ in range(2):
                slot.release()
        return self.call("snapshot", request_key="batch")

    def expired(self, key="batch"):
        result = self.call("snapshot", request_key=key, after_expiry=True)
        self.assertFalse(result["refreshed"])
        self.assertFalse(result["resubmit"])
        self.assertTrue(result["continue_independent"])
        self.assertEqual(result["source"], "ledger_only")
        for field in ("private", "job_id", "review_ref", "task_id", "digest", "output", "handoff"):
            self.assertNotIn(field, str(result))
        return result

    def test_expiry_before_reservation_is_not_evidence_of_non_submission(self):
        self.call("submit", provider="grok", task="not the same task", request_key="other")
        self.grok.reset_mock()
        with self.core._read_db(timeout=1) as conn:
            self.assertEqual(self.expired()["status"], "not_found")
            self.assertEqual(self.expired()["status"], "not_found")
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM requests").fetchone()[0], 1)
        for adapter in self.adapters.values():
            self.assertFalse(adapter.mock_calls)

    def test_expiry_single_after_lost_receipt_never_reopens_or_refreshes(self):
        self.grok.submit.side_effect = RuntimeError("private error")
        self.call("submit", provider="grok", task="private question", request_key="one")
        self.core = Coordinator(self.db, self.adapters)
        one = self.expired("one")
        self.assertEqual(one, self.expired("one"))
        self.assertEqual(one["status"], "submission_uncertain")
        self.assertEqual(one["continuation"]["track_original"], ["grok"])
        self.assertEqual(one["continuation"]["skip"], {"grok": "submission_uncertain"})
        self.grok.submit.assert_called_once()
        self.grok.find_job.assert_not_called()
        self.grok.poll.assert_not_called()

    def test_expiry_during_poll_does_not_offer_review(self):
        self.call("submit", provider="claude", task="question", request_key="one")
        self.call("result", provider="claude", request_key="one")
        with self.core._db() as conn:
            conn.execute("INSERT INTO result_reads VALUES ('one','private')")
        hint = self.expired("one")["continuation"]
        self.assertEqual(hint["skip"], {"claude": "read_pending"})
        self.assertEqual(hint["review"], [])
        self.assertEqual(hint["track_original"], ["claude"])
        self.claude.poll.assert_called_once()

    def test_expiry_after_pair_review_preserves_decisions(self):
        pair = self.settled_pair()
        ids = {p: m["request_key"] for p, m in pair["members"].items()}
        answers = {p: self.call("result", provider=p, request_key=k) for p, k in ids.items()}
        self.assertEqual(set(self.expired()["continuation"]["review"]), set(ids))
        self.call("review_and_finish", request_key="batch", claude_decision="accepted",
                  claude_ref=answers["claude"]["review_ref"], grok_decision="rejected")
        saved = self.expired()
        self.assertEqual(saved["status"], "completed")
        self.assertEqual(saved["members"]["claude"]["decision"], "accepted")
        self.assertEqual(saved["members"]["grok"]["decision"], "rejected")
        self.assertEqual(saved["continuation"]["review"], [])
        self.assertEqual(saved, self.expired())
        for adapter in self.adapters.values():
            adapter.submit.assert_called_once()
            adapter.poll.assert_called_once()

    def test_expiry_damaged_peer_or_partial_reservation_keeps_the_other_receipt(self):
        pair = self.settled_pair()
        ids = {p: m["request_key"] for p, m in pair["members"].items()}
        self.call("result", provider="grok", request_key=ids["grok"])
        for query in ("UPDATE requests SET status='dispatching', job_id=NULL",
                      "UPDATE requests SET status='succeeded', reason='private'",
                      "DELETE FROM requests", "DELETE FROM pair_members"):
            with self.core._db() as conn:
                conn.execute(query + " WHERE request_key=?", (ids["claude"],))
            saved = self.expired()
            self.assertEqual(saved["members"]["claude"]["status"], "submission_uncertain")
            self.assertEqual(saved["continuation"]["review"], ["grok"])
            self.assertEqual(saved["members"]["grok"]["request_key"], ids["grok"])
        self.claude.poll.assert_not_called()

    def test_expiry_rejects_ambiguous_flags_or_member_as_root(self):
        key = self.settled_pair()["members"]["grok"]["request_key"]
        for flag in (False, 1, "true", None):
            self.call("snapshot", request_key="batch", after_expiry=flag, rejected=True)
        self.call("snapshot", request_key="batch", after_expiry=True, approved=True, rejected=True)
        self.call("snapshot", request_key=key, after_expiry=True, rejected=True)
        self.call("resume", request_key="batch", stage="inspect", after_expiry=True, rejected=True)
        self.call("submit", provider="grok", task="task", request_key="new", after_expiry=True, rejected=True)
        self.grok.submit.assert_called_once()

    def test_status_uses_actual_adapter_capacity_shapes_not_unknown_quota(self):
        self.claude.status.return_value = dict(local_active=0, local_limit=1, ready=None)
        self.grok.status.return_value = dict(local_available_slots=1, official_quota_verified=False)
        self.assertNotIn("continuation", self.call("status"))
        for name, reports in (
            ("claude", [dict(local_active=2, local_limit=2), dict(configured=False)]),
            ("grok", [dict(local_available_slots=0), dict(local_active_jobs=2, local_max_concurrency=1),
                      dict(ready=False), dict(loggedIn=False)]),
        ):
            adapter = self.adapters[name]
            for report in reports:
                with self.subTest(report=report):
                    adapter.status.return_value = report
                    hint = self.call("status", scope=name)["continuation"]
                    self.assertEqual(hint["remaining"], [])
                    self.assertEqual(list(hint["skip"]), [name])
                    adapter.submit.assert_not_called()

    def test_preflight_allows_only_the_independent_survivor_before_dispatch(self):
        self.claude.status.side_effect = RuntimeError("private-adapter-error")
        hint = self.call("status")["continuation"]
        self.assertEqual(hint["remaining"], ["grok"])
        self.assertEqual(hint["skip"], {"claude": "status_unavailable"})
        options = dict(tier="specialist", specialist="grok", lead="codex", resources="off")
        self.call("plan", objective="Do not send to Grok", rejected=True, **options)
        plan = self.call("plan", objective="review code", **options)
        self.assertEqual(plan["assignment"]["providers"], ["grok"])
        self.call("submit", provider="grok", request_key="unique", task="right-only",
                  assignment=plan["assignment"])
        self.assertNotIn("left-only", str(self.grok.submit.call_args))
        self.grok.submit.assert_called_once()
        self.claude.submit.assert_not_called()

    def test_concurrent_check_joins_one_probe_without_caching_it(self):
        started, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def observe():
            started.set()
            release.wait(5)
            return dict(local_active=0, local_limit=2, debug="private-token")

        self.claude.status.side_effect = observe
        first = self.core._probe("claude")
        self.assertTrue(started.wait(3))
        try:
            second = self.core._probe("claude")
            self.assertIs(first, second)
            self.claude.status.assert_called_once()
        finally:
            release.set()
        self.assertNotIn("private", str(second.result(timeout=5)))
        self.claude.status.side_effect = None
        self.claude.status.return_value = dict(local_active=2, local_limit=2)
        self.assertEqual(self.call("status")["continuation"]["skip"], {"claude": "provider_busy"})

    def test_invalid_probe_is_not_permission_to_send(self):
        self.claude.status.return_value = "private-invalid-status"
        self.assertEqual(self.call("status")["continuation"]["remaining"], ["grok"])
        batch = self.settled_pair()
        self.assertEqual(batch["members"]["claude"]["reason"], "status_unavailable")
        self.claude.submit.assert_not_called()
        self.grok.submit.assert_called_once()

    def test_invalid_capacity_and_readiness_skip_only_broken_probe(self):
        for report in ({"ready": "false"}, {"configured": 1}, {"local_active": -1},
                       {"local_available_slots": "0"}, {"local_max_concurrency": False}):
            with self.subTest(report=report):
                self.claude.status.return_value = report
                hint = self.call("status")["continuation"]
                self.assertEqual(hint["skip"], {"claude": "status_unavailable"})
                self.assertEqual(hint["remaining"], ["grok"])

    def test_history_size_is_not_active_capacity(self):
        self.claude.status.return_value = dict(local_active=0, local_limit=1,
                                               local_finished_unresolved=1001)
        self.grok.status.return_value = dict(local_available_slots=0, local_finished_unresolved=1001)
        hint = self.call("status")["continuation"]
        self.assertEqual(hint["skip"], {"grok": "provider_busy"})
        self.settled_pair()
        self.claude.submit.assert_called_once()
        self.grok.submit.assert_not_called()

    def test_exited_status_worker_cannot_poison_next_independent_check(self):
        self.core.status_timeout = 1
        self.claude.status.side_effect = [SystemExit(1), {"ready": True}]
        first = self.call("status")["continuation"]
        self.assertEqual(first["skip"], {"claude": "status_unavailable"})
        self.assertNotIn("continuation", self.call("status"))
        self.claude.submit.assert_not_called()
        self.grok.submit.assert_not_called()

    def test_malformed_evidence_cannot_create_a_handoff_ticket(self):
        route = self.call("plan", objective="Verify then summarize", tier="team",
                          sequence="grok_first")["assignment"]
        item = dict(provider="grok", request_key="evidence")
        self.call("submit", **item, task="right-only", assignment=route)
        for quality in ({"client_effort_matches_requested": "false"},
                        {"model_usage_matches_requested": 0},
                        {"client_evidence_status": "private-invalid"}):
            with self.subTest(quality=quality):
                self.grok.poll.return_value["quality_verification"] = quality
                result = self.call("result", **item)
                self.assertNotIn("review_ref", result)
                self.assertEqual(result["continuation"]["skip"], {"grok": "evidence_mismatch"})
                self.assertEqual(result["output"], "private-output")
        self.grok.submit.assert_called_once()
        self.claude.submit.assert_not_called()

    def test_unreadable_probe_attribute_cannot_block_peer(self):
        class Broken:
            @property
            def status(self):
                raise OSError("private-property-error")
        self.core.adapters["claude"] = Broken()
        hint = self.call("status")["continuation"]
        self.assertEqual(hint["remaining"], ["grok"])
        self.assertEqual(self.settled_pair()["members"]["claude"]["reason"], "status_unavailable")
        self.grok.submit.assert_called_once()

    def test_success_with_conflicting_evidence_cannot_unlock_resume(self):
        plan = self.call("plan", objective="Verify then summarize", sequence="grok_first", tier="team")
        item = dict(provider="grok", request_key="first")
        self.call("submit", **item, assignment=plan["assignment"], task="right-only")
        old = self.call("result", **item)["review_ref"]
        self.grok.poll.return_value.update(
            exit_code=0, output_kind="final",
            quality_verification=dict(verified=False, server_effort_verified=False,
                                      evidence_source="official_grok_client_session",
                                      client_evidence_status="mismatch",
                                      client_model_matches_requested=False, observed_model=None,
                                      client_effort_matches_requested=True, observed_effort="high"))
        result = self.call("result", **item)
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(result["continuation"]["skip"], {"grok": "evidence_mismatch"})
        self.assertEqual(self.call("resume", request_key="first", stage="inspect")["state"], "blocked")
        self.assertNotIn("review_ref", result)
        self.call("resume", request_key="first", stage="continue", first_ref=old,
                  next_task="left-only", approved=True, rejected=True)
        self.call("submit", provider="claude", request_key="manual", assignment=plan["assignment"],
                  after_key="first", after_ref=old, task="left-only", rejected=True)
        self.claude.submit.assert_not_called()

    def test_new_pair_rechecks_capacity_and_never_backfills_after_restart(self):
        self.assertNotIn("continuation", self.call("status"))
        self.claude.status.return_value = dict(local_active=2, local_limit=2)
        pair = self.settled_pair()
        self.assertEqual(pair["members"]["claude"]["reason"], "provider_busy")
        self.assertEqual(pair["continuation"]["skip"], {"claude": "not_submitted"})
        self.assertEqual(pair["continuation"]["track_original"], ["grok"])
        key = pair["members"]["grok"]["request_key"]
        original = self.call("result", provider="grok", request_key=key)
        self.claude.status.return_value = {"ready": True}
        self.core = Coordinator(self.db, self.adapters)
        replay = self.call("submit_pair", **PAIR)
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["continuation"]["review"], ["grok"])
        self.claude.submit.assert_not_called()
        self.grok.submit.assert_called_once()
        self.assertNotIn("left-only", str(self.grok.submit.call_args))
        self.call("review_and_finish", request_key="batch", claude_decision="rejected",
                  grok_decision="accepted", grok_ref=original["review_ref"])
        self.assertNotIn("continuation", self.call("snapshot", request_key="batch"))

    def test_pending_evidence_holds_only_handoff_and_allows_fresh_original_read(self):
        route = self.call("plan", objective="Analyze then compare", tier="team",
                          sequence="claude_first")["assignment"]
        item = dict(provider="claude", request_key="first")
        self.call("submit", task="left-only", assignment=route, **item)
        self.claude.poll.return_value["quality_verification"] = {"client_evidence_status": "pending"}
        pending = self.call("result", **item)
        self.assertNotIn("review_ref", pending)
        self.assertEqual(pending["continuation"]["skip"], {"claude": "evidence_pending"})
        self.claude.poll.return_value["quality_verification"] = dict(
            client_evidence_status="matched", client_model_matches_requested=True,
            client_effort_matches_requested=True, session_cleanup="deletion_requested")
        fresh = self.call("result", **item)
        self.assertIn("review_ref", fresh)
        self.assertNotIn("continuation", fresh)
        self.claude.submit.assert_called_once()
        self.grok.submit.assert_not_called()
    def test_both_unavailable_no_remote_work_or_fake_acceptance(self):
        self.grok.status.return_value = dict(ready=False)
        self.claude.status.return_value = dict(loggedIn=False)
        self.assertEqual(self.call("status")["continuation"]["remaining"], [])
        pair = self.settled_pair()
        self.assertEqual(set(pair["continuation"]["skip"]), set(self.adapters))
        self.assertEqual(pair["continuation"]["review"], [])
        self.assertEqual(pair["continuation"]["track_original"], [])
        self.call("review_and_finish", request_key="batch", claude_decision="rejected",
                  grok_decision="rejected", rejected=True)
        for adapter in self.adapters.values():
            adapter.submit.assert_not_called()
            adapter.poll.assert_not_called()

    def test_slow_local_check_does_not_cancel_peer_or_allow_late_submission(self):
        release = threading.Event()
        self.addCleanup(release.set)
        self.core.status_timeout = 0.25
        self.grok.status.side_effect = lambda: (release.wait(10), {"ready": True})[1]
        batch = self.settled_pair()
        self.assertEqual(batch["members"]["grok"]["reason"], "status_unavailable")
        release.set()
        self.grok.submit.assert_not_called()
        self.claude.submit.assert_called_once()

    def test_lost_receipt_is_tracked_without_delaying_available_review(self):
        self.grok.submit.side_effect = RuntimeError("private-lost-receipt")
        pair = self.settled_pair()
        claude = pair["members"]["claude"]["request_key"]
        result = self.call("result", provider="claude", request_key=claude)
        hint = self.call("snapshot", request_key="batch")["continuation"]
        self.assertEqual(hint["track_original"], ["grok"])
        self.assertEqual(hint["skip"], {"grok": "submission_uncertain"})
        self.assertEqual(hint["review"], ["claude"])
        self.assertEqual(self.call("review_and_finish", request_key="batch", claude_decision="accepted",
                         grok_decision="rejected", claude_ref=result["review_ref"], rejected=True)["error"],
                         "pair_unsettled")
        self.assertTrue(self.call("submit_pair", **PAIR)["replayed"])
        for adapter in self.adapters.values():
            adapter.submit.assert_called_once()

    def test_failed_incomplete_or_refused_read_never_unlocks_a_dependent_job(self):
        assignment = self.call("plan", objective="Research then draft", tier="team",
                               sequence="grok_first")["assignment"]
        for key, status in enumerate(("failed", "incomplete", "refused", "timed_out", "rate_limited",
                                      "blocked", "cancelled", "submission_uncertain")):
            with self.subTest(status=status):
                subject = dict(provider="grok", request_key=f"root-{key}")
                self.call("submit", **subject, task="right-only", assignment=assignment)
                self.grok.poll.return_value = dict(status=status, output="private-partial")
                result = self.call("result", **subject)
                self.assertEqual(result["continuation"]["skip"], {"grok": status})
                self.assertNotIn("review_ref", result)
                check = self.call("resume", stage="inspect", request_key=subject["request_key"])
                self.assertEqual(check["state"], "blocked")
                self.assertIn("grok", check["continuation"]["skip"])
                self.call("resume", stage="continue", request_key=subject["request_key"],
                          next_task="left-only", first_ref="f" * 32, approved=True, rejected=True)
                self.claude.submit.assert_not_called()
        self.assertEqual(self.grok.submit.call_count, 8)

    def test_truncated_answer_cannot_be_approved_as_success(self):
        self.claude.poll.return_value.update(truncated=True)
        pair = self.settled_pair()
        key = pair["members"]["claude"]["request_key"]
        answer = self.call("result", provider="claude", request_key=key)
        self.assertEqual(answer["continuation"]["skip"], {"claude": "incomplete"})
        self.assertEqual(answer["output_kind"], "partial")
        self.assertNotIn("review_ref", answer)
        self.assertEqual(self.call("check", request_key=key)["continuation"]["skip"],
                         {"claude": "incomplete"})
        self.assertEqual(self.call("snapshot", request_key="batch")["continuation"]["track_original"],
                         ["grok"])

    def test_failed_poll_keeps_only_original_lookup_open(self):
        item = dict(provider="claude", request_key="single")
        self.call("submit", **item, task="left-only")
        self.claude.poll.side_effect = OSError("private-poll-error")
        first = self.call("result", **item)
        self.assertEqual(first["continuation"]["track_original"], ["claude"])
        self.assertEqual(first["continuation"]["skip"], {"claude": "submission_uncertain"})
        self.assertNotIn("private-poll-error", str(first))
        self.claude.poll.side_effect = None
        second = self.call("result", **item)
        self.assertNotIn("continuation", second)
        self.assertEqual(first["job_id"], second["job_id"])
        self.claude.submit.assert_called_once()
        self.grok.submit.assert_not_called()
