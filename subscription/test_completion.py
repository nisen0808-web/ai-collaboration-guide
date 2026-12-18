"""Disposable event stores and mocked desktop APIs. No provider process or real UI."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import uuid

import completion
import desktop_notice


class Completions(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.claude = self.root / "claude-jobs"
        self.claude.mkdir()
        self.db = self.root / "completion.sqlite3"
        self.job = uuid.uuid4().hex
        self.show = Mock()
        self.enterContext(patch.object(desktop_notice, "show", self.show))

    def read(self, **options):
        return completion.events(self.root, {"claude": self.job}, **options)

    def test_wait_preserves_cursor_and_recovers_after_brief_contention(self):
        for code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED | 0x100):
            error = sqlite3.OperationalError("synthetic lock")
            error.sqlite_errorcode = code
            notices = [{"seq": 8, "provider": "claude", "status": "succeeded"}]
            with self.subTest(code=code), patch.object(completion, "_read", side_effect=[error, notices]) as read, \
                    patch.object(completion, "time") as clock:
                clock.monotonic.side_effect = [0, 0.1, 0.2]
                self.assertEqual(self.read(after=7, seconds=1),
                                 {"events": notices, "cursor": 8, "timed_out": False})
                self.assertEqual(read.call_count, 2)
                self.assertEqual(read.call_args_list[0], read.call_args_list[1])
                clock.sleep.assert_called_once_with(0.1)

    def test_wait_never_retries_permissions_corruption_or_zero_wait(self):
        for seconds, code in ((1, sqlite3.SQLITE_PERM), (1, sqlite3.SQLITE_CORRUPT),
                              (1, None), (0, sqlite3.SQLITE_BUSY)):
            error = sqlite3.OperationalError("synthetic")
            error.sqlite_errorcode = code
            with self.subTest(code=code), patch.object(completion, "_read", side_effect=error) as read, \
                    patch.object(completion, "time") as clock:
                clock.monotonic.return_value = 0
                self.assertEqual(self.read(seconds=seconds, after=7), {
                    "events": [], "cursor": 7, "timed_out": False, "error": "notification_unavailable"})
                read.assert_called_once()
                clock.sleep.assert_not_called()

    def test_lock_wait_does_not_restart_deadline(self):
        error = sqlite3.OperationalError("synthetic")
        error.sqlite_errorcode = sqlite3.SQLITE_BUSY
        with patch.object(completion, "_read", side_effect=error) as read, \
                patch.object(completion, "time") as clock:
            clock.monotonic.side_effect = [0, 0.2, 0.3, 0.98, 1.01]
            reply = self.read(seconds=1, after=7)
            self.assertEqual((reply["error"], reply["cursor"]), ("notification_unavailable", 7))
            self.assertEqual(read.call_count, 2)
            self.assertAlmostEqual(clock.sleep.call_args.args[0], 0.02)

    def test_missing_and_empty_reads_leave_no_files(self):
        self.assertEqual(self.read(after=3), {"events": [], "cursor": 3, "timed_out": True})
        self.assertEqual(completion.events(self.root, {}, 0, 0)["events"], [])
        self.assertEqual(list(self.root.iterdir()), [self.claude])

    def test_cross_process_cursor_and_scope(self):
        jobs = {"claude": self.job, "grok": str(uuid.uuid4())}
        script = ("from completion import worker_done; import sys; "
                  "sys.exit(0 if worker_done('grok',sys.argv[1],sys.argv[2],'incomplete') else 1)")
        proc = subprocess.Popen([sys.executable, "-B", "-c", script, str(self.root), jobs["grok"]],
                                cwd=Path(__file__).resolve().parent)
        with proc:
            event = completion.events(self.root, jobs, seconds=5)
            self.assertEqual(proc.wait(timeout=5), 0)
        self.assertFalse(event["timed_out"])
        self.assertEqual(event["events"], [{"provider": "grok", "status": "incomplete", "seq": event["cursor"]}])
        self.assertEqual(self.read()["events"], [])
        self.assertTrue(completion.worker_done("claude", self.claude, self.job, "succeeded"))
        later = completion.events(self.root, jobs, event["cursor"])
        self.assertEqual(later["events"], [{"provider": "claude", "status": "succeeded", "seq": later["cursor"]}])
        self.assertTrue(completion.events(self.root, jobs, later["cursor"])["timed_out"])
        self.assertEqual(completion.events(self.root, jobs)["events"], event["events"] + later["events"])
        self.show.assert_not_called()
        for job in jobs.values():
            self.assertNotIn(job.encode(), self.db.read_bytes())
            self.assertNotIn(job, json.dumps(later))

    def test_provider_is_part_of_binding(self):
        self.assertTrue(completion.worker_done("grok", self.root, self.job, "failed"))
        self.assertEqual(self.read()["events"], [])
        self.assertTrue(completion.worker_done("claude", self.claude, self.job, "succeeded"))
        self.assertEqual(self.read()["events"][0]["status"], "succeeded")

    def test_concurrent_first_writes_and_desktop_once(self):
        def finish(_):
            return completion.worker_done("claude", self.claude, self.job, "failed", desktop_notify=True)
        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(sum(pool.map(finish, range(8))), 1)
        self.assertFalse(completion.worker_done("claude", self.claude, self.job, "succeeded", desktop_notify=True))
        self.assertEqual([e["status"] for e in self.read()["events"]], ["failed"])
        self.show.assert_called_once_with("claude", "failed")

    def test_desktop_is_optional_and_after_commit(self):
        observed = []

        def broken(*args):
            observed.append(self.read()["events"][0]["status"])
            raise OSError("private detail")

        self.show.side_effect = broken
        self.assertTrue(completion.worker_done("claude", self.claude, self.job, "refused", desktop_notify=True))
        self.assertTrue(completion.worker_done("grok", self.root, "second", "not_submitted", desktop_notify="yes"))
        self.assertEqual(self.show.call_count, 1)
        self.assertEqual(observed, ["refused"])
        self.assertNotIn("private detail", str(self.read()))

    def test_invalid_input_never_opens_store_or_ui(self):
        for provider, state, ident, outcome in (
                ("other", self.root, self.job, "failed"), ("claude", self.root, self.job, "failed"),
                ("claude", self.claude, "", "failed"), ("grok", self.root, self.job, "running"),
                ("grok", self.root, self.job, "private detail"), ("grok", self.root, self.job, [])):
            self.assertFalse(completion.worker_done(provider, state, ident, outcome, desktop_notify=True))
        self.show.assert_not_called()
        for args in ({"after": True}, {"after": -1}, {"after": 2**63}, {"seconds": False},
                     {"seconds": 46}, {"seconds": -1}, {"seconds": 1.2}):
            with self.assertRaises(ValueError):
                self.read(**args)
        for ids in ({"grok": ""}, {"other": self.job}, {"claude": "a" * 257}, None):
            with self.assertRaises(ValueError):
                completion.events(self.root, ids)
        self.assertFalse(self.db.exists())

    def test_corrupt_record_never_echoes_content(self):
        self.assertTrue(completion.worker_done("claude", self.claude, self.job, "submission_uncertain"))
        self.assertEqual(self.read()["events"][0]["status"], "submission_uncertain")
        with closing(sqlite3.connect(self.db)) as con:
            con.execute("UPDATE completions SET status='private detail'")
            con.commit()
        self.assertEqual(self.read(), {"cursor": 0, "events": [], "timed_out": False,
                                       "error": "notification_unavailable"})

    def test_ledger_unavailable_does_not_launch_ui_or_modify_other_files(self):
        self.db.mkdir()
        self.assertFalse(completion.worker_done("claude", self.claude, self.job, "failed", desktop_notify=True))
        self.assertEqual(self.read(after=2)["error"], "notification_unavailable")
        self.show.assert_not_called()
        self.assertTrue(self.db.is_dir())

    @unittest.skipUnless(os.name == "posix", "POSIX file permissions")
    def test_permissions(self):
        self.root.chmod(0o755)
        self.assertTrue(completion.worker_done("claude", self.claude, self.job, "failed"))
        self.assertEqual(stat.S_IMODE(self.db.stat().st_mode), 0o600)
        self.db.chmod(0o644)
        self.assertFalse(completion.worker_done("grok", self.root, self.job, "failed"))
        self.assertEqual(self.read()["error"], "notification_unavailable")


class DesktopNotice(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(sys, "platform", "win32"))
        self.user, self.shell = Mock(), Mock()
        self.user.LoadIconW.return_value = 5
        self.user.CreateWindowExW.return_value = 123
        self.notify = self.shell.Shell_NotifyIconW
        self.notify.return_value = 1
        self.dll = self.enterContext(patch.object(desktop_notice.ct, "WinDLL", create=True,
            side_effect={"user32": self.user, "shell32": self.shell}.__getitem__))
        self.sleep = self.enterContext(patch.object(desktop_notice.time, "sleep"))

    def test_silent_no_actions_cleanup(self):
        self.assertTrue(desktop_notice.show("claude", "succeeded"))
        self.assertEqual([c.args[0] for c in self.notify.call_args_list], [0, 2])
        data = self.notify.call_args_list[0].args[1]._obj
        self.assertEqual((data.szInfoTitle, data.szInfo), ("Claude", desktop_notice._TEXT["succeeded"]))
        self.assertEqual((data.szTip, data.uCallbackMessage, data.uFlags & 1), ("", 0, 0))
        self.assertTrue(data.dwInfoFlags & 0x10)
        self.assertTrue(data.dwInfoFlags & 0x80)
        self.assertEqual(self.user.CreateWindowExW.call_args.args[8], -3)
        self.user.DestroyWindow.assert_called_once_with(123)

    def test_unknown_or_non_windows_never_opens_ui(self):
        self.assertEqual(set(desktop_notice._TEXT), set(completion._STATES))
        for p, status in (("other", "failed"), ("claude", "private detail"), ("grok", "running")):
            self.assertFalse(desktop_notice.show(p, status))
        with patch.object(sys, "platform", "linux"):
            self.assertFalse(desktop_notice.show("grok", "failed"))
        self.dll.assert_not_called()

    def test_shell_rejection_and_interruption(self):
        self.notify.return_value = 0
        self.assertFalse(desktop_notice.show("grok", "failed"))
        self.sleep.assert_not_called()
        self.user.DestroyWindow.assert_called_once_with(123)
        self.notify.return_value = 1
        self.sleep.side_effect = OSError()
        self.assertFalse(desktop_notice.show("grok", "failed"))
        self.assertEqual([c.args[0] for c in self.notify.call_args_list], [0, 0, 2])
        self.assertEqual(self.user.DestroyWindow.call_count, 2)
