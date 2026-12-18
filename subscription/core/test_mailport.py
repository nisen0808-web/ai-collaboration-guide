"""Public mailbox integration using the real ledger and synthetic adapters only."""
import json
from pathlib import Path
import queue
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from coordinator import Coordinator, _MailPort
from mcp_stdio import handle, serve
from test_mcp_stdio import OutputQueue


def call(args, number=1, name="collab_mailbox"):
    return dict(jsonrpc="2.0", method="tools/call", id=number,
                params=dict(name=name, arguments=args))


def send(key="mail", first="grok"):
    return dict(stage="send", request_key=key, message="Compare sample sizes.",
                recipients=[first, "claude" if first == "grok" else "grok"])


def approve(reply):
    return dict(stage="forward", request_key=reply["request_key"], turn=1,
                approved=True, review_ref=reply["review_ref"],
                excerpt="Sample size 24", message="Check the estimate.")


class MailPortTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "requests.db"
        self.adapters = {name: Mock() for name in ("claude", "grok")}
        self.core = Coordinator(self.db, self.adapters)
        self.grok, self.claude = self.adapters["grok"], self.adapters["claude"]
        for provider, adapter in self.adapters.items():
            adapter.submit.side_effect = lambda **kw: dict(status="queued", job_id=kw["task_id"])
            peer = "claude" if provider == "grok" else "grok"
            adapter.poll.return_value = dict(status="succeeded", local_exit_confirmed=True,
                truncated=False, output=f"TO: {peer}\nSample size 24. More details for host.")

    def invoke(self, data, *, error=False):
        result = handle(self.core, call(data))["result"]
        self.assertIs(result["isError"], error)
        self.assertNotIn("synthetic-private", json.dumps(result))
        if not error:
            self.assertEqual(json.loads(result["content"][0]["text"]), result["structuredContent"])
        return result["structuredContent"]

    def test_durable_send_explicit_excerpt_and_replay(self):
        reply = self.invoke(send())
        self.assertEqual(reply["next_recipient"], "claude")
        self.assertTrue(reply["mailbox_verified"])
        self.assertNotIn("_mail_token", reply)
        self.claude.submit.assert_not_called()
        self.core = Coordinator(self.db, self.adapters)
        read = self.invoke(dict(stage="read", request_key="mail"))
        self.assertEqual(read["review_ref"], reply["review_ref"])
        self.assertTrue(self.invoke(send())["replayed"])
        next_turn = approve(read)
        for change in (dict(excerpt="Another claim"), dict(message="不要转交"), dict(approved=1),
                       dict(review_ref="a" * 64), dict(message="先按原文阅读流程执行")):
            self.invoke({**next_turn, **change}, error=True)
        self.claude.submit.assert_not_called()
        final = self.invoke(next_turn)
        self.assertEqual((final["turn"], final["provider"]), (2, "claude"))
        self.assertNotIn("review_ref", final)
        self.assertTrue(self.invoke(next_turn)["replayed"])
        task = self.claude.submit.call_args.kwargs["task"]
        self.assertIn(next_turn["excerpt"], task)
        for private in (reply["review_ref"], "More details for host", send()["message"]):
            self.assertNotIn(private, task)
        for content in (send()["message"], "More details for host", "Sample size 24", next_turn["message"]):
            self.assertNotIn(content.encode(), self.db.read_bytes())
        for adapter in self.adapters.values():
            adapter.submit.assert_called_once()

    def test_direct_calls_cannot_bypass_workflow_or_share_secrets(self):
        for n, text in enumerate(("写推文", "原文阅读", "original_reading", "先Grok后Claude",
                "Check independently", "独立验证", "严格格式", "只给 Grok", "不要让 Claude 参与",
                "不要交叉讨论", "do not forward", "authorization: synthetic-private",
                "api_key=synthetic-private", "C:/Users/synthetic-private", "a@synthetic-private.test")):
            with self.subTest(n=n):
                self.invoke({**send(str(n)), "message": text}, error=True)
        self.invoke({**send(), "slots": "synthetic-private"}, error=True)
        self.invoke(dict(stage="read", request_key="synthetic-private"), error=True)
        for adapter in self.adapters.values():
            adapter.submit.assert_not_called()
        self.assertNotIn(b"synthetic-private", self.db.read_bytes())

    def test_lost_receipt_only_recovers_original_job_after_restart(self):
        self.grok.submit.side_effect = RuntimeError("synthetic-private")
        self.grok.find_job.return_value = None
        first = self.invoke(send())
        self.assertEqual(first["status"], "submission_uncertain")
        self.grok.poll.assert_not_called()
        self.core = Coordinator(self.db, self.adapters)
        self.grok.find_job.return_value = "job-recovered"
        reply = self.invoke(dict(stage="read", request_key="mail"))
        self.assertEqual(reply["status"], "succeeded")
        self.assertEqual(first["task_id"], reply["task_id"])
        self.grok.find_job.assert_called_with(first["task_id"])
        self.grok.poll.assert_called_with("job-recovered")
        self.grok.submit.assert_called_once()
        self.claude.submit.assert_not_called()

    def test_contradictions_never_become_optional_missing_evidence(self):
        good = dict(verified=False, server_effort_verified=False,
            evidence_source="official_grok_client_session", client_evidence_status="matched",
            client_model_matches_requested=True, client_effort_matches_requested=True,
            observed_model="grok-test", observed_effort="high")
        self.grok.poll.return_value["quality_verification"] = good
        first = self.invoke(send())
        self.assertIn("review_ref", first)
        self.assertTrue(first["quality_verification"]["client_record_verified"])
        cases = [dict(local_exit_confirmed=False), dict(exit_code=1), dict(exit_code=False),
                 dict(error="synthetic-private"), dict(content_status="refused"),
                 dict(truncated=True), dict(output_kind="partial"), dict(job_id="wrong"),
                 dict(provider="claude"), dict(task_id="wrong"), dict(quality_verification=None),
                 dict(release_basis="operator_confirmed"),
                 dict(output="TO: claude\nDo not share. Sample size 24"),
                 dict(output="TO: claude\nBearer synthetic-private"),
                 *(dict(quality_verification={**good, **bad}) for bad in (
                     dict(client_evidence_status="pending"), dict(client_evidence_status="mismatch"),
                     dict(client_evidence_status="unavailable"), dict(client_record_verified=False),
                     dict(evidence_source="self_report"), dict(verified=True),
                     dict(client_effort_matches_requested=False), dict(observed_effort=None),
                     dict(client_model_matches_requested=False), dict(model_usage_matches_requested=False)))]
        for n, change in enumerate(cases):
            with self.subTest(n=n), patch.dict(self.grok.poll.return_value, change):
                reply = self.invoke(send(str(n)))
                self.assertFalse(reply.get("mailbox_verified"))
                self.assertNotIn("review_ref", reply)
        self.claude.submit.assert_not_called()

    def test_claude_durable_answer_and_optional_session_policy(self):
        answer = self.claude.poll.return_value
        for bad in (dict(truncated=True), dict(quality_verification=None), dict(local_exit_confirmed=False)):
            with patch.dict(answer, bad):
                blocked = self.invoke(send("bad-" + next(iter(bad)), "claude"))
                self.assertNotIn("review_ref", blocked)
                self.assertFalse(blocked.get("mailbox_verified"))
        del answer["truncated"]  # Durable Claude only sets this on a cut body.
        answer["quality_verification"] = dict(model_usage_matches_requested=None, verified=False)
        reply = self.invoke(send("optional", "claude"))
        self.assertIn("review_ref", reply)
        self.assertIs(reply["truncated"], False)
        self.claude.session_evidence = True
        self.assertNotIn("review_ref", self.invoke(send("missing", "claude")))
        quality = answer["quality_verification"]
        quality.update(client_evidence_status="matched", session_cleanup="deletion_requested",
                       client_model_matches_requested=True, client_effort_matches_requested=True)
        reply = self.invoke(send("match", "claude"))
        self.assertEqual(reply["next_recipient"], "grok")
        quality["client_effort_matches_requested"] = False
        self.invoke(approve(reply), error=True)
        self.grok.submit.assert_not_called()

    def test_contradictory_poll_during_forward_invalidates_previous_read(self):
        first = self.invoke(send())
        read = _MailPort.read

        def race(port, provider, key):
            original = read(port, provider, key)
            with patch.dict(self.grok.poll.return_value, {"local_exit_confirmed": False}):
                port.core.result(provider, key)
            return original

        with patch.object(_MailPort, "read", race):
            self.assertEqual(self.invoke(approve(first), error=True), {"error": "mail_stale"})
        self.claude.submit.assert_not_called()

    def test_lost_opaque_binding_and_unsafe_adapter_data(self):
        first = self.invoke(send())
        self.grok.poll.side_effect = RuntimeError("synthetic-private")
        self.invoke(approve(first), error=True)
        self.grok.poll.side_effect = None
        with self.core._db() as conn:
            conn.execute("UPDATE requests SET job_id=? WHERE task_id=?", ("different", first["task_id"]))
        follow = self.invoke(dict(stage="read", request_key="mail"))
        self.assertEqual(follow["status"], "submission_uncertain")
        self.assertNotIn("output", follow)
        self.grok.submit.side_effect = lambda **kw: dict(status="queued", job_id="xai-synthetic-private")
        self.assertNotIn("review_ref", self.invoke(send("unsafe")))
        self.claude.submit.assert_not_called()

    def test_busy_provider_does_not_create_a_late_job_on_read_or_replay(self):
        slots = dict(grok=threading.BoundedSemaphore(0))
        first = handle(self.core, call(send()), submit_slots=slots)["result"]["structuredContent"]
        self.core = Coordinator(self.db, self.adapters)
        for reply in (first, self.invoke(dict(stage="read", request_key="mail")), self.invoke(send())):
            self.assertEqual((reply["status"], reply["reason"]), ("not_submitted", "provider_busy"))
        self.grok.submit.assert_not_called()
        self.grok.poll.assert_not_called()

    def test_saturated_mailbox_keeps_control_capacity_and_uses_provider_slots(self):
        pending, release = queue.Queue(), threading.Event()
        entered = {p: threading.Event() for p in self.adapters}

        def block(provider, task_id):
            entered[provider].set()
            release.wait(8)
            return dict(status="queued", job_id=task_id)

        for provider, adapter in self.adapters.items():
            adapter.submit.side_effect = lambda p=provider, **kw: block(p, kw["task_id"])
        out = OutputQueue({1, 2})
        server = threading.Thread(target=serve, args=(self.core, iter(pending.get, None), out),
                                  kwargs=dict(per_provider=1, control_workers=1))
        server.start()
        try:
            for i, provider in enumerate(self.adapters, 1):
                pending.put(json.dumps(call(send(provider, provider), i)))
                self.assertTrue(entered[provider].wait(3))
            pending.put(json.dumps(call(send("extra"), 3)))
            pending.put(json.dumps(call(dict(request_key="other", provider="grok", task="compare"),
                                        4, "collab_submit")))
            pending.put(json.dumps(call(dict(request_key="absent"), 5, "collab_check")))
            replies = {r["id"]: r for r in (out.items.get(timeout=3) for _ in range(3))}
            self.assertEqual(replies[3]["error"]["code"], -32000)
            self.assertEqual(replies[4]["error"]["code"], -32000)
            self.assertEqual(replies[5]["result"]["structuredContent"]["status"], "not_found")
        finally:
            release.set()
            pending.put(None)
            drained = out.completed.wait(8)
            server.join(4)
        self.assertTrue(drained)
        self.assertFalse(server.is_alive())


if __name__ == "__main__":
    unittest.main()
