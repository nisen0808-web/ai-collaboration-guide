"""Offline review planning. All source material and manifests are synthetic."""
import copy
import json
import unittest

import collab_perf
import cost_review


def size(data):
    return len(json.dumps({"review_pack": data}, ensure_ascii=False, separators=(",", ":")).encode())


def example(other, *, changed=True):
    units = [
        dict(id="rule", mandatory=True, text="always", requires=["prior"]),
        dict(id="prior", text="背景" * 30),
        dict(id="base", text="source " * 20),
        dict(id="draft", text="old text", requires=["base"]),
        dict(id="dependent", text="source " * 20, requires=["draft"]),
        dict(id="short", text="x"),
        dict(id="other", text=other),
    ]
    data = dict(scope="example", units=units)
    baseline = collab_perf.review_pack(data)["manifest"]
    if changed:
        units[3]["text"] = 'new "text"\n与原版不同'
    return dict(data, baseline=baseline, self_contained=True, accepted_same_scope=True)


class CostReview(unittest.TestCase):
    def test_default_is_compatible_and_opt_in_is_strict(self):
        request = example("tiny")
        legacy = collab_perf.review_pack(request)
        self.assertNotIn("optimize", collab_perf.REVIEW_SCHEMA["properties"])
        self.assertEqual(legacy["mode"], "incremental")
        self.assertEqual(cost_review.preview(request), legacy)
        self.assertEqual(cost_review.preview(dict(request, optimize=False)), legacy)
        for bad in (1, 0, None, "true", [], {}):
            with self.assertRaises(ValueError):
                cost_review.preview(dict(request, optimize=bad))
        with self.assertRaises(ValueError):
            cost_review.preview(dict(request, optimize=True, verified=True))

    def test_short_text_beats_manifest_and_no_unit_is_dropped(self):
        request = dict(example("tiny"), optimize=True)
        full = dict(scope=request["scope"], units=request["units"])
        planned = cost_review.prepare(request)
        self.assertEqual(planned, full)
        result = cost_review.preview(request)
        cost = result.pop("cost")
        self.assertEqual(result, collab_perf.review_pack(full))
        self.assertEqual(cost, dict(choice="full", full_bytes=size(full),
                         incremental_bytes=size({k: v for k, v in request.items() if k != "optimize"}),
                         saved_bytes=0, reference_ids=[]))

    def test_mixed_text_keeps_all_dependencies_and_counts_exact_bytes(self):
        original = example('分组"\\\n' * 200)
        request = dict(copy.deepcopy(original), optimize=True)
        request["baseline"]["extra"] = "discard caller metadata"
        planned = cost_review.prepare(request)
        self.assertEqual(request["units"], original["units"])
        expected = copy.deepcopy(original)
        expected["units"][-1] = dict(id="other", sha256=original["baseline"]["units"]["other"])
        self.assertEqual(planned, expected)
        result = cost_review.preview(request)
        cost = result.pop("cost")
        full_size = size(dict(scope=original["scope"], units=original["units"]))
        self.assertGreater(full_size, size(expected))
        self.assertEqual(cost, dict(choice="incremental", full_bytes=full_size, incremental_bytes=size(expected),
                                   saved_bytes=full_size - size(expected), reference_ids=["other"]))
        self.assertEqual(result, collab_perf.review_pack(planned))
        self.assertEqual(result, collab_perf.review_pack(original))
        self.assertTrue(result["host_review_required"])
        self.assertFalse(result["dispatched"])
        self.assertEqual([u["id"] for u in result["units"]], ["rule", "prior", "base", "draft", "dependent"])
        self.assertEqual(result["units"][-1]["same_text_as"], "base")
        self.assertNotIn("分组", json.dumps(result, ensure_ascii=False))

    def test_layout_or_permission_changes_force_all_originals(self):
        original = example("long" * 1000)
        for change in (dict(scope="new"), dict(accepted_same_scope=False), dict(self_contained=False),
                       dict(baseline={}), dict(units=original["units"][:-1]),
                       dict(units=[dict(original["units"][0], mandatory=False)] + original["units"][1:])):
            request = dict(original, **change, optimize=True)
            planned = cost_review.prepare(request)
            self.assertEqual(planned, dict(scope=request["scope"], units=request["units"]))
            self.assertEqual(cost_review.preview(request)["mode"], "full")

    def test_unchanged_and_missing_sources_keep_legacy_guards(self):
        data = example("long" * 1000, changed=False)
        self.assertEqual(cost_review.preview(dict(data, optimize=True)), collab_perf.review_pack(data))
        data["units"][3]["text"] = "revision"
        for key in ["rule", "base", "dependent", "other"]:
            record = next(u for u in data["units"] if u["id"] == key)
            del record["text"]
            record["sha256"] = data["baseline"]["units"][key]
        optimized = dict(data, optimize=True)
        self.assertEqual(cost_review.prepare(optimized), data)
        result = cost_review.preview(optimized)
        self.assertEqual(result, collab_perf.review_pack(data))
        self.assertEqual(result["missing_ids"], ["rule", "base", "dependent"])
        self.assertNotIn("manifest", result)
        data["units"][-1]["sha256"] = "0" * 64
        self.assertIn("other", cost_review.preview(optimized)["missing_ids"])

    def test_size_budget_is_strict_and_never_guesses_unknown_costs(self):
        self.assertFalse(cost_review.choose(91, 81, 10))
        self.assertTrue(cost_review.choose(92, 81, 10))
        self.assertTrue(cost_review.choose_timeline(30, 2, 100, 2799))
        self.assertFalse(cost_review.choose_timeline(30, 2, 100, 2800))
        self.assertFalse(cost_review.choose_timeline(30, 30, 100, 0))
        for bad in (-1, True, 1.0, None, "1"):
            self.assertFalse(cost_review.choose(10, bad, 1))
            self.assertFalse(cost_review.choose_timeline(30, bad, 100, 0))
            self.assertFalse(cost_review.choose_timeline(30, 1, 100, bad))
