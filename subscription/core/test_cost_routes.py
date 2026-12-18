"""Synthetic request previews. No client, provider or ledger."""
import unittest

import mcp_stdio
from coordinator import InputError
from test_cost_review import example
from test_post_diff import manifest


class CostRoutes(unittest.TestCase):
    def setUp(self):
        self.plan = manifest()
        self.rows = self.plan["current"]
        self.ids = [pair[0] for pair in self.rows]
        self.timeline_schema = self.schema("collab_status")["post_diff"]

    def schema(self, name):
        tool = next(t for t in mcp_stdio.TOOLS if t["name"] == name)
        return tool["inputSchema"]["properties"]

    def review(self, data):
        return mcp_stdio._tool_call(None, "collab_status", dict(review_pack=data))["review"]

    def timeline(self, **options):
        args = dict(post_diff=dict(self.plan, **options))
        out = mcp_stdio._tool_call(None, "collab_status", args)["post_diff"]
        self.assertFalse(out["latest_verified"] or out["reading_verified"])
        return out

    def test_mixed_or_invalid_previews_are_rejected(self):
        with self.assertRaises(InputError):
            mcp_stdio._tool_call(None, "collab_status", dict(review_pack=example("x"), post_diff=self.plan))
        with self.assertRaises(InputError):
            self.review(dict(example("x"), optimize=1))

    def test_selected_review_and_exposed_schema(self):
        schema = self.schema("collab_status")["review_pack"]
        self.assertEqual(schema["properties"]["optimize"]["type"], "boolean")
        self.assertNotIn("optimize", schema["required"])
        for body, choice in (("tiny", "full"), ("长段" * 200, "incremental")):
            request = dict(example(body), optimize=True)
            output = self.review(request)
            self.assertEqual(output["mode"], choice)
            self.assertEqual(output["cost"]["choice"], choice)
            self.assertFalse(output["dispatched"])
            self.assertTrue(output["host_review_required"])
            self.assertIn("rule", [u["id"] for u in output["units"]])
            self.assertIn("base", [u["id"] for u in output["units"]])

    def test_advice_changes_no_reading_or_fetch_requirement(self):
        self.assertNotIn("cost_hint", self.timeline_schema["required"])
        hint_schema = self.timeline_schema["properties"]["cost_hint"]
        self.assertEqual(set(hint_schema["required"]), {"item_bytes", "overhead_bytes"})
        initial = self.timeline()
        self.assertEqual(self.ids, [v for chunk in initial["reading_batches"] for v in chunk])
        costly = self.timeline(cost_hint=dict(item_bytes=100, overhead_bytes=3000))
        estimate = costly.pop("cost_hint")
        self.assertEqual(estimate, dict(choice="full", advisory_only=True, estimated_full_bytes=3000,
                                        estimated_incremental_bytes=3000))
        self.assertEqual(costly, initial)
        self.rows[0][1] = None
        original = self.timeline()
        self.assertEqual(original["detail_ids"], self.ids[:1])
        self.assertEqual(original["reading_batches"], [])
        cheap = self.timeline(cost_hint=dict(item_bytes=1000, overhead_bytes=3000))
        self.assertEqual(cheap.pop("cost_hint"), dict(choice="incremental", advisory_only=True,
                         estimated_full_bytes=30000, estimated_incremental_bytes=4000))
        self.assertEqual(cheap, original)

    def test_bad_hints_or_missing_authority_never_allow_reuse(self):
        hint = dict(item_bytes=1024, overhead_bytes=4000)
        for malformed in (None, {}, dict(hint, overhead_bytes=True), dict(hint, item_bytes=0),
                          dict(hint, overhead_bytes=-1), dict(hint, unrelated=True),
                          dict(hint, item_bytes=1000000001), dict(hint, overhead_bytes=0.5)):
            out = self.timeline(cost_hint=malformed)
            self.assertEqual(out["state"], "unavailable")
            self.assertNotIn("cost_hint", out)
        for flag in ("same_scope_authorized", "timeline_verified"):
            out = self.timeline(cost_hint=hint, **{flag: False})
            self.assertEqual(out["state"], "unavailable")
            self.assertNotIn("cost_hint", out)
