# Copyright 2026 Naotsun. Licensed under the MIT License.

"""Unit tests for launch_editor.py.

Covers find_uproject()'s "exactly one .uproject" rule (shared with
exec.py's own resolve_project_root() through uaip_project_root.py: zero or
two-or-more matches both fail rather than silently picking the first one),
the editor-path input-validation and resolution-result contracts
(classify_engine_association()'s two accepted forms plus the explicit
traversal check, and validate_engine_layout()'s three-step verification of a
resolved executable path), _build_watchdog_argv()'s host validation and its
own share of the token-leak-guard invariants (no 32-hex digest in the
assembled argv; no execution path here ever opens a token file), the poll()
three-way outcome that spawn_watchdog() turns into a report line, and
the judgement order (_resolve_existing_instance() /
_report_verified_instance()) - the decision of whether to launch a new editor
at all, driven by uaip_paths.verify_instance_proof() rather than a bare status
line.

No registry access and no real subprocess: find_editor_path() is exercised
through a monkeypatched _candidate_executables() so the search never touches
winreg, and spawn_watchdog() is exercised with subprocess.Popen replaced by a
fake process object. verify_instance_proof() itself is scripted directly
(never through a fake HTTP transport) for every test in this file: its own
network boundary and fail-closed contract are exercised exhaustively by
test_uaip_paths.py, and re-deriving that here under a different name would
only duplicate it.
"""

from __future__ import annotations

import builtins
import ctypes
import json
import re
import sys
import types
from pathlib import Path

import pytest

import launch_editor as L
import uaip_launch_record
import uaip_paths
import uaip_probe as P
import uaip_validation as V

# ---------------------------------------------------------------------------
# Shared fixtures.
# ---------------------------------------------------------------------------


def _write_uproject(tmp_path: Path, engine_association: str = "5.8") -> Path:
    """Write a minimal .uproject descriptor and return its path."""
    uproject_path = tmp_path / "Test.uproject"
    uproject_path.write_text(
        json.dumps({"EngineAssociation": engine_association}), encoding="utf-8"
    )
    return uproject_path


def _make_valid_engine_tree(root: Path, major: int, minor: int) -> Path:
    """Build a well-formed engine installation under `root` and return the exe."""
    binaries_dir = root / "Engine" / "Binaries" / "Win64"
    binaries_dir.mkdir(parents=True)
    executable = binaries_dir / L.EDITOR_EXECUTABLE_NAME
    executable.write_bytes(b"")

    build_dir = root / "Engine" / "Build"
    build_dir.mkdir(parents=True)
    (build_dir / "Build.version").write_text(
        json.dumps({"MajorVersion": major, "MinorVersion": minor}), encoding="utf-8"
    )
    return executable


def _make_wrong_layout_tree(root: Path) -> Path:
    """Build an executable whose parent directories are not Engine/Binaries/Win64."""
    bin_dir = root / "Bin"
    bin_dir.mkdir(parents=True)
    executable = bin_dir / L.EDITOR_EXECUTABLE_NAME
    executable.write_bytes(b"")
    return executable


class _FakeRegistryKey:
    """Double of the context-managed object winreg.OpenKey() returns."""

    def __init__(self, hive, key_path: str) -> None:
        self.hive = hive
        self.key_path = key_path

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        del exc_type, exc, tb
        return False


class _FakeWinReg:
    """Double of the winreg module surface `_candidate_executables` reads.

    `values` maps (hive, key_path, value_name) to (value, value_type), the
    same shape winreg.QueryValueEx() returns. A missing entry raises OSError,
    matching a registry key or value that does not exist.
    """

    HKEY_LOCAL_MACHINE = "HKLM"
    HKEY_CURRENT_USER = "HKCU"
    REG_SZ = 1
    REG_DWORD = 4

    def __init__(self, values: dict) -> None:
        self._values = values

    def OpenKey(self, hive, key_path):
        return _FakeRegistryKey(hive, key_path)

    def QueryValueEx(self, key: _FakeRegistryKey, value_name: str):
        entry = self._values.get((key.hive, key.key_path, value_name))
        if entry is None:
            raise OSError("registry value not found")
        return entry


# ---------------------------------------------------------------------------
# EDITOR_HOST - the literal loopback address this script launches and polls.
# ---------------------------------------------------------------------------


def test_editor_host_is_the_literal_ipv4_loopback_address():
    # Not "localhost": resolving it tries the IPv6 loopback (::1) first,
    # which a real editor never answers on, costing a refused-connection
    # retry on every poll this script makes while waiting for the editor.
    assert L.EDITOR_HOST == "127.0.0.1"


# ---------------------------------------------------------------------------
# classify_engine_association() - input validation.
# ---------------------------------------------------------------------------


def test_classify_engine_association_accepts_plain_version_notation():
    assert L.classify_engine_association("5.8") is L.AssociationKind.VERSION


def test_classify_engine_association_accepts_version_with_full_charset():
    assert L.classify_engine_association("5.8.1-beta_2") is L.AssociationKind.VERSION


def test_classify_engine_association_accepts_source_build_guid():
    guid = "{0A1B2C3D-4E5F-6071-8293-A4B5C6D7E8F9}"
    assert L.classify_engine_association(guid) is L.AssociationKind.SOURCE_BUILD


def test_classify_engine_association_rejects_bare_traversal():
    with pytest.raises(SystemExit) as exc_info:
        L.classify_engine_association("..")
    assert exc_info.value.code == V.EXIT_INVALID_ARGUMENTS


def test_classify_engine_association_rejects_single_dot():
    with pytest.raises(SystemExit) as exc_info:
        L.classify_engine_association(".")
    assert exc_info.value.code == V.EXIT_INVALID_ARGUMENTS


def test_classify_engine_association_rejects_embedded_traversal():
    # The character-class pattern alone would accept "a..b" (its '.' is a
    # literal), which is exactly why the explicit '..' check exists.
    with pytest.raises(SystemExit) as exc_info:
        L.classify_engine_association("a..b")
    assert exc_info.value.code == V.EXIT_INVALID_ARGUMENTS


def test_classify_engine_association_rejects_path_separator():
    with pytest.raises(SystemExit) as exc_info:
        L.classify_engine_association("5.8/../etc")
    assert exc_info.value.code == V.EXIT_INVALID_ARGUMENTS


def test_classify_engine_association_rejects_malformed_guid():
    with pytest.raises(SystemExit) as exc_info:
        L.classify_engine_association("{not-a-guid}")
    assert exc_info.value.code == V.EXIT_INVALID_ARGUMENTS


# ---------------------------------------------------------------------------
# find_uproject() - exactly one .uproject is required, matching exec.py's own
# resolve_project_root(). Zero or two-or-
# more must both fail rather than silently picking the first match.
# ---------------------------------------------------------------------------


def test_find_uproject_returns_the_single_match(tmp_path):
    uproject_path = _write_uproject(tmp_path, "5.8")

    result = L.find_uproject(str(tmp_path))

    assert result == str(uproject_path).replace("\\", "/")


def test_find_uproject_rejects_zero_matches(tmp_path):
    with pytest.raises(SystemExit) as exc_info:
        L.find_uproject(str(tmp_path))
    assert exc_info.value.code == V.EXIT_INVALID_ARGUMENTS


def test_find_uproject_rejects_two_or_more_matches(tmp_path):
    (tmp_path / "First.uproject").write_text(
        json.dumps({"EngineAssociation": "5.8"}), encoding="utf-8"
    )
    (tmp_path / "Second.uproject").write_text(
        json.dumps({"EngineAssociation": "5.8"}), encoding="utf-8"
    )

    with pytest.raises(SystemExit) as exc_info:
        L.find_uproject(str(tmp_path))
    assert exc_info.value.code == V.EXIT_INVALID_ARGUMENTS


