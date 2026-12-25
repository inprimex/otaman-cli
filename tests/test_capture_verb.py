"""captured-items 1.2 — the `otaman capture` verb.

Design D3:

    otaman capture "<title>" [--note ...] [--target-type ...]
    otaman capture --suspend <agent> <change> <task> ["<title>"]

The verb parses and writes; the schema and its kind-conditional rules live in
`otaman_cli.captured` (1.1), so the console view (1.3) and this cannot disagree
about what a valid item is.

Built against the two single homes rather than a hand-rolled argv loop. That is
not stylistic: three verbs hand-rolled it and all three failed silently —
`otaman cleanup --help` ARCHIVED 12 messages (2026-10-03), `otaman scan --help`
wrote, and `otaman init`'s version cost a fleet-wide advisory because it executed
a scan and could repoint a `.otaman` marker. A new write-capable verb has no
excuse to repeat it, so help-before-side-effect and refuse-unknown-flags are
asserted here directly.
"""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("pydantic")
pytest.importorskip("yaml")

from otaman_cli.captured import CapturedKind, CapturedStatus, captured_dir, list_items  # noqa: E402
from otaman_cli.commands.capture import cmd_capture  # noqa: E402


@pytest.fixture
def program(tmp_path: Path, monkeypatch) -> Path:
    (tmp_path / ".agents").mkdir()
    (tmp_path / "platform.yaml").write_text("project: p\nrepos: []\n", encoding="utf-8")
    from otaman_cli.commands import capture as mod

    monkeypatch.setattr(mod, "find_project_root", lambda *a, **k: tmp_path, raising=False)
    monkeypatch.setattr(mod, "resolve_agent_identity", lambda *a, **k: "cli-agent", raising=False)
    return tmp_path


# ----------------------------------------------------------------- the forms


def test_the_idea_form_writes_a_parked_idea(program: Path) -> None:
    assert cmd_capture(["runner socket idea", "--note", "from the E2E"]) == 0
    (item,) = list_items(program)
    assert item.kind is CapturedKind.IDEA
    assert item.title == "runner socket idea"
    assert item.note == "from the E2E"
    assert item.status is CapturedStatus.PARKED
    assert item.created_by == "cli-agent"


def test_the_idea_form_accepts_a_target_type(program: Path) -> None:
    assert cmd_capture(["an idea", "--target-type", "outcome"]) == 0
    assert list_items(program)[0].target_type.value == "outcome"


def test_the_suspend_form_writes_a_ref(program: Path) -> None:
    assert cmd_capture(["--suspend", "cli-agent", "destructive-flag-safety", "2.1"]) == 0
    (item,) = list_items(program)
    assert item.kind is CapturedKind.SUSPEND_REF
    assert item.ref is not None
    assert (item.ref.agent, item.ref.change, item.ref.task) == (
        "cli-agent",
        "destructive-flag-safety",
        "2.1",
    )


def test_the_suspend_form_derives_a_title_when_none_is_given(program: Path) -> None:
    """A ref without a title is still citeable — the change and task ARE the title."""
    assert cmd_capture(["--suspend", "cli-agent", "dfs", "2.1"]) == 0
    assert list_items(program)[0].title == "dfs 2.1"


def test_the_suspend_form_takes_an_explicit_title(program: Path) -> None:
    assert cmd_capture(["--suspend", "a", "c", "1.1", "stepped away mid-sabotage"]) == 0
    assert list_items(program)[0].title == "stepped away mid-sabotage"


# ------------------------------------------------- help before any side effect


@pytest.mark.parametrize("args", [["--help"], ["help"], ["a title", "--help"], ["-h"]])
def test_help_wins_over_every_argument_shape_and_writes_nothing(
    program: Path, args: list[str]
) -> None:
    """`otaman cleanup --help` archived 12 real messages. Never again, anywhere.

    Including `"a title" --help`, which is the shape that bit cleanup: help asked
    for AFTER a positional still has to win.
    """
    assert cmd_capture(args) == 0
    assert not captured_dir(program).exists() or not list(captured_dir(program).glob("*.yaml"))


def test_no_arguments_prints_usage_and_writes_nothing(program: Path) -> None:
    assert cmd_capture([]) == 1
    assert not captured_dir(program).exists()


# --------------------------------------------------------- refusing bad input


def test_an_unknown_flag_is_refused_not_swallowed(program: Path) -> None:
    """The defect class: a token the parser does not know became a POSITIONAL.

    Here that would make `--target-typo` the TITLE and `outcome` a second
    positional, writing a parked item named after a typo.
    """
    assert cmd_capture(["x", "--target-typo", "outcome"]) == 2
    assert not captured_dir(program).exists()


def test_a_value_flag_with_no_value_is_refused(program: Path) -> None:
    assert cmd_capture(["x", "--note"]) == 2
    assert not captured_dir(program).exists()


def test_suspend_without_its_three_arguments_is_refused(program: Path) -> None:
    assert cmd_capture(["--suspend", "cli-agent"]) == 2
    assert not captured_dir(program).exists()


def test_target_type_on_a_suspend_ref_is_refused_naming_the_FLAG(program: Path, capsys) -> None:
    """The model refuses it too; the verb names the flag the operator typed.

    A refusal naming `target_type` when they typed `--target-type` makes them
    hunt for the mapping.
    """
    assert cmd_capture(["--suspend", "a", "c", "1", "--target-type", "outcome"]) == 2
    assert "--target-type" in capsys.readouterr().out


def test_an_invalid_target_type_is_refused_by_the_schema(program: Path) -> None:
    """The verb does not re-derive the enum; 1.1's model is the one authority."""
    assert cmd_capture(["x", "--target-type", "not-a-real-type"]) == 2
    assert not captured_dir(program).exists()


def test_a_blank_title_is_refused(program: Path) -> None:
    assert cmd_capture(["   "]) == 2
    assert not captured_dir(program).exists()


def test_outside_a_program_it_refuses_rather_than_guessing(tmp_path: Path, monkeypatch) -> None:
    from otaman_cli.commands import capture as mod

    monkeypatch.setattr(mod, "find_project_root", lambda *a, **k: None, raising=False)
    assert cmd_capture(["an idea"]) == 1


# -------------------------------------------------------------- the register


def test_capture_is_in_the_write_register() -> None:
    """dfs 3.1 — a new write-capable verb fails the suite until it is registered.

    It did: `test_every_registered_verb_is_in_the_register` refused with
    `absent from write_register.REGISTER: capture` while this verb was being
    built. Pinned here too so the two tasks' guards are visibly connected.
    """
    import otaman_cli.main  # noqa: F401
    from otaman_cli.write_register import REGISTER, write_capable

    assert "capture" in REGISTER
    assert "capture" in write_capable()
