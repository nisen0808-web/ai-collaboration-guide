"""Local timing and review helpers. Never route, approve, store text or contact a client."""
from __future__ import annotations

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
            cutoff = now - 30*DAY
            db.execute("""DELETE FROM collab_observed_v1 WHERE stamp IN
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
        elif stage == "review":
            db.execute("""UPDATE collab_timing_v1 SET reviewed=?
                          WHERE stamp=? AND reviewed IS NULL AND finished<=?""", (now, stamp, now))
        elif stage == "finish" and outcome in ("returned", "limited", "failed", "not_submitted"):
            # Recovery and multiple readers cannot increment a count twice.
            first = db.execute("""UPDATE collab_timing_v1 SET finished=?, outcome=?
                                  WHERE stamp=? AND finished IS NULL AND started<=?""",
                               (now, outcome, stamp, now)).rowcount
            values = clean_usage(usage)
            if outcome == "returned" and values:
                # A later verified job read may supply previously absent usage.
                clauses = ", ".join(k + "=?" for k in FIELDS)
                checks = " AND ".join(k + " IS NULL" for k in FIELDS)
                db.execute(f"UPDATE collab_timing_v1 SET {clauses} WHERE stamp=? AND outcome='returned' AND {checks}",
                           [values.get(k) for k in FIELDS] + [stamp])
            if first and outcome == "returned" and output is not None:
                elapsed = fetch_ms if type(fetch_ms) is int and 0 <= fetch_ms <= _LIMIT else None
                db.execute("UPDATE collab_observed_v1 SET output_bytes=?,fetch_ms=? WHERE stamp=?",
                           (_byte_size(output), elapsed, stamp))
    except (sqlite3.Error, ValueError, TypeError, AttributeError):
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


def _summary(samples):
    if not samples:
        return {"samples": 0, "median_ms": None, "p95_ms": None}
    samples.sort()
    # Nearest rank. For small sets p95 may just be the maximum.
    return {"samples": len(samples), "median_ms": statistics.median(samples),
            "p95_ms": samples[(95 * len(samples) - 1) // 100]}


def _details(rows, now):
    phases = {k: [] for k in _PHASES}
    reads = []
    totals = dict.fromkeys(_BYTES, 0)
    coverage = dict.fromkeys(_BYTES, 0)

    def count(field, size):
        if type(size) is int and 0 <= size <= _LIMIT:
            totals[field] += size
            coverage[field] += 1

    def duration(field, a, b):
        if type(a) is int and type(b) is int and started <= a <= b <= now:
            phases[field].append(b - a)

    for row in rows:
        outcome, started, finished, reviewed, size = row[2:7]
        dispatched, queued, running, context, materials, output, fetch = row[-7:]
        count("task", size)
        count("context", context)
        count("material", materials)
        if type(context) is int and context >= 0:
            count("task_with_context", size + context)
        if outcome == "returned":
            count("output", output)
            if type(fetch) is int and 0 <= fetch <= _LIMIT:
                reads.append(fetch)
            duration("to_result", started, finished)
            duration("after_running", running, finished)
        duration("dispatch", started, dispatched)
        duration("queue", queued, running)
        duration("to_running", started, running)
        duration("review", finished, reviewed)

    summaries = {k: _summary(v) for k, v in phases.items()}
    # Compare observed stages only. Never report overlapping end-to-end
    # totals or classify an unobserved stage as zero latency.
    comparable = {k: summaries[k]["median_ms"] for k in ("dispatch", "queue", "after_running", "review")
                  if summaries[k]["samples"] >= 3}
    slowest = None
    if len(comparable) >= 2:
        top = max(comparable.values())
        if list(comparable.values()).count(top) == 1:
            slowest = max(comparable, key=comparable.get)
    return {"byte_totals": {k: n if coverage[k] else None for k, n in totals.items()},
            "byte_samples": coverage, "fetch": _summary(reads), "phases": summaries, "slowest_observed_phase": slowest}


def history(db, days):
    if type(days) is not int or not 1 <= days <= 30:
        raise ValueError("invalid history window")
    now = _ms()
    report = {"days": days, "providers": {}}
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='collab_timing_v1'").fetchone():
        return report
    observed = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='collab_observed_v1'").fetchone()
    fields = ("dispatched,queued,running,context_bytes,material_bytes,output_bytes,fetch_ms" if observed
              else "NULL,NULL,NULL,NULL,NULL,NULL,NULL")
    join = "LEFT JOIN collab_observed_v1 USING(stamp)" if observed else ""
    data = db.execute(f"""SELECT provider,kind,outcome,started,finished,reviewed,task_bytes,{_FIELDS},{fields}
                          FROM collab_timing_v1 {join} WHERE started BETWEEN ? AND ? ORDER BY started""",
                      (now-days*DAY, now)).fetchall()
    for p in PROVIDERS:
        rows = [r for r in data if r[0] == p]
        if not rows:
            continue
        times = [r[4]-r[3] for r in rows if r[2] == "returned" and r[3] <= r[4] <= now]
        reviews = [r[5]-r[4] for r in rows if r[5] is not None and r[4] <= r[5] <= now]
        totals, coverage = {}, {}
        for index, key in enumerate(FIELDS, start=7):
            counts = [r[index] for r in rows if type(r[index]) is int and 0 <= r[index] <= _LIMIT]
            totals[key] = sum(counts) if counts else None
            coverage[key] = len(counts)
        report["providers"][p] = {
            "reservations": len(rows), "task_bytes": sum(r[6] for r in rows),
            "outcomes": {label: sum(r[2] == label for r in rows) for label in
                         ("returned", "limited", "failed", "not_submitted")},
            "unresolved": sum(r[2] is None for r in rows),
            "median_observed_ms": statistics.median(times) if times else None,
            "mean_observed_ms": round(sum(times)/len(times), 2) if times else None,
            "median_to_review_ms": statistics.median(reviews) if reviews else None,
            **_details(rows, now),
            "reported_tokens": totals, "reported_samples": coverage,
        }
    return report


def _recent(db, provider, category, now):
    condition = "AND kind=?" if category else ""
    args = (provider, category) if category else (provider,)
    rows = db.execute(f"""SELECT finished-started FROM collab_timing_v1
        WHERE provider=? {condition} AND started BETWEEN ? AND ? AND outcome='returned'
        AND finished BETWEEN started AND ? ORDER BY started DESC LIMIT 20""",
                      (*args, now-7*DAY, now, now)).fetchall()
    if len(rows) >= 3:
        return statistics.median([r[0] for r in rows])
    return None


def timings(db, category):
    """Use only recent observations. No timestamp, ID or raw row leaves this function."""
    if category not in KINDS:
        raise ValueError("unknown kind")
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='collab_timing_v1'").fetchone():
        return {}
    now = _ms()
    return {p: median for p in PROVIDERS if (median := _recent(db, p, category, now)) is not None}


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


def schedule(providers, category, recent):
    """Rank only within a pre-approved equivalence class, never change an assignment."""
    available, blocked = [], []
    for p, info in providers.items():
        if p not in PROVIDERS:
            continue
        slots = info.get("available_slots", info.get("local_available_slots"))
        unavailable = (info.get("configured") is False or info.get("ready") is False
                       or info.get("ok") is False or info.get("loggedIn") is False
                       or info.get("probe_failed") or info.get("setup_issue") or info.get("error")
                       or slots == 0 or any(type(info.get(a)) is int and type(info.get(b)) is int
                           and info[a] >= info[b] for a, b in (("local_active", "local_limit"),
                                                              ("local_active_jobs", "local_max_concurrency"))))
        (blocked if unavailable else available).append(p)
    comparable = len(available) == 2 and all(p in recent for p in available)
    def rank(p):
        info = providers[p]
        load = info.get("local_active", info.get("local_active_jobs", info.get("inflight_count", 0)))
        return (load if type(load) is int else 0, recent[p] if comparable else 0)
    return {"kind": category, "check_order": sorted(available, key=rank), "blocked": blocked,
            "used_history": comparable, "advisory_only": True, "dispatched": False}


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
