# Claude Code text adapter: local development candidate

This candidate launches the user's installed, unmodified official
Claude Code CLI only after explicit enablement and an official account-status
check. Users sign in using the CLI itself and choose their own model and effort.
The adapter does not ask for, read or supply API keys, and does not copy login
credentials. It removes API environment variables from child processes; it does
not modify existing shell settings or the original collaboration system.

The baseline is Claude Code 2.1.285. The explicit model ID `claude-fable-5-2`
requires 2.1.290 or newer in the tested environment. The installer checks
that additional requirement before writing either marker. Aliases are not
resolved. Run `python -B ai_team.py check-claude --claude-model <model-id>`
from the parent directory to check the selected executable without a prompt or login.
Before sending a task, the worker checks the version, print-mode help and login.
It excludes `CLAUDE_CODE_SIMPLE` and requests zero normal and non-streaming timeout
retries with non-streaming fallback disabled. The help check can flag advertised
changes to [bare mode](https://code.claude.com/docs/en/headless#start-faster-with-bare-mode).
It cannot detect silent changes in a future client. See the [error codes](../README.md#claude-启动检查).

Account, subscription and billing settings remain under the user's control.
Login status does not prove the eventual billing route or rule out extra usage
charges. The CLI, managed settings and account configuration can affect billing.
The adapter sets `CLAUDE_CODE_DISABLE_REFUSAL_FALLBACK=1` and passes
`switchModelsOnFlag: false` via `--settings`. Prefer 2.1.312 or newer.
Check actual execution records because the client and managed policy determine
whether these settings take effect. See [model switching](https://code.claude.com/docs/en/model-config#ask-before-switching).

For a failed final API call, the CLI can still return `subtype: success`.
The adapter checks `is_error`, process exit and the structured HTTP status.
It reports fixed categories for known rejections. Ambiguous API errors stay
uncertain. After a confirmed exit with an ambiguous error, the adapter can
check `auth status` once more without sending the prompt. An explicit
`loggedIn: false` changes the diagnostic to `login_required` while the
submission remains uncertain. Neither outcome triggers another submission.

For [declined turns](https://code.claude.com/docs/en/agent-sdk/python#resultmessage),
Claude Code may set `is_error` to true and `terminal_reason` to `api_error`
even when `stop_reason` is `refusal`. After validating the result, the
coordinator reports `refused` and preserves the available `result` string
as partial output. This JSON mode does not recover earlier assistant messages
if that string is empty. Conflicting API error labels or HTTP status fields
prevent disclosure of the body.

Use dedicated directories supplied by the user for the CLI profile and work
space. The CLI can read and write its own files there. This implementation does
not itself read the profile or a credentials file, but cannot guarantee that
the CLI will never use system-managed configuration or other OS facilities.

The base adapter tracks jobs in memory. After process loss, check the original
receipt and do not resubmit. The coordinator must reserve IDs persistently and avoid automatic
retries. A slow model process first reports `submission_uncertain`, remains
running, and can later return a result from that same process. The warning
threshold does not kill the process. The in-process worker is not a durable
supervisor: closing or crashing the parent can interrupt monitoring and make the
result unavailable; this has not been tested against a real provider. Process
exit and response text do not prove model or reasoning effort; those fields are
explicitly marked unverified.

On Windows, one short task using this candidate's client runtime code returned
the expected answer
after subsequent code changes. The candidate reported quality as unverified;
no official record was obtained to independently confirm the actual model or
effort for that task. This does not establish reliability on other systems,
accounts or tasks.

The local adapter defaults to at most two active Claude jobs; callers can choose
another bounded local limit. A busy adapter reports `not_submitted`, and replay
of an existing task ID does not start a second job. This local limit is not a
statement about any Anthropic plan, quota, or official concurrency limit. A slow
Claude job consumes one Claude slot, not a Grok slot.

`durable_claude.py` is a separate candidate that starts one local background
worker per accepted job and stores a SQLite receipt in a user-provided state
directory. Prompts pass through an unnamed pipe and are not written to its
ledger; a deterministic task/model/effort hash is stored for replay detection
and should be treated as sensitive. Successful result text is stored in a job-specific result file in that
directory. Configure an existing private directory with suitable OS permissions;
the candidate does not verify Windows ACLs and cannot guarantee that the CLI or
system tools store no other local data. Results and the ledger are retained
until the user removes them. After saving a completed answer, the user may
delete its corresponding `<job_id>.result.json`; doing so makes that answer
unavailable from this adapter. Keep the ledger to preserve replay protection.
Delete the entire state directory only after every job is complete or manually
reconciled and its results are no longer needed; never remove active or unknown
jobs as a way to retry them.

Keep Codex open until you collect results. An isolated Windows test with a
real Codex app-server and a simulated client lost the detached worker when
the host exited. Process loss does not prove the task was never sent.

The included tests are offline. See [verification history](../EVIDENCE.md)
for earlier real Windows tasks and the limits of current verification.
Each user signs in directly with the official CLI. Review Anthropic's
[current terms and guidance](https://code.claude.com/docs/en/legal-and-compliance)
for your use case. This project makes no claim of vendor approval.
