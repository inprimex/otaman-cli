"""Three ruff versions linted a fleet whose ruling says one — and cli was next.

plugin-agent swept all twelve repos with a pyproject (20261227T090431). The split
falls exactly along whether the version is DERIVED or WRITTEN DOWN:

    derived (5)  core, adapters, router, plugin, cli-after-this  -> 0.16.9, all
    literal  (3)  cli-before-this 0.16.9, fswatch 0.16.3, deploy 0.16.1

Every repo that derives the version is on the ruled one. Every repo that repeats
it has drifted, cli being the only literal repo still correct — "currently correct
and nothing keeping it so", in their words. This file is the something.

What the pin additionally buys, corrected after plugin-agent measured it
(20261227T094704): `uv sync --no-dev` governs INSTALLATION, not RESOLUTION. Their
#170 run (otaman-plugin 52075576970) shows `uv sync --extra test --no-dev`
failing at resolution on the dev-group conflict, so a pin need not be installed by
a job to be load-bearing — it only has to sit in the manifest of a workspace
member the resolver sees. cli's test job synthesises a workspace with all five
siblings, so cli's pin is now resolved against core's and a one-sided bump fails
HERE rather than passing silently.

I had claimed the opposite in this file's first version — that `--no-dev` kept
the group out of resolution and cli would therefore pass such a bump quietly,
like core. Wrong, and wrong in the direction that understates the change: this
repo is now the SECOND that can catch a lockstep break, not merely comply with
one.

The oracle is AGREEMENT between the two files, plus the absence of a second
literal. Asserting "0.16.9 appears in pyproject" would pass while the workflow
installed something else entirely, which is the state this change ends.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
PYPROJECT = ROOT / "pyproject.toml"
WORKFLOW = ROOT / ".github" / "workflows" / "test.yml"
DEPENDABOT = ROOT / ".github" / "dependabot.yml"

_PIN = re.compile(r"ruff==(\d+\.\d+\.\d+)")


def test_pyproject_declares_exactly_one_exact_pin() -> None:
    """The cardinality question — so no `head`, deliberately. The workflow reads
    the FIRST match, so a second pin elsewhere in this file would be installed by
    nobody and believed by everybody."""
    pins = _PIN.findall(PYPROJECT.read_text(encoding="utf-8"))
    assert len(pins) == 1, (
        f"expected exactly one exact ruff pin in pyproject.toml, found {len(pins)}: "
        f"{pins}. The lint job installs the FIRST match, so a second pin is a "
        "silent disagreement — and this assertion is why the `head -1` in that "
        "pipeline is safe."
    )


def test_the_lint_job_derives_the_pin_instead_of_repeating_it() -> None:
    """The property plugin's sweep identified: derived repos held, literal ones
    drifted. A literal here is the defect even when the number is momentarily
    right — cli's was right and drifting was only a matter of time."""
    body = WORKFLOW.read_text(encoding="utf-8")
    lint = body.split("  test:")[0]  # the lint job only

    literal = [
        ln.strip()
        for ln in lint.splitlines()
        if _PIN.search(ln) and not ln.lstrip().startswith("#")
    ]
    assert not literal, (
        "the lint job names an exact ruff version in an executable line instead of "
        f"reading it out of pyproject. That is the literal form that drifted in "
        f"three of three repos. Got: {literal}"
    )
    assert "grep -oE 'ruff==" in lint, (
        f"the lint job no longer extracts the pin from pyproject: {lint[-700:]}"
    )
    assert 'test -n "$VERSION"' in lint, (
        "the extraction has no emptiness guard. Without it a renamed or reformatted "
        "pin installs NOTHING and the job carries on green, linting with whatever "
        "ruff the runner image happens to carry — a silent no-op in the exact "
        "surface this change exists to make reliable."
    )


def test_the_workflow_and_the_manifest_cannot_disagree() -> None:
    """End-to-end: run the job's own extraction and compare. This is the only
    assertion that would have caught fswatch's and deploy's skew, because both
    files were individually well-formed — they simply named different numbers."""
    body = PYPROJECT.read_text(encoding="utf-8")
    extracted = _PIN.search(body)
    assert extracted, "the extraction the lint job performs finds no pin at all"

    lint = WORKFLOW.read_text(encoding="utf-8").split("  test:")[0]
    for ln in lint.splitlines():
        if ln.lstrip().startswith("#"):
            continue
        found = _PIN.search(ln)
        assert not found or found.group(1) == extracted.group(1), (
            f"the workflow installs ruff {found.group(1)} while pyproject pins "  # type: ignore[union-attr]
            f"{extracted.group(1)}. This is the fleet's measured failure: two "
            "well-formed files naming different numbers, with nothing comparing them."
        )


def test_dependabot_cannot_raise_an_unmergeable_ruff_bump() -> None:
    """The cost of the single home: dependabot now patrols a pin that must not move.

    Before the pin moved into the manifest there was no ruff requirement to bump,
    and cli had produced zero dependency PRs ever. Now there is one, and it can
    never merge — cli's test job resolves all five siblings' pins together, so a
    one-sided bump fails at resolution (plugin measured `--no-dev` does not
    exclude groups from resolution, 20261227T094704). The rule prevents a weekly
    unmergeable PR; it is not, as I first wrote here, the only thing standing
    between cli and a silent drift.
    """
    cfg = yaml.safe_load(DEPENDABOT.read_text(encoding="utf-8"))
    pip = [u for u in cfg["updates"] if u["package-ecosystem"] == "pip"]
    assert pip, "the pip ecosystem is no longer configured"

    rules = [r for r in pip[0].get("ignore", []) if r.get("dependency-name") == "ruff"]
    assert rules, (
        "no dependabot ignore for ruff. With the pin in pyproject, dependabot will "
        "raise a weekly bump that must never merge — and cli's CI would PASS it."
    )
    rule = rules[0]
    assert "versions" in rule, (
        "the ruff ignore does not use `versions:`. `update-types:` does NOT match a "
        "REQUIREMENT update on a pinned constraint — plugin measured that hole with "
        "the same fastmcp PR raised three times (#33, #87, #135) under a rule whose "
        f"comment claimed it was prevented. Got: {rule}"
    )
    assert "update-types" not in rule, (
        f"the ruff ignore uses the `update-types` form that does not work: {rule}"
    )
