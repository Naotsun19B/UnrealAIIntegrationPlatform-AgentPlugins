# Copyright 2026 Naotsun. Licensed under the MIT License.

"""
UAIP Diagnostic Tool: prints a unified status report of the UAIP environment.

Checks:
  1. TCP port state (listening / not listening / undecidable)
  2. HTTP endpoint reachability, transport mode and auth state (uaip_probe)
  3. .crashmarker presence
  4. Latest CrashDiagnostics.txt

The crash marker and the TCP port state are reported side by side rather than
combined into a single verdict. As uaip_crash.is_crash_marker_present's
docstring explains, the marker's age is not a reliable signal by itself -
only "marker present AND port not listening" points at a crash. This tool
states that relationship in the Crash Marker section's detail instead of
asserting it outright; uaip_watchdog.py is the process that does draw that
conclusion, for automated monitoring.

This tool never reads a token file and never sends a credential: uaip_paths.py
is the sole owner of that responsibility in this tool set (see its module
docstring). A diagnostic that authenticated itself would report "healthy" for
an editor whose credential check is the very thing a diagnosis needs to
observe.
"""

import argparse
import datetime
import os
import sys
from pathlib import Path

import uaip_crash
import uaip_launch_record
import uaip_paths
import uaip_probe
import uaip_validation

# Exit code contract: a probe outcome can only produce these two codes.
# Argument errors exit with uaip_validation.EXIT_INVALID_ARGUMENTS (2)
# instead, via _fail().
EXIT_REACHABLE = 0
EXIT_UNREACHABLE = 1

_MODE_LABELS: dict[uaip_probe.ProbeMode, str] = {
    uaip_probe.ProbeMode.FULL_HTTP: "http",
    uaip_probe.ProbeMode.MCP_ONLY: "mcp",
    uaip_probe.ProbeMode.UNKNOWN: "undetermined",
}

_AUTH_STATE_LABELS: dict[uaip_probe.AuthState, str] = {
    uaip_probe.AuthState.PASSED: "passed (the request got through the authorisation layer)",
    uaip_probe.AuthState.REJECTED: "rejected (the localhost guard refused the request; check --host)",
    uaip_probe.AuthState.REQUIRED_NOT_SENT: "required, not sent (this probe never sends a credential)",
    uaip_probe.AuthState.NOT_ENFORCED: "not enforced (authentication may be disabled on this editor)",
    uaip_probe.AuthState.UNKNOWN: "undetermined",
}


def _fail(message: str) -> None:
    """Print a one-line reason and terminate with the argument-error status.

    Mirrors uaip_validation._fail (same prefix, same exit code). Not imported
    from there because that name is private to uaip_validation; see
    uaip_paths.py's own copy of this helper for the same rationale.
    """
    print(f"ERROR: {message}", file=sys.stderr)
    raise SystemExit(uaip_validation.EXIT_INVALID_ARGUMENTS)


def _assert_port_in_range(port: int) -> None:
    """Terminate with status 2 unless `port` is a valid TCP port number."""
    if not (1 <= port <= 65535):
        _fail(f"Port {port} is out of range. Expected a value in 1-65535.")


def _tcp_port_status(host: str, port: int, port_listening: bool | None) -> tuple[str, str]:
    """Describe the outcome of the TCP probe for the 'TCP Port' section.

    port_listening is the three-valued result of uaip_probe.probe_tcp(): an
    unexpected OSError is reported as undecidable here rather than rounded
    into either direction, so a diagnostic never manufactures false
    reachability evidence out of an ambiguous probe.
    """
    if port_listening is True:
        return "LISTENING", f"port {port} on {host} accepted a TCP connection"
    if port_listening is False:
        return "NOT LISTENING", f"port {port} on {host} refused a TCP connection"
    return "UNKNOWN", (
        f"could not determine whether port {port} on {host} is listening "
        "(the probe hit an unexpected OSError)"
    )


def _http_server_status(result: uaip_probe.ProbeResult) -> tuple[str, str]:
    """Describe the outcome of the endpoint probe for the 'HTTP Server' section.

    Status is driven by result.reachable (an HTTP status line came back at
    all), never by result.ping_ok (HTTP 200) - an editor that requires a
    credential answers every unauthenticated probe with 401, so gating on
    ping_ok would make 'reachable' structurally unreachable for that editor.
    """
    status = "OK" if result.reachable else "UNREACHABLE"
    mode_label = _MODE_LABELS[result.mode]
    auth_label = _AUTH_STATE_LABELS[result.auth_state]
    detail = f"mode={mode_label}, auth_state={auth_label}; {result.detail}"
    return status, detail


