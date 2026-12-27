"""`otaman notify-change` set its `id:` from the COMMIT HASH, not the stem.

The convention is documented at `commands/bus_messaging.py:458-467`: "the message
id must equal the unique filename stem". This writer violated it — its filename
came from `bus_stem().build_filename(...)` (the route-carrying form) while its id
was `f"{msg_ts}-{commit_hash}"`.

A commit hash is a COMMIT identity, not a message identity. Any tool emitting more
than one message per commit therefore reuses one id. Measured 2026-12-27: 91 of
104 genuine id collisions on this bus came from that form, across this writer and
plugin's two post-commit hooks (20261227T055252). Worked example — id
`20261004T100633-454248d` was BOTH a spec-change notification and a post-commit
review for one commit.

plugin fixed theirs in #167 by resolving the path first and deriving the id from
it. This is the same invariant through the mechanism cli already has:
`write_message_exclusive` accepts a CALLABLE receiving the final stem, so a
suffixed write gets the suffixed stem and `id == stem` holds even on collision.

The commit hash stays in the BODY (`Commit `<hash>` by <author>`), which is where
a reviewer needs it and where it was always useful.

THE ORACLE IS THE BYTES ON DISK: `id:` read back out of each written file and
compared to that file's own stem. Asserting "the id is no longer the hash" would
pass for an id of `None`.
"""

from __future__ import annotations

import re

import pytest


def _id_of(path) -> str:
    m = re.search(r"^id:\s*(\S+)", path.read_text(encoding="utf-8"), re.M)
    assert m, f"no id in {path.name}"
    return m.group(1)


@pytest.fixture
def staged(tmp_path, monkeypatch):
    """A program whose specs path, git metadata and recipients are stubbed.

    `notify_change(project_root, change_name)` is the real signature — read from
    the source after a first version of this fixture guessed a four-keyword form
    and failed all five tests with a TypeError.
    """
    import otaman_cli.notify_change as NC

    specs = tmp_path / "otaman-specs"
    (specs / "openspec" / "changes" / "demo-change").mkdir(parents=True)
    bus_active = tmp_path / "meta" / ".agents" / "bus" / "active"
    bus_active.mkdir(parents=True)
    (tmp_path / "meta" / "platform.yaml").write_text(
        "project: demo\nversion: '1.0'\nrepos: []\n", encoding="utf-8"
    )

    monkeypatch.setattr(NC, "_resolve_specs_path", lambda _root: specs, raising=True)
    monkeypatch.setattr(NC, "_resolve_bus_active", lambda _root: bus_active, raising=True)
    monkeypatch.setattr(
        NC, "_git_metadata", lambda _root: ("454248d", "a commit message", "roman"), raising=True
    )
    monkeypatch.setattr(NC, "run_map_tasks", lambda *a, **k: None, raising=False)
    return tmp_path, specs, bus_active


def _run(NC, tmp_path):
    """Drive the real entry point: `notify_change(project_root, change_name)`."""
    return NC.notify_change(project_root=tmp_path / "meta", change_name="demo-change")


def _set_recipients(monkeypatch, names):
    import otaman_cli.notify_change as NC

    monkeypatch.setattr(NC, "resolve_recipients", lambda *a, **k: (list(names), ""), raising=True)


def test_every_written_file_has_id_equal_to_its_own_stem(staged, monkeypatch) -> None:
    """The defect, as the invariant it broke."""
    import otaman_cli.notify_change as NC

    tmp_path, _specs, bus_active = staged
    _set_recipients(monkeypatch, ["cli-agent", "core-agent"])
    _run(NC, tmp_path)

    written = sorted(bus_active.glob("*.md"))
    assert written, "no messages were written at all"
    for f in written:
        assert _id_of(f) == f.stem, (
            f"{f.name} carries id {_id_of(f)!r} but its stem is {f.stem!r} — the "
            "ack ledger keys on the stem and the confirmation ledger on the id"
        )


def test_the_id_is_no_longer_the_commit_hash(staged, monkeypatch) -> None:
    """The specific form that collided across message kinds for one commit."""
    import otaman_cli.notify_change as NC

    tmp_path, _specs, bus_active = staged
    _set_recipients(monkeypatch, ["cli-agent"])
    _run(NC, tmp_path)

    f = next(iter(bus_active.glob("*.md")))
    assert not re.fullmatch(r"\d{8}T\d{6}-454248d", _id_of(f)), (
        f"the id is still the <ts>-<commit_hash> form: {_id_of(f)!r}"
    )


def test_the_commit_hash_is_STILL_IN_THE_BODY(staged, monkeypatch) -> None:
    """CONTROL. Moving the id must not cost the reviewer the hash — that is the
    one place it is genuinely useful, and dropping it would be a worse trade."""
    import otaman_cli.notify_change as NC

    tmp_path, _specs, bus_active = staged
    _set_recipients(monkeypatch, ["cli-agent"])
    _run(NC, tmp_path)

    text = next(iter(bus_active.glob("*.md"))).read_text(encoding="utf-8")
    assert "454248d" in text, f"the commit hash vanished from the message:\n{text}"
    assert "roman" in text, "the commit author vanished"


def test_each_recipient_copy_gets_its_OWN_id(staged, monkeypatch) -> None:
    """notify-change writes one copy per recipient. Before, all copies shared the
    commit-hash id — which is the CC-sibling shape that made 425 id groups
    ambiguous. Each copy is its own file and must carry its own identity."""
    import otaman_cli.notify_change as NC

    tmp_path, _specs, bus_active = staged
    _set_recipients(monkeypatch, ["cli-agent", "core-agent", "spec-agent"])
    _run(NC, tmp_path)

    ids = [_id_of(f) for f in sorted(bus_active.glob("*.md"))]
    assert len(ids) == 3, f"expected one copy per recipient, got {len(ids)}"
    assert len(set(ids)) == 3, f"recipient copies share an id: {ids}"


def test_a_collision_keeps_id_equal_to_the_SUFFIXED_stem(staged, monkeypatch) -> None:
    """The reason the callable form is used rather than a post-hoc patch: a
    same-second, same-route second dispatch is written as `<stem>-2`, and its id
    must follow the file it actually landed in."""
    import otaman_cli.notify_change as NC

    tmp_path, _specs, bus_active = staged
    _set_recipients(monkeypatch, ["cli-agent"])
    _run(NC, tmp_path)
    # Force the identical path: same timestamp second, same route, same change.
    import otaman_cli.notify_change as NC2

    NC2._git_metadata = lambda _root: ("454248d", "second commit", "roman")
    _run(NC2, tmp_path)

    files = sorted(bus_active.glob("*.md"))
    if len(files) < 2:
        pytest.skip("the second dispatch did not land in the same second")
    for f in files:
        assert _id_of(f) == f.stem, (
            f"{f.name} has id {_id_of(f)!r} after a collision — the suffixed file "
            "must carry its own stem as its id"
        )
