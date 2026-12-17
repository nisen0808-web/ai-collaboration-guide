"""Offline checks for the model-listing command; no client or network is used."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import io
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import ai_team
from grok import grok_adapter


class ModelsCommandTests(unittest.TestCase):
    def run_main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = ai_team.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_adapter_runs_models_in_the_isolated_environment(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            cli, profile = root / "cli", root / "profile"
            cli.touch()
            profile.mkdir()
            adapter = grok_adapter.GrokAdapter(str(cli), "example-model", "high", str(profile))
            out = io.StringIO()
            example = subprocess.CompletedProcess([], 0, b"Account: private\nDefault model: grok-demo\n"
                                                   b"  * grok-demo (default)\n  - grok-second\n", b"")
            with patch.dict("os.environ", {"XAI_API_KEY": "synthetic-key"}), redirect_stdout(out), \
                 patch.object(grok_adapter.subprocess, "run", return_value=example) as call:
                self.assertEqual(adapter.list_models(), 0)
            self.assertEqual(out.getvalue().splitlines(), ["grok-demo", "grok-second"])
            command = call.call_args.args[0]
            options = call.call_args.kwargs
            self.assertEqual(command, [str(cli), "models"])
            self.assertIs(options["shell"], False)
            self.assertEqual(options["env"]["GROK_HOME"], str(profile))
            self.assertNotEqual(options["env"]["HOME"], str(Path.home()))
            self.assertNotIn("XAI_API_KEY", options["env"])
            self.assertFalse(Path(options["cwd"]).exists())

    def test_model_ids_only_even_with_duplicate_rows_and_warnings(self):
        rows = b"grok-demo\n - grok-demo\n * grok-beta.2 (default)\nAccount: private\n"
        self.assertEqual(grok_adapter._listed_models(rows, b"private warning"), ["grok-demo", "grok-beta.2"])
        self.assertEqual(grok_adapter._listed_models(rows, b"You are not\n authenticated."), [])
        self.assertEqual(grok_adapter._listed_models(rows, b"You are \x1b[31mnot authenticated\x1b[0m."), [])
        self.assertEqual(grok_adapter._listed_models(rows, b"not authen\x1b[1mticated"), [])
        self.assertEqual(grok_adapter._listed_models(rows, b"\x1b[2J"), [])
        self.assertEqual(grok_adapter._listed_models(b"- \x1b[32mgrok-demo\x1b[0m", b""), ["grok-demo"])
        self.assertEqual(grok_adapter._listed_models(rows, b"x" * 1_000_001), [])

    def test_failed_or_unrecognized_model_list_is_not_a_success(self):
        rows = b"Default model: grok-demo\n  * grok-demo (default)\n  - grok-other\n"
        warning = b"You are NOT authenticated.\r\n"
        for status, body, err in ((0, warning + rows, b""), (0, rows, warning),
                                  (0, b"", b""), (0, b"Account: private\ngrok-demo@example.invalid", b""),
                                  (0, b"Default model: grok-demo", b""),
                                  (0, b"  * xai-private\n  - sk-ant-private\n", b""),
                                  (0, b"\xff" + rows, b""), (1, rows, b"private error")):
            with self.subTest(status=status, size=len(body)), tempfile.TemporaryDirectory() as tmp:
                cli = Path(tmp).resolve() / "client"
                cli.touch()
                result = subprocess.CompletedProcess([], status, body, err)
                with patch.object(ai_team, "executable", return_value=str(cli)), \
                        patch.object(grok_adapter.subprocess, "run", return_value=result):
                    code, out, error = self.run_main("models", "grok", "--data-dir", tmp)
                self.assertEqual(code, 1)
                self.assertEqual(out, "")
                self.assertIn("not verified", error)
                self.assertNotIn("private", error)

    def test_command_reports_outcomes_without_opening_job_ledgers(self):
        with tempfile.TemporaryDirectory() as tmp:
            cli = str(Path(tmp).resolve() / "synthetic-grok")
            for listed, expected in ((0, 0), (2, 1), (None, 1)):
                with self.subTest(listed=listed), \
                     patch.object(ai_team, "executable", return_value=cli), \
                     patch.object(ai_team, "build_adapters", side_effect=AssertionError("opened job ledgers")), \
                     patch.object(ai_team.GrokLoginAdapter, "list_models", return_value=listed) as list_models:
                    code, _, err = self.run_main("models", "grok", "--data-dir", tmp)
                list_models.assert_called_once_with()
                self.assertEqual(code, expected)
                self.assertEqual("not verified" in err, expected == 1)
            with patch.object(ai_team, "executable", return_value=None):
                code, _, err = self.run_main("models", "grok", "--data-dir", tmp)
            self.assertEqual(code, 1)
            self.assertIn("not found", err)
            with patch.object(ai_team, "executable", return_value=cli), \
                 patch.object(ai_team.GrokLoginAdapter, "list_models", side_effect=OSError("C:/private/path")) as list_models:
                code, out, err = self.run_main("models", "grok", "--data-dir", tmp)
            list_models.assert_called_once_with()
            self.assertEqual(code, 1)
            self.assertNotIn("private", out + err)

    def test_only_grok_is_offered(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            ai_team.parser().parse_args(["models", "claude"])


if __name__ == "__main__":
    unittest.main()
