# otaman-cli — development notes

The `otaman` command-line binary for the Otaman platform: local project
management, bus operations, and runner/bridge clients.

## Working on this repo

- **Python 3.11+**, not 3.10. `pyproject.toml:9-14` carries the reasoning:
  otaman-core declares `requires-python = ">=3.11"`, so a 3.10 install could
  never resolve, and the old floor "cost a real workaround ... protecting an
  interpreter this package cannot run on". A test asserts the floor stays at or
  above every declared dependency's.
- **Tests run from a sibling checkout, not from `uv`.** `uv run pytest` and
  `uv sync --extra test` are UNSATISFIABLE in this workspace: `otaman-adapters`
  and `otaman-core` are declared in `dependencies` but published to no index,
  and there is no `[tool.uv.sources]` mapping them to the sibling checkouts.
  Measured twice — once here, and independently by core-agent on 2026-12-25
  while checking the same instruction. CI works because it checks the siblings
  out itself; see `.github/workflows/test.yml` for that shape.

  What works locally:

  ```
  pytest                      # pyproject's `pythonpath` finds the siblings
  ```

  `[tool.pytest.ini_options] pythonpath` (`pyproject.toml:76`) lists
  `../otaman-core/src` and friends, and its comment names itself interim
  ("Until uv workspace + editable install lands"). Note that an `ini`
  `pythonpath` OVERRIDES an exported `PYTHONPATH`, so pass `-o pythonpath=` to
  test against a different sibling version.

  The suite isolates itself from any live Otaman workspace — keep it that way:
  never let a test touch a real bus or config outside `tmp_path`.
- Lint/format: `ruff check .` and `ruff format .`. CI enforces both with an
  exactly-pinned ruff version; the `[tool.ruff]` baseline in
  `pyproject.toml` is a floor — rule categories may be added, never removed.
- Command implementations live in `src/otaman_cli/commands/` and register
  via `CommandSpec`/`register()`; `main.py` is a thin dispatcher. New
  commands get a module there, not a `main.py` branch.
- All changes go through PRs against `main` with clear commit messages.

## Running the CLI against a sandbox, not the live program

**Set this before any ad-hoc run that might write:**

```
export OTAMAN_TEST_MODE=1
```

That is the one that matters. It makes core refuse any resolved root outside the OS
tmp tree, so a mistake becomes a loud `RootResolutionError` instead of a silent write
to the live bus. It is checked on every resolution, not only under pytest.

To make a sandbox actually resolve, all three are required:

```
cd /tmp                              # LEAVE the marker chain (see below)
export OTAMAN_ROOT=<your-sandbox>    # PIN it — do not merely unset it
export OTAMAN_TEST_MODE=1            # refuse anything outside tmp
```

Measured 2026-12-25, all three arms:

```
strip OTAMAN_ROOT, cwd = a repo        -> live otaman-meta   (marker wins at step 1)
pin OTAMAN_ROOT,   cwd = a repo        -> live otaman-meta   (marker still wins; TEST_MODE refuses)
pin OTAMAN_ROOT,   cwd = /tmp          -> the sandbox        (correct)
```

Core's chain is **marker → `OTAMAN_ROOT` → walk-up**, and every otaman repo carries a
`.otaman` marker naming the live program. So from inside any checkout, step 1 wins
over whatever you do to the environment — which is why `cd` out is part of the
recipe, and why unsetting the variable is strictly worse than pinning it.

**A `.otaman` marker in the fixture does not help either.** It looks like the fix,
since the marker is step 1 — but one resolving outside `$HOME` is rejected for
security (`_resolve.py:200`) and resolution falls through. Under `/tmp` there is no
marker you can write that will be honoured.

**pytest is already covered** — `otaman_core.testing.isolate_bus` strips the three
vars, **pins** `OTAMAN_ROOT` to the sandbox and sets the sentinel
(`testing.py:75-79`). Pinning is what makes it safe; a fixture that only stripped
would fall through as above.

The gap is the CLI run you do by hand. The sentinel is **opt-in**, so it protects the
context that was already careful and misses the one that produces incidents. Five
have been attributed to this cause across the fleet — three of mine, spec-agent's
near-miss where `cleanup --dry-run` reported it would archive **2955 live messages**,
and **8 real bus writes** from `map_tasks` run by hand — and four of the five were
first attributed to something else.

