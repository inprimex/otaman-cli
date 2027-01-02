"""spec-proposal-constitutional-gate 1.3 — the gate's output, where reviewers look.

Stage 1 is core's deterministic lint (`otaman_core.spec_gate.lint_proposal`, core
#48): a 0-100 score, its tier, and findings. Stage 2 is plugin's critic session,
which emits a `spec-proposal-critique-result` bus message (plugin's
`spec_critique_dispatch`). This renders both — on the console proposal row (D5) and
in `otaman spec status` — and nothing here decides anything.

**D1, comment-never-block, is the load-bearing constraint.** A failing proposal is
visibly failing in the queue and still reaches the human; approval stays their
decision. So every function here returns a rendering, never a verdict a caller could
branch on to refuse something, and `otaman spec status` exits the same code whatever
the score. A surface that let a caller block on a score would reintroduce the veto the
ruling exists to forbid.

Three findings from building it, each of which shapes the code:

**Nothing calls `lint_proposal` today.** Core ships it (1.1, ticked) and no caller
exists in any repo, so no score is persisted anywhere. D6 forbids a parallel state
store, so the score is COMPUTED from the proposal on the surface's own terms — which
is also why `score_for` takes an already-parsed mapping rather than reading a file:
the console derives at ingest, not on the render path.

**No critique-result message exists on this fleet yet.** So "not critiqued" has to be
a rendering rather than an absence — a blank where a verdict goes is indistinguishable
from a pass.

**`spec-proposal-critique-result` is NOT in core's `VALID_TYPES`.** Plugin flagged the
registry gap and documented that `otaman send` warns and delivers anyway. This matches
on the type string regardless, because that is what plugin emits and what the delta
names; if the type is later registered, nothing here changes.
"""

from __future__ import annotations

import dataclasses
import inspect
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from otaman_cli import critique_view

#: The message type plugin's critic emits. Kept as a literal rather than imported
#: from otaman_plugin: this surface must render a critique that is already ON the bus
#: even where the plugin package is not installed, and a hard import would make the
#: console's queue row depend on a sibling it does not otherwise need.
CRITIQUE_RESULT_TYPE = "spec-proposal-critique-result"

#: Plugin's `derive_verdict` vocabulary. `has-comments` is the D1 shape made literal:
#: the common outcome is neither pass nor block.
VERDICTS = ("pass", "fail", "has-comments")

#: Several verdicts on one proposal are read worst first, so a pass cannot hide a fail.
_SEVERITY = {"fail": 0, "has-comments": 1, "pass": 2}

#: Rendered where no critique has run. Distinct from a pass, and from a blank.
NOT_CRITIQUED = "not critiqued"

#: Rendered where the score could not be computed — an old bundle, or a proposal
#: whose fields the lint cannot read. Never a zero: a zero is a real, terrible score
#: and "we could not score it" is not a score at all.
NOT_SCORED = "not scored"

#: Why a proposal written before the seven-section template cannot be scored. A
#: DATING fact, not a verdict: the row stays unannotated for it (`row_suffix`), while
#: the fuller renderings, which have room to explain, still say it.
PREDATES_TEMPLATE = "predates the decision-grade SCR template — no sections to score"

_FINDING_ITEM = re.compile(r"^\s*-\s*item:\s*(?P<item>\d+)\s*$")
_FINDING_RESULT = re.compile(r"^\s*result:\s*(?P<result>\S+)\s*$")
_FINDING_NOTE = re.compile(r"^\s*note:\s*(?P<note>.*)$")


@dataclass(frozen=True)
class CritiqueFinding:
    """One rubric item from the critic, mirroring plugin's emitted shape."""

    item: int
    result: str
    note: str = ""


@dataclass
class Critique:
    """A parsed `spec-proposal-critique-result`, or the absence of one."""

    verdict: str = ""
    critic: str = ""
    constitution_version: str = ""
    pass_index: int = 0
    findings: list[CritiqueFinding] = field(default_factory=list)
    #: The SCR stem the result answers, when the emitter names it.
    proposal: str = ""
    #: The runner's session id; "" when a running agent gave the critique.
    session: str = ""
    #: What the critic said outside the findings rows.
    remarks: list[str] = field(default_factory=list)

    @property
    def ran(self) -> bool:
        return bool(self.verdict)

    @property
    def label(self) -> str:
        return self.verdict if self.ran else NOT_CRITIQUED