def test_find_uproject_names_every_match_found_on_a_collision(tmp_path, capsys):
    (tmp_path / "First.uproject").write_text(
        json.dumps({"EngineAssociation": "5.8"}), encoding="utf-8"
    )
    (tmp_path / "Second.uproject").write_text(
        json.dumps({"EngineAssociation": "5.8"}), encoding="utf-8"
    )

    with pytest.raises(SystemExit):
        L.find_uproject(str(tmp_path))

    err = capsys.readouterr().err
    assert "First.uproject" in err
    assert "Second.uproject" in err


# ---------------------------------------------------------------------------
# read_engine_association().
# ---------------------------------------------------------------------------


def test_read_engine_association_returns_the_value(tmp_path):
    uproject_path = _write_uproject(tmp_path, "5.8")
    assert L.read_engine_association(str(uproject_path)) == "5.8"


def test_read_engine_association_rejects_missing_key(tmp_path):
    uproject_path = tmp_path / "Test.uproject"
    uproject_path.write_text(json.dumps({}), encoding="utf-8")

    with pytest.raises(SystemExit) as exc_info:
        L.read_engine_association(str(uproject_path))
    assert exc_info.value.code == V.EXIT_INVALID_ARGUMENTS


# ---------------------------------------------------------------------------
# validate_engine_layout() - resolution-result verification.
# ---------------------------------------------------------------------------


def test_validate_engine_layout_accepts_a_matching_installation(tmp_path):
    executable = _make_valid_engine_tree(tmp_path, 5, 8)
    # Must not raise.
    L.validate_engine_layout(executable, "5.8", L.AssociationKind.VERSION)


def test_validate_engine_layout_rejects_wrong_directory_tail(tmp_path):
    executable = _make_wrong_layout_tree(tmp_path)

    with pytest.raises(SystemExit) as exc_info:
        L.validate_engine_layout(executable, "5.8", L.AssociationKind.VERSION)
    assert exc_info.value.code == V.EXIT_INVALID_ARGUMENTS


def test_validate_engine_layout_rejects_missing_build_version(tmp_path):
    binaries_dir = tmp_path / "Engine" / "Binaries" / "Win64"
    binaries_dir.mkdir(parents=True)
    executable = binaries_dir / L.EDITOR_EXECUTABLE_NAME
    executable.write_bytes(b"")

    with pytest.raises(SystemExit) as exc_info:
        L.validate_engine_layout(executable, "5.8", L.AssociationKind.VERSION)
    assert exc_info.value.code == V.EXIT_INVALID_ARGUMENTS


def test_validate_engine_layout_rejects_version_mismatch(tmp_path):
    executable = _make_valid_engine_tree(tmp_path, 5, 7)

    with pytest.raises(SystemExit) as exc_info:
        L.validate_engine_layout(executable, "5.8", L.AssociationKind.VERSION)
    assert exc_info.value.code == V.EXIT_INVALID_ARGUMENTS


def test_validate_engine_layout_rejects_non_numeric_build_version_fields(tmp_path):
    binaries_dir = tmp_path / "Engine" / "Binaries" / "Win64"
    binaries_dir.mkdir(parents=True)
    executable = binaries_dir / L.EDITOR_EXECUTABLE_NAME
    executable.write_bytes(b"")
    build_dir = tmp_path / "Engine" / "Build"
    build_dir.mkdir(parents=True)
    # bool is a subclass of int; explicitly rejected so True cannot pass as
    # major version 1.
    (build_dir / "Build.version").write_text(
        json.dumps({"MajorVersion": True, "MinorVersion": 8}), encoding="utf-8"
    )

    with pytest.raises(SystemExit) as exc_info:
        L.validate_engine_layout(executable, "5.8", L.AssociationKind.VERSION)
    assert exc_info.value.code == V.EXIT_INVALID_ARGUMENTS


def test_validate_engine_layout_source_build_skips_the_version_check(tmp_path):
    # A source-build association carries no version notation to compare
    # against, so step 3 is skipped entirely - even a Build.version that
    # carries neither field must not be rejected.
    binaries_dir = tmp_path / "Engine" / "Binaries" / "Win64"
    binaries_dir.mkdir(parents=True)
    executable = binaries_dir / L.EDITOR_EXECUTABLE_NAME
    executable.write_bytes(b"")
    build_dir = tmp_path / "Engine" / "Build"
    build_dir.mkdir(parents=True)
    (build_dir / "Build.version").write_text(
        json.dumps({"unrelated": "data"}), encoding="utf-8"
    )

    guid = "{0A1B2C3D-4E5F-6071-8293-A4B5C6D7E8F9}"
    # Must not raise.
    L.validate_engine_layout(executable, guid, L.AssociationKind.SOURCE_BUILD)


# ---------------------------------------------------------------------------
# find_editor_path() - the search does not fall back past an existing,
# invalid candidate (the anti-silent-fallback rule from its own docstring).
# ---------------------------------------------------------------------------


def test_find_editor_path_returns_the_first_valid_candidate(tmp_path, monkeypatch):
    uproject_path = _write_uproject(tmp_path, "5.8")
    executable = _make_valid_engine_tree(tmp_path / "engine", 5, 8)

    def _fake_candidates(version, kind, allow_drive_scan, searched):
        del version, kind, allow_drive_scan
        searched.append("fake source")
        yield executable

    monkeypatch.setattr(L, "_candidate_executables", _fake_candidates)

    result = L.find_editor_path(str(uproject_path), allow_drive_scan=False)
    assert result == str(executable).replace("\\", "/")


def test_find_editor_path_does_not_fall_back_past_an_invalid_existing_candidate(
    tmp_path, monkeypatch
):
    uproject_path = _write_uproject(tmp_path, "5.8")
    invalid_executable = _make_wrong_layout_tree(tmp_path / "bad")
    valid_executable = _make_valid_engine_tree(tmp_path / "good", 5, 8)

    def _fake_candidates(version, kind, allow_drive_scan, searched):
        del version, kind, allow_drive_scan
        searched.append("bad")
        yield invalid_executable
        searched.append("good")
        yield valid_executable

    monkeypatch.setattr(L, "_candidate_executables", _fake_candidates)

    with pytest.raises(SystemExit) as exc_info:
        L.find_editor_path(str(uproject_path), allow_drive_scan=False)
    assert exc_info.value.code == V.EXIT_INVALID_ARGUMENTS


def test_find_editor_path_fails_when_no_candidate_exists(tmp_path, monkeypatch):
    uproject_path = _write_uproject(tmp_path, "5.8")

    def _fake_candidates(version, kind, allow_drive_scan, searched):
        del version, kind, allow_drive_scan
        searched.append("nowhere")
        yield tmp_path / "does-not-exist" / "UnrealEditor.exe"

    monkeypatch.setattr(L, "_candidate_executables", _fake_candidates)

    with pytest.raises(SystemExit) as exc_info:
        L.find_editor_path(str(uproject_path), allow_drive_scan=False)
    assert exc_info.value.code == V.EXIT_INVALID_ARGUMENTS


# ---------------------------------------------------------------------------
# _candidate_executables() - drive-scan opt-in, and the registry -> Program
# Files -> drives search order. This is the guard against an AI agent (or a
# planted executable) steering resolution at an arbitrary, unvetted engine.
# ---------------------------------------------------------------------------


def test_candidate_executables_skips_drive_scan_when_not_opted_in(monkeypatch):
    monkeypatch.setattr(L, "_import_winreg", lambda: _FakeWinReg({}))

    def _forbidden():
        raise AssertionError("fixed drives must not be scanned without opt-in")

    monkeypatch.setattr(L, "_fixed_drives", _forbidden)

    searched: list[str] = []
    candidates = list(
        L._candidate_executables("5.8", L.AssociationKind.VERSION, False, searched)
    )

    assert candidates == []
    assert any("not searched" in entry for entry in searched)


