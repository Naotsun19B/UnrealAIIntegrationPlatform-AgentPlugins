# Copyright 2026 Naotsun. Licensed under the MIT License.

"""Contract tests for the uaip plugin: the agreements no single script owns.

Unit tests check that each script behaves as written. These tests check the
agreements that hold between two files which are edited at different times:
the launcher and the monitor, the skill documents and the scripts they name,
the manifest and the version the documentation states. They read files and call
pure functions; no editor is started and nothing is written outside the test
process.

The agreements with the Unreal Engine plugin's own C++ sources (ports,
endpoint paths, token file names, command names) are checked in the repository
that holds those sources, against this one.
"""

from __future__ import annotations

import ast
import errno
import json
import os
import re
import socket
from pathlib import Path

import pytest

import exec as exec_module
import launch_editor
import uaip_crash
import uaip_paths
import uaip_probe
import uaip_watchdog

# ---------------------------------------------------------------------------
# Locations
# ---------------------------------------------------------------------------

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent

# The scripts are read from the shared source; the skills are read from the
# composed Claude Code plugin, because that is the text an agent sees.
PLUGIN_SOURCE_ROOT = REPOSITORY_ROOT / "plugins" / "uaip"
SCRIPTS_DIR = REPOSITORY_ROOT / "src" / "uaip" / "scripts"
SKILLS_DIR = PLUGIN_SOURCE_ROOT / "skills"


def test_scripts_and_skills_directories_exist_and_are_non_empty() -> None:
    """A repository reorganisation must not leave either constant pointing nowhere.

    Nearly every test in this module walks SCRIPTS_DIR.glob("*.py") or
    SKILLS_DIR.rglob("*"). If a rename updated one constant but not the other,
    those globs would silently walk zero files and the tests built on top of
    them would pass vacuously - the exact failure mode this whole module exists
    to prevent, turned against itself.
    """
    for directory, label in ((SCRIPTS_DIR, "SCRIPTS_DIR"), (SKILLS_DIR, "SKILLS_DIR")):
        assert directory.is_dir(), f"{label} ({directory}) does not exist."
        assert any(directory.rglob("*")), f"{label} ({directory}) exists but contains no files."


def _read_text(path: Path) -> str:
    """Read a file as UTF-8 text with newlines normalised to '\\n'.

    The patterns below are written against '\\n' so that a checkout with CRLF
    line endings does not silently stop matching the multi-line constants.
    """
    return path.read_text(encoding="utf-8", errors="replace")


# Everything the tools legitimately name inside Saved/UAIP. Anything else in a
# skill document is either a typo or an artefact that no longer exists. Shared
# by the reference check that reads it as the allowed set and by the denylist's
# own test, which reads it as a set of names that must stay allowed.
CANONICAL_SAVED_UAIP_ENTRIES: frozenset[str] = frozenset(
    {
        uaip_paths.EDITOR_TOKEN_FILENAME,
        uaip_paths.RUNTIME_TOKEN_FILENAME,
        uaip_paths.WATCHDOG_LOG_FILENAME,
        uaip_paths.WATCHDOG_SPAWN_LOG_FILENAME,
        uaip_paths.WATCHDOG_LOCK_FILENAME,
        uaip_crash.CRASH_MARKER_FILENAME,
        # Request spool and scratch directory, both created by the engine.
        "Requests",
        "temp",
    }
)


# ---------------------------------------------------------------------------
# 1. The launcher's monitor command line
# ---------------------------------------------------------------------------

# A project root chosen so that no element of the resulting command line can
# contain a 32-digit hexadecimal run by accident.
_ARGV_PROJECT_ROOT = "C:/projects/UAIPPlugin"

# The generated credential is a 32-digit hexadecimal string. Anchored on both
# sides so a longer hex run - a hash in a path, say - is not mistaken for one.
_CREDENTIAL_SHAPED = re.compile(r"(?<![0-9A-Fa-f])[0-9A-Fa-f]{32}(?![0-9A-Fa-f])")


def test_monitor_argv_is_accepted_by_the_monitor_argument_parser() -> None:
    """The launcher's arguments must parse in the monitor, not just look right.

    This is the one mechanical check for the failure that started this work:
    the launcher passed an argument the monitor did not define, so the monitor
    exited at argparse before running a single poll. Asserting on the argument
    list's contents would not have caught it - only handing the list to the
    real parser does.
    """
    argv = launch_editor._build_watchdog_argv(_ARGV_PROJECT_ROOT, "127.0.0.1", 8765)

    # No SystemExit: argparse raises it for both an unknown flag and a missing
    # required one, which is precisely the pair of mistakes being guarded.
    arguments = uaip_watchdog._parse_args(argv.script_argv)

    assert arguments.host == "127.0.0.1"
    assert arguments.port == 8765
    assert arguments.project_root == _ARGV_PROJECT_ROOT
    assert arguments.mode in uaip_watchdog.MODE_CHOICES


def test_monitor_argv_is_returned_as_named_parts() -> None:
    """The three parts stay addressable by name, so no test slices by position.

    A single flat list would force every reader to write argv[4:] to reach the
    script's own arguments, and that slice would keep passing - against the
    wrong elements - the day an interpreter flag is added.
    """
    argv = launch_editor._build_watchdog_argv(_ARGV_PROJECT_ROOT, "localhost", 8765)

    assert argv.interpreter_argv
    assert argv.script_path
    assert argv.script_argv
    assert Path(argv.script_path).name in {
        path.name for path in SCRIPTS_DIR.glob("*.py")
    }


