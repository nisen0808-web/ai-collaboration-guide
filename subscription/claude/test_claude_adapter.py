"""Synthetic subprocess tests only; no Claude client, network, or secrets."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from claude_adapter import ClaudeAdapter, child_environment, _NETWORK_ENV_NAMES, _model_quality


class ClaudeAdapterTests(unittest.TestCase):
    def setUp(self):
        # These tests exercise auth, dispatch and recovery after the client
        # probe. test_client_compatibility covers the complete probe sequence.
        self.enterContext(patch("claude_adapter.check_client", return_value=("2.1.285", None)))
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.cli = str(base / "claude-fake")
        self.profile = str(base / "profile")
        self.work = str(base / "work")
        self.options = (self.cli, self.profile, self.work, "claude-synthetic", "medium")
        self.auth = SimpleNamespace(returncode=0, stdout=json.dumps({"loggedIn": True,
            "authMethod": "claude.ai", "apiProvider": "firstParty", "subscriptionType": "max"}))
        self.ok = SimpleNamespace(returncode=0, stdout=json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "synthetic response"}))

    def wait_job(self, adapter, job_id):
        for _ in range(100):
            result = adapter.poll(job_id)
            if result["status"] not in ("queued", "running"):
                return result
            time.sleep(0.005)
        self.fail("synthetic job did not finish")

    def test_no_api_environment_is_inherited(self):
        source = {"PATH": "synthetic-path", "ANTHROPIC_API_KEY": "synthetic-secret",
                  "ANTHROPIC_AUTH_TOKEN": "synthetic-secret", "ANTHROPIC_PROFILE": "synthetic-secret",
                  "CLAUDE_CODE_SIMPLE": "1", "CLAUDE_CODE_RETRY_WATCHDOG": "1",
                  "CLAUDE_CODE_USE_VERTEX": "1", "CLAUDE_CODE_USE_FOUNDRY": "1",
                  "CLAUDE_CODE_OAUTH_TOKEN": "synthetic-secret", "AWS_SECRET_ACCESS_KEY": "synthetic-secret",
                  "CLAUDE_CODE_USE_BEDROCK": "1", "XAI_API_KEY": "synthetic-secret"}
        result = child_environment(source, self.profile, self.work)
        self.assertEqual(result["PATH"], "synthetic-path")
        self.assertEqual(result["CLAUDE_CONFIG_DIR"], self.profile)
        for name in set(source) - {"PATH"}:
            self.assertNotIn(name, result)
        self.assertNotIn("synthetic-secret", repr(result))

    def test_proxy_and_ca_configuration_is_passed_without_api_credentials(self):
        # All values in this synthetic mapping are test fixtures, not host data.
        source = {key: "synthetic-value" for key in _NETWORK_ENV_NAMES}
        source.update({"HTTPS_PROXY": "http://synthetic-user:synthetic-password@127.0.0.1:8080",
                       "ANTHROPIC_API_KEY": "synthetic-api-key", "NODE_OPTIONS": "synthetic-option"})
        result = child_environment(source, self.profile, self.work)
        for key in _NETWORK_ENV_NAMES:
            self.assertEqual(result[key], source[key])
        self.assertNotIn("ANTHROPIC_API_KEY", result)
        self.assertNotIn("NODE_OPTIONS", result)

    def test_invalid_proxy_environment_value_is_not_inherited(self):
        self.assertNotIn("HTTPS_PROXY", child_environment({"HTTPS_PROXY": "invalid\0value"}, self.profile, self.work))

    def test_disabled_does_not_start_a_process(self):
        adapter = ClaudeAdapter(*self.options)
        with patch("claude_adapter.subprocess.run", side_effect=AssertionError("launched")), \
             patch("claude_adapter.subprocess.Popen", side_effect=AssertionError("launched")):
            self.assertEqual(adapter.submit("task", "id1")["status"], "not_submitted")

    def test_session_evidence_requires_explicit_claude_model_id(self):
        for model in ("sonnet", "opus", "model-example", "claude-", "claude-invalid/path"):
            with self.subTest(model=model), self.assertRaises(ValueError):
                ClaudeAdapter(self.cli, self.profile, self.work, model, "medium", session_evidence=True)
        ClaudeAdapter(self.cli, self.profile, self.work, "claude-synthetic", "medium", session_evidence=True)
        ClaudeAdapter(self.cli, self.profile, self.work, "sonnet", "medium", session_evidence=False)

    def test_status_reports_unknown_readiness_without_invoking_cli(self):
        for enabled in (False, True):
            adapter = ClaudeAdapter(*self.options, enabled=enabled)
            with patch("claude_adapter.subprocess.run", side_effect=AssertionError("launched")), \
                 patch("claude_adapter.subprocess.Popen", side_effect=AssertionError("launched")):
                status = adapter.status()
            self.assertIsNone(status["ready"])
            self.assertEqual(status["configured"], enabled)
            self.assertEqual(status["verification"], "not_verified")

    def test_user_login_invokes_only_official_interactive_cli(self):
        adapter = ClaudeAdapter(*self.options)
        with patch("claude_adapter.subprocess.run", return_value=SimpleNamespace(returncode=0)) as run:
            self.assertEqual(adapter.login(), {"status": "finished"})
        args, kwargs = run.call_args
        self.assertEqual(args[0], [self.cli, "auth", "login"])
        self.assertNotIn("capture_output", kwargs)
        self.assertEqual(kwargs["env"]["CLAUDE_CONFIG_DIR"], self.profile)

    def test_subscription_login_then_one_text_request(self):
        adapter = ClaudeAdapter(*self.options, enabled=True)
        process = Mock(returncode=0)
        process.communicate.return_value = (self.ok.stdout, "")
        with patch("claude_adapter.subprocess.run", return_value=self.auth) as run, \
             patch("claude_adapter.subprocess.Popen", return_value=process) as popen:
            self.assertEqual(adapter.submit("synthetic task", "id2")["status"], "queued")
            result = self.wait_job(adapter, "id2")
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(result["output"], "synthetic response")
        self.assertEqual(result["model_verification"], "unverified")
        self.assertEqual(result["effort_verification"], "unverified")
        self.assertEqual(run.call_count, 1)
        self.assertEqual(popen.call_count, 1)
        auth, generate = run.call_args, popen.call_args
        self.assertEqual(auth.args[0], [self.cli, "auth", "status"])
        self.assertNotIn("synthetic task", generate.args[0])
        process.communicate.assert_called_once_with(input="synthetic task", timeout=900)
        self.assertFalse(generate.kwargs["shell"])
        self.assertEqual(generate.args[0][generate.args[0].index("--tools") + 1], "")
        self.assertIn("--no-session-persistence", generate.args[0])
        self.assertNotIn("--bare", generate.args[0])

    def test_cli_success_can_have_incomplete_or_refused_content(self):
        for stop, body, field, expected in (
                ("max_tokens", "partial", "truncated", True),
                ("model_context_window_exceeded", "partial", "truncated", True),
                ("refusal", "declined", "content_status", "refused"),
                ("end_turn", "   ", "content_status", "incomplete"),
                ("unexpected", "partial", "content_status", "incomplete")):
            with self.subTest(stop=stop):
                adapter = ClaudeAdapter(*self.options, enabled=True)
                process = Mock(returncode=0)
                payload = dict(json.loads(self.ok.stdout), stop_reason=stop, result=body)
                process.communicate.return_value = (json.dumps(payload), "")
                with patch("claude_adapter.subprocess.run", return_value=self.auth), \
                     patch("claude_adapter.subprocess.Popen", return_value=process) as launch:
                    adapter.submit("synthetic", "job")
                    result = self.wait_job(adapter, "job")
                launch.assert_called_once()
                self.assertTrue(result["local_exit_confirmed"])
                self.assertEqual(result["output"], body)
                self.assertEqual(result[field], expected)

    def test_invalid_task_unicode_rejected_before_reserving_or_starting(self):
        adapter = ClaudeAdapter(*self.options, enabled=True, session_evidence=True)
        with patch("claude_adapter.threading.Thread") as worker, \
             patch("claude_adapter.subprocess.Popen") as launch:
            for task in ("one\ud800", "\udcfftwo"):
                self.assertEqual(adapter.submit(task, "invalid"),
                                 {"status": "not_submitted", "reason": "invalid_task"})
        worker.assert_not_called()
        launch.assert_not_called()
        self.assertEqual(adapter.status()["local_active"], 0)
        self.assertEqual(adapter.poll("invalid")["error"], "unknown_job")

    def test_damaged_utf8_is_partial_but_valid_replacement_character_is_not(self):
        envelope = dict(json.loads(self.ok.stdout), result="BODY", private="sensitive",
                        modelUsage={"claude-synthetic": {"inputTokens": 1, "outputTokens": 1}})
        raw = json.dumps(envelope).encode()
        for body, expected in ((b"\xff", ""), (b"one\xfftwo", "one\ufffdtwo"),
                               (b"answer\xe4\xb8", "answer"), (b"ok\\ud800", "ok"),
                               (b"\xef\xbf\xbd", None), (b"\\ufffd", None)):
            with self.subTest(body=body):
                adapter = ClaudeAdapter(*self.options, enabled=True)
                proc = Mock(returncode=0)
                proc.communicate.return_value = (raw.replace(b"BODY", body), b"sensitive")
                with patch("claude_adapter.subprocess.run", return_value=self.auth), \
                     patch("claude_adapter.subprocess.Popen", return_value=proc) as launch:
                    adapter.submit("task", "id")
                    result = self.wait_job(adapter, "id")
                    self.assertTrue(adapter.submit("task", "id")["replayed"])
                launch.assert_called_once()
                self.assertTrue(result["local_exit_confirmed"])
                self.assertNotIn("sensitive", repr(result))
                if expected is None:
                    self.assertEqual(result["status"], "succeeded")
                    self.assertEqual(result["output"], "\ufffd")
                    self.assertTrue(result["quality_verification"]["model_usage_matches_requested"])
                else:
                    self.assertEqual(result["status"], "incomplete")
                    self.assertEqual(result["error"], "invalid_provider_response")
                    self.assertEqual(result["output_kind"], "partial")
                    self.assertEqual(result["output"], expected)
                    self.assertNotIn("recorded_model", repr(result))

    def test_damaged_and_truncated_result_retains_both_signals(self):
        for stop in ("max_tokens", "model_context_window_exceeded"):
            with self.subTest(stop=stop):
                adapter = ClaudeAdapter(*self.options, enabled=True)
                payload = dict(json.loads(self.ok.stdout), stop_reason=stop, result="answer!",
                               modelUsage={"claude-synthetic": {"inputTokens": 1, "outputTokens": 1}})
                proc = Mock(returncode=0)
                proc.communicate.return_value = (json.dumps(payload).encode().replace(b"!", b"\xff"), b"")
                with patch("claude_adapter.subprocess.run", return_value=self.auth), \
                     patch("claude_adapter.subprocess.Popen", return_value=proc):
                    adapter.submit("task", "id")
                    result = self.wait_job(adapter, "id")
                self.assertEqual(result["status"], "incomplete")
                self.assertEqual(result["output"], "answer")
                self.assertEqual(result["output_kind"], "partial")
                self.assertTrue(result["truncated"])
                self.assertNotIn("quality_verification", result)

    def test_invalid_envelope_never_exposes_raw_or_diagnostic_text(self):
        for raw in (b'{"type":"result","subtype":"success","is_error":false,'
                    b'"result":"private","metadata":{"bad":"\xff"}}',
                    b'{"type":"result","subtype":"success","is_error":false,'
                    b'"result":"private\xff","result":"other"}',
                    b'{"type":"result","subtype":"success","is_error":true,'
                    b'"result":"private\xff","api_error_status":429}',
                    b'{"result":"private\xff'):
            with self.subTest(raw=raw):
                adapter = ClaudeAdapter(*self.options, enabled=True)
                proc = Mock(returncode=0)
                proc.communicate.return_value = (raw, b"private")
                with patch("claude_adapter.subprocess.run", return_value=self.auth), \
                     patch("claude_adapter.subprocess.Popen", return_value=proc):
                    adapter.submit("task", "id")
                    result = self.wait_job(adapter, "id")
                self.assertEqual(result["status"], "submission_uncertain")
                self.assertEqual(result["error"], "invalid_provider_response")
                self.assertTrue(result["local_exit_confirmed"])
                self.assertNotIn("output", result)
                self.assertNotIn("private", repr(result))

    def test_real_local_pipe_keeps_damaged_bytes_distinct_from_valid_text(self):
        Path(self.work).mkdir()
        Path(self.profile).mkdir()
        adapter = ClaudeAdapter(*self.options, enabled=True, max_concurrency=1)
        original_popen = subprocess.Popen
        def fake_cli(_command, **kwargs):
            raw = self.ok.stdout.encode().replace(b"synthetic response", b"\xef\xbf\xbd ok\xff")
            code = f"import sys; sys.stdin.buffer.read(); sys.stdout.buffer.write({raw!r})"
            return original_popen([sys.executable, "-B", "-c", code], **kwargs)
        with patch("claude_adapter.subprocess.run", return_value=self.auth), \
             patch("claude_adapter.subprocess.Popen", side_effect=fake_cli) as launch:
            adapter.submit("task", "pipe")
            for _ in range(300):
                if adapter.status()["local_active"] == 0:
                    break
                time.sleep(.01)
            self.assertEqual(adapter.status()["local_active"], 0)
            result = adapter.poll("pipe")
            self.assertTrue(adapter.submit("task", "pipe")["replayed"])
        launch.assert_called_once()
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(result["output"], "\ufffd ok")
        self.assertTrue(result["local_exit_confirmed"])

    def test_thread_construction_failure_releases_local_slot(self):
        adapter = ClaudeAdapter(*self.options, enabled=True)
        with patch("claude_adapter.threading.Thread", side_effect=RuntimeError("private")):
            receipt = adapter.submit("synthetic", "not-started")
        self.assertEqual(receipt["status"], "not_submitted")
        self.assertEqual(adapter.status()["local_active"], 0)

    def test_in_memory_session_is_bound_but_never_collected_or_deleted(self):
        adapter = ClaudeAdapter(*self.options, enabled=True, session_evidence=True)
        safe = {"client_evidence_status": "matched", "client_model_matches_requested": True,
                "client_effort_matches_requested": True, "session_cleanup": "deletion_requested",
                "synthetic-private": "synthetic-private"}
        def start(command, **kwargs):
            session = command[command.index("--session-id") + 1]
            process = Mock(returncode=0)
            process.communicate.return_value = (json.dumps({"type": "result", "subtype": "success",
                "is_error": False, "result": "ok", "session_id": session}), "")
            return process
        with patch("claude_adapter.subprocess.run", return_value=self.auth), \
             patch("claude_adapter.subprocess.Popen", side_effect=start) as popen, \
             patch("session_evidence.prepare_session_evidence", return_value=True) as prepare, \
             patch("session_evidence.collect_session_evidence", return_value=safe) as collect:
            adapter.submit("task", "session-job")
            result = self.wait_job(adapter, "session-job")
        self.assertEqual(result["status"], "succeeded")
        quality = result["quality_verification"]
        self.assertIsNone(quality["client_model_matches_requested"])
        self.assertIsNone(quality["client_effort_matches_requested"])
        self.assertEqual(quality["session_cleanup"], "not_attempted")
        self.assertTrue(result["session_bound"])
        self.assertFalse(quality["verified"])
        self.assertFalse(quality["effort_verified"])
        command = popen.call_args.args[0]
        self.assertNotIn("--no-session-persistence", command)
        session = command[command.index("--session-id") + 1]
        self.assertEqual(prepare.call_args.args[2], session)
        collect.assert_not_called()
        self.assertNotIn(session, repr(result))
        self.assertNotIn("synthetic-private", repr(result))

    def test_opt_in_unavailable_preflight_never_sends_request(self):
        adapter = ClaudeAdapter(*self.options, enabled=True, session_evidence=True)
        with patch("claude_adapter.subprocess.run", return_value=self.auth), \
             patch("claude_adapter.subprocess.Popen", side_effect=AssertionError("must not send")) as popen, \
             patch("session_evidence.prepare_session_evidence", return_value=False):
            adapter.submit("task", "unavailable")
            result = self.wait_job(adapter, "unavailable")
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["error"], "session_evidence_unavailable")
        popen.assert_not_called()

    def test_session_id_generation_failure_does_not_reserve_or_launch(self):
        adapter = ClaudeAdapter(*self.options, enabled=True, max_concurrency=1, session_evidence=True)
        with patch("claude_adapter.uuid.uuid4", side_effect=OSError("synthetic-private")), \
             patch.object(threading.Thread, "start", side_effect=AssertionError("must not start")) as start, \
             patch("claude_adapter.subprocess.Popen", side_effect=AssertionError("must not send")) as popen:
            result = adapter.submit("task", "uuid-failure")
        self.assertEqual(result, {"status": "not_submitted", "reason": "session_evidence_unavailable"})
        self.assertEqual(adapter.status()["local_active"], 0)
        self.assertEqual(adapter.poll("uuid-failure"), {"status": "submission_uncertain", "error": "unknown_job"})
        start.assert_not_called()
        popen.assert_not_called()
        self.assertNotIn("synthetic-private", repr(result))

    def test_opt_in_session_mismatch_never_reads_or_deletes_session(self):
        adapter = ClaudeAdapter(*self.options, enabled=True, session_evidence=True)
        process = Mock(returncode=0)
        process.communicate.return_value = (json.dumps({"type": "result", "subtype": "success",
            "is_error": False, "result": "ok", "session_id": "different"}), "")
        with patch("claude_adapter.subprocess.run", return_value=self.auth), \
             patch("claude_adapter.subprocess.Popen", return_value=process), \
             patch("session_evidence.prepare_session_evidence", return_value=True), \
             patch("session_evidence.collect_session_evidence", side_effect=AssertionError("must not read")) as collect:
            adapter.submit("task", "unbound")
            result = self.wait_job(adapter, "unbound")
        self.assertEqual(result["status"], "submission_uncertain")
        self.assertEqual(result["error"], "invalid_provider_response")
        self.assertNotIn("output", result)
        self.assertIsNone(result["quality_verification"]["client_model_matches_requested"])
        self.assertEqual(result["quality_verification"]["session_cleanup"], "not_attempted")
        collect.assert_not_called()

    def test_opt_in_missing_session_never_delivers_unbound_response(self):
        adapter = ClaudeAdapter(*self.options, enabled=True, session_evidence=True)
        process = Mock(returncode=0)
        process.communicate.return_value = (json.dumps({"type": "result", "subtype": "success",
            "is_error": False, "result": "synthetic-private"}), "")
        with patch("claude_adapter.subprocess.run", return_value=self.auth), \
             patch("claude_adapter.subprocess.Popen", return_value=process), \
             patch("session_evidence.prepare_session_evidence", return_value=True), \
             patch("session_evidence.collect_session_evidence", side_effect=AssertionError("must not read")) as collect:
            adapter.submit("task", "missing-session")
            result = self.wait_job(adapter, "missing-session")
        self.assertEqual(result["status"], "submission_uncertain")
        self.assertNotIn("output", result)
        self.assertNotIn("synthetic-private", repr(result))
        collect.assert_not_called()

    def test_invalid_matched_projection_is_unavailable_with_cleanup_preserved(self):
        from claude_adapter import _stored_session_quality
        for model, effort in ((True, None), (None, True), (None, None)):
            with self.subTest(model=model, effort=effort):
                result = _stored_session_quality({"client_evidence_status": "matched",
                    "client_model_matches_requested": model, "client_effort_matches_requested": effort,
                    "session_cleanup": "deletion_requested"})
                self.assertEqual(result["client_evidence_status"], "unavailable")
                self.assertIsNone(result["client_model_matches_requested"])
                self.assertIsNone(result["client_effort_matches_requested"])
                self.assertEqual(result["session_cleanup"], "deletion_requested")

    def test_nonzero_structured_error_is_failed_without_returning_body(self):
        adapter = ClaudeAdapter(*self.options, enabled=True, max_concurrency=1)
        process = Mock(returncode=1)
        process.communicate.return_value = (json.dumps({"is_error": True, "result": "synthetic-sensitive"}), "")
        with patch("claude_adapter.subprocess.run", return_value=self.auth), \
             patch("claude_adapter.subprocess.Popen", return_value=process) as started:
            adapter.submit("task", "error1")
            result = self.wait_job(adapter, "error1")
            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["error"], "provider_reported_error")
            self.assertTrue(result["local_exit_confirmed"])
            self.assertNotIn("synthetic-sensitive", repr(result))
            replay = adapter.submit("task", "error1")
            self.assertEqual(replay, {"status": "not_submitted", "reason": "already_submitted",
                                      "existing_status": "failed", "job_id": "error1", "replayed": True})
            for _ in range(100):
                if adapter.status()["local_active"] == 0:
                    break
                time.sleep(0.005)
            self.assertEqual(adapter.status()["local_active"], 0)
            self.assertEqual(started.call_count, 1)

    def test_same_invocation_model_usage_is_narrowly_projected_without_effort_claim(self):
        options = (self.cli, self.profile, self.work, "claude-example-1", "medium")
        adapter = ClaudeAdapter(*options, enabled=True)
        payload = {"type": "result", "subtype": "success", "is_error": False, "result": "synthetic response",
                   "modelUsage": {"claude-example-1": {"inputTokens": 3, "outputTokens": 2,
                                                         "private": "synthetic-private"}},
                   "effort": "medium", "other": "synthetic-private"}
        process = Mock(returncode=0)
        process.communicate.return_value = (json.dumps(payload), "")
        with patch("claude_adapter.subprocess.run", return_value=self.auth), \
             patch("claude_adapter.subprocess.Popen", return_value=process) as launched:
            adapter.submit("synthetic task", "quality-job")
            result = self.wait_job(adapter, "quality-job")
        self.assertEqual(result["quality_verification"], {
            "verified": False, "model_usage_matches_requested": True, "effort_verified": False,
            "recorded_model": "claude-example-1", "evidence_source": "cli_result_model_usage"})
        self.assertEqual(result["model_verification"], "unverified")
        self.assertEqual(result["effort_verification"], "unverified")
        self.assertNotIn("synthetic-private", repr(result))
        self.assertIn("--no-session-persistence", launched.call_args.args[0])

    def test_ambiguous_or_missing_usage_never_becomes_model_evidence(self):
        valid = {"inputTokens": 1, "outputTokens": 2}
        cases = [None, {}, [], {"claude-example-1": None}, {"claude-example-1": {}},
                 {"claude-example-1": {"inputTokens": 0, "outputTokens": 0}},
                 {"claude-example-1": {"inputTokens": True, "outputTokens": 1}},
                 {"claude-example-1": {"inputTokens": -1, "outputTokens": 1}},
                 {"claude-example-2": valid},
                 {"claude-example-1": valid, "claude-example-2": valid},
                 {"claude-example-1": {**valid, "canonicalModel": "claude-example-2"}}]
        for usage in cases:
            with self.subTest(usage=usage):
                quality = _model_quality({"type": "result", "subtype": "success", "modelUsage": usage}, "claude-example-1")
                self.assertFalse(quality["model_usage_matches_requested"])
                self.assertFalse(quality["effort_verified"])
                self.assertNotIn("recorded_model", quality)
        self.assertFalse(_model_quality({"type": "result", "subtype": "success", "modelUsage": {"alias": valid}}, "alias")["model_usage_matches_requested"])
        for field in ("type", "subtype"):
            payload = {"type": "result", "subtype": "success", "modelUsage": {"claude-example-1": valid}}
            del payload[field]
            self.assertFalse(_model_quality(payload, "claude-example-1")["model_usage_matches_requested"])

    def test_duplicate_json_members_cannot_become_usable_response(self):
        options = (self.cli, self.profile, self.work, "claude-example-1", "medium")
        adapter = ClaudeAdapter(*options, enabled=True)
        process = Mock(returncode=0)
        process.communicate.return_value = ('{"type":"result","subtype":"success","is_error":false,"result":"ok",'
            '"modelUsage":{"claude-example-2":{"inputTokens":1,"outputTokens":1}},'
            '"modelUsage":{"claude-example-1":{"inputTokens":1,"outputTokens":1}}}', "")
        with patch("claude_adapter.subprocess.run", return_value=self.auth), \
             patch("claude_adapter.subprocess.Popen", return_value=process):
            adapter.submit("task", "ambiguous")
            result = self.wait_job(adapter, "ambiguous")
        self.assertEqual(result["status"], "submission_uncertain")
        self.assertEqual(result["error"], "invalid_provider_response")
        self.assertNotIn("output", result)
        self.assertNotIn("quality_verification", result)

    def test_duplicate_success_and_auth_fields_are_rejected(self):
        adapter = ClaudeAdapter(*self.options, enabled=True)
        duplicate_auth = SimpleNamespace(returncode=0, stdout='{"loggedIn":false,"loggedIn":true, '
            '"authMethod":"claude.ai","apiProvider":"firstParty","subscriptionType":"max"}')
        with patch("claude_adapter.subprocess.run", return_value=duplicate_auth), \
             patch("claude_adapter.subprocess.Popen", side_effect=AssertionError("must not launch")) as popen:
            adapter.submit("task", "duplicate-auth")
            self.assertEqual(self.wait_job(adapter, "duplicate-auth")["error"], "subscription_login_unavailable")
            popen.assert_not_called()
        for name, stdout in (("constant", '{"type":"result","subtype":"success","is_error":false,"result":"private","usage":NaN}'),
                             ("error", '{"is_error":true,"is_error":false,"result":"private"}'),
                             ("result", '{"is_error":false,"result":"first","result":"private"}')):
            with self.subTest(name=name):
                process = Mock(returncode=0)
                process.communicate.return_value = (stdout, "")
                with patch("claude_adapter.subprocess.run", return_value=self.auth), \
                     patch("claude_adapter.subprocess.Popen", return_value=process):
                    adapter.submit("task", "duplicate-" + name)
                    result = self.wait_job(adapter, "duplicate-" + name)
                self.assertEqual(result["status"], "submission_uncertain")
                self.assertEqual(result["error"], "invalid_provider_response")
                self.assertNotIn("output", result)
                self.assertNotIn("private", repr(result))

    def test_unknown_exit_cannot_become_success_or_model_evidence(self):
        options = (self.cli, self.profile, self.work, "claude-example-1", "medium")
        adapter = ClaudeAdapter(*options, enabled=True)
        process = Mock(returncode=False)  # False == 0, but is not an exit code.
        process.communicate.return_value = (json.dumps({"is_error": False, "result": "ok",
                                                       "modelUsage": {"claude-example-1": {}}}), "")
        with patch("claude_adapter.subprocess.run", return_value=self.auth), \
             patch("claude_adapter.subprocess.Popen", return_value=process):
            adapter.submit("task", "exit-unknown")
            result = self.wait_job(adapter, "exit-unknown")
        self.assertEqual(result["status"], "submission_uncertain")
        self.assertFalse(result["local_exit_confirmed"])
        self.assertNotIn("quality_verification", result)

    def test_missing_error_flag_is_uncertain_not_reported_failure(self):
        adapter = ClaudeAdapter(*self.options, enabled=True)
        process = Mock(returncode=0)
        process.communicate.return_value = (json.dumps({"result": "synthetic response"}), "")
        with patch("claude_adapter.subprocess.run", return_value=self.auth), \
             patch("claude_adapter.subprocess.Popen", return_value=process):
            adapter.submit("task", "missing-flag")
            result = self.wait_job(adapter, "missing-flag")
        self.assertEqual(result["status"], "submission_uncertain")
        self.assertEqual(result["error"], "invalid_provider_response")
        self.assertTrue(result["local_exit_confirmed"])

    def test_result_requires_noncontradictory_official_success_shape(self):
        valid = {"type": "result", "subtype": "success", "is_error": False, "result": "private synthetic"}
        cases = ({**valid, "type": "assistant"}, {**valid, "subtype": "error_max_turns"},
                 {**valid, "subtype": "future_unknown"}, {**valid, "is_error": True},
                 {**valid, "result": None},
                 {key: value for key, value in valid.items() if key != "type"},
                 {key: value for key, value in valid.items() if key != "subtype"})
        for index, payload in enumerate(cases):
            with self.subTest(index=index):
                adapter = ClaudeAdapter(*self.options, enabled=True)
                process = Mock(returncode=0)
                process.communicate.return_value = (json.dumps(payload), "")
                with patch("claude_adapter.subprocess.run", return_value=self.auth), \
                     patch("claude_adapter.subprocess.Popen", return_value=process) as popen:
                    adapter.submit("task", "invalid-success")
                    result = self.wait_job(adapter, "invalid-success")
                self.assertEqual(result["status"], "submission_uncertain")
                self.assertEqual(result["error"], "invalid_provider_response")
                self.assertTrue(result["local_exit_confirmed"])
                self.assertNotIn("output", result)
                self.assertNotIn("private synthetic", repr(result))
                self.assertEqual(popen.call_count, 1)

    def test_known_error_shape_stays_failed_without_exposing_body(self):
        for subtype in ("error_max_turns", "error_during_execution", "error_max_budget_usd",
                        "error_max_structured_output_retries"):
            with self.subTest(subtype=subtype):
                adapter = ClaudeAdapter(*self.options, enabled=True)
                process = Mock(returncode=1)
                process.communicate.return_value = (json.dumps({"type": "result", "subtype": subtype,
                    "is_error": True, "errors": ["private synthetic"]}), "")
                with patch("claude_adapter.subprocess.run", return_value=self.auth), \
                     patch("claude_adapter.subprocess.Popen", return_value=process):
                    adapter.submit("task", "error-shape")
                    result = self.wait_job(adapter, "error-shape")
                self.assertEqual(result["status"], "failed")
                self.assertEqual(result["error"], "provider_reported_error")
                self.assertNotIn("private synthetic", repr(result))

    def _check_api_error(self, payload, expected=None, *, exit_code=1, session=False):
        adapter = ClaudeAdapter(*self.options, enabled=True, session_evidence=session)
        process = Mock(returncode=exit_code)
        stdout = payload if isinstance(payload, str) else json.dumps(payload)
        process.communicate.return_value = (stdout, "private stderr")
        with patch("claude_adapter.subprocess.run", return_value=self.auth), \
             patch("claude_adapter.subprocess.Popen", return_value=process) as launch, \
             patch("session_evidence.prepare_session_evidence", return_value=True):
            adapter.submit("task", "api-error")
            result = self.wait_job(adapter, "api-error")
            replay = adapter.submit("task", "api-error")
        self.assertEqual(result["status"], "failed" if expected else "submission_uncertain")
        if expected:
            self.assertEqual(result["error"], expected)
            self.assertEqual(replay["existing_status"], "failed")
        else:
            self.assertEqual(replay["status"], "submission_uncertain")
        self.assertIs(result["local_exit_confirmed"], type(exit_code) is int)
        self.assertNotIn("output", result)
        self.assertNotIn("private", repr(result))
        self.assertNotIn("recorded_model", result.get("quality_verification", {}))
        self.assertTrue(replay["replayed"])
        launch.assert_called_once()
        process.communicate.assert_called_once_with(input="task", timeout=900)

    def test_expired_login_is_a_hint_only_and_the_prompt_is_not_retried(self):
        payload = {"type": "result", "subtype": "success", "is_error": True,
                   "terminal_reason": "api_error", "stop_reason": "stop_sequence",
                   "result": "private error"}
        logged_out = SimpleNamespace(returncode=1, stdout='{"loggedIn":false}')
        for check, hint in (
                (logged_out, "login_required"),
                (self.auth, "invalid_provider_response"),
                (SimpleNamespace(returncode=1, stdout='{"loggedIn":0}'), "invalid_provider_response"),
                (SimpleNamespace(returncode=1, stdout='{"loggedIn":false,"loggedIn":true}'),
                 "invalid_provider_response"),
                (SimpleNamespace(returncode=2, stdout=logged_out.stdout), "invalid_provider_response"),
                (subprocess.TimeoutExpired("private command", 20), "invalid_provider_response")):
            with self.subTest(hint=hint):
                adapter = ClaudeAdapter(*self.options, enabled=True)
                process = Mock(returncode=1)
                process.communicate.return_value = (json.dumps(payload), "private stderr")
                with patch("claude_adapter.subprocess.run", side_effect=[self.auth, check]) as status, \
                     patch("claude_adapter.subprocess.Popen", return_value=process) as launch:
                    adapter.submit("private task", "expired")
                    result = self.wait_job(adapter, "expired")
                    replay = adapter.submit("private task", "expired")
                self.assertEqual(result["status"], "submission_uncertain")
                self.assertEqual(result["error"], hint)
                self.assertTrue(result["local_exit_confirmed"])
                self.assertNotIn("private", repr(result))
                self.assertTrue(replay["replayed"])
                self.assertEqual([c.args[0] for c in status.call_args_list],
                                 [[self.cli, "auth", "status"]] * 2)
                self.assertTrue(all(c.kwargs["stdin"] == c.kwargs["stderr"] == subprocess.DEVNULL
                                    for c in status.call_args_list))
                launch.assert_called_once()
                process.communicate.assert_called_once_with(input="private task", timeout=900)

    def test_no_auth_recheck_for_a_conclusive_error_or_unconfirmed_exit(self):
        for code, expected in ((1, "rate_limited"), (None, "invalid_provider_response")):
            adapter = ClaudeAdapter(*self.options, enabled=True)
            process = Mock(returncode=code)
            payload = {"type": "result", "subtype": "success", "is_error": True,
                       "terminal_reason": "api_error", "api_error_status": 429}
            process.communicate.return_value = (json.dumps(payload), "")
            with patch("claude_adapter.subprocess.run", return_value=self.auth) as status, \
                 patch("claude_adapter.subprocess.Popen", return_value=process):
                adapter.submit("task", "rejection")
                result = self.wait_job(adapter, "rejection")
            self.assertEqual(result["error"], expected)
            status.assert_called_once()

    def test_success_envelope_api_rejections_use_only_fixed_codes(self):
        for status, code in ((401, "login_required"), (403, "provider_permission_error"),
                             (429, "rate_limited"), (400, "provider_reported_error"),
                             (402, "provider_reported_error"), (404, "provider_reported_error"),
                             (413, "provider_reported_error"), (422, "provider_reported_error")):
            with self.subTest(status=status):
                payload = {"type": "result", "subtype": "success", "is_error": True,
                           "api_error_status": status, "terminal_reason": "api_error",
                           "stop_reason": "stop_sequence", "result": "private quota_exceeded invalid_model",
                           "modelUsage": {"claude-synthetic": {"inputTokens": 3, "outputTokens": 1}}}
                self._check_api_error(payload, code)
                self._check_api_error(dict(payload, api_error="private error label"), code)
        self._check_api_error({"type": "result", "subtype": "success", "is_error": True,
                               "api_error_status": 429}, "rate_limited", exit_code=0)

    def test_ambiguous_api_failures_are_never_replayed_or_exposed(self):
        base = {"type": "result", "subtype": "success", "is_error": True,
                "terminal_reason": "api_error", "result": "private API Error: 401"}
        self._check_api_error(base)
        self._check_api_error(dict(base, api_error="no_credential"))
        for status in (None, True, "429", 403.0, {}, [], 0, 200, 408, 409, 499, 500, 504, 529):
            with self.subTest(status=status):
                self._check_api_error(dict(base, api_error_status=status))
        rejected = dict(base, api_error_status=403)
        for override in ({"terminal_reason": "completed"}, {"terminal_reason": []},
                         {"terminal_reason": "future"}, {"stop_reason": "refusal"},
                         {"stop_reason": "end_turn"}, {"stop_reason": "tool_deferred_unavailable"},
                         {"api_error": {"status": 401}}, {"type": "assistant"},
                         {"subtype": "error_during_execution"}, {"subtype": None},
                         {"is_error": 1}, {"is_error": False}):
            with self.subTest(override=override):
                self._check_api_error({**rejected, **override}, exit_code=0)
        self._check_api_error(dict(base, is_error=False), exit_code=0)
        self._check_api_error(dict(rejected, is_error=False, terminal_reason="completed"), exit_code=0)
        self._check_api_error(json.dumps(rejected)[:-1] + ', "api_error_status":429}')
        self._check_api_error(dict(rejected, session_id="other"), session=True)
        self._check_api_error(rejected, exit_code=None)
        self._check_api_error(rejected, exit_code=False)

    def test_refusal_error_envelope_preserves_only_result_after_exit(self):
        for exit_code, terminal, body in (
                (1, "api_error", "无法回答"), (1, "completed", ""), (0, None, "declined")):
            with self.subTest(exit_code=exit_code, terminal=terminal):
                adapter = ClaudeAdapter(*self.options, enabled=True, session_evidence=True)
                session = "319d322a-a582-459c-abd0-e2d7676cad1b"
                process = Mock(returncode=exit_code)
                payload = {"type": "result", "subtype": "success", "is_error": True,
                           "stop_reason": "refusal", "terminal_reason": terminal,
                           "result": body, "session_id": session, "diagnostic": "private"}
                process.communicate.return_value = (json.dumps(payload), "private stderr")
                with patch("claude_adapter.subprocess.run", return_value=self.auth), \
                     patch("claude_adapter.subprocess.Popen", return_value=process) as launch, \
                     patch("session_evidence.prepare_session_evidence", return_value=True):
                    adapter.submit("task", "declined", _session_id=session)
                    result = self.wait_job(adapter, "declined")
                    self.assertTrue(adapter.submit("task", "declined")["replayed"])
                launch.assert_called_once()
                self.assertEqual(result.get("content_status"), "refused")
                self.assertEqual(result["output"], body)
                self.assertTrue(result["session_bound"])
                self.assertTrue(result["local_exit_confirmed"])
                self.assertNotIn("private", repr(result))

    def test_refusal_marker_cannot_override_conflicting_or_incomplete_evidence(self):
        base = {"type": "result", "subtype": "success", "is_error": True,
                "stop_reason": "refusal", "result": "private error text"}
        for override in ({"api_error_status": 429}, {"api_error_status": 500},
                         {"api_error_status": False}, {"api_error": "no_credential"},
                         {"terminal_reason": "aborted_streaming"}, {"type": "assistant"},
                         {"subtype": "unexpected"}, {"result": None}, {"is_error": 1}):
            with self.subTest(override=override):
                self._check_api_error({**base, **override})
        for code in (None, False, -9, 2):
            self._check_api_error(base, exit_code=code)
        self._check_api_error(dict(base, session_id="other"), session=True)
        self._check_api_error(json.dumps(base)[:-1] + ', "stop_reason":"end_turn"}')

    def test_nonzero_unstructured_error_remains_uncertain(self):
        adapter = ClaudeAdapter(*self.options, enabled=True)
        process = Mock(returncode=1)
        process.communicate.return_value = ("synthetic-sensitive", "")
        with patch("claude_adapter.subprocess.run", return_value=self.auth), \
             patch("claude_adapter.subprocess.Popen", return_value=process):
            adapter.submit("task", "error2")
            result = self.wait_job(adapter, "error2")
        self.assertEqual(result["status"], "submission_uncertain")
        self.assertTrue(result["local_exit_confirmed"])
        self.assertNotIn("synthetic-sensitive", repr(result))

    def test_communication_failure_keeps_slot_when_child_exit_is_unknown(self):
        adapter = ClaudeAdapter(*self.options, enabled=True, max_concurrency=1)
        process = Mock(returncode=None)
        process.communicate.side_effect = OSError("synthetic-private")
        with patch("claude_adapter.subprocess.run", return_value=self.auth), \
             patch("claude_adapter.subprocess.Popen", return_value=process) as popen:
            adapter.submit("task", "unknown-child")
            result = self.wait_job(adapter, "unknown-child")
            self.assertEqual(result["status"], "submission_uncertain")
            self.assertFalse(result["local_exit_confirmed"])
            self.assertEqual(adapter.submit("task", "unknown-child")["status"], "submission_uncertain")
            self.assertEqual(adapter.submit("other task", "other")["reason"], "provider_busy")
            self.assertEqual(adapter.status()["local_active"], 1)
            self.assertEqual(popen.call_count, 1)
        process.kill.assert_not_called()
        process.terminate.assert_not_called()
        self.assertNotIn("synthetic-private", repr(result))

    def test_spawn_failure_keeps_slot_when_child_creation_is_unknown(self):
        adapter = ClaudeAdapter(*self.options, enabled=True, max_concurrency=1)
        with patch("claude_adapter.subprocess.run", return_value=self.auth), \
             patch("claude_adapter.subprocess.Popen", side_effect=OSError("synthetic-private")) as popen:
            adapter.submit("task", "unknown-spawn")
            result = self.wait_job(adapter, "unknown-spawn")
            self.assertEqual(result["status"], "submission_uncertain")
            self.assertFalse(result["local_exit_confirmed"])
            self.assertEqual(adapter.submit("other", "other")["reason"], "provider_busy")
            self.assertEqual(adapter.status()["local_active"], 1)
            self.assertEqual(popen.call_count, 1)

    def test_confirmed_exit_releases_slot_even_if_remote_result_uncertain(self):
        adapter = ClaudeAdapter(*self.options, enabled=True, max_concurrency=1)
        process = Mock(returncode=1)
        process.communicate.return_value = ("not json", "")
        with patch("claude_adapter.subprocess.run", return_value=self.auth), \
             patch("claude_adapter.subprocess.Popen", return_value=process) as popen:
            adapter.submit("task", "finished-uncertain")
            result = self.wait_job(adapter, "finished-uncertain")
            self.assertEqual(result["status"], "submission_uncertain")
            self.assertTrue(result["local_exit_confirmed"])
            for _ in range(100):
                if adapter.status()["local_active"] == 0:
                    break
                time.sleep(.005)
            self.assertEqual(adapter.status()["local_active"], 0)
            self.assertEqual(popen.call_count, 1)

    def test_structured_error_without_confirmed_exit_stays_uncertain(self):
        adapter = ClaudeAdapter(*self.options, enabled=True)
        process = Mock(returncode=None)
        process.communicate.return_value = (json.dumps({"is_error": True}), "")
        with patch("claude_adapter.subprocess.run", return_value=self.auth), \
             patch("claude_adapter.subprocess.Popen", return_value=process):
            adapter.submit("task", "error3")
            result = self.wait_job(adapter, "error3")
        self.assertEqual(result["status"], "submission_uncertain")
        self.assertFalse(result["local_exit_confirmed"])

    def test_login_failure_never_sends_model_request(self):
        adapter = ClaudeAdapter(*self.options, enabled=True)
        fail = SimpleNamespace(returncode=0, stdout=json.dumps({"loggedIn": True, "authMethod": "api_key"}))
        with patch("claude_adapter.subprocess.run", return_value=fail) as run, \
             patch("claude_adapter.subprocess.Popen", side_effect=AssertionError("launched")):
            adapter.submit("task", "id3")
            result = self.wait_job(adapter, "id3")
        self.assertEqual(result, {"status": "failed", "error": "subscription_login_unavailable"})
        self.assertEqual(run.call_count, 1)
        for _ in range(100):
            if adapter.status()["local_active"] == 0:
                break
            time.sleep(.005)
        self.assertEqual(adapter.status()["local_active"], 0)

    def test_slow_process_completes_without_kill_or_resubmission(self):
        adapter = ClaudeAdapter(*self.options, enabled=True)
        release = threading.Event()
        process = Mock(returncode=0)
        def communicate(*args, **kwargs):
            if kwargs:
                raise subprocess.TimeoutExpired("synthetic", 30)
            if not release.wait(2):
                raise AssertionError("test release timed out")
            return self.ok.stdout, ""
        process.communicate.side_effect = communicate
        with patch("claude_adapter.subprocess.run", return_value=self.auth) as run, \
             patch("claude_adapter.subprocess.Popen", return_value=process) as popen:
            try:
                adapter.submit("task", "id4")
                result = self.wait_job(adapter, "id4")
                self.assertEqual(result["status"], "submission_uncertain")
                self.assertEqual(result["error"], "provider_slow")
                replay = adapter.submit("task", "id4")
                self.assertEqual(replay["status"], "submission_uncertain")
                release.set()
                for _ in range(100):
                    result = adapter.poll("id4")
                    if result["status"] == "succeeded":
                        break
                    time.sleep(0.005)
                self.assertEqual(result["status"], "succeeded")
                self.assertEqual(result["output"], "synthetic response")
                self.assertNotIn("error", result)
            finally:
                release.set()
        self.assertTrue(replay["replayed"])
        self.assertEqual(run.call_count, 1)
        self.assertEqual(popen.call_count, 1)
        self.assertEqual(process.communicate.call_args_list, [call(input="task", timeout=900), call()])
        process.kill.assert_not_called()
        process.terminate.assert_not_called()

    def test_slow_real_local_child_remains_alive_and_result_is_collected(self):
        # This is a synthetic Python child, not Claude or a network request.
        Path(self.work).mkdir()
        Path(self.profile).mkdir()
        adapter = ClaudeAdapter(*self.options, enabled=True)
        adapter.timeout = 0.05  # Synthetic test only; constructor normally requires >= 30s.
        original_popen = subprocess.Popen
        spawned = []
        def fake_cli(_command, **kwargs):
            code = ("import sys,time,json; data=sys.stdin.read(); time.sleep(.4); "
                    "print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False, 'result': data}))")
            process = original_popen([sys.executable, "-c", code], **kwargs)
            spawned.append(process)
            return process
        with patch("claude_adapter.subprocess.run", return_value=self.auth), \
             patch("claude_adapter.subprocess.Popen", side_effect=fake_cli):
            adapter.submit("synthetic local input", "id-real-child")
            warning = self.wait_job(adapter, "id-real-child")
            self.assertEqual(warning["status"], "submission_uncertain")
            self.assertIsNone(spawned[0].poll())
            for _ in range(150):
                result = adapter.poll("id-real-child")
                if result["status"] == "succeeded":
                    break
                time.sleep(0.01)
            self.assertEqual(result["status"], "succeeded")
            self.assertEqual(result["output"], "synthetic local input")
            self.assertEqual(len(spawned), 1)

    def test_errors_never_include_provider_exception_or_credentials(self):
        adapter = ClaudeAdapter(*self.options, enabled=True)
        with patch("claude_adapter.subprocess.run", side_effect=OSError("synthetic-secret")):
            adapter.submit("task", "id5")
            result = self.wait_job(adapter, "id5")
        self.assertEqual(result["status"], "failed")
        self.assertNotIn("synthetic-secret", repr(result))

    def test_unknown_job_after_restart_stays_uncertain(self):
        adapter = ClaudeAdapter(*self.options, enabled=True)
        self.assertEqual(adapter.poll("prior-job"), {"status": "submission_uncertain", "error": "unknown_job"})

    def test_same_id_different_task_rejected_without_new_worker(self):
        adapter = ClaudeAdapter(*self.options, enabled=True)
        with patch.object(threading.Thread, "start") as start:
            self.assertEqual(adapter.submit("task one", "id6")["status"], "queued")
            self.assertEqual(adapter.submit("task two", "id6")["reason"], "task_id_conflict")
        self.assertEqual(start.call_count, 1)

    def test_replay_queued_preserves_original_job_without_starting_again(self):
        adapter = ClaudeAdapter(*self.options, enabled=True)
        with patch.object(threading.Thread, "start") as start:
            self.assertEqual(adapter.submit("synthetic task", "queued-job")["status"], "queued")
            replay = adapter.submit("synthetic task", "queued-job")
        self.assertEqual(replay, {"status": "queued", "job_id": "queued-job", "replayed": True})
        self.assertEqual(start.call_count, 1)
        self.assertEqual(adapter.status()["local_active"], 1)

    def test_replay_unknown_state_is_uncertain_and_keeps_capacity(self):
        adapter = ClaudeAdapter(*self.options, enabled=True, max_concurrency=1)
        with patch.object(threading.Thread, "start") as start:
            adapter.submit("synthetic task", "unknown-state")
            adapter._update("unknown-state", status="future-state")
            replay = adapter.submit("synthetic task", "unknown-state")
        self.assertEqual(replay, {"status": "submission_uncertain", "job_id": "unknown-state", "replayed": True})
        self.assertEqual(start.call_count, 1)
        self.assertEqual(adapter.status()["local_active"], 1)

    def test_replay_succeeded_keeps_original_job_without_resubmission(self):
        adapter = ClaudeAdapter(*self.options, enabled=True)
        process = Mock(returncode=0)
        process.communicate.return_value = (self.ok.stdout, "")
        with patch("claude_adapter.subprocess.run", return_value=self.auth), \
             patch("claude_adapter.subprocess.Popen", return_value=process) as popen:
            adapter.submit("synthetic task", "finished-job")
            self.assertEqual(self.wait_job(adapter, "finished-job")["status"], "succeeded")
            replay = adapter.submit("synthetic task", "finished-job")
            conflict = adapter.submit("different task", "finished-job")
        self.assertEqual(replay, {"status": "not_submitted", "reason": "already_submitted",
                                  "existing_status": "succeeded", "job_id": "finished-job", "replayed": True})
        self.assertEqual(conflict["reason"], "task_id_conflict")
        self.assertEqual(popen.call_count, 1)
        self.assertEqual(adapter.poll("finished-job")["output"], "synthetic response")

    def test_two_jobs_run_concurrently_busy_is_not_submitted_and_slots_release(self):
        adapter = ClaudeAdapter(*self.options, enabled=True)
        release = threading.Event()
        started_lock = threading.Lock()
        started = []
        def process_factory(*_args, **_kwargs):
            process = Mock(returncode=0)
            def communicate(*_args, **_kwargs):
                with started_lock:
                    started.append(1)
                if not release.wait(2):
                    raise AssertionError("test release timed out")
                return self.ok.stdout, ""
            process.communicate.side_effect = communicate
            return process
        with patch("claude_adapter.subprocess.run", return_value=self.auth), \
             patch("claude_adapter.subprocess.Popen", side_effect=process_factory) as popen:
            try:
                self.assertEqual(adapter.submit("task one", "concurrent-1")["status"], "queued")
                self.assertEqual(adapter.submit("task two", "concurrent-2")["status"], "queued")
                for _ in range(100):
                    with started_lock:
                        if len(started) == 2:
                            break
                    time.sleep(0.005)
                self.assertEqual(len(started), 2)
                self.assertEqual(adapter.status()["local_active"], 2)
                self.assertEqual(adapter.status()["local_limit"], 2)
                self.assertEqual(adapter.submit("task three", "concurrent-3"),
                                 {"status": "not_submitted", "reason": "provider_busy"})
                replay = adapter.submit("task one", "concurrent-1")
                self.assertTrue(replay["replayed"])
                self.assertEqual(replay["status"], "running")
                self.assertEqual(replay["job_id"], "concurrent-1")
                self.assertEqual(popen.call_count, 2)
                release.set()
                self.assertEqual(self.wait_job(adapter, "concurrent-1")["status"], "succeeded")
                self.assertEqual(self.wait_job(adapter, "concurrent-2")["status"], "succeeded")
                for _ in range(100):
                    if adapter.status()["local_active"] == 0:
                        break
                    time.sleep(0.005)
                self.assertEqual(adapter.status()["local_active"], 0)
                self.assertEqual(adapter.submit("task three", "concurrent-3")["status"], "queued")
                self.assertEqual(self.wait_job(adapter, "concurrent-3")["status"], "succeeded")
            finally:
                release.set()

    def test_worker_start_failure_releases_capacity(self):
        adapter = ClaudeAdapter(*self.options, enabled=True, max_concurrency=1)
        with patch.object(threading.Thread, "start", side_effect=RuntimeError("synthetic")):
            self.assertEqual(adapter.submit("task", "job")["reason"], "worker_unavailable")
        self.assertEqual(adapter.status()["local_active"], 0)

    def test_invalid_local_capacity_rejected(self):
        for value in (0, 9, True, 1.5):
            with self.subTest(value=value), self.assertRaises(ValueError):
                ClaudeAdapter(*self.options, max_concurrency=value)


if __name__ == "__main__":
    unittest.main()
