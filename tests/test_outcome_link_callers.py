"""outcome-id-key-and-enforcement 3.1: cli gives core the program.

Real core, real `otaman spec gate`, console and doctor readers, in a throwaway
`block` program with its own outcome register.
"""

from __future__ import annotations

import pytest

from otaman_cli.commands.doctor import _check_outcome_link, _print_outcome_link_report
from otaman_cli.commands.spec import cmd_spec, dispatch_gate_check
from otaman_cli.console.bus import Program
from otaman_cli.console.lifecycle import archive_change, change_detail
from otaman_cli.console.tree import _change_outcome_id

pytest.importorskip("otaman_core.outcome_link")

REGISTER = """outcomes:
  - {id: JTBD-1-ready, status: Approved, chosen-solution: S-1}
  - {id: JTBD-2-draft, status: Drafting}
"""


@pytest.fixture
def root(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    meta = tmp_path / "meta"
    (meta / ".agents" / "bus" / "active" / "acks").mkdir(parents=True)
    (tmp_path / "strategy").mkdir()
    (tmp_path / "strategy" / "outcomes.yaml").write_text(REGISTER, "utf-8")
    (meta / "platform.yaml").write_text(
        "project: t\nversion: '1.0'\nprogram:\n  registries: {strategy_repo: strategy}\n"
        "spec_policy: {enforcement: block}\nspecs: {path: ../specs}\n"
        "repos:\n  - {name: strategy, path: ../strategy, owner: s-agent}\n",
        "utf-8",
    )
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("OTAMAN_ROOT", str(meta))
    monkeypatch.setenv("OTAMAN_TEST_MODE", "1")
    monkeypatch.delenv("OTAMAN_STRATEGY_DIR", raising=False)
    monkeypatch.delenv("OTAMAN_GATE_AUDIT_ROOT", raising=False)
    monkeypatch.chdir(meta)
    return meta


def change(root, name, link="", stage="spec-approved"):
    folder = root.parent / "specs" / "openspec" / "changes" / name
    folder.mkdir(parents=True)
    (folder / ".openspec.yaml").write_text(
        f"stage: {stage}\napproved_by: human via cli\nscr_approved_by: human\n{link}", "utf-8"
    )
    return name


def gate(root, capsys, name, at):
    code = cmd_spec(["gate", name, "--at", at])
    return code, capsys.readouterr().out


@pytest.mark.parametrize("at", ["merge", "dispatch", "archive"])
def test_no_id_and_an_unknown_id_are_refused(root, capsys, at):
    change(root, "none")
    change(root, "unknown", "outcome-id: JTBD-9-nothing\n")

    code, out = gate(root, capsys, "none", at)
    assert code == 1 and "outcome-id" in out
    code, out = gate(root, capsys, "unknown", at)
    assert code == 1 and "JTBD-9-nothing" in out


@pytest.mark.parametrize("at", ["merge", "dispatch", "archive"])
def test_not_ready_is_allowed_and_reported(root, capsys, at):
    change(root, "draft", "outcome-id: JTBD-2-draft\n")

    code, out = gate(root, capsys, "draft", at)

    assert code == 0
    assert "note: outcome 'JTBD-2-draft' is Drafting" in out


def test_ready_passes_with_nothing_to_report(root, capsys):
    change(root, "ready", "outcome-id: JTBD-1-ready\n")

    code, out = gate(root, capsys, "ready", "merge")

    assert code == 0 and "note:" not in out


def test_not_authored_is_not_asked(root, capsys):
    change(root, "early", stage="proposed")

    assert "outcome" not in gate(root, capsys, "early", "merge")[1]


def test_assign_reports_and_refuses(root):
    change(root, "none")
    change(root, "draft", "outcome-id: JTBD-2-draft\n")

    assert dispatch_gate_check(root, "none")[0] is False
    allowed, lines = dispatch_gate_check(root, "draft")
    assert allowed and "is Drafting" in "\n".join(lines)


def test_a_hook_copy_reads_the_real_register(root, capsys, tmp_path, monkeypatch):
    change(root, "unknown", "outcome-id: JTBD-9-nothing\n")
    copy = tmp_path / "copy" / "deep" / "meta"
    copy.mkdir(parents=True)
    text = (root / "platform.yaml").read_text("utf-8")
    text = text.replace("../specs", (root.parent / "specs").as_posix())
    (copy / "platform.yaml").write_text(text, "utf-8")
    monkeypatch.setenv("OTAMAN_GATE_AUDIT_ROOT", str(root))

    code, out = gate(copy, capsys, "unknown", "merge")

    assert code == 1 and "is not in the outcome register" in out


def test_the_console_detail_and_archive(root):
    change(root, "none")
    program = Program(name="demo", root=root)

    gates = change_detail(program, "none")["gates"]
    assert all("outcome-id" in "".join(g["violations"]) for g in gates.values())
    ok, message = archive_change(program, "none", surface="console")
    assert not ok and "outcome-id" in message


@pytest.mark.parametrize(
    "link, found",
    [
        ("outcome-id: JTBD-1-ready\noutcome: users log in\n", "JTBD-1-ready"),
        ("outcome: JTBD-1-ready\n", "JTBD-1-ready"),
        ("outcome: JTBD-1 users log in\n", None),
    ],
)
def test_the_tree_reads_the_link_as_core_does(root, link, found):
    change(root, "c", link)

    assert _change_outcome_id(Program(name="demo", root=root), "c") == found


def test_doctor_lists_what_each_lacks(root, capsys):
    change(root, "draft", "outcome-id: JTBD-2-draft\n")
    change(root, "none")
    change(root, "ready", "outcome-id: JTBD-1-ready\n")
    change(root, "early", stage="proposed")

    result = _check_outcome_link(root)
    _print_outcome_link_report(result)
    out = capsys.readouterr().out

    assert [line.split(":")[0] for line in result["not_ready"]] == ["draft"]
    assert [line.split(":")[0] for line in result["refused"]] == ["none"]
    assert "is Drafting" in out and "ready:" not in out and "early" not in out


def test_a_program_without_a_register_is_untouched(root, capsys):
    text = (root / "platform.yaml").read_text("utf-8")
    (root / "platform.yaml").write_text(
        text.replace("program:\n  registries: {strategy_repo: strategy}\n", ""), "utf-8"
    )
    change(root, "none")

    assert gate(root, capsys, "none", "merge")[0] == 0
    _print_outcome_link_report(_check_outcome_link(root))
    assert capsys.readouterr().out == ""
