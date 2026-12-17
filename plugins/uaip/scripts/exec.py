# Copyright 2026 Naotsun. Licensed under the MIT License.

"""Run one UAIP command, or one scenario, over HTTP and report the result and its artifacts.

Usage:
  python exec.py <COMMAND> [PARAMS_JSON] [--timeout N] [--port N]
  python exec.py <COMMAND> --params-file <PATH | -> [--keep-request] [--timeout N] [--port N]
  python exec.py --scenario-file <PATH | -> [--keep-request] [--port N]

--timeout N asks the editor to wait N seconds (1 to 1800) for the command
instead of its default 120 before returning HTTP 504 with ErrorCode Timeout
(HTTP 408 on older editors). The command may keep running after this wait.
A scenario has its own ceiling and does not accept this option.

A request file must live under <project>/Saved/UAIP/Requests/. It is deleted
once it has been validated and read, unless --keep-request is given. '-' reads
the JSON from standard input instead.

Exit codes (a public contract; skills branch on them):
  0  The command succeeded / every scenario step succeeded, and every artifact
     was fetched and saved.
  1  The command or scenario reported a failure (including PolicyViolation,
     CapabilityNotAvailable and TooManyRequests).
  2  Invalid arguments or input: a forbidden combination of arguments, no
     unique project root, a request file outside the allowed folder, invalid
     JSON, or a request body over the size limit.
  3  This project's UAIP editor could not be reached, verified or
     authenticated with. Nothing was sent.
  4  Timed out. The result is unknown; do not resend.
  5  The command succeeded, but some artifacts could not be fetched or saved.
  6  The response could not be interpreted. The result is unknown; do not
     resend.

This is the only tool in the set that puts a credential on the wire, and that
single fact shapes three things about how it is written:

  1. The editor is identified *before* the credential is attached. The port
     answers an unauthenticated challenge with a signature only this
     project's running editor can produce (uaip_paths.verify_instance_proof()),
     naming the port it listens on, its transport mode and whether it wants a
     credential at all. A program that fails that check - another process on
     the port, another project's editor, a forwarder relaying a real editor
     from a different port - never receives the credential. The check is
     repeated right before artifacts are fetched, because the check and the
     authenticated request are separate TCP connections and a scenario can
     run for half an hour in between.
  2. Attaching the credential is delegated to `uaip_paths`, the sole owner of
     the token file and the only module allowed to put it on a request. Doing
     it here would give a source-scanning audit a second place to cover.
  3. Every line printed goes through one object that holds the token, so the
     token value cannot reach stdout or stderr even when a response body, an
     exception message or an artifact echoes it back. The redaction is
     value-based on purpose: the pattern-based helper also masks bare 32-hex
     runs, and ArtifactId / SessionId have exactly that shape - masking them
     would destroy the identifiers this tool exists to report.

Text that came back from the port is foreign input: it is redacted, bounded,
stripped of control characters and folded to one line before being displayed.
Every read from the port is bounded twice - by size and by a wall-clock
deadline - so that no answer, however large or slow, can hold this tool.

The full response and every artifact are saved under Saved/UAIP/temp, and the
on-screen rendering points there. Those files are byte-exact copies of what came
back, with one exception: a text file (the response, or a .txt / .json / .log
artifact) that contains the token value is saved to Saved/UAIP/temp with the
value masked, and the unmodified original goes to Saved/UAIP/raw instead. That
keeps the value out of the folder skills read by default. It is hygiene, not a
read restriction: the original and the token file itself stay readable.
"""

import argparse
import http.client
import json
import logging
import os
import re
import secrets
import socket
import stat
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Final

import uaip_launch_record
import uaip_paths
import uaip_probe
import uaip_project_root
import uaip_validation

# The editor this tool talks to always runs on this machine. The host is a
# constant rather than an argument: a host argument would need its own
# validation path, and the validated host and the contacted host could then
# drift apart. It is the literal IPv4 loopback address rather than
# "localhost": on this OS, resolving "localhost" tries the IPv6 loopback
# (::1) first, and a real editor - which only ever binds the IPv4 address -
# never answers there. Every connection then pays Windows's refused-connection
# retry (roughly two seconds) before falling back to 127.0.0.1, on every
# single request this tool makes.
EXEC_HOST = "127.0.0.1"

# The port used when neither --port nor a verified launch record names one:
# the Editor build's compile-time default.
DEFAULT_PORT = uaip_paths.DEFAULT_EDITOR_PORT

MIN_PORT = 1
MAX_PORT = 65535

API_PREFIX = "/uaip"
PATH_COMMANDS = "/commands"
PATH_SCENARIOS = "/scenarios"
PATH_ARTIFACTS = "/artifacts"

# A command may drive a long editor operation. The editor stops waiting for
# the result after 120 seconds by default (AsyncCommandTimeoutSeconds), so
# the client waits a little longer than that to receive the answer. A request
# may name a different window with --timeout, which is sent to the editor as
# the body's TimeoutSeconds field and accepted there only within
# MinCommandTimeoutSeconds..MaxCommandTimeoutSeconds; the client then waits
# that window plus the same margin. A scenario is bounded by the editor's
# 1800-second wall-clock ceiling (MaxScenarioWallClockSeconds), plus a
# 60-second margin for the answer to arrive. Each is the wall-clock budget for
# the whole exchange - sending, waiting and reading the body - not a
# per-socket-operation timeout, which a peer trickling one byte at a time
# would never trip.
EDITOR_COMMAND_TIMEOUT_SECONDS = 120.0
COMMAND_TIMEOUT_MARGIN_SECONDS = 10.0
COMMAND_TIMEOUT_SECONDS = EDITOR_COMMAND_TIMEOUT_SECONDS + COMMAND_TIMEOUT_MARGIN_SECONDS
MIN_COMMAND_TIMEOUT_SECONDS = 1
MAX_COMMAND_TIMEOUT_SECONDS = 1800
EDITOR_SCENARIO_WALL_CLOCK_SECONDS = 1800.0
SCENARIO_TIMEOUT_SECONDS = EDITOR_SCENARIO_WALL_CLOCK_SECONDS + 60.0

# An artifact download is a plain file read on the same machine and gets a
# much tighter budget: this many seconds for one artifact, and a separate
# ceiling for all artifacts of one run together.
ARTIFACT_TIMEOUT_SECONDS = 30.0
ALL_ARTIFACTS_TIMEOUT_SECONDS = 300.0

# Artifact ceilings. The per-artifact ceiling matches the editor's own limit
# (it refuses to serve a single artifact larger than 100 MiB), so a normal
# artifact within that limit is never reported as missing by this tool. The
# total and count bounds exist on top of that, because the list of artifacts
# comes from the port and is not trusted to be small.
MAX_ARTIFACT_BYTES = 100 * 1024 * 1024
MAX_TOTAL_ARTIFACT_BYTES = 256 * 1024 * 1024
MAX_ARTIFACT_COUNT = 100

# Bodies are read in pieces of at most this size, so that the size ceiling
# and the deadline are checked between pieces rather than after the fact.
READ_CHUNK_BYTES = 64 * 1024

# The floor for the socket timeout applied while a deadline is running out. A
# zero timeout would switch the socket to non-blocking mode instead of making
# the next read fail promptly.
MIN_SOCKET_TIMEOUT_SECONDS = 0.05

# Exit codes. See the module docstring for their meaning; the values are a
# public contract.
EXIT_SUCCESS = 0
EXIT_REQUEST_FAILED = 1
EXIT_INVALID_ARGUMENTS = uaip_validation.EXIT_INVALID_ARGUMENTS
EXIT_NOT_CONNECTED = 3
EXIT_TIMED_OUT = 4
EXIT_ARTIFACTS_INCOMPLETE = 5
EXIT_UNINTERPRETABLE = 6

# Request bodies. The editor refuses a larger body with 413, and holds a single
# command and a scenario to different caps. Each limit applies to the whole
# body - the {"Command": ..., "Params": ...} envelope, or the entire scenario -
# so it is checked against the assembled, encoded body rather than the
# parameters alone, which would let a request near the boundary through to a 413.
#
# POST /commands: the editor's single-command cap (MaxRequestBodyBytes).
MAX_REQUEST_BODY_BYTES: Final = 64 * 1024

# POST /scenarios: the editor's scenario cap (MaxScenarioRequestBodyBytes). It
# matches the whole-payload limit the scenario layer applies to every scenario,
# so a scenario the editor would run is never refused here for its size alone.
MAX_SCENARIO_REQUEST_BODY_BYTES: Final = 1024 * 1024

REQUEST_KEY_COMMAND = "Command"
REQUEST_KEY_PARAMS = "Params"

# Top-level field of the command envelope naming the editor's response window
# in seconds. It sits beside Params, not inside it: it is read by the HTTP
# transport and never reaches the command.
REQUEST_KEY_TIMEOUT_SECONDS = "TimeoutSeconds"

# The only folder a request file may be read from, relative to Saved/UAIP.
# Confining input to one folder inside the project is what keeps a request
# file argument from being turned into "read any file on this machine and send
# it to the editor". Spelled with a capital R to match the folder the editor
# itself creates (Saved/UAIP/Requests, see CLIConstants::RequestsBaseRelPath);
# the comparison in validate_request_file() runs through os.path.normcase, so
# a folder that already exists in a different case on disk is still accepted.
REQUESTS_DIRECTORY_NAME = "Requests"

# The argument value that means "read the JSON from standard input".
STDIN_SOURCE = "-"

# Standard input has no size to check up front, so it is read with the same
# ceiling the bounded file loader applies to a file.
MAX_STDIN_BYTES = uaip_validation.MAX_JSON_BYTES

# Response bodies. A body larger than this is not parsed at all; the result is
# then unknown rather than truncated into something that looks complete.
MAX_RESPONSE_BODY_BYTES = 16 * 1024 * 1024

RESPONSE_KEY_SUCCESS = "Success"
RESPONSE_KEY_ALL_STEPS_SUCCEEDED = "AllStepsSucceeded"
RESPONSE_KEY_ERROR_CODE = "ErrorCode"
RESPONSE_KEY_ERROR_MESSAGE = "ErrorMessage"
RESPONSE_KEY_SESSION_ID = "SessionId"

# A command response lists its artifacts as objects; the older camelCase
# spelling is still accepted when reading them.
RESPONSE_KEY_ARTIFACTS = "Artifacts"
RESPONSE_KEY_ARTIFACTS_LEGACY = "artifacts"

# A scenario response. ArtifactIds at the top level aggregates the artifacts
# of every step; each step also lists its own, which this tool does not need.
RESPONSE_KEY_STATUS = "Status"
RESPONSE_KEY_STEP_RESULTS = "StepResults"
RESPONSE_KEY_ARTIFACT_IDS = "ArtifactIds"
STEP_KEY_NAME = "StepName"
STEP_KEY_SUCCESS = "Success"
STEP_KEY_ERROR_CODE = "ErrorCode"
STEP_KEY_ERROR_MESSAGE = "ErrorMessage"

# The key of a submitted scenario that lists its steps.
SCENARIO_KEY_STEPS = "Steps"

# The scenario status the editor reports when it abandoned the run at its
# wall-clock ceiling.
SCENARIO_STATUS_TIMED_OUT = "TimedOut"

# The artifact route's query parameter naming the session that owns the
# artifact. Editors are moving to require it.
QUERY_KEY_SESSION_ID = "SessionId"

# ErrorCode values the exit code depends on. A successful command response
# carries ErrorCode "Success", so that value is not an error shape.
ERROR_CODE_SUCCESS = "Success"
ERROR_CODE_TIMEOUT = "Timeout"
ERROR_CODE_FORBIDDEN = "Forbidden"

HTTP_STATUS_UNAUTHORIZED = 401
HTTP_STATUS_FORBIDDEN = 403
HTTP_STATUS_REQUEST_TIMEOUT = 408

# Folders under Saved/UAIP that this tool writes to. temp is where skills read
# saved responses and artifacts from; raw holds only the unmodified originals
# of text files that had the token value masked in their temp copy.
TEMP_DIRECTORY_NAME = "temp"
RAW_DIRECTORY_NAME = "raw"

# Saved response bodies are named <local date>-<local time>-<random>.response.json.
RESPONSE_FILE_SUFFIX = ".response.json"
RESPONSE_NAME_RANDOM_BYTES = 4
RESPONSE_NAME_TIME_FORMAT = "%Y%m%d-%H%M%S"

# A download is streamed into a temporary file with an unguessable name in the
# destination folder, and only moved to its final name once it is complete.
PART_FILE_PREFIX = ".uaip-download-"
PART_FILE_SUFFIX = ".part"

# Text files are the ones scanned for the token value. Both the final name's
# extension and the media type count, so that either one being unusual does
# not let a text file through unscanned.
TEXT_ARTIFACT_SUFFIXES = frozenset({".txt", ".json", ".log"})
TEXT_MEDIA_TYPES = frozenset({"application/json"})
TEXT_MEDIA_TYPE_PREFIX = "text/"
IMAGE_MEDIA_TYPE_PREFIX = "image/"

# Extensions for a scenario artifact, which the response names by identifier
# only. Derived from the media type the editor declared; anything unlisted is
# saved as FALLBACK_NAME_SUFFIX.
MEDIA_TYPE_SUFFIXES: dict[str, str] = {
    "image/png": ".png",
    "application/json": ".json",
    "text/plain": ".txt",
    "application/octet-stream": ".bin",
}

