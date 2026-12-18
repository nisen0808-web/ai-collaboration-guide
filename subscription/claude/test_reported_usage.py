"""Offline CLI envelopes and private temporary ledgers only."""
import json
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import claude_adapter as cli
import durable_claude as durable
from readonly_ledger import ReadOnlyClaudeLedger


class ClaudeTokenUsage(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.state = root / "state"
        for directory in (self.state, root / "profile", root / "work"):
            directory.mkdir()
        self.model = "claude-synthetic"
        self.adapter = durable.DurableClaudeAdapter(
            str(root / "synthetic"), str(root / "profile"), str(root / "work"),
            str(self.state), self.model, "high", enabled=True)
        self.readers = self.adapter, ReadOnlyClaudeLedger(self.state)
        self.payload = dict(type="result", subtype="success", is_error=False, result="answer",
                            usage=dict(input_tokens=9, output_tokens=4, cache_read_input_tokens=0,
                                       cache_creation_input_tokens=3, note="private"),
                            modelUsage={self.model: dict(inputTokens=9, outputTokens=4, costUSD=1)})

    def execute(self, job):
        with patch.object(durable.subprocess, "Popen") as launch:
            self.assertEqual(self.adapter.submit("synthetic task", job)["status"], "queued")
            raw = launch.return_value.stdin.write.call_args.args[0]
        process = Mock(returncode=0)
        process.communicate.return_value = (json.dumps(self.payload), "")
        auth = dict(loggedIn=True, authMethod="claude.ai", subscriptionType="max")
        with patch.object(cli, "check_client", return_value=("2.1.327", None)), \
                patch.object(cli.ClaudeAdapter, "_auth_status", return_value=(0, auth)), \
                patch.object(cli.subprocess, "Popen", return_value=process) as started:
            clock = SimpleNamespace(time=time.time, sleep=lambda _: time.sleep(0.005))
            with patch.object(durable, "time", clock):
                durable._run_worker(str(self.state), job, raw=raw)
            started.assert_called_once()

    def test_durable_confirmed_success_reopens_without_double_counting(self):
        self.execute("task")
        path = self.state / "task.result.json"
        saved = json.loads(path.read_text(encoding="utf-8"))
        expected = dict(input_tokens=9, output_tokens=4, cache_read_input_tokens=0,
                        cache_creation_input_tokens=3)
        self.assertEqual(saved["token_usage"], expected)
        self.assertNotIn("private", repr(saved))
        for reader in self.readers:
            result = reader.poll("task")
            self.assertEqual(result["token_usage"], expected)
            self.assertEqual(result["job_id"], "task")
            self.assertNotIn("total_tokens", result["token_usage"])
        for changes in (dict(job_id="other"), dict(local_exit_confirmed=False),
                        dict(content_status="refused"), dict(truncated=True),
                        dict(token_usage={"input_tokens": True})):
            path.write_text(json.dumps({**saved, **changes}), encoding="utf-8")
            for reader in self.readers:
                self.assertNotIn("token_usage", reader.poll("task"))
        del saved["token_usage"]
        path.write_text(json.dumps(saved), encoding="utf-8")
        for reader in self.readers:
            self.assertEqual(reader.poll("task")["output"], "answer")
            self.assertNotIn("token_usage", reader.poll("task"))

    def test_untrusted_counters_never_damage_the_answer(self):
        for index, count in enumerate((False, -1, 9.0, "9", 2**53, 10)):
            with self.subTest(count=count):
                self.payload["usage"]["input_tokens"] = count
                job = "job" + str(index)
                self.execute(job)
                result = self.adapter.poll(job)
                self.assertEqual(result["output"], "answer")
                self.assertNotIn("token_usage", result)

    def test_partial_and_refusal_never_acquire_usage(self):
        for stop in ("max_tokens", "refusal"):
            self.payload["stop_reason"] = stop
            self.execute(stop)
            for reader in self.readers:
                self.assertNotIn("token_usage", reader.poll(stop))
