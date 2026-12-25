"""What actions does each verb dispatch on? Derived, from three sources.

ONE derivation, consumed by both help guards. They previously carried their own:
`test_action_level_help_never_acts.py` derived 26 pairs from `_ACTIONS` tuples
and `test_help_changes_nothing.py` derived 146 from three shapes. Two derivations
of one question is the two-consumer case, and the narrower one looked exactly as
authoritative as the wider one while covering a fifth of it — which is the
blind-check-decay shape (SCR 20261210T121820, approved 12-23) waiting to happen
between two files nobody diffs.

It lives in `src/` rather than in a test because a test importing another test
passes locally and fails CI collection on this repo.

THREE SHAPES, because a recogniser that knows only one encodes an assumption:

1. an `_ACTIONS` tuple, with starred names resolved — dropping `*_TRANSITIONS`
   silently cost `program` five of its ten actions (cli #360).
2. a positional compared against string literals — thirteen verbs dispatch this
   way and were invisible to shape 1, one of them destructively
   (`knowledge sweep --apply --help` moved entries to dormant, cli #363).
3. argparse's own `{a,b,c}` choices block, read from the verb's `--help`. The
   INDEPENDENT source: fourteen verbs delegate in-process to a script module via
   `run_script`, so their actions appear in no literal an AST walk can reach
   (`accounts` has six; shapes 1-2 found one). plugin-agent's framing after
   withdrawing a same-shaped fix of their own, 20261225T192248 — one derivation
   cannot catch its own shape assumption, because the recogniser IS the
   assumption; two sources that must agree can.

It OVER-approximates deliberately. Verbs sharing a module inherit each other's
literals, so some pairs name no real action (`accounts spawn`). Callers assert
properties that a non-existent action also satisfies — "answers help", "changes
nothing" — so a spurious pair can only pass. Under-approximating is the
direction that let the defect through.
"""

from __future__ import annotations

import ast
import io
import re
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

#: argparse renders a subcommand's choices as `{add,list,remove}`.
_CHOICES_RE = re.compile(r"\{([a-z0-9_][a-z0-9,_-]*)\}")

#: Names a dispatcher binds the action positional to.
_ACTION_VARS = ("action", "sub", "subcommand", "verb")


def _registry():
    """The command registry, fully populated.

    `otaman_cli.commands`'s own docstring is explicit that importing IT is enough
    — it imports every migrated command module at the bottom, each registering as
    an import side effect. I first wrote `import otaman_cli.main` here, copied
    from a test, and `test_nothing_in_the_package_imports_the_entry_point`
    correctly refused it: nothing in the package may import the entry point. The
    import was never needed, which that docstring already said.
    """
    from otaman_cli import commands

    return commands


def verb_modules() -> dict[str, str]:
    """Registered verb -> the module its handler actually lives in.

    NOT the filename: `clone_launcher_setagent` registers `clone`, `launcher` and
    `set-agent`, so a stem-to-verb guess drops two of the three.
    """
    commands = _registry()
    out: dict[str, str] = {}
    for name in commands.registered_names():
        spec = commands.get(name)
        module = getattr(spec.handler, "__module__", "") or ""
        if module.startswith("otaman_cli.commands."):
            out[name] = module.rsplit(".", 1)[-1]
    return out


def argparse_choices(verb: str) -> set[str]:
    """Actions a verb's own `--help` declares (shape 3).

    Printed by the parser that will actually dispatch the action, rather than by
    a description of it — which is what makes it an independent source. It also
    surfaces actions a hand-written list omits: `afk` declares a private
    `_send-event`.
    """
    spec = _registry().get(verb)
    if spec is None:
        return set()
    buf = io.StringIO()
    try:
        with redirect_stdout(buf), redirect_stderr(buf):
            spec.handler(["--help"])
    except SystemExit:
        pass  # argparse answers help by exiting
    except Exception:
        return set()
    found: set[str] = set()
    for block in _CHOICES_RE.findall(buf.getvalue()):
        found |= {token for token in block.split(",") if token}
    return found


def _literals_by_module() -> dict[str, set[str]]:
    """Shapes 1 and 2, read from each command module's source."""
    commands = _registry()
    out: dict[str, set[str]] = {}
    for path in sorted(Path(commands.__file__).parent.glob("*.py")):
        if path.name == "__init__.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        tuples = {
            target.id: tuple(
                e.value for e in node.value.elts if isinstance(e, ast.Constant) and e.value
            )
            for node in ast.walk(tree)
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Tuple)
            for target in node.targets
            if isinstance(target, ast.Name)
        }
        actions: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Tuple):
                if any(isinstance(t, ast.Name) and t.id == "_ACTIONS" for t in node.targets):
                    for element in node.value.elts:
                        if isinstance(element, ast.Constant) and element.value:
                            actions.add(element.value)
                        elif isinstance(element, ast.Starred) and isinstance(
                            element.value, ast.Name
                        ):
                            actions |= set(tuples.get(element.value.id, ()))
            elif isinstance(node, ast.Compare) and isinstance(node.left, ast.Name):
                if node.left.id not in _ACTION_VARS:
                    continue
                for comparator in node.comparators:
                    if isinstance(comparator, ast.Constant) and isinstance(comparator.value, str):
                        actions.add(comparator.value)
                    elif isinstance(comparator, (ast.Tuple, ast.List, ast.Set)):
                        actions |= {
                            e.value
                            for e in comparator.elts
                            if isinstance(e, ast.Constant) and e.value
                        }
        if actions:
            out[path.stem] = actions
    return out


def all_verb_actions() -> dict[str, tuple[str, ...]]:
    """Every registered verb that takes an action -> its actions, sorted."""
    literals = _literals_by_module()
    merged: dict[str, set[str]] = {}
    for verb, module in verb_modules().items():
        actions = set(literals.get(module, ()))
        actions |= argparse_choices(verb)
        if actions:
            merged[verb] = actions
    return {verb: tuple(sorted(actions)) for verb, actions in merged.items()}


def actions_for(verb: str) -> tuple[str, ...]:
    """*verb*'s actions, or an empty tuple when it takes none."""
    return all_verb_actions().get(verb, ())
