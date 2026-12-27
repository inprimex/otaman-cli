"""Create-exclusive bus-message writes (propose-hardening, 2026-09-05).

Bus stems are second-precision (``<YYYYMMDDTHHMMSS>-<from>-to-<to>-<type>``); two
messages created in the same second collide, and a plain ``write_text`` silently
OVERWRITES the first — losing a whole SCR/message (cofounder-agent hit this live:
two ``otaman propose`` calls in one second, the second destroyed the first, its
blocked entry left orphaned).

Every distinct-content message write goes through :func:`write_message_exclusive`,
which never overwrites: it creates the file with ``open(..., "x")`` (O_EXCL) and,
on collision, appends ``-2``/``-3``/… to the stem until it finds a free name,
returning the path actually written. Callers MUST use the returned path for any
downstream reference (stem, report line) so the collision suffix is honored.

Idempotent ack writes (``resolved`` every time) deliberately do NOT use this —
overwriting an ack with identical content loses nothing.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

#: Safety backstop so a pathological loop can't spin forever; far above any real
#: number of same-second, same-route messages.
_MAX_COLLISION_SUFFIX = 10_000


class BusMessageValidationError(Exception):
    """A rendered bus message failed its own validator — refuse the write.

    bus-writer-self-validation 1.2: the platform must never write a message its
    own validator would reject. Writers catch this and surface the errors to the
    sender as a hard failure; NOTHING is written.
    """

    def __init__(self, errors: list[str], path: Path | None = None) -> None:
        self.errors = errors
        self.path = path
        super().__init__(
            f"message failed self-validation ({len(errors)} error(s)): " + "; ".join(errors)
        )


def assert_message_valid(
    content: str, path: Path | None = None, *, known_agents: set[str] | None = None
) -> None:
    """Raise :class:`BusMessageValidationError` if *content* would fail the
    bus-message validator (the write-time gate, bus-writer-self-validation 1.2).

    Uses otaman-core's ``validate_message_before_write`` (errors only; warnings
    never block). When *known_agents* is given, the recipient-in-registry check
    runs too — an ``otaman send`` to an agent absent from agents.yaml is refused
    at write time rather than silently sitting undelivered (identity-divergence
    D2). A no-op when the validator can't be imported, so the gate never turns a
    missing dependency into a write failure."""
    try:
        from otaman_core.validate_message import validate_message_before_write
    except Exception:  # noqa: BLE001 - validator unavailable → don't block writes
        return
    errors = validate_message_before_write(content, known_agents)
    if errors:
        raise BusMessageValidationError(errors, path)


def _retarget_id(body: str, original_stem: str, final_stem: str) -> str:
    """Point a pre-rendered body's ``id:`` at the file it is ACTUALLY landing in.

    `write_message_exclusive` suffixes to ``<stem>-2`` on collision, and the
    convention is that ``id:`` equals the written file's stem — the ack ledger
    keys on the stem and the confirmation ledger keys on the id, so a message
    whose two keys disagree is addressable by neither reliably.

    The callable form of *content* already solves this for callers that adopt it.
    Measured 2026-12-27, though: 15 of cli's call sites pass a pre-rendered STRING,
    so each produced ``id != stem`` the moment it collided. One actually had
    (`...spec-approval-pending-2`, 2026-12-27 01:16) and every other was one
    same-second collision away.

    Doing it HERE rather than in 15 callers is deliberate, and it is the argument
    plugin-agent made to me about doctor's crash guard: one hardened path is
    auditable, fifteen hand-rolled ones are fifteen chances to forget. A caller
    added next year cannot opt out of correctness by not knowing.

    Deliberately narrow:
      * only when the name was actually SUFFIXED — the no-collision path returns
        the caller's bytes unchanged, so nothing changes for 99.99% of writes;
      * only an ``id:`` line whose value is EXACTLY the original stem, so a caller
        that chose a different id on purpose (the short commit-hash form, a
        ledger key) is left alone;
      * first occurrence only, in the frontmatter, never the body prose.
    """
    # Short-circuit, NOT a correctness guard: with equal stems the replacement
    # below is a no-op by construction (needle == replacement), so removing this
    # changes nothing observable. Kept for the uncollided path's clarity and to
    # avoid a pointless scan. Said plainly because a reader could mistake it for
    # the thing that protects uncollided writes — what protects those is that
    # there is nothing to substitute.
    if original_stem == final_stem:
        return body
    needle = f"id: {original_stem}\n"
    if needle not in body:
        return body
    return body.replace(needle, f"id: {final_stem}\n", 1)


def write_message_exclusive(
    path: Path,
    content: str | Callable[[str], str],
    *,
    encoding: str = "utf-8",
    validate: bool = False,
    known_agents: set[str] | None = None,
) -> Path:
    """Write *content* to *path* without ever overwriting an existing file.

    On collision, tries ``<stem>-2<suffix>``, ``<stem>-3<suffix>``, … in *path*'s
    directory until one is free. Returns the :class:`Path` actually written.
    Raises :class:`FileExistsError` only if every candidate up to the backstop is
    taken (not reachable in practice).

    When ``validate=True``, the rendered *content* is run through the write-time
    validator BEFORE any file is created; a failure raises
    :class:`BusMessageValidationError` and nothing is written (bus-writer-self-
    validation 1.2). Opt-in for now: the gate is wired into the conformant
    writers (send/propose here; complete/approve/notify call
    :func:`assert_message_valid` directly). The console fleet-broadcast writers
    still emit ``type: info`` with ``to: all`` — nonconforming under the new
    canon, pending a broadcast-type ruling — so the default stays off until they
    are aligned, rather than silently breaking them here.
    """
    # *content* may be a callable taking the FINAL stem, for a writer whose body
    # must name the file it ends up in — `id:` by convention equals the stem, and a
    # caller that renders before this function has picked a name cannot honour that
    # when a collision shifts the name to `<stem>-2`. Str callers are unchanged.
    path.parent.mkdir(parents=True, exist_ok=True)
    candidate = path
    n = 2
    while True:
        body = (
            content(candidate.stem)
            if callable(content)
            else _retarget_id(content, path.stem, candidate.stem)
        )
        if validate:
            assert_message_valid(body, candidate, known_agents=known_agents)
        try:
            with open(candidate, "x", encoding=encoding) as f:
                f.write(body)
            return candidate
        except FileExistsError:
            if n > _MAX_COLLISION_SUFFIX:
                raise
            candidate = path.with_name(f"{path.stem}-{n}{path.suffix}")
            n += 1


__all__ = [
    "write_message_exclusive",
    "assert_message_valid",
    "BusMessageValidationError",
]
