# Copyright 2026 Naotsun. Licensed under the MIT License.

"""
Launch the UE editor with the UAIP HTTP transport enabled and wait until it answers.

The engine and the project are discovered from the single ``*.uproject`` file in
the current directory. The editor is always started with the full HTTP transport,
which is why nothing in this script has a transport mode to decide: the mode is
this script's own output, not an input.

Two properties of this file are worth stating up front, because both were once
the opposite and both produced silent failures:

  1. It never reads a credential and never sends one. Readiness - both for a
     freshly launched editor and for deciding whether one is already running
     on the target port (Architecture Section 6.5) - is decided by
     ``uaip_paths.verify_instance_proof()``, which confirms the answering
     process holds this project's own instance secret without ever attaching
     a credential to the request it sends.
  2. It never takes the path of the process it spawns from an argument. The
     monitor script is resolved next to this file, so a caller cannot point the
     spawn at an arbitrary program.

The port to launch on and wait for is resolved once per run by
``uaip_launch_record.resolve_port()``: an explicit ``--port``, else the port
recorded by the last successful launch, else the well-known default. A
successful launch records its own port (and whether ``--enable-scenario`` was
given) purely as a convenience default for later tool invocations - never as a
safety decision; see that module's docstring.

When ``--port`` was not given and the resolved port differs from
``uaip_paths.DEFAULT_EDITOR_PORT``, this script also checks the default port
for this project's own editor (full-HTTP or MCP-only) before launching. A
stale launch record pointing at a port nothing is listening on must not hide
a second, already-running instance of this same project sitting on the
well-known default - see ``_resolve_default_port_conflict()``.

Do NOT run this script before starting a session that uses the UAIP MCP bridge.
The UAIP MCP bridge (Python version) starts, watches and restarts its own editor
process; a second editor started from here competes with it for the same port.
"""

from __future__ import annotations

import argparse
import os
import re
import string
import subprocess
import sys
import time
from enum import Enum, auto
from pathlib import Path
from typing import NamedTuple

import uaip_launch_record
import uaip_paths
import uaip_probe
import uaip_project_root
import uaip_validation

# The editor is launched on this machine. The host is a constant rather than an
# option: this script is the process that decides it, so accepting it as input
# would only create a way for the value that is launched and the value that is
# polled to disagree. The port is not a constant - see resolve_port() in
# uaip_launch_record and _resolve_existing_instance() below - because an
# explicit --port or a recorded prior launch can move it off the default. It
# is the literal IPv4 loopback address rather than "localhost", for the same
# reason exec.py's EXEC_HOST is: on this OS "localhost" tries the IPv6
# loopback (::1) first, the editor only ever binds the IPv4 address, and every
# poll would otherwise pay Windows's refused-connection retry before falling
# back to the address that actually answers.
EDITOR_HOST = "127.0.0.1"

POLL_INTERVAL_SECONDS = 3
POLL_TIMEOUT_SECONDS = 150

# How long to wait before repeating the initial verification when the port
# accepts a TCP connection but did not answer the instance-proof route
# correctly. Long enough for a same-project editor that is still finishing its
# own start-up to finish registering its HTTP routes; short enough not to be
# felt when nothing is actually there and the wait turns out to be wasted.
# This is the judgement order's only retry (Architecture Section 6.5, step 2).
EXISTING_INSTANCE_RETRY_DELAY_SECONDS = 3.0

# Invariant: flags in EDITOR_FLAGS, PORT_FLAG_PREFIX and SCENARIO_FLAG must not
# contain spaces, quotes, or shell metacharacters. They are used as
# subprocess.Popen args, and the same list is joined into the "Command:" line
# printed below - a flag that needed quoting would make that line lie about
# what was actually started.
EDITOR_FLAGS = ["-uaip-http-enable", "-Unattended"]

# Appended with the resolved port when it differs from
# uaip_paths.DEFAULT_EDITOR_PORT; omitted otherwise so a default-port launch
# starts the editor with exactly the same argv it always has (Architecture
# Section 6.5). Mirrors HTTPConstants.h FlagPort.
PORT_FLAG_PREFIX = "-uaip-http-port="

# Appended only with --enable-scenario. Mirrors UAIPScenarioModule.cpp's
# "uaip-enable-scenario" bare-flag check; the safety opt-in it gates stays off
# unless this script's own caller asked for it.
SCENARIO_FLAG = "-uaip-enable-scenario"

EDITOR_EXECUTABLE_NAME = "UnrealEditor.exe"

# Layout of a real engine installation, relative to its root directory.
EDITOR_BINARY_RELATIVE = Path("Engine") / "Binaries" / "Win64" / EDITOR_EXECUTABLE_NAME
BUILD_VERSION_RELATIVE = Path("Engine") / "Build" / "Build.version"