def test_monitor_interpreter_flags_isolate_the_environment() -> None:
    """'-E' and '-s' must survive future edits to the spawn code.

    The monitor outlives the launcher and writes only to a log nobody reads by
    default, so a module substituted through PYTHONPATH or a user site
    directory would run there very quietly. These two flags are the whole
    defence; nothing else in the tool set would notice their removal.
    """
    argv = launch_editor._build_watchdog_argv(_ARGV_PROJECT_ROOT, "localhost", 8765)

    assert "-E" in argv.interpreter_argv
    assert "-s" in argv.interpreter_argv


def test_monitor_argv_rejects_a_non_loopback_host() -> None:
    """The host is validated where it is put on a command line, not later.

    Validating in the monitor instead would be too late: the launcher would
    already have reported the spawn as successful before the child rejected
    the value.
    """
    with pytest.raises(SystemExit) as excinfo:
        launch_editor._build_watchdog_argv(
            _ARGV_PROJECT_ROOT, "evil.example.com", 8765
        )

    assert excinfo.value.code == 2


def test_monitor_argv_carries_no_credential_shaped_value() -> None:
    """A credential must never reach the monitor, and a process list is public.

    The monitor authenticates nothing - its expected answer from an HTTP-mode
    editor is a 401 - so there is no version of this command line that needs a
    credential. The assertion is a fence against a future edit that adds one.
    """
    argv = launch_editor._build_watchdog_argv(_ARGV_PROJECT_ROOT, "127.0.0.1", 8765)

    for element in [*argv.interpreter_argv, argv.script_path, *argv.script_argv]:
        assert not _CREDENTIAL_SHAPED.search(element), (
            f"Command line element {element!r} contains a credential-shaped "
            "value. Process command lines are readable by every process on "
            "the machine."
        )


# ---------------------------------------------------------------------------
# 2. Retired identifiers
# ---------------------------------------------------------------------------

# Written as bounded expressions, not as plain substrings. Several of the names
# that are *correct* contain a retired name as a substring - the editor token
# filename ends with the retired one, and the monitor's own filename ends with
# the retired script name - so a substring denylist would reject the very names
# it is supposed to enforce.
DENIED_PATTERNS: tuple[str, ...] = (
    r"(?<![A-Za-z0-9_])watchdog\.py",
    r"(?<![A-Za-z])HttpAuthToken\.txt",
    r"watchdog_status",
    r"crash_detection",
    r"crash_bundle",
    r"UE5Editor\.exe",
    r"ue-project-cache\.json",
    r"http-auth-token\.txt",
    r"--watchdog-script",
    r"--token-file",
    r"(?<![A-Za-z0-9_-])--pid(?![A-Za-z0-9_-])",
)

_COMPILED_DENIED_PATTERNS = tuple(re.compile(pattern) for pattern in DENIED_PATTERNS)


def _skill_files() -> list[Path]:
    if not SKILLS_DIR.is_dir():
        pytest.fail(
            f"{SKILLS_DIR} does not exist. Skipping here would silently drop every "
            "skill-document contract this module checks - see "
            "test_scripts_and_skills_directories_exist_and_are_non_empty."
        )
    return sorted(path for path in SKILLS_DIR.rglob("*") if path.is_file())


def test_retired_identifiers_are_absent_from_the_documentation() -> None:
    """Names that no longer exist must not survive in the docs people follow.

    Every entry here is a name that was once written down, then changed in code
    without the documentation following. A reader who copies one of them runs a
    command that fails in a way that reads like an environment problem.
    """
    targets = _skill_files()

    findings: list[str] = []
    for target in targets:
        text = _read_text(target)
        for pattern in _COMPILED_DENIED_PATTERNS:
            for match in pattern.finditer(text):
                line = text.count("\n", 0, match.start()) + 1
                findings.append(f"{target}:{line}: {match.group(0)!r}")

    assert not findings, "Retired identifiers found:\n" + "\n".join(findings)


def test_denied_patterns_do_not_match_any_current_name() -> None:
    """A test of the denylist itself.

    Without this, adding an entry that happens to be a substring of a name in
    use would make the check above fail for an entirely correct document, and
    the obvious repair - editing the document - would replace a right name with
    a wrong one. Run the current names through the denylist first.
    """
    current_names = [
        *CANONICAL_SAVED_UAIP_ENTRIES,
        *(path.name for path in SCRIPTS_DIR.glob("*.py")),
    ]

    collisions: list[str] = []
    for name in current_names:
        for pattern in _COMPILED_DENIED_PATTERNS:
            if pattern.search(name):
                collisions.append(f"{pattern.pattern!r} matches current name {name!r}")

    assert not collisions, (
        "The denylist forbids a name that is currently correct:\n"
        + "\n".join(collisions)
    )


# ---------------------------------------------------------------------------
# 3. References in the skill documents
# ---------------------------------------------------------------------------

_PYTHON_REFERENCE = re.compile(r"\b([A-Za-z0-9_]+\.py)\b")

_SAVED_UAIP_REFERENCE = re.compile(r"Saved/UAIP/([\w.\-]+)")

_CLI_FLAG_REFERENCE = re.compile(r"--[a-z][a-z0-9-]*")

# Which script's argument parser owns the flags written in each document. Kept
# as an explicit mapping over whole files rather than inferred per section:
# a section that mentions one script may document another's flag, and the
# sections that drift the most - a bare "Options" list - name no script at all
# and would be skipped entirely by any section-scoped rule.
_SKILL_TO_SCRIPT: dict[str, str] = {
    "launch": "launch_editor.py",
    "diag": "diag.py",
    "exec": "exec.py",
    "capture": "exec.py",
    "test": "exec.py",
    "scenario": "exec.py",
    "uaip": "exec.py",
    "health": "exec.py",
}

