import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import mock_open, patch

if __package__:
    from .recent_posts import Invalid, main, plan
else:
    from recent_posts import Invalid, main, plan


BEFORE = "2026-01-01T00:00:00Z"
POSTED = "2025-01-01T00:00:00Z"
BASE = 1874244142494646279
ARGS = ["--author", "Demo", "--before", BEFORE]


def post(n=0, **changes):
    return dict({"id": str(BASE + 40 - n), "author": "demo", "created_at": POSTED,
                 "public": True, "repost": False, "full_text": True}, **changes)


def page(start, size=10):
    return [post(i) for i in range(start, start + size)]


class RecentPosts(unittest.TestCase):
    def test_pagination_and_excerpts(self):
        pages = []
        result = plan("Demo", BEFORE, pages)
        self.assertEqual(result["next"], {"author": "Demo", "before": BEFORE, "limit": 10})
        for start, size, limit in [(0, 10, 10), (10, 10, 10), (20, 6, 4)]:
            pages.append(page(start, size))
            result = plan("Demo", BEFORE, pages)
            self.assertEqual(result["next"]["limit"], limit)
            self.assertEqual(result["next"]["max_id"], post(start + size)["id"])
        pages[0][0]["full_text"] = False
        pages.append(page(26, 4))
        result = plan("Demo", BEFORE, pages)
        self.assertEqual(result, {"received": 30, "missing": 0, "next": None,
                                   "excerpt_ids": [post()["id"]], "latest_verified": False,
                                   "reading_verified": False})
        with self.assertRaisesRegex(Invalid, "AFTER_STOP"):
            plan("Demo", BEFORE, pages + [page(30, 1)])

    def test_empty_or_invalid_pages(self):
        result = plan("Demo", BEFORE, [page(0), []])
        self.assertEqual(result["missing"], 20)
        self.assertIsNone(result["next"])
        for pages in (None, [{}], [[], page(0)], [page(0, 11)], [page(0), page(10), page(20, 9), page(29, 2)],
                      [page(0), page(9)], [[post(1), post()]], [[None]], [[{}]]):
            with self.subTest(pages=pages), self.assertRaises(Invalid):
                plan("Demo", BEFORE, pages)

    def test_source_and_types(self):
        for change in ({"author": "Other"}, {"public": False}, {"public": 1}, {"repost": True},
                       {"repost": 0}, {"full_text": "true"}, {"full_text": 0}, {"body": "extra"},
                       {"id": BASE}, {"id": "0"}, {"id": "01"}, {"id": "１"}, {"id": str(2**63)}):
            with self.subTest(change=change), self.assertRaises(Invalid):
                plan("Demo", BEFORE, [[post(**change)]])

    def test_snowflake_and_exclusive_cutoff(self):
        # Same second, but the ID is one millisecond later.
        item = post(id=str(BASE + (1 << 22)))
        self.assertEqual(plan("Demo", BEFORE, [[item]])["received"], 1)
        with self.assertRaises(Invalid):
            plan("Demo", "2025-01-01T00:00:00.001Z", [[item]])
        item["created_at"] = "2025-01-01T00:00:00.001Z"
        self.assertEqual(plan("Demo", BEFORE, [[item]])["received"], 1)
        for stamp in (None, "2025-01-01", "2025-02-29T00:00:00Z", "2025-01-01T00:00:00.002Z",
                      "2025-01-01T00:00:01Z"):
            with self.subTest(stamp=stamp), self.assertRaises(Invalid):
                plan("Demo", BEFORE, [[dict(item, created_at=stamp)]])

    def test_cli_output_and_redaction(self):
        cases = [
            (ARGS, "", 0), (ARGS + ["--pages", "secret"], json.dumps([[post()]]), 0),
            (ARGS + ["--pages", "secret"], '[[{"secret":1,"secret":2}]]', 2),
            (ARGS + ["--pages", "secret"], '[[{"secret":', 2),
            (ARGS + ["--pages", "secret"], '[[{"body":"secret"}]]', 2),
            (["--author", "@secret", "--before", BEFORE], "", 2),
            (["--secret"], "", 2),
        ]
        for args, data, expected in cases:
            out, err = io.StringIO(), io.StringIO()
            with self.subTest(args=args), redirect_stdout(out), redirect_stderr(err), \
                    patch("builtins.open", mock_open(read_data=data)):
                self.assertEqual(main(args), expected)
                self.assertEqual(err.getvalue(), "")
                self.assertNotIn("secret", out.getvalue())
                result = json.loads(out.getvalue())
                if expected:
                    self.assertEqual(set(result), {"error"})
                    self.assertRegex(result["error"], "^[A-Z_]+$")
                else:
                    self.assertEqual(result["received"], int(bool(data)))


if __name__ == "__main__":
    unittest.main()