# The three directories that must sit directly above the executable, lower-cased
# for comparison because Windows paths preserve case without honouring it.
EXPECTED_BINARY_DIRECTORIES = ("engine", "binaries", "win64")

BUILD_VERSION_KEY_MAJOR = "MajorVersion"
BUILD_VERSION_KEY_MINOR = "MinorVersion"

UPROJECT_KEY_ENGINE_ASSOCIATION = "EngineAssociation"

# Registry locations consulted while resolving the engine.
INSTALLED_ENGINE_KEY = r"SOFTWARE\EpicGames\Unreal Engine"
INSTALLED_ENGINE_VALUE = "InstalledDirectory"
SOURCE_BUILD_KEY = r"SOFTWARE\Epic Games\Unreal Engine\Builds"
PROGRAM_FILES_KEY = r"SOFTWARE\Microsoft\Windows\CurrentVersion"
PROGRAM_FILES_VALUE = "ProgramFilesDir"

# Directory layout the launcher uses for an installed engine, e.g.
# "<root>/Epic Games/UE_5.8".
LAUNCHER_DIRECTORY = "Epic Games"
LAUNCHER_VERSION_PREFIX = "UE_"

# GetDriveTypeW's answer for a non-removable local disk.
DRIVE_FIXED = 3

# Resolved next to this file, never from an argument. An option that named the
# script would be an arbitrary-code-execution path: the value is handed to the
# interpreter and started detached, so nothing downstream ever sees what ran.
WATCHDOG_SCRIPT_FILENAME = "uaip_watchdog.py"

# Derived from the probe module's own vocabulary so that a rename on that side
# cannot leave this script passing a value the monitor no longer accepts. This
# script only ever starts a full-HTTP editor, so the mode is known here.
WATCHDOG_MODE = uaip_probe.ProbeMode.FULL_HTTP.value

# Long enough for the monitor to fail its argument parsing, open its log, or
# stand down against an existing instance - all of which happen immediately -
# and short enough not to be felt at the end of a launch that already took
# tens of seconds.
WATCHDOG_LIVENESS_DELAY_SECONDS = 1.0

# The spawn log holds the monitor's own standard error, which is the only place
# a start-up failure can be read from once the process is detached. It is
# rotated rather than truncated so that the previous generation's last words
# survive one more start.
SPAWN_LOG_MAX_BYTES = 1024 * 1024
SPAWN_LOG_ROTATED_SUFFIX = ".1"

# Exit statuses. Argument and validation errors use
# uaip_validation.EXIT_INVALID_ARGUMENTS (2) via _fail(), which is the same code
# every other tool in this set answers with.
EXIT_READY = 0
EXIT_LAUNCH_FAILED = 1

# Version notation, e.g. "5.8". The '.' inside the character class is a literal,
# so this pattern accepts ".." as well - which is why _classify_engine_association
# checks for traversal separately instead of relying on the pattern alone.
ENGINE_VERSION_PATTERN = re.compile(r"^[0-9A-Za-z._-]+$")

# Source-build identifier, e.g. "{0A1B2C3D-...}". Used only as the name of a
# registry value; it is never put into a path.
SOURCE_BUILD_PATTERN = re.compile(r"^\{[0-9A-Fa-f-]{36}\}$")

_ASCII_DIGITS_PATTERN = re.compile(r"^[0-9]+$")


class AssociationKind(Enum):
    """Which of the two accepted engine-association forms was supplied.

    An absolute path is deliberately not a third member: the resolution below
    has never supported one, and accepting the form here would only move the
    failure further away from the input that caused it.
    """

    VERSION = auto()
    SOURCE_BUILD = auto()


class WatchdogArgv(NamedTuple):
    """The command line for the monitor process, kept in three separate parts.

    Flattening this into one list would make every assertion about it
    position-dependent ("argv[4] is the host"), so adding an interpreter flag
    later would silently move every index a test relies on. Keeping the
    interpreter flags, the script path and the script's own arguments apart lets
    each part be checked for what it is.
    """

    interpreter_argv: list[str]
    script_path: str
    script_argv: list[str]


def _fail(message: str) -> None:
    """Print a one-line reason and terminate with the argument-error status.

    Mirrors uaip_validation._fail (same prefix, same status) so that every way
    of rejecting this script's input looks identical from the outside. Not
    imported from there because that name is private to that module.
    """
    print(f"ERROR: {message}", file=sys.stderr)
    raise SystemExit(uaip_validation.EXIT_INVALID_ARGUMENTS)


# ---------------------------------------------------------------------------
# Project and engine discovery
# ---------------------------------------------------------------------------

