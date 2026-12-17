"""Exercise interpreter selection through the installer without real Codex calls."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import ai_team


class InterpreterInstallTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.codex_home = self.root / "codex-home"
        self.data = self.root / "data"
        self.stdout, self.stderr = io.StringIO(), io.StringIO()
        environment = patch.dict(os.environ, {"CODEX_HOME": str(self.codex_home)})
        environment.start()
        self.addCleanup(environment.stop)
        registry = patch.object(ai_team, "codex_registry_available", return_value=True)
        self.registry = registry.start()
        self.addCleanup(registry.stop)
        clients = patch.object(
            ai_team, "executable",
            side_effect=lambda name: str(self.root / (name + "-test")),
        )
        self.clients = clients.start()
        self.addCleanup(clients.stop)

    def launcher(self, relative="bin/stable-python.exe"):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch(mode=0o700)
        path.chmod(0o700)
        return path

    def install(self, *extra):
        with redirect_stdout(self.stdout), redirect_stderr(self.stderr):
            return ai_team.main([
                "install", "--grok-model", "grok-synthetic", "--data-dir", str(self.data), *extra,
            ])

    @staticmethod
    def successful_run(command, **kwargs):
        output = ai_team._PYTHON_PROBE_OUTPUT if command[1:4] == ["-I", "-S", "-c"] else b""
        return subprocess.CompletedProcess(command, 0, stdout=output)

    def registered_command(self, run):
        calls = [call for call in run.call_args_list if call.args[0][1:3] == ["mcp", "add"]]
        self.assertEqual(len(calls), 1)
        self.assertFalse(calls[0].kwargs["shell"])
        self.assertEqual(calls[0].args[0][4], "--")
        return calls[0].args[0]

    def assert_no_installation(self):
        self.assertFalse(self.codex_home.exists())
        self.assertFalse(self.data.exists())
        self.registry.assert_not_called()
        self.clients.assert_not_called()
        self.assertNotIn(str(self.root), self.stderr.getvalue())

    def test_explicit_launcher_overrides_versioned_running_interpreter(self):
        stable = self.launcher()
        versioned = self.launcher("versions/python-1.0.0.exe")
        with patch.object(ai_team.sys, "executable", str(versioned)), \
             patch.object(ai_team.subprocess, "run", side_effect=self.successful_run) as run:
            self.assertEqual(self.install("--python-cli", str(stable)), 0)
        self.assertEqual(self.registered_command(run)[5], ai_team._cli_path(stable))
        probe = run.call_args_list[0]
        self.assertEqual(probe.args[0], [ai_team._cli_path(stable), "-I", "-S", "-c", ai_team._PYTHON_PROBE])
        self.assertFalse(probe.kwargs["shell"])
        self.assertEqual(probe.kwargs["timeout"], 10)
        self.assertEqual(probe.kwargs["stdin"], subprocess.DEVNULL)
        self.assertEqual(probe.kwargs["stderr"], subprocess.DEVNULL)
        self.assertTrue((self.codex_home / ".ai-collaboration-guide-install-attempt").is_file())
        self.assertTrue((self.data / "codex-install-attempt.txt").is_file())

    def test_default_keeps_versioned_path_without_guessing_alias_or_probing(self):
        versioned = self.launcher("versions/python-1.0.0.exe")
        self.launcher()
        with patch.object(ai_team.sys, "executable", str(versioned)), \
             patch.object(ai_team.subprocess, "run", side_effect=self.successful_run) as run:
            self.assertEqual(self.install(), 0)
        self.assertEqual(self.registered_command(run)[5], ai_team._cli_path(versioned))
        self.assertEqual(run.call_count, 1)

    def test_relative_launcher_is_registered_as_absolute_for_later_directory(self):
        stable = self.launcher()
        previous = Path.cwd()
        try:
            os.chdir(self.root)
            with patch.object(ai_team.subprocess, "run", side_effect=self.successful_run) as run:
                self.assertEqual(self.install("--python-cli", "bin/stable-python.exe"), 0)
            later = self.root / "later"
            later.mkdir()
            os.chdir(later)
            registered = self.registered_command(run)[5]
            self.assertTrue(Path(registered).is_absolute())
            self.assertEqual(registered, ai_team._cli_path(stable))
            self.assertTrue(Path(registered).is_file())
        finally:
            os.chdir(previous)

    def test_bare_launcher_command_is_pinned_to_its_path(self):
        stable = self.launcher()
        with patch.dict(os.environ, {"PATH": str(stable.parent)}), \
             patch.object(ai_team.subprocess, "run", side_effect=self.successful_run) as run:
            self.assertEqual(self.install("--python-cli", stable.name), 0)
        self.assertEqual(self.registered_command(run)[5], ai_team._cli_path(stable))

    def test_bare_python_never_probes_implicit_project_launcher(self):
        decoy = self.launcher("project/python.cmd" if os.name == "nt" else "project/python")
        tools = self.root / "tools"
        tools.mkdir()
        previous = Path.cwd()
        try:
            os.chdir(decoy.parent)
            with patch.dict(os.environ, {"PATH": str(tools), "PATHEXT": ".EXE;.CMD"}), \
                 patch.object(ai_team.subprocess, "run", side_effect=self.successful_run) as run:
                os.environ.pop("NoDefaultCurrentDirectoryInExePath", None)
                self.assertEqual(self.install("--python-cli", "python"), 1)
                run.assert_not_called()
                self.assert_no_installation()
                trusted = self.launcher("tools/python.exe" if os.name == "nt" else "tools/python")
                self.assertEqual(self.install("--python-cli", "python"), 0)
                self.assertTrue(os.path.samefile(run.call_args_list[0].args[0][0], trusted))
                self.assertTrue(os.path.samefile(self.registered_command(run)[5], trusted))
        finally:
            os.chdir(previous)

    def test_explicit_real_python_passes_offline_probe_before_registration(self):
        real_run = subprocess.run
        selected = sys.executable

        def run_local_probe(command, **kwargs):
            if command[1:4] == ["-I", "-S", "-c"]:
                self.assertFalse(self.codex_home.exists())
                self.assertFalse(self.data.exists())
                self.registry.assert_not_called()
                self.clients.assert_not_called()
                return real_run(command, **kwargs)
            return self.successful_run(command, **kwargs)

        with patch.object(ai_team.subprocess, "run", side_effect=run_local_probe) as run:
            self.assertEqual(self.install("--python-cli", selected), 0, self.stderr.getvalue())
        self.assertEqual(self.registered_command(run)[5], ai_team._cli_path(selected))

    def test_missing_empty_and_directory_selections_create_nothing(self):
        for selected in ("", str(self.root / "missing.exe"), str(self.root)):
            with self.subTest(selected=selected), \
                 patch.object(ai_team.subprocess, "run") as run:
                self.assertEqual(self.install("--python-cli", selected), 1)
                run.assert_not_called()
                self.assert_no_installation()

    @unittest.skipIf(os.name == "nt", "POSIX execute permissions")
    def test_non_executable_selection_creates_nothing(self):
        selected = self.launcher()
        selected.chmod(0o600)
        with patch.object(ai_team.subprocess, "run") as run:
            self.assertEqual(self.install("--python-cli", str(selected)), 1)
        run.assert_not_called()
        self.assert_no_installation()

    def test_failed_or_unexpected_probe_creates_nothing_and_hides_details(self):
        selected = self.launcher()
        failures = (
            subprocess.CompletedProcess([], 1, stdout=b""),
            subprocess.CompletedProcess([], 0, stdout=ai_team._PYTHON_PROBE_OUTPUT + b"extra"),
            subprocess.CompletedProcess([], 0, stdout=b""),
            subprocess.TimeoutExpired("private command", 10),
            OSError("private command"),
        )
        for failure in failures:
            with self.subTest(failure=type(failure).__name__):
                options = {"side_effect": failure} if isinstance(failure, Exception) else {"return_value": failure}
                with patch.object(ai_team.subprocess, "run", **options) as run:
                    self.assertEqual(self.install("--python-cli", str(selected)), 1)
                self.assertEqual(run.call_count, 1)
                self.assertEqual(run.call_args.args[0][1:4], ["-I", "-S", "-c"])
                self.assert_no_installation()
                self.assertNotIn("private command", self.stderr.getvalue())

    def test_invalid_selection_can_be_corrected_without_removing_markers(self):
        selected = self.launcher()
        with patch.object(ai_team.subprocess, "run", side_effect=self.successful_run) as run:
            self.assertEqual(self.install("--python-cli", str(self.root / "missing.exe")), 1)
            run.assert_not_called()
            self.assert_no_installation()
            self.assertEqual(self.install("--python-cli", str(selected)), 0)
        self.assertEqual(self.registered_command(run)[5], ai_team._cli_path(selected))

    def test_unavailable_or_unsupported_default_creates_nothing(self):
        for selected, version in (("", (3, 11)), (str(self.root / "missing.exe"), (3, 11)),
                                  (sys.executable, (3, 9)), (sys.executable, (3, 10, 19))):
            with self.subTest(selected=selected, version=version), \
                 patch.object(ai_team.sys, "executable", selected), \
                 patch.object(ai_team.sys, "version_info", version), \
                 patch.object(ai_team.subprocess, "run") as run:
                self.assertEqual(self.install(), 1)
                run.assert_not_called()
                self.assert_no_installation()
                self.assertIn("Python 3.11+", self.stderr.getvalue())

    def test_unsupported_interpreter_does_not_start_clients(self):
        with patch.object(sys, "version_info", (3, 10, 19)), redirect_stderr(self.stderr), \
             patch.object(ai_team, "executable") as find, patch.object(ai_team, "build_adapters") as build:
            for args in (["serve"], ["login", "claude"], ["check-claude"], ["models", "grok"]):
                self.assertEqual(ai_team.main(args), 1)
            find.assert_not_called()
            build.assert_not_called()

    def test_check_claude_uses_ephemeral_profile_and_reports_only_version_and_issue(self):
        for issue in (None, "claude_print_mode_unverified"):
            output = io.StringIO()
            with patch.object(ai_team, "executable", return_value=str(self.root / "fake-cli")), \
                 patch.object(ai_team.claude_rules, "check_client", return_value=("2.1.285", issue)) as check, \
                 redirect_stdout(output):
                code = ai_team.main(["check-claude", "--claude-profile", str(self.root / "private-profile")])
            self.assertEqual(code, int(issue is not None))
            self.assertEqual(json.loads(output.getvalue()), {
                "version": "2.1.285", "minimum": "2.1.285", "issue": issue,
                "login_checked": False, "provider_requests_sent": False})
            _, work, env = check.call_args.args
            self.assertEqual(env["CLAUDE_CONFIG_DIR"], work)
            self.assertFalse(Path(work).exists())
            self.assertNotIn("private-profile", work)

    def test_model_floor_shared_by_check_and_install_before_registration(self):
        with patch.object(ai_team, "_check_claude",
                          return_value=("2.1.287", "claude_version_too_old")) as check, \
             patch.object(ai_team, "installation_python", return_value=sys.executable), \
             redirect_stdout(self.stdout):
            self.assertEqual(ai_team.main(["check-claude", "--claude-model", "claude-fable-5-2"]), 1)
            self.assertEqual(json.loads(self.stdout.getvalue())["minimum"], "2.1.290")
            self.assertEqual(self.install("--claude-model", "claude-fable-5-2"), 1)
        self.assertEqual([call.args[1] for call in check.call_args_list], ["claude-fable-5-2"] * 2)
        self.assertIn("claude_version_too_old", self.stderr.getvalue())
        self.assertIn("2.1.290", self.stderr.getvalue())
        self.registry.assert_not_called()
        self.assertFalse((self.codex_home / ".ai-collaboration-guide-install-attempt").exists())
        self.assertFalse((self.data / "codex-install-attempt.txt").exists())

    def test_client_check_missing_executable_does_not_read_login(self):
        with patch.object(ai_team, "executable", return_value=None), \
             patch.object(ai_team.claude_rules, "check_client") as check, redirect_stdout(self.stdout):
            self.assertEqual(ai_team.main(["check-claude"]), 1)
        check.assert_not_called()
        self.assertEqual(json.loads(self.stdout.getvalue())["issue"], "cli_not_found")

    def test_setup_default_and_explicit_probe_agree_on_minimum_python(self):
        for version, supported in (((3, 10, 19), False), ((3, 11, 0), True)):
            with self.subTest(version=version):
                report = io.StringIO()
                with patch.object(sys, "version_info", version), redirect_stdout(report):
                    self.assertEqual(ai_team.main(["setup-check"]), 0)
                    self.assertEqual(ai_team.installation_python(None) is not None, supported)
                self.assertEqual(json.loads(report.getvalue())["python_supported"], supported)
                # Exercise the actual isolated probe with a simulated interpreter version.
                probe = f"import sys; sys.version_info = {version!r}; " + ai_team._PYTHON_PROBE
                result = subprocess.run([sys.executable, "-I", "-S", "-c", probe],
                                        capture_output=True, timeout=10, check=False)
                self.assertEqual(result.returncode, 0 if supported else 1, result.stderr)
                self.assertEqual(result.stdout, ai_team._PYTHON_PROBE_OUTPUT if supported else b"")

    @unittest.skipIf(os.name == "nt", "POSIX launcher links")
    def test_default_symlink_launcher_is_not_replaced_with_its_target(self):
        target = self.launcher("versions/python-1.0.0")
        stable = self.root / "python"
        stable.symlink_to(target)
        with patch.object(ai_team.sys, "executable", str(stable)), \
             patch.object(ai_team.subprocess, "run", side_effect=self.successful_run) as run:
            self.assertEqual(self.install(), 0)
        self.assertEqual(self.registered_command(run)[5], str(stable))

    def test_python_selection_is_install_only(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
            ai_team.main(["serve", "--python-cli", sys.executable])
        self.assertEqual(raised.exception.code, 2)
        self.assert_no_installation()


if __name__ == "__main__":
    unittest.main()
