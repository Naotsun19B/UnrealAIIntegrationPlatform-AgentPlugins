# Copyright 2026 Naotsun. Licensed under the MIT License.

"""
Background monitor for a locally running UE editor.

One poll answers two questions, in this order: is anything listening on the
editor's HTTP port, and - when something is - does it answer the way the
transport this watchdog was pointed at is supposed to answer. A crash is only
ever concluded from the combination "nothing is listening" plus "the crash
marker is still on disk"; a run of missing answers is logged and never treated
as a verdict, because a long game-thread operation (a build, a cook, a large
asset save) legitimately withholds responses for a while.

The same "nothing is listening" observation, when the crash marker never
appears and the pattern holds for a long run, is a different story: that is
what an editor that shut down normally leaves behind, and it is what
RestartEditor's own successor leaves behind for the tens of seconds it takes
to come back up. A long enough run of it (see --idle-exit-threshold) ends the
loop and this process exits - it does not linger after the editor it was
watching is gone, and it does not stand in the way of the next --watchdog
invocation taking the singleton lock.

Nothing is written to disk except the log and the singleton lock. Earlier
versions published a status file and a crash-detection file; both were removed
because a second, independently-updated copy of a state that is already
observable from the editor itself can only ever drift out of date, and a caller
that reads the stale copy reaches the opposite conclusion from one that probes
the port.

This module never reads a token file and never sends a credential header. It
observes the port through ``uaip_probe``, which is written to the same rule.
That is why the expected status code for a full-HTTP editor is 401 rather than
200: an unauthenticated probe against an editor that demands a credential is
supposed to be rejected, and the rejection itself is the proof that the game
thread is alive and routing requests.

``--mode`` must be stated explicitly; it is what the expected status code is
derived from. Note that nothing in this tool set spawns this script with
``--mode mcp`` today - the launcher always starts a full-HTTP editor, and the
MCP bridge runs its own monitoring. The MCP mode exists for running this script
by hand against an MCP-only editor, and is documented here so that the single
kind of editor the automated path produces stays an explicit, checkable fact
rather than an assumption buried in a comparison.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import logging
import logging.handlers
import os
import secrets
import sys
import time
from dataclasses import dataclass
from enum import Enum, auto
from pathlib import Path

import uaip_crash
import uaip_paths
import uaip_probe
import uaip_validation

# Guarded because the module exists only where the types it describes do:
# importing it on another platform raises rather than yielding an empty
# namespace. Everything that reads it is behind the same condition.
if os.name == "nt":
    from ctypes import wintypes

# Indirection so a test can substitute a no-op for the only blocking call in
# the loop. Rebind the module attribute, never import this name directly.
_sleep = time.sleep

# Namespaced so the configuration below applies to this tool alone. The root
# logger is deliberately left untouched: it is shared with every module that
# happens to be imported, and reconfiguring it from a library-shaped file is
# how unrelated warnings end up in this log with the wrong format.
LOGGER_NAME = "uaip.watchdog"

# The watchdog log is written every poll interval (five seconds by default),
# so it fills far faster than a log that only records events. Sized generously
# so a rollover does not carry away the minutes immediately before a crash -
# the very lines the log exists to keep - before the marker check on the next
# start has a chance to read them. Not the same constant as the launcher's
# spawn-log rotation threshold, which bounds a log that is written once per
# launch rather than once per poll.
WATCHDOG_LOG_MAX_BYTES = 5 * 1024 * 1024
LOG_BACKUP_COUNT = 3
LOG_FORMAT = "%(asctime)s %(levelname)s %(message)s"

# Read ceiling for the lock record. It is a three-field JSON object; anything
# larger is not a record this tool wrote and is refused before it is parsed.
MAX_LOCK_RECORD_BYTES = 4096

# Two attempts, not a recursion: the only condition worth retrying is "the file
# vanished between the exclusive create and the read", and a lock that keeps
# reappearing is a live competitor rather than something to spin on.
LOCK_ACQUIRE_ATTEMPTS = 2

# Field names of the lock record. Declared once so the writer and the reader
# below cannot drift apart.
LOCK_KEY_PID = "pid"
LOCK_KEY_NONCE = "nonce"
LOCK_KEY_PROJECT_ROOT = "project_root"

# The two Windows error codes that have to be told apart when a process handle
# cannot be opened. ERROR_INVALID_PARAMETER is what the process-opening call
# reports for an id that names nothing at all; ERROR_ACCESS_DENIED means the
# process is there and this one is simply not allowed to examine it.
_WINDOWS_ERROR_ACCESS_DENIED = 5
_WINDOWS_ERROR_INVALID_PARAMETER = 87

# The value a process's exit code reads as for as long as it is still running.
_WINDOWS_STILL_ACTIVE = 259

# The narrowest access right that answers "does this id name a live process".
# The wider query right is refused between processes at different integrity
# levels, while this one is granted for any process the caller owns - including
# one whose parent has already exited, which is what every process this module
# is asked about turns out to be.
_WINDOWS_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

# 'auto' is a valid answer for a one-shot diagnosis, which can afford the extra
# request and has nothing riding on the answer. It is not one here: the expected
# status code is derived from the mode, so a mode detected per poll would make
# the comparison compare a value against itself. Derived from the probe module's
# own list so that a future transport shows up here without a second edit.
MODE_CHOICES: tuple[str, ...] = tuple(
    choice
    for choice in uaip_probe.MODE_HINT_CHOICES
    if choice != uaip_probe.MODE_HINT_AUTO
)

# Names for the four things a poll can conclude. Only used to suppress a repeat
# of the same healthy line; they are not part of any external contract.
_STATE_HEALTHY = "healthy"
_STATE_PORT_CLOSED = "port-closed"
_STATE_UNRESPONSIVE = "unresponsive"
_STATE_UNEXPECTED_STATUS = "unexpected-status"

# Default poll count for --idle-exit-threshold: how many consecutive polls of
# "nothing is listening and no crash marker" this watchdog waits out before
# concluding the editor shut down normally, rather than a successor being
# mid-restart. launch_editor.py's own POLL_TIMEOUT_SECONDS (150s) is this
# tool set's existing, already-shipped answer to "how long can starting an
# editor and having it begin answering HTTP take" - RestartEditor relaunches
# the same executable rather than doing anything slower, so it is not
# expected to take longer than that cold start. Doubled for margin: at the
# default 5-second poll interval this is 300 seconds (5 minutes), twice
# launch_editor.py's own worst-case boot wait, so a restart in progress is
# never mistaken for a real shutdown.
DEFAULT_IDLE_EXIT_THRESHOLD = 60


# ---------------------------------------------------------------------------
# Singleton lock
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class LockRecord:
    """The content of the lock file, once it has been read and validated."""

    pid: int
    nonce: str
    project_root: str


class LockOutcome(Enum):
    """Why an acquisition attempt ended the way it did."""

    ACQUIRED = auto()
    HELD_BY_OTHER = auto()
    UNINTERPRETABLE = auto()
    UNAVAILABLE = auto()


@dataclass(frozen=True)
class LockAcquisition:
    """Result of acquire_lock(). ``nonce`` is set only when ACQUIRED."""

    outcome: LockOutcome
    nonce: str | None


# One sentence per reason. Collapsing them into a single "already running"
# message would state, in the lower rows, that a competitor exists when the
# actual situation is that no usable record could be read or written at all.
LOCK_DECLINE_MESSAGES: dict[LockOutcome, str] = {
    LockOutcome.HELD_BY_OTHER: "Another watchdog instance is already running.",
    LockOutcome.UNINTERPRETABLE: (
        "Existing lock record could not be interpreted; skipping this run."
    ),
    LockOutcome.UNAVAILABLE: (
        "The watchdog lock could not be written; skipping this run."
    ),
}


def is_pid_running(pid: int) -> bool:
    """Report whether a process with this id currently exists.

    On Windows the answer is read out of the process table rather than out of
    os.kill(pid, 0), because that call cannot answer this question. For a
    process the caller did not spawn it raises OSError with winerror 87
    (ERROR_INVALID_PARAMETER) whether the id names nothing at all or names a
    process that is demonstrably still running - the same error for both
    outcomes, so a live process is indistinguishable from a dead one. Every
    process this module is asked about falls in that category: the watchdog is
    started detached and the tool that starts it exits immediately, so by the
    time anybody reads the lock record the process it names is an orphan. It
    only appeared to work in isolation because a parent asking about its own
    child is the one case signal 0 does answer correctly.

    So a query-only handle is opened instead, and the answer comes from what
    that attempt produced:

      observation                                    | answer
      -----------------------------------------------+------
      handle opened, exit code says "still running"  | alive
      handle opened, exit code is a settled value    | dead
      no handle, ERROR_INVALID_PARAMETER             | dead   (no such id)
      no handle, ERROR_ACCESS_DENIED                 | alive  (exists, not ours)
      no handle, any other error                     | alive  (fail-safe)

    Known limitation: a process that terminated with the numeric exit code that
    also spells "still running" (259) is reported as alive. The mistake points
    in the fail-safe direction, and its cost is one watchdog start that stands
    down rather than two watchdogs polling one editor, so it is left in place
    rather than papered over with a second, heavier query.

    Elsewhere signal 0 is still what is used: the ambiguity above is specific to
    Windows, and on other platforms the signal performs the existence and
    permission checks without delivering anything, so the answer comes from
    which error - if any - comes back:

      exception          | answer
      -------------------+-------
      ProcessLookupError | dead
      PermissionError    | alive  (it exists, it is just not ours)
      any other OSError  | alive  (fail-safe)

    The fail-safe rows are a deliberate trade-off rather than an oversight.
    Rounding an unexplained error up to "alive" means a lock record naming a
    process id that cannot be examined keeps this tool from starting, so a local
    user who can write the lock file can keep the watchdog permanently declined
    by naming a system process id. That is acceptable because a watchdog is an
    availability aid, not a security control: the cost of the opposite default -
    concluding "dead" from an error we do not understand, stealing the lock, and
    running two watchdogs against one editor - is paid in ordinary runs, while
    this one is paid only by someone who already has write access to the
    project's Saved directory.
    """
    if os.name == "nt":
        return _is_pid_running_windows(pid)

    return _is_pid_running_posix(pid)


def _is_pid_running_posix(pid: int) -> bool:
    """Answer the liveness question with signal 0. See is_pid_running()."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        # Must precede the OSError clause; PermissionError derives from it.
        return True
    except OSError:
        return True

    return True