def find_uproject(project_root: str) -> str:
    """Return the single .uproject in `project_root`, as a forward-slash path.

    Exactly one is required - zero or two-or-more both terminate with status
    2 - matching exec.py's own resolve_project_root() (Architecture Section
    6.4) via the shared search in uaip_project_root.find_single_uproject().
    Two or more is refused rather than resolved by picking one, because
    picking would make the project this tool acts on (and the engine
    association it reads next) depend on directory listing order.
    """
    resolution = uaip_project_root.find_single_uproject(Path(project_root))

    if not resolution.matches:
        _fail(
            f"No .uproject file was found in {project_root}. Run this tool from "
            "the project root."
        )

    if not resolution.ok:
        names = ", ".join(path.name for path in resolution.matches)
        _fail(
            f"{len(resolution.matches)} .uproject files were found in "
            f"{project_root} ({names}); the project folder must hold exactly "
            "one."
        )

    return str(resolution.uproject_path).replace("\\", "/")


def read_engine_association(uproject_path: str) -> str:
    """Read EngineAssociation out of the .uproject descriptor.

    The descriptor is repository content, so it is read through the bounded
    loader rather than with a plain read: an unreadable, oversized or malformed
    file terminates with status 2 before any of its content is used.
    """
    data = uaip_validation.load_json_bounded(Path(uproject_path))
    version = data.get(UPROJECT_KEY_ENGINE_ASSOCIATION)
    if not isinstance(version, str) or not version:
        _fail(
            f"{UPROJECT_KEY_ENGINE_ASSOCIATION} is missing or empty in "
            f"{uproject_path}."
        )

    return version


def classify_engine_association(version: str) -> AssociationKind:
    """Decide which accepted form `version` is, terminating on anything else.

    This runs before any search, because the version notation is interpolated
    into directory names further down and the descriptor it comes from is
    content the tool does not control. Two rules, and both are needed:

      1. The character allowlist. It keeps path separators, drive letters and
         everything else that could steer a path out of the value.
      2. An explicit traversal check. The '.' in the allowlist is a literal
         inside a character class, so "..", "..." and "a..b" all satisfy the
         pattern. A pattern-only check would let the value climb out of the
         directory it is interpolated into.

    A source-build identifier skips the second rule because it never reaches a
    path: it is used as the name of a registry value and nowhere else.
    """
    if SOURCE_BUILD_PATTERN.match(version):
        return AssociationKind.SOURCE_BUILD

    if (
        ENGINE_VERSION_PATTERN.match(version)
        and version not in (".", "..")
        and ".." not in version
    ):
        return AssociationKind.VERSION

    _fail(
        f"{UPROJECT_KEY_ENGINE_ASSOCIATION} {version!r} is not in a form this "
        "tool accepts. Use either a version notation made of letters, digits, "
        "'.', '_' and '-' (for example \"5.8\"), or a source-build identifier "
        "in braces (for example \"{0A1B2C3D-4E5F-6071-8293-A4B5C6D7E8F9}\"). "
        "An absolute engine path is not supported."
    )
    raise SystemExit(uaip_validation.EXIT_INVALID_ARGUMENTS)  # Unreachable.


def _import_winreg():
    """Return the winreg module, or None when this is not Windows."""
    try:
        import winreg
    except ImportError:
        return None

    return winreg


def _read_registry_string(winreg, hive, key_path: str, value_name: str) -> str | None:
    """Read one REG_SZ value, returning None for anything else.

    A value of any other type is discarded rather than converted. REG_EXPAND_SZ
    in particular would have to be expanded through the environment to be
    usable, and expanding it here would hand the choice of directory back to
    whoever set the environment - which is the exact input this resolution takes
    care not to trust.
    """
    try:
        with winreg.OpenKey(hive, key_path) as key:
            value, value_type = winreg.QueryValueEx(key, value_name)
    except OSError:
        return None

    if value_type != winreg.REG_SZ or not isinstance(value, str) or not value:
        return None

    return value


def _fixed_drives() -> list[str]:
    """Return the fixed local drives worth scanning, as 'X:' roots.

    Only DRIVE_FIXED is included: a scan that walked network shares and removable
    media would take an unbounded amount of time and would look for an engine in
    places nobody installs one. The system drive is left out because the
    directory an installed engine would occupy there is already covered by the
    Program Files candidate.
    """
    try:
        import ctypes
    except ImportError:
        return []

    if not hasattr(ctypes, "windll"):
        return []

    get_drive_type = ctypes.windll.kernel32.GetDriveTypeW
    get_drive_type.argtypes = [ctypes.c_wchar_p]
    get_drive_type.restype = ctypes.c_uint

    system_drive = (os.environ.get("SystemDrive") or "C:").rstrip("\\/").upper()

    drives = []
    for letter in string.ascii_uppercase:
        root = f"{letter}:"
        if root == system_drive:
            continue
        if get_drive_type(f"{root}\\") == DRIVE_FIXED:
            drives.append(root)

    return drives