## Cross-repo imports: CI cannot see version skew

This package depends on four siblings (`otaman-core`, `otaman-adapters`,
`otaman-bridge`, `otaman-plugin`) and CI checks them out **from main**. So a
module-scope import of a symbol that exists only on a sibling's main passes 9/9
and still breaks the SHIPPED pairing — where the installed sibling is whatever
the last cut carried.

Measured 2026-12-27 (cli #410 → #413). `identity.py` imported core's
`is_program_root`, which was on core main and not in installed otaman-core
0.5.27:

```
ImportError: cannot import name 'is_program_root' from 'otaman_core._resolve'
```

43 files import `otaman_cli.identity` at module scope, so that is not one broken
verb — it is `otaman` failing to start. Two green CI runs said nothing about it;
core-agent caught it against the installed wheel.

**core is immune to this class by construction — it takes zero sibling imports.
This package cannot be**, so the protection here is a pattern, not an absence.

**Gate a cross-repo symbol that is newer than the oldest core you must run
against.** Three modules already do it and carry the reasoning:
`frontmatter_gate`, `bus_stem_gate`, and `identity._resolve_core_program_root`.
Resolve the real symbol when it is importable, fall back to a stand-in when it is
not, hold the stand-in to the sibling's behaviour **by execution** over the
shapes that separate the rule from its near-misses, and keep a control asserting
the real symbol is still PREFERRED when present — otherwise the gate silently
pins this repo to a frozen copy of a rule another repo owns.

A fallback beats a cut-ordering rule, because the rule has to be remembered by
whoever composes every future release and the fallback does not. (core-agent
raised this one as an ordering constraint on the cut, then withdrew it once the
gate landed.)

**Audit before a cut** — imports every module under the INSTALLED interpreter,
which is the only instrument that sees this:

```
env -u PYTHONPATH ~/.local/venv/otaman/bin/python - <<'EOF'
import importlib, pkgutil, sys
sys.path.insert(0, "<path to this repo>/src")
import otaman_cli
for m in pkgutil.walk_packages(otaman_cli.__path__, "otaman_cli."):
    try:
        importlib.import_module(m.name)
    except ImportError as e:
        if "otaman_" in str(e):
            print("BROKEN:", m.name, e)
EOF
```

Last run: 218 modules, 0 cross-repo ImportErrors.

## Changelog fragments

Every shipped-code PR carries a customer-facing fragment in `changelog.d/` —
see `changelog.d/README.md` for the format. CI blocks a PR without one via
`python -m otaman_core.changelog_fragment --check`, the same core-invokable gate
every sibling repo wires; `otaman policy check-changelog` gives humans the
identical verdict locally.

When a `fragments-consumed` signal arrives on the bus after a release cut, clear
this repo's consumed fragments by the manifest the signal names:

```
otaman release clear-fragments <manifest-or-release-record>          # preview
otaman release clear-fragments <manifest-or-release-record> --apply  # delete
```

It **previews by default** and deletes only with `--apply` — read the preview
before you pass it, because the manifest path usually arrives pasted from a bus
signal and is not necessarily the repo you are standing in.

Never empty `changelog.d/` by hand or by glob. The command deletes only the
manifest-named files, checks each one's content hash first, and keeps anything
edited since the cut — that text was never released, so it belongs to the next
one.

## Git credentials

Never put a token in a remote URL, an askpass script, or a tenant-local shim.
Register the connection once (values-free — `secret_ref` is a key name, never a
value) and wire the shipped helper:

```
git config credential.helper '!otaman credential-helper'
```

It resolves the connection's `secret_ref` from the credential cascade at the
moment git asks, and writes the value nowhere: git's `store` operation is a
deliberate no-op, because honouring it would persist the token on the first
successful push and recreate the problem the helper exists to remove.

A host with no registered connection gets no credential and git falls through
to its next helper — the refusal is silent to git and explained on stderr.

## AI assistants

Follow `CONTRIBUTING.md` and keep CI green. Repo-local operational
configuration is generated by `otaman init` into gitignored files
(`CLAUDE.local.md` and friends) and is never committed.
