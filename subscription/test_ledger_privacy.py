"""Use disposable SQLite files only. No credentials or CLI launches."""
from contextlib import redirect_stderr, redirect_stdout
import io
from pathlib import Path
import os
import sqlite3
import stat
import tempfile
import unittest
from unittest.mock import patch

import ai_team
from ledger_privacy import LedgerPermissionError, checked_database


class LedgerPrivacy(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.db = self.root / "requests.sqlite3"

    def test_temporary_zero_link_sidecar_only(self):
        import os
        if os.name != "nt":
            self.skipTest("Windows pending delete only")
        from types import SimpleNamespace
        from unittest.mock import Mock
        from ledger_privacy import _sidecar_stat as check
        zero = SimpleNamespace(st_mode=stat.S_IFREG, st_nlink=0)
        good = SimpleNamespace(st_mode=stat.S_IFREG, st_nlink=1)
        for event in (good, FileNotFoundError()):
            p = Mock()
            p.lstat.side_effect = [zero, event]
            if event is good:
                self.assertIs(check(p), good)
            else:
                with self.assertRaises(FileNotFoundError):
                    check(p)
            self.assertEqual(p.lstat.call_count, 2)
        for bad in (SimpleNamespace(st_mode=stat.S_IFREG, st_nlink=2),
                    SimpleNamespace(st_mode=stat.S_IFREG, st_nlink=0, st_file_attributes=0x400),
                    SimpleNamespace(st_mode=stat.S_IFDIR, st_nlink=0)):
            p = Mock()
            p.lstat.return_value = bad
            self.assertIs(check(p), bad)
            p.lstat.assert_called_once()
        p = Mock()
        p.lstat.return_value = zero
        self.assertIs(check(p), zero)
        self.assertEqual(p.lstat.call_count, 4)

    def failed_start(self):
        out, err = io.StringIO(), io.StringIO()
        with patch.object(ai_team, "build_adapters", return_value={}), \
             patch.object(ai_team, "serve") as serve, redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(ai_team.main(["serve", "--data-dir", str(self.root)]), 1)
        serve.assert_not_called()
        self.assertEqual(out.getvalue(), "")
        self.assertNotIn(str(self.root), err.getvalue())
        return err.getvalue()

    def test_only_explicit_ledger_permission_errors_get_recovery_advice(self):
        for error in (LedgerPermissionError, sqlite3.OperationalError, PermissionError):
            with self.subTest(error=error), \
                 patch.object(ai_team, "Coordinator", side_effect=error("synthetic private detail")):
                message = self.failed_start()
                self.assertNotIn("synthetic private detail", message)
                for token in ("unsafe_ledger_permissions", "0700", "0600"):
                    self.assertEqual(token in message, error is LedgerPermissionError)

    def test_access_denial_is_distinct_from_windows_sharing_and_lock_errors(self):
        for code in (None, 5, 32, 33):
            denied = PermissionError("private OS detail")
            if code is not None:
                denied.winerror = code
            with self.subTest(code=code), patch("ledger_privacy.os.open", side_effect=denied):
                message = self.failed_start()
                self.assertEqual("unsafe_ledger_permissions" in message, code in (None, 5))
                self.assertNotIn("private OS detail", message)
        self.assertFalse(self.db.exists())

    def test_explicit_sqlite_denial_is_distinct_from_busy_and_ambiguous_errors(self):
        for code, explicit in ((sqlite3.SQLITE_PERM, True), (sqlite3.SQLITE_READONLY_DIRECTORY, True),
                               (sqlite3.SQLITE_CANTOPEN, False), (sqlite3.SQLITE_READONLY, False),
                               (sqlite3.SQLITE_BUSY, False)):
            error = sqlite3.OperationalError("private database detail")
            error.sqlite_errorcode = code
            with self.subTest(code=code), patch.object(ai_team, "Coordinator", side_effect=error):
                message = self.failed_start()
                self.assertEqual("unsafe_ledger_permissions" in message, explicit)
                self.assertNotIn("private database detail", message)
                self.assertEqual(ai_team._setup_issue(error) == "unsafe_ledger_permissions", explicit)

    def test_one_unsafe_provider_does_not_block_the_other(self):
        err = io.StringIO()
        with patch.object(ai_team, "executable", return_value="/synthetic/client"), \
             patch.object(ai_team, "ClaudeAdapter", return_value=object()), \
             patch.object(ai_team, "GrokAdapter", side_effect=LedgerPermissionError("private detail")), \
             patch.object(ai_team, "serve") as serve, patch.object(ai_team.sys, "stdin", io.StringIO()), \
             redirect_stdout(io.StringIO()), redirect_stderr(err):
            self.assertEqual(ai_team.main(["serve", "--data-dir", str(self.root)]), 0)
        providers = serve.call_args.args[0].status()["providers"]
        self.assertTrue(providers["claude"]["configured"])
        self.assertFalse(providers["grok"]["configured"])
        self.assertEqual(providers["grok"]["setup_issue"], "unsafe_ledger_permissions")
        self.assertIn("unsafe_ledger_permissions", err.getvalue())
        self.assertNotIn("private detail", err.getvalue())
        self.assertNotIn(str(self.root), err.getvalue())

    def test_check_does_not_create_or_redirect_an_absent_ledger(self):
        with self.assertRaises(sqlite3.OperationalError):
            checked_database(self.db)
        self.assertFalse(self.db.exists())
        self.db.mkdir()
        with self.assertRaises(sqlite3.OperationalError):
            checked_database(self.db, create=True)

    def test_existing_link_does_not_expose_another_file(self):
        other = self.root / "other"
        other.write_bytes(b"fixture")
        try:
            os.link(other, self.db)
        except OSError:
            self.skipTest("hard links unavailable")
        with self.assertRaises(sqlite3.OperationalError):
            ai_team.Coordinator(self.db)
        self.assertNotIn("unsafe_ledger_permissions", self.failed_start())
        self.assertEqual(other.read_bytes(), b"fixture")

    @unittest.skipUnless(os.name == "posix", "POSIX file permissions")
    def test_private_creation_in_existing_755_root_with_permissive_umask(self):
        self.root.chmod(0o755)
        previous = os.umask(0)
        try:
            core = ai_team.Coordinator(self.db)
            ledger = ai_team.grok_ledger._Ledger(self.root)
            self.assertEqual(os.umask(0), 0)
        finally:
            os.umask(previous)
        for db in (Path(core.path), ledger.db):
            self.assertEqual(stat.S_IMODE(db.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.root.stat().st_mode), 0o755)

    @unittest.skipUnless(os.name == "posix", "POSIX file permissions")
    def test_legacy_ledger_or_sidecar_requires_private_parent(self):
        self.db.touch(mode=0o600)
        for path in (self.db, *(Path(str(self.db) + s) for s in ("-journal", "-wal", "-shm"))):
            path.touch()
            path.chmod(0o644)
            self.root.chmod(0o755)
            with self.assertRaises(LedgerPermissionError):
                checked_database(self.db, create=True)
            self.assertIn("unsafe_ledger_permissions", self.failed_start())
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o644)
            self.assertEqual(stat.S_IMODE(self.root.stat().st_mode), 0o755)
            self.root.chmod(0o700)
            self.assertEqual(checked_database(self.db), self.db)
            path.chmod(0o600)
        self.root.chmod(0o777)
        with self.assertRaises(LedgerPermissionError):
            checked_database(self.db)
        self.assertIn("unsafe_ledger_permissions", self.failed_start())
