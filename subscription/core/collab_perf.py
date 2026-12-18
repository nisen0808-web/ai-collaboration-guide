"""Local timing and review helpers. Never route, approve, store text or contact a client."""
from __future__ import annotations

from functools import lru_cache
import hashlib
import json
import re
import sqlite3
import statistics
import time

PROVIDERS = ("claude", "grok")
FIELDS = ("input_tokens", "output_tokens", "reasoning_tokens", "total_tokens",
          "cache_read_input_tokens", "cache_creation_input_tokens")
DAY = 86_400_000
KINDS = ("general", "check", "writing", "research", "discussion")
_FIELDS = ", ".join(FIELDS)
_SCHEMA = """CREATE TABLE IF NOT EXISTS collab_timing_v1(
    stamp TEXT PRIMARY KEY, provider TEXT NOT NULL, kind TEXT NOT NULL,
    started INTEGER NOT NULL, finished INTEGER, reviewed INTEGER,
    outcome TEXT, task_bytes INTEGER NOT NULL, """ + ", ".join(k + " INTEGER" for k in FIELDS) + ")"
_LIMIT = 2**53 - 1


def _ms():
    return time.time_ns() // 1_000_000


def _stamp(provider, task_id):
    return hashlib.sha256(("timing-v1|" + provider + "|" + task_id).encode()).hexdigest()


def clean_usage(value):
    if not isinstance(value, dict):
        return {}
    items = {k: value[k] for k in FIELDS if k in value}
    if any(type(n) is not int or not 0 <= n <= _LIMIT for n in items.values()):
        return {}
    if "total_tokens" in items and items["total_tokens"] < sum(items.get(k, 0) for k in FIELDS[:2]):
        return {}
    return items


def kind(text):
    text = text[:4096].lower()
    if "discussion 1/2." in text or "discussion 2/2." in text:
        return "discussion"
    if re.search("review|verify|check|audit|test|复核|检查|核验|审查|测试|核对", text):
        return "check"
    if re.search("research|search|lookup|检索|调研|查找", text):
        return "research"
    if re.search("draft|write|translat|翻译|起草|撰写", text):
        return "writing"
    return "general"


# Additive side table. Keep old counters readable without migrating rows or
# reconstructing timestamps and byte counts for previous jobs.
_OBSERVATIONS = """CREATE TABLE IF NOT EXISTS collab_observed_v1(
    stamp TEXT PRIMARY KEY, dispatched INTEGER, queued INTEGER, running INTEGER,
    context_bytes INTEGER, material_bytes INTEGER, output_bytes INTEGER, fetch_ms INTEGER)"""
_READS = """CREATE TABLE IF NOT EXISTS collab_reads_v1(
    stamp TEXT PRIMARY KEY, reads INTEGER, flags INTEGER NOT NULL DEFAULT 0)"""
_FLAGS = ("slowdown", "excessive_reads", "token_regression")
_PHASES = ("dispatch", "queue", "to_running", "after_running", "to_result", "review")
_BYTES = ("task", "context", "material", "task_with_context", "output")


def _byte_size(text):
    if isinstance(text, str):
        try:
            return len(text.encode("utf-8"))
        except UnicodeError:
            pass
    return None


def _observe(db, stamp, stage, now):
    # An observation is recorded only once, never after completion. Skip
    # stale/out-of-order reads without inferring an unseen earlier event.
    guard = {
        "dispatched": "dispatched IS NULL AND queued IS NULL AND running IS NULL",
        "queued": "queued IS NULL AND running IS NULL AND coalesce(dispatched,:now)<=:now",
        "running": "running IS NULL AND coalesce(queued,dispatched,:now)<=:now",
    }[stage]
    db.execute(f"""UPDATE collab_observed_v1 SET {stage}=:now
                   WHERE stamp=:stamp AND {guard} AND EXISTS (
                       SELECT 1 FROM collab_timing_v1
                       WHERE stamp=:stamp AND started<=:now AND finished IS NULL)""",
               {"stamp": stamp, "now": now})


