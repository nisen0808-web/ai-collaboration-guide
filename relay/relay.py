#!/usr/bin/env python3
"""Three-way relay: pass one conversation between Grok, ChatGPT and Claude.

Each turn, the next speaker receives the original task plus the transcript so
far, and its answer is appended for the speaker after it. The relay stops after
the configured number of rounds, when a speaker writes the stop marker, or on
the first failed or uncertain turn. Nothing is retried automatically.

Backends
  mock          offline, for tests and dry runs
  anthropic     Anthropic Messages API        (paid, RELAY_ANTHROPIC_KEY)
  openai        OpenAI Responses API          (paid, RELAY_OPENAI_KEY)
  xai           xAI Responses API             (paid, RELAY_XAI_KEY)
  claude-cli    Claude Code `claude -p`       (your Claude subscription login)
  codex-cli     Codex `codex exec`            (your ChatGPT login)
  grok-cli      Grok Build `grok`             (your Grok login)

Standard library only. Python 3.11+.
"""
from __future__ import annotations

import argparse
import getpass
import hashlib
import http.client
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

VERSION = "0.1.0"
MAX_TASK_CHARS = 50_000
MAX_RESPONSE_BYTES = 8_000_000
MAX_OUTPUT_CHARS = 200_000
DEFAULT_STOP = "[[DONE]]"

API_BACKENDS = {"anthropic", "openai", "xai"}
CLI_BACKENDS = {"claude-cli", "codex-cli", "grok-cli"}
BACKENDS = API_BACKENDS | CLI_BACKENDS | {"mock"}

# Dedicated variable names so a relay key is never picked up by another tool
# (and another tool's key is never picked up by the relay).
KEY_ENV = {"anthropic": "RELAY_ANTHROPIC_KEY", "openai": "RELAY_OPENAI_KEY", "xai": "RELAY_XAI_KEY"}
KEY_PREFIX = {"anthropic": "sk-ant-", "openai": "sk-", "xai": "xai-"}

# CLI children get an allowlisted environment. Every API-key and token variable
# is dropped, so Claude Code / Codex / Grok fall back to the subscription login
# instead of silently billing an API account.
_INHERIT = (
    "PATH", "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME",
    "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME", "SYSTEMROOT", "WINDIR",
    "COMSPEC", "PATHEXT", "TEMP", "TMP", "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE",
    "TERM", "NO_COLOR", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
    "http_proxy", "https_proxy", "all_proxy", "no_proxy", "NODE_EXTRA_CA_CERTS",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "CLAUDE_CONFIG_DIR", "CODEX_HOME",
)

MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@\-\[\]]{0,127}")
NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_\-]{0,31}")


class ConfigError(ValueError):
    pass


# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------

@dataclass
class Participant:
    name: str
    backend: str
    model: str = ""
    role: str = ""
    max_tokens: int = 4096
    effort: str = ""
    cli: str = ""                # explicit executable path for *-cli backends
    mock_replies: list = field(default_factory=list)


@dataclass
class RelayConfig:
    participants: list
    order: list
    rounds: int = 1
    stop_marker: str = DEFAULT_STOP
    context: str = "full"          # "full" transcript or only the "last" turn
    max_context_chars: int = 60_000
    timeout: int = 300
    language: str = "zh"