def _candidate_executables(
    version: str, kind: AssociationKind, allow_drive_scan: bool, searched: list[str]
):
    """Yield the executable paths to try, in order, describing each source.

    Order is registry (machine, then user), then the Program Files directory,
    then - only when the caller opted in - the fixed drives. It goes from the
    most authoritative source to the least: the registry entry is written by the
    installer for the exact version that was installed, while a directory-name
    match further down only says that something is called UE_<version>.

    Every source appends its own description to `searched` as it is consulted,
    so the failure message can list what was actually looked at rather than a
    hard-coded list that drifts from the code.
    """
    winreg = _import_winreg()
    if winreg is None:
        searched.append("the Windows registry (not available on this platform)")
    else:
        hives = (
            ("HKLM", winreg.HKEY_LOCAL_MACHINE),
            ("HKCU", winreg.HKEY_CURRENT_USER),
        )
        for hive_name, hive in hives:
            if kind is AssociationKind.SOURCE_BUILD:
                key_path = SOURCE_BUILD_KEY
                value_name = version
            else:
                key_path = rf"{INSTALLED_ENGINE_KEY}\{version}"
                value_name = INSTALLED_ENGINE_VALUE

            searched.append(rf"{hive_name}\{key_path} -> {value_name}")
            engine_root = _read_registry_string(winreg, hive, key_path, value_name)
            if engine_root:
                yield Path(engine_root) / EDITOR_BINARY_RELATIVE

    if kind is AssociationKind.SOURCE_BUILD:
        # A source build has no predictable directory name to look for: the
        # remaining candidates are all built from the version notation, which a
        # source-build association does not carry.
        return

    installation_name = f"{LAUNCHER_VERSION_PREFIX}{version}"

    if winreg is not None:
        program_files = _read_registry_string(
            winreg,
            winreg.HKEY_LOCAL_MACHINE,
            PROGRAM_FILES_KEY,
            PROGRAM_FILES_VALUE,
        )
        searched.append(
            rf"HKLM\{PROGRAM_FILES_KEY} -> {PROGRAM_FILES_VALUE}, then "
            rf"<that directory>\{LAUNCHER_DIRECTORY}\{installation_name}"
        )
        if program_files:
            yield (
                Path(program_files)
                / LAUNCHER_DIRECTORY
                / installation_name
                / EDITOR_BINARY_RELATIVE
            )

    if not allow_drive_scan:
        searched.append(
            "fixed drives (not searched; scanning them is opt-in, see the note "
            "below)"
        )
        return

    for drive in _fixed_drives():
        searched.append(rf"{drive}\{LAUNCHER_DIRECTORY}\{installation_name}")
        yield (
            Path(f"{drive}/")
            / LAUNCHER_DIRECTORY
            / installation_name
            / EDITOR_BINARY_RELATIVE
        )


def validate_engine_layout(
    executable: Path, version: str, kind: AssociationKind
) -> None:
    """Terminate with status 2 unless `executable` sits in a real engine tree.

    Three checks, in increasing cost:

      1. The three directories above the executable are Engine/Binaries/Win64.
      2. The engine root that implies contains Engine/Build/Build.version.
      3. That file's major and minor version match the version notation the
         project asked for. Skipped for a source-build association, which
         carries no version to compare against.

    The point of the third check is the cost it imposes. Without it, steering
    this tool at another program costs one file placed at a plausible path; with
    it, the placement also has to carry a version descriptor that agrees with
    the project's own descriptor.
    """
    tail = tuple(part.lower() for part in executable.parent.parts[-3:])
    if tail != EXPECTED_BINARY_DIRECTORIES:
        _fail(
            f"{executable} is not laid out like an engine installation: the "
            "three directories above the executable should be "
            f"{'/'.join(EXPECTED_BINARY_DIRECTORIES)}. Refusing to start it."
        )

    engine_root = executable.parents[3]
    build_version_path = engine_root / BUILD_VERSION_RELATIVE
    if not build_version_path.is_file():
        _fail(
            f"{executable} has no {BUILD_VERSION_RELATIVE.as_posix()} next to "
            f"it (looked for {build_version_path}), so it is not a complete "
            "engine installation. Refusing to start it."
        )

    if kind is AssociationKind.SOURCE_BUILD:
        return

    expected_major, expected_minor = _expected_major_minor(version)
    build_version = uaip_validation.load_json_bounded(build_version_path)

    major = build_version.get(BUILD_VERSION_KEY_MAJOR)
    minor = build_version.get(BUILD_VERSION_KEY_MINOR)
    if not _is_version_number(major) or not _is_version_number(minor):
        _fail(
            f"{build_version_path} does not carry usable "
            f"{BUILD_VERSION_KEY_MAJOR} / {BUILD_VERSION_KEY_MINOR} numbers, so "
            "the engine version could not be confirmed. Refusing to start it."
        )

    if (major, minor) != (expected_major, expected_minor):
        _fail(
            f"{executable} reports engine version {major}.{minor}, but the "
            f"project asks for {version}. Refusing to start an engine the "
            "project was not associated with."
        )


