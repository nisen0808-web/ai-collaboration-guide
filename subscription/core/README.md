# Local collaboration core

This directory contains the shared Claude and Grok coordinator and MCP transport.
`mcp_stdio.py --db ...` on its own loads no provider adapters and makes no real
provider requests. An application must inject separately configured adapters.
The unit tests use fake adapters; they do not prove live provider connectivity,
permissions, model identity, subscriptions, or billing.

The isolated core offers a SQLite at-most-once reservation and a minimal MCP
stdio front end. The database stores request keys, input hashes, task IDs,
providers, status, adapter job IDs, pair membership, optional assignment choices,
handoff links, random review references and content decisions. It does not
persist planning objectives, task text or response text.
Users must choose the database path; its directory permissions and lifecycle
are their responsibility. Request keys and adapter job IDs can themselves
contain sensitive information, so do not place secrets or private text in
those fields. A locally running process may still see task text in memory.

An adapter object may be injected by application code and provides
`submit(task=..., task_id=...) -> dict` and repeatable `poll(job_id)`.
Polling may reconcile local state but must never dispatch work.
Submit must return `queued`/`running` with `job_id`, `not_submitted`, or
`submission_uncertain`. Poll returns one of those states or a final status,
and successful output must be a string. A poll cannot turn a known job receipt
into `not_submitted`: that observation remains uncertain. The adapter is
responsible for retaining results for repeated reads. The core does not store
output text; if a provider's in-memory job registry disappears at restart, the
result remains uncertain and must not be automatically re-submitted.
If a provider reports a truncated body after process success, the result is
marked `incomplete` with `execution_status: succeeded`, `truncated: true`,
and `output_kind: partial`; it is never described as a final answer.
If execution had already been recorded as successful but its retained output
can no longer be read, `collab_result` returns `result_unavailable` with
`execution_status: succeeded`. It does not present a missing body as a result.

An adapter may also expose `status()`; calls are independently bounded in
parallel. Returned booleans are labelled as adapter reports, not as independent
evidence of execution, model quality, or billing. The accuracy of each adapter,
credential isolation, vendor policy, model identity, billing verification,
background job recovery, results and operating-system isolation have not been
established by these core tests. The standalone subprocess front end injects no adapters.
The MCP front end uses separate bounded in-process worker slots for each
provider and for status/check calls, so one provider reaching its limit does
not consume the other's slots or control-call slots. The front end returns
server-busy when its bounded worker capacity is exhausted.

`ai_team.py serve` connects the coordinator to the configured adapters.
They launch separate background workers and keep local job records. Closing
Codex on Windows can also stop those workers. Keep Codex open until results
are collected. If interrupted, call `collab_result` with the provider name
and its original request key. For pairs, use `collab_snapshot` to recover
each child's key first. A local reservation alone cannot establish whether
the provider received the task. See the [verification history](../EVIDENCE.md)
for the Windows shutdown test with simulated clients.
Never treat a configured adapter, existing login, or passing unit tests as
proof of subscription-only billing. No uncertain request is auto-retried.

## Tool behavior in MCP 0.9.2

For new pairs, `first_ready=true` requires positive `collect_seconds`. A verified candidate
can end result collection early. Review every required response before closing the pair.
For 1–3 ordinary independent requests at one provider use `request_keys` instead of
`request_key` on `collab_result`. Validate the whole set before reading. Follow only the
original IDs on partial results. For repeated ledger snapshots start with `since=""`, then
supply the previous cursor on the same lookup. An unchanged view requires its base.
No cursor applies to expired approvals. History includes observed read counts and fixed
regression flags. The cost planner compares bytes before transmission only when called
locally. Neither estimates nor cursors grant permission.

For a new self-contained offline check, `provider="auto"` requires explicit eligibility of both members.
No automatic fallback, attached materials, named roles or existing handoff may be supplied.
An original request key keeps its recipient. When both members have signalled completion, bounded
concurrent result reads return any matching original replies. A slow read may still complete later.
Use only the original key. See [usage](../README.md) for digest references, missing originals,
current timeline previews, per-phase observations and coverage of provider counters.

On a fresh independent pair, optional `collect_seconds` waits up to 30 seconds
for the first completion signal. Reading a result still uses the original member key
and normal receipt checks. Replay never collects again. The response keeps the
dispatch snapshot separate from `early_results`. A stopped discussion alone grants
no review decision. See [discussion](../DISCUSSION.md) for the explicit two-round option.

Use `collab_status` with only `performance_only=true` for per-process aggregate
method durations and task byte counts. These counters exclude host approval time
and do not estimate billing. No prompts or request IDs are retained in process counters.

