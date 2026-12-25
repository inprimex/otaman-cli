"""launcher-config-runtime-effect 4.1 / unattended-agent-launch 4.1 — the seam.

`launch.sh.j2` is edited by several spec changes. Both changes' 4.1 tasks name
this seam and both are owned by cli-agent; this is the guard that makes the
ownership record enforceable rather than a comment nobody reads.

The failure it prevents is specific and has already happened once in spirit: lcre
exists BECAUSE the agent list was baked into this template, and a later edit that
reverted the runtime resolution would be invisible in review — Jinja would render
it, `bash -n` would pass it, and only a run would show the wrong agent set. That
is the same thing that hid the original defect for months.
"""

from __future__ import annotations

from pathlib import Path

import pytest

TEMPLATE = (
    Path(__file__).resolve().parent.parent
    / "src"
    / "otaman_cli"
    / "init"
    / "templates"
    / "launch.sh.j2"
)

#: banner fragment -> the change that owns that region.
REGIONS = {
    "selection: menu + arg dispatch": "unified-launcher-profiles 1.2",
    "help + unknown-flag guard": "destructive-flag-safety 1.1/1.4",
    "the enabled agent list, resolved at RUNTIME": "launcher-config-runtime-effect 2.1/2.2",
    "spawn / attach sessions": "unattended-agent-launch clause 3",
    "console seat": "unified-launcher-profiles 1.2/1.3",
}


#: The ownership block NAMES every region and quotes the invariants, so a guard
#: that searches the whole file matches the DOCUMENTATION rather than the code.
#: Caught by sabotage: renaming the runtime-resolution banner and softening the
#: refusal message both passed, because the block below still contained the
#: strings. Every assertion here reads the template with the block removed.
_OWNERSHIP_START = "# ====="
_OWNERSHIP_END = "# ---------- selection: menu + arg dispatch"


def _without_ownership_block(text: str) -> str:
    start = text.index(_OWNERSHIP_START)
    end = text.index(_OWNERSHIP_END)
    return text[:start] + text[end:]


@pytest.fixture(scope="module")
def raw() -> str:
    return TEMPLATE.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def template(raw: str) -> str:
    """The template MINUS the ownership block — i.e. the actual script."""
    return _without_ownership_block(raw)


@pytest.mark.parametrize(("banner", "owner"), sorted(REGIONS.items()))
def test_each_owned_region_is_still_present(banner: str, owner: str, template: str) -> None:
    # The real banner form, so the ownership table cannot satisfy this.
    assert f"# ---------- {banner}" in template, (
        f"the {banner!r} region is gone from launch.sh.j2. It belongs to {owner}. "
        "If removing it is deliberate, update REGIONS here and say so in the change "
        "that removes it; if it is a merge artifact, restore it."
    )


def test_the_ownership_record_itself_is_present(raw: str) -> None:
    """4.1 asks for the record, not just the regions. Reads the RAW template."""
    assert "REGION OWNERSHIP" in raw
    for owner in set(REGIONS.values()):
        assert owner in raw, f"the ownership table does not name {owner}"


def test_the_guard_actually_excludes_the_ownership_block(raw: str) -> None:
    """Guard the guard.

    If the exclusion stopped working, every assertion here would silently start
    matching the documentation again — which is exactly the state sabotage found.
    """
    stripped = _without_ownership_block(raw)
    assert "REGION OWNERSHIP" not in stripped
    assert "the enabled agent list, resolved at RUNTIME" in stripped, (
        "the exclusion removed too much — the real region banner is gone too"
    )


def test_the_agent_list_is_not_baked(template: str) -> None:
    """lcre 2.1, as a seam invariant rather than only a behaviour.

    `ALL_AGENTS=(` assigned directly from the Jinja agents loop is the defect.
    The baked values survive as `_BAKED_AGENTS`, a named fallback — the
    distinction this asserts.
    """
    assert "ALL_AGENTS=({% for agent in agents %}" not in template, (
        "the agent list is baked at generation time again — lcre's defect, "
        "restored. See the REGION OWNERSHIP block."
    )
    assert "otaman launcher resolve" in template, (
        "the launcher no longer asks the CLI for its agent list"
    )


def test_a_failed_resolution_still_refuses_to_launch(template: str) -> None:
    """lcre 2.2, as a seam invariant.

    Named here because clause 3 adds readiness REPORTING to the spawn loop, and
    the tempting shape for new reporting is "report and carry on". This region
    must keep exiting instead.
    """
    assert "launching NOTHING" in template, (
        "the failed-resolution refusal is gone; a resolution failure would now "
        "fall through, which is the 'launched nothing reported as success' class"
    )


def test_the_ownership_block_introduces_no_region_name_verbatim(raw: str) -> None:
    """The block ships in EVERY generated launcher — including a legacy one.

    Spelled normally, the table put the console-seat region's name into a launcher
    rendered with no `launch:` block and broke a correct, pre-existing guard
    asserting a legacy launcher never seats one. The names are hyphenated for that
    reason, and this keeps them that way: documentation must not perturb a
    behavioural grep.

    I made this mistake twice in a row — once against someone else's guard, once
    against my own — which is why it is pinned rather than remembered.
    """
    start = raw.index(_OWNERSHIP_START)
    end = raw.index(_OWNERSHIP_END)
    block = raw[start:end]
    for banner in REGIONS:
        assert banner not in block, (
            f"the ownership block spells {banner!r} verbatim. Hyphenate it: this "
            "comment is emitted into every launcher, so the phrase leaks into "
            "renders whose region is conditionally excluded, and any test grepping "
            "for it then matches the comment instead of the code."
        )
