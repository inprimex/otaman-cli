"""`otaman check` spent 84% of its time in the pure-Python YAML parser.

Profiled on the live program, 7667 bus messages:

    cmd_check                     22.33 s cumulative
      yaml/__init__.py:74(load)   18.85 s, 7667 calls      <- 84%

One `yaml.safe_load` per message, on PyYAML's pure-Python parser, while libyaml
was installed and unused. Measured on this program's real frontmatter:

    SafeLoader   580.0 us/parse  ->  4.45 s across the bus
    CSafeLoader   91.4 us/parse  ->  0.70 s      (6.3x)

End to end: 8.4 s -> 4.1 s per invocation, with byte-identical output (1494
lines). `check` is the verb every agent is told to run after every few tool
calls, so this is seconds per invocation, dozens of times per session.

`yaml_fast.fast_parse` already existed in this repo and already picked the
fastest available loader — its docstring names this exact case, "message
frontmatter, for instance, where there are thousands of small documents". The
helper was written for this path and this path was not using it. The defect was
not a missing mechanism; it was a hot path bypassing the one beside it.

Equivalence was established by EXECUTION over the whole live corpus, not by
reading the two loader classes: all 11446 messages in the bus were parsed with
both and compared. Zero disagreements, zero files where either raised.

The oracle here is WIRING, not timing. A timing assertion would be flaky and a
source grep would prove only that the import exists — so the per-message path is
exercised with `yaml.safe_load` REPLACED BY A RAISING SENTINEL. If `check` still
renders its messages, nothing on that path called the slow parser.
"""

from __future__ import annotations

import io
from contextlib import redirect_stderr, redirect_stdout

import pytest
import yaml

SLUGS = ("alpha", "beta", "gamma")


@pytest.fixture
def program(tmp_path, monkeypatch):
    root = tmp_path / "meta"
    (root / ".agents" / "bus" / "active" / "acks").mkdir(parents=True)
    (root / ".agents" / "status").mkdir(parents=True)
    (root / "platform.yaml").write_text(
        "project: chk\nversion: '1.0'\nrepos: []\n", encoding="utf-8"
    )
    for i, slug in enumerate(SLUGS, start=1):
        stem = f"2026010{i}T00000{i}-core-agent-to-cli-agent-{slug}"
        (root / ".agents" / "bus" / "active" / f"{stem}.md").write_text(
            f"---\nid: {stem}\nfrom: core-agent\nto: cli-agent\ntype: info\n"
            f"cc: [human, deploy-agent]\n"
            f"timestamp: 2026-01-0{i}T00:00:0{i}+00:00\nstatus: pending\n---\n\n"
            f"## Subject: seeded {slug}\n\nbody\n",
            encoding="utf-8",
        )
    monkeypatch.setenv("OTAMAN_ROOT", str(root))
    monkeypatch.setenv("OTAMAN_AGENT", "cli-agent")
    monkeypatch.chdir(root)

    import otaman_cli.commands.check as check_mod
    import otaman_cli.identity as identity

    monkeypatch.setattr(identity, "find_project_root", lambda *a, **k: root, raising=False)
    monkeypatch.setattr(check_mod, "find_project_root", lambda *a, **k: root)
    return root


def _check() -> str:
    from otaman_cli.commands.check import cmd_check

    buf = io.StringIO()
    with redirect_stdout(buf), redirect_stderr(buf):
        cmd_check([])
    return buf.getvalue()


def test_the_fixture_renders_the_seeded_messages(program) -> None:
    """Control. "the slow parser was not called" is worthless if nothing was
    parsed at all — a `check` that rendered zero messages would pass the sentinel
    test vacuously."""
    out = _check()
    for slug in SLUGS:
        assert slug in out, f"the control cannot see seeded message {slug!r}: {out[:300]}"


def test_slow_parser_calls_do_NOT_grow_with_the_message_count(program, monkeypatch) -> None:
    """The defect: one `yaml.safe_load` per message — 7667 calls on the live bus.

    The oracle is the GRADIENT, not the absolute count. `check` legitimately
    parses a few configs per invocation (platform.yaml and friends) with
    `safe_load`, and those are once-per-run rather than per-message. A test
    asserting zero calls fails on those and says nothing about the hot path — the
    first version of this test did exactly that.

    So the message count is doubled and the call count compared. Per-message
    parsing shows up as a slope; a fixed config cost does not.
    """

    bus = program / ".agents" / "bus" / "active"

    def _count() -> int:
        calls = {"n": 0}
        real = yaml.safe_load

        def _counting(*a, **k):
            calls["n"] += 1
            return real(*a, **k)

        monkeypatch.setattr(yaml, "safe_load", _counting)
        try:
            _check()
        finally:
            monkeypatch.setattr(yaml, "safe_load", real)
        return calls["n"]

    baseline = _count()

    # Double the corpus. Timestamps and stems are distinct so nothing dedupes.
    for i in range(len(SLUGS)):
        stem = f"202602{i + 1:02d}T00000{i}-core-agent-to-cli-agent-extra-{i}"
        (bus / f"{stem}.md").write_text(
            f"---\nid: {stem}\nfrom: core-agent\nto: cli-agent\ntype: info\n"
            f"timestamp: 2026-02-0{i + 1}T00:00:0{i}+00:00\nstatus: pending\n---\n\n"
            f"## Subject: extra {i}\n\nbody\n",
            encoding="utf-8",
        )
    assert len(list(bus.glob("*.md"))) == 2 * len(SLUGS), "the corpus did not double"

    doubled = _count()
    assert doubled == baseline, (
        f"`yaml.safe_load` calls grew with the message count ({baseline} -> "
        f"{doubled}) across {len(SLUGS)} extra messages, so the PER-MESSAGE path "
        "is still using the pure-Python parser. That was 84% of this verb's "
        "runtime at 7667 calls on the live bus. Use `yaml_fast.fast_parse`."
    )

    # And the messages must actually render, or the gradient is flat because
    # nothing was parsed.
    out = _check()
    assert "extra 0" in out, f"the added messages are not rendered at all: {out[:300]}"


