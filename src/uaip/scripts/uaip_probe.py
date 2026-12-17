# Copyright 2026 Naotsun. Licensed under the MIT License.

"""Transport reachability and transport-mode detection for a local UE editor.

This module answers exactly one question: what does the editor's HTTP port
answer right now, and which transport is behind it? It deliberately knows
nothing about process liveness, crash markers, credentials or project identity.
Those belong to the modules that own them, and keeping them out of here is what
lets a probe result be combined with "is this the process I expect" without this
module having to reason about either.

Concretely, this module never reads a token file and never sends a credential
header. A probe that authenticated itself would report "healthy" for an editor
whose credential check is the very thing a diagnosis needs to observe, and it
would put a secret on a code path whose whole purpose is to talk to a port that
is not guaranteed to be held by the editor.

The Python MCP bridge's ``editor_probe.py`` is a sibling implementation of the same
detection rules living on the other side of a packaging boundary (it depends on
httpx, which this tool set may not have). When a detection rule changes, change
both at the same time. One difference is intentional and must not be
"unified away": the fail direction for an unexpected ``OSError`` from the TCP
probe differs because the callers differ. See ``probe_tcp``.
"""

from __future__ import annotations

import http.client
import socket
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum

import uaip_validation

# Split so that one poll costs at most one TCP attempt plus one request, and
# stays inside the five-second budget a polling loop is allowed to spend.
PROBE_TCP_TIMEOUT_SECONDS = 1.0
PROBE_PING_TIMEOUT_SECONDS = 3.0

# Mirrors HTTPConstants.h PathHealth / ContentTypeJson, MCPConstants.h PathMCP.
# A contract test compares these against the C++ headers; do not edit one side
# alone.
PATH_HEALTH = "/uaip/health"
PATH_MCP = "/mcp"
CONTENT_TYPE_JSON = "application/json"

# Command-line spelling for "detect the mode yourself".
MODE_HINT_AUTO = "auto"

# Upper bound on the response body fragment kept for diagnosis. The body comes
# from whatever holds the port, so it is read with a ceiling rather than in
# full.
MAX_FOREIGN_BODY_BYTES = 512

# Upper bound on an assembled detail string. Bounding the whole line, not only
# the foreign fragment, is what keeps a detail printable as one record.
MAX_DETAIL_CHARS = 400


class ProbeMode(str, Enum):
    """Which transport answered the port.

    UNKNOWN is a result-only value: it means "the answer does not identify a
    UAIP transport", which is never something a caller can ask for. It is
    therefore absent from MODE_HINT_CHOICES.
    """

    FULL_HTTP = "http"
    MCP_ONLY = "mcp"
    UNKNOWN = "unknown"


class AuthState(str, Enum):
    """How the editor's authorisation layer reacted to an unauthenticated call.

    PASSED means "the request got through the authorisation layer", not "a
    credential was accepted" - the probe never sends one. It is produced by the
    MCP transport's localhost guard letting the request through.
    """

    PASSED = "passed"
    REJECTED = "rejected"
    REQUIRED_NOT_SENT = "required"
    NOT_ENFORCED = "not-enforced"
    UNKNOWN = "unknown"


MODE_HINT_CHOICES: tuple[str, ...] = (
    MODE_HINT_AUTO,
    ProbeMode.FULL_HTTP.value,
    ProbeMode.MCP_ONLY.value,
)


@dataclass(frozen=True)
class ProbeResult:
    """Outcome of one probe_endpoints() call."""

    # Result of a TCP probe, when one was performed by the caller. This module's
    # probe_endpoints() never opens a bare socket of its own, so it always
    # reports None here; probe_tcp() is a separate call precisely because the
    # two observations answer different questions and callers combine them
    # differently.
    port_listening: bool | None

    # True only for HTTP 200. Deliberately NOT a readiness signal: an editor
    # that requires a credential answers 401 to every probe, so gating on
    # ping_ok would make "ready" structurally unreachable. Use reachable.
    ping_ok: bool

    # Status code of the request the verdict was drawn from, or None when no
    # status line came back at all.
    status_code: int | None

    mode: ProbeMode
    auth_state: AuthState

    # One-line, sanitised human-readable explanation. May embed a bounded
    # fragment of text produced by another process; see _build_detail().
    detail: str

    @property
    def reachable(self) -> bool:
        """True when an HTTP status line came back, whatever the code.

        Invariant: reachability is decided by the presence of a status line
        alone. The value of the code only feeds mode, auth_state and detail.
        """
        return self.status_code is not None


