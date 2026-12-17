# Copyright 2026 Naotsun. Licensed under the MIT License.

"""
Saved/UAIP file layout, and the sole owner of the bearer token.

This module carries two responsibilities that share one reason to change: the
C++ side's compile-time constants (default ports, token/log/lock filenames
under Saved/UAIP) drift together, because they are read from the same headers.

INVARIANT: this is the only module in the tool set allowed to read a token
file or add an 'Authorization' header. `uaip_validation.py` is the one
exception, and only because it defines the redaction patterns that must
contain the literal words 'authorization' / 'bearer' to recognise them in
foreign text - it never sends the header itself.

This module also owns the *other* half of the trust boundary: confirming, via
verify_instance_proof(), that a port is this project's UAIP editor before
build_authenticated_request() / open_authenticated() are ever allowed to put a
credential on it. Reading the instance secret a proof is checked against
(read_instance_secret()) is kept in this file for the same reason token
reading is - it is a value that must never be sent as-is, only used locally to
verify a signature - even though, unlike a bearer token, it never appears in
a request this tool set sends.

Concentrating token handling here - instead of splitting "where the file
lives" (arguably closer to uaip_probe, which already owns socket/HTTP
judgement) from "how the header gets attached" - exists to keep a single
place answerable for the one property that actually matters for safety: every
line of code that can put a credential on the wire lives under one path that
a source-scanning contract test can enumerate exhaustively (see the sibling
test suite). Splitting "read the token" from "send the token" across two
modules would still be a correct factoring by the project's own responsibility
rule (change reason), but it reintroduces exactly the blind spot a single
audited chokepoint is meant to remove: a second module that also touches the
token needs its own audit, and the source scan grows a second name to allow-
list. Do not move `open_authenticated` / `build_authenticated_request` to
`uaip_probe` on responsibility-boundary grounds without re-solving that
problem first.
"""

import hashlib
import hmac
import http.client
import json
import logging
import re
import secrets
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import NamedTuple

import uaip_validation

# Mirrors HTTPConstants.h DefaultPort (WITH_EDITOR / #else branches). The two
# branches are independent compile-time choices on the C++ side - nothing
# ties a given port to a given token filename - which is why every lookup in
# this module treats the port as a hint for search order, never as proof of
# which file must exist.
DEFAULT_EDITOR_PORT = 8765
DEFAULT_RUNTIME_PORT = 8767

# Mirrors HTTPConstants.h AuthTokenRelativePath (WITH_EDITOR / #else branches).
EDITOR_TOKEN_FILENAME = "EditorHttpAuthToken.txt"
RUNTIME_TOKEN_FILENAME = "RuntimeHttpAuthToken.txt"

# The C++ side writes FGuid::NewGuid().ToString(EGuidFormats::Digits): 32
# lowercase hex digits with no separators. Accepting upper-case as well costs
# nothing and protects against a future format change on the writer side that
# only touches casing.
TOKEN_PATTERN = re.compile(r"^[0-9A-Fa-f]{32}$")

UAIP_DIR_RELATIVE = "Saved/UAIP"

# Log/lock filenames consumed by uaip_watchdog.py. Kept here rather than in
# that module so that every Saved/UAIP filename this tool set writes or reads
# is declared in one place next to the token filenames it shares a directory
# with.
WATCHDOG_LOG_FILENAME = "WatchDog.log"
WATCHDOG_SPAWN_LOG_FILENAME = "WatchDogSpawn.log"
WATCHDOG_LOCK_FILENAME = "watchdog.lock"

# Mirrors HTTPConstants.h PathInstanceProof, InstanceProofChallengeQueryParam,
# InstanceProofAlgorithm, InstanceProofVersion and InstanceProofMessagePrefix.
# GET <this path>?<query param>=<challenge> is the one route both HTTP
# transports answer without a bearer or role token; see verify_instance_proof().
PATH_INSTANCE_PROOF = "/uaip/instance-proof"
INSTANCE_PROOF_CHALLENGE_QUERY_PARAM = "challenge"
INSTANCE_PROOF_ALGORITHM = "HMAC-SHA1"
INSTANCE_PROOF_VERSION = 1
INSTANCE_PROOF_MESSAGE_PREFIX = "uaip-instance-proof-v1"

