"""`otaman check`'s most prominent token was the one most likely to fail on paste.

Each bullet led with the frontmatter `id` and put the STEM in the dim detail line
underneath — while `otaman read`'s own help says "get the stem from `otaman check`
output", and `read`/`ack` both take the stem.

MEASURED 2026-12-27, which is why this is not cosmetic:

    `id` is NOT unique. 529 ids are held by more than one file and 104 of those
    are genuinely DIFFERENT messages — a commit hash is a COMMIT identity, so any
    tool emitting two messages per commit reuses one id (20261227T055252).
    390 of 6497 ids are ambiguous under `read`'s substring match.

The stem carries sender, recipient and slug, is unique, and is what the ack
ledger keys on (`acks/<stem>.<agent>.ack`). So the stem is promoted to the bullet
and the id is demoted — and shown ONLY when it differs, so cli-sent messages
(where id == stem) do not print the same string twice.

THE ORACLE IS WHAT A READER WOULD COPY: the first token of the bullet. Asserting
"the stem appears somewhere" passes on the OLD output too — the stem was always in
the dim line.
"""

from __future__ import annotations

import io
import re
from contextlib import redirect_stderr, redirect_stdout

import pytest

STEM = "20260601T000001-core-agent-to-cli-agent-a-directed-message"
SHORT_ID = "20260601T000001-4542"


def _msg(root, stem: str, *, mid: str, to: str = "cli-agent", status: str = "pending") -> None:
    (root / ".agents" / "bus" / "active" / f"{stem}.md").write_text(
        f"---\nid: {mid}\nfrom: core-agent\nto: {to}\ntype: info\n"
        f"timestamp: 2026-06-01T00:00:01+00:00\nstatus: {status}\n---\n\n"
        f"## Subject: a subject\n\nbody\n",
        encoding="utf-8",
    )


@pytest.fixture
def program(tmp_path, monkeypatch):
    root = tmp_path / "meta"
    (root / ".agents" / "bus" / "active" / "acks").mkdir(parents=True)
    (root / ".agents" / "status").mkdir(parents=True)
    (root / "platform.yaml").write_text(
        "project: chk\nversion: '1.0'\nrepos: []\n", encoding="utf-8"
    )
    monkeypatch.setenv("OTAMAN_AGENT", "cli-agent")
    monkeypatch.chdir(root)
    import otaman_cli.commands.check as check_mod
    import otaman_cli.identity as identity

    monkeypatch.setattr(identity, "find_project_root", lambda *a, **k: root, raising=False)
    monkeypatch.setattr(check_mod, "find_project_root", lambda *a, **k: root)
    return root


def _check(argv=None) -> str:
    from otaman_cli.commands.check import cmd_check

    buf = io.StringIO()
    with redirect_stdout(buf), redirect_stderr(buf):
        cmd_check(argv or [])
    return buf.getvalue()


def _bullet_first_token(out: str, marker: str = "*") -> str:
    """The first token after the bullet marker — what a reader copies."""
    for line in out.splitlines():
        st = line.strip()
        if st.startswith(f"{marker} "):
            return st[2:].split()[0]
    raise AssertionError(f"no {marker!r} bullet in output:\n{out}")


def test_the_bullet_leads_with_the_STEM_not_the_id(program) -> None:
    """The defect. The id led the line and 390 of them are ambiguous on paste."""
    _msg(program, STEM, mid=SHORT_ID)
    out = _check()
    first = _bullet_first_token(out)
    assert first == STEM, (
        f"the bullet leads with {first!r}; the token a reader copies must be the "
        f"STEM ({STEM!r}), which is unique and what `read`/`ack` take"
    )


def test_the_id_is_still_visible_when_it_differs(program) -> None:
    """Demoted, not deleted — it is the confirmation-ledger key for the four
    PRIVILEGED_TYPES, so it must stay cross-referenceable."""
    _msg(program, STEM, mid=SHORT_ID)
    out = _check()
    assert f"id: {SHORT_ID}" in out, f"the differing id is no longer shown at all:\n{out}"


def test_no_redundant_id_when_it_equals_the_stem(program) -> None:
    """CONTROL. cli's own `send` sets `id: <stem>`, so most messages would print
    the same long string twice — noise that would push the subject off-screen."""
    _msg(program, STEM, mid=STEM)
    out = _check()
    assert "id: " not in out, (
        f"the id is printed even though it equals the stem, duplicating it:\n{out}"
    )
    assert STEM in out, "the stem vanished entirely"


def test_the_stem_appearing_somewhere_is_NOT_enough(program) -> None:
    """Guards the oracle itself. The stem was ALWAYS in the dim detail line, so a
    test asserting mere presence would have passed against the defect. This pins
    that it is the bullet's FIRST token, which is the thing that gets copied."""
    _msg(program, STEM, mid=SHORT_ID)
    out = _check()
    assert _bullet_first_token(out).startswith("20260601T000001-core-agent-to-"), (
        "the leading token is not a full stem shape"
    )
    assert not _bullet_first_token(out) == SHORT_ID


def test_the_read_acked_section_leads_with_the_stem_too(program) -> None:
    """Same rule in the second place stems are listed — a reader copying from the
    'Read, not resolved' section needs a usable token just as much."""
    acks = program / ".agents" / "bus" / "active" / "acks"
    _msg(program, STEM, mid=SHORT_ID)
    (acks / f"{STEM}.cli-agent.ack").write_text("read", encoding="utf-8")

    out = _check()
    section = out.split("Read, not resolved", 1)
    assert len(section) == 2, f"the read-acked section did not render:\n{out}"
    assert STEM in section[1], "the read-acked bullet does not carry the stem"
    assert SHORT_ID not in section[1].split("\n\n")[0].split("id: ")[0], (
        "the read-acked bullet still leads with the id"
    )


def test_the_cc_section_leads_with_the_stem_too(program) -> None:
    """CC rows use a different bullet (`·`) and had the same defect."""
    # A CC copy's FILENAME names the CC recipient while `to:` names the PRIMARY —
    # that is the real convention (e.g. `...-plugin-agent-to-cli-agent-...` with
    # `to: human`). My first fixture had it the other way round and the row was
    # never matched as mine, so the test skipped and proved nothing.
    # NOTE: the slug must not contain "-cc-". `_file_is_for_agent` treats
    # `-cc-` in a stem as LEGACY cc naming designating another recipient, so a
    # slug like "a-cc-copy" makes the row invisible — my first fixture did
    # exactly that and the test skipped rather than failing.
    cc_stem = "20260601T000002-core-agent-to-cli-agent-a-copied-message"
    (program / ".agents" / "bus" / "active" / f"{cc_stem}.md").write_text(
        "---\nid: 20260601T000002-cc99\nfrom: core-agent\nto: other-agent\n"
        "cc: [cli-agent]\nx-cc: true\ntype: info\n"
        "timestamp: 2026-06-01T00:00:02+00:00\nstatus: pending\n---\n\n"
        "## Subject: cc subject\n\nbody\n",
        encoding="utf-8",
    )
    out = _check()
    assert "CC (copies)" in out, f"the CC section did not render at all:\n{out}"
    assert _bullet_first_token(out, marker="·") == cc_stem, (
        f"the CC bullet does not lead with the stem:\n{out}"
    )


def test_the_detail_line_keeps_type_and_timestamp(program) -> None:
    """Promoting the stem must not cost the metadata that was already there."""
    _msg(program, STEM, mid=SHORT_ID)
    out = _check()
    assert re.search(r"info \| 2026-06-01", out), f"type/timestamp lost:\n{out}"
