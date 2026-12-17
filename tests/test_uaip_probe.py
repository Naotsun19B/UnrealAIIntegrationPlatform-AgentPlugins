# Copyright 2026 Naotsun. Licensed under the MIT License.

"""Unit tests for uaip_probe.py.

Covers probe_tcp()'s three-valued outcome, every branch of the mode-detection
decision table (including both follow-up triggers and every follow-up
outcome), parse_mode_hint(), and this module's own share of the
token-leak-guard invariants: detail-string redaction of context-qualified
hex, that Authorization is never sent (header or URL), that Content-Type is
always attached, that the probe path never reaches token resolution, and
that a detail string is bounded, single-line, and cannot forge a report
prefix.

probe_endpoints() is exercised without any real socket: uaip_validation.open_local
is monkeypatched to a scripted double that either returns a fake response or
raises the same exception types urllib would raise, which lets every branch
of the decision table be reached deterministically and in well under a
second. probe_tcp()'s True branch is checked against one real, short-lived
loopback listening socket, because that is the one observation a mock cannot
stand in for without duplicating socket.create_connection's own logic.
"""

from __future__ import annotations

import builtins
import io
import socket
import urllib.error
import urllib.request

import pytest

import uaip_probe as P
import uaip_validation as V


# ---------------------------------------------------------------------------
# Test doubles for the HTTP layer probe_endpoints() drives.
# ---------------------------------------------------------------------------


class _FakeResponse:
    """Stand-in for the context manager urllib.request.urlopen() returns."""

    def __init__(self, status: int):
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        del exc_type, exc, tb
        return False


def _http_error(status: int, body: bytes = b"") -> urllib.error.HTTPError:
    """Build a real HTTPError, so _read_error_text()'s error.read() works."""
    return urllib.error.HTTPError(
        "http://127.0.0.1:8765/probe", status, "status", None, io.BytesIO(body)
    )


def _scripted_open_local(outcomes):
    """Return (fake_open_local, calls). Each call consumes the next outcome.

    An outcome that is an exception instance is raised; anything else is
    returned as-is (a _FakeResponse for a 2xx observation).
    """
    calls: list[urllib.request.Request] = []
    iterator = iter(outcomes)

    def _fake_open_local(request: urllib.request.Request, timeout: float):
        del timeout
        calls.append(request)
        outcome = next(iterator)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    return _fake_open_local, calls


def _patch_open_local(monkeypatch, outcomes) -> list[urllib.request.Request]:
    fake, calls = _scripted_open_local(outcomes)
    monkeypatch.setattr(V, "open_local", fake)
    return calls


# ---------------------------------------------------------------------------
# probe_tcp: three-valued outcome
# ---------------------------------------------------------------------------


def test_probe_tcp_true_when_listening():
    server_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server_socket.bind(("127.0.0.1", 0))
    server_socket.listen(1)
    try:
        host, port = server_socket.getsockname()
        assert P.probe_tcp(host, port, timeout=1.0) is True
    finally:
        server_socket.close()


def test_probe_tcp_false_on_connection_refused(monkeypatch):
    def _raise_refused(address, timeout):
        del address, timeout
        raise ConnectionRefusedError()

    monkeypatch.setattr(P.socket, "create_connection", _raise_refused)
    assert P.probe_tcp("127.0.0.1", 1, timeout=0.1) is False


def test_probe_tcp_false_on_timeout_error(monkeypatch):
    # TimeoutError derives from OSError; this proves the except clause order
    # in probe_tcp() actually catches it before the generic OSError clause.
    def _raise_timeout(address, timeout):
        del address, timeout
        raise TimeoutError()

    monkeypatch.setattr(P.socket, "create_connection", _raise_timeout)
    assert P.probe_tcp("127.0.0.1", 1, timeout=0.1) is False


def test_probe_tcp_none_on_undecidable_os_error(monkeypatch):
    # Any OSError other than ConnectionRefusedError / TimeoutError is
    # reported as undecidable, not rounded up to True or down to False.
    def _raise_other(address, timeout):
        del address, timeout
        raise OSError(113, "no route to host")

    monkeypatch.setattr(P.socket, "create_connection", _raise_other)
    assert P.probe_tcp("127.0.0.1", 1, timeout=0.1) is None