# Flags that belong to other programs the documents show being invoked. curl is
# used in the raw-HTTP examples; its flags are not the tool set's to accept.
# --idle-exit-threshold belongs to uaip_watchdog.py, not launch_editor.py: the
# launch skill documents the watchdog's self-exit behaviour (the process
# launch_editor.py spawns with --watchdog, never a flag launch_editor.py
# itself parses).
_FOREIGN_CLI_FLAGS: frozenset[str] = frozenset({"--data", "--idle-exit-threshold"})

_ADD_ARGUMENT_FLAG = re.compile(r"add_argument\(\s*[\"'](--[a-z][a-z0-9-]*)[\"']")


def _accepted_flags(script_name: str) -> frozenset[str]:
    """Read a script's accepted long options out of its argparse declarations.

    Read statically rather than by building the parser, because each script
    constructs its parser inside the function that also runs the program.
    """
    script = SCRIPTS_DIR / script_name
    if not script.is_file():
        pytest.fail(f"{script} is referenced by a skill document but does not exist.")
    return frozenset(_ADD_ARGUMENT_FLAG.findall(_read_text(script)))


def test_every_referenced_script_exists() -> None:
    """A named script must be present under scripts/.

    Matched over the whole document rather than inside fenced command blocks:
    the documents name scripts in prose too, and a rename that updated only the
    command lines would leave the prose pointing at a file that is gone.
    """
    available = {path.name for path in SCRIPTS_DIR.glob("*.py")}

    missing: list[str] = []
    for skill_file in _skill_files():
        text = _read_text(skill_file)
        for reference in sorted(set(_PYTHON_REFERENCE.findall(text))):
            if reference not in available:
                missing.append(f"{skill_file}: {reference}")

    assert not missing, (
        "Skill documents reference scripts that do not exist:\n" + "\n".join(missing)
    )


def test_every_referenced_saved_uaip_entry_is_canonical() -> None:
    """A named artefact must be one the tools or the engine actually produce.

    A document naming an artefact that is never written sends a reader looking
    for a file that will never appear, and the natural conclusion - that the
    editor failed to write it - is wrong.
    """
    unknown: list[str] = []
    for skill_file in _skill_files():
        text = _read_text(skill_file)
        for entry in sorted(set(_SAVED_UAIP_REFERENCE.findall(text))):
            if entry not in CANONICAL_SAVED_UAIP_ENTRIES:
                unknown.append(f"{skill_file}: Saved/UAIP/{entry}")

    assert not unknown, (
        "Skill documents reference artefacts that are never produced:\n"
        + "\n".join(unknown)
        + "\nKnown entries: "
        + ", ".join(sorted(CANONICAL_SAVED_UAIP_ENTRIES))
    )


def test_documented_cli_flags_are_accepted_by_the_mapped_script() -> None:
    """Every long option in a document is accepted by that document's script.

    Checked over the whole file. Scoping to the section that names a script
    fails both ways: a section titled after one script may document a flag that
    belongs to another, and the sections most likely to drift list flags without
    naming any script, so they would never be examined.
    """
    unknown: list[str] = []

    for skill_directory in sorted(path for path in SKILLS_DIR.iterdir() if path.is_dir()):
        script_name = _SKILL_TO_SCRIPT.get(skill_directory.name)
        if script_name is None:
            pytest.fail(
                f"Skill {skill_directory.name!r} has no entry in the skill-to-script "
                "mapping, so the flags it documents are unchecked."
            )

        accepted = _accepted_flags(script_name) | _FOREIGN_CLI_FLAGS

        for document in sorted(path for path in skill_directory.rglob("*") if path.is_file()):
            text = _read_text(document)
            for flag in sorted(set(_CLI_FLAG_REFERENCE.findall(text))):
                if flag not in accepted:
                    unknown.append(f"{document}: {flag} (not accepted by {script_name})")

    assert not unknown, (
        "Skill documents use options their script does not accept:\n"
        + "\n".join(unknown)
    )


# ---------------------------------------------------------------------------
# 4. TCP probe correspondence with the MCP bridge
# ---------------------------------------------------------------------------

# The MCP bridge has a probe of its own that reads an unexpected error as
# "listening", because it must never tear down a live editor. The tools here
# include a diagnostic that would turn such an error into a false report, so
# they hand the ambiguity to their caller. The expectation below is the
# bridge's column, written down so that the difference stays deliberate.
#
#   exception              | bridge           | probe_tcp
#   -----------------------+------------------+----------
#   ConnectionRefusedError | False            | False
#   socket.timeout         | False            | False
#   TimeoutError           | False            | False
#   other OSError          | True (fail-safe) | None
#   EHOSTUNREACH           | True             | None

BRIDGE_PORT_LISTENING_EXPECTATIONS: dict[str, bool] = {
    "connection_refused": False,
    "socket_timeout": False,
    "builtin_timeout_error": False,
    "other_oserror": True,
    "host_unreachable": True,
}


def _probe_tcp_raising(monkeypatch: pytest.MonkeyPatch, error: BaseException):
    """Run probe_tcp with the connection attempt replaced by a given failure."""

    def _raise(address, timeout):
        del address, timeout
        raise error

    monkeypatch.setattr(uaip_probe.socket, "create_connection", _raise)
    return uaip_probe.probe_tcp("127.0.0.1", 8765)


def test_port_listening_false_on_connection_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A refusal is the unambiguous answer, and both probes read it the same."""
    assert _probe_tcp_raising(monkeypatch, ConnectionRefusedError()) is False
    assert BRIDGE_PORT_LISTENING_EXPECTATIONS["connection_refused"] is False


def test_port_listening_false_on_socket_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A loopback connect timeout means no listener, never a slow listener.

    Some hosts drop the SYN for a closed loopback port instead of refusing it,
    which leaves the timeout as the only available "nothing is listening"
    signal. Reading it as "listening" once made the bridge refuse to launch an
    editor at all.
    """
    assert _probe_tcp_raising(monkeypatch, socket.timeout()) is False
    assert BRIDGE_PORT_LISTENING_EXPECTATIONS["socket_timeout"] is False


