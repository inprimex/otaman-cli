"""`nudge_target` routes on the row's projection, not on rendered prose.

core-agent found this while verifying seam 3.1 (20261210T223519): the routing
recovered a STRUCTURED fact by regex over a RENDERED string, so it depended on
core's wording, and only the ORDER of two regexes kept a change named like
`spec-agent-routing` from nudging spec-agent out of its own name.

It is the same prose-matching the console's key offer gave up in
human-attestation-integrity 2.4 — left behind in a second place, which is why
the console fix alone was not enough.

Both halves are fixed and both are pinned here: the projection is preferred, AND
the surviving string fallback is token-bounded so the collision cannot happen on
that path either. Fixing only the first would leave the trap for any row built
without the projection.
"""

from __future__ import annotations

from pathlib import Path

import yaml

from otaman_cli.lifecycle import _AGENT_TOKEN_RE, nudge_target

# ---------------------------------------------------------------------------
# the projection is authoritative


def test_the_human_act_projection_routes_to_the_human():
    """No prose involved: the row says a human act exists, so the human is the
    target even when the rendered string names agents."""
    assert nudge_target("cli-agent, core-agent", "active", human_act="ratify") == "human"


def test_the_actors_projection_picks_the_agent():
    assert (
        nudge_target("whatever prose core renders", "active", actors=("cli-agent",)) == "cli-agent"
    )


def test_the_projection_beats_the_rendered_string():
    """The whole point: routing must not depend on core's wording. Give the
    projection and the prose different answers and the projection wins."""
    assert nudge_target("spec-agent (archive the change)", "active", actors=("cli-agent",)) == (
        "cli-agent"
    )


def test_human_in_the_actors_projection_wins_over_an_agent():
    assert nudge_target("—", "active", actors=("human", "cli-agent")) == "human"


# ---------------------------------------------------------------------------
# core's named collision — on the FALLBACK path, where it was reachable


def test_a_change_name_containing_an_agent_does_not_nudge_that_agent():
    """core's example. `cli-agent-routing` must NOT route to cli-agent: the token
    is part of a change name, not a party. Default (spec-agent) is the honest
    answer — nudging a party the change merely mentions is the defect."""
    assert nudge_target("cli-agent-routing", "active") == "spec-agent"
    assert nudge_target("core-agent-split", "dormant") == "spec-agent"


def test_the_token_regex_rejects_embedded_matches():
    for embedded in ("cli-agent-routing", "spec-agent-routing", "my-cli-agent"):
        assert _AGENT_TOKEN_RE.search(embedded) is None, embedded
    assert _AGENT_TOKEN_RE.search("next: cli-agent").group(1) == "cli-agent"


def test_every_real_roster_agent_still_matches():
    """The narrowing is only safe if it still matches the agents that exist.
    Asserted against the LIVE roster rather than a hand-written list — a
    hand-written list is how a narrowing passes while excluding a real party.
    """
    roster = Path(__file__).resolve().parents[2] / "otaman-meta" / ".agents" / "agents.yaml"
    if not roster.is_file():  # pragma: no cover - not every checkout has the sibling
        return
    names: list[str] = []

    def walk(obj):
        if isinstance(obj, dict):
            for k, v in obj.items():
                if k == "name" and isinstance(v, str):
                    names.append(v)
                else:
                    walk(v)
        elif isinstance(obj, list):
            for item in obj:
                walk(item)

    walk(yaml.safe_load(roster.read_text(encoding="utf-8")))
    agents = [n for n in set(names) if n.endswith("-agent")]
    assert agents, "roster parsed to no agents — fixture is wrong, not the regex"
    unmatched = [n for n in agents if not _AGENT_TOKEN_RE.fullmatch(n)]
    assert not unmatched, f"the token regex excludes real roster agents: {unmatched}"


# ---------------------------------------------------------------------------
# the legacy string path still answers, for rows without the projection


def test_the_string_fallback_still_extracts_the_first_agent():
    assert nudge_target("cli-agent, core-agent", "active") == "cli-agent"
    assert nudge_target("spec-agent (archive the change)", "archive-candidate") == "spec-agent"


def test_the_string_fallback_still_sees_the_human():
    assert nudge_target("human (otaman ratify demo)", "active") == "human"


def test_the_triage_fallbacks_are_unchanged():
    assert nudge_target("—", "paused-decision") == "human"
    assert nudge_target("—", "dormant") == "spec-agent"


# ---------------------------------------------------------------------------
# end to end: a real row carries the projection, so the fallback is not reached


def test_rows_from_the_renderer_carry_the_actors_projection(tmp_path: Path):
    from otaman_core.spec_lifecycle import parse_spec_policy

    from otaman_cli.lifecycle import derive_change_table

    changes = tmp_path / "changes"
    (changes / "demo").mkdir(parents=True)
    (changes / "demo" / ".openspec.yaml").write_text(
        "schema: spec-driven\nstage: authored\n", encoding="utf-8"
    )
    (changes / "demo" / "tasks.md").write_text("- [ ] 1.1 a thing @otaman-cli\n", encoding="utf-8")

    rows = derive_change_table(
        changes_dir=changes,
        bus_active_dir=None,
        policy=parse_spec_policy({"enforcement": "block"}),
    )

    [row] = [r for r in rows if r.name == "demo"]
    assert row.next_actors == ("human",), "the row carries no actors projection"
    assert row.human_act, "the row carries no human act"
    # and the routing therefore never touches the prose
    assert (
        nudge_target(row.next_actor, row.triage, actors=row.next_actors, human_act=row.human_act)
        == "human"
    )
