"""When `otaman upgrade` cannot install, it claims nothing (one-command-upgrade 1.1, 3.x).

It says nothing changed, shows what is installed and what is newest, names the
command that upgrades and exits non-zero. What it cannot find out it says it does
not know.
"""

from __future__ import annotations

import os
import subprocess
import sys
import urllib.error

import pytest

from otaman_cli.commands import upgrade
from otaman_cli.commands.upgrade import CE_ONE_LINER, cmd_upgrade
from otaman_cli.upgrading import release as releases


@pytest.fixture(autouse=True)
def _a_release_without_upgrade_content(monkeypatch):
    """What v0.5.36 and earlier answer: there is no new-format signature to fetch."""

    def download(url, dest, token=""):
        raise releases.Refused(f"{url} answered 404")

    monkeypatch.setattr(releases, "download", download)
    monkeypatch.setattr(releases, "source_checkout", lambda: False)


def _home(tmp_path, monkeypatch, release: str | None = None, token: str | None = None):
    home = tmp_path / "home"
    (home / ".otaman").mkdir(parents=True)
    if release is not None:
        (home / ".otaman" / "release.yaml").write_text(release, encoding="utf-8")
    if token is not None:
        (home / ".otaman" / "channel.token").write_text(token + "\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    return home


def _on(monkeypatch, system: str, machine: str = "x86_64") -> None:
    monkeypatch.setattr(sys, "platform", system)
    monkeypatch.setattr(upgrade.platform, "machine", lambda: machine)


def _answers(monkeypatch, answer: str | Exception) -> list[tuple[str, str]]:
    asked: list[tuple[str, str]] = []

    def fetch(url: str, token: str) -> str:
        asked.append((url, token))
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(upgrade, "_fetch", fetch)
    return asked


CE = "release: v0.5.35\nchannel: ce\n"
EE = "release: v0.5.35\nchannel: ee\n"


def test_one_release_behind_on_linux(tmp_path, monkeypatch, capsys):
    home = _home(tmp_path, monkeypatch, CE)
    _on(monkeypatch, "linux")
    asked = _answers(monkeypatch, '{"tag": "v0.5.36"}')
    before = sorted(p.name for p in (home / ".otaman").iterdir())

    assert cmd_upgrade([]) == 1

    out = capsys.readouterr().out
    assert "Nothing was installed and nothing changed" in out
    assert "v0.5.35" in out and "v0.5.36" in out
    assert CE_ONE_LINER in out
    assert "otaman launcher refresh" in out
    assert set(asked) == {("https://get.otaman.ai/releases/latest", "")}
    assert sorted(p.name for p in (home / ".otaman").iterdir()) == before


@pytest.mark.parametrize(
    ("system", "machine", "said"),
    [
        ("win32", "AMD64", "no upgrade command for Windows yet"),
        ("darwin", "arm64", "no upgrade command for this operating system"),
        ("linux", "aarch64", "installer is amd64 only"),
    ],
)
def test_where_there_is_no_command_it_says_so(tmp_path, monkeypatch, capsys, system, machine, said):
    _home(tmp_path, monkeypatch, CE)
    _on(monkeypatch, system, machine)
    _answers(monkeypatch, '{"tag": "v0.5.36"}')

    assert cmd_upgrade([]) == 1

    out = capsys.readouterr().out
    assert said in out
    assert "curl" not in out


def test_the_ee_channel_asks_its_own_list_and_never_shows_the_token(tmp_path, monkeypatch, capsys):
    _home(tmp_path, monkeypatch, EE, token="s3cret-channel-token")
    _on(monkeypatch, "linux")
    asked = _answers(monkeypatch, '{"tag": "v0.5.36"}')

    assert cmd_upgrade([]) == 1

    out = capsys.readouterr().out
    assert set(asked) == {("https://get.otaman.ai/ee/releases/latest", "s3cret-channel-token")}
    assert "v0.5.36" in out
    assert "I do not know a one-line command for the ee channel" in out
    assert "s3cret" not in out and "curl" not in out


@pytest.mark.parametrize(
    ("release", "token", "answer", "said"),
    [
        (None, None, '{"tag": "v0.5.36"}', "channel is not known"),
        ("release: v0.5.35\n", None, '{"tag": "v0.5.36"}', "channel is not known"),
        (EE, None, '{"tag": "v0.5.36"}', "channel.token gives none"),
        (EE, "tok", ValueError("Invalid header value b'Bearer tok'"), "(ValueError)"),
        (CE, None, urllib.error.URLError("no network"), "(URLError)"),
        (CE, None, urllib.error.HTTPError("u", 401, "no", {}, None), "answered 401"),
        (CE, None, '{"tag": "$(rm -rf /)"}', "did not name a release"),
        (CE, None, "<html>", "could not read"),
        ("release: v0.5.35\nchannel: beta\n", None, "{}", "no release list"),
    ],
)
def test_what_it_cannot_know_it_does_not_guess(
    tmp_path, monkeypatch, capsys, release, token, answer, said
):
    _home(tmp_path, monkeypatch, release, token)
    _on(monkeypatch, "linux")
    _answers(monkeypatch, answer)

    assert cmd_upgrade([]) == 1

    out = capsys.readouterr().out
    assert "Newest:    not known" in out
    assert said in out
    assert "on the newest release" not in out
    assert "Bearer" not in out and "rm -rf" not in out


def test_the_token_is_not_sent_on_to_a_redirect():
    assert upgrade._NoRedirect().redirect_request(None, None, 302, "", {}, "http://x") is None


def _run(tmp_path, *args: str) -> subprocess.CompletedProcess:
    """The command as a user runs it, on a machine that cannot reach the network."""
    env = {**os.environ}
    for name in ("https_proxy", "HTTPS_PROXY", "http_proxy", "HTTP_PROXY"):
        env[name] = "http://127.0.0.1:9"
    env.pop("no_proxy", None)
    env.pop("NO_PROXY", None)
    env["PYTHONPATH"] = os.pathsep.join(p for p in sys.path if p)
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run(
        [sys.executable, "-m", "otaman_cli.main", *args],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )


def test_the_real_command_without_a_network_or_a_release_file(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch)

    result = _run(tmp_path, "upgrade")

    assert result.returncode == 1, result.stdout + result.stderr
    assert "Nothing was installed" in result.stdout
    assert "Installed: not known" in result.stdout
    assert "Newest:    not known" in result.stdout


def test_the_real_command_without_a_network(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch, CE)

    result = _run(tmp_path, "upgrade")

    assert result.returncode == 1, result.stdout + result.stderr
    assert "Installed: v0.5.35" in result.stdout
    assert "could not read https://get.otaman.ai/releases/latest" in result.stdout


@pytest.mark.parametrize(
    "args",
    [["--launcher", "/x"], ["--launcher=/x"], ["--skip-pull"], ["--skip-init"]],
    ids=" ".join,
)
def test_a_former_flag_is_refused_naming_the_new_command(tmp_path, monkeypatch, args):
    _home(tmp_path, monkeypatch, CE)

    result = _run(tmp_path, "upgrade", *args)

    out = result.stdout + result.stderr
    assert result.returncode == 2, out
    assert "otaman launcher refresh" in out
    assert "Installed:" not in out


@pytest.mark.parametrize("args", [["--zz"], ["v0.5.36"]], ids=" ".join)
def test_anything_else_is_refused_too(tmp_path, monkeypatch, args):
    _home(tmp_path, monkeypatch, CE)

    result = _run(tmp_path, "upgrade", *args)

    assert result.returncode == 2, result.stdout + result.stderr