def test_port_listening_false_on_builtin_timeout_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TimeoutError is the spelling socket.create_connection raises on 3.10+."""
    assert _probe_tcp_raising(monkeypatch, TimeoutError("timed out")) is False
    assert BRIDGE_PORT_LISTENING_EXPECTATIONS["builtin_timeout_error"] is False


def test_port_listening_none_on_other_oserror_fail_safe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The intentional divergence: unknown stays unknown here.

    Named to match the bridge's test for the same exception, which asserts True
    for the same input. The difference in the middle of the name is the whole
    point of the pair.
    """
    assert _probe_tcp_raising(monkeypatch, OSError("network unreachable")) is None
    assert BRIDGE_PORT_LISTENING_EXPECTATIONS["other_oserror"] is True


def test_port_listening_none_on_host_unreachable_oserror_fail_safe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An errno-carrying OSError that is neither refusal nor timeout."""
    error = OSError(errno.EHOSTUNREACH, "host unreachable")
    assert _probe_tcp_raising(monkeypatch, error) is None
    assert BRIDGE_PORT_LISTENING_EXPECTATIONS["host_unreachable"] is True


# ---------------------------------------------------------------------------
# 5. Credential containment across the script set
# ---------------------------------------------------------------------------

# Reading and sending the credential is concentrated in one module so that the
# claim "only this file can put a credential on the wire" is checkable by
# reading one file. The validation module is exempt too: it defines the
# redaction patterns, so it necessarily contains the header names as literals.
_CREDENTIAL_BEARING_SCRIPTS: frozenset[str] = frozenset(
    {"uaip_paths.py", "uaip_validation.py"}
)

# Header names that carry a credential, in any spelling. Matched case
# insensitively: HTTP header names are case insensitive on the wire, so a
# case-sensitive check alone is bypassed by writing the name in lower case.
_CREDENTIAL_HEADER_NAMES: tuple[str, ...] = (
    "authorization",
    "bearer",
    "proxy-authorization",
)

# Word boundary on the left so that add_unredirected_header( - which is a
# legitimate call elsewhere in the tool set - is not mistaken for add_header(.
_ADD_HEADER_CALL = re.compile(r"(?<![A-Za-z0-9_])add_header\(")

_HEADERS_KEYWORD = re.compile(r"(?<![A-Za-z0-9_])headers\s*=")


def _scanned_scripts() -> list[Path]:
    scripts = [
        path
        for path in sorted(SCRIPTS_DIR.glob("*.py"))
        if path.name not in _CREDENTIAL_BEARING_SCRIPTS
    ]
    assert scripts, "No scripts left to scan; the exemption list has grown too far."
    return scripts


def _balanced_argument(text: str, start: int) -> str:
    """Return the expression beginning at start, up to its own end.

    Stops at the comma that ends the argument or at the bracket that closes the
    call, tracking nesting so that a dictionary literal is returned whole.
    """
    depth = 0
    for index in range(start, len(text)):
        character = text[index]
        if character in "([{":
            depth += 1
        elif character in ")]}":
            if depth == 0:
                return text[start:index]
            depth -= 1
        elif character == "," and depth == 0:
            return text[start:index]
    return text[start:]


def test_only_the_credential_module_names_a_credential_header() -> None:
    """Case-sensitive scan for the header name and the scheme prefix."""
    findings: list[str] = []
    for script in _scanned_scripts():
        text = _read_text(script)
        for literal in ("Authorization", "Bearer "):
            index = text.find(literal)
            if index != -1:
                line = text.count("\n", 0, index) + 1
                findings.append(f"{script.name}:{line}: {literal!r}")

    assert not findings, (
        "A script outside the credential module names a credential header:\n"
        + "\n".join(findings)
        + "\nSending a credential is concentrated in "
        + ", ".join(sorted(_CREDENTIAL_BEARING_SCRIPTS))
        + " so that the containment can be verified by reading one file."
    )


def test_credential_header_names_are_absent_in_every_spelling() -> None:
    """The same scan, case insensitively, so lower case is not a way around it.

    A literal check for the capitalised spelling is defeated by writing
    add_header("authorization", ...) instead, and HTTP would treat the two
    identically.
    """
    findings: list[str] = []
    for script in _scanned_scripts():
        text = _read_text(script)
        lowered = text.lower()
        for name in _CREDENTIAL_HEADER_NAMES:
            index = lowered.find(name)
            if index != -1:
                line = text.count("\n", 0, index) + 1
                findings.append(f"{script.name}:{line}: {text[index:index + len(name)]!r}")

    assert not findings, (
        "A script outside the credential module names a credential header:\n"
        + "\n".join(findings)
    )


def test_no_script_outside_the_credential_module_calls_add_header() -> None:
    """The call form that would set a header by an arbitrary name.

    Setting a header is not wrong in itself - the probe sets a content type -
    but it is set through the request constructor there, in one place, with a
    literal name. Reaching for add_header() outside the credential module is
    the shape a credential would arrive in.
    """
    findings: list[str] = []
    for script in _scanned_scripts():
        text = _read_text(script)
        for match in _ADD_HEADER_CALL.finditer(text):
            line = text.count("\n", 0, match.start()) + 1
            findings.append(f"{script.name}:{line}")

    assert not findings, (
        "add_header() is called outside the credential module at:\n"
        + "\n".join(findings)
    )


def test_add_header_pattern_ignores_add_unredirected_header() -> None:
    """A test of the pattern above.

    add_unredirected_header( contains add_header( as a substring, and it is
    called legitimately in this tool set. A substring check would flag it, and
    the obvious repair - exempting the file that calls it - would switch the
    containment check off for that whole file.
    """
    assert _ADD_HEADER_CALL.search('request.add_header("Content-Type", value)')
    assert not _ADD_HEADER_CALL.search(
        'request.add_unredirected_header("Content-Type", value)'
    )


def test_header_mappings_carry_no_credential_name() -> None:
    """Where a header mapping is passed, it must not name a credential.

    Passing headers= is legitimate - the probe has to declare a content type,
    and the endpoint returns 415 without it - so the argument is inspected
    rather than the keyword being banned outright.
    """
    findings: list[str] = []
    for script in _scanned_scripts():
        text = _read_text(script)
        for match in _HEADERS_KEYWORD.finditer(text):
            argument = _balanced_argument(text, match.end()).lower()
            for name in _CREDENTIAL_HEADER_NAMES:
                if name in argument:
                    line = text.count("\n", 0, match.start()) + 1
                    findings.append(f"{script.name}:{line}: {name!r}")

    assert not findings, (
        "A header mapping outside the credential module names a credential:\n"
        + "\n".join(findings)
    )


# ---------------------------------------------------------------------------
# 6. Skill documents: forbidden text and allowed-tools
# ---------------------------------------------------------------------------

# Each of these, found in a skill document, is either a credential about to be
# shown to an agent (and from there to a transcript), a path that only exists
# on the author's machine, or a shell construct Claude Code will not
# pre-approve. The skills shipped all of them at one point.
FORBIDDEN_SKILL_TEXT: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("$(", re.compile(r"\$\(")),
    ("curl", re.compile(r"(?<![A-Za-z0-9_-])curl(?![A-Za-z0-9_])", re.IGNORECASE)),
    ("Authorization", re.compile(r"authorization", re.IGNORECASE)),
    ("Bearer", re.compile(r"bearer", re.IGNORECASE)),
    ("local-marketplace", re.compile(r"local-marketplace", re.IGNORECASE)),
    ("~/.claude", re.compile(re.escape("~/.claude"))),
    ("$HOME/.claude", re.compile(re.escape("$HOME/.claude"))),
    ("$USERPROFILE", re.compile(re.escape("$USERPROFILE"), re.IGNORECASE)),
    ("%USERPROFILE%", re.compile(re.escape("%USERPROFILE%"), re.IGNORECASE)),
    ("mcp__uaip-", re.compile(re.escape("mcp__uaip-"))),
)


def _forbidden_text_findings(path: Path, text: str) -> list[str]:
    findings: list[str] = []
    for label, pattern in FORBIDDEN_SKILL_TEXT:
        for match in pattern.finditer(text):
            line = text.count("\n", 0, match.start()) + 1
            findings.append(f"{path}:{line}: {label!r}")
    return findings


def _forbidden_text_labels_present(text: str) -> set[str]:
    """Which FORBIDDEN_SKILL_TEXT labels match a piece of text, by label only.

    Used by the per-pattern control test below to confirm a sample exercises
    exactly the one pattern it is meant to - not that pattern plus another one
    riding along in the same string, which is how a sample can look like it
    tests two shapes while actually only proving that one of the two still
    fires.
    """
    return {label for label, pattern in FORBIDDEN_SKILL_TEXT if pattern.search(text)}


def test_skill_documents_carry_no_forbidden_text() -> None:
    files = _skill_files()
    assert files, f"No skill document found under {SKILLS_DIR}."

    findings: list[str] = []
    for skill_file in files:
        findings.extend(_forbidden_text_findings(skill_file, _read_text(skill_file)))

    assert not findings, (
        f"Scanned {len(files)} skill file(s); found forbidden text:\n" + "\n".join(findings)
    )


@pytest.mark.parametrize(
    ("sample", "expected_label"),
    [
        ('TOKEN="$(cat Saved/UAIP/EditorHttpAuthToken.txt)"', "$("),
        ("curl -s http://127.0.0.1:8765/uaip/health", "curl"),
        ("Authorization: token-value-goes-here", "Authorization"),
        ("sends a Bearer token in the request header", "Bearer"),
        ("install it into the local-marketplace directory", "local-marketplace"),
        ("copy it to ~/.claude/skills/uaip", "~/.claude"),
        ("$HOME/.claude/skills", "$HOME/.claude"),
        ("%USERPROFILE%\\ClaudePlugins", "%USERPROFILE%"),
        ("$USERPROFILE/ClaudePlugins", "$USERPROFILE"),
        ("call mcp__uaip-UAIPPlugin__uaip_execute", "mcp__uaip-"),
    ],
)
def test_forbidden_skill_text_patterns_catch_each_shape(
    sample: str, expected_label: str
) -> None:
    """The control for the scan above: each pattern is caught by a sample of its own.

    'Authorization: Bearer 0123' and '~/.claude/local-marketplace/...' used to
    each stand in for two patterns at once - the Authorization sample also
    contained the word 'Bearer', and the ~/.claude sample also contained
    'local-marketplace' - so either half of a pair could stop matching without
    this test noticing, as long as the other half still fired on the same
    line. Every sample below now contains exactly one forbidden shape, and the
    assertion checks that it is the expected one and not some other pattern
    catching it by coincidence.
    """
    labels = _forbidden_text_labels_present(sample)
    assert labels == {expected_label}, (
        f"{sample!r} was expected to exercise only {expected_label!r}, but "
        f"matched {sorted(labels)}"
    )


def test_forbidden_skill_text_patterns_leave_the_plugin_root_variable_alone() -> None:
    """`${CLAUDE_PLUGIN_ROOT}` is how every skill must call a script; it is not `$(`."""
    sample = 'python "${CLAUDE_PLUGIN_ROOT}/scripts/exec.py" "UAIP.Core.HealthCheck"'
    assert not _forbidden_text_findings(Path("sample.md"), sample)


# The only folders a skill may pre-approve file access to, each for one tool:
# saved responses and artifacts are read from temp, and request files are
# written to Requests (Claude Code applies path rules to Edit, not to Write).
# Spelled from exec.py's own constants so a rename there moves both together.
_ALLOWED_READ_PATTERNS = frozenset(
    {f"{uaip_paths.UAIP_DIR_RELATIVE}/{exec_module.TEMP_DIRECTORY_NAME}/**"}
)
_ALLOWED_EDIT_PATTERNS = frozenset(
    {f"{uaip_paths.UAIP_DIR_RELATIVE}/{exec_module.REQUESTS_DIRECTORY_NAME}/**"}
)

# Tools this contract knows how to bound. Anything else in allowed-tools would
# be pre-approved without any rule here saying how far.
_BOUNDED_TOOLS = frozenset({"Bash", "Read", "Edit", "Skill"})

_TOOL_ENTRY = re.compile(r"^(?P<tool>[A-Za-z]+)(?:\((?P<spec>.*)\))?$")
_BASH_ENTRY_SPEC = re.compile(r'^python "\$\{CLAUDE_PLUGIN_ROOT\}/scripts/(?P<script>\w+\.py)":\*$')
_BODY_SCRIPT_CALL = re.compile(r'python\s+"\$\{CLAUDE_PLUGIN_ROOT\}/scripts/(\w+\.py)"')
_SKILL_ENTRY_SPEC = re.compile(r"^uaip:[\w-]+$")
_BODY_SKILL_CALL = re.compile(r"\bSkill\((uaip:[\w-]+)\)")
_LIST_ITEM = re.compile(r"^\s+-\s+(?P<value>.*?)\s*$")


def _split_frontmatter(text: str) -> tuple[list[str], str] | None:
    """(frontmatter lines, body) or None when the document has no frontmatter."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            return lines[1:index], "\n".join(lines[index + 1 :])
    return None


def _allowed_tools_entries(frontmatter: list[str]) -> tuple[list[str], str | None]:
    """(entries, error). A missing key is an empty list, not an error."""
    for index, line in enumerate(frontmatter):
        if not line.startswith("allowed-tools:"):
            continue
        inline = line[len("allowed-tools:") :].strip()
        if inline:
            return [], (
                "allowed-tools is written inline; use a YAML list (entries contain "
                "spaces, and an inline value is split on them)"
            )
        entries: list[str] = []
        for item in frontmatter[index + 1 :]:
            match = _LIST_ITEM.match(item)
            if match is None:
                break
            value = match.group("value")
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
                value = value[1:-1]
            entries.append(value)
        return entries, None
    return [], None


def allowed_tools_problems(path: Path, text: str, available_skills: set[str]) -> list[str]:
    """Everything wrong with one skill's allowed-tools, against its own body."""
    split = _split_frontmatter(text)
    if split is None:
        return [f"{path}: no frontmatter"]
    frontmatter, body = split
    entries, error = _allowed_tools_entries(frontmatter)
    if error is not None:
        return [f"{path}: {error}"]

    problems: list[str] = []
    approved_scripts: set[str] = set()
    approved_skills: set[str] = set()
    for entry in entries:
        match = _TOOL_ENTRY.match(entry)
        if match is None:
            problems.append(f"{path}: cannot read allowed-tools entry {entry!r}")
            continue
        tool, spec = match.group("tool"), match.group("spec")
        if spec is None or spec.strip() in ("", "*", "**"):
            problems.append(f"{path}: {entry!r} pre-approves {tool} without any restriction")
            continue
        if tool not in _BOUNDED_TOOLS:
            problems.append(
                f"{path}: {entry!r} pre-approves a tool this contract does not bound "
                f"(bounded: {sorted(_BOUNDED_TOOLS)})"
            )
            continue
        if tool == "Bash":
            bash = _BASH_ENTRY_SPEC.match(spec)
            if bash is None:
                problems.append(
                    f"{path}: {entry!r} is not the form "
                    '`Bash(python "${CLAUDE_PLUGIN_ROOT}/scripts/<script>.py":*)`'
                )
                continue
            approved_scripts.add(bash.group("script"))
        elif tool == "Read":
            if spec not in _ALLOWED_READ_PATTERNS:
                problems.append(
                    f"{path}: {entry!r} reaches outside {sorted(_ALLOWED_READ_PATTERNS)}"
                )
        elif tool == "Edit":
            if spec not in _ALLOWED_EDIT_PATTERNS:
                problems.append(
                    f"{path}: {entry!r} reaches outside {sorted(_ALLOWED_EDIT_PATTERNS)}"
                )
        elif tool == "Skill":
            if not _SKILL_ENTRY_SPEC.match(spec):
                problems.append(f"{path}: {entry!r} does not name one uaip skill")
                continue
            approved_skills.add(spec)

    called_scripts = set(_BODY_SCRIPT_CALL.findall(body))
    if approved_scripts != called_scripts:
        problems.append(
            f"{path}: allowed-tools pre-approves scripts {sorted(approved_scripts)} but "
            f"the body runs {sorted(called_scripts)}"
        )
    for script in sorted(approved_scripts - {p.name for p in SCRIPTS_DIR.glob("*.py")}):
        problems.append(f"{path}: pre-approved script {script} does not exist")

    delegated_skills = set(_BODY_SKILL_CALL.findall(body))
    if approved_skills != delegated_skills:
        problems.append(
            f"{path}: allowed-tools pre-approves skills {sorted(approved_skills)} but "
            f"the body delegates to {sorted(delegated_skills)}"
        )
    for skill in sorted(approved_skills):
        if skill.split(":", 1)[1] not in available_skills:
            problems.append(f"{path}: pre-approved skill {skill} does not exist")

    return problems


def _available_skill_names() -> set[str]:
    return {path.parent.name for path in SKILLS_DIR.glob("*/SKILL.md")}


def test_allowed_tools_pre_approve_exactly_what_each_skill_runs() -> None:
    documents = sorted(SKILLS_DIR.glob("*/SKILL.md"))
    assert documents, f"No SKILL.md found under {SKILLS_DIR}."
    available = _available_skill_names()

    problems: list[str] = []
    for document in documents:
        problems.extend(allowed_tools_problems(document, _read_text(document), available))

    assert not problems, (
        f"Checked {len(documents)} skill(s); allowed-tools disagrees with the body:\n"
        + "\n".join(problems)
    )


_SYNTHETIC_SKILL = """\
---
description: synthetic
allowed-tools:
  - Bash(python "${CLAUDE_PLUGIN_ROOT}/scripts/exec.py":*)
  - Read(Saved/UAIP/temp/**)
  - Edit(Saved/UAIP/Requests/**)
  - Skill(uaip:launch)
---
Call `Skill(uaip:launch)`, then:

```bash
python "${CLAUDE_PLUGIN_ROOT}/scripts/exec.py" "UAIP.Core.HealthCheck"
```
"""


@pytest.mark.parametrize(
    ("old", "new", "expected_fragment"),
    [
        (None, None, None),
        (
            'Bash(python "${CLAUDE_PLUGIN_ROOT}/scripts/exec.py":*)',
            "Bash",
            "without any restriction",
        ),
        (
            'Bash(python "${CLAUDE_PLUGIN_ROOT}/scripts/exec.py":*)',
            "Bash(*)",
            "without any restriction",
        ),
        ("Read(Saved/UAIP/temp/**)", "Read", "without any restriction"),
        ("Edit(Saved/UAIP/Requests/**)", "Write", "without any restriction"),
        ("Skill(uaip:launch)\n---", "Skill\n---", "without any restriction"),
        ("Read(Saved/UAIP/temp/**)", "Read(Saved/**)", "reaches outside"),
        ("Edit(Saved/UAIP/Requests/**)", "Edit(**/*.py)", "reaches outside"),
        ("Edit(Saved/UAIP/Requests/**)", "WebFetch(domain:example.com)", "does not bound"),
        ('scripts/exec.py" "UAIP', 'scripts/diag.py" "UAIP', "the body runs"),
        ("Call `Skill(uaip:launch)`", "Call it", "the body delegates"),
        ("Skill(uaip:launch)\n---", "Skill(uaip:launch)\n  - Skill(uaip:nowhere)\n---", "does not exist"),
    ],
)
def test_allowed_tools_problems_decides_each_case(
    old: str | None, new: str | None, expected_fragment: str | None
) -> None:
    """The controls for the allowed-tools check: each broken shape is caught."""
    text = _SYNTHETIC_SKILL if old is None else _SYNTHETIC_SKILL.replace(old, new, 1)
    problems = allowed_tools_problems(Path("synthetic/SKILL.md"), text, {"launch"})
    if expected_fragment is None:
        assert problems == []
    else:
        assert any(expected_fragment in problem for problem in problems), problems


# ---------------------------------------------------------------------------
# 7. Python 3.10 syntax
# ---------------------------------------------------------------------------

_SHIPPED_PYTHON_DIRECTORIES = ("src", "plugins", "codex")

# Caches, installed packages and git's own data.
_WALK_SKIP_DIRECTORIES = frozenset({".git", "__pycache__", ".venv", "venv", ".pytest_cache", "node_modules"})

_OLDEST_SUPPORTED_PYTHON = (3, 10)


def _walk_files(root: Path) -> list[Path]:
    found: list[Path] = []
    for directory, subdirectories, files in os.walk(root):
        subdirectories[:] = [name for name in subdirectories if name not in _WALK_SKIP_DIRECTORIES]
        found.extend(Path(directory) / name for name in files)
    return sorted(found)


def test_every_shipped_python_file_parses_as_python_3_10() -> None:
    """Syntax only: ast.parse(feature_version=(3, 10)) on every shipped .py file.

    This catches grammar the oldest supported interpreter rejects - `except*`,
    `type` aliases, type parameter lists and the like. It does not catch a
    standard library function or argument that only exists in a newer version
    (the parser never looks at what a name refers to), and on Python 3.12+ it
    does not catch PEP 701 f-strings (quotes reused inside a replacement field),
    because feature_version does not model the old f-string tokenizer. Running
    the suite on a 3.10 interpreter is the only complete check.
    """
    files = [
        path
        for directory in _SHIPPED_PYTHON_DIRECTORIES
        for path in _walk_files(REPOSITORY_ROOT / directory)
        if path.suffix == ".py"
    ]
    assert files, "No shipped Python file found."

    failures: list[str] = []
    for path in files:
        try:
            ast.parse(
                path.read_text(encoding="utf-8"),
                filename=str(path),
                feature_version=_OLDEST_SUPPORTED_PYTHON,
            )
        except SyntaxError as error:
            failures.append(f"{path}:{error.lineno}: {error.msg}")

    assert not failures, (
        f"Parsed {len(files)} shipped Python file(s); "
        f"{len(failures)} use syntax newer than Python 3.10:\n" + "\n".join(failures)
    )


@pytest.mark.parametrize(
    "source",
    [
        "try:\n    pass\nexcept* ValueError:\n    pass\n",
        "type Alias = int\n",
        "def generic[T](value: T) -> T:\n    return value\n",
    ],
)
def test_python_3_10_parse_rejects_newer_syntax(source: str) -> None:
    """The control: the parse above really is bounded to 3.10."""
    with pytest.raises(SyntaxError):
        ast.parse(source, feature_version=_OLDEST_SUPPORTED_PYTHON)


# ---------------------------------------------------------------------------
# 8. License
# ---------------------------------------------------------------------------

# Assembled at run time so that this file, which is itself scanned, does not
# contain the phrase it forbids.
_PROPRIETARY_NOTICE = re.compile(r"\s+".join(("All", "Rights", "Reserved")), re.IGNORECASE)

_MIT_LICENSE_TITLE = "MIT License"
_MIT_LICENSE_GRANT = "Permission is hereby granted, free of charge"


def _proprietary_notice_findings(paths: list[Path]) -> tuple[int, list[str]]:
    """(number of text files scanned, places where the retired notice appears)."""
    scanned = 0
    findings: list[str] = []
    for path in paths:
        data = path.read_bytes()
        if b"\x00" in data:
            continue
        scanned += 1
        text = data.decode("utf-8", errors="replace")
        for match in _PROPRIETARY_NOTICE.finditer(text):
            line = text.count("\n", 0, match.start()) + 1
            findings.append(f"{path}:{line}")
    return scanned, findings


def test_no_file_claims_all_rights_reserved() -> None:
    """Everything here is MIT, tests included; a leftover notice contradicts it."""
    scanned, findings = _proprietary_notice_findings(_walk_files(REPOSITORY_ROOT))

    assert scanned, "No text file was scanned."
    assert not findings, (
        f"Scanned {scanned} text file(s); found a proprietary rights notice in:\n"
        + "\n".join(findings)
    )


def test_proprietary_notice_findings_detects_a_planted_notice(tmp_path: Path) -> None:
    """The control for the check above: a planted notice is actually caught."""
    notice = " ".join(("All", "Rights", "Reserved"))
    fixture = tmp_path / "LEGACY_HEADER.txt"
    fixture.write_text(f"Copyright 2026 Naotsun. {notice}.\n", encoding="utf-8")

    scanned, findings = _proprietary_notice_findings([fixture])

    assert scanned == 1
    assert findings, "Planted proprietary notice was not detected."


@pytest.mark.parametrize("relative_path", ["LICENSE", "paseo/LICENSE"])
def test_license_files_carry_the_mit_text(relative_path: str) -> None:
    text = _read_text(REPOSITORY_ROOT / relative_path)
    first_line = next((line.strip() for line in text.splitlines() if line.strip()), "")
    assert first_line == _MIT_LICENSE_TITLE
    assert _MIT_LICENSE_GRANT in text


# ---------------------------------------------------------------------------
# 9. Minimum UAIP version
# ---------------------------------------------------------------------------

# Each manifest's uaipMinVersion is the single source of truth. The documents
# people install from have to say the same thing, in these words:
#   English: "UAIP <X.Y.Z> or later"      Japanese: "UAIP <X.Y.Z> 以降"
_MIN_VERSION_PHRASE = {
    "en": re.compile(r"\bUAIP (\d+\.\d+\.\d+) or later\b"),
    "ja": re.compile(r"\bUAIP (\d+\.\d+\.\d+) 以降"),
}
_SEMVER = re.compile(r"^\d+\.\d+\.\d+$")


def _min_version(manifest_path: str) -> str:
    value = json.loads(_read_text(REPOSITORY_ROOT / manifest_path)).get("uaipMinVersion")
    assert isinstance(value, str) and _SEMVER.match(value), (
        f"{manifest_path} has no X.Y.Z uaipMinVersion (found {value!r})."
    )
    return value


def _stated_versions(text: str, language: str) -> list[str]:
    return _MIN_VERSION_PHRASE[language].findall(text)


def test_min_version_phrases_are_read_as_intended() -> None:
    """The control for the version check below."""
    assert _stated_versions("Requires UAIP 1.2.0 or later.", "en") == ["1.2.0"]
    assert _stated_versions("UAIP 1.2.0 以降が必要です。", "ja") == ["1.2.0"]
    assert _stated_versions("UAIP 1.2 or later", "en") == []


@pytest.mark.parametrize(
    ("manifest_path", "document_path", "language"),
    [
        ("plugins/uaip/.claude-plugin/plugin.json", "plugins/uaip/README.md", "en"),
        ("plugins/uaip/.claude-plugin/plugin.json", "docs/en/claude-code-plugin.md", "en"),
        ("plugins/uaip/.claude-plugin/plugin.json", "docs/ja/claude-code-plugin.md", "ja"),
        ("plugins/uaip/.claude-plugin/plugin.json", "docs/en/codex-plugin.md", "en"),
        ("plugins/uaip/.claude-plugin/plugin.json", "docs/ja/codex-plugin.md", "ja"),
        ("paseo/package.json", "docs/en/paseo-plugin.md", "en"),
        ("paseo/package.json", "docs/ja/paseo-plugin.md", "ja"),
    ],
)
def test_documentation_states_the_manifest_min_version(
    manifest_path: str, document_path: str, language: str
) -> None:
    expected = _min_version(manifest_path)
    stated = _stated_versions(_read_text(REPOSITORY_ROOT / document_path), language)
    # The first one is the current requirement; a version table further down may
    # go on listing what older releases needed.
    assert stated[:1] == [expected], (
        f"{document_path} states {stated[:1] or 'no minimum version'}, "
        f"{manifest_path} requires {expected}."
    )
