"""Recover a lost pair reply over MCP stdio using only temporary local fixtures."""
from __future__ import annotations

from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest


KEY = "offline-expired-approval"
ANSWER = "17 + 24 = 41"


class _Client:
    def __init__(self, name):
        self.name = name

    def _record(self, operation):
        with Path(self.name + ".calls").open("a", encoding="ascii") as log:
            print(operation, file=log)

    def status(self):
        self._record("status")
        return {"local_available_slots": int(self.name == "grok")}

    def submit(self, *, task_id, task):
        self._record("submit")
        # Only the synthetic client keeps the answer, keyed by its original job.
        with Path(task_id).open("x", encoding="ascii") as job:
            job.write(ANSWER)
        return {"status": "queued", "job_id": task_id}

    def poll(self, job_id):
        self._record("poll")
        return {"status": "succeeded", "local_exit_confirmed": True, "job_id": job_id,
                "output": Path(job_id).read_text(encoding="ascii")}


def _serve_fixture():
    if not Path.cwd().name.startswith("expiry-e2e-"):
        raise RuntimeError("The fixture needs a disposable working directory")
    sys.path.insert(0, str(Path(__file__).resolve().parent / "core"))
    from mcp_stdio import Coordinator, serve
    clients = {name: _Client(name) for name in ("claude", "grok")}
    serve(Coordinator("requests.sqlite3", clients), sys.stdin.buffer, sys.stdout)


@contextmanager
def _server(root):
    command = [sys.executable, "-I", "-B", str(Path(__file__).resolve()), "--fixture"]
    # CI's Python can need its shared-library path even in isolated mode.
    env = {k: v for k, v in os.environ.items()
           if k.upper() in {"SYSTEMROOT", "WINDIR", "TMP", "TEMP", "LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH"}}
    with subprocess.Popen(command, cwd=root, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as process:
        timer = threading.Timer(30, process.kill)
        timer.start()
        serial = 0

        def rpc(method, **params):
            nonlocal serial
            serial += 1
            request = dict(id=serial, jsonrpc="2.0", method=method, params=params)
            process.stdin.write(json.dumps(request).encode() + b"\n")
            process.stdin.flush()
            while True:
                reply = json.loads(process.stdout.readline())
                if "id" in reply:
                    break
            if reply["id"] != serial or "result" not in reply or reply["result"].get("isError"):
                raise AssertionError(reply)
            return reply["result"]

        def call(name, *, discard=False, **args):
            result = rpc("tools/call", name=name, arguments=args)
            if not discard:
                return result["structuredContent"]

        try:
            rpc("initialize", protocolVersion="2025-06-18", capabilities={},
                clientInfo={"name": "offline-test", "version": "1"})
            process.stdin.write(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
            yield call
        finally:
            process.stdin.close()
            process.wait()
            timer.cancel()
            timer.join()
        if process.returncode:
            raise AssertionError(f"Fixture exited with {process.returncode}")


class ExpiryReconnectTests(unittest.TestCase):
    def test_recover_pair_twice_then_read_original_answer(self):
        with tempfile.TemporaryDirectory(prefix="expiry-e2e-") as tmp:
            root = Path(tmp).resolve()
            with _server(root) as call:
                receipt = call("collab_submit_pair", request_key=KEY, independent=True,
                               claude_task="Check the sum", grok_task="Add 17 and 24")
                # A busy runner may return before the two local receipts settle.
                deadline = time.monotonic() + 10
                while any(m["status"] == "submission_uncertain" for m in receipt["members"].values()):
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(0.05)
                    receipt = call("collab_snapshot", request_key=KEY)
                member = receipt["members"]["grok"]
                self.assertEqual(member["status"], "queued")
                call("collab_result", provider="grok", request_key=member["request_key"], discard=True)

            def calls(provider):
                return (root / (provider + ".calls")).read_text(encoding="ascii").splitlines()

            db = root / "requests.sqlite3"
            before = db.read_bytes()
            with _server(root) as call, closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as reader:
                version = reader.execute("PRAGMA data_version").fetchone()
                for _ in range(2):
                    saved = call("collab_snapshot", request_key=KEY, after_expiry=True)
                    self.assertIs(saved["after_expiry"], True)
                    self.assertIs(saved["continue_independent"], True)
                    self.assertIs(saved["resubmit"], False)
                    self.assertIs(saved["refreshed"], False)
                    self.assertEqual(saved["request_key"], KEY)
                    self.assertEqual(saved["status"], receipt["status"])
                    self.assertEqual(saved["continuation"]["skip"], {"claude": "not_submitted"})
                    self.assertEqual(saved["continuation"]["review"], ["grok"])
                    self.assertEqual(saved["members"]["claude"]["reason"], "provider_busy")
                    found = saved["members"]["grok"]
                    self.assertEqual(found["request_key"], member["request_key"])
                    self.assertEqual(found["status"], "succeeded")
                    self.assertIsNone(found.get("decision"))
                    for field in ("review_ref", "job_id", "task_id", "output"):
                        self.assertNotIn(field, found)
                    self.assertNotIn(ANSWER, repr(saved))
                self.assertEqual(version, reader.execute("PRAGMA data_version").fetchone())
                self.assertEqual(before, db.read_bytes())
                self.assertEqual(calls("claude"), ["status"])
                self.assertEqual(calls("grok"), ["status", "submit", "poll"])
                # Fetching the text explicitly is separate from both passive snapshots.
                original = call("collab_result", provider="grok", request_key=found["request_key"])
                self.assertEqual(original["output"], ANSWER)
                self.assertEqual(original["job_id"], member["task_id"])
            self.assertEqual(calls("claude"), ["status"])
            self.assertEqual(calls("grok"), ["status", "submit", "poll", "poll"])


if __name__ == "__main__":
    if sys.argv[1:] == ["--fixture"]:
        _serve_fixture()
    else:
        unittest.main()