# Mirrors LexToString(EHTTPTransportMode) (EndpointDescriptor.h), reused as the
# instance-proof response's Mode field. The Python MCP bridge's lifecycle_manager.py
# spells the MCP-only value the same way for the same descriptor field.
INSTANCE_PROOF_MODE_FULL_HTTP = "FullHTTP"
INSTANCE_PROOF_MODE_MCP_ONLY = "MCPOnly"

# JSON field names of a GET PATH_INSTANCE_PROOF response.
INSTANCE_PROOF_KEY_ALGORITHM = "Algorithm"
INSTANCE_PROOF_KEY_VERSION = "Version"
INSTANCE_PROOF_KEY_PORT = "Port"
INSTANCE_PROOF_KEY_MODE = "Mode"
INSTANCE_PROOF_KEY_AUTH_REQUIRED = "AuthRequired"
INSTANCE_PROOF_KEY_PROOF = "Proof"

# Proof is always a 40-character lowercase hex SHA-1 digest (the engine hex-
# encodes FSHA1::HMACBuffer's output in lowercase; see verify_instance_proof()).
INSTANCE_PROOF_PROOF_PATTERN = re.compile(r"^[0-9a-f]{40}$")

# Upper bound on a GET PATH_INSTANCE_PROOF response body. The real payload is
# a handful of fixed-shape fields (well under 200 bytes); this only guards
# against something other than the editor answering on the port.
INSTANCE_PROOF_MAX_RESPONSE_BYTES = 4096

# One round trip on loopback; matches uaip_probe.PROBE_PING_TIMEOUT_SECONDS,
# the other single-request local health check in this tool set.
INSTANCE_PROOF_TIMEOUT_SECONDS = 3.0

# Mirrors HTTPConstants.h InstanceSecretsRelativeDirectory (WITH_EDITOR / #else
# branches), with the shared "UAIP/" prefix already factored out into
# uaip_dir() the same way EDITOR_TOKEN_FILENAME / RUNTIME_TOKEN_FILENAME factor
# it out of AuthTokenRelativePath.
INSTANCE_SECRETS_EDITOR_SUBDIRECTORY = "InstanceSecrets"
INSTANCE_SECRETS_RUNTIME_SUBDIRECTORY = "RuntimeInstanceSecrets"

# Mirrors HTTPConstants.h InstanceSecretFileExtension. The filename itself is
# just the port (see read_instance_secret()).
INSTANCE_SECRET_FILE_EXTENSION = ".txt"

# The C++ side writes two EGuidFormats::Digits GUIDs back to back: always
# 64 uppercase hex characters, never lowercase (unlike TOKEN_PATTERN, which
# accepts either case for the bearer token). A secret file holding anything
# else is refused rather than escalated to the next candidate or used as a key.
INSTANCE_SECRET_PATTERN = re.compile(r"^[0-9A-F]{64}$")

_LOGGER = logging.getLogger(__name__)


def uaip_dir(project_root: Path) -> Path:
    """Return Saved/UAIP under `project_root`, without creating it."""
    return project_root / UAIP_DIR_RELATIVE


def token_search_order(port: int) -> tuple[str, ...]:
    """Return the two token filenames to try, in the order to try them.

    The port only decides *which file is checked first* - both filenames are
    always searched, because a project can run an Editor and a Runtime editor
    process side by side, and `-uaip-http-port=` lets either one move off its
    default port. Treating the port as anything stronger than a hint (e.g.
    skipping the "wrong" file outright) would make a token become invisible
    the moment someone passes that flag.

    A port that matches neither default keeps the Editor-first order, since
    that is the more common launch shape for interactive use.
    """
    if port == DEFAULT_RUNTIME_PORT:
        return (RUNTIME_TOKEN_FILENAME, EDITOR_TOKEN_FILENAME)

    return (EDITOR_TOKEN_FILENAME, RUNTIME_TOKEN_FILENAME)


