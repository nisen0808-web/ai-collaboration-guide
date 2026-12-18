"""Detached, local job candidate for the Grok CLI adapter.

The caller explicitly selects a tool-owned state directory. Job input, output
and metadata are kept there, under operating-system permissions supplied by the
user. This is not an ACL verifier or a guarantee against same-account access.
"""
from __future__ import annotations

import ctypes
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile
import threading
import uuid

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
if __package__ and "." in __package__:
    from ..ledger_privacy import checked_database
else:
    from ledger_privacy import checked_database

if __package__:
    from .grok_adapter import GrokAdapter, _MAX_TASK_BYTES, _NETWORK_ENV_NAMES, _poll_projection
    from .session_evidence import _unique_json
else:
    # The detached worker executes this file directly.
    from grok_adapter import GrokAdapter, _MAX_TASK_BYTES, _NETWORK_ENV_NAMES, _poll_projection
    from session_evidence import _unique_json


# Legacy ``not_submitted`` rows predate atomic pre-launch proof.  Earlier
# versions could write that state after a competing worker claimed the row;
# treat every such row as occupied until separately reconciled, even if its
# identity fields are empty. New proven failures use _PRELAUNCH_ABORTED.
_ACTIVE = ("dispatching", "queued", "running", "submission_uncertain", "not_submitted")
_PRELAUNCH_ABORTED = "prelaunch_aborted_v1"
_TERMINAL = ("succeeded", "failed", "incomplete")
_WINDOWS_HANDOFF = os.name == "nt"
_EXIT_UNCONFIRMED = ("process_exit_unconfirmed", "process_still_running",
                     "worker_identity_unconfirmed", "operator_released")
_SCHEMA = """CREATE TABLE IF NOT EXISTS jobs (
    job_id TEXT PRIMARY KEY, task_key TEXT NOT NULL UNIQUE,
    task_digest TEXT NOT NULL, state TEXT NOT NULL,
    worker_pid INTEGER, worker_identity TEXT, result_json TEXT NOT NULL
)"""


def _valid_id(value: str) -> bool:
    try:
        return isinstance(value, str) and str(uuid.UUID(value)) == value.lower()
    except (ValueError, AttributeError):
        return False


