"""One raising check took the ENTIRE doctor report with it.

`checks = [...]` was a single list literal calling all 31 checks eagerly, so a
sibling that raised propagated out of the list construction and `run_doctor` died
before producing anything.

MEASURED 2026-12-27 against the live program, before the fix:

    baseline                     -> 31 checks rendered
    one mid-list check raising   -> run_doctor ITSELF raised
                                    0 checks, no summary line, no exit code

That is the 2026-10-02 shape — one finding with the wrong key turned the fleet's
health surface into a traceback and took ~20 later checks with it — and it is what
made a false fleet outage readable as real earlier the same day: a doctor
reporting 0 of N checks is indistinguishable from a doctor reporting N failures.

The verdict for a crashed check is `warn` + NOT CHECKED, never `ok` and never
`fail`. A check that could not RUN has reached no verdict about its subject:
calling it a failure of that subject is a different claim, and calling it ok is
the silent success the rule forbids. Same vocabulary doctor already uses at the
critic-policy surface, and the same discipline as `console/freshness.py`, whose
own comment reads "a broken check must not blank the view".
"""

from __future__ import annotations

import inspect
import json
import re
from pathlib import Path

import pytest

import otaman_cli.doctor as D

#: A plausible secret, as a check hunting for secrets might quote it when it
#: raises. Must never reach the report — see the test at the bottom of this file.
LEAKY = "ghp_AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"


def _boom(name: str, message: str = "sibling blew up"):
    def fn(*_a, **_k):
        raise RuntimeError(message)

    fn.__name__ = name
    return fn


# --------------------------------------------------------------- the helper


def test_a_working_check_passes_straight_through() -> None:
    """Control. If the wrapper altered a healthy result, every assertion about the
    failure path would be about a surface nobody actually gets."""
    direct = D.check_tmux()
    wrapped = D._safe_check(D.check_tmux)
    assert wrapped == direct, f"the wrapper changed a healthy result:\n{wrapped}\n{direct}"


def test_a_raising_check_becomes_NOT_CHECKED_not_ok_and_not_fail() -> None:
    res = D._safe_check(_boom("check_tmux"))
    assert res["status"] == "warn", (
        f"a crashed check reported status {res['status']!r}. `ok` is silent success; "
        "`fail` claims the SUBJECT failed, which the check never determined."
    )
    assert "NOT CHECKED" in res["details"]["error"], res
    assert "RuntimeError" in res["details"]["error"], (
        "the exception type is not named, so nobody can tell what broke: " + str(res)
    )


def test_the_exception_MESSAGE_never_reaches_the_report() -> None:
    """The security property, and the reason the first version of this was wrong.

    CodeQL flagged it high: "clear-text logging of sensitive information". `main()`
    prints the whole report with `json.dumps`, so anything in it reaches stdout
    verbatim — and two of the wrapped checks, `check_secrets_leaks` and
    `check_connection_value_leaks`, handle secret VALUES. An exception raised
    inside one can quote the offending value in its message, so including the
    message would make a crash in a secrets check print the secret it was hunting.

    The TYPE is kept because it identifies the defect and routes it to an owner.
    The MESSAGE is the part that can carry a value.
    """
    res = D._safe_check(_boom("check_secrets_leaks", f"invalid token {LEAKY!r}"))
    blob = json.dumps(res)
    assert LEAKY not in blob, (
        "the exception message reached the report, so a crash inside a secrets "
        f"check would print the secret as JSON on stdout: {blob}"
    )
    assert "RuntimeError" in blob, "the type must survive — it is what makes the row actionable"
    assert "sibling blew up" not in json.dumps(D._safe_check(_boom("check_tmux"))), (
        "the message is still being interpolated for ordinary exceptions"
    )


def test_the_connection_check_does_not_echo_its_own_parse_error() -> None:
    """The residual plugin-agent found reviewing #394 (20261227T034541).

    `check_connection_value_leaks` reads `connections.yaml` and resolves
    secret_refs. Echoing a parse error from that read was safe ONLY because the
    file holds pointers and never values — which is the invariant THIS CHECK
    EXISTS TO VERIFY. Its own error path trusted the thing it was built to
    confirm: write a literal credential into connections.yaml (the exact
    violation hunted here), have the file then fail to parse, and the message
    could carry the literal into a report `main()` prints as JSON, while the
    check never reached the violation it would have reported.

    Narrow — it needs the config to be wrong first — which is why plugin did not
    call it a defect and did not block on it. Closed anyway: the cost is one
    exception type.
    """
    import otaman_cli.doctor as DD

    def _raise(_root):
        raise ValueError(f"while parsing connections.yaml: token {LEAKY!r}")

    import sys
    import types

    mod = types.ModuleType("otaman_core.connections")
    mod.resolve_for = _raise
    mod.SecretRef = object
    pkg = sys.modules.get("otaman_core") or types.ModuleType("otaman_core")
    saved = sys.modules.get("otaman_core.connections")
    sys.modules["otaman_core"] = pkg
    sys.modules["otaman_core.connections"] = mod
    try:
        res = DD.check_connection_value_leaks(Path("/nonexistent-program-root"))
    finally:
        if saved is not None:
            sys.modules["otaman_core.connections"] = saved
        else:
            sys.modules.pop("otaman_core.connections", None)

    blob = json.dumps(res)
    assert LEAKY not in blob, (
        "the connection check echoed its own parse error, which can quote a "
        f"credential literal written into the very file it is auditing: {blob}"
    )