def read_token(project_root: Path, port: int) -> tuple[str | None, str | None]:
    """Read the bearer token to use for `port`.

    Returns `(token, filename)` on success, `(None, None)` when no candidate
    yields a usable token. `token` is the exact string to send and to pass to
    `uaip_validation.redact_value()` afterwards - callers must not re-strip or
    re-case it, or the redaction guard can miss the value it is meant to mask.

    Every candidate in `token_search_order(port)` is tried in order, and a
    candidate is only accepted when it exists *and* its stripped content
    matches TOKEN_PATTERN. This is fail-closed on purpose: a token file that
    exists but holds something other than a 32-hex GUID (empty, whitespace,
    truncated by a concurrent write, or carrying a stray newline) is *not*
    escalated to the next candidate silently and is *not* sent as-is either.
    Sending it anyway would let two failure modes reach the network: an empty
    or whitespace-only value turns into a bare 'Bearer ' header, and a value
    containing a newline can carry a second header past `http.client` before
    it raises. Both are avoidable by refusing to send anything once the
    content fails validation, which is exactly what happens when this
    function returns `(None, None)` for that port - the caller's request
    goes out unauthenticated, the same as if no file existed at all.

    A WARNING is logged when the file that ends up supplying the token is not
    the one `token_search_order(port)` expected first for this port - e.g. a
    Runtime editor answering on 8765 because `-uaip-http-port=8765` was
    passed to it. This is a legitimate, supported launch shape, not an error;
    the log line exists so a human reading WatchDog.log can tell the two
    processes apart later.
    """
    search_order = token_search_order(port)
    expected_filename = search_order[0]

    for filename in search_order:
        candidate_path = uaip_dir(project_root) / filename
        try:
            raw = candidate_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue

        candidate_token = raw.strip()
        if not TOKEN_PATTERN.match(candidate_token):
            continue

        if filename != expected_filename:
            _LOGGER.warning(
                "Port %d expected the token in %s but found a valid token in "
                "%s instead; using it. This is normal when -uaip-http-port "
                "moved the other build off its default port.",
                port, expected_filename, filename,
            )

        return candidate_token, filename

    return None, None


def _fail(message: str) -> None:
    """Print a one-line reason and terminate with the argument-error status.

    Mirrors uaip_validation._fail exactly (same prefix, same exit code) so
    that a caller cannot tell, from the outside, which module rejected the
    input. Not imported from there because that name is private to
    uaip_validation and module boundaries in this tool set do not reach
    across private names (see uaip_validation.py's own note on `redact`
    being public for the same reason).
    """
    print(f"ERROR: {message}", file=sys.stderr)
    raise SystemExit(uaip_validation.EXIT_INVALID_ARGUMENTS)


def _validate_target(url: str) -> urllib.parse.SplitResult:
    """Parse `url` and confirm it names a single, unambiguous loopback target.

    This is the one point both `build_authenticated_request()` and
    `open_authenticated()` go through, so that the host actually validated
    and the host actually contacted can never be two different strings - the
    problem a separate '--host' argument would reintroduce (see the module
    docstring's design note on this file being the sole token owner).
    """
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError as exc:
        _fail(f"Could not parse URL {url!r}: {type(exc).__name__}")
        raise  # Unreachable; _fail always raises. Satisfies static analysis.

    if parts.scheme != "http":
        _fail(f"URL {url!r} must use the 'http' scheme, got {parts.scheme!r}.")

    try:
        hostname = parts.hostname
        port = parts.port
    except ValueError as exc:
        _fail(f"URL {url!r} has an unparsable host or port: {type(exc).__name__}")
        raise

    if hostname is None:
        _fail(f"URL {url!r} does not name a host.")
    if port is None or not (1 <= port <= 65535):
        _fail(f"URL {url!r} must name a port in 1-65535.")

    uaip_validation.assert_loopback_host(hostname)
    return parts


