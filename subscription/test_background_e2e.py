"""Exercise a real MCP reconnect and independent workers with synthetic CLIs only."""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import queue
import shlex
import subprocess
import sys
import tempfile
import threading
import time
import unittest


_HERE = Path(__file__).resolve().parent
_PROVIDERS = ("claude", "grok")
_PAIR = dict(request_key="offline-build", independent=True,
             claude_task="synthetic-left 生成左侧 🚀", grok_task="synthetic-right 生成右侧 🚀",
             claude_path="src/left.py", grok_path="src/right.py")

# The worker processes do not inherit unittest patches. Use the same simulated
# CLI responses as test_end_to_end, with a barrier across the MCP restart.
_CLIENT = r"""
import json
from pathlib import Path
import sys
import time

root = Path(__file__).parent
name, command = sys.argv[1:]
if (name, command) == ("claude", "--version"):
    print("2.1.346 (Claude Code)")
elif (name, command) == ("claude", "--help"):
    print("--bare Minimal mode\n-p, --print Print response\n--settings <settings> JSON string or file\n"
          "--permission-prompts <target> host or none")
elif (name, command) == ("claude", "auth"):
    print(json.dumps(dict(loggedIn=True, authMethod="claude.ai", subscriptionType="pro")))
elif (name, command) == ("grok", "inspect"):
    print(json.dumps({k: [] for k in ("hooks", "plugins", "mcpServers", "skills",
                                      "lspServers", "projectInstructions")}))
elif (name, command) in (("claude", "-p"), ("grok", "--model")):
    with (root / (name + ".calls")).open("ab") as counts:
        counts.write(b"1")
    prompt = (sys.stdin.buffer.read().decode() if name == "claude"
              else Path("task.txt").read_text(encoding="utf-8"))
    own, other = ("left", "right") if name == "claude" else ("right", "left")
    if ("synthetic-" + own not in prompt or ("src/" + own + ".py") not in prompt
            or "synthetic-" + other in prompt or "<<<COLLAB_FILE_BEGIN>>>" not in prompt):
        sys.exit(2)
    if ("生成左侧 🚀" if name == "claude" else "生成右侧 🚀") not in prompt:
        sys.exit(5)
    (root / (name + ".ready")).touch()
    deadline = time.monotonic() + 60
    while not (root / "release").exists():
        if time.monotonic() > deadline or not root.is_dir():
            sys.exit(3)
        time.sleep(0.05)
    block = "<<<COLLAB_FILE_BEGIN>>>\n" + own + " = 1\n<<<COLLAB_FILE_END>>>"
    if name == "claude":
        block = json.dumps(dict(type="result", subtype="success", is_error=False, result=block))
    sys.stdout.buffer.write(block.encode())
else:
    sys.exit(4)
"""


def _launcher(root, name):
    if os.name == "nt":
        path = root / (name + ".cmd")
        python = sys.executable.replace("%", "%%")
        path.write_text(f'@"{python}" -I -S -B "%~dp0client.py" {name} "%~1"\n', encoding="oem")
    else:
        path = root / name
        command = shlex.join([sys.executable, "-I", "-S", "-B", str(root / "client.py"), name])
        path.write_text(f'#!/bin/sh\nexec {command} "$1"\n', encoding="utf-8")
        path.chmod(0o700)
    return str(path)