@dataclass(frozen=True)
class ModeProbeStep:
    """One request the detection may issue.

    The detection is expressed as a table of these rather than as control flow
    so that a third transport costs one entry instead of a new branch in every
    caller.
    """

    mode: ProbeMode
    method: str
    path: str
    headers: Mapping[str, str]
    body: bytes | None
    timeout: float


STEP_MCP = ModeProbeStep(
    mode=ProbeMode.MCP_ONLY,
    method="POST",
    path=PATH_MCP,
    headers={"Content-Type": CONTENT_TYPE_JSON},
    body=b'{"jsonrpc":"2.0","id":0,"method":"ping","params":{}}',
    timeout=PROBE_PING_TIMEOUT_SECONDS,
)

STEP_HEALTH = ModeProbeStep(
    mode=ProbeMode.FULL_HTTP,
    method="GET",
    path=PATH_HEALTH,
    headers={},
    body=None,
    timeout=PROBE_PING_TIMEOUT_SECONDS,
)

AUTO_PROBE_ORDER: tuple[ModeProbeStep, ...] = (STEP_MCP, STEP_HEALTH)

# Applied to every request, and merged under each step's own headers so that a
# step added later cannot forget it. The MCP route validates the content type as
# the first thing it does after routing and answers 415 on a mismatch, while
# urllib.request substitutes 'application/x-www-form-urlencoded' whenever a body
# is present and no type was given. Omitting this therefore turns every MCP-mode
# editor into a permanent 415, which reads as "unknown transport" - the exact
# class of misdiagnosis this module exists to remove.
_MANDATORY_HEADERS: Mapping[str, str] = {"Content-Type": CONTENT_TYPE_JSON}

# --------------------------------------------------------------------------
# Detection table. Reproduced here in full so the rules can be read without
# leaving the file.
#
# Step 1 - POST /mcp (skipped when the caller pinned the mode to 'http'):
#
#   status | follow-up   | mode      | auth_state        | reachable
#   -------+-------------+-----------+-------------------+----------
#   200    | none        | MCP_ONLY  | PASSED            | True
#   403    | none        | MCP_ONLY  | REJECTED          | True
#   401    | none        | FULL_HTTP | REQUIRED_NOT_SENT | True
#   404/405| GET health  | see below | see below         | True
#   415    | none        | UNKNOWN   | UNKNOWN           | True
#   other  | none        | UNKNOWN   | UNKNOWN           | True
#   no rsp | none        | UNKNOWN   | UNKNOWN           | False
#
# Step 2 - GET /uaip/health (the follow-up, and the whole detection when the
# caller pinned the mode to 'http'):
#
#   status | mode      | auth_state        | note
#   -------+-----------+-------------------+---------------------------------
#   200    | FULL_HTTP | NOT_ENFORCED      | authentication very likely off
#   401    | FULL_HTTP | REQUIRED_NOT_SENT | the expected full-HTTP answer
#   other  | UNKNOWN   | UNKNOWN           | an HTTP server answers but no
#          |           |                   | UAIP route was found
#
# The last row is a real path, not a hypothetical one: route binding failures
# are logged as errors and then execution continues, so the listener comes up
# with some or all routes missing. Reporting that as FULL_HTTP would read a
# broken editor as a healthy one.
#
# The "other" row's wording depends on how this step was reached. Reached as
# the follow-up to a 404/405 from POST /mcp, a 404 here cannot mean "this
# editor might be MCP-only": that hypothesis was already ruled out by the
# first request, so restating it would be a misleading guess dressed up as a
# diagnosis. Reached because the caller pinned the mode to 'http', POST /mcp
# was never tried, so the same guess is still the best available lead. See
# _explain()'s is_follow_up parameter.
#
# 405 is unreachable against the current engine (its HTTP connection answers 404
# for both an unbound path and a verb mismatch). The branch is kept as a safety
# valve for future engine versions and costs nothing.
# --------------------------------------------------------------------------

