"""Open only user-owned ledgers in trusted directories on POSIX.

The caller still needs a trusted location and appropriate Windows ACLs.
Never change the process-wide umask or alter permissions on existing files.
"""
from __future__ import annotations

import os
from pathlib import Path
import sqlite3
import stat


def checked_database(db: Path, *, create: bool = False) -> Path:
    """Pre-create owner-only, then use SQLite mode=rw or mode=ro, never rwc."""
    db = Path(db).absolute()
    try:
        parent = db.parent.lstat()
        if not stat.S_ISDIR(parent.st_mode) or getattr(parent, "st_file_attributes", 0) & 0x400:
            raise PermissionError
        if os.name == "posix" and (parent.st_uid != os.geteuid() or parent.st_mode & 0o022):
            raise PermissionError

        def validate(info: os.stat_result) -> None:
            if (getattr(info, "st_file_attributes", 0) & 0x400
                    or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
                raise PermissionError
            if os.name == "posix":
                # Allow old 0644 databases only behind an owner-only directory.
                if (info.st_uid != os.geteuid() or info.st_mode & 0o033
                        or (info.st_mode & 0o044 and parent.st_mode & 0o077)):
                    raise PermissionError

        for suffix in ("-journal", "-wal", "-shm"):
            try:
                validate(db.with_name(db.name + suffix).lstat())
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
    except OSError:
        raise sqlite3.OperationalError("ledger unavailable or unsafe") from None
    return db
