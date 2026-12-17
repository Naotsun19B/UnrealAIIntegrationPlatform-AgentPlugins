# Copyright 2026 Naotsun. Licensed under the MIT License.

"""Unit tests for uaip_paths.py.

Covers the token search-order table, the fail-closed token-format check in
read_token(), the WARNING logged when the file that actually supplies the
token is not the one the port expected, and the host validation
build_authenticated_request() performs on every URL before it will attach an
Authorization header.

Also covers the instance-proof half of the module: compute_instance_proof()
against the two known-vector cases shared with the editor's C++ test,
instance_secret_search_order() / read_instance_secret() (the same
fail-closed, WARN-on-fallback shape as token_search_order() / read_token(),
one level down), and every branch of verify_instance_proof().

No network I/O and no real editor: token/secret fixtures write plain files
under tmp_path/Saved/UAIP and call the module functions directly.
verify_instance_proof() is exercised the way uaip_probe.probe_endpoints() is
tested in test_uaip_probe.py - uaip_validation.open_local is monkeypatched to
a scripted double that returns a fake response or raises the same exception
types urllib would raise - rather than with a real loopback HTTP server, so
every branch is reached deterministically and in well under a second.
secrets.token_hex is monkeypatched to a fixed challenge for the same reason:
without it, a fake response prepared ahead of time could never carry a
matching Proof for whatever challenge verify_instance_proof() happens to
generate.
"""

import json
import logging
import urllib.error
from pathlib import Path

import pytest

import uaip_paths
import uaip_validation

# 32 lowercase hex characters - the exact shape uaip_paths.TOKEN_PATTERN
# requires. Two distinct values so tests can tell "which file supplied the
# token" apart from "did a token come back at all".
VALID_TOKEN_A = "a" * 32
VALID_TOKEN_B = "b" * 32


def _write_token(project_root: Path, filename: str, content: str) -> None:
    """Write `content` verbatim into Saved/UAIP/<filename> under project_root."""
    uaip_dir = uaip_paths.uaip_dir(project_root)
    uaip_dir.mkdir(parents=True, exist_ok=True)
    (uaip_dir / filename).write_text(content, encoding="utf-8")


# ---------------------------------------------------------------------------
# token_search_order() - the three port-keyed search-order patterns.
# ---------------------------------------------------------------------------


def test_token_search_order_editor_port_tries_editor_file_first():
    order = uaip_paths.token_search_order(uaip_paths.DEFAULT_EDITOR_PORT)

    assert order == (uaip_paths.EDITOR_TOKEN_FILENAME, uaip_paths.RUNTIME_TOKEN_FILENAME)


def test_token_search_order_runtime_port_tries_runtime_file_first():
    order = uaip_paths.token_search_order(uaip_paths.DEFAULT_RUNTIME_PORT)

    assert order == (uaip_paths.RUNTIME_TOKEN_FILENAME, uaip_paths.EDITOR_TOKEN_FILENAME)


def test_token_search_order_unrecognized_port_falls_back_to_editor_first():
    # A port that matches neither default (e.g. -uaip-http-port=9000) keeps
    # the more common interactive launch shape: Editor file checked first.
    order = uaip_paths.token_search_order(9000)

    assert order == (uaip_paths.EDITOR_TOKEN_FILENAME, uaip_paths.RUNTIME_TOKEN_FILENAME)


# ---------------------------------------------------------------------------
# read_token() - fail-closed format validation and fall-through.
# ---------------------------------------------------------------------------


def test_read_token_returns_first_candidate_when_valid(tmp_path):
    _write_token(tmp_path, uaip_paths.EDITOR_TOKEN_FILENAME, VALID_TOKEN_A)

    token, filename = uaip_paths.read_token(tmp_path, uaip_paths.DEFAULT_EDITOR_PORT)

    assert (token, filename) == (VALID_TOKEN_A, uaip_paths.EDITOR_TOKEN_FILENAME)


def test_read_token_returns_none_when_no_candidate_exists(tmp_path):
    token, filename = uaip_paths.read_token(tmp_path, uaip_paths.DEFAULT_EDITOR_PORT)

    assert (token, filename) == (None, None)