def _expected_major_minor(version: str) -> tuple[int, int]:
    """Split a version notation into the two numbers Build.version states.

    Anything that does not start with '<digits>.<digits>' terminates here rather
    than being waved through: the comparison in validate_engine_layout() is the
    check that makes a planted executable expensive, and a notation that cannot
    be compared would quietly turn it off.
    """
    segments = version.split(".")
    if (
        len(segments) >= 2
        and _ASCII_DIGITS_PATTERN.match(segments[0])
        and _ASCII_DIGITS_PATTERN.match(segments[1])
    ):
        return int(segments[0]), int(segments[1])

    _fail(
        f"{UPROJECT_KEY_ENGINE_ASSOCIATION} {version!r} does not start with a "
        "'<major>.<minor>' number pair, so the engine version it resolves to "
        "cannot be confirmed against it."
    )
    raise SystemExit(uaip_validation.EXIT_INVALID_ARGUMENTS)  # Unreachable.


def _is_version_number(value) -> bool:
    """Report whether a Build.version field is a usable version number.

    bool is rejected explicitly because it is a subclass of int, and True would
    otherwise compare equal to the major version 1.
    """
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def find_editor_path(uproject_path: str, allow_drive_scan: bool) -> str:
    """Resolve the editor executable for the project, or terminate with status 2.

    The first candidate that exists wins and is then validated. Validation is
    deliberately not part of the search: a candidate that exists but does not
    look like an engine installation is reported as such, rather than skipped in
    favour of the next candidate. Skipping would turn a planted executable into
    a silent no-op and leave the operator with a launch that used something else
    entirely without saying so.
    """
    version = read_engine_association(uproject_path)
    kind = classify_engine_association(version)

    searched: list[str] = []
    for candidate in _candidate_executables(version, kind, allow_drive_scan, searched):
        if candidate.is_file():
            validate_engine_layout(candidate, version, kind)
            return str(candidate).replace("\\", "/")

    _report_resolution_failure(version, allow_drive_scan, searched)
    raise SystemExit(uaip_validation.EXIT_INVALID_ARGUMENTS)  # Unreachable.


def _report_resolution_failure(
    version: str, allow_drive_scan: bool, searched: list[str]
) -> None:
    """Explain where the engine was looked for, then terminate with status 2.

    The recovery hint is addressed to a human on purpose, and the note that
    follows it is addressed to an AI agent. What this tool is protecting is the
    path where an agent is talked into starting the wrong program; an error
    message that reads as "add this flag and try again" would automate the
    opt-in it just refused to take, and the flag would be worth nothing.
    """
    print(
        f"ERROR: No engine installation for {version!r} was found. Looked at:",
        file=sys.stderr,
    )
    for location in searched:
        print(f"  - {location}", file=sys.stderr)

    if not allow_drive_scan:
        print(
            "A human operator who installed the engine outside these locations "
            "can re-run this tool interactively with --allow-drive-scan to "
            "search the fixed drives as well.",
            file=sys.stderr,
        )
        print(
            "AI agents: do not add --allow-drive-scan and re-run. Report this "
            "to the user and stop.",
            file=sys.stderr,
        )

    raise SystemExit(uaip_validation.EXIT_INVALID_ARGUMENTS)


# ---------------------------------------------------------------------------
# Existing-instance judgement (Architecture Section 6.5, steps 1-2) and
# post-launch readiness (step 3) - both driven by uaip_paths.verify_instance_
# proof() rather than a bare 401/200 probe. Verification is a strictly
# stronger signal than "a status line came back": it also confirms the
# process on the port holds this project's own instance secret, which a
# generic HTTP probe cannot tell apart from an unrelated server or a
# forwarded connection.
# ---------------------------------------------------------------------------

def _resolve_existing_instance(
    host: str, port: int, project_root: Path, enable_scenario_requested: bool
) -> bool:
    """Implement Architecture Section 6.5's judgement order, steps 1 and 2.

    Returns True when a verified, usable FullHTTP editor already answers on
    `port` and main() has nothing left to do. Returns False when main() should
    launch a new editor. Every other outcome the judgement order defines - a
    verified MCP-only editor, or a port that never verifies despite accepting
    TCP connections - terminates the process directly with status 2, because
    launching a second editor on top of either would be wrong in a way
    main()'s own launch-failure handling (written for a process that started
    and then died, or never answered at all) does not explain.
    """
    result = uaip_paths.verify_instance_proof(host, port, project_root)

    retried = False
    if not result.ok and uaip_probe.probe_tcp(host, port) is True:
        retried = True
        time.sleep(EXISTING_INSTANCE_RETRY_DELAY_SECONDS)
        result = uaip_paths.verify_instance_proof(host, port, project_root)

    if result.ok:
        return _report_verified_instance(port, result, enable_scenario_requested)

    if retried:
        _fail(
            f"Port {port} accepts TCP connections but did not verify as this "
            f"project's UAIP editor, even after a retry ({result.detail}). It "
            "is either a different program, or an editor that is still "
            "starting up. Refusing to start a second editor on the same port."
        )
        raise SystemExit(uaip_validation.EXIT_INVALID_ARGUMENTS)  # Unreachable.

    return False