def test_candidate_executables_scans_fixed_drives_only_when_opted_in(monkeypatch):
    monkeypatch.setattr(L, "_import_winreg", lambda: _FakeWinReg({}))
    monkeypatch.setattr(L, "_fixed_drives", lambda: ["D:", "E:"])

    searched: list[str] = []
    candidates = list(
        L._candidate_executables("5.8", L.AssociationKind.VERSION, True, searched)
    )

    assert [str(c) for c in candidates] == [
        str(Path("D:/") / L.LAUNCHER_DIRECTORY / "UE_5.8" / L.EDITOR_BINARY_RELATIVE),
        str(Path("E:/") / L.LAUNCHER_DIRECTORY / "UE_5.8" / L.EDITOR_BINARY_RELATIVE),
    ]
    assert not any("not searched" in entry for entry in searched)


def test_candidate_executables_search_order_is_registry_then_program_files_then_drives(
    monkeypatch,
):
    fake_winreg = _FakeWinReg(
        {
            ("HKLM", rf"{L.INSTALLED_ENGINE_KEY}\5.8", L.INSTALLED_ENGINE_VALUE): (
                r"C:\FromHklm", _FakeWinReg.REG_SZ,
            ),
            ("HKCU", rf"{L.INSTALLED_ENGINE_KEY}\5.8", L.INSTALLED_ENGINE_VALUE): (
                r"C:\FromHkcu", _FakeWinReg.REG_SZ,
            ),
            ("HKLM", L.PROGRAM_FILES_KEY, L.PROGRAM_FILES_VALUE): (
                r"C:\Program Files", _FakeWinReg.REG_SZ,
            ),
        }
    )
    monkeypatch.setattr(L, "_import_winreg", lambda: fake_winreg)
    monkeypatch.setattr(L, "_fixed_drives", lambda: ["D:"])

    searched: list[str] = []
    candidates = list(
        L._candidate_executables("5.8", L.AssociationKind.VERSION, True, searched)
    )

    assert [str(c) for c in candidates] == [
        str(Path(r"C:\FromHklm") / L.EDITOR_BINARY_RELATIVE),
        str(Path(r"C:\FromHkcu") / L.EDITOR_BINARY_RELATIVE),
        str(
            Path(r"C:\Program Files") / L.LAUNCHER_DIRECTORY / "UE_5.8"
            / L.EDITOR_BINARY_RELATIVE
        ),
        str(Path("D:/") / L.LAUNCHER_DIRECTORY / "UE_5.8" / L.EDITOR_BINARY_RELATIVE),
    ]


def test_candidate_executables_discards_a_program_files_value_of_the_wrong_type(
    monkeypatch,
):
    # REG_DWORD (or anything other than REG_SZ) must be discarded rather than
    # coerced, and the discard must not fall back to reading an environment
    # variable in its place - _read_registry_string() never touches os.environ.
    fake_winreg = _FakeWinReg(
        {
            ("HKLM", L.PROGRAM_FILES_KEY, L.PROGRAM_FILES_VALUE): (
                1234, _FakeWinReg.REG_DWORD,
            ),
        }
    )
    monkeypatch.setattr(L, "_import_winreg", lambda: fake_winreg)
    monkeypatch.setenv("ProgramFiles", r"C:\DecoyFromEnvironment")
    monkeypatch.setenv("ProgramFilesDir", r"C:\AlsoADecoyFromEnvironment")

    searched: list[str] = []
    candidates = list(
        L._candidate_executables("5.8", L.AssociationKind.VERSION, False, searched)
    )

    assert candidates == []


# ---------------------------------------------------------------------------
# _fixed_drives() - only fixed local disks, minus the system drive.
# ---------------------------------------------------------------------------


def test_fixed_drives_excludes_the_system_drive_and_non_fixed_drives(monkeypatch):
    monkeypatch.setenv("SystemDrive", "C:")
    fixed_roots = {"C:", "D:", "Z:"}

    def _fake_get_drive_type(root):
        return L.DRIVE_FIXED if root.rstrip("\\") in fixed_roots else 0

    fake_kernel32 = types.SimpleNamespace(GetDriveTypeW=_fake_get_drive_type)
    fake_windll = types.SimpleNamespace(kernel32=fake_kernel32)
    monkeypatch.setattr(ctypes, "windll", fake_windll, raising=False)

    drives = L._fixed_drives()

    assert "C:" not in drives
    assert set(drives) == {"D:", "Z:"}


# ---------------------------------------------------------------------------
# _report_resolution_failure() - what the operator and an AI agent each see
# when no engine could be resolved.
# ---------------------------------------------------------------------------


def test_report_resolution_failure_lists_every_searched_location(capsys):
    with pytest.raises(SystemExit) as exc_info:
        L._report_resolution_failure(
            "5.8", False, [r"HKLM\Foo -> Bar", r"HKCU\Foo -> Bar"]
        )
    assert exc_info.value.code == V.EXIT_INVALID_ARGUMENTS

    err = capsys.readouterr().err
    assert r"HKLM\Foo -> Bar" in err
    assert r"HKCU\Foo -> Bar" in err


def test_report_resolution_failure_tells_ai_agents_not_to_auto_retry(capsys):
    with pytest.raises(SystemExit):
        L._report_resolution_failure("5.8", False, [])

    err = capsys.readouterr().err
    assert "AI agents" in err
    assert "do not add --allow-drive-scan and re-run" in err


def test_report_resolution_failure_omits_the_ai_note_once_drive_scan_was_already_allowed(
    capsys,
):
    # The note refuses an opt-in that was never taken; once the caller already
    # passed --allow-drive-scan, refusing it again would be nonsensical.
    with pytest.raises(SystemExit):
        L._report_resolution_failure("5.8", True, [])

    err = capsys.readouterr().err
    assert "AI agents" not in err


# ---------------------------------------------------------------------------
# _build_watchdog_argv(): host validation, structure, and the no-token-leak
# canary (nothing on this command line may resemble a token).
# ---------------------------------------------------------------------------


def test_build_watchdog_argv_returns_the_expected_shape(tmp_path):
    argv = L._build_watchdog_argv(str(tmp_path), "localhost", 8765)

    assert argv.interpreter_argv[0] == sys.executable
    assert "-E" in argv.interpreter_argv
    assert "-s" in argv.interpreter_argv
    assert "-I" not in argv.interpreter_argv
    assert argv.script_path.endswith(L.WATCHDOG_SCRIPT_FILENAME)
    assert argv.script_argv == [
        "--host", "localhost",
        "--port", "8765",
        "--project-root", str(tmp_path),
        "--mode", L.WATCHDOG_MODE,
    ]


def test_build_watchdog_argv_rejects_a_non_loopback_host(tmp_path):
    with pytest.raises(SystemExit) as exc_info:
        L._build_watchdog_argv(str(tmp_path), "evil.example.com", 8765)
    assert exc_info.value.code == V.EXIT_INVALID_ARGUMENTS


def test_build_watchdog_argv_never_embeds_a_32_hex_digest(tmp_path):
    # A canary against a future change that puts a token or nonce on this
    # command line: nothing here should ever look like a 32-hex identifier.
    argv = L._build_watchdog_argv(str(tmp_path), "localhost", 8765)
    flattened = " ".join([*argv.interpreter_argv, argv.script_path, *argv.script_argv])
    assert re.search(r"\b[0-9A-Fa-f]{32}\b", flattened) is None


# ---------------------------------------------------------------------------
# poll() three-way outcome, as turned into a report line.
# ---------------------------------------------------------------------------