def mark(db, provider, task_id, stage, *, task=None, outcome=None, usage=None,
         context=None, material_bytes=None, output=None, fetch_ms=None):
    """One transaction with the host. Materials are a subset of input, not extra tokens."""
    if provider not in PROVIDERS or not getattr(db, "in_transaction", False):
        return
    try:
        now, stamp = _ms(), _stamp(provider, task_id)
        if stage == "start":
            db.execute(_SCHEMA)
            db.execute("CREATE INDEX IF NOT EXISTS collab_started_v1 ON collab_timing_v1(started)")
            db.execute(_OBSERVATIONS)
            db.execute(_READS)
            # Index the two top-N wait paths separately. Limit per category
            # without walking newer work from other providers or categories.
            db.execute("""CREATE INDEX IF NOT EXISTS collab_returned_v1 ON collab_timing_v1(provider, started)
                          WHERE outcome='returned'""")
            db.execute("""CREATE INDEX IF NOT EXISTS collab_kind_v1 ON collab_timing_v1(provider, kind, started)
                          WHERE outcome='returned'""")
            db.execute("""CREATE INDEX IF NOT EXISTS collab_resolved_v1 ON collab_timing_v1(provider, kind, started)
                          WHERE outcome IN ('returned','limited','failed')""")
            cutoff = now - 30*DAY
            db.execute("""DELETE FROM collab_observed_v1 WHERE stamp IN
                          (SELECT stamp FROM collab_timing_v1 WHERE started<?)""", (cutoff,))
            db.execute("""DELETE FROM collab_reads_v1 WHERE stamp IN
                          (SELECT stamp FROM collab_timing_v1 WHERE started<?)""", (cutoff,))
            db.execute("DELETE FROM collab_timing_v1 WHERE started<?", (cutoff,))
            size = len(task.encode("utf-8"))
            created = db.execute("""INSERT OR IGNORE INTO collab_timing_v1(stamp,provider,kind,started,task_bytes)
                                    VALUES(?,?,?,?,?)""", (stamp, provider, kind(task), now, size)).rowcount
            if created:
                context_size = _byte_size(context)
                if type(material_bytes) is not int or not 0 <= material_bytes <= size + (context_size or 0):
                    material_bytes = None
                db.execute("""INSERT OR IGNORE INTO collab_observed_v1(stamp,context_bytes,material_bytes)
                              VALUES(?,?,?)""", (stamp, context_size, material_bytes))
        elif stage in ("dispatched", "queued", "running"):
            _observe(db, stamp, stage, now)
        elif stage == "read":
            # Count an actual provider read, never a replay of a stored result.
            db.execute("""INSERT INTO collab_reads_v1(stamp,reads)
                          SELECT stamp,1 FROM collab_timing_v1
                          WHERE stamp=? AND started<=? AND finished IS NULL
                          ON CONFLICT(stamp) DO UPDATE SET reads=reads+1""", (stamp, now))
        elif stage == "review":
            db.execute("""UPDATE collab_timing_v1 SET reviewed=?
                          WHERE stamp=? AND reviewed IS NULL AND finished<=?""", (now, stamp, now))
        elif stage == "finish" and outcome in ("returned", "limited", "failed", "not_submitted"):
            # Recovery and multiple readers cannot increment a count twice.
            first = db.execute("""UPDATE collab_timing_v1 SET finished=?, outcome=?
                                  WHERE stamp=? AND finished IS NULL AND started<=?""",
                               (now, outcome, stamp, now)).rowcount
            updated = 0
            values = clean_usage(usage)
            if outcome == "returned" and values:
                # A later verified job read may supply previously absent usage.
                clauses = ", ".join(k + "=?" for k in FIELDS)
                checks = " AND ".join(k + " IS NULL" for k in FIELDS)
                updated = db.execute(f"UPDATE collab_timing_v1 SET {clauses} WHERE stamp=? AND outcome='returned' AND {checks}",
                           [values.get(k) for k in FIELDS] + [stamp]).rowcount
            if first and outcome == "returned" and output is not None:
                elapsed = fetch_ms if type(fetch_ms) is int and 0 <= fetch_ms <= _LIMIT else None
                db.execute("UPDATE collab_observed_v1 SET output_bytes=?,fetch_ms=? WHERE stamp=?",
                           (_byte_size(output), elapsed, stamp))
            if outcome == "returned" and (first or updated):
                flags = _regressions(db, stamp)
                if flags:
                    db.execute("""INSERT INTO collab_reads_v1(stamp, flags) VALUES (?,?)
                                  ON CONFLICT(stamp) DO UPDATE SET flags=flags | excluded.flags""", (stamp, flags))
    except (sqlite3.Error, ValueError, TypeError, AttributeError, OverflowError):
        # Legacy ledger or unsupported statistics table. Never change receipt semantics.
        return