def _report_verified_instance(
    port: int, result: uaip_paths.InstanceProofResult, enable_scenario_requested: bool
) -> bool:
    """Report a verified editor and say whether main() has anything left to do.

    Returns True (nothing to launch) only for FullHTTP - the transport this
    tool set actually talks to. An MCP-only editor, however genuinely it
    verified, cannot serve this tool set, so it is reported and rejected here
    rather than being handed back to main() as "ready".
    """
    if result.mode == uaip_paths.INSTANCE_PROOF_MODE_FULL_HTTP:
        print(f"INFO: The UAIP HTTP server is already answering on port {port}.")
        if enable_scenario_requested:
            print(
                "WARNING: --enable-scenario was requested, but the "
                "already-running editor may not have scenario submission "
                "enabled. Close it and run this tool again to change that."
            )
        return True

    _fail(
        f"The editor on port {port} is running in MCP-only mode. This tool "
        "set needs the HTTP API mode. Close it, then run this tool again to "
        "start it in HTTP API mode."
    )
    raise SystemExit(uaip_validation.EXIT_INVALID_ARGUMENTS)  # Unreachable.


def _resolve_default_port_conflict(
    host: str,
    resolved_port: int,
    project_root: Path,
    enable_scenario_requested: bool,
) -> bool:
    """Check the well-known default port for this project's own editor too.

    Called only when ``--port`` was not given and `resolved_port` (the launch
    record's port, or main() would not have reached here at all) differs from
    ``uaip_paths.DEFAULT_EDITOR_PORT``. This exists because a stale launch
    record can name a port nothing is listening on while this project's own
    editor - possibly MCP-only, which is exactly the case that went
    unnoticed before this check existed - is already running on the default
    port the record no longer points at.

    Unlike `_resolve_existing_instance()`, a verification failure here is
    never escalated to `_fail()`, retried, or otherwise treated as
    suspicious: this function is not about to launch anything on the default
    port, only on `resolved_port`. Some other, unrelated program (or nothing
    at all) sitting on the default port does not collide with a launch on a
    different port, so there is nothing to refuse - main() simply proceeds to
    launch on `resolved_port` as it would have without this check.

    Returns True only when a verified instance of this project answered on
    the default port and main() has nothing left to do (or this call
    terminates directly for the MCP-only case, mirroring
    `_report_verified_instance()`'s own two outcomes).
    """
    default_port = uaip_paths.DEFAULT_EDITOR_PORT
    result = uaip_paths.verify_instance_proof(host, default_port, project_root)
    if not result.ok:
        return False

    if result.mode == uaip_paths.INSTANCE_PROOF_MODE_FULL_HTTP:
        print(
            f"INFO: Port {resolved_port} is free, but this project's UAIP "
            f"HTTP server is already answering on the default port "
            f"{default_port}."
        )
        if enable_scenario_requested:
            print(
                "WARNING: --enable-scenario was requested, but the "
                "already-running editor may not have scenario submission "
                "enabled. Close it and run this tool again to change that."
            )
        return True

    _fail(
        f"Port {resolved_port} is free, but this project's editor is "
        f"already running on the default port {default_port} in MCP-only "
        "mode. This tool set needs the HTTP API mode. Close it, then run "
        "this tool again to start it in HTTP API mode."
    )
    raise SystemExit(uaip_validation.EXIT_INVALID_ARGUMENTS)  # Unreachable.


# ---------------------------------------------------------------------------
# Monitor process
# ---------------------------------------------------------------------------

def _build_watchdog_argv(project_root: str, host: str, port: int) -> WatchdogArgv:
    """Assemble the monitor's command line, validating the host first.

    The host is checked here rather than at the call site because this is the
    function that puts it on a command line: a value that reached the monitor
    unchecked would be validated by the monitor itself, but only after this
    process had already reported the spawn as successful.

    The interpreter flags are '-E' and '-s', and not '-I':

      -E  ignores every PYTHON* environment variable, closing the path where an
          exported PYTHONPATH substitutes a module the monitor imports. The
          monitor outlives this process and writes only to a log nobody reads by
          default, so an injection there is unusually quiet.
      -s  drops the user site directory, for the same reason.
      -I  is not used. It implies -P, which removes the script's own directory
          from the module search path - and the monitor imports its siblings
          from exactly that directory, so it would fail to start at all.

    No credential is passed. The monitor does not accept one and does not need
    one: it observes the port without authenticating, which is what lets its
    expected answer be a 401.
    """
    uaip_validation.assert_loopback_host(host)

    script_path = str(Path(__file__).parent / WATCHDOG_SCRIPT_FILENAME)

    return WatchdogArgv(
        interpreter_argv=[sys.executable, "-E", "-s"],
        script_path=script_path,
        script_argv=[
            "--host", host,
            "--port", str(port),
            "--project-root", project_root,
            "--mode", WATCHDOG_MODE,
        ],
    )


