"""Offline tests for relay.py. No network, no real clients."""
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

# Load relay.py by path: from the repository root, the name "relay" would
# otherwise resolve to this directory as a namespace package.
_spec = importlib.util.spec_from_file_location("relay_cli", Path(__file__).resolve().parent / "relay.py")
relay = importlib.util.module_from_spec(_spec)
sys.modules["relay_cli"] = relay
_spec.loader.exec_module(relay)

ANT = "sk-ant-" + "a" * 40
OAI = "sk-proj-" + "b" * 40
XAI = "xai-" + "c" * 40


def three(backends=("mock", "mock", "mock"), **extra):
    names = ["grok", "chatgpt", "claude"]
    models = {"anthropic": "claude-opus-5-5", "openai": "gpt-6.3-astra", "xai": "grok-4.7"}
    cfg = {"participants": [{"name": n, "backend": b, "model": models.get(b, "")}
                            for n, b in zip(names, backends)]}
    cfg.update(extra)
    return cfg


class ConfigTests(unittest.TestCase):
    def test_defaults(self):
        cfg = relay.load_config(three())
        self.assertEqual(cfg.order, ["grok", "chatgpt", "claude"])
        self.assertEqual(cfg.rounds, 1)
        self.assertEqual(cfg.stop_marker, "[[DONE]]")

    def test_rejects_bad_configs(self):
        bad = [
            {"participants": [{"name": "a", "backend": "mock"}]},
            {"participants": [{"name": "a", "backend": "mock"}, {"name": "a", "backend": "mock"}]},
            {"participants": [{"name": "a", "backend": "web"}, {"name": "b", "backend": "mock"}]},
            {"participants": [{"name": "a", "backend": "openai"}, {"name": "b", "backend": "mock"}]},
            three(order=["grok", "claude"]),
            three(rounds=0),
            three(context="all"),
            three(max_context_chars=10),
        ]
        for data in bad:
            with self.subTest(data=data), self.assertRaises(relay.ConfigError):
                relay.load_config(data)

    def test_rotate_first(self):
        self.assertEqual(relay.rotate(["a", "b", "c"], "b"), ["b", "c", "a"])
        self.assertEqual(relay.rotate(["a", "b", "c"], None), ["a", "b", "c"])
        with self.assertRaises(relay.ConfigError):
            relay.rotate(["a", "b"], "z")


class PromptTests(unittest.TestCase):
    def setUp(self):
        self.cfg = relay.load_config(three())
        self.p = {p.name: p for p in self.cfg.participants}

    def turn(self, n, speaker, text, status="ok"):
        return {"turn": n, "round": 1, "speaker": speaker, "status": status, "output": text}

    def test_first_speaker(self):
        text = relay.build_prompt(self.cfg, self.p["grok"], "算 13,21,8,5 的中位数", [])
        self.assertIn("算 13,21,8,5 的中位数", text)
        self.assertIn("第一位", text)
        self.assertIn("chatgpt、claude", text)
        self.assertIn("[[DONE]]", text)

    def test_previous_output_is_passed_on(self):
        turns = [self.turn(1, "grok", "GROK-SAYS-10.5"), self.turn(2, "chatgpt", "", status="failed")]
        text = relay.build_prompt(self.cfg, self.p["claude"], "task", turns)
        self.assertIn("GROK-SAYS-10.5", text)
        self.assertIn("[第 1 轮 · grok]", text)

    def test_context_last_only(self):
        cfg = relay.load_config(three(context="last"))
        turns = [self.turn(1, "grok", "OLD"), self.turn(2, "chatgpt", "NEW")]
        text = relay.build_prompt(cfg, self.p["claude"], "task", turns)
        self.assertIn("NEW", text)
        self.assertNotIn("OLD", text)

    def test_budget_keeps_newest(self):
        cfg = relay.load_config(three(max_context_chars=2000))
        turns = [self.turn(i, "grok", f"T{i}-" + "x" * 900) for i in range(1, 6)]
        text = relay.build_prompt(cfg, self.p["claude"], "task", turns)
        self.assertIn("T5-", text)
        self.assertNotIn("T1-", text)
        self.assertIn("省略", text)

    def test_english(self):
        cfg = relay.load_config(three(language="en"))
        self.assertIn("You speak first", relay.build_prompt(cfg, self.p["grok"], "t", []))

    def test_stop_marker_only_on_last_line(self):
        self.assertTrue(relay.has_stop_marker("done\n[[DONE]]\n", "[[DONE]]"))
        self.assertFalse(relay.has_stop_marker("I will write [[DONE]] later", "[[DONE]]"))