_MCP_DECISIONS: Mapping[int, tuple[ProbeMode, AuthState]] = {
    200: (ProbeMode.MCP_ONLY, AuthState.PASSED),
    401: (ProbeMode.FULL_HTTP, AuthState.REQUIRED_NOT_SENT),
    403: (ProbeMode.MCP_ONLY, AuthState.REJECTED),
}

_HEALTH_DECISIONS: Mapping[int, tuple[ProbeMode, AuthState]] = {
    200: (ProbeMode.FULL_HTTP, AuthState.NOT_ENFORCED),
    401: (ProbeMode.FULL_HTTP, AuthState.REQUIRED_NOT_SENT),
}

# Codes on /mcp that say "this path is not what answered", and therefore justify
# one follow-up request instead of a verdict.
_FOLLOW_UP_STATUS_CODES = frozenset({404, 405})

_MCP_EXPLANATIONS: Mapping[int, str] = {
    200: "the MCP route answered and its localhost guard let the request through",
    401: (
        "a credential was demanded, which only the full HTTP transport does, "
        "so this port is not an MCP-only editor"
    ),
    403: (
        "the localhost guard actively refused the request (host, origin or peer "
        "address mismatch, a forwarding header, or a missing host header)"
    ),
    404: "nothing is mounted at this path",
    405: "the path exists but refuses this verb",
    415: (
        "the MCP route refused the content type, so the request never reached "
        "the transport's own logic"
    ),
}

_HEALTH_EXPLANATIONS: Mapping[int, str] = {
    200: (
        "the health endpoint answered without demanding a credential, so this "
        "editor was very likely started with authentication disabled"
    ),
    401: (
        "the health endpoint demanded a credential, which is the expected "
        "answer for a full HTTP transport probed without one"
    ),
    # Only reachable when this step is the whole detection (mode_hint='http'),
    # never when it runs as the follow-up to a 404/405 from POST /mcp: that
    # request already ruled out the MCP-only guess, so _explain() substitutes
    # _HEALTH_FALLBACK_EXPLANATION for a follow-up 404 instead of reading this
    # entry. See the "Step 2" note above.
    404: (
        "the health endpoint is not mounted; the editor may be running the "
        "MCP-only transport"
    ),
}

_HEALTH_FALLBACK_EXPLANATION = (
    "an HTTP server answers on this port but no UAIP endpoint was found; "
    "another process may hold the port, or route binding failed while the "
    "listener still came up"
)

_NO_RESPONSE_EXPLANATION = "no HTTP status line came back"

_NO_FOLLOW_UP_NOTE = (
    "the health endpoint was not tried because the caller pinned the mode to "
    "'mcp'; a pinned probe is one request by contract"
)

_FOLLOW_UP_TRANSPORT_FAILURE_NOTE = (
    "the follow-up request failed at the transport level, so the first "
    "request's status code is kept and reachability still reflects the status "
    "line that did come back"
)


def parse_mode_hint(value: str) -> ProbeMode | None:
    """Translate a command-line mode value into a hint, with 'auto' as None.

    None means "detect it", which is why it is the hint's absence rather than a
    ProbeMode member: a hint is an optimisation that saves one request, not a
    third kind of transport.

    Raises ValueError for anything outside MODE_HINT_CHOICES. Every caller
    derives its argparse choices from that tuple, so reaching this is a
    programming error rather than user input.
    """
    if value == MODE_HINT_AUTO:
        return None

    for mode in (ProbeMode.FULL_HTTP, ProbeMode.MCP_ONLY):
        if value == mode.value:
            return mode

    raise ValueError(
        f"Unknown mode hint {value!r}. Expected one of "
        f"{', '.join(MODE_HINT_CHOICES)}."
    )


