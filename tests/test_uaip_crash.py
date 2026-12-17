# Copyright 2026 Naotsun. Licensed under the MIT License.

"""Unit tests for uaip_crash.py.

Covers the `.crashmarker` presence check, the exact-match crash-directory
search (and specifically that it does not fall for the engine's own
sibling `Diagnostics.txt`), the allowlist-only filter in
summarize_crash_diagnostics() (including the "nothing matched" -> None
case), and the byte / line-count / line-length truncation ceilings.

No network I/O and no real editor: every fixture builds a small
Saved/Crashes/<dir>/CrashDiagnostics.txt tree under tmp_path.
"""

import os
import time
from pathlib import Path

import uaip_crash


def _make_crash_directory(project_root: Path, name: str) -> Path:
    crash_directory = project_root / "Saved" / "Crashes" / name
    crash_directory.mkdir(parents=True, exist_ok=True)
    return crash_directory


# ---------------------------------------------------------------------------
# is_crash_marker_present()
# ---------------------------------------------------------------------------


def test_is_crash_marker_present_true_when_file_exists(tmp_path):
    (tmp_path / uaip_crash.CRASH_MARKER_FILENAME).write_text("", encoding="utf-8")

    assert uaip_crash.is_crash_marker_present(tmp_path) is True


def test_is_crash_marker_present_false_when_file_missing(tmp_path):
    assert uaip_crash.is_crash_marker_present(tmp_path) is False


def test_is_crash_marker_present_false_when_directory_itself_missing(tmp_path):
    assert uaip_crash.is_crash_marker_present(tmp_path / "does-not-exist") is False


# ---------------------------------------------------------------------------
# find_latest_crash_diagnostics() - exact-match search, latest mtime wins.
# ---------------------------------------------------------------------------


def test_find_latest_crash_diagnostics_none_when_crashes_dir_missing(tmp_path):
    assert uaip_crash.find_latest_crash_diagnostics(tmp_path) is None


def test_find_latest_crash_diagnostics_none_when_no_crash_directories(tmp_path):
    (tmp_path / "Saved" / "Crashes").mkdir(parents=True)

    assert uaip_crash.find_latest_crash_diagnostics(tmp_path) is None


def test_find_latest_crash_diagnostics_ignores_files_directly_under_crashes(tmp_path):
    crashes_dir = tmp_path / "Saved" / "Crashes"
    crashes_dir.mkdir(parents=True)
    # A stray file (not a crash directory) sitting next to the real
    # per-crash directories must not raise or be mistaken for one.
    (crashes_dir / "stray-file.txt").write_text("not a directory", encoding="utf-8")

    assert uaip_crash.find_latest_crash_diagnostics(tmp_path) is None


def test_find_latest_crash_diagnostics_does_not_pick_up_engine_diagnostics_txt(tmp_path):
    # UE's own crash reporter writes a sibling file literally named
    # "Diagnostics.txt" in the same crash directory, and it carries the
    # command line, environment variables and call stack of the crashed
    # process. "CrashDiagnostics.txt" ends with the substring
    # "Diagnostics.txt", so a suffix-glob implementation would wrongly
    # match this file too. find_latest_crash_diagnostics() must use exact
    # match and therefore return None here - the manifest UAIP itself
    # writes does not exist in this directory.
    crash_directory = _make_crash_directory(tmp_path, "CrashDir_2026")
    (crash_directory / "Diagnostics.txt").write_text(
        "command line, environment variables, call stack", encoding="utf-8"
    )

    assert uaip_crash.find_latest_crash_diagnostics(tmp_path) is None


def test_find_latest_crash_diagnostics_finds_the_manifest_when_present(tmp_path):
    crash_directory = _make_crash_directory(tmp_path, "CrashDir_2026")
    manifest_path = crash_directory / uaip_crash.CRASH_DIAGNOSTICS_FILENAME
    manifest_path.write_text("CrashMarkerPath: C:/x", encoding="utf-8")

    assert uaip_crash.find_latest_crash_diagnostics(tmp_path) == manifest_path


def test_find_latest_crash_diagnostics_prefers_engine_manifest_over_sibling(tmp_path):
    # Both the UAIP manifest and the engine's own Diagnostics.txt live in
    # the same directory; only the exact-match filename must be returned.
    crash_directory = _make_crash_directory(tmp_path, "CrashDir_2026")
    (crash_directory / "Diagnostics.txt").write_text("engine file", encoding="utf-8")
    manifest_path = crash_directory / uaip_crash.CRASH_DIAGNOSTICS_FILENAME
    manifest_path.write_text("CrashMarkerPath: C:/x", encoding="utf-8")

    assert uaip_crash.find_latest_crash_diagnostics(tmp_path) == manifest_path


