"""one-command-upgrade 3.1: what is verified before anything changes.

The release is built as otaman-deploy publishes it. cosign itself is stood in
for: it cannot sign as the release workflow here.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from upgrade_release import DEPENDENCY, build, dependencies, sha

from otaman_cli.commands.upgrade import cmd_upgrade
from otaman_cli.upgrading import release as releases
from otaman_cli.upgrading import run as runner
from otaman_cli.upgrading import sessions, target
from otaman_cli.upgrading.contract import Refused

if sys.platform == "darwin":
    pytest.skip("upgrade covers Linux and Windows", allow_module_level=True)


@pytest.fixture
def host(tmp_path, monkeypatch):
    """An installed v9.9.8 with the pinned verifier and a trust file kept with it."""
    home = tmp_path / "home"
    trust = home / ".otaman" / "trust"
    trust.mkdir(parents=True)
    (home / ".otaman" / "release.yaml").write_text("release: v9.9.8\nchannel: ce\n", "utf-8")
    cosign = trust / ("cosign.exe" if os.name == "nt" else "cosign")
    cosign.write_bytes(b"the pinned cosign")
    (trust / "trusted_root.json").write_text("{}", "utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr(releases, "SYSTEM_TRUST", tmp_path / "no-system-trust")
    monkeypatch.setattr(releases, "COSIGN", {k: (k, sha(cosign)) for k in ("linux", "windows")})
    monkeypatch.setattr(releases.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(releases, "source_checkout", lambda: False)
    monkeypatch.setattr(releases, "python_of", lambda venv: "312")
    # Verification only here: what installs is tests/test_upgrade_server.py.
    monkeypatch.setattr(target, "environment", lambda inst, ready, into: into)
    monkeypatch.setattr(target, "contract_of", lambda python: None)
    monkeypatch.setattr(target, "hand_over", lambda python, data, work: 0)
    monkeypatch.setattr(runner, "handover", lambda *a, **k: {})
    monkeypatch.setattr(sessions, "open_sessions", lambda *a, **k: sessions.Found())

    real_run = subprocess.run
    calls: list[list[str]] = []

    def run(cmd, *args, **kwargs):
        if Path(cmd[0]).name.startswith("cosign"):
            calls.append(list(cmd))
            bad = Path(cmd[-2]).read_text("utf-8") != "signature"
            return subprocess.CompletedProcess(cmd, int(bad), "", "no matching signature")
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(releases.subprocess, "run", run)
    home_ns = type("Host", (), {})()
    home_ns.home, home_ns.trust, home_ns.calls, home_ns.tmp = home, trust, calls, tmp_path
    return home_ns


@pytest.fixture
def folder(host):
    path = build(host.tmp / "usb")
    dependencies(path, "312")
    return path


def refused(capsys, *args: str) -> str:
    assert cmd_upgrade(list(args)) == 1
    out = " ".join(capsys.readouterr().out.split())
    assert "nothing changed" in out
    return out


def test_a_filled_folder_verifies_without_network(host, folder, capsys, monkeypatch):
    monkeypatch.setattr(releases, "download", lambda *a, **k: pytest.fail("used the network"))

    assert cmd_upgrade(["--from", str(folder), "--dry-run"]) == 0

    assert "v9.9.9 (ce) verifies" in capsys.readouterr().out
    (call,) = host.calls
    assert call[call.index("--trusted-root") + 1] == str(host.trust / "trusted_root.json")


def test_a_signature_that_does_not_verify(host, folder, capsys):
    (folder / "SHA256SUMS.ce.sigstore.json").write_text("forged", "utf-8")

    assert "does not verify" in refused(capsys, "--from", str(folder), "--dry-run")


def test_a_changed_dependency_is_named(host, folder, capsys):
    next((folder / "deps").rglob(DEPENDENCY)).write_bytes(b"leftpad!")

    assert f"changed file: {DEPENDENCY}" in refused(capsys, "--from", str(folder), "--dry-run")


def test_a_missing_dependency_is_named(host, folder, capsys):
    next((folder / "deps").rglob(DEPENDENCY)).unlink()

    assert "leftpad==1.0" in refused(capsys, "--from", str(folder), "--dry-run")


def test_an_extra_wheel_is_refused(host, folder, capsys):
    deps = next((folder / "deps").rglob(DEPENDENCY)).parent
    (deps / "evil-1.0-py3-none-any.whl").write_bytes(b"x")

    assert "unlisted file" in refused(capsys, "--from", str(folder), "--dry-run")


def rebuild_bundle(folder: Path, change) -> None:
    top = folder.parent / "build-v9.9.9" / "otaman-ce-9.9.9"
    change(top)
    import tarfile

    with tarfile.open(folder / "otaman-ce-9.9.9-wheels.tar.gz", "w:gz") as tar:
        tar.add(top, arcname=top.name)


@pytest.mark.parametrize(
    "change, said",
    [
        (
            lambda top: (top / "wheels" / "otaman_cli-9.9.9-py3-none-any.whl").write_bytes(b"!"),
            "changed file: wheels/otaman_cli-9.9.9",
        ),
        (lambda top: (top / "ce" / "scripts" / "extra.sh").write_text("x"), "unlisted file"),
        (lambda top: (top / "SHA256SUMS.ce").write_text("x"), "is not the signed one"),
    ],
    ids=["changed", "unlisted", "other-sums"],
)
def test_a_changed_bundle(host, folder, capsys, change, said):
    rebuild_bundle(folder, change)

    assert said in refused(capsys, "--from", str(folder), "--dry-run")


@pytest.mark.parametrize(
    "marked, said", [("hidden", "has been withdrawn"), ("ee", "is a 'ee' release")]
)
def test_withdrawn_and_other_channel(host, capsys, marked, said):
    path = build(host.tmp / "usb", marked=marked)
    dependencies(path, "312")

    assert said in refused(capsys, "--from", str(path), "--dry-run")


def test_below_the_floor(host, capsys):
    path = build(host.tmp / "usb", "v0.2.9")

    assert "older than v0.3.0" in refused(capsys, "--from", str(path), "--dry-run")


def test_an_older_release_is_warned_about(host, capsys):
    path = build(host.tmp / "usb", "v9.9.7")
    dependencies(path, "312")

    assert cmd_upgrade(["--from", str(path), "--dry-run"]) == 0
    assert "newer state is not converted" in " ".join(capsys.readouterr().out.split())


def test_a_source_checkout(host, folder, capsys, monkeypatch):
    monkeypatch.setattr(releases, "source_checkout", lambda: True)

    assert "otaman launcher refresh" in refused(capsys, "--from", str(folder), "--dry-run")


def test_trust_from_the_folder_is_refused(host, folder, capsys):
    (folder / "root.json").write_text("{}", "utf-8")

    out = refused(
        capsys, "--from", str(folder), "--dry-run", "--trusted-root", str(folder / "root.json")
    )

    assert "inside the folder" in out


def test_without_an_installed_verifier_a_folder_asks_for_one(host, folder, capsys):
    next(host.trust.glob("cosign*")).unlink()

    out = refused(capsys, "--from", str(folder), "--dry-run")

    assert "--verifier" in out and "sha256" in out


def test_a_verifier_that_is_not_the_pinned_one(host, folder, capsys):
    other = host.tmp / "cosign"
    other.write_bytes(b"another")

    out = refused(capsys, "--from", str(folder), "--dry-run", "--verifier", str(other))

    assert "is not cosign" in out


def serve(monkeypatch, published: Path) -> list[tuple[str, str]]:
    asked: list[tuple[str, str]] = []

    def download(url: str, dest: Path, token: str = "") -> None:
        asked.append((url, token))
        dest.write_bytes((published / url.rsplit("/", 1)[1]).read_bytes())

    def fill(lock, target, deps):
        deps.mkdir(parents=True, exist_ok=True)
        (deps / DEPENDENCY).write_bytes(b"leftpad")

    monkeypatch.setattr(releases, "download", download)
    monkeypatch.setattr(releases, "fill_dependencies", fill)
    return asked


def test_fetch_fills_a_folder_that_then_verifies(host, capsys, monkeypatch):
    asked = serve(monkeypatch, build(host.tmp / "published"))
    usb = host.tmp / "stick"

    assert cmd_upgrade(["--fetch", str(usb), "--release", "v9.9.9"]) == 0
    assert asked[0][0].startswith("https://get.otaman.ai/releases/v9.9.9/")
    assert cmd_upgrade(["--from", str(usb), "--dry-run"]) == 0


def test_fetch_writes_nothing_when_a_check_fails(host, capsys, monkeypatch):
    serve(monkeypatch, build(host.tmp / "published", marked="hidden"))
    usb = host.tmp / "stick"

    assert "withdrawn" in refused(capsys, "--fetch", str(usb), "--release", "v9.9.9")
    assert not usb.exists()


def test_check_downloads_nothing(host, capsys, monkeypatch):
    monkeypatch.setattr(releases, "download", lambda *a, **k: pytest.fail("downloaded"))

    assert cmd_upgrade(["--check", "--release", "v9.9.9"]) == 0
    assert "Target:    v9.9.9" in capsys.readouterr().out


@pytest.mark.parametrize(
    "args",
    [
        ["--release"],
        ["--from", "--dry-run"],
        ["--check", "--from", "x"],
        ["--platform", "x"],
        ["x"],
    ],
    ids=" ".join,
)
def test_a_wrong_line_is_refused(host, args):
    assert cmd_upgrade(args) == 2


def test_a_bundle_cannot_write_outside_itself(tmp_path):
    import io
    import tarfile

    assets = tmp_path / "a"
    assets.mkdir()
    with tarfile.open(assets / "otaman-ce-9.9.9-wheels.tar.gz", "w:gz") as tar:
        info = tarfile.TarInfo("otaman-ce-9.9.9/../../escaped")
        info.size = 1
        tar.addfile(info, io.BytesIO(b"x"))

    with pytest.raises(Refused):
        releases.unpack(assets, "ce", "v9.9.9", tmp_path / "work")
    assert not (tmp_path / "escaped").exists()
