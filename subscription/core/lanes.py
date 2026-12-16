"""Immutable text-only development previews in the private ledger directory.

The coordinator owns IDs, approved paths and eligibility. Model output supplies
only bytes, never a filename, shell command, or destination in a project.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
import time
import unicodedata


BEGIN = "<<<COLLAB_FILE_BEGIN>>>"
END = "<<<COLLAB_FILE_END>>>"
_BLOCK = re.compile(rf"^{BEGIN}\r?\n(.+?)^{END}\r?$", re.MULTILINE | re.DOTALL)
_DEVICE = re.compile(r"CON|PRN|AUX|NUL|(?:LPT|COM)[0-9]")
_ID = re.compile(r"[0-9a-f]{32}")
_LIMIT = 32_000


def _parts(path: str) -> list[str]:
    if (not isinstance(path, str) or len(path) > 240
            or unicodedata.normalize("NFKC", path) != path):
        raise ValueError("Invalid file path")
    parts = path.split("/")
    for name in parts:
        if (not re.fullmatch(r"[\w@+-][\w@+. -]{0,126}", name)
                or name.endswith((" ", ".")) or len(name.encode("utf-8")) > 255
                or _DEVICE.fullmatch(name.split(".")[0].rstrip().upper())):
            raise ValueError("Use ordinary relative filenames separated by /")
    return parts


def validate(claude_path: str, grok_path: str) -> None:
    """Reject case aliases, shared directories with conflicting case and file/dir collisions."""
    for a, b in zip(_parts(claude_path), _parts(grok_path)):
        if a.upper().casefold() != b.upper().casefold():
            return
        if a != b:
            break
    raise ValueError("Conflicting file paths")


def prompt(path: str, task: str) -> str:
    _parts(path)
    if not isinstance(task, str) or not task.strip():
        raise ValueError("Missing development task")
    return (f"{task}\n\nWrite only {path} from the provided material. Do not run commands, "
            "use tools or access files. Return one complete UTF-8 file in this format, "
            "without Markdown fences. Use each marker exactly once on its own line. "
            "Limit the entire reply to 32000 characters.\n"
            f"{BEGIN}\ncomplete file contents\n{END}")


def _extract(output: str) -> bytes:
    if (not isinstance(output, str) or len(output) > _LIMIT or "\x00" in output
            or output.count(BEGIN) != 1 or output.count(END) != 1):
        raise ValueError
    match = _BLOCK.search(output)
    if not match or not match[1].strip():
        raise ValueError
    return match[1].encode("utf-8")


def _check(path: Path, *, directory=True, private=True) -> os.stat_result:
    info = path.lstat()
    if (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or (directory and not stat.S_ISDIR(info.st_mode))
            or (not directory and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1))
            or (os.name == "posix" and (info.st_uid != os.geteuid()
                or info.st_mode & (0o077 if private else 0o022)))):
        raise ValueError
    return info


def _root(state: Path, *, create=False) -> Path:
    # Trust the same parent as the ledger. Require private modes below it.
    if not isinstance(state, Path):
        raise ValueError
    info = _check(state, private=False)
    if os.name == "nt":
        # The final ID and preview directories are longer than the staging
        # directory. Use extended names throughout, without resolving links.
        name = os.path.abspath(state)
        if not name.startswith(("\\\\?\\", "\\\\.\\")):
            state = Path("\\\\?\\UNC\\" + name[2:] if name.startswith("\\\\") else "\\\\?\\" + name)
            if not os.path.samestat(info, _check(state, private=False)):
                raise ValueError
    dev = state / "dev"
    if create:
        dev.mkdir(mode=0o700, exist_ok=True)
    _check(dev)
    return dev


def _read_tree(base: Path, paths) -> dict[str, bytes]:
    """Read the exact expected tree, rejecting extra files, links and aliases."""
    children = {}
    for path in paths:
        parent = base
        for name in path.split("/"):
            children.setdefault(parent, set()).add(name)
            parent = parent / name
    for parent, names in children.items():
        _check(parent)
        if {p.name for p in parent.iterdir()} != names:
            raise ValueError
    data = {}
    for path in paths:
        file = base / path
        before = _check(file, directory=False)
        with file.open("rb") as reader:
            if not os.path.samestat(before, os.fstat(reader.fileno())):
                raise ValueError
            data[path] = reader.read(4 * _LIMIT + 1)
        if len(data[path]) > 4 * _LIMIT:
            raise ValueError
    return data


def _rename_new(source: Path, target: Path) -> None:
    # Plain POSIX rename would replace an empty directory created by a racing
    # writer. Refuse publication if this platform lacks exclusive directory moves.
    if os.name == "nt":
        os.rename(source, target)
        return
    import ctypes
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == "linux" and hasattr(libc, "renameat2"):
        # AT_FDCWD, RENAME_NOREPLACE
        result = libc.renameat2(-100, os.fsencode(source), -100, os.fsencode(target), 1)
    elif sys.platform == "darwin" and hasattr(libc, "renamex_np"):
        # RENAME_EXCL
        result = libc.renamex_np(os.fsencode(source), os.fsencode(target), 4)
    else:
        raise OSError("Exclusive rename unavailable")
    if result:
        raise OSError(ctypes.get_errno(), "Exclusive rename failed")


def _publish(dev: Path, name: str, files: dict[str, bytes]) -> None:
    """Publish a complete tree in one move. A concurrent replay must match exactly."""
    target = dev / name
    try:
        target.lstat()
    except FileNotFoundError:
        with tempfile.TemporaryDirectory(dir=dev) as tmp:
            for path, data in files.items():
                parent = Path(tmp)
                *parents, filename = path.split("/")
                for part in parents:
                    parent /= part
                    parent.mkdir(mode=0o700, exist_ok=True)
                    _check(parent)
                with open(parent / filename, "xb", opener=_private_create) as writer:
                    writer.write(data)
            for delay in (0, .02, .05, .1, .2):
                if delay:
                    time.sleep(delay)
                try:
                    _rename_new(Path(tmp), target)
                    break
                except PermissionError:
                    # On Windows a scanner may briefly hold the new file.
                    if target.exists() or delay == .2:
                        target.lstat()
                        break
                except OSError:
                    target.lstat()
                    break
    if _read_tree(target, files) != files:
        raise ValueError


def _private_create(path: str, flags: int) -> int:
    return os.open(path, flags, 0o600)


def _lane(task_id: str, provider: str, path: str) -> str:
    if (not isinstance(task_id, str) or not _ID.fullmatch(task_id)
            or provider not in ("claude", "grok")):
        raise ValueError
    _parts(path)
    return f"{provider}/{path}"


def fingerprint(output: str) -> str:
    """Bind a file's exact bytes before exposing any directory entry."""
    return hashlib.sha256(_extract(output)).hexdigest()