def _is_pid_running_windows(pid: int) -> bool:
    """Answer the liveness question from a process handle. See is_pid_running()."""
    handle, error_code = _windows_open_process(pid)
    if handle is None:
        if error_code == _WINDOWS_ERROR_INVALID_PARAMETER:
            # Nothing carries this id. This is the one negative answer the
            # Windows path is willing to give.
            return False

        if error_code == _WINDOWS_ERROR_ACCESS_DENIED:
            # The process is there; this one may not look at it.
            return True

        # Anything else is unexplained, and an unexplained failure is rounded up
        # rather than down.
        return True

    try:
        exit_code = _windows_process_exit_code(handle)
    finally:
        # The handle keeps the kernel's process object alive on its own, so
        # leaking one here would pin a terminated process's record for as long
        # as this watchdog runs.
        _windows_close_handle(handle)

    if exit_code is None:
        # The handle opened, so the process exists; only the second query
        # failed, and that says nothing about whether it has ended.
        return True

    return exit_code == _WINDOWS_STILL_ACTIVE


def _windows_kernel32():
    """Load kernel32 so that the failure code of the next call is retrievable.

    Requesting the last-error capture is what makes ctypes.get_last_error()
    report the code the API itself set, rather than whatever the thread's error
    state happened to hold once the call had returned through the runtime.
    """
    return ctypes.WinDLL("kernel32", use_last_error=True)