def probe_tcp(
    host: str, port: int, timeout: float = PROBE_TCP_TIMEOUT_SECONDS
) -> bool | None:
    """Report whether the port accepts a TCP connection, as a three-valued answer.

    True = listening, False = nothing is listening, None = undecidable.

    A timeout counts as "nothing is listening". On loopback the kernel completes
    the handshake and queues the connection in the backlog without the
    application accepting it, so a listening socket answers in microseconds even
    while the editor's game thread is fully blocked. Some hosts never deliver
    ConnectionRefusedError for a closed loopback port (a local firewall or
    filtering driver drops the SYN instead), which leaves the timeout as the only
    available signal for "closed".

    Any other OSError is undecidable and is reported as such. This is the one
    place where this module and the Python MCP bridge's editor_probe.py differ on
    purpose:

      exception              | editor_probe._probe_tcp | probe_tcp
      -----------------------+-------------------------+----------
      ConnectionRefusedError | False                   | False
      socket.timeout         | False                   | False
      TimeoutError           | False                   | False
      other OSError          | True (fail-safe)        | None
      EHOSTUNREACH           | True                    | None

    The bridge must never tear down a live editor, so it rounds the unknown up
    to "listening". The tools here include a diagnostic that would report a
    false negative if it rounded an unexpected error into a success, so the
    ambiguity is handed to the caller instead. Callers decide the fail
    direction: a monitoring loop treats None as listening, a diagnostic prints
    it as unknown and does not count it as evidence of reachability.

    The caller is responsible for having validated the host (see
    uaip_validation.assert_loopback_host); this function does not terminate the
    process.
    """
    target = uaip_validation.normalize_host(host)
    try:
        with socket.create_connection((target, port), timeout=timeout):
            return True
    except ConnectionRefusedError:
        return False
    except TimeoutError:
        # Must precede the OSError clause: TimeoutError derives from OSError,
        # and socket.timeout is an alias of it on every supported version, so
        # this one clause covers both spellings.
        return False
    except OSError:
        return None


def probe_endpoints(
    host: str, port: int, mode_hint: ProbeMode | None = None
) -> ProbeResult:
    """Detect which transport answers the port, without sending a credential.

    Request count by hint:

      hint       | steps                               | requests
      -----------+-------------------------------------+---------
      None       | POST /mcp, then GET /uaip/health if | 1 - 2
                 | the first answer does not identify  |
                 | the transport                       |
      MCP_ONLY   | POST /mcp                           | 1
      FULL_HTTP  | GET /uaip/health                    | 1

    A pinned hint always costs exactly one request; that is what lets a polling
    loop stay inside its per-poll budget. The hint is an optimisation, not a
    source of truth: when the measurement disagrees with it, the measured mode
    wins and the disagreement is stated in detail.

    The caller is responsible for having validated the host (see
    uaip_validation.assert_loopback_host).
    """
    if mode_hint is ProbeMode.FULL_HTTP:
        status_code, foreign_text = _send(host, port, STEP_HEALTH)
        return _decide_from_health(
            status_code, foreign_text, first_status_code=None, mode_hint=mode_hint
        )

    return _decide_from_mcp(
        host, port, allow_follow_up=mode_hint is None, mode_hint=mode_hint
    )


def _decide_from_mcp(
    host: str, port: int, allow_follow_up: bool, mode_hint: ProbeMode | None
) -> ProbeResult:
    """Run POST /mcp and apply the first table, optionally taking the follow-up."""
    status_code, foreign_text = _send(host, port, STEP_MCP)
    detail = _build_detail(STEP_MCP, status_code, foreign_text)

    if status_code is None:
        return _make_result(None, ProbeMode.UNKNOWN, AuthState.UNKNOWN, detail)

    if status_code in _FOLLOW_UP_STATUS_CODES:
        if not allow_follow_up:
            return _make_result(
                status_code,
                ProbeMode.UNKNOWN,
                AuthState.UNKNOWN,
                _with_note(detail, _NO_FOLLOW_UP_NOTE),
            )

        follow_up_status, follow_up_text = _send(host, port, STEP_HEALTH)
        return _decide_from_health(
            follow_up_status,
            follow_up_text,
            first_status_code=status_code,
            mode_hint=mode_hint,
        )

    decision = _MCP_DECISIONS.get(status_code)
    if decision is None:
        return _make_result(
            status_code, ProbeMode.UNKNOWN, AuthState.UNKNOWN, detail
        )

    mode, auth_state = decision
    return _make_result(
        status_code, mode, auth_state, _with_hint_warning(detail, mode_hint, mode)
    )


