# Copyright 2026 Naotsun. Licensed under the MIT License.

"""
Crash-marker and crash-diagnostics helpers shared by the UAIP tools.

Two independent signals are read here, and neither one is a UE crash report:

  1. The ``.crashmarker`` sentinel file. UAIPWatchdogSupport creates it at
     startup and only removes it on clean shutdown, so its mere presence after
     a run does not by itself mean the editor crashed - see
     ``is_crash_marker_present`` for the rule that makes the signal reliable.
  2. ``CrashDiagnostics.txt``. This is a manifest UAIP itself writes into the
     crash report directory (``CrashDiagnosticsWriter::BuildManifestText`` in
     ``UAIPWatchdogSupport``) - a short, plain-text list of absolute paths
     (crash marker, session marker, the latest crash directory, and the
     relevant crash/log paths inside it). It carries no call stack, no
     command line and no environment variables. The engine's own crash
     reporter writes a *different* file, literally named ``Diagnostics.txt``,
     into the same directory, and that file does carry all of the above -
     see ``find_latest_crash_diagnostics`` for how the two are kept apart.

``summarize_crash_diagnostics`` reads the UAIP manifest defensively even
though UAIP wrote it: the file lives in a directory the editor process last
touched while crashing, so treating its content as untrusted costs nothing
and avoids having a corrupted or unexpectedly large file (through disk
corruption, a hand-edit, or a future format change on the writer side) turn
into an unbounded read or an unredacted dump in a caller's output.
"""

from pathlib import Path

from uaip_validation import redact, sanitize_foreign_text

# Mirrors WatchdogFilePatterns.h. CrashDiagnosticsFilename is "CrashDiagnostics"
# without an extension there; the ".txt" is appended by the engine's
# FCrashContextExtendedWriter::AddString.
CRASH_MARKER_FILENAME = ".crashmarker"
CRASH_DIAGNOSTICS_FILENAME = "CrashDiagnostics.txt"

# Read ceiling for CrashDiagnostics.txt, applied before the file is decoded.
CRASH_MANIFEST_MAX_BYTES = 64 * 1024

# Line-count ceiling applied after the allowlist filter, so it bounds what a
# caller ends up printing rather than the raw file.
CRASH_MANIFEST_MAX_LINES = 50

# Per-line character ceiling, applied last.
CRASH_MANIFEST_MAX_LINE_CHARS = 512

# The manifest UAIP itself writes (CrashDiagnosticsWriter::BuildManifestText).
# A line is only kept if it starts with one of these; everything else is
# dropped rather than passed through. This is what keeps the summariser safe
# even if the writer's format grows new fields later - a future prefix has to
# be added here explicitly before its content starts flowing to callers.
CRASH_MANIFEST_ALLOWED_PREFIXES = (
    "CrashMarkerPath:",
    "SessionMarkerPath:",
    "LatestCrashDirectory:",
    "RelevantCrashPaths:",
    "RelevantLogPaths:",
)

# The two allowed prefixes that introduce an indented list of paths rather
# than carrying their value on the same line. Only the lines directly under
# one of these headers are kept; anything else resets the "inside a list"
# state before the next allowlisted line is seen.
_CRASH_MANIFEST_LIST_PREFIXES = ("RelevantCrashPaths:", "RelevantLogPaths:")

_TRUNCATION_MARKER = "...[truncated]"


def is_crash_marker_present(uaip_dir: Path) -> bool:
    """Report whether ``.crashmarker`` exists in the given UAIP directory.

    UAIPWatchdogSupport writes this file once at startup and deletes it once
    on clean shutdown; a crash leaves it behind because the delete never
    runs. Its age is therefore meaningless on its own - a marker written
    minutes ago by a still-running editor looks identical, on disk, to one
    left behind by a crash an hour ago.

    IMPORTANT: only trust a "present" result as a crash signal when the
    editor's HTTP port has already been confirmed to be not listening (via a
    TCP probe). A live editor cannot be "crashed" no matter how old the
    marker is, so callers must gate this check behind that probe rather than
    polling the marker in isolation. This mirrors the rule uaip_watchdog.py's
    monitor loop already applies before calling its own equivalent check.
    """
    return (uaip_dir / CRASH_MARKER_FILENAME).is_file()


