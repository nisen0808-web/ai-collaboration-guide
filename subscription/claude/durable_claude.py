"""Run Claude jobs in background processes and track receipts in SQLite.

Prompts use a pipe or a user-encrypted Windows mapping. The ledger stores a task hash and
the worker saves available output in a per-job result file. Use a private
state directory with appropriate OS permissions. This module does not verify
Windows ACLs or automatically resubmit uncertain jobs.
"""
from __future__ import annotations

import hashlib
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import threading
import time
import uuid

if __package__:
    from .claude_adapter import (ClaudeAdapter, PRELAUNCH_ERRORS, child_environment, _absolute,
                                 _stored_answer, _stored_model_quality, _stored_session_quality, _unambiguous_json, _usage_fields, _valid_task)
else:
    # Detached execution uses this file as a script; Python then adds its
    # containing directory rather than the package parent to sys.path.
    from claude_adapter import (ClaudeAdapter, PRELAUNCH_ERRORS, child_environment, _absolute,
                                _stored_answer, _stored_model_quality, _stored_session_quality, _unambiguous_json, _usage_fields, _valid_task)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

if __package__ and "." in __package__:
    from ..ledger_privacy import checked_database
else:
    from ledger_privacy import checked_database

_TASK_ID = re.compile(r"[A-Za-z0-9_-]{1,100}\Z")
_WORKER_SCRIPT = str(Path(__file__).resolve())
_MAX_INPUT_BYTES = 900_000
_WINDOWS_HANDOFF = os.name == "nt"
_ACTIVE = ("reserved", "queued", "running", "submission_uncertain")
_EXIT_UNCONFIRMED = ("process_exit_unconfirmed", "process_still_running",
                     "worker_identity_unconfirmed", "operator_released")
_TERMINAL = ("succeeded", "incomplete", "failed", "operator_released", "finished_uncertain")
_BLOCKING_WHERE = ("(status IS NULL OR status NOT IN (?,?,?,?,?) OR "
                   "(status='finished_uncertain' AND error IN (?,?,?,?)))")
_BLOCKING_PARAMS = _TERMINAL + _EXIT_UNCONFIRMED


def _fingerprint(task, model, effort, session_evidence=False):
    fields = [task, model, effort]
    if session_evidence:
        fields.append("client_session_evidence_v1")
    return hashlib.sha256(json.dumps(fields, ensure_ascii=True).encode("ascii")).hexdigest()


def _recent(heartbeat, now):
    return type(heartbeat) in (int, float) and 0 <= now - heartbeat <= 10


def _confirmed_exit(result):
    return (result.get("local_exit_confirmed") is True
            and result.get("error") not in _EXIT_UNCONFIRMED
            and result.get("release_basis") != "operator_confirmed")


def _stored_local_exit(result, record_error=None):
    """Keep only explicit boolean evidence; conflicting exit errors fail closed."""
    value = result.get("local_exit_confirmed")
    if type(value) is not bool:
        return None
    return bool(value and _confirmed_exit(result) and record_error not in _EXIT_UNCONFIRMED
                and result.get("release_basis") != "operator_confirmed")


def _process_identity(pid: int) -> str | None:
    """Identify a live process by PID and creation time, never by PID alone."""
    if type(pid) is not int or pid <= 0:
        return None
    if os.name == "nt":
        import ctypes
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
            code = wintypes.DWORD()
            if not kernel.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value != 259:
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
        return None


def _worker_identity_state(pid, identity) -> str:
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
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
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


