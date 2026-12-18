"""Only synthetic local state. No provider commands or live service."""
from contextlib import closing, redirect_stderr, redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
import uuid

import ai_team


class UpdateCheck(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name).resolve()
        self.main = self.data / "requests.sqlite3"
        self.claude = self.data / "claude-jobs" / "jobs.sqlite3"
        self.grok = self.data / "grok-jobs.sqlite3"
        self.claude.parent.mkdir(mode=0o700)
        ai_team.Coordinator(self.main)
        self.sql(self.claude, "CREATE TABLE jobs (id TEXT PRIMARY KEY,status TEXT,error TEXT)")
        self.sql(self.grok, ai_team.grok_ledger._SCHEMA)
        self.args = ["update-check", "--data-dir", str(self.data)]
        self.enterContext(patch.object(ai_team, "build_adapters", side_effect=AssertionError))
        self.enterContext(patch.object(ai_team.subprocess, "run", side_effect=AssertionError))

    @staticmethod
    def sql(path, query, *args):
        with closing(sqlite3.connect(path, timeout=0)) as con, con:
            con.execute(query, args)

    def sample(self, expected, seconds=0):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = ai_team.main([*self.args, "--wait-seconds", str(seconds)])
        self.assertEqual(code, 0 if expected == "observed_idle" else 1)
        self.assertEqual(err.getvalue(), "")
        text = out.getvalue()
        self.assertNotIn("sensitive", text)
        self.assertNotIn(self.data.name, text)
        report = json.loads(text)
        self.assertEqual(report["status"], expected)
        report.pop("waited_seconds")
        return report

    def receipt(self, provider, status, task="sensitive-task", job=None):
        self.sql(self.main, "INSERT INTO requests VALUES (?,?,?,?,?,?,?)",
                 "sensitive-key", "digest", task, provider, status, job, None)

    def image(self):
        return {path: path.read_bytes() for path in self.data.rglob("*") if path.is_file()}

    def test_never_creates_replaces_or_fixes_a_ledger(self):
        self.main.unlink()
        before = self.image()
        self.assertEqual(self.sample("unknown")["reason"], "ledger_unavailable")
        self.assertEqual(before, self.image())
        self.main.write_bytes(b"sensitive-corruption")
        before = self.image()
        self.sample("unknown")
        self.assertEqual(before, self.image())
        missing = self.data / "sensitive-missing"
        self.args[-1] = str(missing)
        self.sample("unknown")
        self.assertFalse(missing.exists())

    def test_idempotent_with_historical_completed_pair_and_error(self):
        self.receipt("pair", "pair_registered")
        self.sql(self.main, "INSERT INTO requests VALUES (?,?,?,?,?,?,?)",
                 "sensitive-failed", "digest", "sensitive-error", "claude", "not_submitted", None, "adapter_unavailable")
        self.sql(self.main, "INSERT INTO mailbox_checks VALUES ('sensitive-key','sensitive-token')")
        before = self.image()
        self.assertEqual(self.sample("observed_idle"), self.sample("observed_idle"))
        self.assertEqual(before, self.image())

    def test_dispatch_gap_and_pending_read_block(self):
        self.receipt("grok", "dispatching")
        self.assertEqual(self.sample("busy")["pending_dispatches"], 1)
        self.sql(self.main, "UPDATE requests SET status='failed'")
        self.sql(self.main, "INSERT INTO result_reads VALUES ('sensitive-key','sensitive-token')")
        before = self.image()
        self.assertEqual(self.sample("busy")["pending_reads"], 1)
        self.assertEqual(before, self.image())

    def test_stale_single_receipt_requires_its_own_job(self):
        self.receipt("claude", "queued", job="sensitive-task")
        self.assertEqual(self.sample("busy")["unresolved"], 1)
        self.sql(self.claude, "INSERT INTO jobs VALUES ('sensitive-task','running',NULL)")
        self.assertEqual(self.sample("busy")["claude_slots"], 1)
        self.sql(self.claude, "UPDATE jobs SET status='finished_uncertain',error='process_exit_unconfirmed'")
        self.assertEqual(self.sample("busy")["claude_slots"], 1)
        self.sql(self.claude, "UPDATE jobs SET status='succeeded',error=NULL")
        self.sample("observed_idle")
        self.sql(self.main, "UPDATE requests SET status='submission_uncertain',job_id=NULL")
        self.assertEqual(self.sample("busy")["unresolved"], 1)

    def test_grok_receipt_must_bind_task_and_agree_with_state(self):
        job = str(uuid.uuid4())
        self.receipt("grok", "running", job=job)
        payload = json.dumps({"status":"succeeded", "job_id":job, "output":"sensitive-answer"})
        self.sql(self.grok, "INSERT INTO jobs VALUES (?, ?, 'digest', 'succeeded', NULL, NULL, ?)",
                 job, "wrong-key", payload)
        self.assertEqual(self.sample("busy")["unresolved"], 1)
        self.sql(self.grok, "UPDATE jobs SET task_key=?", hashlib.sha256(b"sensitive-task").hexdigest())
        report = self.sample("observed_idle")
        self.assertNotIn(job, str(report))
        self.sql(self.grok, "UPDATE jobs SET result_json='{}'")
        self.assertEqual(self.sample("busy")["grok_slots"], 1)

    def test_stops_on_malformed_record_and_unknown_status(self):
        self.receipt("claude", "sensitive-status")
        self.assertEqual(self.sample("busy")["unresolved"], 1)
        self.sql(self.grok, "DROP TABLE jobs")
        self.sample("unknown")

    def test_wait_rechecks_then_releases_all_readers(self):
        self.sql(self.claude, "INSERT INTO jobs VALUES ('sensitive-task','reserved',NULL)")
        def finish(seconds):
            self.assertEqual(seconds, 1)
            self.sql(self.claude, "UPDATE jobs SET status='failed'")
            for path in (self.main, self.claude, self.grok):
                self.sql(path, "BEGIN EXCLUSIVE")
        with patch.object(ai_team.time, "sleep", side_effect=finish) as wait:
            self.sample("observed_idle", seconds=60)
        wait.assert_called_once()

    def test_wait_is_bounded_and_never_clears_a_lock(self):
        now = [0]
        def advance(seconds):
            now[0] += seconds
        with closing(sqlite3.connect(self.main)) as con:
            con.execute("BEGIN EXCLUSIVE")
            with patch.object(ai_team.time, "monotonic", lambda: now[0]), patch.object(ai_team.time, "sleep", advance):
                self.assertEqual(self.sample("busy", 4)["reason"], "ledger_busy")
            self.assertEqual(now[0], 4)
            self.assertTrue(con.in_transaction)

    def test_commit_during_observation_never_reports_idle(self):
        previous = ai_team.grok_ledger._Ledger._active_rows
        def race(con):
            self.sql(self.claude, "INSERT INTO jobs VALUES ('sensitive-task','running',NULL)")
            return previous(con)
        with patch.object(ai_team.grok_ledger._Ledger, "_active_rows", race):
            self.assertEqual(self.sample("busy")["reason"], "ledger_changed")

    def test_conflicting_late_receipt_blocks_even_with_known_job(self):
        self.receipt("claude", "submission_uncertain", job="sensitive-task")
        self.sql(self.claude, "INSERT INTO jobs VALUES ('sensitive-task','succeeded',NULL)")
        self.sql(self.main, "UPDATE requests SET reason='receipt_conflict'")
        self.assertEqual(self.sample("busy")["unresolved"], 1)
        self.sql(self.main, "UPDATE requests SET status='succeeded'")
        self.assertEqual(self.sample("busy")["unresolved"], 1)

    def test_wal_never_creates_read_sidecars(self):
        self.sql(self.main, "PRAGMA journal_mode=WAL")
        before = self.image()
        self.sample("unknown")
        self.assertEqual(self.image(), before)

    def test_rejects_invalid_wait(self):
        for value in ("-1", "3601", "3.5"):
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
                ai_team.main([*self.args, "--wait-seconds", value])
            self.assertEqual(error.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