@pytest.mark.parametrize(
    "malformed_content",
    [
        "",  # empty file
        "   \n",  # whitespace-only
        "a" * 31,  # one character short
        "a" * 33,  # one character too long
        ("a" * 32) + "\nBearer stray-header-line",  # embedded newline / extra text
        "not-hex-at-all-xxxxxxxxxxxxxxxx",  # right length, non-hex characters
    ],
)
def test_read_token_rejects_malformed_content_fail_closed(tmp_path, malformed_content):
    # A file that exists but does not hold a bare 32-hex token must not be
    # sent as-is (empty/whitespace would produce a bare 'Bearer ' header,
    # and a value carrying a newline could smuggle a second header).
    _write_token(tmp_path, uaip_paths.EDITOR_TOKEN_FILENAME, malformed_content)

    token, filename = uaip_paths.read_token(tmp_path, uaip_paths.DEFAULT_EDITOR_PORT)

    assert (token, filename) == (None, None)


def test_read_token_accepts_uppercase_hex(tmp_path):
    _write_token(tmp_path, uaip_paths.EDITOR_TOKEN_FILENAME, "A" * 32)

    token, filename = uaip_paths.read_token(tmp_path, uaip_paths.DEFAULT_EDITOR_PORT)

    assert (token, filename) == ("A" * 32, uaip_paths.EDITOR_TOKEN_FILENAME)


def test_read_token_falls_through_to_second_candidate_when_first_is_malformed(tmp_path):
    _write_token(tmp_path, uaip_paths.EDITOR_TOKEN_FILENAME, "not-a-valid-token")
    _write_token(tmp_path, uaip_paths.RUNTIME_TOKEN_FILENAME, VALID_TOKEN_B)

    token, filename = uaip_paths.read_token(tmp_path, uaip_paths.DEFAULT_EDITOR_PORT)

    assert (token, filename) == (VALID_TOKEN_B, uaip_paths.RUNTIME_TOKEN_FILENAME)


def test_read_token_falls_through_to_second_candidate_when_first_is_missing(tmp_path):
    _write_token(tmp_path, uaip_paths.RUNTIME_TOKEN_FILENAME, VALID_TOKEN_B)

    token, filename = uaip_paths.read_token(tmp_path, uaip_paths.DEFAULT_EDITOR_PORT)

    assert (token, filename) == (VALID_TOKEN_B, uaip_paths.RUNTIME_TOKEN_FILENAME)


def test_read_token_returns_none_when_every_candidate_is_malformed(tmp_path):
    _write_token(tmp_path, uaip_paths.EDITOR_TOKEN_FILENAME, "")
    _write_token(tmp_path, uaip_paths.RUNTIME_TOKEN_FILENAME, "still not a token")

    token, filename = uaip_paths.read_token(tmp_path, uaip_paths.DEFAULT_EDITOR_PORT)

    assert (token, filename) == (None, None)


# ---------------------------------------------------------------------------
# read_token() - WARNING when the adopted file is not the port's expected one.
# ---------------------------------------------------------------------------


