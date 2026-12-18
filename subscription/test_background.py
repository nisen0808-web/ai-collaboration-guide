"""Offline handoff / worker ownership checks. No scheduler or network needed."""
import mmap
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import background
from claude import durable_claude as claude
from grok import durable_grok as grok


class WorkerTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = root = Path(folder.name)
        cli = root / "placeholder"
        cli.touch()
        for name in ("profile1", "profile2", "work", "claude-jobs"):
            (root / name).mkdir()
        self.adapters = {
            "claude": claude.DurableClaudeAdapter(
                str(cli), str(root / "profile1"), str(root / "work"), str(root / "claude-jobs"),
                "claude-synthetic", "high", enabled=True),
            "grok": grok.DurableGrokAdapter(
                str(cli), "synthetic", "high", str(root / "profile2"), str(root))
        }

    def windows(self):
        for module in (claude, grok):
            self.enterContext(patch.object(module, "_WINDOWS_HANDOFF", True))
        for adapter in self.adapters.values():
            adapter.background = True

    def test_default_path_does_not_register_or_request_desktop_access(self):
        with patch.object(background, "launch") as launch, patch("subprocess.Popen") as spawn:
            for adapter in self.adapters.values():
                self.assertEqual(adapter.submit("synthetic", "first")["status"], "queued")
                self.assertNotIn("--desktop-notify", spawn.call_args.args[0])
                adapter.desktop_notify = True
                self.assertEqual(adapter.submit("synthetic", "second")["status"], "queued")
                self.assertIn("--desktop-notify", spawn.call_args.args[0])
            launch.assert_not_called()

    @unittest.skipIf(os.name == "nt", "POSIX sessions")
    def test_posix_uses_new_session(self):
        with patch.object(background, "launch") as launch, patch("subprocess.Popen") as spawn:
            for adapter in self.adapters.values():
                adapter.background = True
                # A mock process has no real PID or durable claim.
                self.assertEqual(adapter.submit("synthetic", "first")["execution"], "unconfirmed")
                self.assertTrue(spawn.call_args.kwargs["start_new_session"])
            launch.assert_not_called()

    def test_session_receipt_requires_matching_committed_pid(self):
        process = Mock(pid=123)
        self.assertEqual(background.session_receipt(process, "a", lambda: 123)["execution"], "independent")
        with patch.object(background.time, "monotonic", side_effect=[0, 6]):
            lost = background.session_receipt(process, "a", lambda: 124)
        self.assertEqual(lost["execution"], "unconfirmed")
        self.assertEqual(lost["status"], "submission_uncertain")
        self.assertEqual(lost["job_id"], "a")

    def test_handoff_is_opt_in_and_uses_only_filtered_environment(self):
        self.windows()
        variables = {"ANTHROPIC_API_KEY": "fake", "XAI_API_KEY": "fake", "AC_DESKTOP_NOTIFY": "1",
                     "HTTPS_PROXY": "https://example.invalid:8080"}
        with patch.dict(os.environ, variables), patch.object(background, "launch", return_value=True) as launch, \
                patch("subprocess.Popen") as spawn:
            for provider, adapter in self.adapters.items():
                self.assertEqual(adapter.submit("synthetic", "once")["execution"], "independent")
                self.assertTrue(adapter.submit("synthetic", "once")["replayed"])
                self.assertEqual(launch.call_args.args[0], provider)
                env = launch.call_args.args[3]
                self.assertEqual(env["HTTPS_PROXY"], variables["HTTPS_PROXY"])
                self.assertNotIn("ANTHROPIC_API_KEY", env)
                self.assertNotIn("XAI_API_KEY", env)
                self.assertNotIn("AC_DESKTOP_NOTIFY", env)
                self.assertIs(launch.call_args.kwargs["desktop_notify"], False)
            self.assertEqual(launch.call_count, 2)
            spawn.assert_not_called()

    def test_failed_schedule_seals_unclaimed_jobs_and_blocks_late_workers(self):
        self.windows()
        with patch.object(background, "launch", return_value=False) as launch, patch("subprocess.Popen") as spawn:
            for provider, adapter in self.adapters.items():
                receipt = adapter.submit("synthetic", "sealed")
                self.assertEqual(receipt, {"status": "not_submitted", "reason": "worker_unavailable"})
                self.assertTrue(adapter.submit("synthetic", "sealed")["replayed"])
                _, state, job_id, *_ = launch.call_args.args
                callback = Mock()
                if provider == "claude":
                    claude._run_worker(str(state), job_id, raw=launch.call_args.kwargs["payload"],
                                       claimed_callback=callback)
                    self.assertEqual(adapter.status()["local_active"], 0)
                else:
                    self.assertEqual(grok.worker_main(str(state), job_id, claimed_callback=callback), 2)
                    self.assertFalse((adapter.ledger.jobs_dir / job_id / "request.json").exists())
                    self.assertEqual(adapter.ledger.capacity(), 0)
                callback.assert_not_called()
            self.assertEqual(launch.call_count, 2)
            spawn.assert_not_called()

    def test_result_during_failed_handoff_recovers_sealed_jobs_without_retry(self):
        from core.coordinator import Coordinator
        self.windows()
        core = Coordinator(self.root / "requests.sqlite3", self.adapters)
        early = {}

        def refused(provider, *args, **kwargs):
            early[provider] = core.result(provider, provider)
            return False

        with patch.object(background, "launch", side_effect=refused) as launch, patch("subprocess.Popen") as spawn:
            for provider in self.adapters:
                with self.subTest(provider=provider):
                    receipt = core.submit(provider, "synthetic", provider)
                    self.assertEqual(early[provider]["status"], "submission_uncertain")
                    self.assertEqual(receipt["status"], "not_submitted")
                    self.assertEqual(receipt["reason"], "worker_unavailable")
                    self.assertEqual(receipt["job_id"], early[provider]["job_id"])
                    recovered = core.snapshot(provider, after_expiry=True)
                    self.assertEqual(recovered["status"], "not_submitted")
                    self.assertEqual(recovered["continuation"]["track_original"], [])
                    result = core.result(provider, provider)
                    self.assertEqual(result["job_id"], early[provider]["job_id"])
                    self.assertEqual(result["status"], "not_submitted")
                    self.assertEqual(result["reason"], "worker_unavailable")
                    self.assertEqual(core.wait(provider).get("error"), "not_submitted")
                    replay = core.submit(provider, "synthetic", provider)
                    self.assertTrue(replay["replayed"])
                    self.assertEqual(replay["status"], "not_submitted")
            self.assertEqual(launch.call_count, 2)
            spawn.assert_not_called()

    def test_pair_wait_excludes_only_proven_unstarted_members(self):
        import threading
        from core.coordinator import Coordinator
        from completion import worker_done
        self.windows()
        core = Coordinator(self.root / "requests.sqlite3", self.adapters)
        for accepted in ("claude", "grok", None):
            with self.subTest(accepted=accepted):
                key = "pair-" + (accepted or "none")
                started = {p: threading.Event() for p in self.adapters}
                slots = {p: threading.BoundedSemaphore(1) for p in self.adapters}
                release = threading.Event()

                def launch(provider, *args, **kwargs):
                    started[provider].set()
                    if not release.wait(10):
                        raise TimeoutError
                    return provider == accepted

                with patch.object(background, "launch", side_effect=launch), patch("subprocess.Popen") as spawn:
                    try:
                        batch = core.submit_pair("left", "right", key, True, slots=slots)
                        for p, member in batch["members"].items():
                            self.assertTrue(started[p].wait(5))
                            if p != accepted:
                                early = core.result(p, member["request_key"])
                                self.assertTrue(early["job_id"])
                    finally:
                        release.set()
                        for slot in slots.values():
                            self.assertTrue(slot.acquire(timeout=5))
                            slot.release()
                    spawn.assert_not_called()
                members = core.snapshot(key)["members"]
                jobs = {p: core.get(m["request_key"])["job_id"] for p, m in members.items()}
                for p, member in members.items():
                    self.assertTrue(jobs[p])
                    if p != accepted:
                        self.assertEqual(member["status"], "not_submitted")
                        self.assertEqual(core.wait(member["request_key"]).get("error"), "not_submitted")
                if accepted is None:
                    self.assertEqual(core.wait(key).get("error"), "not_submitted")
                else:
                    state = self.root / "claude-jobs" if accepted == "claude" else self.root
                    self.assertTrue(worker_done(accepted, state, jobs[accepted], "succeeded"))
                    batch = core.wait(key)
                    self.assertEqual([e["provider"] for e in batch["events"]], [accepted])
                    self.assertEqual(core.wait(key, after=batch["cursor"])["events"], [])

    def test_lost_rejection_receipt_requires_the_matching_unclaimed_record(self):
        from core.coordinator import Coordinator
        self.windows()
        core = Coordinator(self.root / "requests.sqlite3", self.adapters)
        with patch.object(background, "launch", return_value=False) as launch, patch("subprocess.Popen") as spawn:
            for provider, adapter in self.adapters.items():
                with self.subTest(provider=provider):
                    submit = adapter.submit

                    def lose_receipt(**kw):
                        submit(**kw)
                        raise OSError

                    with patch.object(adapter, "submit", side_effect=lose_receipt):
                        first = core.submit(provider, "synthetic", provider)
                    self.assertEqual(first["status"], "submission_uncertain")
                    self.assertIsNone(first["job_id"])
                    result = core.result(provider, provider)
                    self.assertEqual(result["status"], "not_submitted")
                    self.assertEqual(result["reason"], "worker_unavailable")
                    self.assertEqual(core.get(provider)["job_id"], result["job_id"])
                    self.assertEqual(core.wait(provider).get("error"), "not_submitted")
            self.assertEqual(launch.call_count, 2)
            spawn.assert_not_called()

    def test_lost_ack_after_claim_cannot_overwrite_completed_job_or_relaunch(self):
        self.windows()
        callback = Mock()

        def lost(provider, state, job_id, env, cwd, *, payload=None, desktop_notify=False):
            # Simulate duplicated scheduler starts and loss of the parent's receipt.
            for _ in range(2):
                if provider == "claude":
                    claude._run_worker(str(state), job_id, raw=payload, claimed_callback=callback,
                                       desktop_notify=desktop_notify)
                else:
                    grok.worker_main(str(state), job_id, claimed_callback=callback,
                                     desktop_notify=desktop_notify)
            return False

        def finish(adapter, job, task):
            adapter._update(job, status="succeeded", output="synthetic", local_exit_confirmed=True)

        with patch.object(background, "launch", side_effect=lost) as launch, \
                patch.object(claude.ClaudeAdapter, "submit", return_value={"status": "queued", "job_id": "one"}) as submit, \
                patch.object(claude.ClaudeAdapter, "poll", return_value={
                    "status": "succeeded", "output": "synthetic", "local_exit_confirmed": True}), \
                patch.object(grok.GrokAdapter, "_execute", autospec=True, side_effect=finish) as execute, \
                patch("completion.worker_done", side_effect=OSError) as done, patch("subprocess.Popen") as spawn:
            for provider, adapter in self.adapters.items():
                adapter.desktop_notify = True
                receipt = adapter.submit("synthetic", "one")
                self.assertEqual(receipt["status"], "submission_uncertain")
                self.assertEqual(receipt["execution"], "unconfirmed")
                job_id = receipt["job_id"]
                self.assertEqual(adapter.poll(job_id)["status"], "succeeded")
                self.assertTrue(adapter.submit("synthetic", "one")["replayed"])
                state = self.root / "claude-jobs" if provider == "claude" else self.root
                done.assert_called_with(provider, state, job_id, "succeeded", desktop_notify=True)
            self.assertEqual(done.call_count, 2)
            self.assertEqual(callback.call_count, 2)
            self.assertEqual(launch.call_count, 2)
            submit.assert_called_once()
            execute.assert_called_once()
            spawn.assert_not_called()

    def test_events_do_not_turn_partial_or_unknown_work_into_success(self):
        with patch("completion.worker_done") as done:
            for state, extra, expected in (
                    ("succeeded", {"content_status": "refused"}, "refused"),
                    ("succeeded", {"truncated": True}, "incomplete"),
                    ("finished_uncertain", {}, "submission_uncertain"),
                    ("failed", {}, "failed")):
                background.notify("grok", self.root, "example", state, extra)
                done.assert_called_with("grok", self.root, "example", expected, desktop_notify=False)
            for state in ("submission_uncertain", "running", "operator_released", "unknown"):
                background.notify("grok", self.root, "example", state, {})
            self.assertEqual(done.call_count, 4)


