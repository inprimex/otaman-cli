"""argparse subcommand wiring for `otaman onboard`."""

from __future__ import annotations

import argparse
import sys

from otaman_core.argparse_flags import unknown_argparse_flags

from otaman_cli.onboard.doctor import cmd_doctor
from otaman_cli.onboard.users import cmd_add_user, cmd_list_users, cmd_whoami

#: The release this spelling stops being accepted in. Named in the notice because
#: design D4 requires it: a deprecation with no date is a deprecation nobody acts
#: on, and this one had stood with "the next release cycle following
#: cli-init-smart-entry-point ship" — true, undated, and in a docstring the
#: operator never sees.
PROGRAM_INIT_REMOVAL_RELEASE = "0.6.0"


def _cmd_program_init(args: argparse.Namespace) -> int:
    """REMOVED: `otaman onboard program-init` no longer creates a program.

    program-creation-one-door 2.3 / design D4. It refuses, names the replacement
    and the removal release, and writes nothing — following `otaman set-agent`,
    which is this repo's precedent for a deprecated verb that had to stop acting
    rather than merely warn.

    Why it stops ACTING and not just warns: pcod exists because several spellings
    could each create a program, and one of them wrote a platform.yaml to an org
    root. A spelling that still creates is still a spelling, so a notice alone
    leaves the count where it was (task 2.4 cannot pass without this, whatever
    2.1 does). `otaman init` handles every starting state this wizard did —
    empty dir, sibling repos, an existing platform.yaml — via smart routing, and
    `otaman program add` is the same path under the discoverable name.

    Exits 2: a caller scripted against this must fail loudly, not silently create
    nothing and report success.
    """
    print(
        f"\n'otaman onboard program-init' has been REMOVED (otaman "
        f"{PROGRAM_INIT_REMOVAL_RELEASE}). It creates nothing.\n"
        "\n"
        "  Use instead:\n"
        "    otaman init                 — handles every starting state\n"
        "    otaman program add          — the same path, discoverable name\n"
        "\n"
        "  Both accept the flags this wizard did; see 'otaman init --help'.\n"
        "  Nothing was written.\n",
        file=sys.stderr,
    )
    return 2


def build_onboard_parser(parser: argparse.ArgumentParser) -> None:
    """Attach onboard subcommands to ``parser`` (a sub-parser from main.py)."""
    sub = parser.add_subparsers(dest="onboard_cmd", required=True)

    # add-user
    p_add = sub.add_parser("add-user", help="add a user")
    p_add.add_argument("email", help="user's email address")
    p_add.add_argument(
        "--role",
        required=True,
        help="role(s), comma-separated; bare names get otaman: prefix "
        "(e.g. 'developer,approver' → ['otaman:developer','otaman:approver'])",
    )
    p_add.add_argument("--display-name", help="display name; defaults to email-local-part")
    p_add.add_argument("--unix-user", help="Unix username; defaults to email-local-part")
    p_add.add_argument("--telegram-id", type=int, help="Telegram numeric user id (optional)")
    p_add.add_argument(
        "--state-dir", help="override state dir; default $OTAMAN_STATE_DIR or /var/otaman"
    )
    p_add.add_argument("--apply", action="store_true", help="actually do it (default is dry-run)")
    p_add.set_defaults(func=cmd_add_user)

    # list-users
    p_list = sub.add_parser("list-users", help="list registered users")
    p_list.add_argument("--state-dir", help="override state dir")
    p_list.add_argument("--json", action="store_true", help="emit JSON instead of table")
    p_list.set_defaults(func=cmd_list_users)

    # whoami
    p_whoami = sub.add_parser("whoami", help="print the calling user's otaman identity")
    p_whoami.add_argument("--state-dir", help="override state dir")
    p_whoami.set_defaults(func=cmd_whoami)

    # doctor
    p_doctor = sub.add_parser("doctor", help="diagnostic checks for onboarding state")
    p_doctor.add_argument("--state-dir", help="override state dir")
    p_doctor.set_defaults(func=cmd_doctor)

    # program-init
    # DEPRECATED: superseded by `otaman init` (cli-init-smart-entry-point).
    # Kept as alias for one release cycle; remove after that ship.
    p_prog = sub.add_parser(
        "program-init",
        help=(
            "DEPRECATED — use `otaman init` instead. Interactive program "
            "initialisation wizard — generates platform.yaml, scaffolds "
            "companion repos, configures roles and processes"
        ),
    )
    p_prog.add_argument(
        "--program",
        "-p",
        metavar="SLUG",
        help="program slug (kebab-case); asked interactively if omitted",
    )
    p_prog.add_argument(
        "--questions-yaml",
        metavar="PATH",
        help=(
            "override path to program-init-questions.yaml "
            "(default: ../otaman-meta/onboarding/program-init-questions.yaml)"
        ),
    )
    p_prog.add_argument(
        "--mode",
        type=int,
        choices=[1, 2],
        help="override Mode detection (1 = local, 2 = Mode 2+/Zitadel)",
    )
    p_prog.add_argument(
        "--dry-run",
        action="store_true",
        help=(
            "preview only: write nothing and create no git repo or commit "
            "(was scoped to companion-repo scaffolding only — see 20261217T150955)"
        ),
    )
    p_prog.add_argument(
        "--output-dir",
        metavar="PATH",
        help="override output directory for generated platform.yaml",
    )
    p_prog.set_defaults(func=_cmd_program_init)


def main(argv: list[str] | None = None) -> int:
    """Standalone entrypoint (mainly for testing).

    In production this gets called from otaman_cli/main.py's dispatch
    via build_onboard_parser().
    """
    parser = argparse.ArgumentParser(prog="otaman onboard")
    build_onboard_parser(parser)
    # dfs 4.9 — argparse names an unrecognised option only when the parse reaches
    # it. With a required subparser it does not: `otaman onboard --zzz` errors with "the
    # following arguments are required" and never mentions the flag, leaving the
    # operator to spot their own typo. The known set is DERIVED from this parser
    # (subparser options included), so it cannot drift from the definition above.
    if _unknown := unknown_argparse_flags(parser, list(argv or [])):
        print(
            f"ERROR: unknown flag(s) for `otaman onboard`: {', '.join(_unknown)}",
            file=sys.stderr,
        )
        parser.print_usage(sys.stderr)
        return 2

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
