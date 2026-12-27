"""cli main could not start against the SHIPPED core, and CI could not see it.

#410 deleted cli's duplicate program-root predicate and called core's — the right
outcome, and core-agent asked for it. The import was module scope and unguarded:

    otaman-cli/src/otaman_cli/identity.py:59
        from otaman_core._resolve import is_program_root as core_is_program_root

`is_program_root` landed in core #187, is on core main, and is NOT in installed
otaman-core 0.5.27. Reproduced by core-agent (20261227T115533) and independently
here, cli's src on the path against the installed core:

    ImportError: cannot import name 'is_program_root'
                 from 'otaman_core._resolve'

43 files import `otaman_cli.identity` at module scope, so that is not one broken
verb — it is `otaman` failing to start. Nothing shipped was broken, because the
installed cli predates #410 and still carries its own predicate; the damage was
that the NEXT CUT became order-dependent: cli main + core 0.5.27 breaks, cli main
+ core main is fine.

CI cannot catch this: it checks the siblings out from main, so core's symbol is
always present there. The only instruments that see it are the installed wheel
and a test that simulates its absence.

cli already had the pattern — `frontmatter_gate` and `bus_stem_gate`, whose
docstring states it exactly: "refusing on a laggard core would take out a primary
verb. It falls back, in ONE place, and the fallback is held to core's behaviour by
test." A fallback beats a cut-ordering rule, because the rule has to be remembered
by whoever composes every future release and the fallback does not.

The fallback MIRRORS CORE, including the half cli's own deleted predicate got
wrong: `.agents/bus/`, not a bare `.agents/`.
"""

from __future__ import annotations

import builtins
import importlib
from pathlib import Path

import pytest


def _shape(root: Path, *, platform: bool = True, project: bool = True, agents: str | None = "bus"):
    root.mkdir(parents=True, exist_ok=True)
    if agents:
        (root / ".agents" / agents).mkdir(parents=True)
    if platform:
        body = "version: '1.0'\n" + ("project: demo\n" if project else "")
        (root / "platform.yaml").write_text(body, encoding="utf-8")
    return root


#: Every shape that separates the rule from its near-misses. `repo_audit` and
#: `repo_status` are otaman-deploy's and otaman-core's real shapes — a
#: platform.yaml plus a NON-bus `.agents/` stray — and they are the cases cli's
#: deleted predicate answered True for.
def _all_shapes(tmp: Path) -> dict[str, Path]:
    shapes = {
        "meta": _shape(tmp / "meta"),
        "repo_audit": _shape(tmp / "repo_audit", agents="audit"),
        "repo_status": _shape(tmp / "repo_status", agents="status"),
        "no_project": _shape(tmp / "no_project", project=False),
        "no_platform": _shape(tmp / "no_platform", platform=False),
        "copy_no_agents": _shape(tmp / "copy_no_agents", agents=None),
        "missing": tmp / "nope",
    }
    bad = tmp / "malformed"
    (bad / ".agents" / "bus").mkdir(parents=True)
    (bad / "platform.yaml").write_text("project: [unclosed\n", encoding="utf-8")
    shapes["malformed_yaml"] = bad
    return shapes


def test_the_fallback_agrees_with_core_on_every_shape(tmp_path: Path) -> None:
    """The fallback is only safe if it IS core's rule. Compared by execution over
    the shapes that separate the rule from its near-misses, not by reading the two
    functions — cli's previous predicate read like core's and differed on one."""
    from otaman_core._resolve import is_program_root as core_pred

    from otaman_cli.identity import _fallback_is_program_root as fallback

    shapes = _all_shapes(tmp_path)
    disagreements = {
        name: (fallback(d), core_pred(d))
        for name, d in shapes.items()
        if fallback(d) != core_pred(d)
    }
    assert not disagreements, (
        f"the stand-in does not match core's rule (fallback, core): {disagreements}"
    )
    # And it must actually discriminate, or agreeing is trivial.
    assert core_pred(shapes["meta"]) is True
    assert core_pred(shapes["repo_audit"]) is False, "the fixture no longer separates the cases"


def test_the_fallback_rejects_a_bare_agents_dir(tmp_path: Path) -> None:
    """The specific half cli's deleted predicate got wrong. A stand-in that
    reintroduced the loose rule would pass the agreement test only while core was
    importable — i.e. never on the host that needs the fallback."""
    from otaman_cli.identity import _fallback_is_program_root as fallback

    assert not fallback(_shape(tmp_path / "repo", agents="audit")), (
        "a repo with a platform.yaml and a non-bus `.agents/` stray is treated as "
        "a program root — the exact defect #410 removed"
    )
    assert fallback(_shape(tmp_path / "meta")), "a real program meta is not recognised"


def test_identity_imports_when_core_lacks_the_symbol(monkeypatch) -> None:
    """The defect itself: cli main must start against a core that predates #187.

    core's absence is simulated at the IMPORT, which is where it bites — making
    `from otaman_core._resolve import is_program_root` raise ImportError exactly
    as installed 0.5.27 does, then reloading the module.
    """
    import otaman_cli.identity as identity

    real_import = builtins.__import__

    def _blocking(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "otaman_core._resolve" and fromlist and "is_program_root" in fromlist:
            raise ImportError("cannot import name 'is_program_root' from 'otaman_core._resolve'")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", _blocking)
    try:
        reloaded = importlib.reload(identity)
        assert reloaded.core_is_program_root is reloaded._fallback_is_program_root, (
            "cli did not fall back when core's symbol was unavailable; it resolved "
            f"{reloaded.core_is_program_root}"
        )
    finally:
        monkeypatch.undo()
        importlib.reload(identity)


def test_it_prefers_core_when_core_HAS_the_symbol() -> None:
    """The control. A gate that always falls back is as wrong as one that always
    imports — it would silently pin cli to a frozen copy of a rule core owns."""
    from otaman_core._resolve import is_program_root as core_pred

    from otaman_cli.identity import core_is_program_root

    assert core_is_program_root is core_pred, (
        "cli is using its stand-in even though core exports the real thing, so the "
        "rule would stop tracking core's"
    )


@pytest.mark.parametrize("name", ["_fallback_is_program_root", "core_is_program_root"])
def test_the_module_still_exposes_what_callers_use(name: str) -> None:
    from otaman_cli import identity

    assert hasattr(identity, name), f"{name} disappeared; 43 files import this module"
