import io
import contextlib
import http.client
import json
import os
import threading
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import unittest
import urllib.error
from unittest import mock

import collaborate as mod

class APITests(unittest.TestCase):
    def test_library_rejects_invalid_inputs_before_network(self):
        with mock.patch.object(mod, "request_json") as send:
            for prompt, model, timeout in (("  ", "model", 1), (None, "model", 1),
                    ("\ud800", "model", 1), ("a" * (mod.MAX_TASK_CHARS + 1), "model", 1),
                    ("contains synthetic-key", "model", 1), ("test", "synthetic-key", 1),
                    ("test", "model", None), ("test", "model", True), ("test", "model", 301)):
                result = mod.run_provider("claude", prompt, model, "synthetic-key", timeout, 1)
                self.assertEqual(result["status"], "not_submitted")
            send.assert_not_called()

    def test_library_never_returns_a_reflected_key(self):
        key = "synthetic-private"
        response = {"id": key, "stop_reason": "end_turn", "content": [{"type": "text", "text": key}]}
        with mock.patch.object(mod, "request_json", return_value=(response, key)):
            result = mod.run_provider("claude", "task", "model", key, 2, 8)
        self.assertNotIn(key, repr(result))
        self.assertIn("[REDACTED]", result["output"])

    def test_nul_in_task_is_rejected_by_reader_and_direct_callers(self):
        with mock.patch.object(mod.Path, "open", return_value=io.BytesIO("task".encode("utf-16le"))), \
             self.assertRaises(ValueError):
            mod.read_task("ignored", False)
        with mock.patch.object(mod, "_request_provider") as send:
            for provider in ("claude", "grok"):
                self.assertEqual(mod.run_provider(provider, "text\x00more", "model", "fake-key", 5, 10),
                                 {"status": "not_submitted", "reason": "invalid_task"})
            send.assert_not_called()

    def test_library_invalid_limit_never_contacts_a_provider(self):
        with mock.patch.object(mod, "request_json") as send:
            for provider in ("claude", "grok"):
                for limit in (0, 16001, True, 1.5, "10", None):
                    result = mod.run_provider(provider, "test", "model", "key", 1, limit)
                    self.assertEqual(result, {"status": "not_submitted", "reason": "invalid_token_limit"})
            send.assert_not_called()

    def run_response(self, provider, response):
        with mock.patch.object(mod, "request_json", return_value=response):
            return mod.run_provider(provider, "test", "valid-model", "key", 1, 10)

    def test_claude_truncated_preserves_text_id_and_usage(self):
        result = self.run_response("claude", ({"id": "msg_1", "stop_reason": "max_tokens", "content": [{"type": "text", "text": "partial"}], "usage": {"input_tokens": 5, "output_tokens": 10, "unknown": "secret"}}, "req_1"))
        self.assertEqual((result["status"], result["output"], result["response_id"], result["request_id"]), ("truncated", "partial", "msg_1", "req_1"))
        self.assertEqual(result["usage"], {"input_tokens": 5, "output_tokens": 10})
        self.assertNotIn("diagnostic", result)

    def test_claude_max_tokens_without_visible_text_keeps_only_usage_and_metadata(self):
        response = {"id": "msg_1", "stop_reason": "max_tokens",
                    "content": [{"type": "thinking", "thinking": "private"},
                                {"type": "text", "text": "  "}],
                    "usage": {"output_tokens": 512,
                              "output_tokens_details": {"thinking_tokens": 512, "private": 20}}}
        with mock.patch.object(mod, "request_json", return_value=(response, "req_1")) as request:
            result = mod.run_provider("claude", "task", "model", "fake-key", 5, 512)
        request.assert_called_once()
        self.assertEqual((result["status"], result["reason"]), ("truncated", "max_tokens"))
        self.assertEqual(result["diagnostic"], "token_limit_reached_before_text")
        self.assertEqual(result["retry"], "not_attempted")
        self.assertEqual((result["request_id"], result["response_id"]), ("req_1", "msg_1"))
        self.assertEqual(result["usage"], {"output_tokens": 512, "output_tokens_details": {"thinking_tokens": 512}})
        self.assertNotIn("output", result)
        self.assertNotIn("private", json.dumps(result))

    def test_thinking_tokens_only_preserve_bounded_output_detail_integers(self):
        for value in (True, -1, 1.5, 2**63, "private", {}, None):
            with self.subTest(value=value):
                self.assertIsNone(mod.sanitized_usage({"output_tokens_details": {"thinking_tokens": value}}))
        self.assertIsNone(mod.sanitized_usage({"thinking_tokens": 2, "input_tokens_details": {"thinking_tokens": 1}}))
        usage = {"output_tokens_details": {"thinking_tokens": 0, "text_tokens": 12}}
        self.assertEqual(mod.sanitized_usage(usage), usage)
        result = self.run_response("claude", {"stop_reason": "max_tokens", "content": []})
        self.assertIsNone(result["usage"])
        self.assertEqual(result["diagnostic"], "token_limit_reached_before_text")

    def test_claude_refusal_and_missing_status(self):
        result = self.run_response("claude", {"stop_reason": "refusal", "content": [{"type": "text", "text": "cannot"}]})
        self.assertEqual((result["status"], result["output"]), ("refused", "cannot"))
        self.assertEqual(self.run_response("claude", {"content": []})["status"], "invalid_response")

    def test_grok_truncated_usage_and_refusal(self):
        response = {"id": "resp_1", "status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}, "output": [{"type": "message", "content": [{"type": "output_text", "text": "partial"}]}], "usage": {"output_tokens_details": {"reasoning_tokens": 9, "private": 77}, "cost_in_usd_ticks": 12}}
        result = self.run_response("grok", response)
        self.assertEqual((result["status"], result["output"]), ("truncated", "partial"))
        self.assertEqual(result["usage"], {"output_tokens_details": {"reasoning_tokens": 9}, "cost_in_usd_ticks": 12})
        response["status"] = "completed"
        response["output"][0]["content"] = [{"type": "refusal", "refusal": "no"}]
        self.assertEqual(self.run_response("grok", response)["status"], "refused")

    def test_grok_completed_requires_consistent_message_and_response_status(self):
        message = {"type": "message", "content": [{"type": "output_text", "text": "partial"}]}
        response = {"status": "completed", "output": [message]}
        for body in (response, {**response, "output": [{**message, "status": "completed"}],
                                "error": None, "incomplete_details": None}):
            self.assertEqual(mod.parse_response("grok", body), "partial")
        for body in ({**response, "output": [{**message, "status": "incomplete"}]},
                     {**response, "output": [message, {"type": "message", "status": "in_progress"}]},
                     {**response, "incomplete_details": {"reason": "max_output_tokens"}},
                     {**response, "error": {"message": "private"}}):
            with self.subTest(body=body):
                self.assertEqual(mod.classify_response("grok", body),
                                 {"status": "invalid_response", "reason": "conflicting_status", "output": "partial"})
                with self.assertRaises(ValueError):
                    mod.parse_response("grok", body)

    def test_malformed_text_keeps_only_usable_partial_reply(self):
        for provider, kind in (("claude", "text"), ("grok", "output_text")):
            for bad in (None, {}, {"type": kind}, {"type": kind, "text": 123}, {"type": kind, "text": " "},
                        {"type": "input_text", "text": "private"}, {"type": kind, "role": "user", "text": "private"},
                        {"type": kind, "text": "\ud800"}, {"type": kind, "text": "bad\x00text"}):
                parts = [dict(type=kind, text="first"), bad, dict(type=kind, text="last")]
                if provider == "claude":
                    body = dict(stop_reason="end_turn", role="assistant", content=parts)
                else:
                    body = dict(status="completed", output=[dict(type="message", role="assistant", content=parts)])
                with self.subTest(provider=provider, bad=bad):
                    result = mod.classify_response(provider, body)
                    self.assertEqual((result["status"], result["output"]), ("invalid_response", "first\nlast"))
                    with self.assertRaises(ValueError):
                        mod.parse_response(provider, body)

    def test_non_assistant_messages_never_expose_input_or_count_as_success(self):
        good = dict(type="message", role="assistant", content=[dict(type="output_text", text="usable")])
        for role in ("user", "system", "tool", None, ["assistant"]):
            message = dict(type="message", role=role, content=[
                dict(type="output_text", text="private"), dict(type="refusal", refusal="private")])
            for provider, body, expected in (
                    ("claude", dict(stop_reason="end_turn", role=role, content=[dict(type="text", text="private")]), None),
                    ("grok", dict(status="completed", output=[message]), None),
                    ("grok", dict(status="completed", output=[message, good]), "usable")):
                with self.subTest(provider=provider, role=role, mixed=bool(expected)):
                    result = mod.classify_response(provider, body)
                    self.assertEqual((result["status"], result.get("output")), ("invalid_response", expected))
                    self.assertNotIn("private", repr(result))

    def test_valid_non_text_blocks_and_legacy_omitted_role(self):
        for role in ({}, {"role": "assistant"}):
            claude = dict(stop_reason="end_turn", content=[
                dict(type="thinking", thinking="private"), dict(type="text", text="answer")], **role)
            message = dict(type="message", content=[dict(type="output_text", text="answer")], **role)
            grok = dict(status="completed", output=[dict(type="reasoning", summary=[]), message])
            self.assertEqual(mod.parse_response("claude", claude), "answer")
            self.assertEqual(mod.parse_response("grok", grok), "answer")
            for bad in (None, dict(type="message"), dict(type="message", content="private"),
                        dict(type="output_text", text="misplaced"),
                        dict(type="message", content=[dict(type="refusal", refusal=123)])):
                result = mod.classify_response("grok", dict(status="completed", output=[message, bad]))
                self.assertEqual((result["status"], result["output"]), ("invalid_response", "answer"))
        refusal = dict(type="message", role="assistant", content=[dict(type="refusal")])
        self.assertEqual(mod.classify_response("grok", dict(status="completed", output=[refusal]))["status"], "refused")
        self.assertEqual(mod.classify_response("claude", dict(stop_reason="refusal", content=[]))["status"], "refused")

    def test_incomplete_grok_message_cannot_produce_success_exit_code(self):
        env = {"CLAUDE_MODEL": "model-a", "GROK_MODEL": "model-b",
               "COLLAB_ANTHROPIC_KEY": "fake-key-a", "COLLAB_XAI_KEY": "fake-key-b"}
        def reply(url, *_):
            if "anthropic" in url:
                return {"stop_reason": "end_turn", "content": [{"type": "text", "text": "ok"}]}
            return {"status": "completed", "output": [{"type": "message", "status": "incomplete",
                    "content": [{"type": "output_text", "text": "partial"}]}]}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(mod.sys, "stdin", io.StringIO("test")), \
             mock.patch.object(mod, "request_json", side_effect=reply) as send, contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(mod.main(["--confirm-paid", "--stdin-utf8"]), 1)
        providers = json.loads(out.getvalue())["providers"]
        self.assertEqual(providers["claude"]["status"], "complete_unreviewed")
        self.assertEqual(providers["grok"]["status"], "invalid_response")
        self.assertEqual(providers["grok"]["output"], "partial")
        self.assertEqual(send.call_count, 2)

    def test_failure_does_not_reveal_error_body(self):
        error = urllib.error.HTTPError("https://example.invalid", 504, "do not expose", {"x-request-id": "req-42"}, io.BytesIO(b"secret error body"))
        with mock.patch.object(mod, "request_json", side_effect=error):
            result = mod.run_provider("grok", "test", "model", "key", 1, 10)
        self.assertEqual((result["status"], result["request_id"]), ("submission_uncertain", "req-42"))
        self.assertNotIn("secret", str(result))
        error.code = 400
        error.headers = {"request-id": "bad header with whitespace"}
        with mock.patch.object(mod, "request_json", side_effect=error):
            result = mod.run_provider("grok", "test", "model", "key", 1, 10)
        self.assertEqual(result["status"], "failed")
        self.assertIsNone(result["request_id"])

    def test_real_request_json_and_invalid_json_keep_request_id(self):
        class Response:
            headers = {"request-id": "req_1"}
            def __init__(self, body): self.body = body
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def read(self, size): return self.body[:size]
        opener = mock.Mock()
        opener.open.return_value = Response(b'{"id":"msg_1"}')
        with mock.patch.object(mod.urllib.request, "build_opener", return_value=opener) as build:
            self.assertEqual(mod.request_json("https://example.invalid", {}, {}, 1), ({"id": "msg_1"}, "req_1"))
            build.assert_called_once_with(mod.NoRedirect)
            for raw in (b"not-json-secret", b'{"status":"failed","status":"completed"}',
                        b'{"usage":{"count":1,"count":2}}', b'{"status":NaN}'):
                opener.open.return_value = Response(raw)
                with self.assertRaises(mod.InvalidProviderResponse) as raised:
                    mod.request_json("https://example.invalid", {}, {}, 1)
                self.assertEqual((raised.exception.reason, raised.exception.request_id), ("invalid_json", "req_1"))
            # A deeply nested array is legal JSON. Depending on available
            # stack space, decoding can either finish or raise RecursionError.
            # Both paths must reject the response and retain its request ID.
            opener.open.return_value = Response(b'[' * 5000 + b']' * 5000)
            for mode in ("native", "decoded_array", "decoder_limit"):
                with self.subTest(mode=mode), contextlib.ExitStack() as stack:
                    if mode == "decoded_array":
                        stack.enter_context(mock.patch.object(mod.json, "loads", return_value=[[]]))
                    elif mode == "decoder_limit":
                        stack.enter_context(mock.patch.object(mod.json, "loads", side_effect=RecursionError))
                    opener.open.reset_mock()
                    result = mod.run_provider("grok", "test", "model", "synthetic", 1, 10)
                    self.assertEqual((result["status"], result["request_id"]), ("invalid_response", "req_1"))
                    self.assertNotIn("output", result)
                    opener.open.assert_called_once()

    def test_body_timeout_retains_request_id_without_retry(self):
        opener = mock.MagicMock()
        response = opener.open.return_value.__enter__.return_value
        response.headers = {"x-request-id": "req_2"}
        response.read.side_effect = TimeoutError("private text")
        with mock.patch.object(mod.urllib.request, "build_opener", return_value=opener):
            result = mod.run_provider("grok", "test", "model", "synthetic", 1, 10)
        self.assertEqual(result, {"status": "submission_uncertain", "reason": "transport_error",
                                  "request_id": "req_2", "retry": "not_attempted"})
        opener.open.assert_called_once()

    def test_short_http_body_is_uncertain_even_if_received_json_is_valid(self):
        body = b'{"stop_reason":"end_turn","content":[{"type":"text","text":"ok"}]}'
        for raw, length, status in ((body, len(body), "complete_unreviewed"),
                                    (body, len(body) + 30, "submission_uncertain"),
                                    (body[:-5], len(body), "submission_uncertain")):
            with self.subTest(size=len(raw), declared=length), mock.patch.object(mod.urllib.request, "build_opener") as build:
                sock = mock.Mock()
                sock.makefile.return_value = io.BytesIO(
                    b"HTTP/1.1 200 OK\r\nrequest-id: req_3\r\nContent-Length: %d\r\n\r\n" % length + raw)
                response = http.client.HTTPResponse(sock)
                response.begin()
                build.return_value.open.return_value = response
                result = mod.run_provider("claude", "test", "model", "synthetic", 1, 10)
                self.assertEqual((result["status"], result["request_id"]), (status, "req_3"))
                if status == "submission_uncertain":
                    self.assertEqual(result["reason"], "transport_error")
                    self.assertEqual(result["retry"], "not_attempted")
                    self.assertNotIn("output", result)
                build.return_value.open.assert_called_once()

    def test_usage_allowlist_and_strict_compatibility(self):
        self.assertIsNone(mod.sanitized_usage({"input_tokens": True, "output_tokens": -1, "arbitrary": 4}))
        self.assertEqual(mod.parse_response("claude", {"stop_reason": "end_turn", "content": [{"type": "text", "text": "ok"}]}), "ok")
        with self.assertRaises(ValueError):
            mod.parse_response("claude", {"stop_reason": "max_tokens", "content": [{"type": "text", "text": "partial"}]})

    def test_no_confirmation_does_not_read_stdin(self):
        class NoRead(io.StringIO):
            def read(self, *args): raise AssertionError("stdin was read")
            def readline(self, *args): raise AssertionError("stdin was read")
        with mock.patch.object(mod.sys, "stdin", NoRead("unused")), \
             mock.patch.object(mod, "request_json") as request, \
             contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(mod.main([]), 2)
        request.assert_not_called()
        help_text = " ".join(err.getvalue().split())
        self.assertIn("Claude output limit including thinking (1-16000, default 4096)", help_text)
        self.assertIn("Grok visible output limit (1-16000, default 512)", help_text)
        self.assertIn("may cost more", help_text)

    def test_python_310_stops_before_task_credentials_and_network(self):
        with mock.patch.object(mod.sys, "version_info", (3, 10, 19)), \
             mock.patch.object(mod, "read_task") as read, mock.patch.object(mod, "ask_keys") as ask, \
             mock.patch.object(mod, "request_json") as request, contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(mod.main(["--confirm-paid", "--ask-keys"]), 2)
            result = mod.run_provider("claude", "task", "model", "fake-key", 5, 512)
        self.assertIn("Python 3.11", err.getvalue())
        self.assertEqual(result, {"status": "not_submitted", "reason": "unsupported_python_version"})
        read.assert_not_called()
        ask.assert_not_called()
        request.assert_not_called()

    def test_too_long_task_never_reaches_network(self):
        task = "a" * (mod.MAX_TASK_CHARS + 1)
        with mock.patch.object(mod.sys, "stdin", io.StringIO(task)), \
             mock.patch.object(mod, "request_json") as request, \
             contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(mod.main(["--confirm-paid", "--stdin-utf8"]), 2)
        request.assert_not_called()

    def test_invalid_json_reports_request_id_without_body(self):
        err = mod.InvalidProviderResponse("invalid_json", "req_1")
        with mock.patch.object(mod, "request_json", side_effect=err) as request:
            result = mod.run_provider("claude", "task", "model", "fake-key", 5, 20)
        request.assert_called_once()
        self.assertEqual(result["status"], "invalid_response")
        self.assertEqual(result["request_id"], "req_1")
        self.assertNotIn("fake-key", json.dumps(result))

    def test_actual_http_307_never_forwards_header(self):
        # This tests a local fake server only; nothing leaves loopback.
        events = []
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                events.append((self.path, self.headers.get("Authorization")))
                self.rfile.read(int(self.headers.get("Content-Length", "0")))
                if self.path == "/source":
                    self.send_response(307)
                    self.send_header("Location", "http://127.0.0.1:%s/sink" % self.server.server_port)
                    self.end_headers()
                else:
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b"{}")
            def log_message(self, *args): pass
        try:
            server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        except OSError as exc:
            self.skipTest("Loopback unavailable: " + type(exc).__name__)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with mock.patch.object(mod.urllib.request, "getproxies", return_value={}):
                with self.assertRaises(urllib.error.HTTPError) as raised:
                    mod.request_json("http://127.0.0.1:%s/source" % server.server_port,
                                     {"Authorization": "Bearer fake-test-only"}, {"task": "synthetic"}, 3)
            self.assertEqual(raised.exception.code, 307)
            self.assertEqual(events, [("/source", "Bearer fake-test-only")])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)

    def test_utf8_task_file_main_sends_same_task_to_both_mocks(self):
        expected = "中文任务\n第二行 🧪\n"
        env = {"COLLAB_ANTHROPIC_KEY": "fake-a", "COLLAB_XAI_KEY": "fake-b",
               "CLAUDE_MODEL": "mock-model", "GROK_MODEL": "mock-model"}
        received = []
        def fake_request(url, headers, payload, timeout):
            received.append(payload.get("messages", payload.get("input"))[0]["content"])
            if "anthropic" in url:
                return {"stop_reason": "end_turn", "content": [{"type": "text", "text": "ok"}]}
            return {"status": "completed", "output": [{"type": "message", "content": [{"type": "output_text", "text": "ok"}]}]}
        with tempfile.TemporaryDirectory() as tmp:
            task_file = os.path.join(tmp, "task.txt")
            with open(task_file, "wb") as handle:
                handle.write(expected.encode("utf-8-sig"))
            output = io.StringIO()
            with mock.patch.dict(os.environ, env, clear=True), \
                 mock.patch.object(mod, "request_json", side_effect=fake_request), \
                 contextlib.redirect_stdout(output):
                code = mod.main(["--confirm-paid", "--task-file", task_file])
        self.assertEqual(code, 0)
        self.assertEqual(received, [expected, expected])
        self.assertTrue(all(x["status"] == "complete_unreviewed" for x in json.loads(output.getvalue())["providers"].values()))

    def test_cli_default_shared_and_provider_token_limits_reach_request_payloads(self):
        env = {"COLLAB_ANTHROPIC_KEY": "fake-a", "COLLAB_XAI_KEY": "fake-b",
               "CLAUDE_MODEL": "mock-model", "GROK_MODEL": "mock-model"}
        def fake_request(url, headers, payload, timeout):
            if "anthropic" in url:
                return {"stop_reason": "end_turn", "content": [{"type": "text", "text": "ok"}]}
            return {"status": "completed", "output": [{"type": "message", "content": [{"type": "output_text", "text": "ok"}]}]}
        for flags, claude, grok in (([], 4096, 512),
                                    (["--max-tokens", "1"], 1, 1),
                                    (["--max-tokens", "1000"], 1000, 1000),
                                    (["--max-tokens", "16000"], 16000, 16000),
                                    (["--claude-max-tokens", "1"], 1, 512),
                                    (["--claude-max-tokens", "16000"], 16000, 512),
                                    (["--grok-max-tokens", "1"], 4096, 1),
                                    (["--grok-max-tokens", "16000"], 4096, 16000),
                                    (["--claude-max-tokens", "2000", "--grok-max-tokens", "300"], 2000, 300)):
            with self.subTest(flags=flags), mock.patch.dict(os.environ, env, clear=True), \
                 mock.patch.object(mod.sys, "stdin", io.StringIO("example")), \
                 mock.patch.object(mod, "request_json", side_effect=fake_request) as request, \
                 contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(mod.main(["--confirm-paid", "--stdin-utf8", *flags]), 0)
                self.assertEqual(request.call_count, 2)
                payloads = {call.args[0]: call.args[2] for call in request.call_args_list}
                self.assertEqual(payloads["https://api.anthropic.com/v1/messages"]["max_tokens"], claude)
                self.assertEqual(payloads["https://api.x.ai/v1/responses"]["max_output_tokens"], grok)

    def test_invalid_timeout_and_token_limits_never_read_or_submit(self):
        class NoRead(io.StringIO):
            def read(self, *args): raise AssertionError("stdin was read")
            def readline(self, *args): raise AssertionError("stdin was read")
        cases = [["--timeout", "0"], ["--timeout", "301"]]
        for flag in ("--max-tokens", "--claude-max-tokens", "--grok-max-tokens"):
            cases.extend([[flag, "0"], [flag, "16001"]])
        cases.extend([["--max-tokens", "100", "--claude-max-tokens", "200"],
                      ["--grok-max-tokens", "300", "--max-tokens", "400"]])
        for flags in cases:
            with self.subTest(flags=flags), \
                 mock.patch.object(mod.sys, "stdin", NoRead("unused")), \
                 mock.patch.object(mod, "request_json") as request, \
                 contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(mod.main(["--confirm-paid", *flags]), 2)
                request.assert_not_called()

    def test_oversized_response_preserves_request_id_without_body(self):
        class Response:
            headers = {"request-id": "req_test"}
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def read(self, size): return b"x" * size
        opener = mock.Mock()
        opener.open.return_value = Response()
        with mock.patch.object(mod.urllib.request, "build_opener", return_value=opener):
            with self.assertRaises(mod.InvalidProviderResponse) as raised:
                mod.request_json("https://example.invalid", {}, {}, 1)
        self.assertEqual((raised.exception.reason, raised.exception.request_id), ("response_too_large", "req_test"))
        with mock.patch.object(mod, "request_json", side_effect=raised.exception):
            result = mod.run_provider("claude", "task", "model", "fake-key", 5, 20)
        self.assertEqual((result["status"], result["reason"], result["request_id"]),
                         ("invalid_response", "response_too_large", "req_test"))
        self.assertNotIn("fake-key", json.dumps(result))

if __name__ == "__main__":
    unittest.main()
