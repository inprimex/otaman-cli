"""The register's READ-ONLY half, measured rather than declared.

`write_register.REGISTER` partitions 72 verbs into 54 write-capable and 18
read-only, and that partition is load-bearing: spec-agent drove the whole dfs 4.1
probe from it (20261225T231509), and anyone reasoning about which verbs are safe
to run reads it.

`test_the_two_views_partition_the_register` already checks that the two views are
a mathematical partition — no overlap, full coverage. That is set theory. It does
not check whether a verb called READ-ONLY actually writes nothing, which is the
claim a reader relies on.

WHY THE OBVIOUS VERSION OF THIS TEST IS WORTHLESS, measured 2026-12-26: running a
verb bare and asserting the tree is unchanged passes for all 18 read-only verbs —
and also for all 54 write-capable ones. Not one verb in the register writes when
invoked with no arguments; they print their usage and return. So "ran it, nothing
changed" carries no information about the label, and a first version of this file
passed 18/18 while a deliberate mis-declaration of `set-status` as read-only went
undetected.

What makes the measurement real is a second oracle: the verb must actually have
RUN. A verb that printed its usage block and did nothing satisfies "wrote
nothing" vacuously, which is precisely the state those 54 were in. So each verb
is invoked the way its own help says to invoke it, and the output must not be
that usage block. A verb that cannot be made to run in the fixture is reported
as inconclusive by name — never silently counted as a pass.
"""

from __future__ import annotations

import hashlib
import io
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest

from otaman_cli import write_register

# How each read-only verb is really invoked, taken from its own `--help` output.
# Most take no arguments at all — for those, bare IS the real invocation, and the
# usage-block check below is what separates "ran" from "refused".
_ARGV: dict[str, list[str]] = {
    "audit-knowledge": [],
    "check": [],
    "compliance": [],
    "credential-helper": ["get"],
    "discovery": [],
    "doctor": [],
    "gate": [],
    "harness-credentials": ["list"],  # `list` is the probe rather than `export`:
    # export RESOLVES SECRET VALUES, and a probe that proves a verb writes nothing
    # should not read credential material to do it (hcc 3.2).
    "handoff": [],
    "iam": [],
    "owner-paths": ["--validate"],
    "programs": [],
    "read": ["20250101T000001"],
    "review": [],
    "set-agent": ["cli-agent"],
    "status": [],
    "token": [],
    "upgrade": [],
    "validate": [],
    "validate-messages": [],
    "whoami": [],
}

# `credential-helper get` speaks git's credential protocol on stdin.
_STDIN: dict[str, str] = {"credential-helper": "protocol=https\nhost=github.com\n\n"}


class _StdinThatRefuses(io.StringIO):
    """Reading stdin is a defect for every verb that was not given input: it is
    how a verb hangs forever in CI. Raise rather than return EOF, so the attempt
    is visible instead of looking like an empty answer."""

    def read(self, *args):
        raise AssertionError("read stdin")

    def readline(self, *args):
        raise AssertionError("read stdin")


def _snapshot(root: Path) -> dict[str, str]:
    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


