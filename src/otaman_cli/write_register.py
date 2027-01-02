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

__all__ = ["REGISTER", "UNCOVERED", "Gap", "Verb", "read_only", "write_capable"]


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
    "programs": Verb("", "none"),
    "upgrade": Verb("replaces this installation and restarts its daemons", "confirms", "--yes"),
    "program": Verb(
        "suspend/resume/archive/unarchive: tears down services, moves the program folder",
        "confirms",
        note="archive/unarchive take NO --yes escape (HUMAN_DECISION tier)",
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
    "capture": Verb(
        "writes a parked item under .agents/captured/ (captured-items 1.2)",
        "acts",
        note="pre-artifact and reversible by design — a dropped item keeps its file "
        "(D4, audit), nothing is approved, and nothing enters the artifact tree. "
        "Registered because dfs 3.1's guard refused the suite until it was, which "
        "is the guard doing precisely its job on its own author.",
    ),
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
    "launcher": Verb(
        "scaffold/add/remove/register rewrite the launcher registry; `refresh` "
        "runs `git pull` + `otaman init` per host",
        "acts",
        note="`refresh` asks before acting; `--yes` skips the question",
    ),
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
    "harness-credentials": Verb(
        "",
        "none",
        note="writes nothing, but RESOLVES SECRET VALUES from the credential "
        "cascade and emits them as shell `export` lines on stdout for the "
        "launcher to eval (hcc 3.1). Read-only on disk; the value's only carrier "
        "is the caller's command substitution, which is why there is no temp "
        "file. Human-facing output goes to STDERR because stdout is eval'd.",
    ),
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


# --------------------------------------------------------------------------- 3.2


@dataclass(frozen=True)
class Gap:
    """A destructive path this register does NOT cover, and why."""

    kind: str
    """Short class name, for grouping."""

    what: str
    """The path itself, concretely enough to reproduce."""

    why: str
    """Why the register cannot cover it — a mechanism, not an apology."""

    anchor_file: str
    """Repo-relative file the gap lives in."""

    anchor: str
    """A string that must still appear in `anchor_file`.

    The stale-entry test (D4) asserts it resolves. When a refactor moves the
    mechanism the anchor stops matching and the test fails, forcing whoever moved
    it to re-anchor the entry or delete it. Without that, an uncovered list decays
    into a list of things that USED to be true, which is worse than no list: it
    reads as a survey of current exposure.
    """


#: What the register above does not reach. Mandatory per 3.2 — a register that
#: names only what it covers invites the reader to assume the rest is covered.
UNCOVERED: tuple[Gap, ...] = (
    Gap(
        kind="flags-forwarded-across-a-boundary",
        what="`cleanup` forwards --archive-days / --delete-days into cleanup-bus's "
        "main(argv); `scan` forwards into discover-repos; `init` into "
        "generate-agent-config; `presale` into init-presale.",
        why="`run_script` imports the target in-process and calls its main(argv), so "
        "the forwarded flags are parsed by a DIFFERENT argv parser this register "
        "never sees. A flag can be renamed, dropped, or silently ignored on the far "
        "side while the near side still accepts it — #313 found exactly that: "
        "`cleanup --days` was accepted and then never forwarded at all.",
        anchor_file="src/otaman_cli/scripts.py",
        anchor="def run_script(",
    ),
    Gap(
        kind="flags-forwarded-to-a-script-this-repo-does-not-own",
        what="`program archive|unarchive` shells out to deploy's archive script with "
        "--org / --program / --dry-run.",
        why="The script is owned by otaman-deploy and is not present in every "
        "install. Its flag contract is not verifiable from here, and `--dry-run` "
        "being honoured on the far side is an assumption, not a checked fact.",
        anchor_file="src/otaman_cli/commands/program.py",
        anchor="_folder_mechanism()",
    ),
    Gap(
        kind="a-flag-shaped-token-read-as-a-positional",
        what="`blocked --zzz`, `launcher --zzz`, `retrospective --zzz`, `team --zzz` "
        "and `presale --zzz` each took a token with a leading `--` into the slot for "
        "a task title / target folder / project code / team name. Measured by "
        "spec-agent on the INSTALLED v0.5.26 build (dfs 4.1, 20261225T231509): all "
        "five exited 0 or hung, `blocked` wrote two files announcing "
        '"Registered blocked task: --zzz-not-a-flag", `launcher` created a '
        "DIRECTORY named `--zzz-not-a-flag`, and `presale` blocked on input() at a "
        "20s cap.",
        why="CLOSED, not uncovered — recorded because 4.11 requires the class be "
        "named either way, and because the mechanism is worth keeping written down. "
        "These five are now guarded by `unknown_flags` and pinned by "
        "tests/test_flag_shaped_positional_is_refused.py. The class is NOT gap 3's: "
        "gap 3's stated reason is \"No flag is involved, so no flag-shaped guard "
        'applies", which is false here — a flag IS involved, the verb simply never '
        "tested the token's shape before consuming it. Folding it in would leave an "
        "entry whose reason does not hold, which is worse than no entry. Each verb's "
        "HELP guard already existed and fixed only help; every other flag-shaped "
        "token still walked in, which is why 1.1 did not cover this. "
        "The MECHANISM is cli-specific and this entry does not prescribe it. For an "
        "ARGPARSE command the known set must be DERIVED from the parser "
        "(`known_options` walks `action.choices`), because a hand-written set beside "
        "an argparse definition is two descriptions of one thing and the one not "
        "executed goes stale. For a HAND-ROLLED argv parser the hazard inverts: "
        "there is no parser to ask and the if-chain IS the only description, so "
        "extracting a constant is safe ONLY IF the branches and the unknown-check "
        "both read it — extracting one and leaving the branches comparing literals "
        "manufactures the duplication this entry exists to remove. core-agent "
        "established that constraint from their side (20261226T004841): their three "
        "offenders parse argv by hand and have no parser object to interrogate, so "
        "'ask the parser' has no referent there.",
        anchor_file="src/otaman_cli/commands/blocked.py",
        anchor="Unknown flag(s) for `otaman blocked`",
    ),
    Gap(
        kind="destructive-effect-via-a-positional",
        what="`release clear-fragments <manifest>` deletes fragments named by a "
        "manifest path given positionally; `scan [<dir>]` creates an otaman folder "
        "at a positional dir; `migrate` resolves its target by walking UP.",
        why="No flag is involved, so no flag-shaped guard applies. The register "
        "records what a verb's flags do; it cannot record that the WRONG argument "
        "points the same verb at the wrong repo. CLAUDE.md warns about the manifest "
        "case precisely because the path usually arrives pasted from a bus signal. "
        "The 2026-07-04 `migrate` incident was this class: a directory resolved by "
        "upward path-walking, mutated with no echo and no confirmation.",
        anchor_file="src/otaman_cli/commands/release.py",
        anchor="clear-fragments",
    ),
    Gap(
        kind="a-prompt-that-writes-on-an-empty-answer",
        what="`onboard program-init`: pressing Enter accepts each question's declared "
        "default — `program_name` defaults to `my-program`, and the wizard then "
        "creates a whole program tree under it.",
        why="`_ask_text` returns `val or default` and `_ask_bool` returns `default` "
        "on empty input, so a bare Enter is an ANSWER, not an abstention. The write "
        "is reached with no flag on the command line at all, so nothing in this "
        "register — which is flag- and verb-shaped — can see it.",
        anchor_file="src/otaman_cli/onboard/program_init/questions.py",
        anchor="return val or str(default)",
    ),
    Gap(
        kind="subcommand-granularity",
        what="One entry per top-level verb. `spec status` reads, `spec approve` "
        "confirms and `spec sweep --apply` previews, but `spec` has one row.",
        why="The register records the WEAKEST gate a group presents, which is the "
        "right summary of exposure and the wrong input for a per-subcommand guard. "
        "Three entries (`policy`, `connection`, `runner`) say `acts` solely because "
        "ONE subcommand is ungated while the rest confirm.",
        anchor_file="src/otaman_cli/write_register.py",
        anchor="WEAKEST gate",
    ),
    Gap(
        kind="the-tier-registry-this-one-does-not-feed",
        what="`safety.HUMAN_DECISION_COMMANDS` names one command (`approve`) while 8 "
        "modules call `confirm_human_decision` and 5 call "
        "`confirm_destructive_operation`. `safety.classify_command` has no "
        "production consumer at all — only a test.",
        why="safety.py's own docstring says membership there, not an ad-hoc call, is "
        "what routes a command through the confirmation-adapter framework. Today it "
        "routes nothing. Wiring `classify_command` to this register would change "
        "HITL routing for every newly-classified command, so it is a separate change "
        "under its own review — not a side effect of landing an inventory.",
        anchor_file="src/otaman_cli/safety.py",
        anchor='HUMAN_DECISION_COMMANDS: frozenset[str] = frozenset({"approve"})',
    ),
    Gap(
        kind="a-transport-with-no-argv",
        what="The MCP tools (`otaman_send`, `otaman_ack`, `otaman_cleanup`, "
        "`otaman_complete`, `otaman_propose`) reach write paths without passing "
        "through any command-line flag.",
        why="Every gate this register describes is expressed as a flag or a TTY "
        "prompt. An MCP call has neither, so `--apply` / `--yes` / "
        "`confirm_destructive_operation` are structurally unreachable on that "
        "transport. Whether those callers need their own guard is a question put to "
        "plugin-agent and not yet specified; guessing an answer here would put a "
        "guard in the wrong layer.",
        anchor_file="src/otaman_cli/write_register.py",
        anchor="a-transport-with-no-argv",
    ),
)