def build_authenticated_request(url: str, project_root: Path) -> urllib.request.Request:
    """Build a Request for `url`, with an 'Authorization' header when a token
    is available for the port `url` names.

    `url`'s host is validated with the same fail-closed rule
    `uaip_validation.assert_loopback_host()` applies everywhere else in this
    tool set; a non-loopback URL terminates the process with status 2 before
    any header is attached. The port used to look up the token is read from
    the parsed URL, not from a separate parameter, for the same reason
    `_validate_target()` parses the URL once: two independently-supplied
    values for "which port" can drift, and only the one embedded in the URL
    is the one the request will actually reach.

    No header is added when `read_token()` finds nothing usable - the request
    still comes back rather than failing, because an unauthenticated request
    is a legitimate probe outcome the caller (`uaip_probe`'s mode-detection
    logic) is designed to interpret, not an error.
    """
    parts = _validate_target(url)
    token, _filename = read_token(project_root, parts.port)

    request = urllib.request.Request(url)
    if token is not None:
        request.add_header("Authorization", f"Bearer {token}")

    return request


def open_authenticated(url: str, project_root: Path, timeout: float):
    """Send an authenticated request to `url` and return the opened response.

    This is the only function in the tool set that carries a token all the
    way from disk to the network. It is built from `build_authenticated_request()`
    followed by `uaip_validation.open_local()` so that every hardening
    `open_local()` applies (no proxy, no redirect) covers the one call site
    that actually has something worth stealing. The `Request` object itself
    is never returned to the caller - only the opened response - so that
    nothing outside this module ever holds a reference to a header carrying
    the token.
    """
    request = build_authenticated_request(url, project_root)
    return uaip_validation.open_local(request, timeout)


# ---------------------------------------------------------------------------
# Instance proof: confirming a port is this project's UAIP editor before any
# credential is attached to it (Architecture Section 6.15).
# ---------------------------------------------------------------------------


class InstanceProofFailure(str, Enum):
    """Why verify_instance_proof() could not trust `host:port` before any credential is sent.

    Every member is one of the distinguishable rejection reasons Architecture
    Section 6.15 calls for, so a caller (exec.py, launch_editor.py) can choose
    a different message for each rather than a single generic "could not
    verify".
    """

    # GET PATH_INSTANCE_PROOF answered 404: this editor predates the route, or
    # nothing UAIP-shaped is listening at all.
    ROUTE_NOT_FOUND = "route_not_found"

    # No request could be completed: refused, timed out, or the connection
    # otherwise never produced a status line.
    UNREACHABLE = "unreachable"

    # A response came back, but not the fixed shape the wire contract
    # promises (not JSON, not an object, a field missing or of the wrong
    # type, an unexpected Algorithm/Version, an unrecognised Mode, an
    # oversized body, or a non-200 status other than 404).
    MALFORMED_RESPONSE = "malformed_response"

    # No instance secret file for this port could be read in either build
    # subdirectory (missing, unreadable, or not 64 uppercase hex characters).
    SECRET_UNAVAILABLE = "secret_unavailable"

    # The response's own Proof did not match what this project's secret would
    # have produced: the answering process does not hold the secret, whatever
    # else it claims.
    PROOF_MISMATCH = "proof_mismatch"

    # The proof was genuine, but for a different port than the one dialled -
    # a forwarder relaying a real editor's answer from elsewhere.
    PORT_MISMATCH = "port_mismatch"