def _decide_from_health(
    status_code: int | None,
    foreign_text: str | None,
    first_status_code: int | None,
    mode_hint: ProbeMode | None,
) -> ProbeResult:
    """Apply the second table, either as a follow-up or as the whole detection."""
    # first_status_code is only ever set by the follow-up call in
    # _decide_from_mcp(): the direct mode_hint='http' path always passes None.
    # It therefore doubles as "was POST /mcp already tried and did it already
    # answer", which _build_detail() needs to pick the right 404 explanation.
    is_follow_up = first_status_code is not None
    detail = _build_detail(
        STEP_HEALTH, status_code, foreign_text, is_follow_up=is_follow_up
    )

    # When the follow-up dies at the transport level but the first request did
    # return a status line, the port demonstrably spoke HTTP. Reporting None
    # here would flip reachable to False and contradict that observation, so the
    # earlier code is kept.
    effective_status_code = (
        status_code if status_code is not None else first_status_code
    )
    if status_code is None and first_status_code is not None:
        detail = _with_note(detail, _FOLLOW_UP_TRANSPORT_FAILURE_NOTE)

    decision = (
        _HEALTH_DECISIONS.get(status_code) if status_code is not None else None
    )
    if decision is None:
        return _make_result(
            effective_status_code, ProbeMode.UNKNOWN, AuthState.UNKNOWN, detail
        )

    mode, auth_state = decision
    return _make_result(
        effective_status_code,
        mode,
        auth_state,
        _with_hint_warning(detail, mode_hint, mode),
    )


def _make_result(
    status_code: int | None, mode: ProbeMode, auth_state: AuthState, detail: str
) -> ProbeResult:
    """Assemble a ProbeResult, deriving the two booleans from the status code."""
    return ProbeResult(
        # This function never opens a bare socket, so it has no observation to
        # report here. probe_tcp() is the separate call that answers it.
        port_listening=None,
        ping_ok=status_code == 200,
        status_code=status_code,
        mode=mode,
        auth_state=auth_state,
        detail=detail,
    )


def _send(host: str, port: int, step: ModeProbeStep) -> tuple[int | None, str | None]:
    """Issue one step and return (status code, foreign text fragment).

    The transport's exception types are absorbed here so that they never reach
    the vocabulary above: everything becomes either a status code or None. The
    text that comes back with a failure is foreign input and is handed to the
    caller unprocessed, because _build_detail() is the single place that decides
    how foreign text is redacted and bounded.

    Every request goes through uaip_validation.open_local(), which disables
    proxies and refuses redirects. A probe that followed a redirect could report
    a foreign host's 200 as a healthy, unauthenticated editor - which is the
    kind of misreading this module exists to prevent.

    No credential header is set here, and none is available to be set: this
    module never reads a token file.

    Note for anyone inspecting the request that comes out of here: urllib
    capitalises header keys, so the mandatory content type is stored as
    'Content-type'. Read it with Request.get_header(), which applies the same
    capitalisation, rather than indexing Request.headers with the wire spelling.
    """
    url = f"http://{uaip_validation.format_authority(host, port)}{step.path}"
    headers = dict(_MANDATORY_HEADERS)
    headers.update(step.headers)

    request = urllib.request.Request(
        url, data=step.body, headers=headers, method=step.method
    )

    try:
        with uaip_validation.open_local(request, step.timeout) as response:
            return response.status, None
    except urllib.error.HTTPError as exc:
        # A 4xx/5xx is a successful observation, not a failure: the status line
        # is exactly what the detection is after.
        return exc.code, _read_error_text(exc)
    except urllib.error.URLError as exc:
        return None, f"{type(exc).__name__}: {exc.reason}"
    except TimeoutError as exc:
        # Must precede the OSError clause; TimeoutError derives from OSError.
        return None, f"{type(exc).__name__}: {exc}"
    except (OSError, http.client.HTTPException) as exc:
        # http.client raises its own exception hierarchy from getresponse(), and
        # those are not OSError. Both land in the same bucket: no status line.
        return None, f"{type(exc).__name__}: {exc}"