Add `history_days` (1–30) to read stored aggregates. The local timing table
uses a task digest to avoid counting replayed results twice. Only report explicit
counter fields from a bound successful job. No inferred totals or costs.
Use `work_kind` with a scoped status probe to prioritize equivalent checks.
Use `review_pack` alone for a local preview. A host must verify the accepted
baseline and authorize the selected units before sending anything.
Run `python -I -B benchmark_offline.py --runs 7` in the parent directory to
measure synthetic mailbox calls. The offline suite also checks deterministic
limits on submissions, reads and prompt bytes.

A pair member can be accepted only with a current review reference. If a
successful receipt includes an exit code, it must be the integer zero. A
contradiction invalidates an unused reference and prevents acceptance.
An older adapter may omit the numeric field, but local exit confirmation
is still required. A conflicting read cannot change a completed decision.

On explicit host approval expiry, use the original key and `after_expiry=true`
with `collab_snapshot` (single, pair, chain or discussion), `collab_resume`
(`inspect` only, ordinary Grok-first root), or `collab_mailbox` (`read` only,
no other options). These queries never poll providers, write decisions, issue
handoff references or submit jobs. Check individual receipts and any linked
`successor`. An absent receipt does not prove the request was never sent.
Continue independent work within scope. Never retry the expired action.

For short, authorized exchanges, use [`collab_mailbox`](../MAILBOX.md).
The current Codex chat hosts the conversation. `send` contacts the first
recipient only unless `auto_select` chooses another member of the same allowed list.
For a planned relay the host binds the authorized follow-up questions in
`relay_messages`, verifies each suggestion, then uses the returned `handoff`
with an approved quote and the corresponding exact question. A read cannot send.
The local `progress` and `summary` cover the requested prefix only. Use `read` with the original key after an interruption.
The first line of a reply may suggest a recipient. Only the host can authorize
`forward` after checking the previous turn, exit, execution evidence and
permission to share an exact one-line excerpt and a new message.
The limit includes the first send (default 2, maximum 8). Each ledger allows
60 mailbox reservations per provider in a rolling 24 hours. Failed and
uncertain reservations count. Keep mandatory independent reviews and
ordered workflows separate.

On affected responses, `continuation.host_action=continue_independent` directs the host to keep working from authorized, independently checked inputs. `skip` maps affected members to fixed codes. `track_original` and `review` identify original jobs to track or inspect. An uncertain submission stays tracked even if its dependent step is skipped. These hints grant no permissions and never accept results. Only status reports can suggest `remaining` participants for a fresh, independent plan.

New pair members check local availability separately after reservation. A negative check records `not_submitted` for that member only. A replay never fills an empty slot. With a missing receipt, `collab_wait` may return `partial_events` from a bound peer while keeping the pair cursor unchanged. The same notices can reappear in the ordered stream. Use the member key for independent progress.

For an interrupted ordinary Grok-first assignment use [collab_resume](../RESUME.md) with its original key. Inspection does not dispatch. The host must verify content and permission before continuing. Ordinary and resumed follow-ups compete for the same single child. The coordinator stores digests and a recipient restriction flag, not the original answer.

For [tier-four discussions](../DISCUSSION.md), `collab_plan` returns a
top-level `tier: 4` and `discussion`. Preserve the parallel team assignment.
Use `collab_discuss` for both stages, with the **opening** key, topic and
assignment. The host must review the two original answers and check sharing
permissions before passing their exact `POINT:` excerpts and current references
to `exchange`. The ledger checks both excerpts against their stored digests
and consumes both references when reserving the second pair. Use the returned
second key for polling and final pair review. There is no third stage.
For supporting evidence, supply each approved author's exact ordered list of up to three EVIDENCE lines. Omit the list to share only the argument. Ordinary pairs and manual ordered handoffs keep their original behavior.

For a suggested chain use `collab_chain` with `open` and one reviewed `handoff`. The root binds the order, original instruction, next task and assignment. Only a fresh receipt for the same complete result can authorize transmission. The service reads the provider's existing result, checks its digest, consumes the reference and reserves a single successor under the ledger lock. A fresh result read invalidates the previous review reference. The coordinator stores hashes, not the excerpt text. Use the returned second request key to retrieve the outcome.

An optional `recent_posts=true` on `collab_plan` selects Grok first and reports a 30-post target with a 10-post page limit. [Validate local pages](../RECENT_POSTS.md) from an authorized source. This does not grant X access or establish completeness, reading or approval.

