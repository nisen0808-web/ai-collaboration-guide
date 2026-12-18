"""Durable, per-job completion hints. Never query providers or edit their receipts.

A notice is not evidence of output, client exit or acceptance. Consume it
with the original request mapping and use the normal result tool for proof.
"""
from __future__ import annotations

from contextlib import closing
import hashlib
from pathlib import Path
import sqlite3
import time

if __package__:
    from .ledger_privacy import checked_database
else:
    from ledger_privacy import checked_database


_PROVIDERS = ("claude", "grok")
_STATES = ("succeeded", "failed", "incomplete", "refused", "not_submitted", "submission_uncertain")
_DB = "completion.sqlite3"
_TABLE = """CREATE TABLE IF NOT EXISTS completions (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    job_hash TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL
)"""


def _job_hash(provider: str, job_id: str) -> str:
    # Job IDs are private and need not appear in events or this ledger.
    if (type(provider) is not str or provider not in _PROVIDERS
            or type(job_id) is not str or not 0 < len(job_id) <= 256 or not job_id.strip()):
        raise ValueError("invalid job")
    return hashlib.sha256((provider + "\0" + job_id).encode("utf-8")).hexdigest()


def worker_done(provider: str, state_dir: Path, job_id: str, status: str, *,
                desktop_notify: bool = False) -> bool:
    """Commit once before optional UI. Only the inserting worker may notify.

    Called after the worker has saved the outcome and released its locks.
    Errors must not interfere with the underlying job or cause a retry.
    """
    if type(status) is not str or status not in _STATES:
        return False
    try:
        key = _job_hash(provider, job_id)
        root = Path(state_dir)
        if provider == "claude":
            # ai_team stores the Claude DB one level below the service data.
            # Never infer a parent outside that layout for standalone adapters.
            if root.name != "claude-jobs":
                return False
            root = root.parent
        db = checked_database(root / _DB, create=True)
        with closing(sqlite3.connect(db.as_uri() + "?mode=rw", uri=True, timeout=3)) as con:
            with con:
                con.execute("BEGIN IMMEDIATE")
                con.execute(_TABLE)
                written = con.execute(
                    "INSERT INTO completions(job_hash,status) VALUES (?,?) ON CONFLICT(job_hash) DO NOTHING",
                    (key, status)).rowcount
    except (OSError, ValueError, TypeError, sqlite3.Error):
        return False
    if written != 1:
        return False
    if desktop_notify is True:
        try:
            if __package__:
                from .desktop_notice import show
            else:
                from desktop_notice import show
            show(provider, status)
        except Exception:
            # No interactive fallback. The event remains available on disk.
            pass
    return True


def _read(db: Path, keys: dict[str, str], after: int) -> list[dict]:
    try:
        db.lstat()
    except FileNotFoundError:
        return []
    uri = checked_database(db).as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=0.2)) as con:
        # Another worker can be in the first file-creation transaction.
        con.execute("BEGIN")
        if not con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='completions'").fetchone():
            return []
        marks = ",".join("?" for _ in keys)
        rows = con.execute("SELECT seq,job_hash,status FROM completions "
                           f"WHERE job_hash IN ({marks}) AND seq>? ORDER BY seq LIMIT 2", (*keys, after))
        result = []
        for seq, key, status in rows:
            if type(seq) is not int or seq <= after or key not in keys or status not in _STATES:
                raise sqlite3.DatabaseError("invalid notification")
            result.append({"seq": seq, "provider": keys[key], "status": status})
        return result


def events(data_dir: Path, jobs: dict[str, str], after: int = 0, seconds: int = 0, *, cadence=None) -> dict:
    """Read only the supplied provider/job bindings. No ledger is created.

    A cursor applies to an unchanged job set. An empty poll never advances it.
    Use zero seconds for an immediate lookup; longer waits poll local SQLite.
    """
    if (type(after) is not int or not 0 <= after < 2**63
            or type(seconds) is not int or not 0 <= seconds <= 45
            or not isinstance(jobs, dict) or len(jobs) > len(_PROVIDERS)):
        raise ValueError("invalid wait")
    keys = {_job_hash(provider, ident): provider for provider, ident in jobs.items()}
    if not keys:
        return {"events": [], "cursor": after, "timed_out": True}
    db = Path(data_dir) / _DB
    deadline = time.monotonic() + seconds
    while True:
        try:
            found = _read(db, keys, after)
        except (OSError, sqlite3.Error, ValueError) as exc:
            # A worker can briefly lock the notification DB on commit. Retry
            # only this read within the caller's wait, never the underlying job.
            code = getattr(exc, "sqlite_errorcode", None)
            remaining = deadline - time.monotonic()
            if (seconds and remaining > 0 and isinstance(exc, sqlite3.OperationalError)
                    and type(code) is int and (code & 0xff) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)):
                time.sleep(min(0.1, remaining))
                if time.monotonic() < deadline:
                    continue
            return {"events": [], "cursor": after, "timed_out": False, "error": "notification_unavailable"}
        if found:
            return {"events": found, "cursor": found[-1]["seq"], "timed_out": False}
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return {"events": [], "cursor": after, "timed_out": True}
        interval = cadence(seconds - remaining) if cadence else 0.5
        time.sleep(min(remaining, interval))
