"""provisioning-identity-not-guessed 4.3 — a derived identity must not approve.

`human-roster` spec.md:10-12 gives every roster entry a provenance — "asserted by
argument, resolved from the host roster, or derived" — and :38-43 rules that a
DERIVED identity "SHALL NOT carry the `approver` role" and "SHALL NOT satisfy any
check that requires a human". A derived value is one nobody asserted.

The live cost, measured by spec-agent on tenant e2e01 (20261227T224833): after
the v0.5.29 roll, `/etc/otaman/human-roster.yaml` held exactly one entry whose
fingerprint was **that agent's own SSH key**, exact-matched against
`ssh-keygen -lf`. Provisioning had derived the tenant's human identity from the
key's own comment string. An agent became the approver of its own work, silently.

Task 4.3 has two obligations and the second is the one that makes the check worth
having:

1. ERROR for a derived entry holding `approver`.
2. **Report the derived count whether or not any holds it.**

Obligation 2 is `no-silent-success`: a check that prints nothing when it finds
nothing cannot be told from one that did not run. This repo has shipped that
exact shape twice this week — `cut-readiness` passing over an empty checkout set,
and `doctor --json` auditing a nonexistent root while rendering 14 OK rows.

THE PROVENANCE FIELD IS NOT WRITTEN YET. deploy's 4.1 adds it; measured on this
host, live entries carry only `roster_id`, `fingerprint`, `key_type`, `comment`,
`added_at`. So the common case today is *absent*, and the check reports NOT
CHECKED rather than clean — `derived: None`, not `derived: 0`. Reporting
"0 derived, no problems" from a roster that records no provenance at all would
be the false pass this task exists to prevent, and it would stay green forever
because nothing would ever change it.

The oracle throughout is the DETAILS PAYLOAD, not the status alone: a status of
`ok` with no `derived` key would satisfy "no error" while failing obligation 2.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from otaman_cli.doctor import check_roster_provenance


def _roster(home: Path, humans: list[dict]) -> Path:
    d = home / "etc" / "otaman"
    d.mkdir(parents=True, exist_ok=True)
    p = d / "human-roster.yaml"
    p.write_text(yaml.safe_dump({"humans": humans}), encoding="utf-8")
    return p


def _entry(rid: str, *, provenance: str | None = None, roles=None, role=None) -> dict:
    e: dict = {
        "roster_id": rid,
        "fingerprint": f"SHA256:{rid}-fp",
        "key_type": "ssh-ed25519",
        "comment": rid,
        "added_at": "2026-12-26T18:39:08Z",
    }
    if provenance is not None:
        e["provenance"] = provenance
    if roles is not None:
        e["roles"] = roles
    if role is not None:
        e["role"] = role
    return e


# ------------------------------------------------------- obligation 1: ERROR


@pytest.mark.parametrize("spelling", ["roles", "role"])
def test_a_derived_entry_holding_approver_is_an_ERROR(tmp_path: Path, spelling: str) -> None:
    """Both spellings occur in the wild; neither may slip through."""
    kw = {"roles": ["approver"]} if spelling == "roles" else {"role": "approver"}
    _roster(tmp_path, [_entry("spec-agent-e2e01", provenance="derived", **kw)])

    r = check_roster_provenance(tmp_path)
    assert r["status"] == "fail", f"a derived approver is not an error: {r}"
    assert r["details"]["derived_holding_approver"] == 1
    blob = " ".join(str(i) for i in r.get("issues", []))
    assert "spec-agent-e2e01" in blob, f"the offending entry is not named: {blob}"
    assert "derived" in blob.lower()


def test_a_derived_entry_WITHOUT_approver_is_not_an_error(tmp_path: Path) -> None:
    """The control. Derived is not itself a defect — spec.md:40-42 says
    provisioning may still complete with one. Only `approver` on it is."""
    _roster(tmp_path, [_entry("fallback-id", provenance="derived", roles=["developer"])])

    r = check_roster_provenance(tmp_path)
    assert r["status"] == "ok", f"a plain derived entry was flagged: {r}"
    assert r["details"]["derived"] == 1, "the derived COUNT must still be reported"
    assert r["details"]["derived_holding_approver"] == 0


def test_an_ASSERTED_approver_is_fine(tmp_path: Path) -> None:
    """Without this, 'error on approver' would pass for a check that flags every
    approver regardless of provenance — which would fail every correct roster."""
    _roster(tmp_path, [_entry("roman", provenance="asserted", roles=["approver"])])

    r = check_roster_provenance(tmp_path)
    assert r["status"] == "ok", f"an asserted approver was flagged: {r}"
    assert r["details"]["derived"] == 0


# -------------------------------------- obligation 2: the count, always


def test_the_derived_count_is_reported_even_when_ZERO(tmp_path: Path) -> None:
    """ "0 derived" and "did not look" are different facts and must render
    differently. This is the half that makes the check falsifiable."""
    _roster(tmp_path, [_entry("roman", provenance="resolved", roles=["approver"])])

    r = check_roster_provenance(tmp_path)
    assert "derived" in r["details"], (
        "the derived count is absent when nothing is derived, so a reader cannot "
        f"tell a clean roster from an unchecked one: {r['details']}"
    )
    assert r["details"]["derived"] == 0


def test_absent_provenance_is_NOT_CHECKED_rather_than_clean(tmp_path: Path) -> None:
    """Today's real shape — deploy's 4.1 has not shipped, so live entries carry no
    provenance at all. Reporting `ok` with `derived: 0` here would be a false pass
    that never goes red, because nothing would ever change it."""
    _roster(tmp_path, [_entry("roman"), _entry("lifecyclee2e@otaman.test")])

    r = check_roster_provenance(tmp_path)
    assert r["status"] == "warn", f"an unrecordable roster reported clean: {r}"
    assert r["details"]["provenance_recorded"] == 0
    assert r["details"]["derived"] is None, (
        "derived was reported as a NUMBER for a roster that records no provenance "
        f"— that is a measurement of something never measured: {r['details']}"
    )
    blob = " ".join(str(i) for i in r.get("issues", []))
    assert "NOT CHECKED" in blob, f"the output does not say it could not check: {blob}"


def test_an_unknown_provenance_value_warns(tmp_path: Path) -> None:
    _roster(tmp_path, [_entry("x", provenance="guessed")])
    r = check_roster_provenance(tmp_path)
    assert r["status"] == "warn"
    assert "guessed" in " ".join(str(i) for i in r.get("issues", []))


def test_derived_with_NO_ROLES_RECORDED_cannot_answer_the_approver_question(
    tmp_path: Path,
) -> None:
    """The defect in the first version of this check, which could not fire.

    `approver` does not live in the host roster. spec-agent corrected their own
    design mid-flight (20261228T003903): this file is written by
    `human-enroll.sh` and read by sshd, whose only job with it is to stamp
    `OTAMAN_HUMAN`. Role resolution goes through `load_human_roster` against the
    PROGRAM's platform.yaml `human-roster:` block, and human-roster spec.md:94
    grants rights only to an entry that "includes `approver`".

    Measured: the live host roster has ZERO `roles` lines, and platform.yaml says
    so itself — "Fingerprint bookkeeping lives separately in
    /etc/otaman/human-roster.yaml (enroll/remove tooling only)".

    So `derived_holding_approver` over this file was permanently 0 and reported
    as though checked — a check that cannot fire, shipped in #420 inside a check
    written to catch exactly that shape. It now reports the INABILITY.
    """
    _roster(tmp_path, [_entry("spec-agent-e2e01", provenance="derived")])

    r = check_roster_provenance(tmp_path)
    assert r["details"]["derived"] == 1, "the derived count must still be reported"
    assert r["details"]["derived_holding_approver"] is None, (
        "the approver question was answered as 0 from a file that records no roles "
        f"at all — that is a check that cannot fire: {r['details']}"
    )
    assert r["details"]["roles_recorded"] is False
    assert r["status"] == "warn"
    blob = " ".join(str(i) for i in r.get("issues", []))
    assert "cannot be answered here" in blob, f"the inability is not stated: {blob}"


def test_roles_present_but_no_approver_IS_a_real_zero(tmp_path: Path) -> None:
    """The control that keeps the fix from swallowing the genuine clean case. When
    the file DOES record roles, `0` is a measurement rather than an absence."""
    _roster(tmp_path, [_entry("roman", provenance="derived", roles=["developer"])])

    r = check_roster_provenance(tmp_path)
    assert r["details"]["roles_recorded"] is True
    assert r["details"]["derived_holding_approver"] == 0, (
        "a roster that records roles and has no derived approver must report a "
        f"real 0, not None: {r['details']}"
    )
    assert r["status"] == "ok"


# ------------------------------------------------------------- the no-roster arm


def test_an_absent_roster_says_it_did_not_scan(tmp_path: Path) -> None:
    """A CE tenant has no `/etc/otaman` roster. That is not a failure — but it
    must not render as a clean scan either."""
    r = check_roster_provenance(tmp_path)
    assert r["status"] == "ok"
    assert r["details"]["scanned"] is False
    assert "derived" not in r["details"], (
        "a derived count was reported for a roster that does not exist"
    )


def test_it_is_registered_in_the_doctor_run() -> None:
    """A check nobody calls is not a check. The registration is the wiring, and a
    source grep for the def would prove only that the function exists."""
    import inspect

    from otaman_cli import doctor

    src = inspect.getsource(doctor.run_all_checks if hasattr(doctor, "run_all_checks") else doctor)
    assert "_safe_check(check_roster_provenance)" in src, (
        "check_roster_provenance is defined but not in the checks list, so "
        "`otaman doctor` never runs it"
    )
