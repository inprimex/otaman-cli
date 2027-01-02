"""The copy an upgrade makes of what it will change, and the return from it."""

from __future__ import annotations

import json
import os
import shutil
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


def _unlink(path: Path) -> None:
    try:
        path.unlink()
    except PermissionError:
        if os.name != "nt":
            raise
        # Windows will not delete a loaded file, and does let it be renamed.
        path.replace(path.with_name(f"{path.name}.replaced{time.monotonic_ns()}"))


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


def restore(saved: Path) -> list[str]:
    """Put everything back; returns what could not be. The copy is kept."""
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
                _remove(path)
                shutil.copytree(stored, path, symlinks=True, dirs_exist_ok=True)
            elif entry["kind"] == "file":
                _remove(path)
                path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(stored, path, follow_symlinks=False)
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