def _core() -> Any | None:
    """core's spec_gate module, or None on a bundle that predates it."""
    try:
        from otaman_core import spec_gate
    except Exception:  # noqa: BLE001 - absent → not-scored, never a zero
        return None
    needed = ("lint_proposal", "score_tier")
    return spec_gate if all(hasattr(spec_gate, n) for n in needed) else None


@dataclass
class Score:
    """Stage 1's visible output (D5), or why there is none."""

    value: int | None = None
    tier: str = ""
    findings: tuple[tuple[str, str, str], ...] = ()
    error: str = ""

    @property
    def scored(self) -> bool:
        return self.value is not None

    @property
    def predates(self) -> bool:
        """This proposal was written before the rubric existed (not a low score)."""
        return self.error == PREDATES_TEMPLATE

    @property
    def label(self) -> str:
        if not self.scored:
            return NOT_SCORED
        return f"{self.value}/100 {self.tier}"


def score_for(
    proposal: dict[str, Any],
    *,
    platform_repos: list[str] | tuple[str, ...],
    required_fields: tuple[str, ...] | None = None,
    program_root: Path | None = None,
) -> Score:
    """Stage 1's score for an already-parsed *proposal* mapping.

    Delegates to core's `lint_proposal` — the single home for the rule. Takes a
    mapping rather than a path because the console derives at ingest (crs D1: the
    render path does no IO), and because a surface that re-read the file per row
    would be the thing the no-render-path-IO guard forbids.

    *required_fields* narrows core's default set; `score_for_scr` is where the one
    narrowing this surface makes is decided and explained.
    """
    core = _core()
    if core is None:
        return Score(error="otaman-core does not carry the stage-1 lint (JTBD-57 1.1)")
    extra = {} if required_fields is None else {"required_fields": required_fields}
    # Where core resolves cited ids. Without it core looks around the working
    # directory, which is not the program when the console is opened from home.
    if (
        program_root is not None
        and "program_root" in inspect.signature(core.lint_proposal).parameters
    ):
        extra["program_root"] = program_root
    try:
        result = core.lint_proposal(proposal, platform_repos=platform_repos, **extra)
    except Exception as exc:  # noqa: BLE001 - an unlintable proposal is not a zero
        return Score(error=f"could not lint: {type(exc).__name__}")
    findings = tuple(
        (str(getattr(f, "code", "")), str(getattr(f, "level", "")), str(getattr(f, "message", "")))
        for f in getattr(result, "findings", ())
    )
    return Score(value=int(result.score), tier=str(result.tier), findings=findings)


#: The YAML block a bus message starts with, and the blank lines after it.
_FRONTMATTER = re.compile(r"\A---\r?\n.*?\r?\n---[ \t]*(?:\r?\n)+", re.S)


def message_body(text: str) -> str:
    """*text* without its frontmatter: what the proposer wrote, and what is scored.

    Scoring the whole file read the message's own ``id:`` as a citation to another
    message, so every proposal lost points once it was filed.
    """
    return _FRONTMATTER.sub("", text, count=1)