class RelayLoopTests(unittest.TestCase):
    def test_rounds_and_order(self):
        cfg = relay.load_config(three(rounds=2))
        result = relay.Relay(cfg).run("t", first="claude")
        self.assertEqual([t["speaker"] for t in result["turns"]],
                         ["claude", "grok", "chatgpt", "claude", "grok", "chatgpt"])
        self.assertEqual(result["stopped"], "rounds_complete")

    def test_each_speaker_sees_previous_output(self):
        cfg = relay.load_config(three(("xai", "openai", "anthropic"), rounds=1))
        seen = []

        def fake(p, prompt):
            seen.append((p.name, prompt))
            return {"status": "ok", "output": f"ANSWER-FROM-{p.name}"}

        relay.Relay(cfg, http=fake).run("task")
        self.assertNotIn("ANSWER-FROM", seen[0][1])
        self.assertIn("ANSWER-FROM-grok", seen[1][1])
        self.assertIn("ANSWER-FROM-chatgpt", seen[2][1])
        self.assertIn("ANSWER-FROM-grok", seen[2][1])

    def test_stop_marker_ends_early(self):
        data = three(rounds=3)
        data["participants"][1]["mock_replies"] = ["all good\n[[DONE]]"]
        result = relay.Relay(relay.load_config(data)).run("t")
        self.assertEqual(len(result["turns"]), 2)
        self.assertEqual(result["stopped"], "stop_marker_from_chatgpt")

    def test_uncertain_stops_without_retry(self):
        cfg = relay.load_config(three(("xai", "openai", "anthropic"), rounds=2))
        calls = []

        def fake(p, prompt):
            calls.append(p.name)
            return {"status": "uncertain", "error": "network_error"} if p.name == "chatgpt" else {"status": "ok", "output": "x"}

        result = relay.Relay(cfg, http=fake).run("t")
        self.assertEqual(calls, ["grok", "chatgpt"])
        self.assertEqual(result["stopped"], "chatgpt_uncertain")

    def test_step_confirmation_can_stop(self):
        cfg = relay.load_config(three())
        result = relay.Relay(cfg, confirm=lambda name, n: n < 2).run("t")
        self.assertEqual(len(result["turns"]), 1)
        self.assertEqual(result["stopped"], "stopped_by_user")

    def test_keys_are_redacted_from_records(self):
        cfg = relay.load_config(three(("anthropic", "mock", "mock")))
        logged = []
        relay.Relay(cfg, keys={"anthropic": ANT}, log=logged.append,
                    http=lambda p, prompt: {"status": "ok", "output": "leak " + ANT}).run("t")
        self.assertNotIn(ANT, json.dumps(logged))
        self.assertIn("[REDACTED]", logged[0]["output"])


class KeyTests(unittest.TestCase):
    def cfg(self):
        return relay.load_config(three(("anthropic", "openai", "xai")))

    def test_reads_dedicated_env_only(self):
        env = {"RELAY_ANTHROPIC_KEY": ANT, "RELAY_OPENAI_KEY": OAI, "RELAY_XAI_KEY": XAI,
               "ANTHROPIC_API_KEY": "sk-ant-should-not-be-used-" + "z" * 20}
        keys = relay.collect_keys(self.cfg(), False, environ=env)
        self.assertEqual(keys, {"anthropic": ANT, "openai": OAI, "xai": XAI})

    def test_rejects_missing_swapped_or_duplicate(self):
        cases = [
            {"RELAY_ANTHROPIC_KEY": ANT, "RELAY_OPENAI_KEY": OAI},
            {"RELAY_ANTHROPIC_KEY": ANT, "RELAY_OPENAI_KEY": ANT, "RELAY_XAI_KEY": XAI},
            {"RELAY_ANTHROPIC_KEY": XAI, "RELAY_OPENAI_KEY": OAI, "RELAY_XAI_KEY": ANT},
        ]
        for env in cases:
            with self.subTest(env=list(env)), self.assertRaises(relay.ConfigError):
                relay.collect_keys(self.cfg(), False, environ=env)

    def test_no_keys_needed_for_cli(self):
        cfg = relay.load_config(three(("grok-cli", "codex-cli", "claude-cli")))
        self.assertEqual(relay.collect_keys(cfg, False, environ={}), {})