@unittest.skipUnless(os.name == "nt", "Windows DPAPI and shared memory")
class WindowsHandoffTests(unittest.TestCase):
    def test_scheduler_receives_no_proxy_or_provider_data(self):
        with patch.dict(os.environ, {"HTTPS_PROXY": "synthetic-sensitive", "XAI_API_KEY": "synthetic-sensitive"}), \
                patch.object(Path, "is_file", return_value=True), \
                patch("subprocess.run", return_value=Mock(returncode=0)) as run:
            self.assertTrue(background._schedule("a" * 32))
            self.assertNotIn("synthetic-sensitive", repr(run.call_args))
            self.assertNotIn("HTTPS_PROXY", run.call_args.kwargs["env"])
            self.assertNotIn("XAI_API_KEY", run.call_args.kwargs["env"])

    def test_encrypted_memory_handoff_to_real_isolated_python(self):
        root = Path(background.__file__).resolve().parent
        consumer = """
import os, sys
from types import SimpleNamespace
sys.path.insert(0, sys.argv[1])
import background
def fake(state, job, **kwargs):
    assert os.environ.get("HTTPS_PROXY") == "synthetic-proxy"
    assert "BACKGROUND_TEST_UNWANTED" not in os.environ
    assert kwargs["raw"] == b"synthetic-prompt"
    assert kwargs["desktop_notify"] is True
    kwargs["claimed_callback"]()
sys.modules["claude.durable_claude"] = SimpleNamespace(_run_worker=fake)
assert background._consume(sys.argv[2]) == 0
assert background._consume(sys.argv[2]) == 2
"""
        def run(ticket):
            with mmap.mmap(-1, background._CAPACITY, tagname=background._PREFIX + ticket) as mapping:
                self.assertNotIn(b"synthetic-prompt", mapping[:])
                self.assertNotIn(b"synthetic-proxy", mapping[:])
                child = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", consumer, str(root), ticket],
                                       timeout=20, env={"SystemRoot": os.environ["SystemRoot"],
                                                        "BACKGROUND_TEST_UNWANTED": "1"})
                return child.returncode == 0
        with patch.object(background, "_schedule", side_effect=run):
            self.assertTrue(background.launch("claude", root, "one", {"HTTPS_PROXY": "synthetic-proxy"},
                                              root, payload=b"synthetic-prompt", desktop_notify=True))

    def test_missing_claim_does_not_imply_handoff(self):
        root = Path.cwd()
        with patch.object(background, "_schedule", return_value=True):
            self.assertFalse(background.launch("grok", root, "none", {}, root))
        self.assertEqual(background._consume("invalid"), 2)


if __name__ == "__main__":
    unittest.main()