def score_for_scr(
    body: str,
    *,
    subject: str = "",
    platform_repos: list[str] | tuple[str, ...],
    openspec: dict[str, Any] | None = None,
    program_root: Path | None = None,
) -> Score:
    """Stage 1's score for a real SCR BODY, via core's own extractor (core #106).

    The score arm of this surface was empty until now for a concrete reason: scoring
    a real SCR needs a mapping from the seven decision-grade sections to lint fields,
    and hand-rolling that in cli would have been a second extractor beside core's
    rule. `proposal_from_scr` (spec-agent ruling A, core #106) is that single home,
    so this is a two-call wrapper and nothing more.

    **`outcome` is required only when an `.openspec.yaml` is supplied.** The outcome
    id is assigned by spec-agent at AUTHORING; a proposer filing an SCR cannot know
    it, and `.openspec.yaml` does not exist yet. Measured on a complete, honest SCR:
    75/100 `strong` with the field required, 100/100 `excellent` without — a
    permanent error finding on every proposal ever filed, for a field nobody could
    have supplied. That is the same reasoning core applied when it dropped
    `artifacts` from the required set ("there are no artifacts at SCR time"), applied
    to the one field whose answer arrives one stage later.
    """
    body = message_body(body)
    core = _core()
    if core is None:
        return Score(error="otaman-core does not carry the stage-1 lint (JTBD-57 1.1)")
    if not hasattr(core, "proposal_from_scr"):
        return Score(error="otaman-core does not carry the SCR extractor (JTBD-57, core #106)")
    try:
        mapping = core.proposal_from_scr(body, openspec, subject=subject or None)
    except Exception as exc:  # noqa: BLE001 - an unparseable SCR is not a zero
        return Score(error=f"could not read the proposal: {type(exc).__name__}")
    # The lint's check 3 scans `proposal["body"]` for pasted credentials
    # (gitleaks-lite, 1.1's "gitleaks on body"). core's extractor did not set `body`,
    # so the check was inert for every SCR it could ever have run on; core #110 sets
    # it now, which makes this `setdefault` a no-op against a current bundle and the
    # whole reason it is `setdefault` rather than an assignment. It stays as the one
    # line that keeps the scan live on a core that predates #110 — cli pins no core
    # version, so "the bundle is older" is a real state, not a hypothetical.
    mapping.setdefault("body", body)
    # A proposal with NOT ONE decision-grade section is not a 0 — it is a document
    # written before the rubric existed. Measured on this bus: 19 pending approval
    # items resolve to SCRs filed 2026-09-11, all seven sections absent because the
    # template did not exist yet, every one scoring 0/100 `failing`. A red badge on
    # 19 legitimate items is how a reviewer learns to ignore the number. A NEW SCR
    # cannot reach this state — `otaman propose` refuses to file one with unfilled
    # sections — so an empty section set dates the document rather than judging it.
    # core-agent audited this seam from the other side (core #170, 20261226T002519)
    # and was right that `or ()` is defensive in the direction that HIDES the loss.
    # Measured 2026-12-26 by deleting the export: a pre-rubric SCR went from
    # `PREDATES_TEMPLATE` (correctly exempt) to a hard **0**, reviving the exact
    # regression the comment above exists to prevent — 19 legitimate items in red,
    # which is how a reviewer learns to ignore the number. A modern SCR still
    # scored 75, so the loss is confined to the exemption, which is also why it
    # would go unnoticed: the rows that still score look right.
    #
    # So the absent EXPORT and an empty SECTION SET are different facts and must
    # not share a branch. No-silent-success: a check that could not run reports
    # that it could not run, rather than returning the answer it would have given
    # if everything were fine.
    sections = tuple(getattr(core, "SECTION_KEYS", ()) or ())
    if sections and not any(str(mapping.get(key) or "").strip() for key in sections):
        return Score(error=PREDATES_TEMPLATE)
    section_keys_missing = not sections
    required = None
    if openspec is None:
        required = tuple(
            field_name
            for field_name in getattr(core, "DEFAULT_REQUIRED_FIELDS", ())
            if field_name != "outcome"
        )
    scored = score_for(
        mapping,
        platform_repos=platform_repos,
        required_fields=required,
        program_root=program_root,
    )
    if not section_keys_missing:
        return scored
    # The SCORE does not depend on SECTION_KEYS — `lint_proposal` scores a filled
    # SCR correctly without it, measured at 75/100 with the export deleted. Only
    # the PREDATES-TEMPLATE exemption does. So keep the score and REPORT the arm
    # that could not run, rather than returning a false 0 (what the bare `or ()`
    # did) or discarding a correct score (what my first fix did).
    return dataclasses.replace(
        scored,
        findings=(
            *scored.findings,
            (
                "section-keys-unavailable",
                "warn",
                "this otaman-core exports no SECTION_KEYS, so a pre-template "
                "proposal cannot be told apart from an unfilled one",
            ),
        ),
    )


