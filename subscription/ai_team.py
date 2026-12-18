"""Run the local Claude/Grok collaboration server or the official login flow."""
from __future__ import annotations

import argparse
from contextlib import ExitStack, closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "core"))

from coordinator import Coordinator, InputError, REVIEWABLE, plan_work  # noqa: E402
from resource_inventory import inventory  # noqa: E402
from ledger_privacy import checked_database, ledger_permission_issue  # noqa: E402
from mcp_stdio import serve  # noqa: E402
from claude.durable_claude import DurableClaudeAdapter as ClaudeAdapter  # noqa: E402
from claude import durable_claude as claude_ledger  # noqa: E402
from grok import durable_grok as grok_ledger  # noqa: E402
from claude.readonly_ledger import ReadOnlyClaudeLedger  # noqa: E402
from grok.durable_grok import DurableGrokAdapter as GrokAdapter  # noqa: E402
from claude.claude_adapter import ClaudeAdapter as ClaudeLoginAdapter, valid_session_evidence_model  # noqa: E402
from grok.grok_adapter import GrokAdapter as GrokLoginAdapter  # noqa: E402
from claude import claude_adapter as claude_rules  # noqa: E402
from grok import grok_adapter as grok_rules  # noqa: E402


def rejected_install_options(args: argparse.Namespace) -> list[str]:
    """Name options the adapters would refuse when the server later starts.

    Only option names are returned, never their values. Passing this check
    does not show that an account can actually use the model or effort.
    """
    checks = (("--claude-model", claude_rules.valid_model(args.claude_model)),
              ("--claude-effort", claude_rules.valid_effort(args.claude_effort)),
              ("--grok-model", getattr(args, "_grok_model_explicit", False) and grok_rules.valid_model(args.grok_model)),
              ("--grok-effort", grok_rules.valid_effort(args.grok_effort)))
    rejected = [name for name, accepted in checks if not accepted]
    for option in ("data-dir", "claude-cli", "grok-cli", "claude-profile", "grok-profile"):
        value = getattr(args, option.replace("-", "_"))
        if value is not None and not value.strip():
            rejected.append("--" + option)
    return rejected


def _cli_path(path: str | Path) -> str:
    """Keep launcher links stable while expanding Windows short names when possible."""
    absolute = os.path.abspath(os.fspath(path))
    if os.name != "nt":
        return absolute
    try:
        import ctypes
        from ctypes import wintypes
        convert = ctypes.WinDLL("kernel32", use_last_error=True).GetLongPathNameW
        convert.argtypes = (wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD)
        convert.restype = wintypes.DWORD
        size = convert(absolute, None, 0)
        if not size or size > 32768:
            return absolute
        buffer = ctypes.create_unicode_buffer(size + 1)
        written = convert(absolute, buffer, len(buffer))
        return buffer.value if 0 < written < len(buffer) else absolute
    except (OSError, AttributeError, ValueError):
        return absolute


def _find_launcher(name: str) -> str | None:
    """Locate a launcher without running it or resolving its final symlink."""
    name = os.path.expanduser(name)
    if os.name != "nt":
        return shutil.which(name)

    # On Windows shutil.which may implicitly prefer the working directory
    # over PATH. Never pin a project-local namesake for a bare command.
    if os.path.dirname(name):
        candidates = [name]
    else:
        directories = (entry.strip('"') for entry in os.get_exec_path())
        candidates = [os.path.join(d, name) for d in directories if os.path.isabs(d)]
    allowed = (".exe", ".com", ".cmd", ".bat")
    if os.path.splitext(name)[1].lower() in allowed:
        extensions = [""]
    else:
        pathext = os.environ.get("PATHEXT") or ".COM;.EXE;.BAT;.CMD"
        extensions = [ext for ext in pathext.split(os.pathsep) if ext.lower() in allowed]
    for candidate in candidates:
        for ext in extensions:
            path = candidate + ext
            if os.path.isfile(path) and os.access(path, os.X_OK):
                return path
    return None


def executable(name: str) -> str | None:
    found = _find_launcher(name)
    return _cli_path(found) if found else None