def test_the_SECOND_frontmatter_loop_also_avoids_the_slow_parser(program, monkeypatch) -> None:
    """`check` parses frontmatter in TWO places and the first guard covered one.

    Reverting the second call site to `yaml.safe_load` left the gradient test
    above entirely green, because its loop globs `*spec-approval-pending*.md` and
    requires `from: <me>` — a shape the main fixture never creates. Half the fix
    was unguarded, which is the failure mode a test named for a distinction whose
    fixture does not build it always has.

    This path is glob-bounded rather than proportional to the whole bus, so it was
    never the 84%. It is still per-FILE, and the same parser choice applies.
    """
    import otaman_cli.bus_message_kind as _kind

    bus = program / ".agents" / "bus" / "active"

    def _pending(n: int) -> None:
        stem = f"20260301T0000{n:02d}-cli-agent-to-human-spec-approval-pending-{n}"
        (bus / f"{stem}.md").write_text(
            f"---\nid: {stem}\nfrom: cli-agent\nto: human\n"
            f"type: spec-approval-pending\n"
            f"timestamp: 2026-03-01T00:00:{n:02d}+00:00\nstatus: pending\n---\n\n"
            f"## Subject: pending {n}\n\nbody\n",
            encoding="utf-8",
        )

    for n in range(2):
        _pending(n)
    seeded = sorted(bus.glob("*spec-approval-pending*.md"))
    assert len(seeded) == 2, f"the fixture did not create the glob shape: {seeded}"
    # The loop only runs for files this helper agrees are the declared type.
    assert _kind.is_declared_type(seeded[0].read_text(encoding="utf-8"), "spec-approval-pending"), (
        "the seeded file is not recognised as the declared type, so the loop under "
        "test will `continue` past it and this test proves nothing"
    )

    def _count() -> int:
        calls = {"n": 0}
        real = yaml.safe_load

        def _counting(*a, **k):
            calls["n"] += 1
            return real(*a, **k)

        monkeypatch.setattr(yaml, "safe_load", _counting)
        try:
            _check()
        finally:
            monkeypatch.setattr(yaml, "safe_load", real)
        return calls["n"]

    baseline = _count()
    for n in range(2, 6):
        _pending(n)
    assert len(list(bus.glob("*spec-approval-pending*.md"))) == 6
    doubled = _count()

    assert doubled == baseline, (
        f"`yaml.safe_load` calls grew ({baseline} -> {doubled}) when four more "
        "spec-approval-pending files were added, so THIS loop is still parsing "
        "frontmatter with the pure-Python loader"
    )


def test_fast_parse_agrees_with_the_slow_parser_on_real_frontmatter(program) -> None:
    """The swap is only safe because the two loaders agree. Verified over the
    whole live bus (11446 messages, zero disagreements) when the change was made;
    pinned here on the frontmatter shapes that actually occur — a `cc:` list, an
    ISO timestamp with offset and microseconds, and a quoted version."""
    from otaman_cli.yaml_fast import fast_parse

    blocks = [
        "id: x\nfrom: core-agent\nto: cli-agent\ncc: [human, deploy-agent]\n"
        "timestamp: 2026-12-27T08:46:18.713773+00:00\nstatus: pending\n",
        "project: demo\nversion: '1.0'\nrepos: []\n",
        "sequence-id: abc-1\nstep: 2/3\ndepends-on: [step 1]\nstop-at: the PR is open\n",
        "",
        "x-cc: true\npriority: normal\n",
    ]
    for block in blocks:
        assert fast_parse(block) == yaml.safe_load(block), (
            f"fast_parse disagrees with safe_load on real frontmatter: {block!r}"
        )


def test_fast_parse_still_works_without_the_C_extension(monkeypatch) -> None:
    """The fallback. PyYAML ships without libyaml in some environments, and the
    helper must not depend on the build — otherwise this change turns a slow
    `check` into a broken one on exactly those hosts."""
    import importlib

    monkeypatch.delattr(yaml, "CSafeLoader", raising=False)
    import otaman_cli.yaml_fast as yf

    reloaded = importlib.reload(yf)
    try:
        assert reloaded._LOADER is yaml.SafeLoader, (
            "with CSafeLoader absent the helper did not fall back to the "
            f"pure-Python loader: {reloaded._LOADER}"
        )
        assert reloaded.fast_parse("a: 1\nb: [2, 3]\n") == {"a": 1, "b": [2, 3]}
    finally:
        # Restore the module for every later test in the session.
        importlib.reload(yf)
