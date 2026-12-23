"""program-creation-one-door 1.2 / design D9 — never create a SECOND otaman folder.

`otaman scan` in a repo that already belongs to a program created a second otaman
folder beside it: `otaman-cli-otaman/`, with `git init` and a `.gitignore`, in a repo
whose `.otaman` marker reads `../otaman-meta`. I did it accidentally on 2026-12-23
while composing a bus message (reported 20261223T114234) and it is the flagless half
of the hazard — no `--otaman-dir` was involved.

Why it was invisible: `_find_existing_otaman_project` checked three things, and all
three look for artifacts INSIDE the scan root —

    1. scan_root/platform.yaml
    2. a child *-otaman/ or *-maestro/ holding a platform.yaml
    3. scan_root/.agents/

— so a repo whose program lives SOMEWHERE ELSE matched none of them. The marker that
names the program was never read, which is exactly the clause 1.2 states: "the
`.otaman` markers already name it".

spec-agent ruled this the load-bearing clause of the five (D9): the `<slug>-otaman`
convention D1 relies on is itself the hazard when applied in the wrong directory, so
1.2 outranks 1.1.

`HOME` is monkeypatched to `tmp_path` throughout: core's resolver REFUSES a marker
resolving outside `$HOME` as a security measure, and pytest's tmp_path is under /tmp
— so without it every case here would pass for the wrong reason, the marker being
rejected rather than honoured.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from otaman_cli.commands.scan import (
    _find_existing_otaman_project,
    _program_folder_named_by_marker,
)


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    return tmp_path


def _program(home: Path, name: str = "demo-meta") -> Path:
    """A real program folder: platform.yaml + .agents/."""
    p = home / name
    (p / ".agents").mkdir(parents=True)
    (p / "platform.yaml").write_text("project: demo\nversion: '1.0'\nrepos: []\n", "utf-8")
    return p


def _repo_of(home: Path, program: Path, name: str = "demo-cli") -> Path:
    """A repo whose `.otaman` marker names *program* — the shape that broke."""
    r = home / name
    (r / ".git").mkdir(parents=True)
    (r / ".otaman").write_text(
        f"# Path to otaman folder (relative to this repo root)\n../{program.name}\nagent: x\n",
        "utf-8",
    )
    return r


class TestTheMarkerIsRead:
    def test_a_repos_marker_names_the_existing_program(self, home):
        """THE defect. The detector returned None here, so scan created a second."""
        program = _program(home)
        repo = _repo_of(home, program)

        found = _find_existing_otaman_project(repo)

        assert found is not None, "the marker was not read — scan would create a second folder"
        assert found.resolve() == program.resolve()

    def test_the_helper_resolves_via_core_not_a_local_parse(self, home):
        program = _program(home)
        repo = _repo_of(home, program)

        assert _program_folder_named_by_marker(repo).resolve() == program.resolve()

    def test_a_marker_naming_something_absent_is_not_claimed(self, home):
        """A dangling marker is not an existing folder. Returning a nonexistent path
        would make the caller 'reuse' a directory that is not there."""
        repo = home / "orphan"
        (repo / ".git").mkdir(parents=True)
        (repo / ".otaman").write_text("../nope-meta\nagent: x\n", "utf-8")

        assert _program_folder_named_by_marker(repo) is None

    def test_no_marker_means_no_opinion(self, home):
        """The control that keeps scan working. A plain directory with no marker and
        no artifacts must still be scannable, or 1.2 has broken program creation."""
        plain = home / "fresh"
        (plain / "repo-a" / ".git").mkdir(parents=True)

        assert _program_folder_named_by_marker(plain) is None
        assert _find_existing_otaman_project(plain) is None

    def test_a_malformed_marker_does_not_crash(self, home):
        repo = home / "weird"
        (repo / ".git").mkdir(parents=True)
        (repo / ".otaman").write_text("\x00not a path\n", "utf-8")

        assert _program_folder_named_by_marker(repo) is None


class TestTheOlderChecksStillWork:
    """1.2 adds a check; it must not replace the three that were already right."""

    def test_platform_yaml_at_the_root_is_still_detected(self, home):
        root = _program(home, "flat")

        assert _find_existing_otaman_project(root).resolve() == root.resolve()

    def test_an_otaman_child_is_still_detected(self, home):
        base = home / "ws"
        child = base / "ws-otaman"
        child.mkdir(parents=True)
        (child / "platform.yaml").write_text("project: w\nversion: '1.0'\n", "utf-8")

        assert _find_existing_otaman_project(base).resolve() == child.resolve()

    def test_a_legacy_agents_dir_is_still_detected(self, home):
        base = home / "legacy"
        (base / ".agents").mkdir(parents=True)

        assert _find_existing_otaman_project(base).resolve() == base.resolve()


class TestScanRefusesRatherThanCreatingASecond:
    """End to end on the verb, which is the only level the report happened at.

    The unit checks above would all have passed with the detector wired and the
    caller ignoring it.
    """

    def test_scan_in_a_marked_repo_creates_no_second_folder(self, home, monkeypatch, capsys):
        program = _program(home)
        repo = _repo_of(home, program)
        (repo / "inner-a" / ".git").mkdir(parents=True)  # something to find, so it would scan
        monkeypatch.chdir(repo)

        from otaman_cli.commands.scan import cmd_scan

        rc = cmd_scan([])

        created = sorted(
            p.name for p in repo.iterdir() if p.is_dir() and p.name.endswith("-otaman")
        )
        assert created == [], f"scan created a second otaman folder: {created}"
        assert rc != 0, "it proceeded as though this were a fresh program"
        assert "already looks like an otaman project" in capsys.readouterr().out

    def test_the_refusal_names_the_folder_it_found(self, home, monkeypatch, capsys):
        """no-silent-success: refusing without saying WHICH program it belongs to
        leaves the operator unable to act on the refusal."""
        program = _program(home)
        repo = _repo_of(home, program)
        monkeypatch.chdir(repo)

        from otaman_cli.commands.scan import cmd_scan

        cmd_scan([])

        assert str(program) in capsys.readouterr().out

    def test_a_genuinely_fresh_directory_still_scans(self, home, monkeypatch):
        """The control, at the verb level. If 1.2 made every scan refuse, program
        creation is broken and the tests above would not show it."""
        fresh = home / "greenfield"
        (fresh / "repo-a" / ".git").mkdir(parents=True)
        monkeypatch.chdir(fresh)

        from otaman_cli.commands.scan import cmd_scan

        rc = cmd_scan([])

        assert rc == 0, "a fresh directory was refused"
        assert (fresh / "greenfield-otaman").is_dir(), "scan stopped creating the folder"
