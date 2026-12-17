# Copyright 2026 Naotsun. Licensed under the MIT License.

"""Unit tests for uaip_validation.py.

Covers host validation / URL authority formatting (normalize_host,
assert_loopback_host, format_authority), the two redaction strategies (redact,
redact_value), the send-layer hardening that open_local() provides (no proxy
honoured, no redirect followed), text sanitisation for foreign input
(sanitize_foreign_text), and the bounded JSON reader (load_json_bounded).

Two tests in this file (proxy bypass and redirect refusal) start a short-lived
HTTP server bound to 127.0.0.1 with an OS-assigned ephemeral port. This is not
"network I/O" in the sense a fast, dependency-free test suite rules out - the
server never leaves loopback, accepts exactly one connection per test and is
torn down before the test function returns - so the suite still finishes in
well under a second.
"""

from __future__ import annotations

import http.server
import socket
import threading
import urllib.error
import urllib.request

import pytest

import uaip_validation as V


# ---------------------------------------------------------------------------
# normalize_host
# ---------------------------------------------------------------------------


def test_normalize_host_strips_matched_brackets():
    assert V.normalize_host("[::1]") == "::1"


def test_normalize_host_leaves_bare_ipv6_untouched():
    assert V.normalize_host("::1") == "::1"


def test_normalize_host_leaves_plain_host_untouched():
    assert V.normalize_host("localhost") == "localhost"


def test_normalize_host_strips_short_matched_pair():
    assert V.normalize_host("[a]") == "a"


def test_normalize_host_leaves_half_bracketed_value_malformed():
    # Only a matched pair is removed; a lone leading bracket must not be
    # stripped, or an invalid host would be silently repaired into something
    # the allowlist could accept.
    assert V.normalize_host("[a") == "[a"


def test_normalize_host_leaves_single_bracket_untouched():
    # len(host) >= 2 guards this: a single "[" must not be sliced into "".
    assert V.normalize_host("[") == "["


# ---------------------------------------------------------------------------
# assert_loopback_host
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "::1", "[::1]"])
def test_assert_loopback_host_accepts_every_canonical_spelling(host):
    # Must not raise. This exercises both validation stages against a real
    # getaddrinfo() call, exactly as production code does.
    V.assert_loopback_host(host)


def test_assert_loopback_host_rejects_case_mismatch():
    # The string allowlist is case-sensitive by design.
    with pytest.raises(SystemExit) as exc_info:
        V.assert_loopback_host("LocalHost")
    assert exc_info.value.code == V.EXIT_INVALID_ARGUMENTS


def test_assert_loopback_host_rejects_unknown_host():
    with pytest.raises(SystemExit) as exc_info:
        V.assert_loopback_host("example.com")
    assert exc_info.value.code == V.EXIT_INVALID_ARGUMENTS


def test_assert_loopback_host_rejects_when_resolution_is_not_loopback(monkeypatch):
    # Stage 2: the string passes the allowlist but what it actually resolves
    # to on this machine is not loopback. Faking getaddrinfo() is the only
    # way to exercise this branch deterministically - a real environment
    # where "localhost" resolves off-box is not something a test should rely
    # on existing.
    def _fake_getaddrinfo(host, port):
        del host, port
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))]

    monkeypatch.setattr(V.socket, "getaddrinfo", _fake_getaddrinfo)
    with pytest.raises(SystemExit) as exc_info:
        V.assert_loopback_host("localhost")
    assert exc_info.value.code == V.EXIT_INVALID_ARGUMENTS


def test_assert_loopback_host_rejects_unresolvable_host(monkeypatch):
    def _fake_getaddrinfo(host, port):
        del host, port
        raise socket.gaierror("name or service not known")

    monkeypatch.setattr(V.socket, "getaddrinfo", _fake_getaddrinfo)
    with pytest.raises(SystemExit) as exc_info:
        V.assert_loopback_host("localhost")
    assert exc_info.value.code == V.EXIT_INVALID_ARGUMENTS


def test_assert_loopback_host_rejects_empty_resolution(monkeypatch):
    monkeypatch.setattr(V.socket, "getaddrinfo", lambda host, port: [])
    with pytest.raises(SystemExit) as exc_info:
        V.assert_loopback_host("localhost")
    assert exc_info.value.code == V.EXIT_INVALID_ARGUMENTS


def test_assert_loopback_host_rejects_unexpected_address_family(monkeypatch):
    def _fake_getaddrinfo(host, port):
        del host, port
        # Any family other than AF_INET / AF_INET6.
        return [(999, socket.SOCK_STREAM, 0, "", ("::1", 0))]

    monkeypatch.setattr(V.socket, "getaddrinfo", _fake_getaddrinfo)
    with pytest.raises(SystemExit) as exc_info:
        V.assert_loopback_host("localhost")
    assert exc_info.value.code == V.EXIT_INVALID_ARGUMENTS