def _request_digest(request: dict) -> str:
    """Bind the queued input and launch configuration, including the job ID."""
    payload = json.dumps(request, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return "v2:" + hashlib.sha256(payload.encode("ascii")).hexdigest()


def _pending(job_id: str) -> str:
    """Exact pre-launch body written by reserve(), also used by older workers."""
    return json.dumps({"status": "submission_uncertain", "job_id": job_id,
                       "error": "worker_start_unconfirmed"})


def _record(text: str) -> dict:
    if not isinstance(text, str):
        raise ValueError("invalid ledger body")
    try:
        return _unique_json(text.encode("utf-8"))
    except RecursionError as exc:
        raise ValueError("invalid ledger body") from exc


def _not_reparse(path: Path) -> bool:
    try:
        return not path.is_symlink() and not (getattr(path.lstat(), "st_file_attributes", 0) & 0x400)
    except OSError:
        return False


def _process_identity(pid: int) -> str | None:
    """Return a creation-time identity; no process is stopped or signalled."""
    if type(pid) is not int or not 0 < pid <= 0x7fffffff:
        return None
    if os.name == "nt":
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            return None
        try:
            exit_code = wintypes.DWORD()
            if not kernel.GetExitCodeProcess(handle, ctypes.byref(exit_code)) or exit_code.value != 259:
                return None
            times = [wintypes.FILETIME() for _ in range(4)]
            if not kernel.GetProcessTimes(handle, *[ctypes.byref(value) for value in times]):
                return None
            return f"{pid}:{times[0].dwHighDateTime}:{times[0].dwLowDateTime}"
        finally:
            kernel.CloseHandle(handle)
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        return None if fields[0] == "Z" else f"{pid}:{fields[19]}"
    except (OSError, IndexError):
        return None  # Unsupported platforms never claim worker liveness.


def _worker_identity_state(pid, identity) -> str:
    """Distinguish a bound, observed exit from inaccessible/unknown identity."""
    if type(pid) is not int or not 0 < pid <= 0x7fffffff or not isinstance(identity, str):
        return "unknown"
    # Only a canonical creation-time identity can establish PID reuse.
    # A malformed value otherwise looks like a different (exited) process.
    parts = identity.split(":")
    count = 2 if os.name == "nt" else 1 if sys.platform.startswith("linux") else 0
    bits = 32 if os.name == "nt" else 64
    if (not count or len(parts) != count + 1 or parts[0] != str(pid)
            or any(not re.fullmatch(r"0|[1-9][0-9]{0,19}", field) or int(field) >= 1 << bits
                   for field in parts[1:])):
        return "unknown"
    try:
        current = _process_identity(pid)
    except (OSError, ValueError):
        return "unknown"
    if current is not None:
        return "running" if current == identity else "exited"
    if os.name == "nt":
        from ctypes import wintypes
        import ctypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            # ERROR_INVALID_PARAMETER means the PID does not exist. Access
            # denied and every other failure are not proof of process exit.
            return "exited" if ctypes.get_last_error() == 87 else "unknown"
        try:
            code = wintypes.DWORD()
            if kernel.GetExitCodeProcess(handle, ctypes.byref(code)) and code.value != 259:
                return "exited"
            return "unknown"
        finally:
            kernel.CloseHandle(handle)
    if sys.platform.startswith("linux"):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return "exited"
        except (OSError, ValueError):
            pass
    return "unknown"


@dataclass(frozen=True)
class _StoredJob:
    job_id: str
    state: str
    worker_pid: int | None
    worker_identity: str | None
    result: object


def _confirmed_exit(result: dict) -> bool:
    return (result.get("local_exit_confirmed") is True and result.get("error") not in _EXIT_UNCONFIRMED
            and result.get("release_basis") is None)


def _valid_partial(result: dict) -> bool:
    return (_confirmed_exit(result) and result.get("release_basis") is None
            and result.get("error") == "invalid_provider_response"
            and result.get("output_kind") == "partial" and isinstance(result.get("output"), str)
            and type(result.get("truncated")) is bool and "quality_verification" not in result)


def _valid_terminal(result: dict) -> bool:
    """Use the same exit checks for worker writes and recovered records."""
    if result["status"] == "incomplete":
        return _valid_partial(result)
    if result.get("release_basis") is not None or result.get("error") in _EXIT_UNCONFIRMED:
        return False
    # Older terminal records lack an exit flag. Preserve them without adding
    # evidence, but never interpret an explicit conflict as a released slot.
    if result["status"] == "succeeded":
        return (result.get("local_exit_confirmed", True) is True
                and result.get("error") in (None, "") and result.get("submitted", True) is True
                and isinstance(result.get("output"), str) and result.get("output_kind") != "partial")
    # A pre-launch failure can explicitly report that there was no child
    # to wait for. A failed submission with unconfirmed exit must still block.
    return ("local_exit_confirmed" not in result or result["local_exit_confirmed"] is True
            or (result["local_exit_confirmed"] is False and result.get("submitted") is False))


def _consistent_record(job_id: str, state: str, worker_pid: int | None,
                       worker_identity: str | None, result: object) -> bool:
    """Validate the local state/result pairing before releasing or reporting it.

    A record with an unknown state, malformed body or conflicting status is not
    evidence of a finished process. This check does not infer remote outcome.
    """
    if not _valid_id(job_id) or not isinstance(result, dict) or result.get("job_id") != job_id:
        return False
    status = result.get("status")
    if state == _PRELAUNCH_ABORTED:
        return (worker_pid is None and worker_identity is None and
                result.get("reason") in ("state_write_failed", "worker_unavailable") and
                result == {"status": "not_submitted", "job_id": job_id, "reason": result["reason"]})
    if state == "not_submitted":
        return False  # Legacy generic terminal is never proof of no launch.
    if state == "dispatching":
        return (worker_pid is None and worker_identity is None and
                result == {"status": "submission_uncertain", "job_id": job_id, "error": "worker_start_unconfirmed"})
    if state == "queued":
        # claim() sets queued before the worker writes its first update.
        return status in ("queued", "submission_uncertain")
    if state in ("running", "submission_uncertain"):
        return status == state
    if state == "finished_uncertain":
        return status == "submission_uncertain" and _confirmed_exit(result)
    if state == "operator_released":
        return (status == "submission_uncertain" and result.get("error") == "operator_released"
                and result.get("release_basis") == "operator_confirmed"
                and result.get("local_exit_confirmed") is False)
    return state in _TERMINAL and status == state and _valid_terminal(result)


class _Ledger:
    def __init__(self, root: Path, *, create=True):
        if not root.is_absolute() or not root.is_dir() or not _not_reparse(root):
            raise ValueError("state directory must already exist and not be a link")
        self.root = root
        self.jobs_dir = root / "grok-jobs"
        if create:
            self.jobs_dir.mkdir(mode=0o700, exist_ok=True)
        if not self.jobs_dir.is_dir() or not _not_reparse(self.jobs_dir):
            raise ValueError("invalid job directory")
        self.db = root / "grok-jobs.sqlite3"
        if self.db.exists() and not _not_reparse(self.db):
            raise ValueError("invalid job database")
        checked_database(self.db, create=create)
        if create:
            with self._connect() as con:
                con.execute(_SCHEMA)

    @contextmanager
    def _connect(self):
        con = sqlite3.connect(checked_database(self.db).as_uri() + "?mode=rw", uri=True, timeout=5)
        con.row_factory = sqlite3.Row
        try:
            yield con
            con.commit()
        except BaseException:
            con.rollback()
            raise
        finally:
            con.close()

    def reserve(self, task_id: str, digest: str, max_concurrency: int, *, request=None) -> tuple[str, str | None]:
        # A hash is not encryption; state_root must be protected by the OS.
        task_key = hashlib.sha256(task_id.encode("utf-8")).hexdigest()
        with self._connect() as con:
            con.execute("BEGIN IMMEDIATE")
            old = con.execute("SELECT job_id, task_digest FROM jobs WHERE task_key=?", (task_key,)).fetchone()
            if old:
                # Preserve task-only comparisons for existing pre-v2 receipts.
                if (request is not None and isinstance(old["task_digest"], str)
                        and old["task_digest"].startswith("v2:")):
                    digest = _request_digest({**request, "job_id": old["job_id"]})
                return ("existing" if old["task_digest"] == digest else "conflict", old["job_id"])
            active = len(self._active_rows(con))
            if active >= max_concurrency:
                return "busy", None
            job_id = str(uuid.uuid4())
            if request is not None:
                digest = _request_digest({**request, "job_id": job_id})
            con.execute("INSERT INTO jobs VALUES (?, ?, ?, ?, NULL, NULL, ?)",
                        (job_id, task_key, digest, "dispatching", _pending(job_id)))
            return "reserved", job_id

    def write_request(self, job_id: str, request: dict) -> None:
        job_dir = self.jobs_dir / job_id
        job_dir.mkdir(mode=0o700, exist_ok=False)
        if not _not_reparse(job_dir):
            raise ValueError("invalid new job directory")
        descriptor = os.open(job_dir / "request.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(request, stream, ensure_ascii=True)
            stream.flush()
            os.fsync(stream.fileno())

    def claim(self, job_id: str) -> bool:
        if not _valid_id(job_id):
            return False
        identity = _process_identity(os.getpid())
        with self._connect() as con:
            con.execute("BEGIN IMMEDIATE")
            # A missing PID alone does not establish that the client never
            # started. Only a pristine, unclaimed reservation can launch.
            changed = con.execute("UPDATE jobs SET worker_pid=?, worker_identity=?, state='queued' "
                                  "WHERE job_id=? AND worker_pid IS NULL AND worker_identity IS NULL "
                                  "AND state='dispatching' AND result_json=?",
                                  (os.getpid(), identity, job_id, _pending(job_id))).rowcount
            return changed == 1

    def ready_to_start(self, job_id: str, request: dict) -> bool:
        """Only the ledger selects the digest format, never the request file."""
        with self._connect() as con:
            row = con.execute("SELECT task_digest FROM jobs WHERE job_id=? AND state='queued' "
                              "AND worker_pid=? AND worker_identity IS ? AND result_json=?",
                              (job_id, os.getpid(), _process_identity(os.getpid()), _pending(job_id))).fetchone()
        if row is None:
            return False
        stored = row["task_digest"]
        expected = (_request_digest(request) if isinstance(stored, str) and stored.startswith("v2:") else
                    hashlib.sha256(request["task"].encode("utf-8")).hexdigest())
        if stored != expected:
            raise ValueError("request does not match reservation")
        return True

    def store(self, job_id: str, state: dict) -> bool:
        """Commit an update to its bound job; never overwrite a terminal result.

        A successful result may be enriched once with evidence after its
        answer has been committed. False means nothing was committed; storage
        exceptions propagate so a worker can preserve its output and continue
        conservatively without resubmitting.
        """
        if (not _valid_id(job_id) or not isinstance(state, dict) or state.get("job_id") != job_id or
                state.get("status") not in ("queued", "running", "submission_uncertain", *_TERMINAL)):
            return False
        if state["status"] in _TERMINAL and not _valid_terminal(state):
            return False
        # Do not preserve a contradictory claim as a confirmed exit. The
        # fixed error says the exit was not confirmed even if a buggy producer
        # also returned True. A false value means "not confirmed" here.
        if state.get("status") == "submission_uncertain" and state.get("error") in _EXIT_UNCONFIRMED:
            state = dict(state)
            if state.get("local_exit_confirmed") is True:
                state["local_exit_confirmed"] = False
            if state["error"] == "operator_released":
                # A worker update cannot establish an operator declaration;
                # only operator_release() may create one.
                state.pop("release_basis", None)
                state["local_exit_confirmed"] = False
                state["error"] = "process_exit_unconfirmed"
        # Store full results only under user-selected state_root, never stdout.
        text = json.dumps(state, ensure_ascii=True)
        # The remote outcome can remain unknown even after the direct local
        # CLI process exited. Keep the original result/status for polling,
        # but do not reserve a local execution slot for that finished process.
        durable_state = ("finished_uncertain" if state.get("status") == "submission_uncertain"
                         and _confirmed_exit(state) else state["status"])
        with self._connect() as con:
            con.execute("BEGIN IMMEDIATE")
            row = con.execute("SELECT state,worker_pid,worker_identity,result_json FROM jobs WHERE job_id=?",
                              (job_id,)).fetchone()
            if (row is None or row["worker_pid"] != os.getpid()
                    or row["worker_identity"] != _process_identity(os.getpid())):
                return False
            try:
                previous = _record(row["result_json"])
            except (ValueError, TypeError):
                return False
            if not _consistent_record(job_id, row["state"], row["worker_pid"], row["worker_identity"], previous):
                return False
            old_state = row["state"]
            if old_state in ("failed", "incomplete", "finished_uncertain", "operator_released", _PRELAUNCH_ABORTED, "not_submitted"):
                return False
            if old_state == "succeeded":
                if durable_state != "succeeded":
                    return False
                before, after = dict(previous), dict(state)
                old_quality = before.pop("quality_verification", None)
                new_quality = after.pop("quality_verification", None)
                if before != after:
                    return False
                if old_quality != new_quality:
                    if (not isinstance(old_quality, dict) or old_quality.get("client_evidence_status") != "pending" or
                            not isinstance(new_quality, dict) or
                            new_quality.get("client_evidence_status") not in ("matched", "mismatch", "unavailable")):
                        return False
            else:
                transitions = {
                    "queued": {"queued", "running", "submission_uncertain", "finished_uncertain", *_TERMINAL},
                    "running": {"running", "submission_uncertain", "finished_uncertain", *_TERMINAL},
                    "submission_uncertain": {"submission_uncertain", "finished_uncertain", "succeeded", "incomplete"},
                }
                if durable_state not in transitions.get(old_state, set()):
                    return False
            # Bind update to the same previously read state and body. The
            # surrounding transaction commits before this method returns True.
            changed = con.execute("UPDATE jobs SET state=?, result_json=? WHERE job_id=? AND state=? AND result_json=?",
                                  (durable_state, text, job_id, old_state, row["result_json"])).rowcount
        return changed == 1

    def mark_start_uncertain_if_unclaimed(self, job_id: str) -> None:
        with self._connect() as con:
            # Never overwrite progress/result if a worker was in fact created
            # and claimed this task while the parent observed a start failure.
            con.execute("UPDATE jobs SET state='submission_uncertain' WHERE job_id=? "
                        "AND state='dispatching' AND worker_pid IS NULL AND worker_identity IS NULL AND result_json=?",
                        (job_id, _pending(job_id)))

    def finish_known_unstarted(self, job_id: str, *, reason="state_write_failed") -> bool:
        """Atomically fence an unclaimed job against a future worker launch."""
        if reason not in ("state_write_failed", "worker_unavailable"):
            return False
        state = {"status": "not_submitted", "job_id": job_id, "reason": reason}
        with self._connect() as con:
            changed = con.execute("UPDATE jobs SET state=?, result_json=? WHERE job_id=? "
                                  "AND state=? AND worker_pid IS NULL AND worker_identity IS NULL AND result_json=?",
                                  (_PRELAUNCH_ABORTED, json.dumps(state), job_id, "dispatching", _pending(job_id))).rowcount
        return changed == 1

    def proves_prelaunch_aborted(self, task_id: str, job_id: str, *, reason="state_write_failed") -> bool:
        """Check local immutable-state evidence bound to the original task/job."""
        if reason not in ("state_write_failed", "worker_unavailable"):
            return False
        if not _valid_id(job_id) or not isinstance(task_id, str) or not 1 <= len(task_id) <= 128:
            return False
        try:
            task_key = hashlib.sha256(task_id.encode("utf-8")).hexdigest()
            with self._connect() as con:
                row = con.execute("SELECT result_json FROM jobs WHERE job_id=? AND task_key=? "
                                  "AND state=? AND worker_pid IS NULL AND worker_identity IS NULL",
                                  (job_id, task_key, _PRELAUNCH_ABORTED)).fetchone()
            return bool(row and _record(row["result_json"]) == {
                "status": "not_submitted", "job_id": job_id, "reason": reason})
        except (OSError, sqlite3.Error, ValueError, TypeError, UnicodeError):
            return False

    def get(self, job_id: str) -> _StoredJob | None:
        if not _valid_id(job_id):
            return None
        with self._connect() as con:
            row = con.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()
        if not row:
            return None
        return _StoredJob(job_id, row["state"], row["worker_pid"], row["worker_identity"],
                          _record(row["result_json"]))

    def capacity(self) -> int:
        with self._connect() as con:
            return len(self._active_rows(con))

    @staticmethod
    def _active_rows(con: sqlite3.Connection) -> list[sqlite3.Row]:
        # Inspect all persisted state names: unknown or contradictory rows must
        # not be silently excluded from the local concurrency limit.
        rows = con.execute("SELECT job_id,state,worker_pid,worker_identity,result_json FROM jobs").fetchall()
        active = []
        for row in rows:
            try:
                result = _record(row["result_json"])
                consistent = _consistent_record(row["job_id"], row["state"], row["worker_pid"],
                                                row["worker_identity"], result)
            except (ValueError, TypeError):
                consistent = False
            if row["state"] in _ACTIVE or not consistent:
                active.append(row)
        return active

    def _worker_state(self, row: sqlite3.Row) -> str:
        return _worker_identity_state(row["worker_pid"], row["worker_identity"])

    def blocking(self) -> list[dict]:
        """Read-only list of rows that occupy a local slot."""
        with self._connect() as con:
            rows = self._active_rows(con)
        return [{"job_id": row["job_id"], "state": row["state"],
                 "worker_state": self._worker_state(row)} for row in rows]

    def operator_release(self, job_id: str) -> str:
        """Free one slot after the user confirmed the client process exited.

        The remote outcome stays unknown and is never resubmitted. The caller
        must separately confirm the client exited; only a bound worker whose
        original process is independently known to have exited can be released.
        """
        if not _valid_id(job_id):
            return "unknown_job"
        with self._connect() as con:
            con.execute("BEGIN IMMEDIATE")
            # Any jobs trigger can mutate unrelated tasks even if this update
            # succeeds. Do not perform a release in such a ledger.
            if con.execute("SELECT 1 FROM sqlite_master WHERE type='trigger' AND tbl_name='jobs' COLLATE NOCASE LIMIT 1").fetchone():
                return "unsafe_state"
            if not con.execute("SELECT 1 FROM jobs WHERE job_id=?", (job_id,)).fetchone():
                return "unknown_job"
            row = next((item for item in self._active_rows(con) if item["job_id"] == job_id), None)
            if row is None:
                return "not_blocking"
            try:
                original = _record(row["result_json"])
            except (ValueError, TypeError):
                return "unsafe_state"
            # Some older/corrupt terminal records are still counted as active:
            # the stored state says finished, but the body has no evidence of
            # a confirmed CLI exit. Permit only the narrow, self-consistent
            # uncertain body below to take the same operator-confirmed path.
            # A successful/malformed body or a non-boolean exit claim is not
            # evidence that it is safe to replace the recorded state.
            uncertain_terminal = (
                row["state"] == "finished_uncertain" and isinstance(original, dict)
                and original.get("job_id") == job_id
                and original.get("status") == "submission_uncertain"
                and ("local_exit_confirmed" not in original or original["local_exit_confirmed"] is False
                     or (original["local_exit_confirmed"] is True and original.get("error") in _EXIT_UNCONFIRMED))
                and "release_basis" not in original
            )
            regular_active = (
                row["state"] in ("queued", "running", "submission_uncertain") and
                _consistent_record(job_id, row["state"], row["worker_pid"], row["worker_identity"], original)
            )
            if not (uncertain_terminal or regular_active):
                return "unsafe_state"
            observed = self._worker_state(row)
            if observed == "running":
                return "worker_running"
            if observed != "exited":
                return "identity_unconfirmed"
            # Preserve any partial response. The CLI exit is an operator
            # statement, not a local process-exit observation.
            released = {**original, "status": "submission_uncertain", "job_id": job_id,
                        "error": "operator_released", "local_exit_confirmed": False,
                        "release_basis": "operator_confirmed"}
            changed = con.execute("UPDATE jobs SET state=?, result_json=? WHERE job_id=? AND state=? "
                                  "AND result_json IS ?",
                                  ("operator_released", json.dumps(released), job_id,
                                   row["state"], row["result_json"])).rowcount
            if changed != 1:
                # Roll back trigger side effects as well. Zero changed rows is
                # not evidence that the task no longer occupies a slot.
                con.rollback()
                return "unsafe_state"
        return "released"

    def find_job(self, task_id: str) -> str | None:
        if not isinstance(task_id, str) or not 1 <= len(task_id) <= 128:
            return None
        try:
            task_key = hashlib.sha256(task_id.encode("utf-8")).hexdigest()
        except UnicodeError:
            return None
        try:
            with self._connect() as con:
                row = con.execute("SELECT job_id FROM jobs WHERE task_key=?", (task_key,)).fetchone()
        except (OSError, sqlite3.Error):
            return None
        return row[0] if row and _valid_id(row[0]) else None

    def occupancy(self) -> tuple[int, int]:
        """Return known-running and uncertain counts; never release slots."""
        with self._connect() as con:
            rows = self._active_rows(con)
        def is_observed(row):
            if row["state"] not in ("queued", "running") or not row["worker_identity"]:
                return False
            try:
                return _process_identity(row["worker_pid"]) == row["worker_identity"]
            except (OSError, ValueError):
                return False
        observed = sum(is_observed(row) for row in rows)
        return observed, len(rows) - observed


class _OperatorLedger(_Ledger):
    """Open an existing ledger without running the ordinary schema setup."""
    def __init__(self, root: Path):
        self.root = root
        self.db = root / "grok-jobs.sqlite3"

    @contextmanager
    def _connect(self):
        con = sqlite3.connect(checked_database(self.db).as_uri() + "?mode=rw", uri=True, timeout=5)
        con.row_factory = sqlite3.Row
        try:
            yield con
            con.commit()
        except BaseException:
            con.rollback()
            raise
        finally:
            con.close()

    def blocking(self):
        con = sqlite3.connect(checked_database(self.db).as_uri() + "?mode=ro", uri=True, timeout=5)
        con.row_factory = sqlite3.Row
        try:
            rows = self._active_rows(con)
        finally:
            con.close()
        return [{"job_id": row["job_id"], "state": row["state"],
                 "worker_state": self._worker_state(row)} for row in rows]


def _existing_ledger(state_root) -> _OperatorLedger | None:
    """Open an existing ledger for operator tools; never create one."""
    root = Path(state_root)
    db = root / "grok-jobs.sqlite3"
    if not root.is_absolute() or not root.is_dir() or not _not_reparse(root) or not db.is_file() or not _not_reparse(db):
        return None
    try:
        checked_database(db)
    except sqlite3.Error:
        return None
    return _OperatorLedger(root)


def blocking_jobs(state_root) -> list[dict] | None:
    """Jobs holding a local slot; None when no ledger exists."""
    ledger = _existing_ledger(state_root)
    return None if ledger is None else ledger.blocking()


def operator_release(state_root, job_id: str) -> str:
    ledger = _existing_ledger(state_root)
    return "ledger_unavailable" if ledger is None else ledger.operator_release(job_id)


def _worker_command(root: Path, job_id: str) -> list[str]:
    return [sys.executable, "-B", str(Path(__file__).resolve()), "--worker", str(root), job_id]


def _worker_env() -> dict[str, str]:
    # Network settings may contain sensitive proxy URLs; never log values.
    # API key and provider config variables remain excluded.
    names = ("PATH", "SYSTEMROOT", "WINDIR", "LANG", "LC_ALL", "LC_CTYPE", "TERM", "NO_COLOR") + _NETWORK_ENV_NAMES
    return {name: value for name in names
            if isinstance((value := os.environ.get(name)), str) and "\0" not in value}


def _background():
    if __package__ and "." in __package__:
        from .. import background
    else:
        import background
    return background


class DurableGrokAdapter:
    """One detached process per job, with persistent deduplication and polling."""
    background = False
    desktop_notify = False

    def __init__(self, cli: str, model: str, effort: str, profile_dir: str,
                 state_root: str, timeout_seconds: int = 600, max_concurrency: int = 2):
        # Reuse config validation, but no real client is started in __init__.
        self.adapter = GrokAdapter(cli, model, effort, profile_dir, timeout_seconds, max_concurrency)
        self.ledger = _Ledger(Path(state_root))
        self.max_concurrency = max_concurrency
        # Only this live adapter can know that its write failed before Popen.
        # Never reconstruct this evidence from an unclaimed database row.
        self._known_unstarted: set[str] = set()
        self._known_unstarted_lock = threading.Lock()

    def _flush_known_unstarted(self) -> None:
        # Retrying a local state write is not retrying a provider request.
        # If the process dies before this succeeds, the persisted reservation
        # remains uncertain and continues to occupy its slot conservatively.
        with self._known_unstarted_lock:
            for job_id in tuple(self._known_unstarted):
                try:
                    self.ledger.finish_known_unstarted(job_id)
                except (OSError, sqlite3.Error):
                    continue
                self._known_unstarted.remove(job_id)

    def login(self) -> int:
        return self.adapter.login()

    def find_job(self, task_id: str) -> str | None:
        """Find a recorded job without dispatching or retrying it."""
        return self.ledger.find_job(task_id)

    def proves_prelaunch_aborted(self, task_id: str, job_id: str, *, reason="state_write_failed") -> bool:
        """Verify a versioned local ledger state, not an adapter-supplied flag."""
        if type(self.ledger) is not _Ledger:
            return False
        return _Ledger.proves_prelaunch_aborted(self.ledger, task_id, job_id, reason=reason)

    def __call__(self, task: str, task_id: str) -> dict:
        return self.submit(task, task_id)

    def submit(self, task: str, task_id: str) -> dict:
        if not isinstance(task, str) or not task.strip() or not isinstance(task_id, str) or not 1 <= len(task_id) <= 128:
            return {"status": "not_submitted", "reason": "invalid_task"}
        try:
            data = task.encode("utf-8")
            task_id.encode("utf-8")
        except UnicodeError:
            return {"status": "not_submitted", "reason": "invalid_task"}
        if len(data) > _MAX_TASK_BYTES:
            return {"status": "not_submitted", "reason": "invalid_task"}
        if not self.adapter._paths_ready():
            return {"status": "not_submitted", "reason": "cli_or_profile_unavailable"}
        self._flush_known_unstarted()
        request = {"task": task, "cli": str(self.adapter.cli), "model": self.adapter.model,
                   "effort": self.adapter.effort, "profile_dir": str(self.adapter.profile),
                   "timeout_seconds": self.adapter.timeout, "max_concurrency": self.max_concurrency}
        try:
            result, job_id = self.ledger.reserve(task_id, hashlib.sha256(data).hexdigest(), self.max_concurrency,
                                                 request=request)
        except (OSError, sqlite3.Error):
            return {"status": "not_submitted", "reason": "state_unavailable"}
        if result == "busy":
            return {"status": "not_submitted", "reason": "provider_busy"}
        if result == "conflict":
            return {"status": "not_submitted", "reason": "task_id_conflict"}
        if result == "existing":
            old = self.poll(job_id)
            if (old.get("status") == "not_submitted"
                    and _Ledger.proves_prelaunch_aborted(self.ledger, task_id, job_id, reason=old.get("reason"))):
                # A worker cannot claim this sealed reservation.
                # Preserve the truthful outcome without
                # launching again or implying an earlier provider submission.
                # Omit job_id so the coordinator does not treat it as a
                # possibly submitted provider job.
                return {"status": "not_submitted", "reason": old["reason"], "replayed": True}
            if old["status"] not in _ACTIVE:
                return {"status": "not_submitted", "reason": "already_submitted", "job_id": job_id, "replayed": True}
            return {"status": old["status"], "job_id": job_id, "replayed": True}
        request["job_id"] = job_id
        try:
            self.ledger.write_request(job_id, request)
        except (OSError, ValueError):
            try:
                unclaimed = self.ledger.finish_known_unstarted(job_id)
            except (OSError, sqlite3.Error):
                with self._known_unstarted_lock:
                    self._known_unstarted.add(job_id)
                # This caller did not launch a worker, but the failed commit
                # cannot exclude a competing claimant. Keep the original ID.
                return {"status": "submission_uncertain", "job_id": job_id,
                        "reason": "worker_start_unconfirmed", "error": "worker_start_unconfirmed"}
            if unclaimed:
                return {"status": "not_submitted", "reason": "state_write_failed"}
            # A worker may have claimed the reservation while this caller's
            # request write was failing; never overwrite its state or assert
            # that the provider was not reached.
            return {"status": "submission_uncertain", "job_id": job_id,
                    "reason": "worker_start_unconfirmed", "error": "worker_start_unconfirmed"}
        options = {"cwd": str(self.ledger.root), "env": _worker_env(), "stdin": subprocess.DEVNULL,
                   "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "shell": False, "close_fds": True}
        if os.name == "nt":
            options["creationflags"] = getattr(subprocess, "DETACHED_PROCESS", 0x8) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200)
        else:
            options["start_new_session"] = True
        if self.background is True and _WINDOWS_HANDOFF:
            try:
                if _background().launch("grok", self.ledger.root, job_id, options["env"], self.ledger.root,
                                        desktop_notify=self.desktop_notify is True):
                    return {"status": "queued", "job_id": job_id, "execution": "independent"}
                # Only an atomic pre-claim abort proves that no worker could
                # have reached the provider, even with a late scheduler start.
                if self.ledger.finish_known_unstarted(job_id, reason="worker_unavailable"):
                    folder = self.ledger.jobs_dir / job_id
                    try:
                        if _not_reparse(folder):
                            (folder / "request.json").unlink()
                    except OSError:
                        pass
                    return {"status": "not_submitted", "reason": "worker_unavailable"}
            except Exception:
                pass
            return {"status": "submission_uncertain", "job_id": job_id,
                    "reason": "worker_start_unconfirmed", "execution": "unconfirmed"}
        try:
            command = _worker_command(self.ledger.root, job_id)
            if self.desktop_notify is True:
                command.append("--desktop-notify")
            process = subprocess.Popen(command, **options)
        except (OSError, ValueError, TypeError):
            # The process-creation result is ambiguous. Preserve the record and
            # original request; never auto-spawn a replacement.
            try:
                self.ledger.mark_start_uncertain_if_unclaimed(job_id)
            except (OSError, sqlite3.Error):
                pass  # An unresolved reservation already blocks resubmission.
            return {"status": "submission_uncertain", "job_id": job_id,
                    "reason": "worker_start_unconfirmed"}
        if self.background is True:
            return _background().session_receipt(process, job_id, lambda: self.ledger.get(job_id).worker_pid)
        return {"status": "queued", "job_id": job_id}

    def poll(self, job_id: str) -> dict:
        self._flush_known_unstarted()
        try:
            job = self.ledger.get(job_id)
        except (OSError, sqlite3.Error, ValueError, TypeError):
            job = None
        if job is None:
            return {"status": "submission_uncertain", "job_id": job_id, "error": "job_state_unavailable"}
        if not _consistent_record(job_id, job.state, job.worker_pid, job.worker_identity, job.result):
            return {"status": "submission_uncertain", "job_id": job_id,
                    "error": "worker_start_unconfirmed"}
        if job.state in {"dispatching", "queued", "running"}:
            if not job.worker_identity or _process_identity(job.worker_pid) != job.worker_identity:
                return {"status": "submission_uncertain", "job_id": job_id, "error": "worker_identity_unconfirmed"}
        result = dict(job.result)
        if job.state != "operator_released" and result.get("status") == "submission_uncertain":
            if result.get("local_exit_confirmed") is True and job.state != "finished_uncertain":
                result["local_exit_confirmed"] = False
            result.pop("release_basis", None)
            if result.get("error") == "operator_released":
                result["local_exit_confirmed"] = False
                result["error"] = "process_exit_unconfirmed"
        return _poll_projection(result)

    def status(self) -> dict:
        self._flush_known_unstarted()
        observed, uncertain = self.ledger.occupancy()
        active = observed + uncertain
        with self.ledger._connect() as con:
            rows = con.execute("SELECT job_id,state,worker_pid,worker_identity,result_json FROM jobs "
                               "WHERE state IN ('finished_uncertain','operator_released')").fetchall()
        finished_unresolved = 0
        for row in rows:
            try:
                result = _record(row["result_json"])
                if _consistent_record(row["job_id"], row["state"], row["worker_pid"], row["worker_identity"], result):
                    finished_unresolved += 1
            except (ValueError, TypeError):
                continue  # Corrupt rows remain part of uncertain occupancy.
        return {"provider": "grok", "local_active_jobs": active, "local_max_concurrency": self.max_concurrency,
                "local_observed_inflight": observed, "local_uncertain": uncertain,
                "local_finished_unresolved": finished_unresolved,
                "local_available_slots": max(0, self.max_concurrency - active), "official_quota_verified": False,
                "login_verified": False}


def worker_main(root: str, job_id: str, *, claimed_callback=None, desktop_notify=False) -> int:
    if not _valid_id(job_id):
        return 2
    try:
        ledger = _Ledger(Path(root), create=False)
        if not ledger.claim(job_id):
            return 2  # A duplicate worker must never run the same task.
    except (OSError, ValueError, sqlite3.Error):
        return 2
    try:
        if claimed_callback is not None:
            claimed_callback()
        return _run_claimed(ledger, job_id)
    finally:
        try:
            job = ledger.get(job_id)
            if (job and job.state in (*_TERMINAL, "finished_uncertain")
                    and job.worker_pid == os.getpid() and job.worker_identity == _process_identity(os.getpid())
                    and _consistent_record(job_id, job.state, job.worker_pid, job.worker_identity, job.result)):
                _background().notify("grok", ledger.root, job_id, job.state, job.result,
                                     desktop_notify=desktop_notify)
        except Exception:
            pass


def _run_claimed(ledger: _Ledger, job_id: str) -> int:
    request_path = ledger.jobs_dir / job_id / "request.json"
    try:
        if not _not_reparse(request_path.parent) or not _not_reparse(request_path):
            raise ValueError("invalid request path")
        request = _unique_json(request_path.read_bytes())
        task = request["task"]
        if (request.get("job_id", job_id) != job_id or request.get("provider", "grok") != "grok"
                or not isinstance(task, str) or not task.strip() or len(task.encode("utf-8")) > _MAX_TASK_BYTES):
            raise ValueError("invalid request")
        adapter = GrokAdapter(request["cli"], request["model"], request["effort"], request["profile_dir"],
                              request["timeout_seconds"], request["max_concurrency"])
        if not ledger.ready_to_start(job_id, request):
            return 2
        # From this point the original task is in worker memory. If the worker
        # crashes, the ledger stays uncertain and must not be resubmitted.
        request_path.unlink()
    except sqlite3.Error:
        return 2  # Preserve the original reservation if the ledger became unavailable.
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        try:
            ledger.store(job_id, {"status": "failed", "job_id": job_id, "error": "worker_request_invalid", "submitted": False})
        except (OSError, sqlite3.Error):
            pass
        return 2
    adapter._jobs[job_id] = {"status": "queued", "job_id": job_id}
    adapter._active_job_ids.add(job_id)
    original_update = adapter._update

    def persist_update(current_id: str, **fields) -> bool:
        try:
            if current_id != job_id:
                return False
            if original_update(current_id, **fields) is not True:
                return False
            return ledger.store(job_id, adapter._snapshot(job_id)) is True
        except Exception:
            # A metadata-write problem must not kill a live child. Polling
            # remains conservative until a later update can be persisted.
            return False

    adapter._update = persist_update
    # The CLI prompt/output files are created inside this tool-owned job folder,
    # not in the parent's global temp. No other jobs or credentials are touched.
    old_tempdir = tempfile.tempdir
    try:
        tempfile.tempdir = str(ledger.jobs_dir / job_id)
        adapter._execute(job_id, task)
    finally:
        tempfile.tempdir = old_tempdir
    return 0


if __name__ == "__main__":
    if not (len(sys.argv) == 4 or sys.argv[4:] == ["--desktop-notify"]) or sys.argv[1] != "--worker":
        raise SystemExit(2)
    raise SystemExit(worker_main(sys.argv[2], sys.argv[3], desktop_notify=len(sys.argv) == 5))