_MIN_PYTHON = (3, 11)
_PYTHON_REQUIREMENT = "Python " + ".".join(map(str, _MIN_PYTHON)) + "+"
_PYTHON_PROBE_OUTPUT = b"ai-team-python-supported\n"
_PYTHON_PROBE = (
    "import sys; "
    f"sys.exit(1) if sys.version_info < {_MIN_PYTHON!r} else "
    "sys.stdout.buffer.write(b'ai-team-python-supported\\n')"
)


def installation_python(selected: str | None) -> str | None:
    """Validate a launcher without replacing its spelling with its target.

    The running interpreter is the compatibility default; its path is not
    necessarily a stable alias. Only an explicit selection needs a subprocess
    probe, since the default interpreter is already running this installer.
    """
    try:
        if selected is None:
            if not sys.executable or sys.version_info < _MIN_PYTHON:
                return None
            found = sys.executable
        else:
            if not selected:
                return None
            found = _find_launcher(selected)
            if not found:
                return None
        launcher = _cli_path(found)
        if not Path(launcher).is_file() or not os.access(launcher, os.X_OK):
            return None
        if selected is not None:
            completed = subprocess.run(
                [launcher, "-I", "-S", "-c", _PYTHON_PROBE],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, timeout=10, check=False, shell=False,
            )
            if completed.returncode != 0 or completed.stdout != _PYTHON_PROBE_OUTPUT:
                return None
        return launcher
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired):
        return None


