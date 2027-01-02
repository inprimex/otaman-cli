"""The copy an upgrade makes of what it will change, and the return from it."""

from __future__ import annotations

import ctypes
import filecmp
import json
import os
import shutil
import sys
import time
from pathlib import Path

_MANIFEST = "manifest.json"


def save(paths: list[Path], into: Path, *, only: tuple[tuple[Path, str], ...] = ()) -> None:
    """Copy *paths* under *into*; one that does not exist is recorded as absent.

    ``only`` is ``(folder, pattern)``: a match that appears there later is removed
    by the return, whatever the new release called it.
    """
    shutil.rmtree(into, ignore_errors=True)
    into.mkdir(parents=True)
    into.chmod(0o700)
    entries = []
    for number, path in enumerate(dict.fromkeys(paths)):
        stored = into / str(number)
        if path.is_symlink() or path.is_file():
            kind = "file"
            shutil.copy2(path, stored, follow_symlinks=False)
        elif path.is_dir():
            kind = "dir"
            shutil.copytree(path, stored, symlinks=True)
        else:
            kind = "absent"
        entries.append({"path": str(path), "kind": kind, "stored": str(number)})
    for folder, pattern in only:
        keep = sorted(p.name for p in folder.glob(pattern))
        entries.append({"path": str(folder), "kind": "only", "pattern": pattern, "keep": keep})
    # Written last: a copy without it is not complete and is never returned to.
    (into / _MANIFEST).write_text(json.dumps(entries, indent=1), "utf-8")


def _aside(path: Path, why: str) -> Path:
    """A name beside *path* that nothing has."""
    return path.with_name(f"{path.name}.{why}{time.monotonic_ns()}")


def _unlink(path: Path) -> None:
    try:
        path.unlink()
    except PermissionError:
        if os.name != "nt":
            raise
        # Windows will not delete a loaded file, and does let it be renamed.
        path.replace(_aside(path, "replaced"))