def _windows_open_process(pid: int) -> tuple[int | None, int]:
    """Open a query-only handle to a process id.

    Returns the handle and 0 on success, or None and the failure code. Split out
    from the branching above so a test can drive each row of the table without
    needing a real process in the matching state.
    """
    kernel32 = _windows_kernel32()
    kernel32.OpenProcess.argtypes = (
        wintypes.DWORD,
        wintypes.BOOL,
        wintypes.DWORD,
    )
    kernel32.OpenProcess.restype = wintypes.HANDLE

    handle = kernel32.OpenProcess(
        _WINDOWS_PROCESS_QUERY_LIMITED_INFORMATION, False, pid
    )
    if not handle:
        return None, ctypes.get_last_error()

    return handle, 0


def _windows_process_exit_code(handle: int) -> int | None:
    """Read a process's exit code, or None when the query itself failed."""
    kernel32 = _windows_kernel32()
    kernel32.GetExitCodeProcess.argtypes = (
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.DWORD),
    )
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL

    exit_code = wintypes.DWORD()
    if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
        return None

    return exit_code.value


def _windows_close_handle(handle: int) -> None:
    """Release a handle opened above, ignoring a failure there is no use for."""
    kernel32 = _windows_kernel32()
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.CloseHandle(handle)


def acquire_lock(lock_path: Path, project_root: Path) -> LockAcquisition:
    """Take the singleton lock, or explain why it was not taken.

    Two stages, and both are needed:

      1. An exclusive create. This is the only operation that is genuinely
         atomic against a second process doing the same thing at the same
         moment, so it is always tried first.
      2. On collision, the existing record decides. An uninterpretable record is
         left alone, a record naming a live process for this same project wins,
         and a record naming a dead process (or a live one belonging to a
         different project directory) is replaced through a same-directory
         temporary file and os.replace().

    os.replace() is atomic in the sense that a reader never observes a partial
    file, which is not the same as exclusive: two processes that both decide the
    record is stale will both replace it and both believe they succeeded. The
    replacement is therefore read back and its nonce compared, so that exactly
    one of them ends up believing it holds the lock.
    """
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        return LockAcquisition(LockOutcome.UNAVAILABLE, None)

    for _attempt in range(LOCK_ACQUIRE_ATTEMPTS):
        nonce = secrets.token_hex(16)
        record = LockRecord(
            pid=os.getpid(), nonce=nonce, project_root=str(project_root)
        )

        created = _create_exclusively(lock_path, record)
        if created is True:
            return LockAcquisition(LockOutcome.ACQUIRED, nonce)
        if created is None:
            return LockAcquisition(LockOutcome.UNAVAILABLE, None)

        existing = _read_lock_record(lock_path)
        if existing is None:
            if not lock_path.exists():
                # The holder released it in the window between the exclusive
                # create and this read; the next attempt can take it cleanly.
                continue

            return LockAcquisition(LockOutcome.UNINTERPRETABLE, None)

        if is_pid_running(existing.pid) and existing.project_root == str(project_root):
            return LockAcquisition(LockOutcome.HELD_BY_OTHER, None)

        if _steal_lock(lock_path, record):
            return LockAcquisition(LockOutcome.ACQUIRED, nonce)

        return LockAcquisition(LockOutcome.HELD_BY_OTHER, None)

    return LockAcquisition(LockOutcome.HELD_BY_OTHER, None)


