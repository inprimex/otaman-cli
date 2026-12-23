"""runner-bind-degrade-visibility step 2/2 — surface a loopback-degraded runner.

otaman-runner #96 added an additive `bind` block to `GET /status` (runner-agent's
contract-change 20261223T112124). `degraded: true` means the HTTP and WS servers are
reachable on LOOPBACK ONLY: the unit is `active`, every other health signal is green,
and nothing off-host can reach it. After the 2026-12-04 roman-ml reboot that was
7 of 9 CE-runtime orgs, found only because a human eventually looked.

Two constraints from runner-agent, both asserted here:

* **NOT CHECKED, never healthy.** "The whole incident is a system reporting healthy
  because every individual signal it checked was true." A probe that cannot run must
  not read as a green runner.
* **Surface is `otaman status`, not a new verb.** They ruled out `otaman runner
  status` once I reported it does not exist, explicitly citing
  program-creation-one-door 2.4's requirement that the spelling count fall.

The launcher half names a HYPOTHESIS rather than a fact, because an off-host caller
cannot read `bind.degraded` — the degradation blocks the very request that would
reveal it. runner-agent accepted that their original ask was "unimplementable in
principle for a cross-host caller" (20261223T115534).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from otaman_cli.runner_bind import describe, probe_bind

_DEGRADED = {
    "configured_host": "100.84.12.3",
    "effective_host": "127.0.0.1",
    "degraded": True,
    "degraded_reason": "local-only",
    "degraded_since": "2026-12-04T13:00:00+00:00",
    "rebind_attempts": 7,
}
_HEALTHY = {
    "configured_host": "100.84.12.3",
    "effective_host": "100.84.12.3",
    "degraded": False,
    "degraded_reason": None,
    "degraded_since": None,
    "rebind_attempts": 0,
}


def _endpoint(tmp_path: Path, *, port: int = 59999) -> Path:
    p = tmp_path / "runner.endpoint"
    p.write_text(f"host=127.0.0.1\nport={port}\ntoken=t\n", encoding="utf-8")
    return p


class TestTheProbeNeverReportsHealthyWithoutEarningIt:
    def test_no_endpoint_file_is_not_a_failed_check(self, tmp_path):
        """A CE install has no runner by design. NOT CHECKED on every such machine
        would be a line nobody reads, so absence is silence, not a warning."""
        bind, reason = probe_bind(tmp_path / "absent")

        assert bind is None and reason is None

    def test_an_unreachable_runner_is_not_checked(self, tmp_path):
        """The common case, and the one that must never read as green: port 59999
        is closed, so the probe fails."""
        bind, reason = probe_bind(_endpoint(tmp_path), timeout=0.2)

        assert bind is None
        assert reason and "could not reach" in reason

    def test_an_unreadable_endpoint_file_is_not_checked(self, tmp_path):
        p = tmp_path / "runner.endpoint"
        p.write_text("host=127.0.0.1\n", encoding="utf-8")  # no port, no token

        bind, reason = probe_bind(p)

        assert bind is None and reason and "unreadable or incomplete" in reason

    def test_a_runner_without_the_bind_block_is_not_checked(self, tmp_path, monkeypatch):
        """A runner older than #96 cannot tell us. That is NOT healthy — it is the
        exact distinction this change exists to draw."""
        import otaman_cli.runner_bind as mod

        class _Resp:
            def read(self):
                return json.dumps({"ok": True, "version": "0.5.24"}).encode()

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: _Resp())

        bind, reason = mod.probe_bind(_endpoint(tmp_path))

        assert bind is None
        assert reason and "predates the `bind` block" in reason


class TestTheRenderingIsQuietWhenHealthy:
    def test_a_healthy_bind_renders_nothing(self):
        assert describe(_HEALTHY) is None

    def test_a_degraded_bind_names_both_hosts_and_that_it_retries(self):
        lines = describe(_DEGRADED)

        assert lines is not None
        head = lines[0]
        assert "DEGRADED" in head and "local-only" in head
        assert "127.0.0.1" in head and "100.84.12.3" in head, "both hosts must appear"
        assert "retrying" in head, "the degrade self-heals; say so or it reads as fatal"
        assert "7 rebind attempt" in head
        joined = "\n".join(lines)
        assert "off-host" in joined, "the consequence is the point, not the hosts"

    def test_the_singular_attempt_reads_correctly(self):
        lines = describe({**_DEGRADED, "rebind_attempts": 1})

        assert lines and "1 rebind attempt," in lines[0]

    def test_a_missing_since_does_not_break_the_line(self):
        lines = describe({**_DEGRADED, "degraded_since": None})

        assert lines and "DEGRADED" in lines[0]

    def test_an_unparseable_since_does_not_break_the_line(self):
        lines = describe({**_DEGRADED, "degraded_since": "not-a-timestamp"})

        assert lines and "DEGRADED" in lines[0]


class TestStatusRendersIt:
    def test_status_prints_the_degraded_line(self, monkeypatch, capsys):
        from otaman_cli.commands import status_cluster as mod

        monkeypatch.setattr(mod, "_render_runner_bind", mod._render_runner_bind)
        monkeypatch.setattr("otaman_cli.runner_bind.probe_bind", lambda *a, **k: (_DEGRADED, None))

        mod._render_runner_bind()

        assert "DEGRADED" in capsys.readouterr().out

    def test_status_prints_not_checked_with_its_reason(self, monkeypatch, capsys):
        from otaman_cli.commands import status_cluster as mod

        monkeypatch.setattr(
            "otaman_cli.runner_bind.probe_bind", lambda *a, **k: (None, "the reason given")
        )

        mod._render_runner_bind()

        out = capsys.readouterr().out
        assert "NOT CHECKED" in out and "the reason given" in out

    def test_status_is_silent_with_no_runner(self, monkeypatch, capsys):
        from otaman_cli.commands import status_cluster as mod

        monkeypatch.setattr("otaman_cli.runner_bind.probe_bind", lambda *a, **k: (None, None))

        mod._render_runner_bind()

        assert capsys.readouterr().out.strip() == ""

    def test_a_raising_probe_never_breaks_status(self, monkeypatch, capsys):
        """`otaman status` is a hot path. A posture probe is never worth failing it."""
        from otaman_cli.commands import status_cluster as mod

        def _boom(*a, **k):
            raise RuntimeError("probe exploded")

        monkeypatch.setattr("otaman_cli.runner_bind.probe_bind", _boom)

        mod._render_runner_bind()  # must not raise

        assert "exploded" not in capsys.readouterr().out


class TestNoNewVerbWasAdded:
    def test_otaman_runner_still_has_no_status_subcommand(self):
        """runner-agent's ask named `otaman runner status`; it does not exist, and
        they ruled it stays that way rather than adding a spelling while pcod 2.4
        requires the count to fall. This pins that decision."""
        import contextlib
        import io

        from otaman_cli.commands.runner import cmd_runner

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cmd_runner(["status"])

        assert rc != 0, "a `runner status` subcommand appeared"
        assert "Unknown runner subcommand" in buf.getvalue()


@pytest.mark.parametrize("timeout_attr", ["PROBE_TIMEOUT_SECONDS"])
def test_the_probe_has_a_hard_timeout(timeout_attr):
    """runner-agent's constraint. `otaman status` is typed constantly and a hung
    runner must not hang it."""
    import otaman_cli.runner_bind as mod

    assert getattr(mod, timeout_attr) <= 1.0
