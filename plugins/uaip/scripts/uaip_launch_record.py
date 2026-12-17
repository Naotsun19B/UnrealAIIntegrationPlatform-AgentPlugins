# Copyright 2026 Naotsun. Licensed under the MIT License.

"""
The launch record (Saved/UAIP/ClaudePluginLaunch.json) and the value-only half
of the port-selection priority it feeds.

launch_editor.py writes this record after a successful launch so a later
invocation of any tool in this set can find the same port without the caller
having to remember or retype it. Architecture Section 6.5 is explicit that the
record is a convenience default only: nothing here proves the port still
belongs to this project's editor, or even that anything is listening on it at
all - that proof is uaip_paths.verify_instance_proof()'s job, on every call,
whether or not the port it is asked to check came from this record. A tool
that skipped verification because a record was present would be trusting a
file this module has no way to keep current (the editor the record names may
have been closed, or replaced by something else entirely).

This module carries no authentication-related word or value on purpose - the
record it reads and writes holds a port number and a boolean, nothing that
must ever be kept off the network. That is also why the port-selection
priority lives here rather than in uaip_paths.py, the one module in this tool
set allowed to hold a credential or the secret an instance proof is checked
against: the two responsibilities share a JSON file, not a reason either one
needs to be audited as a place a secret could leak from.

resolve_port() implements only the *value* half of Architecture Section 6.5's
launch decision: explicit --port, else the record, else the well-known
default, with no verification and no fallback past an explicit --port.
launch_editor.py's own judgement order - verify the port that comes back,
then decide whether to start a new editor - runs separately, once, against
whatever this function names. exec.py (Architecture Section 6.4) needs a
different shape on top of the same priority: it must fall back from an
unverified record to the default port, verifying each candidate in turn, but
never fall back away from an explicit --port. It is expected to build that
directly on read_launch_record_port() rather than on resolve_port(), which
this module does not attempt to anticipate any further than by keeping that
building block public.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

import uaip_paths

LAUNCH_RECORD_FILENAME = "ClaudePluginLaunch.json"

# PascalCase to match every other JSON shape this tool set reads or writes
# (the UAIP HTTP API, the C++ instance-proof response) rather than
# uaip_watchdog.py's lock record, which is a private file this tool set is the
# only reader of and follows its own convention instead.
LAUNCH_RECORD_KEY_PORT = "Port"
LAUNCH_RECORD_KEY_SCENARIO_ENABLED = "ScenarioEnabled"

# The record is two small fields; anything larger was not written by
# write_launch_record() and is refused before it is parsed.
MAX_LAUNCH_RECORD_BYTES = 4096


@dataclass(frozen=True)
class LaunchRecord:
    """The two fields launch_editor.py records after a successful launch."""

    port: int
    scenario_enabled: bool


def launch_record_path(project_root: Path) -> Path:
    """Return the path to the launch record under `project_root`."""
    return uaip_paths.uaip_dir(project_root) / LAUNCH_RECORD_FILENAME


def read_launch_record(project_root: Path) -> LaunchRecord | None:
    """Read the launch record, returning None for anything unusable.

    "Unusable" covers a missing file, a failed read, an oversized file,
    malformed JSON, and a missing or ill-typed field - the same fail-closed
    shape uaip_watchdog.py's own lock-record reader uses, and for the same
    reason: a record this function cannot fully interpret must not be
    escalated into a partial answer, only ever treated exactly like no record
    at all. This function never terminates the process; the launch record is
    optional input used only to pick a default port, and every caller already
    has a non-record fallback (the well-known default port) ready to use in
    its place.
    """
    path = launch_record_path(project_root)
    try:
        with path.open("rb") as handle:
            raw = handle.read(MAX_LAUNCH_RECORD_BYTES + 1)
    except OSError:
        return None

    if len(raw) > MAX_LAUNCH_RECORD_BYTES:
        return None

    try:
        loaded = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None

    if not isinstance(loaded, dict):
        return None

    # bool is a subclass of int, so it is rejected explicitly for Port - True
    # would otherwise pass as port 1.
    port = loaded.get(LAUNCH_RECORD_KEY_PORT)
    if isinstance(port, bool) or not isinstance(port, int) or not (1 <= port <= 65535):
        return None

    scenario_enabled = loaded.get(LAUNCH_RECORD_KEY_SCENARIO_ENABLED)
    if not isinstance(scenario_enabled, bool):
        return None

    return LaunchRecord(port=port, scenario_enabled=scenario_enabled)


def read_launch_record_port(project_root: Path) -> int | None:
    """Convenience wrapper over read_launch_record() for callers that only need the port."""
    record = read_launch_record(project_root)
    return None if record is None else record.port


def write_launch_record(project_root: Path, port: int, scenario_enabled: bool) -> None:
    """Best-effort, atomic write of the launch record.

    Failure is reported but never fatal: Architecture Section 6.5 is explicit
    that this record is a convenience default, never a safety decision, so a
    launch that otherwise succeeded must not fail just because the record
    could not be written (a read-only Saved/ tree, a full disk). The write
    goes to a temporary file in the same directory and is moved into place
    with os.replace(), so a reader never observes a partially written record -
    the same pattern uaip_watchdog.py's own lock file uses, minus the
    exclusive-create race handling that file needs and this one does not: the
    record is single-writer (only a successful launch writes it) and
    last-writer-wins is an acceptable outcome for a value nothing safety-
    relevant is ever decided from.
    """
    directory = uaip_paths.uaip_dir(project_root)
    path = launch_record_path(project_root)
    payload = json.dumps(
        {
            LAUNCH_RECORD_KEY_PORT: port,
            LAUNCH_RECORD_KEY_SCENARIO_ENABLED: scenario_enabled,
        }
    ).encode("utf-8")

    try:
        directory.mkdir(parents=True, exist_ok=True)
        descriptor, temp_path_str = tempfile.mkstemp(
            dir=str(directory), prefix=f".{LAUNCH_RECORD_FILENAME}."
        )
    except OSError as exc:
        print(
            f"WARNING: Could not create {directory} to record the launch "
            f"port ({type(exc).__name__}); {path} was not updated.",
            file=sys.stderr,
        )
        return

    temp_path = Path(temp_path_str)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
    except OSError as exc:
        print(
            f"WARNING: Could not write {path} ({type(exc).__name__}); the "
            "launch port was not recorded.",
            file=sys.stderr,
        )
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass


def resolve_port(explicit_port: int | None, project_root: Path) -> int:
    """Pick the port launch_editor.py should act on, without verifying it.

    Priority: an explicit --port, else the launch record's port, else the
    well-known default. This is deliberately the *value-only* half of
    Architecture Section 6.5's decision - launch_editor.py's own judgement
    order (uaip_paths.verify_instance_proof(), then decide whether to launch)
    runs separately, once, against whatever this function returns. It never
    falls back past an explicit --port and never consults the record when one
    was given, matching the "does not move to another candidate" rule
    Architecture Section 6.4 states for the same priority exec.py uses.
    """
    if explicit_port is not None:
        return explicit_port

    record_port = read_launch_record_port(project_root)
    if record_port is not None:
        return record_port

    return uaip_paths.DEFAULT_EDITOR_PORT
