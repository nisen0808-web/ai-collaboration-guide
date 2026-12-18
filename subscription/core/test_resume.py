"""Offline recovery probes. Only local throwaway ledgers and fake clients."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from coordinator import Coordinator, InputError, plan_work
from mcp_stdio import TOOLS, handle, serve
from pair_test_support import queued_pair


SOURCE = "Read all the approved material: original-only-135"
ANSWER = "Read section A in full. Evidence: grok-only-846"
TASK = "Draft from the authorized full text and accepted evidence: claude-only-217"
QUALITY = dict(verified=False, server_effort_verified=False, evidence_source="official_grok_client_session",
               client_evidence_status="matched", client_model_matches_requested=True,
               client_effort_matches_requested=True, observed_model="grok-4.7", observed_effort="xhigh")


class ResumeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "db"
        self.claude, self.grok = Mock(), Mock()
        self.adapters = dict(grok=self.grok, claude=self.claude)
        for adapter in self.adapters.values():
            adapter.status.return_value = {"configured": True}
            adapter.submit.side_effect = lambda **kw: dict(status="queued", job_id="job-" + kw["task_id"])
            adapter.find_job.return_value = None
        self.grok.poll.side_effect = lambda job_id: {"job_id": job_id, **self.grok.poll.return_value}
        self.grok.poll.return_value = dict(status="succeeded", local_exit_confirmed=True, truncated=False,
                                           exit_code=0, output_kind="final",
                                           output=ANSWER, quality_verification=QUALITY)
        self.route = plan_work("写推文", recent_posts=True)["assignment"]
        self.restart()

    def restart(self):
        self.core = Coordinator(self.path, self.adapters)

    def start(self, key="first", task=SOURCE):
        return self.core.submit("grok", task, key, assignment=self.route)

    def approved(self, key="first"):
        result = self.core.result("grok", key)
        return dict(stage="continue", request_key=key, next_task=TASK, approved=True,
                    first_ref=result.get("review_ref", "0" * 32))

    def inspect(self, key="first"):
        return self.core.resume(stage="inspect", request_key=key)

    @staticmethod
    def request(**arguments):
        return dict(jsonrpc="2.0", id=1, method="tools/call", params=dict(name="collab_resume", arguments=arguments))

    def rejected(self, **kw):
        reply = handle(self.core, self.request(**kw))["result"]
        self.assertTrue(reply["isError"], reply)
        for private in (SOURCE, ANSWER, TASK, "raw error details"):
            self.assertNotIn(private, str(reply))
        return reply["structuredContent"]["error"]

    def test_expired_inspect_never_polls_or_issues_a_handoff(self):
        self.start()
        args = dict(stage="inspect", request_key="first", after_expiry=True)
        first = self.core.resume(**args)
        self.assertEqual(first["continuation"]["track_original"], ["grok"])
        self.grok.poll.assert_not_called()
        approved = self.approved()
        saved = self.core.resume(**args)
        self.assertEqual(saved["continuation"]["review"], ["grok"])
        self.assertNotIn(approved["first_ref"], str(saved))
        self.assertNotIn("successor", saved)
        self.assertFalse(saved["resubmit"])
        self.assertEqual(self.rejected(**approved, after_expiry=True), "invalid_arguments")
        self.claude.submit.assert_not_called()
        child = self.core.resume(**approved)
        self.restart()
        restored = handle(self.core, self.request(**args))["result"]["structuredContent"]
        self.assertEqual(restored["successor"]["request_key"], child["request_key"])
        self.assertEqual(restored["successor"]["continuation"]["track_original"], ["claude"])
        self.assertNotIn(ANSWER, str(restored))
        self.claude.submit.assert_called_once()

    def test_expired_ordered_inspection_preserves_blocked_evidence_after_restart(self):
        self.start()
        for quality in (dict(QUALITY, client_evidence_status="mismatch",
                             client_effort_matches_requested=False), {}):
            with self.subTest(quality=quality):
                with patch.dict(self.grok.poll.return_value, quality_verification=quality):
                    self.core.result("grok", "first")
                self.assertTrue(self.inspect()["needs_fresh_read"])
                self.restart()
                count = self.grok.poll.call_count
                for saved in (self.core.resume(request_key="first", stage="inspect", after_expiry=True),
                              self.core.snapshot("first", after_expiry=True)):
                    self.assertEqual(saved["status"], "succeeded")
                    self.assertEqual(saved["state"], "blocked")
                    self.assertTrue(saved["needs_fresh_read"])
                    self.assertFalse(saved["resubmit"])
                    self.assertEqual(saved["continuation"]["skip"], {"grok": "handoff_blocked"})
                    self.assertEqual(saved["continuation"]["track_original"], ["grok"])
                    self.assertEqual(saved["continuation"]["review"], [])
                    self.assertNotIn(ANSWER, str(saved))
                self.assertEqual(self.grok.poll.call_count, count)
        self.claude.submit.assert_not_called()

    def test_inspect_read_and_resume_across_restarts_without_retaining_content(self):
        self.assertEqual(self.inspect()["state"], "not_found")
        self.start()
        self.restart()
        inspection = self.inspect()
        self.assertEqual(inspection["state"], "review_required")
        self.assertFalse(inspection["needs_original_task"])
        self.assertTrue(inspection["matched_record"])
        self.assertFalse({"output", "review_ref", "digest"} & inspection.keys())
        self.assertNotIn(ANSWER, str(inspection))
        self.claude.submit.assert_not_called()
        args = self.approved()
        count = self.grok.poll.call_count
        self.inspect()
        self.assertEqual(self.grok.poll.call_count, count)
        self.restart()
        receipt = self.core.resume(**args)
        self.assertEqual((receipt["state"], receipt["provider"], receipt["status"]),
                         ("second_exists", "claude", "queued"))
        self.assertFalse(receipt["replayed"])
        self.assertEqual(receipt["first_key"], "first")
        self.assertNotEqual(receipt["request_key"], "first")
        task = self.claude.submit.call_args.kwargs["task"]
        self.assertIn(TASK, task)
        self.assertNotIn(SOURCE, task)
        self.assertNotIn(ANSWER, task)
        for private in (SOURCE, ANSWER, TASK):
            self.assertNotIn(private.encode(), self.path.read_bytes())
        self.restart()
        self.grok.poll.reset_mock()
        found = self.inspect()
        self.assertEqual(found["request_key"], receipt["request_key"])
        self.assertTrue(found["replayed"])
        self.assertEqual(self.core.resume(**args), found)
        self.assertEqual(self.rejected(**{**args, "next_task": "changed"}), "request_key_conflict")
        self.assertEqual(self.rejected(**{**args, "first_ref": "0" * 32}), "request_key_conflict")
        self.grok.poll.assert_not_called()
        self.claude.poll.assert_not_called()
        self.claude.submit.assert_called_once()
        self.grok.submit.assert_called_once()

    def test_recover_orphaned_root_only_through_exact_durable_job(self):
        self.grok.submit.side_effect = RuntimeError("lost ack")
        first = self.start()
        self.assertEqual(self.inspect()["state"], "blocked")
        self.grok.poll.assert_not_called()
        with self.core._db() as conn:
            conn.execute("UPDATE requests SET status='dispatching' WHERE request_key='first'")
        self.restart()
        self.grok.find_job.return_value = "durable-id"
        with patch.dict(self.grok.poll.return_value, status="running"):
            self.assertEqual(self.inspect()["state"], "waiting")
        self.grok.find_job.assert_called_with(first["task_id"])
        self.grok.poll.assert_called_once_with("durable-id")
        self.assertEqual(self.inspect()["state"], "review_required")
        self.claude.submit.assert_not_called()
        self.core.resume(**self.approved())
        self.grok.submit.assert_called_once()
        self.claude.submit.assert_called_once()

    def test_lost_child_ack_or_failure_still_prevents_any_new_child(self):
        for key, failure, status in (("lost", RuntimeError("lost"), "submission_uncertain"),
                                     ("denied", lambda **k: dict(status="not_submitted"), "not_submitted")):
            self.start(key)
            args = self.approved(key)
            self.claude.submit.side_effect = failure
            original = self.core.resume(**args)
            self.assertEqual(original["status"], status)
            self.restart()
            child = self.inspect(key)
            self.assertEqual(child["request_key"], original["request_key"])
            self.assertEqual(child["status"], status)
            self.assertTrue(self.core.resume(**args)["replayed"])
            self.assertNotIn("review_ref", self.core.result("grok", key))
            with self.assertRaises(InputError):
                self.core.submit("claude", TASK, key + "-other", assignment=self.route,
                                 after_key=key, after_ref=args["first_ref"])
        self.assertEqual(self.claude.submit.call_count, 2)

    def test_pre_upgrade_records_need_matching_original_and_a_fresh_read(self):
        self.start()
        before = self.approved()
        with self.core._db() as conn:
            conn.execute("DROP TABLE resume_guards")
        self.restart()
        self.assertTrue(self.inspect()["needs_original_task"])
        self.assertTrue(self.inspect()["needs_fresh_read"])
        self.rejected(**before, original_task=SOURCE)
        args = self.approved()
        self.rejected(**args)
        self.rejected(**args, original_task="another topic")
        self.claude.submit.assert_not_called()
        self.assertEqual(self.core.resume(**args, original_task=SOURCE)["status"], "queued")
        self.claude.submit.assert_called_once()

    def test_find_existing_manual_child_by_link_even_after_dispatch_crash(self):
        self.start()
        args = self.approved()
        with patch.object(self.core, "_dispatch", side_effect=RuntimeError("interrupted")):
            with self.assertRaises(RuntimeError):
                self.core.submit("claude", TASK, "custom-existing", assignment=self.route,
                                 after_key="first", after_ref=args["first_ref"])
        with self.core._db() as conn:
            conn.execute("DROP TABLE resume_guards")
        self.restart()
        child = self.inspect()
        self.assertEqual(child["request_key"], "custom-existing")
        self.assertEqual(child["status"], "submission_uncertain")
        saved = self.core.resume(request_key="first", stage="inspect", after_expiry=True)
        self.assertEqual(saved["continuation"]["review"], [])
        self.assertEqual(saved["successor"]["request_key"], child["request_key"])
        self.assertEqual(saved["successor"]["status"], child["status"])
        self.assertTrue(self.core.resume(**args)["replayed"])
        self.claude.submit.assert_not_called()
        self.grok.poll.assert_called_once()

    def test_reread_or_unauthorized_payload_cannot_skip_review(self):
        self.start()
        stale = self.approved()
        args = self.approved()
        for bad in (dict(approved=False), dict(approved=1), dict(first_ref="0" * 32),
                    dict(next_task=" "), dict(next_task="只给 Grok"), dict(next_task="中" * 40000),
                    dict(provider="grok"), dict(assignment=self.route), dict(stage="inspect"),
                    dict(stage="retry"), dict(request_key="unrelated"), dict(after_key="first")):
            self.rejected(**{**args, **bad})
        for field in args:
            self.rejected(**{k: v for k, v in args.items() if k != field})
        self.assertEqual(self.rejected(**stale), "review_ref_stale")
        self.claude.submit.assert_not_called()

    def test_recipient_exclusion_is_preserved_without_first_task_text(self):
        source = "只给 Grok，核实数据"
        self.start(task=source)
        args = self.approved()
        self.assertTrue(self.inspect()["recipient_restricted"])
        self.rejected(**args)
        with self.assertRaises(InputError):
            self.core.submit("claude", TASK, "manual", assignment=self.route,
                             after_key="first", after_ref=args["first_ref"])
        with self.core._db() as conn:
            conn.execute("DELETE FROM resume_guards")
        self.rejected(**self.approved(), original_task=source)
        self.claude.submit.assert_not_called()

    def test_no_other_workflow_can_be_reopened(self):
        self.core.submit("grok", SOURCE, "plain")
        self.core.submit("claude", TASK, "reverse",
                         assignment=plan_work("Work", tier="team", sequence="claude_first")["assignment"])
        self.core.chain(stage="open", request_key="chain", first_provider="grok",
                        topic="Estimate sample size", next_task="Review count")
        plan = plan_work("多轮讨论扩容")
        pair = self.core.discuss(request_key="discussion", stage="open", topic="多轮讨论扩容",
                                 assignment=plan["assignment"])
        queued_pair(self.core, pair["request_key"])
        self.claude.submit.reset_mock()
        for key in ("plain", "reverse", "chain", "discussion", pair["members"]["grok"]["request_key"]):
            self.rejected(stage="inspect", request_key=key)
            self.rejected(stage="continue", request_key=key, first_ref="a" * 32, next_task=TASK, approved=True)
        self.grok.poll.assert_not_called()
        self.claude.submit.assert_not_called()

    def test_incomplete_or_forged_quality_at_read_or_dispatch_never_unlocks(self):
        for n, change in enumerate([
                dict(local_exit_confirmed=False), dict(exit_code=1), dict(truncated=True), dict(truncated=None),
                dict(output_kind="partial"), dict(output=""), dict(status="failed"),
                dict(release_basis="operator_confirmed"), dict(content_status="refused"),
                dict(error="operator_released"), dict(task_id="foreign"), dict(job_id="foreign"),
                dict(quality_verification=None),
                *(dict(quality_verification={**QUALITY, **bad}) for bad in [
                    dict(client_evidence_status="pending"), dict(client_evidence_status="mismatch"),
                    dict(client_model_matches_requested=False), dict(client_effort_matches_requested=False),
                    dict(observed_effort=None), dict(verified=True), dict(evidence_source="self_report")])]):
            key = str(n)
            self.start(key)
            with patch.dict(self.grok.poll.return_value, change):
                args = self.approved(key)
            self.rejected(**args)
        self.start()
        for bad in (dict(output="different text"), dict(quality_verification=dict(QUALITY, observed_effort="low")),
                    dict(job_id="other"), dict(content_status="refused"), dict(truncated=True)):
            args = self.approved()
            with patch.dict(self.grok.poll.return_value, bad):
                self.assertEqual(self.rejected(**args), "review_ref_stale")
            with self.assertRaises(InputError):
                self.core.submit("claude", TASK, "manual", assignment=self.route,
                                 after_key="first", after_ref=args["first_ref"])
        args = self.approved()
        self.grok.poll.side_effect = RuntimeError("raw error details")
        self.assertEqual(self.rejected(**args), "review_ref_stale")
        self.claude.submit.assert_not_called()

    def test_missing_receipt_fields_never_grant_continuation(self):
        for field in ("job_id", "exit_code", "output_kind"):
            self.start(field)
            args = self.approved(field)
            original = self.grok.poll.side_effect
            def incomplete(job):
                return {k: v for k, v in original(job).items() if k != field}

            with patch.object(self.grok, "poll", side_effect=incomplete):
                self.assertEqual(self.rejected(**args), "review_ref_stale")
            self.assertTrue(self.inspect(field)["needs_fresh_read"])
            self.claude.submit.assert_not_called()

    def test_late_verification_cannot_dispatch_or_revoke_a_newer_ticket(self):
        for reject in (False, True):
            key = str(reject)
            self.start(key)
            previous = self.approved(key)
            entered, release = threading.Event(), threading.Event()
            slow = Mock()

            def delayed(job):
                entered.set()
                if not release.wait(timeout=5) or reject:
                    raise RuntimeError("verification unavailable")
                return {"job_id": job, **self.grok.poll.return_value}

            slow.poll.side_effect = delayed
            other = Coordinator(self.path, dict(grok=slow, claude=self.claude))
            with ThreadPoolExecutor(max_workers=1) as pool:
                check = pool.submit(other.resume, **previous)
                try:
                    self.assertTrue(entered.wait(timeout=5))
                    fresh = self.approved(key)
                finally:
                    release.set()
                with self.assertRaises(InputError):
                    check.result()
            self.assertFalse(self.core.resume(**fresh)["replayed"])
        self.assertEqual(self.claude.submit.call_count, 2)

    def test_abandoned_read_and_colliding_key_cannot_consume_ticket(self):
        self.start()
        args = self.approved()
        with self.core._db() as conn:
            conn.execute("INSERT INTO result_reads VALUES ('first','stale')")
        self.restart()
        self.assertTrue(self.inspect()["read_pending"])
        self.assertEqual(self.rejected(**args), "review_ref_stale")
        fresh = self.approved()
        self.core.submit("grok", SOURCE, "resume-" + hashlib.sha256(b"first").hexdigest())
        self.assertEqual(self.rejected(**fresh), "request_key_conflict")
        self.assertEqual(self.inspect()["state"], "review_required")
        self.claude.submit.assert_not_called()

    def test_concurrent_hosts_continue_once(self):
        self.start()
        args = self.approved()
        hosts = [Coordinator(self.path, self.adapters) for _ in range(6)]
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(lambda c: c.resume(**args), hosts))
        self.assertEqual(len({r["request_key"] for r in results}), 1)
        self.assertEqual(sum(not r["replayed"] for r in results), 1)
        self.claude.submit.assert_called_once()

    def test_manual_and_resumed_reservations_race(self):
        self.start()
        args = self.approved()
        ready = threading.Barrier(2)

        def dispatch(manual):
            host = Coordinator(self.path, self.adapters)
            ready.wait(timeout=5)
            try:
                if manual:
                    return host.submit("claude", "different task", "ordinary", assignment=self.route,
                                       after_key="first", after_ref=args["first_ref"])["status"]
                return host.resume(**args)["status"]
            except InputError as err:
                return err.code

        with ThreadPoolExecutor(max_workers=2) as pool:
            replies = list(pool.map(dispatch, [False, True]))
        self.assertEqual(replies.count("queued"), 1)
        self.assertEqual(self.inspect()["state"], "second_exists")
        self.claude.submit.assert_called_once()

    def test_stdio_discovery_and_new_child_notification_only(self):
        tool = next(t for t in TOOLS if t["name"] == "collab_resume")
        self.assertEqual(set(tool["inputSchema"]["required"]), {"stage", "request_key"})
        self.assertFalse(tool["annotations"]["readOnlyHint"])
        self.start()
        args = self.approved()
        for replay in (False, True):
            sent = threading.Event()

            class Output(io.StringIO):
                def flush(self):
                    sent.set()

            def messages():
                yield json.dumps(self.request(**args)) + "\n"
                self.assertTrue(sent.wait(5))

            out = Output()
            serve(self.core, messages(), out)
            result = json.loads(out.getvalue())["result"]["structuredContent"]
            self.assertEqual(result["replayed"], replay)
            self.assertEqual("notice_id" in result, not replay)
        self.claude.submit.assert_called_once()