def test_probe_tcp_normalizes_bracketed_ipv6_host(monkeypatch):
    captured = {}

    def _fake_create_connection(address, timeout):
        del timeout
        captured["address"] = address
        raise ConnectionRefusedError()

    monkeypatch.setattr(P.socket, "create_connection", _fake_create_connection)
    P.probe_tcp("[::1]", 8765, timeout=0.1)
    assert captured["address"] == ("::1", 8765)


# ---------------------------------------------------------------------------
# parse_mode_hint
# ---------------------------------------------------------------------------


def test_parse_mode_hint_auto_is_none():
    assert P.parse_mode_hint(P.MODE_HINT_AUTO) is None


def test_parse_mode_hint_http():
    assert P.parse_mode_hint("http") is P.ProbeMode.FULL_HTTP


def test_parse_mode_hint_mcp():
    assert P.parse_mode_hint("mcp") is P.ProbeMode.MCP_ONLY


def test_parse_mode_hint_rejects_unknown_value():
    with pytest.raises(ValueError):
        P.parse_mode_hint("bogus")


# ---------------------------------------------------------------------------
# probe_endpoints(): mode-detection table, auto mode (mode_hint=None)
# ---------------------------------------------------------------------------


def test_probe_endpoints_mcp_200_is_mcp_only_passed(monkeypatch):
    calls = _patch_open_local(monkeypatch, [_FakeResponse(200)])
    result = P.probe_endpoints("127.0.0.1", 8765)
    assert result.mode is P.ProbeMode.MCP_ONLY
    assert result.auth_state is P.AuthState.PASSED
    assert result.status_code == 200
    assert result.reachable is True
    assert len(calls) == 1


def test_probe_endpoints_mcp_403_is_mcp_only_rejected(monkeypatch):
    calls = _patch_open_local(monkeypatch, [_http_error(403)])
    result = P.probe_endpoints("127.0.0.1", 8765)
    assert result.mode is P.ProbeMode.MCP_ONLY
    assert result.auth_state is P.AuthState.REJECTED
    assert result.reachable is True
    assert len(calls) == 1


def test_probe_endpoints_mcp_401_is_full_http_required_not_sent(monkeypatch):
    calls = _patch_open_local(monkeypatch, [_http_error(401)])
    result = P.probe_endpoints("127.0.0.1", 8765)
    assert result.mode is P.ProbeMode.FULL_HTTP
    assert result.auth_state is P.AuthState.REQUIRED_NOT_SENT
    assert result.reachable is True
    assert len(calls) == 1


def test_probe_endpoints_mcp_415_is_unknown(monkeypatch):
    calls = _patch_open_local(monkeypatch, [_http_error(415)])
    result = P.probe_endpoints("127.0.0.1", 8765)
    assert result.mode is P.ProbeMode.UNKNOWN
    assert result.auth_state is P.AuthState.UNKNOWN
    assert result.reachable is True
    assert len(calls) == 1


def test_probe_endpoints_mcp_unlisted_status_is_unknown(monkeypatch):
    calls = _patch_open_local(monkeypatch, [_http_error(500)])
    result = P.probe_endpoints("127.0.0.1", 8765)
    assert result.mode is P.ProbeMode.UNKNOWN
    assert result.auth_state is P.AuthState.UNKNOWN
    assert result.reachable is True
    assert len(calls) == 1


def test_probe_endpoints_mcp_transport_failure_is_unreachable(monkeypatch):
    calls = _patch_open_local(monkeypatch, [urllib.error.URLError("connection refused")])
    result = P.probe_endpoints("127.0.0.1", 8765)
    assert result.mode is P.ProbeMode.UNKNOWN
    assert result.auth_state is P.AuthState.UNKNOWN
    assert result.status_code is None
    assert result.reachable is False
    assert len(calls) == 1


