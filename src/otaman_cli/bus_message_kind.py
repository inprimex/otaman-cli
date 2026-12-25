"""A bus message's TYPE comes from its frontmatter, never from its filename.

ONE predicate, because this is the third instance of one defect class this month
and every instance was a separate reader deciding for itself.

A stem is built from the SUBJECT, so a message *about* a type carries that type's
name in its filename. `glob("*<type>*.md")` therefore matches both the thing and
every message discussing the thing, and nothing downstream can tell them apart.

Measured instances (core-agent, 20261225T120454, and their own 12-10 notes):

- `otaman check`'s awaiting-approval section globbed `*spec-approval-pending*`
  and filtered only on `from`, so THREE ordinary `type: info` messages to
  cli-agent — whose subjects discussed a spec-approval-pending item for core #53
  — were counted as core-agent's open proposals. cli #331 then made that
  permanent: they carry no SCR back-link, because they are not proposals, so the
  "no link found stays awaiting" rule pinned them to the human's review queue
  forever. They cannot even be acked away: they are addressed to cli-agent, not
  human. Wrong-but-churning became wrong-and-permanent.
- The SCR corpus counted by glob gave 172 files; by frontmatter type, 139. The 33
  extra were `spec-change-approved` broadcasts quoting the request title.

So: glob to NARROW the file set — that part is a legitimate optimisation, and
reading 7,000 files on a render path is what it avoids — then let the frontmatter
DECIDE.
"""

from __future__ import annotations

__all__ = ["declared_type", "is_declared_type"]


def declared_type(text: str | None) -> str | None:
    """The `type:` a message's frontmatter declares, or None when it declares none.

    Deliberately not a YAML parse: callers hold the raw text, several are on a
    render path over thousands of files, and a malformed body must not make the
    type unreadable. Only the leading frontmatter block is inspected — a `type:`
    line quoted in a body is not a declaration.
    """
    if not text:
        return None
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    for line in lines[1:]:
        stripped = line.strip()
        if stripped == "---":
            break
        if stripped.startswith("type:"):
            return stripped.split(":", 1)[1].strip().strip("'\"") or None
    return None


def is_declared_type(text: str | None, expected: str) -> bool:
    """Whether *text* is a message whose frontmatter declares *expected*.

    False for a message that merely mentions the type — which is the whole point.
    """
    return declared_type(text) == expected
