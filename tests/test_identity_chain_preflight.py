"""identity-chain-preflight 1.1/1.3 — proactive human-identity-chain checks.

A tenant where the chain was never wired (zero OTAMAN_HUMAN-annotated
authorized_keys) must WARN, distinctly from the inert-annotation mode
(annotations present but sshd ignores them)."""

from __future__ import annotations

from otaman_cli.identity_preflight import identity_chain_preflight, surface_preflight_warnings

_ANNOTATED = 'environment="OTAMAN_HUMAN=roman" ssh-ed25519 AAAAC3Nz roman@host\n'
_PLAIN = "ssh-ed25519 AAAAC3Nz roman@host\n"


def _ak(tmp_path, body):
    p = tmp_path / "authorized_keys"
    p.write_text(body, encoding="utf-8")
    return p


def _sshd(tmp_path, body):
    p = tmp_path / "sshd_config"
    p.write_text(body, encoding="utf-8")
    return p


def test_never_wired_warns(tmp_path):
    ak = _ak(tmp_path, _PLAIN)  # a key, but no OTAMAN_HUMAN annotation
    sshd = _sshd(tmp_path, "PermitUserEnvironment yes\n")
    warns = identity_chain_preflight(authorized_keys_path=ak, sshd_config_path=sshd)
    assert len(warns) == 1
    assert "unwired" in warns[0] and "OTAMAN_HUMAN=<id>" in warns[0]


def test_missing_authorized_keys_warns(tmp_path):
    warns = identity_chain_preflight(
        authorized_keys_path=tmp_path / "nope", sshd_config_path=tmp_path / "nope2"
    )
    assert len(warns) == 1 and "unwired" in warns[0]


def test_inert_annotation_warns_distinctly(tmp_path):
    ak = _ak(tmp_path, _ANNOTATED)
    sshd = _sshd(tmp_path, "PermitUserEnvironment no\n")  # annotations ignored
    warns = identity_chain_preflight(authorized_keys_path=ak, sshd_config_path=sshd)
    assert len(warns) == 1
    assert "inert" in warns[0] and "PermitUserEnvironment" in warns[0]


def test_default_sshd_permit_off_is_inert(tmp_path):
    ak = _ak(tmp_path, _ANNOTATED)
    sshd = _sshd(tmp_path, "# no PermitUserEnvironment line → sshd default is off\n")
    warns = identity_chain_preflight(authorized_keys_path=ak, sshd_config_path=sshd)
    assert len(warns) == 1 and "inert" in warns[0]


def test_wired_and_permitted_is_clean(tmp_path):
    ak = _ak(tmp_path, _ANNOTATED)
    sshd = _sshd(tmp_path, "PermitUserEnvironment yes\n")
    assert identity_chain_preflight(authorized_keys_path=ak, sshd_config_path=sshd) == []


def test_authorizedkeyscommand_suppresses_inert_warning(tmp_path):
    ak = _ak(tmp_path, _ANNOTATED)
    sshd = _sshd(tmp_path, "PermitUserEnvironment no\nAuthorizedKeysCommand /usr/bin/otaman-akc\n")
    assert identity_chain_preflight(authorized_keys_path=ak, sshd_config_path=sshd) == []


def test_permit_list_naming_otaman_human_is_clean(tmp_path):
    ak = _ak(tmp_path, _ANNOTATED)
    sshd = _sshd(tmp_path, "PermitUserEnvironment OTAMAN_HUMAN,LANG\n")
    assert identity_chain_preflight(authorized_keys_path=ak, sshd_config_path=sshd) == []


def test_surface_helper_prints_each(tmp_path, monkeypatch):
    # never-wired real default paths would vary by host — force one warning
    monkeypatch.setattr(
        "otaman_cli.identity_preflight.identity_chain_preflight",
        lambda **k: ["w1", "w2"],
    )
    printed = []
    n = surface_preflight_warnings(printed.append)
    assert n == 2 and printed == ["w1", "w2"]


# ---------------------------------------------------------------------------
# Include drop-ins. doctor read ONLY `/etc/ssh/sshd_config` and never
# `sshd_config.d/*.conf`, while `human-enroll.sh --setup-sshd` writes
# `PermitUserEnvironment OTAMAN_HUMAN` into
# `/etc/ssh/sshd_config.d/50-otaman-human.conf` — the modern, correct place, which
# Debian/Ubuntu `Include` by default. So the check could not confirm its own happy
# path: after a CORRECT setup it still warned "identity chain inert", every time
# (deploy-agent 20261223T100445, reproduced on this box before fixing).
# ---------------------------------------------------------------------------


