"""Open only user-owned ledgers in trusted directories on POSIX.

The caller still needs a trusted location and appropriate Windows ACLs.
Never change the process-wide umask or alter permissions on existing files.
"""
from __future__ import annotations

import os
from pathlib import Path
import sqlite3
import stat
import time


class LedgerPermissionError(sqlite3.OperationalError):
    """The ledger failed owner/mode validation or the OS denied access."""


def ledger_permission_issue(error: Exception) -> bool:
    """Recognize explicit denials only. CANTOPEN and READONLY are ambiguous."""
    return isinstance(error, LedgerPermissionError) or (
        isinstance(error, sqlite3.Error) and getattr(error, "sqlite_errorcode", None)
        in (sqlite3.SQLITE_PERM, sqlite3.SQLITE_READONLY_DIRECTORY)
    )


def _sidecar_stat(path):
    """Windows may briefly report zero links as SQLite deletes a WAL or SHM file."""
    info = path.lstat()
    for delay in (0.002, 0.004, 0.008):
        if (os.name != "nt" or info.st_nlink != 0 or not stat.S_ISREG(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & 0x400):
            break
        time.sleep(delay)
        info = path.lstat()
    return info


def checked_database(db: Path, *, create: bool = False) -> Path:
    """Pre-create owner-only, then use SQLite mode=rw or mode=ro, never rwc."""
    db = Path(db).absolute()
    try:
        parent = db.parent.lstat()
        if not stat.S_ISDIR(parent.st_mode) or getattr(parent, "st_file_attributes", 0) & 0x400:
            raise sqlite3.OperationalError("ledger unavailable or unsafe")
        if os.name == "posix" and (parent.st_uid != os.geteuid() or parent.st_mode & 0o022):
            raise LedgerPermissionError("unsafe ledger permissions")

        def validate(info: os.stat_result) -> None:
            if (getattr(info, "st_file_attributes", 0) & 0x400
                    or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
                raise sqlite3.OperationalError("ledger unavailable or unsafe")
            if os.name == "posix":
                # Allow old 0644 databases only behind an owner-only directory.
                if (info.st_uid != os.geteuid() or info.st_mode & 0o033
                        or (info.st_mode & 0o044 and parent.st_mode & 0o077)):
                    raise LedgerPermissionError("unsafe ledger permissions")

        for suffix in ("-journal", "-wal", "-shm"):
            try:
                validate(_sidecar_stat(db.with_name(db.name + suffix)))
            except FileNotFoundError:
                pass
        if create:
            try:
                fd = os.open(db, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                pass
            else:
                os.close(fd)
        validate(db.lstat())
    except PermissionError as error:
        # Windows also raises PermissionError for sharing and lock violations.
        if getattr(error, "winerror", None) in (None, 5):
            raise LedgerPermissionError("ledger access denied") from None
        raise sqlite3.OperationalError("ledger unavailable or unsafe") from None
    except OSError:
        raise sqlite3.OperationalError("ledger unavailable or unsafe") from None
    return db
