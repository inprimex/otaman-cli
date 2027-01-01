"""Shared platform.yaml helpers for `otaman project` subcommands (task 2.2).

ruamel.yaml round-trip preserves comments + key order. All mutations go
through these helpers so the audit trail stays clean.
"""

from __future__ import annotations

import io
import subprocess
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML

# Module-shared ruamel instance — round-trip preserves comments + ordering
_YAML = YAML()
_YAML.preserve_quotes = True
_YAML.indent(mapping=2, sequence=4, offset=2)
# ruamel folds long lines by default, which re-wrapped every launch command and
# description in the file on each write.
_YAML.width = 1_000_000


def load_platform_yaml(root: Path) -> dict[str, Any]:
    """Round-trip parse of `<root>/platform.yaml`. Raises FileNotFoundError
    when missing — callers should check before invoking."""
    path = root / "platform.yaml"
    if not path.is_file():
        raise FileNotFoundError(f"platform.yaml not found at {path}")
    return _YAML.load(path.read_text(encoding="utf-8")) or {}


def save_platform_yaml(root: Path, data: dict[str, Any]) -> None:
    """Write *data* back to `<root>/platform.yaml`, preserving comments."""
    path = root / "platform.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    buf = io.StringIO()
    _YAML.dump(data, buf)
    path.write_text(buf.getvalue(), encoding="utf-8")


def _dump(data: Any) -> str:
    buf = io.StringIO()
    _YAML.dump(data, buf)
    return buf.getvalue()


def _block_repos(data: Any) -> Any | None:
    """The parsed ``repos`` list when it is a non-empty block list, else None."""
    repos = data.get("repos") if hasattr(data, "get") else None
    if not repos or not hasattr(repos, "lc") or repos.fa.flow_style():
        return None
    return repos


def _entry_span(lines: list[str], repos: Any, index: int) -> tuple[int, int, int]:
    """``(first line, line after the last, dash column)`` of ``repos[index]``."""
    start = repos.lc.item(index)[0]
    column = len(lines[start]) - len(lines[start].lstrip(" "))

    def _outside(line: str) -> bool:
        text = line.strip()
        return not text or len(line) - len(line.lstrip(" ")) <= column

    end = start + 1
    while end < len(lines):
        if _outside(lines[end]) and lines[end].strip() and not lines[end].lstrip().startswith("#"):
            break
        end += 1
    # Blank lines and comments at the list's own level belong to what follows.
    while end > start + 1 and (
        not lines[end - 1].strip()
        or (lines[end - 1].lstrip().startswith("#") and _outside(lines[end - 1]))
    ):
        end -= 1
    return start, end, column


def _write_if_same_data(path: Path, text: str, expected: Any) -> bool:
    """Write the edited *text* only if it parses to *expected*."""
    try:
        if YAML(typ="safe").load(text) != YAML(typ="safe").load(_dump(expected)):
            return False
    except Exception:  # noqa: BLE001 - an edit that does not parse is not written
        return False
    path.write_bytes(text.encode("utf-8"))
    return True


def append_repo_in_file(root: Path, entry: dict[str, Any]) -> None:
    """Add *entry* to repos[] in `platform.yaml`, leaving every other line as it was."""
    path = root / "platform.yaml"
    text = path.read_bytes().decode("utf-8")
    data = load_platform_yaml(root)
    repos = _block_repos(data)
    append_repo(data, entry)
    if repos is not None:
        lines = text.splitlines(keepends=True)
        # The list already holds *entry*; the one before it is the last in the file.
        _, end, column = _entry_span(lines, repos, len(repos) - 2)
        newline = "\r\n" if "\r\n" in text else "\n"
        block = _dump([entry]).splitlines()
        indent = len(block[0]) - len(block[0].lstrip(" "))
        added = [" " * column + line[indent:] + newline for line in block]
        if not lines[end - 1].endswith("\n"):
            added[0] = newline + added[0]
        if _write_if_same_data(path, "".join(lines[:end] + added + lines[end:]), data):
            return
    save_platform_yaml(root, data)