def test_report_watchdog_outcome_none_is_info_monitoring_started(capsys, tmp_path):
    L._report_watchdog_outcome(None, 4321, str(tmp_path))

    out = capsys.readouterr().out
    assert "INFO: Monitoring started (pid 4321)." in out


def test_report_watchdog_outcome_zero_is_info_not_a_warning(capsys, tmp_path):
    # A losing instance standing down cleanly is a correct outcome, not a
    # failure - this must never be reported as a WARNING.
    L._report_watchdog_outcome(0, 4321, str(tmp_path))

    out = capsys.readouterr().out
    assert "INFO:" in out
    assert "already watching" in out
    assert "WARNING" not in out


def test_report_watchdog_outcome_nonzero_is_a_warning_with_the_exit_code(capsys, tmp_path):
    L._report_watchdog_outcome(7, 4321, str(tmp_path))

    out = capsys.readouterr().out
    assert "WARNING: The monitor exited immediately with code 7." in out


# ---------------------------------------------------------------------------
# _resolve_existing_instance() / _report_verified_instance(): the
# judgement order, steps 1-2. Readiness comes from
# uaip_paths.verify_instance_proof() rather than a bare status line, so every
# test here scripts that function directly instead of the network boundary
# underneath it - verify_instance_proof()'s own contract (never sends a
# credential, fails closed on every malformed response) is exercised by
# test_uaip_paths.py, and re-deriving it through a fake HTTP transport here
# would only test that module a second time under a different name.
# ---------------------------------------------------------------------------


def _ok_result(mode: str = "FullHTTP", detail: str = "verified"):
    return uaip_paths.InstanceProofResult(
        ok=True, failure=None, mode=mode, auth_required=True, detail=detail
    )


def _fail_result(
    failure=uaip_paths.InstanceProofFailure.UNREACHABLE, detail: str = "unreachable"
):
    return uaip_paths.InstanceProofResult(
        ok=False, failure=failure, mode=None, auth_required=None, detail=detail
    )


def test_resolve_existing_instance_true_when_verified_full_http(monkeypatch, capsys):
    monkeypatch.setattr(
        uaip_paths, "verify_instance_proof", lambda host, port, root: _ok_result()
    )

    assert L._resolve_existing_instance(
        "localhost", 8765, Path("."), enable_scenario_requested=False
    ) is True
    out = capsys.readouterr().out
    assert "already answering on port 8765" in out
    assert "WARNING" not in out


def test_resolve_existing_instance_warns_when_scenario_requested_on_a_running_editor(
    monkeypatch, capsys
):
    monkeypatch.setattr(
        uaip_paths, "verify_instance_proof", lambda host, port, root: _ok_result()
    )

    assert L._resolve_existing_instance(
        "localhost", 8765, Path("."), enable_scenario_requested=True
    ) is True
    out = capsys.readouterr().out
    assert "WARNING" in out
    assert "--enable-scenario" in out


def test_resolve_existing_instance_rejects_a_verified_mcp_only_editor(monkeypatch):
    monkeypatch.setattr(
        uaip_paths,
        "verify_instance_proof",
        lambda host, port, root: _ok_result(mode="MCPOnly"),
    )

    with pytest.raises(SystemExit) as exc_info:
        L._resolve_existing_instance(
            "localhost", 8765, Path("."), enable_scenario_requested=False
        )
    assert exc_info.value.code == V.EXIT_INVALID_ARGUMENTS


def test_resolve_existing_instance_rejects_mcp_only_with_a_distinct_message(
    monkeypatch, capsys
):
    monkeypatch.setattr(
        uaip_paths,
        "verify_instance_proof",
        lambda host, port, root: _ok_result(mode="MCPOnly"),
    )

    with pytest.raises(SystemExit):
        L._resolve_existing_instance(
            "localhost", 8765, Path("."), enable_scenario_requested=False
        )
    err = capsys.readouterr().err
    assert "MCP-only" in err
    assert "HTTP API" in err


def test_resolve_existing_instance_retries_once_when_port_accepts_tcp(monkeypatch):
    results = iter([_fail_result(), _ok_result()])
    calls = []

    monkeypatch.setattr(
        uaip_paths, "verify_instance_proof", lambda host, port, root: next(results)
    )
    monkeypatch.setattr(P, "probe_tcp", lambda host, port: True)
    monkeypatch.setattr(L.time, "sleep", lambda seconds: calls.append(seconds))

    assert L._resolve_existing_instance(
        "localhost", 8765, Path("."), enable_scenario_requested=False
    ) is True
    assert calls == [L.EXISTING_INSTANCE_RETRY_DELAY_SECONDS]


def test_resolve_existing_instance_gives_up_after_the_retry_still_fails(monkeypatch):
    monkeypatch.setattr(
        uaip_paths, "verify_instance_proof", lambda host, port, root: _fail_result()
    )
    monkeypatch.setattr(P, "probe_tcp", lambda host, port: True)
    monkeypatch.setattr(L.time, "sleep", lambda seconds: None)

    with pytest.raises(SystemExit) as exc_info:
        L._resolve_existing_instance(
            "localhost", 8765, Path("."), enable_scenario_requested=False
        )
    assert exc_info.value.code == V.EXIT_INVALID_ARGUMENTS


def test_resolve_existing_instance_proceeds_to_launch_when_nothing_is_listening(
    monkeypatch,
):
    sleep_calls = []
    monkeypatch.setattr(
        uaip_paths, "verify_instance_proof", lambda host, port, root: _fail_result()
    )
    monkeypatch.setattr(P, "probe_tcp", lambda host, port: False)
    monkeypatch.setattr(L.time, "sleep", lambda seconds: sleep_calls.append(seconds))

    assert L._resolve_existing_instance(
        "localhost", 8765, Path("."), enable_scenario_requested=False
    ) is False
    # No retry: nothing accepted a connection, so there is nothing to wait for.
    assert sleep_calls == []


def test_resolve_existing_instance_proceeds_to_launch_when_tcp_is_undecidable(
    monkeypatch,
):
    monkeypatch.setattr(
        uaip_paths, "verify_instance_proof", lambda host, port, root: _fail_result()
    )
    monkeypatch.setattr(P, "probe_tcp", lambda host, port: None)

    assert L._resolve_existing_instance(
        "localhost", 8765, Path("."), enable_scenario_requested=False
    ) is False


# ---------------------------------------------------------------------------
# _resolve_default_port_conflict(): an extension to the judgement
# order above. Called only when --port was not given and the resolved port
# differs from uaip_paths.DEFAULT_EDITOR_PORT, so a stale launch record
# pointing at a port nothing is listening on cannot hide a same-project
# editor - possibly MCP-only - already running on the well-known default
# port. Unlike _resolve_existing_instance(), a verification failure here is
# never escalated to _fail() or retried: this function is not about to
# launch anything on the default port, so an unrelated program (or nothing)
# sitting there must not block a launch on a different, already-resolved
# port.
# ---------------------------------------------------------------------------


def test_resolve_default_port_conflict_true_when_verified_full_http(
    monkeypatch, capsys
):
    monkeypatch.setattr(
        uaip_paths, "verify_instance_proof", lambda host, port, root: _ok_result()
    )

    assert L._resolve_default_port_conflict(
        "localhost", 18765, Path("."), enable_scenario_requested=False
    ) is True
    out = capsys.readouterr().out
    assert "18765" in out
    assert f"default port {uaip_paths.DEFAULT_EDITOR_PORT}" in out
    assert "WARNING" not in out


