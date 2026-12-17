# Copyright 2026 Naotsun. Licensed under the MIT License.

"""
Input validation, output sanitisation and transport hardening for the UAIP tools.

This is the bottom layer of the script set: it performs no socket, filesystem or
subprocess work of its own beyond the two narrowly scoped helpers documented
below (``open_local`` issues the request the caller already built,
``load_json_bounded`` reads one small JSON file). Everything else here is a pure
function, so every other script can depend on it without creating a cycle.

Three responsibilities live here, and they share one reason to change: "what the
tools are allowed to accept as input, and what they are allowed to emit".

  1. Host validation / URL authority formatting. Normalisation happens in
     exactly one place so that the string that is validated and the string that
     is used to build the URL can never drift apart.
  2. Redaction. Two different strategies are provided on purpose; see ``redact``
     and ``redact_value``.
  3. Send-layer hardening. ``open_local`` is the only opener the tools use, so
     the validated host is the only host that is ever contacted.

Validation failures terminate the process with ``SystemExit(2)`` rather than
raising a domain exception: every consumer is a command-line tool whose contract
is "argument errors exit 2", and funnelling the decision here keeps the failure
mode identical across all of them.
"""

import ipaddress
import json
import re
import socket
import sys
import urllib.request
from pathlib import Path

# Exit status used for every rejected input. Matches the argparse convention the
# command-line tools already follow.
EXIT_INVALID_ARGUMENTS = 2

# The three spellings a loopback host may take, without square brackets. The
# bracketed IPv6 form is handled by normalize_host() before the lookup, never by
# adding a bracketed entry here - see assert_loopback_host() for why.
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})

REDACTION_PLACEHOLDER = "<redacted>"

# Every pattern below must keep group 1 (the context that identifies the match)
# and replace everything after it. The substitution template relies on that
# invariant, so a new pattern has to follow the same shape.
_TOKEN_PATTERNS = (
    # Context-qualified on purpose: a bare 32-hex string is also the shape of an
    # ArtifactId / SessionId (both are produced by the same GUID digit format on
    # the server), and callers legitimately need to read those. Only a hex run
    # that follows an authentication keyword is treated as a credential.
    re.compile(r"(?i)((?:bearer|authorization|token)\W{0,8})\b[0-9a-f]{32}\b"),
    # Consume to the end of the line. A trailing '\S+' would only swallow the
    # scheme word and leave the credential itself in the output.
    re.compile(r"(?im)^(.*authorization\s*:).*$"),
)

_REDACTION_TEMPLATE = r"\g<1>" + REDACTION_PLACEHOLDER

# Below this length a secret is too short to be replaced safely: the value would
# collide with unrelated substrings of the text and corrupt the output.
MIN_REDACTABLE_SECRET_CHARS = 8

# Read ceiling for the small JSON descriptors the tools consume (.uproject and
# Build.version). Both live in a location the tools do not control, so the size
# is bounded before any read happens.
MAX_JSON_BYTES = 1024 * 1024

# Default ceiling for text that came from another process.
MAX_FOREIGN_TEXT_CHARS = 200

_TRUNCATION_SUFFIX = "...[truncated]"

# Control characters are stripped rather than escaped: they carry no information
# a reader needs, and leaving them in lets foreign text move the cursor around
# inside a terminal.
_CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f]")


def _fail(message: str) -> None:
    """Print a one-line reason and terminate with the argument-error status."""
    print(f"ERROR: {message}", file=sys.stderr)
    raise SystemExit(EXIT_INVALID_ARGUMENTS)


def normalize_host(host: str) -> str:
    """Strip the square brackets that wrap an IPv6 literal in a URL authority.

    A URL carries IPv6 as '[::1]' while socket APIs and the allowlist expect the
    bare '::1'. Normalising in one place is what keeps the two forms from
    diverging: putting '[::1]' in the allowlist instead would make
    getaddrinfo('[::1]') fail on most hosts and make format_authority() emit the
    malformed '[[::1]]:8765'. An IPv6 host that is always broken invites someone
    to "relax the check", which would remove the control altogether.

    Only a matched pair is removed. A half-bracketed value stays malformed and
    is rejected by the allowlist, which is the intended fail-closed direction.
    """
    if len(host) >= 2 and host.startswith("[") and host.endswith("]"):
        return host[1:-1]

    return host