@pytest.mark.parametrize("follow_up_status_code", [404, 405])
@pytest.mark.parametrize(
    "follow_up_outcome, expected_mode, expected_auth",
    [
        (200, P.ProbeMode.FULL_HTTP, P.AuthState.NOT_ENFORCED),
        (401, P.ProbeMode.FULL_HTTP, P.AuthState.REQUIRED_NOT_SENT),
        (500, P.ProbeMode.UNKNOWN, P.AuthState.UNKNOWN),
    ],
)
def test_probe_endpoints_mcp_404_405_follow_up_to_health(
    monkeypatch, follow_up_status_code, follow_up_outcome, expected_mode, expected_auth
):
    first = _http_error(follow_up_status_code)
    second = (
        _FakeResponse(follow_up_outcome)
        if follow_up_outcome == 200
        else _http_error(follow_up_outcome)
    )
    calls = _patch_open_local(monkeypatch, [first, second])

    result = P.probe_endpoints("127.0.0.1", 8765)

    assert result.mode is expected_mode
    assert result.auth_state is expected_auth
    assert result.reachable is True
    assert len(calls) == 2
    assert calls[0].full_url.endswith(P.PATH_MCP)
    assert calls[1].full_url.endswith(P.PATH_HEALTH)


@pytest.mark.parametrize("first_status_code", [404, 405])
def test_probe_endpoints_auto_follow_up_health_404_is_unknown_without_mcp_only_hint(
    monkeypatch, first_status_code
):
    # POST /mcp already answered (with 404 or 405), which already rules out an
    # MCP-only editor. The follow-up GET /uaip/health also answering 404 must
    # not resurrect that already-ruled-out guess in the detail text - see the
    # 'auto の追試' row of the design table.
    calls = _patch_open_local(
        monkeypatch, [_http_error(first_status_code), _http_error(404)]
    )
    result = P.probe_endpoints("127.0.0.1", 8765)
    assert result.mode is P.ProbeMode.UNKNOWN
    assert result.auth_state is P.AuthState.UNKNOWN
    assert len(calls) == 2
    assert "another process" in result.detail
    assert "route binding" in result.detail
    assert "MCP-only" not in result.detail


def test_probe_endpoints_hint_full_http_404_detail_still_suggests_mcp_only(monkeypatch):
    # Contrast with the auto-follow-up test above: when the caller pinned the
    # mode to 'http', POST /mcp was never tried, so the MCP-only guess is
    # still the best available lead for this route and must be kept.
    calls = _patch_open_local(monkeypatch, [_http_error(404)])
    result = P.probe_endpoints("127.0.0.1", 8765, mode_hint=P.ProbeMode.FULL_HTTP)
    assert result.mode is P.ProbeMode.UNKNOWN
    assert result.auth_state is P.AuthState.UNKNOWN
    assert len(calls) == 1
    assert "MCP-only" in result.detail


def test_probe_endpoints_follow_up_transport_failure_keeps_first_status(monkeypatch):
    # The follow-up itself never gets a status line, but the first request
    # did - the port demonstrably spoke HTTP, so reachable stays True and the
    # 404 status is kept rather than being discarded to None.
    calls = _patch_open_local(
        monkeypatch, [_http_error(404), urllib.error.URLError("reset")]
    )
    result = P.probe_endpoints("127.0.0.1", 8765)
    assert result.mode is P.ProbeMode.UNKNOWN
    assert result.auth_state is P.AuthState.UNKNOWN
    assert result.status_code == 404
    assert result.reachable is True
    assert len(calls) == 2


# ---------------------------------------------------------------------------
# probe_endpoints(): hint-pinned modes always cost exactly one request
# ---------------------------------------------------------------------------


def test_probe_endpoints_hint_mcp_only_costs_one_request_on_success(monkeypatch):
    calls = _patch_open_local(monkeypatch, [_FakeResponse(200)])
    result = P.probe_endpoints("127.0.0.1", 8765, mode_hint=P.ProbeMode.MCP_ONLY)
    assert result.mode is P.ProbeMode.MCP_ONLY
    assert len(calls) == 1
    assert "the caller expected" not in result.detail


def test_probe_endpoints_hint_mcp_only_never_follows_up_on_404(monkeypatch):
    # A pinned hint is one request by contract, even when the response would
    # otherwise trigger the auto-mode follow-up.
    calls = _patch_open_local(monkeypatch, [_http_error(404)])
    result = P.probe_endpoints("127.0.0.1", 8765, mode_hint=P.ProbeMode.MCP_ONLY)
    assert result.mode is P.ProbeMode.UNKNOWN
    assert result.auth_state is P.AuthState.UNKNOWN
    assert result.reachable is True
    assert len(calls) == 1
    assert P._NO_FOLLOW_UP_NOTE in result.detail