def test_resolve_default_port_conflict_warns_when_scenario_requested(
    monkeypatch, capsys
):
    monkeypatch.setattr(
        uaip_paths, "verify_instance_proof", lambda host, port, root: _ok_result()
    )

    assert L._resolve_default_port_conflict(
        "localhost", 18765, Path("."), enable_scenario_requested=True
    ) is True
    out = capsys.readouterr().out
    assert "WARNING" in out
    assert "--enable-scenario" in out


def test_resolve_default_port_conflict_rejects_a_verified_mcp_only_editor(monkeypatch):
    monkeypatch.setattr(
        uaip_paths,
        "verify_instance_proof",
        lambda host, port, root: _ok_result(mode="MCPOnly"),
    )

    with pytest.raises(SystemExit) as exc_info:
        L._resolve_default_port_conflict(
            "localhost", 18765, Path("."), enable_scenario_requested=False
        )
    assert exc_info.value.code == V.EXIT_INVALID_ARGUMENTS


def test_resolve_default_port_conflict_names_both_ports_on_mcp_only(
    monkeypatch, capsys
):
    monkeypatch.setattr(
        uaip_paths,
        "verify_instance_proof",
        lambda host, port, root: _ok_result(mode="MCPOnly"),
    )

    with pytest.raises(SystemExit):
        L._resolve_default_port_conflict(
            "localhost", 18765, Path("."), enable_scenario_requested=False
        )
    err = capsys.readouterr().err
    assert "18765" in err
    assert f"default port {uaip_paths.DEFAULT_EDITOR_PORT}" in err
    assert "MCP-only" in err
    assert "HTTP API" in err


def test_resolve_default_port_conflict_false_when_verification_fails_control(
    monkeypatch,
):
    # An unrelated program (or anything that never verifies) on the default
    # port is not this project's editor. Unlike _resolve_existing_instance()
    # at the port it is about to launch on, this must not be treated as
    # suspicious - there is simply nothing here to refuse, and main()
    # proceeds to launch on the resolved port. This is the contrast case for
    # the two tests above: same shape of input, opposite outcome.
    monkeypatch.setattr(
        uaip_paths, "verify_instance_proof", lambda host, port, root: _fail_result()
    )

    assert L._resolve_default_port_conflict(
        "localhost", 18765, Path("."), enable_scenario_requested=False
    ) is False


def test_resolve_default_port_conflict_does_not_retry_on_tcp_accept(monkeypatch):
    # Deliberate contrast with _resolve_existing_instance()'s retry: this
    # function must never probe TCP or sleep at all - a verification failure
    # here is final, not a cue to wait and try again.
    monkeypatch.setattr(
        uaip_paths, "verify_instance_proof", lambda host, port, root: _fail_result()
    )

    def _forbidden_probe(host, port):
        raise AssertionError("must never probe TCP for the default-port check")

    def _forbidden_sleep(seconds):
        raise AssertionError("must never sleep for the default-port check")

    monkeypatch.setattr(P, "probe_tcp", _forbidden_probe)
    monkeypatch.setattr(L.time, "sleep", _forbidden_sleep)

    assert L._resolve_default_port_conflict(
        "localhost", 18765, Path("."), enable_scenario_requested=False
    ) is False


def test_resolve_default_port_conflict_checks_the_default_port_not_the_resolved_port(
    monkeypatch,
):
    seen_ports = []

    def _fake_verify(host, port, root):
        del host, root
        seen_ports.append(port)
        return _fail_result()

    monkeypatch.setattr(uaip_paths, "verify_instance_proof", _fake_verify)

    L._resolve_default_port_conflict(
        "localhost", 18765, Path("."), enable_scenario_requested=False
    )
    assert seen_ports == [uaip_paths.DEFAULT_EDITOR_PORT]


# ---------------------------------------------------------------------------
# builtins.open is never called with a token filename anywhere in this
# module's execution paths.
# ---------------------------------------------------------------------------


def _guard_against_token_open(monkeypatch) -> None:
    """Fail loudly if builtins.open() is ever asked to open a token file."""
    token_names = {uaip_paths.EDITOR_TOKEN_FILENAME, uaip_paths.RUNTIME_TOKEN_FILENAME}
    original_open = builtins.open

    def _guarded_open(file, *args, **kwargs):
        name = Path(file).name if isinstance(file, (str, Path)) else None
        if name in token_names:
            raise AssertionError(
                f"launch_editor must never open a token file, got: {file!r}"
            )
        return original_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", _guarded_open)


def test_spawn_watchdog_never_opens_a_token_file(monkeypatch, tmp_path):
    _guard_against_token_open(monkeypatch)

    class _FakeProcess:
        pid = 4242

        def poll(self):
            return None

    monkeypatch.setattr(L.subprocess, "Popen", lambda *a, **k: _FakeProcess())
    monkeypatch.setattr(L.time, "sleep", lambda seconds: None)

    # Uses the real uaip_watchdog.py next to this module - launch_editor.py
    # never accepts the monitor's script path as an argument, so there is no
    # substitute to inject here even if one were wanted.
    L.spawn_watchdog(str(tmp_path), "localhost", 8765)

    log_path = uaip_paths.uaip_dir(tmp_path) / uaip_paths.WATCHDOG_SPAWN_LOG_FILENAME
    assert log_path.exists()


# ---------------------------------------------------------------------------
# spawn_watchdog() output redirection, and the spawn log's own rotation.
# ---------------------------------------------------------------------------


def test_spawn_watchdog_discards_stdout_and_redirects_stderr_to_the_spawn_log(
    monkeypatch, tmp_path
):
    captured_kwargs = {}

    class _FakeProcess:
        pid = 4242

        def poll(self):
            return None

    def _fake_popen(args, **kwargs):
        del args
        captured_kwargs.update(kwargs)
        return _FakeProcess()

    monkeypatch.setattr(L.subprocess, "Popen", _fake_popen)
    monkeypatch.setattr(L.time, "sleep", lambda seconds: None)

    L.spawn_watchdog(str(tmp_path), "localhost", 8765)

    assert captured_kwargs["stdout"] == L.subprocess.DEVNULL
    # The child's standard error must not share stdout's DEVNULL sink - it is
    # the only place a monitor that dies on its own argument parsing can be
    # diagnosed from once this process detaches it.
    assert captured_kwargs["stderr"] != L.subprocess.DEVNULL

    log_path = uaip_paths.uaip_dir(tmp_path) / uaip_paths.WATCHDOG_SPAWN_LOG_FILENAME
    assert log_path.exists()


def test_rotate_spawn_log_moves_an_oversized_log_aside(tmp_path):
    log_path = tmp_path / uaip_paths.WATCHDOG_SPAWN_LOG_FILENAME
    log_path.write_bytes(b"x" * (L.SPAWN_LOG_MAX_BYTES + 1))

    L._rotate_spawn_log(log_path)

    rotated_path = log_path.with_name(log_path.name + L.SPAWN_LOG_ROTATED_SUFFIX)
    assert rotated_path.exists()
    assert not log_path.exists()


def test_rotate_spawn_log_leaves_a_log_under_the_threshold_alone(tmp_path):
    log_path = tmp_path / uaip_paths.WATCHDOG_SPAWN_LOG_FILENAME
    log_path.write_bytes(b"x" * 10)

    L._rotate_spawn_log(log_path)

    assert log_path.exists()
    rotated_path = log_path.with_name(log_path.name + L.SPAWN_LOG_ROTATED_SUFFIX)
    assert not rotated_path.exists()