* For matching objectives, `collab_plan` includes a local `resource_plan`.
  Only a fixed optional `assignment.profile` enters the request digest.
  Preserve it during handoff and replay. The server builds each optional
  focus from its own map, never from files, paths, or another member's text.
  Missing resources do not block ordinary work. Use `resources="off"`
  on the planner to skip recommendations. See [setup](../RESOURCES.md).

* Use `collab_develop` in place of a text pair for two independent files.
  It binds `claude_path` and `grok_path` to the pair digest and reserves both
  before dispatch. Each `collab_result` can stage one complete UTF-8 file.
  A failed stage preserves the answer and withholds the review reference.
  `collab_workspace` verifies both current references and hashes, publishes a
  separate preview under the data directory and never executes or applies it.
* With `--background`, check each member for `execution=independent` before
  closing the host. A submitted job may still be awaiting handoff. Windows
  uses an on-demand, interactive-user task. No worker is resumed on reboot.
* The worker writes a best-effort event after saving its outcome. A live
  stdio connection can push `notifications/message` at level `notice` for
  up to 24 new submissions at once, for up to 20 minutes each. Match the
  transient `notice_id` in the initial reply. Replays do not subscribe.
  `collab_wait` reads local events by original key, with a per-key cursor
  (`after`) and a 0–45 second timeout (`seconds`). A missing pair receipt
  can delay the batch cursor. Use the known child key for that member.
  Always check the original result before making a review decision.

`collab_plan` uses local, deterministic rules to propose a tier, lead, recipients,
roles and order. It never checks accounts or dispatches. The host checks user
intent and permissions, probes the proposed scope via `collab_status` and passes
the validated `assignment` to the original submission tools. The top-level
`rule_matched` flag describes the input text before overrides. If false,
the host should assess the request locally. With automatic choices the
fallback is a non-dispatchable direct plan. Explicit overrides still apply.
Keep this flag outside `assignment` to preserve replay compatibility. Omit it only for
legacy calls. Each recipient gets a fixed role prefix and its own task. The
100,000-byte limit includes the prefix.

For an ordered pair, submit each stage separately. After inspecting an eligible
first result, use its request key and latest review reference as `after_key` and
`after_ref`. The second reservation consumes the reference atomically. The
caller selects any approved excerpts to include. A reference cannot authorize a
second continuation, and no response text is forwarded automatically.

Concurrent live reads register a token per request in `result_reads` before
polling. Only the latest registered read may update state or mint or revoke
a reference. A stale response carries no body or reference. A new read can
replace an abandoned token. Polling happens outside the write transaction.
A job ID belongs to one task per provider within a ledger. Different
providers may use the same ID. Legacy adapters can omit identity echoes.
When present, the provider, request key, task ID, receipt owner and polled
job ID must agree with the reservation. A contradictory submission or
recovery receipt sets `receipt_conflict` and revokes unspent references.
Later reads cannot clear that conflict. A missing receipt with no
contradiction can still be recovered through the original task ID.
Keep the ledger private and avoid changing its records outside the service.
Invalid UTF-8 in a client answer cannot authorize handoff, even when some
text is recoverable.

`collab_check` and `collab_snapshot` open the ledger read-only and do not poll
adapters. Their snapshots may be stale. `collab_status` can persist pending
pre-launch failures. `collab_result` can update state and invalidate or
replace a review reference. Planning, both stored lookups and `collab_wait` advertise a read-only
hint. Hosts decide how to handle [MCP annotations](https://modelcontextprotocol.io/specification/2025-11-25/schema#toolannotations).
Invalid calls return fixed [error codes](../README.md#请求错误码) in
`structuredContent.error` and a short message in `content`.

## Independent pairs (since MCP 0.2.0)

* `collab_submit_pair` requires a unique `request_key`, `independent: true`,
  `claude_task` and `grok_task`. The parent and both child reservations commit
  together before any dispatch. Delivery is independent. Matching replays
  return existing receipts, even after an interrupted dispatch. A pair shares
  the same per-provider submission slots as single calls in the stdio server.
* `collab_snapshot` reads the pair key without polling or updating the ledger.
  Pass each member's provider and child key to `collab_result` for live reads.
  Before closure, a successful complete nonblank result with observed local
  exit can issue a fresh `review_ref`. A subsequent bad read invalidates it.
* `collab_review_and_finish` records both explicit decisions atomically. Both
  jobs must be settled and at least one accepted. Supply the current reference
  only for each accepted member. Matching replays are safe. The caller must
  review the content. A receipt alone does not prove review, accuracy, model
  identity, reasoning effort or billing. Original job statuses remain visible.

Run the offline checks from this directory:

```sh
python -m unittest discover -v
```
