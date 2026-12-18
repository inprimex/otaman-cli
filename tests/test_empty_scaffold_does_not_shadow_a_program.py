"""An empty bootstrap scaffold must not SHADOW a real program.

spec-agent 20261218T114311, CORRECTING their own earlier report. Their first
diagnosis blamed alphabetical ordering in `_meta_dirs_of`; their second blamed one
line in `_program_meta`'s gate:

    isinstance(data.get("repos"), list)

which checks the key's TYPE, not that it has contents. deploy's bootstrap scaffold
had `project`, `version`, `repos: []` and a bare `.agents/`, so it satisfied every
clause and was accepted as a program root. Beside a real program that made TWO
accepted candidates sharing a `project:` and a depth, and order then decided which
the console opened — Roman's `otaman -i` showed a 74-change program as empty.

The SYMPTOM is diagnosed correctly. The proposed fix location is not, and this
file records the measurement rather than repeating it:

* 112 test files in this suite build programs with `repos: []`, and `otaman init`
  itself produces one. A program created before its repos exist is a real state,
  so rejecting an empty `repos` at the gate would make every freshly-created
  program invisible to the picker.
* riseapps' June-2026 org-root leftover (2026-09-11) has that exact shape, and is
  currently an EXCLUDED-AND-NAMED candidate. Rejecting it at the gate turns a
  named exclusion into a silent one — `test_picker_canonical_precedence.py` even
  carries a guard for it: "the fixture's stray is not a valid candidate — this
  test cannot prove a drop".

So the gate stays permissive and the preference moves to the DEDUPE TIE-BREAK,
where it can only choose between candidates that already passed the gate, and
where the choice is named in `warnings` either way.

Scope note: the earlier `shared-logic-single-home` framing was WITHDRAWN by its
author in the same message — core and the console agree here, and the console's
gate is deliberately stricter than "trust any platform.yaml" (5.1 finding #1).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from otaman_cli.console.bus import _program_meta


def _root(tmp_path: Path, name: str, body: str, *, agents: bool = True) -> Path:
    d = tmp_path / name
    d.mkdir(parents=True)
    if agents:
        (d / ".agents").mkdir()
    (d / "platform.yaml").write_text(body, encoding="utf-8")
    return d / "platform.yaml"


def test_an_empty_repos_list_stays_a_valid_candidate(tmp_path: Path):
    """A guard against re-tightening the gate, which is the obvious fix and the
    wrong one. `repos: []` is the shape of a program created before its repos
    exist — `otaman init` writes it — so the gate must keep accepting it. The
    scaffold is separated from a real program at the tie-break, not here."""
    py = _root(tmp_path, "scaffold", 'project: demo\nversion: "1.0"\nrepos: []\n')

    assert _program_meta(py) is not None, (
        "the gate rejected `repos: []` — that hides every freshly-created program "
        "and turns riseapps' named leftover into a silent drop; the scaffold is "
        "handled at the dedupe tie-break instead"
    )


def test_a_program_with_one_repo_is_still_accepted(tmp_path: Path):
    """The control: the clause that already worked keeps working."""
    py = _root(tmp_path, "real", 'project: demo\nversion: "1.0"\nrepos:\n  - name: demo-cli\n')

    meta = _program_meta(py)

    assert meta is not None
    assert meta["project"] == "demo"


@pytest.mark.parametrize(
    ("label", "body"),
    [
        ("repos missing", 'project: demo\nversion: "1.0"\n'),
        ("repos not a list", 'project: demo\nversion: "1.0"\nrepos: demo-cli\n'),
        ("no project", 'version: "1.0"\nrepos:\n  - name: x\n'),
        ("no version", "project: demo\nrepos:\n  - name: x\n"),
    ],
)
def test_the_other_rejections_are_unchanged(label: str, body: str, tmp_path: Path):
    """The clauses that already worked must keep working — a rewrite of the
    condition is where they quietly stop."""
    py = _root(tmp_path, label.replace(" ", "_"), body)

    assert _program_meta(py) is None, label


def test_a_program_without_a_bus_is_still_rejected(tmp_path: Path):
    """The `.agents/` clause: a repo-local platform.yaml has no bus."""
    py = _root(
        tmp_path,
        "repo_local",
        'project: demo\nversion: "1.0"\nrepos:\n  - name: x\n',
        agents=False,
    )

    assert _program_meta(py) is None


def test_an_empty_scaffold_cannot_shadow_a_real_program(tmp_path: Path):
    """The end the defect was reported from: with the scaffold rejected, the real
    program is the only candidate and order decides nothing."""
    from otaman_cli.console.bus import discover_programs

    demo = tmp_path / "ws" / "orgs" / "acme" / "programs" / "demo"
    # 'demo-aaa-otaman' sorts BEFORE 'demo-meta' — the losing condition
    for meta, repos in (("demo-aaa-otaman", " []"), ("demo-meta", "\n  - name: demo-cli\n")):
        (demo / meta / ".agents" / "bus" / "active").mkdir(parents=True)
        (demo / meta / "platform.yaml").write_text(
            f'project: demo\nversion: "1.0"\nrepos:{repos}', encoding="utf-8"
        )

    progs = [p for p in discover_programs(tmp_path / "ws") if p.name == "demo"]

    assert len(progs) == 1
    assert progs[0].root.name == "demo-meta", f"the empty scaffold won: {progs[0].root.name}"


def _shape(ws: Path, program: str, *metas: tuple[str, str]) -> Path:
    """`<ws>/orgs/acme/programs/<program>/<meta>/platform.yaml` per (meta, repos)."""
    demo = ws / "orgs" / "acme" / "programs" / program
    for meta, repos in metas:
        (demo / meta / ".agents" / "bus" / "active").mkdir(parents=True)
        (demo / meta / "platform.yaml").write_text(
            f'project: {program}\nversion: "1.0"\nrepos:{repos}', encoding="utf-8"
        )
    return ws


def test_the_tie_break_names_the_choice(tmp_path: Path):
    """no-silent-success: resolving the tie is not licence to resolve it quietly.
    Two folders held a platform.yaml and one was passed over — say so."""
    from otaman_cli.console.bus import discover_programs

    ws = _shape(
        tmp_path / "ws",
        "demo",
        ("demo-aaa-otaman", " []"),
        ("demo-meta", "\n  - name: demo-cli\n"),
    )
    warnings: list[str] = []

    discover_programs(ws, warnings=warnings)

    assert warnings, "the passed-over candidate was dropped silently"
    hit = [w for w in warnings if "declares repos" in w]
    assert len(hit) == 1, warnings
    assert "demo-meta" in hit[0] and "demo-aaa-otaman" in hit[0], hit[0]


def test_a_lone_fresh_program_is_untouched(tmp_path: Path):
    """The tier only chooses BETWEEN candidates. A program created before its
    repos exist has no competitor, and must still list — this is the case the
    gate-level fix would have broken."""
    from otaman_cli.console.bus import discover_programs

    ws = _shape(tmp_path / "ws", "fresh", ("fresh-meta", " []"))
    warnings: list[str] = []

    names = [p.name for p in discover_programs(ws, warnings=warnings)]

    assert "fresh" in names, "a freshly-created program vanished from the picker"
    assert warnings == [], warnings


def test_an_unresolvable_tie_still_reports_ambiguity(tmp_path: Path):
    """When BOTH candidates declare repos the tier cannot decide, and must fall
    through to the order answer WITH the ambiguity named — not quietly pick."""
    from otaman_cli.console.bus import discover_programs

    ws = _shape(
        tmp_path / "ws",
        "demo",
        ("demo-aaa-otaman", "\n  - name: demo-cli\n"),
        ("demo-meta", "\n  - name: demo-cli\n"),
    )
    warnings: list[str] = []

    discover_programs(ws, warnings=warnings)

    assert any("no agreed" in w for w in warnings), warnings


def test_more_than_one_candidate_declares_repos_is_not_decidable(tmp_path: Path):
    """The tier breaks a tie only when exactly ONE candidate declares repos. With
    two it has no basis to choose, and picking `with_repos[0]` would be the
    directory-order answer wearing a justification it hasn't earned — the warning
    would read "declares repos and X declares none" about a folder that declares
    two. The order-chosen candidate here is the scaffold, so a tier that dropped
    the count guard would silently prefer one of the other two.
    """
    from otaman_cli.console.bus import discover_programs

    ws = _shape(
        tmp_path / "ws",
        "demo",
        ("demo-aaa-otaman", " []"),
        ("demo-meta", "\n  - name: demo-cli\n"),
        ("demo-zzz-otaman", "\n  - name: demo-web\n"),
    )
    warnings: list[str] = []

    discover_programs(ws, warnings=warnings)

    assert not any("declares none" in w for w in warnings), (
        f"the tier claimed a declares-repos basis with two such candidates: {warnings}"
    )
    assert any("no agreed" in w for w in warnings), warnings