def _crash_marker_status(marker_present: bool, port_listening: bool | None) -> tuple[str, str]:
    """Describe .crashmarker for the 'Crash Marker' section.

    Presence alone is not a verdict; see uaip_crash.is_crash_marker_present.
    Only when the TCP probe confirmed the port is not listening does a
    present marker point at the current session having crashed - when the
    port is listening the marker is stale, and when the port state itself
    could not be determined neither reading can be asserted.
    """
    if not marker_present:
        return "ABSENT", ".crashmarker not present"

    if port_listening is True:
        return "PRESENT", (
            ".crashmarker found, but the port is currently accepting connections; "
            "this is a stale trace left over from an earlier session, not evidence "
            "that the running editor crashed"
        )
    if port_listening is False:
        return "PRESENT", ".crashmarker found (UE crash hook fired) and the port is not listening"

    return "PRESENT", (
        ".crashmarker found, but the TCP port state is undetermined, so its "
        "relevance to a crash could not be confirmed"
    )


def _crash_diagnostics_status(project_root: Path) -> tuple[str, str]:
    """Describe the latest CrashDiagnostics.txt for the 'Crash Diagnostics' section."""
    path = uaip_crash.find_latest_crash_diagnostics(project_root)
    if path is None:
        return "NONE", "no CrashDiagnostics.txt found under Saved/Crashes"

    summary = uaip_crash.summarize_crash_diagnostics(path)
    if summary is None:
        return "INFO", f"{path} (none of its lines matched the known manifest fields)"

    lines = summary.splitlines()
    if len(lines) == 1:
        detail = lines[0]
    else:
        detail = f"{lines[0]} (+{len(lines) - 1} more line(s); see the file for the full manifest)"
    return "INFO", f"{path}: {detail}"


def print_section(title: str, status: str, detail: str) -> None:
    print(f"[{status}] {title}: {detail}")


def main() -> None:
    uaip_validation.use_utf8_console_streams()
    parser = argparse.ArgumentParser(description="UAIP Diagnostic Tool")
    parser.add_argument(
        "--project-root",
        default=None,
        help="Absolute path to UE project root (default: current directory)",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help=(
            "UAIP HTTP host (default: 127.0.0.1, not localhost - resolving "
            "'localhost' tries the IPv6 loopback first, which the editor "
            "never answers on, costing a refused-connection retry on every "
            "probe). Must be a loopback address."
        ),
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help=(
            "UAIP HTTP port. Without it, the port recorded by /uaip:launch is "
            f"used, then {uaip_paths.DEFAULT_EDITOR_PORT}."
        ),
    )
    parser.add_argument(
        "--mode",
        choices=uaip_probe.MODE_HINT_CHOICES,
        default=uaip_probe.MODE_HINT_AUTO,
        help=(
            "Pin the endpoint probe to a known transport mode instead of "
            "detecting it (default: auto). A pinned probe costs one request "
            "instead of up to two."
        ),
    )
    args = parser.parse_args()

    # Argument validation: host, then project root (the port priority below
    # needs it to read the launch record), then the resolved port's range.
    # None of these send a single byte over the network.
    uaip_validation.assert_loopback_host(args.host)

    project_root = Path(args.project_root or os.path.abspath(".")).resolve()
    if not project_root.is_dir():
        _fail(f"Project root {project_root} does not exist or is not a directory.")

    # Value-only priority, no verification: an explicit --port, else the port
    # /uaip:launch last recorded, else the well-known default. This tool never
    # authenticates (see the module docstring), so there is no instance proof
    # to check the record's port against before using it.
    port = uaip_launch_record.resolve_port(args.port, project_root)
    _assert_port_in_range(port)

    uaip_dir = uaip_paths.uaip_dir(project_root)
    mode_hint = uaip_probe.parse_mode_hint(args.mode)

    print("=" * 60)
    print("UAIP Diagnostic Report")
    print(f"Project root : {project_root}")
    print(f"UAIP dir     : {uaip_dir}")
    print(f"Port         : {port}")
    print(f"Mode hint    : {args.mode}")
    print(f"Time (UTC)   : {datetime.datetime.now(datetime.timezone.utc).isoformat()}")
    print("=" * 60)
    print()

    # TCP probe first: the Crash Marker section below reads its result to
    # decide whether a present marker is trustworthy evidence of a crash.
    port_listening = uaip_probe.probe_tcp(args.host, port, uaip_probe.PROBE_TCP_TIMEOUT_SECONDS)

    # Endpoint probe: detects transport mode and auth state without sending a
    # credential (see the module docstring above).
    result = uaip_probe.probe_endpoints(args.host, port, mode_hint=mode_hint)
    print_section("HTTP Server", *_http_server_status(result))

    print_section("TCP Port", *_tcp_port_status(args.host, port, port_listening))

    marker_present = uaip_crash.is_crash_marker_present(uaip_dir)
    print_section("Crash Marker", *_crash_marker_status(marker_present, port_listening))

    print_section("Crash Diagnostics", *_crash_diagnostics_status(project_root))

    print()
    print("=" * 60)

    # Exit code contract: the crash marker never affects the exit code. It is
    # a trace of a past crash, not a statement about current reachability,
    # and folding the two into one code invites exactly the kind of
    # misdiagnosis this tool exists to prevent.
    sys.exit(EXIT_REACHABLE if result.reachable else EXIT_UNREACHABLE)


if __name__ == "__main__":
    main()
