"""Claude CLI metadata probes. No live login or model requests."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

import claude_adapter as ca


HELP = """Usage: claude [options]
  --bare                  Minimal mode. Sets CLAUDE_CODE_SIMPLE=1.
  --permission-prompts <target>    Choose who answers prompts with
                                   --print: host or none
  --settings <file-or-json>        Path to a settings JSON file or a JSON string
  -p, --print             Print response and exit
  --other                 Some default, except under --bare
"""


def response(text, code=0):
    return subprocess.CompletedProcess([], code, text, "private-diagnostic")


class ClientCompatibilityTests(unittest.TestCase):
    def setUp(self):
        work = self.enterContext(tempfile.TemporaryDirectory())
        self.cli = str(Path(work) / "synthetic-cli")
        self.adapter = ca.ClaudeAdapter(self.cli, work, work, "synthetic", "medium", enabled=True)

    def run_job(self, *replies):
        adapter = self.adapter
        job_id = "synthetic-" + str(len(adapter._jobs))
        adapter._jobs[job_id] = {"status": "queued"}
        adapter._active += 1
        process = Mock(returncode=0)
        process.communicate.return_value = (json.dumps({
            "type": "result", "subtype": "success", "is_error": False, "result": "ok"}), "")
        with patch.object(subprocess, "run", side_effect=replies) as run, \
             patch.object(subprocess, "Popen", return_value=process) as launch:
            adapter._worker(job_id, "private-prompt")
        result = adapter.poll(job_id)
        self.assertNotIn("private-", repr(result))
        self.assertEqual(adapter.status()["local_active"], 0)
        for call in run.call_args_list:
            self.assertIs(call.kwargs["stdin"], subprocess.DEVNULL)
            self.assertNotIn("input", call.kwargs)
            self.assertNotIn("private-prompt", call.args[0])
            self.assertGreater(call.kwargs["timeout"], 0)
        return result, run, launch

    def test_version_problems_stop_before_auth_and_never_block_the_next_job(self):
        for reply, expected in (
            (response("2.1.284 (Claude Code)"), "claude_version_too_old"),
            (response("2.1.99"), "claude_version_too_old"),
            (response("2.1.285-beta"), "claude_version_unavailable"),
            (response("2.1.350\nprivate-path"), "claude_version_unavailable"),
            (response("2.1.350", code=1), "claude_version_unavailable"),
            (OSError("private-path"), "claude_version_unavailable"),
            (subprocess.TimeoutExpired("private-timeout", 10), "claude_version_unavailable"),
        ):
            with self.subTest(expected=expected):
                result, run, launch = self.run_job(reply)
                self.assertEqual(result, {"status": "failed", "error": expected})
                self.assertEqual(run.call_count, 1)
                self.assertEqual(run.call_args.args[0], [self.cli, "--version"])
                launch.assert_not_called()

    def test_explicit_model_floor_blocks_older_client_before_auth_or_dispatch(self):
        self.adapter.model = "claude-fable-5-2"
        for version in ("2.1.287", "2.1.289"):
            result, run, launch = self.run_job(response(version))
            self.assertEqual(result, {"status": "failed", "error": "claude_version_too_old"})
            self.assertEqual(run.call_count, 1)
            launch.assert_not_called()
        self.assertEqual(ca.minimum_version("CLAUDE-FABLE-5-2"), (2, 1, 290))
        self.assertEqual(ca.minimum_version("other"), ca.MIN_CLAUDE_VERSION)
        self.assertEqual(ca.minimum_version("claude-fable-5-20"), ca.MIN_CLAUDE_VERSION)
        result, _, launch = self.run_job(response("2.1.290"), response(HELP),
            response('{"loggedIn":true,"authMethod":"claude.ai","subscriptionType":"pro"}'))
        self.assertEqual(result["status"], "succeeded")
        launch.assert_called_once()

    def test_changed_or_ambiguous_help_stops_before_auth(self):
        for help_reply in (
            response(HELP.replace("Minimal mode", "On by default for -p")),
            response(HELP.replace("exit", "exit (defaults to --bare)")),
            response(HELP + "  --no-bare  Allow OAuth\n"),
            response(HELP + "  -B, --no-bare  Allow OAuth\n"),
            response(HELP.replace("Minimal mode", "Automatically enabled for --print")),
            response(HELP.replace("-p, --print", "--print")),
            response(HELP.replace("-p, --print", "-P, --print")),
            response(HELP.replace("<target>", "(choices: host, app)")),
            response(HELP.replace("host or none", "host only")),
            response(HELP.replace("--permission-prompts", "--other")),
            response(HELP.replace("--settings", "--other")),
            response(HELP.replace("--settings", "--settings-other")),
            response(HELP.replace("--bare ", "--different ")),
            response(HELP, code=1),
            response("private-path"),
            subprocess.TimeoutExpired("private-path", 10),
        ):
            result, run, launch = self.run_job(response("2.2.0"), help_reply)
            self.assertEqual(result, {"status": "failed", "error": "claude_print_mode_unverified"})
            self.assertEqual(run.call_count, 2)
            launch.assert_not_called()

    def test_supported_client_preserves_subscription_check_and_one_generation(self):
        for version in ("2.1.285 (Claude Code)\r\n", "2.1.327", "v2.2.0"):
            auth = response(json.dumps({"loggedIn": True, "authMethod": "claude.ai",
                                        "apiProvider": "firstParty", "subscriptionType": "pro"}))
            help_text = HELP.replace("Path to a settings JSON file or a JSON string", "設定") if version == "v2.2.0" else HELP
            result, run, launch = self.run_job(response(version), response(help_text), auth)
            self.assertEqual(result["status"], "succeeded")
            self.assertEqual([c.args[0][1:] for c in run.call_args_list],
                             [["--version"], ["--help"], ["auth", "status"]])
            launch.assert_called_once()
            self.assertNotIn("--bare", launch.call_args.args[0])
            self.assertIn("-p", launch.call_args.args[0])
            command = launch.call_args.args[0]
            self.assertEqual(command.count("--settings"), 1)
            self.assertEqual(json.loads(command[command.index("--settings") + 1]), {"switchModelsOnFlag": False})
            self.assertEqual(command[command.index("--setting-sources") + 1], "")
            env = launch.call_args.kwargs["env"]
            self.assertNotIn("CLAUDE_CODE_SIMPLE", env)
            self.assertEqual(env["CLAUDE_CODE_DISABLE_NONSTREAMING_FALLBACK"], "1")
            self.assertEqual(env["CLAUDE_CODE_DISABLE_REFUSAL_FALLBACK"], "1")
            self.assertEqual(env["CLAUDE_CODE_MAX_RETRIES"], "0")
            self.assertEqual(env["CLAUDE_CODE_NONSTREAMING_TIMEOUT_RETRIES"], "0")
            self.assertTrue(all(c.kwargs["env"] == env for c in run.call_args_list))

    def test_valid_version_does_not_override_auth_failure(self):
        result, _, launch = self.run_job(response("2.1.285"), response(HELP),
            response('{"loggedIn":true,"authMethod":"api_key","subscriptionType":"max"}'))
        self.assertEqual(result["error"], "subscription_login_unavailable")
        launch.assert_not_called()