def test_rotate_spawn_log_absorbs_a_permission_error_and_keeps_the_original(
    tmp_path, monkeypatch, capsys
):
    # The process most likely to be holding this file open is the previous
    # generation of the monitor shutting down; giving up on the rename and
    # appending anyway keeps the new process's first words instead of losing
    # them to enforce a size limit.
    log_path = tmp_path / uaip_paths.WATCHDOG_SPAWN_LOG_FILENAME
    log_path.write_bytes(b"x" * (L.SPAWN_LOG_MAX_BYTES + 1))

    def _refuse_replace(src, dst):
        del src, dst
        raise PermissionError("previous watchdog still holds this file open")

    monkeypatch.setattr(L.os, "replace", _refuse_replace)

    # Must not raise.
    L._rotate_spawn_log(log_path)

    assert log_path.exists()
    out = capsys.readouterr().out
    assert "WARNING" in out


def test_open_spawn_log_keeps_appending_when_rotation_is_refused(tmp_path, monkeypatch):
    log_path = uaip_paths.uaip_dir(tmp_path) / uaip_paths.WATCHDOG_SPAWN_LOG_FILENAME
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_bytes(b"existing" + b"x" * L.SPAWN_LOG_MAX_BYTES)

    def _refuse_replace(src, dst):
        del src, dst
        raise PermissionError("previous watchdog still holds this file open")

    monkeypatch.setattr(L.os, "replace", _refuse_replace)

    handle = L._open_spawn_log(str(tmp_path))
    assert handle is not None
    try:
        handle.write(b"new bytes")
        handle.flush()
    finally:
        handle.close()

    content = log_path.read_bytes()
    assert content.startswith(b"existing")
    assert content.endswith(b"new bytes")


# ---------------------------------------------------------------------------
# main() prints the resolved editor path before attempting to launch it.
# ---------------------------------------------------------------------------


def _run_main_until_editor_ready(
    monkeypatch,
    tmp_path: Path,
    *,
    editor_path: str | None = None,
    uproject_path: str | None = None,
    on_popen=None,
) -> list[str]:
    """Run main() through Popen, then make the post-launch verification succeed."""
    if editor_path is None:
        editor_path = str(tmp_path / "engine" / L.EDITOR_EXECUTABLE_NAME).replace(
            "\\", "/"
        )
    if uproject_path is None:
        uproject_path = str(tmp_path / "Test.uproject").replace("\\", "/")

    captured_argv: list[str] = []
    verify_results = iter([_fail_result(), _ok_result()])

    class _FakeProcess:
        returncode = None

        def poll(self):
            return None

    def _fake_popen(args, **kwargs):
        del kwargs
        captured_argv.extend(args)
        if on_popen is not None:
            on_popen(args)
        return _FakeProcess()

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["launch_editor.py"])
    monkeypatch.setattr(L, "find_uproject", lambda project_root: uproject_path)
    monkeypatch.setattr(
        L, "find_editor_path", lambda project_path, allow_drive_scan: editor_path
    )
    # Skip the judgement order entirely - it has its own dedicated tests - and
    # script the post-launch poll's verification directly.
    monkeypatch.setattr(L, "_resolve_existing_instance", lambda *a, **k: False)
    monkeypatch.setattr(
        uaip_paths,
        "verify_instance_proof",
        lambda host, port, root: next(verify_results),
    )
    monkeypatch.setattr(L.subprocess, "Popen", _fake_popen)
    monkeypatch.setattr(L.time, "sleep", lambda seconds: None)

    with pytest.raises(SystemExit) as exc_info:
        L.main()

    assert exc_info.value.code == L.EXIT_READY
    return captured_argv


def test_main_prints_the_resolved_editor_path_before_launching(
    monkeypatch, tmp_path, capsys
):
    _write_uproject(tmp_path, "5.8")
    executable = _make_valid_engine_tree(tmp_path / "engine", 5, 8)

    def _fake_candidates(version, kind, allow_drive_scan, searched):
        del version, kind, allow_drive_scan
        searched.append("fake source")
        yield executable

    monkeypatch.setattr(L, "_candidate_executables", _fake_candidates)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["launch_editor.py"])
    monkeypatch.setattr(L, "_resolve_existing_instance", lambda *a, **k: False)

    class _FakeProcess:
        returncode = 7

        def poll(self):
            # Exits immediately, so main() ends without ever needing the
            # editor to actually answer.
            return 7

    monkeypatch.setattr(L.subprocess, "Popen", lambda *a, **k: _FakeProcess())
    monkeypatch.setattr(L.time, "sleep", lambda seconds: None)

    with pytest.raises(SystemExit) as exc_info:
        L.main()

    assert exc_info.value.code == L.EXIT_LAUNCH_FAILED
    out = capsys.readouterr().out
    resolved = str(executable).replace("\\", "/")
    editor_line = f"Editor:    {resolved}"
    assert editor_line in out
    assert out.index(editor_line) < out.index("Editor process exited prematurely")


def test_main_prints_command_line_before_launching(monkeypatch, tmp_path, capsys):
    command_was_printed_before_popen = []

    def _record_output_before_popen(args):
        del args
        command_was_printed_before_popen.append(
            "Command:" in capsys.readouterr().out
        )

    _run_main_until_editor_ready(
        monkeypatch, tmp_path, on_popen=_record_output_before_popen
    )

    assert command_was_printed_before_popen == [True]


def test_main_prints_command_line_matching_the_launch_argv(
    monkeypatch, tmp_path, capsys
):
    editor_path = str(tmp_path / "engine" / L.EDITOR_EXECUTABLE_NAME).replace("\\", "/")
    uproject_path = str(tmp_path / "Test.uproject").replace("\\", "/")

    captured_argv = _run_main_until_editor_ready(
        monkeypatch,
        tmp_path,
        editor_path=editor_path,
        uproject_path=uproject_path,
    )

    out = capsys.readouterr().out
    command_line = f'"{editor_path}" "{uproject_path}" {" ".join(L.EDITOR_FLAGS)}'
    assert f"Command:   {command_line}" in out
    assert all(flag in out for flag in L.EDITOR_FLAGS)
    assert captured_argv == [editor_path, uproject_path, *L.EDITOR_FLAGS]


def test_main_does_not_generate_a_launch_batch_file(monkeypatch, tmp_path, capsys):
    _run_main_until_editor_ready(monkeypatch, tmp_path)

    out = capsys.readouterr().out
    assert not (tmp_path / "Saved" / "launch_uaip.bat").exists()
    assert "Launch script saved" not in out


def test_main_prints_percent_paths_without_escaping_them(
    monkeypatch, tmp_path, capsys
):
    editor_path = str(
        tmp_path / "UE_%VERSION%" / "Engine" / "Binaries" / "Win64"
        / L.EDITOR_EXECUTABLE_NAME
    ).replace("\\", "/")
    uproject_path = str(tmp_path / "Project%Root%" / "Test.uproject").replace(
        "\\", "/"
    )

    _run_main_until_editor_ready(
        monkeypatch,
        tmp_path,
        editor_path=editor_path,
        uproject_path=uproject_path,
    )

    out = capsys.readouterr().out
    assert f'Command:   "{editor_path}" "{uproject_path}"' in out
    assert "%%" not in out


# ---------------------------------------------------------------------------
# parse_args() - the --allow-drive-scan opt-in flag, and the argument
# surface it must not grow (--watchdog-script would be an arbitrary-code-
# execution path; see WATCHDOG_SCRIPT_FILENAME's own docstring note).
# ---------------------------------------------------------------------------


def test_parse_args_allow_drive_scan_defaults_to_false(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["launch_editor.py"])
    args = L.parse_args()
    assert args.allow_drive_scan is False


def test_parse_args_accepts_allow_drive_scan(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["launch_editor.py", "--allow-drive-scan"])
    args = L.parse_args()
    assert args.allow_drive_scan is True


def test_parse_args_rejects_a_watchdog_script_argument(monkeypatch):
    monkeypatch.setattr(
        sys, "argv", ["launch_editor.py", "--watchdog-script", "evil.py"]
    )
    with pytest.raises(SystemExit) as exc_info:
        L.parse_args()
    assert exc_info.value.code == V.EXIT_INVALID_ARGUMENTS