@dataclass(frozen=True)
class InstanceProofResult:
    """Outcome of one verify_instance_proof() call."""

    # True only when every check below passed: the response was well-formed,
    # a local secret was found, the proof matched it, and the response named
    # the port that was actually dialled.
    ok: bool

    # None when ok is True; otherwise the one InstanceProofFailure this call
    # stopped at. Checks short-circuit, so at most one reason is ever
    # reported even when several would have failed.
    failure: InstanceProofFailure | None

    # The response's own Mode / AuthRequired, echoed back so the caller can
    # decide whether to attach a credential at all (AuthRequired) and which
    # transport it is talking to (Mode). Both are None when ok is False: a
    # value this call could not verify is not one a caller should act on.
    mode: str | None
    auth_required: bool | None

    # One-line, human-readable explanation, safe to print. Never embeds text
    # read from the port: every value going into it is either produced by
    # this process (the URL, the port number) or one of the small set of
    # closed values the wire contract defines (a status code, an exception
    # class name) - never response body content.
    detail: str


class _InstanceProofFields(NamedTuple):
    """The four response fields verify_instance_proof() still needs, once the
    Algorithm, Version and general shape have already been confirmed."""

    port: int
    mode: str
    auth_required: bool
    proof: str


def instance_secret_search_order(port: int) -> tuple[str, ...]:
    """Return the two instance-secret subdirectories to try, in the order to try them.

    Mirrors token_search_order()'s reasoning one level down: the secret's
    *filename* is always the port, and it is the *subdirectory*
    (InstanceSecrets vs RuntimeInstanceSecrets) that differs by build. A port
    that could belong to either build - moved off its default by
    -uaip-http-port, or simply unrecognised - is searched in both
    subdirectories rather than assumed to belong to one.
    """
    if port == DEFAULT_RUNTIME_PORT:
        return (INSTANCE_SECRETS_RUNTIME_SUBDIRECTORY, INSTANCE_SECRETS_EDITOR_SUBDIRECTORY)

    return (INSTANCE_SECRETS_EDITOR_SUBDIRECTORY, INSTANCE_SECRETS_RUNTIME_SUBDIRECTORY)


def read_instance_secret(project_root: Path, port: int) -> tuple[str | None, str | None]:
    """Read the instance secret bound to `port`.

    Returns `(secret, subdirectory)` on success, `(None, None)` when no
    candidate yields a usable secret. Fail-closed in the same shape as
    read_token(): a secret file that exists but does not hold exactly 64
    uppercase hex characters is not escalated to the other subdirectory
    silently and is not used as a key either - a truncated or corrupted
    secret must never be handed to compute_instance_proof() as if it were a
    real one.

    A WARNING is logged when the file that ends up supplying the secret is
    not the one instance_secret_search_order(port) expected first - the same
    signal read_token() gives for a token found in the "wrong" file.
    """
    search_order = instance_secret_search_order(port)
    expected_subdirectory = search_order[0]
    filename = f"{port}{INSTANCE_SECRET_FILE_EXTENSION}"

    for subdirectory in search_order:
        candidate_path = uaip_dir(project_root) / subdirectory / filename
        try:
            raw = candidate_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue

        candidate_secret = raw.strip()
        if not INSTANCE_SECRET_PATTERN.match(candidate_secret):
            continue

        if subdirectory != expected_subdirectory:
            _LOGGER.warning(
                "Port %d expected its instance secret in %s but found a valid "
                "one in %s instead; using it. This is normal when "
                "-uaip-http-port moved the other build off its default port.",
                port, expected_subdirectory, subdirectory,
            )

        return candidate_secret, subdirectory

    return None, None


def compute_instance_proof(
    secret: str, challenge: str, port: int, mode: str, auth_required: bool
) -> str:
    """Compute the HMAC-SHA1 proof C++'s FInstanceProof::ComputeProof() signs.

    `secret` is the instance secret's 64 ASCII characters, used as the HMAC
    key exactly as read from the file (never re-cased). `message` reproduces
    the signed layout byte for byte: the fixed prefix, then challenge, port,
    mode and the lowercase literal "true"/"false", each on its own line with
    no trailing newline after the last one. Both sides are encoded as UTF-8
    before hashing, matching the engine's FTCHARToUTF8 conversion (the secret
    is pure hex, so its ASCII and UTF-8 encodings are identical byte for
    byte). The result is always 40 lowercase hex characters - the engine's own
    hex encoder for this value, not the uppercase FSHAHash::ToString().
    """
    message = "\n".join(
        (
            INSTANCE_PROOF_MESSAGE_PREFIX,
            challenge,
            str(port),
            mode,
            "true" if auth_required else "false",
        )
    )
    return hmac.new(secret.encode("ascii"), message.encode("utf-8"), hashlib.sha1).hexdigest()