def test_probe_endpoints_hint_mcp_only_never_follows_up_on_405(monkeypatch):
    calls = _patch_open_local(monkeypatch, [_http_error(405)])
    result = P.probe_endpoints("127.0.0.1", 8765, mode_hint=P.ProbeMode.MCP_ONLY)
    assert result.mode is P.ProbeMode.UNKNOWN
    assert len(calls) == 1


def test_probe_endpoints_hint_mcp_only_warns_when_measured_mode_disagrees(monkeypatch):
    # The hint is an optimisation, not a source of truth: the measured value
    # wins, and the disagreement is stated in detail rather than hidden.
    calls = _patch_open_local(monkeypatch, [_http_error(401)])
    result = P.probe_endpoints("127.0.0.1", 8765, mode_hint=P.ProbeMode.MCP_ONLY)
    assert result.mode is P.ProbeMode.FULL_HTTP
    assert len(calls) == 1
    assert "the caller expected mode 'mcp'" in result.detail


def test_probe_endpoints_hint_full_http_costs_one_request(monkeypatch):
    calls = _patch_open_local(monkeypatch, [_FakeResponse(200)])
    result = P.probe_endpoints("127.0.0.1", 8765, mode_hint=P.ProbeMode.FULL_HTTP)
    assert result.mode is P.ProbeMode.FULL_HTTP
    assert result.auth_state is P.AuthState.NOT_ENFORCED
    assert len(calls) == 1
    assert calls[0].full_url.endswith(P.PATH_HEALTH)
    assert calls[0].get_method() == "GET"


def test_probe_endpoints_hint_full_http_401(monkeypatch):
    calls = _patch_open_local(monkeypatch, [_http_error(401)])
    result = P.probe_endpoints("127.0.0.1", 8765, mode_hint=P.ProbeMode.FULL_HTTP)
    assert result.mode is P.ProbeMode.FULL_HTTP
    assert result.auth_state is P.AuthState.REQUIRED_NOT_SENT
    assert len(calls) == 1


def test_probe_endpoints_hint_full_http_404_is_unknown_not_mcp_only(monkeypatch):
    # A pinned 'http' hint applies the follow-up table as the whole
    # detection; a 404 there is UNKNOWN, not a reason to try /mcp.
    calls = _patch_open_local(monkeypatch, [_http_error(404)])
    result = P.probe_endpoints("127.0.0.1", 8765, mode_hint=P.ProbeMode.FULL_HTTP)
    assert result.mode is P.ProbeMode.UNKNOWN
    assert result.auth_state is P.AuthState.UNKNOWN
    assert len(calls) == 1


# ---------------------------------------------------------------------------
# Authorization is never sent, in a header or in the URL
# ---------------------------------------------------------------------------


def test_probe_endpoints_never_sends_authorization_header(monkeypatch):
    calls = _patch_open_local(monkeypatch, [_FakeResponse(200)])
    P.probe_endpoints("127.0.0.1", 8765)
    request = calls[0]
    assert request.get_header("Authorization") is None
    assert not any(key.lower() == "authorization" for key in request.headers)
    assert "authorization" not in request.full_url.lower()


def test_probe_endpoints_never_sends_authorization_on_follow_up(monkeypatch):
    calls = _patch_open_local(monkeypatch, [_http_error(404), _FakeResponse(200)])
    P.probe_endpoints("127.0.0.1", 8765)
    for request in calls:
        assert request.get_header("Authorization") is None
        assert "authorization" not in request.full_url.lower()


# ---------------------------------------------------------------------------
# Content-Type is always attached
# ---------------------------------------------------------------------------


def test_probe_endpoints_mcp_request_always_has_content_type(monkeypatch):
    calls = _patch_open_local(monkeypatch, [_FakeResponse(200)])
    P.probe_endpoints("127.0.0.1", 8765)
    # urllib capitalises header keys, so this is read the same way the
    # module's own code reads it: via get_header(), not headers[...].
    assert calls[0].get_header("Content-type") == P.CONTENT_TYPE_JSON


