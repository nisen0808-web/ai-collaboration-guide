"""Check the handoff to a synthetic worker without starting an official client."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import durable_grok as jobs
import grok_adapter as client


class LaunchContractTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.cli = self.root / "fake-client"
        self.cli.touch()
        self.profile = self.root / "profile"
        self.profile.mkdir()
        self.adapter = jobs.DurableGrokAdapter(
            str(self.cli), "example-model", "high", str(self.profile), str(self.root), 3, 1)

    def queue(self, key):
        with mock.patch.object(jobs.subprocess, "Popen") as launch:
            job = self.adapter.submit("synthetic", key)
        launch.assert_called_once()
        return job["job_id"]

    def test_saved_request_changes_stop_before_client_launch(self):
        for key, value in (("model", "other-model"), ("effort", "low"), ("timeout_seconds", 4),
                           ("max_concurrency", 2), ("profile_dir", str(self.root)),
                           ("cli", str(self.root / "other-client")), ("job_id", None)):
            with self.subTest(field=key):
                job = self.queue(key)
                path = self.adapter.ledger.jobs_dir / job / "request.json"
                request = json.loads(path.read_bytes())
                if value is None:
                    del request[key]
                else:
                    request[key] = value
                path.write_text(json.dumps(request), encoding="utf-8")
                with mock.patch.object(client.GrokAdapter, "_execute") as execute:
                    self.assertEqual(jobs.worker_main(str(self.root), job), 2)
                    self.assertEqual(jobs.worker_main(str(self.root), job), 2)
                execute.assert_not_called()
                self.assertEqual(self.adapter.poll(job)["error"], "worker_request_invalid")

    def test_replay_does_not_change_reserved_configuration(self):
        job = self.queue("key")
        self.adapter.adapter.effort = "low"
        with mock.patch.object(jobs.subprocess, "Popen") as launch:
            self.assertEqual(self.adapter.submit("synthetic", "key")["reason"], "task_id_conflict")
            self.adapter.adapter.effort = "high"
            self.assertEqual(self.adapter.submit("synthetic", "key")["job_id"], job)
        launch.assert_not_called()

    def test_legacy_reservation_runs_once_with_task_digest(self):
        ledger = self.adapter.ledger
        digest = hashlib.sha256(b"synthetic").hexdigest()
        _, job = ledger.reserve("old", digest, 1)
        ledger.write_request(job, dict(job_id=job, task="synthetic", cli=str(self.cli),
                                       model="example-model", effort="high", profile_dir=str(self.profile),
                                       timeout_seconds=3, max_concurrency=1))
        with mock.patch.object(client.GrokAdapter, "_execute") as execute:
            self.assertEqual(jobs.worker_main(str(self.root), job), 0)
            self.assertEqual(jobs.worker_main(str(self.root), job), 2)
            execute.assert_called_once_with(job, "synthetic")

    def test_no_launch_if_any_prelaunch_write_fails(self):
        for stage in ("inspection", "metadata", "submitting"):
            with self.subTest(stage=stage):
                job = self.queue(stage)
                store = jobs._Ledger.store
                failed = []

                def persist(db, job_id, result):
                    phase = result.get("phase")
                    if phase == "inspection" and "inspection_metadata_unverified" in result:
                        phase = "metadata"
                    if phase == stage and not failed:
                        failed.append(phase)
                        return False
                    return store(db, job_id, result)

                report = json.dumps({key: [] for key in client._INSPECT_KEYS}).encode()
                with mock.patch.object(jobs._Ledger, "store", persist), \
                     mock.patch.object(client.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=report)), \
                     mock.patch.object(client.session_evidence, "preflight", return_value=False), \
                     mock.patch.object(client.subprocess, "Popen") as launch:
                    jobs.worker_main(str(self.root), job)
                    self.assertEqual(failed, [stage])
                    launch.assert_not_called()
                    self.assertEqual(self.adapter.poll(job)["error"], "state_write_failed")
                    self.assertEqual(jobs.worker_main(str(self.root), job), 2)
                    launch.assert_not_called()