def assert_loopback_host(host: str) -> None:
    """Terminate with status 2 unless the host resolves to loopback only.

    Two stages, both applied to the normalised host:

      1. A string allowlist, which fails fast on anything unexpected. The
         comparison is case-sensitive by design. Accepting 'LocalHost' would
         mean accepting a spelling no caller in this tool set produces, and a
         case-folding step is one more place where the validated string and the
         connected string can drift apart. Fail closed instead.
      2. Every address getaddrinfo() reports for that host must be a loopback
         address. Stage 1 alone trusts the name; stage 2 checks what the name
         actually resolves to on this machine, where 'localhost' is whatever the
         hosts file says it is.

    An empty or unresolvable result is a rejection, not a pass.
    """
    normalized = normalize_host(host)
    if normalized not in LOOPBACK_HOSTS:
        _fail(
            f"Host {host!r} is not a loopback host. "
            f"Allowed values: {', '.join(sorted(LOOPBACK_HOSTS))}. "
            "These tools only talk to an editor on this machine."
        )

    try:
        resolved = socket.getaddrinfo(normalized, None)
    except socket.gaierror as exc:
        _fail(f"Host {host!r} could not be resolved: {type(exc).__name__}")
        return

    if not resolved:
        _fail(f"Host {host!r} resolved to no address at all.")

    for family, _type, _proto, _canonname, sockaddr in resolved:
        if family not in (socket.AF_INET, socket.AF_INET6):
            _fail(f"Host {host!r} resolved to an unexpected address family.")

        # Drop the '%scope' suffix an IPv6 sockaddr may carry; ip_address()
        # rejects it and the scope has no bearing on loopback-ness.
        address_text = str(sockaddr[0]).split("%", 1)[0]
        try:
            address = ipaddress.ip_address(address_text)
        except ValueError:
            _fail(f"Host {host!r} resolved to an unparsable address.")
            return

        if not address.is_loopback:
            _fail(
                f"Host {host!r} resolves to the non-loopback address "
                f"{address_text}."
            )


def format_authority(host: str, port: int) -> str:
    """Build the 'host:port' authority for a URL, bracketing IPv6 literals.

    Works from the normalised host so that both '::1' and '[::1]' produce
    '[::1]:8765' instead of the malformed '[[::1]]:8765'.
    """
    normalized = normalize_host(host)
    if ":" in normalized:
        return f"[{normalized}]:{port}"

    return f"{normalized}:{port}"


def redact(text: str) -> str:
    """Mask credentials that appear with an identifying context around them.

    Pattern-based, so it works on text whose secrets this process never held -
    exception messages, response fragments, log lines. It deliberately leaves a
    bare 32-hex run alone: ArtifactId and SessionId have exactly the same shape,
    and masking them unconditionally would destroy the identifiers the command
    tool exists to report. Use redact_value() when the actual secret is known.
    """
    if not text:
        return text

    redacted = text
    for pattern in _TOKEN_PATTERNS:
        redacted = pattern.sub(_REDACTION_TEMPLATE, redacted)

    return redacted


def redact_value(text: str, secret: str | None) -> str:
    """Mask every occurrence of a known secret value.

    Value-based, and therefore only usable by the one tool that holds the secret
    in scope. It is a no-op when the secret is missing or shorter than
    MIN_REDACTABLE_SECRET_CHARS: an empty secret would have str.replace() insert
    the placeholder between every character and destroy the output, and a short
    secret would mask accidental matches in unrelated text.
    """
    if not text:
        return text

    if secret is None or len(secret) < MIN_REDACTABLE_SECRET_CHARS:
        return text

    return text.replace(secret, REDACTION_PLACEHOLDER)


def sanitize_foreign_text(text: str, max_chars: int = MAX_FOREIGN_TEXT_CHARS) -> str:
    """Make text produced by another process safe to print into an AI's context.

    The port these tools talk to is not guaranteed to be held by the editor, so
    any body, exception message or manifest line coming back from it is
    untrusted input. Redaction only looks for credentials; this is what bounds
    the text itself.

      1. Line breaks become the two-character escape '\\n' and every other C0
         control character (plus DEL) is dropped, so the result is always a
         single line. One log line stays one record no matter what came back.
      2. The result is truncated to max_chars, and the truncation is stated in
         the output rather than left silent.

    Callers embed the result as a single quoted token (detail: "<...>") so that
    foreign text cannot forge the '[STATUS] Title: detail' report shape.
    """
    if not text:
        return ""

    if max_chars <= 0:
        return ""

    collapsed = text.replace("\r\n", "\\n").replace("\r", "\\n").replace("\n", "\\n")
    collapsed = _CONTROL_CHARACTERS.sub("", collapsed)

    if len(collapsed) <= max_chars:
        return collapsed

    keep = max_chars - len(_TRUNCATION_SUFFIX)
    if keep <= 0:
        # max_chars is smaller than the notice itself; honour the ceiling.
        return collapsed[:max_chars]

    return collapsed[:keep] + _TRUNCATION_SUFFIX


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuses to follow redirects.

    The default handler copies the original headers - including the credential
    header - onto the redirect target. A process that has taken over the port
    could answer '302 Location: http://attacker/' and be handed the token, and
    the host validation performed before the request would never see that second
    host. Returning None leaves the 3xx unhandled, so the caller receives it as
    an error instead of a silent second request.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Never follow: the validated host must be the only host reached.
        return None