def test_find_latest_crash_diagnostics_returns_the_most_recently_modified_one(tmp_path):
    older_directory = _make_crash_directory(tmp_path, "CrashDir_Older")
    newer_directory = _make_crash_directory(tmp_path, "CrashDir_Newer")
    older_manifest = older_directory / uaip_crash.CRASH_DIAGNOSTICS_FILENAME
    newer_manifest = newer_directory / uaip_crash.CRASH_DIAGNOSTICS_FILENAME
    older_manifest.write_text("CrashMarkerPath: C:/old", encoding="utf-8")
    newer_manifest.write_text("CrashMarkerPath: C:/new", encoding="utf-8")

    now = time.time()
    os.utime(older_manifest, (now - 3600, now - 3600))
    os.utime(newer_manifest, (now, now))

    assert uaip_crash.find_latest_crash_diagnostics(tmp_path) == newer_manifest


# ---------------------------------------------------------------------------
# summarize_crash_diagnostics() - allowlist filter.
# ---------------------------------------------------------------------------


def test_summarize_crash_diagnostics_none_when_file_missing(tmp_path):
    assert uaip_crash.summarize_crash_diagnostics(tmp_path / "missing.txt") is None


def test_summarize_crash_diagnostics_keeps_only_allowlisted_lines(tmp_path):
    manifest_path = tmp_path / uaip_crash.CRASH_DIAGNOSTICS_FILENAME
    manifest_path.write_text(
        "\n".join(
            [
                "CrashMarkerPath: C:/Saved/UAIP/.crashmarker",
                "some future field the writer added: unexpected value",
                "SessionMarkerPath: C:/Saved/UAIP/SessionMarker.json",
                "argv: --some-secret-flag",
            ]
        ),
        encoding="utf-8",
    )

    summary = uaip_crash.summarize_crash_diagnostics(manifest_path)

    assert summary is not None
    assert "CrashMarkerPath: C:/Saved/UAIP/.crashmarker" in summary
    assert "SessionMarkerPath: C:/Saved/UAIP/SessionMarker.json" in summary
    assert "some future field the writer added" not in summary
    assert "argv:" not in summary


def test_summarize_crash_diagnostics_none_when_nothing_matches_allowlist(tmp_path):
    manifest_path = tmp_path / uaip_crash.CRASH_DIAGNOSTICS_FILENAME
    manifest_path.write_text(
        "this file was hand-edited\nand contains no known field at all",
        encoding="utf-8",
    )

    assert uaip_crash.summarize_crash_diagnostics(manifest_path) is None


def test_summarize_crash_diagnostics_keeps_indented_paths_under_a_list_header(tmp_path):
    manifest_path = tmp_path / uaip_crash.CRASH_DIAGNOSTICS_FILENAME
    manifest_path.write_text(
        "\n".join(
            [
                "RelevantCrashPaths:",
                "- C:/Saved/Crashes/CrashDir/CrashContext.runtime-xml",
                "- C:/Saved/Crashes/CrashDir/UAIPCrash.log",
                "RelevantLogPaths:",
                "- C:/Saved/Logs/UnrealAIIntegrationPlatform.log",
            ]
        ),
        encoding="utf-8",
    )

    summary = uaip_crash.summarize_crash_diagnostics(manifest_path)

    assert summary is not None
    assert "- C:/Saved/Crashes/CrashDir/CrashContext.runtime-xml" in summary
    assert "- C:/Saved/Crashes/CrashDir/UAIPCrash.log" in summary
    assert "- C:/Saved/Logs/UnrealAIIntegrationPlatform.log" in summary


def test_summarize_crash_diagnostics_drops_indented_lines_once_the_list_ends(tmp_path):
    # A "-" line that appears after the list header's run has ended (i.e.
    # after a non-list line broke the sequence) must not be swept in.
    manifest_path = tmp_path / uaip_crash.CRASH_DIAGNOSTICS_FILENAME
    manifest_path.write_text(
        "\n".join(
            [
                "RelevantCrashPaths:",
                "- C:/Saved/Crashes/CrashDir/CrashContext.runtime-xml",
                "CrashMarkerPath: C:/Saved/UAIP/.crashmarker",
                "- this line looks like a list item but is not under a header",
            ]
        ),
        encoding="utf-8",
    )

    summary = uaip_crash.summarize_crash_diagnostics(manifest_path)

    assert summary is not None
    assert "- C:/Saved/Crashes/CrashDir/CrashContext.runtime-xml" in summary
    assert "CrashMarkerPath: C:/Saved/UAIP/.crashmarker" in summary
    assert "this line looks like a list item but is not under a header" not in summary