def parse_critique(body: str) -> Critique:
    """Parse plugin's emitted critique body.

    The format is plugin's `build_critique_result`: `verdict:`, `critic:`,
    `constitution_version:`, `pass_index:`, then a `findings:` list of
    item/result/note. Values are repr-quoted by the emitter, so quotes are stripped.

    Tolerant by design: a body that does not parse yields a Critique that did NOT run
    rather than a half-populated one, because a verdict is the thing a reviewer acts
    on and a guessed verdict is worse than an absent one.
    """
    critique = Critique()
    if not body:
        return critique
    item: int | None = None
    result = ""
    note = ""

    def _flush() -> None:
        nonlocal item, result, note
        if item is not None:
            critique.findings.append(CritiqueFinding(item=item, result=result, note=note))
        item, result, note = None, "", ""

    def _unquote(raw: str) -> str:
        text = raw.strip()
        if len(text) >= 2 and text[0] == text[-1] and text[0] in "'\"":
            return text[1:-1]
        return text

    for line in body.splitlines():
        m = _FINDING_ITEM.match(line)
        if m:
            _flush()
            item = int(m.group("item"))
            continue
        if item is not None:
            m = _FINDING_RESULT.match(line)
            if m:
                result = m.group("result")
                continue
            m = _FINDING_NOTE.match(line)
            if m:
                note = _unquote(m.group("note"))
                continue
        stripped = line.strip()
        if line.startswith("session:"):
            value = _unquote(line[len("session:") :])
            critique.session = "" if value.startswith("none") else value
        elif line.startswith("proposal:"):
            critique.proposal = _unquote(line[len("proposal:") :])
        elif stripped.startswith("verdict:"):
            value = _unquote(stripped[len("verdict:") :])
            # Only a vocabulary verdict is honored: a body carrying `verdict: looks
            # fine to me` must not reach a reviewer as though the critic ruled.
            if value in VERDICTS:
                critique.verdict = value
        elif stripped.startswith("critic:"):
            critique.critic = _unquote(stripped[len("critic:") :])
        elif stripped.startswith("constitution_version:"):
            critique.constitution_version = _unquote(stripped[len("constitution_version:") :])
        elif stripped.startswith("pass_index:"):
            try:
                critique.pass_index = int(_unquote(stripped[len("pass_index:") :]))
            except ValueError:
                critique.pass_index = 0
    _flush()
    critique.remarks = critique_view.remarks_of(body)
    return critique


def latest_critique(messages: list[Any]) -> Critique:
    """The critique for one change: the HIGHEST pass index wins.

    Two passes are allowed (plugin's MAX_PASSES), and pass 2 exists precisely because
    pass 1's verdict was not the final word. Showing the first would show the stale
    one; showing "two verdicts" would make a reviewer pick.
    """
    best = Critique()
    for message in messages:
        if str(getattr(message, "msg_type", "")) != CRITIQUE_RESULT_TYPE:
            continue
        parsed = parse_critique(str(getattr(message, "body", "")))
        if parsed.ran and parsed.pass_index >= best.pass_index:
            best = parsed
    return best


def combine(critiques: list[Critique]) -> list[Critique]:
    """Each critic's latest verdict, worst first.

    A later pass supersedes the SAME critic's earlier one. It does not supersede
    another critic's: several may be asked about one proposal.
    """
    latest: dict[str, Critique] = {}
    for critique in critiques:
        if not critique.ran:
            continue
        held = latest.get(critique.critic)
        if held is None or critique.pass_index >= held.pass_index:
            latest[critique.critic] = critique
    return sorted(latest.values(), key=lambda c: (_SEVERITY[c.verdict], c.critic))


def critiques_for(critiques: list[Critique], *, stem: str, subject: str) -> list[Critique]:
    """The results that answer one proposal, worst first.

    A result naming its proposal is matched on that alone. One that does not is
    matched on the title appearing in the proposal's subject, the longest title
    only, because one title can be a substring of another.
    """
    named = [c for c, _title in critiques if c.proposal and c.proposal == stem]
    titled = [(c, t) for c, t in critiques if not c.proposal and t and t in subject]
    longest = max((len(t) for _c, t in titled), default=0)
    return combine(named + [c for c, t in titled if len(t) == longest])


_RESULT_SUBJECT = re.compile(r"^##\s*Subject:\s*Critique:\s*(?P<title>.+?)\s+—\s", re.M)


def read_result(text: str) -> tuple[Critique, str] | None:
    """``(critique, title)`` for a critique-result message, else None."""
    from otaman_cli import bus_message_kind

    if not bus_message_kind.is_declared_type(text, CRITIQUE_RESULT_TYPE):
        return None
    parsed = parse_critique(text)
    if not parsed.ran:
        return None
    match = _RESULT_SUBJECT.search(text)
    return parsed, match.group("title").strip() if match else ""