class ParseTests(unittest.TestCase):
    def test_anthropic(self):
        ok = relay.parse_anthropic({"content": [{"type": "text", "text": "hi"}], "stop_reason": "end_turn",
                                    "model": "claude-opus-5-5", "usage": {"input_tokens": 3, "output_tokens": 1}})
        self.assertEqual((ok["status"], ok["output"]), ("ok", "hi"))
        self.assertEqual(relay.parse_anthropic({"content": [], "stop_reason": "max_tokens"})["status"], "truncated")
        self.assertEqual(relay.parse_anthropic({"content": [], "stop_reason": "refusal"})["status"], "refused")
        self.assertEqual(relay.parse_anthropic({"_http_error": 401})["error"], "http_401")

    def test_responses(self):
        msg = {"type": "message", "content": [{"type": "output_text", "text": "a"}, {"type": "output_text", "text": "b"}]}
        ok = relay.parse_responses({"status": "completed", "output": [{"type": "reasoning"}, msg]})
        self.assertEqual((ok["status"], ok["output"]), ("ok", "ab"))
        cut = relay.parse_responses({"status": "incomplete", "output": [msg],
                                     "incomplete_details": {"reason": "max_output_tokens"}})
        self.assertEqual((cut["status"], cut["reason"]), ("truncated", "max_output_tokens"))
        ref = relay.parse_responses({"status": "completed",
                                     "output": [{"type": "message", "content": [{"type": "refusal", "refusal": "no"}]}]})
        self.assertEqual(ref["status"], "refused")


class HttpTests(unittest.TestCase):
    def opener(self, exc):
        o = mock.Mock()
        o.open.side_effect = exc
        return mock.patch.object(relay.urllib.request, "build_opener", return_value=o)

    def test_timeout_and_5xx_are_uncertain(self):
        for exc in (TimeoutError(), urllib.error.HTTPError("u", 503, "x", {}, None)):
            with self.subTest(exc=exc), self.opener(exc), self.assertRaises(relay.Uncertain):
                relay.post_json("https://example.invalid", {}, {}, 5)

    def test_4xx_is_a_plain_failure(self):
        with self.opener(urllib.error.HTTPError("u", 400, "x", {}, None)):
            data, _ = relay.post_json("https://example.invalid", {}, {}, 5)
        self.assertEqual(relay.parse_responses(data)["error"], "http_400")