def test_probe_endpoints_health_request_always_has_content_type(monkeypatch):
    calls = _patch_open_local(monkeypatch, [_FakeResponse(200)])
    P.probe_endpoints("127.0.0.1", 8765, mode_hint=P.ProbeMode.FULL_HTTP)
    assert calls[0].get_header("Content-type") == P.CONTENT_TYPE_JSON


def test_probe_endpoints_follow_up_request_also_has_content_type(monkeypatch):
    calls = _patch_open_local(monkeypatch, [_http_error(404), _FakeResponse(200)])
    P.probe_endpoints("127.0.0.1", 8765)
    assert len(calls) == 2
    for request in calls:
        assert request.get_header("Content-type") == P.CONTENT_TYPE_JSON


# ---------------------------------------------------------------------------
# probe_endpoints() never reaches token resolution
# ---------------------------------------------------------------------------


def test_probe_endpoints_never_opens_a_file(monkeypatch):
    calls = _patch_open_local(monkeypatch, [_FakeResponse(200)])

    def _forbidden_open(*args, **kwargs):
        raise AssertionError(
            "probe_endpoints() must never call open(): it never reads a "
            "token file, per this module's own docstring."
        )

    monkeypatch.setattr(builtins, "open", _forbidden_open)
    result = P.probe_endpoints("127.0.0.1", 8765)

    assert result.reachable is True
    assert len(calls) == 1


def test_probe_endpoints_completes_even_if_open_would_fail(monkeypatch):
    # The weaker form of the same guarantee: even if some token-file open()
    # call were reachable and that open() failed, the probe still has to
    # complete normally. Given the stronger guarantee
    # above (open() is never called at all), this also passes trivially -
    # which is itself evidence that the probe path is structurally clear of
    # token resolution.
    calls = _patch_open_local(monkeypatch, [_FakeResponse(200)])

    def _failing_open(*args, **kwargs):
        raise OSError("token file is not readable")

    monkeypatch.setattr(builtins, "open", _failing_open)
    result = P.probe_endpoints("127.0.0.1", 8765)

    assert result.reachable is True
    assert len(calls) == 1


# ---------------------------------------------------------------------------
# _build_detail(): redaction and bounding / anti-forgery
# ---------------------------------------------------------------------------


def test_build_detail_redacts_context_qualified_hex():
    secret_hex = "0123456789abcdef0123456789abcdef"
    foreign_text = f"Authorization: Bearer {secret_hex}"
    detail = P._build_detail(P.STEP_MCP, 401, foreign_text)
    assert secret_hex not in detail
    assert V.REDACTION_PLACEHOLDER in detail


def test_build_detail_redacts_bearer_token_context_without_colon():
    secret_hex = "fedcba9876543210fedcba9876543210"
    foreign_text = f"rejected: bearer {secret_hex} is invalid"
    detail = P._build_detail(P.STEP_MCP, 401, foreign_text)
    assert secret_hex not in detail


def test_build_detail_is_single_line_and_bounded_for_oversized_input():
    foreign_text = "line one\nline two\r\nline three\x07\x01" + ("X" * 10240)
    detail = P._build_detail(P.STEP_HEALTH, 500, foreign_text)
    assert "\n" not in detail
    assert "\r" not in detail
    assert "\x07" not in detail
    assert "\x01" not in detail
    assert len(detail) <= P.MAX_DETAIL_CHARS


def test_build_detail_cannot_forge_a_report_prefix():
    # Square brackets are folded to parentheses before anything else, so
    # foreign text cannot make itself look like a "[STATUS] Title: detail"
    # line the report format uses.
    foreign_text = "[OK] Title: this is not really OK"
    detail = P._build_detail(P.STEP_MCP, 500, foreign_text)
    assert "[OK]" not in detail
    assert "(OK)" in detail


def test_build_detail_no_foreign_text_still_returns_a_bounded_summary():
    detail = P._build_detail(P.STEP_MCP, 200, None)
    assert detail
    assert len(detail) <= P.MAX_DETAIL_CHARS


def test_build_detail_reports_no_status_line_when_status_is_none():
    detail = P._build_detail(P.STEP_MCP, None, "ConnectionRefusedError: refused")
    assert P._NO_RESPONSE_EXPLANATION in detail
