"""RELEASE-CRITICAL regression: `otaman -i` ratify crashed and lost the ratification.

Roman ratified `bus-test-isolation` from the artifacts tree; the console flashed
and exited to bash, and the ratification did not land — no `approved_by`, no
commit, no broadcast, the change still `stage: dispatched`. He had seen the same
flash earlier in the day without looking closely, so earlier ratifications may
have been lost the same way. Reported by spec-agent, 20261225T141202, located
exactly.

Two defects in one line, both fatal:

    who = resolve_identity()          # app.py:2011

- `resolve_identity(program_root)` takes the root. The TypeError was raised inside
  a Textual callback, so the app DIED rather than reporting — which is why it
  looked like a flash instead of an error.
- `ratify_change(by: str)` wants a string; `who` was a `ConsoleIdentity`, so the
  object would have been wrong even if the call had worked.

Present in current main AND the installed 0.5.24.

There are TWO ratify handlers — `y` is bound at `app.py:1453` and again at
`app.py:2598` — and only one was broken. Ratifying from one screen worked and
from the artifacts tree did not, which is how it survived: the working path is
the one most people used. The structural guard below covers every call site
rather than this one line, because the defect was "one caller differs from five"
and nothing said so.
"""

from __future__ import annotations

import ast
import inspect
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parent.parent / "src" / "otaman_cli" / "console" / "app.py"


def _resolve_identity_calls() -> list[ast.Call]:
    tree = ast.parse(APP.read_text(encoding="utf-8"))
    return [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Call)
        and (
            getattr(n.func, "id", None) == "resolve_identity"
            or getattr(n.func, "attr", None) == "resolve_identity"
        )
    ]


def test_every_resolve_identity_call_passes_the_program_root() -> None:
    """The structural guard: no argument-less caller, anywhere in the console.

    This is the shape that hid the bug — five correct callers and one that was
    not, with nothing to notice the difference. A behavioural test of the fixed
    handler would not have caught the next one.
    """
    calls = _resolve_identity_calls()
    assert calls, "no resolve_identity calls found — has the module moved?"
    bad = [c.lineno for c in calls if len(c.args) + len(c.keywords) != 1]
    assert not bad, (
        "resolve_identity() called with no program root at app.py line(s) "
        f"{bad} — it raises TypeError inside a Textual callback, which kills the "
        "app instead of reporting, and the operator's action is silently lost"
    )


def test_no_bare_identity_object_is_passed_as_an_audited_by_field() -> None:
    """`ratify_change(by: str)`. Passing the dataclass is the second half of the bug.

    Traced through the ASSIGNMENT, because `by=who` names a variable and the first
    draft of this guard only looked at the keyword expression — it flagged both
    ratify sites, including the correct one, i.e. it failed on correct code.

    What is actually wrong is binding a BARE `resolve_identity(...)` to a name and
    then handing that name to `by=`. `by=who or ""` is truthy for a ConsoleIdentity,
    so it would have written an object repr into an audited approval field.
    """
    tree = ast.parse(APP.read_text(encoding="utf-8"))

    offenders: list[tuple[int, str]] = []
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        # Names bound to a BARE resolve_identity(...) — no attribute access.
        bare: dict[str, int] = {}
        for node in ast.walk(fn):
            if not isinstance(node, ast.Assign) or not isinstance(node.value, ast.Call):
                continue
            func = node.value.func
            if getattr(func, "id", None) != "resolve_identity" and (
                getattr(func, "attr", None) != "resolve_identity"
            ):
                continue
            for tgt in node.targets:
                if isinstance(tgt, ast.Name):
                    bare[tgt.id] = node.lineno
        if not bare:
            continue
        # ...then handed to an audited `by=`.
        for node in ast.walk(fn):
            if not isinstance(node, ast.Call):
                continue
            for kw in node.keywords:
                if kw.arg != "by":
                    continue
                for ref in ast.walk(kw.value):
                    if isinstance(ref, ast.Name) and ref.id in bare:
                        offenders.append((bare[ref.id], ref.id))

    assert not offenders, (
        "a bare resolve_identity() result is passed as an audited `by=` field: "
        f"{offenders}. ConsoleIdentity is truthy, so `by=x or ''` writes the object, "
        "not the operator. Use `.operator`."
    )


def test_resolve_identity_still_requires_the_root() -> None:
    """Guard the guard: if the signature gained a default, the guard above would
    still pass while the original crash became impossible — and a future reader
    would not know which. Pin the premise."""
    from otaman_cli.console.identity import resolve_identity

    sig = inspect.signature(resolve_identity)
    param = sig.parameters["program_root"]
    assert param.default is inspect.Parameter.empty, (
        "resolve_identity gained a default for program_root; re-derive whether the "
        "argument-less guard above still measures anything"
    )


def test_the_operator_attribute_exists_and_is_a_string() -> None:
    """The fix reads `.operator`; pin that it is the string `by:` expects."""
    from otaman_cli.console.identity import ConsoleIdentity

    hints = getattr(ConsoleIdentity, "__annotations__", {})
    assert "operator" in hints, "ConsoleIdentity has no `operator` field any more"
    assert "str" in str(hints["operator"]), (
        f"ConsoleIdentity.operator is {hints['operator']!r}, not a str — "
        "`ratify_change(by: str)` would be wrong again"
    )


@pytest.mark.parametrize("line_hint", [2598, 1453])
def test_both_ratify_key_bindings_still_exist(line_hint: int) -> None:
    """Two handlers for one audited act, which is the finding beyond the one-liner.

    Not asserting the line numbers — asserting that `y` is still bound more than
    once, so the next person reading this knows to check BOTH when they touch
    ratify. spec-agent flagged the duplication as worth a second look; this keeps
    it visible until someone consolidates them.
    """
    src = APP.read_text(encoding="utf-8")
    bindings = src.count('"y"')
    assert bindings >= 2, (
        "the console no longer binds `y` in two places. If the ratify handlers were "
        "consolidated, delete this test and say so; if one was removed, check the "
        "survivor is the one that resolves identity correctly."
    )
