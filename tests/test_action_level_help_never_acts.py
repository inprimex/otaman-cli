"""`<verb> <action> --help` must answer, not perform the action.

#357 and #358 fixed VERB-level help in seven verbs and left a corpus guard that
asks every verb `--help`. That guard checks one level and claimed coverage —
which is the flaw core-agent had just warned me about in a different guard of
mine, an hour earlier, and which I then shipped here.

core-agent found it the expensive way (20261225T174012): they ran
`otaman spec sweep --help` specifically to find out whether sweep WRITES before
running it, and it ran the full sweep for ~2 minutes. Reading help to avoid
running something is exactly the habit the defect punishes.

They then retracted the framing, crediting #358 with the fix. The retraction was
too generous and I measured it: #358 covered the verb level only, and seven
verbs ignored help one level down.

THE COMPOSITION IS WHAT MAKES IT MORE THAN SLOW. `_cmd_sweep` reads `--apply`
from the same `rest` list, so `otaman spec sweep --apply --help` would have
ignored the help and WRITTEN ticks into otaman-specs. That is the
`otaman cleanup --help` incident exactly, which archived 12 real messages.
"""

from __future__ import annotations

import io
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest

#: (verb, action) pairs measured 2026-12-25 as ignoring `--help` at the action
#: level. The first ran a 2-minute sweep; the rest ran their action or, for
#: `runner platforms`, read the flag as a subcommand name.
MEASURED_BROKEN = [
    ("spec", "sweep"),
    ("spec", "status"),
    ("launcher", "list"),
    ("git-host", "detect"),
    ("policy", "list"),
    ("pm", "status"),
    ("runner", "platforms"),
]


def _handler(verb: str):
    import otaman_cli.main  # noqa: F401
    from otaman_cli import commands

    spec = commands.get(verb)
    assert spec is not None, f"{verb} is not registered"
    return spec.handler


def _ask(verb: str, argv: list[str]) -> tuple[int, str]:
    buf = io.StringIO()
    with redirect_stdout(buf), redirect_stderr(buf):
        rc = _handler(verb)(argv)
    return rc, buf.getvalue()


@pytest.mark.parametrize(("verb", "action"), MEASURED_BROKEN, ids=lambda v: str(v))
def test_action_level_help_is_answered(verb: str, action: str) -> None:
    rc, out = _ask(verb, [action, "--help"])
    assert rc == 0, f"`otaman {verb} {action} --help` returned {rc}"
    assert "usage" in out.lower(), (
        f"`otaman {verb} {action} --help` printed no usage — it performed the "
        f"action instead:\n{out[:400]}"
    )


def test_help_wins_over_a_destructive_flag_beside_it() -> None:
    """The composition, pinned on its own.

    `spec sweep --apply` WRITES ticks into otaman-specs. An operator adding
    `--help` to check before committing to it must get help, not the write —
    which is the `cleanup --help` incident restated with a different verb.
    """
    rc, out = _ask("spec", ["sweep", "--apply", "--help"])
    assert rc == 0
    assert "usage" in out.lower(), out[:400]
    assert "Durable tick" not in out and "applied" not in out.lower(), (
        "the sweep ran despite --help:\n" + out[:400]
    )


def test_help_before_the_action_still_works() -> None:
    """Position must not matter — `wants_help` scans every argument."""
    for argv in (["--help", "sweep"], ["sweep", "--help"], ["-h", "sweep"]):
        rc, out = _ask("spec", argv)
        assert rc == 0, argv
        assert "usage" in out.lower(), argv


def test_an_unknown_action_is_still_refused_rather_than_helped() -> None:
    """Fixing help must not swallow a typo'd action into a help dump."""
    rc, out = _ask("spec", ["not-an-action"])
    assert rc == 2
    assert "Unknown spec action" in out, out


def test_a_real_action_without_help_still_REACHES_its_handler(tmp_path, monkeypatch) -> None:
    """Guard the guard, and the first version of this was vacuous.

    It asked `spec not-an-action` and expected "Unknown spec action" — but the
    unknown-action lookup runs BEFORE the help guard, so making the guard
    unconditional (`if True:`) still passed. Caught by sabotage: all 11 tests
    passed with every spec action turned into a help dump.

    So this drives a REAL action and asserts it reached its handler. `sweep` on a
    program with no specs repo reports exactly that, which only `_cmd_sweep` can
    say — usage text would mean the guard swallowed it.
    """
    (tmp_path / ".agents").mkdir()
    (tmp_path / "platform.yaml").write_text("project: s\nrepos: []\n", encoding="utf-8")
    from otaman_cli.commands import spec as spec_mod

    monkeypatch.setattr(spec_mod, "find_project_root", lambda *a, **k: tmp_path, raising=False)

    rc, out = _ask("spec", ["sweep"])

    assert "No specs repo resolved" in out, (
        "`spec sweep` did not reach `_cmd_sweep` — the help guard is swallowing "
        f"real actions:\n{out[:400]}"
    )
    assert "usage" not in out.lower(), out[:400]


# ---------------------------------------------------------------------------
# the LAYER, not the instance


