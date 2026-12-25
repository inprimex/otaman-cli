"""`--help` after an action must CHANGE NOTHING — the contract, not "prints help".

#360 guarded 26 verb x action pairs by deriving them from modules carrying an
`_ACTIONS` tuple. Two hours later, measured: **13 more verbs dispatch on an
action without one**, invisible to that derivation, and four of them acted:

    knowledge sweep --apply --help  MOVED AN ENTRY TO DORMANT, "[+] Moved 1 entry"
    approve list --help             listed the live pending SCRs
    acting-lock probe --help        ran the probe
    clone list --help               took "list" as the SOURCE, began fetching

The first is `spec sweep --apply --help` again — the defect #360 existed to end —
in a verb #360 never looked at. My derivation was better than a list and still
shorter than the truth, which is the blind-check-decay shape I filed an SCR about
(20261210T121820, approved 12-23) instanced in my own guard.

TWO ORACLES, and the second one is why this file exists separately.

`test_action_level_help_never_acts.py` asks whether help-shaped output appeared.
That oracle is unfixably weak for a sweep: measured here, `program` and `release`
legitimately print ACTION-SPECIFIC help (11 of 59 pairs differ from their verb
help, correctly), while an acting `knowledge sweep` prints remedy lines
containing "otaman knowledge sweep --apply" — so an output-keyword oracle
mislabels the good ones and can pass the bad ones. Earlier the same day, sudo's
own usage text satisfied exactly such a check.

So this file asserts the CONTRACT instead: after `<verb> <action> --help`,
nothing was invoked and **not one byte of the program tree changed**. That is
verb-agnostic, needs no keyword list, and is the property the incidents actually
violated.
"""

from __future__ import annotations

import ast
import hashlib
import io
import re
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest


def _verb_modules() -> dict[str, str]:
    """Registered verb -> the module its handler actually lives in.

    NOT the filename. `clone_launcher_setagent` registers three verbs (`clone`,
    `launcher`, `set-agent`), so a stem-to-verb guess silently drops two of them —
    caught by this file's own derivation guard on first run. The registry plus
    `handler.__module__` is the real wiring.
    """
    import otaman_cli.main  # noqa: F401
    from otaman_cli import commands

    out = {}
    for name in commands.registered_names():
        spec = commands.get(name)
        mod = getattr(spec.handler, "__module__", "") or ""
        if mod.startswith("otaman_cli.commands."):
            out[name] = mod.rsplit(".", 1)[-1]
    return out


def _actions_by_verb() -> dict[str, tuple[str, ...]]:
    """Derive (verb, action) pairs from BOTH dispatch shapes.

    #360 read `_ACTIONS` tuples only. The other 13 verbs compare a positional
    against string literals instead, which is not a form of the thing that
    recogniser looked for — the same blind spot core-agent found in their own
    entry-point discovery, where `[project.scripts]` was not a form of `main()`.

    This OVER-approximates, deliberately. Verbs sharing a module inherit each
    other's literals (`clone`, `launcher` and `set-agent` live together, and
    `simple_dispatch` registers fourteen verbs), so some pairs below are not real
    — `accounts spawn --help` names no actual action. That direction is SAFE for
    this contract: a non-existent action must change nothing either, so a spurious
    pair can only ever pass. UNDER-approximating is the dangerous direction and
    the one that let `knowledge sweep` through, so the derivation errs the other
    way on purpose. Measured: 34 verbs, 116 pairs, against #360's 4 and 26.
    """
    import otaman_cli.commands as C

    found: dict[str, set[str]] = {}
    for path in sorted(Path(C.__file__).parent.glob("*.py")):
        if path.name == "__init__.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        consts = {
            t.id: tuple(e.value for e in n.value.elts if isinstance(e, ast.Constant) and e.value)
            for n in ast.walk(tree)
            if isinstance(n, ast.Assign) and isinstance(n.value, ast.Tuple)
            for t in n.targets
            if isinstance(t, ast.Name)
        }
        acts: set[str] = set()
        # shape 1 — an _ACTIONS tuple, starred names resolved
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Assign) and isinstance(node.value, ast.Tuple)):
                continue
            if not any(isinstance(t, ast.Name) and t.id == "_ACTIONS" for t in node.targets):
                continue
            for e in node.value.elts:
                if isinstance(e, ast.Constant) and e.value:
                    acts.add(e.value)
                elif isinstance(e, ast.Starred) and isinstance(e.value, ast.Name):
                    acts |= set(consts.get(e.value.id, ()))
        # shape 2 — a positional compared against string literals
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Compare) and isinstance(node.left, ast.Name)):
                continue
            if node.left.id not in ("action", "sub", "subcommand", "verb"):
                continue
            for comp in node.comparators:
                if isinstance(comp, ast.Constant) and isinstance(comp.value, str):
                    acts.add(comp.value)
                elif isinstance(comp, (ast.Tuple, ast.List, ast.Set)):
                    acts |= {e.value for e in comp.elts if isinstance(e, ast.Constant) and e.value}
        if acts:
            found[path.stem] = acts

    by_verb: dict[str, set[str]] = {}
    for verb, mod in _verb_modules().items():
        acts = set(found.get(mod, ()))
        acts |= _argparse_choices(verb)  # the independent second source
        if acts:
            by_verb[verb] = acts
    return {k: tuple(sorted(v)) for k, v in by_verb.items()}


