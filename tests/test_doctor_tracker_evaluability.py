"""no-silent-success conformance: a queued tracker the lifecycle could not
evaluate is a did-not-check state, not a clean row.

Ruled CONFORMANCE by spec-agent 20261210T125649 — no SCR. The ruling carried two
constraints that are asserted here as hard requirements, because both are easy to
violate while the counts still look right:

1. The surface must NOT claim anything about rows being "live". A LIVE verdict
   from core's by-stem path is structurally unverifiable (a tracker citing an
   existing folder is SATISFIED by D3), so core-agent's measured `open == 0` was
   retracted as a tautology of the predicate rather than a finding about the bus
   (20261210T124128).
2. The counts must be COMPUTED, never pinned. `.openspec.yaml` gains a declared
   backlink field (ruled 20261210T125319), so the unevaluated count should shrink
   and a hardcoded number would silently rot.

Measured on the live program while writing this: 44 queued, 14 retirable, 0 open,
30 unevaluated.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from otaman_core.tracker_resolution import (
    HUMAN_ACK_SUFFIX,
    TRACKER_BACKLINK_FIELD,
    UNEVALUATED_CAUSES,
)

from otaman_cli.doctor import check_pending_tracker_evaluability

LINKED = "20260101T000000-cli-agent-to-human-spec-change-request"
ORPHAN = "20260102T000000-cli-agent-to-human-spec-change-request"
ACKED = "20260103T000000-cli-agent-to-human-spec-change-request"


@pytest.fixture
def program(tmp_path: Path) -> Path:
    root = tmp_path / "prog"
    (root / ".agents" / "bus" / "active" / "acks").mkdir(parents=True)
    (root / "specs" / "openspec" / "changes").mkdir(parents=True)
    (root / "platform.yaml").write_text(
        yaml.safe_dump({"project": "demo", "version": "1.0", "specs": {"path": "specs"}}),
        encoding="utf-8",
    )
    return root


def _config(root: Path) -> dict:
    return yaml.safe_load((root / "platform.yaml").read_text(encoding="utf-8"))


def _tracker(root: Path, stem: str, msg_type: str = "spec-change-request") -> None:
    (root / ".agents" / "bus" / "active" / f"{stem}.md").write_text(
        f"---\nid: {stem}\nfrom: cli-agent\nto: human\npriority: normal\n"
        f"type: {msg_type}\ntimestamp: 2026-01-01T00:00:00Z\nstatus: pending\n---\n\n"
        f"## Subject: a tracker\n\nbody\n",
        encoding="utf-8",
    )


def _change_citing(root: Path, name: str, stem: str) -> None:
    """A change folder DECLARING the backlink — the field core actually reads.

    The field name comes from core's `TRACKER_BACKLINK_FIELD` rather than being
    spelled here. These fixtures hardcoded `tracker:` and went red on main the
    moment core #143 renamed the declared field to `answers_trackers` — a test
    fixture restating a sibling's contract is the same duplication the seam rule
    forbids in source, and it fails later and more confusingly.
    """
    d = root / "specs" / "openspec" / "changes" / name
    d.mkdir(parents=True, exist_ok=True)
    (d / ".openspec.yaml").write_text(
        yaml.safe_dump(
            {"schema": "spec-driven", "stage": "authored", TRACKER_BACKLINK_FIELD: [stem]}
        ),
        encoding="utf-8",
    )


def _run(root: Path) -> dict:
    return check_pending_tracker_evaluability(_config(root), root)


# ---------------------------------------------------------------------------
# the three buckets


def test_an_unlinked_tracker_is_unevaluated_not_open(program: Path):
    _tracker(program, ORPHAN)

    result = _run(program)

    assert result["details"]["unevaluated"] == 1
    assert result["details"]["retirable"] == 0


def test_a_tracker_whose_change_exists_is_retirable(program: Path):
    """An existing change folder is SATISFIED by D3, so its tracker retires."""
    _tracker(program, LINKED)
    _change_citing(program, "some-change", LINKED)

    result = _run(program)

    assert result["details"]["retirable"] == 1
    assert result["details"]["unevaluated"] == 0


def test_no_structurally_zero_pending_count_is_rendered(program: Path):
    """plugin-agent's warning, pinned (20261210T131012).

    A genuinely-pending verdict is unreachable through the by-stem path: the
    change folder is HOW the slug was found, so TERMINAL/SATISFIED or
    unverifiable are the only outcomes. A third column would read
    `retirable / 0 / N` forever with the zero looking earned — the same defect
    spec-agent told me to fix in the status footer, where a confident zero reads
    as a verified fact.

    So the surface must carry no pending COUNT, and must say why instead.
    """
    _tracker(program, ORPHAN)
    _change_citing(program, "some-change", LINKED)
    _tracker(program, LINKED)

    details = _run(program)["details"]

    assert "open" not in details, "a structurally-zero pending count came back"
    assert "pending" not in {k for k in details if isinstance(details.get(k), int)}
    assert "declared tracker-to-change link" in details["pending_not_computable"]


def test_both_buckets_are_reported_together(program: Path):
    _tracker(program, LINKED)
    _tracker(program, ORPHAN)
    _change_citing(program, "some-change", LINKED)

    d = _run(program)["details"]

    assert d["queued_trackers"] == 2
    assert d["retirable"] == 1
    assert d["unevaluated"] == 1
    assert d["retirable"] + d["unevaluated"] == d["queued_trackers"], (
        "every queued tracker must land in one of the two reachable buckets"
    )


def test_spec_approval_pending_trackers_count_too(program: Path):
    """Both tracker types are siblings sharing a stem (core's D3)."""
    _tracker(program, ORPHAN, msg_type="spec-approval-pending")

    assert _run(program)["details"]["queued_trackers"] == 1


# ---------------------------------------------------------------------------
# the ruled constraints


def test_the_surface_never_claims_anything_about_liveness(program: Path):
    """Ruling constraint 1. `open == 0` is a property of the predicate, so any
    text asserting rows are or are not live would be a finding the derivation
    cannot support."""
    _tracker(program, ORPHAN)

    result = _run(program)

    blob = " ".join(
        [str(result["details"])] + [i["message"] + i["fix"] for i in result["issues"]]
    ).lower()
    for forbidden in ("known live", "genuinely live", "none is live", "no live"):
        assert forbidden not in blob, f"the surface claims {forbidden!r}"
    # and it says positively what unevaluated DOES mean
    assert "not checked and found open" in " ".join(i["message"] for i in result["issues"])


def test_the_counts_are_computed_not_pinned(program: Path):
    """Ruling constraint 2: the backlink field will shrink this, so the number
    must follow the corpus."""
    for n in range(3):
        _tracker(program, f"2026010{n + 4}T000000-cli-agent-to-human-spec-change-request")

    first = _run(program)
    assert first["details"]["unevaluated"] == 3
    assert "3 of 3" in first["issues"][0]["message"]

    _change_citing(program, "linked-now", "20260104T000000-cli-agent-to-human-spec-change-request")

    second = _run(program)
    assert second["details"]["unevaluated"] == 2, "the count did not follow the corpus"
    assert "2 of 3" in second["issues"][0]["message"]


def test_an_unevaluated_queue_is_never_reported_as_ok(program: Path):
    """ "Must not read as a clean queue" — the ruling's words."""
    _tracker(program, ORPHAN)

    assert _run(program)["status"] == "warn"


def test_the_unevaluated_stems_are_named(program: Path):
    """A count says something is wrong without saying which row to fix."""
    _tracker(program, ORPHAN)

    assert _run(program)["details"]["unevaluated_stems"] == [ORPHAN]


# ---------------------------------------------------------------------------
# retired rows, and the did-not-check paths


def test_a_human_acked_tracker_is_not_queued_at_all(program: Path):
    """It left the queue by decision; counting it would double-report it."""
    _tracker(program, ACKED)
    (program / ".agents" / "bus" / "active" / "acks" / f"{ACKED}{HUMAN_ACK_SUFFIX}").write_text(
        "approved\n", encoding="utf-8"
    )

    assert _run(program)["details"]["queued_trackers"] == 0


def test_no_trackers_is_ok_and_silent(program: Path):
    result = _run(program)

    assert result["status"] == "ok"
    assert result["issues"] == []
    assert result["details"]["queued_trackers"] == 0


def test_a_missing_changes_dir_says_not_checked(program: Path):
    cfg = _config(program)
    cfg["specs"]["path"] = "nowhere"

    result = check_pending_tracker_evaluability(cfg, program)

    assert result["status"] == "warn"
    assert result["details"]["checked"] is False
    assert "NOT CHECKED" in result["issues"][0]["message"]


def test_core_unimportable_says_not_checked(program: Path, monkeypatch: pytest.MonkeyPatch):
    import sys

    monkeypatch.setitem(sys.modules, "otaman_core.tracker_resolution", None)

    result = _run(program)

    assert result["status"] == "warn"
    assert result["details"]["checked"] is False
    assert "NOT CHECKED" in result["issues"][0]["message"]


def test_the_check_is_wired_into_run_doctor(program: Path):
    from otaman_cli.doctor import run_doctor

    report = run_doctor(program)

    assert "pending_tracker_evaluability" in [c["check"] for c in report["checks"]]


# ---------------------------------------------------------------------------
# the cause is reported per cause, not as one sentence for all of them


def test_the_unevaluated_count_is_grouped_by_CORES_cause_tuple(program: Path):
    """Core exposes the cause as a token precisely so a consumer does not regex
    the evidence sentence (its own docstring says so). Keys follow core's tuple,
    so a cause core adds shows up here instead of being folded into "other"."""
    _tracker(program, ORPHAN)

    details = _run(program)["details"]

    assert set(details["unevaluated_by_cause"]) == set(UNEVALUATED_CAUSES)
    assert details["unevaluated_by_cause"]["no-declared-link"] == 1
    assert details["unevaluated_unknown_cause"] == 0


def test_each_cause_gets_its_OWN_remedy(program: Path):
    """The two causes send an operator to opposite fixes — declare a backlink,
    versus repair the YAML of a change that already names the tracker. The
    shipped version stated the first cause for both, telling half of them the
    wrong thing.
    """
    _tracker(program, ORPHAN)
    _tracker(program, LINKED)
    d = program / "specs" / "openspec" / "changes" / "broken-change"
    d.mkdir(parents=True, exist_ok=True)
    # Declares the tracker, and will not parse.
    (d / ".openspec.yaml").write_text(
        f"schema: spec-driven\n{TRACKER_BACKLINK_FIELD}: [{LINKED}]\n  bad: [unclosed\n",
        encoding="utf-8",
    )

    result = _run(program)
    by_cause = result["details"]["unevaluated_by_cause"]

    assert by_cause["no-declared-link"] == 1
    assert by_cause["unreadable-metadata"] == 1, "both causes must be counted separately"

    remedies = {i["message"]: i["fix"] for i in result["issues"]}
    link_fix = next(f for m, f in remedies.items() if "no-declared-link" in m)
    yaml_fix = next(f for m, f in remedies.items() if "unreadable-metadata" in m)
    assert "backlink field" in link_fix
    assert "Repair" in yaml_fix
    assert link_fix != yaml_fix


def test_a_cause_absent_from_the_corpus_draws_no_issue(program: Path):
    """Zero of a cause is not an issue — only a non-empty bucket is reported."""
    _tracker(program, ORPHAN)

    messages = " ".join(i["message"] for i in _run(program)["issues"])

    assert "no-declared-link" in messages
    assert "unreadable-metadata" not in messages


def test_core_refuses_an_unevaluated_verdict_without_the_flag(program: Path):
    """Core made the coupling structural (core 1ee207b) after cli #303 reported
    that nothing enforced it.

    This pins it from the consumer side and documents why the old fixture is
    gone: the flagless UNEVALUATED resolution this test used to construct can no
    longer exist, so a guard built on it would assert about an unreachable state.
    """
    from otaman_core.tracker_resolution import (
        UNEVALUATED,
        TrackerResolution,
        TrackerResolutionError,
    )

    with pytest.raises(TrackerResolutionError, match="must set unverifiable"):
        TrackerResolution(
            change="x",
            verdict=UNEVALUATED,
            cause="no-declared-link",
            evidence="no change declares this tracker",
            unverifiable=False,
        )


def test_an_unverifiable_LIVE_verdict_raises_rather_than_bucketing_silently(program: Path):
    """The discriminating fixture, now that flagless UNEVALUATED is unconstructable.

    `LIVE + unverifiable=True` IS still constructible, and it is exactly where the
    two keying strategies diverge:

      keying on the flag    -> bucketed as unevaluated, silently and wrongly
      keying on the verdict -> neither retiring nor UNEVALUATED, so it RAISES

    A still-pending verdict reaching this surface means the by-stem path gained a
    reachable one and the third bucket is owed. Loud is the correct failure: a
    queue row quietly filed under the wrong cause is the defect this check exists
    to surface.
    """
    import otaman_core.tracker_resolution as core_mod
    from otaman_core.tracker_resolution import LIVE, TrackerResolution

    import otaman_cli.doctor as doctor_mod

    _tracker(program, ORPHAN)
    live_unverifiable = TrackerResolution(
        change="x", verdict=LIVE, evidence="stage could not be verified", unverifiable=True
    )

    original = core_mod.resolve_tracker_by_stem
    try:
        core_mod.resolve_tracker_by_stem = lambda stem, changes_dir: live_unverifiable
        with pytest.raises(AssertionError, match="neither retires"):
            doctor_mod.check_pending_tracker_evaluability(_config(program), program)
    finally:
        core_mod.resolve_tracker_by_stem = original
