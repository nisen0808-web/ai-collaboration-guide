"""Offline checks for the optional local resources."""
from __future__ import annotations

import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from resource_inventory import gsap_asset, inventory, role_available


EMPTY = {"agency-agents": False, "hyperframes": False, "gsap": False}
FULL = dict.fromkeys(EMPTY, True)


class ResourceInventoryTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(tmp).resolve() / "local resources"
        self.enterContext(patch.dict(os.environ, AI_TEAM_RESOURCES=str(self.root)))

    def populate(self):
        files = {
            "agency-agents/engineering/engineering-code-reviewer.md": "private role text",
            "agency-agents/testing/testing-reality-checker.md": "another role",
            "node_modules/hyperframes/package.json":
                '{"name":"hyperframes","bin":{"hyperframes":"./bin/hyperframes.mjs"}}',
            "node_modules/hyperframes/bin/hyperframes.mjs": "throw Error()",
            "node_modules/gsap/package.json": '{"name":"gsap"}',
            "node_modules/gsap/dist/gsap.min.js": "throw Error()",
        }
        for name, content in files.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")

    def test_missing_or_unsafe_root(self):
        self.assertEqual(inventory(), EMPTY)
        del os.environ["AI_TEAM_RESOURCES"]
        with patch.object(Path, "lstat", side_effect=AssertionError("unexpected probe")):
            self.assertEqual(inventory(), EMPTY)
            for root in ("", ".", "relative", "//remote/share", str(self.root / "..")):
                os.environ["AI_TEAM_RESOURCES"] = root
                self.assertEqual(inventory(), EMPTY)
                self.assertIsNone(gsap_asset())

    def test_presence_only_and_partial_install(self):
        self.populate()
        with patch("subprocess.Popen", side_effect=AssertionError("unexpected launch")):
            result = inventory()
        self.assertEqual(result, FULL)
        self.assertTrue(all(value is True for value in result.values()))
        (self.root / "agency-agents/testing/testing-reality-checker.md").unlink()
        (self.root / "node_modules/hyperframes/bin/hyperframes.mjs").write_bytes(b"")
        self.assertEqual(inventory(), dict(EMPTY, gsap=True))
        (self.root / "node_modules/gsap/dist/gsap.min.js").unlink()
        self.assertEqual(inventory(), EMPTY)

    def test_bad_package_is_isolated(self):
        self.populate()
        manifest = self.root / "node_modules/hyperframes/package.json"
        for raw in (b"{", b"[]", b"\xff", b'{"name":"gsap","bin":"bin/hyperframes.mjs"}',
                    b'{"name":"hyperframes","bin":{"hyperframes":"../../outside.mjs"}}',
                    b'{"name":"hyperframes","bin":"bin/hyperframes.mjs"}' + b" " * 65536):
            with self.subTest(prefix=raw[:60]):
                manifest.write_bytes(raw)
                self.assertEqual(inventory(), dict(FULL, hyperframes=False))

    def test_role_requires_an_existing_two_component_markdown_path(self):
        self.populate()
        self.assertTrue(role_available("engineering/engineering-code-reviewer.md"))
        self.assertFalse(role_available("engineering/missing.md"))
        with patch.object(Path, "lstat", side_effect=AssertionError("unexpected probe")):
            for name in ("../outside.md", "team/a/b.md", "/absolute/file.md", "team\\role.md",
                         "team/role.js", "team/../role.md", "team/role.md:foo", "team/a.b.md"):
                self.assertFalse(role_available(name), name)

    def test_prepare_demo_uses_local_library_and_refuses_overwrite(self):
        self.populate()
        demo = Path(__file__).resolve().parents[1] / "examples" / "media-demo"
        target = self.root / "sample"
        cmd = [sys.executable, "-B", str(demo / "prepare.py"), str(target)]
        missing = subprocess.run(cmd, env={**os.environ, "AI_TEAM_RESOURCES": "relative"},
                                 capture_output=True, timeout=15)
        self.assertEqual(missing.returncode, 2)
        self.assertFalse(target.exists())
        subprocess.run(cmd, capture_output=True, check=True, timeout=15)
        self.assertEqual((target / "gsap.min.js").read_bytes(),
                         (self.root / "node_modules/gsap/dist/gsap.min.js").read_bytes())
        self.assertEqual((target / "index.html").read_bytes(), (demo / "index.html").read_bytes())
        (target / "index.html").write_text("keep")
        self.assertEqual(subprocess.run(cmd, capture_output=True, timeout=15).returncode, 2)
        self.assertEqual((target / "index.html").read_text(), "keep")

    def test_stops_before_following_link_or_junction(self):
        self.populate()
        modules = self.root / "node_modules"
        if os.name != "nt":
            other = self.root.parent / "other"
            modules.rename(other)
            modules.symlink_to(other, target_is_directory=True)
            self.assertEqual(inventory(), {**EMPTY, "agency-agents": True})
        # Simulate junction metadata even on Windows accounts without link privileges.
        original = Path.lstat

        def lstat(path):
            if path == modules:
                return SimpleNamespace(st_mode=stat.S_IFDIR,
                                       st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
            self.assertNotIn(modules, path.parents)
            return original(path)

        with patch.object(Path, "lstat", lstat):
            self.assertEqual(inventory(), {**EMPTY, "agency-agents": True})
            self.assertIsNone(gsap_asset())


if __name__ == "__main__":
    unittest.main()
