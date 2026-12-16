"""Opt-in handoff of one worker to Windows Task Scheduler.

The scheduled command contains only the interpreter, this module and a random
ticket. A short-lived, user-encrypted memory mapping carries the normal worker
input and its already-filtered environment. The provider ledger, not the
ticket, is the single-use launch fence.
"""
from __future__ import annotations

import ctypes as ct
import json
import mmap
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import uuid


_HERE = Path(__file__).resolve().parent
_CAPACITY = 2_500_000
_HEADER = 5  # Claim flag followed by a 32-bit ciphertext length.
_PREFIX = "Local\\AI-Team-"


class _Blob(ct.Structure):
    _fields_ = [("size", ct.c_uint32), ("data", ct.c_void_p)]


def _crypt(data: bytes, *, decrypt=False) -> bytes:
    """Current-user DPAPI. Do not request UI or machine-wide protection."""
    lib = ct.WinDLL("crypt32", use_last_error=True)
    transform = lib.CryptUnprotectData if decrypt else lib.CryptProtectData
    transform.argtypes = [ct.POINTER(_Blob), ct.c_void_p, ct.c_void_p, ct.c_void_p,
                          ct.c_void_p, ct.c_uint32, ct.POINTER(_Blob)]
    transform.restype = ct.c_int
    free = ct.WinDLL("kernel32").LocalFree
    free.argtypes, free.restype = [ct.c_void_p], ct.c_void_p
    buf = ct.create_string_buffer(data)
    source, output = _Blob(len(data), ct.addressof(buf)), _Blob()
    if not transform(ct.byref(source), None, None, None, None, 1, ct.byref(output)):
        raise OSError("worker handoff unavailable")
    try:
        return ct.string_at(output.data, output.size)
    finally:
        free(output.data)


# Demand only. No logon/startup trigger, saved credentials or elevated token.
# Registration uses CREATE, never UPDATE. Never stop a running instance.
_SCHEDULE = r"""
$ErrorActionPreference='Stop'
$mm = [IO.MemoryMappedFiles.MemoryMappedFile]::OpenExisting(
    'Local\AI-Team-' + $env:AC_TICKET, [IO.MemoryMappedFiles.MemoryMappedFileRights]::Read)
$view = $mm.CreateViewAccessor(0,1,[IO.MemoryMappedFiles.MemoryMappedFileAccess]::Read)
$svc = New-Object -ComObject Schedule.Service
$svc.Connect()
$folder = $svc.GetFolder('\')
$def = $svc.NewTask(0)
$user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$def.Principal.UserId = $user
$def.Principal.LogonType = 3
$def.Principal.RunLevel = 0
$def.Settings.DisallowStartIfOnBatteries = $false
$def.Settings.StopIfGoingOnBatteries = $false
$def.Settings.ExecutionTimeLimit = 'PT2H'
$def.Settings.AllowDemandStart = $true
$action = $def.Actions.Create(0)
$action.Path = $env:AC_PYTHON
$action.Arguments = $env:AC_PARAMS
$action.WorkingDirectory = $env:AC_HERE
$name = 'AI-Team-Once-' + $env:AC_TICKET
$entry = $folder.RegisterTaskDefinition($name,$def,2,$user,$null,3)
try {
    $null = $entry.Run($null)
    $timer = [Diagnostics.Stopwatch]::StartNew()
    while ($timer.Elapsed.TotalSeconds -lt 20 -and $view.ReadByte(0) -eq 0) {
        Start-Sleep -Milliseconds 50
    }
} finally {
    $folder.DeleteTask($name,0)
    $view.Dispose()
    $mm.Dispose()
}
"""


def _schedule(ticket: str) -> bool:
    exe = Path(sys.executable).with_name("pythonw.exe")
    if not exe.is_file():
        return False
    ps = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    params = subprocess.list2cmdline(["-I", "-S", "-B", str(_HERE / "background.py"), ticket])
    env = {k: v for k, v in os.environ.items() if k.upper() in {
        "SYSTEMROOT", "WINDIR", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "PROGRAMDATA",
        "TEMP", "TMP", "SYSTEMDRIVE", "COMPUTERNAME", "USERNAME", "USERDOMAIN"}}
    env.update(AC_PYTHON=str(exe), AC_HERE=str(_HERE), AC_TICKET=ticket, AC_PARAMS=params)
    proc = subprocess.run([str(ps), "-NoProfile", "-NonInteractive", "-Command", _SCHEDULE],
                          cwd=_HERE, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW,
                          timeout=30)
    return proc.returncode == 0