def outcome(status, code=None):
    if status in ("queued", "running", "submission_uncertain", "uncertain", "dispatching", "cancelling"):
        return None
    if status == "rate_limited" or code in ("rate_limited", "quota_exceeded", "provider_busy"):
        return "limited"
    if status == "not_submitted":
        return "not_submitted"
    return "returned" if status in ("succeeded", "awaiting_review") else "failed"


def _valid(n):
    return type(n) is int and 0 <= n <= _LIMIT


def _regressions(db, stamp):
    """Compare bounded, completed, non-overlapping observations. Do not infer missing usage."""
    fields = "finished-started,reads,total_tokens,input_tokens,output_tokens,task_bytes,context_bytes"
    tables = """collab_timing_v1 AS t LEFT JOIN collab_observed_v1 USING(stamp)
                LEFT JOIN collab_reads_v1 USING(stamp)"""
    current = db.execute(f"""SELECT {fields}, provider,kind,started,t.rowid FROM {tables}
                             WHERE stamp=? AND outcome='returned'""", (stamp,)).fetchone()
    if not current:
        return 0
    # An unknown payload size cannot establish a like-for-like comparison.
    if not _valid(current[5]) or not _valid(current[6]):
        return 0
    provider, category, start, rowid = current[7:]
    prior = db.execute(f"""SELECT {fields} FROM {tables}
        WHERE provider=? AND kind=? AND outcome='returned' AND started BETWEEN ? AND ?
        AND finished BETWEEN started AND ? AND t.rowid < ?
        ORDER BY started DESC, t.rowid DESC LIMIT 20""",
                       (provider, category, start - 7*DAY, start, start, rowid))
    # Material bytes are already included in the task and context.
    size = current[5] + current[6]
    samples = [row for row in prior if _valid(row[5]) and _valid(row[6])
               and abs(row[5] + row[6] - size) <= max(64, size // 4)]

    def higher(index, factor, margin):
        value = current[index]
        valid = [row[index] for row in samples if _valid(row[index])]
        if not _valid(value) or len(valid) < 3:
            return False
        baseline = statistics.median(valid)
        return value >= max(factor * baseline, baseline + margin)

    # Some clients only report components. Compare like fields individually,
    # never add them or present a component as a verified total.
    token_fields = (2,) if _valid(current[2]) else (3, 4)
    flags = (higher(0, 2, 1000), higher(1, 2, 4), any(higher(index, 1.5, 128) for index in token_fields))
    return sum(1 << i for i, triggered in enumerate(flags) if triggered)


def _names(flags):
    return [name for i, name in enumerate(_FLAGS) if flags & (1 << i)]


def warnings(db, provider, task_id):
    """Fixed codes only. Old databases and unavailable diagnostics cannot affect a receipt."""
    if provider in PROVIDERS:
        try:
            row = db.execute("SELECT flags FROM collab_reads_v1 WHERE stamp=?",
                             (_stamp(provider, task_id),)).fetchone()
            if row and _valid(row[0]):
                return _names(row[0])
        except (sqlite3.Error, AttributeError, TypeError, ValueError):
            pass
    return []


def _summary(samples):
    if not samples:
        return {"samples": 0, "median_ms": None, "p95_ms": None}
    samples.sort()
    n = len(samples)
    middle = samples[n // 2] if n % 2 else (samples[n // 2 - 1] + samples[n // 2]) / 2
    return {"samples": n, "median_ms": middle, "p95_ms": samples[(95 * n - 1) // 100]}


_OUTCOMES = ("returned", "limited", "failed", "not_submitted")
_MEASURES = (*FIELDS, "task_bytes", "context_bytes", "material_bytes",
             "task_bytes+context_bytes", "output_bytes")


@lru_cache(maxsize=4)
def _aggregates(observed, reads):
    # Keep each sum below SQLite's signed 64-bit limit, even for maximal
    # validated counters. Only the exact percentile samples leave SQL.
    columns = ["provider", "count(*)", "sum(outcome IS NULL)"]
    columns.extend(f"sum(outcome='{label}')" for label in _OUTCOMES)
    for field in _MEASURES:
        condition = f"typeof({field})='integer' AND {field} BETWEEN 0 AND {_LIMIT}"
        if field == "output_bytes":
            condition += " AND outcome='returned'"
        elif field == "task_bytes+context_bytes":
            condition += " AND task_bytes>=0 AND context_bytes>=0"
        columns.extend((f"sum({field}) FILTER (WHERE {condition})", f"count(*) FILTER (WHERE {condition})"))
    for first, last in (("started", "dispatched"), ("queued", "running"), ("started", "running"),
                        ("running", "finished"), ("started", "finished"), ("finished", "reviewed")):
        extra = " AND outcome='returned'" if last == "finished" else ""
        columns.append(f"""group_concat({last}-{first}) FILTER (WHERE {first}>=started
                        AND {last} BETWEEN {first} AND :now AND typeof({first})='integer'
                        AND typeof({last})='integer'{extra})""")
    columns.extend(f"""group_concat({key}) FILTER (WHERE outcome='returned'
                    AND typeof({key})='integer' AND {key} BETWEEN 0 AND {_LIMIT})""" for key in ("fetch_ms", "reads"))
    columns.extend(f"max(flags & {1 << i})" for i in range(len(_FLAGS)))
    join = ("LEFT JOIN collab_observed_v1 USING(stamp)" if observed else
            """CROSS JOIN (SELECT NULL AS dispatched,NULL AS queued,NULL AS running,NULL AS context_bytes,
                           NULL AS material_bytes,NULL AS output_bytes,NULL AS fetch_ms)""")
    counters = ("LEFT JOIN collab_reads_v1 USING(stamp)" if reads else
                "CROSS JOIN (SELECT NULL AS reads,0 AS flags)")
    return f"""SELECT {", ".join(columns)} FROM collab_timing_v1 AS t {join} {counters}
               WHERE started BETWEEN :since AND :now AND provider IN ('claude','grok')
               GROUP BY provider, (t.rowid >> 9)"""


def _details(chunks):
    totals = [0] * (2 + len(_OUTCOMES) + 2 * len(_MEASURES))
    values = {k: [] for k in (*_PHASES, "fetch", "reads")}
    flags = 0
    for row in chunks:
        for i, value in enumerate(row[1:len(totals)+1]):
            totals[i] += value or 0
        for field, sample in zip(values, row[len(totals)+1:]):
            if sample:
                values[field].extend(map(int, sample.split(",")))
        for mask in row[-len(_FLAGS):]:
            flags |= mask or 0
    start = 2 + len(_OUTCOMES)
    coverage = dict(zip((*FIELDS, *_BYTES), totals[start+1::2]))
    counts = {key: value if coverage[key] else None
              for key, value in zip(coverage, totals[start::2])}
    summaries = {k: _summary(values[k]) for k in _PHASES}
    comparable = {k: summaries[k]["median_ms"] for k in ("dispatch", "queue", "after_running", "review")
                  if summaries[k]["samples"] >= 3}
    slowest = None
    if len(comparable) >= 2 and list(comparable.values()).count(max(comparable.values())) == 1:
        slowest = max(comparable, key=comparable.get)
    times, reads = values["to_result"], values["reads"]
    summary = _summary(reads)
    return {
        "reservations": totals[0], "task_bytes": counts["task"], "unresolved": totals[1],
        "outcomes": dict(zip(_OUTCOMES, totals[2:start])),
        "median_observed_ms": summaries["to_result"]["median_ms"],
        "mean_observed_ms": round(sum(times)/len(times), 2) if times else None,
        "median_to_review_ms": summaries["review"]["median_ms"],
        "byte_totals": {k: counts[k] for k in _BYTES}, "byte_samples": {k: coverage[k] for k in _BYTES},
        "reported_tokens": {k: counts[k] for k in FIELDS}, "reported_samples": {k: coverage[k] for k in FIELDS},
        "fetch": _summary(values["fetch"]), "phases": summaries, "slowest_observed_phase": slowest,
        "reads": {"total": sum(reads) if reads else None, "samples": len(reads),
                  "median": summary["median_ms"], "p95": summary["p95_ms"]},
        "warnings": _names(flags),
    }


def history(db, days):
    if type(days) is not int or not 1 <= days <= 30:
        raise ValueError("invalid history window")
    now = _ms()
    report = {"days": days, "providers": {}}
    tables = {row[0] for row in db.execute("""SELECT name FROM sqlite_master WHERE type='table'
              AND name IN ('collab_timing_v1','collab_observed_v1','collab_reads_v1')""")}
    if "collab_timing_v1" not in tables:
        return report
    sql = _aggregates("collab_observed_v1" in tables, "collab_reads_v1" in tables)
    chunks = {p: [] for p in PROVIDERS}
    for row in db.execute(sql, {"since": now-days*DAY, "now": now}):
        chunks[row[0]].append(row)
    for provider, rows in chunks.items():
        if rows:
            report["providers"][provider] = _details(rows)
    return report


def _recent(db, provider, category, now):
    condition = "AND kind=?" if category else ""
    args = (provider, category) if category else (provider,)
    rows = db.execute(f"""SELECT finished-started FROM collab_timing_v1
        WHERE provider=? {condition} AND started BETWEEN ? AND ? AND outcome='returned'
        AND finished BETWEEN started AND ? ORDER BY started DESC,rowid DESC LIMIT 20""",
                      (*args, now-7*DAY, now, now)).fetchall()
    if len(rows) >= 3:
        return statistics.median([r[0] for r in rows])
    return None


def estimate(db, provider, category):
    """One indexed top-N lookup, in milliseconds, usable on a read-only connection."""
    if provider not in PROVIDERS or (category is not None and category not in KINDS):
        return None
    try:
        return _recent(db, provider, category, _ms())
    except (sqlite3.Error, AttributeError, TypeError, ValueError, OverflowError):
        return None


class _Timings(dict):
    """Keep the public provider-to-median map. Penalties are local scheduling inputs only."""
    def __init__(self):
        super().__init__()
        self.penalties = {}


def timings(db, category):
    """Use only recent observations. No timestamp, ID or raw row leaves this function."""
    if category not in KINDS:
        raise ValueError("unknown kind")
    result = _Timings()
    now = _ms()
    try:
        for provider in PROVIDERS:
            median = _recent(db, provider, category, now)
            if median is not None:
                result[provider] = median
            count, failures = db.execute("""SELECT count(*),sum(outcome!='returned') FROM (
                SELECT outcome FROM collab_timing_v1 WHERE provider=? AND kind=?
                AND outcome IN ('returned','limited','failed') AND started BETWEEN ? AND ?
                AND finished BETWEEN started AND ? ORDER BY started DESC,rowid DESC LIMIT 20)""",
                (provider, category, now-7*DAY, now, now)).fetchone()
            if count >= 3:
                # With three clean observations as prior, cap the extra cost below 100%.
                result.penalties[provider] = failures / (count + 3)
    except sqlite3.Error:
        return {}
    return result


def poll_delay(db, provider, category, elapsed_seconds, default_seconds):
    """Cadence hint only. The caller must still cap the wait at the original deadline."""
    if ((provider is not None and provider not in PROVIDERS)
            or (category is not None and category not in KINDS)
            or type(default_seconds) not in (int, float) or not 0 < default_seconds < float("inf")
            or type(elapsed_seconds) not in (int, float) or not 0 <= elapsed_seconds < float("inf")):
        return default_seconds
    try:
        now = _ms()
        # A pair needs comparable samples for both legs. Otherwise a slow
        # member's history could hide an early reply from the unknown peer.
        estimates = [_recent(db, p, category, now) for p in ((provider,) if provider else PROVIDERS)]
        if any(m is None or m <= 0 for m in estimates):
            return default_seconds
        expected = min(estimates) / 1000
    except (sqlite3.Error, AttributeError, TypeError, ValueError, OverflowError):
        return default_seconds
    remaining = expected - elapsed_seconds
    return cadence(remaining, default_seconds)


def cadence(remaining, default_seconds):
    """Bounded polling interval in seconds, also usable with a cached estimate."""
    if (type(remaining) not in (int, float) or not -0.5 <= remaining < float("inf")
            or type(default_seconds) not in (int, float) or not 0.1 <= default_seconds < float("inf")):
        return default_seconds
    # Approach the median 200 ms early, briefly sample at 100 ms,
    # then increase spacing as the estimate becomes less useful.
    return min(2.0, max(0.1, remaining - 0.2, 0.1 - remaining))


def _capacity(info):
    """Use the most restrictive observed headroom. Unknown capacity never becomes a slot."""
    load = info.get("local_active", info.get("local_active_jobs", info.get("inflight_count", 0)))
    slots = []
    for key in ("available_slots", "local_available_slots"):
        if key in info and info[key] is not None:
            slots.append(info[key] if type(info[key]) is int else 0)
    for active, limit in (("local_active", "local_limit"), ("local_active_jobs", "local_max_concurrency"),
                          ("inflight_count", "max_concurrency")):
        if active in info and limit in info:
            n, maximum = info[active], info[limit]
            slots.append(maximum - n if type(n) is int and type(maximum) is int and n >= 0 else 0)
    return (load if type(load) is int and load >= 0 else 0), min(slots, default=None)


def schedule(providers, category, recent):
    """Rank only within a pre-approved equivalence class, never change an assignment."""
    available, blocked, capacity = [], [], {}
    for p, info in providers.items():
        if p not in PROVIDERS:
            continue
        capacity[p] = _capacity(info)
        slots = capacity[p][1]
        unavailable = (info.get("configured") is False or info.get("ready") is False
                       or info.get("ok") is False or info.get("loggedIn") is False
                       or info.get("probe_failed") or info.get("setup_issue") or info.get("error")
                       or slots is not None and slots <= 0)
        (blocked if unavailable else available).append(p)
    comparable = len(available) == 2 and all(p in recent for p in available)
    known = all(capacity[p][1] is not None for p in available)
    penalties = getattr(recent, "penalties", {})
    reliable = len(available) == 2 and all(p in penalties for p in available)

    def rank(p):
        load, slots = capacity[p]
        # Unknown headroom preserves the old load-first fallback. A free
        # slot never grants eligibility and extra slots have diminishing weight.
        price = max(1, recent[p]) if comparable else 1
        if reliable:
            price *= 1 + penalties[p]
        if known:
            if not comparable and not reliable:
                return (0, load / (load + slots))
            return (0, price * (1 + 0.25 * load / (load + slots) + 0.15 / slots))
        return (load, price)
    return {"kind": category, "check_order": sorted(available, key=rank), "blocked": blocked,
            "used_history": comparable or reliable, "advisory_only": True, "dispatched": False}


REVIEW_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "scope": {"type": "string", "maxLength": 256},
        "units": {"type": "array", "minItems": 1, "maxItems": 100,
                  "items": {"type": "object", "required": ["id"], "additionalProperties": False,
                            "oneOf": [{"required": ["text"]}, {"required": ["sha256"]}],
                            "properties": {"id": {"type": "string"}, "text": {"type": "string"},
                                           "sha256": {"type": "string", "pattern": "^[a-f0-9]{64}$",
                                                      "description": "Exact accepted manifest.units[id], unchanged only."},
                                           "requires": {"type": "array", "items": {"type": "string"}},
                                           "mandatory": {"type": "boolean"}}}},
        "baseline": {"type": "object"},
        "accepted_same_scope": {"type": "boolean"},
        "self_contained": {"type": "boolean"},
    }, "required": ["scope", "units"],
    "description": "Local preview. Keep all unit IDs and dependencies. Supply text or its verified baseline sha256. "
                   "For needs_originals, provide missing_ids as text before any review.",
}


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def review_pack(data):
    """Plan affected content, never authorize reuse, transmit text or waive full-source rules."""
    if not isinstance(data, dict) or data.keys() - REVIEW_SCHEMA["properties"].keys():
        raise ValueError
    units, scope = data.get("units"), data.get("scope")
    if (not isinstance(units, list) or not 1 <= len(units) <= 100 or not isinstance(scope, str)
            or not scope.strip() or len(scope) > 256
            or any(type(data.get(k, False)) is not bool for k in ("accepted_same_scope", "self_contained"))):
        raise ValueError
    bodies, graph, required, references = {}, {}, set(), {}
    for unit in units:
        if not isinstance(unit, dict) or unit.keys() - {"id", "text", "sha256", "requires", "mandatory"}:
            raise ValueError
        key, text, deps = unit.get("id"), unit.get("text"), unit.get("requires", [])
        if (not isinstance(key, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,48}", key) or key in bodies
                or ("text" in unit) == ("sha256" in unit)
                or not isinstance(deps, list) or len(deps) > 100 or not all(isinstance(d, str) for d in deps)
                or len(set(deps)) != len(deps) or type(unit.get("mandatory", False)) is not bool):
            raise ValueError
        if "sha256" in unit:
            digest = unit["sha256"]
            if not isinstance(digest, str) or not re.fullmatch("[a-f0-9]{64}", digest):
                raise ValueError
            references[key] = digest
        elif not isinstance(text, str) or not text.strip():
            raise ValueError
        graph[key], bodies[key] = deps, text
        if unit.get("mandatory"):
            required.add(key)
    if sum(len(v.encode()) for v in bodies.values() if v is not None) > 100000 or any(
            d not in bodies for deps in graph.values() for d in deps):
        raise ValueError
    manifest = {"layout": _digest([scope, list(graph.items()), sorted(required)]),
                "units": {k: _digest(v) if v is not None else references[k] for k, v in bodies.items()}}
    old = data.get("baseline")
    full = set(bodies)
    delta = (data.get("accepted_same_scope") is True and data.get("self_contained") is True
             and isinstance(old, dict) and old.get("layout") == manifest["layout"]
             and isinstance(old.get("units"), dict) and old["units"].keys() == full
             and all(isinstance(v, str) and re.fullmatch("[a-f0-9]{64}", v) for v in old["units"].values())
             and all(old["units"][k] == digest for k, digest in references.items()))
    selected = full.copy()
    if delta:
        selected = {k for k in bodies if manifest["units"][k] != old["units"][k]}
        # A changed dependency invalidates all consumers. Include the full
        # prerequisites of affected consumers, without treating those as edits.
        while True:
            more = {k for k, deps in graph.items() if selected.intersection(deps)}
            if not more - selected:
                break
            selected.update(more)
        if selected:
            selected.update(required)
        while True:
            more = {d for k in selected for d in graph[k]}
            if not more - selected:
                break
            selected.update(more)
    # The host verifies acceptance and current source identity. A digest
    # cannot replace the original inside a review or create a new baseline.
    missing = [k for k in references if k in selected]
    if missing:
        return {"mode": "needs_originals", "missing_ids": missing, "units": [],
                "dispatched": False, "host_review_required": True}
    packed, seen = [], {}
    for key, body in bodies.items():
        if key not in selected:
            continue
        item = {"id": key, "requires": graph[key]}
        if body in seen and len(body.encode()) > 80:
            item["same_text_as"] = seen[body]
        else:
            seen[body] = key
            item["text"] = body
        packed.append(item)
    return {"mode": ("unchanged" if not selected else "incremental" if selected != full else "full"),
            "units": packed, "manifest": manifest, "dispatched": False, "host_review_required": True}


def material_refs(materials):
    """Alias only exact duplicate source bodies; preserve order, attribution and IDs."""
    seen, result = {}, []
    for item in materials:
        body = item["content"]
        if body in seen and len(body.encode()) > 128:
            result.append({**item, "content": {"same_text_as": seen[body]}})
        else:
            result.append(item)
            seen[body] = item["id"]
    return result
