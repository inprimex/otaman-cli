"""The write-capable command register — destructive-flag-safety 2.1 and 3.1.

ONE hand-maintained place that says, for every registered `otaman` verb, whether
it can write and what gates it. A new command fails :mod:`tests.test_write_register`
until it is entered here, which is the point: the register's value is that it is
*complete*, not that it is clever.

**Registration-based, deliberately.** A detector may FLAG a candidate; it may never
classify one. Measured while drafting this table (2026-12-25) with an AST
reachability pass over all 71 verbs:

- it reported `cleanup` as writing nothing — the one command whose whole subject is
  deleting bus messages — because the write is reached as
  ``cleanup_bus.archive_messages(...)``, an attribute call on an imported module,
  which the import map does not resolve;
- it reported `onboard`, `install-cli`, `login` and `mcp-config` as writing nothing,
  because they dispatch through `simple_dispatch` and the handler the registry holds
  is a wrapper;
- it reported `check`, `status`, `whoami`, `iam` and `git-host` as writers on the
  strength of ``replace``, which is `str.replace` at every one of those sites:
  `Path.replace` and `str.replace` are the same AST node without type inference.

A classifier that silently mis-scores a verb makes the guard assert nothing, and a
guard that asserts nothing is worse than no guard, because it is believed. So the
table below is hand-written and the test only enforces that it covers everything.

`default` says what the verb does when run with no flags:

``preview``   writes nothing; acts on an affirmative flag (D2's preferred shape)
``confirms``  acts only after an interactive confirmation
``acts``      writes immediately, with no gate
``none``      writes nothing at all (read-only)

**Granularity: one entry per top-level verb, recording its WEAKEST gate.** Many
verbs are groups (`spec status` reads, `spec approve` confirms, `spec sweep --apply`
previews), and the register records the weakest gate any subcommand presents, because
that is the actual exposure. Where a gate is conditional, the note says on what. This
is a known limit, not a finished shape — subcommand granularity is named in 3.2's
uncovered list rather than silently implied here.
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = ["REGISTER", "Verb", "read_only", "write_capable"]


@dataclass(frozen=True)
class Verb:
    """One registered verb's write profile."""

    writes: str
    """What it writes, in one phrase. Empty for a read-only verb."""

    default: str
    """`preview` | `confirms` | `acts` | `none` — see the module docstring."""

    affirmative: str = ""
    """The flag that makes a `preview` verb act, or the escape a `confirms` verb takes."""

    note: str = ""


