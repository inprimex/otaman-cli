"""Two definitions of "program root" disagreed, and the loose one lost the meta.

cli carried its own `_is_program_root` beside core's `is_program_root`. The rule
was the same sentence and the implementations were not:

    cli :  platform.yaml with `project`  AND  `.agents/`       is a dir
    core:  platform.yaml with `project`  AND  `.agents/bus/`   is a dir

Measured on the live fleet, they disagreed on a real directory:

    directory        cli     core
    otaman-meta      True    True
    otaman-deploy    True    FALSE   <- ships its own platform.yaml, has no bus

core's docstring names exactly this: otaman-deploy carries a gitignored
`.agents/audit/` and otaman-core an `.agents/status/` — runtime strays, not
buses. A predicate testing only `.agents/` answers True for a REPO, which is the
case the predicate exists to reject.

The consequence was not cosmetic. `_single_child_program_root` returns a result
only when EXACTLY ONE child matches, so counting otaman-deploy made it return
None on this very fleet:

    cli  -> ['otaman-deploy', 'otaman-meta'] -> None (len != 1)
    core -> ['otaman-meta']                  -> otaman-meta

That is `find_program_root`'s child fallback — the path `otaman doctor` and
`otaman sync-repos` take when launched from the program dir — failing to find the
meta sitting right beside them.

Found by following up a note to core-agent rather than by a failing test, which is
why the guard below asserts the DELEGATION rather than the behaviour alone: two
implementations that agree today are the state this started in.
"""

from __future__ import annotations

from pathlib import Path

import pytest


def _meta(root: Path, *, bus: bool = True, project: bool = True) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / ".agents" / ("bus" if bus else "audit")).mkdir(parents=True)
    body = "version: '1.0'\nrepos: []\n"
    if project:
        body = "project: demo\n" + body
    (root / "platform.yaml").write_text(body, encoding="utf-8")
    return root


def test_cli_and_core_cannot_disagree(tmp_path: Path) -> None:
    """The invariant. Asserted over the cases that actually separated them, not
    just the happy path."""
    from otaman_core._resolve import is_program_root as core_pred

    from otaman_cli.identity import _is_program_root as cli_pred

    cases = {
        "real_meta": _meta(tmp_path / "meta"),
        # otaman-deploy's shape: a repo with its own platform.yaml and a
        # non-bus `.agents/` stray. THIS is the case that diverged.
        "repo_with_a_stray_agents_dir": _meta(tmp_path / "repo", bus=False),
        # The launcher copy: project, no `.agents/` at all.
        "launcher_copy": tmp_path / "launcher",
        # Org-level: `.agents/bus/` but no `project` key.
        "org_level": _meta(tmp_path / "org", project=False),
    }
    (cases["launcher_copy"]).mkdir()
    (cases["launcher_copy"] / "platform.yaml").write_text(
        "project: demo\nversion: '1.0'\nrepos: []\n", encoding="utf-8"
    )

    disagreements = {
        name: (cli_pred(d), core_pred(d))
        for name, d in cases.items()
        if cli_pred(d) != core_pred(d)
    }
    assert not disagreements, (
        "cli and core disagree about what a program root is. Two implementations "
        "of one rule is how they diverged the first time — cli said True for a "
        f"repo with a non-bus `.agents/` stray. Got (cli, core): {disagreements}"
    )


def test_cli_delegates_rather_than_reimplementing(tmp_path: Path) -> None:
    """Agreement today is not the property; ONE definition is.

    The previous versions agreed on most inputs and diverged on one real
    directory, so a test comparing outputs on a fixture would have passed for
    months. This asserts there is nothing left in cli to diverge.
    """
    import inspect

    from otaman_cli import identity

    src = inspect.getsource(identity._is_program_root)
    body = src.split('"""')[-1]
    assert "core_is_program_root(" in body, (
        f"cli's `_is_program_root` no longer delegates to core: {body}"
    )
    assert "yaml" not in body, (
        "cli's `_is_program_root` parses platform.yaml again — that is a second "
        f"implementation of core's rule, which is what diverged: {body}"
    )


def test_a_repo_with_a_non_bus_agents_dir_is_not_a_program_root(tmp_path: Path) -> None:
    """The specific regression, stated in behaviour rather than by delegation."""
    from otaman_cli.identity import _is_program_root

    repo = _meta(tmp_path / "otaman-deploy-shaped", bus=False)
    assert not _is_program_root(repo), (
        "a repo that ships its own platform.yaml and has a non-bus `.agents/` "
        "stray is being treated as a program root"
    )
    assert _is_program_root(_meta(tmp_path / "meta")), (
        "a real program meta is no longer recognised — the fix over-corrected"
    )


def test_the_child_scan_finds_the_meta_beside_a_repo(tmp_path: Path) -> None:
    """The user-visible failure: `find_program_root`'s child fallback returned
    None, because two children matched when only one was a program."""
    from otaman_cli.identity import _single_child_program_root

    program_dir = tmp_path / "programs" / "demo"
    program_dir.mkdir(parents=True)
    meta = _meta(program_dir / "demo-otaman")
    _meta(program_dir / "demo-deploy", bus=False)  # the repo that was miscounted
    (program_dir / "demo-core").mkdir()

    found = _single_child_program_root(program_dir)
    assert found == meta.resolve(), (
        "the child scan did not find the single program meta. With the loose "
        "predicate the sibling repo counted too, two children matched, and the "
        f"scan returned None — on this fleet, for real. Got: {found}"
    )


@pytest.mark.parametrize("bus", [True, False])
def test_the_fixture_separates_the_two_shapes(tmp_path: Path, bus: bool) -> None:
    """Control for the fixture itself: `_meta(bus=False)` must differ from
    `_meta(bus=True)` in exactly the `.agents/bus/` directory, or every
    assertion above is about two identical trees."""
    d = _meta(tmp_path / f"d-{bus}", bus=bus)
    assert (d / "platform.yaml").is_file()
    assert (d / ".agents" / "bus").is_dir() is bus
    assert (d / ".agents").is_dir(), "both shapes must have SOME .agents/, or the test is trivial"
