"""observers-schema-ratification 3.1 — `observers:` validated at config-read
time and surfaced through doctor, plus the seam 4.1 guard.

Design D5: before this, the only thing that read an `observers:` entry was
plugin's post-commit hook, so a malformed block was discovered by a commit that
failed to notify — at the moment the notification was needed, by whoever was not
watching. These tests assert the verdict exists BEFORE any event.

Every expectation here is derived from `otaman_core.observers` rather than
restated, because a cli-local copy of the vocabulary passes every behavioural
assertion in this file and is still the exact defect the change closes (seam
4.1).
"""

from __future__ import annotations

import inspect
import sys
import textwrap
from pathlib import Path
from typing import Any

import pytest
from otaman_core.observers import EMITTABLE_KINDS, TRIGGER_KINDS

from otaman_cli.commands.misc_readonly import _validate_observers_shape
from otaman_cli.doctor import check_observers_shape


def _check(observers: Any, tmp_path: Path) -> dict[str, Any]:
    """Run the check over a config carrying *observers* verbatim."""
    return check_observers_shape({"observers": observers}, tmp_path)


@pytest.fixture
def pending_removal(monkeypatch: pytest.MonkeyPatch) -> str:
    """Make one still-declarable kind pending-removal, and return it.

    `pr` left the vocabulary in core #140, so PENDING_REMOVAL is now empty and
    these tests used to SKIP — which left the warn branch untested on this side
    at the same moment core's own tuple went empty. core-agent asked for exactly
    this (20261210T115807): monkeypatch rather than skip or delete, otherwise the
    path goes untested on both sides at once.

    Patched on core's module, because `unemittable()` reads the global at call
    time and this check imports the constant inside the function — so both see
    the patched value, and neither needs a cli-local copy to be testable.
    """
    import otaman_core.observers as core_observers

    kind = core_observers.EMITTABLE_KINDS[-1]
    monkeypatch.setattr(core_observers, "PENDING_REMOVAL", (kind,))
    return kind


# ---------------------------------------------------------------------------
# 1. The canonical shape is accepted — both forms, identical meaning


def test_bare_string_is_accepted_and_expands_to_every_emittable_kind(tmp_path: Path):
    result = _check(["cto-reviewer"], tmp_path)

    assert result["status"] == "ok"
    assert result["details"]["roles"] == ["cto-reviewer"]
    assert result["details"]["triggers"]["cto-reviewer"] == list(EMITTABLE_KINDS)


def test_absent_triggers_expands_to_CORES_emittable_set(tmp_path: Path):
    """By identity with the constant, not against a hand-written list.

    A cli-local tuple reproducing today's eight strings would satisfy a literal
    comparison and still be the defect. Iterating EMITTABLE_KINDS means the
    assertion follows core when core changes.
    """
    result = _check([{"role": "cto-reviewer"}], tmp_path)

    resolved = result["details"]["triggers"]["cto-reviewer"]
    assert result["status"] == "ok"
    for kind in EMITTABLE_KINDS:
        assert kind in resolved, f"{kind} is emittable in core but not resolved here"
    assert len(resolved) == len(EMITTABLE_KINDS)


def test_the_two_forms_carry_identical_meaning(tmp_path: Path):
    """D2's whole point: a bare name and its expanded map form must agree."""
    bare = _check(["cto-reviewer"], tmp_path)["details"]["triggers"]
    mapped = _check([{"role": "cto-reviewer"}], tmp_path)["details"]["triggers"]

    assert bare == mapped


def test_explicit_triggers_are_reported_as_declared(tmp_path: Path):
    scoped = [k for k in EMITTABLE_KINDS][:2]
    result = _check([{"role": "cto-reviewer", "triggers": scoped}], tmp_path)

    assert result["status"] == "ok"
    assert result["details"]["triggers"]["cto-reviewer"] == scoped


# ---------------------------------------------------------------------------
# 2. Refused shapes FAIL, quoting core's own message


@pytest.mark.parametrize(
    "bad",
    [
        pytest.param([{"role": "cto-reviewer", "triggers": []}], id="empty-triggers"),
        pytest.param([{"role": "cto-reviewer", "trigers": ["ci-change"]}], id="typo-key"),
        pytest.param([{"triggers": ["code-change"]}], id="missing-role"),
        pytest.param(["9lives"], id="bad-role-pattern"),
        pytest.param(["  cto-reviewer  "], id="untrimmed-role"),
        pytest.param([{"role": "cto-reviewer", "triggers": ["nope"]}], id="unknown-kind"),
        pytest.param("cto-reviewer", id="not-a-list"),
    ],
)
def test_a_refused_shape_is_an_operator_visible_failure(bad: Any, tmp_path: Path):
    result = _check(bad, tmp_path)

    assert result["status"] == "fail"
    assert result["details"]["declared"] is True
    assert result["details"]["error"]
    [issue] = result["issues"]
    assert issue["severity"] == "high"
    # Core's message is carried verbatim, so cli and the hook cannot describe
    # one config differently — the divergence this change exists to close.
    assert result["details"]["error"] in issue["message"]