def test_read_token_warns_when_expected_file_is_missing_but_other_is_used(tmp_path, caplog):
    _write_token(tmp_path, uaip_paths.RUNTIME_TOKEN_FILENAME, VALID_TOKEN_B)

    with caplog.at_level(logging.WARNING):
        token, filename = uaip_paths.read_token(tmp_path, uaip_paths.DEFAULT_EDITOR_PORT)

    assert (token, filename) == (VALID_TOKEN_B, uaip_paths.RUNTIME_TOKEN_FILENAME)
    warnings = [record for record in caplog.records if record.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert uaip_paths.RUNTIME_TOKEN_FILENAME in warnings[0].getMessage()
    assert uaip_paths.EDITOR_TOKEN_FILENAME in warnings[0].getMessage()


def test_read_token_warns_when_expected_file_is_malformed_but_other_is_used(tmp_path, caplog):
    _write_token(tmp_path, uaip_paths.EDITOR_TOKEN_FILENAME, "corrupted")
    _write_token(tmp_path, uaip_paths.RUNTIME_TOKEN_FILENAME, VALID_TOKEN_B)

    with caplog.at_level(logging.WARNING):
        token, filename = uaip_paths.read_token(tmp_path, uaip_paths.DEFAULT_EDITOR_PORT)

    assert (token, filename) == (VALID_TOKEN_B, uaip_paths.RUNTIME_TOKEN_FILENAME)
    assert any(record.levelno == logging.WARNING for record in caplog.records)


def test_read_token_does_not_warn_when_expected_file_supplies_the_token(tmp_path, caplog):
    _write_token(tmp_path, uaip_paths.EDITOR_TOKEN_FILENAME, VALID_TOKEN_A)

    with caplog.at_level(logging.WARNING):
        token, filename = uaip_paths.read_token(tmp_path, uaip_paths.DEFAULT_EDITOR_PORT)

    assert (token, filename) == (VALID_TOKEN_A, uaip_paths.EDITOR_TOKEN_FILENAME)
    assert not any(record.levelno == logging.WARNING for record in caplog.records)


def test_read_token_does_not_warn_when_every_candidate_is_missing(tmp_path, caplog):
    with caplog.at_level(logging.WARNING):
        token, filename = uaip_paths.read_token(tmp_path, uaip_paths.DEFAULT_EDITOR_PORT)

    assert (token, filename) == (None, None)
    assert not any(record.levelno == logging.WARNING for record in caplog.records)


# ---------------------------------------------------------------------------
# build_authenticated_request() - host validation and header attachment.
# ---------------------------------------------------------------------------


def test_build_authenticated_request_rejects_non_loopback_host(tmp_path):
    with pytest.raises(SystemExit) as exc_info:
        uaip_paths.build_authenticated_request(
            "http://evil.example.com:8765/health", tmp_path
        )

    assert exc_info.value.code == uaip_validation.EXIT_INVALID_ARGUMENTS


def test_build_authenticated_request_rejects_non_http_scheme(tmp_path):
    with pytest.raises(SystemExit) as exc_info:
        uaip_paths.build_authenticated_request(
            "https://127.0.0.1:8765/health", tmp_path
        )

    assert exc_info.value.code == uaip_validation.EXIT_INVALID_ARGUMENTS


def test_build_authenticated_request_rejects_url_without_a_port(tmp_path):
    with pytest.raises(SystemExit) as exc_info:
        uaip_paths.build_authenticated_request("http://127.0.0.1/health", tmp_path)

    assert exc_info.value.code == uaip_validation.EXIT_INVALID_ARGUMENTS


def test_build_authenticated_request_accepts_loopback_host_and_attaches_token(tmp_path):
    _write_token(tmp_path, uaip_paths.EDITOR_TOKEN_FILENAME, VALID_TOKEN_A)

    request = uaip_paths.build_authenticated_request(
        "http://127.0.0.1:8765/health", tmp_path
    )

    assert request.get_header("Authorization") == f"Bearer {VALID_TOKEN_A}"


def test_build_authenticated_request_omits_header_when_no_token_available(tmp_path):
    request = uaip_paths.build_authenticated_request(
        "http://127.0.0.1:8765/health", tmp_path
    )

    assert request.has_header("Authorization") is False


def test_build_authenticated_request_uses_port_from_url_for_the_search_order(tmp_path):
    # Only the Runtime file exists. A URL naming the Runtime default port
    # should find it as the *expected* candidate (no fall-through), which a
    # WARNING-based test could not distinguish from the fall-through case.
    _write_token(tmp_path, uaip_paths.RUNTIME_TOKEN_FILENAME, VALID_TOKEN_B)

    request = uaip_paths.build_authenticated_request(
        "http://localhost:8767/health", tmp_path
    )

    assert request.get_header("Authorization") == f"Bearer {VALID_TOKEN_B}"


# ---------------------------------------------------------------------------
# compute_instance_proof() - known-vector cases shared with the editor's
# C++ test.
# ---------------------------------------------------------------------------


def test_compute_instance_proof_matches_shared_vector_1_full_http():
    proof = uaip_paths.compute_instance_proof(
        secret="3F2A9C4E7B1D48E6A05C9D2F7E8B1346C7D0E9A2B5F84C1D9E3A6B7C2D5F8E01",
        challenge="00112233445566778899aabbccddeeff0123456789abcdeffedcba9876543210",
        port=8765,
        mode=uaip_paths.INSTANCE_PROOF_MODE_FULL_HTTP,
        auth_required=True,
    )

    assert proof == "faa666cbbf7f619e09fd83d8bf6d35d5f0c2caba"


def test_compute_instance_proof_matches_shared_vector_2_mcp_only():
    proof = uaip_paths.compute_instance_proof(
        secret="D41D8CD98F00B204E9800998ECF8427E5B9A1C3E7D2F4608A1B3C5D7E9F02468",
        challenge="f0e1d2c3b4a5968778695a4b3c2d1e0f0f1e2d3c4b5a69788796a5b4c3d2e1f0",
        port=18790,
        mode=uaip_paths.INSTANCE_PROOF_MODE_MCP_ONLY,
        auth_required=False,
    )

    assert proof == "4b8fd3a2f71a6e242dc02f24fa1d919c40256eec"


def test_compute_instance_proof_is_lowercase_and_forty_characters():
    # The engine hex-encodes this value in lowercase (unlike
    # FSHAHash::ToString()'s uppercase); a Python-side regression that
    # upper-cased the digest would still "look like a hash" without this.
    proof = uaip_paths.compute_instance_proof(
        secret="A" * 64,
        challenge="b" * 64,
        port=8765,
        mode=uaip_paths.INSTANCE_PROOF_MODE_FULL_HTTP,
        auth_required=False,
    )

    assert uaip_paths.INSTANCE_PROOF_PROOF_PATTERN.match(proof)


# ---------------------------------------------------------------------------
# instance_secret_search_order() - the two subdirectory-keyed search patterns.
# ---------------------------------------------------------------------------


def test_instance_secret_search_order_editor_port_tries_editor_subdirectory_first():
    order = uaip_paths.instance_secret_search_order(uaip_paths.DEFAULT_EDITOR_PORT)

    assert order == (
        uaip_paths.INSTANCE_SECRETS_EDITOR_SUBDIRECTORY,
        uaip_paths.INSTANCE_SECRETS_RUNTIME_SUBDIRECTORY,
    )


def test_instance_secret_search_order_runtime_port_tries_runtime_subdirectory_first():
    order = uaip_paths.instance_secret_search_order(uaip_paths.DEFAULT_RUNTIME_PORT)

    assert order == (
        uaip_paths.INSTANCE_SECRETS_RUNTIME_SUBDIRECTORY,
        uaip_paths.INSTANCE_SECRETS_EDITOR_SUBDIRECTORY,
    )


def test_instance_secret_search_order_unrecognized_port_falls_back_to_editor_first():
    order = uaip_paths.instance_secret_search_order(9000)

    assert order == (
        uaip_paths.INSTANCE_SECRETS_EDITOR_SUBDIRECTORY,
        uaip_paths.INSTANCE_SECRETS_RUNTIME_SUBDIRECTORY,
    )


# ---------------------------------------------------------------------------
# read_instance_secret() - fail-closed format validation and fall-through.
# ---------------------------------------------------------------------------

VALID_SECRET_A = "A" * 64
VALID_SECRET_B = "B" * 64


def _write_instance_secret(project_root: Path, subdirectory: str, port: int, content: str) -> None:
    """Write `content` verbatim into Saved/UAIP/<subdirectory>/<port>.txt."""
    directory = uaip_paths.uaip_dir(project_root) / subdirectory
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{port}{uaip_paths.INSTANCE_SECRET_FILE_EXTENSION}").write_text(
        content, encoding="utf-8"
    )


