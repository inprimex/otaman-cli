"""`otaman doctor` surfaces recorded waivers (spec-lifecycle-enforcement, self-waive)."""

from __future__ import annotations

import os
import subprocess
import sys

from otaman_cli.commands.doctor import _check_gate_waivers, _print_gate_waiver_report
from otaman_cli.gate_audit import append_waivers

_PATH = os.pathsep.join(p for p in sys.path if p)


def _waive(root, change, at, actor="a-agent"):
    append_waivers(
        root, change=change, action="dispatch", violations=["not approved"], actor=actor, at=at
    )


def test_repeats_are_grouped_and_newest_comes_first(tmp_path):
    _waive(tmp_path, "old", "2027-01-01T00:00:00")
    _waive(tmp_path, "new", "2027-01-02T00:00:00")
    _waive(tmp_path, "new", "2027-01-03T00:00:00", actor="b-agent")
    rows = _check_gate_waivers(tmp_path)
    assert [(r["change"], r["count"]) for r in rows] == [("new", 2), ("old", 1)]
    assert rows[0]["actor"] == "b-agent"


def test_long_trail_is_cut_and_says_so(tmp_path, capsys):
    for n in range(12):
        _waive(tmp_path, f"c{n}", f"2027-01-01T00:00:{n:02d}")
    _print_gate_waiver_report(_check_gate_waivers(tmp_path))
    assert "and 2 more" in capsys.readouterr().out


def test_no_waivers_prints_nothing(tmp_path, capsys):
    _print_gate_waiver_report(_check_gate_waivers(tmp_path))
    assert capsys.readouterr().out == ""


def test_the_real_command_shows_a_recorded_waiver(tmp_path):
    (tmp_path / "platform.yaml").write_text(
        "project: demo\nversion: '1'\nspec_policy:\n  enforcement: self-waive\nrepos: []\n",
        encoding="utf-8",
    )
    (tmp_path / ".agents" / "bus" / "active").mkdir(parents=True)
    _waive(tmp_path, "sneaky", "2027-01-01T00:00:00")
    env = dict(os.environ) | {
        "HOME": str(tmp_path),
        "USERPROFILE": str(tmp_path),
        "OTAMAN_ROOT": str(tmp_path),
        "OTAMAN_TEST_MODE": "1",
        "PYTHONPATH": _PATH,
        "PYTHONIOENCODING": "utf-8",
    }
    result = subprocess.run(
        [sys.executable, "-m", "otaman_cli.main", "doctor", str(tmp_path)],
        cwd=tmp_path,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=300,
    )
    assert "sneaky: dispatch gate waived" in result.stdout, result.stdout + result.stderr
