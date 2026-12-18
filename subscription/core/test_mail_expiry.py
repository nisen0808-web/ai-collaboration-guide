"""Read-only mailbox recovery against a disposable ledger and fake clients."""
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from coordinator import Coordinator
from mcp_stdio import handle
from test_mailport import approve, call, send


class MailExpiryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "requests.db"
        self.adapters = {name: Mock() for name in ("grok", "claude")}
        for adapter in self.adapters.values():
            adapter.submit.side_effect = lambda **kw: dict(status="queued", job_id=kw["task_id"])
            adapter.poll.return_value = dict(status="succeeded", local_exit_confirmed=True,
                                             truncated=False, output="TO: claude\nSample size 24")
        self.core = Coordinator(self.db, self.adapters)
        self.args = dict(stage="read", request_key="mail", after_expiry=True)

    def recover(self, *, error=None, **changes):
        before = self.db.read_bytes()
        calls = [list(adapter.mock_calls) for adapter in self.adapters.values()]
        with patch.object(self.core, "_db", side_effect=AssertionError("write connection")):
            result = handle(self.core, call({**self.args, **changes}))["result"]
        self.assertEqual(self.db.read_bytes(), before)
        self.assertEqual([adapter.mock_calls for adapter in self.adapters.values()], calls)
        self.assertEqual(result["isError"], bool(error))
        content = result["structuredContent"]
        if error:
            self.assertEqual(content, {"error": error})
        else:
            self.assertIs(content["after_expiry"], True)
            self.assertIs(content["resubmit"], False)
            self.assertIs(content["refreshed"], False)
            self.assertIs(content["continue_independent"], True)
            self.assertEqual(content["continuation"]["host_action"], "continue_independent")
            self.assertEqual(content["continuation"]["review"], [])
            if content["status"] != "not_found":
                self.assertIs(content["mailbox_verified"], False)
                self.assertIsNone(content["summary"]["final_reply"])
                self.assertEqual(content["progress"]["verified_count"], 0)
            for field in ("review_ref", "next_recipient", "handoff", "approved", "output",
                          "job_id", "task_id", "client_key", "proof", "mb-", "synthetic-private"):
                self.assertNotIn(field, json.dumps(result))
        return content

    def test_no_approval_before_send_no_new_table_or_guessing(self):
        self.assertEqual(self.recover()["status"], "not_found")
        self.core.mailbox(**send("different"))
        self.assertEqual(self.recover()["status"], "not_found")

    def test_reject_any_other_option_or_action(self):
        for change in (send(), dict(stage="forward"), dict(approved=True), dict(turn=1),
                       dict(wait_seconds=0), dict(wait_seconds=1), dict(after_expiry=False),
                       dict(after_expiry=1), dict(after_expiry="true")):
            with self.subTest(change=change):
                self.recover(error="invalid_mail", **change)

    def test_expired_forward_no_ticket_or_second_job(self):
        first = self.core.mailbox(**send(), relay_messages=["Check the estimate."])
        self.assertIn("handoff", first)
        self.core = Coordinator(self.db, self.adapters)
        reply = self.recover()
        self.assertEqual(reply, self.recover())
        self.assertEqual((reply["turn"], reply["provider"], reply["status"]), (1, "grok", "succeeded"))
        self.assertEqual(reply["progress"]["state"], "incomplete")
        self.assertNotIn(first["review_ref"], json.dumps(reply))
        self.adapters["claude"].submit.assert_not_called()

    def test_forward_already_queued_track_latest_not_previous(self):
        first = self.core.mailbox(**send())
        self.adapters["claude"].poll.return_value = dict(status="running")
        self.core.mailbox(**approve(first))
        reply = self.recover()
        self.assertEqual((reply["turn"], reply["provider"]), (2, "claude"))
        self.assertEqual(reply["progress"]["state"], "waiting")
        self.assertEqual(reply["continuation"]["track_original"], ["claude"])
        self.assertEqual([item["status"] for item in reply["progress"]["turns"]],
                         ["succeeded", "running"])
        self.assertEqual(reply["summary"]["missing_turns"], [1, 2])
        for adapter in self.adapters.values():
            adapter.submit.assert_called_once()

    def test_busy_without_job_stays_skipped(self):
        self.core.mailbox(**send(), slots={"grok": threading.BoundedSemaphore(0)})
        reply = self.recover()
        self.assertEqual((reply["status"], reply["reason"]), ("not_submitted", "provider_busy"))
        self.assertEqual(reply["progress"]["state"], "stopped")
        self.assertEqual(reply["continuation"]["skip"], {"grok": "not_submitted"})
        self.adapters["grok"].submit.assert_not_called()

    def test_busy_with_an_existing_job_is_uncertain(self):
        self.core.mailbox(**send())
        with self.core._db() as con:
            con.execute("UPDATE mail_turns SET busy=1")
        self.assertEqual(self.recover()["status"], "submission_uncertain")

    def test_receipt_diagnostic_uses_only_official_fixed_codes(self):
        self.adapters["grok"].submit.side_effect = None
        self.adapters["grok"].submit.return_value = dict(status="not_submitted", reason="login_required")
        self.core.mailbox(**send())
        self.assertEqual(self.recover()["reason"], "login_required")
        with self.core._db() as con:
            con.execute("UPDATE requests SET reason='synthetic-private'")
        self.assertNotIn("reason", self.recover())

    def test_changed_or_lost_binding_never_proves_nothing_was_sent(self):
        self.core.mailbox(**send())
        for sql in ("UPDATE requests SET job_id='synthetic-private'", "DELETE FROM requests"):
            with self.core._db() as con:
                con.execute(sql)
            self.assertEqual(self.recover()["status"], "submission_uncertain")

    def test_concurrent_read_does_not_present_old_success(self):
        self.core.mailbox(**send())
        with self.core._db() as con:
            con.execute("INSERT INTO result_reads SELECT request_key, 'synthetic-private' FROM requests")
        self.assertEqual(self.recover()["status"], "submission_uncertain")


if __name__ == "__main__":
    unittest.main()
