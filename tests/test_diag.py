# Copyright 2026 Naotsun. Licensed under the MIT License.

"""Unit tests for diag.py.

Covers the diagnostic tool's exit code contract (0 reachable / 1 unreachable /
2 invalid arguments), the report's literal wording across the branch cases
this tool is responsible for (MCP-only mode; HTTP mode with auth required but
not sent; HTTP mode with auth not enforced; a host rejected by the localhost
guard; an undetermined mode; an undetermined TCP port next to a reachable
editor; a stale crash marker next to a listening port), and the invariant
that probe_tcp()'s undecidable (None) outcome is displayed as "unknown" and
never treated as evidence for or against reachability - only the HTTP
probe's result decides the exit code (the non-loopback-host rejection test
covers the other half of that guarantee).

No sockets and no real editor: uaip_probe.probe_tcp() / probe_endpoints() and
uaip_crash.is_crash_marker_present() are monkeypatched to canned outcomes, and
--project-root always points at pytest's tmp_path. This keeps the whole file
well under a "seconds, not minutes" budget, since the pre-commit hook runs
the whole suite.
"""

from __future__ import annotations

import sys

import pytest

import diag
import uaip_crash
import uaip_launch_record
import uaip_paths
import uaip_probe
import uaip_validation

# ---------------------------------------------------------------------------
# Helpers.
# ---------------------------------------------------------------------------


def _base_argv(tmp_path) -> list[str]:
    """The minimal argv that passes every argument-validation step."""
    return ["diag.py", "--project-root", str(tmp_path)]


def _make_result(
    mode: uaip_probe.ProbeMode,
    auth_state: uaip_probe.AuthState,
    status_code: int | None,
    detail: str = "probe detail",
) -> uaip_probe.ProbeResult:
    return uaip_probe.ProbeResult(
        port_listening=None,
        ping_ok=status_code == 200,
        status_code=status_code,
        mode=mode,
        auth_state=auth_state,
        detail=detail,
    )


def _reachable_result() -> uaip_probe.ProbeResult:
    return _make_result(uaip_probe.ProbeMode.FULL_HTTP, uaip_probe.AuthState.REQUIRED_NOT_SENT, 401)


def _unreachable_result() -> uaip_probe.ProbeResult:
    return _make_result(uaip_probe.ProbeMode.UNKNOWN, uaip_probe.AuthState.UNKNOWN, None)


def _forbidden(*args, **kwargs) -> None:
    raise AssertionError(
        "A network probe ran after argument validation should have rejected "
        "the input first."
    )


# ---------------------------------------------------------------------------
# Exit code contract - 0 / 1 / 2.
# ---------------------------------------------------------------------------


def test_exit_0_when_probe_result_is_reachable(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "argv", _base_argv(tmp_path))
    monkeypatch.setattr(diag.uaip_probe, "probe_tcp", lambda *a, **k: True)
    monkeypatch.setattr(diag.uaip_probe, "probe_endpoints", lambda *a, **k: _reachable_result())

    with pytest.raises(SystemExit) as exc_info:
        diag.main()

    assert exc_info.value.code == diag.EXIT_REACHABLE


def test_exit_1_when_probe_result_is_unreachable(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "argv", _base_argv(tmp_path))
    monkeypatch.setattr(diag.uaip_probe, "probe_tcp", lambda *a, **k: False)
    monkeypatch.setattr(diag.uaip_probe, "probe_endpoints", lambda *a, **k: _unreachable_result())

    with pytest.raises(SystemExit) as exc_info:
        diag.main()

    assert exc_info.value.code == diag.EXIT_UNREACHABLE


def test_exit_2_for_non_loopback_host(monkeypatch, tmp_path):
    # Host validation runs before any network call; a probe firing here would
    # mean the argument was accepted, which this test exists to catch.
    monkeypatch.setattr(diag.uaip_probe, "probe_tcp", _forbidden)
    monkeypatch.setattr(diag.uaip_probe, "probe_endpoints", _forbidden)
    monkeypatch.setattr(
        sys,
        "argv",
        ["diag.py", "--project-root", str(tmp_path), "--host", "evil.example.com"],
    )

    with pytest.raises(SystemExit) as exc_info:
        diag.main()

    assert exc_info.value.code == uaip_validation.EXIT_INVALID_ARGUMENTS