def stage(root: Path, task_id: str, provider: str, path: str, output: str) -> dict:
    """Stage exactly one file for a verified, complete member result."""
    try:
        data = _extract(output)
    except ValueError:
        return dict(ok=False, error="invalid_file_block")
    try:
        lane = _lane(task_id, provider, path)
        _publish(_root(root, create=True), task_id, {lane: data})
        return dict(ok=True, task_id=task_id, provider=provider, relative_path=path,
                    sha256=hashlib.sha256(data).hexdigest(), location=f"dev/{task_id}/{lane}")
    except (OSError, ValueError):
        return dict(ok=False, error="unsafe_or_conflicting_lane")


def assemble(root: Path, batch_id: str, staged: list) -> dict:
    """Recheck both files. Never use a supplied location to choose a read path."""
    try:
        if (not isinstance(batch_id, str) or not _ID.fullmatch(batch_id)
                or not isinstance(staged, list) or len(staged) != 2
                or any(not isinstance(i, dict) or i.get("ok") is not True for i in staged)
                or {i["provider"] for i in staged} != {"claude", "grok"}
                or len({batch_id, staged[0]["task_id"], staged[1]["task_id"]}) != 3):
            raise ValueError
        validate(*(i["relative_path"] for i in staged))
        dev = _root(root)
        files, summary = {}, []
        for item in sorted(staged, key=lambda i: i["provider"]):
            task, path = item["task_id"], item["relative_path"]
            lane = _lane(task, item["provider"], path)
            if item["location"] != f"dev/{task}/{lane}":
                raise ValueError
            data = _read_tree(dev / task, [lane])[lane]
            digest = hashlib.sha256(data).hexdigest()
            if digest != item["sha256"]:
                return dict(ok=False, error="lane_hash_mismatch")
            files["preview/" + path] = data
            summary.append(dict(relative_path=path, sha256=digest))
        _publish(dev, batch_id, files)
        return dict(ok=True, location=f"dev/{batch_id}/preview", files=summary)
    except (OSError, ValueError, KeyError, TypeError):
        return dict(ok=False, error="unsafe_or_conflicting_preview")
