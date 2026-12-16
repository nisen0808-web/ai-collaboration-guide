"""Offline file-preview tests. Each test owns a throwaway ledger."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import lanes


C, G, GOAL = "a" * 32, "b" * 32, "c" * 32


def block(source):
    return f"说明\n{lanes.BEGIN}\n{source}\n{lanes.END}\n完成"


class Lanes(unittest.TestCase):
    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = tmp / "state"
        self.root.mkdir(mode=0o700)
        self.dev = self.root / "dev"
        self.preview = self.dev / GOAL / "preview"

    def pair(self):
        return [lanes.stage(self.root, C, "claude", "src/a.py", block("a = 1")),
                lanes.stage(self.root, G, "grok", "src/b.py", block("b = 2"))]

    def test_prompt(self):
        path, task = "代码/版本 2/hello-world.py", "write hello"
        lanes.validate(path, "代码/main.py")
        text = lanes.prompt(path, task)
        self.assertIn(path, text)
        self.assertIn(task, text)
        self.assertIn(lanes.BEGIN, text.splitlines())
        self.assertIn(lanes.END, text.splitlines())
        for bad in ("", "   ", 0):
            with self.assertRaises(ValueError):
                lanes.prompt(path, bad)

    def test_unsafe_paths(self):
        for name in (None, "", False, ".", "..", "/etc", "A:/b", "c:foo", "a\\b", "\\\\unc",
                     "a//b", "a/", "x/./y", "x/../y", "x:stream", "x\n", "\x00", "a..",
                     "a ", ".git/config", "git~1", "con", "CON.txt", "AUX .x", "prn", "NUL",
                     "com0.c", "lPt9.txt", "LPT¹.txt", "conout$", "a/COM3", "a" * 300):
            with self.subTest(path=name):
                with self.assertRaises(ValueError):
                    lanes.validate("src/safe", name)
                self.assertFalse(lanes.stage(self.root, C, "claude", name, block("x"))["ok"])
        self.assertFalse(self.dev.exists())

    def test_collisions(self):
        for a, b in (("a", "a"), ("A", "a"), ("a/b.py", "a"), ("a", "a/b"),
                     ("src/F.py", "SRC/g.py"), ("src/a", "src/A/b")):
            with self.subTest(paths=(a, b)), self.assertRaises(ValueError):
                lanes.validate(a, b)

    def test_invalid_ids(self):
        for task, provider in (("..", "grok"), ("t_" + C, "grok"), ("t_0", "claude"),
                               (C.upper(), "grok"), (C, "../grok"), (C, "chatgpt")):
            self.assertFalse(lanes.stage(self.root, task, provider, "a", block("x"))["ok"])
        self.assertFalse(self.dev.exists())

    def test_require_exactly_one_complete_nonempty_file(self):
        good = block("a")
        for output in (None, "", "prose", good + "\n" + good, block(" "), block("a\x00"),
                       block("\ud800"), block("a" * 32_000), good.replace(lanes.END, ""),
                       good.replace(lanes.BEGIN, ""), good.replace(lanes.END, lanes.END + "more"),
                       good.replace(lanes.BEGIN, "prefix" + lanes.BEGIN)):
            self.assertEqual(lanes.stage(self.root, C, "claude", "a", output),
                             dict(ok=False, error="invalid_file_block"))
        self.assertFalse(self.dev.exists())

    def test_preserves_bytes_without_running_code(self):
        body = "\r\nraise AssertionError('不要运行')  \r\n"
        raw = f"preamble\r\n{lanes.BEGIN}\r\n{body}{lanes.END}\r\n"
        item = lanes.stage(self.root, C, "claude", "src/main.py", raw)
        self.assertTrue(item["ok"])
        self.assertEqual(item["location"], f"dev/{C}/claude/src/main.py")
        self.assertEqual((self.root / item["location"]).read_bytes(), body.encode())
        self.assertEqual(item["sha256"], hashlib.sha256(body.encode()).hexdigest())

    def test_idempotent_replay_but_no_replacement(self):
        c, g = self.pair()
        self.assertEqual(self.pair(), [c, g])
        for path, text in (("src/a.py", "changed"), ("new.txt", "a = 1"), ("src", "a = 1")):
            self.assertFalse(lanes.stage(self.root, C, "claude", path, block(text))["ok"])
        self.assertEqual((self.root / c["location"]).read_bytes(), b"a = 1\n")

    def test_assemble_exact_copy_and_replay(self):
        c, g = self.pair()
        merged = lanes.assemble(self.root, GOAL, [c, g])
        self.assertTrue(merged["ok"])
        self.assertEqual(self.root / merged["location"], self.preview)
        self.assertEqual(lanes.assemble(self.root, GOAL, [g, c]), merged)
        for item, summary in zip([c, g], merged["files"]):
            src, dst = self.root / item["location"], self.preview / item["relative_path"]
            self.assertEqual(dst.read_bytes(), src.read_bytes())
            self.assertFalse(dst.samefile(src))
            self.assertEqual(summary["sha256"], item["sha256"])

    @unittest.skipUnless(os.name == "nt", "Windows path limits")
    def test_long_destination_and_preview_keep_public_paths_relative(self):
        # Clean up via extended paths even on hosts with MAX_PATH enabled.
        temp = os.path.abspath(tempfile.gettempdir())
        if not temp.startswith("\\\\?\\"):
            temp = "\\\\?\\UNC\\" + temp[2:] if temp.startswith("\\\\") else "\\\\?\\" + temp
        with tempfile.TemporaryDirectory(dir=temp) as directory:
            base = Path(directory)
            root = Path("\\\\" + directory[8:] if directory.startswith("\\\\?\\UNC\\") else directory[4:])
            path = "x" * 127 + "/" + "y" * 112
            self.assertGreater(len(str(root / "dev" / C / "claude" / path)), 260)
            left = lanes.stage(root, C, "claude", path, block("left"))
            right = lanes.stage(root, G, "grok", "right", block("right"))
            self.assertTrue(left["ok"] and right["ok"])
            result = lanes.assemble(root, GOAL, [left, right])
            self.assertTrue(result["ok"])
            self.assertEqual(result["location"], f"dev/{GOAL}/preview")
            self.assertEqual((base / result["location"] / path).read_bytes(), b"left\n")
            self.assertEqual(lanes.assemble(root, GOAL, [left, right]), result)

    def test_reject_bad_manifest(self):
        c, g = self.pair()
        for bad in ([], [c, g, c], [c, c], [c, {}], [c, None], [c, dict(g, ok=1)],
                    [c, dict(g, task_id=C)], [c, dict(g, task_id="../")],
                    [c, dict(g, location="outside")], [c, dict(g, relative_path="../file")],
                    [c, dict(g, sha256=c["sha256"])], [c, dict(g, provider=[])]):
            self.assertFalse(lanes.assemble(self.root, GOAL, bad)["ok"])
        for bad in (C, None, "../escape", GOAL + "/x"):
            self.assertFalse(lanes.assemble(self.root, bad, [c, g])["ok"])
        self.assertFalse((self.dev / GOAL).exists())

    def test_recheck_collision_when_assembling(self):
        c = lanes.stage(self.root, C, "claude", "p", block("a"))
        g = lanes.stage(self.root, G, "grok", "P/test", block("b"))
        self.assertTrue(c["ok"] and g["ok"])
        self.assertFalse(lanes.assemble(self.root, GOAL, [c, g])["ok"])
        self.assertFalse((self.dev / GOAL).exists())

    def test_source_tampering(self):
        pair = self.pair()
        (self.root / pair[1]["location"]).write_text("changed", encoding="utf-8")
        self.assertEqual(lanes.assemble(self.root, GOAL, pair)["error"], "lane_hash_mismatch")
        self.assertFalse((self.dev / GOAL).exists())

    def test_extra_file_is_rejected(self):
        pair = self.pair()
        (self.dev / C / "unexpected").write_bytes(b"extra")
        self.assertFalse(lanes.assemble(self.root, GOAL, pair)["ok"])
        self.assertFalse(self.pair()[0]["ok"])

    def test_edited_preview_is_never_overwritten(self):
        pair = self.pair()
        self.assertTrue(lanes.assemble(self.root, GOAL, pair)["ok"])
        dst = self.preview / "src/a.py"
        dst.write_bytes(b"existing")
        self.assertFalse(lanes.assemble(self.root, GOAL, pair)["ok"])
        self.assertEqual(dst.read_bytes(), b"existing")

    def test_empty_existing_target_is_not_replaced(self):
        (self.dev / C).mkdir(parents=True)
        self.assertFalse(self.pair()[0]["ok"])
        self.assertEqual(list((self.dev / C).iterdir()), [])

    def test_no_partial_tree_on_publish_failure(self):
        pair = self.pair()
        with patch.object(lanes, "_rename_new", side_effect=OSError("private detail")):
            failure = lanes.assemble(self.root, GOAL, pair)
        self.assertFalse(failure["ok"])
        self.assertNotIn("private", repr(failure))
        self.assertEqual({p.name for p in self.dev.iterdir()}, {C, G})

    def test_hardlinked_file_rejected_even_if_identical(self):
        pair = self.pair()
        os.link(self.root / pair[0]["location"], self.root.parent / "copy")
        self.assertFalse(lanes.assemble(self.root, GOAL, pair)["ok"])
        self.assertFalse(self.pair()[0]["ok"])

    def test_directory_redirection(self):
        outside = self.root.parent / "outside"
        outside.mkdir()
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(outside), str(self.dev))
        else:
            self.dev.symlink_to(outside, target_is_directory=True)
        self.assertFalse(self.pair()[0]["ok"])
        self.assertEqual(list(outside.iterdir()), [])

    def test_concurrent_conflicting_results_publish_once(self):
        def write(i):
            return lanes.stage(self.root, C, "claude", "main.py", block(str(i)))
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(write, range(12)))
        winners = [i for i, result in enumerate(results) if result["ok"]]
        self.assertEqual(len(winners), 1)
        self.assertEqual(write(winners[0]), results[winners[0]])
        self.assertEqual(list(self.dev.iterdir()), [self.dev / C])


    def test_cannot_replace_directory_created_during_move(self):
        original = lanes._rename_new
        def race(src, dst):
            dst.mkdir(mode=0o700)
            original(src, dst)
        with patch.object(lanes, "_rename_new", side_effect=race):
            self.assertFalse(lanes.stage(self.root, C, "claude", "a", block("test"))["ok"])
        self.assertEqual(list((self.dev / C).iterdir()), [])

    def test_root_redirection(self):
        alias = self.root.parent / "elsewhere"
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(self.root), str(alias))
        else:
            alias.symlink_to(self.root, target_is_directory=True)
        self.assertFalse(lanes.stage(alias, C, "claude", "a", block("test"))["ok"])
        self.assertFalse(self.dev.exists())

    @unittest.skipUnless(os.name == "posix", "POSIX permissions")
    def test_private_directories_and_files(self):
        self.root.chmod(0o755)
        pair = self.pair()
        self.assertTrue(lanes.assemble(self.root, GOAL, pair)["ok"])
        for node in [self.dev, *self.dev.rglob("*")]:
            self.assertEqual(node.stat().st_mode & 0o077, 0)
        file = self.root / pair[0]["location"]
        file.chmod(0o644)
        self.assertFalse(lanes.assemble(self.root, GOAL, pair)["ok"])

    @unittest.skipUnless(os.name == "posix", "POSIX permissions")
    def test_existing_public_or_writable_directories_rejected(self):
        self.root.chmod(0o777)
        self.assertFalse(self.pair()[0]["ok"])
        self.assertFalse(self.dev.exists())
        self.root.chmod(0o700)
        self.dev.mkdir()
        self.dev.chmod(0o755)
        self.assertFalse(self.pair()[0]["ok"])
        self.assertEqual(list(self.dev.iterdir()), [])