def test_assert_loopback_host_rejects_unparsable_address(monkeypatch):
    def _fake_getaddrinfo(host, port):
        del host, port
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("not-an-ip", 0))]

    monkeypatch.setattr(V.socket, "getaddrinfo", _fake_getaddrinfo)
    with pytest.raises(SystemExit) as exc_info:
        V.assert_loopback_host("localhost")
    assert exc_info.value.code == V.EXIT_INVALID_ARGUMENTS


def test_assert_loopback_host_strips_ipv6_scope_suffix(monkeypatch):
    def _fake_getaddrinfo(host, port):
        del host, port
        return [(socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("::1%1", 0, 0, 0))]

    monkeypatch.setattr(V.socket, "getaddrinfo", _fake_getaddrinfo)
    # Must not raise: "::1%1" is loopback once the "%scope" suffix is dropped.
    V.assert_loopback_host("::1")


# ---------------------------------------------------------------------------
# format_authority
# ---------------------------------------------------------------------------


def test_format_authority_plain_host():
    assert V.format_authority("127.0.0.1", 8765) == "127.0.0.1:8765"


def test_format_authority_plain_name():
    assert V.format_authority("localhost", 8765) == "localhost:8765"


def test_format_authority_brackets_bare_ipv6():
    assert V.format_authority("::1", 8765) == "[::1]:8765"


def test_format_authority_brackets_already_bracketed_ipv6():
    # Must go through normalize_host() first, or this would produce the
    # malformed "[[::1]]:8765".
    assert V.format_authority("[::1]", 8765) == "[::1]:8765"


# ---------------------------------------------------------------------------
# redact
# ---------------------------------------------------------------------------


def test_redact_masks_bearer_context():
    secret_hex = "0123456789abcdef0123456789abcdef"
    text = f"Authorization: Bearer {secret_hex}"
    redacted = V.redact(text)
    assert secret_hex not in redacted
    assert V.REDACTION_PLACEHOLDER in redacted


def test_redact_masks_token_context():
    secret_hex = "abcdef0123456789abcdef0123456789"
    text = f"token {secret_hex} was rejected"
    redacted = V.redact(text)
    assert secret_hex not in redacted
    assert V.REDACTION_PLACEHOLDER in redacted


def test_redact_masks_authorization_header_line_case_insensitively():
    secret_hex = "fedcba9876543210fedcba9876543210"
    text = f"AUTHORIZATION: bearer {secret_hex}"
    redacted = V.redact(text)
    assert secret_hex not in redacted


def test_redact_leaves_artifact_id_shaped_hex_alone():
    # A bare 32-hex run with no authentication keyword nearby is also the
    # shape of an ArtifactId / SessionId. redact() must not touch it, or
    # every artifact id in a report would come out masked.
    artifact_id = "8d1403db4896b4742e423cbd9f535f19"
    text = f"ArtifactId: {artifact_id}"
    assert V.redact(text) == text


def test_redact_leaves_bare_hex_run_alone():
    bare_hex = "0123456789abcdef0123456789abcdef"
    assert V.redact(bare_hex) == bare_hex


def test_redact_empty_string_is_a_no_op():
    assert V.redact("") == ""


# ---------------------------------------------------------------------------
# redact_value
# ---------------------------------------------------------------------------


def test_redact_value_masks_every_occurrence():
    secret = "verysecretvalue"
    text = f"first {secret} and second {secret}"
    redacted = V.redact_value(text, secret)
    assert secret not in redacted
    assert redacted.count(V.REDACTION_PLACEHOLDER) == 2


def test_redact_value_is_a_no_op_for_none_secret():
    # A None secret means there is nothing to redact.
    text = "nothing to hide here"
    assert V.redact_value(text, None) == text


def test_redact_value_is_a_no_op_for_empty_secret():
    # An empty secret would otherwise have str.replace() insert the
    # placeholder between every character.
    text = "nothing to hide here"
    assert V.redact_value(text, "") == text


def test_redact_value_is_a_no_op_below_the_minimum_length():
    # A short secret is left alone even when it is present in the text,
    # because masking it would also mask unrelated matches.
    assert V.MIN_REDACTABLE_SECRET_CHARS == 8
    short_secret = "short1"
    text = "the value was short1 today"
    redacted = V.redact_value(text, short_secret)
    assert redacted == text
    assert short_secret in redacted


