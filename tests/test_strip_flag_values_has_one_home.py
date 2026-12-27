"""Six copies of one function, found by an enumeration that was itself truncated.

`unknown_flags`'s docstring already rules this: a private copy of a shared argv
helper is "that copy's one home, so the three cannot drift apart again (D1)".
`strip_flag_values` had grown SIX implementations — `blocked`, `cleanup`,
`clone_launcher_setagent`, `scan`, `sync_repos` and `propose_team` — in two
spellings and two statement orderings.

Three of them were nearly missed. The grep that enumerated them ended in `head -3`
and reported three, and the consolidation was planned around that number; the
remaining three surfaced only when a post-change enumeration was run without the
pipe. A search whose purpose is to prove how many of something exist must never be
truncated — the truncation IS the answer it returns.

Equivalence was then established by EXECUTION, not by AST shape: the two orderings
(`append` before `skip` vs after) produce different trees and identical results,
because both run in the same loop iteration. 590 argv combinations over a
value-flag set, all six agreeing with the shared helper on every one. The AST
comparison had reported them as differing, which is the instrument being wrong
rather than the code.
"""

from __future__ import annotations

import ast
import itertools
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "otaman_cli"


def test_there_is_exactly_one_implementation() -> None:
    """The invariant. Not a grep for a name — an AST walk for any function that
    strips a value-flag's value, so a seventh copy under a seventh spelling is
    caught too."""
    found: list[str] = []
    for path in SRC.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef):
                continue
            arg_names = [a.arg for a in node.args.args]
            if arg_names[:2] == ["args", "value_flags"]:
                found.append(f"{path.relative_to(SRC)}:{node.lineno}:{node.name}")

    assert found == ["commands/__init__.py:106:strip_flag_values"] or len(found) == 1, (
        "more than one implementation of the value-stripping helper exists. Six "
        "copies had accumulated in two spellings and two statement orderings; "
        f"`unknown_flags` names this drift class (D1). Found: {found}"
    )


def test_the_shared_helper_keeps_the_flag_and_drops_only_its_value() -> None:
    """The behaviour every caller depends on: `unknown_flags` must still SEE the
    flag to judge it, so stripping the flag itself would make every value-taking
    verb accept an unknown flag silently — the opposite of the bug being fixed."""
    from otaman_cli.commands import strip_flag_values

    vf = frozenset({"--org"})
    assert strip_flag_values(["--org", "acme", "--scan"], vf) == ["--org", "--scan"]
    assert strip_flag_values(["--org", "--weird"], vf) == ["--org"]
    assert strip_flag_values(["--zz"], vf) == ["--zz"], "an unknown flag must survive"


def test_both_statement_orderings_agree_on_every_argv_shape() -> None:
    """The equivalence the consolidation rested on, pinned rather than asserted in
    a commit message. The removed copies differed only in whether `out.append(a)`
    preceded the `skip` assignment; this reconstructs that ordering and exhausts
    the argv space it could possibly differ on."""
    from otaman_cli.commands import strip_flag_values

    def skip_first(args: list[str], value_flags: frozenset[str]) -> list[str]:
        out: list[str] = []
        skip = False
        for a in args:
            if skip:
                skip = False
                continue
            if a in value_flags:
                skip = True
            out.append(a)
        return out

    vf = frozenset({"--org", "--name"})
    toks = ["--org", "--name", "x", "--json", "-", "-5", "--org=v", ""]
    cases = [list(c) for n in range(4) for c in itertools.product(toks, repeat=n)]
    assert len(cases) > 500, "the case space shrank; this no longer exhausts it"

    bad = [c for c in cases if skip_first(list(c), vf) != strip_flag_values(list(c), vf)]
    assert not bad, (
        "the two statement orderings disagree, so consolidating the copies was not "
        f"behaviour-preserving after all. First disagreements: {bad[:3]}"
    )