@contextmanager
def _connect(db: Path):
    # Only initialization may create the ledger. Never silently replace an
    # absent ledger while polling or running a detached worker.
    connection = sqlite3.connect(checked_database(db).as_uri() + "?mode=rw", uri=True, timeout=10)
    connection.row_factory = sqlite3.Row
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def _atomic_json(path: Path, value: dict) -> None:
    data = json.dumps(value, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
    # Exclusive creation and replacement avoid reading or following a prior
    # result path. The state directory must itself be private and trusted.
    temp = path.with_name(path.name + ".tmp-" + str(os.getpid()))
    fd = os.open(str(temp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        try:
            temp.unlink()
        except FileNotFoundError:
            pass


def _existing_ledger(state_dir) -> Path | None:
    """Locate an existing ledger for operator tools; never create one."""
    state = Path(_absolute(state_dir))
    db = state / "jobs.sqlite3"
    try:
        return checked_database(db)
    except (OSError, sqlite3.Error):
        return None


def blocking_jobs(state_dir) -> list[dict] | None:
    """Read-only list of jobs holding a local slot; None without a ledger."""
    db = _existing_ledger(state_dir)
    if db is None:
        return None
    con = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=10)
    con.row_factory = sqlite3.Row
    try:
        has_claims = con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='worker_claims'").fetchone()
        if has_claims:
            rows = con.execute("SELECT jobs.id,jobs.status,jobs.heartbeat,worker_claims.pid,worker_claims.identity "
                               "FROM jobs LEFT JOIN worker_claims ON worker_claims.job_id=jobs.id "
                               "WHERE " + _BLOCKING_WHERE.replace("status", "jobs.status").replace("error", "jobs.error") + " ORDER BY jobs.id", _BLOCKING_PARAMS).fetchall()
        else:
            rows = con.execute("SELECT id,status,heartbeat,NULL AS pid,NULL AS identity FROM jobs "
                               "WHERE " + _BLOCKING_WHERE + " ORDER BY id", _BLOCKING_PARAMS).fetchall()
    finally:
        con.close()
    return [{"job_id": row["id"], "state": row["status"],
             "worker_state": _worker_identity_state(row["pid"], row["identity"])}
            for row in rows]


def operator_release(state_dir, job_id: str) -> str:
    """Release only a fenced worker known exited after explicit user confirmation.

    Missing legacy identity, an active process, or inaccessible process state
    is never treated as evidence of exit. The caller separately confirms the
    official client exited; that statement is not an observed process exit.
    """
    if not isinstance(job_id, str) or not _TASK_ID.fullmatch(job_id):
        return "unknown_job"
    db = _existing_ledger(state_dir)
    if db is None:
        return "ledger_unavailable"
    con = sqlite3.connect(db.as_uri() + "?mode=rw", uri=True, timeout=10)
    con.row_factory = sqlite3.Row
    try:
        con.execute("BEGIN IMMEDIATE")
        # Even an otherwise successful update may fire a trigger that mutates
        # another task. Refuse the entire ledger while any jobs trigger exists.
        if con.execute("SELECT 1 FROM sqlite_master WHERE type='trigger' AND tbl_name='jobs' COLLATE NOCASE LIMIT 1").fetchone():
            return "unsafe_state"
        row = con.execute("SELECT status,error,heartbeat FROM jobs WHERE id=?", (job_id,)).fetchone()
        if row is None:
            return "unknown_job"
        if row["status"] not in _ACTIVE + _TERMINAL:
            return "unsafe_state"
        if row["status"] not in _ACTIVE and not (row["status"] == "finished_uncertain" and row["error"] in _EXIT_UNCONFIRMED):
            return "not_blocking"
        try:
            worker = con.execute("SELECT pid,identity FROM worker_claims WHERE job_id=?", (job_id,)).fetchone()
        except sqlite3.OperationalError:
            return "identity_unconfirmed"  # Legacy ledger, no worker fence.
        if worker is None:
            return "identity_unconfirmed"
        if row["status"] in ("reserved", "queued"):
            # A claim moves the row to running in the same transaction.
            return "unsafe_state"
        observed = _worker_identity_state(worker["pid"], worker["identity"])
        if observed == "running":
            return "worker_running"
        if observed != "exited":
            return "identity_unconfirmed"
        changed = con.execute("UPDATE jobs SET status='operator_released',error='operator_released' "
                              "WHERE id=? AND status=?", (job_id, row["status"])).rowcount
        if changed != 1:
            # A trigger can modify other rows and then ignore this update.
            # Roll back all effects; zero changes is not proof of no blocker.
            con.rollback()
            return "unsafe_state"
        con.commit()
        return "released"
    finally:
        con.close()


def _background():
    if __package__ and "." in __package__:
        from .. import background
    else:
        import background
    return background


class DurableClaudeAdapter:
    """Locally bounded, detached worker candidate; never retry uncertain jobs."""
    background = False
    desktop_notify = False

    def __init__(self, cli_path, profile_dir, work_dir, state_dir, model, effort,
                 *, enabled=False, timeout_seconds=900, max_concurrency=2, session_evidence=False):
        self.cli_path = _absolute(cli_path)
        self.profile_dir = _absolute(profile_dir)
        self.work_dir = _absolute(work_dir)
        self.state_dir = Path(_absolute(state_dir))
        if self.state_dir.is_symlink() or not self.state_dir.is_dir():
            raise ValueError("state directory must be an existing private directory")
        attrs = self.state_dir.lstat()
        if getattr(attrs, "st_file_attributes", 0) & 0x400:
            raise ValueError("state directory cannot be a reparse point")
        if type(max_concurrency) is not int or not 1 <= max_concurrency <= 8:
            raise ValueError("invalid max_concurrency")
        # Delegate model, effort, timeout, and enabled validation to the same
        # code that eventually starts the CLI, but do not call it here.
        self._adapter = ClaudeAdapter(self.cli_path, self.profile_dir, self.work_dir,
                                      model, effort, enabled=enabled,
                                      timeout_seconds=timeout_seconds, session_evidence=session_evidence)
        self.model, self.effort, self.enabled = model, effort, enabled
        self.session_evidence = session_evidence
        self.timeout, self.max_concurrency = timeout_seconds, max_concurrency
        self.db = checked_database(self.state_dir / "jobs.sqlite3", create=True)
        with _connect(self.db) as con:
            con.execute("CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, "
                        "status TEXT NOT NULL, error TEXT, heartbeat REAL, output_file TEXT)")
            con.execute("CREATE TABLE IF NOT EXISTS session_evidence_intents (job_id TEXT PRIMARY KEY, "
                        "session_id TEXT NOT NULL, quality_json TEXT)")
            con.execute("CREATE TABLE IF NOT EXISTS worker_claims (job_id TEXT PRIMARY KEY, "
                        "pid INTEGER NOT NULL, identity TEXT)")

    def login(self) -> dict:
        return self._adapter.login()

    def status(self) -> dict:
        with _connect(self.db) as con:
            rows = con.execute("SELECT status,heartbeat FROM jobs WHERE " + _BLOCKING_WHERE, _BLOCKING_PARAMS).fetchall()
            finished_unresolved = con.execute("SELECT COUNT(*) FROM jobs WHERE status IN "
                                              "('finished_uncertain','operator_released') AND NOT (status='finished_uncertain' "
                                              "AND COALESCE(error,'') IN (?,?,?,?))", _EXIT_UNCONFIRMED).fetchone()[0]
        # A recent heartbeat is a local observation, not proof that a worker
        # or its provider child is alive. Uncertain rows continue to own slots.
        now = time.time()
        observed = sum(row[0] in ("queued", "running") and _recent(row[1], now) for row in rows)
        n = len(rows)
        return {"provider": "claude", "configured": self.enabled, "ready": None,
                "verification": "not_verified", "local_active": n,
                "local_observed_inflight": observed, "local_uncertain": n - observed,
                "local_finished_unresolved": finished_unresolved,
                "local_limit": self.max_concurrency}

    def find_job(self, task_id: str) -> str | None:
        """Return an existing job handle without launching or retrying work."""
        if not isinstance(task_id, str) or not _TASK_ID.fullmatch(task_id):
            return None
        try:
            with _connect(self.db) as con:
                row = con.execute("SELECT id FROM jobs WHERE id=?", (task_id,)).fetchone()
        except (OSError, sqlite3.Error):
            return None
        return row[0] if row else None

    def submit(self, task: str, task_id: str) -> dict:
        if not self.enabled:
            return {"status": "not_submitted", "reason": "adapter_unavailable"}
        if not _valid_task(task):
            return {"status": "not_submitted", "reason": "invalid_task"}
        if not isinstance(task_id, str) or not _TASK_ID.fullmatch(task_id):
            return {"status": "not_submitted", "reason": "invalid_task_id"}
        legacy_fingerprint = _fingerprint(task, self.model, self.effort)
        evidence_fingerprint = _fingerprint(task, self.model, self.effort, True)
        fingerprint = evidence_fingerprint if self.session_evidence else legacy_fingerprint
        session_id = None
        with _connect(self.db) as con:
            con.execute("BEGIN IMMEDIATE")
            old = con.execute("SELECT fingerprint,status,error,heartbeat FROM jobs WHERE id=?", (task_id,)).fetchone()
            if old:
                if old["fingerprint"] not in (legacy_fingerprint, evidence_fingerprint):
                    return {"status": "not_submitted", "reason": "task_id_conflict"}
                prior = old["status"]
                if prior in ("queued", "running"):
                    heartbeat = old["heartbeat"]
                    if not _recent(heartbeat, time.time()):
                        prior = "submission_uncertain"
                    return {"status": prior, "job_id": task_id, "replayed": True}
                if prior not in ("succeeded", "incomplete", "failed"):
                    return {"status": "submission_uncertain", "job_id": task_id, "replayed": True}
                # This invocation did not start new work. Return the handle
                # of the original terminal record so callers can poll it; do
                # not claim that a finished or failed job is queued.
                outcome = ("not_submitted" if prior == "failed" and old["error"] in
                           ("worker_setup_failed", "input_too_large") else prior)
                return {"status": "not_submitted", "reason": "already_submitted",
                        "job_id": task_id, "replayed": True, "existing_status": outcome}
            active = con.execute("SELECT COUNT(*) FROM jobs WHERE " + _BLOCKING_WHERE, _BLOCKING_PARAMS).fetchone()[0]
            if active >= self.max_concurrency:
                return {"status": "not_submitted", "reason": "provider_busy"}
            if self.session_evidence:
                try:
                    session_id = str(uuid.uuid4())
                except Exception:
                    # The transaction has not reserved or launched anything.
                    return {"status": "not_submitted", "reason": "session_evidence_unavailable"}
            con.execute("INSERT INTO jobs VALUES (?,?,'reserved',NULL,NULL,NULL)", (task_id, fingerprint))
            if session_id:
                con.execute("INSERT INTO session_evidence_intents VALUES (?,?,NULL)", (task_id, session_id))

        payload = json.dumps({"job_id": task_id, "task": task, "cli_path": self.cli_path, "profile_dir": self.profile_dir,
                              "work_dir": self.work_dir, "model": self.model, "effort": self.effort,
                              "timeout_seconds": self.timeout, "session_evidence": self.session_evidence,
                              "session_id": session_id}, ensure_ascii=True).encode("ascii")
        if len(payload) > _MAX_INPUT_BYTES:
            # No worker or provider has been started yet.
            if not self._set_if_reserved(task_id, "failed", "input_too_large"):
                return {"status": "submission_uncertain", "job_id": task_id}
            return {"status": "not_submitted", "reason": "invalid_task"}
        try:
            kwargs = {"stdin": subprocess.PIPE, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
                      "cwd": self.work_dir, "shell": False, "close_fds": True,
                      "env": child_environment(os.environ, self.profile_dir, self.work_dir)}
            if os.name == "nt":
                kwargs["creationflags"] = (getattr(subprocess, "CREATE_NO_WINDOW", 0) |
                                           getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
            else:
                kwargs["start_new_session"] = True
        except Exception:
            # No process launch was attempted, so this reservation can safely
            # stop occupying a slot. Keep the task record to prevent replays.
            if not self._set_if_reserved(task_id, "failed", "worker_setup_failed"):
                return {"status": "submission_uncertain", "job_id": task_id}
            return {"status": "not_submitted", "reason": "worker_unavailable"}
        if self.background is True and _WINDOWS_HANDOFF:
            try:
                if _background().launch("claude", self.state_dir, task_id, kwargs["env"], self.work_dir,
                                        payload=payload, desktop_notify=self.desktop_notify is True):
                    return {"status": "queued", "job_id": task_id, "execution": "independent"}
                # Seal only a pristine reservation. A late worker cannot claim
                # it once sealed; a worker that already claimed it wins.
                if self._set_if_reserved(task_id, "failed", "worker_setup_failed"):
                    return {"status": "not_submitted", "reason": "worker_unavailable"}
            except Exception:
                pass
            return {"status": "submission_uncertain", "job_id": task_id,
                    "reason": "worker_start_unconfirmed", "execution": "unconfirmed"}
        try:
            command = [sys.executable, "-B", _WORKER_SCRIPT, "--worker", str(self.state_dir), task_id]
            if self.desktop_notify is True:
                command.append("--desktop-notify")
            process = subprocess.Popen(command, **kwargs)
        except Exception:
            # A spawn error alone is not a durable proof that no worker was
            # created. Preserve the ID and slot until an operator reconciles.
            try:
                self._set_if_reserved(task_id, "submission_uncertain", "worker_unavailable")
            except Exception:
                pass
            return {"status": "submission_uncertain", "job_id": task_id,
                    "reason": "worker_unavailable"}
        # Once a worker exists, failure to write or observe a receipt does not
        # prove that it failed to submit. Preserve the ID and never relaunch.
        try:
            threading.Thread(target=process.wait, daemon=True).start()
        except RuntimeError:
            # A reaper failure must not be reported as not_submitted: the
            # independently started worker already exists and may run.
            pass
        try:
            process.stdin.write(payload)
            process.stdin.close()
        except (OSError, ValueError, BrokenPipeError):
            try:
                process.stdin.close()
            except (OSError, ValueError):
                pass
            self._set_if_reserved(task_id, "submission_uncertain", "dispatch_interrupted")
            return {"status": "submission_uncertain", "job_id": task_id, "reason": "dispatch_interrupted"}
        self._set_if_reserved(task_id, "queued", None)
        if self.background is True:
            def claimed_pid():
                with _connect(self.db) as conn:
                    claim = conn.execute("SELECT pid FROM worker_claims WHERE job_id=?", (task_id,)).fetchone()
                    return claim[0] if claim else None

            return _background().session_receipt(process, task_id, claimed_pid)
        return {"status": "queued", "job_id": task_id}

    def proves_setup_aborted(self, task_id: str, job_id: str) -> bool:
        """Only a sealed reservation with no worker claim proves a failed handoff."""
        if job_id != task_id or not _TASK_ID.fullmatch(task_id):
            return False
        with _connect(self.db) as con:
            return con.execute(
                "SELECT 1 FROM jobs WHERE id=? AND status='failed' AND error='worker_setup_failed' "
                "AND heartbeat IS NOT NULL AND output_file IS NULL "
                "AND NOT EXISTS (SELECT 1 FROM worker_claims WHERE job_id=jobs.id)",
                (job_id,)).fetchone() is not None

    def _set_if_reserved(self, job_id, status, error):
        with _connect(self.db) as con:
            changed = con.execute("UPDATE jobs SET status=?,error=?,heartbeat=? WHERE id=? AND status='reserved' "
                                  "AND error IS NULL AND heartbeat IS NULL AND output_file IS NULL "
                                  "AND NOT EXISTS (SELECT 1 FROM worker_claims WHERE job_id=jobs.id)",
                                  (status, error, time.time(), job_id)).rowcount
        return changed == 1

    def poll(self, job_id: str) -> dict:
        if not isinstance(job_id, str) or not _TASK_ID.fullmatch(job_id):
            return {"status": "submission_uncertain", "error": "unknown_job"}
        try:
            with _connect(self.db) as con:
                row = con.execute("SELECT status,error,heartbeat,output_file FROM jobs WHERE id=?", (job_id,)).fetchone()
                evidence_row = con.execute("SELECT quality_json FROM session_evidence_intents WHERE job_id=?", (job_id,)).fetchone()
        except (OSError, sqlite3.Error):
            return {"status": "submission_uncertain", "error": "job_state_unavailable"}
        if row is None:
            return {"status": "submission_uncertain", "error": "unknown_job"}
        session_quality = None
        if evidence_row is not None:
            try:
                session_quality = _stored_session_quality(json.loads(evidence_row[0])) if evidence_row[0] else _stored_session_quality(None)
            except (ValueError, TypeError, RecursionError):
                session_quality = _stored_session_quality(None)
        status, error, heartbeat, output_file = row
        if status == "operator_released":
            result = {"status": "submission_uncertain", "error": "operator_released",
                      "local_exit_confirmed": False, "release_basis": "operator_confirmed"}
            if session_quality is not None:
                result["quality_verification"] = {**_stored_model_quality(None), **session_quality}
            return result
        if status == "finished_uncertain":
            # Local CLI exit is confirmed, but the remote outcome is not.
            # It does not occupy a live local slot and cannot be re-sent.
            result = {"status": "submission_uncertain", "error": error,
                      "local_exit_confirmed": error not in _EXIT_UNCONFIRMED}
            if session_quality is not None:
                result["quality_verification"] = {**_stored_model_quality(None), **session_quality}
            return result
        if status in ("succeeded", "incomplete"):
            # Only the expected fixed filename inside the private state root is
            # accepted. A missing/corrupt output does not authorize a retry.
            expected = job_id + ".result.json"
            if output_file != expected:
                result = {"status": "submission_uncertain", "error": "result_unavailable"}
                if session_quality is not None:
                    result["quality_verification"] = {**_stored_model_quality(None), **session_quality}
                return result
            path = self.state_dir / expected
            try:
                if path.is_symlink() or getattr(path.lstat(), "st_file_attributes", 0) & 0x400:
                    raise ValueError("unsafe result path")
                result = _unambiguous_json(path.read_text(encoding="utf-8"))
                if (not isinstance(result, dict) or result.get("job_id", job_id) != job_id
                        or result.get("status", status) != status):
                    raise ValueError("mismatched result")
                safe = _stored_answer(status, result, session_quality,
                                      usage_job_id=job_id if error in (None, "") else None)
                local_exit = _stored_local_exit(result, error)
                if local_exit is not None:
                    safe["local_exit_confirmed"] = local_exit
                return safe
            except (OSError, ValueError, RecursionError):
                result = {"status": "submission_uncertain", "error": "result_unavailable"}
                if session_quality is not None:
                    result["quality_verification"] = {**_stored_model_quality(None), **session_quality}
                return result
        if (status not in ("queued", "running", "submission_uncertain", "failed")
                or (status in ("queued", "running") and not _recent(heartbeat, time.time()))):
            result = {"status": "submission_uncertain", "error": "job_state_unavailable"}
            if session_quality is not None:
                result["quality_verification"] = {**_stored_model_quality(None), **session_quality}
            return result
        result = {"status": status}
        if error:
            result["error"] = error
        if session_quality is not None:
            result["quality_verification"] = {**_stored_model_quality(None), **session_quality}
        return result


def _run_worker(state_dir: str, job_id: str, *, raw=None, claimed_callback=None, desktop_notify=False) -> None:
    if not isinstance(job_id, str) or not _TASK_ID.fullmatch(job_id):
        return
    state = Path(_absolute(state_dir))
    db = state / "jobs.sqlite3"
    owner = None
    claimed = ("id=? AND fingerprint=? "
               "AND EXISTS (SELECT 1 FROM worker_claims WHERE job_id=jobs.id AND pid=? AND identity IS ?)")
    owned = (claimed + " AND output_file IS NULL "
             "AND (status='running' OR (status='submission_uncertain' AND error='provider_slow'))")

    terminal = None

    def update(status, error=None):
        nonlocal terminal
        if owner is None:
            return False
        with _connect(db) as con:
            changed = con.execute("UPDATE jobs SET status=?,error=?,heartbeat=? WHERE " + owned,
                                  (status, error, time.time(), *owner)).rowcount
        if changed == 1 and status in ("failed", "finished_uncertain"):
            terminal = (status, {})
        return changed == 1

    def commit_result(output_file, saved):
        nonlocal terminal
        # Only publish while holding the same writer lock that establishes
        # ownership. A rejected late update must leave the winning file intact.
        with _connect(db) as con:
            con.execute("BEGIN IMMEDIATE")
            if session_evidence and not con.execute(
                    "SELECT 1 FROM session_evidence_intents WHERE job_id=? AND session_id=?",
                    (job_id, message["session_id"])).fetchone():
                return False
            error = "invalid_provider_response" if saved["status"] == "incomplete" else None
            changed = con.execute("UPDATE jobs SET status=?,error=?,heartbeat=?,output_file=? WHERE " + owned,
                                  (saved["status"], error, time.time(), output_file, *owner)).rowcount
            if changed != 1:
                return False
            try:
                _atomic_json(state / output_file, saved)
            except Exception:
                # Roll back the unpublished result. Exit was confirmed before
                # entering this transaction. Recheck ownership on the fallback.
                con.rollback()
                update("finished_uncertain", "result_unavailable")
                return False
            if session_evidence and saved["status"] == "succeeded":
                changed = con.execute("UPDATE session_evidence_intents SET quality_json=? "
                                      "WHERE job_id=? AND session_id=?",
                                      (pending_json, job_id, message["session_id"])).rowcount
                if changed != 1:
                    raise ValueError("session intent unavailable")
        terminal = (saved["status"], saved)
        return True
    try:
        # Claim the original job before any provider process can start. The
        # unique claim and release transaction form a durable single-launch
        # fence; legacy workers never create a claim and remain unreleasable.
        pid = os.getpid()
        identity = _process_identity(pid)
        with _connect(db) as con:
            con.execute("BEGIN IMMEDIATE")
            # A worker may be launched by an older still-running coordinator
            # against an existing ledger that predates worker_claims. Creating
            # this additive table here preserves that original request.
            con.execute("CREATE TABLE IF NOT EXISTS worker_claims (job_id TEXT PRIMARY KEY, "
                        "pid INTEGER NOT NULL, identity TEXT)")
            # Never infer an unstarted job from a missing claim alone. Legacy
            # running and uncertain rows may already have reached the client.
            row = con.execute("SELECT status,fingerprint,heartbeat FROM jobs WHERE id=? "
                              "AND status IN ('reserved','queued') AND error IS NULL AND output_file IS NULL "
                              "AND NOT EXISTS (SELECT 1 FROM worker_claims WHERE job_id=jobs.id)", (job_id,)).fetchone()
            if (row is None or (row["status"] == "reserved" and row["heartbeat"] is not None)
                    or (row["status"] == "queued" and not (type(row["heartbeat"]) in (int, float)
                                                           and 0 < row["heartbeat"] <= time.time()))):
                return
            try:
                if con.execute("INSERT INTO worker_claims VALUES (?,?,?)", (job_id, pid, identity)).rowcount != 1:
                    raise ValueError("worker claim unavailable")
            except sqlite3.IntegrityError:
                return
            changed = con.execute("UPDATE jobs SET status='running',heartbeat=? WHERE id=? AND status=?",
                                  (time.time(), job_id, row["status"])).rowcount
            if changed != 1:
                raise ValueError("worker claim not committed")
        owner = (job_id, row["fingerprint"], pid, identity)
        if claimed_callback is not None:
            claimed_callback()
        if raw is None:
            raw = sys.stdin.buffer.read(_MAX_INPUT_BYTES + 1)
        if len(raw) > _MAX_INPUT_BYTES:
            raise ValueError("input too large")
        message = _unambiguous_json(raw.decode("utf-8"))
        task = message["task"]
        session_evidence = message.get("session_evidence", False)
        if (not _valid_task(task) or type(session_evidence) is not bool
                or message.get("job_id", job_id) != job_id or message.get("provider", "claude") != "claude"
                or row["fingerprint"] != _fingerprint(task, message["model"], message["effort"], session_evidence)):
            raise ValueError("invalid worker request")
        if session_evidence:
            pending_json = json.dumps({**_stored_session_quality(None), "client_evidence_status": "pending",
                                       "session_cleanup": "unconfirmed"}, ensure_ascii=True)
            with _connect(db) as con:
                intent = con.execute("SELECT session_id FROM session_evidence_intents WHERE job_id=?", (job_id,)).fetchone()
            if intent is None or intent[0] != message.get("session_id"):
                raise ValueError("missing session intent")
        adapter = ClaudeAdapter(message["cli_path"], message["profile_dir"], message["work_dir"],
                                message["model"], message["effort"], enabled=True,
                                timeout_seconds=message["timeout_seconds"], max_concurrency=1,
                                session_evidence=session_evidence)
        # Reading the pipe can block. Recheck ownership immediately before
        # dispatch so a damaged or replaced claim cannot launch the client.
        with _connect(db) as con:
            if not con.execute("SELECT 1 FROM jobs WHERE status='running' AND " + owned, owner).fetchone():
                return
        receipt = (adapter.submit(task, job_id, _session_id=message["session_id"]) if session_evidence
                   else adapter.submit(task, job_id))
        if (receipt.get("job_id", job_id) != job_id
                or (receipt.get("status") == "queued" and "job_id" not in receipt)):
            update("submission_uncertain", "invalid_provider_response")
            return
        if receipt.get("status") != "queued":
            # An uncertain receipt may represent a real submission: preserve
            # its slot and ID rather than falsely marking it as failed.
            if receipt.get("status") == "not_submitted":
                update("failed", "worker_unavailable")
            else:
                update("submission_uncertain", "worker_unavailable")
            return
        while True:
            result = adapter.poll(job_id)
            status = result.get("status")
            if (result.get("job_id", job_id) != job_id or
                    status not in ("queued", "running", "submission_uncertain", "succeeded", "incomplete", "failed")):
                update("submission_uncertain", "invalid_provider_response")
                return
            # A NULL intent already projects unavailable evidence. Writing it
            # again on progress or failure could clobber a later owner's data.
            if status in ("succeeded", "incomplete"):
                filename = job_id + ".result.json"
                # A new terminal result must have positive, non-conflicting
                # local process-exit evidence before it can free the slot.
                # Older persisted successes remain readable without inferring it.
                if (not _confirmed_exit(result) or not isinstance(result.get("output"), str)
                        or (session_evidence and result.get("session_bound") is not True)):
                    update("submission_uncertain", "invalid_provider_response")
                    return
                try:
                    saved = {"job_id": job_id, "status": status, "output": result["output"]}
                    if status == "succeeded":
                        saved["quality_verification"] = _stored_model_quality(
                            result.get("quality_verification"), message["model"])
                        saved.update(_usage_fields(job_id, result, saved["quality_verification"]))
                        if result.get("content_status") in ("incomplete", "refused"):
                            saved["content_status"] = result["content_status"]
                    else:
                        saved["content_status"] = "incomplete"
                    if result.get("truncated") is True:
                        saved["truncated"] = True
                    local_exit = _stored_local_exit(result)
                    if local_exit is not None:
                        saved["local_exit_confirmed"] = local_exit
                except Exception:
                    # A completed provider result could not be saved. Never
                    # expose it as a usable result or launch the job again.
                    # Free only the local slot when this precise response
                    # carries explicit evidence of the CLI process exit.
                    durable_status = ("finished_uncertain" if _confirmed_exit(result)
                                      else "submission_uncertain")
                    update(durable_status, "result_unavailable")
                    return
                if not commit_result(filename, saved):
                    return
                # The answer and its ledger status must already be durable
                # before any operation that may delete the client session.
                # A crash or error in collection does not invalidate the
                # committed result and never authorizes another submission.
                if session_evidence and status == "succeeded":
                    # Pending/unconfirmed and succeeded were committed in
                    # the same transaction before any session access.
                    try:
                        if __package__:
                            from .session_evidence import collect_session_evidence
                        else:
                            from session_evidence import collect_session_evidence
                        safe_session = _stored_session_quality(collect_session_evidence(
                            message["profile_dir"], message["work_dir"], message["session_id"],
                            message["model"], message["effort"], process_exit_confirmed=True, enabled=True,
                            durable_result_saved=True))
                    except Exception:
                        return
                    try:
                        with _connect(db) as con:
                            con.execute("UPDATE session_evidence_intents SET quality_json=? "
                                        "WHERE job_id=? AND session_id=? AND quality_json=? "
                                        "AND EXISTS (SELECT 1 FROM jobs WHERE status='succeeded' "
                                        "AND output_file=? AND " + claimed + ")",
                                        (json.dumps(safe_session, ensure_ascii=True), job_id, message["session_id"],
                                         pending_json, filename, *owner))
                    except (OSError, sqlite3.Error):
                        pass
                return
            if status == "failed":
                # An explicit pre-launch failure has not started a model CLI.
                # Any other failure only releases the slot with verified exit.
                error = result.get("error")
                prelaunch = (error in PRELAUNCH_ERRORS
                             and result.get("release_basis") != "operator_confirmed")
                update("failed" if prelaunch or _confirmed_exit(result) else "submission_uncertain", error)
                return
            if status == "submission_uncertain" and result.get("error") != "provider_slow":
                # Only an explicit, verified local exit can free this local
                # slot. The remote result remains unknown and is never retried.
                durable_status = ("finished_uncertain" if _confirmed_exit(result)
                                  else "submission_uncertain")
                update(durable_status, result.get("error"))
                return
            if not update("submission_uncertain" if status == "submission_uncertain" else "running", result.get("error")):
                return
            time.sleep(1)
    except Exception:
        # If anything fails after a worker has started, the provider may have
        # received a request. Keep the job and its slot in the uncertain state.
        try:
            update("submission_uncertain", "worker_error")
        except Exception:
            pass
    finally:
        if terminal is not None:
            try:
                _background().notify("claude", state, job_id, *terminal, desktop_notify=desktop_notify)
            except Exception:
                pass


if __name__ == "__main__" and sys.argv[1:2] == ["--worker"] and (
        len(sys.argv) == 4 or sys.argv[4:] == ["--desktop-notify"]):
    _run_worker(sys.argv[2], sys.argv[3], desktop_notify=len(sys.argv) == 5)