def test_the_empty_triggers_refusal_explains_the_absent_alternative(tmp_path: Path):
    """The silent-failure class: `[]` reads as a subscription and is none."""
    result = _check([{"role": "cto-reviewer", "triggers": []}], tmp_path)

    assert "Omit 'triggers' entirely" in result["details"]["error"]


def test_the_fix_hint_names_the_file_and_how_to_list_the_vocabulary(tmp_path: Path):
    result = _check([{"role": "cto-reviewer", "triggers": []}], tmp_path)

    fix = result["issues"][0]["fix"]
    assert str(tmp_path / "platform.yaml") in fix
    # The operator is sent to core's own lister rather than to a copy in a doc.
    assert "otaman_core.observers" in fix


# ---------------------------------------------------------------------------
# 3. A kind that validates but can never fire WARNS (D4/D5)


def test_an_unemittable_kind_warns_rather_than_passing_silently(
    tmp_path: Path, pending_removal: str
):
    kind = pending_removal
    result = _check([{"role": "cto-reviewer", "triggers": [kind]}], tmp_path)

    assert result["status"] == "warn"
    assert result["details"]["unemittable_declared"] == [kind]
    assert any(kind in i["message"] for i in result["issues"])
    assert any("never fire" in i["message"] for i in result["issues"])


def test_an_unemittable_kind_is_not_a_validation_failure(tmp_path: Path, pending_removal: str):
    """It validates. Promoting it to a failure would make a warning
    indistinguishable from an error, which is the inverse of D4."""
    kind = pending_removal
    result = _check([{"role": "cto-reviewer", "triggers": [kind]}], tmp_path)

    assert result["status"] != "fail"


def test_pr_is_now_refused_outright_rather_than_warned(tmp_path: Path):
    """The warn -> fail move core measured when `pr` left the vocabulary (#140).

    It used to be "validates but can never fire" (warn); it is now "not a kind at
    all" (fail), because parse_observers refuses an unknown kind before the
    unemittable check is reached. Pinned so the transition is a recorded
    behaviour change rather than something a later reader has to re-derive.
    """
    assert "pr" not in TRIGGER_KINDS, "pr is back in the vocabulary — revisit this test"

    result = _check([{"role": "cto-reviewer", "triggers": ["pr"]}], tmp_path)

    assert result["status"] == "fail"
    assert "pr" in result["details"]["error"]


def test_the_warn_branch_is_dormant_not_deleted(tmp_path: Path, pending_removal: str):
    """core-agent kept PENDING_REMOVAL as an empty tuple rather than deleting it,
    so the mechanism survives for the next kind that has to leave. This asserts
    the consumer side survived too: with a kind pending removal, the warn fires.
    """
    result = _check([{"role": "cto-reviewer", "triggers": [pending_removal]}], tmp_path)

    assert result["status"] == "warn"
    assert result["details"]["pending_removal"] == [pending_removal]


def test_the_emittable_set_alone_draws_no_warning(tmp_path: Path):
    result = _check([{"role": "cto-reviewer", "triggers": list(EMITTABLE_KINDS)}], tmp_path)

    assert result["status"] == "ok"
    assert result["issues"] == []


# ---------------------------------------------------------------------------
# 4. no-silent-success: did-not-check reads differently from checked-clean


def test_an_absent_block_says_undeclared_not_valid(tmp_path: Path):
    result = check_observers_shape({}, tmp_path)

    assert result["status"] == "ok"
    assert result["details"] == {"checked": True, "declared": False, "observers": 0}


def test_core_unimportable_is_a_warning_that_says_it_did_not_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """A None entry in sys.modules makes the `from ... import` raise ImportError.

    monkeypatch.setitem undoes it at teardown — a bare `sys.modules[...] = None`
    would leak into every later test FILE in the run.
    """
    monkeypatch.setitem(sys.modules, "otaman_core.observers", None)

    result = check_observers_shape({"observers": [{"role": "cto-reviewer"}]}, tmp_path)

    assert result["status"] == "warn"
    assert result["details"]["checked"] is False
    assert "NOT CHECKED" in result["issues"][0]["message"]


def test_a_malformed_block_is_not_silently_passed_when_core_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """The guard that matters: the unimportable path must not return `ok` on a
    block it never parsed."""
    monkeypatch.setitem(sys.modules, "otaman_core.observers", None)

    bad = {"observers": [{"role": "cto-reviewer", "triggers": []}]}
    result = check_observers_shape(bad, tmp_path)

    assert result["status"] != "ok"


# ---------------------------------------------------------------------------
# 5. Seam 4.1 — no cli-local copy of the vocabulary


