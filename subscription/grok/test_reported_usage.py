"""Offline fixtures for counters from the original matched Grok session."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import uuid

import durable_grok as durable
import grok_adapter as cli
import session_evidence as evidence


class GrokTokenUsage(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.job = str(uuid.uuid4())
        self.counts = dict(inputTokens=12, outputTokens=6, reasoningTokens=4, totalTokens=18,
                           metadata="private")
        self.usage = dict(session=dict(modelUsage={"grok-4.7-build": self.counts},
                                        inputTokens=12, totalTokens=18), totalTokens=9000)
        self.summary = dict(current_model_id="grok-4.7", reasoning_effort="xhigh")

    def project(self):
        summary = dict(self.summary, info=dict(id=self.job, cwd=str(self.root)))
        return evidence._projection(json.dumps(summary).encode(), json.dumps(self.usage).encode(),
                                    self.job, self.root, "grok-4.7", "xhigh")

    def test_contradiction_or_unmatched_session_never_creates_counts(self):
        self.usage["session"]["sessionId"] = "other"
        with self.assertRaises(ValueError):
            self.project()
        del self.usage["session"]["sessionId"]
        for value in (-1, True, 3.5, 2**53, "123"):
            with self.subTest(value=value):
                self.counts["reasoningTokens"] = value
                self.assertNotIn("token_usage", self.project())
        self.counts["reasoningTokens"] = 4
        self.usage["session"]["inputTokens"] = 33
        self.assertNotIn("token_usage", self.project())
        self.usage["session"]["inputTokens"] = 12
        self.summary["reasoning_effort"] = "medium"
        self.assertNotIn("token_usage", self.project())

    def test_once_only_enrichment_survives_new_reader(self):
        profile = self.root / "synthetic-profile"
        profile.mkdir()
        fake = self.root / "fake"
        fake.touch()
        state = self.root / "state"
        state.mkdir()
        args = str(fake), "grok-4.7", "xhigh", str(profile), str(state), 3, 1
        adapter = durable.DurableGrokAdapter(*args)
        with patch.object(durable.subprocess, "Popen", return_value=Mock(pid=10)):
            self.job = adapter.submit("synthetic task", "task")["job_id"]

        def collect(*args, **kwargs):
            self.assertNotIn("token_usage", adapter.poll(self.job))
            self.assertEqual(args[2], self.job)
            return self.project()

        def fake_child(*args, **kwargs):
            kwargs["stdout"].write(b"answer")
            return Mock(wait=Mock(return_value=0))

        report = {key: [] for key in cli._INSPECT_KEYS}
        inspect = Mock(returncode=0, stdout=json.dumps(report).encode())
        with patch.object(cli.subprocess, "run", return_value=inspect), \
                patch.object(cli.subprocess, "Popen", side_effect=fake_child) as launch, \
                patch.object(evidence, "preflight", return_value=True), \
                patch.object(evidence, "collect", side_effect=collect):
            self.assertEqual(durable.worker_main(str(state), self.job), 0)
            launch.assert_called_once()
        for reader in (adapter, durable.DurableGrokAdapter(*args)):
            result = reader.poll(self.job)
            self.assertEqual(result["token_usage"], dict(input_tokens=12, output_tokens=6,
                             total_tokens=18, reasoning_tokens=4))
            self.assertNotIn("token_usage", result["quality_verification"])
            self.assertNotIn("private", repr(result))
        stored = adapter.ledger.get(self.job).result
        stored["quality_verification"]["token_usage"]["input_tokens"] = 1
        self.assertFalse(adapter.ledger.store(self.job, stored))
        self.assertEqual(adapter.poll(self.job)["token_usage"]["input_tokens"], 12)