# ---------------------------------------------------------------------------
# parse_args() - --port and --enable-scenario.
# ---------------------------------------------------------------------------


def test_parse_args_port_defaults_to_none(monkeypatch):
    # None, not uaip_paths.DEFAULT_EDITOR_PORT: main() must be able to tell
    # "no --port was given" apart from "--port 8765 was given explicitly",
    # since only the latter is never abandoned for the launch record or the
    # default (a port the caller chose does not move to another candidate).
    monkeypatch.setattr(sys, "argv", ["launch_editor.py"])
    args = L.parse_args()
    assert args.port is None


def test_parse_args_accepts_an_explicit_port(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["launch_editor.py", "--port", "9001"])
    args = L.parse_args()
    assert args.port == 9001


def test_parse_args_enable_scenario_defaults_to_false(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["launch_editor.py"])
    args = L.parse_args()
    assert args.enable_scenario is False


def test_parse_args_accepts_enable_scenario(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["launch_editor.py", "--enable-scenario"])
    args = L.parse_args()
    assert args.enable_scenario is True


# ---------------------------------------------------------------------------
# _assert_port_in_range() - mirrors diag.py's own copy of this check.
# ---------------------------------------------------------------------------


def test_assert_port_in_range_accepts_the_boundary_values():
    # Must not raise.
    L._assert_port_in_range(1)
    L._assert_port_in_range(65535)


def test_assert_port_in_range_rejects_zero():
    with pytest.raises(SystemExit) as exc_info:
        L._assert_port_in_range(0)
    assert exc_info.value.code == V.EXIT_INVALID_ARGUMENTS


def test_assert_port_in_range_rejects_above_the_maximum():
    with pytest.raises(SystemExit) as exc_info:
        L._assert_port_in_range(65536)
    assert exc_info.value.code == V.EXIT_INVALID_ARGUMENTS


# ---------------------------------------------------------------------------
# main() - port and scenario flags on the launched argv, and the launch
# record written once the post-launch verification succeeds.
# ---------------------------------------------------------------------------


def test_main_omits_the_port_flag_at_the_default_port(monkeypatch, tmp_path):
    # "既定 8765 のときは今と同じ引数でエディタを起動する": a default-port
    # launch's argv must stay byte-for-byte what it always has been.
    captured_argv = _run_main_until_editor_ready(monkeypatch, tmp_path)

    assert not any(flag.startswith(L.PORT_FLAG_PREFIX) for flag in captured_argv)
    assert captured_argv[2:] == L.EDITOR_FLAGS


def test_main_appends_the_port_flag_for_a_non_default_port(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["launch_editor.py", "--port", "9001"])
    _write_uproject(tmp_path, "5.8")
    executable = _make_valid_engine_tree(tmp_path / "engine", 5, 8)

    def _fake_candidates(version, kind, allow_drive_scan, searched):
        del version, kind, allow_drive_scan
        searched.append("fake source")
        yield executable

    captured_argv: list[str] = []
    verify_results = iter([_fail_result(), _ok_result()])

    class _FakeProcess:
        returncode = None

        def poll(self):
            return None

    monkeypatch.setattr(L, "_candidate_executables", _fake_candidates)
    monkeypatch.setattr(L, "_resolve_existing_instance", lambda *a, **k: False)
    monkeypatch.setattr(
        uaip_paths,
        "verify_instance_proof",
        lambda host, port, root: next(verify_results),
    )
    monkeypatch.setattr(
        L.subprocess, "Popen", lambda args, **k: (captured_argv.extend(args), _FakeProcess())[1]
    )
    monkeypatch.setattr(L.time, "sleep", lambda seconds: None)

    with pytest.raises(SystemExit) as exc_info:
        L.main()

    assert exc_info.value.code == L.EXIT_READY
    assert f"{L.PORT_FLAG_PREFIX}9001" in captured_argv


def test_main_appends_the_scenario_flag_when_requested(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["launch_editor.py", "--enable-scenario"])
    _write_uproject(tmp_path, "5.8")
    executable = _make_valid_engine_tree(tmp_path / "engine", 5, 8)

    def _fake_candidates(version, kind, allow_drive_scan, searched):
        del version, kind, allow_drive_scan
        searched.append("fake source")
        yield executable

    captured_argv: list[str] = []
    verify_results = iter([_fail_result(), _ok_result()])

    class _FakeProcess:
        returncode = None

        def poll(self):
            return None

    monkeypatch.setattr(L, "_candidate_executables", _fake_candidates)
    monkeypatch.setattr(L, "_resolve_existing_instance", lambda *a, **k: False)
    monkeypatch.setattr(
        uaip_paths,
        "verify_instance_proof",
        lambda host, port, root: next(verify_results),
    )
    monkeypatch.setattr(
        L.subprocess, "Popen", lambda args, **k: (captured_argv.extend(args), _FakeProcess())[1]
    )
    monkeypatch.setattr(L.time, "sleep", lambda seconds: None)

    with pytest.raises(SystemExit) as exc_info:
        L.main()

    assert exc_info.value.code == L.EXIT_READY
    assert L.SCENARIO_FLAG in captured_argv


def test_main_writes_the_launch_record_once_verified(monkeypatch, tmp_path):
    _run_main_until_editor_ready(monkeypatch, tmp_path)

    record = uaip_launch_record.read_launch_record(tmp_path)
    assert record is not None
    assert record.port == uaip_paths.DEFAULT_EDITOR_PORT
    assert record.scenario_enabled is False


def test_main_records_scenario_enabled_in_the_launch_record(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["launch_editor.py", "--enable-scenario"])
    _write_uproject(tmp_path, "5.8")
    executable = _make_valid_engine_tree(tmp_path / "engine", 5, 8)

    def _fake_candidates(version, kind, allow_drive_scan, searched):
        del version, kind, allow_drive_scan
        searched.append("fake source")
        yield executable

    verify_results = iter([_fail_result(), _ok_result()])

    class _FakeProcess:
        returncode = None

        def poll(self):
            return None

    monkeypatch.setattr(L, "_candidate_executables", _fake_candidates)
    monkeypatch.setattr(L, "_resolve_existing_instance", lambda *a, **k: False)
    monkeypatch.setattr(
        uaip_paths,
        "verify_instance_proof",
        lambda host, port, root: next(verify_results),
    )
    monkeypatch.setattr(L.subprocess, "Popen", lambda args, **k: _FakeProcess())
    monkeypatch.setattr(L.time, "sleep", lambda seconds: None)

    with pytest.raises(SystemExit):
        L.main()

    record = uaip_launch_record.read_launch_record(tmp_path)
    assert record is not None
    assert record.scenario_enabled is True


def test_main_uses_the_launch_record_port_when_no_explicit_port_is_given(
    monkeypatch, tmp_path
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["launch_editor.py"])
    _write_uproject(tmp_path, "5.8")
    executable = _make_valid_engine_tree(tmp_path / "engine", 5, 8)
    uaip_launch_record.write_launch_record(tmp_path, 9001, False)

    def _fake_candidates(version, kind, allow_drive_scan, searched):
        del version, kind, allow_drive_scan
        searched.append("fake source")
        yield executable

    seen_ports: list[int] = []

    def _fake_resolve_existing_instance(host, port, project_root, enable_scenario_requested):
        del host, project_root, enable_scenario_requested
        seen_ports.append(port)
        return False

    verify_results = iter([_fail_result(), _ok_result()])

    class _FakeProcess:
        returncode = None

        def poll(self):
            return None

    monkeypatch.setattr(L, "_candidate_executables", _fake_candidates)
    monkeypatch.setattr(L, "_resolve_existing_instance", _fake_resolve_existing_instance)
    monkeypatch.setattr(
        uaip_paths,
        "verify_instance_proof",
        lambda host, port, root: next(verify_results),
    )
    monkeypatch.setattr(L.subprocess, "Popen", lambda args, **k: _FakeProcess())
    monkeypatch.setattr(L.time, "sleep", lambda seconds: None)

    with pytest.raises(SystemExit):
        L.main()

    assert seen_ports == [9001]