def _remove(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        _unlink(path)
    elif path.is_dir():
        for child in path.iterdir():
            _remove(child)
        try:
            path.rmdir()
        except OSError:
            if os.name != "nt":
                raise  # elsewhere an emptied folder always goes


def _discard(path: Path) -> None:
    """Remove what the return no longer needs; what stays behind harms nothing."""
    try:
        _remove(path)
    except OSError:
        shutil.rmtree(path, ignore_errors=True)


def _exchange(one: Path, other: Path) -> bool:
    """Swap two names in one step, so neither is ever absent; False where it cannot."""
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        if sys.platform.startswith("linux"):
            here = -100  # AT_FDCWD
            done = libc.renameat2(here, os.fsencode(one), here, os.fsencode(other), 2)
        elif sys.platform == "darwin":
            done = libc.renamex_np(os.fsencode(one), os.fsencode(other), 2)
        else:
            return False
    except (OSError, AttributeError, TypeError):
        return False
    return done == 0


def _swap(staged: Path, path: Path) -> None:
    """Put the folder *staged* where *path* is. *path* is never emptied first."""
    if not (path.exists() or path.is_symlink()):
        staged.rename(path)
        return
    if _exchange(staged, path):
        _discard(staged)
        return
    old = _aside(path, "otaman-replaced")
    path.rename(old)
    try:
        staged.rename(path)
    except OSError:
        old.rename(path)
        raise
    _discard(old)


def _same(one: Path, other: Path) -> bool:
    if one.is_symlink() or other.is_symlink():
        both = one.is_symlink() and other.is_symlink()
        return both and os.readlink(one) == os.readlink(other)
    return other.is_file() and filecmp.cmp(one, other, shallow=False)


def _put(staged: Path, target: Path) -> None:
    """Replace one file in one step."""
    try:
        staged.replace(target)
    except PermissionError:
        if os.name != "nt" or not target.is_file():
            raise
        # A loaded program: Windows lets it be renamed and not overwritten.
        old = _aside(target, "replaced")
        target.replace(old)
        try:
            staged.replace(target)
        except OSError:
            old.replace(target)
            raise


def _merge(staged: Path, path: Path) -> list[str]:
    """Make *path* like *staged* file by file, where the folder cannot be renamed.

    A file that is already right is not touched, so a held one stops nothing.
    """
    failed: list[str] = []
    path.mkdir(exist_ok=True)
    wanted = {child.name for child in staged.iterdir()}
    for child in sorted(staged.iterdir()):
        target = path / child.name
        try:
            if child.is_dir() and not child.is_symlink():
                if target.is_symlink() or target.is_file():
                    _unlink(target)
                failed += _merge(child, target)
            elif not _same(child, target):
                if target.is_dir() and not target.is_symlink():
                    _remove(target)
                _put(child, target)
        except OSError as exc:
            failed.append(f"{target}: {type(exc).__name__}")
    for extra in sorted(path.iterdir()):
        if extra.name in wanted:
            continue
        try:
            _remove(extra)
        except OSError as exc:
            # A renamed loaded file stays until its program ends.
            if ".replaced" not in extra.name:
                failed.append(f"{extra}: {type(exc).__name__}")
    return failed


def _restore_folder(stored: Path, path: Path) -> list[str]:
    staged = _aside(path, "otaman-restoring")
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        # Made ready first: a failure here leaves *path* as it is.
        shutil.copytree(stored, staged, symlinks=True)
        if path.is_symlink() or path.is_file():
            _unlink(path)
        try:
            _swap(staged, path)
        except OSError:
            # Windows will not rename a folder with an open file in it.
            return _merge(staged, path)
    finally:
        if staged.exists():
            _discard(staged)
    return []


def _restore_file(stored: Path, path: Path) -> None:
    staged = _aside(path, "otaman-restoring")
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        shutil.copy2(stored, staged, follow_symlinks=False)
        if path.is_dir() and not path.is_symlink():
            _remove(path)
        if not _same(staged, path):
            _put(staged, path)
    finally:
        if staged.is_symlink() or staged.exists():
            _discard(staged)


def _clear_leftovers(path: Path) -> None:
    """What an interrupted return left beside *path*."""
    for why in ("otaman-restoring", "otaman-replaced"):
        for old in path.parent.glob(f"{path.name}.{why}*"):
            _discard(old)


def restore(saved: Path) -> list[str]:
    """Put everything back; returns what could not be. The copy is kept.

    Nothing is deleted before its replacement is in place, so an interrupted
    return leaves each target as it was before or as saved.
    """
    entries = json.loads((saved / _MANIFEST).read_text("utf-8"))
    failed = []
    for entry in entries:
        path, stored = Path(entry["path"]), saved / entry.get("stored", "")
        try:
            if entry["kind"] == "only":
                for found in path.glob(entry["pattern"]):
                    if found.name not in entry["keep"]:
                        _remove(found)
            elif entry["kind"] == "dir":
                failed += _restore_folder(stored, path)
                _clear_leftovers(path)
            elif entry["kind"] == "file":
                _restore_file(stored, path)
                _clear_leftovers(path)
            else:
                _remove(path)
        except (OSError, shutil.Error) as exc:
            failed.append(f"{path}: {type(exc).__name__}")
    return failed


def complete(saved: Path) -> bool:
    return (saved / _MANIFEST).is_file()


# -- the unfinished upgrade ------------------------------------------------------


def state_file(state_dir: Path) -> Path:
    return state_dir / "state.json"


def unfinished(state_dir: Path) -> dict | None:
    """The record of an upgrade that did not finish, or None."""
    path = state_file(state_dir)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text("utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def describe_unfinished(record: dict) -> str:
    return (
        f"an upgrade from {record.get('from') or '?'} to {record.get('to') or '?'} did not "
        f"finish. The saved copy is {record.get('saved') or 'not recorded'}. "
        "Return to it with: otaman upgrade --return"
    )


def begin(state_dir: Path, *, old: str, new: str, saved: Path) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    record = {"from": old, "to": new, "saved": str(saved)}
    state_file(state_dir).write_text(json.dumps(record), "utf-8")


def finish(state_dir: Path) -> None:
    state_file(state_dir).unlink(missing_ok=True)
