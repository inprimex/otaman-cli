"""How a test iteration reports a privileged-action gap — test-environment-provisioning 3.x.

ONE home, because iteration 1 grew three ad-hoc shapes for the same situation and
design D4 rules that a fourth must not appear.

D4's ruling, and the reasoning is worth keeping next to the code:

  When a test iteration cannot proceed without a privileged action, the correct
  behaviour is to STATE THE GAP AND STOP — naming the port or package that was not
  declared — not to ask a human, and not to skip the check and continue.

  Stating beats ASKING: a session blocked on an unanswered prompt is alive, still
  claims to be working, cannot time out, and cannot be reached by a bus message.
  Three such halts cost about eleven hours of fleet delivery on 2026-09-25.

  Stating beats SKIPPING: a skipped check that reports success is the
  no-silent-success failure this fleet keeps paying for.

So: never prompts (there is no `input()` here and no TTY branch to grow one), and
never returns a success code.

The declaration is core's — `test-environment:` in platform.yaml, whose field
names come from `otaman_core.test_environment`'s constants rather than being
spelled again here. The schema says so explicitly: "Deploy's provisioning pass
reads those constants rather than spelling the names (seam 4.1)". Same rule for
this consumer.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from typing import Any

__all__ = [
    "EXIT_PROVISIONING_GAP",
    "Gap",
    "NotRun",
    "gap_for_package",
    "gap_for_port",
    "not_run",
    "report_gap",
    "undeclared_kinds",
]

#: Distinct from 1 (a test failed) and 2 (a usage error): an iteration that stopped
#: because the ENVIRONMENT was not provisioned has neither failed nor been
#: misinvoked, and a caller that cannot tell those apart retries the wrong one.
EXIT_PROVISIONING_GAP = 4


@dataclass(frozen=True)
class Gap:
    """A privileged action an iteration would have had to perform."""

    kind: str
    """`port` or `package`."""

    value: str
    """The port number or package name, as the operator would type it."""

    declaration: str
    """The exact key path that should carry it, e.g. `test-environment.ports`."""

    note: str = ""


@dataclass(frozen=True)
class NotRun:
    """A check that could not run for want of provisioning (task 3.2).

    A separate type from a pass or a failure on purpose: a boolean cannot carry
    "could not look", and every surface that reduced this to False counted it as a
    failure while every surface that reduced it to True counted it as a pass.
    """

    check: str
    reason: str

    def __bool__(self) -> bool:
        """Never truthy.

        `if not_run_result:` must not read as success. It is also not a failure —
        callers that need that distinction read `.reason` — but of the two possible
        accidents, counting a not-run as passed is the one no-silent-success names.
        """
        return False


def not_run(check: str, reason: str) -> NotRun:
    """A not-run verdict, with the reason it could not run. Never counted as a pass."""
    return NotRun(check=check, reason=reason)


def _fields() -> tuple[str, str, str]:
    """(block key, ports field, packages field) from core — never spelled here."""
    from otaman_core.test_environment import PACKAGES_FIELD, PORTS_FIELD, TEST_ENVIRONMENT_KEY

    return TEST_ENVIRONMENT_KEY, PORTS_FIELD, PACKAGES_FIELD


def _environment(config: Any):
    from otaman_core.test_environment import parse_test_environment

    return parse_test_environment(config or {})


def gap_for_port(port: int, config: Any) -> Gap | None:
    """A gap when *port* is not declared, else None.

    Absence of the whole block is a gap too, not a pass: `declares_nothing` is the
    honest state, and a program that declares nothing has not declared this port.
    """
    key, ports_field, _ = _fields()
    env = _environment(config)
    if port in env.ports:
        return None
    return Gap(
        kind="port",
        value=str(port),
        declaration=f"{key}.{ports_field}",
        note=(
            "nothing opens a port that is not declared"
            if not env.declares_nothing
            else f"this program declares no {key} block at all"
        ),
    )


def gap_for_package(package: str, config: Any) -> Gap | None:
    """A gap when *package* is not declared, else None."""
    key, _, packages_field = _fields()
    env = _environment(config)
    if package in env.packages:
        return None
    return Gap(
        kind="package",
        value=package,
        declaration=f"{key}.{packages_field}",
        note=(
            "a package acquired silently is indistinguishable afterwards from one "
            "the product required (design D3)"
            if not env.declares_nothing
            else f"this program declares no {key} block at all"
        ),
    )


def report_gap(gap: Gap, *, stream=None) -> int:
    """State the gap and return a non-zero code. Never prompts.

    Returns rather than exits so a caller can report several gaps before stopping —
    an iteration short three packages should say all three, not surface them one
    run at a time.
    """
    out = stream if stream is not None else sys.stderr
    print("\nPROVISIONING GAP — this iteration cannot proceed.", file=out)
    print(f"  missing {gap.kind}: {gap.value}", file=out)
    print(f"  declare it in: platform.yaml -> {gap.declaration}", file=out)
    if gap.note:
        print(f"  why: {gap.note}", file=out)
    print(
        "\n  NOT performing a privileged action, and NOT skipping the check.\n"
        "  Declare it, re-run provisioning (`tenant-init.sh`), then re-run this.",
        file=out,
    )
    return EXIT_PROVISIONING_GAP


def undeclared_kinds() -> tuple[str, ...]:
    """The gap kinds this helper can report. `port` and `package` — see UNCOVERED."""
    return ("port", "package")


# --------------------------------------------------------------------------- 3.3


@dataclass(frozen=True)
class Uncovered:
    what: str
    why: str
    anchor: str
    """A string that must still appear in this module, so the entry cannot rot."""


#: Privileged-action instances this report does NOT cover, each with a reason
#: (task 3.3). Mandatory: a gap reporter that names only what it catches invites
#: the reader to assume the rest is caught.
UNCOVERED: tuple[Uncovered, ...] = (
    Uncovered(
        what="a privileged action reached through a shelled-out script",
        why=(
            "`tenant-init.sh`, `ce-bootstrap.sh` and `human-enroll.sh` are "
            "sudo-pinned and run as subprocesses. Whatever they escalate happens "
            "inside a process this helper never enters, so an undeclared port they "
            "open is invisible here. Naming the gap is the script's job on its own "
            "side; this reporter covers only actions the Python path would take."
        ),
        anchor="shelled-out script",
    ),
    Uncovered(
        what="an action a harness refuses before the code is reached",
        why=(
            "A CI runner or container that denies CAP_NET_BIND_SERVICE fails the "
            "bind before any cli code runs, so there is nothing to report from. "
            "The operator sees the harness's error, not a gap report — which is "
            "correct, but it means a clean run of this reporter is not evidence "
            "that no privileged action was needed."
        ),
        anchor="harness refuses",
    ),
    Uncovered(
        what="a package present but at the wrong version",
        why=(
            "The declaration lists package NAMES; `packages` carries no version "
            "constraint, so a declared package satisfies the check whatever "
            "version is installed. Iteration 1's `nodejs v20.19.2` was recorded by "
            "version precisely because the version mattered, and this helper "
            "cannot see it."
        ),
        anchor="wrong version",
    ),
    Uncovered(
        what="a port held by another listener rather than undeclared",
        why=(
            "A DECLARED port that is already bound is deploy's case (task 2.2, "
            "which refuses by name and identifies the holder without stopping it). "
            "This helper answers 'was it declared', not 'is it free' — the two "
            "failures need different remedies and conflating them would send the "
            "operator to edit a declaration that is already correct."
        ),
        anchor="held by another listener",
    ),
)