def _dropin(tmp_path, name, body):
    d = tmp_path / "sshd_config.d"
    d.mkdir(exist_ok=True)
    p = d / name
    p.write_text(body, encoding="utf-8")
    return p


def test_a_dropin_enabling_it_is_seen(tmp_path):
    """THE defect: sshd_config carries only the commented-out default and the
    drop-in is what enables it — exactly what --setup-sshd leaves behind."""
    ak = _ak(tmp_path, _ANNOTATED)
    _dropin(tmp_path, "50-otaman-human.conf", "PermitUserEnvironment OTAMAN_HUMAN\n")
    sshd = _sshd(tmp_path, "Include sshd_config.d/*.conf\n#PermitUserEnvironment no\n")

    assert identity_chain_preflight(authorized_keys_path=ak, sshd_config_path=sshd) == []


def test_an_absolute_include_is_followed(tmp_path):
    """Distros write the Include as an absolute glob, not a relative one."""
    ak = _ak(tmp_path, _ANNOTATED)
    _dropin(tmp_path, "50-otaman-human.conf", "PermitUserEnvironment OTAMAN_HUMAN\n")
    sshd = _sshd(tmp_path, f"Include {tmp_path / 'sshd_config.d'}/*.conf\n")

    assert identity_chain_preflight(authorized_keys_path=ak, sshd_config_path=sshd) == []


def test_a_dropin_authorizedkeyscommand_also_suppresses(tmp_path):
    """The other way to wire the chain, reached through the same include set."""
    ak = _ak(tmp_path, _ANNOTATED)
    _dropin(tmp_path, "60-akc.conf", "AuthorizedKeysCommand /usr/bin/otaman-akc\n")
    sshd = _sshd(tmp_path, "Include sshd_config.d/*.conf\n")

    assert identity_chain_preflight(authorized_keys_path=ak, sshd_config_path=sshd) == []


def test_an_include_that_enables_nothing_still_warns(tmp_path):
    """The control. Following includes must not become "assume it is fine" — a
    check that cannot fail is worth no more than one that cannot pass."""
    ak = _ak(tmp_path, _ANNOTATED)
    _dropin(tmp_path, "10-other.conf", "X11Forwarding no\n")
    sshd = _sshd(tmp_path, "Include sshd_config.d/*.conf\n")

    warns = identity_chain_preflight(authorized_keys_path=ak, sshd_config_path=sshd)

    assert len(warns) == 1 and "inert" in warns[0]


def test_a_dropin_turning_it_OFF_is_honoured(tmp_path):
    """`PermitUserEnvironment no` in a drop-in means no, and the reader must say
    so rather than matching on the keyword's mere presence."""
    ak = _ak(tmp_path, _ANNOTATED)
    _dropin(tmp_path, "50-off.conf", "PermitUserEnvironment no\n")
    sshd = _sshd(tmp_path, "Include sshd_config.d/*.conf\n")

    warns = identity_chain_preflight(authorized_keys_path=ak, sshd_config_path=sshd)

    assert len(warns) == 1 and "inert" in warns[0]


def test_first_occurrence_wins_as_sshd_does(tmp_path):
    """sshd is FIRST-wins per keyword, which is why the Include sits at the top of
    sshd_config — so the drop-in beats a later line in the main file. A last-wins
    reader would report the opposite of the running daemon.
    """
    ak = _ak(tmp_path, _ANNOTATED)
    _dropin(tmp_path, "50-otaman-human.conf", "PermitUserEnvironment OTAMAN_HUMAN\n")
    sshd = _sshd(tmp_path, "Include sshd_config.d/*.conf\nPermitUserEnvironment no\n")

    assert identity_chain_preflight(authorized_keys_path=ak, sshd_config_path=sshd) == []


def test_a_self_including_config_terminates(tmp_path):
    """sshd permits nested includes; a health check must not hang on a cycle."""
    ak = _ak(tmp_path, _ANNOTATED)
    sshd = tmp_path / "sshd_config"
    sshd.write_text("Include sshd_config\n", encoding="utf-8")

    warns = identity_chain_preflight(authorized_keys_path=ak, sshd_config_path=sshd)

    assert len(warns) == 1 and "inert" in warns[0]


def test_a_missing_include_target_is_not_an_error(tmp_path):
    """An Include naming a directory that does not exist is normal on a fresh box."""
    ak = _ak(tmp_path, _ANNOTATED)
    sshd = _sshd(tmp_path, "Include /nonexistent/sshd_config.d/*.conf\nPermitUserEnvironment yes\n")

    assert identity_chain_preflight(authorized_keys_path=ak, sshd_config_path=sshd) == []
