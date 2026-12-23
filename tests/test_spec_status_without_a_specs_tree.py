"""`otaman spec status` crashed on every freshly created program.

spec-agent found it by live E2E on a clean CE 0.5.24 box (20261223T100303), then
CORRECTED their own cause 40 minutes later (20261223T100607). Both matter, and the
correction is the one this file is built against.

    AttributeError: 'NoneType' object has no attribute 'is_dir'
      spec_sweep.py:228, in changes_with_filings
      EXIT=1

**First diagnosis (wrong):** `changes_dir` is None when platform.yaml declares no
`specs.path`. **Measured, and withdrawn:** with a valid `specs` block declared and
`otaman init --dry-run` reporting `[+] Valid`, it still crashed identically; creating
`openspec/changes` on disk and changing nothing else fixed it. So the trigger is the
absence of the DIRECTORY, and `specs.path` being set or unset is irrelevant to the
crash.

`_specs_changes_dir` collapses both states into the same None, and
`changes_with_filings`'s `if not changes_dir.is_dir()` guard — written for precisely
this case — never received a Path to test it with.

Scope is the default path, not an edge case: neither `ce-bootstrap.sh` nor
`otaman init` writes an `openspec/changes` directory, so the command that answers
"where do my changes stand" exited 1 with a traceback out of the box. `otaman check`
never crashed because it returns early on a None changes_dir; `spec status` was the
one caller that passed it straight through.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from otaman_cli.commands.spec import _specs_changes_dir, _specs_changes_dir_absence_reason
from otaman_cli.spec_sweep import awaiting_tick, changes_with_filings


def _program(tmp_path: Path, name: str, body: str) -> Path:
    root = tmp_path / name
    (root / ".agents").mkdir(parents=True)
    (root / "platform.yaml").write_text(body, encoding="utf-8")
    return root


class TestAwaitingTickSurvivesAnAbsentSpecsTree:
    """The crash site. Its own contract already says None means NOT CHECKED."""

    def test_a_none_changes_dir_is_not_checked_rather_than_a_crash(self, tmp_path):
        count, note = awaiting_tick(tmp_path, None, {})

        assert count is None, "an unreadable count must never render as a number"
        assert note, "NOT CHECKED with no reason is the state this contract forbids"

    def test_an_absent_directory_is_also_not_checked(self, tmp_path):
        """The corrected cause: configured, but not on disk."""
        count, note = awaiting_tick(tmp_path, tmp_path / "nope" / "openspec" / "changes", {})

        assert count is None
        assert note

    def test_it_is_never_reported_as_zero(self, tmp_path):
        """The distinction the whole tcr change exists for: a zero that means "did
        not look" hid ~2 weeks of unapplied completes on pmeets."""
        count, _ = awaiting_tick(tmp_path, None, {})

        assert count != 0, "did-not-check was rendered as checked-clean"

    def test_the_downstream_guard_was_always_correct(self, tmp_path):
        """`changes_with_filings` handles a non-existent directory perfectly well —
        it just never got one. Asserting this keeps the fix honest about WHERE the
        defect was: the resolver's collapsed return, not this guard."""
        assert changes_with_filings(tmp_path / "absent" / "openspec" / "changes") == []


class TestTheReportSaysWhichStateItIsIn:
    """no-silent-success: "I could not look" is only useful with the reason, and the
    two reasons need different actions from the operator."""

    def test_specs_path_unset_is_named(self, tmp_path):
        root = _program(tmp_path, "a", "project: s\nversion: '1.0'\n")

        reason = _specs_changes_dir_absence_reason(root)

        assert reason and "specs.path" in reason, reason

    def test_configured_but_absent_names_the_path_that_is_missing(self, tmp_path):
        """The case the first diagnosis could not describe, and the one every fresh
        program is actually in."""
        root = _program(tmp_path, "b", "project: s\nversion: '1.0'\nspecs:\n  path: ../b-specs\n")

        reason = _specs_changes_dir_absence_reason(root)

        assert reason is not None
        assert "../b-specs" in reason and "does not exist" in reason, reason

    def test_a_resolvable_tree_has_no_complaint(self, tmp_path):
        """The control. A reason returned when nothing is wrong would put a warning
        on every healthy program."""
        root = _program(tmp_path, "c", "project: s\nversion: '1.0'\nspecs:\n  path: ../c-specs\n")
        (tmp_path / "c-specs" / "openspec" / "changes").mkdir(parents=True)

        assert _specs_changes_dir_absence_reason(root) is None
        assert _specs_changes_dir(root) is not None

    @pytest.mark.parametrize("body", ["", "project: s\n", "::: not yaml :::"])
    def test_a_broken_platform_yaml_still_answers(self, body, tmp_path, request):
        """It must not raise while explaining why something else could not be read."""
        root = _program(tmp_path, f"d{abs(hash(body)) % 999}", body)

        reason = _specs_changes_dir_absence_reason(root)

        assert isinstance(reason, str) and reason


class TestTheCommandItselfDoesNotCrash:
    """The reported symptom end to end: `otaman spec status`, exit 1, traceback.

    The unit guards above cover the pieces; only this covers the verb an operator
    actually types. Both freshly-created programs on spec-agent's box were in this
    exact state.
    """

    @pytest.fixture
    def rooted(self, tmp_path, monkeypatch):
        from otaman_cli.commands import spec as spec_cmd

        root = tmp_path / "snake-otaman"
        active = root / ".agents" / "bus" / "active"
        (active / "acks").mkdir(parents=True)
        monkeypatch.setattr(spec_cmd, "find_project_root", lambda: root)
        monkeypatch.setattr(
            "otaman_cli.bus_paths._resolve_bus_paths", lambda r: (active, active / "acks")
        )
        return root, spec_cmd

    @pytest.mark.parametrize(
        ("label", "body"),
        [
            # exactly what `otaman init` and ce-bootstrap.sh leave behind: no specs block
            ("no specs block", "project: snake\nversion: '1.0'\nrepos: []\n"),
            # and the state spec-agent reached by declaring a VALID one — still crashed
            (
                "valid specs.path, no directory",
                "project: snake\nversion: '1.0'\nrepos: []\n"
                "specs:\n  format: openspec\n  path: ../snake-specs\n",
            ),
        ],
    )
    def test_it_exits_zero_and_explains(self, label, body, rooted, capsys):
        root, spec_cmd = rooted
        (root / "platform.yaml").write_text(body, encoding="utf-8")

        rc = spec_cmd.cmd_spec(["status"])

        assert rc == 0, f"[{label}] spec status still fails on a program with no specs tree"
        out = capsys.readouterr().out
        assert "no spec changes could be read" in out, f"[{label}] it failed silently: {out}"

    def test_the_awaiting_tick_line_says_not_checked_not_zero(self, rooted, capsys):
        """A `0` here would be the pmeets failure again: a count that means "did not
        look" rendered as a clean fleet."""
        root, spec_cmd = rooted
        (root / "platform.yaml").write_text(
            "project: snake\nversion: '1.0'\nrepos: []\n", encoding="utf-8"
        )

        spec_cmd.cmd_spec(["status"])

        out = capsys.readouterr().out
        assert "NOT CHECKED" in out, out