def load_config(data: dict) -> RelayConfig:
    if not isinstance(data, dict):
        raise ConfigError("config must be a JSON object")
    raw = data.get("participants")
    if not isinstance(raw, list) or not 2 <= len(raw) <= 6:
        raise ConfigError("participants must list 2-6 entries")
    people, seen = [], set()
    for item in raw:
        if not isinstance(item, dict):
            raise ConfigError("each participant must be an object")
        name = item.get("name")
        backend = item.get("backend")
        if not isinstance(name, str) or not NAME_RE.fullmatch(name):
            raise ConfigError(f"invalid participant name: {name!r}")
        if name in seen:
            raise ConfigError(f"duplicate participant name: {name}")
        if backend not in BACKENDS:
            raise ConfigError(f"{name}: unknown backend {backend!r}")
        model = item.get("model", "")
        if not isinstance(model, str) or (model and not MODEL_RE.fullmatch(model)):
            raise ConfigError(f"{name}: invalid model id")
        if backend in API_BACKENDS and not model:
            raise ConfigError(f"{name}: API backends need a model id")
        max_tokens = item.get("max_tokens", 4096)
        if not isinstance(max_tokens, int) or isinstance(max_tokens, bool) or not 1 <= max_tokens <= 64_000:
            raise ConfigError(f"{name}: max_tokens must be an integer 1-64000")
        effort = item.get("effort", "")
        if effort not in ("", "low", "medium", "high", "xhigh", "max"):
            raise ConfigError(f"{name}: unsupported effort {effort!r}")
        role = item.get("role", "")
        cli = item.get("cli", "")
        replies = item.get("mock_replies", [])
        if not isinstance(role, str) or not isinstance(cli, str) or not isinstance(replies, list):
            raise ConfigError(f"{name}: role, cli and mock_replies have the wrong type")
        seen.add(name)
        people.append(Participant(name, backend, model, role, max_tokens, effort, cli,
                                  [str(r) for r in replies]))
    order = data.get("order") or [p.name for p in people]
    if not isinstance(order, list) or sorted(order) != sorted(seen) or len(order) != len(seen):
        raise ConfigError("order must name every participant exactly once")
    rounds = data.get("rounds", 1)
    if not isinstance(rounds, int) or isinstance(rounds, bool) or not 1 <= rounds <= 20:
        raise ConfigError("rounds must be an integer 1-20")
    context = data.get("context", "full")
    if context not in ("full", "last"):
        raise ConfigError("context must be 'full' or 'last'")
    stop = data.get("stop_marker", DEFAULT_STOP)
    if not isinstance(stop, str) or not stop.strip() or len(stop) > 64:
        raise ConfigError("stop_marker must be a short non-empty string")
    max_ctx = data.get("max_context_chars", 60_000)
    if not isinstance(max_ctx, int) or isinstance(max_ctx, bool) or not 2_000 <= max_ctx <= 400_000:
        raise ConfigError("max_context_chars must be an integer 2000-400000")
    timeout = data.get("timeout", 300)
    if not isinstance(timeout, int) or isinstance(timeout, bool) or not 5 <= timeout <= 1800:
        raise ConfigError("timeout must be an integer 5-1800 seconds")
    language = data.get("language", "zh")
    if language not in ("zh", "en"):
        raise ConfigError("language must be 'zh' or 'en'")
    return RelayConfig(people, list(order), rounds, stop, context, max_ctx, timeout, language)


def rotate(order: list, first: str | None) -> list:
    if not first:
        return list(order)
    if first not in order:
        raise ConfigError(f"--first {first!r} is not a participant")
    i = order.index(first)
    return order[i:] + order[:i]


# --------------------------------------------------------------------------
# Prompt building
# --------------------------------------------------------------------------

_TEXT = {
    "zh": {
        "intro": "你是「{name}」，正在和 {others} 轮流接力完成同一个任务。每一位的发言都会原样转给下一位。",
        "role": "你在这次接力中的分工：{role}",
        "task": "【原始任务】",
        "history": "【之前的发言】（按时间顺序）",
        "omitted": "（前面还有 {n} 条发言因长度限制省略）",
        "turn": "[第 {round} 轮 · {speaker}]",
        "first": "你是第一位发言者。请先给出你的部分。",
        "next": "请在上一位的基础上继续：指出错误、补充遗漏或推进下一步，不要整段复述别人的话。",
        "stop": "如果你认为任务已经完成、无需下一位再改，请在回答最后单独一行写 {stop}。",
    },
    "en": {
        "intro": "You are \"{name}\", taking turns with {others} on the same task. Each reply is passed verbatim to the next speaker.",
        "role": "Your part in this relay: {role}",
        "task": "[Original task]",
        "history": "[Earlier turns] (oldest first)",
        "omitted": "({n} earlier turns omitted for length)",
        "turn": "[Round {round} · {speaker}]",
        "first": "You speak first. Give your part.",
        "next": "Build on the previous speaker: fix mistakes, fill gaps or move to the next step. Do not restate whole passages.",
        "stop": "If the task is finished and needs no further changes, end your reply with {stop} on its own line.",
    },
}