def test_exit_2_for_port_out_of_range(monkeypatch, tmp_path):
    monkeypatch.setattr(diag.uaip_probe, "probe_tcp", _forbidden)
    monkeypatch.setattr(diag.uaip_probe, "probe_endpoints", _forbidden)
    monkeypatch.setattr(
        sys, "argv", ["diag.py", "--project-root", str(tmp_path), "--port", "70000"]
    )

    with pytest.raises(SystemExit) as exc_info:
        diag.main()

    assert exc_info.value.code == uaip_validation.EXIT_INVALID_ARGUMENTS


def test_exit_2_for_missing_project_root(monkeypatch, tmp_path):
    missing = tmp_path / "does-not-exist"
    monkeypatch.setattr(diag.uaip_probe, "probe_tcp", _forbidden)
    monkeypatch.setattr(diag.uaip_probe, "probe_endpoints", _forbidden)
    monkeypatch.setattr(sys, "argv", ["diag.py", "--project-root", str(missing)])

    with pytest.raises(SystemExit) as exc_info:
        diag.main()

    assert exc_info.value.code == uaip_validation.EXIT_INVALID_ARGUMENTS


def test_crash_marker_never_affects_exit_code(monkeypatch, tmp_path):
    # Exit code contract: the crash marker never affects the exit code. A
    # present marker alongside an unreachable HTTP probe must still exit 1,
    # not something else derived from the marker.
    uaip_dir = uaip_paths.uaip_dir(tmp_path)
    uaip_dir.mkdir(parents=True)
    (uaip_dir / uaip_crash.CRASH_MARKER_FILENAME).touch()

    monkeypatch.setattr(sys, "argv", _base_argv(tmp_path))
    monkeypatch.setattr(diag.uaip_probe, "probe_tcp", lambda *a, **k: False)
    monkeypatch.setattr(diag.uaip_probe, "probe_endpoints", lambda *a, **k: _unreachable_result())

    with pytest.raises(SystemExit) as exc_info:
        diag.main()

    assert exc_info.value.code == diag.EXIT_UNREACHABLE


# ---------------------------------------------------------------------------
# Report header.
# ---------------------------------------------------------------------------