class CliTests(unittest.TestCase):
    def test_environment_drops_api_keys(self):
        env = relay.cli_environment({"PATH": "/bin", "HOME": "/h", "ANTHROPIC_API_KEY": "x",
                                     "OPENAI_API_KEY": "y", "CODEX_API_KEY": "z", "XAI_API_KEY": "w",
                                     "ANTHROPIC_AUTH_TOKEN": "t", "CLAUDE_CODE_OAUTH_TOKEN": "o",
                                     "RELAY_OPENAI_KEY": OAI, "HTTPS_PROXY": "http://p"})
        self.assertEqual(env, {"PATH": "/bin", "HOME": "/h", "HTTPS_PROXY": "http://p"})

    def test_commands(self):
        P = relay.Participant
        argv, stdin = relay.cli_command(P("c", "claude-cli", "opus"), Path("p"), Path("o"), "claude")
        self.assertTrue(stdin)
        self.assertEqual(argv[:4], ["claude", "-p", "--output-format", "json"])
        self.assertIn("--setting-sources", argv)
        argv, stdin = relay.cli_command(P("g", "codex-cli"), Path("p"), Path("o"), "codex")
        self.assertEqual(argv[:2], ["codex", "exec"])
        self.assertEqual(argv[-1], "-")
        self.assertIn("read-only", argv)
        argv, stdin = relay.cli_command(P("x", "grok-cli", "grok-4.7"), Path("p"), Path("o"), "grok")
        self.assertFalse(stdin)
        self.assertIn("--prompt-file", argv)

    def fake_runner(self, auth, answer, rc=0):
        calls = []

        def run(argv, **kw):
            calls.append((argv, kw))
            if argv[1:3] in (["auth", "status"], ["login", "status"]):
                return subprocess.CompletedProcess(argv, 0, auth, "")
            if argv[1] == "exec":
                out = argv[argv.index("--output-last-message") + 1]
                Path(out).write_text(answer, encoding="utf-8")
                return subprocess.CompletedProcess(argv, rc, "progress", "secret stderr")
            return subprocess.CompletedProcess(argv, rc, answer, "secret stderr")
        return run, calls

    def cfg(self, backend):
        data = three()
        data["participants"][2] = {"name": "claude", "backend": backend, "cli": "/opt/" + backend}
        return relay.load_config(data)

    def test_claude_cli_needs_subscription_login(self):
        api_login = json.dumps({"loggedIn": True, "authMethod": "api_key", "apiProvider": "firstParty"})
        run, calls = self.fake_runner(api_login, "{}")
        r = relay.Relay(self.cfg("claude-cli"), runner=run, environ={"PATH": "/bin"}).run("t", first="claude")
        self.assertEqual(r["turns"][0]["error"], "claude_subscription_login_not_confirmed")
        self.assertEqual(len(calls), 1)  # task never sent

    def test_claude_cli_ok(self):
        sub = json.dumps({"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty",
                          "subscriptionType": "max"})
        run, calls = self.fake_runner(sub, json.dumps({"result": "claude answer", "is_error": False}))
        cfg = self.cfg("claude-cli")
        r = relay.Relay(cfg, runner=run, environ={"PATH": "/bin", "ANTHROPIC_API_KEY": "x"}).run("t", first="claude")
        self.assertEqual(r["turns"][0]["output"], "claude answer")
        self.assertNotIn("ANTHROPIC_API_KEY", calls[1][1]["env"])
        # The login check runs once per executable, not every turn.
        relay_obj = relay.Relay(relay.load_config({**three(rounds=2), "participants": [
            {"name": "a", "backend": "claude-cli", "cli": "/opt/c"}, {"name": "b", "backend": "mock"}]}),
            runner=run, environ={})
        before = len(calls)
        relay_obj.run("t")
        auth_calls = [c for c in calls[before:] if c[0][1:3] == ["auth", "status"]]
        self.assertEqual(len(auth_calls), 1)

    def test_codex_reads_last_message_and_refuses_api_key_login(self):
        run, _ = self.fake_runner("Logged in using ChatGPT", "codex answer")
        r = relay.Relay(self.cfg("codex-cli"), runner=run, environ={}).run("t", first="claude")
        self.assertEqual(r["turns"][0]["output"], "codex answer")
        run, _ = self.fake_runner("Logged in using an API key - sk-***", "x")
        r = relay.Relay(self.cfg("codex-cli"), runner=run, environ={}).run("t", first="claude")
        self.assertEqual(r["turns"][0]["error"], "codex_chatgpt_login_not_confirmed")

    def test_failure_hides_stderr_and_timeout_is_uncertain(self):
        run, _ = self.fake_runner("", "partial", rc=3)
        r = relay.Relay(self.cfg("grok-cli"), runner=run, environ={}).run("t", first="claude")
        self.assertEqual(r["turns"][0]["error"], "client_exit_3")
        self.assertNotIn("secret stderr", json.dumps(r))

        def slow(argv, **kw):
            raise subprocess.TimeoutExpired(argv, 1)
        r = relay.Relay(self.cfg("grok-cli"), runner=slow, environ={}).run("t", first="claude")
        self.assertEqual(r["turns"][0]["status"], "uncertain")


class MainTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.root = Path(self.dir.name)

    def tearDown(self):
        self.dir.cleanup()

    def write(self, data):
        path = self.root / "relay.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        return str(path)

    def test_plan_sends_nothing(self):
        out = io.StringIO()
        with mock.patch("sys.stdout", out):
            code = relay.main(["--config", self.write(three(("xai", "openai", "anthropic"))), "--plan",
                               "--first", "chatgpt"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue())["order"], ["chatgpt", "claude", "grok"])

    def test_paid_needs_confirmation(self):
        err = io.StringIO()
        with mock.patch("sys.stderr", err):
            code = relay.main(["--config", self.write(three(("xai", "mock", "mock"))), "--task", "t"])
        self.assertEqual(code, 2)
        self.assertIn("--confirm-paid", err.getvalue())

    def test_end_to_end_mock_writes_private_logs(self):
        data = three(rounds=2)
        data["participants"][2]["mock_replies"] = ["first", "final\n[[DONE]]"]
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
            code = relay.main(["--config", self.write(data), "--task", "接力测试",
                               "--log-dir", str(self.root / "runs")])
        self.assertEqual(code, 0)
        summary = json.loads(out.getvalue())
        self.assertEqual(summary["turns"], 6)
        self.assertEqual(summary["stopped"], "stop_marker_from_claude")
        lines = [json.loads(x) for x in Path(summary["log"]).read_text(encoding="utf-8").splitlines()]
        self.assertEqual(lines[0]["type"], "start")
        self.assertEqual(lines[-1]["type"], "end")
        self.assertIn("接力测试", Path(summary["transcript"]).read_text(encoding="utf-8"))
        if os.name == "posix":
            self.assertEqual(os.stat(summary["log"]).st_mode & 0o777, 0o600)


if __name__ == "__main__":
    unittest.main()