def _parse_instance_proof_fields(payload: object) -> _InstanceProofFields | None:
    """Validate a decoded instance-proof response body against the wire contract.

    Returns None for anything that does not have the exact shape the C++ side
    promises: not an object, a missing or mistyped field, an unexpected
    Algorithm or Version, an unrecognised Mode, or a Proof that is not 40
    lowercase hex characters. None is deliberately not more specific than
    InstanceProofFailure.MALFORMED_RESPONSE - a caller that cannot trust the
    shape of the response has nothing more precise to say about it.

    bool is a subclass of int in Python, so an isinstance(x, int) check alone
    would accept JSON true/false for Port or Version; both are checked
    against bool explicitly for that reason.
    """
    if not isinstance(payload, dict):
        return None

    if payload.get(INSTANCE_PROOF_KEY_ALGORITHM) != INSTANCE_PROOF_ALGORITHM:
        return None

    version = payload.get(INSTANCE_PROOF_KEY_VERSION)
    if isinstance(version, bool) or not isinstance(version, int) or version != INSTANCE_PROOF_VERSION:
        return None

    port = payload.get(INSTANCE_PROOF_KEY_PORT)
    if isinstance(port, bool) or not isinstance(port, int):
        return None

    mode = payload.get(INSTANCE_PROOF_KEY_MODE)
    if mode not in (INSTANCE_PROOF_MODE_FULL_HTTP, INSTANCE_PROOF_MODE_MCP_ONLY):
        return None

    auth_required = payload.get(INSTANCE_PROOF_KEY_AUTH_REQUIRED)
    if not isinstance(auth_required, bool):
        return None

    proof = payload.get(INSTANCE_PROOF_KEY_PROOF)
    if not isinstance(proof, str) or not INSTANCE_PROOF_PROOF_PATTERN.match(proof):
        return None

    return _InstanceProofFields(port=port, mode=mode, auth_required=auth_required, proof=proof)


def _instance_proof_failure(failure: InstanceProofFailure, detail: str) -> InstanceProofResult:
    """Build a failed InstanceProofResult.

    mode/auth_required stay None - see InstanceProofResult's own note on why a
    failed call never guesses them.
    """
    return InstanceProofResult(
        ok=False, failure=failure, mode=None, auth_required=None, detail=detail
    )