def test_report_header_includes_mode_hint_and_project_root(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(sys, "argv", _base_argv(tmp_path))
    monkeypatch.setattr(diag.uaip_probe, "probe_tcp", lambda *a, **k: True)
    monkeypatch.setattr(diag.uaip_probe, "probe_endpoints", lambda *a, **k: _reachable_result())

    with pytest.raises(SystemExit):
        diag.main()

    out = capsys.readouterr().out
    assert "UAIP Diagnostic Report" in out
    assert f"Mode hint    : {uaip_probe.MODE_HINT_AUTO}" in out
    assert f"Project root : {tmp_path.resolve()}" in out


# ---------------------------------------------------------------------------
# Port resolution: explicit --port, else the launch record, else the default.
# Mirrors exec.py's own priority (see uaip_launch_record.resolve_port), minus
# any verification - this tool never authenticates and has no instance proof
# to check the record's port against.
# ---------------------------------------------------------------------------


def test_host_defaults_to_the_literal_ipv4_loopback_address(monkeypatch, tmp_path):
    # Not "localhost": resolving it tries the IPv6 loopback (::1) first,
    # which a real editor never answers on, costing a refused-connection
    # retry on every probe this tool makes.
    tcp_calls: list[tuple] = []

    def _probe_tcp(*args, **kwargs):
        tcp_calls.append(args)
        return True

    monkeypatch.setattr(sys, "argv", _base_argv(tmp_path))
    monkeypatch.setattr(diag.uaip_probe, "probe_tcp", _probe_tcp)
    monkeypatch.setattr(diag.uaip_probe, "probe_endpoints", lambda *a, **k: _reachable_result())

    with pytest.raises(SystemExit):
        diag.main()

    assert tcp_calls[0][0] == "127.0.0.1"


def test_port_falls_back_to_default_when_no_launch_record(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(sys, "argv", _base_argv(tmp_path))
    monkeypatch.setattr(diag.uaip_probe, "probe_tcp", lambda *a, **k: True)
    monkeypatch.setattr(diag.uaip_probe, "probe_endpoints", lambda *a, **k: _reachable_result())

    with pytest.raises(SystemExit) as exc_info:
        diag.main()

    assert exc_info.value.code == diag.EXIT_REACHABLE
    out = capsys.readouterr().out
    assert f"Port         : {uaip_paths.DEFAULT_EDITOR_PORT}" in out


def test_port_uses_launch_record_when_not_given_explicitly(monkeypatch, tmp_path, capsys):
    uaip_launch_record.write_launch_record(tmp_path, port=9100, scenario_enabled=False)

    tcp_calls: list[tuple] = []
    endpoint_calls: list[tuple] = []

    def _probe_tcp(*args, **kwargs):
        tcp_calls.append(args)
        return True

    def _probe_endpoints(*args, **kwargs):
        endpoint_calls.append(args)
        return _reachable_result()

    monkeypatch.setattr(sys, "argv", _base_argv(tmp_path))
    monkeypatch.setattr(diag.uaip_probe, "probe_tcp", _probe_tcp)
    monkeypatch.setattr(diag.uaip_probe, "probe_endpoints", _probe_endpoints)

    with pytest.raises(SystemExit) as exc_info:
        diag.main()

    assert exc_info.value.code == diag.EXIT_REACHABLE
    assert tcp_calls[0][1] == 9100
    assert endpoint_calls[0][1] == 9100
    out = capsys.readouterr().out
    assert "Port         : 9100" in out


def test_explicit_port_overrides_launch_record(monkeypatch, tmp_path, capsys):
    uaip_launch_record.write_launch_record(tmp_path, port=9100, scenario_enabled=False)

    tcp_calls: list[tuple] = []

    def _probe_tcp(*args, **kwargs):
        tcp_calls.append(args)
        return True

    monkeypatch.setattr(
        sys, "argv", ["diag.py", "--project-root", str(tmp_path), "--port", "9200"]
    )
    monkeypatch.setattr(diag.uaip_probe, "probe_tcp", _probe_tcp)
    monkeypatch.setattr(diag.uaip_probe, "probe_endpoints", lambda *a, **k: _reachable_result())

    with pytest.raises(SystemExit) as exc_info:
        diag.main()

    assert exc_info.value.code == diag.EXIT_REACHABLE
    assert tcp_calls[0][1] == 9200
    out = capsys.readouterr().out
    assert "Port         : 9200" in out


# ---------------------------------------------------------------------------
# Literal report wording, per branch case.
# ---------------------------------------------------------------------------


def test_report_case1_mcp_mode(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(sys, "argv", _base_argv(tmp_path))
    monkeypatch.setattr(diag.uaip_probe, "probe_tcp", lambda *a, **k: True)
    monkeypatch.setattr(
        diag.uaip_probe,
        "probe_endpoints",
        lambda *a, **k: _make_result(uaip_probe.ProbeMode.MCP_ONLY, uaip_probe.AuthState.PASSED, 200),
    )

    with pytest.raises(SystemExit) as exc_info:
        diag.main()

    assert exc_info.value.code == diag.EXIT_REACHABLE
    out = capsys.readouterr().out
    assert "[OK] HTTP Server:" in out
    assert "mode=mcp" in out
    assert "the request got through the authorisation layer" in out


def test_report_case2_http_mode_auth_required_not_sent(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(sys, "argv", _base_argv(tmp_path))
    monkeypatch.setattr(diag.uaip_probe, "probe_tcp", lambda *a, **k: True)
    monkeypatch.setattr(
        diag.uaip_probe,
        "probe_endpoints",
        lambda *a, **k: _make_result(
            uaip_probe.ProbeMode.FULL_HTTP, uaip_probe.AuthState.REQUIRED_NOT_SENT, 401
        ),
    )

    with pytest.raises(SystemExit) as exc_info:
        diag.main()

    assert exc_info.value.code == diag.EXIT_REACHABLE
    out = capsys.readouterr().out
    assert "[OK] HTTP Server:" in out
    assert "mode=http" in out
    assert "required, not sent" in out


def test_report_case3_auth_not_enforced(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(sys, "argv", _base_argv(tmp_path))
    monkeypatch.setattr(diag.uaip_probe, "probe_tcp", lambda *a, **k: True)
    monkeypatch.setattr(
        diag.uaip_probe,
        "probe_endpoints",
        lambda *a, **k: _make_result(
            uaip_probe.ProbeMode.FULL_HTTP, uaip_probe.AuthState.NOT_ENFORCED, 200
        ),
    )

    with pytest.raises(SystemExit) as exc_info:
        diag.main()

    assert exc_info.value.code == diag.EXIT_REACHABLE
    out = capsys.readouterr().out
    assert "mode=http" in out
    assert "not enforced" in out


def test_report_case4_host_rejected(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(sys, "argv", _base_argv(tmp_path))
    monkeypatch.setattr(diag.uaip_probe, "probe_tcp", lambda *a, **k: True)
    monkeypatch.setattr(
        diag.uaip_probe,
        "probe_endpoints",
        lambda *a, **k: _make_result(uaip_probe.ProbeMode.MCP_ONLY, uaip_probe.AuthState.REJECTED, 403),
    )

    with pytest.raises(SystemExit) as exc_info:
        diag.main()

    assert exc_info.value.code == diag.EXIT_REACHABLE
    out = capsys.readouterr().out
    assert "mode=mcp" in out
    assert "rejected (the localhost guard" in out


def test_report_case6_mode_undetermined(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(sys, "argv", _base_argv(tmp_path))
    monkeypatch.setattr(diag.uaip_probe, "probe_tcp", lambda *a, **k: True)
    monkeypatch.setattr(
        diag.uaip_probe,
        "probe_endpoints",
        lambda *a, **k: _make_result(uaip_probe.ProbeMode.UNKNOWN, uaip_probe.AuthState.UNKNOWN, 415),
    )

    with pytest.raises(SystemExit) as exc_info:
        diag.main()

    # Still exit 0: a status line came back, whatever the code.
    assert exc_info.value.code == diag.EXIT_REACHABLE
    out = capsys.readouterr().out
    assert "[OK] HTTP Server:" in out
    assert "mode=undetermined" in out


def test_report_case7_tcp_port_undetermined_with_reachable_editor(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(sys, "argv", _base_argv(tmp_path))
    monkeypatch.setattr(diag.uaip_probe, "probe_tcp", lambda *a, **k: None)
    monkeypatch.setattr(diag.uaip_probe, "probe_endpoints", lambda *a, **k: _reachable_result())

    with pytest.raises(SystemExit) as exc_info:
        diag.main()

    assert exc_info.value.code == diag.EXIT_REACHABLE
    out = capsys.readouterr().out
    assert "[UNKNOWN] TCP Port:" in out


def test_report_case12_stale_crash_marker_with_listening_port(monkeypatch, tmp_path, capsys):
    uaip_dir = uaip_paths.uaip_dir(tmp_path)
    uaip_dir.mkdir(parents=True)
    (uaip_dir / uaip_crash.CRASH_MARKER_FILENAME).touch()

    monkeypatch.setattr(sys, "argv", _base_argv(tmp_path))
    monkeypatch.setattr(diag.uaip_probe, "probe_tcp", lambda *a, **k: True)
    monkeypatch.setattr(diag.uaip_probe, "probe_endpoints", lambda *a, **k: _reachable_result())

    with pytest.raises(SystemExit) as exc_info:
        diag.main()

    assert exc_info.value.code == diag.EXIT_REACHABLE
    out = capsys.readouterr().out
    assert "[LISTENING] TCP Port:" in out
    assert "[PRESENT] Crash Marker:" in out
    assert "stale" in out


# ---------------------------------------------------------------------------
# probe_tcp()'s undecidable (None) outcome: displayed as unknown, and never
# used as evidence either way for the exit code (which comes from the HTTP
# probe alone). test_report_case7_* above shows None does not force exit 1;
# this test shows the symmetric half, that it does not force exit 0 either.
# ---------------------------------------------------------------------------


def test_tcp_probe_none_does_not_grant_reachability(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(sys, "argv", _base_argv(tmp_path))
    monkeypatch.setattr(diag.uaip_probe, "probe_tcp", lambda *a, **k: None)
    monkeypatch.setattr(diag.uaip_probe, "probe_endpoints", lambda *a, **k: _unreachable_result())

    with pytest.raises(SystemExit) as exc_info:
        diag.main()

    assert exc_info.value.code == diag.EXIT_UNREACHABLE
    out = capsys.readouterr().out
    assert "[UNKNOWN] TCP Port:" in out