def test_the_whole_report_is_clean_when_a_secrets_check_crashes(tmp_path, monkeypatch) -> None:
    """End to end: the serialised report `main()` prints must not contain it."""
    (tmp_path / "platform.yaml").write_text(
        "project: demo\nversion: '1.0'\nrepos: []\n", encoding="utf-8"
    )
    monkeypatch.setattr(
        D, "check_secrets_leaks", _boom("check_secrets_leaks", f"leaked {LEAKY}"), raising=True
    )
    report = D.run_doctor(tmp_path)
    assert LEAKY not in json.dumps(report), "the secret reached the printed report"


def test_the_fallback_row_names_the_check() -> None:
    """A row that cannot be attributed to a check is not actionable."""
    res = D._safe_check(_boom("check_tmux"))
    assert res["check"] == "tmux"
    assert any("tmux" in (i.get("issue") or "") for i in res["issues"]), res


def test_the_fix_text_says_the_subject_was_never_examined() -> None:
    """The operator must not read a crashed check as a finding about its subject."""
    res = D._safe_check(_boom("check_tmux"))
    fix = res["issues"][0]["fix"]
    assert "never examined" in fix or "not necessarily" in fix, fix


# ------------------------------------------------- the map that keeps names honest


def _wrapped_check_functions() -> list[str]:
    src = Path(inspect.getsourcefile(D)).read_text(encoding="utf-8")
    body = re.search(r"    checks = \[\n(.*?)\n    \]\n", src, re.S)
    assert body, "the checks list is no longer a literal this test can read"
    return re.findall(r"_safe_check\((check_[A-Za-z0-9_]+)", body.group(1))


def test_every_check_in_the_list_is_wrapped() -> None:
    """The defect returns the moment ONE entry is added unwrapped — and it would
    take the whole report with it, so a partial fix is barely better than none."""
    src = Path(inspect.getsourcefile(D)).read_text(encoding="utf-8")
    body = re.search(r"    checks = \[\n(.*?)\n    \]\n", src, re.S).group(1)
    bare = [
        ln.strip()
        for ln in body.split("\n")
        if ln.strip() and not ln.strip().startswith("_safe_check(")
    ]
    assert not bare, f"these checks are called unwrapped and will kill the report: {bare}"


def test_the_reported_name_map_is_COMPLETE() -> None:
    """The map exists because two checks report a name that is not their function
    name. If a third appears, its crash row lands under a name no other surface
    uses — so this fails rather than letting that drift in silently."""
    missing = {}
    for fn_name in _wrapped_check_functions():
        fn = getattr(D, fn_name, None)
        if fn is None:
            continue
        derived = fn_name.removeprefix("check_")
        m = re.search(r'"check":\s*"([a-z0-9_]+)"', inspect.getsource(fn))
        if not m:
            continue
        reported = m.group(1)
        expected = D._REPORTED_CHECK_NAME.get(derived, derived)
        if reported != expected:
            missing[derived] = reported
    assert not missing, (
        "these checks report a name the fallback would not use — add them to "
        f"_REPORTED_CHECK_NAME: {missing}"
    )


def test_the_map_has_no_stale_entries() -> None:
    """A map that outlives its checks stops describing anything."""
    derived = {n.removeprefix("check_") for n in _wrapped_check_functions()}
    stale = set(D._REPORTED_CHECK_NAME) - derived
    assert not stale, f"these are no longer wrapped checks — drop them: {sorted(stale)}"


# ------------------------------------------------------------ end to end


@pytest.mark.parametrize("victim", ["check_tmux", "check_git_identity", "check_branch_policy"])
def test_the_report_survives_a_raising_check(victim, tmp_path, monkeypatch) -> None:
    """First, middle and last of the list — a guard that only covers one position
    is the partial fix the test above forbids."""
    (tmp_path / "platform.yaml").write_text(
        "project: demo\nversion: '1.0'\nrepos: []\n", encoding="utf-8"
    )
    monkeypatch.setattr(D, victim, _boom(victim), raising=True)

    report = D.run_doctor(tmp_path)

    checks = report.get("checks", [])
    assert len(checks) >= 30, (
        f"{victim} raising reduced the report to {len(checks)} checks — before the "
        "fix this was 0, with no summary line and no exit code"
    )
    name = D._REPORTED_CHECK_NAME.get(victim.removeprefix("check_"), victim.removeprefix("check_"))
    row = [c for c in checks if c.get("check") == name]
    assert row, f"the crashed check has no row at all: {[c.get('check') for c in checks]}"
    assert row[0]["status"] == "warn" and "NOT CHECKED" in row[0]["details"]["error"]


def test_a_clean_report_is_unchanged_by_the_wrapper(tmp_path) -> None:
    """Control for the end-to-end: with nothing raising, every check still reports
    and none of them is a NOT CHECKED fallback."""
    (tmp_path / "platform.yaml").write_text(
        "project: demo\nversion: '1.0'\nrepos: []\n", encoding="utf-8"
    )
    report = D.run_doctor(tmp_path)
    checks = report.get("checks", [])
    assert len(checks) >= 30, f"only {len(checks)} checks ran at all"
    crashed = [
        c.get("check")
        for c in checks
        if "NOT CHECKED — the check itself failed" in str(c.get("details", {}))
    ]
    assert not crashed, f"these checks crashed on a clean fixture: {crashed}"