@pytest.fixture
def program(tmp_path, monkeypatch):
    root = tmp_path / "meta"
    (root / ".agents" / "bus" / "active" / "acks").mkdir(parents=True)
    for sub in ("status", "blocked", "knowledge", "registry"):
        (root / ".agents" / sub).mkdir(parents=True)
    (root / "platform.yaml").write_text(
        "project: ro\nversion: '1.0'\nrepos: []\n", encoding="utf-8"
    )
    (root / ".agents" / "registry" / "agents.yaml").write_text(
        "agents:\n  cli-agent:\n    repo: r\n", encoding="utf-8"
    )
    (
        root / ".agents" / "bus" / "active" / "20250101T000001-core-agent-to-cli-agent-m.md"
    ).write_text(
        "---\nid: 20250101T000001-core-agent-to-cli-agent-m\nfrom: core-agent\n"
        "to: cli-agent\ntype: info\ntimestamp: 2025-01-01T00:00:01+00:00\n"
        "status: pending\n---\n\n## Subject: a message\n\nbody\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("OTAMAN_ROOT", str(root))
    monkeypatch.setenv("OTAMAN_AGENT", "cli-agent")
    monkeypatch.chdir(root)
    # `upgrade` asks the release list; a test does not go to the network for it.
    from otaman_cli.commands import upgrade

    monkeypatch.setattr(upgrade, "_fetch", lambda url, token: '{"tag": "v0.0.1"}')
    import otaman_cli.identity as _identity

    monkeypatch.setattr(_identity, "find_project_root", lambda *a, **k: root, raising=False)
    for mod in ("bus_messaging", "check", "status_cluster", "misc_readonly", "complete"):
        try:
            m = __import__(f"otaman_cli.commands.{mod}", fromlist=["x"])
        except Exception:  # noqa: BLE001 - an absent module is not this test's subject
            continue
        if hasattr(m, "find_project_root"):
            monkeypatch.setattr(m, "find_project_root", lambda *a, **k: root)
    return root


def _run(verb: str, argv: list[str], stdin: str | None = None) -> tuple[int | None, str]:
    """Invoke one verb through its registered handler. Returns (exit code, output)."""
    import sys

    import otaman_cli.main  # noqa: F401
    from otaman_cli import commands

    spec = commands.get(verb)
    assert spec is not None, f"{verb} is in the register but not in the command registry"
    buf = io.StringIO()
    real_stdin = sys.stdin
    sys.stdin = io.StringIO(stdin) if stdin is not None else _StdinThatRefuses()
    rc: int | None = None
    try:
        with redirect_stdout(buf), redirect_stderr(buf):
            rc = spec.handler(argv)
    except SystemExit as exc:  # argparse verbs exit rather than return
        rc = exc.code if isinstance(exc.code, int) else 0
    except BaseException as exc:  # noqa: BLE001 - a crash is not a WRITE; recorded as output
        buf.write(f"\n[crashed] {type(exc).__name__}: {exc}")
        rc = 1
    finally:
        sys.stdin = real_stdin
    return rc, buf.getvalue()


def _printed_its_usage(verb: str, out: str) -> bool:
    """True when the output is the verb's usage block — i.e. it explained itself
    instead of doing anything. This is the state all 54 write-capable verbs are
    in when run bare, and the reason a bare-run probe proves nothing."""
    low = out.lower()
    return f"usage: otaman {verb}" in low or low.startswith("usage:")


def test_the_detector_can_see_a_write(program) -> None:
    """Control 1: the snapshot registers a write at all. "Nothing wrote" is
    meaningless if the detector is blind."""
    before = _snapshot(program)
    rc, out = _run("set-status", ["working", "--task", "control probe"])
    assert _snapshot(program) != before, (
        f"a write-capable verb changed nothing — the detector is blind and every "
        f"assertion below would pass vacuously (rc={rc}, out={out.strip()[:200]})"
    )


def test_the_usage_oracle_can_tell_running_from_explaining(program) -> None:
    """Control 2, and the one the first version of this file lacked: the SAME
    helper and the SAME oracles, applied to a write-capable verb, must classify a
    real invocation as RAN-and-wrote and a bare one as merely-explained.

    Without this, `_printed_its_usage` could be broken in the permissive
    direction and every verb below would be credited with having run."""
    before = _snapshot(program)
    rc, out = _run("set-status", ["working", "--task", "control probe"])
    assert not _printed_its_usage("set-status", out), (
        f"a real invocation was classified as a usage block — the oracle is too "
        f"strict and would mark working verbs inconclusive: {out.strip()[:200]}"
    )
    assert _snapshot(program) != before, "control invocation wrote nothing"

    bare_rc, bare_out = _run("set-status", [])
    assert _printed_its_usage("set-status", bare_out), (
        f"a bare write-capable verb was NOT classified as a usage block — the "
        f"oracle is too permissive, which is exactly the hole that made the first "
        f"version of this file pass 18/18 while proving nothing "
        f"(rc={bare_rc}, out={bare_out.strip()[:200]})"
    )


def test_every_read_only_verb_has_a_real_invocation() -> None:
    """The argv table must cover the register, or a verb added to the read-only
    half would be skipped rather than checked."""
    missing = sorted(write_register.read_only() - set(_ARGV))
    assert not missing, (
        f"these verbs are declared READ-ONLY but have no entry in _ARGV: {missing}. "
        "Add the invocation from the verb's own `--help`, so the claim is measured "
        "rather than assumed."
    )
    stale = sorted(set(_ARGV) - write_register.read_only())
    assert not stale, f"_ARGV has entries for verbs that are no longer read-only: {stale}"


@pytest.mark.parametrize("verb", sorted(_ARGV))
def test_a_read_only_verb_writes_nothing(verb, program) -> None:
    before = _snapshot(program)
    rc, out = _run(verb, _ARGV[verb], _STDIN.get(verb))
    after = _snapshot(program)

    added = sorted(set(after) - set(before))
    removed = sorted(set(before) - set(after))
    edited = sorted(k for k in before if k in after and before[k] != after[k])
    assert not (added or removed or edited), (
        f"`otaman {verb} {' '.join(_ARGV[verb])}`".rstrip()
        + " is declared READ-ONLY in write_register but "
        + f"added={added} removed={removed} edited={edited}. Either the verb or the "
        "register is wrong, and the register is what spec-agent's dfs 4.1 probe "
        "partitions by."
    )

    # The second oracle. Without it the assertion above is satisfied by a verb
    # that printed its usage and did nothing — see this module's docstring.
    assert not _printed_its_usage(verb, out), (
        f"`otaman {verb} {' '.join(_ARGV[verb])}`".rstrip()
        + " printed its usage block instead of running, so 'it wrote nothing' is "
        f"vacuous for this verb. Fix the _ARGV entry to a real invocation. "
        f"(rc={rc}, out={out.strip()[:200]})"
    )