def test_redact_value_masks_at_the_minimum_length_boundary():
    secret = "12345678"  # exactly MIN_REDACTABLE_SECRET_CHARS
    text = f"token={secret}"
    redacted = V.redact_value(text, secret)
    assert secret not in redacted
    assert V.REDACTION_PLACEHOLDER in redacted


def test_redact_value_empty_text_is_a_no_op():
    assert V.redact_value("", "12345678") == ""


# ---------------------------------------------------------------------------
# open_local: proxy bypass and redirect refusal
# ---------------------------------------------------------------------------


class _RecordingHandler(http.server.BaseHTTPRequestHandler):
    """Loopback test double that records every path it receives.

    Response fields are class attributes so each test can configure a fresh
    subclass (see local_http_server()) without a shared mutable server.
    """

    requests: list[str] = []
    response_status = 200
    response_headers: dict[str, str] = {}
    response_body = b""

    def do_GET(self):  # noqa: N802 - stdlib-mandated method name
        self._handle()

    def do_POST(self):  # noqa: N802
        self._handle()

    def _handle(self):
        type(self).requests.append(self.path)
        self.send_response(self.response_status)
        for key, value in self.response_headers.items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(self.response_body)))
        self.end_headers()
        self.wfile.write(self.response_body)

    def log_message(self, format_, *args):  # noqa: A002 - stdlib signature
        # Silence the default per-request stderr logging; it adds nothing to
        # a test failure and reduces console noise.
        del format_, args


@pytest.fixture
def local_http_server():
    """Start a short-lived loopback HTTP server for exactly one test.

    Yields (host, port, handler_cls). The handler class is a fresh subclass
    per test so response_status / response_headers / response_body can be
    set per-test without leaking into other tests.
    """
    handler_cls = type("RecordingHandler", (_RecordingHandler,), {"requests": []})
    server = http.server.HTTPServer(("127.0.0.1", 0), handler_cls)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.server_address[:2]
        yield host, port, handler_cls
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()


def test_open_local_ignores_proxy_environment_variables(monkeypatch, local_http_server):
    # An exported proxy variable must not be able to route a loopback
    # request through an external host.
    host, port, handler_cls = local_http_server
    monkeypatch.setenv("http_proxy", "http://198.51.100.1:9/")
    monkeypatch.setenv("HTTP_PROXY", "http://198.51.100.1:9/")
    monkeypatch.setenv("ALL_PROXY", "http://198.51.100.1:9/")

    request = urllib.request.Request(f"http://{host}:{port}/uaip/health")
    with V.open_local(request, timeout=2) as response:
        assert response.status == 200

    assert handler_cls.requests == ["/uaip/health"]


def test_no_proxy_handler_is_configured_with_an_empty_proxy_map():
    # A structural companion to the end-to-end check above. See the module's
    # own NOTE: an empty ProxyHandler never appears in _LOCAL_OPENER.handlers
    # (it exposes no scheme-specific *_open methods), so the correct
    # assertion is on the handler instance itself, not on the opener chain.
    assert V._NO_PROXY_HANDLER.proxies == {}
    assert not any(
        isinstance(handler, urllib.request.ProxyHandler)
        for handler in V._LOCAL_OPENER.handlers
    )


def test_open_local_does_not_follow_redirects(monkeypatch, local_http_server):
    # A 302 must not trigger a second request, which is what would carry
    # the Authorization header to whatever host Location points at.
    host, port, handler_cls = local_http_server
    handler_cls.response_status = 302
    handler_cls.response_headers = {"Location": "http://evil.example.com/"}

    request = urllib.request.Request(f"http://{host}:{port}/uaip/health")
    with pytest.raises(urllib.error.HTTPError) as exc_info:
        V.open_local(request, timeout=2)

    assert exc_info.value.code == 302
    assert handler_cls.requests == ["/uaip/health"]


# ---------------------------------------------------------------------------
# sanitize_foreign_text
# ---------------------------------------------------------------------------


def test_sanitize_foreign_text_strips_c0_control_characters_and_del():
    # \r (0x0d) and \n (0x0a) are excluded here: they go through the line-break
    # escape below rather than being dropped, so a mix of the two would make
    # this assertion about stripping ambiguous. See the dedicated line-break
    # test for those two codes.
    control_codes = [code for code in range(0x00, 0x20) if code not in (0x0A, 0x0D)]
    text = "".join(chr(code) for code in control_codes) + "safe" + "\x7f"
    assert V.sanitize_foreign_text(text) == "safe"