def verify_instance_proof(
    host: str,
    port: int,
    project_root: Path,
    timeout: float = INSTANCE_PROOF_TIMEOUT_SECONDS,
) -> InstanceProofResult:
    """Confirm `host:port` is this project's UAIP editor before any credential is sent.

    Implements Architecture Section 6.15's client-side procedure: generate a
    fresh challenge, GET PATH_INSTANCE_PROOF with it (no credential attached -
    this is the one route that answers without one), validate the response's
    shape and Algorithm/Version, look up the local instance secret for `port`,
    recompute the proof with compute_instance_proof() and compare it against
    the response with hmac.compare_digest(), then confirm the response's own
    Port matches the port actually dialled. Checks are ordered so that each
    one only runs once the ones before it have passed, and the first one that
    fails is the only InstanceProofResult.failure reported.

    Callers (exec.py, launch_editor.py) must only attach a credential after
    `result.ok` is True, and then only when `result.auth_required` is True;
    `result.mode` distinguishes the full-HTTP transport this tool set talks to
    from an MCP-only editor it cannot use. This function never reads a token
    file or attaches an Authorization header itself - keeping that split
    means a failed verification is never adjacent, in this function, to the
    code that would have sent a credential.

    `host` is validated the same way build_authenticated_request() validates
    it: loopback only, fail-closed. The instance secret is looked up for the
    port actually dialled, not the port the response claims to be - a
    response naming a different port could only have come from a forwarder or
    a second local editor, and the secret for *this* port is the only one
    this call has any reason to trust.
    """
    uaip_validation.assert_loopback_host(host)

    challenge = secrets.token_hex(32)
    url = (
        f"http://{uaip_validation.format_authority(host, port)}"
        f"{PATH_INSTANCE_PROOF}?{INSTANCE_PROOF_CHALLENGE_QUERY_PARAM}={challenge}"
    )
    request = urllib.request.Request(url, method="GET")

    try:
        with uaip_validation.open_local(request, timeout) as response:
            status_code = response.status
            raw_body = response.read(INSTANCE_PROOF_MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return _instance_proof_failure(
                InstanceProofFailure.ROUTE_NOT_FOUND,
                f"{host}:{port} answered 404 for {PATH_INSTANCE_PROOF}; it either "
                "predates the instance-proof route or is not a UAIP editor.",
            )
        return _instance_proof_failure(
            InstanceProofFailure.MALFORMED_RESPONSE,
            f"{host}:{port} answered status {exc.code} for {PATH_INSTANCE_PROOF}, "
            "not the expected 200.",
        )
    except TimeoutError as exc:
        # Must precede the OSError clause: TimeoutError derives from it.
        return _instance_proof_failure(
            InstanceProofFailure.UNREACHABLE,
            f"Could not reach {host}:{port}: {type(exc).__name__}: {exc}.",
        )
    except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
        return _instance_proof_failure(
            InstanceProofFailure.UNREACHABLE,
            f"Could not reach {host}:{port}: {type(exc).__name__}: {exc}.",
        )

    if status_code != 200:
        return _instance_proof_failure(
            InstanceProofFailure.MALFORMED_RESPONSE,
            f"{host}:{port} answered status {status_code} for {PATH_INSTANCE_PROOF}, "
            "not the expected 200.",
        )

    if len(raw_body) > INSTANCE_PROOF_MAX_RESPONSE_BYTES:
        return _instance_proof_failure(
            InstanceProofFailure.MALFORMED_RESPONSE,
            f"{host}:{port}'s instance-proof response exceeded "
            f"{INSTANCE_PROOF_MAX_RESPONSE_BYTES} bytes.",
        )

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return _instance_proof_failure(
            InstanceProofFailure.MALFORMED_RESPONSE,
            f"{host}:{port}'s instance-proof response was not valid UTF-8 JSON.",
        )

    fields = _parse_instance_proof_fields(payload)
    if fields is None:
        return _instance_proof_failure(
            InstanceProofFailure.MALFORMED_RESPONSE,
            f"{host}:{port}'s instance-proof response did not have the expected shape.",
        )

    secret, _subdirectory = read_instance_secret(project_root, port)
    if secret is None:
        return _instance_proof_failure(
            InstanceProofFailure.SECRET_UNAVAILABLE,
            f"No usable instance secret was found for port {port} under "
            f"{uaip_dir(project_root)}.",
        )

    expected_proof = compute_instance_proof(
        secret, challenge, fields.port, fields.mode, fields.auth_required
    )
    if not hmac.compare_digest(expected_proof, fields.proof):
        return _instance_proof_failure(
            InstanceProofFailure.PROOF_MISMATCH,
            f"{host}:{port} did not know this project's instance secret.",
        )

    if fields.port != port:
        return _instance_proof_failure(
            InstanceProofFailure.PORT_MISMATCH,
            f"{host}:{port}'s instance-proof response named port {fields.port}, "
            "not the port dialled.",
        )

    return InstanceProofResult(
        ok=True,
        failure=None,
        mode=fields.mode,
        auth_required=fields.auth_required,
        detail=f"{host}:{port} verified as this project's UAIP editor (mode={fields.mode}).",
    )