def _argparse_choices(verb: str) -> set[str]:
    """Actions a verb's own `--help` declares, read from argparse's `{a,b,c}` block.

    The INDEPENDENT second source, and the reason this guard stopped being short.

    Fourteen verbs delegate in-process to a script module via `run_script`
    (`accounts` -> `otaman_cli.accounts`, `bridge` -> `otaman_bridge.cli`, ...), so
    their actions live in that module's argparse and NOT in any literal this
    file's AST walk can see. Measured: the source-shape derivation reported
    `accounts` as a 1-action verb when its parser declares six.

    plugin-agent's framing, after they withdrew a fix of their own for the same
    reason (20261225T192248): one derivation cannot catch its own shape
    assumption, because the recogniser IS the assumption. Two sources that must
    agree can. argparse's choices block is authoritative here — it is printed by
    the parser that will actually dispatch the action, not by a description of it.

    It also surfaces actions a human-written list would omit: `afk` declares a
    private `_send-event`.
    """
    spec = _registered(verb)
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
    out: set[str] = set()
    for block in re.findall(r"\{([a-z0-9_][a-z0-9,_-]*)\}", buf.getvalue()):
        out |= {t for t in block.split(",") if t}
    return out


def _registered(verb: str):
    import otaman_cli.main  # noqa: F401  -- registers every verb
    from otaman_cli import commands

    return commands.get(verb)


def _snapshot(root: Path) -> dict[str, str]:
    """Content hash of every file under *root* — the thing that must not change."""
    out = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            out[str(p.relative_to(root))] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


#: Flags that make a verb WRITE. The incident form was not `<action> --help` but
#: `sweep --apply --help` — the destructive flag sits BETWEEN the action and the
#: help, which is precisely the shape a per-command fix keeps missing. Measured:
#: the first version of this guard probed only the 2-token form, so restoring the
#: `knowledge sweep --apply --help` defect left it GREEN. Caught by sabotage.
_DESTRUCTIVE_FLAGS = ("--apply", "--force", "--yes", "-f", "-y", "--delete", "--prune")


def _argv_forms(action: str) -> list[list[str]]:
    """Every argv shape that must still answer help, destructive flag included."""
    forms = [[action, "--help"], [action, "-h"]]
    forms += [[action, flag, "--help"] for flag in _DESTRUCTIVE_FLAGS]
    forms += [[action, "--help", flag] for flag in _DESTRUCTIVE_FLAGS]
    return forms