def find_latest_crash_diagnostics(project_root: Path) -> Path | None:
    """Return the most recently modified CrashDiagnostics.txt, or None.

    Searches ``<project_root>/Saved/Crashes/*/CrashDiagnostics.txt`` and
    returns the entry with the latest mtime among the crash directories that
    have one.

    Exact match only - the candidate path is built from the literal
    ``CRASH_DIAGNOSTICS_FILENAME`` for each crash directory rather than
    resolved with a suffix glob such as ``*Diagnostics.txt``. UE's own crash
    reporter writes a sibling file in the same directory literally named
    ``Diagnostics.txt``, carrying the command line, environment variables and
    call stack of the crashed process. Because "CrashDiagnostics.txt" also
    ends with the substring "Diagnostics.txt", a suffix glob would silently
    pick that file up as well and hand a caller far more than the small,
    UAIP-authored manifest this function exists to locate.
    """
    crashes_dir = project_root / "Saved" / "Crashes"

    try:
        crash_directories = [entry for entry in crashes_dir.iterdir() if entry.is_dir()]
    except OSError:
        return None

    latest_path: Path | None = None
    latest_mtime = float("-inf")
    for crash_directory in crash_directories:
        candidate = crash_directory / CRASH_DIAGNOSTICS_FILENAME
        try:
            mtime = candidate.stat().st_mtime
        except OSError:
            continue
        if not candidate.is_file():
            continue

        if mtime > latest_mtime:
            latest_mtime = mtime
            latest_path = candidate

    return latest_path


def summarize_crash_diagnostics(path: Path) -> str | None:
    """Read CrashDiagnostics.txt and return a bounded, redacted summary.

    Applies four defences, in order:

      1. Byte ceiling - at most ``CRASH_MANIFEST_MAX_BYTES`` are ever read
         from disk, before anything else happens.
      2. Allowlist filter - only lines starting with one of
         ``CRASH_MANIFEST_ALLOWED_PREFIXES`` are kept, along with the
         indented path lines directly under ``RelevantCrashPaths:`` /
         ``RelevantLogPaths:``. Every other line is dropped, unconditionally.
         If nothing in the file matches the allowlist, this returns None
         rather than an empty-looking success - a caller should treat that
         the same as "no diagnostics available" and log the path only.
      3. Line-count ceiling - at most ``CRASH_MANIFEST_MAX_LINES`` allowed
         lines are kept.
      4. Per-line character ceiling - each kept line is bounded to
         ``CRASH_MANIFEST_MAX_LINE_CHARS`` via
         ``uaip_validation.sanitize_foreign_text``, which also strips control
         characters so a path segment cannot move the reader's cursor around
         in a terminal.

    The byte ceiling is a denial-of-service guard, not a confidentiality
    guard - it exists so an unexpectedly huge file cannot be pulled into
    memory whole. Confidentiality is the allowlist's job: only the five
    fields ``CrashDiagnosticsWriter::BuildManifestText`` is known to emit are
    ever passed through, and the final ``uaip_validation.redact`` pass masks
    any credential-shaped text that ends up inside one of them regardless.

    Returns None when the file cannot be read (missing, permission denied,
    or any other OSError) or when nothing in it matches the allowlist.
    """
    try:
        with path.open("rb") as handle:
            raw_bytes = handle.read(CRASH_MANIFEST_MAX_BYTES + 1)
    except OSError:
        return None

    bytes_truncated = len(raw_bytes) > CRASH_MANIFEST_MAX_BYTES
    if bytes_truncated:
        raw_bytes = raw_bytes[:CRASH_MANIFEST_MAX_BYTES]

    text = raw_bytes.decode("utf-8", errors="replace")

    allowed_lines: list[str] = []
    inside_list = False
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        if line.startswith(_CRASH_MANIFEST_LIST_PREFIXES):
            allowed_lines.append(line)
            inside_list = True
            continue

        if line.startswith(CRASH_MANIFEST_ALLOWED_PREFIXES):
            allowed_lines.append(line)
            inside_list = False
            continue

        if inside_list and line.startswith("-"):
            allowed_lines.append(line)
            continue

        inside_list = False

    if not allowed_lines:
        return None

    lines_truncated = len(allowed_lines) > CRASH_MANIFEST_MAX_LINES
    if lines_truncated:
        allowed_lines = allowed_lines[:CRASH_MANIFEST_MAX_LINES]

    line_chars_truncated = any(len(line) > CRASH_MANIFEST_MAX_LINE_CHARS for line in allowed_lines)
    # sanitize_foreign_text also strips control characters, independent of the
    # length check above - a path segment should never be able to move a
    # terminal's cursor around just because it happens to fit the length cap.
    bounded_lines = [
        sanitize_foreign_text(line, max_chars=CRASH_MANIFEST_MAX_LINE_CHARS)
        for line in allowed_lines
    ]

    summary = "\n".join(bounded_lines)
    if bytes_truncated or lines_truncated or line_chars_truncated:
        summary += f"\n{_TRUNCATION_MARKER}"

    return redact(summary)