def test_summarize_crash_diagnostics_redacts_credential_shaped_content(tmp_path):
    manifest_path = tmp_path / uaip_crash.CRASH_DIAGNOSTICS_FILENAME
    manifest_path.write_text(
        "CrashMarkerPath: token " + ("a" * 32),
        encoding="utf-8",
    )

    summary = uaip_crash.summarize_crash_diagnostics(manifest_path)

    assert summary is not None
    assert "a" * 32 not in summary
    assert "<redacted>" in summary


# ---------------------------------------------------------------------------
# summarize_crash_diagnostics() - byte / line-count / line-length ceilings.
# ---------------------------------------------------------------------------


def test_summarize_crash_diagnostics_truncates_at_the_byte_ceiling(tmp_path):
    manifest_path = tmp_path / uaip_crash.CRASH_DIAGNOSTICS_FILENAME
    # One allowed line, padded well past the byte ceiling so the truncation
    # applied before decoding is the thing actually exercised here.
    oversized_line = "CrashMarkerPath: " + ("x" * (uaip_crash.CRASH_MANIFEST_MAX_BYTES * 2))
    manifest_path.write_text(oversized_line, encoding="utf-8")

    summary = uaip_crash.summarize_crash_diagnostics(manifest_path)

    assert summary is not None
    assert summary.endswith(uaip_crash._TRUNCATION_MARKER)
    # The oversized line itself is additionally bounded by the per-line
    # character ceiling, so the raw byte payload never reaches the caller.
    assert len(summary) < uaip_crash.CRASH_MANIFEST_MAX_BYTES


def test_summarize_crash_diagnostics_truncates_at_the_line_count_ceiling(tmp_path):
    manifest_path = tmp_path / uaip_crash.CRASH_DIAGNOSTICS_FILENAME
    extra_lines = uaip_crash.CRASH_MANIFEST_MAX_LINES + 10
    lines = ["RelevantCrashPaths:"] + [
        f"- C:/Saved/Crashes/CrashDir/File{index}.log" for index in range(extra_lines)
    ]
    manifest_path.write_text("\n".join(lines), encoding="utf-8")

    summary = uaip_crash.summarize_crash_diagnostics(manifest_path)

    assert summary is not None
    assert summary.endswith(uaip_crash._TRUNCATION_MARKER)
    kept_lines = [line for line in summary.splitlines() if line != uaip_crash._TRUNCATION_MARKER]
    assert len(kept_lines) == uaip_crash.CRASH_MANIFEST_MAX_LINES
    assert f"File{extra_lines - 1}.log" not in summary


def test_summarize_crash_diagnostics_truncates_at_the_line_length_ceiling(tmp_path):
    manifest_path = tmp_path / uaip_crash.CRASH_DIAGNOSTICS_FILENAME
    long_value = "z" * (uaip_crash.CRASH_MANIFEST_MAX_LINE_CHARS * 2)
    manifest_path.write_text(f"CrashMarkerPath: {long_value}", encoding="utf-8")

    summary = uaip_crash.summarize_crash_diagnostics(manifest_path)

    assert summary is not None
    assert summary.endswith(uaip_crash._TRUNCATION_MARKER)
    # Every kept line (the truncation marker excluded) must respect the
    # per-line character ceiling.
    for line in summary.splitlines():
        if line == uaip_crash._TRUNCATION_MARKER:
            continue
        assert len(line) <= uaip_crash.CRASH_MANIFEST_MAX_LINE_CHARS


def test_summarize_crash_diagnostics_no_truncation_marker_when_within_all_ceilings(tmp_path):
    manifest_path = tmp_path / uaip_crash.CRASH_DIAGNOSTICS_FILENAME
    manifest_path.write_text(
        "CrashMarkerPath: C:/Saved/UAIP/.crashmarker", encoding="utf-8"
    )

    summary = uaip_crash.summarize_crash_diagnostics(manifest_path)

    assert summary == "CrashMarkerPath: C:/Saved/UAIP/.crashmarker"
