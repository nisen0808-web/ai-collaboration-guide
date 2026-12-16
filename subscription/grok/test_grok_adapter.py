"""Synthetic subprocess fixtures; no official client or credentials used."""
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest import mock

import grok_adapter as subject


class FakeChild:
    def __init__(self, argv, **kwargs):
        self.argv = argv
        self.kwargs = kwargs
        kwargs["stdout"].write(b"synthetic answer")
        kwargs["stdout"].flush()

    def wait(self, timeout):
        return 0


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        base = Path(self.temp.name)
        self.cli = base / "fake-grok"
        self.cli.touch()
        self.profile = base / "fake-profile"
        self.profile.mkdir()
        self.instance = subject.GrokAdapter(str(self.cli), "example-model", "high", str(self.profile), 2)
        self.report = {name: [] for name in subject._INSPECT_KEYS}
        original_mkdtemp = tempfile.mkdtemp
        self.temp_patcher = mock.patch.object(subject.tempfile, "mkdtemp",
            side_effect=lambda prefix: original_mkdtemp(prefix=prefix, dir=self.temp.name))
        self.temp_patcher.start()

    def tearDown(self):
        self.temp_patcher.stop()
        self.temp.cleanup()

    def completed(self, job_id):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            state = self.instance.poll(job_id)
            if state["status"] not in {"queued", "running"}:
                return state
            time.sleep(0.01)
        self.fail("fake worker did not complete")

    def available(self, wanted):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            if self.instance.status()["local_available_slots"] == wanted:
                return
            time.sleep(0.01)
        self.fail("local worker slot was not released")

    def test_unicode_whitespace_is_not_a_success(self):
        def blank(argv, **kwargs):
            kwargs["stdout"].write("\u3000\u00a0\r\n".encode("utf-8"))
            kwargs["stdout"].flush()
            return mock.Mock(wait=mock.Mock(return_value=0))

        report = mock.Mock(returncode=0, stdout=json.dumps(self.report).encode())
        with mock.patch.object(subject.subprocess, "run", return_value=report), \
             mock.patch.object(subject.subprocess, "Popen", side_effect=blank) as launch:
            receipt = self.instance.submit("synthetic", "blank")
            self.available(2)
            result = self.instance.poll(receipt["job_id"])
            self.assertEqual(result["status"], "submission_uncertain")
            self.assertEqual(result["error"], "empty_result")
            launch.assert_called_once()

    def test_normal_one_request_never_inherits_api_keys(self):
        seen = []
        def fake_inspect(argv, **kwargs):
            seen.append((argv, kwargs))
            return mock.Mock(returncode=0, stdout=json.dumps(self.report).encode())
        def fake_child(argv, **kwargs):
            seen.append((argv, kwargs))
            return FakeChild(argv, **kwargs)
        with mock.patch.dict(os.environ, {"XAI_API_KEY": "dummy-key", "GROK_CONFIG": "dummy-override"}), \
             mock.patch.object(subject.subprocess, "run", side_effect=fake_inspect), \
             mock.patch.object(subject.subprocess, "Popen", side_effect=fake_child):
            result = self.instance("synthetic question", "task-1")
            self.assertEqual(result["status"], "queued")
            state = self.completed(result["job_id"])
            self.assertEqual(state["status"], "succeeded")
            self.assertEqual(state["output"], "synthetic answer")
            self.assertIs(state["local_exit_confirmed"], True)
            self.assertFalse(state["billing_verified"])
            self.assertFalse(state["quality_verified"])
            self.assertEqual(len(seen), 2)
            for argv, kwargs in seen:
                self.assertFalse(kwargs["shell"])
                self.assertNotIn("XAI_API_KEY", kwargs["env"])
                self.assertNotIn("GROK_CONFIG", kwargs["env"])
                self.assertEqual(kwargs["env"]["GROK_HOME"], str(self.profile))
                self.assertNotIn("synthetic question", repr(argv))
            self.assertEqual(seen[1][0][seen[1][0].index("--model") + 1], "example-model")
            argv = seen[1][0]
            allowed = set(argv[argv.index("--tools") + 1].split(","))
            removed = set(argv[argv.index("--disallowed-tools") + 1].split(","))
            self.assertNotIn("", allowed)
            self.assertTrue(allowed <= removed)
            self.assertTrue({"run_terminal_cmd", "read_file", "list_dir", "search_replace", "Agent"} <= removed)
            self.assertEqual(argv[argv.index("--deny") + 1], "*")
            self.assertEqual(argv[argv.index("--permission-mode") + 1], "dontAsk")
            self.assertIn("--disable-web-search", argv)
            self.assertIn("--no-subagents", argv)
            self.assertEqual(self.instance.submit("synthetic question", "task-1")["job_id"], result["job_id"])
            self.assertEqual(self.instance.submit("different", "task-1")["reason"], "task_id_conflict")
            self.assertEqual(len(seen), 2)

    def test_ambiguous_inspection_never_launches_or_prints_report(self):
        report = b'{"skills":["private"],' + json.dumps(self.report).encode()[1:]
        with mock.patch.object(subject.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=report)), \
             mock.patch.object(subject.subprocess, "Popen") as launch:
            job = self.instance.submit("example", "duplicate")
            self.available(2)
            result = self.instance.poll(job["job_id"])
        launch.assert_not_called()
        self.assertEqual(result["error"], "inspection_unavailable")
        self.assertFalse(result["submitted"])
        self.assertNotIn("private", repr(result))

    def test_prompt_file_preserves_original_utf8_bytes_including_crlf(self):
        task = "first\r\nsecond\n中文"
        prompts = []
        def read_prompt(argv, **kwargs):
            prompts.append(Path(argv[argv.index("--prompt-file") + 1]).read_bytes())
            return FakeChild(argv, **kwargs)
        with mock.patch.object(subject.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=json.dumps(self.report).encode())), \
             mock.patch.object(subject.subprocess, "Popen", side_effect=read_prompt):
            self.instance.submit(task, "line-breaks")
            self.available(2)
        self.assertEqual(prompts, [task.encode("utf-8")])

    def test_thread_construction_failure_releases_local_slot(self):
        with mock.patch.object(subject.threading, "Thread", side_effect=RuntimeError("private")):
            receipt = self.instance.submit("example", "not-started")
        self.assertEqual(receipt["status"], "not_submitted")
        self.assertEqual(self.instance.status()["local_available_slots"], 2)

    def test_invalid_utf8_is_partial_even_after_waiting_for_slow_process(self):
        for i, (raw, expected) in enumerate(((b"\xe4\xb8", ""), (b"start\xffend", "start\ufffdend"),
                                              (b"ok\xe4\xb8", "ok"), (b"\xef\xbf\xbd", None))):
            def child(argv, **kwargs):
                kwargs["stdout"].write(raw)
                return mock.Mock(wait=mock.Mock(side_effect=[subject.subprocess.TimeoutExpired(argv, 1), 0]))
            with self.subTest(raw=raw), \
                 mock.patch.object(subject.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=json.dumps(self.report).encode())), \
                 mock.patch.object(subject.subprocess, "Popen", side_effect=child) as launch, \
                 mock.patch.object(subject.session_evidence, "preflight", return_value=True), \
                 mock.patch.object(subject.session_evidence, "collect", return_value={}) as collected:
                receipt = self.instance.submit("task", f"utf8-{i}")
                self.available(2)
                result = self.instance.poll(receipt["job_id"])
                self.assertTrue(self.instance.submit("task", f"utf8-{i}")["replayed"])
                launch.assert_called_once()
                self.assertTrue(result["local_exit_confirmed"])
                if expected is None:
                    self.assertEqual(result["status"], "succeeded")
                    self.assertEqual(result["output"], "\ufffd")
                else:
                    collected.assert_not_called()
                    self.assertEqual(result["status"], "incomplete")
                    self.assertEqual(result["error"], "invalid_provider_response")
                    self.assertEqual(result["output_kind"], "partial")
                    self.assertEqual(result["output"], expected)
                    self.assertNotIn("quality_verification", result)

    def test_size_limit_splits_a_character_without_introducing_replacement_text(self):
        def child(argv, **kwargs):
            kwargs["stdout"].write("ok中文".encode("utf-8"))
            return mock.Mock(wait=mock.Mock(return_value=0))
        with mock.patch.object(subject, "_MAX_RESULT_BYTES", 4), \
             mock.patch.object(subject.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=json.dumps(self.report).encode())), \
             mock.patch.object(subject.subprocess, "Popen", side_effect=child), \
             mock.patch.object(subject.session_evidence, "preflight", return_value=True), \
             mock.patch.object(subject.session_evidence, "collect") as collected:
            receipt = self.instance.submit("task", "split")
            self.available(2)
            result = self.instance.poll(receipt["job_id"])
        self.assertTrue(result["truncated"])
        self.assertEqual(result["output"], "ok")
        collected.assert_not_called()

    def test_cli_receives_each_new_canonical_effort_unchanged(self):
        for effort in ("none", "minimal", "max"):
            with self.subTest(effort=effort), \
                 mock.patch.object(subject.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=json.dumps(self.report).encode())), \
                 mock.patch.object(subject.subprocess, "Popen", side_effect=FakeChild) as started, \
                 mock.patch.object(subject.session_evidence, "preflight", return_value=False):
                self.instance = subject.GrokAdapter(str(self.cli), "grok-synthetic", effort, str(self.profile), 2)
                receipt = self.instance.submit("synthetic", f"effort-{effort}")
                self.available(2)
                self.assertEqual(self.instance.poll(receipt["job_id"])["status"], "succeeded")
                started.assert_called_once()
                argv = started.call_args.args[0]
                self.assertEqual(argv[argv.index("--model") + 1], "grok-synthetic")
                self.assertEqual(argv[argv.index("--reasoning-effort") + 1], effort)

    def test_client_evidence_updates_after_success_without_resubmitting(self):
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        evidence = {"client_evidence_status": "matched", "client_model_matches_requested": True,
                    "client_effort_matches_requested": True, "observed_model": "example-model",
                    "observed_effort": "high", "evidence_source": "official_grok_client_session",
                    "server_effort_verified": False}
        def collect(*args, **kwargs):
            entered.set()
            if not release.wait(3):
                raise RuntimeError("fixture timeout")
            return evidence
        with mock.patch.object(subject.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=json.dumps(self.report).encode())), \
             mock.patch.object(subject.subprocess, "Popen", side_effect=FakeChild) as started, \
             mock.patch.object(subject.session_evidence, "preflight", return_value=True), \
             mock.patch.object(subject.session_evidence, "collect", side_effect=collect) as collected:
            receipt = self.instance.submit("synthetic", "client-evidence")
            self.assertTrue(entered.wait(3))
            pending = self.instance.poll(receipt["job_id"])
            self.assertEqual(pending["status"], "succeeded")
            self.assertEqual(pending["output"], "synthetic answer")
            self.assertIs(pending["local_exit_confirmed"], True)
            self.assertEqual(pending["quality_verification"]["client_evidence_status"], "pending")
            release.set()
            self.available(2)
            final = self.instance.poll(receipt["job_id"])
            self.assertEqual(final["quality_verification"]["client_evidence_status"], "matched")
            self.assertIs(final["local_exit_confirmed"], True)
            self.assertIs(final["quality_verification"]["verified"], False)
            self.assertIs(final["quality_verification"]["server_effort_verified"], False)
            self.assertEqual(started.call_count, 1)
            self.assertEqual(collected.call_count, 1)

    def test_unsafe_or_failed_evidence_never_loses_successful_answer(self):
        for index, (ready, failure) in enumerate(((False, False), (True, True))):
            with self.subTest(ready=ready), \
                 mock.patch.object(subject.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=json.dumps(self.report).encode())), \
                 mock.patch.object(subject.subprocess, "Popen", side_effect=FakeChild) as started, \
                 mock.patch.object(subject.session_evidence, "preflight", return_value=ready), \
                 mock.patch.object(subject.session_evidence, "collect", side_effect=OSError("private diagnostic")) as collected:
                receipt = self.instance.submit("synthetic", f"unsafe-evidence-{index}")
                self.available(2)
                state = self.instance.poll(receipt["job_id"])
                self.assertEqual(state["status"], "succeeded")
                self.assertEqual(state["output"], "synthetic answer")
                self.assertEqual(state["quality_verification"]["client_evidence_status"], "unavailable")
                self.assertNotIn("private diagnostic", repr(state))
                self.assertEqual(started.call_count, 1)
                self.assertEqual(collected.call_count, int(failure))
    def test_proxy_and_ca_are_forwarded_without_inheriting_api_keys(self):
        source = {key: "synthetic-value" for key in subject._NETWORK_ENV_NAMES}
        source.update({"https_proxy": "http://synthetic-user:synthetic-password@127.0.0.1:8080",
                       "XAI_API_KEY": "synthetic-api-key", "NODE_OPTIONS": "synthetic-option"})
        with mock.patch.object(subject.os, "environ", source):
            result = self.instance._env(self.profile)
        for key in subject._NETWORK_ENV_NAMES:
            self.assertEqual(result[key], source[key])
        self.assertNotIn("XAI_API_KEY", result)
        self.assertNotIn("NODE_OPTIONS", result)

    def test_invalid_proxy_environment_value_is_not_inherited(self):
        with mock.patch.object(subject.os, "environ", {"HTTPS_PROXY": "invalid\0value"}):
            result = self.instance._env(self.profile)
        self.assertNotIn("HTTPS_PROXY", result)

    def test_unrecognized_or_nonempty_inspection_never_generates(self):
        for report in ({}, dict(self.report, plugins=["synthetic"])):
            with self.subTest(report=report), \
                 mock.patch.object(subject.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=json.dumps(report).encode())), \
                 mock.patch.object(subject.subprocess, "Popen", side_effect=AssertionError("must not start")):
                task_id = str(len(report)) + str(bool(report))
                result = self.instance.submit("synthetic", task_id)
                state = self.completed(result["job_id"])
                self.assertEqual(state["status"], "failed")
                self.assertFalse(state["submitted"])
                self.available(2)

    def test_preflight_exposes_only_fixed_category_not_report_content(self):
        cases = (
            (dict(self.report, skills=[{"name": "private-skill-name", "source": {"path": "C:/private/profile"}}]),
             "skills_present_or_unknown"),
            (dict(self.report, plugins=[{"name": "private-plugin-name"}]),
             "extensions_present_or_unknown"),
        )
        for index, (report, expected) in enumerate(cases):
            with self.subTest(expected=expected), \
                 mock.patch.object(subject.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=json.dumps(report).encode())), \
                 mock.patch.object(subject.subprocess, "Popen", side_effect=AssertionError("must not start")) as launched:
                result = self.instance.submit("synthetic task", f"diagnostic-{index}")
                state = self.completed(result["job_id"])
                self.assertEqual(state["status"], "failed")
                self.assertEqual(state["error"], "unexpected_or_unknown_extensions")
                self.assertEqual(state["inspection_reason"], expected)
                self.assertNotIn("private", repr(state))
                self.assertFalse(state["submitted"])
                launched.assert_not_called()
                self.available(2)

    def test_unknown_preflight_reason_is_not_forwarded(self):
        diagnostics = {"allowed": False, "reason": "private-skill-name", "unverified_metadata": True}
        with mock.patch.object(subject.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=b'{}')), \
             mock.patch.object(subject, "inspect_report_diagnostics", return_value=diagnostics), \
             mock.patch.object(subject.subprocess, "Popen", side_effect=AssertionError("must not start")) as launched:
            result = self.instance.submit("synthetic task", "unknown-diagnostic")
            state = self.completed(result["job_id"])
            self.assertEqual(state["error"], "unexpected_or_unknown_extensions")
            self.assertNotIn("inspection_reason", state)
            self.assertNotIn("private", repr(state))
            launched.assert_not_called()

    def test_explicitly_disabled_synthetic_skill_does_not_block(self):
        report = dict(self.report, skills=[{"name": "synthetic", "enabled": False}])
        with mock.patch.object(subject.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=json.dumps(report).encode())), \
             mock.patch.object(subject.subprocess, "Popen", side_effect=FakeChild) as launched:
            task = self.instance.submit("synthetic", "disabled-skill")
            self.assertEqual(self.completed(task["job_id"])["output"], "synthetic answer")
            self.assertEqual(launched.call_count, 1)

    def test_builtin_agents_pass_only_with_disabled_subagents_flags(self):
        report = dict(self.report, agents=[{"source": {"type": "builtin"}}])
        seen = []
        def fake_child(argv, **kwargs):
            seen.append((argv, kwargs["env"]))
            return FakeChild(argv, **kwargs)
        with mock.patch.object(subject.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=json.dumps(report).encode())), \
             mock.patch.object(subject.subprocess, "Popen", side_effect=fake_child):
            task = self.instance.submit("synthetic", "builtin-agent")
            state = self.completed(task["job_id"])
        self.assertEqual(state["output"], "synthetic answer")
        self.assertIs(state["inspection_metadata_unverified"], True)
        self.assertIn("--no-subagents", seen[0][0])
        self.assertEqual(seen[0][1]["GROK_SUBAGENTS"], "0")

    def test_timeout_is_uncertain_then_original_result_is_recovered(self):
        waiting_for_original = threading.Event()
        allow_exit = threading.Event()
        self.addCleanup(allow_exit.set)
        class TimedOut(FakeChild):
            def wait(self, timeout=None):
                if timeout is not None:
                    raise subject.subprocess.TimeoutExpired("fake", timeout)
                waiting_for_original.set()
                if not allow_exit.wait(3):
                    raise RuntimeError("test did not release fake child")
                return 0
        with mock.patch.object(subject.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=json.dumps(self.report).encode())), \
             mock.patch.object(subject.subprocess, "Popen", side_effect=TimedOut) as started:
            result = self.instance.submit("synthetic", "timeout")
            self.assertTrue(waiting_for_original.wait(3))
            state = self.instance.poll(result["job_id"])
            self.assertEqual(state["status"], "submission_uncertain")
            self.assertEqual(self.instance.status()["local_active_jobs"], 1)
            self.assertEqual(started.call_count, 1)
            self.assertTrue(self.instance.submit("synthetic", "timeout")["replayed"])
            self.assertEqual(started.call_count, 1)
            allow_exit.set()
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                state = self.instance.poll(result["job_id"])
                if state["status"] != "submission_uncertain":
                    break
                time.sleep(0.01)
            self.assertEqual(state["status"], "succeeded")
            self.assertEqual(state["output"], "synthetic answer")
            self.assertIsNone(state["error"])
            self.assertEqual(started.call_count, 1)
            self.available(2)
        # Mock wrote files but no real subprocess exists. The workspace is a
        # child of the test-owned temporary directory and is removed by tearDown.

    def test_login_is_explicit_and_uses_official_cli_without_key(self):
        with mock.patch.dict(os.environ, {"XAI_API_KEY": "dummy"}), \
             mock.patch.object(subject.subprocess, "call", return_value=0) as login:
            self.assertEqual(self.instance.login(), 0)
            args, kwargs = login.call_args
            self.assertEqual(args[0], [str(self.cli), "login"])
            self.assertNotIn("XAI_API_KEY", kwargs["env"])

    def test_unknown_job_is_uncertain(self):
        self.assertEqual(self.instance.poll("unknown")["status"], "submission_uncertain")

    def test_invalid_unicode_is_not_submitted(self):
        with mock.patch.object(subject.subprocess, "Popen", side_effect=AssertionError("must not start")):
            self.assertEqual(self.instance.submit("\ud800", "test")["status"], "not_submitted")

    def test_local_two_job_limit_replay_and_released_capacity(self):
        release = threading.Event()
        both_started = threading.Event()
        launched = []
        guard = threading.Lock()
        self.addCleanup(release.set)

        class Controlled(FakeChild):
            def __init__(self, argv, **kwargs):
                super().__init__(argv, **kwargs)
                with guard:
                    launched.append(argv)
                    if len(launched) == 2:
                        both_started.set()

            def wait(self, timeout=None):
                if not release.wait(3):
                    raise RuntimeError("test did not release fake child")
                return 0

        with mock.patch.object(subject.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=json.dumps(self.report).encode())), \
             mock.patch.object(subject.subprocess, "Popen", side_effect=Controlled):
            first = self.instance.submit("first", "first-key")
            second = self.instance.submit("second", "second-key")
            self.assertEqual(first["status"], "queued")
            self.assertEqual(second["status"], "queued")
            self.assertEqual(self.instance.status()["local_active_jobs"], 2)
            self.assertEqual(self.instance.status()["local_available_slots"], 0)
            self.assertFalse(self.instance.status()["official_quota_verified"])
            self.assertEqual(self.instance.submit("third", "third-key"),
                             {"status": "not_submitted", "reason": "provider_busy"})
            self.assertEqual(self.instance.submit("first", "first-key")["job_id"], first["job_id"])
            self.assertTrue(both_started.wait(3))
            self.assertEqual(len(launched), 2)
            release.set()
            self.assertEqual(self.completed(first["job_id"])["status"], "succeeded")
            self.assertEqual(self.completed(second["job_id"])["status"], "succeeded")
            self.available(2)
            third = self.instance.submit("third", "third-key")
            self.assertEqual(third["status"], "queued")
            self.assertEqual(self.completed(third["job_id"])["status"], "succeeded")
            self.available(2)
            self.assertEqual(len(launched), 3)
            replay = self.instance.submit("first", "first-key")
            self.assertEqual(replay["status"], "not_submitted")
            self.assertEqual(replay["reason"], "already_submitted")
            self.assertEqual(replay["job_id"], first["job_id"])
            self.assertEqual(len(launched), 3)

    def test_local_concurrency_range_is_validated(self):
        for invalid in (0, 9, True, "2"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                subject.GrokAdapter(str(self.cli), "example-model", "high", str(self.profile),
                                    max_concurrency=invalid)

    def test_wait_error_keeps_unconfirmed_child_slot_occupied(self):
        self.instance = subject.GrokAdapter(str(self.cli), "example-model", "high", str(self.profile),
                                            timeout_seconds=2, max_concurrency=1)
        class WaitError(FakeChild):
            def wait(self, timeout=None):
                raise OSError("synthetic wait failure")
        with mock.patch.object(subject.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=json.dumps(self.report).encode())), \
             mock.patch.object(subject.subprocess, "Popen", side_effect=WaitError) as started:
            result = self.instance.submit("synthetic", "wait-error")
            state = self.completed(result["job_id"])
            self.assertEqual(state["status"], "submission_uncertain")
            self.assertEqual(self.instance.status()["local_available_slots"], 0)
            self.assertEqual(self.instance.submit("another", "another-key")["reason"], "provider_busy")
            self.assertEqual(started.call_count, 1)

    def test_nonzero_exit_preserves_partial_and_releases_local_slot_without_resubmit(self):
        paths = []
        class Nonzero(FakeChild):
            def __init__(self, argv, **kwargs):
                super().__init__(argv, **kwargs)
                paths.append(Path(argv[argv.index("--prompt-file") + 1]).parent / "output.txt")
            def wait(self, timeout=None):
                return 17
        with mock.patch.object(subject.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=json.dumps(self.report).encode())), \
             mock.patch.object(subject.subprocess, "Popen", side_effect=Nonzero) as started:
            receipt = self.instance.submit("synthetic", "nonzero")
            state = self.completed(receipt["job_id"])
            self.assertEqual(state["status"], "submission_uncertain")
            self.assertEqual(state["error"], "cli_failed")
            self.assertEqual(state["output"], "synthetic answer")
            self.assertEqual(state["output_kind"], "partial")
            self.assertTrue(state["local_exit_confirmed"])
            self.available(2)
            self.assertEqual(paths[0].read_bytes(), b"synthetic answer")
            self.assertTrue(self.instance.submit("synthetic", "nonzero")["replayed"])
            self.assertEqual(started.call_count, 1)

    def test_noninteger_wait_result_preserves_slot_and_output(self):
        class Unknown(FakeChild):
            def wait(self, timeout=None):
                return None
        self.instance = subject.GrokAdapter(str(self.cli), "example-model", "high", str(self.profile),
                                            timeout_seconds=2, max_concurrency=1)
        with mock.patch.object(subject.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=json.dumps(self.report).encode())), \
             mock.patch.object(subject.subprocess, "Popen", side_effect=Unknown) as started:
            receipt = self.instance.submit("synthetic", "unknown-wait")
            state = self.completed(receipt["job_id"])
            self.assertEqual(state["status"], "submission_uncertain")
            self.assertFalse(state["local_exit_confirmed"])
            self.assertEqual(self.instance.status()["local_available_slots"], 0)
            self.assertEqual(self.instance.submit("other", "other")["reason"], "provider_busy")
            self.assertEqual(started.call_count, 1)


if __name__ == "__main__":
    unittest.main()
