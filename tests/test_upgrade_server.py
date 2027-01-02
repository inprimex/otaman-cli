"""one-command-upgrade 3.2: sessions, the saved copy, checks and the return.

The installation is a folder in ``tmp_path``. Only the installer, the daemons and
``otaman doctor`` are stood in for.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from otaman_cli.commands.upgrade import cmd_upgrade
from otaman_cli.upgrading import install, run, saved, sessions
from otaman_cli.upgrading.contract import NOT_RETURNED, OK, RETURNED, Refused
from otaman_cli.upgrading.release import Installation, Prepared

if sys.platform != "linux":
    pytest.skip("a server is Linux", allow_module_level=True)


# -- sessions -------------------------------------------------------------------


def endpoint(home: Path) -> None:
    (home / ".otaman").mkdir(parents=True, exist_ok=True)
    (home / ".otaman" / "runner.endpoint").write_text("port=1\ntoken=t\n", "utf-8")


def runner(sessions_answer=(200, {"sessions": []}), critics=(200, {"critic_sessions": []})):
    def get(url, token):
        answer = critics if url.endswith("critic-sessions") else sessions_answer
        if isinstance(answer, Exception):
            raise answer
        return answer

    return get


RUNNER = (7, ["/venv/bin/python", "/home/o/.local/bin/otaman-runner", "run"])


def found(tmp_path, processes=(RUNNER,), **answers):
    endpoint(tmp_path)
    return sessions.open_sessions(
        tmp_path, "org", listing=lambda: list(processes), get=runner(**answers)
    )


def test_nothing_open(tmp_path):
    shell = (9, ["bash", "-l"])

    assert not found(tmp_path, processes=(RUNNER, shell)).blocks


@pytest.mark.parametrize(
    "argv, said",
    [
        (["claude", "--continue"], "agent session: claude"),
        (["node", "/x/node_modules/@anthropic-ai/claude-code/cli.js"], "agent session: claude"),
        (["/v/bin/python", "/h/.local/bin/otaman", "-i"], "console"),
    ],
)
def test_a_session_or_console_process(tmp_path, argv, said):
    (line,) = found(tmp_path, processes=(RUNNER, (42, argv))).open

    assert said in line and "42" in line


def test_a_critic_session_is_named(tmp_path):
    rows = [
        {"org": "org", "critic": "core-agent", "proposal": "20270101-scr"},
        {"org": None, "critic": "web-agent", "proposal": "other"},
        {"org": "elsewhere", "critic": "x", "proposal": "y"},
    ]

    got = found(tmp_path, critics=(200, {"critic_sessions": rows}))

    assert len(got.open) == 2
    assert "critic session core-agent on 20270101-scr" in got.open[0]
    assert "org not given" in got.open[1]


@pytest.mark.parametrize("answer", [(404, None), (500, None), (200, {"x": 1}), OSError("down")])
def test_cannot_say_is_not_none(tmp_path, answer):
    got = found(tmp_path, critics=answer)

    assert got.blocks and "critic-sessions" in got.unknown[0]


def test_a_stopped_runner_has_no_sessions(tmp_path):
    got = found(tmp_path, processes=(), sessions_answer=OSError("down"), critics=OSError("down"))

    assert not got.blocks


def test_a_process_list_that_cannot_be_read(tmp_path):
    def broken():
        raise PermissionError("no")

    got = sessions.open_sessions(tmp_path, "org", listing=broken, get=runner())

    assert "the process list" in got.unknown[0]


def test_the_real_process_list_holds_this_process():
    assert os.getpid() in [one.pid for one in sessions.processes()]


# -- the upgrade ------------------------------------------------------------------


class Host:
    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.home = tmp / "home"
        self.venv = self.home / ".local" / "venv" / "otaman"
        self.meta = self.home / "orgs" / "org" / "programs" / "p" / "p-otaman"
        self.repo = self.meta.parent / "repo"
        for d in (self.venv, self.meta / ".agents" / "bus" / "active", self.repo):
            d.mkdir(parents=True)
        self.units = self.home / ".config" / "systemd" / "user"
        self.units.mkdir(parents=True)
        (self.units / "otaman-bridge@.service").write_text("old unit", "utf-8")
        (self.venv / "version").write_text("old", "utf-8")
        (self.home / ".otaman").mkdir()
        (self.home / ".otaman" / "release.yaml").write_text("release: v9.9.8\n", "utf-8")
        (self.meta / "platform.yaml").write_text("repos:\n- {name: r, path: ../repo}\n", "utf-8")
        (self.repo / "CLAUDE.local.md").write_text("old rules", "utf-8")
        self.message = self.meta / ".agents" / "bus" / "active" / "m.md"
        self.top = tmp / "work" / "bundle"
        (self.top / "wheels").mkdir(parents=True)
        self.restarts: list[list[str]] = []
        self.down: set[str] = set()
        self.fail_install = False
        self.failing = {"old": set(), "new": set()}

    def read(self, path: Path) -> str:
        return path.read_text("utf-8")

    def data(self, **options) -> dict:
        inst = Installation("v9.9.8", "ce", self.home, self.venv)
        w = self.tmp / "work"
        ready = Prepared("v9.9.9", "ce", w, self.top, w / "deps", w / "cosign", w / "root", False)
        return run.handover(inst, ready, w, **{"yes": True, **options})

    def install(self, ready, org, record):
        """What the installer changes, and a message that arrives meanwhile."""
        (self.venv / "version").write_text("new", "utf-8")
        (self.units / "otaman-bridge@.service").write_text("new unit", "utf-8")
        (self.units / "otaman-new.service").write_text("added", "utf-8")
        (self.repo / "CLAUDE.local.md").write_text("new rules", "utf-8")
        self.message.write_text("sent during the run", "utf-8")
        record.write_text("release: v9.9.9\n", "utf-8")
        return "ce-bootstrap.sh exited 1" if self.fail_install else ""

    def not_running(self, names):
        now = self.read(self.venv / "version")
        return [u for u in names if now == "new" and u in self.down]

    def version(self) -> str:
        return self.read(self.venv / "version")


@pytest.fixture
def host(tmp_path, monkeypatch):
    h = Host(tmp_path)
    monkeypatch.setenv("HOME", str(h.home))
    monkeypatch.setattr(sessions, "org_of_user", lambda: "org")
    monkeypatch.setattr(sessions, "open_sessions", lambda *a, **k: sessions.Found())
    monkeypatch.setattr(install, "server_install", h.install)
    monkeypatch.setattr(install, "needs_sudo", lambda: False)
    monkeypatch.setattr(install, "running", lambda names: list(names))
    monkeypatch.setattr(install, "restart", h.restarts.append)
    monkeypatch.setattr(install, "stop", lambda names: None)
    monkeypatch.setattr(install, "not_running", h.not_running)
    monkeypatch.setattr(install, "installed_versions", lambda venv: {})
    monkeypatch.setattr(install, "doctor_failures", lambda venv, meta: h.failing[h.version()])
    return h


def test_success_names_the_new_release(host, capsys):
    assert run.upgrade(host.data()) == OK

    out = capsys.readouterr().out
    assert "v9.9.8 -> v9.9.9" in out and "otaman-bridge@p, otaman-runner@org" in out
    assert host.read(host.home / ".otaman" / "release.yaml") == "release: v9.9.9\n"
    assert host.version() == "new"
    assert saved.unfinished(host.home / ".otaman" / "upgrade") is None


@pytest.mark.parametrize("failure", ["install", "daemon", "doctor"])
def test_a_failure_returns_what_was_there(host, capsys, failure):
    if failure == "install":
        host.fail_install = True
    elif failure == "daemon":
        host.down = {"otaman-bridge@p"}
    else:
        host.failing["new"] = {"registry"}

    assert run.upgrade(host.data()) == RETURNED

    out = capsys.readouterr().out
    assert {"install": "exited 1", "daemon": "is not running", "doctor": "registry"}[failure] in out
    assert host.version() == "old"
    assert host.read(host.home / ".otaman" / "release.yaml") == "release: v9.9.8\n"
    assert host.read(host.units / "otaman-bridge@.service") == "old unit"
    assert not (host.units / "otaman-new.service").exists()
    assert host.read(host.repo / "CLAUDE.local.md") == "old rules"
    assert host.read(host.message) == "sent during the run"
    assert host.restarts


def test_a_doctor_failure_that_was_there_before_passes(host):
    host.failing = {"old": {"environment"}, "new": {"environment"}}

    assert run.upgrade(host.data()) == OK


def test_a_return_that_fails_is_never_called_restored(host, capsys, monkeypatch):
    host.fail_install = True
    monkeypatch.setattr(saved, "restore", lambda copy: ["venv: PermissionError"])

    assert run.upgrade(host.data()) == NOT_RETURNED

    out = capsys.readouterr().out
    assert "NOT restored" in out and "saved copy is" in out
    assert "Returned:" not in out


def test_open_sessions_refuse_and_the_flag_is_named(host, monkeypatch, capsys):
    one = sessions.Found(["agent session: claude, process 5"])
    monkeypatch.setattr(sessions, "open_sessions", lambda *a, **k: one)

    with pytest.raises(Refused, match="--with-open-sessions") as why:
        run.upgrade(host.data())

    assert "otaman-bridge@p" in str(why.value)
    assert "process 5" in capsys.readouterr().out
    assert host.version() == "old" and not (host.home / ".otaman" / "upgrade").exists()
    assert run.upgrade(host.data(with_open_sessions=True)) == OK


@pytest.mark.parametrize("options", [{"dry_run": True}, {"yes": False}])
def test_nothing_is_replaced_without_a_yes(host, options):
    try:
        assert run.upgrade(host.data(**options)) == OK
    except Refused as why:
        assert "not confirmed" in str(why)

    assert host.version() == "old" and not (host.home / ".otaman" / "upgrade").exists()


def test_an_interrupted_upgrade_is_found_and_returned_from(host, monkeypatch, capsys):
    def killed(ready, org, record):
        host.install(ready, org, record)
        raise KeyboardInterrupt

    monkeypatch.setattr(install, "server_install", killed)
    # A CE server has a runner unit name and no runner: nothing may expect it.
    ran = lambda names: [n for n in names if "runner" not in n]  # noqa: E731
    monkeypatch.setattr(install, "running", ran)
    monkeypatch.setattr(
        install, "not_running", lambda names: [n for n in names if n not in ran(names)]
    )
    with pytest.raises(KeyboardInterrupt):
        run.upgrade(host.data())

    with pytest.raises(Refused, match="did not finish"):
        run.upgrade(host.data())
    capsys.readouterr()
    assert cmd_upgrade([]) == 1
    assert "otaman upgrade --return" in " ".join(capsys.readouterr().out.split())

    from otaman_cli.commands.doctor import _print_unfinished_upgrade

    _print_unfinished_upgrade()
    assert "did not finish" in capsys.readouterr().out

    assert cmd_upgrade(["--return", "--yes"]) == OK
    assert host.version() == "old"
    assert not (host.units / "otaman-new.service").exists()
    assert saved.unfinished(host.home / ".otaman" / "upgrade") is None


def test_return_without_a_copy(host, capsys):
    assert cmd_upgrade(["--return", "--yes"]) == 1
    assert "no saved copy" in capsys.readouterr().out