def test_the_check_declares_no_kind_list_of_its_own():
    """Comments are stripped BEFORE grepping.

    Without that, a docstring naming a kind creates a false pass and the guard
    becomes a tripwire — it would still be green on the day someone inlines the
    real list next to a comment that mentions one.
    """
    src = inspect.getsource(check_observers_shape)
    code = "\n".join(
        line for line in textwrap.dedent(src).splitlines() if not line.strip().startswith("#")
    )
    # Drop the docstring too: it is prose, not the thing under guard.
    body = code.split('"""', 2)[-1]

    for kind in TRIGGER_KINDS:
        for literal in (f"'{kind}'", f'"{kind}"'):
            assert literal not in body, (
                f"{literal} is restated in check_observers_shape — read it from "
                "otaman_core.observers instead (seam 4.1)"
            )


def test_the_check_is_actually_wired_into_run_doctor(tmp_path: Path):
    """Presence of the function proves nothing; this proves it runs."""
    from otaman_cli.doctor import run_doctor

    (tmp_path / "platform.yaml").write_text(
        "project: t\nversion: '1.0'\nobservers:\n  - cto-reviewer\n", encoding="utf-8"
    )

    report = run_doctor(tmp_path)

    names = [c["check"] for c in report["checks"]]
    assert "observers_shape" in names


def test_run_doctor_reports_a_bad_block_as_a_failing_check(tmp_path: Path):
    from otaman_cli.doctor import run_doctor

    (tmp_path / "platform.yaml").write_text(
        "project: t\nversion: '1.0'\nobservers:\n  - role: cto-reviewer\n    triggers: []\n",
        encoding="utf-8",
    )

    report = run_doctor(tmp_path)

    [row] = [c for c in report["checks"] if c["check"] == "observers_shape"]
    assert row["status"] == "fail"
    assert any(i["check"] == "observers_shape" for i in report["issues"])


# ---------------------------------------------------------------------------
# 6. `otaman validate` surfaces the same verdict at config-read time


def test_validate_fails_on_a_refused_shape(tmp_path: Path, capsys):
    cfg = tmp_path / "platform.yaml"
    cfg.write_text(
        "project: t\nversion: '1.0'\nobservers:\n"
        "  - role: cto-reviewer\n    trigers: [ci-change]\n",
        encoding="utf-8",
    )

    rc = _validate_observers_shape(cfg)

    assert rc == 1
    out = capsys.readouterr().out
    assert "trigers" in out
    assert "OBSERVERS VALIDATION FAILED" in out


def test_validate_warns_but_passes_on_an_unemittable_kind(
    tmp_path: Path, capsys, pending_removal: str
):
    cfg = tmp_path / "platform.yaml"
    cfg.write_text(
        "project: t\nversion: '1.0'\nobservers:\n"
        f"  - role: cto-reviewer\n    triggers: [{pending_removal}]\n",
        encoding="utf-8",
    )

    rc = _validate_observers_shape(cfg)

    assert rc == 0, "a warning must not fail validate"
    assert pending_removal in capsys.readouterr().out


def test_validate_is_silent_and_passing_on_a_clean_block(tmp_path: Path, capsys):
    cfg = tmp_path / "platform.yaml"
    cfg.write_text("project: t\nversion: '1.0'\nobservers:\n  - cto-reviewer\n", encoding="utf-8")

    rc = _validate_observers_shape(cfg)

    assert rc == 0
    assert capsys.readouterr().out == ""


def test_validate_on_an_unreadable_config_is_a_no_op(tmp_path: Path):
    """Nothing to check is not a validation failure — the schema validator has
    already spoken about the file itself."""
    assert _validate_observers_shape(tmp_path / "nope.yaml") == 0


def test_cmd_validate_actually_calls_the_observers_check(tmp_path: Path, capsys):
    """Wiring, not presence.

    Every test above exercises `_validate_observers_shape` directly, which stays
    green on the day the call is dropped from `cmd_validate`. This asserts the
    verdict reaches the command's own output. The schema validator's exit code
    is deliberately not asserted — a minimal fixture may fail it for unrelated
    reasons, and that would make this test pass for the wrong reason.
    """
    from otaman_cli.commands.misc_readonly import cmd_validate

    cfg = tmp_path / "platform.yaml"
    cfg.write_text(
        "project: t\nversion: '1.0'\nrepos: []\nobservers:\n"
        "  - role: cto-reviewer\n    trigers: [ci-change]\n",
        encoding="utf-8",
    )

    cmd_validate([str(cfg)])

    out = capsys.readouterr().out
    # Asserted on a string ONLY this check emits. A first attempt asserted on
    # the typo key itself and passed with the call removed — the schema
    # validator echoes the offending key too, so that version proved nothing.
    assert "OBSERVERS VALIDATION FAILED" in out
    assert "observers: invalid shape" in out