#: Every verb in `otaman_cli.commands.registered_names()`. Keep it that way — the
#: test fails on any name present in one and absent from the other, in EITHER
#: direction, so a deleted verb cannot rot here either.
REGISTER: dict[str, Verb] = {
    # ---- preview by default, act on an affirmative flag (D2's shape) ----------
    "cleanup": Verb(
        "archives acked bus messages; --purge DELETES old archive months",
        "preview",
        "--apply",
    ),
    "migrate": Verb("moves a legacy layout into a dedicated otaman folder", "preview", "--apply"),
    "release": Verb(
        "`clear-fragments` deletes manifest-named changelog fragments", "preview", "--apply"
    ),
    "sync-repos": Verb("clones absent repos and regenerates agent artifacts", "preview", "--apply"),
    # ---- act only after an interactive confirmation ---------------------------
    "approve": Verb("mints a spec-change-approved broadcast as `from: human`", "confirms"),
    "emergency-halt": Verb("broadcasts a halt to every agent", "confirms"),
    "ratify": Verb("writes a human-only audited approval onto a change", "confirms"),
    "program": Verb(
        "suspend/resume/archive/unarchive: tears down services, moves the program folder",
        "confirms",
        note="archive/unarchive take NO --yes escape (HUMAN_DECISION tier)",
    ),
    "upgrade": Verb(
        "walks the launcher registry running `git pull` + `otaman init` per host",
        "confirms",
        "--yes",
        note="usage states it ACTS WITHOUT CONFIRMATION when --yes is passed (D2 fallback)",
    ),
    "init": Verb("creates platform.yaml and per-repo agent artifacts", "confirms", "--yes"),
    "hitl": Verb(
        "takes a HITL item; enrolls TOTP",
        "confirms",
        note="group: `list`/`next` read; `take`/`enroll` confirm",
    ),
    "spec": Verb(
        "`approve` mints spec-approved; `reconcile` rewrites change records",
        "confirms",
        note="group: `status` reads, `sweep` previews behind --apply, `approve` "
        "confirms; weakest VERIFIED gate recorded",
    ),
    # ---- write immediately, no gate ------------------------------------------
    "policy": Verb(
        "`apply` writes policy-pack state and branch protection",
        "acts",
        note="confirms ONLY when the apply would tighten a human-owned branch "
        "(policy.py:604) — the general write path has no gate",
    ),
    "connection": Verb(
        "create/update/delete rewrite connection records",
        "acts",
        note="confirms ONLY on `delete` (connection.py:357, --yes escapes); "
        "create/update write with no gate",
    ),
    "runner": Verb(
        "rewrites platform symlinks and the stable token",
        "acts",
        note="confirms ONLY on `token` rotation (runner.py:132, --yes escapes); "
        "the symlink path writes with no gate",
    ),
    "ack": Verb("writes a per-agent ack file", "acts"),
    "send": Verb("writes a bus message (plus per-recipient CC copies)", "acts"),
    "propose": Verb("writes an SCR, a blocked entry and a spec-approval-pending item", "acts"),
    "complete": Verb("writes a task-complete message; defers the tasks.md tick", "acts"),
    "assign": Verb("writes task-assignment messages", "acts"),
    "team": Verb("decomposes a feature and writes assignment messages", "acts"),
    "notify-change": Verb("writes a spec-change notification", "acts"),
    "blocked": Verb("registers/clears blocked entries (tombstones in place)", "acts"),
    "set-status": Verb("writes this agent's status record", "acts"),
    "knowledge": Verb("adds/amends entries; `sweep` unlinks", "acts"),
    "scan": Verb(
        "creates an otaman folder with a draft config; --update rewrites it",
        "acts",
        note="the one write-capable verb with neither a gate nor an affirmative flag; "
        "bounded to the program root by pcod 1.1 (#320), and --dry-run previews",
    ),
    "clone": Verb("clones every repo in the config", "acts"),
    "onboard": Verb("provisions a user/program — `program-init` writes the whole tree", "acts"),
    "launcher": Verb("scaffold/add/remove/register rewrite the launcher registry", "acts"),
    "accounts": Verb("rewrites launcher routing", "acts"),
    "routing": Verb("rewrites launcher routing (alias of `accounts`)", "acts"),
    "project": Verb("assign/update/disable/enable/remove rewrite the repo registry", "acts"),
    "outcome": Verb("writes the program outcome registry", "acts"),
    "persona": Verb("writes the program persona registry", "acts"),
    "solution": Verb("writes the program solution registry", "acts"),
    "presale": Verb("initializes a pre-sale estimation project", "acts"),
    "retrospective": Verb("updates estimation benchmarks", "acts"),
    "pm": Verb("configure/init write PM-provider sync state", "acts"),
    "models": Verb("writes model + effort tier overrides", "acts"),
    "mcp-config": Verb("writes .mcp.json", "acts"),
    "cli": Verb("`cli install` symlinks the binary onto PATH", "acts"),
    "install-cli": Verb("DEPRECATED alias for `cli install`", "acts"),
    "login": Verb("caches an OIDC token", "acts"),
    "logout": Verb("removes the cached token", "acts"),
    "human": Verb("enrolls/removes SSH-key human identities in the roster", "acts"),
    "git-host": Verb("`add` stores a PAT; `pr`/`post-review` write to the git host", "acts"),
    "bridge": Verb("`install` writes unit files; `run` takes the port", "acts"),
    "console": Verb("seats a tmux session and writes console prefs", "acts"),
    "session": Verb("spawns a Claude session as the logged-in user", "acts"),
    "watchdog": Verb("control verbs mutate runner state over HTTP", "acts"),
    "acting-lock": Verb("takes an acting-session lock file", "acts"),
    "afk": Verb("writes the AFK toggle", "acts"),
    "ping": Verb("sends a Telegram notification (external side effect)", "acts"),
    "doctor": Verb("", "none", note="`safe_dump` here serializes to a string; writes nothing"),
    # ---- read-only ------------------------------------------------------------
    "check": Verb("", "none"),
    "read": Verb("", "none"),
    "status": Verb("", "none"),
    "whoami": Verb("", "none"),
    "iam": Verb("", "none"),
    "audit-knowledge": Verb("", "none"),
    "compliance": Verb("", "none", note="renders a report to stdout"),
    "discovery": Verb("", "none"),
    "gate": Verb("", "none"),
    "handoff": Verb("", "none"),
    "review": Verb("", "none", note="renders Hook C to stdout"),
    "owner-paths": Verb("", "none"),
    "validate": Verb(
        "",
        "none",
        note="unlinks ONLY a normalized temp file it created itself; no user state",
    ),
    "validate-messages": Verb("", "none"),
    "token": Verb("", "none", note="metadata only, never the secret"),
    "credential-helper": Verb(
        "",
        "none",
        note="git's `store` operation is a deliberate no-op — honouring it would "
        "persist the token this helper exists to stop persisting",
    ),
    "set-agent": Verb("", "none", note="DEPRECATED no-op; prints migration guidance"),
}


def write_capable() -> frozenset[str]:
    """Verbs that can write. Anything not `none`."""
    return frozenset(n for n, v in REGISTER.items() if v.default != "none")


def read_only() -> frozenset[str]:
    """Verbs that write nothing."""
    return frozenset(n for n, v in REGISTER.items() if v.default == "none")