def codex_registry_available(cli: str, env: dict[str, str]) -> bool:
    """Conservatively inspect existing registrations without exposing them."""
    try:
        completed = subprocess.run([cli, "mcp", "list", "--json"], env=env,
                                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, timeout=15,
                                   check=False, shell=False)
        if completed.returncode != 0 or not isinstance(completed.stdout, bytes):
            return False
        if len(completed.stdout) > 1024 * 1024:
            return False

        def distinct_pairs(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("duplicate key")
                result[key] = value
            return result

        servers = json.loads(completed.stdout.decode("utf-8"), object_pairs_hook=distinct_pairs)
        if not isinstance(servers, list):
            return False
        for server in servers:
            if not isinstance(server, dict) or not isinstance(server.get("name"), str) or not server["name"]:
                return False
            name = server["name"].casefold()
            if name == "ai_team" or name.startswith("ai_team_"):
                return False
        return True
    except (OSError, ValueError, UnicodeError, subprocess.TimeoutExpired):
        return False


def _setup_issue(error: Exception) -> str:
    if ledger_permission_issue(error):
        return "unsafe_ledger_permissions"
    if isinstance(error, (ValueError, TypeError)):
        return "invalid_configuration"
    return "local_state_unavailable"


_LEDGER_HINT = (
    "Check ownership of the ledger, SQLite sidecars and their directory. "
    "Wait for all jobs to finish and back up first. Check Windows access permissions or "
    "use 0700 for private directories and 0600 for files on POSIX."
)


def build_adapters(args: argparse.Namespace, issues: dict | None = None) -> dict:
    """Prepare provider adapters without logging in or submitting tasks."""
    issues = {} if issues is None else issues
    data = Path(args.data_dir).expanduser().resolve()
    data.mkdir(parents=True, exist_ok=True, mode=0o700)
    adapters = {}
    invalid_claude = args.claude_session_evidence and not valid_session_evidence_model(args.claude_model)
    if invalid_claude:
        issues["claude"] = "session_evidence_model_invalid"
        try:
            adapters["claude"] = ReadOnlyClaudeLedger(data / "claude-jobs")
        except Exception:
            # The historical ledger may be unavailable; Grok can still start.
            issues["claude"] = "local_state_unavailable"
    try:
        claude_cli = None if invalid_claude else executable(args.claude_cli)
        if claude_cli is None and not invalid_claude:
            issues["claude"] = "cli_not_found"
        if claude_cli:
            profile = (Path(args.claude_profile).expanduser().resolve()
                       if args.claude_profile else data / "claude-profile")
            work = data / "claude-work"
            state = data / "claude-jobs"
            profile.mkdir(parents=True, exist_ok=True, mode=0o700)
            work.mkdir(exist_ok=True, mode=0o700)
            state.mkdir(exist_ok=True, mode=0o700)
            adapters["claude"] = ClaudeAdapter(
                claude_cli, str(profile), str(work), str(state), args.claude_model,
                args.claude_effort, enabled=True, timeout_seconds=args.timeout,
                session_evidence=args.claude_session_evidence,
            )
    except Exception as error:
        # One unavailable provider, including a broken local database, must
        # not prevent the other starting. Do not expose exception details.
        issues["claude"] = _setup_issue(error)
    try:
        grok_cli = executable(args.grok_cli)
        if grok_cli is None:
            issues["grok"] = "cli_not_found"
        if grok_cli:
            profile = (Path(args.grok_profile).expanduser().resolve()
                       if args.grok_profile else data / "grok-profile")
            profile.mkdir(parents=True, exist_ok=True, mode=0o700)
            adapters["grok"] = GrokAdapter(
                grok_cli, args.grok_model, args.grok_effort, str(profile), str(data),
                timeout_seconds=args.timeout,
            )
    except Exception as error:
        issues["grok"] = _setup_issue(error)
    for adapter in adapters.values():
        if getattr(args, "background", False):
            adapter.background = True
        if getattr(args, "desktop_notify", False):
            adapter.desktop_notify = True
    return adapters


def _check_claude(cli, model):
    with tempfile.TemporaryDirectory() as work:
        env = claude_rules.child_environment(os.environ, work, work)
        return claude_rules.check_client(cli, work, env, model=model)


def build_login_adapter(args: argparse.Namespace):
    """Prepare only the chosen official login without opening job databases.

    None means the executable could not be found. Local setup errors are
    raised separately and converted to a fixed, path-free message by main.
    """
    name = args.claude_cli if args.provider == "claude" else args.grok_cli
    cli = executable(name)
    if cli is None:
        return None
    data = Path(args.data_dir).expanduser().resolve()
    data.mkdir(parents=True, exist_ok=True, mode=0o700)
    if args.provider == "claude":
        profile = (Path(args.claude_profile).expanduser().resolve()
                   if args.claude_profile else data / "claude-profile")
        work = data / "claude-work"
        profile.mkdir(parents=True, exist_ok=True, mode=0o700)
        work.mkdir(exist_ok=True, mode=0o700)
        return ClaudeLoginAdapter(cli, str(profile), str(work), args.claude_model,
                                  args.claude_effort, enabled=True, timeout_seconds=args.timeout)
    profile = (Path(args.grok_profile).expanduser().resolve()
               if args.grok_profile else data / "grok-profile")
    profile.mkdir(parents=True, exist_ok=True, mode=0o700)
    return GrokLoginAdapter(cli, args.grok_model, args.grok_effort, str(profile),
                            timeout_seconds=args.timeout)


_RELEASE_MESSAGES = {
    "released": "Released by operator confirmation. The remote outcome remains uncertain; no request was resent.",
    "not_blocking": "This job does not hold a local slot; nothing changed.",
    "unknown_job": "No matching job was found in this provider ledger; nothing changed.",
    "ledger_unavailable": "No accessible safe job ledger; existing jobs were not checked.",
    "worker_running": "The bound worker is still running; nothing changed.",
    "identity_unconfirmed": "The worker identity or exit cannot be confirmed; nothing changed.",
    "unsafe_state": "This job state cannot be safely released; nothing changed.",
}


def reconcile(args: argparse.Namespace) -> int:
    """Read or carefully release one job; never submit or kill a process."""
    # Resolve only the selected root just as serve does. Individual job
    # directories and ledgers still undergo the adapter's link checks.
    data = Path(args.data_dir).expanduser().resolve()
    ledger, state = ((claude_ledger, data / "claude-jobs") if args.provider == "claude"
                     else (grok_ledger, data))
    if args.release is None:
        jobs = ledger.blocking_jobs(str(state))
        if jobs is None:
            print("No accessible safe job ledger; existing jobs were not checked.")
            return 1
        elif not jobs:
            print("No job holds a local slot.")
        else:
            for job in jobs:
                if not isinstance(job, dict):
                    print("invalid_record  state=unknown  worker=unknown")
                    continue
                job_id, state_value = job.get("job_id"), job.get("state")
                valid_id = (isinstance(job_id, str) and
                            (bool(claude_ledger._TASK_ID.fullmatch(job_id)) if args.provider == "claude"
                             else grok_ledger._valid_id(job_id)))
                state_value = state_value if state_value in ("reserved", "dispatching", "queued", "running", "submission_uncertain", "finished_uncertain", "not_submitted") else "unknown"
                worker = job.get("worker_state", "unknown")
                if worker not in ("running", "exited", "unknown"):
                    worker = "unknown"
                print(f"{job_id if valid_id else 'invalid_record'}  {state_value}  worker={worker}")
            print("Check the specific job and provider client process before any release.", file=sys.stderr)
        return 0
    if not args.confirm_process_exited:
        print("Nothing changed. The operator must check the job's client process and add --confirm-process-exited.", file=sys.stderr)
        return 1
    outcome = ledger.operator_release(str(state), args.release)
    print(_RELEASE_MESSAGES.get(outcome, "Nothing changed; the job requires manual investigation."))
    return 0 if outcome == "released" else 1


def _update_sample(data: Path) -> dict:
    """Advisory only. No schema setup, worker probes, result claims or updates."""
    with ExitStack() as stack:
        def reader(path):
            db = checked_database(path)
            # A WAL reader can create or modify shared sidecars even in mode=ro.
            # These ledgers normally use the default rollback journal.
            with db.open("rb") as stream:
                if stream.read(20)[18:20] != bytes((1, 1)):
                    raise sqlite3.DatabaseError("unsupported journal")
            con = stack.enter_context(closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=0)))
            con.row_factory = sqlite3.Row
            con.execute("PRAGMA query_only=ON")
            return con

        requests = reader(data / "requests.sqlite3")
        claude = reader(data / "claude-jobs" / "jobs.sqlite3")
        grok = reader(data / "grok-jobs.sqlite3")

        def versions():
            return tuple(db.execute("PRAGMA data_version").fetchone()[0] for db in (requests, claude, grok))

        before = versions()
        counts = {
            "pending_reads": requests.execute("SELECT count(*) FROM result_reads").fetchone()[0],
            "claude_slots": claude.execute("SELECT count(*) FROM jobs WHERE " + claude_ledger._BLOCKING_WHERE,
                                           claude_ledger._BLOCKING_PARAMS).fetchone()[0],
            "grok_slots": len(grok_ledger._Ledger._active_rows(grok)),
            "pending_dispatches": 0, "unresolved": 0,
        }
        # A coordinator receipt stays queued until somebody fetches the result.
        # A finished worker can therefore coexist with an old pending receipt.
        # Require a matching job before relying on the slot checks above.
        # Keep terminal history in SQLite. A late receipt conflict is not
        # resolved by a terminal status on the first recorded job.
        placeholders = ",".join("?" for _ in REVIEWABLE)
        rows = requests.execute(f"""SELECT provider,status,task_id,job_id,reason FROM requests
            WHERE reason='receipt_conflict' OR provider IS NULL OR status IS NULL OR NOT (
                (provider='pair' AND status IN ('pair_registered','completed'))
                OR (provider IN ('claude','grok') AND status IN ({placeholders})))""",
                                tuple(REVIEWABLE)).fetchall()
        for provider, status, task, job, reason in rows:
            if provider not in ("claude", "grok") or reason == "receipt_conflict":
                counts["unresolved"] += 1
            elif status == "dispatching":
                counts["pending_dispatches"] += 1
            else:
                found = False
                if status in ("queued", "running", "submission_uncertain") and task and job:
                    if provider == "claude":
                        found = job == task and claude.execute("SELECT 1 FROM jobs WHERE id=?", (job,)).fetchone()
                    else:
                        key = hashlib.sha256(task.encode("utf-8")).hexdigest()
                        found = grok.execute("SELECT 1 FROM jobs WHERE job_id=? AND task_key=?", (job, key)).fetchone()
                if not found:
                    counts["unresolved"] += 1
        if before != versions():
            return {"status": "busy", "reason": "ledger_changed"}
        busy = any(counts.values())
        return {"status": "busy" if busy else "observed_idle",
                "reason": "pending_or_unresolved" if busy else None, **counts}