def _read_error_text(error: urllib.error.HTTPError) -> str | None:
    """Read a bounded fragment of an error response, falling back to its reason.

    The body belongs to whoever holds the port, so it is read with a ceiling and
    never in full. A failure to read it is not a failure of the probe - the
    status code has already been observed - so the read is best effort.
    """
    try:
        raw = error.read(MAX_FOREIGN_BODY_BYTES)
    except (OSError, http.client.HTTPException, ValueError):
        raw = b""

    if raw:
        return raw.decode("utf-8", errors="replace")

    reason = getattr(error, "reason", None)
    return str(reason) if reason else None


def _build_detail(
    step: ModeProbeStep,
    status_code: int | None,
    foreign_text: str | None,
    *,
    is_follow_up: bool = False,
) -> str:
    """Compose the one-line explanation for one step's outcome.

    Taking foreign_text as a parameter is deliberate. It is the only reason this
    function has to redact and bound anything, and a version that composed its
    output purely from values this process produced would make the redaction
    unreachable code and the tests that assert on it vacuously true.

    is_follow_up distinguishes GET /uaip/health run after POST /mcp already
    answered 404/405 from GET /uaip/health run as the whole detection (a
    pinned 'http' hint). It only changes which explanation _explain() picks
    for a handful of status codes; every caller other than _decide_from_health
    leaves it at the default because they are never reached as that follow-up.

    Foreign text is put through three transformations, in this order:

      1. Square brackets are folded to parentheses. Callers print reports as
         '[STATUS] Title: detail', and text that came back from an unknown
         process must not be able to forge that shape from inside the detail.
      2. redact(), which masks credentials that appear with an identifying
         context. It runs first so that it sees the credential before any
         truncation can split it in half.
      3. sanitize_foreign_text(), which collapses the text to a single line,
         strips control characters and truncates it.

    The assembled line is bounded again as a whole, so the return value is one
    line of at most MAX_DETAIL_CHARS characters no matter what came back.
    """
    if status_code is None:
        outcome = f"{step.method} {step.path} -> {_NO_RESPONSE_EXPLANATION}"
    else:
        outcome = f"{step.method} {step.path} -> {status_code}"

    parts = [outcome]

    explanation = _explain(step, status_code, is_follow_up)
    if explanation:
        parts.append(explanation)

    if foreign_text:
        neutralized = foreign_text.replace("[", "(").replace("]", ")")
        safe_text = uaip_validation.sanitize_foreign_text(
            uaip_validation.redact(neutralized)
        )
        if safe_text:
            # Quoted as a single token so the surrounding report structure stays
            # unambiguous even when the fragment contains punctuation.
            parts.append(f'body: "{safe_text}"')

    return _bound("; ".join(parts))


def _explain(step: ModeProbeStep, status_code: int | None, is_follow_up: bool = False) -> str:
    """Look up the prose for one (step, status code) pair."""
    if status_code is None:
        return ""

    if step.path == PATH_HEALTH:
        if is_follow_up and status_code == 404:
            # POST /mcp already answered 404/405, which already rules out an
            # MCP-only editor. Restating that guess here would contradict the
            # observation this same detection just made, so fall back to the
            # transport-agnostic "no UAIP endpoint found" explanation instead
            # of _HEALTH_EXPLANATIONS[404].
            return _HEALTH_FALLBACK_EXPLANATION
        return _HEALTH_EXPLANATIONS.get(status_code, _HEALTH_FALLBACK_EXPLANATION)

    return _MCP_EXPLANATIONS.get(status_code, "")


def _with_hint_warning(
    detail: str, mode_hint: ProbeMode | None, measured: ProbeMode
) -> str:
    """Append a warning when the measurement contradicts the caller's hint."""
    if mode_hint is None or measured is ProbeMode.UNKNOWN or measured is mode_hint:
        return detail

    return _with_note(
        detail,
        f"the caller expected mode '{mode_hint.value}' but this port answers as "
        f"'{measured.value}'; the measured value wins",
    )


def _with_note(detail: str, note: str) -> str:
    """Append a note produced by this process and re-bound the whole line."""
    return _bound(f"{detail}; {note}")


def _bound(detail: str) -> str:
    """Force a detail line to stay single-line and within the length ceiling."""
    return uaip_validation.sanitize_foreign_text(detail, MAX_DETAIL_CHARS)
