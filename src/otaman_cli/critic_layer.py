"""What became of the Stage-2 critic for one proposal, and why.

spec-proposal-constitutional-gate 1.8. The dispatcher is otaman-plugin's
``spec_critique_dispatch``; ``otaman propose`` calls it and this only reads what
it left on the bus, plus core's settings and session record. Nothing here writes
or starts anything.

A layer is ``ran``, ``not-run`` or ``unfinished``, never blank: a request whose
result has not arrived reads as not-run, and a session with no recorded outcome
as unfinished (critic-selection-policy, spec-proposal-gate).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from otaman_cli import critic_sessions

RAN = "ran"
NOT_RUN = "not-run"
UNFINISHED = "unfinished"

OFF = "critic sessions are not turned on for this program"
_TOO_OLD = "the installed otaman-plugin cannot start fresh sessions"
_NO_DISPATCHER = "the installed otaman-plugin cannot dispatch a critique"

#: The messages the dispatcher writes to `human` about critics it did not run.
_NOTICE_GLOBS = ("*critic-session-*.md", "*critique-not-run*.md")
_LEFT_OUT = re.compile(r"^Not run: (?P<who>[\w., -]+?)\. (?P<why>.+)$", re.M)
_FAILED = re.compile(r"^- (?P<who>[\w-]+): (?P<why>.+)$", re.M)
_PER_CRITIC = re.compile(r"^(?P<who>[\w-]+-agent): (?P<why>.+)$", re.M)
_WHOLE_REQUEST = re.compile(r"^request: \S+\n(?P<why>[^\n]+)$", re.M)
_LAYER = re.compile(
    r"^\s+(?:critic|cleared-peer): not-run(?: \((?P<who>[^)]*)\))?: (?P<why>.+)$", re.M
)


#: The dispatcher's cap on critique passes per proposal (design D2).
MAX_PASSES = 2


@dataclass(frozen=True)
class Notice:
    """One reason the dispatcher told `human`, about one critic or none."""

    critic: str
    reason: str
    #: The filed request it is about; "" for one about the whole chain.
    request: str = ""


@dataclass(frozen=True)
class Layer:
    state: str
    critic: str = ""
    reason: str = ""

    def render(self) -> str:
        who = f" ({self.critic})" if self.critic else ""
        return f"{self.state}{who}: {self.reason}"


@dataclass
class Evidence:
    """What one read of the program says, shared by every row of a listing."""

    on: bool = False
    off_reason: str = OFF
    max_sessions: int = 0
    plugin: str = ""  # why fresh sessions cannot be asked for, or ""
    requests: dict[str, list[tuple[str, dict[str, str]]]] = field(default_factory=dict)
    notices: dict[str, list[Notice]] = field(default_factory=dict)
    results: list[tuple[Any, str]] = field(default_factory=list)
    sessions: list[Any] = field(default_factory=list)


def plugin_problem() -> str:
    """Why the installed otaman-plugin cannot start a fresh critic, or ``""``."""
    try:
        from otaman_plugin import spec_critique_dispatch

        if not hasattr(spec_critique_dispatch, "dispatch_critique"):
            return _NO_DISPATCHER
    except ImportError:
        return _NO_DISPATCHER
    try:
        from otaman_plugin import critic_session_client  # noqa: F401
    except ImportError:
        return _TOO_OLD
    return ""


def settings(root: Path) -> tuple[bool, str, int]:
    """``(on, why off, max-sessions)`` from core, which owns the rule."""
    try:
        from otaman_core.critic_session import load_session_settings
    except ImportError:
        return False, "the installed otaman-core has no critic sessions", 0
    loaded = load_session_settings(root)
    if loaded.problems:
        return False, "; ".join(loaded.problems), 0
    return loaded.on, "" if loaded.on else OFF, loaded.max_sessions


def _messages(active_dir: Path, pattern: str) -> list[tuple[str, str]]:
    """Live and archived messages whose name matches, oldest name first."""
    found = [*active_dir.glob(pattern), *(active_dir.parent / "archive").glob(f"**/{pattern}")]
    texts = []
    for path in sorted(found, key=lambda p: p.name):
        try:
            texts.append((path.stem, path.read_text(encoding="utf-8")))
        except (OSError, UnicodeDecodeError):
            continue
    return texts


def _gate_record(text: str) -> dict[str, str]:
    match = re.search(r"^## Gate record\n\n(.*?)(?:\n\n|\Z)", text, re.M | re.S)
    if not match:
        return {}
    return dict(line.split(": ", 1) for line in match.group(1).splitlines() if ": " in line)


def _field(text: str, name: str) -> str:
    match = re.search(rf"^{name}:\s*(\S+)\s*$", text, re.M)
    return match.group(1).strip("'\"") if match else ""


def _noticed(text: str) -> list[tuple[str, str]]:
    """``(critic or "", reason)`` pairs from one notice to `human`."""
    found = [
        (who.strip(), m["why"]) for m in _LEFT_OUT.finditer(text) for who in m["who"].split(",")
    ]
    found += [(m["who"], m["why"]) for m in (*_FAILED.finditer(text), *_PER_CRITIC.finditer(text))]
    for m in _LAYER.finditer(text):
        found += [(who.strip(), m["why"]) for who in (m["who"] or "").split(",")]
    # The pass limit names no critic: a sentence under the request it is about.
    if not found and (whole := _WHOLE_REQUEST.search(text)):
        found.append(("", whole["why"]))
    return found


def gather(root: Path, active_dir: Path) -> Evidence:
    from otaman_cli.spec_gate_surface import read_result

    on, off_reason, max_sessions = settings(root)
    evidence = Evidence(on, off_reason, max_sessions, plugin_problem())
    evidence.sessions, _ = critic_sessions.read(root)
    for stem, text in _messages(active_dir, "*critique-request*.md"):
        record = _gate_record(text)
        if record.get("proposal") and record.get("critic"):
            evidence.requests.setdefault(record["proposal"], []).append((stem, record))
    for pattern in _NOTICE_GLOBS:
        for _stem, text in _messages(active_dir, pattern):
            if _field(text, "from") != "otaman" or not (proposal := _field(text, "proposal")):
                continue
            # The report of layers not run is about the request it was filed for.
            # The others are about the chain, unless they name a `request`.
            request = proposal if "not-run" in pattern else _field(text, "request")
            evidence.notices.setdefault(proposal, []).extend(
                Notice(critic, why, request) for critic, why in _noticed(text)
            )
    live = {path.stem for path in active_dir.glob("*critique*.md")}
    for stem, text in _messages(active_dir, "*critique*.md"):
        if _field(text, "x-cc") == "true" or not (result := read_result(text)):
            continue
        # An archived result counts only when it names its proposal: matched by
        # title, an old one would answer a new proposal of the same name.
        if stem in live or result[0].proposal:
            evidence.results.append(result)
    return evidence


def _chain(root: Path, stem: str) -> list[str]:
    """*stem* and what it revises; the last is the stem the proposal is known by."""
    try:
        from otaman_core.proposal_chain import RevisionError, request_chain
    except ImportError:
        return [stem]
    try:
        return request_chain(root, stem)
    except RevisionError:
        return [stem]


def _passes_used_up(evidence: Evidence, chain: list[str]) -> bool:
    """Whether the proposal of *chain* has had every pass, on any revision."""
    first = chain[-1]
    newest: dict[tuple[int, str], dict[str, str]] = {}
    for _name, record in sorted(
        entry for entries in evidence.requests.values() for entry in entries
    ):
        if record["proposal"] in chain or record.get("first") == first:
            if record.get("pass", "").isdigit():
                newest[int(record["pass"]), record["critic"]] = record
    last = max((number for number, _critic in newest), default=0)
    # A pass that never ran may be asked for again.
    return last >= MAX_PASSES and any(
        record.get("session-state") != "not-started"
        for (number, _critic), record in newest.items()
        if number == last
    )


def _bad_reference(root: Path, stem: str) -> str:
    try:
        from otaman_core.proposal_chain import RevisionError, request_chain
    except ImportError:
        return ""
    try:
        request_chain(root, stem)
    except RevisionError as exc:
        return f"`revises` cannot be followed: {exc}"
    return ""


def _nothing_requested(evidence: Evidence, root: Path, stem: str, stage1_failed: bool) -> str:
    if stage1_failed:
        return "Stage 1 did not pass"
    if _passes_used_up(evidence, _chain(root, stem)):
        return f"{MAX_PASSES} critique passes already requested; a third is refused"
    if not evidence.on:
        return f"{evidence.off_reason}; no critique was requested"
    if bad := _bad_reference(root, stem):
        return bad
    used = len(critic_sessions.of_proposal(evidence.sessions, root, stem))
    if evidence.max_sessions and used >= evidence.max_sessions:
        return (
            f"the limit of {evidence.max_sessions} sessions per proposal (max-sessions) is reached"
        )
    if evidence.plugin:
        return f"{evidence.plugin}; no critique was requested"
    return "no critique was requested"


def _asked(evidence: Evidence, record: dict[str, str], open_session: bool) -> Layer:
    """The layer of one request that has no result."""
    critic = record["critic"]
    if record.get("mode") != "fresh-session":
        why = "asked in a running session, no result yet"
        if not evidence.on:
            why += f" ({evidence.off_reason})"
        elif evidence.plugin:
            why += f" ({evidence.plugin})"
        return Layer(NOT_RUN, critic, why)
    state, why = record.get("session-state"), record.get("not-run", "")
    if state is None and open_session:
        return Layer(UNFINISHED, critic, "a session started and no outcome is recorded")
    if state is None:
        return Layer(NOT_RUN, critic, "requested from a fresh session, no result yet")
    if state == "unknown":
        return Layer(UNFINISHED, critic, why or "nobody knows whether the session ran")
    if state == "completed":
        return Layer(NOT_RUN, critic, "the session completed, but its result is not on the bus")
    return Layer(NOT_RUN, critic, why or state)


def layers(
    evidence: Evidence, root: Path, stem: str, critiques: list[Any], *, stage1_failed: bool = False
) -> tuple[list[Layer], bool]:
    """``(layers, whether anything was requested or reported)``.

    *critiques* are the results already matched to this proposal. Every critic with
    one is ``ran``; the layers returned here are the others.
    """
    newest: dict[str, dict[str, str]] = {}
    for _name, record in evidence.requests.get(stem, []):
        newest[record["critic"]] = record
    answered = {c.critic: c.pass_index for c in critiques if c.ran}
    mine = critic_sessions.of_proposal(evidence.sessions, root, stem)

    found: list[Layer] = []
    for critic, record in newest.items():
        number = int(record["pass"]) if record.get("pass", "").isdigit() else 0
        if critic in answered and answered[critic] >= number:
            continue
        still_open = any(
            s.critic == critic and s.pass_index == number and s.outcome is None for s in mine
        )
        found.append(_asked(evidence, record, still_open))

    chain = _chain(root, stem)
    filed = [*evidence.notices.get(stem, [])]
    if chain[-1] != stem:
        filed += evidence.notices.get(chain[-1], [])
    own = [n for n in filed if n.request == stem]
    shared = [n for n in filed if not n.request]
    # A revision that got no pass was refused for that, whatever befell the others.
    if not newest and not answered and _passes_used_up(evidence, chain):
        shared = []

    named = {*newest, *answered}
    notices = [*shared, *own]
    for notice in (*own, *shared):
        if notice.critic and notice.critic not in named:
            named.add(notice.critic)
            found.append(Layer(NOT_RUN, notice.critic, notice.reason))
    # A session core records that no request or notice accounts for.
    elsewhere = {
        (record["critic"], record.get("pass", ""))
        for entries in evidence.requests.values()
        for _name, record in entries
        if record["proposal"] != stem
    }
    for one in mine:
        accounted = (one.critic, str(one.pass_index)) in elsewhere
        if one.outcome is None and one.critic not in named and not accounted:
            named.add(one.critic)
            found.append(Layer(UNFINISHED, one.critic, "no outcome is recorded"))

    seen = bool(found or answered or notices)
    if not found and not answered:
        why = notices[-1].reason if notices else ""
        found.append(
            Layer(NOT_RUN, "", why or _nothing_requested(evidence, root, stem, stage1_failed))
        )
    found.sort(key=lambda layer: layer.state != UNFINISHED)
    return found, seen


def short(found: list[Layer], limit: int = 60) -> str:
    """The row's form: the first layer's state and reason, and how many more."""
    if not found:
        return ""
    first = found[0]
    reason = " ".join(first.reason.split())
    if len(reason) > limit:
        reason = reason[: limit - 1].rstrip() + "…"
    more = f" (+{len(found) - 1} more)" if len(found) > 1 else ""
    return f"critic {first.state}: {reason}{more}"
