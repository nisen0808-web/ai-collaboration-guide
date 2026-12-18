"""Isolated preflight tests: fake configuration, no real network or secrets."""
import io
import json
import os
import sys
import unittest
from unittest import mock
from pathlib import Path

import collaborate as m


class PreflightChecks(unittest.TestCase):
    def test_empty_task_file_never_falls_back_to_stdin(self):
        for flags in (["--task-file", ""], ["--task-file="]):
            stdin = io.StringIO("unintended task")
            with self.subTest(flags=flags), mock.patch.object(sys, "stdin", stdin), \
                 mock.patch("sys.stderr", io.StringIO()) as err, mock.patch.object(m, "ask_keys") as ask, \
                 mock.patch.object(m, "request_json") as send, mock.patch.object(m.os, "getenv") as getenv:
                self.assertEqual(m.main(["--confirm-paid", "--stdin-utf8", "--ask-keys", *flags]), 2)
                self.assertEqual(stdin.tell(), 0)
                self.assertIn("--task-file", err.getvalue())
                getenv.assert_not_called()
                ask.assert_not_called()
                send.assert_not_called()

    def test_interactive_boundary_checks_utf8_before_keys_or_network(self):
        for platform, line in (("linux", "a" * 4095 + "\n"), ("linux", "文" * 1365 + "\n"),
                               ("linux", "no terminator"), ("darwin", "a" * 1023 + "\n")):
            stdin, stderr = io.StringIO(line), io.StringIO()
            with self.subTest(platform=platform, length=len(line)), \
                 mock.patch.object(sys, "platform", platform), mock.patch.object(sys, "stdin", stdin), \
                 mock.patch.object(stdin, "isatty", return_value=True), mock.patch.object(sys, "stderr", stderr), \
                 mock.patch.object(m, "ask_keys") as ask, mock.patch.object(m, "request_json") as send:
                self.assertEqual(m.main(["--confirm-paid", "--ask-keys"]), 2)
                ask.assert_not_called()
                send.assert_not_called()
                self.assertIn("--task-file", stderr.getvalue())
                self.assertIn("truncated", stderr.getvalue())

    def test_interactive_guard_does_not_limit_files_or_pipes(self):
        task = "文" * 2604 + "\n"
        with mock.patch.object(sys, "stdin", io.StringIO(task)):
            self.assertEqual(m.read_task(None, True), task)
        with mock.patch.object(Path, "open", return_value=io.BytesIO(task.encode())):
            self.assertEqual(m.read_task("input.txt", False), task)

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux canonical TTY")
    def test_linux_kernel_truncation_never_reaches_preflight(self):
        import pty
        import select
        import termios
        # Each case represents a fresh CLI invocation. A TextIOWrapper
        # cannot change its encoding again after the first read.
        for payload in (b"x" * 6004, ("文" * 2604).encode()):
            master, slave = pty.openpty()
            with self.subTest(size=len(payload)), os.fdopen(master, "wb", buffering=0) as writer, \
                    os.fdopen(slave, encoding="utf-8") as reader:
                flags = termios.tcgetattr(slave)
                flags[3] = (flags[3] | termios.ICANON) & ~termios.ECHO
                termios.tcsetattr(slave, termios.TCSANOW, flags)
                self.assertEqual(writer.write(payload + b"\n"), len(payload) + 1)
                self.assertTrue(select.select([slave], [], [], 3)[0])
                with mock.patch.object(sys, "stdin", reader), mock.patch.object(sys, "stderr", io.StringIO()), \
                     self.assertRaises((m.TerminalInputIncomplete, UnicodeError)):
                    m.read_task(None, False)

    def test_paid_confirmation_cannot_be_abbreviated(self):
        with mock.patch.object(m, "read_task") as read, mock.patch.object(m, "request_json") as send, \
             mock.patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit) as raised:
            m.main(["--confirm"])
        self.assertEqual(raised.exception.code, 2)
        read.assert_not_called()
        send.assert_not_called()

    def test_credential_pasted_in_model_or_reused_blocks_both_requests(self):
        env = {"CLAUDE_MODEL": "model-a", "GROK_MODEL": "model-b",
               "COLLAB_ANTHROPIC_KEY": "synthetic-private-a", "COLLAB_XAI_KEY": "synthetic-private-b"}
        for bad in ({"CLAUDE_MODEL": "synthetic-private-b"},
                    {"GROK_MODEL": "prefix-synthetic-private-a"},
                    {"CLAUDE_MODEL": "xai-synthetic-private"},
                    {"GROK_MODEL": "sk-ant-synthetic-private"},
                    {"COLLAB_XAI_KEY": "synthetic-private-a"}):
            with self.subTest(field=next(iter(bad))):
                code, out, err, count = self.run_case({**env, **bad}, "task", ["--confirm-paid", "--stdin-utf8"])
                self.assertEqual((code, count), (2, 0))
                self.assertNotIn("synthetic-private", out + err)

    def run_case(self, env, data, args):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(sys, "stdin", io.StringIO(data)), \
             mock.patch.object(m, "request_json") as request, mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
            code = m.main(args)
        return code, out.getvalue(), err.getvalue(), request.call_count

    def test_missing_peer_fails_closed(self):
        env = {"CLAUDE_MODEL": "claude-test", "GROK_MODEL": "grok-test", "COLLAB_ANTHROPIC_KEY": "fake-key"}
        code, out, _, count = self.run_case(env, "example", ["--confirm-paid", "--stdin-utf8"])
        result = json.loads(out)
        self.assertEqual(code, 2)
        self.assertEqual(count, 0)
        self.assertEqual(result["providers"]["grok"]["status"], "not_submitted")
        self.assertEqual(result["providers"]["claude"]["status"], "not_submitted")

    def test_invalid_key_fails_closed(self):
        env = {"CLAUDE_MODEL": "claude-test", "GROK_MODEL": "grok-test",
               "COLLAB_ANTHROPIC_KEY": "fake-key", "COLLAB_XAI_KEY": "line\nbreak"}
        code, out, _, count = self.run_case(env, "example", ["--confirm-paid", "--stdin-utf8"])
        self.assertEqual(code, 2)
        self.assertEqual(count, 0)
        self.assertNotIn("line", out)

    def test_swapped_keys_send_nothing_and_are_not_echoed(self):
        env = {"CLAUDE_MODEL": "claude-test", "GROK_MODEL": "grok-test",
               "COLLAB_ANTHROPIC_KEY": "xai-fake-swapped", "COLLAB_XAI_KEY": "sk-ant-fake-swapped"}
        code, out, err, count = self.run_case(env, "example", ["--confirm-paid", "--stdin-utf8"])
        result = json.loads(out)
        self.assertEqual(code, 2)
        self.assertEqual(count, 0)
        for name in ("claude", "grok"):
            self.assertEqual(result["providers"][name],
                             {"status": "not_submitted", "reason": "credential_for_other_provider"})
        self.assertNotIn("fake-swapped", out + err)

    def test_one_misdirected_key_blocks_both_providers(self):
        env = {"CLAUDE_MODEL": "claude-test", "GROK_MODEL": "grok-test",
               "COLLAB_ANTHROPIC_KEY": "sk-ant-fake-one", "COLLAB_XAI_KEY": "sk-ant-fake-two"}
        code, out, _, count = self.run_case(env, "example", ["--confirm-paid", "--stdin-utf8"])
        result = json.loads(out)
        self.assertEqual((code, count), (2, 0))
        self.assertEqual(result["providers"]["grok"]["reason"], "credential_for_other_provider")
        self.assertEqual(result["providers"]["claude"]["reason"], "peer_not_ready")

    def test_key_prefix_check_accepts_own_and_unprefixed_keys(self):
        self.assertFalse(m.key_for_other_provider("claude", "sk-ant-fake"))
        self.assertFalse(m.key_for_other_provider("grok", "xai-fake"))
        self.assertFalse(m.key_for_other_provider("claude", "fake-key"))
        self.assertFalse(m.key_for_other_provider("grok", "fake-key"))
        self.assertTrue(m.key_for_other_provider("claude", "xai-fake"))
        self.assertTrue(m.key_for_other_provider("grok", "sk-ant-fake"))

    def test_bad_model_fails_before_input_secrets(self):
        env = {"CLAUDE_MODEL": "bad model", "GROK_MODEL": "grok-test"}
        code, out, _, count = self.run_case(env, "example", ["--confirm-paid", "--stdin-utf8", "--ask-keys"])
        self.assertEqual(code, 2)
        self.assertEqual(count, 0)
        self.assertIn("missing_or_invalid_model", out)

    def test_windows_pipe_rejected_by_default(self):
        with mock.patch.object(m.os, "name", "nt"), mock.patch.object(sys, "stdin", io.StringIO("???")):
            with self.assertRaisesRegex(ValueError, "windows_pipe_requires_explicit_utf8"):
                m.read_task(None, False)

    def test_utf8_byte_pipe(self):
        fake = mock.MagicMock()
        fake.isatty.return_value = False
        fake.buffer = io.BytesIO("中文".encode("utf-8"))
        with mock.patch.object(sys, "stdin", fake):
            self.assertEqual(m.read_task(None, True), "中文")

    def test_utf8_file_is_strict(self):
        with mock.patch.object(m.Path, "open", return_value=io.BytesIO("中文".encode("utf-8"))):
            self.assertEqual(m.read_task("ignored", False), "中文")
        with mock.patch.object(m.Path, "open", return_value=io.BytesIO(b"\xff")):
            with self.assertRaises(UnicodeError):
                m.read_task("ignored", False)

    def test_nul_rejected_before_configuration_or_network(self):
        for source in ("file", "pipe", "text", "terminal"):
            raw = "private".encode("utf-16le")  # BOM-less and also decodable as UTF-8.
            stdin = io.StringIO("private\x00task\n")
            if source == "pipe":
                stdin.buffer = io.BytesIO(raw)
            args = ["--task-file", "ignored"] if source == "file" else ["--stdin-utf8"]
            with self.subTest(source=source), mock.patch.object(sys, "stdin", stdin), \
                 mock.patch.object(stdin, "isatty", return_value=source == "terminal"), \
                 mock.patch.object(m.Path, "open", return_value=io.BytesIO(raw)), \
                 mock.patch.object(sys, "stderr", io.StringIO()) as err, \
                 mock.patch.object(m.os, "getenv") as getenv, mock.patch.object(m, "ask_keys") as ask, \
                 mock.patch.object(m, "request_json") as send:
                self.assertEqual(m.main(["--confirm-paid", "--ask-keys", *args]), 2)
                getenv.assert_not_called()
                ask.assert_not_called()
                send.assert_not_called()
                self.assertNotIn("private", err.getvalue())

    def test_key_format(self):
        for key in ("", None, "a b", "a\nb", "中文"):
            self.assertFalse(m.valid_key(key))
        self.assertTrue(m.valid_key("fake-abc_123+/="))


    def test_windows_question_marks_block_before_config_or_request(self):
        err = io.StringIO()
        with mock.patch.object(m.os, "name", "nt"), mock.patch.object(sys, "stdin", io.StringIO("?? abc")), \
             mock.patch.object(m.os, "getenv") as getenv, mock.patch.object(m, "request_json") as request, \
             mock.patch("sys.stderr", err):
            code = m.main(["--confirm-paid", "--stdin-utf8"])
        self.assertEqual(code, 2)
        getenv.assert_not_called()
        request.assert_not_called()
        self.assertIn("may be corrupted", err.getvalue())
        self.assertNotIn("?? abc", err.getvalue())

    def test_windows_question_marks_can_be_explicitly_allowed(self):
        env = {"CLAUDE_MODEL": "test-model", "GROK_MODEL": "test-model",
               "COLLAB_ANTHROPIC_KEY": "fake-a", "COLLAB_XAI_KEY": "fake-b"}
        calls = []
        def fake(url, headers, payload, timeout):
            calls.append(payload)
            if "anthropic" in url:
                return {"stop_reason": "end_turn", "content": [{"type": "text", "text": "ok"}]}
            return {"status": "completed", "output": [{"type": "message", "content": [{"type": "output_text", "text": "ok"}]}]}
        with mock.patch.object(m.os, "name", "nt"), mock.patch.dict(os.environ, env, clear=True), \
             mock.patch.object(sys, "stdin", io.StringIO("what??")), mock.patch.object(m, "request_json", side_effect=fake), \
             mock.patch("sys.stdout", io.StringIO()):
            code = m.main(["--confirm-paid", "--stdin-utf8", "--allow-suspect-question-marks"])
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 2)
        self.assertTrue(all(x.get("messages", x.get("input"))[0]["content"] == "what??" for x in calls))

    def test_windows_task_file_with_question_marks_not_blocked(self):
        env = {"CLAUDE_MODEL": "test-model", "GROK_MODEL": "test-model",
               "COLLAB_ANTHROPIC_KEY": "fake-a", "COLLAB_XAI_KEY": "fake-b"}
        calls = []
        def fake(url, headers, payload, timeout):
            calls.append(payload)
            if "anthropic" in url:
                return {"stop_reason": "end_turn", "content": [{"type": "text", "text": "ok"}]}
            return {"status": "completed", "output": [{"type": "message", "content": [{"type": "output_text", "text": "ok"}]}]}
        with mock.patch.object(m.os, "name", "nt"), mock.patch.dict(os.environ, env, clear=True), \
             mock.patch.object(m, "read_task", return_value="what??"), mock.patch.object(m, "request_json", side_effect=fake), \
             mock.patch("sys.stdout", io.StringIO()):
            code = m.main(["--confirm-paid", "--task-file", "verified.txt"])
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 2)


if __name__ == "__main__":
    unittest.main()
