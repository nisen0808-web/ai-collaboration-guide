"""Transaction, isolation and recovery tests without real client calls."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import team_mail as mail


class Port:
    def __init__(self, db):
        self.path = db
        self.jobs = {}
        self.calls = []
        self.checked = []

    @contextmanager
    def db(self):
        con = sqlite3.connect(self.path)
        con.row_factory = sqlite3.Row
        try:
            with con:
                yield con
        finally:
            con.close()

    def validate(self, text, recipients):
        self.checked.append((text, recipients))

    def send(self, provider, key, prompt):
        self.calls.append((provider, key, prompt))
        self.jobs[key] = dict(provider=provider, status="succeeded", task_id="task-" + key,
                              job_id=key, local_exit_confirmed=True, truncated=False,
                              mailbox_verified=True, output="TO: claude\nTotal 13\nLocal note")

    def read(self, provider, key):
        return self.jobs[key].copy()

    def accept(self, provider, key, item, conn):
        return conn.in_transaction and self.jobs[key] == item

    current = accept


class MailTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.port = Port(Path(tmp.name) / "ledger.db")

    def open(self, key="first", **extra):
        args = dict(stage="send", request_key=key, recipients=["grok", "claude"], message="Add 4 and 9")
        return mail.run(self.port, **{**args, **extra})

    def forward(self, first, **extra):
        args = dict(stage="forward", request_key=first["request_key"], approved=True,
                    turn=1, message="Subtract 3", review_ref=first["review_ref"], excerpt="Total 13")
        return mail.run(self.port, **{**args, **extra})

    def read(self, key="first", **extra):
        return mail.run(self.port, stage="read", request_key=key, **extra)

    def test_parallel_sends_and_replay(self):
        with ThreadPoolExecutor(6) as exe:
            replies = list(exe.map(lambda _: self.open(), range(10)))
        self.assertEqual(sum(not r["replayed"] for r in replies), 1)
        self.assertEqual(len(self.port.calls), 1)
        first = self.read()
        self.assertEqual(self.open()["review_ref"], first["review_ref"])
        self.forward(first)
        self.assertTrue(self.forward(first)["replayed"])
        self.assertEqual(len(self.port.calls), 2)
        self.assertNotIn("review_ref", self.read(turn=1))

    def test_restart_and_only_exact_approved_excerpt(self):
        first = self.open()
        old = self.port
        self.port = Port(old.path)
        self.port.jobs = old.jobs
        for bad in ("total 13", "TO: claude", "Total 13\nLocal note", "Total 13 "):
            with self.assertRaises(mail.Invalid):
                self.forward(first, excerpt=bad)
        self.assertEqual(self.port.calls, [])
        self.forward(first)
        prompt = self.port.calls[0][2]
        self.assertIn("Total 13", prompt)
        self.assertNotIn("Local note", prompt)
        self.assertNotIn("Add 4", prompt)
        self.assertNotIn("review_ref", self.read())

    def test_key_and_ticket_do_not_cross_threads(self):
        first = self.open()
        second = self.open("second")
        with self.assertRaisesRegex(mail.Invalid, "mail_stale"):
            self.forward(first, request_key="second")
        with self.assertRaisesRegex(mail.Invalid, "mail_conflict"):
            self.open(message="Changed message")
        self.assertNotEqual(first["review_ref"], second["review_ref"])
        self.assertEqual(len(self.port.calls), 2)

    def test_interruption_after_reservation_is_not_an_invitation_to_resubmit(self):
        with patch.object(self.port, "send", side_effect=TimeoutError) as send:
            self.assertEqual(self.open()["status"], "submission_uncertain")
            self.assertTrue(self.open()["replayed"])
            self.assertEqual(self.read()["status"], "submission_uncertain")
            send.assert_called_once()

    def test_lost_return_recovered_by_original_key(self):
        send = self.port.send

        def lost(*args):
            send(*args)
            raise ConnectionError()

        with patch.object(self.port, "send", side_effect=lost):
            first = self.open()
        self.assertEqual(self.read()["job_id"], first["job_id"])
        self.assertEqual(len(self.port.calls), 1)

    def test_observation_failure_after_dispatch_includes_original_coordinates(self):
        with patch.object(self.port, "current", side_effect=sqlite3.OperationalError("private")):
            failed = self.open()
        self.assertEqual((failed["status"], failed["request_key"], failed["turn"]),
                         ("submission_uncertain", "first", 1))
        self.assertNotIn("private", str(failed))
        self.assertIn("review_ref", self.read())
        self.assertEqual(len(self.port.calls), 1)

    def test_cannot_also_copy_the_unselected_body_into_host_message(self):
        first = self.open()
        with self.assertRaisesRegex(mail.Invalid, "mail_blocked"):
            self.forward(first, message="Check this:\r\nTotal 13\r\nLocal note")
        self.assertEqual(len(self.port.calls), 1)

    def test_changed_evidence_revokes_ticket(self):
        first = self.open()
        job = self.port.jobs[first["job_id"]]
        job.update(quality_verification={"source": "changed"})
        with self.assertRaisesRegex(mail.Invalid, "mail_stale"):
            self.forward(first)
        job.pop("quality_verification")
        self.assertNotEqual(self.read()["review_ref"], first["review_ref"])
        for flag in [dict(provider="claude"), dict(truncated=True), dict(local_exit_confirmed=False),
                     dict(status="failed"), dict(mailbox_verified=False), dict(job_id="changed")]:
            with patch.dict(job, flag):
                self.assertNotIn("review_ref", self.read())
        self.assertEqual(len(self.port.calls), 1)

    def test_outdated_observation_cannot_revive_an_invalidated_ticket(self):
        first = self.open()
        job = self.port.jobs[first["job_id"]]
        old = job.copy()
        job["mailbox_verified"] = False
        self.assertNotIn("review_ref", self.read())
        with patch.object(self.port, "read", return_value=old):
            stale = self.read()
            self.assertNotIn("review_ref", stale)
            self.assertNotIn("output", stale)
        job.update(old)
        self.assertNotEqual(self.read()["review_ref"], first["review_ref"])

    def test_non_routable_replies(self):
        first = self.open()
        job = self.port.jobs[first["job_id"]]
        for text in ("None", "TO: user\ntext", "TO: codex\ntext", "TO: none\ntext",
                     "TO: claude\nTO: grok\ntext", "TO: other\ntext", "TO: claude\n   ",
                     "TO: grok\nself", "irrelevant\nTO: claude\ntext",
                     "TO: claude\n**TO: user**\ntext", "TO: claude\n> TO： user\ntext",
                     "TO: claude\n\u200bTO: grok\ntext", "TO: claude\n(1) TO: user\ntext",
                     "TO: claude\n> 1. TO: grok\ntext", "TO: claude\nanswer. TO: user"):
            job["output"] = text
            self.assertNotIn("review_ref", self.read())
        self.assertNotIn("review_ref", self.open("private", recipients=["grok"]))
        self.assertNotIn("review_ref", self.open("once", max_hops=1))

    def test_invalid_inputs_have_no_side_effects(self):
        for bad in (dict(wait_seconds=True), dict(max_hops=9), dict(wait_seconds=31),
                    dict(recipients=["grok", "grok"]), dict(approved=True),
                    dict(message=" "), dict(message="a" * 4001), dict(message="\ud800"),
                    dict(message="access_token=not-a-token"), dict(key="ghp_"+"Q"*24),
                    dict(key="demo_xai-"+"z"*10)):
            with self.assertRaises(mail.Invalid):
                self.open(**bad)
        self.assertFalse(self.port.path.exists())
        self.assertFalse(self.port.calls)

    def test_no_secret_in_output(self):
        first = self.open()
        self.port.jobs[first["job_id"]]["output"] = "TO: claude\npassword=example123"
        reply = self.read()
        self.assertEqual(reply["error"], "mail_secret")
        self.assertNotIn("example123", str(reply))
        self.assertNotIn("review_ref", reply)

    def test_budget_reserved_even_when_uncertain(self):
        with patch.object(mail, "MAX_DAILY", 1):
            with patch.object(self.port, "send", side_effect=TimeoutError):
                self.open()
            with self.assertRaisesRegex(mail.Invalid, "mail_limit"):
                self.open("extra")
            self.assertTrue(self.open()["replayed"])
            self.open("other", recipients=["claude"])
            with self.port.db() as con:
                con.execute("UPDATE mail_turns SET reserved=reserved-86401")
            self.open("later")
        self.assertEqual(len(self.port.calls), 2)

    def test_credential_in_receipt_metadata_is_blocked(self):
        first = self.open()
        job = self.port.jobs[first["job_id"]]
        for field in ("job_id", "task_id", "quality_verification"):
            with patch.dict(job, {field: "xoxb-" + "z" * 15}):
                reply = self.read()
                self.assertEqual(reply["error"], "mail_secret")
                self.assertNotIn("z" * 15, str(reply))

    def test_only_one_wins_last_daily_slot(self):
        def start(i):
            try:
                return self.open("slot"+str(i))["status"]
            except mail.Invalid as exc:
                return exc.code
        with patch.object(mail, "MAX_DAILY", 1), ThreadPoolExecutor(5) as pool:
            results = list(pool.map(start, range(5)))
        self.assertEqual(results.count("mail_limit"), 4)
        self.assertEqual(len(self.port.calls), 1)

    def test_inline_wait_polls_only_the_original(self):
        with patch.object(self.port, "read", side_effect=[
                dict(provider="grok", status="running"),
                dict(provider="grok", status="queued"),
                dict(provider="grok", status="failed")]) as poll, patch.object(mail.time, "sleep"):
            self.assertEqual(self.open(wait_seconds=4)["status"], "failed")
            self.assertEqual(poll.call_count, 3)
            self.assertEqual(len(set(c.args for c in poll.call_args_list)), 1)
        self.assertEqual(len(self.port.calls), 1)