def record_for(scr: Path, *, active_dir: Path, root: Path, everything: bool = False) -> list[str]:
    """The gate record shown where a person opens a proposal to decide."""
    from otaman_cli.platform_config import declared_repo_names

    try:
        body = scr.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return [f"stage 1: {NOT_SCORED} — proposal unreadable ({type(exc).__name__})"]
    subject = next(
        (ln.split(":", 1)[1].strip() for ln in body.splitlines() if ln.startswith("## Subject:")),
        "",
    )
    score = score_for_scr(
        body, subject=subject, platform_repos=declared_repo_names(root), program_root=root
    )
    from otaman_cli import critic_layer, critic_sessions, sensitivity_class

    evidence = critic_layer.gather(root, active_dir)
    critiques = critiques_for(evidence.results, stem=scr.stem, subject=subject)
    layers, _ = critic_layer.layers(
        evidence, root, scr.stem, critiques, stage1_failed=stage1_failed(score)
    )
    sessions, problem = critic_sessions.read(root)
    shown = (
        [f"critic sessions: not known — {problem}"]
        if problem
        else critic_sessions.lines(critic_sessions.of_proposal(sessions, root, scr.stem))
    )
    marked = sensitivity_class.label(root, scr.stem)
    record = render_lines(score, critiques, layers, everything=everything, stem=scr.stem)
    return ([marked] if marked else []) + record + shown


def stage1_failed(score: Score) -> bool:
    return any(level == "error" for _, level, _ in score.findings)


def row_suffix(score: Score, critique: Critique, layer: str = "", sensitivity: str = "") -> str:
    """The console proposal row's gate annotation (D5).

    Appended, never substituted: the row's existing text identifies WHICH proposal,
    and a reviewer who cannot tell the items apart cannot triage them by number
    either. Empty only when there is genuinely nothing to say — no score AND no
    critique AND no reason — so a healthy row does not grow a column of "unknown".
    """
    parts: list[str] = [sensitivity] if sensitivity else []
    if score.scored:
        parts.append(f"gate {score.label}")
    elif score.error and not score.predates:
        # A pre-template proposal is NOT annotated: 9 of the 19 approval items on this
        # fleet resolve to SCRs filed before the sections existed, and `gate not
        # scored` on each is the column of "unknown" this function exists to avoid —
        # nobody can make a 2026-09-11 proposal decision-grade retroactively.
        parts.append(f"gate {NOT_SCORED}")
    if critique.ran:
        parts.append(f"critique {critique.verdict}")
    if layer:
        parts.append(layer)
    if not parts:
        return ""
    return "  [" + " · ".join(parts) + "]"


def render_lines(
    score: Score,
    critique: Critique | list[Critique],
    layers: list[Any] | None = None,
    *,
    everything: bool = False,
    stem: str = "",
) -> list[str]:
    """The full gate record for `otaman spec status` and the detail view.

    COMMENT, never block (D1): a `fail` verdict and a 12/100 score render as
    information, with no refusal and no exit-code consequence. The line saying so is
    deliberate — a reviewer seeing `fail` needs to know the gate is not holding the
    proposal, or they will wait for an approval that nothing is blocking.
    """
    lines: list[str] = []
    if score.scored:
        lines.append(f"stage 1: {score.label}")
        for code, level, message in score.findings:
            lines.append(f"  {level}: {message} [{code}]")
    else:
        lines.append(f"stage 1: {NOT_SCORED}" + (f" — {score.error}" if score.error else ""))
    ran = [c for c in (critique if isinstance(critique, list) else [critique]) if c.ran]
    if len(ran) > 1:
        lines.append(f"stage 2: {ran[0].verdict} — worst of {len(ran)} verdicts")
    for one in ran:
        where = f" by {one.critic}" if one.critic else ""
        which = f", pass {one.pass_index}" if one.pass_index else ""
        version = f", constitution {one.constitution_version}" if one.constitution_version else ""
        fresh = "fresh session" if one.session else "a running agent, not a fresh critic"
        lines.append(f"stage 2: {one.verdict}{where}{which}{version} ({fresh})")
        lines += critique_view.said(
            one.findings,
            one.remarks,
            everything=everything,
            more=f"otaman approve show {stem or '<id>'} --remarks",
        )
    if layers:
        lines += [f"stage 2: {layer.render()}" for layer in layers]
    elif not ran:
        lines.append(f"stage 2: {NOT_CRITIQUED}")
    if score.scored or ran:
        lines.append("the gate comments; it does not block — approval stays with the human")
    return lines


__all__ = [
    "CRITIQUE_RESULT_TYPE",
    "NOT_CRITIQUED",
    "NOT_SCORED",
    "VERDICTS",
    "combine",
    "critiques_for",
    "read_result",
    "record_for",
    "Critique",
    "CritiqueFinding",
    "Score",
    "latest_critique",
    "parse_critique",
    "render_lines",
    "row_suffix",
    "score_for",
]