def remove_repo_from_file(root: Path, name: str) -> bool:
    """Delete the named repos[] entry's own lines from `platform.yaml`."""
    path = root / "platform.yaml"
    text = path.read_bytes().decode("utf-8")
    data = load_platform_yaml(root)
    repos = _block_repos(data)
    index = next(
        (
            i
            for i, r in enumerate(data.get("repos") or [])
            if isinstance(r, dict) and r.get("name") == name
        ),
        None,
    )
    if index is None:
        return False
    lines = text.splitlines(keepends=True)
    span = _entry_span(lines, repos, index) if repos is not None and len(repos) > 1 else None
    remove_repo(data, name)
    if span is not None:
        start, end, _ = span
        if _write_if_same_data(path, "".join(lines[:start] + lines[end:]), data):
            return True
    save_platform_yaml(root, data)
    return True


def append_repo(data: dict[str, Any], entry: dict[str, Any]) -> None:
    """Append *entry* to ``data['repos']``. Creates repos[] if absent.

    Mutates *data* in place.
    """
    repos = data.get("repos")
    if not isinstance(repos, list):
        repos = []
        data["repos"] = repos
    repos.append(entry)


def remove_repo(data: dict[str, Any], name: str) -> bool:
    """Remove the repos[] entry whose `name:` matches.

    Returns True when an entry was removed, False when none matched.
    """
    repos = data.get("repos") or []
    if not isinstance(repos, list):
        return False
    for i, r in enumerate(repos):
        if isinstance(r, dict) and r.get("name") == name:
            del repos[i]
            return True
    return False


def update_repo(data: dict[str, Any], name: str, fields: dict[str, Any]) -> bool:
    """Update the named repo's fields. Returns True on match.

    Fields with value None are skipped. Empty-string fields ARE applied
    (allows clearing optional fields). The `name:` key itself is immutable.
    """
    entry = find_repo(data, name)
    if entry is None:
        return False
    for k, v in fields.items():
        if k == "name":
            continue
        if v is None:
            continue
        entry[k] = v
    return True


def find_repo(data: dict[str, Any], name: str) -> dict[str, Any] | None:
    """Locate a repos[] entry by `name:`. Returns the live dict (mutable)."""
    repos = data.get("repos") or []
    if not isinstance(repos, list):
        return None
    for r in repos:
        if isinstance(r, dict) and r.get("name") == name:
            return r
    return None


def git_commit_platform_yaml(root: Path, message: str) -> tuple[int, str]:
    """`git add platform.yaml && git commit -m <message>` in *root*.

    Uses inline -c args so commits work without global git identity / signing.
    Returns ``(returncode, combined_output)``. Non-zero rc is a soft fail —
    callers decide whether to surface it as a hard error.
    """
    add = subprocess.run(
        ["git", "add", "platform.yaml"],
        cwd=str(root),
        capture_output=True,
        text=True,
    )
    if add.returncode != 0:
        return add.returncode, (add.stderr or add.stdout)
    commit = subprocess.run(
        [
            "git",
            "-c",
            "user.email=otaman@localhost",
            "-c",
            "user.name=otaman",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "--quiet",
            "-m",
            message,
        ],
        cwd=str(root),
        capture_output=True,
        text=True,
    )
    return commit.returncode, (commit.stderr or commit.stdout)


def is_git_repo(path: Path) -> bool:
    """True when *path*/`.git` exists (file or dir — git supports both)."""
    return (path / ".git").exists()


__all__ = [
    "load_platform_yaml",
    "save_platform_yaml",
    "append_repo",
    "append_repo_in_file",
    "remove_repo_from_file",
    "remove_repo",
    "update_repo",
    "find_repo",
    "git_commit_platform_yaml",
    "is_git_repo",
]