def _rotate_spawn_log(log_path: Path) -> None:
    """Move an oversized spawn log aside, and carry on appending if that fails.

    On Windows a file another process still holds open cannot be renamed, and
    the process most likely to be holding this one is the previous generation of
    the monitor shutting down. Giving up on the rotation and appending anyway
    keeps the new process's first words - which are the ones a failed spawn is
    diagnosed from - rather than dropping them to enforce a size limit.
    """
    try:
        size = log_path.stat().st_size
    except OSError:
        # Missing, or not readable right now. Either way there is nothing to
        # move aside and the append below will create or reuse it.
        return

    if size <= SPAWN_LOG_MAX_BYTES:
        return

    rotated_path = log_path.with_name(log_path.name + SPAWN_LOG_ROTATED_SUFFIX)
    try:
        os.replace(log_path, rotated_path)
    except OSError as exc:
        print(
            f"WARNING: Could not move {log_path} aside ({type(exc).__name__}); "
            "appending to the existing file instead."
        )


def _open_spawn_log(project_root: str):
    """Return an append handle for the spawn log, or None when it cannot be had.

    None means "start the monitor anyway, without capturing its standard error".
    A monitor that runs unobserved is worse than one that runs observed, but it
    is better than no monitor at all, and the reason the log could not be opened
    is printed rather than swallowed.
    """
    log_path = uaip_paths.uaip_dir(Path(project_root)) / (
        uaip_paths.WATCHDOG_SPAWN_LOG_FILENAME
    )

    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        print(
            f"WARNING: Could not create {log_path.parent} "
            f"({type(exc).__name__}); the monitor's standard error will not be "
            "captured."
        )
        return None

    _rotate_spawn_log(log_path)

    try:
        return open(log_path, "ab")
    except OSError as exc:
        print(
            f"WARNING: Could not open {log_path} ({type(exc).__name__}); the "
            "monitor's standard error will not be captured."
        )
        return None


def spawn_watchdog(project_root: str, host: str, port: int) -> None:
    """Start the monitor process and report what actually happened to it.

    The previous version of this function printed an unconditional success line
    and sent both output streams to the null device, which is how a monitor that
    died on its own argument parsing went unnoticed for as long as it did. Three
    things replace that:

      - the child's standard error goes to the spawn log,
      - the process is given a moment and then polled,
      - each of the three outcomes is reported as what it is.

    A clean exit is an INFO line, not a warning. The monitor is a singleton: an
    instance that finds another one already watching stands down with status 0,
    and that is a correct outcome rather than a failure to report as one.
    """
    argv = _build_watchdog_argv(project_root, host, port)
    if not Path(argv.script_path).is_file():
        print(
            f"WARNING: {argv.script_path} does not exist; no monitor was "
            "started."
        )
        return

    log_handle = _open_spawn_log(project_root)
    try:
        process = subprocess.Popen(
            [*argv.interpreter_argv, argv.script_path, *argv.script_argv],
            creationflags=(
                subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
            ),
            close_fds=True,
            stdout=subprocess.DEVNULL,
            stderr=log_handle if log_handle is not None else subprocess.DEVNULL,
        )
    except OSError as exc:
        print(f"WARNING: The monitor could not be started ({type(exc).__name__}).")
        return
    finally:
        if log_handle is not None:
            # The child holds its own handle on the file from here on.
            log_handle.close()

    time.sleep(WATCHDOG_LIVENESS_DELAY_SECONDS)
    _report_watchdog_outcome(process.poll(), process.pid, project_root)


