"""What a critic said, as every surface shows it (critique-depth-by-mistake-level 4.1).

Findings come first and are never shortened. Where the other remarks are many,
the rest is shown on request. Nothing here decides anything: no caller may refuse
or hold an approval on what it reads.

otaman-core owns the state of a requirement critique; this only renders it. An
installed core may predate ``otaman_core.requirement_critique``, and then the
state is not known, which is never shown as a pass.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

#: The line after which plugin quotes the critic's whole reply.
REPLY_MARK = "reply as the critic returned it:"
#: Remarks shown before the rest is left for a request.
REMARKS_SHOWN = 8
_KNOWN_KEYS = {"verdict", "constitution_version", "findings", "remarks"}
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def clean(text: str) -> str:
    """A critic's text with nothing a terminal would obey."""
    return _CONTROL.sub("", str(text)).expandtabs(4)


def remarks_of(body: str) -> list[str]:
    """Every remark outside the findings rows, from the quoted reply.

    A reply in the asked-for shape gives its ``remarks``. Anything else is given
    whole, so that nothing the critic said is dropped.
    """
    _, mark, quoted = body.partition(f"{REPLY_MARK}\n")
    if not mark:
        return []
    lines = []
    for line in quoted.splitlines():
        if not line.startswith(">"):
            break
        lines.append(line[2:])
    reply = "\n".join(lines).strip()
    whole = [line for line in reply.splitlines() if line.strip()]
    fenced = re.fullmatch(r"```[a-z]*\n(.*)\n```", reply, re.S)
    try:
        import yaml

        data = yaml.safe_load(fenced.group(1) if fenced else reply)
    except Exception:  # noqa: BLE001 - not the asked-for shape
        return whole
    if isinstance(data, list) and all(isinstance(row, dict) for row in data):
        return []  # the findings rows alone
    if not isinstance(data, dict) or "findings" not in data or set(data) - _KNOWN_KEYS:
        return whole
    remarks = data.get("remarks") or []
    return [str(r) for r in (remarks if isinstance(remarks, list) else [remarks])]


def said(findings: list[Any], remarks: list[str], *, everything: bool, more: str) -> list[str]:
    """Findings (``fail``, ``comment``) first, then remarks and passing rows."""

    def row(finding: Any) -> str:
        note = f" — {clean(finding.note)}" if finding.note else ""
        return f"  item {finding.item}: {clean(finding.result)}{note}"

    first = sorted((f for f in findings if f.result != "pass"), key=lambda f: f.result != "fail")
    rest = [f"  remark: {clean(r)}" for r in remarks]
    rest += [row(f) for f in findings if f.result == "pass"]
    hidden = 0
    if not everything and len(rest) > REMARKS_SHOWN:
        hidden = len(rest) - REMARKS_SHOWN
        rest = rest[:REMARKS_SHOWN]
    lines = [row(f) for f in first] + rest
    if hidden:
        lines.append(f"  {hidden} more not shown: {more}")
    return lines


# -- the requirement critique -------------------------------------------------------


def _core() -> Any | None:
    try:
        from otaman_core import requirement_critique
    except ImportError:
        return None
    return requirement_critique


def state(root: Path, change_dir: Path) -> tuple[Any | None, str]:
    """``(core's CritiqueState, "")``, or ``(None, why it is not known)``."""
    core = _core()
    if core is None:
        return None, "this otaman-core cannot read it; update it"
    try:
        return core.requirement_critique_state(root, change_dir), ""
    except Exception as exc:  # noqa: BLE001 - shown, and never in the way of an approval
        return None, f"it could not be read ({type(exc).__name__}: {exc})"


def _cost(found: Any) -> str:
    if not found.sessions:
        return ""
    usd = "not known" if found.usd is None else f"{found.usd:.4f} USD"
    return f"  cost: {usd} ({found.sessions} session{'s' if found.sessions > 1 else ''})"


def requirement_lines(
    root: Path, change_dir: Path, *, everything: bool = False, found: tuple | None = None
) -> list[str]:
    """The critique of the change in *change_dir*, for a person about to decide."""
    from otaman_cli.spec_gate_surface import parse_critique

    current, why = found if found is not None else state(root, change_dir)
    head = "requirement critique:"
    if current is None:
        return [f"{head} not known — {clean(why)}"]
    asked = ", ".join(
        part
        for part in (
            f"level {current.level}" if current.level else "",
            current.model or "",
            f"pass {current.pass_index}" if current.pass_index else "",
        )
        if part
    )
    asked = f" ({asked})" if asked else ""
    if current.status == "running":
        return [line for line in (f"{head} running{asked}", _cost(current)) if line]
    if current.status != "result":
        reason = clean(current.reason or "no reason recorded")
        return [line for line in (f"{head} not-run — {reason}", _cost(current)) if line]

    earlier = " — of an earlier text, the documents have changed" if current.earlier_text else ""
    lines = [f"{head} {current.verdict}{asked}{earlier}"]
    lines += [line for line in (_cost(current),) if line]
    body = current.findings or ""
    findings = parse_critique(body).findings
    if findings:
        lines += said(
            findings,
            remarks_of(body),
            everything=everything,
            more="otaman spec status --remarks",
        )
    else:  # not in rows: all of it is what the critic found
        lines += [f"  {clean(line)}" for line in body.splitlines() if line.strip()]
    if current.reason:
        lines.append(f"  no newer one: {clean(current.reason)}")
    lines.append(f"  {current.not_looked_for}")
    return lines


def changes_with_a_record(root: Path) -> set[str]:
    """Changes a requirement critique has left something on, from one pass.

    Core's state reads the whole bus for each change, so `spec status` asks it only
    for these and for the changes awaiting approval.
    """
    core = _core()
    if core is None:
        return set()
    found: set[str] = set()
    try:
        from otaman_core import critic_session
        from otaman_core.frontmatter import parse

        from otaman_cli.bus_paths import _resolve_bus_paths

        found |= {
            c.change for c in critic_session.read_critic_costs(root) if c.kind == "requirement"
        }
        active, _ = _resolve_bus_paths(root)
        bus = active.parent
        for path in [*bus.glob("active/*critique*.md"), *bus.glob("archive/**/*critique*.md")]:
            front, _ = parse(path.read_text(encoding="utf-8"))
            if front.get("type") == core.RESULT_TYPE and front.get("change"):
                found.add(str(front["change"]))
    except Exception:  # noqa: BLE001 - the changes awaiting approval are still asked
        pass
    return found