# Empty ProxyHandler: a loopback-only client must never honour http_proxy /
# ALL_PROXY. CPython builds the default opener's proxy list from the
# environment and does not bypass localhost automatically, so without this an
# exported proxy variable is enough to route a request for the local editor -
# headers included - through an external host. An outbound proxy is by
# definition unnecessary for a client that only ever talks to this machine, so
# there is no configuration worth honouring here. Do not "add proxy support"
# later: that reintroduces the exact path this exists to close.
_NO_PROXY_HANDLER = urllib.request.ProxyHandler({})

# NOTE for anyone asserting on the opener's wiring: _NO_PROXY_HANDLER does NOT
# appear in _LOCAL_OPENER.handlers. ProxyHandler installs its dispatch methods
# per configured scheme, so an empty one exposes none and OpenerDirector drops
# it. Passing it to build_opener still does the job, because that is what
# suppresses the environment-derived default. The correct assertion is therefore
# "no ProxyHandler is present in the chain", or better, an end-to-end check that
# a request still reaches loopback while http_proxy is set.
_LOCAL_OPENER = urllib.request.build_opener(
    _NO_PROXY_HANDLER,
    _NoRedirect(),
)


def open_local(request: urllib.request.Request, timeout: float):
    """Send a request through the loopback-only opener.

    Every HTTP call in this tool set goes through here so that the no-proxy and
    no-redirect guarantees hold for probes and authenticated calls alike. A probe
    that followed a redirect could report a foreign host's 200 as a healthy,
    unauthenticated editor.
    """
    return _LOCAL_OPENER.open(request, timeout=timeout)


def load_json_bounded(path: Path) -> dict:
    """Read a small JSON object, refusing anything oversized.

    The descriptors read through here (.uproject, Build.version) live in
    repository content, which is data the tools do not control. The size is
    checked before the read so an oversized file is never pulled into memory.
    Anything that is not a readable JSON object terminates with status 2, which
    is the same answer the callers would give for a malformed descriptor.
    """
    try:
        size = path.stat().st_size
    except OSError as exc:
        _fail(f"Could not stat {path}: {type(exc).__name__}")
        return {}

    if size > MAX_JSON_BYTES:
        _fail(
            f"{path} is {size} bytes, over the {MAX_JSON_BYTES} byte limit; "
            "refusing to read it."
        )

    try:
        # Read one byte past the limit as a second line of defence: the size
        # reported above can change between the stat and the read.
        with path.open("rb") as handle:
            raw = handle.read(MAX_JSON_BYTES + 1)
    except OSError as exc:
        _fail(f"Could not read {path}: {type(exc).__name__}")
        return {}

    if len(raw) > MAX_JSON_BYTES:
        _fail(f"{path} grew past the {MAX_JSON_BYTES} byte limit while reading.")

    try:
        loaded = json.loads(raw.decode("utf-8"))
    except UnicodeDecodeError:
        _fail(f"{path} is not valid UTF-8.")
        return {}
    except json.JSONDecodeError as exc:
        _fail(f"{path} is not valid JSON: {sanitize_foreign_text(str(exc))}")
        return {}

    if not isinstance(loaded, dict):
        _fail(f"{path} does not contain a JSON object.")

    return loaded


def use_utf8_console_streams() -> None:
    """Force stdout/stderr to UTF-8 for a command-line tool's own output.

    Every entry point calls this first. The tools print text that comes from the
    editor, its logs and its artifacts, which can hold any character, while the
    console's default codepage may not (observed: an em dash in an Automation
    Test log crashed exec.py under cp932, the default on a Japanese-locale
    Windows machine, after the editor had already reported success - so a
    successful run exited as a failure and the remaining artifacts were never
    fetched). 'errors="backslashreplace"' keeps any still-unencodable character
    visible as \\uXXXX rather than raising a second time.

    A stream without .reconfigure() (a test harness's own replacement, for
    instance) is left untouched; it already controls its own encoding.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="backslashreplace")
