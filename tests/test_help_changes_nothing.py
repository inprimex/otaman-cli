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

import hashlib
import io
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest

from otaman_cli.verb_actions import all_verb_actions, argparse_choices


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


class _Prompted(Exception):
    """A handler read stdin while answering `--help`.

    #366 closed this at the VERB level after `otaman presale --help` blocked
    indefinitely on `input()`. At the pair level it was uncovered: a prompting
    action raises under pytest, the loop below caught it as "a crash is another
    test's business", wrote nothing, invoked nothing, and passed.

    Measured 2026-12-25 across 730 pair x form probes: zero prompt today. This
    asserts it stays zero — a blocked session is alive, still reports itself as
    working, cannot time out and cannot be reached by a bus message, which makes
    it the worst failure mode in this whole class.
    """


class _RefusingStdin(io.StringIO):
    def readline(self, *args, **kwargs):
        raise _Prompted()

    def read(self, *args, **kwargs):
        raise _Prompted()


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
    # Point every root-resolving module at the sandbox, and ASSERT it happened.
    # `if hasattr(...)` alone was a silent exclusion — the shape of cli #366 — and
    # it had one: `human` resolves nothing through `find_project_root`, so the
    # verb that STARTED this whole class (`human remove --help`, which called the
    # sudo mechanism) was outside the write snapshot entirely. Its roster comes
    # from `console.identity.tenant_roster_path`, redirected below, so a write by
    # `human *` now lands inside the tree this test diffs.
    #: Modules that resolve a program root through `find_project_root`. Asserted,
    #: not probed with `hasattr` — and writing this list caught two modules I had
    #: assumed were in it: `human` (resolves its roster via
    #: `console.identity.tenant_roster_path`, redirected below) and `project`
    #: (resolves lazily inside its action handlers, not at module level). Both had
    #: been silently skipped by the old `if hasattr(...)`.
    root_resolving = ("bus_messaging", "knowledge", "approve", "spec", "program")
    for mod in root_resolving:
        m = __import__(f"otaman_cli.commands.{mod}", fromlist=["x"])
        assert hasattr(m, "find_project_root"), (
            f"{mod} no longer resolves a root through find_project_root — this "
            "fixture would silently stop sandboxing it"
        )
        monkeypatch.setattr(m, "find_project_root", lambda *a, **k: root, raising=False)

    roster = root / "etc" / "otaman" / "human-roster.yaml"
    roster.parent.mkdir(parents=True, exist_ok=True)
    roster.write_text("humans: []\n", encoding="utf-8")
    import otaman_cli.console.identity as _identity

    monkeypatch.setattr(_identity, "tenant_roster_path", lambda *a, **k: roster, raising=False)
    return root


def test_the_derivation_reaches_BOTH_dispatch_shapes() -> None:
    """Guard the derivation. #360's covered 4 verbs; this must cover far more, or
    it has reproduced the blind spot it exists to close."""
    verbs = all_verb_actions()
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
    choices = argparse_choices("accounts")
    assert {"add", "list", "remove", "set-human"} <= choices, (
        f"argparse choices no longer parsed for a delegating verb: {choices}"
    )
    derived = all_verb_actions()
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

    wrote, ran, prompted = [], [], []
    real_stdin = sys.stdin
    for verb, actions in sorted(all_verb_actions().items()):
        spec = _registered(verb)
        if spec is None:
            continue
        for action in actions:
            for argv in _argv_forms(action):
                before = _snapshot(program)
                shelled.clear()
                buf = io.StringIO()
                sys.stdin = _RefusingStdin()
                try:
                    with redirect_stdout(buf), redirect_stderr(buf):
                        spec.handler(argv)
                except _Prompted:
                    prompted.append(f"{verb} {' '.join(argv)}")
                except SystemExit:
                    pass  # argparse answers help this way; not an action
                except Exception:
                    pass  # a crash is another test's business, not a WRITE
                finally:
                    sys.stdin = real_stdin
                after = _snapshot(program)
                if before != after:
                    changed = sorted(set(before) ^ set(after)) or [
                        k for k in before if before[k] != after.get(k)
                    ]
                    wrote.append(f"{verb} {' '.join(argv)} -> CHANGED {changed}")
                if shelled:
                    ran.append(f"{verb} {' '.join(argv)} -> INVOKED {shelled[0][:4]}")

    assert not prompted, (
        "these pairs PROMPT on `--help`, which blocks forever on a TTY:\n" + "\n".join(prompted)
    )
    assert not wrote, "`--help` WROTE to the program tree:\n" + "\n".join(wrote)
    assert not ran, "`--help` invoked a subprocess:\n" + "\n".join(ran)