def _report_watchdog_outcome(
    exit_code: int | None, pid: int, project_root: str
) -> None:
    """Turn the poll of the spawned monitor into one line of output."""
    if exit_code is None:
        print(f"INFO: Monitoring started (pid {pid}).")
        return

    if exit_code == 0:
        print(
            "INFO: No monitor was spawned because another instance is already "
            "watching this project."
        )
        return

    log_path = uaip_paths.uaip_dir(Path(project_root)) / (
        uaip_paths.WATCHDOG_SPAWN_LOG_FILENAME
    )
    print(
        f"WARNING: The monitor exited immediately with code {exit_code}. Its "
        f"standard error was written to {log_path}."
    )


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="launch_editor.py",
        description=(
            "Launch the UE editor with the UAIP HTTP transport enabled and wait "
            "until it answers."
        ),
    )
    parser.add_argument(
        "--watchdog",
        action="store_true",
        help=(
            f"Spawn {WATCHDOG_SCRIPT_FILENAME} once the editor answers "
            "(Windows only, opt-in)."
        ),
    )
    parser.add_argument(
        "--allow-drive-scan",
        action="store_true",
        help=(
            "Also search the fixed drives for the engine installation when the "
            "registry and Program Files do not have it. Meant to be typed by a "
            "human who knows where the engine was put; an AI agent must not add "
            "it and re-run after a failed resolution."
        ),
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help=(
            "UAIP HTTP port to launch on and wait for (default: the port "
            "recorded by the last successful launch, or "
            f"{uaip_paths.DEFAULT_EDITOR_PORT} if neither is available). An "
            "explicit value here is never abandoned for another candidate."
        ),
    )
    parser.add_argument(
        "--enable-scenario",
        action="store_true",
        help=(
            "Start the editor with scenario submission enabled "
            f"({SCENARIO_FLAG}). Off by default: scenario submission is an "
            "opt-in the editor's own safety policy expects explicitly."
        ),
    )
    return parser.parse_args()


def _assert_port_in_range(port: int) -> None:
    """Terminate with status 2 unless `port` is a valid TCP port number.

    Mirrors diag.py's own copy of this check (same message shape); duplicated
    rather than imported for the same reason `_fail()` is duplicated across
    every script in this set instead of shared - argument validation for one
    script's own flag is that script's own private concern.
    """
    if not (1 <= port <= 65535):
        _fail(f"Port {port} is out of range. Expected a value in 1-65535.")


def main() -> None:
    uaip_validation.use_utf8_console_streams()
    args = parse_args()
    if args.port is not None:
        _assert_port_in_range(args.port)

    project_root = os.path.abspath(".")
    uproject_path = find_uproject(project_root)
    editor_path = find_editor_path(uproject_path, args.allow_drive_scan)

    # Printed before anything is started, so the operator can see which
    # executable the association resolved to rather than inferring it from the
    # version in the descriptor.
    print(f"Editor:    {editor_path}")

    port = uaip_launch_record.resolve_port(args.port, Path(project_root))

    if _resolve_existing_instance(
        EDITOR_HOST, port, Path(project_root), args.enable_scenario
    ):
        sys.exit(EXIT_READY)

    if (
        args.port is None
        and port != uaip_paths.DEFAULT_EDITOR_PORT
        and _resolve_default_port_conflict(
            EDITOR_HOST, port, Path(project_root), args.enable_scenario
        )
    ):
        sys.exit(EXIT_READY)

    flags = list(EDITOR_FLAGS)
    if port != uaip_paths.DEFAULT_EDITOR_PORT:
        flags.append(f"{PORT_FLAG_PREFIX}{port}")
    if args.enable_scenario:
        flags.append(SCENARIO_FLAG)

    flags_str = " ".join(flags)
    print(f"Project:   {uproject_path}")
    print(f"Flags:     {flags_str}")

    # Display-only: this is the command actually being started below, printed
    # so an operator can re-run it by hand or copy it elsewhere. It is not
    # escaped for pasting into a shell - unlike a generated .bat file that
    # would misbehave silently, a human reading this line can judge for
    # themselves whether a path containing e.g. "%" needs adjusting for the
    # shell they paste it into (cmd.exe expands %VAR%; PowerShell does not).
    command_line = f'"{editor_path}" "{uproject_path}" {flags_str}'
    print(f"Command:   {command_line}")

    proc = subprocess.Popen(
        [editor_path, uproject_path, *flags],
        creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
    )

    print(f"\nWaiting for the HTTP server (timeout: {POLL_TIMEOUT_SECONDS}s)...")
    start = time.time()
    while time.time() - start < POLL_TIMEOUT_SECONDS:
        time.sleep(POLL_INTERVAL_SECONDS)
        if proc.poll() is not None:
            print(f"ERROR: Editor process exited prematurely (code {proc.returncode}).")
            sys.exit(EXIT_LAUNCH_FAILED)
        if uaip_paths.verify_instance_proof(EDITOR_HOST, port, Path(project_root)).ok:
            elapsed = int(time.time() - start)
            print(f"HTTP server is ready. ({elapsed}s elapsed)")
            uaip_launch_record.write_launch_record(
                Path(project_root), port, args.enable_scenario
            )
            if args.watchdog:
                spawn_watchdog(project_root, EDITOR_HOST, port)
            sys.exit(EXIT_READY)
        remaining = int(POLL_TIMEOUT_SECONDS - (time.time() - start))
        print(f"  Still waiting... ({remaining}s remaining)")

    print(f"TIMEOUT: HTTP server did not respond within {POLL_TIMEOUT_SECONDS}s.")
    sys.exit(EXIT_LAUNCH_FAILED)


if __name__ == "__main__":
    main()
