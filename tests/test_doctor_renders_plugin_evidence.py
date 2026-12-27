"""doctor showed plugin's verdict and threw away the numbers behind it.

plugin's `runtime_freshness.Finding` carries an `evidence` dict for a reason its
own docstring states: "so the console and a gate record can show the same numbers
without recomputing them — and so a disputed verdict can be checked rather than
re-derived".

For a halted or not-checked session the evidence is the stale input, its mtime
and the session start — three fields that say THE UPGRADE DID IT without the
reader grepping for it. plugin-agent spent an hour deriving exactly that by hand
before adding the field (20261227T021629).

MEASURED 2026-12-27, which is why `getattr` and not `w.evidence`: plugin's
`DoctorWarning` does NOT carry the field yet. Zero `evidence` mentions in
`doctor_checks.py` on plugin's worktree AND origin/main, so
`check_runtime_freshness` drops `f.evidence` at the mapping. cli is the consumer
and is wired first, so their carrier lands without a second PR here.

A related claim of mine is RETRACTED by the same measurement: I reported on
2026-12-26 that doctor "drops every issue detail". It does not. `render_issue`
prints the full text and code for every issue at every severity, with no filter —
tonight's run rendered nine SRF_SESSION_INPUTS_STALE rows with pids and
timestamps, and ten low-severity knowledge rows. Only `evidence` was missing, and
only because nothing carried it.
"""

from __future__ import annotations

import io
from contextlib import redirect_stdout
from dataclasses import dataclass

import pytest

from otaman_cli.commands.doctor import render_issue
from otaman_cli.doctor import check_plugin_doctor

EV = {
    "pid": 801239,
    "silent_seconds": 10108,
    "stale_input": "/home/x/.otaman/otaman-plugin-tree/hooks/hooks.json",
    "stale_input_mtime": "2026-12-25T22:58:36Z",
    "session_started_at": "2026-12-25T11:20:43Z",
    "undiagnosable_because": "session-inputs-stale",
}


@dataclass(frozen=True)
class _WarnWithEvidence:
    """Stands in for plugin's DoctorWarning ONCE it carries the field."""

    severity: str = "info"
    code: str = "SRF_HALTED_NOT_CHECKED"
    message: str = "adapters-agent: undiagnosable from here"
    repo: str | None = None
    hint: str | None = "read the pane"
    evidence: dict | None = None


@dataclass(frozen=True)
class _WarnWithoutEvidence:
    """Plugin's DoctorWarning EXACTLY as it is today — no evidence field."""

    severity: str = "warn"
    code: str = "SRF_SESSION_INPUTS_STALE"
    message: str = "session pid 27887: running a snapshot nobody can see"
    repo: str | None = None
    hint: str | None = None


def _run(monkeypatch, warnings, tmp_path):
    import otaman_cli.doctor as D

    monkeypatch.setattr(
        D, "check_plugin_doctor", D.check_plugin_doctor, raising=False
    )  # keep the real one
    import sys
    import types

    mod = types.ModuleType("otaman_plugin.doctor_checks")
    mod.run_all_checks = lambda root: list(warnings)
    pkg = types.ModuleType("otaman_plugin")
    monkeypatch.setitem(sys.modules, "otaman_plugin", pkg)
    monkeypatch.setitem(sys.modules, "otaman_plugin.doctor_checks", mod)
    return check_plugin_doctor(tmp_path)


def test_evidence_is_carried_out_of_the_plugin_warning(monkeypatch, tmp_path) -> None:
    res = _run(monkeypatch, [_WarnWithEvidence(evidence=EV)], tmp_path)
    issues = res.get("issues") or []
    assert issues, f"the warning produced no issue at all: {res}"
    assert issues[0].get("evidence") == EV, (
        "the evidence dict did not survive the mapping into doctor's issue — the "
        f"numbers behind the verdict are dropped again. Got: {issues[0]}"
    )


def test_a_warning_WITHOUT_the_field_still_works(monkeypatch, tmp_path) -> None:
    """THE CONTROL, and the one that matters today.

    plugin's real `DoctorWarning` has no `evidence` attribute. If this consumer
    read `w.evidence` directly it would AttributeError on every live run and take
    the whole plugin_doctor check — and historically the summary line, the exit
    code and ~20 later checks — down with it. That exact shape crashed doctor on
    2026-10-02 via a key mismatch.
    """
    res = _run(monkeypatch, [_WarnWithoutEvidence()], tmp_path)
    issues = res.get("issues") or []
    assert issues, f"a field-less warning produced no issue: {res}"
    assert "evidence" not in issues[0], (
        f"an evidence key was invented for a warning that carries none: {issues[0]}"
    )
    assert "SRF_SESSION_INPUTS_STALE" in issues[0]["issue"]


def test_both_shapes_together_do_not_interfere(monkeypatch, tmp_path) -> None:
    """The live state once plugin lands it: some checks carry evidence, some do not."""
    res = _run(monkeypatch, [_WarnWithoutEvidence(), _WarnWithEvidence(evidence=EV)], tmp_path)
    issues = res.get("issues") or []
    assert len(issues) == 2, f"expected both warnings: {issues}"
    assert "evidence" not in issues[0]
    assert issues[1]["evidence"] == EV


def _render(issue) -> str:
    buf = io.StringIO()
    with redirect_stdout(buf):
        render_issue(issue)
    return buf.getvalue()


def test_the_renderer_prints_the_evidence() -> None:
    out = _render({"issue": "adapters-agent undiagnosable", "severity": "low", "evidence": EV})
    assert "Evidence:" in out, f"the evidence line is not rendered: {out}"
    for key in ("stale_input", "stale_input_mtime", "session_started_at"):
        assert key in out, (
            f"{key!r} is missing — those three together are what say the upgrade "
            f"did it, which is the whole reason the field exists: {out}"
        )


def test_the_evidence_renders_in_a_stable_order() -> None:
    """Two runs of the same report must render identically. This line is read by a
    human comparing a disputed verdict against a gate record, and an unstable key
    order makes that comparison useless."""
    shuffled = {k: EV[k] for k in reversed(list(EV))}
    assert _render({"issue": "x", "evidence": EV}) == _render({"issue": "x", "evidence": shuffled})


@pytest.mark.parametrize("empty", [None, {}, "not-a-dict", 7])
def test_no_evidence_line_when_there_is_nothing_to_show(empty) -> None:
    """Control for the renderer. An `Evidence:` label with nothing after it is
    worse than no label — it reads as a check that found nothing."""
    out = _render({"issue": "plain issue", "severity": "medium", "evidence": empty})
    assert "Evidence:" not in out, f"an empty/invalid evidence rendered a label: {out!r}"


def test_the_fix_line_still_renders() -> None:
    """The evidence line must not displace what was already there."""
    out = _render({"issue": "x", "fix": "do the thing", "evidence": EV})
    assert "Fix: do the thing" in out and "Evidence:" in out, out
