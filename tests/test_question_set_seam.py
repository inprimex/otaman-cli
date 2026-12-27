"""program-creation-one-door 1b.2 — the question set's two homes must not diverge.

The wizard's questions live in two places: the authoritative
`otaman-meta/onboarding/program-init-questions.yaml` and
`runner._builtin_questions`, a minimal fallback so the wizard works when the
otaman folder is absent.

THE CHECK LIVES IN DOCTOR, not in pytest, and that is the task. CI checks out
otaman-core, -bridge, -plugin and -adapters and NOT otaman-meta, so a pytest
comparison would SKIP on every CI run and pass locally — the silent-skip shape
this suite has been bitten by. Doctor runs where the authoritative file is.

So these tests check the CHECK: that it compares the right field, tolerates the
difference design D8 blesses, and reports NOT CHECKED rather than a clean verdict
when it could not look.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

from otaman_cli.doctor import check_question_set_drift  # noqa: E402
from otaman_cli.onboard.program_init.runner import (  # noqa: E402
    AUTHORITATIVE_QUESTION_SET,
    _builtin_questions,
)


def _invoked_in_doctors_run_list(fn_name: str) -> bool:
    """Is `fn_name` actually called in `run_doctor`'s checks list?

    Reads the list block rather than matching a literal call shape. The literal
    form broke when every entry gained a crash guard (`_safe_check(check_x, ...)`
    instead of `check_x(...)`, cli #394) — the check was still invoked and the
    assertion still failed, which is a guard reporting on its own phrasing rather
    than on the wiring it exists to protect.
    """
    import inspect

    from otaman_cli import doctor as _doctor_mod

    src = inspect.getsource(_doctor_mod.run_doctor)
    block = re.search(r"checks = \[\n(.*?)\n    \]", src, re.S)
    assert block, "run_doctor no longer has a checks list this guard can read"
    return bool(re.search(rf"\b{re.escape(fn_name)}\b", block.group(1)))


REL = AUTHORITATIVE_QUESTION_SET.split("/", 1)[1]


def _write_authoritative(root: Path, questions: list[dict]) -> None:
    """Place a question set where the check looks: <root>/<rel>."""
    path = root / REL
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump({"questions": questions}), encoding="utf-8")


def _first_builtin_with_mapping() -> dict:
    for q in _builtin_questions():
        if q.get("id") and q.get("output_mapping") is not None:
            return q
    pytest.skip("no built-in question carries an output_mapping to compare")


# ---------------------------------------------------------------- the verdict


def test_a_disagreeing_output_mapping_is_reported(tmp_path: Path) -> None:
    """The invariant that matters: where the answer LANDS."""
    q = _first_builtin_with_mapping()
    _write_authoritative(
        tmp_path,
        [{"id": q["id"], "label": q.get("label", "x"), "output_mapping": "somewhere.else"}],
    )

    result = check_question_set_drift({}, tmp_path)

    assert result["status"] == "warn", result
    assert any(str(q["id"]) in i["message"] for i in result["issues"]), result["issues"]
    assert any("somewhere.else" in i["message"] for i in result["issues"]), (
        "the issue does not name what the authoritative file actually says"
    )


def test_a_differing_LABEL_is_not_a_failure(tmp_path: Path) -> None:
    """Design D8 rules otaman-meta's label correct and the built-in's wrong.

    So label equality is NOT the invariant, and asserting it would fail on data
    the spec has already blessed. This is the test that keeps the check narrow.
    """
    q = _first_builtin_with_mapping()
    _write_authoritative(
        tmp_path,
        [
            {
                "id": q["id"],
                "label": "A deliberately different and more correct label",
                "output_mapping": q["output_mapping"],
            }
        ],
    )

    result = check_question_set_drift({}, tmp_path)

    assert result["status"] == "ok", (
        "a label difference was reported as drift; D8 says the two labels "
        "legitimately differ:\n" + repr(result["issues"])
    )


def test_a_question_only_in_one_home_is_not_drift(tmp_path: Path) -> None:
    """The fallback is a SUBSET by design — 20 of 34 ids overlap on the live corpus."""
    _write_authoritative(
        tmp_path, [{"id": "a-question-the-fallback-does-not-have", "output_mapping": "x.y"}]
    )
    result = check_question_set_drift({}, tmp_path)
    assert result["status"] == "ok", result
    assert result["details"]["ids_compared"] == 0


# ------------------------------------------------------------- NOT CHECKED


def test_an_absent_authoritative_file_is_NOT_CHECKED_not_healthy(tmp_path: Path) -> None:
    """no-silent-success clause 2 — "could not check" is not "checked and fine".

    This is the common case in CI, which is exactly why it must not read as a pass.
    """
    result = check_question_set_drift({}, tmp_path)

    assert result["status"] == "warn", (
        "an absent authoritative file produced a clean verdict, so the row reads as "
        "'the question sets agree' when nothing was compared"
    )
    assert result["details"]["checked"] is False
    assert any("NOT CHECKED" in i["message"] for i in result["issues"]), result["issues"]


def test_an_unreadable_file_is_NOT_CHECKED(tmp_path: Path) -> None:
    path = tmp_path / REL
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{{{ not yaml", encoding="utf-8")

    result = check_question_set_drift({}, tmp_path)

    assert result["status"] == "warn"
    assert result["details"]["checked"] is False


# ------------------------------------------------------- against the real file


def test_the_two_homes_agree_on_the_live_corpus() -> None:
    """Run the check where the authoritative file actually is.

    Skipped rather than faked when otaman-meta is absent, and it SAYS so — this is
    the arm CI cannot run, and pretending otherwise is the thing the task's "assert
    the fallback against it rather than against a local copy" rules out.
    """
    meta = Path(__file__).resolve().parent.parent.parent / "otaman-meta"
    if not (meta / REL).is_file():
        pytest.skip(f"NOT CHECKED — {meta / REL} absent (CI does not check out otaman-meta)")

    result = check_question_set_drift({}, meta)

    assert result["status"] == "ok", (
        "the built-in fallback has drifted from the authoritative question set:\n"
        + "\n".join(i["message"] for i in result["issues"])
    )
    assert result["details"]["ids_compared"] > 0, (
        "nothing was compared, so the OK above means nothing: " + repr(result["details"])
    )


# ------------------------------------------------------------------ wiring


def test_the_check_runs_as_part_of_doctor() -> None:
    """A check nothing calls is a check that does not run."""

    assert _invoked_in_doctors_run_list("check_question_set_drift"), (
        "the check is defined but never invoked in doctor's run list"
    )


def test_the_authoritative_home_is_named_once() -> None:
    """1b.2 — "name which is authoritative". One constant, not a repeated string."""
    assert AUTHORITATIVE_QUESTION_SET.endswith("program-init-questions.yaml")
    assert "otaman-meta" in AUTHORITATIVE_QUESTION_SET

    import inspect

    from otaman_cli import doctor as doctor_mod

    src = inspect.getsource(doctor_mod.check_question_set_drift)
    assert "AUTHORITATIVE_QUESTION_SET" in src, (
        "doctor hardcodes the path instead of consuming the constant — a second "
        "spelling of the authoritative home is a third home"
    )