# Characters an artifact filename may keep. Everything else is replaced rather
# than rejected, so a name that merely contains an unexpected character still
# produces a readable file instead of being dropped. Note that this also
# neutralises a Windows-style '..\..\name' arriving on POSIX, where the
# backslash is not a path separator and would otherwise survive as one name.
UNSAFE_NAME_CHARACTERS = re.compile(r"[^A-Za-z0-9._-]")

# Names that cannot be used as a file: the empty string would resolve to the
# directory itself, and the two dot forms name directories as well.
REJECTED_NAMES = frozenset({"", ".", ".."})

# Windows device names. Opening 'NUL' or 'COM1.txt' in any folder reaches the
# device rather than creating a file, whatever the extension, so a name whose
# part before the first dot is one of these is replaced. The digit forms
# include 0, which recent Windows versions reserve as well.
RESERVED_DEVICE_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{digit}" for digit in range(10)}
    | {f"LPT{digit}" for digit in range(10)}
)

FALLBACK_NAME_STEM = "artifact"
FALLBACK_NAME_SUFFIX = ".bin"

# Filesystems reject an over-long component with an OSError that would surface
# as a crash, so the derived name is capped. The usability checks run after
# the cap, so a cut that leaves a trailing dot is caught too.
MAX_ARTIFACT_NAME_CHARS = 120

# When the derived name is already taken, the first characters of the
# artifact identifier are put in front of it instead of overwriting the
# existing file, then a counter as well if that is taken too.
COLLISION_PREFIX_CHARS = 8
MAX_NAME_COLLISION_ATTEMPTS = 20

# Display ceilings. The artifact body keeps the historical 3000 characters;
# the small descriptive fields are bounded much tighter because they are
# rendered inline next to text this tool produced itself.
MAX_ARTIFACT_BODY_CHARS = 3000
MAX_FIELD_CHARS = 64
MAX_STEP_NAME_CHARS = 128

# How much of a text artifact is decoded to build its preview. Generous
# against MAX_ARTIFACT_BODY_CHARS (a character is at most four bytes of UTF-8,
# and dropped control characters shorten the result), but far below the size
# of a large file.
MAX_PREVIEW_SOURCE_BYTES = 32 * 1024

# Upper bound on foreign text quoted inside an error report.
MAX_ERROR_TEXT_CHARS = 512

# The response as displayed - the scenario step summary plus the JSON - stops
# at this many bytes; the saved file has the rest. Artifact previews share a
# budget of the same size, so a response listing many text artifacts cannot
# flood the output either.
MAX_DISPLAY_BYTES = 64 * 1024

# Step lines listed before the rest are summarised as a count.
MAX_DISPLAY_STEPS = 500

# Missing artifact identifiers listed in the closing report before the rest
# are summarised as a count.
MAX_LISTED_MISSING_ARTIFACTS = 20

MESSAGE_NOTHING_SENT = "No command was sent and no credential was disclosed."

# Exit 4: the request reached the editor and may still be running there.
# Resending could apply its side effects twice.
MESSAGE_RESULT_UNKNOWN = (
    "The result is unknown: the editor may still be carrying out the request. "
    "Do not resend it; check the editor's state first."
)

# Exit 6: whether the request took effect cannot be told from the answer.
MESSAGE_UNINTERPRETABLE_RESEND = (
    "If this request changes editor state, its result is unknown: do not "
    "resend it; check the editor's state first."
)

MESSAGE_NARROW_THE_OUTPUT = (
    "Use parameters that narrow the output (such as Limit or MaxLines)."
)

MESSAGE_MCP_MODE = (
    "This project's editor is running in MCP-only mode, which does not serve "
    "the HTTP command API. " + MESSAGE_NOTHING_SENT + " Close the editor, then "
    "start it again in HTTP API mode with /uaip:launch. The demo build only "
    "runs in MCP-only mode and is not supported by this tool."
)

# What to tell the user for each reason the editor could not be verified.
# Every reason exits 3 - none of them identifies a peer the credential may be
# sent to - but the action that fixes each one differs. '{port}' is filled in
# with the port that was checked.
_VERIFICATION_GUIDANCE: dict[uaip_paths.InstanceProofFailure, str] = {
    uaip_paths.InstanceProofFailure.UNREACHABLE: (
        "Nothing answered on port {port}. Start the editor with /uaip:launch."
    ),
    uaip_paths.InstanceProofFailure.ROUTE_NOT_FOUND: (
        "The program on port {port} does not answer the editor identity "
        "check. If it is this project's editor, it predates that check: "
        "update the editor and the UAIP plugin to the latest build."
    ),
    uaip_paths.InstanceProofFailure.SECRET_UNAVAILABLE: (
        "This project has no identity file for an editor on port {port}. Run "
        "this tool from the UE project folder, and make sure this project's "
        "editor is running (start it with /uaip:launch)."
    ),
    uaip_paths.InstanceProofFailure.PROOF_MISMATCH: (
        "Something other than this project's UAIP editor - another program, "
        "or another project's editor - is listening on port {port}. Check the "
        "port."
    ),
    uaip_paths.InstanceProofFailure.PORT_MISMATCH: (
        "The program on port {port} relayed an editor that listens on a "
        "different port. Check the port."
    ),
    uaip_paths.InstanceProofFailure.MALFORMED_RESPONSE: (
        "Something other than this project's UAIP editor is listening on "
        "port {port}: its answer to the identity check was not in the "
        "expected form. Check the port."
    ),
}

# Where the port that was checked came from, for the report line.
PORT_SOURCE_EXPLICIT = "--port"
PORT_SOURCE_LAUNCH_RECORD = "launch record"
PORT_SOURCE_DEFAULT = "default"


class InputRejected(Exception):
    """An argument or an input file broke one of the input rules (exit 2).

    The message names the rule that was broken. It never quotes the content of
    the input: a rejected file is not read at all, and the one that was read
    may hold values the user would not want echoed.
    """


@dataclass(frozen=True)
class VerifiedEndpoint:
    """A port that passed the identity check, and what the check said about it."""

    # The port that was dialled and that the editor's signed answer named.
    port: int

    # Whether the verified editor expects a credential. When False (the editor
    # was started with authentication switched off) nothing is attached, so
    # the credential is never sent where it is not needed.
    auth_required: bool


@dataclass(frozen=True)
class PreparedRequest:
    """One request, fully assembled and size-checked, ready to send."""

    # PATH_COMMANDS or PATH_SCENARIOS.
    path: str

    # The exact bytes to send. The size limit was checked against these.
    body: bytes

    # Client-side wait for the answer.
    timeout: float

    # The response field that reports overall success for this kind of
    # request: Success for a command, AllStepsSucceeded for a scenario.
    success_key: str

    # The decoded object `body` was encoded from: the command envelope, or the
    # scenario. Kept so that response handling can compare what came back
    # with what was submitted (for example, a scenario's step count).
    payload: dict


@dataclass(frozen=True)
class ResponseOutcome:
    """What came back for one command or scenario request."""

    # HTTP status, or 0 when no status line came back at all.
    status: int

    # The decoded response object, or a small wrapper describing why the body
    # could not be decoded. Always a dict so reporting never has to branch.
    result: dict

    # True only when `result` is the server's own JSON object, not a wrapper.
    interpretable: bool

    # True when the client gave up waiting. The request may still be running.
    client_timed_out: bool = False

    # True when the connection was refused, i.e. nothing was sent.
    connection_refused: bool = False

    # True when the body was larger than MAX_RESPONSE_BODY_BYTES and was
    # therefore not read to the end.
    body_over_limit: bool = False

    # The body exactly as received, when it was read completely; empty
    # otherwise. This is what gets saved, so the saved file is never a
    # truncated body that looks complete.
    raw_body: bytes = b""


class ReadStop(Enum):
    """Why a bounded read ended."""

    # The peer finished sending.
    COMPLETE = "complete"

    # The body grew past the ceiling; the rest was not read.
    OVER_LIMIT = "over_limit"

    # The wall-clock deadline passed before the body was complete.
    DEADLINE = "deadline"


class Deadline:
    """A wall-clock budget measured on the monotonic clock.

    urllib's timeout applies to each socket operation separately, so a peer
    that sends a byte just often enough never trips it. The deadline bounds
    the whole exchange instead, and is unaffected by changes to the system
    clock.
    """

    def __init__(self, seconds: float) -> None:
        self.seconds = seconds
        self._expires_at = time.monotonic() + seconds

    def remaining(self) -> float:
        return max(0.0, self._expires_at - time.monotonic())

    def expired(self) -> bool:
        return self.remaining() <= 0.0


@dataclass(frozen=True)
class Verdict:
    """The exit code for one response, and the reason it was chosen.

    The reason selects the closing guidance, so two responses with the same
    exit code but different causes can be told apart by the user.
    """

    exit_code: int
    reason: str

    # For REASON_STEP_SHORTFALL: how many step results came back, and how many
    # steps were submitted.
    reported_steps: int | None = None
    submitted_steps: int | None = None


@dataclass(frozen=True)
class ArtifactTarget:
    """One artifact the response listed, as far as the listing described it."""

    # Empty when the listing entry carried no usable identifier.
    artifact_id: str

    # The artifact type a command response declares ("Image", "Log", ...).
    # Empty for a scenario, whose listing is identifiers only.
    type_label: str = ""

    # The file path a command response declares. Only its final component is
    # ever used, and only after normalisation. Empty for a scenario.
    file_path: str = ""


@dataclass(frozen=True)
class SavedFile:
    """Where one response body or artifact ended up on disk."""

    # The copy skills read: under Saved/UAIP/temp.
    path: Path

    # The unmodified original under Saved/UAIP/raw, when the temp copy had the
    # token value masked and the original could be kept. None otherwise.
    raw_path: Path | None = None

    # True when the temp copy had the token value masked.
    masked: bool = False


@dataclass
class ArtifactBudget:
    """What is left of the ceilings shared by every artifact of one run."""

    remaining_bytes: int
    deadline: Deadline

    # Display bytes left for artifact body previews.
    remaining_preview_bytes: int = MAX_DISPLAY_BYTES


@dataclass(frozen=True)
class DownloadResult:
    """One artifact download: a complete temporary file, or why there is none."""

    # The complete body, in a temporary file inside the temp folder. The
    # caller moves it to its final name or deletes it.
    part_path: Path | None

    content_type: str = ""
    size: int = 0

    # Empty on success; otherwise a short reason produced by this tool.
    failure: str = ""


class Output:
    """The single place this tool writes to stdout and stderr.

    Holding the tokens in one object is what makes the redaction guarantee
    checkable: no print statement elsewhere can forget to mask them. More than
    one value can be held because the project may carry both build's token
    files, and which one belongs to the answering editor is not known until
    the editor has been verified. The underlying helper is a no-op for a value
    that is absent or too short to replace safely, so the same path works
    before any token has been read at all.
    """

    def __init__(self, *tokens: str | None) -> None:
        self._tokens = tuple(token for token in tokens if token)

        # Byte patterns for the files this tool saves. Case-insensitive,
        # because the token is hexadecimal and a file may spell it in either
        # case. Values too short to mask safely are skipped, the same
        # threshold the text redaction applies.
        self._byte_patterns = tuple(
            re.compile(re.escape(token.encode("utf-8")), re.IGNORECASE)
            for token in self._tokens
            if len(token) >= uaip_validation.MIN_REDACTABLE_SECRET_CHARS
        )

    def line(self, text: str = "") -> None:
        print(self._redact(text))

    def block(self, text: str, max_bytes: int) -> bool:
        """Print multi-line text, cut at `max_bytes` of UTF-8. True if cut.

        Redaction runs before the cut so that a token cannot survive by being
        split across the boundary.
        """
        redacted = self._redact(text)
        encoded = redacted.encode("utf-8")
        if len(encoded) <= max_bytes:
            print(redacted)
            return False

        print(encoded[:max_bytes].decode("utf-8", errors="ignore"))
        return True

    def contains_token(self, data: bytes) -> bool:
        """True when `data` contains any held token value."""
        return any(pattern.search(data) for pattern in self._byte_patterns)

    def mask_bytes(self, data: bytes) -> bytes:
        """Return `data` with every held token value replaced by the placeholder."""
        placeholder = uaip_validation.REDACTION_PLACEHOLDER.encode("utf-8")
        for pattern in self._byte_patterns:
            data = pattern.sub(lambda _match: placeholder, data)

        return data

    def warning(self, text: str) -> None:
        print(f"WARNING: {self._redact(text)}", file=sys.stderr)

    def error(self, text: str) -> None:
        print(f"ERROR: {self._redact(text)}", file=sys.stderr)

    def foreign(self, text: str, max_chars: int) -> str:
        """Prepare text produced by another process for display.

        Three transformations, in this order:

          1. Square brackets fold to parentheses, so foreign text cannot forge
             the '[Type] name' record shape this tool prints its own lines in.
          2. Redaction, which runs before any truncation so that a credential
             cannot survive by being cut in half.
          3. sanitize_foreign_text(), which drops control characters, folds the
             result to a single line and applies the ceiling.

        Callers embed the result as a quoted token so that the surrounding
        structure stays unambiguous whatever came back.
        """
        neutralized = text.replace("[", "(").replace("]", ")")
        return uaip_validation.sanitize_foreign_text(
            self._redact(neutralized), max_chars
        )

    def _redact(self, text: str) -> str:
        for token in self._tokens:
            text = uaip_validation.redact_value(text, token)

        return text