def build_prompt(cfg: RelayConfig, speaker: Participant, task: str, turns: list) -> str:
    t = _TEXT[cfg.language]
    others = [p.name for p in cfg.participants if p.name != speaker.name]
    joiner = "、" if cfg.language == "zh" else ", "
    parts = [t["intro"].format(name=speaker.name, others=joiner.join(others))]
    if speaker.role:
        parts.append(t["role"].format(role=speaker.role))
    parts += ["", t["task"], task.strip(), ""]
    usable = [x for x in turns if x.get("status") in ("ok", "truncated") and x.get("output")]
    if cfg.context == "last":
        usable = usable[-1:]
    if usable:
        blocks = [t["turn"].format(round=x["round"], speaker=x["speaker"]) + "\n" + x["output"].strip()
                  for x in usable]
        # Keep the newest turns; drop the oldest when over budget. The newest
        # turn is always kept, trimmed from its start if it alone is too long.
        budget = cfg.max_context_chars - len(task)
        kept, used = [], 0
        for block in reversed(blocks):
            if used + len(block) > budget and kept:
                break
            if used + len(block) > budget:
                block = "…" + block[-max(budget - 1, 500):]
            kept.append(block)
            used += len(block)
        kept.reverse()
        parts.append(t["history"])
        if len(kept) < len(blocks):
            parts.append(t["omitted"].format(n=len(blocks) - len(kept)))
        parts.append("\n\n".join(kept))
        parts += ["", t["next"]]
    else:
        parts.append(t["first"])
    parts.append(t["stop"].format(stop=cfg.stop_marker))
    return "\n".join(parts)


def has_stop_marker(text: str, marker: str) -> bool:
    lines = [line.strip() for line in text.strip().splitlines() if line.strip()]
    return bool(lines) and lines[-1] == marker


# --------------------------------------------------------------------------
# Secrets
# --------------------------------------------------------------------------

def valid_key(backend: str, key: str) -> bool:
    if not isinstance(key, str) or not 20 <= len(key) <= 400 or any(c.isspace() for c in key):
        return False
    if not key.startswith(KEY_PREFIX[backend]):
        return False
    # An Anthropic key also starts with "sk-": refuse it for OpenAI.
    return not (backend == "openai" and key.startswith("sk-ant-"))


def collect_keys(cfg: RelayConfig, ask: bool, environ=os.environ, prompt=getpass.getpass) -> dict:
    needed = sorted({p.backend for p in cfg.participants if p.backend in API_BACKENDS})
    keys, problems = {}, []
    for backend in needed:
        value = prompt(f"{KEY_ENV[backend]} (hidden): ") if ask else environ.get(KEY_ENV[backend], "")
        value = (value or "").strip()
        if not value:
            problems.append(f"{KEY_ENV[backend]} is not set")
        elif not valid_key(backend, value):
            problems.append(f"{KEY_ENV[backend]} does not look like a {backend} key")
        else:
            keys[backend] = value
    if len(set(keys.values())) != len(keys):
        problems.append("two backends were given the same key")
    if problems:
        raise ConfigError("; ".join(problems))
    return keys


def redact(value, secrets):
    """Replace every known secret in a str / list / dict tree."""
    if isinstance(value, str):
        for s in secrets:
            if s:
                value = value.replace(s, "[REDACTED]")
        return value
    if isinstance(value, list):
        return [redact(v, secrets) for v in value]
    if isinstance(value, dict):
        return {k: redact(v, secrets) for k, v in value.items()}
    return value


# --------------------------------------------------------------------------
# API backends
# --------------------------------------------------------------------------

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never forward an auth header to a redirect target."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Uncertain(Exception):
    """The provider may have run (and billed) the request; do not retry."""