def release_lock(lock_path: Path, nonce: str | None) -> None:
    """Remove the lock file, but only while it still carries our own nonce.

    An unconditional unlink would delete the record of whichever instance took
    over in the meantime, and the next start would find no lock at all.
    """
    if nonce is None:
        return

    record = _read_lock_record(lock_path)
    if record is None or record.nonce != nonce:
        return

    try:
        lock_path.unlink()
    except OSError:
        pass


def _owns_lock(lock_path: Path, nonce: str) -> bool:
    """Report whether this process still owns the lock.

    Fails towards "still owned". A record that cannot be read right now says
    nothing about who owns the lock, and answering False would let any local
    process - a backup agent, an anti-virus scanner - stop the watchdog by
    holding the file open for a moment. Keeping two watchdogs from running at
    once is the acquisition path's job, and it does it with an exclusive create
    plus a read-back of what it wrote; this check only exists to let an instance
    that has genuinely been taken over stand down.
    """
    record = _read_lock_record(lock_path)
    if record is None:
        return True

    return record.nonce == nonce


def _create_exclusively(lock_path: Path, record: LockRecord) -> bool | None:
    """Try the exclusive create. True = taken, False = it exists, None = failed."""
    try:
        handle = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return False
    except OSError:
        return None

    try:
        _write_record(handle, record)
    except OSError:
        os.close(handle)
        # The file was created by this call, so removing it leaves the directory
        # as it was rather than leaving a half-written record for the next start
        # to puzzle over.
        _remove_quietly(lock_path)
        return None

    os.close(handle)
    return True