# ---------------------------------------------------------------------------
# Arguments
# ---------------------------------------------------------------------------


def parse_port(text: str) -> int:
    """argparse type for --port: a decimal integer in MIN_PORT..MAX_PORT."""
    try:
        port = int(text, 10)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a port number.") from None

    if not (MIN_PORT <= port <= MAX_PORT):
        raise argparse.ArgumentTypeError(
            f"{port} is outside the port range {MIN_PORT}-{MAX_PORT}."
        )

    return port


def parse_timeout(text: str) -> int:
    """argparse type for --timeout: a decimal integer number of seconds in
    MIN_COMMAND_TIMEOUT_SECONDS..MAX_COMMAND_TIMEOUT_SECONDS.

    The range is the one the editor accepts. Checking it here means an
    out-of-range value is refused before anything is sent, with exit 2, rather
    than reaching the editor and coming back as an InvalidParams failure.
    """
    try:
        seconds = int(text, 10)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"{text!r} is not a whole number of seconds."
        ) from None

    if not (MIN_COMMAND_TIMEOUT_SECONDS <= seconds <= MAX_COMMAND_TIMEOUT_SECONDS):
        raise argparse.ArgumentTypeError(
            f"{seconds} is outside the timeout range "
            f"{MIN_COMMAND_TIMEOUT_SECONDS}-{MAX_COMMAND_TIMEOUT_SECONDS} seconds."
        )

    return seconds


def build_argument_parser() -> argparse.ArgumentParser:
    """Build the parser. Abbreviated options are refused so that a skill's
    spelling of an option is always the one this tool documents."""
    parser = argparse.ArgumentParser(
        prog="exec.py",
        description=(
            "Run one UAIP command, or one scenario, on this project's editor "
            "over HTTP."
        ),
        allow_abbrev=False,
    )
    parser.add_argument(
        "command",
        nargs="?",
        metavar="COMMAND",
        help="Command name, e.g. UAIP.Core.HealthCheck. Required unless --scenario-file is given.",
    )
    parser.add_argument(
        "params_json",
        nargs="?",
        metavar="PARAMS_JSON",
        help="Command parameters as one JSON object. Use --params-file for anything with quotes or line breaks.",
    )
    parser.add_argument(
        "--params-file",
        metavar="PATH",
        help="Read the command parameters from a JSON file under Saved/UAIP/Requests/, or '-' for standard input.",
    )
    parser.add_argument(
        "--scenario-file",
        metavar="PATH",
        help="Submit the scenario in a JSON file under Saved/UAIP/Requests/, or '-' for standard input.",
    )
    parser.add_argument(
        "--port",
        type=parse_port,
        metavar="N",
        help=(
            "Talk to the editor on this port only. Without it, the port recorded "
            f"by /uaip:launch is tried first, then {DEFAULT_PORT}."
        ),
    )
    parser.add_argument(
        "--keep-request",
        action="store_true",
        help="Keep the request file after it has been read (it is deleted by default).",
    )
    parser.add_argument(
        "--timeout",
        type=parse_timeout,
        metavar="N",
        help=(
            f"Command mode only: ask the editor to wait N seconds "
            f"({MIN_COMMAND_TIMEOUT_SECONDS}-{MAX_COMMAND_TIMEOUT_SECONDS}) for the "
            f"command instead of {EDITOR_COMMAND_TIMEOUT_SECONDS:.0f}. This tool then "
            f"waits N + {COMMAND_TIMEOUT_MARGIN_SECONDS:.0f} seconds for the answer."
        ),
    )
    return parser


def parse_arguments(argv: list[str] | None) -> argparse.Namespace:
    """Parse and check the argument combination; any violation exits 2.

    Two modes, and nothing in between:

      command   COMMAND is required; PARAMS_JSON and --params-file are
                optional but mutually exclusive; --timeout is optional;
                --scenario-file is refused.
      scenario  --scenario-file is required; COMMAND, PARAMS_JSON,
                --params-file and --timeout are refused.

    --port and --keep-request are accepted in both modes.

    --timeout is refused with a scenario rather than ignored: a scenario runs
    under the editor's own wall-clock ceiling, and the route that runs it reads
    no response window from the request, so accepting the option there would
    promise a wait that nothing honours.
    """
    parser = build_argument_parser()
    args = parser.parse_args(argv)

    if args.scenario_file is not None:
        conflicting = [
            name
            for name, value in (
                ("COMMAND", args.command),
                ("PARAMS_JSON", args.params_json),
                ("--params-file", args.params_file),
                ("--timeout", args.timeout),
            )
            if value is not None
        ]
        if conflicting:
            parser.error(
                f"--scenario-file cannot be combined with {', '.join(conflicting)}."
            )

        return args

    if not args.command:
        parser.error("COMMAND is required unless --scenario-file is given.")

    if args.params_json is not None and args.params_file is not None:
        parser.error(
            "Pass the parameters either as PARAMS_JSON or with --params-file, not both."
        )

    return args


# ---------------------------------------------------------------------------
# Project root
# ---------------------------------------------------------------------------


def resolve_project_root(directory: Path) -> Path:
    """Return `directory` if it holds exactly one .uproject, else reject (exit 2).

    The same root is then used for everything this tool touches on disk: the
    token lookup, the instance-proof secret, the request-file folder and the
    artifact folder. Pinning all four to one directory, chosen by one rule,
    is what keeps a request file from being validated against one project
    and a credential from being read out of another. More than one .uproject
    is refused rather than resolved by picking one, because picking would
    make the project this tool acts on depend on directory listing order.

    The search itself is uaip_project_root.find_single_uproject(), shared with
    launch_editor.py's own find_uproject() so the two tools never disagree on
    which project a bare directory names; only the exit-code shape (raising
    InputRejected here) stays local to this module.
    """
    resolution = uaip_project_root.find_single_uproject(directory)

    if not resolution.matches:
        raise InputRejected(
            f"No .uproject file was found in {directory}. Run this tool from "
            "the UE project folder."
        )

    if not resolution.ok:
        names = ", ".join(path.name for path in resolution.matches)
        raise InputRejected(
            f"{len(resolution.matches)} .uproject files were found in {directory} "
            f"({names}); the project folder must hold exactly one."
        )

    return directory


# ---------------------------------------------------------------------------
# Input
# ---------------------------------------------------------------------------


def _has_stream_separator(raw_path: str) -> bool:
    """True when `raw_path` contains a ':' that is not a drive letter's.

    On NTFS 'name.json:stream' (or 'name.json::$DATA') addresses an alternate
    data stream of an ordinary-looking file. Refusing every colon except the
    one after a leading drive letter closes that addressing form without
    having to reason about which stream names are harmless.
    """
    remainder = raw_path
    if (
        len(raw_path) >= 2 and
        raw_path[1] == ":" and
        raw_path[0].isascii() and
        raw_path[0].isalpha()
    ):
        remainder = raw_path[2:]

    return ":" in remainder