@pytest.fixture
def program(tmp_path, monkeypatch):
    """A complete-enough program the verbs will actually resolve and act on."""
    root = tmp_path / "meta"
    (root / ".agents" / "bus" / "active" / "acks").mkdir(parents=True)
    (root / ".agents" / "knowledge").mkdir(parents=True)
    (root / ".agents" / "registry").mkdir(parents=True)
    (root / "platform.yaml").write_text("project: t\nversion: '1.0'\nrepos: []\n", encoding="utf-8")
    (root / ".agents" / "knowledge" / "2020-01-01-stale.md").write_text(
        "---\ntype: fact\ntitle: stale\nanchor: sandbox\nstate: active\n"
        "review-by: 2020-06-01\ncreated: 2020-01-01\nauthor: cli-agent\n---\n"
        "A past-due entry, so a decay sweep has something to move.\n",
        encoding="utf-8",
    )
    for mod in ("bus_messaging", "knowledge", "approve", "spec", "human", "program"):
        try:
            m = __import__(f"otaman_cli.commands.{mod}", fromlist=["x"])
        except Exception:
            continue
        if hasattr(m, "find_project_root"):
            monkeypatch.setattr(m, "find_project_root", lambda *a, **k: root, raising=False)
    return root


def test_the_derivation_reaches_BOTH_dispatch_shapes() -> None:
    """Guard the derivation. #360's covered 4 verbs; this must cover far more, or
    it has reproduced the blind spot it exists to close."""
    verbs = _actions_by_verb()
    assert {"knowledge", "approve", "clone", "spec", "human", "program"} <= set(verbs), (
        f"a known action-dispatching verb is missing: {sorted(verbs)}"
    )
    assert len(verbs) >= 14, f"only {len(verbs)} verbs found — shape 2 is not matching: {verbs}"
    assert sum(len(a) for a in verbs.values()) >= 80, verbs


def test_the_SECOND_SOURCE_is_actually_contributing() -> None:
    """Pin argparse's choices block, because the AST walk cannot see these.

    `accounts` delegates to `otaman_cli.accounts`, whose parser declares six
    actions; the source-shape derivation found ONE. If the second source silently
    stopped parsing, coverage would fall back to that one and the suite would stay
    green — the decay shape this whole file is about.
    """
    choices = _argparse_choices("accounts")
    assert {"add", "list", "remove", "set-human"} <= choices, (
        f"argparse choices no longer parsed for a delegating verb: {choices}"
    )
    derived = _actions_by_verb()
    assert choices <= set(derived["accounts"]), (
        "the second source is parsed but not folded into the probed pairs"
    )
    # and it must reach the other delegating verbs, not just this one
    for verb, expected in (("bridge", "uninstall"), ("onboard", "whoami"), ("afk", "off")):
        assert expected in derived.get(verb, ()), f"{verb} lost its argparse-declared actions"


def test_no_verb_x_action_pair_CHANGES_ANYTHING_on_help(program, monkeypatch) -> None:
    """The contract. Nothing invoked, not one byte changed."""
    shelled: list[list[str]] = []

    class _CP:
        returncode, stdout, stderr = 0, "", ""

    def _refuse(cmd, *a, **k):
        shelled.append(list(cmd) if isinstance(cmd, (list, tuple)) else [str(cmd)])
        return _CP()

    monkeypatch.setattr("subprocess.run", _refuse)

    wrote, ran = [], []
    for verb, actions in sorted(_actions_by_verb().items()):
        spec = _registered(verb)
        if spec is None:
            continue
        for action in actions:
            for argv in _argv_forms(action):
                before = _snapshot(program)
                shelled.clear()
                buf = io.StringIO()
                try:
                    with redirect_stdout(buf), redirect_stderr(buf):
                        spec.handler(argv)
                except SystemExit:
                    pass  # argparse answers help this way; not an action
                except Exception:
                    pass  # a crash is another test's business, not a WRITE
                after = _snapshot(program)
                if before != after:
                    changed = sorted(set(before) ^ set(after)) or [
                        k for k in before if before[k] != after.get(k)
                    ]
                    wrote.append(f"{verb} {' '.join(argv)} -> CHANGED {changed}")
                if shelled:
                    ran.append(f"{verb} {' '.join(argv)} -> INVOKED {shelled[0][:4]}")

    assert not wrote, "`--help` WROTE to the program tree:\n" + "\n".join(wrote)
    assert not ran, "`--help` invoked a subprocess:\n" + "\n".join(ran)