def _update_check(args: argparse.Namespace) -> int:
    """Wait outside the read-only connections. Never authorize a code change."""
    start = time.monotonic()
    delay = 1
    try:
        data = Path(args.data_dir).expanduser().resolve(strict=True)
        while True:
            try:
                report = _update_sample(data)
            except sqlite3.OperationalError as exc:
                if getattr(exc, "sqlite_errorcode", None) != sqlite3.SQLITE_BUSY:
                    raise
                report = {"status": "busy", "reason": "ledger_busy"}
            remaining = start + args.wait_seconds - time.monotonic()
            if report["status"] != "busy" or remaining <= 0:
                break
            time.sleep(min(delay, remaining))
            delay = min(delay * 2, 5)
    except Exception as exc:
        reason = "unsafe_ledger_permissions" if ledger_permission_issue(exc) else "ledger_unavailable"
        report = {"status": "unknown", "reason": reason}
    report["waited_seconds"] = round(time.monotonic() - start, 3)
    print(json.dumps(report, sort_keys=True))
    return int(report["status"] != "observed_idle")


class _ExplicitGrokModel(argparse.Action):
    def __call__(self, parser, namespace, value, option_string=None):
        setattr(namespace, self.dest, value)
        setattr(namespace, "_grok_model_explicit", True)


def parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    # Expand only when a mode actually needs the state directory. A check
    # using an explicit CODEX_HOME must work even when HOME is unavailable.
    common.add_argument("--data-dir", default="~/.local-ai-team",
                        help="Private local state directory")
    common.add_argument("--claude-cli", default="claude", help="Claude Code executable")
    common.add_argument("--grok-cli", default="grok", help="Grok Build executable")
    common.add_argument("--claude-profile", help="Optional existing Claude Code profile directory")
    common.add_argument("--grok-profile", help="Optional existing Grok Build profile directory")
    common.add_argument("--claude-model", default="sonnet", help="Model or official Claude alias")
    common.add_argument("--grok-model", default="grok-build", action=_ExplicitGrokModel,
                        help="Model supported by your Grok account (required for a new installation)")
    common.add_argument("--claude-effort", default="medium", help="Claude thinking level")
    common.add_argument("--claude-session-evidence", action="store_true",
                        help="Explicit Windows-only opt-in: the official client may store task text and answers in a private session; cleanup is not guaranteed")
    common.add_argument("--grok-effort", default="medium", help="Grok thinking level")
    common.add_argument("--timeout", type=int, default=600, help="Seconds before a slow task is marked uncertain")
    common.add_argument("--codex-cli", default="codex", help="Codex executable for installation")
    result = argparse.ArgumentParser(description=__doc__)
    modes = result.add_subparsers(dest="mode", required=True)
    server = modes.add_parser("serve", parents=[common], allow_abbrev=False, help="Start the local MCP server")
    install = modes.add_parser("install", parents=[common], allow_abbrev=False, help="Register this service in Codex. Requires existing Claude and Grok launchers")
    preview = modes.add_parser("plan", allow_abbrev=False, help="Preview a short, non-sensitive objective locally")
    preview.add_argument("objective")
    preview.add_argument("--resources", choices=("auto", "off"), default="auto",
                         help="Skip optional role and media selection with off")
    for mode in (server, install, preview):
        mode.add_argument("--resources-dir", help="Absolute trusted directory for optional role and media files")
    for mode in (server, install):
        mode.add_argument("--background", action="store_true",
                          help="Request independent workers. Windows uses one temporary task per job.")
        mode.add_argument("--desktop-notify", action="store_true",
                          help="Request silent, status-only Windows desktop notices on completion.")
    install.add_argument("--python-cli", help=f"{_PYTHON_REQUIREMENT} launcher path or command for this installation; defaults to the running interpreter")
    models = modes.add_parser("models", parents=[common],
                              help="Ask the official Grok client which models this tool's profile can select")
    models.add_argument("provider", choices=("grok",))
    modes.add_parser("setup-check", parents=[common], help="Check local prerequisites without logging in or changing configuration")
    modes.add_parser("check-claude", parents=[common], help="Check Claude Code version and print options without login or a model request")
    login = modes.add_parser("login", parents=[common], help="Run a provider's official login")
    login.add_argument("provider", choices=("claude", "grok"))
    update = modes.add_parser("update-check", allow_abbrev=False,
                              help="Observe local slots and pending receipts without changing the service")
    update.add_argument("--data-dir", default="~/.local-ai-team", help="Existing service state directory")
    update.add_argument("--wait-seconds", type=int, default=0, help="Observe for up to 0 to 3600 seconds")
    recon = modes.add_parser("reconcile", parents=[common], allow_abbrev=False, help="List or carefully release stuck jobs")
    recon.add_argument("provider", choices=("claude", "grok"))
    recon.add_argument("--release", metavar="JOB_ID", help="Request release of one local slot")
    recon.add_argument("--confirm-process-exited", action="store_true", help="Operator confirms the job's client process has exited")
    return result


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    if getattr(args, "resources_dir", None) is not None:
        directory = Path(args.resources_dir)
        if (not directory.is_absolute() or ".." in directory.parts
                or directory.anchor.startswith(("//", "\\\\"))):
            print("Use an absolute local resources directory.", file=sys.stderr)
            return 1
        previous = os.environ.get("AI_TEAM_RESOURCES")
        os.environ["AI_TEAM_RESOURCES"] = str(directory)
        try:
            if args.mode == "install" and not any(inventory().values()):
                print("No supported resources found. No registration or markers written.", file=sys.stderr)
                return 1
            return _run(args)
        finally:
            if previous is None:
                os.environ.pop("AI_TEAM_RESOURCES", None)
            else:
                os.environ["AI_TEAM_RESOURCES"] = previous
    return _run(args)