def test_read_instance_secret_returns_first_candidate_when_valid(tmp_path):
    _write_instance_secret(
        tmp_path, uaip_paths.INSTANCE_SECRETS_EDITOR_SUBDIRECTORY,
        uaip_paths.DEFAULT_EDITOR_PORT, VALID_SECRET_A,
    )

    secret, subdirectory = uaip_paths.read_instance_secret(
        tmp_path, uaip_paths.DEFAULT_EDITOR_PORT
    )

    assert (secret, subdirectory) == (
        VALID_SECRET_A, uaip_paths.INSTANCE_SECRETS_EDITOR_SUBDIRECTORY
    )


def test_read_instance_secret_returns_none_when_no_candidate_exists(tmp_path):
    secret, subdirectory = uaip_paths.read_instance_secret(
        tmp_path, uaip_paths.DEFAULT_EDITOR_PORT
    )

    assert (secret, subdirectory) == (None, None)


@pytest.mark.parametrize(
    "malformed_content",
    [
        "",  # empty file
        "   \n",  # whitespace-only
        "A" * 63,  # one character short
        "A" * 65,  # one character too long
        "a" * 64,  # lowercase - the engine only ever writes uppercase hex
        "not-hex-at-all-xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"[:64],
    ],
)
def test_read_instance_secret_rejects_malformed_content_fail_closed(tmp_path, malformed_content):
    _write_instance_secret(
        tmp_path, uaip_paths.INSTANCE_SECRETS_EDITOR_SUBDIRECTORY,
        uaip_paths.DEFAULT_EDITOR_PORT, malformed_content,
    )

    secret, subdirectory = uaip_paths.read_instance_secret(
        tmp_path, uaip_paths.DEFAULT_EDITOR_PORT
    )

    assert (secret, subdirectory) == (None, None)


