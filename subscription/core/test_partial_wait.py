"""Temporary ledgers only. Waiting must never call a provider."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from coordinator import Coordinator, InputError, completion
from mcp_stdio import handle


class PartialWait(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.adapters = {"claude": Mock(), "grok": Mock()}
        self.core = Coordinator(self.root / "db", self.adapters)
        self.key = "private-batch"
        # Reserve the pair without starting either worker. Supply receipts
        # and events in a deterministic order, including late conflicts.
        with patch.object(self.core, "_start_pair"):
            pair = self.core.submit_pair("left", "right", self.key, True)
        self.keys = {p: m["request_key"] for p, m in pair["members"].items()}

    def tearDown(self):
        for adapter in self.adapters.values():
            self.assertEqual(adapter.mock_calls, [])

    def receipt(self, provider, job, status="queued", reason=None):
        with self.core._db() as conn:
            conn.execute("UPDATE requests SET status=?, job_id=?, reason=? WHERE request_key=?",
                         (status, job, reason, self.keys[provider]))

    def notice(self, provider, job, status):
        directory = self.root / "claude-jobs" if provider == "claude" else self.root
        self.assertTrue(completion.worker_done(provider, directory, job, status))

    @staticmethod
    def pending(after=0):
        return dict(events=[], cursor=after, timed_out=False, error="receipt_pending")

    def test_preview_is_immediate_and_recovery_returns_both_in_original_order(self):
        self.receipt("claude", None, "submission_uncertain")
        self.receipt("grok", "private-right")
        self.notice("grok", "unrelated", "failed")
        self.notice("claude", "private-left", "refused")
        self.notice("grok", "private-right", "succeeded")
        right = dict(seq=3, provider="grok", status="succeeded")
        args = dict(request_key=self.key, after=1, seconds=45)
        with patch.object(completion, "events", wraps=completion.events) as read:
            response = handle(self.core, dict(jsonrpc="2.0", id=1, method="tools/call",
                              params=dict(name="collab_wait", arguments=args)))["result"]
            read.assert_called_once_with(self.root, {"grok": "private-right"}, 1, 0)
        self.assertNotIn("private", str(response))
        preview = dict(self.pending(1), partial_events=[right])
        self.assertEqual(response["structuredContent"], preview)
        self.assertEqual(self.core.wait(**args), preview)
        self.assertEqual(self.core.wait(self.key, after=3), self.pending(3))
        self.assertEqual(self.core.wait(self.keys["grok"]), dict(events=[right], cursor=3, timed_out=False))
        self.receipt("claude", "private-left")
        left = dict(seq=2, provider="claude", status="refused")
        recovered = self.core.wait(self.key, after=preview["cursor"])
        self.assertEqual(recovered, dict(events=[left, right], cursor=3, timed_out=False))
        self.assertEqual(self.core.wait(self.key, after=recovered["cursor"]),
                         dict(events=[], cursor=3, timed_out=True))

    def test_conflicted_sibling_never_contributes_a_notice(self):
        self.receipt("grok", "duplicate", "submission_uncertain", "receipt_conflict")
        self.receipt("claude", "safe")
        self.notice("grok", "duplicate", "succeeded")
        self.notice("claude", "safe", "failed")
        self.assertEqual(self.core.wait(self.keys["grok"]), self.pending())
        self.assertEqual(self.core.wait(self.key), dict(self.pending(), partial_events=[
            dict(seq=2, provider="claude", status="failed")]))

    def test_conflict_during_read_discards_the_preview(self):
        self.receipt("grok", "claimed")
        self.notice("grok", "claimed", "succeeded")
        read = completion.events

        def conflict(*args):
            reply = read(*args)
            with self.core._db() as conn:
                conn.execute("INSERT INTO requests VALUES "
                             "('other','digest','other-task','grok','queued','claimed',NULL)")
            return reply

        with patch.object(completion, "events", side_effect=conflict) as lookup:
            self.assertEqual(self.core.wait(self.key), self.pending())
            lookup.assert_called_once()
        self.assertEqual(self.core.wait(self.key), self.pending())

    def test_no_binding_skips_event_store_and_missing_key_is_rejected(self):
        with patch.object(completion, "events") as lookup:
            self.assertEqual(self.core.wait(self.key, after=7, seconds=45), self.pending(7))
            self.assertEqual(self.core.wait(self.keys["grok"]), self.pending())
            with self.assertRaisesRegex(InputError, "unknown request"):
                self.core.wait("unknown")
            lookup.assert_not_called()

    def test_missing_or_unavailable_notice_preserves_pending_receipt(self):
        self.receipt("claude", "bound")
        self.assertEqual(self.core.wait(self.key), self.pending())
        self.assertFalse((self.root / "completion.sqlite3").exists())
        with patch.object(completion, "events", side_effect=OSError("private failure")):
            self.assertEqual(self.core.wait(self.key), self.pending())

    def test_definite_non_submission_does_not_hold_back_peer_cursor(self):
        self.receipt("grok", None, "not_submitted")
        self.receipt("claude", "bound")
        self.notice("claude", "bound", "succeeded")
        self.assertEqual(self.core.wait(self.key), dict(events=[
            dict(seq=1, provider="claude", status="succeeded")], cursor=1, timed_out=False))
        self.receipt("claude", None, "not_submitted")
        self.assertEqual(self.core.wait(self.key), dict(self.pending(), error="not_submitted"))
