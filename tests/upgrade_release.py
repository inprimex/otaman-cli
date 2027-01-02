"""A release as otaman-deploy publishes it, built in a folder, and a fake cosign.

Layout and sums follow otaman-deploy `docs/release-contents.md`.
"""

from __future__ import annotations

import hashlib
import shutil
import tarfile
from pathlib import Path

from otaman_cli.upgrading import release as releases

OTAMAN = ("adapters", "bridge", "cli", "core", "plugin")
DEPENDENCY = "leftpad-1.0-py3-none-any.whl"
TARGETS = [
    f"{os_name}-x86_64-py{py}" for os_name in ("linux", "windows") for py in (311, 312, 313, 314)
]


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build(folder: Path, tag: str = "v9.9.9", channel: str = "ce", *, marked: str = "") -> Path:
    """Write the assets of one release into *folder*."""
    version = tag.lstrip("v")
    top = folder.parent / f"build-{tag}" / f"otaman-{channel}-{version}"
    shutil.rmtree(top.parent, ignore_errors=True)
    for sub in ("wheels", "locks", "ce/scripts"):
        (top / sub).mkdir(parents=True)
    for name in OTAMAN:
        (top / "wheels" / f"otaman_{name}-{version}-py3-none-any.whl").write_bytes(name.encode())
    for name in ("plugin-tree.tar.gz", "otaman-plugin-source.tar.gz"):
        (top / name).write_bytes(name.encode())
    (top / "ce" / "scripts" / "ce-bootstrap.sh").write_text("#!/bin/sh\n", "utf-8")
    locked = hashlib.sha256(b"leftpad").hexdigest()
    for target in TARGETS:
        (top / "locks" / f"{target}.txt").write_text(
            f"leftpad==1.0 \\\n    --hash=sha256:{locked}\n", "utf-8"
        )
    (top / f"CHANNEL.{channel}").write_text(f"{marked or channel}\n", "utf-8")
    lines = []
    for path in sorted(p for p in top.rglob("*") if p.is_file()):
        relative = path.relative_to(top).as_posix()
        name = relative.removeprefix("wheels/")
        lines.append(f"{sha(path)}  {name}\n")
    sums = f"SHA256SUMS.{channel}"
    folder.mkdir(parents=True, exist_ok=True)
    (top / sums).write_text("".join(lines), "utf-8")
    shutil.copy(top / sums, folder / sums)
    shutil.copy(top / f"CHANNEL.{channel}", folder / f"CHANNEL.{channel}")
    (folder / f"{sums}.sigstore.json").write_text("signature", "utf-8")
    with tarfile.open(folder / f"otaman-{channel}-{version}-wheels.tar.gz", "w:gz") as tar:
        tar.add(top, arcname=top.name)
    return folder


def dependencies(folder: Path, python: str) -> None:
    os_name = releases.host_os()
    deps = folder / "deps" / f"{os_name}-py{python}"
    deps.mkdir(parents=True, exist_ok=True)
    (deps / DEPENDENCY).write_bytes(b"leftpad")