def test_read_instance_secret_falls_through_to_second_candidate_when_first_is_malformed(tmp_path):
    _write_instance_secret(
        tmp_path, uaip_paths.INSTANCE_SECRETS_EDITOR_SUBDIRECTORY,
        uaip_paths.DEFAULT_EDITOR_PORT, "not-a-valid-secret",
    )
    _write_instance_secret(
        tmp_path, uaip_paths.INSTANCE_SECRETS_RUNTIME_SUBDIRECTORY,
        uaip_paths.DEFAULT_EDITOR_PORT, VALID_SECRET_B,
    )

    secret, subdirectory = uaip_paths.read_instance_secret(
        tmp_path, uaip_paths.DEFAULT_EDITOR_PORT
    )

    assert (secret, subdirectory) == (
        VALID_SECRET_B, uaip_paths.INSTANCE_SECRETS_RUNTIME_SUBDIRECTORY
    )


def test_read_instance_secret_warns_when_expected_subdirectory_is_missing_but_other_is_used(
    tmp_path, caplog
):
    _write_instance_secret(
        tmp_path, uaip_paths.INSTANCE_SECRETS_RUNTIME_SUBDIRECTORY,
        uaip_paths.DEFAULT_EDITOR_PORT, VALID_SECRET_B,
    )

    with caplog.at_level(logging.WARNING):
        secret, subdirectory = uaip_paths.read_instance_secret(
            tmp_path, uaip_paths.DEFAULT_EDITOR_PORT
        )

    assert (secret, subdirectory) == (
        VALID_SECRET_B, uaip_paths.INSTANCE_SECRETS_RUNTIME_SUBDIRECTORY
    )
    warnings = [record for record in caplog.records if record.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert uaip_paths.INSTANCE_SECRETS_RUNTIME_SUBDIRECTORY in warnings[0].getMessage()
    assert uaip_paths.INSTANCE_SECRETS_EDITOR_SUBDIRECTORY in warnings[0].getMessage()


def test_read_instance_secret_does_not_warn_when_expected_subdirectory_supplies_it(
    tmp_path, caplog
):
    _write_instance_secret(
        tmp_path, uaip_paths.INSTANCE_SECRETS_EDITOR_SUBDIRECTORY,
        uaip_paths.DEFAULT_EDITOR_PORT, VALID_SECRET_A,
    )

    with caplog.at_level(logging.WARNING):
        uaip_paths.read_instance_secret(tmp_path, uaip_paths.DEFAULT_EDITOR_PORT)

    assert not any(record.levelno == logging.WARNING for record in caplog.records)


# ---------------------------------------------------------------------------
# verify_instance_proof() - test doubles for the HTTP layer it drives.
#
# Modelled on test_uaip_probe.py's _scripted_open_local(): uaip_validation
# .open_local is monkeypatched to a double that returns a fake response or
# raises, so every branch is reached without a real socket. secrets.token_hex
# is pinned so a fake response prepared ahead of time can carry a Proof
# computed for the exact challenge verify_instance_proof() will generate.
# ---------------------------------------------------------------------------

FIXED_CHALLENGE = "c" * 64


class _FakeInstanceProofResponse:
    """Stand-in for the context manager urllib.request.urlopen() returns."""

    def __init__(self, status: int, body: bytes = b""):
        self.status = status
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        del exc_type, exc, tb
        return False

    def read(self, count: int) -> bytes:
        return self._body[:count]


def _instance_proof_body(
    *,
    algorithm: str = uaip_paths.INSTANCE_PROOF_ALGORITHM,
    version: int = uaip_paths.INSTANCE_PROOF_VERSION,
    port: int,
    mode: str,
    auth_required: bool,
    secret: str,
    challenge: str = FIXED_CHALLENGE,
) -> bytes:
    """Build a response body signed with `secret`, correctly by construction.

    Callers create a genuine PROOF_MISMATCH or PORT_MISMATCH by passing a
    `secret` different from the one read_instance_secret() will find, or a
    `port` different from the one verify_instance_proof() is called with -
    never by hand-corrupting the Proof field itself.
    """
    proof = uaip_paths.compute_instance_proof(secret, challenge, port, mode, auth_required)
    payload = {
        uaip_paths.INSTANCE_PROOF_KEY_ALGORITHM: algorithm,
        uaip_paths.INSTANCE_PROOF_KEY_VERSION: version,
        uaip_paths.INSTANCE_PROOF_KEY_PORT: port,
        uaip_paths.INSTANCE_PROOF_KEY_MODE: mode,
        uaip_paths.INSTANCE_PROOF_KEY_AUTH_REQUIRED: auth_required,
        uaip_paths.INSTANCE_PROOF_KEY_PROOF: proof,
    }
    return json.dumps(payload).encode("utf-8")


def _patch_instance_proof_transport(monkeypatch, outcome):
    """Pin the challenge and script exactly one uaip_validation.open_local() call.

    `outcome` is either a _FakeInstanceProofResponse or an exception instance
    to raise, matching test_uaip_probe.py's _scripted_open_local() contract.
    """
    monkeypatch.setattr(uaip_paths.secrets, "token_hex", lambda size: FIXED_CHALLENGE)

    def _fake_open_local(request, timeout):
        del request, timeout
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    monkeypatch.setattr(uaip_validation, "open_local", _fake_open_local)


def _http_error(status: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("http://127.0.0.1:8765/probe", status, "status", None, None)


# ---------------------------------------------------------------------------
# verify_instance_proof() - success and every InstanceProofFailure branch.
# ---------------------------------------------------------------------------


def test_verify_instance_proof_rejects_non_loopback_host(tmp_path):
    with pytest.raises(SystemExit) as exc_info:
        uaip_paths.verify_instance_proof("evil.example.com", 8765, tmp_path)

    assert exc_info.value.code == uaip_validation.EXIT_INVALID_ARGUMENTS


def test_verify_instance_proof_succeeds_and_reports_mode_and_auth_required(tmp_path, monkeypatch):
    _write_instance_secret(
        tmp_path, uaip_paths.INSTANCE_SECRETS_EDITOR_SUBDIRECTORY,
        uaip_paths.DEFAULT_EDITOR_PORT, VALID_SECRET_A,
    )
    body = _instance_proof_body(
        port=uaip_paths.DEFAULT_EDITOR_PORT,
        mode=uaip_paths.INSTANCE_PROOF_MODE_FULL_HTTP,
        auth_required=True,
        secret=VALID_SECRET_A,
    )
    _patch_instance_proof_transport(monkeypatch, _FakeInstanceProofResponse(200, body))

    result = uaip_paths.verify_instance_proof(
        "127.0.0.1", uaip_paths.DEFAULT_EDITOR_PORT, tmp_path
    )

    assert result.ok is True
    assert result.failure is None
    assert result.mode == uaip_paths.INSTANCE_PROOF_MODE_FULL_HTTP
    assert result.auth_required is True


def test_verify_instance_proof_route_not_found_on_404(tmp_path, monkeypatch):
    _patch_instance_proof_transport(monkeypatch, _http_error(404))

    result = uaip_paths.verify_instance_proof(
        "127.0.0.1", uaip_paths.DEFAULT_EDITOR_PORT, tmp_path
    )

    assert result.ok is False
    assert result.failure is uaip_paths.InstanceProofFailure.ROUTE_NOT_FOUND
    assert result.mode is None
    assert result.auth_required is None


def test_verify_instance_proof_malformed_response_on_unexpected_http_error_status(
    tmp_path, monkeypatch
):
    _patch_instance_proof_transport(monkeypatch, _http_error(500))

    result = uaip_paths.verify_instance_proof(
        "127.0.0.1", uaip_paths.DEFAULT_EDITOR_PORT, tmp_path
    )

    assert result.failure is uaip_paths.InstanceProofFailure.MALFORMED_RESPONSE


def test_verify_instance_proof_malformed_response_on_non_200_status_without_http_error(
    tmp_path, monkeypatch
):
    # A status the transport did not raise HTTPError for (only 4xx/5xx do);
    # unreachable in practice for this route, but the shape check must still
    # hold if a future engine version answers something like a redirect.
    _patch_instance_proof_transport(monkeypatch, _FakeInstanceProofResponse(204, b""))

    result = uaip_paths.verify_instance_proof(
        "127.0.0.1", uaip_paths.DEFAULT_EDITOR_PORT, tmp_path
    )

    assert result.failure is uaip_paths.InstanceProofFailure.MALFORMED_RESPONSE


def test_verify_instance_proof_malformed_response_on_invalid_json(tmp_path, monkeypatch):
    _patch_instance_proof_transport(
        monkeypatch, _FakeInstanceProofResponse(200, b"not json at all")
    )

    result = uaip_paths.verify_instance_proof(
        "127.0.0.1", uaip_paths.DEFAULT_EDITOR_PORT, tmp_path
    )

    assert result.failure is uaip_paths.InstanceProofFailure.MALFORMED_RESPONSE


def test_verify_instance_proof_malformed_response_on_non_object_json(tmp_path, monkeypatch):
    _patch_instance_proof_transport(
        monkeypatch, _FakeInstanceProofResponse(200, b"[1, 2, 3]")
    )

    result = uaip_paths.verify_instance_proof(
        "127.0.0.1", uaip_paths.DEFAULT_EDITOR_PORT, tmp_path
    )

    assert result.failure is uaip_paths.InstanceProofFailure.MALFORMED_RESPONSE


def test_verify_instance_proof_malformed_response_on_oversized_body(tmp_path, monkeypatch):
    padding = b" " * (uaip_paths.INSTANCE_PROOF_MAX_RESPONSE_BYTES + 2)
    _patch_instance_proof_transport(
        monkeypatch, _FakeInstanceProofResponse(200, padding)
    )

    result = uaip_paths.verify_instance_proof(
        "127.0.0.1", uaip_paths.DEFAULT_EDITOR_PORT, tmp_path
    )

    assert result.failure is uaip_paths.InstanceProofFailure.MALFORMED_RESPONSE


@pytest.mark.parametrize(
    "mutate",
    [
        lambda payload: payload.update(
            {uaip_paths.INSTANCE_PROOF_KEY_ALGORITHM: "HMAC-SHA256"}
        ),
        lambda payload: payload.update({uaip_paths.INSTANCE_PROOF_KEY_VERSION: 2}),
        lambda payload: payload.update({uaip_paths.INSTANCE_PROOF_KEY_VERSION: True}),
        lambda payload: payload.update({uaip_paths.INSTANCE_PROOF_KEY_MODE: "Unknown"}),
        lambda payload: payload.update({uaip_paths.INSTANCE_PROOF_KEY_AUTH_REQUIRED: "true"}),
        lambda payload: payload.update({uaip_paths.INSTANCE_PROOF_KEY_PORT: "8765"}),
        lambda payload: payload.update({uaip_paths.INSTANCE_PROOF_KEY_PORT: True}),
        lambda payload: payload.update({uaip_paths.INSTANCE_PROOF_KEY_PROOF: "not-hex"}),
        lambda payload: payload.pop(uaip_paths.INSTANCE_PROOF_KEY_PROOF),
    ],
    ids=[
        "wrong-algorithm",
        "wrong-version",
        "bool-version",
        "unrecognized-mode",
        "non-bool-auth-required",
        "string-port",
        "bool-port",
        "malformed-proof-shape",
        "missing-proof",
    ],
)
def test_verify_instance_proof_malformed_response_on_bad_shape(tmp_path, monkeypatch, mutate):
    payload = json.loads(
        _instance_proof_body(
            port=uaip_paths.DEFAULT_EDITOR_PORT,
            mode=uaip_paths.INSTANCE_PROOF_MODE_FULL_HTTP,
            auth_required=True,
            secret=VALID_SECRET_A,
        )
    )
    mutate(payload)
    _patch_instance_proof_transport(
        monkeypatch, _FakeInstanceProofResponse(200, json.dumps(payload).encode("utf-8"))
    )

    result = uaip_paths.verify_instance_proof(
        "127.0.0.1", uaip_paths.DEFAULT_EDITOR_PORT, tmp_path
    )

    assert result.failure is uaip_paths.InstanceProofFailure.MALFORMED_RESPONSE


def test_verify_instance_proof_secret_unavailable_when_no_secret_file_exists(
    tmp_path, monkeypatch
):
    body = _instance_proof_body(
        port=uaip_paths.DEFAULT_EDITOR_PORT,
        mode=uaip_paths.INSTANCE_PROOF_MODE_FULL_HTTP,
        auth_required=True,
        secret=VALID_SECRET_A,
    )
    _patch_instance_proof_transport(monkeypatch, _FakeInstanceProofResponse(200, body))

    result = uaip_paths.verify_instance_proof(
        "127.0.0.1", uaip_paths.DEFAULT_EDITOR_PORT, tmp_path
    )

    assert result.failure is uaip_paths.InstanceProofFailure.SECRET_UNAVAILABLE


def test_verify_instance_proof_secret_unavailable_when_local_secret_is_malformed(
    tmp_path, monkeypatch
):
    _write_instance_secret(
        tmp_path, uaip_paths.INSTANCE_SECRETS_EDITOR_SUBDIRECTORY,
        uaip_paths.DEFAULT_EDITOR_PORT, "not-a-valid-secret",
    )
    body = _instance_proof_body(
        port=uaip_paths.DEFAULT_EDITOR_PORT,
        mode=uaip_paths.INSTANCE_PROOF_MODE_FULL_HTTP,
        auth_required=True,
        secret=VALID_SECRET_A,
    )
    _patch_instance_proof_transport(monkeypatch, _FakeInstanceProofResponse(200, body))

    result = uaip_paths.verify_instance_proof(
        "127.0.0.1", uaip_paths.DEFAULT_EDITOR_PORT, tmp_path
    )

    assert result.failure is uaip_paths.InstanceProofFailure.SECRET_UNAVAILABLE


def test_verify_instance_proof_proof_mismatch_when_secret_does_not_match(tmp_path, monkeypatch):
    _write_instance_secret(
        tmp_path, uaip_paths.INSTANCE_SECRETS_EDITOR_SUBDIRECTORY,
        uaip_paths.DEFAULT_EDITOR_PORT, VALID_SECRET_A,
    )
    # Signed with a different secret than the one read_instance_secret() will
    # find locally - the answering process does not know this project's secret.
    body = _instance_proof_body(
        port=uaip_paths.DEFAULT_EDITOR_PORT,
        mode=uaip_paths.INSTANCE_PROOF_MODE_FULL_HTTP,
        auth_required=True,
        secret=VALID_SECRET_B,
    )
    _patch_instance_proof_transport(monkeypatch, _FakeInstanceProofResponse(200, body))

    result = uaip_paths.verify_instance_proof(
        "127.0.0.1", uaip_paths.DEFAULT_EDITOR_PORT, tmp_path
    )

    assert result.failure is uaip_paths.InstanceProofFailure.PROOF_MISMATCH


def test_verify_instance_proof_port_mismatch_when_response_names_a_different_port(
    tmp_path, monkeypatch
):
    dialled_port = uaip_paths.DEFAULT_EDITOR_PORT
    claimed_port = dialled_port + 1
    _write_instance_secret(
        tmp_path, uaip_paths.INSTANCE_SECRETS_EDITOR_SUBDIRECTORY,
        dialled_port, VALID_SECRET_A,
    )
    # Signed consistently with the locally-known secret, but for a port other
    # than the one actually dialled - a forwarder relaying another editor's
    # genuine answer.
    body = _instance_proof_body(
        port=claimed_port,
        mode=uaip_paths.INSTANCE_PROOF_MODE_FULL_HTTP,
        auth_required=True,
        secret=VALID_SECRET_A,
    )
    _patch_instance_proof_transport(monkeypatch, _FakeInstanceProofResponse(200, body))

    result = uaip_paths.verify_instance_proof("127.0.0.1", dialled_port, tmp_path)

    assert result.failure is uaip_paths.InstanceProofFailure.PORT_MISMATCH


@pytest.mark.parametrize(
    "raised",
    [
        ConnectionRefusedError(),
        TimeoutError(),
        urllib.error.URLError("connection refused"),
    ],
    ids=["connection-refused", "timeout", "url-error"],
)
def test_verify_instance_proof_unreachable_on_transport_failure(tmp_path, monkeypatch, raised):
    _patch_instance_proof_transport(monkeypatch, raised)

    result = uaip_paths.verify_instance_proof(
        "127.0.0.1", uaip_paths.DEFAULT_EDITOR_PORT, tmp_path
    )

    assert result.ok is False
    assert result.failure is uaip_paths.InstanceProofFailure.UNREACHABLE
    assert result.mode is None
    assert result.auth_required is None


def test_verify_instance_proof_sends_no_credential_header(tmp_path, monkeypatch):
    # This route answers without a bearer or role token; a request built for
    # it must never carry one either.
    captured = {}

    def _fake_open_local(request, timeout):
        del timeout
        captured["has_authorization"] = request.has_header("Authorization")
        raise ConnectionRefusedError()

    monkeypatch.setattr(uaip_paths.secrets, "token_hex", lambda size: FIXED_CHALLENGE)
    monkeypatch.setattr(uaip_validation, "open_local", _fake_open_local)

    uaip_paths.verify_instance_proof("127.0.0.1", uaip_paths.DEFAULT_EDITOR_PORT, tmp_path)

    assert captured["has_authorization"] is False