def _run(args: argparse.Namespace) -> int:
    if args.mode == "update-check":
        if not 0 <= args.wait_seconds <= 3600:
            parser().error("--wait-seconds must be between 0 and 3600 seconds")
        return _update_check(args)
    if args.mode == "plan":
        try:
            print(json.dumps(plan_work(args.objective, resources=args.resources), indent=2))
        except InputError:
            print("Use a short objective of 1 to 2000 characters.", file=sys.stderr)
            return 1
        return 0
    if args.mode in ("serve", "login", "models", "check-claude") and sys.version_info < _MIN_PYTHON:
        print(f"{_PYTHON_REQUIREMENT} required. No client was started.", file=sys.stderr)
        return 1
    if not 30 <= args.timeout <= 900:
        parser().error("--timeout must be between 30 and 900 seconds")
    invalid_claude = args.claude_session_evidence and not valid_session_evidence_model(args.claude_model)
    if args.mode == "install" and invalid_claude:
        print("Claude session evidence requires an explicit full claude-* model ID; bare aliases are not supported.", file=sys.stderr)
        return 1
    if args.mode == "install":
        # Refuse before any marker is written: a registration the server can
        # never start with would otherwise be locked in by the markers.
        rejected = rejected_install_options(args)
        if rejected:
            print("Nothing was installed or recorded. Not accepted: " + ", ".join(rejected) + ". "
                  "For a new installation, choose an account-supported model with --grok-model. "
                  "Claude effort: low, medium, high, xhigh or max. Grok effort: none, minimal, low, medium, high, xhigh or max.",
                  file=sys.stderr)
            return 1
    if args.mode == "serve" and invalid_claude:
        print("Claude session evidence requires an explicit full claude-* model ID; new Claude tasks are disabled.", file=sys.stderr)
    try:
        if args.mode == "check-claude":
            cli = executable(args.claude_cli)
            version, issue = None, "cli_not_found"
            if cli:
                version, issue = _check_claude(cli, args.claude_model)
            minimum = claude_rules.minimum_version(args.claude_model)
            print(json.dumps({"version": version, "minimum": ".".join(map(str, minimum)),
                              "issue": issue, "login_checked": False, "provider_requests_sent": False}))
            return int(issue is not None)
        if args.mode == "setup-check":
            # A presence check is not proof of login, account entitlement,
            # MCP registration, rule loading or a successful model request.
            codex_home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser()
            report = {
                "python_supported": sys.version_info >= _MIN_PYTHON,
                "clients_found": {"codex": executable(args.codex_cli) is not None,
                                  "claude": executable(args.claude_cli) is not None,
                                  "grok": executable(args.grok_cli) is not None},
                "global_rules": {"agents_file_present": (codex_home / "AGENTS.md").is_file(),
                                 "override_file_present": (codex_home / "AGENTS.override.md").is_file()},
                "login_checked": False, "connection_checked": False,
                "rules_loaded_checked": False, "provider_requests_sent": False,
            }
            print(json.dumps(report, ensure_ascii=True, sort_keys=True))
            return 0
        if args.mode == "install":
            python_cli = installation_python(args.python_cli)
            if python_cli is None:
                print(f"Nothing was installed or recorded. Could not validate a runnable {_PYTHON_REQUIREMENT} interpreter; "
                      "check --python-cli or the running interpreter.", file=sys.stderr)
                return 1
            claude_cli = executable(args.claude_cli)
            grok_cli = executable(args.grok_cli)
            if claude_cli is None or grok_cli is None:
                missing = [option for option, cli in (("--claude-cli", claude_cli),
                                                      ("--grok-cli", grok_cli)) if cli is None]
                print("This attempt did not register a service or write markers. Client not found or not executable. "
                      "Check " + ", ".join(missing) + " or install the missing client on PATH.", file=sys.stderr)
                return 1
            minimum = claude_rules.minimum_version(args.claude_model)
            if minimum > claude_rules.MIN_CLAUDE_VERSION:
                _, issue = _check_claude(claude_cli, args.claude_model)
                if issue:
                    print(f"Claude client check failed ({issue}). This model requires Claude Code "
                          f"{'.'.join(map(str, minimum))} or newer. Nothing was installed.", file=sys.stderr)
                    return 1
            codex_cli = executable(args.codex_cli)
            if codex_cli is None:
                print("Codex was not found. Install it or specify its path.", file=sys.stderr)
                return 1
            # A data-directory marker alone cannot guard attempts made with a
            # different data directory. Reserve once per actual Codex home,
            # and retain the reservation even when later steps are uncertain.
            requested_home = os.environ.get("CODEX_HOME")
            codex_home = Path(requested_home).expanduser() if requested_home else Path.home() / ".codex"
            if not codex_home.is_absolute():
                print("Codex home must be an absolute path. Check configuration before installing.", file=sys.stderr)
                return 1
            codex_home = codex_home.resolve()
            codex_home.mkdir(parents=True, exist_ok=True, mode=0o700)
            global_marker = codex_home / ".ai-collaboration-guide-install-attempt"
            previous_attempt = ("A previous installation attempt exists. This attempt did not add a server; "
                                "check Codex and the installation markers before making changes.")
            if os.path.lexists(global_marker):
                print(previous_attempt, file=sys.stderr)
                return 1
            # Detect local conflicts before reserving this Codex home. The
            # exclusive creates below still guard concurrent installations.
            data = Path(args.data_dir).expanduser().resolve()
            for profile in (args.claude_profile, args.grok_profile):
                if profile:
                    path = Path(profile).expanduser()
                    if os.path.lexists(path) and not path.is_dir():
                        print("Invalid client profile directory. Nothing was installed.", file=sys.stderr)
                        return 1
            marker = data / "codex-install-attempt.txt"
            if os.path.lexists(marker):
                print(previous_attempt, file=sys.stderr)
                return 1
            codex_env = os.environ.copy()
            codex_env["CODEX_HOME"] = str(codex_home)
            # The registry query does not invoke Codex add. It may create CLI
            # caches, but a failed query need not reserve an installation.
            if not codex_registry_available(codex_cli, codex_env):
                print("Could not safely verify existing Codex services. This attempt did not call "
                      "Codex add or create an installation marker; check Codex before trying again.", file=sys.stderr)
                return 1
            claude_profile = str(Path(args.claude_profile).expanduser().resolve()) if args.claude_profile else None
            grok_profile = str(Path(args.grok_profile).expanduser().resolve()) if args.grok_profile else None
            data.mkdir(parents=True, exist_ok=True, mode=0o700)
            name = "ai_team_" + uuid.uuid4().hex
            try:
                global_fd = os.open(global_marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                # Another attempt reserved this Codex home during the query.
                print(previous_attempt, file=sys.stderr)
                return 1
            with os.fdopen(global_fd, "w", encoding="utf-8") as stream:
                stream.write("attempt\n")
                stream.flush()
                os.fsync(stream.fileno())
            # Reserve the installation attempt before invoking Codex. An
            # interrupted command may already have changed Codex, so a
            # subsequent invocation must not silently add another server.
            # This tool-owned marker is not proof the server still exists.
            try:
                fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                print(previous_attempt, file=sys.stderr)
                return 1
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write(name + "\n")
                stream.flush()
                os.fsync(stream.fileno())
            command = [codex_cli, "mcp", "add", name, "--", python_cli,
                       str(Path(__file__).resolve()), "serve", "--data-dir", str(data),
                       "--claude-cli", claude_cli, "--grok-cli", grok_cli,
                       "--claude-model", args.claude_model, "--grok-model", args.grok_model,
                       "--claude-effort", args.claude_effort, "--grok-effort", args.grok_effort,
                       "--timeout", str(args.timeout)]
            if args.resources_dir:
                command.extend(["--resources-dir", args.resources_dir])
            if args.claude_session_evidence:
                command.append("--claude-session-evidence")
            if args.background:
                command.append("--background")
            if args.desktop_notify:
                command.append("--desktop-notify")
            for flag, value in (("--claude-profile", claude_profile), ("--grok-profile", grok_profile)):
                if value:
                    command.extend((flag, value))
            completed = subprocess.run(command, stdin=subprocess.DEVNULL,
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                       check=False, shell=False, env=codex_env)
            if completed.returncode:
                print("Could not confirm the MCP server was added. Check Codex and both "
                      "installation markers before retrying. See CODEX_SETUP.md.", file=sys.stderr)
                return 1
            print(f"Added MCP server {name}. Restart the Codex connection to load it.")
            return 0
        if args.mode == "reconcile":
            try:
                return reconcile(args)
            except Exception:
                print("Operation not confirmed. Check the original job before acting; do not retry automatically.", file=sys.stderr)
                return 1
        if args.mode == "models":
            # Same profile and isolation as login and tasks; no job database
            # is opened and no task is sent. Only recognized model IDs are printed.
            try:
                provider = build_login_adapter(args)
            except Exception:
                print("Unable to prepare the model query. Check local configuration or permissions.", file=sys.stderr)
                return 1
            if provider is None:
                print("Official client not found. Install it or specify its path.", file=sys.stderr)
                return 1
            try:
                listed = provider.list_models()
            except Exception:
                listed = None
            if type(listed) is not int or listed != 0:
                print("No usable model list. Check login for this profile and the CLI version; "
                      "model availability is not verified.", file=sys.stderr)
                return 1
            return 0
        if args.mode == "login":
            try:
                provider = build_login_adapter(args)
            except Exception:
                print("Unable to prepare official login. Check local configuration or permissions.", file=sys.stderr)
                return 1
            if provider is None:
                print("Official client not found. Install it or specify its path.", file=sys.stderr)
                return 1
            try:
                result = provider.login()
                ok = (result.get("status") == "finished" if isinstance(result, dict)
                      else type(result) is int and result == 0)
            except Exception:
                ok = False
            if not ok:
                print("Official login did not complete. Check the client and local configuration.", file=sys.stderr)
            return 0 if ok else 1
        issues: dict = {}
        adapters = build_adapters(args, issues)
        for name in sorted(issues):
            print(f"{name} adapter not started: {issues[name]}", file=sys.stderr)
        data = Path(args.data_dir).expanduser().resolve()
        # The read-only Claude ledger exists solely to query old tasks. This
        # startup fact must survive an unavailable or locked status probe.
        try:
            core = Coordinator(data / "requests.sqlite3", adapters=adapters,
                               unconfigured_providers=("claude",) if invalid_claude else (),
                               setup_issues=issues)
        except Exception as error:
            if not ledger_permission_issue(error):
                raise
            print("Unable to start the local collaboration service. unsafe_ledger_permissions. "
                  + _LEDGER_HINT, file=sys.stderr)
            return 1
        if "unsafe_ledger_permissions" in issues.values():
            print(_LEDGER_HINT, file=sys.stderr)
        for stream in (sys.stdin, sys.stdout):
            if hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="strict")
        serve(core, sys.stdin, sys.stdout)
        return 0
    except Exception:
        # Do not echo local paths, credentials, or exception text in MCP logs.
        message = {
            "check-claude": "Unable to check Claude Code. Check the executable and temporary directory.",
            "setup-check": "Unable to check local prerequisites. Check your Codex home and permissions.",
            "install": "Unable to complete installation. Check Codex and the installation markers before trying again.",
            "login": "Unable to prepare official login. Check local configuration or permissions.",
        }.get(args.mode, "Unable to start the local collaboration service.")
        print(message, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