def post_json(url: str, headers: dict, payload: dict, timeout: int):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json", **headers},
                                 method="POST")
    try:
        with urllib.request.build_opener(_NoRedirect).open(req, timeout=timeout) as resp:
            rid = resp.headers.get("request-id") or resp.headers.get("x-request-id") or ""
            expected = getattr(resp, "length", None)
            raw = resp.read(MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        if exc.code == 408 or exc.code >= 500:
            raise Uncertain(f"http_{exc.code}") from None
        return {"_http_error": exc.code}, ""
    except (TimeoutError, OSError, http.client.HTTPException):
        raise Uncertain("network_error") from None
    if len(raw) > MAX_RESPONSE_BYTES:
        return {"_invalid": "response_too_large"}, rid
    if isinstance(expected, int) and len(raw) < expected:
        raise Uncertain("short_read")
    try:
        return json.loads(raw.decode("utf-8")), str(rid)[:128]
    except (UnicodeDecodeError, ValueError):
        return {"_invalid": "invalid_json"}, rid


def _anthropic(p: Participant, prompt: str, key: str, timeout: int):
    payload = {"model": p.model, "max_tokens": p.max_tokens,
               "messages": [{"role": "user", "content": prompt}]}
    if p.effort:
        payload["output_config"] = {"effort": p.effort}
    data, rid = post_json("https://api.anthropic.com/v1/messages",
                          {"x-api-key": key, "anthropic-version": "2026-10-21"}, payload, timeout)
    return parse_anthropic(data) | {"request_id": rid}


def parse_anthropic(data: dict) -> dict:
    if "_http_error" in data or "_invalid" in data:
        return {"status": "failed", "error": f"http_{data['_http_error']}" if "_http_error" in data else data["_invalid"]}
    blocks = data.get("content") if isinstance(data, dict) else None
    if not isinstance(blocks, list):
        return {"status": "failed", "error": "invalid_response"}
    text = "".join(b.get("text", "") for b in blocks if isinstance(b, dict) and b.get("type") == "text")
    stop = data.get("stop_reason")
    status = {"end_turn": "ok", "stop_sequence": "ok", "max_tokens": "truncated",
              "model_context_window_exceeded": "truncated", "refusal": "refused"}.get(stop, "failed")
    out = {"status": status, "output": text, "returned_model": str(data.get("model", ""))[:128]}
    if status == "failed":
        out["error"] = f"stop_reason_{stop}"
    usage = data.get("usage")
    if isinstance(usage, dict):
        out["usage"] = {k: v for k, v in usage.items() if isinstance(v, int)}
    return out


def _responses(url: str, p: Participant, prompt: str, key: str, timeout: int):
    payload = {"model": p.model, "input": prompt, "max_output_tokens": p.max_tokens, "store": False}
    if p.effort:
        payload["reasoning"] = {"effort": p.effort}
    data, rid = post_json(url, {"Authorization": "Bearer " + key}, payload, timeout)
    return parse_responses(data) | {"request_id": rid}


def parse_responses(data: dict) -> dict:
    """OpenAI and xAI share the Responses API shape."""
    if "_http_error" in data or "_invalid" in data:
        return {"status": "failed", "error": f"http_{data['_http_error']}" if "_http_error" in data else data["_invalid"]}
    items = data.get("output") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return {"status": "failed", "error": "invalid_response"}
    texts, refused = [], False
    for item in items:
        if not isinstance(item, dict) or item.get("type") != "message":
            continue
        for part in item.get("content") or []:
            if not isinstance(part, dict):
                continue
            if part.get("type") == "output_text" and isinstance(part.get("text"), str):
                texts.append(part["text"])
            elif part.get("type") == "refusal":
                refused = True
    state = data.get("status")
    if refused and not texts:
        status = "refused"
    elif state == "completed":
        status = "ok"
    elif state == "incomplete":
        status = "truncated"
    else:
        status = "failed"
    out = {"status": status, "output": "".join(texts), "returned_model": str(data.get("model", ""))[:128]}
    if status == "failed":
        out["error"] = f"status_{state}"
    details = data.get("incomplete_details")
    if isinstance(details, dict) and isinstance(details.get("reason"), str):
        out["reason"] = details["reason"][:64]
    usage = data.get("usage")
    if isinstance(usage, dict):
        out["usage"] = {k: v for k, v in usage.items() if isinstance(v, int)}
    return out


# --------------------------------------------------------------------------
# CLI backends (official clients, subscription login)
# --------------------------------------------------------------------------

def cli_environment(source=os.environ) -> dict:
    return {k: source[k] for k in _INHERIT if isinstance(source.get(k), str) and "\0" not in source[k]}


def cli_command(p: Participant, prompt_file: Path, output_file: Path, exe: str) -> tuple[list, bool]:
    """Return (argv, prompt_on_stdin). Flags follow each vendor's headless docs."""
    if p.backend == "claude-cli":
        # --setting-sources "" skips user/project settings, so an apiKeyHelper
        # there cannot switch the run to API billing.
        argv = [exe, "-p", "--output-format", "json", "--tools", "", "--no-session-persistence",
                "--setting-sources", "", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}']
        if p.model:
            argv += ["--model", p.model]
        if p.effort:
            argv += ["--effort", p.effort]
        return argv, True
    if p.backend == "codex-cli":
        argv = [exe, "exec", "--skip-git-repo-check", "--ephemeral", "--sandbox", "read-only",
                "--output-last-message", str(output_file)]
        if p.model:
            argv += ["--model", p.model]
        return argv + ["-"], True
    if p.backend == "grok-cli":
        argv = [exe, "--prompt-file", str(prompt_file), "--output-format", "plain", "--no-auto-update",
                "--deny", "*", "--permission-mode", "dontAsk", "--max-turns", "2"]
        if p.model:
            argv += ["--model", p.model]
        return argv, False
    raise ValueError(p.backend)


_DEFAULT_EXE = {"claude-cli": "claude", "codex-cli": "codex", "grok-cli": "grok"}


def claude_login_is_subscription(exe: str, env: dict, runner=subprocess.run, timeout: int = 20) -> bool:
    """Refuse to run Claude Code unless it reports a claude.ai subscription login.

    API keys are already stripped from the environment; this also catches a
    login that Claude Code resolved from somewhere else (e.g. a Console login).
    """
    try:
        r = runner([exe, "auth", "status"], env=env, stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=timeout,
                           text=True, encoding="utf-8", errors="replace", shell=False)
        data = json.loads(r.stdout) if r.returncode == 0 else {}
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return False
    if not isinstance(data, dict) or data.get("loggedIn") is not True:
        return False
    method = str(data.get("authMethod", "")).strip().lower()
    provider = str(data.get("apiProvider", "")).strip().lower().replace("_", "")
    plan = str(data.get("subscriptionType", "")).strip()
    return method in ("claude.ai", "claude_ai", "claudeai", "oauth") and provider in ("", "firstparty") and bool(plan)


def codex_login_is_not_api_key(exe: str, env: dict, runner=subprocess.run, timeout: int = 20) -> bool:
    """Refuse to run Codex when it reports an API-key login (pay-as-you-go)."""
    try:
        r = runner([exe, "login", "status"], env=env, stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout,
                           text=True, encoding="utf-8", errors="replace", shell=False)
    except (OSError, subprocess.TimeoutExpired):
        return False
    text = (r.stdout + "\n" + r.stderr).lower()
    return r.returncode == 0 and "api key" not in text and "logged in" in text


def _run_cli(p: Participant, prompt: str, timeout: int, environ=os.environ, runner=subprocess.run,
             checked: set | None = None) -> dict:
    exe = p.cli or shutil.which(_DEFAULT_EXE[p.backend])
    if not exe:
        return {"status": "failed", "error": "client_not_found"}
    env = cli_environment(environ)
    if checked is not None and exe not in checked:
        if p.backend == "claude-cli" and not claude_login_is_subscription(exe, env, runner):
            return {"status": "failed", "error": "claude_subscription_login_not_confirmed"}
        if p.backend == "codex-cli" and not codex_login_is_not_api_key(exe, env, runner):
            return {"status": "failed", "error": "codex_chatgpt_login_not_confirmed"}
        checked.add(exe)
    work = Path(tempfile.mkdtemp(prefix="relay-"))
    try:
        prompt_file, output_file = work / "prompt.txt", work / "last.txt"
        prompt_file.write_text(prompt, encoding="utf-8")
        argv, on_stdin = cli_command(p, prompt_file, output_file, exe)
        try:
            r = runner(argv, input=prompt if on_stdin else None,
                       stdin=None if on_stdin else subprocess.DEVNULL,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=str(work), env=env,
                       timeout=timeout, text=True, encoding="utf-8", errors="replace", shell=False)
        except subprocess.TimeoutExpired:
            return {"status": "uncertain", "error": "client_timeout"}
        except OSError:
            return {"status": "failed", "error": "client_launch_failed"}
        if r.returncode != 0:
            # stderr can echo prompts or paths; record only the exit code.
            return {"status": "failed", "error": f"client_exit_{r.returncode}"}
        if p.backend == "claude-cli":
            try:
                data = json.loads(r.stdout)
            except ValueError:
                return {"status": "failed", "error": "invalid_client_json"}
            if not isinstance(data, dict) or data.get("is_error") or not isinstance(data.get("result"), str):
                return {"status": "failed", "error": "client_reported_error"}
            out = {"status": "ok", "output": data["result"]}
            if isinstance(data.get("total_cost_usd"), (int, float)):
                out["client_reported_cost_usd"] = data["total_cost_usd"]
            return out
        if p.backend == "codex-cli":
            text = output_file.read_text(encoding="utf-8", errors="replace") if output_file.exists() else r.stdout
            return {"status": "ok", "output": text}
        return {"status": "ok", "output": r.stdout}
    finally:
        shutil.rmtree(work, ignore_errors=True)


# --------------------------------------------------------------------------
# Relay loop
# --------------------------------------------------------------------------

class Relay:
    def __init__(self, cfg: RelayConfig, keys: dict | None = None, *, runner=subprocess.run,
                 http=None, environ=os.environ, log=None, confirm=None):
        self.cfg = cfg
        self.keys = keys or {}
        self.runner = runner
        self.http = http           # optional override: fn(participant, prompt) -> result
        self.environ = environ
        self.log = log or (lambda record: None)
        self.confirm = confirm     # optional fn(speaker_name, turn_no) -> bool
        self.by_name = {p.name: p for p in cfg.participants}
        self._mock_pos = {p.name: 0 for p in cfg.participants}
        self._login_checked: set = set()

    def call(self, p: Participant, prompt: str) -> dict:
        if p.backend == "mock":
            replies = p.mock_replies or [f"{p.name} reply"]
            i = self._mock_pos[p.name]
            self._mock_pos[p.name] += 1
            text = replies[min(i, len(replies) - 1)]
            if text.startswith("!"):
                return {"status": text[1:] or "failed", "error": "mock"}
            return {"status": "ok", "output": text}
        if p.backend in API_BACKENDS:
            if self.http:
                return self.http(p, prompt)
            key = self.keys.get(p.backend)
            if not key:
                return {"status": "failed", "error": "missing_key"}
            try:
                if p.backend == "anthropic":
                    return _anthropic(p, prompt, key, self.cfg.timeout)
                url = {"openai": "https://api.openai.com/v1/responses",
                       "xai": "https://api.x.ai/v1/responses"}[p.backend]
                return _responses(url, p, prompt, key, self.cfg.timeout)
            except Uncertain as exc:
                return {"status": "uncertain", "error": str(exc)}
        return _run_cli(p, prompt, self.cfg.timeout, self.environ, self.runner, self._login_checked)

    def run(self, task: str, first: str | None = None) -> dict:
        order = rotate(self.cfg.order, first)
        turns, stopped = [], "rounds_complete"
        n = 0
        for rnd in range(1, self.cfg.rounds + 1):
            for name in order:
                n += 1
                p = self.by_name[name]
                if self.confirm and not self.confirm(name, n):
                    stopped = "stopped_by_user"
                    break
                prompt = build_prompt(self.cfg, p, task, turns)
                started = time.monotonic()
                result = self.call(p, prompt)
                output = str(result.get("output", ""))[:MAX_OUTPUT_CHARS]
                record = {"type": "turn", "turn": n, "round": rnd, "speaker": name,
                          "backend": p.backend, "model": p.model,
                          "elapsed_s": round(time.monotonic() - started, 2),
                          "prompt_chars": len(prompt), "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
                          **{k: v for k, v in result.items() if k != "output"}, "output": output}
                record = redact(record, list(self.keys.values()))
                turns.append(record)
                self.log(record)
                if record["status"] not in ("ok", "truncated"):
                    stopped = f"{name}_{record['status']}"
                    break
                if has_stop_marker(output, self.cfg.stop_marker):
                    stopped = f"stop_marker_from_{name}"
                    break
            else:
                continue
            break
        return {"turns": turns, "stopped": stopped}


# --------------------------------------------------------------------------
# Output files
# --------------------------------------------------------------------------

def _private_open(path: Path, mode: str):
    flags = os.O_WRONLY | os.O_CREAT | (os.O_APPEND if "a" in mode else os.O_TRUNC)
    return os.fdopen(os.open(path, flags, 0o600), mode, encoding="utf-8")


def write_markdown(path: Path, task: str, result: dict, secrets: list):
    lines = ["# Relay transcript", "", "## Task", "", task.strip(), ""]
    for t in result["turns"]:
        model = f" · {t['model']}" if t.get("model") else ""
        lines += [f"## Turn {t['turn']} · round {t['round']} · {t['speaker']} ({t['backend']}{model}) · {t['status']}",
                  "", t.get("output") or f"_{t.get('error', 'no output')}_", ""]
    lines += [f"_Stopped: {result['stopped']}_", ""]
    with _private_open(path, "w") as fh:
        fh.write(redact("\n".join(lines), secrets))


def read_task(args) -> str:
    if args.task_file:
        text = Path(args.task_file).read_text(encoding="utf-8-sig")
    elif args.task:
        text = args.task
    else:
        text = sys.stdin.read()
    if not text.strip():
        raise ConfigError("task is empty")
    if len(text) > MAX_TASK_CHARS:
        raise ConfigError(f"task is longer than {MAX_TASK_CHARS} characters")
    return text


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Relay one conversation between Grok, ChatGPT and Claude.")
    ap.add_argument("--config", required=True, help="relay config JSON")
    src = ap.add_mutually_exclusive_group()
    src.add_argument("--task", help="task text (short tasks only)")
    src.add_argument("--task-file", help="UTF-8 file with the task")
    ap.add_argument("--first", help="participant who speaks first (default: first in order)")
    ap.add_argument("--rounds", type=int, help="override rounds from config")
    ap.add_argument("--log-dir", default="relay-runs", help="where transcripts are written (default: relay-runs)")
    ap.add_argument("--ask-keys", action="store_true", help="type API keys hidden instead of reading RELAY_*_KEY")
    ap.add_argument("--confirm-paid", action="store_true", help="required when any participant uses a paid API backend")
    ap.add_argument("--step", action="store_true", help="ask before every turn")
    ap.add_argument("--plan", action="store_true", help="print the speaking order and exit; nothing is sent")
    args = ap.parse_args(argv)

    try:
        data = json.loads(Path(args.config).read_text(encoding="utf-8"))
        if args.rounds is not None:
            data["rounds"] = args.rounds
        cfg = load_config(data)
        order = rotate(cfg.order, args.first)
        if args.plan:
            print(json.dumps({"order": order, "rounds": cfg.rounds, "max_turns": cfg.rounds * len(order),
                              "participants": {p.name: {"backend": p.backend, "model": p.model}
                                               for p in cfg.participants}}, ensure_ascii=False, indent=2))
            return 0
        task = read_task(args)
        paid = sorted({p.backend for p in cfg.participants if p.backend in API_BACKENDS})
        if paid and not args.confirm_paid:
            raise ConfigError(f"paid API backends {paid} need --confirm-paid")
        keys = collect_keys(cfg, args.ask_keys)
        if any(k in task or k in json.dumps(data) for k in keys.values()):
            raise ConfigError("the task or config contains an API key; nothing sent")
    except (ConfigError, OSError, ValueError) as exc:
        print(f"relay: {exc}", file=sys.stderr)
        return 2

    secrets = list(keys.values())
    log_dir = Path(args.log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    jsonl, md = log_dir / f"relay-{stamp}.jsonl", log_dir / f"relay-{stamp}.md"
    with _private_open(jsonl, "a") as fh:
        def log(record):
            fh.write(json.dumps(redact(record, secrets), ensure_ascii=False) + "\n")
            fh.flush()
            print(f"[{record['turn']}] {record['speaker']}: {record['status']}"
                  f" ({record['elapsed_s']}s, {len(record.get('output', ''))} chars)", file=sys.stderr)

        fh.write(json.dumps({"type": "start", "version": VERSION, "started_at": stamp, "order": order,
                             "rounds": cfg.rounds, "context": cfg.context,
                             "participants": [{"name": p.name, "backend": p.backend, "model": p.model}
                                              for p in cfg.participants],
                             "task": redact(task, secrets)}, ensure_ascii=False) + "\n")

        confirm = None
        if args.step:
            def confirm(name, n):
                return input(f"Turn {n}: send to {name}? [Enter = yes, n = stop] ").strip().lower() != "n"

        try:
            result = Relay(cfg, keys, log=log, confirm=confirm).run(task, args.first)
        except KeyboardInterrupt:
            print("relay: interrupted; the current turn may still be running remotely", file=sys.stderr)
            return 130
        fh.write(json.dumps({"type": "end", "stopped": result["stopped"], "turns": len(result["turns"])}) + "\n")
    write_markdown(md, task, result, secrets)
    print(json.dumps({"stopped": result["stopped"], "turns": len(result["turns"]),
                      "transcript": str(md), "log": str(jsonl)}, ensure_ascii=False))
    ok = result["turns"] and all(t["status"] in ("ok", "truncated") for t in result["turns"])
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