@contextmanager
def _server(root, clients):
    args = [sys.executable, "-B", str(_HERE / "ai_team.py"), "serve", "--background",
            "--data-dir", str(root / "state"), "--timeout", "90"]
    for name in _PROVIDERS:
        args.extend([f"--{name}-cli", clients[name], f"--{name}-model", f"test-{name}"])
    env = {k: v for k, v in os.environ.items() if k.upper() in {
        "SYSTEMROOT", "WINDIR", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "PROGRAMDATA",
        "TEMP", "TMP", "SYSTEMDRIVE", "COMPUTERNAME", "USERNAME", "USERDOMAIN", "PATH"}}
    with subprocess.Popen(args, cwd=root, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as server:
        replies = queue.Queue()

        def read():
            for line in server.stdout:
                replies.put(line)
            replies.put(None)

        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        request_id = 0

        def call(name, **arguments):
            nonlocal request_id
            request_id += 1
            request = dict(jsonrpc="2.0", id=request_id, method="tools/call",
                           params=dict(name=name, arguments=arguments))
            server.stdin.write(json.dumps(request).encode() + b"\n")
            server.stdin.flush()
            while True:
                line = replies.get(timeout=35)
                if line is None:
                    raise AssertionError("MCP closed before " + name)
                response = json.loads(line)
                if "id" not in response:
                    continue
                result = response.get("result", {})
                if response["id"] != request_id or result.get("isError") is not False:
                    raise AssertionError("MCP call failed for " + name)
                return result["structuredContent"]

        try:
            yield call
        finally:
            server.stdin.close()  # Normal host disconnect, no worker termination.
            reader.join(timeout=10)
            if server.wait(timeout=10) != 0 or reader.is_alive():
                raise AssertionError("MCP did not close cleanly")


@unittest.skipIf(os.name == "nt" and os.environ.get("AI_TEAM_TEST_WINDOWS_SCHEDULER") != "1",
                 "Opt in to the Windows one-shot scheduler integration test")
class BackgroundReconnectTests(unittest.TestCase):
    def test_file_pair_outlives_host_and_delivers_once(self):
        with tempfile.TemporaryDirectory(prefix="ai team ") as directory:
            root = Path(directory).resolve()
            (root / "client.py").write_text(_CLIENT, encoding="utf-8")
            clients = {p: _launcher(root, p) for p in _PROVIDERS}
            key = _PAIR["request_key"]
            try:
                with _server(root, clients) as call:
                    first = call("collab_develop", **_PAIR)
                    self.assertFalse(first["replayed"])
                    members = first["members"]
                    deadline = time.monotonic() + 35
                    while time.monotonic() < deadline:
                        if all(members[p].get("execution") == "independent"
                               and (root / (p + ".ready")).exists() for p in _PROVIDERS):
                            break
                        if any(m.get("execution") in ("attached", "unconfirmed")
                               or m["status"] == "not_submitted" for m in members.values()):
                            break
                        time.sleep(0.1)
                        members = call("collab_snapshot", request_key=key)["members"]
                    for p in _PROVIDERS:
                        self.assertEqual(members[p].get("execution"), "independent", p)
                        self.assertTrue((root / (p + ".ready")).exists(), p)
                # Only now can the two simulated clients finish.
            finally:
                (root / "release").touch()

            with _server(root, clients) as call:
                cursor, events = 0, []
                while len(events) < 2:
                    notice = call("collab_wait", request_key=key, after=cursor, seconds=20)
                    self.assertTrue(notice["events"], notice.get("error", "missing notification"))
                    self.assertGreater(notice["cursor"], cursor)
                    cursor = notice["cursor"]
                    events.extend(notice["events"])
                self.assertCountEqual([e["provider"] for e in events], _PROVIDERS)
                for event in events:
                    self.assertEqual(set(event), {"seq", "provider", "status"})
                    self.assertEqual(event["status"], "succeeded")
                state = root / "state"
                for p, side in zip(_PROVIDERS, ("left", "right")):
                    result = call("collab_result", provider=p, request_key=members[p]["request_key"])
                    self.assertEqual(result["status"], "succeeded")
                    self.assertTrue(result["local_exit_confirmed"])
                    self.assertEqual(result["task_id"], members[p]["task_id"])
                    self.assertTrue(result["file"]["ok"])
                    self.assertEqual(result["file"]["relative_path"], _PAIR[p + "_path"])
                    self.assertEqual((state / result["file"]["location"]).read_bytes(),
                                     f"{side} = 1\n".encode())
                preview = call("collab_workspace", request_key=key)
                self.assertTrue(preview["ok"])
                folder = state / preview["location"]
                for side in ("left", "right"):
                    filename = f"src/{side}.py"
                    self.assertEqual((folder / filename).read_bytes(), f"{side} = 1\n".encode())
                    self.assertFalse((root / filename).exists())
                replay = call("collab_develop", **_PAIR)
                self.assertTrue(replay["replayed"])
                for p in _PROVIDERS:
                    self.assertEqual(replay["members"][p]["task_id"], members[p]["task_id"])
                    self.assertEqual((root / (p + ".calls")).read_bytes(), b"1")
                self.assertEqual(call("collab_wait", request_key=key, after=cursor, seconds=0)["events"], [])


if __name__ == "__main__":
    unittest.main()
