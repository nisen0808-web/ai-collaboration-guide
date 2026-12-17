"""Check fixed markers in a trusted local resource directory without running tools."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import stat


def _plain(path: Path, *, directory: bool = False) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return False
    if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return False
    if directory:
        return stat.S_ISDIR(info.st_mode)
    return stat.S_ISREG(info.st_mode) and info.st_size > 0


def _present(path: Path) -> bool:
    """Reject links and Windows junctions before descending into their targets."""
    return all(_plain(p, directory=True) for p in reversed(path.parents)) and _plain(path)


def _package(root: Path, name: str, entry: str) -> bool:
    directory = root / "node_modules" / name
    manifest = directory / "package.json"
    if not _present(manifest) or not _present(directory / entry):
        return False
    try:
        with manifest.open("rb") as stream:
            raw = stream.read(65537)
        if len(raw) > 65536:
            return False
        data = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        return False
    if not isinstance(data, dict) or data.get("name") != name:
        return False
    if name == "hyperframes":
        cli = data.get("bin")
        if isinstance(cli, dict):
            cli = cli.get(name)
        return cli in (entry, "./" + entry)
    return True


def _root() -> Path | None:
    root = Path(os.environ.get("AI_TEAM_RESOURCES", ""))
    if not root.is_absolute() or ".." in root.parts or root.anchor.startswith(("//", "\\\\")):
        return None
    return root


def role_available(relative: str) -> bool:
    """Check one department/role.md from the caller's list of supported roles."""
    if not isinstance(relative, str) or not re.fullmatch(r"[a-z0-9-]+/[a-z0-9-]+\.md", relative):
        return False
    root = _root()
    return root is not None and _present(root / "agency-agents" / relative)


def gsap_asset() -> Path | None:
    """Return only the fixed, checked path to the local demo dependency."""
    root = _root()
    if root and _package(root, "gsap", "dist/gsap.min.js"):
        return root / "node_modules/gsap/dist/gsap.min.js"
    return None


def inventory() -> dict[str, bool]:
    """Report presence only. This does not establish provenance or runtime readiness."""
    root = _root()
    if root is None:
        return {"agency-agents": False, "hyperframes": False, "gsap": False}
    roles = root / "agency-agents"
    return {
        "agency-agents": _present(roles / "engineering/engineering-code-reviewer.md")
        and _present(roles / "testing/testing-reality-checker.md"),
        "hyperframes": _package(root, "hyperframes", "bin/hyperframes.mjs"),
        "gsap": _package(root, "gsap", "dist/gsap.min.js"),
    }


if __name__ == "__main__":
    print(json.dumps(inventory()))