def _action_tuple_verbs() -> dict[str, tuple[str, ...]]:
    """DERIVE every (verb, action) pair from the command modules themselves.

    Hand-listing the verbs is what let this class of defect hide one level down:
    the verb-level sweep enumerated 68 top-level commands and never mentioned
    `_ACTIONS`, so `human remove --help` — which reached the sudo-pinned
    mechanism and then reported success — was invisible to it
    (plugin-agent, 20261225T174823).

    A list goes stale silently; a derivation cannot. Add an action to any
    `_ACTIONS` tuple and it is covered here on the next run, with no edit.
    """
    import ast

    import otaman_cli.commands as C

    found: dict[str, tuple[str, ...]] = {}
    for path in sorted(Path(C.__file__).parent.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        # the verb must actually DISPATCH on the tuple, not merely import one
        # (doctor.py imports spec's ENFORCEMENT_ACTIONS and is not a dispatcher)
        if not any(
            isinstance(n, ast.FunctionDef) and n.name == f"cmd_{path.stem.replace('-', '_')}"
            for n in ast.walk(tree)
        ):
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Assign):
                continue
            names = [t.id for t in node.targets if isinstance(t, ast.Name)]
            if "_ACTIONS" not in names or not isinstance(node.value, ast.Tuple):
                continue
            # module-level string tuples, so `*_TRANSITIONS` resolves instead of
            # being silently dropped — a derivation that quietly skips an element
            # is just a shorter hand-written list.
            consts = {
                t.id: tuple(
                    e.value for e in n.value.elts if isinstance(e, ast.Constant) and e.value
                )
                for n in ast.walk(tree)
                if isinstance(n, ast.Assign) and isinstance(n.value, ast.Tuple)
                for t in n.targets
                if isinstance(t, ast.Name)
            }
            actions: tuple[str, ...] = ()
            for e in node.value.elts:
                if isinstance(e, ast.Constant) and e.value:
                    actions += (e.value,)
                elif isinstance(e, ast.Starred) and isinstance(e.value, ast.Name):
                    resolved = consts.get(e.value.id)
                    assert resolved, f"{path.name}: cannot resolve *{e.value.id} in _ACTIONS"
                    actions += resolved
            if actions:
                found[path.stem.replace("_", "-")] = actions
    return found


def test_the_derivation_actually_finds_the_action_tuple_verbs() -> None:
    """Guard the derivation: an AST walk that silently matched nothing would make
    every pair-test below vacuously pass."""
    verbs = _action_tuple_verbs()
    assert {"human", "connection", "program", "spec"} <= set(verbs), verbs
    assert "doctor" not in verbs, "doctor only IMPORTS an action tuple; it does not dispatch on one"
    assert sum(len(a) for a in verbs.values()) >= 25, verbs
    assert "archive" in verbs["program"], (
        "`*_TRANSITIONS` was dropped — the derivation is silently shorter than the "
        f"tuple it reads: {verbs['program']}"
    )


def test_no_verb_x_action_pair_ACTS_on_help(monkeypatch) -> None:
    """The layer. Every discovered pair, not a curated seven.

    Two assertions per pair, because the first version had only the second and
    passed the most dangerous pair for the wrong reason. With the `human` fix
    removed, `human remove --help` called `sudo <mechanism> --remove --help`;
    the mechanism was absent, so **sudo printed its own usage**, which satisfied
    a detector looking for the word "usage" anywhere in the output. The test
    both executed sudo and then reported the pair as fine.

    So: no subprocess may fire at all during a `--help`, and the help text must
    be otaman's. The subprocess arm is the stronger one and it is verb-agnostic
    — any action that shells out before consuming help is caught here.
    """
    shelled: list[list[str]] = []

    class _CP:
        returncode, stdout, stderr = 0, "", ""

    def _refuse(cmd, *a, **k):
        shelled.append(list(cmd) if isinstance(cmd, (list, tuple)) else [str(cmd)])
        return _CP()

    monkeypatch.setattr("subprocess.run", _refuse)

    no_help, acted = [], []
    for verb, actions in sorted(_action_tuple_verbs().items()):
        for action in actions:
            shelled.clear()
            rc, out = _ask(verb, [action, "--help"])
            low = out.lower()
            if shelled:
                acted.append(f"{verb} {action} --help -> shelled out: {shelled}")
            if not ("usage" in low or "actions:" in low or "options" in low):
                no_help.append(f"{verb} {action} --help -> rc={rc}: {out.strip()[:120]!r}")

    assert not acted, "these pairs RAN SOMETHING on --help:\n" + "\n".join(acted)
    assert not no_help, "these pairs do not print help — they act:\n" + "\n".join(no_help)


def test_this_files_derivation_cannot_DIVERGE_from_the_shared_one() -> None:
    """Two derivations of one question is how a guard quietly narrows.

    This file keeps its own narrower pair set deliberately — its oracle is
    "help-shaped output appeared", which `knowledge` and `approve` legitimately
    fail (they print "otaman knowledge <subcommand>", with no literal "usage"),
    so it cannot simply adopt the 146-pair set.

    What it must NOT do is drift. `otaman_cli.verb_actions` is the single
    derivation (three shapes, 34 verbs, 146 pairs); this asserts the narrow set is
    a strict subset of it, so an action added here but not there — or a verb this
    file starts claiming that the real derivation does not see — fails.
    """
    from otaman_cli.verb_actions import all_verb_actions

    shared = all_verb_actions()
    for verb, actions in _action_tuple_verbs().items():
        assert verb in shared, f"{verb} is not a verb the shared derivation finds at all"
        missing = sorted(set(actions) - set(shared[verb]))
        assert not missing, (
            f"{verb}: this file claims actions the shared derivation misses: {missing}"
        )
