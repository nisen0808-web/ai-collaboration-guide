"""Use disposable SQLite files only. No credentials or CLI launches."""
from pathlib import Path
import os
import sqlite3
import stat
import tempfile
import unittest

import ai_team
from ledger_privacy import checked_database


class LedgerPrivacy(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.db = self.root / "requests.sqlite3"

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
            with self.assertRaises(sqlite3.OperationalError):
                checked_database(self.db, create=True)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o644)
            self.root.chmod(0o700)
            self.assertEqual(checked_database(self.db), self.db)
            path.chmod(0o600)
        self.root.chmod(0o777)
        with self.assertRaises(sqlite3.OperationalError):
            checked_database(self.db)