def launch(provider: str, state_dir: Path, job_id: str, env: dict, cwd: str | Path,
           *, payload: bytes | None = None, desktop_notify: bool = False) -> bool:
    """False includes lost acknowledgements. Callers must check the ledger."""
    try:
        ticket = uuid.uuid4().hex
        data = {"provider": provider, "state": str(state_dir), "job": job_id,
                "env": env, "cwd": str(cwd), "desktop_notify": desktop_notify is True,
                "ticket": ticket, "expires": time.time() + 40,
                "input": payload.decode("ascii") if payload is not None else None}
        encrypted = _crypt(json.dumps(data, ensure_ascii=True, allow_nan=False).encode("ascii"))
        if not 0 < len(encrypted) <= _CAPACITY - _HEADER:
            return False
        with mmap.mmap(-1, _CAPACITY, tagname=_PREFIX + ticket) as shared:
            shared[:_HEADER] = b"\0" + len(encrypted).to_bytes(4, "little")
            shared[_HEADER:_HEADER + len(encrypted)] = encrypted
            return _schedule(ticket) and shared[0] == 1
    except Exception:
        return False


def _consume(ticket: str) -> int:
    if not re.fullmatch("[0-9a-f]{32}", ticket):
        return 2
    with mmap.mmap(-1, _CAPACITY, tagname=_PREFIX + ticket) as shared:
        size = int.from_bytes(shared[1:_HEADER], "little")
        if shared[0] or not 0 < size <= _CAPACITY - _HEADER:
            return 2
        packet = _crypt(shared[_HEADER:_HEADER + size], decrypt=True)
        msg = json.loads(packet.decode("ascii"))
        if (msg["ticket"] != ticket or not time.time() <= msg["expires"] <= time.time() + 45
                or msg["provider"] not in ("claude", "grok")
                or not Path(msg["state"]).is_absolute() or not Path(msg["cwd"]).is_absolute()):
            return 2

        def claimed():
            # Only after the provider ledger committed this worker's claim.
            shared[_HEADER:_HEADER + size] = bytes(size)
            shared[0] = 1

        # Discard the scheduler's ambient environment before any adapter code.
        os.environ.clear()
        os.environ.update(msg["env"])
        os.chdir(msg["cwd"])
        sys.path.insert(0, str(_HERE))
        options = dict(claimed_callback=claimed, desktop_notify=msg["desktop_notify"] is True)
        if msg["provider"] == "claude":
            from claude.durable_claude import _run_worker
            _run_worker(msg["state"], msg["job"], raw=msg["input"].encode("ascii"), **options)
            return 0
        from grok.durable_grok import worker_main
        return worker_main(msg["state"], msg["job"], **options)


def session_receipt(process, job_id, claimed_pid):
    """Popen started a POSIX session. Also require that worker's ledger claim."""
    try:
        if type(process.pid) is int and process.pid > 0:
            deadline = time.monotonic() + 5
            while True:
                if claimed_pid() == process.pid:
                    return {"status": "queued", "job_id": job_id, "execution": "independent"}
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.05)
    except Exception:
        pass
    return {"status": "submission_uncertain", "job_id": job_id,
            "reason": "worker_start_unconfirmed", "execution": "unconfirmed"}


def notify(provider, state_dir, job_id, status, result, *, desktop_notify=False):
    """Publish only committed terminal states. Failure cannot alter a job."""
    try:
        if status == "finished_uncertain":
            status = "submission_uncertain"
        elif status == "succeeded":
            if result.get("content_status") == "refused":
                status = "refused"
            elif result.get("truncated") is True or result.get("content_status") == "incomplete":
                status = "incomplete"
        elif status not in ("incomplete", "failed", "not_submitted"):
            return
        if __package__:
            from .completion import worker_done
        else:
            from completion import worker_done
        worker_done(provider, state_dir, job_id, status, desktop_notify=desktop_notify is True)
    except Exception:
        pass


if __name__ == "__main__":
    try:
        code = _consume(sys.argv[1]) if os.name == "nt" and len(sys.argv) == 2 else 2
    except Exception:
        code = 2
    raise SystemExit(code)