# ---------------------------------------------------------------------------
# main() - a stale launch record pointing at an empty port must not
# hide this project's own editor (full-HTTP or MCP-only) already running on
# the well-known default port. Each blocking test below is paired with the
# same setup except for what verify_instance_proof() reports for the default
# port, so the contrast between "blocked" and "proceeds" is on one axis only.
# ---------------------------------------------------------------------------


def _setup_main_with_a_stale_record(monkeypatch, tmp_path, record_port: int = 18765):
    """Common scaffolding: --port omitted, launch record points at `record_port`."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["launch_editor.py"])
    _write_uproject(tmp_path, "5.8")
    executable = _make_valid_engine_tree(tmp_path / "engine", 5, 8)
    uaip_launch_record.write_launch_record(tmp_path, record_port, False)

    def _fake_candidates(version, kind, allow_drive_scan, searched):
        del version, kind, allow_drive_scan
        searched.append("fake source")
        yield executable

    monkeypatch.setattr(L, "_candidate_executables", _fake_candidates)
    # Nothing answers on the recorded (stale) port at all: it never accepts a
    # TCP connection, so _resolve_existing_instance() returns False without
    # retrying.
    monkeypatch.setattr(P, "probe_tcp", lambda host, port: False)
    return executable


def test_main_blocks_a_second_editor_when_the_default_port_has_this_projects_editor(
    monkeypatch, tmp_path, capsys
):
    _setup_main_with_a_stale_record(monkeypatch, tmp_path, record_port=18765)

    def _fake_verify(host, port, root):
        del host, root
        if port == uaip_paths.DEFAULT_EDITOR_PORT:
            return _ok_result(mode="FullHTTP")
        return _fail_result()

    popen_calls: list[list[str]] = []

    monkeypatch.setattr(uaip_paths, "verify_instance_proof", _fake_verify)
    monkeypatch.setattr(
        L.subprocess,
        "Popen",
        lambda args, **k: popen_calls.append(list(args)),
    )

    with pytest.raises(SystemExit) as exc_info:
        L.main()

    assert exc_info.value.code == L.EXIT_READY
    # No second editor process was ever started.
    assert popen_calls == []
    out = capsys.readouterr().out
    assert "18765" in out
    assert f"default port {uaip_paths.DEFAULT_EDITOR_PORT}" in out


def test_main_blocks_when_the_default_port_has_this_projects_mcp_only_editor(
    monkeypatch, tmp_path, capsys
):
    _setup_main_with_a_stale_record(monkeypatch, tmp_path, record_port=18765)

    def _fake_verify(host, port, root):
        del host, root
        if port == uaip_paths.DEFAULT_EDITOR_PORT:
            return _ok_result(mode="MCPOnly")
        return _fail_result()

    popen_calls: list[list[str]] = []

    monkeypatch.setattr(uaip_paths, "verify_instance_proof", _fake_verify)
    monkeypatch.setattr(
        L.subprocess,
        "Popen",
        lambda args, **k: popen_calls.append(list(args)),
    )

    with pytest.raises(SystemExit) as exc_info:
        L.main()

    assert exc_info.value.code == V.EXIT_INVALID_ARGUMENTS
    assert popen_calls == []
    err = capsys.readouterr().err
    assert "MCP-only" in err
    assert "HTTP API" in err


def test_main_proceeds_when_the_default_port_has_only_an_unrelated_program(
    monkeypatch, tmp_path
):
    # Contrast case for the two tests above: the default port answers to
    # something, but it never verifies as this project's editor (an
    # unrelated program). This must not block the launch on the recorded,
    # empty port - the two ports do not collide.
    executable = _setup_main_with_a_stale_record(monkeypatch, tmp_path, record_port=18765)

    captured_argv: list[str] = []
    # Order consumed: _resolve_existing_instance() at 18765 (fail), then
    # _resolve_default_port_conflict() at 8765 (fail - unrelated program),
    # then the post-launch poll at 18765 (fail, then ok).
    verify_results = iter(
        [_fail_result(), _fail_result(), _fail_result(), _ok_result()]
    )

    class _FakeProcess:
        returncode = None

        def poll(self):
            return None

    monkeypatch.setattr(
        uaip_paths, "verify_instance_proof", lambda host, port, root: next(verify_results)
    )
    monkeypatch.setattr(
        L.subprocess,
        "Popen",
        lambda args, **k: (captured_argv.extend(args), _FakeProcess())[1],
    )
    monkeypatch.setattr(L.time, "sleep", lambda seconds: None)

    with pytest.raises(SystemExit) as exc_info:
        L.main()

    assert exc_info.value.code == L.EXIT_READY
    assert captured_argv[0] == str(executable).replace("\\", "/")
    assert f"{L.PORT_FLAG_PREFIX}18765" in captured_argv


def test_main_skips_the_default_port_check_when_port_is_explicit(
    monkeypatch, tmp_path
):
    # "明示の --port は他へ移らない": even if this project's own editor is
    # verifiably answering on the default port, an explicit --port must
    # never fall back to checking - let alone stopping for - it.
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["launch_editor.py", "--port", "9001"])
    _write_uproject(tmp_path, "5.8")
    executable = _make_valid_engine_tree(tmp_path / "engine", 5, 8)

    def _fake_candidates(version, kind, allow_drive_scan, searched):
        del version, kind, allow_drive_scan
        searched.append("fake source")
        yield executable

    captured_argv: list[str] = []
    verified_ports: list[int] = []
    probed_ports: list[int] = []
    verify_results = iter([_fail_result(), _fail_result(), _ok_result()])

    def _fake_verify(host, port, root):
        del host, root
        verified_ports.append(port)
        if port == uaip_paths.DEFAULT_EDITOR_PORT:
            raise AssertionError(
                "the default port must never be checked when --port is explicit"
            )
        return next(verify_results)

    def _fake_probe_tcp(host, port):
        del host
        probed_ports.append(port)
        return False

    class _FakeProcess:
        returncode = None

        def poll(self):
            return None

    monkeypatch.setattr(L, "_candidate_executables", _fake_candidates)
    monkeypatch.setattr(P, "probe_tcp", _fake_probe_tcp)
    monkeypatch.setattr(uaip_paths, "verify_instance_proof", _fake_verify)
    monkeypatch.setattr(
        L.subprocess,
        "Popen",
        lambda args, **k: (captured_argv.extend(args), _FakeProcess())[1],
    )
    monkeypatch.setattr(L.time, "sleep", lambda seconds: None)

    with pytest.raises(SystemExit) as exc_info:
        L.main()

    assert exc_info.value.code == L.EXIT_READY
    assert captured_argv[0] == str(executable).replace("\\", "/")
    # 9001 is not the default port, so its own flag is expected on the
    # launched argv - what must never happen is a check against 8765, which
    # is asserted both by the verify_instance_proof guard above and here by
    # confirming no probe (used only inside _resolve_existing_instance's own
    # retry) was ever made against it either.
    assert f"{L.PORT_FLAG_PREFIX}9001" in captured_argv
    assert uaip_paths.DEFAULT_EDITOR_PORT not in verified_ports
    assert uaip_paths.DEFAULT_EDITOR_PORT not in probed_ports