def _steal_lock(lock_path: Path, record: LockRecord) -> bool:
    """Replace a stale lock with our own record, then verify we won the race.

    The temporary file is created in the same directory as the lock precisely
    because os.replace() refuses to move across devices; a temporary directory
    elsewhere would turn every steal into a failure on machines whose temp
    directory is on another volume.
    """
    temp_path = lock_path.with_name(
        f"{lock_path.name}.{record.pid}.{record.nonce}.tmp"
    )

    try:
        handle = os.open(str(temp_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except OSError:
        return False

    try:
        _write_record(handle, record)
    except OSError:
        os.close(handle)
        _remove_quietly(temp_path)
        return False

    os.close(handle)

    try:
        os.replace(str(temp_path), str(lock_path))
    except OSError:
        _remove_quietly(temp_path)
        return False

    # Write-then-verify. os.replace() is last-writer-wins, so a successful
    # return only means our write landed at some point - not that it is the one
    # still there.
    observed = _read_lock_record(lock_path)
    return observed is not None and observed.nonce == record.nonce


def _write_record(handle: int, record: LockRecord) -> None:
    """Write a lock record to an open descriptor and flush it to disk."""
    payload = json.dumps(
        {
            LOCK_KEY_PID: record.pid,
            LOCK_KEY_NONCE: record.nonce,
            LOCK_KEY_PROJECT_ROOT: record.project_root,
        }
    ).encode("utf-8")

    os.write(handle, payload)
    os.fsync(handle)


def _read_lock_record(lock_path: Path) -> LockRecord | None:
    """Read and validate the lock file, returning None for anything unusable.

    "Unusable" covers a failed read, an oversized file, malformed JSON, a
    missing or ill-typed field, and the plain-process-id format an older version
    of this script used to write. All of them mean the same thing to the caller:
    this record does not identify an owner, so leave it alone rather than
    assuming it is abandoned. Treating "cannot interpret" as "stale" would turn
    a single corrupted byte into a way of disabling the lock entirely.

    A bool is rejected explicitly because it is a subclass of int, and True
    would otherwise pass as the process id 1.
    """
    try:
        with lock_path.open("rb") as handle:
            raw = handle.read(MAX_LOCK_RECORD_BYTES + 1)
    except OSError:
        return None

    if len(raw) > MAX_LOCK_RECORD_BYTES:
        return None

    try:
        loaded = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None

    if not isinstance(loaded, dict):
        return None

    pid = loaded.get(LOCK_KEY_PID)
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return None

    nonce = loaded.get(LOCK_KEY_NONCE)
    if not isinstance(nonce, str) or not nonce:
        return None

    project_root = loaded.get(LOCK_KEY_PROJECT_ROOT)
    if not isinstance(project_root, str):
        return None

    return LockRecord(pid=pid, nonce=nonce, project_root=project_root)


def _remove_quietly(path: Path) -> None:
    """Delete a file we created, ignoring the fact that it may already be gone."""
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

class RedactingFormatter(logging.Formatter):
    """Applies redaction to the finished line rather than to the record.

    A logging.Filter can only reach record.msg and record.args, which leaves out
    the largest source of foreign text in this log: the traceback that
    formatException() builds from exc_info. One logger.exception() call is
    enough to put an exception message - which can carry a URL, a header, or a
    fragment of another process's response - into the file untouched. Formatting
    first and redacting the result covers the message, the arguments and the
    traceback with one rule.
    """

    def format(self, record: logging.LogRecord) -> str:
        return uaip_validation.redact(super().format(record))


class ResilientRotatingFileHandler(logging.handlers.RotatingFileHandler):
    """A rotating handler that keeps writing when the rename is refused.

    On Windows a file another process still holds open cannot be renamed, so a
    rollover attempted while a previous generation of this watchdog is shutting
    down fails with PermissionError. The base implementation closes the stream
    before renaming, so swallowing the error is not enough - the stream has to be
    reopened, or every later record is lost.

    Rollover is still attempted on subsequent records: the condition is
    transient, and giving up permanently would leave the file unbounded for the
    rest of the process's life. The warning is emitted once so that a recurring
    failure does not fill the file it was meant to keep small.
    """

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._rollover_refused = False

    def doRollover(self) -> None:
        try:
            super().doRollover()
        except PermissionError:
            if self.stream is None:
                try:
                    self.stream = self._open()
                except OSError:
                    return

            if not self._rollover_refused:
                self._rollover_refused = True
                self._write_rollover_warning()

    def _write_rollover_warning(self) -> None:
        """Write the one-off notice straight to the stream.

        Going through a logger here would re-enter emit() from inside emit():
        the handler lock is re-entrant, so it would not deadlock, it would
        recurse into the rollover check that is currently failing. Formatting
        the record by hand keeps the notice in the same shape as every other
        line without taking that path.
        """
        record = logging.LogRecord(
            name=LOGGER_NAME,
            level=logging.WARNING,
            pathname=__file__,
            lineno=0,
            msg=(
                "Log rollover was refused because another process holds the "
                "file open; appending to the current file instead."
            ),
            args=(),
            exc_info=None,
        )

        try:
            self.stream.write(self.format(record) + self.terminator)
            self.flush()
        except (OSError, ValueError):
            pass


def configure_logging(uaip_directory: Path) -> logging.Logger:
    """Attach the rotating, redacting handler to this tool's own logger."""
    uaip_directory.mkdir(parents=True, exist_ok=True)

    handler = ResilientRotatingFileHandler(
        uaip_directory / uaip_paths.WATCHDOG_LOG_FILENAME,
        maxBytes=WATCHDOG_LOG_MAX_BYTES,
        backupCount=LOG_BACKUP_COUNT,
        encoding="utf-8",
    )
    handler.setFormatter(RedactingFormatter(LOG_FORMAT))

    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(logging.INFO)
    # Nothing above this logger is configured, and propagating would hand the
    # records to whatever a future caller has set up on the root logger -
    # including a console handler that bypasses the redaction above.
    logger.propagate = False
    for existing_handler in list(logger.handlers):
        logger.removeHandler(existing_handler)
        existing_handler.close()
    logger.addHandler(handler)

    return logger


# ---------------------------------------------------------------------------
# Monitor loop
# ---------------------------------------------------------------------------

class MonitorExit(Enum):
    """Why the loop stopped. None of the values is an error."""

    CRASH_DETECTED = auto()
    LOCK_LOST = auto()
    EDITOR_CLOSED = auto()


@dataclass(frozen=True)
class MonitorResult:
    """Outcome of a monitoring run."""

    # None means the caller-supplied poll budget ran out, which only happens
    # when a caller supplied one. A production run has no budget and therefore
    # always ends with a reason.
    exit_reason: MonitorExit | None

    consecutive_unresponsive_polls: int
    polls_performed: int

    # How many consecutive polls, right up to the end of this run, found
    # nothing listening with no crash marker present. Exposed alongside
    # consecutive_unresponsive_polls for the same reason: a test can assert on
    # the streak without reaching into the loop's local state.
    consecutive_absent_polls: int = 0


def expected_status_code(
    mode_hint: uaip_probe.ProbeMode, auth_state: uaip_probe.AuthState
) -> int:
    """Return the status code a healthy editor of this shape should answer with.

    Derived from the mode this watchdog was started with plus the last
    authorisation state that was actually observed - never from the probe result
    the comparison is about to be made against. Both the mode and the auth state
    on a probe result are read off the same response as its status code, so
    deriving the expectation from them would compare a value with itself and the
    "answered, but not the way it should" branch would be unreachable.

      mode | last stable auth state | expected
      -----+------------------------+---------
      http | required (the default) | 401
      http | not-enforced           | 200
      mcp  | anything               | 200

    401 being the healthy answer for a full-HTTP editor is not a quirk: this
    tool never sends a credential, so an editor that enforces one is behaving
    correctly - and answering at all - when it refuses the request.
    """
    if mode_hint is uaip_probe.ProbeMode.MCP_ONLY:
        return 200

    if auth_state is uaip_probe.AuthState.NOT_ENFORCED:
        return 200

    return 401


def initial_auth_state(mode_hint: uaip_probe.ProbeMode) -> uaip_probe.AuthState:
    """Return the auth state to assume before anything has been observed."""
    if mode_hint is uaip_probe.ProbeMode.MCP_ONLY:
        return uaip_probe.AuthState.PASSED

    return uaip_probe.AuthState.REQUIRED_NOT_SENT


def _monitor_loop(
    *,
    logger: logging.Logger,
    host: str,
    port: int,
    project_root: Path,
    uaip_directory: Path,
    lock_path: Path,
    lock_nonce: str,
    mode_hint: uaip_probe.ProbeMode,
    poll_interval: int,
    freeze_threshold: int,
    idle_exit_threshold: int,
    max_polls: int | None = None,
) -> MonitorResult:
    """Poll the editor until it crashes, until the lock is taken, or forever.

    Reaching the unresponsive threshold is not a reason to stop. A stalled game
    thread and a busy one look identical from outside the process, and the busy
    case is common enough - any long editor operation produces it - that ending
    the run on it would make the watchdog's own exit the most frequent event it
    reports.

    Reaching idle_exit_threshold is different, and is a reason to stop: it
    counts consecutive polls of "nothing is listening and no crash marker",
    tracked separately from the unresponsive streak above. A stalled or busy
    game thread still holds the port open, so it can only ever produce the
    unresponsive streak, never this one; only a process that is actually gone
    produces a closed port. What a closed port cannot yet tell apart is an
    editor that exited normally from one whose successor (RestartEditor
    relaunches the executable) has not started listening again yet, which is
    why this counter needs a threshold high enough to outlast that restart
    rather than ending the run on the first poll that observes it - see
    DEFAULT_IDLE_EXIT_THRESHOLD.

    The sleep is at the end of the loop rather than the start so that the first
    poll happens immediately: an editor that is already gone by the time this
    starts should not take a full interval to be noticed.
    """
    authority = uaip_validation.format_authority(host, port)
    consecutive_unresponsive_polls = 0
    consecutive_absent_polls = 0
    polls_performed = 0
    last_reported_state: str | None = None
    last_stable_auth_state = initial_auth_state(mode_hint)

    while True:
        polls_performed += 1

        # None (an OSError the probe could not classify) is treated as
        # listening: this loop's failure direction is "keep watching", and
        # rounding an unclassifiable socket error down to "closed" would let one
        # bad poll conclude a crash from a marker left behind by an editor that
        # is still running.
        if uaip_probe.probe_tcp(host, port) is False:
            if uaip_crash.is_crash_marker_present(uaip_directory):
                # The marker's age is never considered. It is written at startup
                # and removed on clean shutdown, so a marker on disk means only
                # "the last run did not shut down cleanly" - which is why it is
                # consulted here, behind a confirmed-closed port, and nowhere
                # else.
                logger.info(
                    "Nothing is listening on %s and the crash marker is "
                    "present; concluding the editor crashed.",
                    authority,
                )
                _log_crash_diagnostics(logger, project_root)
                return MonitorResult(
                    MonitorExit.CRASH_DETECTED,
                    consecutive_unresponsive_polls,
                    polls_performed,
                    consecutive_absent_polls,
                )

            # This path never issued a request, so it is evidence about the
            # port rather than about the game thread; folding it into the
            # unresponsive streak above would let a stopped editor look like a
            # frozen one. It gets its own streak instead, counted towards
            # idle_exit_threshold.
            consecutive_absent_polls += 1
            logger.info(
                "Nothing is listening on %s and no crash marker is present "
                "(%d of %d consecutive polls); continuing to watch.",
                authority,
                consecutive_absent_polls,
                idle_exit_threshold,
            )
            last_reported_state = _STATE_PORT_CLOSED

            if consecutive_absent_polls >= idle_exit_threshold:
                return MonitorResult(
                    MonitorExit.EDITOR_CLOSED,
                    consecutive_unresponsive_polls,
                    polls_performed,
                    consecutive_absent_polls,
                )
        else:
            # A live listener, whatever it answers, is not what a normally
            # shut down editor or a still-restarting one leaves behind; only a
            # run of closed-port polls counts towards idle_exit_threshold.
            consecutive_absent_polls = 0

            result = uaip_probe.probe_endpoints(host, port, mode_hint=mode_hint)
            expected = expected_status_code(mode_hint, last_stable_auth_state)

            # Updated after the comparison, and from a single observation: an
            # authorisation configuration does not flicker between polls, it
            # changes when the editor is restarted differently. Adopting the new
            # state immediately is what keeps an editor that came back with
            # different flags from producing the same warning every interval
            # forever - it produces exactly one, on the poll that noticed.
            if result.auth_state is not uaip_probe.AuthState.UNKNOWN:
                last_stable_auth_state = result.auth_state

            if not result.reachable:
                consecutive_unresponsive_polls += 1
                logger.info(
                    "No HTTP status line came back (%d of %d consecutive "
                    "polls): %s",
                    consecutive_unresponsive_polls,
                    freeze_threshold,
                    result.detail,
                )

                if consecutive_unresponsive_polls == freeze_threshold:
                    logger.warning(
                        "The editor has not answered for %d consecutive polls. "
                        "A long game-thread operation looks the same from out "
                        "here, so this is not treated as a freeze and "
                        "monitoring continues.",
                        freeze_threshold,
                    )

                last_reported_state = _STATE_UNRESPONSIVE
            elif result.status_code == expected:
                if last_reported_state != _STATE_HEALTHY:
                    # Reported on the transition only. A line every interval
                    # would bury the two events worth reading in this file.
                    if consecutive_unresponsive_polls > 0:
                        logger.info(
                            "The editor answered with the expected HTTP %d "
                            "after %d unanswered poll(s); the streak is reset.",
                            expected,
                            consecutive_unresponsive_polls,
                        )
                    else:
                        logger.info(
                            "The editor answered with the expected HTTP %d.",
                            expected,
                        )

                consecutive_unresponsive_polls = 0
                last_reported_state = _STATE_HEALTHY
            else:
                # A status line came back, so the game thread is routing
                # requests and the streak stays where it is. What differs is the
                # shape of the editor on the other end.
                logger.warning(
                    "Expected HTTP %d but the editor answered %d. The editor is "
                    "responding, so this is a configuration difference rather "
                    "than a stall: %s",
                    expected,
                    result.status_code,
                    result.detail,
                )
                last_reported_state = _STATE_UNEXPECTED_STATUS

            # Checked on the polls that reached the request, which is where a
            # handover matters: an instance that has been taken over should stop
            # probing the editor the new one is now probing. The closed-port path
            # above issues no request, so a poll's worth of delay there costs
            # nothing.
            if not _owns_lock(lock_path, lock_nonce):
                logger.info(
                    "The lock is now held by another watchdog instance; "
                    "standing down so the new one can take over."
                )
                return MonitorResult(
                    MonitorExit.LOCK_LOST,
                    consecutive_unresponsive_polls,
                    polls_performed,
                    consecutive_absent_polls,
                )

        if max_polls is not None and polls_performed >= max_polls:
            return MonitorResult(
                None,
                consecutive_unresponsive_polls,
                polls_performed,
                consecutive_absent_polls,
            )

        _sleep(poll_interval)


def _log_crash_diagnostics(logger: logging.Logger, project_root: Path) -> None:
    """Record where the crash manifest is, and the part of it worth reporting.

    The manifest is summarised rather than copied. It is read out of a directory
    the editor last touched while it was crashing, and the summariser passes
    through only the handful of path fields it recognises, bounded and redacted.
    An earlier version of this script wrote the whole file into the log
    verbatim, with no ceiling on its size and no filter on its content.
    """
    diagnostics_path = uaip_crash.find_latest_crash_diagnostics(project_root)
    if diagnostics_path is None:
        logger.info(
            "No %s was found under Saved/Crashes.",
            uaip_crash.CRASH_DIAGNOSTICS_FILENAME,
        )
        return

    summary = uaip_crash.summarize_crash_diagnostics(diagnostics_path)
    if summary is None:
        logger.info(
            "A crash manifest exists at %s but none of its content is in the "
            "set of fields this tool reports; read the file directly.",
            diagnostics_path,
        )
        return

    logger.info("Crash manifest at %s:\n%s", diagnostics_path, summary)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def _fail(message: str) -> None:
    """Print a one-line reason and terminate with the argument-error status.

    Mirrors uaip_validation._fail (same prefix, same status) so that every way
    of rejecting this script's arguments looks identical from the outside. Not
    imported from there because that name is private to that module.
    """
    print(f"ERROR: {message}", file=sys.stderr)
    raise SystemExit(uaip_validation.EXIT_INVALID_ARGUMENTS)


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="uaip_watchdog.py",
        description=(
            "Watch a locally running UE editor for a crash or a stalled game "
            "thread, and record what it finds in Saved/UAIP/WatchDog.log."
        ),
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help=(
            "Loopback host the editor listens on (default: 127.0.0.1, not "
            "localhost - resolving 'localhost' tries the IPv6 loopback "
            "first, which the editor never answers on, costing a "
            "refused-connection retry on every poll)."
        ),
    )
    parser.add_argument(
        "--port",
        type=int,
        default=uaip_paths.DEFAULT_EDITOR_PORT,
        help=f"Editor HTTP port (default: {uaip_paths.DEFAULT_EDITOR_PORT}).",
    )
    parser.add_argument(
        "--project-root",
        required=True,
        help="Absolute path to the UE project root directory.",
    )
    parser.add_argument(
        "--mode",
        required=True,
        choices=MODE_CHOICES,
        help=(
            "Which transport the editor was started with. Required, and there "
            "is no 'auto': the expected answer is derived from this, so a value "
            "detected from the same response it is compared against would "
            "always agree with itself. Use 'http' for an editor started with "
            "the HTTP transport - that is what the launcher produces, and "
            "nothing in this tool set currently starts this script with 'mcp'. "
            "Use 'mcp' when watching an MCP-only editor by hand."
        ),
    )
    parser.add_argument(
        "--poll-interval-seconds",
        type=int,
        default=5,
        help="Seconds between polls (default: 5).",
    )
    parser.add_argument(
        "--freeze-threshold",
        type=int,
        default=5,
        help=(
            "Consecutive unanswered polls after which a warning is logged. "
            "Monitoring continues either way (default: 5)."
        ),
    )
    parser.add_argument(
        "--idle-exit-threshold",
        type=int,
        default=DEFAULT_IDLE_EXIT_THRESHOLD,
        help=(
            "Consecutive polls of 'nothing is listening and no crash marker' "
            "after which this watchdog concludes the editor shut down "
            "normally and exits, freeing the singleton lock for the next "
            "--watchdog invocation. Set high enough to outlast a "
            "RestartEditor restart, not just a graceful shutdown - the "
            f"default ({DEFAULT_IDLE_EXIT_THRESHOLD}) is chosen for that at "
            "the default --poll-interval-seconds; lowering it without also "
            "lowering the poll interval shortens that margin."
        ),
    )
    return parser.parse_args(argv)


def _validate_args(args: argparse.Namespace) -> tuple[Path, uaip_probe.ProbeMode]:
    """Check every argument, terminating with status 2 on the first problem."""
    uaip_validation.assert_loopback_host(args.host)

    if not 1 <= args.port <= 65535:
        _fail(f"--port must be between 1 and 65535, got {args.port}.")

    if args.poll_interval_seconds < 1:
        _fail(
            "--poll-interval-seconds must be at least 1, got "
            f"{args.poll_interval_seconds}."
        )

    if args.freeze_threshold < 1:
        _fail(f"--freeze-threshold must be at least 1, got {args.freeze_threshold}.")

    if args.idle_exit_threshold < 1:
        _fail(
            "--idle-exit-threshold must be at least 1, got "
            f"{args.idle_exit_threshold}."
        )

    project_root = Path(args.project_root)
    if not project_root.is_absolute():
        _fail(f"--project-root must be an absolute path, got {args.project_root!r}.")
    if not project_root.is_dir():
        _fail(f"--project-root does not name an existing directory: {project_root}")

    mode_hint = uaip_probe.parse_mode_hint(args.mode)
    if mode_hint is None:
        # Unreachable while MODE_CHOICES excludes the detect-it-yourself value;
        # kept so that a future edit to that tuple fails here rather than inside
        # the comparison.
        _fail("--mode must name a transport, not the automatic setting.")
        raise SystemExit(uaip_validation.EXIT_INVALID_ARGUMENTS)

    return project_root, mode_hint


def main(argv: list[str] | None = None) -> int:
    uaip_validation.use_utf8_console_streams()
    args = _parse_args(argv)
    project_root, mode_hint = _validate_args(args)

    uaip_directory = uaip_paths.uaip_dir(project_root)
    lock_path = uaip_directory / uaip_paths.WATCHDOG_LOCK_FILENAME

    # The lock is taken before the log file is opened, and an instance that does
    # not get it exits without opening the log at all. That ordering is what
    # keeps two processes from holding the same log file open, which on Windows
    # is what makes a rollover fail.
    acquisition = acquire_lock(lock_path, project_root)
    if acquisition.outcome is not LockOutcome.ACQUIRED or acquisition.nonce is None:
        print(LOCK_DECLINE_MESSAGES[acquisition.outcome], file=sys.stderr)
        return 0

    logger = configure_logging(uaip_directory)
    logger.info(
        "Watchdog started. pid=%d target=%s mode=%s poll=%ds "
        "freeze_threshold=%d idle_exit_threshold=%d",
        os.getpid(),
        uaip_validation.format_authority(args.host, args.port),
        mode_hint.value,
        args.poll_interval_seconds,
        args.freeze_threshold,
        args.idle_exit_threshold,
    )

    try:
        result = _monitor_loop(
            logger=logger,
            host=args.host,
            port=args.port,
            project_root=project_root,
            uaip_directory=uaip_directory,
            lock_path=lock_path,
            lock_nonce=acquisition.nonce,
            mode_hint=mode_hint,
            poll_interval=args.poll_interval_seconds,
            freeze_threshold=args.freeze_threshold,
            idle_exit_threshold=args.idle_exit_threshold,
        )
    except Exception:
        logger.exception("Watchdog stopped by an unexpected error.")
        return 1
    finally:
        release_lock(lock_path, acquisition.nonce)

    if result.exit_reason is MonitorExit.CRASH_DETECTED:
        logger.info("Watchdog finished: a crash was detected and recorded.")
    elif result.exit_reason is MonitorExit.LOCK_LOST:
        logger.info("Watchdog finished: another instance took over the watch.")
    elif result.exit_reason is MonitorExit.EDITOR_CLOSED:
        logger.info(
            "Watchdog finished: the editor closed normally (no listener and "
            "no crash marker for %d consecutive polls).",
            result.consecutive_absent_polls,
        )
    else:
        logger.info("Watchdog finished: the requested number of polls was reached.")

    return 0


if __name__ == "__main__":
    sys.exit(main())