def _is_link_or_junction(path: Path) -> bool:
    """True when `path` itself is a symbolic link or any other reparse point.

    A directory junction is not a symbolic link to os.path.islink() on the
    Python versions this tool supports, so the reparse-point attribute is
    checked as well. A path that cannot be inspected for any reason other than
    not existing is treated as a link: the caller refuses it either way.
    """
    try:
        file_status = os.lstat(path)
    except FileNotFoundError:
        return False
    except OSError:
        return True

    if stat.S_ISLNK(file_status.st_mode):
        return True

    attributes = getattr(file_status, "st_file_attributes", 0)
    return bool(attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _is_token_file(project_root: Path, real_path: Path) -> bool:
    """True when `real_path` is the same file as either token file.

    Compared by file identity (os.path.samefile), not by name: a different
    letter case, an 8.3 short name or a hard link all name the same file with
    a different string, and every one of them would pass a name comparison.
    """
    uaip_directory = uaip_paths.uaip_dir(project_root)
    for filename in (uaip_paths.EDITOR_TOKEN_FILENAME, uaip_paths.RUNTIME_TOKEN_FILENAME):
        try:
            if os.path.samefile(real_path, uaip_directory / filename):
                return True
        except OSError:
            # The token file does not exist (or cannot be inspected), so the
            # request file cannot be it.
            continue

    return False


def _is_instance_secret_file(project_root: Path, real_path: Path) -> bool:
    """True when `real_path` is the same file as any editor identity secret.

    The editor writes one secret per listening port, under a folder per build,
    and the identity check is keyed by it; it is as sensitive as the token.
    Every file in both folders is compared by file identity, so a hard link
    placed in the Requests folder cannot be used to send one to the editor.
    Only the secret file extension is considered, which is the only kind the
    editor writes there.
    """
    uaip_directory = uaip_paths.uaip_dir(project_root)
    for subdirectory in (
        uaip_paths.INSTANCE_SECRETS_EDITOR_SUBDIRECTORY,
        uaip_paths.INSTANCE_SECRETS_RUNTIME_SUBDIRECTORY,
    ):
        try:
            candidates = list(
                (uaip_directory / subdirectory).glob(f"*{uaip_paths.INSTANCE_SECRET_FILE_EXTENSION}")
            )
        except OSError:
            continue

        for candidate in candidates:
            try:
                if os.path.samefile(real_path, candidate):
                    return True
            except OSError:
                continue

    return False


def requests_directory(project_root: Path) -> Path:
    """Return <project>/Saved/UAIP/Requests, without creating it."""
    return uaip_paths.uaip_dir(project_root) / REQUESTS_DIRECTORY_NAME


def validate_request_file(project_root: Path, raw_path: str) -> Path:
    """Check a request-file argument against the input rules, without reading it.

    Returns the file's resolved real path. Every rule that fails raises
    InputRejected (exit 2) naming the rule; a refused path is never read,
    opened for writing or deleted. The rules:

      - No ':' other than a drive letter's (alternate data streams).
      - Not a token file or an editor identity secret file, compared by file
        identity.
      - Saved/UAIP and Saved/UAIP/Requests are real directories, not symbolic
        links or junctions, and Requests resolves to exactly
        <real project root>/Saved/UAIP/Requests (compared with
        os.path.normcase, so a folder that already exists in a different
        case on disk is still accepted).
      - The file's real path, after following any link, is inside that
        folder and is a regular file.

    A relative path is taken relative to the project root (which is also the
    working directory).
    """
    if not raw_path:
        raise InputRejected("The request file path is empty.")

    if _has_stream_separator(raw_path):
        raise InputRejected(
            f"The request file path {raw_path!r} contains ':' outside a drive "
            "letter; alternate data streams are not accepted."
        )

    candidate = Path(raw_path)
    if not candidate.is_absolute():
        candidate = project_root / candidate

    try:
        real_file = candidate.resolve(strict=True)
    except (OSError, RuntimeError):
        raise InputRejected(f"The request file {raw_path!r} does not exist.") from None

    if _is_token_file(project_root, real_file):
        raise InputRejected(
            f"The request file {raw_path!r} is a credential file; it will not "
            "be read or sent."
        )

    if _is_instance_secret_file(project_root, real_file):
        raise InputRejected(
            f"The request file {raw_path!r} is an editor identity secret file; "
            "it will not be read or sent."
        )

    uaip_directory = uaip_paths.uaip_dir(project_root)
    allowed_directory = requests_directory(project_root)
    for directory in (uaip_directory, allowed_directory):
        if _is_link_or_junction(directory):
            raise InputRejected(
                f"{directory} is a symbolic link or junction; request files "
                "are only read from a real folder inside the project."
            )

    try:
        real_root = project_root.resolve(strict=True)
        real_allowed_directory = allowed_directory.resolve(strict=True)
    except (OSError, RuntimeError):
        raise InputRejected(
            f"{allowed_directory} does not exist. Write the request file "
            "there first."
        ) from None

    expected_directory = real_root / uaip_paths.UAIP_DIR_RELATIVE / REQUESTS_DIRECTORY_NAME
    if os.path.normcase(str(real_allowed_directory)) != os.path.normcase(str(expected_directory)):
        raise InputRejected(
            f"{allowed_directory} resolves to {real_allowed_directory}, outside "
            "the project; request files are only read from inside the project."
        )

    if real_file == real_allowed_directory or not real_file.is_relative_to(real_allowed_directory):
        raise InputRejected(
            f"The request file {raw_path!r} is not inside {allowed_directory}. "
            "Write it there and pass that path."
        )

    try:
        file_status = os.stat(real_file)
    except OSError as exc:
        raise InputRejected(
            f"The request file {raw_path!r} could not be inspected: {type(exc).__name__}."
        ) from None

    if not stat.S_ISREG(file_status.st_mode):
        raise InputRejected(f"The request file {raw_path!r} is not a regular file.")

    return real_file


def parse_json_object(text: str, origin: str) -> dict:
    """Parse `text` as one JSON object, or reject it (exit 2).

    RecursionError is caught alongside the syntax error: deeply nested input
    exhausts the parser's recursion limit rather than failing to parse, and
    would otherwise surface as a traceback. The decoder's message carries a
    position, not the input, so it is safe to repeat.
    """
    try:
        loaded = json.loads(text)
    except json.JSONDecodeError as exc:
        raise InputRejected(
            f"{origin} is not valid JSON: {uaip_validation.sanitize_foreign_text(str(exc))}"
        ) from None
    except RecursionError:
        raise InputRejected(f"{origin} is nested too deeply to parse.") from None

    if not isinstance(loaded, dict):
        raise InputRejected(f"{origin} must be a JSON object.")

    return loaded


def read_stdin_object() -> dict:
    """Read one JSON object from standard input, bounded like a file."""
    raw = sys.stdin.buffer.read(MAX_STDIN_BYTES + 1)
    if len(raw) > MAX_STDIN_BYTES:
        raise InputRejected(
            f"Standard input exceeded {MAX_STDIN_BYTES} bytes; refusing to read it."
        )

    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise InputRejected("Standard input is not valid UTF-8.") from None

    return parse_json_object(text, "Standard input")


def load_request_file(real_file: Path) -> dict:
    """Read a validated request file through the shared bounded JSON loader.

    The loader rejects an oversized, unreadable or non-object file with exit 2
    on its own. RecursionError is the one failure it lets through, so it is
    caught here.
    """
    try:
        return uaip_validation.load_json_bounded(real_file)
    except RecursionError:
        raise InputRejected(f"{real_file} is nested too deeply to parse.") from None


def discard_request_file(out: Output, real_file: Path) -> None:
    """Delete a request file that has been validated and read.

    Request files can carry Python code or secret values in their parameters,
    so they are not left to accumulate in the project. The resolved real path
    is deleted - never the path as given - so that a link which passed
    validation because it points into the Requests folder removes the file it
    points to rather than itself, and nothing outside that folder is touched.
    A failed delete is reported and otherwise ignored: the request has already
    been read, and not being able to tidy up is no reason to withhold it.
    """
    try:
        real_file.unlink()
    except OSError as exc:
        out.warning(f"Could not delete the request file {real_file}: {type(exc).__name__}")


def read_request_object(
    out: Output, project_root: Path, source: str, keep_request: bool
) -> dict:
    """Read the JSON object a --params-file / --scenario-file argument names."""
    if source == STDIN_SOURCE:
        return read_stdin_object()

    real_file = validate_request_file(project_root, source)
    loaded = load_request_file(real_file)

    if keep_request:
        out.line(f"Request file kept: {real_file}")
    else:
        discard_request_file(out, real_file)

    return loaded


def encode_body(payload: dict, max_body_bytes: int) -> bytes:
    """Encode the assembled request and enforce the route's body cap on it.

    `max_body_bytes` is the cap the editor applies to the route the body is
    sent to: MAX_REQUEST_BODY_BYTES for a command, MAX_SCENARIO_REQUEST_BODY_BYTES
    for a scenario.
    """
    try:
        body = json.dumps(payload).encode("utf-8")
    except RecursionError:
        raise InputRejected("The request is nested too deeply to encode.") from None

    if len(body) > max_body_bytes:
        raise InputRejected(
            f"The request body is {len(body)} bytes, over the editor's "
            f"{max_body_bytes}-byte limit. Send less data per request."
        )

    return body


def prepare_request(out: Output, args: argparse.Namespace, project_root: Path) -> PreparedRequest:
    """Read the input the arguments name and assemble the request to send."""
    if args.scenario_file is not None:
        scenario = read_request_object(out, project_root, args.scenario_file, args.keep_request)
        return PreparedRequest(
            path=PATH_SCENARIOS,
            body=encode_body(scenario, MAX_SCENARIO_REQUEST_BODY_BYTES),
            timeout=SCENARIO_TIMEOUT_SECONDS,
            success_key=RESPONSE_KEY_ALL_STEPS_SUCCEEDED,
            payload=scenario,
        )

    if args.params_file is not None:
        params = read_request_object(out, project_root, args.params_file, args.keep_request)
    elif args.params_json is not None:
        params = parse_json_object(args.params_json, "PARAMS_JSON")
    else:
        params = {}

    envelope = {REQUEST_KEY_COMMAND: args.command, REQUEST_KEY_PARAMS: params}

    # Without --timeout nothing is added, so the request is byte-for-byte what
    # it was before the option existed and the editor applies its default.
    client_timeout = COMMAND_TIMEOUT_SECONDS
    if args.timeout is not None:
        envelope[REQUEST_KEY_TIMEOUT_SECONDS] = args.timeout
        client_timeout = args.timeout + COMMAND_TIMEOUT_MARGIN_SECONDS

    return PreparedRequest(
        path=PATH_COMMANDS,
        body=encode_body(envelope, MAX_REQUEST_BODY_BYTES),
        timeout=client_timeout,
        success_key=RESPONSE_KEY_SUCCESS,
        payload=envelope,
    )


# ---------------------------------------------------------------------------
# Editor verification and port selection
# ---------------------------------------------------------------------------


def endpoint_url(port: int, path: str) -> str:
    """Build the URL of one UAIP route on the local editor at `port`."""
    return f"http://{uaip_validation.format_authority(EXEC_HOST, port)}{API_PREFIX}{path}"


def report_verification_failure(
    out: Output, port: int, result: uaip_paths.InstanceProofResult
) -> None:
    """Explain why `port` was not trusted, with the action that fixes it."""
    guidance = _VERIFICATION_GUIDANCE.get(
        result.failure, _VERIFICATION_GUIDANCE[uaip_paths.InstanceProofFailure.MALFORMED_RESPONSE]
    )
    out.error(f"{MESSAGE_NOTHING_SENT} {guidance.format(port=port)}")
    # The detail may quote an exception message, so it is treated like any
    # other foreign text.
    out.line(f'Verification: "{out.foreign(result.detail, MAX_ERROR_TEXT_CHARS)}"')


def accept_verification(
    out: Output, port: int, result: uaip_paths.InstanceProofResult, source: str
) -> VerifiedEndpoint | None:
    """Turn one verification result into an endpoint this tool may use.

    Only a verified full-HTTP editor is usable. A verified MCP-only editor is
    genuinely this project's, but it does not serve the command API, so it
    gets its own guidance instead of the "not verified" one.
    """
    if not result.ok:
        report_verification_failure(out, port, result)
        return None

    if result.mode == uaip_paths.INSTANCE_PROOF_MODE_MCP_ONLY:
        out.error(MESSAGE_MCP_MODE)
        return None

    if result.mode != uaip_paths.INSTANCE_PROOF_MODE_FULL_HTTP:
        # verify_instance_proof() only passes the two known modes; this guards
        # a future third one from being treated as full HTTP by omission.
        out.error(f"{MESSAGE_NOTHING_SENT} The editor on port {port} reported an unsupported mode.")
        return None

    out.line(f"Editor: port {port} ({source}), verified as this project's UAIP editor.")
    return VerifiedEndpoint(port=port, auth_required=bool(result.auth_required))


def verify_port(project_root: Path, port: int) -> uaip_paths.InstanceProofResult:
    """Run the identity check against `port` on the local host."""
    return uaip_paths.verify_instance_proof(EXEC_HOST, port, project_root)


def select_endpoint(
    out: Output, project_root: Path, explicit_port: int | None
) -> VerifiedEndpoint | None:
    """Choose the port to send to, verifying it first. None means exit 3.

    An explicit --port is the only candidate: when it does not verify, this
    tool stops rather than moving on to another port, because silently
    talking to a different editor than the one the user named is worse than
    failing. Without --port, the port /uaip:launch recorded is tried first and
    the default port second. The record is a convenience, not proof - the
    editor it names may have been closed - so it earns no trust of its own and
    falling back from it is expected.

    A recorded port that verifies as an MCP-only editor is not fallen back
    from: this project's editor is demonstrably running there, in a mode this
    tool cannot use, and that is what the user needs to hear.
    """
    if explicit_port is not None:
        return accept_verification(
            out, explicit_port, verify_port(project_root, explicit_port), PORT_SOURCE_EXPLICIT
        )

    record_port = uaip_launch_record.read_launch_record_port(project_root)
    if record_port is not None and record_port != DEFAULT_PORT:
        record_result = verify_port(project_root, record_port)
        if record_result.ok:
            return accept_verification(out, record_port, record_result, PORT_SOURCE_LAUNCH_RECORD)

        out.warning(
            f"The port recorded by /uaip:launch ({record_port}) did not verify "
            f'("{out.foreign(record_result.detail, MAX_ERROR_TEXT_CHARS)}"); '
            f"trying the default port {DEFAULT_PORT}."
        )

    source = PORT_SOURCE_LAUNCH_RECORD if record_port == DEFAULT_PORT else PORT_SOURCE_DEFAULT
    return accept_verification(out, DEFAULT_PORT, verify_port(project_root, DEFAULT_PORT), source)


def reverify_endpoint(
    out: Output, project_root: Path, endpoint: VerifiedEndpoint
) -> VerifiedEndpoint | None:
    """Verify the same port again before another credential-bearing request.

    The identity check and the request that follows it are separate TCP
    connections, and the editor may be replaced in between - most plausibly
    during a scenario, which can run for half an hour. Artifact downloads
    therefore go through this first. There is no fallback: the artifacts
    belong to the editor on this port. The returned endpoint carries the
    fresh check's answer on whether a credential is required.
    """
    return accept_verification(
        out, endpoint.port, verify_port(project_root, endpoint.port), "re-checked"
    )


# ---------------------------------------------------------------------------
# Credential
# ---------------------------------------------------------------------------


def quiet_token_lookup_logging() -> None:
    """Stop the token lookup's own warning from repeating on every request.

    `uaip_paths` logs a WARNING each time it accepts a token (or an instance
    secret) from a file other than the one this port expects first, and this
    tool performs those lookups more than once per run. With no handler
    attached, logging's last-resort path would print each of those to stderr
    verbatim. A NullHandler silences that path; the condition is reported
    once, from report_token_source(), through the same redacting output
    object as everything else this tool prints.
    """
    logging.getLogger(uaip_paths.__name__).addHandler(logging.NullHandler())


def known_token_values(project_root: Path) -> tuple[str, ...]:
    """Return every usable token value the project holds, for redaction only.

    Which build's token belongs to the answering editor is not known until it
    has been verified, but output may need redacting before then. Looking the
    token up once per default port reaches both token files (each port only
    changes which file is tried first), so every value that could be sent is
    masked from the first line printed.
    """
    values: list[str] = []
    for port in (uaip_paths.DEFAULT_EDITOR_PORT, uaip_paths.DEFAULT_RUNTIME_PORT):
        token, _filename = uaip_paths.read_token(project_root, port)
        if token is not None and token not in values:
            values.append(token)

    return tuple(values)


def report_token_source(
    out: Output, project_root: Path, port: int, token: str | None, filename: str | None
) -> None:
    """State which token file will be used, or why none can be.

    All three outcomes are reported rather than only the failing ones: "no
    file", "unusable file" and "the other build's file" call for different
    fixes, and folding them together is what once made an unauthenticated
    request look like a healthy one.
    """
    search_order = uaip_paths.token_search_order(port)
    expected_filename = search_order[0]

    if token is not None:
        out.line(f"Token file: {filename}")
        if filename != expected_filename:
            out.warning(
                f"Port {port} expects its token in {expected_filename}, "
                f"but {filename} supplied it. This is normal when the other "
                "build was moved onto this port."
            )
        return

    token_directory = uaip_paths.uaip_dir(project_root)
    present = [
        name for name in search_order if (token_directory / name).exists()
    ]

    if present:
        out.error(
            f"This editor requires a credential, but {', '.join(present)} under "
            f"{token_directory} does not hold one in the expected format. "
            f"{MESSAGE_NOTHING_SENT} Restart the editor with /uaip:launch to "
            "have it written again."
        )
        return

    out.error(
        f"This editor requires a credential, but no token file was found under "
        f"{token_directory} ({' or '.join(search_order)}). {MESSAGE_NOTHING_SENT} "
        "Restart the editor with /uaip:launch from this project folder."
    )


def confirm_credential(out: Output, project_root: Path, endpoint: VerifiedEndpoint) -> bool:
    """Decide whether the request can go out. False means exit 3.

    An editor started without authentication gets no credential at all. One
    that requires a credential gets one only if a usable token file exists;
    otherwise nothing is sent, since the request could only come back 401.
    """
    if not endpoint.auth_required:
        out.line("Credential: not required by this editor; none will be attached.")
        return True

    token, filename = uaip_paths.read_token(project_root, endpoint.port)
    report_token_source(out, project_root, endpoint.port, token, filename)
    return token is not None


def build_request(url: str, project_root: Path, endpoint: VerifiedEndpoint) -> urllib.request.Request:
    """Build a request for a verified endpoint, with a credential only if it wants one.

    When a credential is wanted, `uaip_paths` builds the request, because it
    is the one module allowed to attach it. Otherwise a plain request is
    built here, so no credential goes to an editor that did not ask for one.
    """
    if endpoint.auth_required:
        return uaip_paths.build_authenticated_request(url, project_root)

    return urllib.request.Request(url)


def open_endpoint(url: str, project_root: Path, endpoint: VerifiedEndpoint, timeout: float):
    """Open a GET on a verified endpoint, following the same credential rule."""
    if endpoint.auth_required:
        return uaip_paths.open_authenticated(url, project_root, timeout)

    return uaip_validation.open_local(urllib.request.Request(url), timeout)


# ---------------------------------------------------------------------------
# Bounded reading
# ---------------------------------------------------------------------------

# How many wrapper layers _underlying_socket() looks through: an HTTP error
# wraps a response, which wraps a buffered reader, which wraps a socket reader.
_MAX_STREAM_WRAPPER_DEPTH = 6


def _underlying_socket(stream: object) -> socket.socket | None:
    """Find the socket a response object reads from, or None.

    urllib fixes the socket timeout when the connection opens, so shortening
    it as a deadline runs out means reaching through the wrappers around the
    socket. Every step is optional: an object shaped differently yields None,
    and the read then keeps the timeout the connection was opened with.
    """
    candidate = stream
    for _ in range(_MAX_STREAM_WRAPPER_DEPTH):
        if isinstance(candidate, socket.socket):
            return candidate

        inner_socket = getattr(candidate, "_sock", None)
        if isinstance(inner_socket, socket.socket):
            return inner_socket

        candidate = getattr(candidate, "fp", None) or getattr(candidate, "raw", None)
        if candidate is None:
            return None

    return None


def _tighten_socket_timeout(stream: object, deadline: Deadline) -> None:
    """Make the next socket read give up no later than the deadline (best effort)."""
    underlying = _underlying_socket(stream)
    if underlying is None:
        return

    try:
        underlying.settimeout(max(MIN_SOCKET_TIMEOUT_SECONDS, deadline.remaining()))
    except OSError:
        # A socket that can no longer be adjusted is closing; the read that
        # follows reports that on its own.
        pass


def stream_bounded(stream, limit: int, deadline: Deadline, sink) -> tuple[int, ReadStop]:
    """Copy `stream` into `sink` piece by piece, up to `limit` bytes and the deadline.

    Returns the number of bytes read and why the copy ended. The piece that
    would take the total past `limit` is not passed to `sink`. read1() is
    preferred because it returns after at most one read from the socket, so
    the deadline is checked at least that often; read() of a buffered
    response may wait for several reads to fill one piece. Socket errors,
    including a timeout, propagate to the caller.
    """
    read_piece = getattr(stream, "read1", None) or stream.read
    total = 0
    while True:
        if deadline.expired():
            return total, ReadStop.DEADLINE

        _tighten_socket_timeout(stream, deadline)
        piece = read_piece(READ_CHUNK_BYTES)
        if not piece:
            return total, ReadStop.COMPLETE

        total += len(piece)
        if total > limit:
            return total, ReadStop.OVER_LIMIT

        sink(piece)


def read_bounded(stream, limit: int, deadline: Deadline) -> tuple[bytes, ReadStop]:
    """Read `stream` into memory with the same bounds as stream_bounded()."""
    pieces: list[bytes] = []
    _total, stop = stream_bounded(stream, limit, deadline, pieces.append)
    return b"".join(pieces), stop


# ---------------------------------------------------------------------------
# Sending and classifying
# ---------------------------------------------------------------------------


def _is_client_timeout(exc: BaseException) -> bool:
    """True when the client gave up waiting (directly, or wrapped by urllib)."""
    if isinstance(exc, TimeoutError):
        return True

    return isinstance(getattr(exc, "reason", None), TimeoutError)


def _is_connection_refused(exc: BaseException) -> bool:
    """True when the connection was refused, so the request never left."""
    if isinstance(exc, ConnectionRefusedError):
        return True

    return isinstance(getattr(exc, "reason", None), ConnectionRefusedError)


def send_request(
    out: Output, project_root: Path, endpoint: VerifiedEndpoint, prepared: PreparedRequest
) -> ResponseOutcome:
    """POST one prepared request to a verified endpoint and read the answer.

    The body and content type are set after the request is built because the
    credential-attaching builder deliberately exposes nothing but a URL. The
    deadline starts before the request goes out, so it covers the wait for
    the answer as well as reading it.
    """
    request = build_request(endpoint_url(endpoint.port, prepared.path), project_root, endpoint)
    request.data = prepared.body
    request.method = "POST"
    # The unredirected spelling: this header must never be replayed onto a
    # second target, which matches the opener's refusal to follow redirects.
    # It also keeps the plain spelling exclusive to `uaip_paths`, so a source
    # scan looking for code that decorates a request has one name to check.
    request.add_unredirected_header("Content-Type", uaip_probe.CONTENT_TYPE_JSON)

    deadline = Deadline(prepared.timeout)
    try:
        with uaip_validation.open_local(request, prepared.timeout) as response:
            status = response.status
            raw, stop = read_bounded(response, MAX_RESPONSE_BODY_BYTES, deadline)
    except urllib.error.HTTPError as exc:
        reason = getattr(exc, "reason", None)
        try:
            raw, stop = read_error_body(exc, deadline)
        finally:
            _close_quietly(exc)

        return outcome_from_body(
            out, exc.code, raw, str(reason) if reason else "", stop, prepared.timeout
        )
    except (OSError, http.client.HTTPException, ValueError) as exc:
        # urllib.error.URLError and TimeoutError are both OSError; http.client
        # raises its own hierarchy from getresponse(). The message may quote
        # the request that produced it, so it goes through the same treatment
        # as a body.
        return ResponseOutcome(
            status=0,
            result={"error": out.foreign(f"{type(exc).__name__}: {exc}", MAX_ERROR_TEXT_CHARS)},
            interpretable=False,
            client_timed_out=_is_client_timeout(exc),
            connection_refused=_is_connection_refused(exc),
        )

    return outcome_from_body(out, status, raw, "", stop, prepared.timeout)


def _close_quietly(stream) -> None:
    """Close a response, ignoring the errors a half-read connection raises."""
    try:
        stream.close()
    except (OSError, http.client.HTTPException, ValueError):
        pass


def outcome_from_body(
    out: Output,
    status: int,
    raw: bytes,
    fallback_text: str,
    stop: ReadStop = ReadStop.COMPLETE,
    timeout_seconds: float = COMMAND_TIMEOUT_SECONDS,
) -> ResponseOutcome:
    """Wrap a status and a bounded read into a ResponseOutcome.

    A body cut short by the deadline is a client-side timeout: the request
    reached the editor, and whether it took effect is unknown. A body over
    the ceiling is not parsed at all, so that a truncated answer is never
    mistaken for a complete one.
    """
    if stop is ReadStop.DEADLINE:
        return ResponseOutcome(
            status=status,
            result={
                "error": (
                    f"The answer was not complete within {timeout_seconds:.0f} "
                    "seconds and was abandoned."
                )
            },
            interpretable=False,
            client_timed_out=True,
        )

    if stop is ReadStop.OVER_LIMIT or len(raw) > MAX_RESPONSE_BODY_BYTES:
        return ResponseOutcome(
            status=status,
            result={
                "error": (
                    f"The response body exceeded {MAX_RESPONSE_BODY_BYTES} bytes "
                    "and was not read."
                )
            },
            interpretable=False,
            body_over_limit=True,
        )

    result, interpretable = decode_response(out, raw, fallback_text)
    return ResponseOutcome(status=status, result=result, interpretable=interpretable, raw_body=raw)


def decode_response(out: Output, raw: bytes, fallback_text: str = "") -> tuple[dict, bool]:
    """Decode a response body into (object, interpretable).

    Anything that is not a JSON object is wrapped rather than rejected: the
    body comes from whoever holds the port, and a non-object answer is
    information about that, not a reason to crash while reporting it. The
    second element tells the classifier whether the object is the server's
    own or such a wrapper. `fallback_text` (an HTTP reason phrase) is shown
    when the body is empty.
    """
    text = raw.decode("utf-8", errors="replace")
    try:
        decoded = json.loads(text)
    except (json.JSONDecodeError, RecursionError):
        return (
            {
                "error": "The response body is not valid JSON.",
                "message": out.foreign(text or fallback_text, MAX_ERROR_TEXT_CHARS),
            },
            False,
        )

    if not isinstance(decoded, dict):
        return {"message": out.foreign(text, MAX_ERROR_TEXT_CHARS)}, False

    return decoded, True


def read_error_body(
    error: urllib.error.HTTPError, deadline: Deadline | None = None
) -> tuple[bytes, ReadStop]:
    """Read an error response's body with the same bounds as a success body.

    A UAIP error body carries the ErrorCode the exit code is decided from, so
    it is read in full up to the ceiling rather than as a short fragment. A
    connection that fails while the body is read leaves an empty body: the
    status line has arrived, and it alone still decides 401 and 403.
    """
    if deadline is None:
        deadline = Deadline(COMMAND_TIMEOUT_SECONDS)

    try:
        return read_bounded(error, MAX_RESPONSE_BODY_BYTES, deadline)
    except TimeoutError:
        return b"", ReadStop.DEADLINE
    except (OSError, http.client.HTTPException, ValueError):
        return b"", ReadStop.COMPLETE


def uaip_error_code(outcome: ResponseOutcome) -> str | None:
    """Return the ErrorCode of a UAIP error-shaped response, else None.

    A successful command response also carries ErrorCode ("Success"), so only
    a non-empty value other than that counts as the error shape.
    """
    if not outcome.interpretable:
        return None

    error_code = outcome.result.get(RESPONSE_KEY_ERROR_CODE)
    if not isinstance(error_code, str) or not error_code or error_code == ERROR_CODE_SUCCESS:
        return None

    return error_code


# Why an exit code was chosen. Each selects its own closing guidance.
REASON_SUCCEEDED = "succeeded"
REASON_FAILED = "failed"
REASON_ERROR_CODE = "error_code"
REASON_CLIENT_TIMEOUT = "client_timeout"
REASON_HTTP_TIMEOUT = "http_timeout"
REASON_ERROR_CODE_TIMEOUT = "error_code_timeout"
REASON_SCENARIO_TIMED_OUT = "scenario_timed_out"
REASON_STEP_SHORTFALL = "step_shortfall"
REASON_LOOPBACK_REFUSED = "loopback_refused"
REASON_UNAUTHORIZED = "unauthorized"
REASON_FORBIDDEN = "forbidden"
REASON_CONNECTION_REFUSED = "connection_refused"
REASON_TRANSPORT_FAILURE = "transport_failure"
REASON_BODY_OVER_LIMIT = "body_over_limit"
REASON_UNINTERPRETABLE = "uninterpretable"


def classify_verdict(outcome: ResponseOutcome, success_key: str) -> Verdict:
    """Map a response to an exit code and its reason. The order of the checks is the contract.

      1. The client gave up waiting -> 4.
      2. HTTP 408 -> 4, whatever the body says. Older editors could return
         408 with ErrorCode "ExecutionFailed" on timeout, so this must
         come before the ErrorCode rule or a timeout would read as a failure.
      3. A UAIP error shape (a non-success ErrorCode) decides by ErrorCode:
         "Timeout" -> 4, "Forbidden" (the loopback restriction) -> 3, anything
         else -> 1. HTTP status alone is not used here, because a
         PolicyViolation arrives as 403 too. HTTP 504 needs the "Timeout"
         code to identify a UAIP timeout. An empty 504 follows rule 6.
      4. 401 / 403 without the error shape -> 3.
      5. No status line: a refused connection sent nothing (3); any other
         transport failure may have happened after the request went out, so
         the result is unknown (6).
      6. A body over the ceiling, or one that could not be interpreted -> 6.
      7. `success_key` true on a 2xx -> 0, false -> 1, missing or mistyped -> 6.

    Scenario-specific rules are applied by classify_scenario_verdict(), and
    missing artifacts by combine_exit_code().
    """
    if outcome.client_timed_out:
        return Verdict(EXIT_TIMED_OUT, REASON_CLIENT_TIMEOUT)

    if outcome.status == HTTP_STATUS_REQUEST_TIMEOUT:
        return Verdict(EXIT_TIMED_OUT, REASON_HTTP_TIMEOUT)

    error_code = uaip_error_code(outcome)
    if error_code is not None:
        if error_code == ERROR_CODE_TIMEOUT:
            return Verdict(EXIT_TIMED_OUT, REASON_ERROR_CODE_TIMEOUT)

        if error_code == ERROR_CODE_FORBIDDEN:
            return Verdict(EXIT_NOT_CONNECTED, REASON_LOOPBACK_REFUSED)

        return Verdict(EXIT_REQUEST_FAILED, REASON_ERROR_CODE)

    if outcome.status == HTTP_STATUS_UNAUTHORIZED:
        return Verdict(EXIT_NOT_CONNECTED, REASON_UNAUTHORIZED)

    if outcome.status == HTTP_STATUS_FORBIDDEN:
        return Verdict(EXIT_NOT_CONNECTED, REASON_FORBIDDEN)

    if outcome.status == 0:
        if outcome.connection_refused:
            return Verdict(EXIT_NOT_CONNECTED, REASON_CONNECTION_REFUSED)

        return Verdict(EXIT_UNINTERPRETABLE, REASON_TRANSPORT_FAILURE)

    if outcome.body_over_limit:
        return Verdict(EXIT_UNINTERPRETABLE, REASON_BODY_OVER_LIMIT)

    if not outcome.interpretable:
        return Verdict(EXIT_UNINTERPRETABLE, REASON_UNINTERPRETABLE)

    succeeded = outcome.result.get(success_key)
    if succeeded is True and 200 <= outcome.status < 300:
        return Verdict(EXIT_SUCCESS, REASON_SUCCEEDED)

    if succeeded is False:
        return Verdict(EXIT_REQUEST_FAILED, REASON_FAILED)

    return Verdict(EXIT_UNINTERPRETABLE, REASON_UNINTERPRETABLE)


def classify_outcome(outcome: ResponseOutcome, success_key: str) -> int:
    """Map a response to an exit code; see classify_verdict() for the rules."""
    return classify_verdict(outcome, success_key).exit_code


def classify_scenario_verdict(outcome: ResponseOutcome, submitted_steps: int | None) -> Verdict:
    """Classify a scenario response, which needs three rules on top of a command's.

      1. A client-side timeout and HTTP 408 keep their meaning.
      2. Status "TimedOut" -> 4, before anything else in the body is looked
         at. The editor answers a scenario it abandoned at its wall-clock
         ceiling with HTTP 200, and route errors arrive as HTTP 200 as well,
         so Status and ErrorCode are read before AllStepsSucceeded. ErrorCode
         "Timeout" -> 4 follows from the common rules.
      3. A result that is not an error shape must carry StepResults as a list
         of objects; otherwise the answer is not a scenario result (6).
      4. Fewer step results than steps submitted, with no failed step -> 4.
         An editor build without the TimedOut status answers an abandoned run
         with an empty, "all steps succeeded" result, and this is the only
         sign of it. A failed step explains a short list on its own: the
         runner stops at a step that fails and is not allowed to continue.

    `submitted_steps` is None when the submitted scenario's step list could
    not be counted; rule 4 is then skipped.
    """
    if outcome.client_timed_out or outcome.status == HTTP_STATUS_REQUEST_TIMEOUT:
        return classify_verdict(outcome, RESPONSE_KEY_ALL_STEPS_SUCCEEDED)

    if outcome.interpretable and outcome.result.get(RESPONSE_KEY_STATUS) == SCENARIO_STATUS_TIMED_OUT:
        return Verdict(EXIT_TIMED_OUT, REASON_SCENARIO_TIMED_OUT)

    verdict = classify_verdict(outcome, RESPONSE_KEY_ALL_STEPS_SUCCEEDED)
    if verdict.reason not in (REASON_SUCCEEDED, REASON_FAILED):
        return verdict

    step_results = outcome.result.get(RESPONSE_KEY_STEP_RESULTS)
    if not isinstance(step_results, list) or not all(isinstance(entry, dict) for entry in step_results):
        return Verdict(EXIT_UNINTERPRETABLE, REASON_UNINTERPRETABLE)

    any_step_failed = any(entry.get(STEP_KEY_SUCCESS) is False for entry in step_results)
    if submitted_steps is not None and len(step_results) < submitted_steps and not any_step_failed:
        return Verdict(
            EXIT_TIMED_OUT,
            REASON_STEP_SHORTFALL,
            reported_steps=len(step_results),
            submitted_steps=submitted_steps,
        )

    return verdict


def is_scenario(prepared: PreparedRequest) -> bool:
    return prepared.path == PATH_SCENARIOS


# Commands known to end the editor's reach as part of succeeding: the process
# that would serve their artifacts is gone, or about to be replaced, before
# this tool can ask it for anything. Matched by full name only - a bare final
# component ("ShutdownEditor") could collide with a project-specific command -
# and case-insensitively, matching the editor's own command-name matching.
TERMINAL_COMMAND_NAMES = frozenset({
    "UAIP.Editor.Workspace.ShutdownEditor",
    "UAIP.Editor.Workspace.RestartEditor",
})
_TERMINAL_COMMAND_NAMES_CASEFOLDED = frozenset(
    name.casefold() for name in TERMINAL_COMMAND_NAMES
)


def is_terminal_command(prepared: PreparedRequest) -> bool:
    """True when `prepared` submits a command in TERMINAL_COMMAND_NAMES.

    Always False for a scenario: a scenario's own steps are not inspected for
    a terminal command, because a step that ends the editor could still be
    followed by steps whose artifacts are expected to be fetched.
    """
    if is_scenario(prepared):
        return False

    command_name = prepared.payload.get(REQUEST_KEY_COMMAND)
    return isinstance(command_name, str) and command_name.casefold() in _TERMINAL_COMMAND_NAMES_CASEFOLDED


def submitted_step_count(prepared: PreparedRequest) -> int | None:
    """Return how many steps the submitted scenario listed, or None if unknown."""
    steps = prepared.payload.get(SCENARIO_KEY_STEPS)
    return len(steps) if isinstance(steps, list) else None


def classify_request(outcome: ResponseOutcome, prepared: PreparedRequest) -> Verdict:
    """Classify the response to `prepared` with the rules for its kind."""
    if is_scenario(prepared):
        return classify_scenario_verdict(outcome, submitted_step_count(prepared))

    return classify_verdict(outcome, prepared.success_key)


def combine_exit_code(exit_code: int, missing_artifacts: list[str]) -> int:
    """Fold missing artifacts into the exit code.

    Missing artifacts turn a success into 5. Every other code is kept: a
    failure the request itself reported outranks missing artifacts, and so
    does a result that is unknown.
    """
    if missing_artifacts and exit_code == EXIT_SUCCESS:
        return EXIT_ARTIFACTS_INCOMPLETE

    return exit_code


# ---------------------------------------------------------------------------
# Saving files
# ---------------------------------------------------------------------------


def _is_strictly_inside(path: Path, root: Path) -> bool:
    return path != root and path.is_relative_to(root)


def prepare_save_directory(out: Output, project_root: Path, name: str) -> Path | None:
    """Create Saved/UAIP/<name> and return its real path, or None if unusable.

    The folder must resolve to a place inside the project's real root. A
    junction or link anywhere on the way (Saved, Saved/UAIP or the folder
    itself) that leads out of the project is refused, both before the folder
    is created - so that nothing is created through such a link - and after,
    in case the folder already existed as one.
    """
    directory = uaip_paths.uaip_dir(project_root) / name
    try:
        real_root = project_root.resolve(strict=True)
        if not _is_strictly_inside(directory.resolve(), real_root):
            out.warning(f"{directory} resolves outside the project; nothing will be saved there.")
            return None

        directory.mkdir(parents=True, exist_ok=True)
        real_directory = directory.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        out.warning(f"Could not prepare {directory}: {type(exc).__name__}")
        return None

    if not _is_strictly_inside(real_directory, real_root):
        out.warning(f"{directory} resolves outside the project; nothing will be saved there.")
        return None

    return real_directory


class SaveFolders:
    """The folders one run saves into, each prepared and checked on first use.

    The raw folder is only created when a file actually needs it, so a run
    that masks nothing leaves no empty folder behind.
    """

    def __init__(self, out: Output, project_root: Path) -> None:
        self._out = out
        self._project_root = project_root
        self._prepared: dict[str, Path | None] = {}

    def temp(self) -> Path | None:
        return self._prepare(TEMP_DIRECTORY_NAME)

    def raw(self) -> Path | None:
        return self._prepare(RAW_DIRECTORY_NAME)

    def _prepare(self, name: str) -> Path | None:
        if name not in self._prepared:
            self._prepared[name] = prepare_save_directory(self._out, self._project_root, name)

        return self._prepared[name]


def text_field(artifact: dict, *keys: str) -> str:
    """Return the first key that holds a non-empty string.

    Both the server's PascalCase spelling and the older camelCase one are
    accepted, and a value of any other type is treated as absent - the payload
    is foreign, so a number or a nested object where a name was expected must
    not reach the code that builds a path out of it.
    """
    for key in keys:
        value = artifact.get(key)
        if isinstance(value, str) and value:
            return value

    return ""


def _is_usable_name(name: str) -> bool:
    """True when `name` creates an ordinary file in any folder on Windows.

    Refused: the directory names, names of nothing but dots and spaces, names
    ending in a dot or a space (Windows drops those characters, so the file
    created would not carry the name that was checked), and device names
    whatever their extension.
    """
    if name in REJECTED_NAMES or not name.strip(". "):
        return False

    if name.endswith((".", " ")):
        return False

    stem = name.split(".", 1)[0].rstrip(" ").upper()
    return stem not in RESERVED_DEVICE_NAMES


def artifact_filename(
    file_path: str, artifact_id: str, fallback_suffix: str = FALLBACK_NAME_SUFFIX
) -> str:
    """Derive a filename that is safe to create inside the artifact directory.

    Taking `.name` alone is not enough: on POSIX a Windows-style '..\\..\\x'
    is not split at all and survives as one name, and '..' collapses to the
    empty string, which would resolve to the directory itself and raise while
    writing. Unexpected characters are therefore replaced, and the result is
    capped so that no filesystem rejects the length. A name that still cannot
    stand on its own (see _is_usable_name()) falls back to the artifact
    identifier plus `fallback_suffix` - the identifier is put through the
    same replacement, because it is foreign too - and to a fixed stem if the
    identifier is no better. `fallback_suffix` must come from this tool, never
    from the response.
    """
    candidate = UNSAFE_NAME_CHARACTERS.sub("_", Path(file_path).name)[:MAX_ARTIFACT_NAME_CHARS]
    if _is_usable_name(candidate):
        return candidate

    stem_chars = MAX_ARTIFACT_NAME_CHARS - len(fallback_suffix)
    stem = UNSAFE_NAME_CHARACTERS.sub("_", artifact_id)[:stem_chars]
    candidate = f"{stem}{fallback_suffix}"
    if _is_usable_name(stem) and _is_usable_name(candidate):
        return candidate

    return f"{FALLBACK_NAME_STEM}{fallback_suffix}"


def media_type(content_type: str) -> str:
    """Return the bare media type of a Content-Type value, lower-cased."""
    return content_type.split(";", 1)[0].strip().lower()


def suffix_for_media_type(content_type: str) -> str:
    return MEDIA_TYPE_SUFFIXES.get(media_type(content_type), FALLBACK_NAME_SUFFIX)


def target_filename(target: ArtifactTarget, content_type: str) -> str:
    """Choose the name an artifact is saved under.

    A command artifact is named after the file path the response declared; a
    scenario artifact, which is listed by identifier only, after its
    identifier plus an extension for the media type the editor served it
    with. The name the download's Content-Disposition header suggests is
    never used: it is one more foreign value, and the other two already
    identify the file.
    """
    suffix = suffix_for_media_type(content_type)
    if target.file_path:
        return artifact_filename(target.file_path, target.artifact_id, suffix)

    return artifact_filename(f"{target.artifact_id}{suffix}", target.artifact_id, suffix)


def is_text_file(filename: str, content_type: str) -> bool:
    """True for the files scanned for the token value before they are saved."""
    kind = media_type(content_type)
    return (
        Path(filename).suffix.lower() in TEXT_ARTIFACT_SUFFIXES or
        kind.startswith(TEXT_MEDIA_TYPE_PREFIX) or
        kind in TEXT_MEDIA_TYPES
    )


def resolve_save_path(
    out: Output, artifacts_directory: Path, filename: str
) -> Path | None:
    """Confirm the derived name still lands inside the artifact directory.

    The name has already been normalised, so this is the second line of
    defence rather than the first. It is kept because the check is what makes
    the guarantee independent of the normalisation being exhaustive: whatever
    the response contained, nothing is written outside this directory.
    """
    save_path = artifacts_directory / filename
    try:
        resolved = save_path.resolve()
        root = artifacts_directory.resolve()
    except OSError as exc:
        out.warning(f"Could not resolve a path for {filename}: {type(exc).__name__}")
        return None

    if not resolved.is_relative_to(root):
        out.warning(
            f"Skipped an artifact: the response named {filename}, which "
            f"resolves outside {root}."
        )
        return None

    return resolved


def candidate_names(filename: str, name_seed: str):
    """Yield the names to try, in order, so that an existing file is never overwritten.

    The derived name comes first. If it is taken, the first characters of
    `name_seed` (the artifact identifier) go in front of it, and then a
    counter as well.
    """
    yield filename

    prefix = UNSAFE_NAME_CHARACTERS.sub("_", name_seed)[:COLLISION_PREFIX_CHARS] or FALLBACK_NAME_STEM
    yield f"{prefix}-{filename}"[:MAX_ARTIFACT_NAME_CHARS]
    for attempt in range(2, MAX_NAME_COLLISION_ATTEMPTS + 1):
        yield f"{prefix}-{attempt}-{filename}"[:MAX_ARTIFACT_NAME_CHARS]


def _discard(out: Output, path: Path) -> None:
    """Delete a temporary file this tool created."""
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    except OSError as exc:
        out.warning(f"Could not delete the temporary file {path}: {type(exc).__name__}")


def commit_part_file(
    out: Output, part_path: Path, directory: Path, filename: str, name_seed: str
) -> Path | None:
    """Move a complete temporary file to its final name. None if it could not be.

    The final path is confirmed again right before the move - it must still
    resolve inside `directory` and must not exist yet - because time has
    passed since the name was derived. On None the temporary file is left for
    the caller to delete.
    """
    for candidate in candidate_names(filename, name_seed):
        if not _is_usable_name(candidate):
            continue

        final_path = resolve_save_path(out, directory, candidate)
        if final_path is None:
            return None

        if os.path.lexists(final_path):
            continue

        try:
            os.replace(part_path, final_path)
        except OSError as exc:
            out.warning(f"Could not save {final_path}: {type(exc).__name__}")
            return None

        return final_path

    out.warning(
        f"Could not find a free name for {filename} in {directory}; no existing "
        "file was overwritten."
    )
    return None


def create_part_file(out: Output, directory: Path):
    """Create an empty temporary file with an unguessable name in `directory`.

    Returns (path, open binary handle), or None. The name is unguessable so
    that nothing else can prepare a file or link at it in advance.
    """
    try:
        descriptor, part_name = tempfile.mkstemp(
            dir=directory, prefix=PART_FILE_PREFIX, suffix=PART_FILE_SUFFIX
        )
    except OSError as exc:
        out.warning(f"Could not create a temporary file in {directory}: {type(exc).__name__}")
        return None

    part_path = Path(part_name)
    try:
        handle = os.fdopen(descriptor, "wb")
    except OSError as exc:
        os.close(descriptor)
        _discard(out, part_path)
        out.warning(f"Could not open a temporary file in {directory}: {type(exc).__name__}")
        return None

    return part_path, handle


def write_bytes_atomically(
    out: Output, directory: Path, filename: str, name_seed: str, data: bytes
) -> Path | None:
    """Write `data` to a new file in `directory`, never overwriting one. None on failure."""
    created = create_part_file(out, directory)
    if created is None:
        return None

    part_path, handle = created
    try:
        with handle:
            handle.write(data)
    except OSError as exc:
        out.warning(f"Could not write a temporary file in {directory}: {type(exc).__name__}")
        _discard(out, part_path)
        return None

    saved = commit_part_file(out, part_path, directory, filename, name_seed)
    if saved is None:
        _discard(out, part_path)

    return saved


def store_bytes(
    out: Output, folders: SaveFolders, filename: str, name_seed: str, data: bytes, is_text: bool
) -> SavedFile | None:
    """Save `data` under the temp folder, keeping a token value out of that copy.

    A text file that contains the token value is saved to temp with the value
    masked, and unmodified to the raw folder. Anything else is saved to temp
    exactly as it is.
    """
    temp_directory = folders.temp()
    if temp_directory is None:
        return None

    if not (is_text and out.contains_token(data)):
        saved_path = write_bytes_atomically(out, temp_directory, filename, name_seed, data)
        return SavedFile(saved_path) if saved_path is not None else None

    raw_path = None
    raw_directory = folders.raw()
    if raw_directory is not None:
        raw_path = write_bytes_atomically(out, raw_directory, filename, name_seed, data)

    masked_path = write_bytes_atomically(
        out, temp_directory, filename, name_seed, out.mask_bytes(data)
    )
    if masked_path is None:
        return None

    return SavedFile(masked_path, raw_path=raw_path, masked=True)


def save_response(out: Output, folders: SaveFolders, outcome: ResponseOutcome) -> SavedFile | None:
    """Save the complete response body, if one was read, and return where it went."""
    if not outcome.raw_body:
        return None

    name_seed = secrets.token_hex(RESPONSE_NAME_RANDOM_BYTES)
    filename = f"{time.strftime(RESPONSE_NAME_TIME_FORMAT)}-{name_seed}{RESPONSE_FILE_SUFFIX}"
    return store_bytes(out, folders, filename, name_seed, outcome.raw_body, is_text=True)


def report_masked_copy(out: Output, saved: SavedFile, indent: str = "") -> None:
    """Say that a saved copy had the token value masked, and where the original is."""
    if not saved.masked:
        return

    if saved.raw_path is not None:
        out.line(
            f"{indent}NOTE: it contained the token value, which is masked in that "
            f"copy. The unmodified original is {saved.raw_path}"
        )
        return

    out.line(
        f"{indent}NOTE: it contained the token value, which is masked in that "
        "copy. The unmodified original could not be kept."
    )


# ---------------------------------------------------------------------------
# Reporting the response
# ---------------------------------------------------------------------------


def _foreign_string(out: Output, source: dict, key: str, max_chars: int) -> str:
    value = source.get(key)
    return out.foreign(value, max_chars) if isinstance(value, str) else ""


def step_summary_line(out: Output, index: int, entry: object) -> str:
    """Render one scenario step result as a single line of this tool's own shape."""
    if not isinstance(entry, dict):
        return f"  [INVALID] Step {index}: the step result is not an object."

    name = _foreign_string(out, entry, STEP_KEY_NAME, MAX_STEP_NAME_CHARS)
    success = entry.get(STEP_KEY_SUCCESS)
    if success is True:
        return f'  [OK] Step {index}: "{name}"'

    marker = "FAILED" if success is False else "UNKNOWN"
    error_code = _foreign_string(out, entry, STEP_KEY_ERROR_CODE, MAX_FIELD_CHARS)
    error_message = _foreign_string(out, entry, STEP_KEY_ERROR_MESSAGE, MAX_ERROR_TEXT_CHARS)
    return (
        f'  [{marker}] Step {index}: "{name}" ErrorCode: "{error_code}" '
        f'ErrorMessage: "{error_message}"'
    )


def scenario_summary_lines(out: Output, result: dict, submitted_steps: int | None) -> list[str]:
    """Summarise a scenario result: its status, then one line per step."""
    status = result.get(RESPONSE_KEY_STATUS)
    shown_status = f'"{out.foreign(status, MAX_FIELD_CHARS)}"' if isinstance(status, str) else "(missing)"

    all_succeeded = result.get(RESPONSE_KEY_ALL_STEPS_SUCCEEDED)
    shown_all = json.dumps(all_succeeded) if isinstance(all_succeeded, bool) else "(missing)"

    step_results = result.get(RESPONSE_KEY_STEP_RESULTS)
    header = f"Scenario: Status {shown_status}, AllStepsSucceeded {shown_all}"
    if not isinstance(step_results, list):
        return [f"{header}, no step results in the response."]

    submitted_text = str(submitted_steps) if submitted_steps is not None else "an unknown number of"
    lines = [
        f"{header}, {len(step_results)} step result(s) for {submitted_text} submitted step(s):"
    ]
    for index, entry in enumerate(step_results[:MAX_DISPLAY_STEPS], start=1):
        lines.append(step_summary_line(out, index, entry))

    hidden = len(step_results) - MAX_DISPLAY_STEPS
    if hidden > 0:
        lines.append(f"  ... {hidden} more step result(s); see the saved response.")

    return lines


def report_result(
    out: Output, outcome: ResponseOutcome, prepared: PreparedRequest, saved: SavedFile | None
) -> None:
    """Print the status line, the response (bounded) and where it was saved.

    The artifact listing is left out of the JSON: each artifact gets its own
    lines once it has been fetched. For a scenario the step results are left
    out too, because they are summarised line by line, with every foreign
    field put through the same treatment as any other foreign text.
    """
    out.line(f"HTTP Status: {outcome.status}")

    lines: list[str] = []
    excluded = {RESPONSE_KEY_ARTIFACTS, RESPONSE_KEY_ARTIFACTS_LEGACY}
    if is_scenario(prepared) and outcome.interpretable:
        lines.extend(scenario_summary_lines(out, outcome.result, submitted_step_count(prepared)))
        excluded |= {RESPONSE_KEY_STEP_RESULTS, RESPONSE_KEY_ARTIFACT_IDS}

    body = {key: value for key, value in outcome.result.items() if key not in excluded}
    try:
        # json.dumps escapes control characters and line breaks inside string
        # values, so a foreign payload cannot forge a line here; the redaction
        # is what printing still has to add.
        lines.append(json.dumps(body, indent=2, ensure_ascii=False))
    except (RecursionError, ValueError, TypeError):
        lines.append("(The response is nested too deeply to display.)")

    truncated = out.block("\n".join(lines), MAX_DISPLAY_BYTES)
    if truncated:
        out.line(f"(Display truncated at {MAX_DISPLAY_BYTES} bytes.)")

    if saved is not None:
        out.line(f"Full response saved: {saved.path}")
        report_masked_copy(out, saved)
    elif outcome.raw_body:
        out.warning("The full response could not be saved.")


# ---------------------------------------------------------------------------
# Artifacts
# ---------------------------------------------------------------------------


def artifact_targets(prepared: PreparedRequest, result: dict) -> list[ArtifactTarget]:
    """List the artifacts a response names, in order.

    An entry that cannot be fetched (no identifier, or not the expected type)
    is kept as a target with an empty identifier, so it is reported as
    missing rather than silently dropped. A scenario's identifiers are
    de-duplicated.
    """
    targets: list[ArtifactTarget] = []

    if is_scenario(prepared):
        listed = result.get(RESPONSE_KEY_ARTIFACT_IDS)
        if not isinstance(listed, list):
            return targets

        seen: set[str] = set()
        for entry in listed:
            if not isinstance(entry, str) or not entry:
                targets.append(ArtifactTarget(""))
                continue

            if entry not in seen:
                seen.add(entry)
                targets.append(ArtifactTarget(entry))

        return targets

    key = RESPONSE_KEY_ARTIFACTS if RESPONSE_KEY_ARTIFACTS in result else RESPONSE_KEY_ARTIFACTS_LEGACY
    listed = result.get(key)
    if not isinstance(listed, list):
        return targets

    for entry in listed:
        if not isinstance(entry, dict):
            targets.append(ArtifactTarget(""))
            continue

        targets.append(
            ArtifactTarget(
                artifact_id=text_field(entry, "ArtifactId", "artifactId"),
                type_label=text_field(entry, "Type", "type"),
                file_path=text_field(entry, "FilePath", "filename"),
            )
        )

    return targets


def response_session_id(result: dict) -> str | None:
    """Return the response's top-level SessionId, or None when it has none."""
    value = result.get(RESPONSE_KEY_SESSION_ID)
    if isinstance(value, str) and value.strip():
        return value

    return None


def artifact_url(port: int, artifact_id: str, session_id: str | None) -> str:
    """Build the download URL for one artifact.

    Both values came back from the port, so both are percent-encoded with no
    safe characters: an unencoded value could otherwise add path segments or
    query parameters of its own.
    """
    quoted_id = urllib.parse.quote(artifact_id, safe="")
    url = f"{endpoint_url(port, PATH_ARTIFACTS)}/{quoted_id}"
    if session_id is None:
        return url

    query = urllib.parse.urlencode(
        {QUERY_KEY_SESSION_ID: session_id}, safe="", quote_via=urllib.parse.quote
    )
    return f"{url}?{query}"


def _declared_length(response) -> int | None:
    """Return the Content-Length the peer declared, or None if absent or invalid."""
    headers = getattr(response, "headers", None)
    value = headers.get("Content-Length") if headers is not None else None
    if value is None:
        return None

    try:
        length = int(value)
    except ValueError:
        return None

    return length if length >= 0 else None


def download_artifact(
    out: Output,
    project_root: Path,
    endpoint: VerifiedEndpoint,
    temp_directory: Path,
    artifact_id: str,
    session_id: str | None,
    budget: ArtifactBudget,
) -> DownloadResult:
    """Stream one artifact into a temporary file, within the run's shared budget.

    The file is bounded by the per-artifact ceiling and by what is left of
    the run's total, and the download by its own deadline and by what is
    left of the run's. A declared length over the ceiling is refused before
    a byte is read. A download that fails for any reason leaves no temporary
    file behind.
    """
    if budget.deadline.expired():
        return DownloadResult(
            None, failure=f"the {ALL_ARTIFACTS_TIMEOUT_SECONDS:.0f}-second budget for all artifacts was used up"
        )

    if budget.remaining_bytes <= 0:
        return DownloadResult(
            None, failure=f"the {MAX_TOTAL_ARTIFACT_BYTES}-byte total for all artifacts was reached"
        )

    limit = min(MAX_ARTIFACT_BYTES, budget.remaining_bytes)
    deadline = Deadline(min(ARTIFACT_TIMEOUT_SECONDS, budget.deadline.remaining()))
    url = artifact_url(endpoint.port, artifact_id, session_id)

    try:
        response = open_endpoint(
            url, project_root, endpoint, max(MIN_SOCKET_TIMEOUT_SECONDS, deadline.remaining())
        )
    except urllib.error.HTTPError as exc:
        _close_quietly(exc)
        return DownloadResult(None, failure=f"HTTP {exc.code}")
    except (OSError, http.client.HTTPException, ValueError) as exc:
        return DownloadResult(None, failure=type(exc).__name__)

    with response:
        content_type = ""
        headers = getattr(response, "headers", None)
        if headers is not None:
            content_type = headers.get("Content-Type", "") or ""

        declared = _declared_length(response)
        if declared is not None and declared > limit:
            return DownloadResult(
                None, failure=f"{declared} bytes, over the {limit}-byte limit; not downloaded"
            )

        created = create_part_file(out, temp_directory)
        if created is None:
            return DownloadResult(None, failure="no temporary file could be created")

        part_path, handle = created
        try:
            with handle:
                size, stop = stream_bounded(response, limit, deadline, handle.write)
        except (OSError, http.client.HTTPException, ValueError) as exc:
            # A timeout, a connection cut before the declared length, or a
            # failed write: the file is incomplete either way.
            _discard(out, part_path)
            return DownloadResult(None, failure=f"interrupted ({type(exc).__name__})")

    if stop is ReadStop.OVER_LIMIT:
        _discard(out, part_path)
        return DownloadResult(None, failure=f"larger than the {limit}-byte limit; not saved")

    if stop is ReadStop.DEADLINE:
        _discard(out, part_path)
        return DownloadResult(
            None, failure=f"not complete within {deadline.seconds:.0f} seconds; not saved"
        )

    budget.remaining_bytes -= size
    return DownloadResult(part_path, content_type=content_type, size=size)


def finalize_download(
    out: Output,
    folders: SaveFolders,
    temp_directory: Path,
    download: DownloadResult,
    filename: str,
    artifact_id: str,
) -> tuple[SavedFile | None, bytes | None]:
    """Give a complete download its final name. Returns (where it went, preview bytes).

    A text file is read back and scanned for the token value first; one that
    contains it is saved masked to temp and unmodified to raw, and the
    temporary file is deleted. Everything else is moved into place as is.
    Preview bytes are returned for text files only, already masked.
    """
    part_path = download.part_path
    if part_path is None:
        return None, None

    if not is_text_file(filename, download.content_type):
        saved_path = commit_part_file(out, part_path, temp_directory, filename, artifact_id)
        if saved_path is None:
            _discard(out, part_path)
            return None, None

        return SavedFile(saved_path), None

    try:
        data = part_path.read_bytes()
    except OSError as exc:
        out.warning(f"Could not read back {part_path}: {type(exc).__name__}")
        _discard(out, part_path)
        return None, None

    if out.contains_token(data):
        saved = store_bytes(out, folders, filename, artifact_id, data, is_text=True)
        _discard(out, part_path)
        return saved, (out.mask_bytes(data) if saved is not None else None)

    saved_path = commit_part_file(out, part_path, temp_directory, filename, artifact_id)
    if saved_path is None:
        _discard(out, part_path)
        return None, None

    return SavedFile(saved_path), data


def report_preview(out: Output, data: bytes, budget: ArtifactBudget) -> None:
    """Show the start of a text artifact, within the run's preview budget."""
    if budget.remaining_preview_bytes <= 0:
        out.line("  body: (not shown; the display limit for artifact previews was reached)")
        return

    # Only the start is decoded: the preview is capped far below the size of
    # the file. Any token value in `data` has already been masked, so the cut
    # cannot leave part of one behind.
    body = out.foreign(
        data[:MAX_PREVIEW_SOURCE_BYTES].decode("utf-8", errors="replace"), MAX_ARTIFACT_BODY_CHARS
    )
    if not body:
        return

    budget.remaining_preview_bytes -= len(body.encode("utf-8"))
    # Quoted as one token on one line so that a body containing a report
    # prefix or a line break cannot pass itself off as this tool's output.
    out.line(f'  body: "{body}"')


def report_artifact(
    out: Output,
    project_root: Path,
    endpoint: VerifiedEndpoint,
    folders: SaveFolders,
    target: ArtifactTarget,
    session_id: str | None,
    budget: ArtifactBudget,
) -> bool:
    """Fetch, save and display one artifact. False when it is missing."""
    type_text = out.foreign(target.type_label, MAX_FIELD_CHARS) if target.type_label else ""

    if not target.artifact_id:
        out.line(f"  [{type_text or 'artifact'}] NO ARTIFACT ID IN THE RESPONSE")
        return False

    shown_id = out.foreign(target.artifact_id, MAX_FIELD_CHARS)
    temp_directory = folders.temp()
    if temp_directory is None:
        out.line(f"  [{type_text or 'artifact'}] {shown_id} - NOT SAVED (no usable folder to save into)")
        return False

    download = download_artifact(
        out, project_root, endpoint, temp_directory, target.artifact_id, session_id, budget
    )
    if download.part_path is None:
        out.line(f"  [{type_text or 'artifact'}] {shown_id} - FETCH FAILED ({download.failure})")
        return False

    label = type_text or out.foreign(media_type(download.content_type), MAX_FIELD_CHARS) or "artifact"
    filename = target_filename(target, download.content_type)
    saved, preview = finalize_download(
        out, folders, temp_directory, download, filename, target.artifact_id
    )
    if saved is None:
        out.line(f"  [{label}] {filename} ({shown_id}) - NOT SAVED")
        return False

    # The saved name, which differs from `filename` when that name was taken.
    out.line(f"  [{label}] {saved.path.name}")
    out.line(f"  PATH: {saved.path}")
    report_masked_copy(out, saved, "  ")

    if preview is not None:
        report_preview(out, preview, budget)

    return True


def missing_label(target: ArtifactTarget, index: int) -> str:
    """How a missing artifact is named in the closing report."""
    return target.artifact_id or f"(entry {index}, no ArtifactId)"


def report_artifacts(
    out: Output,
    project_root: Path,
    endpoint: VerifiedEndpoint,
    folders: SaveFolders,
    targets: list[ArtifactTarget],
    session_id: str | None,
) -> list[str]:
    """Fetch, save and display every target. Returns the ones that are missing."""
    out.line()
    out.line(f"Artifacts ({len(targets)}):")

    budget = ArtifactBudget(
        remaining_bytes=MAX_TOTAL_ARTIFACT_BYTES, deadline=Deadline(ALL_ARTIFACTS_TIMEOUT_SECONDS)
    )
    missing: list[str] = []
    for index, target in enumerate(targets, start=1):
        if not report_artifact(out, project_root, endpoint, folders, target, session_id, budget):
            missing.append(missing_label(target, index))

    return missing


def collect_artifacts(
    out: Output,
    project_root: Path,
    endpoint: VerifiedEndpoint,
    folders: SaveFolders,
    prepared: PreparedRequest,
    outcome: ResponseOutcome,
) -> list[str]:
    """Fetch whatever artifacts the response lists. Returns the missing ones.

    Runs whether the request succeeded or not: a failed command or an
    abandoned scenario may still have produced artifacts worth keeping. The
    editor is verified again first, because the credential is about to go
    out on a new connection.

    One exception: a successful terminal command (TERMINAL_COMMAND_NAMES,
    e.g. ShutdownEditor) is not followed by a fetch attempt at all. The
    editor answers, then leaves before the re-verification this function
    would otherwise do could reach it, which turned a clean shutdown into
    "artifacts could not be fetched" (exit 5) rather than the plain success
    it was. A failed terminal command still falls through to the normal
    fetch below, since the command may not have actually torn the editor
    down.
    """
    if not outcome.interpretable:
        return []

    targets = artifact_targets(prepared, outcome.result)
    if not targets:
        return []

    if is_terminal_command(prepared) and classify_request(outcome, prepared).exit_code == EXIT_SUCCESS:
        out.line()
        out.line(
            "NOTE: this command is expected to end the editor's reach, so "
            f"the {len(targets)} artifact(s) it listed were not fetched. "
            "Their IDs remain in the saved response."
        )
        return []

    session_id = response_session_id(outcome.result)
    if session_id is None:
        out.warning(
            "The response carried no SessionId, so its artifacts are requested "
            "without one. An editor that requires it will refuse them."
        )

    artifact_endpoint = reverify_endpoint(out, project_root, endpoint)
    if artifact_endpoint is None:
        out.error(
            f"The {len(targets)} artifact(s) listed in the response were not "
            "fetched, because the editor could no longer be verified."
        )
        return [missing_label(target, index) for index, target in enumerate(targets, start=1)]

    fetched = targets[:MAX_ARTIFACT_COUNT]
    missing = report_artifacts(out, project_root, artifact_endpoint, folders, fetched, session_id)

    skipped = targets[MAX_ARTIFACT_COUNT:]
    if skipped:
        out.warning(
            f"The response listed {len(targets)} artifacts; only the first "
            f"{MAX_ARTIFACT_COUNT} were fetched. {MESSAGE_NARROW_THE_OUTPUT}"
        )
        missing.extend(
            missing_label(target, index)
            for index, target in enumerate(skipped, start=MAX_ARTIFACT_COUNT + 1)
        )

    return missing


# ---------------------------------------------------------------------------
# Closing guidance
# ---------------------------------------------------------------------------


def listed_artifacts(out: Output, missing: list[str]) -> str:
    """Render missing artifact identifiers for the closing report, bounded."""
    shown = [
        f'"{out.foreign(label, MAX_FIELD_CHARS)}"'
        for label in missing[:MAX_LISTED_MISSING_ARTIFACTS]
    ]
    text = ", ".join(shown)
    hidden = len(missing) - MAX_LISTED_MISSING_ARTIFACTS
    if hidden > 0:
        text += f" and {hidden} more"

    return text


def timeout_explanation(verdict: Verdict, prepared: PreparedRequest) -> str:
    if verdict.reason == REASON_HTTP_TIMEOUT:
        return "The editor stopped waiting for the command at its time limit (HTTP 408)."

    if verdict.reason == REASON_ERROR_CODE_TIMEOUT:
        return "The editor reported ErrorCode Timeout."

    if verdict.reason == REASON_SCENARIO_TIMED_OUT:
        return (
            "The editor abandoned the scenario at its "
            f"{EDITOR_SCENARIO_WALL_CLOCK_SECONDS:.0f}-second limit (Status TimedOut)."
        )

    if verdict.reason == REASON_STEP_SHORTFALL:
        return (
            f"The editor reported {verdict.reported_steps} step result(s) for "
            f"{verdict.submitted_steps} submitted step(s) and no failed step. "
            "An editor build without the TimedOut status reports a scenario it "
            f"abandoned at its {EDITOR_SCENARIO_WALL_CLOCK_SECONDS:.0f}-second "
            "limit this way."
        )

    return f"No complete answer arrived within {prepared.timeout:.0f} seconds."


def uninterpretable_explanation(verdict: Verdict) -> str:
    if verdict.reason == REASON_BODY_OVER_LIMIT:
        return (
            f"The response exceeded {MAX_RESPONSE_BODY_BYTES} bytes and was not "
            f"read. {MESSAGE_NARROW_THE_OUTPUT}"
        )

    if verdict.reason == REASON_TRANSPORT_FAILURE:
        return "The connection failed after the request was sent, so no answer was received."

    return "The response could not be interpreted: it is not a UAIP answer of the expected form."


def not_connected_explanation(verdict: Verdict, port: int) -> str:
    if verdict.reason == REASON_CONNECTION_REFUSED:
        return (
            f"Nothing answered on port {port} when the request was sent; the "
            f"editor may have closed after it was verified. {MESSAGE_NOTHING_SENT} "
            "Start the editor with /uaip:launch."
        )

    if verdict.reason == REASON_UNAUTHORIZED:
        return (
            f"The editor on port {port} did not accept the credential (HTTP 401), "
            "so the request was not carried out. Restart the editor with "
            "/uaip:launch so that its token file is written again."
        )

    if verdict.reason == REASON_LOOPBACK_REFUSED:
        return (
            "The editor refused the request as not coming from this machine "
            "(ErrorCode Forbidden), so it was not carried out. Run this tool on "
            "the machine the editor runs on."
        )

    return (
        f"The program on port {port} refused the request (HTTP 403) without a "
        f"UAIP error. Check that this project's editor is the one on port {port}."
    )


def report_closing_guidance(
    out: Output,
    verdict: Verdict,
    exit_code: int,
    missing: list[str],
    endpoint: VerifiedEndpoint,
    prepared: PreparedRequest,
) -> None:
    """Tell the user what the exit code means for them, and what not to do."""
    if exit_code == EXIT_TIMED_OUT:
        out.error(f"Timed out. {timeout_explanation(verdict, prepared)} {MESSAGE_RESULT_UNKNOWN}")
    elif exit_code == EXIT_UNINTERPRETABLE:
        out.error(f"{uninterpretable_explanation(verdict)} {MESSAGE_UNINTERPRETABLE_RESEND}")
    elif exit_code == EXIT_NOT_CONNECTED:
        out.error(not_connected_explanation(verdict, endpoint.port))
    elif exit_code == EXIT_ARTIFACTS_INCOMPLETE:
        out.error(
            f"The request succeeded, but {len(missing)} artifact(s) could not be "
            f"fetched or saved: {listed_artifacts(out, missing)}. The ones that "
            "were saved are listed above."
        )
        return

    if missing:
        out.warning(
            f"{len(missing)} artifact(s) could not be fetched or saved: "
            f"{listed_artifacts(out, missing)}."
        )


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    uaip_validation.use_utf8_console_streams()
    args = parse_arguments(argv)
    out = Output(None)

    try:
        project_root = resolve_project_root(Path.cwd())
    except InputRejected as exc:
        out.error(str(exc))
        return EXIT_INVALID_ARGUMENTS

    quiet_token_lookup_logging()

    # Read the token values before anything else is printed so that every
    # line below is covered by the redaction. Reading is not sending: the
    # value stays in this process until the editor has been verified and
    # `uaip_paths` puts it on a request.
    out = Output(*known_token_values(project_root))

    # Input first: a malformed request is the caller's to fix whether or not
    # an editor is running, and it costs nothing to find out before a single
    # packet is sent.
    try:
        prepared = prepare_request(out, args, project_root)
    except InputRejected as exc:
        out.error(str(exc))
        return EXIT_INVALID_ARGUMENTS

    # Verified immediately before the send, so the answer is as fresh as it
    # can be when the credential goes out.
    endpoint = select_endpoint(out, project_root, args.port)
    if endpoint is None:
        return EXIT_NOT_CONNECTED

    if not confirm_credential(out, project_root, endpoint):
        return EXIT_NOT_CONNECTED

    outcome = send_request(out, project_root, endpoint, prepared)
    verdict = classify_request(outcome, prepared)

    folders = SaveFolders(out, project_root)
    report_result(out, outcome, prepared, save_response(out, folders, outcome))

    missing = collect_artifacts(out, project_root, endpoint, folders, prepared, outcome)
    exit_code = combine_exit_code(verdict.exit_code, missing)
    report_closing_guidance(out, verdict, exit_code, missing, endpoint, prepared)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