def test_sanitize_foreign_text_escapes_every_line_break_spelling():
    text = "line one\nline two\r\nline three\rline four"
    sanitized = V.sanitize_foreign_text(text)
    # No raw newline of any spelling survives; each is folded to the literal
    # two-character escape instead, so the result stays a single line.
    assert "\n" not in sanitized
    assert "\r" not in sanitized
    assert sanitized == "line one\\nline two\\nline three\\nline four"


def test_sanitize_foreign_text_truncates_at_the_default_ceiling():
    text = "x" * (V.MAX_FOREIGN_TEXT_CHARS + 500)
    sanitized = V.sanitize_foreign_text(text)
    assert sanitized.endswith(V._TRUNCATION_SUFFIX)
    assert len(sanitized) == V.MAX_FOREIGN_TEXT_CHARS


@pytest.mark.parametrize(
    "length",
    [
        V.MAX_FOREIGN_TEXT_CHARS - 1,
        V.MAX_FOREIGN_TEXT_CHARS,
        V.MAX_FOREIGN_TEXT_CHARS + 1,
        V.MAX_FOREIGN_TEXT_CHARS * 5,
    ],
)
def test_sanitize_foreign_text_never_exceeds_max_chars_including_the_suffix(length):
    # The ceiling bounds the whole return value, truncation notice included -
    # not just the kept prefix of the foreign text.
    sanitized = V.sanitize_foreign_text("y" * length)
    assert len(sanitized) <= V.MAX_FOREIGN_TEXT_CHARS


def test_sanitize_foreign_text_honours_a_ceiling_smaller_than_the_suffix():
    # keep = max_chars - len(_TRUNCATION_SUFFIX) goes negative here; the
    # ceiling itself must still be honoured instead of raising or overrunning.
    sanitized = V.sanitize_foreign_text("z" * 100, max_chars=3)
    assert len(sanitized) <= 3


def test_sanitize_foreign_text_zero_max_chars_is_empty():
    assert V.sanitize_foreign_text("anything", max_chars=0) == ""


def test_sanitize_foreign_text_negative_max_chars_is_empty():
    assert V.sanitize_foreign_text("anything", max_chars=-5) == ""


def test_sanitize_foreign_text_empty_string_is_a_no_op():
    assert V.sanitize_foreign_text("") == ""


# ---------------------------------------------------------------------------
# load_json_bounded
# ---------------------------------------------------------------------------


def test_load_json_bounded_reads_a_valid_object(tmp_path):
    path = tmp_path / "valid.json"
    path.write_text('{"FileVersion": 3, "EngineAssociation": "5.8"}', encoding="utf-8")
    assert V.load_json_bounded(path) == {
        "FileVersion": 3,
        "EngineAssociation": "5.8",
    }


def test_load_json_bounded_rejects_a_file_over_the_byte_ceiling(tmp_path):
    # A syntactically valid object that is still over the ceiling: the size
    # check has to reject it before json.loads() ever gets a chance to run.
    path = tmp_path / "huge.json"
    padding = "x" * (V.MAX_JSON_BYTES + 1)
    path.write_text(f'{{"padding": "{padding}"}}', encoding="utf-8")

    with pytest.raises(SystemExit) as exc_info:
        V.load_json_bounded(path)
    assert exc_info.value.code == V.EXIT_INVALID_ARGUMENTS


def test_load_json_bounded_rejects_invalid_json(tmp_path):
    path = tmp_path / "broken.json"
    path.write_text("{not valid json", encoding="utf-8")

    with pytest.raises(SystemExit) as exc_info:
        V.load_json_bounded(path)
    assert exc_info.value.code == V.EXIT_INVALID_ARGUMENTS


def test_load_json_bounded_rejects_a_missing_path(tmp_path):
    path = tmp_path / "does-not-exist.json"

    with pytest.raises(SystemExit) as exc_info:
        V.load_json_bounded(path)
    assert exc_info.value.code == V.EXIT_INVALID_ARGUMENTS


@pytest.mark.parametrize("payload", ["[1, 2, 3]", '"just a string"', "42", "true"])
def test_load_json_bounded_rejects_a_non_object_top_level(tmp_path, payload):
    path = tmp_path / "not-an-object.json"
    path.write_text(payload, encoding="utf-8")

    with pytest.raises(SystemExit) as exc_info:
        V.load_json_bounded(path)
    assert exc_info.value.code == V.EXIT_INVALID_ARGUMENTS


def test_load_json_bounded_rejects_non_utf8_bytes(tmp_path):
    path = tmp_path / "not-utf8.json"
    path.write_bytes(b"\xff\xfe\x00\x01")

    with pytest.raises(SystemExit) as exc_info:
        V.load_json_bounded(path)
    assert exc_info.value.code == V.EXIT_INVALID_ARGUMENTS
