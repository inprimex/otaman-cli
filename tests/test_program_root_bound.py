"""program-creation-one-door 1.1 (design D7) + 1.5 — the program-root bound.

Four flags placed the otaman folder or platform.yaml wherever they were told:

    otaman scan --otaman-dir | --target | --maestro-dir    (scan.py)
    otaman onboard program-init --output-dir               (onboard/cli.py)

`--otaman-dir` is the escape hatch D1 forbids BY NAME. D7 ruled they are BOUNDED,
not removed: two of the three scan spellings are documented legacy aliases and
deleting them breaks callers, while a refusal closes the path just as completely —
the same trade destructive-flag-safety D2 makes for a shipped default.

1.5 is the other half: "nothing is written outside the program root, whatever the
cwd". It is checked at the WRITE, not per-flag, because `platform_out` has three
derivations — `--output-dir`, the `primary_repo` answer, and the default — and
guarding only the flag leaves the ANSWER unbounded. The answer is what put a
platform.yaml at an org root on 2026-12-11.
"""

from __future__ import annotations

import pytest

from otaman_cli.program_root_bound import is_within, refuse_outside_root


class TestTheContainmentRule:
    def test_a_child_is_inside(self, tmp_path):
        assert is_within(tmp_path / "a" / "b", tmp_path)

    def test_the_root_itself_is_inside(self, tmp_path):
        assert is_within(tmp_path, tmp_path)

    def test_a_sibling_is_outside(self, tmp_path):
        assert not is_within(tmp_path.parent / "elsewhere", tmp_path)

    def test_a_parent_is_outside(self, tmp_path):
        assert not is_within(tmp_path.parent, tmp_path)

    def test_dotdot_escaping_the_root_is_outside(self, tmp_path):
        """The spelling that looks inside and is not."""
        assert not is_within(tmp_path / "a" / ".." / ".." / "out", tmp_path)

    def test_a_symlink_out_of_the_root_is_outside(self, tmp_path):
        """Resolved on both sides, because the check has to agree with where the
        write LANDS rather than with how the path was spelled."""
        outside = tmp_path.parent / "outside-target"
        outside.mkdir(exist_ok=True)
        root = tmp_path / "root"
        root.mkdir()
        link = root / "sneaky"
        link.symlink_to(outside, target_is_directory=True)

        assert not is_within(link, root)

    def test_a_symlink_within_the_root_is_inside(self, tmp_path):
        """The converse, so the rule is not simply 'refuse all symlinks'."""
        root = tmp_path / "root"
        (root / "real").mkdir(parents=True)
        link = root / "alias"
        link.symlink_to(root / "real", target_is_directory=True)

        assert is_within(link, root)


class TestTheRefusalIsUsable:
    def test_inside_is_not_refused(self, tmp_path):
        assert refuse_outside_root(tmp_path / "a", tmp_path, what="x", verb="v") is None

    def test_the_refusal_names_the_root_it_measured_against(self, tmp_path):
        """no-silent-success: "outside the program root" without saying WHICH root
        leaves the operator guessing — and the whole 2026-12-11 defect was a write
        landing at a root nobody intended."""
        lines = refuse_outside_root(
            tmp_path.parent / "away", tmp_path, what="the otaman folder path", verb="otaman scan"
        )

        assert lines is not None
        joined = "\n".join(lines)
        assert str(tmp_path.resolve()) in joined, "the root was not named"
        assert str((tmp_path.parent / "away").resolve()) in joined, "the target was not named"
        assert "otaman scan" in lines[0] and "the otaman folder path" in lines[0]


class TestScanBoundsItsThreeAliases:
    @pytest.mark.parametrize("flag", ["--otaman-dir", "--target", "--maestro-dir"])
    def test_an_out_of_root_target_is_refused(self, flag, tmp_path, monkeypatch, capsys):
        ws = tmp_path / "ws"
        (ws / "repo-a" / ".git").mkdir(parents=True)
        away = tmp_path / "away"
        monkeypatch.chdir(ws)

        from otaman_cli.commands.scan import cmd_scan

        rc = cmd_scan([flag, str(away)])

        assert rc == 2, f"{flag} placed the otaman folder outside the scan root"
        assert not away.exists(), "it created the out-of-root folder anyway"
        assert "resolves outside the program root" in capsys.readouterr().out

    @pytest.mark.parametrize("flag", ["--otaman-dir", "--target", "--maestro-dir"])
    def test_an_in_root_target_is_still_honoured(self, flag, tmp_path, monkeypatch):
        """D7 is BOUND, not REMOVE. All three spellings must keep working in-root or
        this is a deletion wearing a refusal."""
        ws = tmp_path / "ws"
        (ws / "repo-a" / ".git").mkdir(parents=True)
        monkeypatch.chdir(ws)

        from otaman_cli.commands.scan import cmd_scan

        rc = cmd_scan([flag, str(ws / "custom-otaman")])

        assert rc == 0, f"{flag} was refused for an in-root target"
        assert (ws / "custom-otaman").is_dir()


class TestProgramInitBoundsTheWriteNotJustTheFlag:
    """1.5 — the check is at the write, so it covers the ANSWER too.

    `platform_out` has three derivations and only one is a flag. The 2026-12-11
    incident came from the answer, so a flag-only guard would have missed it.

    The end-to-end refusal lives in `test_program_init_runner.py`, which drives the
    full answer set — a version of it here asserted "nothing written outside the
    root" against a wizard with no TTY and PASSED with the bound removed entirely,
    because a run that dies before the write writes nothing either way. What stays
    here is the part this file can prove.
    """

    def test_the_root_helper_is_the_cwd(self, tmp_path, monkeypatch):
        """Documented explicitly because it is the only root available in this path
        — `grep program_root program_init/` returned nothing before 1.5, which is
        why 1.5 could not ship independently of 1.1/1.3."""
        monkeypatch.chdir(tmp_path)

        from otaman_cli.onboard.program_init.runner import _program_root_for_writes

        assert _program_root_for_writes().resolve() == tmp_path.resolve()
